# Workload: Azure App Service, Windows (code)

## Contents

1. Terraform: `DataDog/web-app-datadog/azurerm//modules/windows`
2. Bicep / ARM: site extension
3. Datadog CLI: `datadog-ci aas instrument`
4. Custom

On Windows, Datadog instruments web apps with a **site extension** that brings the tracer and the collector together. The app needs no tracer package and no code change: read the runtime file's **"App Service, Windows"** section only to confirm the runtime is supported and to see what *not* to add.

| Runtime | Extension name | Supported versions |
|---|---|---|
| .NET (and .NET Framework) | `Datadog.AzureAppServices.DotNet` | `ASPNET:V4.8`, `dotnet:8`, `dotnet:9`, `dotnet:10` |
| Java (Preview) | `Datadog.AzureAppServices.Java.Apm` | `JAVA:8`, `11`, `17`, `21`, and Tomcat 9.0 / 10.1 / 11.0 on those |
| Node.js | `Datadog.AzureAppServices.Node.Apm` | `NODE:20LTS`, `NODE:22LTS` |

- Supported on **Basic, Standard, and Premium** plans. Free/Shared plans, App Service Environments (Isolated), and WebJobs aren't: tell the user.
- PHP, Python, .NET Framework 3.5 (`ASPNET:V3.5`, which runs on CLR 2.0, unsupported by the Datadog .NET tracer), and containers on Windows have no Datadog tracing here: tell the user and stop for that app.
- **Function apps on Windows aren't this file**: they use `functions.md` (the compatibility layer), even on an App Service plan.
- .NET: the CLR profiling API allows only one profiler, so if the app already runs another APM agent (Application Insights profiler, New Relic, Dynatrace), tell the user only one can run and ask before adding the extension.

The app needs these app settings:

| App setting | Value |
|---|---|
| `DD_API_KEY` | from `../common/credentials.md` |
| `DD_SITE` | the verified site |
| `DD_SERVICE` | an existing `DD_SERVICE` if the project has one, otherwise the web app's name |

**The app must be fully stopped while the extension is installed or updated**, or tracing doesn't start. Every setup below except the Datadog CLI (which stops and starts the app itself) leaves that to the user: say so explicitly in your final message, with the commands (`az webapp stop` / `az webapp start -g <rg> -n <app>`), and never run them yourself.

| Tool | Setup | Section |
|---|---|---|
| Terraform `azurerm_windows_web_app` | `DataDog/web-app-datadog/azurerm//modules/windows`, replacing the resource | 1 |
| Bicep / ARM | the app settings plus a `Microsoft.Web/sites/siteextensions` resource | 2 |
| no IaC, or an undocumented tool (default) | `datadog-ci aas instrument` | 3 |
| undocumented tool, when the user prefers it over the CLI | Custom | 4 |

## 1. Terraform: `DataDog/web-app-datadog/azurerm//modules/windows`

Read `app-service-linux.md` section 1 and follow the same procedure (provider check, including `azapi`; objects instead of blocks; keep every argument; `moved` block; references; sensitive variable; validate), with these differences:

- `source = "DataDog/web-app-datadog/azurerm//modules/windows"`, and the resource is `azurerm_windows_web_app`:

  ```hcl
  moved {
    from = azurerm_windows_web_app.<name>
    to   = module.<name>.azurerm_windows_web_app.this
  }
  ```

- The module picks the extension from `site_config.application_stack` (`current_stack`, `dotnet_version`, `java_version`, or `node_version`), so keep `application_stack` as it was. If it's missing, the module errors reading it; if it names no supported runtime, the module's `check` only warns and the extension resource gets no name. Set `current_stack` to the app's runtime.
- **The Windows module's `application_stack` takes only `current_stack`, `dotnet_version`, `java_version`, and `node_version`.** Terraform silently drops anything else, so a **Tomcat** app (`tomcat_version`, `java_embedded_server_enabled`) or one using `dotnet_core_version` would be redeployed without it. Don't migrate those to the module: offer the Datadog CLI or the Bicep/Custom extension setup. Check the other arguments the same way as `app-service-linux.md` section 1 (unsupported `site_config` attributes are dropped too).
- The Datadog inputs are the same as the Linux module's: `datadog_api_key`, `datadog_site`, and `datadog_service` (only to keep an existing `DD_SERVICE` that differs from the app name; by default the module sets `DD_SERVICE` to `name`).
- No `container_config` or `sidecar_image`. Don't set `datadog_env` or `datadog_version`.
- Add `dd_sls_skill = "true"` to `tags`.

## 2. Bicep / ARM: site extension

```bicep
@secure()
param datadogApiKey string

resource webApp 'Microsoft.Web/sites@2025-03-01' = {
  // ... existing properties
  tags: union(existingTags, { dd_sls_skill: 'true' })
  properties: {
    siteConfig: {
      appSettings: [
        // ... existing app settings
        { name: 'DD_API_KEY', value: datadogApiKey }
        { name: 'DD_SITE', value: '<DATADOG_SITE>' }
        { name: 'DD_SERVICE', value: '<SERVICE_NAME>' }
      ]
    }
  }
}

resource datadogExtension 'Microsoft.Web/sites/siteextensions@2025-03-01' = {
  parent: webApp
  name: '<extension name from the table above>'
}
```

- Pick exactly one extension name, for the app's runtime.
- If the template sets app settings in a separate `Microsoft.Web/sites/config` `appsettings` resource, add the settings there and make the extension `dependsOn` it, so it's installed after the settings exist.
- ARM is the same in JSON: `"type": "Microsoft.Web/sites/siteextensions"`, `"name": "[concat(parameters('webAppName'), '/Datadog.AzureAppServices.DotNet')]"`.
- **Validate:** `az bicep build --file <file>`.

## 3. Datadog CLI: `datadog-ci aas instrument`

`datadog-ci` updates a web app that's **already deployed**. On Windows it infers the runtime, installs the matching extension, sets the app settings, and stops and starts the app around the install.

With no IaC defining the app, a code deploy doesn't undo what the CLI adds, and the docs say the command only needs to be run once (again only to change the configuration). Ask the user which they want:

- **A. Add it to the deploy pipeline**, after the deploy step (needed if an IaC tool defines the app; note it stops and starts the app on each run).
- **B. Run it once now**, showing the exact command with `--dry-run` first, and asking for explicit confirmation before the real run. `datadog-ci aas uninstrument -s … -g … -n …` reverts it.

Everything else (the command, the usage tag with `az tag update`, the pinned install, `--no-source-code-integration`, the pipeline step and Windows runners) is the same as [app-service-linux.md section 3](app-service-linux.md#3-datadog-cli-datadog-ci-aas-instrument). On Windows:

- If it can't infer the runtime, add `--windows-runtime dotnet|java|node`.
- Don't pass `--dotnet`, `--musl`, `--sidecar-image`, or `--apm-enabled` (Linux only).
- The install stops and starts the app; tell the user, and in a pipeline step it happens on every run.

## 4. Custom

Add the three app settings, the extension for the runtime (`Microsoft.Web/sites/siteextensions` with the extension name), and the `dd_sls_skill` tag, in the tool's syntax. Tell the user about the stop and start.
