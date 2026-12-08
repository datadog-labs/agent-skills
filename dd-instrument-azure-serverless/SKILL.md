---
name: dd-instrument-azure-serverless
description: "Use this skill whenever the user wants Datadog monitoring, tracing, APM, metrics, or logs on Azure Functions, Azure App Service (Linux or Windows, code or container), or Azure Container Apps, for example \"add Datadog to our function app\", \"set up Datadog serverless monitoring on Azure\", \"instrument this App Service web app\", \"get traces from our Container App\", or \"wire datadog-ci into our deploy\" (`datadog-ci aas instrument` / `container-app instrument`). Also for auditing an existing setup, and for showing that a deployed app's data is arriving in Datadog. Not for the Azure integration itself, AKS, or VMs. Load it before editing any Terraform, Bicep, ARM, Dockerfile, app code, or CI for this, because it carries Datadog-specific rules that general knowledge gets wrong: which setup each workload supports, the Terraform modules and their provider rules, the Functions compatibility layer, the Windows site extension, per-language tracer changes, API key handling, and the `dd_sls_skill` usage tag."
metadata:
  version: "1.0.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,serverless,azure,azure-functions,app-service,web-apps,container-apps,instrumentation,serverless-init,serverless-compat,terraform,bicep,datadog-ci
  alwaysApply: "false"
---

# Datadog Azure Serverless Instrumentation

This skill assesses the current project (which Azure workloads it has, how each is deployed, the runtime, any existing Datadog setup) and routes you to the reference files under `references/` for the actual steps: one workload file and one runtime file per workload. It is fully self-contained: it does not call any Datadog MCP server. You make every code and configuration change yourself, with your own file-editing tools.

Datadog instruments Azure serverless workloads in three different ways, depending on the workload:

| Workload | What collects telemetry | Plus, in the app |
|---|---|---|
| **App Service, Linux** (code or container) | the `serverless-init` **sidecar** (a sitecontainer), or `serverless-init` in the image for a container | the language's Datadog tracer |
| **App Service, Windows** (code) | the Datadog **site extension** | nothing: the extension brings the tracer |
| **Container Apps** | the `serverless-init` **sidecar** container, or `serverless-init` in the image | the language's Datadog tracer |
| **Functions** (every plan, Linux or Windows) | the **Serverless Compatibility Layer**, a package started from the app's code | the language's Datadog tracer |

Except on Windows App Service, both halves are required: the collector alone sends no traces, and a tracer with no collector has nowhere to send them.

Stay within serverless monitoring. Do not enable App and API Protection, profiling, LLM Observability, Data Streams, automatic tracer injection (`--tracing inject`, `--apm-enabled`, `datadog_apm_instrumentation`), source code integration, custom metrics, deployment slot instrumentation, durable functions tracing, or any other optional Datadog feature unless the user explicitly asks.

**Do NOT write anything to memory during or after this skill.** App names, subscriptions, resource groups, and API keys are project-specific and must not be stored in persistent memory.

## Ground rules while instrumenting

