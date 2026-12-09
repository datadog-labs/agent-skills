# Workload: Azure App Service, Linux (code or container)

## Contents

1. Terraform: `DataDog/web-app-datadog/azurerm//modules/linux`
2. Bicep / ARM: sidecar sitecontainer
3. Datadog CLI: `datadog-ci aas instrument`
4. In-Container (Linux container apps only)
5. Custom (the docs' "Manual" setup in a tool that isn't documented)

Deployment-side steps only. For the tracer, use the runtime file under `../runtimes/`: its **"App Service, Linux code"** section for code apps, or its **"Containers"** section for container apps.

Datadog runs `serverless-init` as a **sidecar**: an extra sitecontainer named `datadog-sidecar` (image `datadog/serverless-init`, port `8126`) that reads the app's settings, receives the tracer's traces, and tails log files under `/home/LogFiles`. The app needs these app settings:

| App setting | Value |
|---|---|
| `DD_API_KEY` | from `../common/credentials.md` |
| `DD_SITE` | the verified site |
| `DD_SERVICE` | an existing `DD_SERVICE` if the project has one, otherwise the web app's name |
| `WEBSITES_ENABLE_APP_SERVICE_STORAGE` | `true` (shares the `/home` mount with the sidecar, so it can read the logs). On a **container** app this mounts persistent storage over the image's `/home`, hiding anything the image put there: if the Dockerfile writes under `/home`, tell the user |

Plus the runtime file's app settings (for example `NODE_OPTIONS`, or the .NET `CORECLR_*` set). Don't add `DD_SERVERLESS_LOG_PATH`, `DD_AAS_INSTANCE_LOGGING_ENABLED`, `DD_ENV`, `DD_VERSION`, `DD_LOGS_INJECTION`, or `DD_TRACE_ENABLED` unless they exist already or the user asks.

Choose the setup by the tool that defines the web app (SKILL.md Phase 1a):

| Tool | Setup | Section |
|---|---|---|
| Terraform `azurerm_linux_web_app` | the `DataDog/web-app-datadog/azurerm//modules/linux` module, replacing the resource | 1 |
| Bicep / ARM `Microsoft.Web/sites` | the Datadog app settings plus a `Microsoft.Web/sites/sitecontainers` sidecar | 2 |
| `az webapp create` / `up` by hand, `azure/webapps-deploy` with no IaC, or an undocumented tool (default) | `datadog-ci aas instrument` | 3 |
| container app whose owner wants a single container, or no sidecar | `serverless-init` in the image | 4 |
| undocumented tool, when the user prefers it over the CLI | Custom: the sidecar and settings added by hand | 5 |

**Code vs container.** A container app (`docker_image_name`, `DOCKER|` / `SITECONTAINERS` in `linuxFxVersion`) needs the image to contain the tracer, and the sidecar setup turns the app into a "sitecontainers" app with an explicit `main` container. In-container (section 4) is the alternative Datadog documents for containers; code apps can only use the sidecar.

## 1. Terraform: `DataDog/web-app-datadog/azurerm//modules/linux`

The module wraps `azurerm_linux_web_app`: it creates the web app with your arguments, adds the Datadog app settings and the `datadog-sidecar` sitecontainer (through the `azapi` provider), and tags the app. For a container app it also switches the app to sitecontainers and creates the `main` container from `application_stack`.

