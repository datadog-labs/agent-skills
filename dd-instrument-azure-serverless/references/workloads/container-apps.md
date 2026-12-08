# Workload: Azure Container Apps

## Contents

1. Terraform: `DataDog/container-app-datadog/azurerm`
2. Bicep / ARM: sidecar
3. Datadog CLI: `datadog-ci container-app instrument`
4. In-Container
5. Custom

Deployment-side steps only. For the tracer, use the runtime file's **"Containers"** section (sidecar or in-container, as it says).

Datadog runs `serverless-init` either as a **sidecar** container next to the app, sharing an `EmptyDir` volume for log files, or **in-container**, as the image's entrypoint. Use the sidecar by default (it's what the module and the CLI set up). Use in-container **only when the user explicitly asks** for a single container, lower cost, or no sidecar, and the project builds the image and defines the app's environment variables in IaC. With no IaC, the Datadog CLI is the path: don't pick in-container yourself, and never write `az containerapp secret set` / `az containerapp update --set-env-vars` steps into CI to stand in for IaC.

Container Apps doesn't share environment variables between containers, so each container gets its own:

| Variable | Sidecar setup | In-container setup |
|---|---|---|
| `DD_API_KEY` | sidecar, from the secret `dd-api-key` (`../common/credentials.md`) | app container, from the secret |
| `DD_SITE` | sidecar | app container |
| `DD_SERVICE` | **both** containers | app container |
| `DD_AZURE_SUBSCRIPTION_ID` | sidecar | app container |
| `DD_AZURE_RESOURCE_GROUP` | sidecar | app container |
| `DD_SERVERLESS_LOG_PATH` | sidecar: `/shared-volume/logs/*.log` | — |
| `DD_LOGS_ENABLED` | — | app container: `true` (forwards stdout and stderr; it's how in-container setup collects logs, so it's part of the minimal setup here, as the sidecar's log path is) |

`DD_SERVICE` is an existing `DD_SERVICE` if the project has one, otherwise the container app's name. Plus the runtime file's variables (on the **app** container). Don't add `DD_ENV`, `DD_VERSION`, `DD_TAGS`, `DD_SOURCE`, or `DD_LOGS_INJECTION` unless they exist already or the user asks.

Remove `DD_AGENT_HOST` / `DD_TRACE_AGENT_URL` from the app container if present.

| Tool | Setup | Section |
|---|---|---|
| Terraform `azurerm_container_app` | `DataDog/container-app-datadog/azurerm`, replacing the resource | 1 |
| Bicep / ARM `Microsoft.App/containerApps` | sidecar container, volume, and secret in the template | 2 |
| `az containerapp up` / `create` / `update`, `azure/container-apps-deploy-action`, no IaC, or an undocumented tool (default) | `datadog-ci container-app instrument` | 3 |
| the user explicitly asked for a single container, and IaC defines the app | `serverless-init` in the image | 4 |
| undocumented tool, when the user prefers it over the CLI | Custom | 5 |

**Jobs** (`azurerm_container_app_job`, `Microsoft.App/jobs`) aren't covered by Datadog's Container Apps docs: tell the user and leave them alone.

**Resources.** The sidecar takes 0.5 vCPU and 1Gi by default. On the Consumption profile, the total of all containers must stay a valid combination (CPU and memory in a 1:2 ratio, at most 4 vCPU / 8Gi); for example an app at 0.5 / 1Gi plus the sidecar is 1.0 / 2Gi, which is valid. If the total would be invalid, tell the user rather than shrinking their app.

## 1. Terraform: `DataDog/container-app-datadog/azurerm`

The module wraps `azurerm_container_app`: it creates the app with your arguments and adds the `datadog-sidecar` container, the `shared-volume` `EmptyDir` volume and its mount on every container, the `dd-api-key` secret, the sidecar's environment variables (including subscription and resource group), and `DD_SERVICE` on the app containers.

1. **Check the provider version** with `../common/versions.md` and pick the module version. If the project's `azurerm` constraint excludes every release, stop and ask.
2. **Replace the resource with the module**, keeping every argument:

   ```hcl
   module "<name>" {
     source  = "DataDog/container-app-datadog/azurerm"
     version = "<MODULE_VERSION>"

     name                         = "<container app name>"
     resource_group_name          = <as before>
     container_app_environment_id = <as before>
     revision_mode                = <as before>

     datadog_api_key = var.datadog_api_key
     datadog_site    = "<DATADOG_SITE>"   # always set it; it defaults to US1
     # datadog_service = "<name>"         # only to keep an existing DD_SERVICE that differs from the app name

     ingress = {
       external_enabled = true
       target_port      = 8080
       traffic_weight = [{
         percentage      = 100
         latest_revision = true
       }]
     }
     template = {
       min_replicas = 1
       container = [{
         name   = "api"
         image  = "…"
         cpu    = 0.5
         memory = "1Gi"
         env = [
           { name = "DB_HOST", value = "…" },
         ]
       }]
     }
     tags = {
       dd_sls_skill = "true"
     }
   }
   ```

   - The module's inputs are **objects, not blocks**: `template { … }` → `template = { … }`, each `container { … }` → an element of `container = [{ … }]`, each `env { … }` → an element of `env = [{ … }]`, likewise `ingress`, `traffic_weight`, `registry`, `secret`, `identity`, `volume`, `volume_mounts`, probes. Keep every argument, including `registry` and `secret` entries the app already uses (a `secret` keeps its `key_vault_secret_id` and `identity`).
   - **Check every argument against the module's input types before migrating**, as in `app-service-linux.md` section 1: Terraform silently drops attributes an object type doesn't declare. Known gap: the module's `template.container` has no `ephemeral_storage`. If the resource uses an attribute the module doesn't take, don't migrate it: tell the user which setting would be lost and offer the Datadog CLI or Custom. The same applies to a `lifecycle` block on the resource, which a module call can't carry (see `app-service-linux.md` section 1). For `count` / `for_each`, a resource in a child module, or a provider alias, follow the "Resource shapes" bullet in `app-service-linux.md` section 1 (here `providers = { azurerm = azurerm.<alias> }`; this module has no azapi).
   - **`identity`** in this module's type has required `principal_id` and `tenant_id` attributes (computed by Azure), so `identity = { type = "SystemAssigned" }` fails `terraform validate`. Write `identity = { type = "SystemAssigned", identity_ids = null, principal_id = null, tenant_id = null }` (with the existing `identity_ids` for a user-assigned identity).
   - Don't add a sidecar container, `shared-volume`, `dd-api-key` secret, or `DD_*` environment variables yourself; the module does. It also adds `DD_LOGS_INJECTION=true` to every app container and sets the Azure `service` tag (overriding an existing one), so don't flag those as hand-added in an audit. Put the runtime file's app variables in the app container's `env`.
   - Don't set `datadog_apm_instrumentation` (tracer injection), `datadog_sidecar`, `datadog_env`, `datadog_version`, `datadog_tags`, or `datadog_log_level`.
   - If the app uses `min_replicas = 0`, keep it.
3. **Usage tag:** add `dd_sls_skill = "true"` to `tags`, merged with existing tags.
4. **Move the state:**

   ```hcl
   moved {
     from = azurerm_container_app.<name>
     to   = module.<name>.azurerm_container_app.this
   }
   ```

5. **Update every reference** (`azurerm_container_app.<name>.<attr>` → `module.<name>.<attr>`): `latest_revision_fqdn`, `id`, `name`, `identity`, `outbound_ip_addresses`, …, in every `*.tf` file.
6. **API key:** a `sensitive = true` variable for `datadog_api_key`; in CI, `TF_VAR_datadog_api_key` from the secret store.
7. **Validate:** `terraform init -backend=false`, then `terraform validate`.

## 2. Bicep / ARM: sidecar

Add to the existing `Microsoft.App/containerApps` resource:

```bicep
@secure()
param datadogApiKey string

resource containerApp 'Microsoft.App/containerApps@2024-03-01' = {
  // ... existing properties
  tags: union(existingTags, { dd_sls_skill: 'true' })
  properties: {
    configuration: {
      // ... existing configuration
      secrets: [
        // ... existing secrets
        { name: 'dd-api-key', value: datadogApiKey }
      ]
    }
    template: {
      volumes: [
        // ... existing volumes
        { name: 'shared-volume', storageType: 'EmptyDir' }
      ]
      containers: [
        {
          // ... the existing app container, unchanged except:
          env: [
            // ... existing env
            { name: 'DD_SERVICE', value: '<SERVICE_NAME>' }
          ]
          volumeMounts: [
            // ... existing volume mounts
            { volumeName: 'shared-volume', mountPath: '/shared-volume' }
          ]
        }
        {
          name: 'datadog-sidecar'
          image: 'index.docker.io/datadog/serverless-init:1'
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'DD_API_KEY', secretRef: 'dd-api-key' }
            { name: 'DD_SITE', value: '<DATADOG_SITE>' }
            { name: 'DD_SERVICE', value: '<SERVICE_NAME>' }
            { name: 'DD_AZURE_SUBSCRIPTION_ID', value: subscription().subscriptionId }
            { name: 'DD_AZURE_RESOURCE_GROUP', value: resourceGroup().name }
            { name: 'DD_SERVERLESS_LOG_PATH', value: '/shared-volume/logs/*.log' }
          ]
          volumeMounts: [
            { volumeName: 'shared-volume', mountPath: '/shared-volume' }
          ]
        }
      ]
    }
  }
}
```

- The key is a Container Apps secret with `secretRef`, not the plain `value` the docs' example uses.
- The docs' example sets the app container's `DD_SERVICE` to `name`; use the service name.
- ARM is the same in JSON (`"[subscription().subscriptionId]"`, `"[resourceGroup().name]"`, `securestring` parameter).
- **Validate:** `az bicep build --file <file>`.

## 3. Datadog CLI: `datadog-ci container-app instrument`

`datadog-ci` updates a container app that's **already deployed**: it adds the sidecar, shared volume, secret, and environment variables, and creates a new revision. If a tool still deploys the app (`az containerapp update --image`, the deploy action, Bicep, Terraform), its next deploy can replace the template, so run the command as a pipeline step after every deploy (option A). Ask which option the user wants:

- **A. Add it to the deploy pipeline (recommended for production)**, after the deploy step.
- **B. Run it once now** against an app in a dev or test subscription.

```sh
npm install -g @datadog/datadog-ci @datadog/datadog-ci-plugin-container-app
az login   # or the pipeline's existing azure/login step

export DD_SITE="<DATADOG_SITE>"
export DATADOG_SITE="<DATADOG_SITE>"   # the CLI prefers DATADOG_SITE over DD_SITE
export DD_API_KEY="<DATADOG_API_KEY>"

datadog-ci container-app instrument \
  -s <subscription-id> \
  -g <resource-group> \
  -n <container-app-name> \
  --no-source-code-integration

az tag update --operation Merge --tags dd_sls_skill=true \
  --resource-id "$(az containerapp show --subscription <subscription-id> -g <resource-group> -n <container-app-name> --query id -o tsv)"
```

- `-s`, `-g`, and `-n` go together (or use `--resource-id`, repeatable).
- Keep `--no-source-code-integration` unless the user asks for source code integration.
- The usage tag is an Azure resource tag (`az tag update --operation Merge`), as in `app-service-linux.md` section 3; don't pass `--extra-tags`, which writes to `DD_TAGS`. If an IaC tool sets the app's `tags`, add it there instead.
- Don't pass `--tracing inject` (the tracer is installed in the image, per the runtime file; Go can't be injected at all), `--sidecar-image`, sidecar sizing, `--env`, `--version`, or `--env-vars` unless the user asks or the project already uses them. Pass `--service` only to keep an existing Datadog service name.
- Pipeline (A): same rules as `app-service-linux.md` section 3 (including Windows runners and installing the CLI in the step). One-off (B): `--dry-run` first, explicit confirmation, and `datadog-ci container-app uninstrument` with the same arguments reverts it.