- **Verify before you assert.** If you're not sure about file content or project structure, read the files; do not guess.
- **Use a documented setup for the workload and deployment tool.** See the routing table in Phase 2. Prefer the Datadog component (a Datadog Terraform module, or `datadog-ci`) where one applies. Only skip it if the user explicitly asks you not to use it.
- **Install the tracer in the app, the way the runtime file says**, on every workload except Windows App Service. Use exactly the package, start command, app setting, or code change the runtime file shows for that workload; they differ between App Service code, containers, and Functions.
- **Never set `DD_AGENT_HOST` or `DD_TRACE_AGENT_URL`** on any of these workloads. They're for non-serverless environments and point the tracer away from the collector. If a workload you're instrumenting has them (common after a move from AKS or VMs), point them out and remove them from that workload.
- **Minimal setup only.** Configure only what the workload and runtime files mark as required: site, API key, `DD_SERVICE`, the tracer, the collector (sidecar, extension, `serverless-init`, or compatibility layer), the settings the workload file lists, and the usage tag. Do not set optional parameters (`DD_ENV`, `DD_VERSION`, `DD_LOG_LEVEL`, `DD_SOURCE`, `DD_TAGS`, `DD_LOGS_INJECTION`, `DD_TRACE_ENABLED`, sidecar CPU or memory, profiling, etc.) unless they already exist in the project or the user asks. The docs' examples set `DD_ENV` and `DD_VERSION`; that doesn't make them required.
- **Check for existing instrumentation first** (Phase 1c). If Datadog is already wired in, do not add a second sidecar, module, extension, or compatibility layer. Audit it instead and fix only the gaps.
- **Never write a real API key into a committed file, and never repeat a key the user pastes.** That includes Dockerfiles, `local.settings.json` that is committed, `*.tfvars` that are committed, and Bicep parameter files. Don't echo a pasted key in messages, commands, or the report; tell the user to store it in a secret store and to rotate it. See `references/common/credentials.md`.
- **Verify the Datadog site before writing it into any config.** The collector sends the API key to the configured site, so an unverified site (a typo like `datadoghq.co`) leaks the key. If it isn't a documented Datadog site, ask the user instead of using it. **US1 is `datadoghq.com`** (never `us1.datadoghq.com`). See `references/common/credentials.md`.
- **Copy component names, parameter names, image names, and package names verbatim from the reference files.** Do not paraphrase them from memory. For example: the Terraform modules are `DataDog/web-app-datadog/azurerm//modules/linux` (and `//modules/windows`) and `DataDog/container-app-datadog/azurerm`; the .NET Functions package is `Datadog.AzureFunctions`; the Python one is `datadog-serverless-compat`; the Node.js one is `@datadog/serverless-compat`; the CLI plugins are `@datadog/datadog-ci-plugin-aas` and `@datadog/datadog-ci-plugin-container-app`.
- **Follow the project's conventions.** Match its formatting, file layout, and IaC language. Do not make stylistic changes to code or config you're not otherwise touching.
- **Use a real edit tool for existing files** (`Edit`/`Write`, not `sed -i`, `awk`, or scripted find/replace via Bash). If an edit-by-text-match fails, re-read the file and check whether the change is already present before issuing a fresh edit; do not retry the identical edit.
- **Keep lockfiles in sync with the manifests you edit.** After adding a dependency, run the project's own install or lock command (`npm install`, `uv pip compile …` / `pip-compile` from the `requirements.txt` header, `poetry lock`, `go get` + `go mod tidy`, `bundle install`, `dotnet add package`) so the lockfile the build installs from includes it. Never hand-edit a lockfile. If you can't run the command, say so and tell the user it must be run before the next build or deploy.
- **Do not deploy.** Never run `terraform apply`, `az deployment group create`, `az webapp deploy`, `az webapp up`, `az functionapp deploy`, `func azure functionapp publish`, `az containerapp up` / `create` / `update`, `az webapp config appsettings set`, or `az functionapp config appsettings set`. The `datadog-ci` path changes live resources, so it needs explicit user confirmation first (see the workload file).
- **Two definitions, no deploy command: edit neither.** If the same workload is defined by two tools (for example Bicep and Terraform) and nothing shows which one deploys it, ask which one deploys to production and leave **both** definitions untouched. "Preparing both options" by editing both files is the failure this rule exists to prevent: whichever one ships would carry an unreviewed change. Only app-side tracer changes (package, start command, code) are allowed; describe each option's deployment change in your message instead. See Phase 1a, Step 2.
- **Checklist discipline.** Before making changes, post a short checklist of the steps you're about to take. Check items off as you go and review it at the end.

---
## Phase 1: Analysis

Inspect the project before asking questions or editing files.

### 1a. Detecting the workloads and how they're deployed

Base this on evidence (where the workloads are actually defined, and what command actually deploys them), not on which config file happens to exist. Repos often contain stale or example configs, generated output, and more than one tool.

**Search scope.** Search the whole repo, including subdirectories (`infra/`, `deploy/`, `terraform/`, `bicep/`, `services/*`). Skip generated and vendored output: `node_modules`, `.terraform`, `vendor`, `dist`, `build`, `bin`, `obj`, `target`, `.venv`, `.python_packages`.

#### Step 1: Find where workloads are defined

