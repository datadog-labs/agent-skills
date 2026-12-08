# Verification and reporting

## Verify

Run the validate step from the workload file you followed:

| Setup | Validate with |
|---|---|
| Terraform | `terraform init -backend=false` (needed after adding a module), then `terraform validate` |
| Bicep | `az bicep build --file <file>` (compiles locally, deploys nothing); never `az deployment group create` |
| ARM | parse the template as JSON; `az deployment group validate` only if the user asks, since it calls Azure |
| Datadog CLI | CI file lint (e.g. `actionlint`), or for a one-off run the `--dry-run` and describe checks in the workload file |
| In-Container | `docker build` of the changed Dockerfile (local only, never push) |
| Functions | the project's own build (`dotnet build`, `npm run build`, `mvn package`, `python -m py_compile function_app.py`), plus the IaC validation above for the app settings |
| Custom | the tool's own non-deploying validation (`pulumi preview` is fine; never `pulumi up`) |

Plus any validation the runtime file lists (for example `go build ./...`).

Fix any critical errors and re-run until it passes. If a step can't run (tool not installed, no Docker daemon, missing credentials), say so in the report. Do not claim it passed.

Then confirm, for every workload you instrumented:
- the collector covers it: the module wraps it, the `datadog-sidecar` sitecontainer or container is defined, the site extension resource is defined, the `datadog-ci` step names it, its Dockerfile's entrypoint is `datadog-init`, or (Functions) the compatibility layer is installed and started as the runtime file says
- the tracer is installed and loaded as the runtime file says for this workload (not needed on Windows App Service)
- `DD_SITE` is set (on a module, `datadog_site` is set for any site other than US1) and was verified
- `DD_API_KEY` comes from a non-committed source
- `DD_SERVICE` is set (the modules set it from `datadog_service`, or from the app name)
- the settings the workload file requires are present (for example `WEBSITES_ENABLE_APP_SERVICE_STORAGE`, `DD_AZURE_SUBSCRIPTION_ID` / `DD_AZURE_RESOURCE_GROUP`, `DD_AZURE_RESOURCE_GROUP` on Flex Consumption)
- the `dd_sls_skill` Azure resource tag is present (on the Datadog CLI path, the `az tag update` step or the command you gave the user)
- no `DD_AGENT_HOST` or `DD_TRACE_AGENT_URL` remains
- any versions you set are the ones you resolved, not guessed
- Terraform module only: a search of every `*.tf` file for the old resource address (`azurerm_linux_web_app.<name>`, `azurerm_windows_web_app.<name>`, `azurerm_container_app.<name>`) finds nothing but the `moved` block's `from` line

Never claim data is flowing to Datadog. Nothing is sent until the user deploys (or runs `datadog-ci`) and the workload receives traffic.

## Tell the user

1. What changed, file by file, including the `dd_sls_skill` resource tag you added to each app and what it's for: it lets Datadog count the apps this skill set up. Nothing in Datadog depends on it, so they can remove it.
2. What they still need to do:
   - provide the API key (the variable, parameter, secret, or CI secret name you used), or replace any `<DATADOG_API_KEY>` placeholder. They can create a key at `<app URL>/organization-settings/api-keys`.
   - Windows App Service only: stop the app before deploying the extension and start it again afterwards (the extension doesn't load otherwise).
   - Datadog CLI only: the CI identity must be signed in to Azure (`azure/login`) with rights to update the app (it normally has them if it deploys the app).
   - Container Apps sidecar only: logs reach Datadog only if the app writes them to a file under the shared volume path (stdout isn't collected by the sidecar); say whether the app does.
   - set up the Datadog Azure integration, if they haven't, so platform metrics and logs are collected too (the docs list it as the first step).
   - rebuild and redeploy the app code (and the image, if the Dockerfile changed), deploy the infrastructure as usual, then send traffic.
3. Where to look once data arrives: the Serverless view at `<app URL>/serverless`, and traces at `<app URL>/apm/traces`.
4. An offer to show them the data arriving in Datadog once they've deployed and sent traffic. When they take it, follow `after-deploy.md`.

## Report

```json
{
  "success": boolean,
  "groups": [
    {
      "workloadType": "app-service-linux-code | app-service-linux-container | app-service-windows | container-app | function-app",
      "tool": "the tool that deploys these workloads, e.g. terraform, bicep, arm, az-cli, github-actions, azd, pulumi, none",
      "setupType": "Terraform | Bicep | ARM | Datadog CLI | In-Container | Compatibility Layer | Custom",
      "evidence": ["infra/main.tf", ".github/workflows/deploy.yml: terraform apply"],
      "workloads": ["app-name"]
    }
  ],
  "runtimes": ["python", "nodejs"],
  "message": "Human-friendly summary of what happened and what the user still needs to do"
}
```