## 4. In-Container

1. Change the Dockerfile's final stage:

   ```dockerfile
   # 1-alpine on Alpine images
   COPY --from=datadog/serverless-init:1 /datadog-init /app/datadog-init
   ENTRYPOINT ["/app/datadog-init"]
   CMD [<the app's start command, as the runtime file's "Containers" section shows it>]
   ```

   `datadog-init` is linked against glibc, so it doesn't start on a final image without it (`scratch`, `gcr.io/distroless/static*`): change that stage's base to one with glibc (`gcr.io/distroless/base-debian12` for `distroless/static-debian12`), keep its `USER`, and tell the user why.

   Same rules as `app-service-linux.md` section 4: keep an existing or inherited `ENTRYPOINT` by putting it first in the `CMD`, convert shell form to exec form, and never add `DD_API_KEY` as `ENV` or `ARG`. Check the container's `command` / `args` override in the IaC or `--command` / `--args`: a `command` override replaces the entrypoint, so set it to `/app/datadog-init` and pass the full original command as `args`.
2. Set the in-container variables from the table at the top on the app container, wherever it's defined (Terraform `env` with `secret_name = "dd-api-key"` and a matching `secret`; Bicep `env` with `secretRef`; `az containerapp update --set-env-vars … DD_API_KEY=secretref:dd-api-key` after `az containerapp secret set`, which the user runs). Use `data "azurerm_client_config"` / `data "azurerm_subscription"` (Terraform) or `subscription().subscriptionId` (Bicep) for the subscription ID rather than hard-coding it.
3. Add the `dd_sls_skill = "true"` tag.
4. **Validate:** `docker build` locally (never push), and the IaC validation.

## 5. Custom

Add exactly what the Bicep in section 2 adds (secret, `EmptyDir` volume `shared-volume` mounted at `/shared-volume` on both containers, the `datadog-sidecar` container with its environment variables, `DD_SERVICE` on the app container, the tag) in the tool's syntax.