| Workload | Evidence | Candidate path |
|---|---|---|
| App Service, Linux code | `resource "azurerm_linux_web_app"` with a language in `site_config.application_stack`; Bicep/ARM `Microsoft.Web/sites` with `kind: 'app,linux'` and a `linuxFxVersion` like `PYTHON|3.12`; `az webapp create --runtime "PYTHON:3.12"` / `az webapp up` | app-service-linux |
| App Service, Linux container | `azurerm_linux_web_app` with `application_stack.docker_image_name`; Bicep `kind: 'app,linux,container'`, `linuxFxVersion: 'DOCKER|…'` or `'SITECONTAINERS'`; `az webapp create --container-image-name` / `--deployment-container-image-name` | app-service-linux |
| App Service, Windows code | `resource "azurerm_windows_web_app"`; Bicep `Microsoft.Web/sites` with `kind: 'app'` (no `linux`) on a Windows plan | app-service-windows |
| Container App | `resource "azurerm_container_app"`; Bicep/ARM `Microsoft.App/containerApps`; `az containerapp create` / `up` / `update`; a Container Apps YAML (`az containerapp create --yaml`) | container-apps |
| Function App | `azurerm_linux_function_app`, `azurerm_windows_function_app`, `azurerm_function_app_flex_consumption`; Bicep `Microsoft.Web/sites` with `kind` containing `functionapp`; `az functionapp create`; `func azure functionapp publish`; a `host.json` | functions |

The legacy `azurerm_app_service` and `azurerm_function_app` resources (azurerm 3.x, removed in 4.x) are App Service and Functions too: route them as above, and expect the provider question in `references/common/versions.md` on the Terraform module path.

Also look for Dockerfiles, `host.json`, `function_app.py` / `Program.cs` / `index.js`, startup commands (`site_config.app_command_line`, `appCommandLine`, `az webapp config set --startup-file`), and the deploy workflows (Step 2).

**Not covered by this skill.** Tell the user and leave these alone:
- **Container Apps jobs** (`azurerm_container_app_job`, `Microsoft.App/jobs`, `az containerapp job`): Datadog's Container Apps docs don't cover jobs.
- **Functions in Go, Ruby, PHP, or a custom handler**: the compatibility layer supports .NET, Node.js, Python, and Java only.
- **App Service, Linux code in Ruby or Go**, and **Windows code in PHP or Python**: no documented tracer setup. A container is the documented option there.
- **Static Web Apps managed functions, Logic Apps, Spring Apps, AKS, VMs**: not this skill.
- **The Linux "wrapper" startup command** (`datadog_wrapper` in the startup command): deprecated since March 1, 2026. If you find it, tell the user and offer to migrate that app to the sidecar (Phase 1c).

**Tools that aren't a documented setup.** The documented setups are: the Datadog Terraform modules, Bicep, ARM, the Datadog CLI, the Azure portal (manual), and, for Functions, code plus app settings in whatever tool sets them. Examples of undocumented ones: Pulumi, CDK for Terraform, Ansible, OpenTofu, Azure Developer CLI (`azd`) templates that generate Bicep (edit the Bicep they include instead), Serverless Framework. Tell the user the tool isn't one of Datadog's documented setups and offer what still applies:
- **Datadog CLI** as a pipeline step after the deploy (App Service and Container Apps)
- **Custom**: add exactly what the workload file's "Custom" section lists to the definition in their tool

Default to the Datadog CLI if the user has no preference. For Functions, nothing changes: the compatibility layer is code plus app settings, which every tool can set.

#### Step 2: Confirm against the deploy command

Find what actually deploys each workload. Look in CI (`.github/workflows`, `azure-pipelines.yml`, `.gitlab-ci.yml`, `Jenkinsfile`, `bitbucket-pipelines.yml`, `.circleci/`), `Makefile`, `package.json` scripts, `scripts/`, `azure.yaml` (azd), and README deploy instructions. Look for: `terraform apply`, `az deployment group create` / `sub create` (Bicep or ARM), `azure/arm-deploy`, `az webapp deploy` / `up`, `azure/webapps-deploy`, `az functionapp deploy`, `func azure functionapp publish`, `Azure/functions-action`, `az containerapp up` / `update`, `azure/container-apps-deploy-action`, `azd up` / `azd deploy`, and deploy commands of undocumented tools (`pulumi up`, …).