1. **Check the provider versions** with `../common/versions.md` and pick the module version. If the project's `azurerm` constraint excludes every release, stop and ask (as that file says). Add `azapi` to `required_providers` if the project declares its providers (`azapi = { source = "Azure/azapi", version = ">= 2.5.0" }`); without a `provider "azapi"` block it uses Azure credentials from the environment (`ARM_*`), the Azure CLI, or managed identity. If the `provider "azurerm"` block sets credentials or auth options inline (`client_id`, `use_oidc`, `subscription_id`, …), add a `provider "azapi"` block with the same settings, or azapi won't authenticate the way azurerm does.
2. **Replace the resource with the module**, keeping every argument:

   ```hcl
   module "<name>" {
     source  = "DataDog/web-app-datadog/azurerm//modules/linux"
     version = "<MODULE_VERSION>"

     name                = "<web app name>"
     resource_group_name = <as before>
     location            = <as before>
     service_plan_id     = <as before>
     https_only          = true   # top-level resource arguments stay top-level

     datadog_api_key = var.datadog_api_key
     datadog_site    = "<DATADOG_SITE>"   # always set it; it defaults to US1
     # datadog_service = "<name>"         # only to keep an existing DD_SERVICE that differs from the app name

     site_config = {
       always_on = true
       application_stack = {
         python_version = "3.12"
       }
     }
     app_settings = {
       EXISTING_SETTING = "value"
     }
     identity = {
       type = "SystemAssigned"
     }
     tags = {
       team         = "payments"
       dd_sls_skill = "true"
     }
   }
   ```

   - The module's inputs are **objects, not blocks**. Convert every nested block to attribute syntax: `site_config { … }` → `site_config = { … }`, `application_stack { … }` → `application_stack = { … }`, `identity { … }` → `identity = { … }`. Repeated blocks become lists of objects (`ip_restriction = [{ … }, { … }]`). `dynamic` blocks become `for` expressions.
   - **Check every argument against the module's input types before migrating.** The module's object types don't model every `azurerm_linux_web_app` attribute, and Terraform silently drops attributes an object type doesn't declare (no error, the setting just goes back to its default on the next apply). Known gaps: `site_config.worker_count`, `default_documents`, and `remote_debugging_version`. Compare with the module's `variables.tf` / `resource_variables.tf` for the version you pin (`https://github.com/DataDog/terraform-azurerm-web-app-datadog/tree/v<VERSION>/modules/linux`); if the resource uses an attribute the module doesn't take, don't migrate it: tell the user which setting would be lost, and offer the Datadog CLI or Custom.
   - Keep every argument and setting the resource had, including `https_only`, `virtual_network_subnet_id`, `key_vault_reference_identity_id`, `sticky_settings`, `logs`, `connection_string`, and `storage_account`.
   - **Keep each argument at the level it had on the resource.** Arguments set directly on the resource (`https_only`, `client_affinity_enabled`, `public_network_access_enabled`, `virtual_network_subnet_id`, …) are top-level module inputs; only what was inside the `site_config { }` block goes in `site_config = { }`. An argument put in the wrong object is silently dropped, like an undeclared one: `https_only` inside `site_config` leaves the app accepting plain HTTP, and a tenant that enforces HTTPS by policy then refuses to create it.
   - **A `lifecycle` block on the resource stops the migration.** A module call can't carry `lifecycle`, and the module doesn't expose one, so moving the resource into it silently drops `ignore_changes` (for example on settings another pipeline manages, which the next apply would then overwrite), `prevent_destroy`, `create_before_destroy`, `replace_triggered_by`, and preconditions; the `moved` block only keeps the state address. Don't migrate that resource: leave it as it is, tell the user which lifecycle behavior the module couldn't keep, and offer the Datadog CLI or Custom (section 3 or 5) instead.
   - Don't put `DD_API_KEY`, `DD_SITE`, `DD_SERVICE`, or `WEBSITES_ENABLE_APP_SERVICE_STORAGE` in `app_settings`; the module adds them, and an entry in `app_settings` overrides the module's value. Put the runtime file's settings (`NODE_OPTIONS`, …) in `app_settings`, except the .NET `CORECLR_*` / `DD_DOTNET_TRACER_HOME` set, which the module adds for .NET apps.
   - Don't set `datadog_env`, `datadog_version`, or `sidecar_image`.
   - **Resource shapes that need more than a one-to-one swap:** with `count` / `for_each` on the resource, give the module the same `count` / `for_each` and write one `moved` block per instance (`from = azurerm_linux_web_app.<name>["<key>"]`, `to = module.<name>["<key>"].azurerm_linux_web_app.this`); a resource inside a child module is migrated in that module (the `moved` block and reference updates go there); a provider alias on the resource becomes `providers = { azurerm = azurerm.<alias>, azapi = azapi.<alias> }` on the module (with a matching aliased `azapi` provider). The pre-4.x `azurerm_app_service` resource means azurerm 3.x: follow the provider rule in `../common/versions.md`.
   - **Container apps:** keep `docker_image_name` / `docker_registry_url` (and registry credentials) in `application_stack`, and add `container_config = { port = "<the app's port>" }`. Without it, `terraform plan` only warns (the module's check is a `check` block) and the `main` container's port silently becomes `8080`, so read the real port from `WEBSITES_PORT`, the Dockerfile's `EXPOSE`, or the app's listen address. For .NET images, don't set `is_dotnet`: it makes the module point the profiler at `/home/site/wwwroot/datadog`, but a container installs the tracer in the image (the runtime file's "Containers" section sets its own paths there). Tell the user the docs warn to expect configuration drift on container apps, because `azurerm` doesn't model sitecontainers.
   - **Private images pulled with managed identity** (`container_registry_use_managed_identity = true`): the module creates the `main` sitecontainer with registry username/password or anonymous pull only, so the image pull fails after migration. Don't use the module for that app; offer Bicep (the `main` sitecontainer supports managed identity), the Datadog CLI, or Custom.
   - **Image deploys in CI** (`azure/webapps-deploy` with `images:`, `az webapp config container set`, `az webapp update --container-image-name`) set `DOCKER|<image>`, which a sitecontainers app no longer uses: the app would keep running the old `main` image, or drop out of sitecontainer mode. Find that step and tell the user it must update the `main` sitecontainer's image instead (for example through Terraform's `docker_image_name`), or flag it if you can't change it safely.
