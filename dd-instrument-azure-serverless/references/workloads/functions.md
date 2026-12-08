# Workload: Azure Functions

Datadog instruments function apps with the **Serverless Compatibility Layer**: a package installed in the app and started from its code or its worker arguments, next to the language's Datadog tracer. It works on every hosting plan (Consumption, Flex Consumption, Elastic Premium, Dedicated) and on Linux and Windows, for **.NET, Node.js, Python, and Java**. Go, Ruby, PHP, and custom handlers aren't supported: tell the user and stop for that app.

The package, tracer, and how each is started are in the runtime file's **"Functions"** section. This file covers the app settings and the function app resource.

There is **no Datadog Terraform module, Bicep template, or CLI** for function apps (`datadog-ci aas instrument` rejects Linux function apps and non-.NET Windows ones). Don't use the web app module on a function app, and don't add a `serverless-init` sidecar or site extension.

## 1. App settings

| App setting | Value |
|---|---|
| `DD_API_KEY` | from `../common/credentials.md` |
| `DD_SITE` | the verified site |
| `DD_SERVICE` | an existing `DD_SERVICE` if the project has one, otherwise the function app's name |
| `DD_AZURE_RESOURCE_GROUP` | **Flex Consumption only**: the app's resource group name (the compatibility layer can't read it from the environment there). Don't add it on other plans |

Plus the runtime file's settings: `languageWorkers__node__arguments` (Node.js), the `CORECLR_*` / `DD_DOTNET_TRACER_HOME` set (.NET), or the JVM options setting (Java). If one of those settings already exists, append to its value instead of replacing it. Don't add `DD_ENV`, `DD_VERSION`, `DD_LOGS_INJECTION`, `DD_TRACE_ENABLED`, or `DD_LOG_LEVEL` unless they exist already or the user asks.

Set them where the project already sets the app's settings, merged with the existing ones:

- **Terraform**: the `app_settings` map on `azurerm_linux_function_app`, `azurerm_windows_function_app`, or `azurerm_function_app_flex_consumption`. Key from a `sensitive = true` variable (`DD_API_KEY = var.datadog_api_key`); for the resource group, reference it (`azurerm_resource_group.<rg>.name`, or the variable the resource already uses) rather than a literal. If CI runs `terraform apply`, pass `TF_VAR_datadog_api_key` from the CI secret store, or tell the user to.
- **Bicep / ARM**: `siteConfig.appSettings` on the `Microsoft.Web/sites` resource (or the separate `Microsoft.Web/sites/config` `appsettings` resource, if that's where they are). Key from a `@secure()` parameter; resource group from `resourceGroup().name`.
- **`az functionapp create` / `func azure functionapp publish` with no IaC**: settings live only in Azure. Don't run `az functionapp config appsettings set` yourself. Give the user the exact settings to add (portal, or the command with `DD_API_KEY` left out for them to set from a Key Vault reference or the portal), and make the code changes.
- **`local.settings.json`** is for local runs only and is normally git-ignored; never put the real key there, and don't treat it as the place production settings live. If it's committed, don't add `DD_API_KEY` to it.

Remove `DD_AGENT_HOST` / `DD_TRACE_AGENT_URL` from the app's settings if present.

## 2. Usage tag

Add the Azure resource tag `dd_sls_skill` = `true` to the function app (`tags` on the Terraform resource, `tags` on the Bicep resource), merged with existing tags. With no IaC, tell the user to add it (`az tag update --resource-id <function app id> --operation Merge --tags dd_sls_skill=true`, or the portal); don't run it.

## 3. Validate

- The project's own build for the code change (`dotnet build`, `npm run build` if it has one, `mvn package` / `gradle build`, or `python -m py_compile` on the changed file).
- Terraform: `terraform init -backend=false` (if needed), then `terraform validate`. Bicep: `az bicep build --file <file>`.

Tell the user to redeploy both the code (it carries the compatibility layer and tracer) and the settings, then invoke the functions.