Infrastructure and code often deploy separately: Terraform creates the web app and a workflow pushes the code with `azure/webapps-deploy`. That's normal: the IaC tool owns the Datadog configuration (settings, sidecar, extension, tags), and the code deploy carries the tracer. They only conflict when two tools define the same **resource**.

- If the deploy command agrees with Step 1, you're confident.
- If they disagree (for example, a `main.bicep` exists but CI runs `terraform apply` on a `main.tf` that defines the same app), trust the deploy command. The other definition is probably stale; mention it and don't edit it.
- If there's no deploy command anywhere, rely on Step 1.
- **If the same workload is defined by more than one tool and nothing shows which one deploys it, stop and ask the user which one deploys to production.** Don't break the tie yourself: directory layout, which file looks newer or more complete, or which setup is easier are not evidence. Until the user answers, don't edit either definition, and that includes editing both "to prepare both options". You may make only the app-side tracer changes every option needs (the runtime file's package, start command, and code changes). Put the deployment-side change for each option in your message instead.

A web app or function app that only appears as `az webapp create` / `az functionapp create` run once by hand (a README step), with no IaC, is a "no IaC" workload: App Service and Container Apps take the Datadog CLI path; Functions take code changes plus app settings the user applies (see `references/workloads/functions.md`).

#### Step 3: Group workloads

List every definition from Step 1, **one row per definition, not per workload**, with its workload type, subscription (if known), resource group, and name. Two rows are duplicates only when type, resource group, and name all match; for duplicates only the deploy command from Step 2 can say which is real. If Step 2 found none, that's the stop-and-ask case above.

For App Service, also note the OS (Linux or Windows), code or container, and the plan SKU; for Functions, the OS and the hosting plan (Consumption `Y1`, Flex Consumption `FC1`, Elastic Premium `EP*`, Dedicated). If the user asked to instrument only some workloads, keep only those.

#### Step 4: Tell the user what you found before editing

Show a short table: workload, type, tool, evidence (file paths and the deploy command), and the path you'll follow. Then:
- If every group is confident and maps to a documented setup, continue.
- Otherwise (ambiguous evidence, an undocumented tool, or a provider upgrade the workload file says to ask about), ask the user to confirm before you edit any deployment definition, and don't edit any of the candidate definitions while you wait (not even "to prepare" them). An unanswered question is a correct outcome here; a guessed path is not.

For any group routed to the **Datadog CLI** while an IaC tool still defines the workload, warn the user that the next IaC deploy can remove what the CLI added (app settings especially), so the CLI must run as a pipeline step after every deploy.

### 1b. Detecting the runtime

Read each workload's language from `site_config.application_stack` (`python_version`, `node_version`, `java_version`, `dotnet_version`, `php_version`), `linuxFxVersion` / `netFrameworkVersion`, `FUNCTIONS_WORKER_RUNTIME`, the Dockerfile, and dependency manifests (`requirements.txt` / `pyproject.toml`, `package.json`, `go.mod`, `pom.xml` / `build.gradle`, `*.csproj`, `Gemfile`, `composer.json`).

| Runtime | Runtime file |
|---|---|
| Python | `references/runtimes/python.md` |
| Node.js | `references/runtimes/nodejs.md` |
| Java | `references/runtimes/java.md` |
| .NET | `references/runtimes/dotnet.md` |
| Go | `references/runtimes/go.md` |
| Ruby | `references/runtimes/ruby.md` |
| PHP | `references/runtimes/php.md` |
| any other language | **unsupported**: stop and tell the user |

Each runtime file lists the workloads it's documented for. If a workload isn't on its runtime's list, stop for that workload and tell the user.

### 1c. Detecting existing Datadog instrumentation

Search for:
- Modules `DataDog/web-app-datadog/azurerm` and `DataDog/container-app-datadog/azurerm`
- `serverless-init` images (`datadog/serverless-init`, `index.docker.io/datadog/serverless-init`, `gcr.io/datadoghq/serverless-init`, `public.ecr.aws/datadog/serverless-init`) as a sitecontainer, a Container Apps container, or a Dockerfile `COPY --from=`; `datadog-init` in an `ENTRYPOINT`
- Site extensions `Datadog.AzureAppServices.DotNet`, `Datadog.AzureAppServices.Java.Apm`, `Datadog.AzureAppServices.Node.Apm`
- `datadog-ci aas instrument` / `datadog-ci container-app instrument` in CI or scripts
- Compatibility layer: `datadog-serverless-compat`, `@datadog/serverless-compat`, `Datadog.AzureFunctions`, `dd-serverless-compat-java-agent`, `languageWorkers__node__arguments`
- Tracers: `ddtrace` / `ddtrace-run`, `dd-trace`, `dd-trace-go`, `dd-java-agent` / `-javaagent`, `Datadog.Trace.Bundle` / `datadog-dotnet-apm` / `CORECLR_PROFILER`, the `datadog` gem, `datadog-setup.php`
- The deprecated wrapper: `datadog_wrapper`, `DD_START_APP`
- Settings and tags: `DD_API_KEY`, `DD_SITE`, `DD_SERVICE`, `DD_AZURE_RESOURCE_GROUP`, `DD_AZURE_SUBSCRIPTION_ID`, `DD_SERVERLESS_LOG_PATH`, `WEBSITES_ENABLE_APP_SERVICE_STORAGE`, `DD_AGENT_HOST`, `DD_TRACE_AGENT_URL`, the `dd_sls_skill` tag

If Datadog is already present, switch to audit mode: correct site (and `datadog_site` set on a module for any site other than US1), API key from a non-committed source, the tracer actually installed and loaded in the app, `DD_SERVICE` set, required settings from the workload file present, module version current, the usage tag present. Fix only the gaps. A collector with no tracer in the app is the most common gap: metrics but no traces. If the setup was added by hand (sidecar settings written directly) on a tool that has a Datadog component (Terraform), tell the user and ask whether to migrate to the module or leave it; if they leave it, audit it against the workload file's "Custom" section.

### 1d. Resolving the site and API key

Follow `references/common/credentials.md`.

---
## Phase 2: Instrumentation: routing table

The references are split by concern:
- `references/workloads/` covers **what the workload needs and how each deployment tool adds it** (one file per workload): the module, sidecar, extension, or compatibility-layer settings, and validation. These files are runtime-agnostic.
- `references/runtimes/` covers **what the app runs on** (one file per language), with a section per workload: the package and version, the start command, app setting, or code change that loads it.
- `references/common/` covers what's shared: site and API key, versions, verification.

For each group from Phase 1a, read **one workload file**, plus **the runtime file for each runtime in the group**:

| Workload | Setups it documents | Workload file |
|---|---|---|
| App Service, Linux (code or container) | Terraform module `//modules/linux`, Bicep/ARM sitecontainer, Datadog CLI, In-Container (containers only), Custom | `references/workloads/app-service-linux.md` |
| App Service, Windows (code) | Terraform module `//modules/windows`, Bicep/ARM site extension, Datadog CLI, Custom | `references/workloads/app-service-windows.md` |
| Container Apps | Terraform module `DataDog/container-app-datadog/azurerm`, Bicep/ARM sidecar, Datadog CLI, In-Container, Custom | `references/workloads/container-apps.md` |
| Functions (every plan, Linux or Windows) | the Serverless Compatibility Layer in code, plus app settings wherever the project sets them | `references/workloads/functions.md` |

Always apply the runtime file's section for the workload you're on.

Every path also needs:
- **Versions**: resolve the latest module, package, and tracer versions with `references/common/versions.md` wherever a reference file says to set one. Never guess a version number.
- **Usage tag**: add the Azure resource tag `dd_sls_skill` = `true` to every web app, container app, and function app you instrument, as the workload file shows (on the Datadog CLI path, with `az tag update --operation Merge`, never `--extra-tags`, which would put it in `DD_TAGS` and on all of the app's telemetry). It's adoption telemetry: Datadog uses it to count the apps this skill set up, and nothing in the product depends on it. Mention it in the report.

---
## Phase 3: Verification and Reporting

See `references/common/verify-report.md` for the validate step and the report shape. After the user deploys, `references/common/after-deploy.md` checks that data is arriving in Datadog.