3. **Usage tag:** add `dd_sls_skill = "true"` to `tags`, merged with existing tags. The module adds `service` itself.
4. **Move the state** so Terraform doesn't destroy and recreate the app:

   ```hcl
   moved {
     from = azurerm_linux_web_app.<name>
     to   = module.<name>.azurerm_linux_web_app.this
   }
   ```

5. **Update every reference** to the old resource in every `*.tf` file (outputs, role assignments, Key Vault access policies, slots, custom domains, VNet integrations): `azurerm_linux_web_app.<name>.<attr>` → `module.<name>.<attr>`. The module outputs the resource's attributes under the same names (`id`, `name`, `default_hostname`, `identity`, `outbound_ip_addresses`, `site_credential`, …). An `azurerm_linux_web_app_slot` or `azurerm_app_service_custom_hostname_binding` that points at the app keeps working with `module.<name>.id`.
6. **API key:** a `sensitive = true` variable for `datadog_api_key` (`../common/credentials.md`). If CI runs `terraform apply`, pass it as `TF_VAR_datadog_api_key` from the CI secret store in the diff, or tell the user to.
7. **Validate:** `terraform init -backend=false`, then `terraform validate`.

## 2. Bicep / ARM: sidecar sitecontainer

Add the settings and the sidecar to the existing template; don't restructure it.

```bicep
@secure()
param datadogApiKey string

var datadogAppSettings = [
  { name: 'DD_API_KEY', value: datadogApiKey }
  { name: 'DD_SITE', value: '<DATADOG_SITE>' }
  { name: 'DD_SERVICE', value: '<SERVICE_NAME>' }
  { name: 'WEBSITES_ENABLE_APP_SERVICE_STORAGE', value: 'true' }
  // plus the runtime file's settings
]

resource webApp 'Microsoft.Web/sites@2025-03-01' = {
  // ... existing properties
  tags: union(existingTags, { dd_sls_skill: 'true' })
  properties: {
    siteConfig: {
      appSettings: concat(datadogAppSettings, [
        // ... existing app settings
      ])
    }
  }
}

resource datadogSidecar 'Microsoft.Web/sites/sitecontainers@2025-03-01' = {
  parent: webApp
  name: 'datadog-sidecar'
  properties: {
    image: 'index.docker.io/datadog/serverless-init:1'
    isMain: false
    targetPort: '8126'
    environmentVariables: [for v in datadogAppSettings: { name: v.name, value: v.name }]
  }
}
```

- In a sitecontainer, `environmentVariables[].value` is the **name** of the app setting to read, not the value. Keep `value: v.name`.
- Merge into the template's existing structure: if it sets app settings in a separate `Microsoft.Web/sites/config` `appsettings` resource, add the Datadog settings there instead. Keep the existing API version unless sitecontainers need a newer one (`Microsoft.Web/sites/sitecontainers` exists from `2023-12-01`; the docs use `2025-03-01`).
- **Container apps** also need `kind: 'app,linux,container'`, `linuxFxVersion: 'SITECONTAINERS'`, and the app as an explicit `main` sitecontainer (`isMain: true`, the app's `image` and `targetPort`), replacing `DOCKER|<image>`. Keep the registry settings (`authType`, `userName`, `passwordSecret`, or managed identity) on the `main` container.
- Merge the tag into the existing `tags` (shown with `union`; follow the template's style).
- ARM is the same structure in JSON (`"type": "Microsoft.Web/sites/sitecontainers"`, `"[concat(parameters('webAppName'), '/datadog-sidecar')]"`); the key is a `securestring` parameter.
- **Validate:** `az bicep build --file <file>` (ARM: parse it as JSON).

## 3. Datadog CLI: `datadog-ci aas instrument`

`datadog-ci` updates a web app that's **already deployed**: it adds the Datadog app settings and the `datadog-sidecar` sitecontainer, tags the app, and restarts it. It works for code and container apps.

If an IaC tool defines the app, its next apply can remove the app settings the CLI added, so only option A is valid then. Because it changes live Azure resources, ask the user which they want:

- **A. Add it to the deploy pipeline (recommended for production)**, after the deploy step.
- **B. Run it once now** against a web app in a dev or test subscription.

Inputs: the subscription ID (`-s`), resource group (`-g`), and app name (`-n`), from the deploy step if possible; otherwise ask. The site and key come from the environment: the CLI reads the site from `DATADOG_SITE`, then `DD_SITE` (it defaults to `datadoghq.com` when neither is set), and writes it into the app's `DD_SITE` setting, so set both to the verified site: a `DATADOG_SITE` inherited from the shell or CI would otherwise configure the app for the wrong site. The key comes from `DD_API_KEY`.

```sh
npm install -g @datadog/datadog-ci @datadog/datadog-ci-plugin-aas
az login   # or the pipeline's existing azure/login step

export DD_SITE="<DATADOG_SITE>"
export DATADOG_SITE="<DATADOG_SITE>"   # the CLI prefers DATADOG_SITE over DD_SITE
export DD_API_KEY="<DATADOG_API_KEY>"

datadog-ci aas instrument \
  -s <subscription-id> \
  -g <resource-group> \
  -n <app-name> \
  --no-source-code-integration

az tag update --operation Merge --tags dd_sls_skill=true \
  --resource-id "$(az webapp show --subscription <subscription-id> -g <resource-group> -n <app-name> --query id -o tsv)"
```

- Keep `--no-source-code-integration`: without it the CLI enables source code integration and uploads Git metadata by default. Drop it only if the user asks.
- The usage tag is an Azure resource tag, so `az tag update --operation Merge` adds it next to the app's existing tags. Don't pass `--extra-tags`: it writes to the app's `DD_TAGS` setting, which puts the tag on all of the app's telemetry and replaces any `DD_TAGS` already there. If an IaC tool sets the app's `tags`, add `dd_sls_skill` there instead.
- **.NET containers:** add `--dotnet` (and `--musl` for Alpine images). .NET code apps are detected from the runtime.
- Pass `--service <name>` only if the project already uses a Datadog service name that differs from the app name.
- Pass the runtime file's app settings with `-e "NAME=value"` (repeatable, quoted), unless an IaC tool already sets the app's settings (then add them there). `-e` **replaces** a setting's value: for one the runtime file says to append to (`NODE_OPTIONS`, `JAVA_OPTS`), pass the existing value plus the addition, and if you can't see the existing value, ask the user for it. Don't pass `--apm-enabled` (tracer injection), `--sidecar-image`, `--env`, `--version`, `--instance-logging`, or `--log-path` unless the user asks or the project already uses them.

**A. Pipeline.** Add a step after the deploy step, in the same CI file and style. The job must already be signed in to Azure the way the deploy step is (`azure/login`); reuse that. `DD_API_KEY` comes from the CI secret store; tell the user which secret to create. Install `datadog-ci` in the step itself, pinned (`npm install -g @datadog/datadog-ci@<VERSION> @datadog/datadog-ci-plugin-aas@<VERSION>`); use a dev dependency only if the pipeline installs dev dependencies (`npm ci --omit=dev` doesn't), and don't add it to an app's own `package.json` otherwise.

**Windows runners** (`runs-on: windows-*`, Azure Pipelines `vmImage: windows-*`) run steps in PowerShell, where `export` and `\` line continuations fail. Either set `shell: bash` on the step, or put `DD_API_KEY`, `DD_SITE`, and `DATADOG_SITE` in the step's `env:` and write the command on one line.

**B. One-off.** Show the exact command, run it with `--dry-run` first, and ask for explicit confirmation before running it for real. Tell the user that `datadog-ci aas uninstrument -s … -g … -n …` reverts it.

## 4. In-Container (Linux container apps only)

`serverless-init` is copied into the image and becomes its entrypoint; there's no sidecar. Datadog's App Service docs list it as the alternative to the recommended sidecar, so use it only when the user asks for a single container or no sidecar.

1. Change the Dockerfile's final stage:

   ```dockerfile
   # 1-alpine on Alpine images
   COPY --from=datadog/serverless-init:1 /datadog-init /app/datadog-init
   ENTRYPOINT ["/app/datadog-init"]
   CMD [<the app's start command, as the runtime file's "Containers" section shows it>]
   ```

   `datadog-init` is linked against glibc, so it doesn't start on a final image without it (`scratch`, `gcr.io/distroless/static*`): change that stage's base to one with glibc (`gcr.io/distroless/base-debian12` for `distroless/static-debian12`), keep its `USER`, and tell the user why.

   If the image (or its base image) already has an `ENTRYPOINT`, put it first in the `CMD` (`CMD ["/docker-entrypoint.sh", <original CMD>]`). Convert a shell-form `CMD` to exec form without dropping arguments. Check the app's startup command override too (`site_config.app_command_line`, `appCommandLine`): App Service passes it to the container as the command, so it replaces the `CMD` and keeps the `ENTRYPOINT`. Leave it as the app command (with any inherited entrypoint script and the runtime file's tracer wrapper first); don't prepend `/app/datadog-init`, which the `ENTRYPOINT` already runs. Never add `DD_API_KEY` as an `ENV` or `ARG`.
2. Set the app settings where the app is defined: `DD_API_KEY`, `DD_SITE`, `DD_SERVICE`, and `DD_TRACE_ENABLED=true` (the in-container guide lists it as required), plus `DD_LOGS_ENABLED=true` (forwards stdout and stderr; in-container, that's the only log path, so it's part of the minimal setup). Not `WEBSITES_ENABLE_APP_SERVICE_STORAGE`, which is for the sidecar.
3. Add the `dd_sls_skill = "true"` tag to the web app.
4. **Validate:** `docker build` locally (never push), and the IaC validation for the settings.

## 5. Custom (the docs' "Manual" setup in a tool that isn't documented)

Add exactly what the portal setup creates, in the tool's own syntax:
- a sitecontainer named `datadog-sidecar`: image `index.docker.io/datadog/serverless-init:1`, port `8126`, not main, with every Datadog app setting passed through by name ("Allow access to all app settings")
- the app settings from the table at the top, plus the runtime file's
- for a container app: the app as the `main` sitecontainer and `linuxFxVersion` `SITECONTAINERS`
- the `dd_sls_skill` tag

Validate with the tool's own non-deploying command (`pulumi preview`, …). Don't build anything tool-specific beyond this.
