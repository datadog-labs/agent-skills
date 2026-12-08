---
name: dd-instrument-cloud-run
description: Use this skill whenever the user wants Datadog monitoring, tracing, APM, metrics, or logs on Google Cloud Run services, functions, or jobs, for example "add Datadog to our Cloud Run service", "set up Datadog serverless monitoring on GCP", "instrument this Cloud Run app", "get traces from our Cloud Run functions", "add the Datadog serverless-init sidecar", or "wire datadog-ci into our deploy" (`datadog-ci cloud-run instrument`, not deployment tracking). Also for auditing an existing setup, and for showing that a deployed workload's data is arriving in Datadog. Load it before editing any Terraform, service YAML, Dockerfile, or CI for this, because it carries Datadog-specific rules that general knowledge gets wrong, such as which setup to use for Terraform, YAML deploys, gcloud or source deploys, functions, and jobs, Terraform module and Google provider version rules, the per-language tracer changes the app image needs, API key handling with Secret Manager, and the `dd_sls_skill` usage label.
metadata:
  version: "1.0.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,serverless,gcp,google-cloud,cloud-run,cloud-run-functions,cloud-run-jobs,instrumentation,serverless-init,terraform,datadog-ci
  alwaysApply: "false"
---

# Datadog Google Cloud Run Instrumentation

This skill assesses the current project (workload type, deployment tool, runtime, existing Datadog setup) and routes you to the right reference files under `references/` for the actual setup steps: one for the setup type and one for each runtime. It is fully self-contained — it does not call any Datadog MCP server. All code and configuration changes are made by you, directly, using your own file-editing tools.

Datadog instruments Cloud Run with **`serverless-init`**, a build of the Datadog Agent for serverless containers, plus the **Datadog tracer for the app's language**, which goes into the app itself. Both halves are required: `serverless-init` alone sends no traces, and a tracer with no `serverless-init` has nowhere to send them.

Stay within Cloud Run serverless monitoring scope. Do not enable App and API Protection, LLM Observability, Data Streams Monitoring, profiling, automatic tracer injection, source code integration changes, or any other optional Datadog feature unless the user explicitly asks.

**Do NOT write anything to memory during or after this skill.** Service names, GCP projects, regions, and API keys are project-specific and must not be stored in persistent memory.

## Ground rules while instrumenting

- **Verify before you assert.** If you're not sure about file content or project structure, read the files — do not guess.
- **Use the documented setup type for the deployment tool.** See the routing table in Phase 2. Prefer the Datadog component (the Terraform module or `datadog-ci`) where one applies. Only skip it if the user explicitly asks you not to use it.
- **Install the tracer in the app, the way the runtime file says.** Every Cloud Run setup type needs the language's Datadog tracer in the app image or function source (`ddtrace`, `dd-trace`, `dd-trace-go`, the Java agent, the .NET tracer, the `datadog` gem, the PHP extension). This is the opposite of Lambda: there are no layers here. Use exactly the package, start command, and environment variable the runtime file shows.
- **Never set `DD_AGENT_HOST` or `DD_TRACE_AGENT_URL`** on Cloud Run. They're for non-serverless environments only, and they point the tracer away from `serverless-init`. If a workload you're instrumenting has them (common after a move from GKE), point them out to the user and remove them from that workload.
- **Minimal setup only.** Configure only what the reference files mark as required: site, API key, `DD_SERVICE`, the `service` label, the tracer, `serverless-init`, the documented log wiring, and the usage label. Do not set optional parameters (`DD_ENV`, `DD_VERSION`, `DD_LOG_LEVEL`, `DD_SOURCE`, `DD_TAGS`, sidecar CPU or memory, profiling, etc.) unless they already exist in the project or the user asks.
- **Check for existing instrumentation first.** If Datadog is already wired in (see Phase 1c), do not add a second sidecar, module, or `datadog-init`. Audit it instead: correct site, API key from a non-committed source, tracer actually installed and started in the app, `service` label and usage label present, module version current. Fix only the gaps.
- **Never write a real API key into a committed file, and never repeat a key the user pastes.** That includes Dockerfiles, which bake the key into every image layer. Don't echo a pasted key back in messages, commands, or the report; tell the user to store it in a secret store and to rotate it. See `references/common/credentials.md`.
- **Verify the Datadog site before writing it into any config.** `serverless-init` sends the API key to the configured site, so an unverified site (a typo like `datadoghq.co`) leaks the key at runtime. If it isn't a documented Datadog site, ask the user instead of using it. When the user names a region, convert it with the rule in the credentials reference: **US1 is `datadoghq.com`** (never `us1.datadoghq.com`), EU is `datadoghq.eu`, others are `<region>.datadoghq.com`. See `references/common/credentials.md`.
- **Check label values before writing them.** GCP label values may contain only lowercase letters, digits, `_`, and `-`, up to 63 characters. The `service` label must match `DD_SERVICE`, so if the service name you'd use doesn't fit (for example `checkout.api` or `CheckoutAPI`), the deploy fails. Don't write an invalid label and don't silently rename the service: ask the user for a compatible name, and use it for both `DD_SERVICE` and the label. This applies on every path that sets the `service` label, including the Terraform module (`datadog_service`) and `datadog-ci` (`DD_SERVICE`).
- **Copy component names, parameter names, image names, and package names verbatim from the reference files.** Do not paraphrase them from memory (e.g. the Terraform module source is `DataDog/cloud-run-datadog/google`; the image is `gcr.io/datadoghq/serverless-init`; the CLI plugin is `@datadog/datadog-ci-plugin-cloud-run`, and it reads the key from `DD_API_KEY`, not `DATADOG_API_KEY`).
- **Follow the project's conventions.** Match its formatting, file layout, and IaC language. Do not make stylistic changes to code or config you're not otherwise touching.
- **Use a real edit tool for existing files** (`Edit`/`Write`, not `sed -i`, `awk`, or scripted find/replace via Bash). If an edit-by-text-match fails, re-read the file and check whether the change is already present before issuing a fresh edit — do not retry the identical edit.
- **Keep lockfiles in sync with the manifests you edit.** After adding a tracer dependency, run the project's own install or lock command (`npm install`, `uv pip compile …` / `pip-compile` from the `requirements.txt` header, `poetry lock`, `go get` + `go mod tidy`, `bundle install`, `dotnet add package`) so the lockfile the image actually installs from includes it. Never hand-edit a lockfile. If you can't run the command, say so and tell the user it must be run before the next build: an image built from the old lockfile won't contain the tracer, and a start command like `ddtrace-run` then fails at startup.
- **Do not deploy.** Never run `gcloud run deploy`, `gcloud run services replace`, `gcloud run jobs deploy`, `gcloud functions deploy`, or `terraform apply`. The `datadog-ci` path changes live services, so it needs explicit user confirmation first (see `references/iac/datadog-ci.md`).
- **Checklist discipline.** Before making changes, post a short checklist of the steps you're about to take. Check items off as you go and review it at the end.

---
## Phase 1: Analysis

Inspect the project before asking questions or editing files.

### 1a. Detecting the workloads and how they're deployed

Base this on evidence — where the workloads are actually defined, and what command actually deploys them — not on which config file happens to exist. Repos often contain stale or example configs, generated output, and more than one tool.

**Only route to the setup types documented at `https://docs.datadoghq.com/serverless/google_cloud_run/`**: for containers (services), the sidecar via the Datadog CLI, Terraform, YAML Deploy, or Other, and In-Container; for functions, the sidecar via the Datadog CLI, Terraform, or Other; for jobs, In-Container. 1st gen functions have their own page, which this skill doesn't perform. Never invent a setup for a tool that isn't on that list.

**Search scope.** Search the whole repo, including subdirectories (monorepos often keep IaC under `infra/`, `deploy/`, `terraform/`, `services/*`). Skip generated and vendored output: `node_modules`, `.terraform`, `vendor`, `dist`, `build`, `target`, `.venv`.

#### Step 1 — Find where Cloud Run workloads are defined

| Workload | Evidence (definitions, not just a config file) | Candidate path |
|---|---|---|
| Service (container) | `resource "google_cloud_run_v2_service"` in `*.tf` (follow local `module` sources) | terraform |
| Service (container) | a Knative service manifest (`apiVersion: serving.knative.dev/v1`, `kind: Service`) | yaml |
| Service (container) | `gcloud run deploy <name>` with `--image` or `--source`, and no manifest or Terraform for it | datadog-ci (or in-container, see below) |
| Function (2nd gen) | `google_cloud_run_v2_service` with a `build_config` block | terraform |
| Function (2nd gen) | `gcloud functions deploy ... --gen2`, `gcloud run deploy ... --function`, or `resource "google_cloudfunctions2_function"` | datadog-ci |
| Job | `resource "google_cloud_run_v2_job"`, `gcloud run jobs deploy` / `create`, or a manifest with `apiVersion: run.googleapis.com/v1`, `kind: Job` | in-container |
| Function (1st gen) | `resource "google_cloudfunctions_function"`, or `gcloud functions deploy` with `--no-gen2` | **not performed**, see below |

Also look for CI that deploys these (Step 2), Dockerfiles, `Procfile`s, and `cloudbuild.yaml`.

**Services: sidecar or in-container.** The docs offer both. Use the sidecar (the path in the table) by default. Use **in-container** instead when the user asks for a single container, lower cost, or no sidecar, or when it's a job. In-container needs a Dockerfile the project builds; a `--source` deploy without a Dockerfile can only use the sidecar.

**`gcloud functions deploy` with neither `--gen2` nor `--no-gen2`** doesn't tell you the generation on its own: an existing 1st gen function stays 1st gen, and the gcloud `functions/gen2` property changes the default. Look for other evidence (a README, the function's history in CI, a `gcloud config set functions/gen2` step, 2nd gen-only flags such as `--concurrency` or `--cpu`). If there's none, ask the user which generation it is before editing; the Datadog CLI fails against a 1st gen function because there's no Cloud Run service behind it.

**1st gen functions** use a different mechanism (the Serverless Compatibility Layer, with logs through the Dataflow method). Leave them out, tell the user, and point them to `https://docs.datadoghq.com/serverless/google_cloud_run/functions_1st_gen/`, which also recommends migrating to 2nd gen.

**Tools that aren't a documented setup type.** Examples: Pulumi, CDK for Terraform, Config Connector, Crossplane, the v1 `google_cloud_run_service` Terraform resource, Terraform services created inside a registry module (e.g. `GoogleCloudPlatform/cloud-run/google`), OpenTofu, Serverless Framework, Firebase. Tell the user their tool isn't one of Datadog's documented setup types and offer the two documented options that still apply:
- **Datadog CLI** as a step in the deploy pipeline, after the deploy → path datadog-ci, option A
- **Custom** (the docs' "Other" tab): add the `serverless-init` sidecar, shared volume, and environment variables to the service definition in their tool → path custom

Default to the Datadog CLI if the user has no preference. Don't build anything tool-specific beyond what the Custom reference describes. For a job in such a tool, offer in-container only.

#### Step 2 — Confirm against the deploy command

Find what actually deploys the workloads. Look in CI workflows (`.github/workflows`, `.gitlab-ci.yml`, `cloudbuild.yaml` / `cloudbuild.yml`, `clouddeploy.yaml`, `skaffold.yaml`, `Jenkinsfile`, `bitbucket-pipelines.yml`, `.circleci/`), `Makefile`, `package.json` scripts, `scripts/`, and `README` deploy instructions. Look for: `terraform apply`, `gcloud run services replace`, `gcloud run deploy`, `gcloud run jobs deploy`, `gcloud functions deploy`, `gcloud deploy releases create` (Cloud Deploy renders service YAML, so it's the yaml path), and deploy commands of the undocumented tools above (`pulumi up`, `cdktf deploy`, …).

- If the deploy command agrees with Step 1, you're confident.
- If they disagree (for example, a `service.yaml` exists but CI runs `terraform apply`), trust the deploy command. The other config is probably stale; mention it to the user and don't edit it.
- If there's no deploy command anywhere, rely on Step 1.
- **If the same workload is defined by more than one tool and nothing shows which one deploys it, stop and ask the user which one deploys to production.** Don't break the tie yourself: directory layout (an `infra/` folder), which file looks newer or more complete, or which setup is easier are not evidence. Editing the wrong definition leaves production uninstrumented while looking done. Until the user answers, don't edit either definition, and that includes editing both "to prepare both options": whichever one actually deploys would then ship an unreviewed change, and the other is left half-migrated. You may make only the app-side tracer changes that every option needs (the runtime file's package, start command, and Dockerfile changes). Put the deployment-side change for each option in your message instead (a short snippet per option), so the user can pick one and you can apply it.

#### Step 3 — Group workloads by path

Make a list of every Cloud Run definition you found in Step 1, **one row per definition, not per workload**, with its workload type, GCP project, region, and name (`metadata.name` in a manifest, `name` on the Terraform resource, the workload name in the `gcloud` command). Resolve project and region from the definition, provider settings, and deploy command; if they remain unknown, ask before deciding that definitions are duplicates. Two rows are duplicate definitions only when their workload type, project, region, and name all match. For those duplicates, only the deploy command from Step 2 can say which definition is real. If Step 2 found none, that's the stop-and-ask case above; don't drop one of the rows to make the list look clean.

Then note each workload's type (service, function, job) and the path for it. If they're split across tools, each group follows its own path in Phase 2. If the user asked to instrument only some workloads, keep only those.

#### Step 4 — Tell the user what you found before editing

Show a short table: workload, type, tool, evidence (file paths and the deploy command), and the path you'll follow. List every definition from Step 3, including duplicates and stale ones, with what you decided for each. Then:
- If every group is confident (Step 1 and Step 2 agree) and maps to a documented setup type, continue.
- Otherwise (ambiguous evidence, or an undocumented tool), ask the user to confirm the path before you edit any deployment definition. This holds even when you'd otherwise finish the task in one go: an unanswered question is a correct outcome here, a guessed path is not.

For any group routed to **datadog-ci** while some tool still deploys the workload (`gcloud run deploy`, `gcloud functions deploy`, Terraform), warn the user that the next deploy may remove the sidecar. In that case datadog-ci must run as a pipeline step after every deploy (option A in `references/iac/datadog-ci.md`).

### 1b. Detecting the runtime

Read each workload's language from its Dockerfile (base image, start command), `Procfile`, function `--runtime` flag or `build_config`, and dependency manifests (`requirements.txt` / `pyproject.toml`, `package.json`, `go.mod`, `pom.xml` / `build.gradle`, `*.csproj`, `Gemfile`, `composer.json`).

| Runtime | Detect | Runtime file |
|---|---|---|
| Python | `requirements.txt`, `pyproject.toml`, `python` base image, `--runtime python3xx` | `references/runtimes/python.md` |
| Node.js | `package.json`, `node` base image, `--runtime nodejsXX` | `references/runtimes/nodejs.md` |
| Go | `go.mod`, `golang` build image, `--runtime goXXX` | `references/runtimes/go.md` |
| Java | `pom.xml`, `build.gradle`, JDK/JRE base image, `--runtime javaXX` | `references/runtimes/java.md` |
| .NET | `*.csproj`, `mcr.microsoft.com/dotnet` base image, `--runtime dotnetX` | `references/runtimes/dotnet.md` |
| Ruby | `Gemfile`, `ruby` base image, `--runtime rubyXX` | `references/runtimes/ruby.md` |
| PHP | `composer.json`, `php` base image | `references/runtimes/php.md` |
| any other language | — | **unsupported**: stop and tell the user Datadog has no Cloud Run tracer for it |

Each runtime file lists the workload types documented for it (for example, PHP is documented for services and jobs but not functions). If a workload's type isn't on its runtime's list, stop for that workload and tell the user.

### 1c. Detecting existing Datadog instrumentation

Search for:
- `DataDog/cloud-run-datadog/google` module
- `serverless-init` images (`gcr.io/datadoghq/serverless-init`, `datadog/serverless-init`, `public.ecr.aws/datadog/serverless-init`) as a sidecar container or in a Dockerfile `COPY --from=`
- `datadog-init` in a Dockerfile `ENTRYPOINT` / `CMD`
- `datadog-ci cloud-run instrument` in CI files, scripts, or `package.json`
- Tracers: `ddtrace` / `ddtrace-run`, `dd-trace` / `dd-trace/init`, `dd-trace-go`, `dd-java-agent` / `-javaagent`, `datadog-dotnet-apm` / `Datadog.Trace`, the `datadog` gem, `datadog-setup.php`
- Environment and labels: `DD_API_KEY`, `DD_SITE`, `DD_SERVICE`, `DD_SERVERLESS_LOG_PATH`, `DD_AGENT_HOST`, `DD_TRACE_AGENT_URL`, the `dd_sls_skill` label

If Datadog is already present, switch to audit mode (see Ground rules). A sidecar with no tracer in the app is a common gap: it sends metrics but no traces. If a sidecar was added by hand (the docs' Other setup type) on a tool that has a Datadog component (Terraform), tell the user and ask whether to migrate to the component or leave it as is. If they leave it, audit it against `references/iac/custom.md`.

### 1d. Resolving the site and API key

Follow `references/common/credentials.md`.

---
## Phase 2: Instrumentation — routing table

The references are split by concern. Don't mix them up:
- `references/iac/` covers **how the workload is deployed and where `serverless-init` goes** (one file per setup type): the component, environment variables, labels, and validation. These files are runtime-agnostic.
- `references/runtimes/` covers **what the app runs on** (one file per language): the tracer package and version, the start command or environment variable that loads it, and code changes. These apply on every setup type.
- `references/common/` covers what's shared: site and API key, version lookup, verification.

For each group of workloads from Phase 1a, read **one setup-type file**, plus **the runtime file for each runtime in the group**:

| Path | What it adds | Setup-type file |
|---|---|---|
| terraform | `DataDog/cloud-run-datadog/google` module (sidecar) in place of `google_cloud_run_v2_service` | `references/iac/terraform.md` |
| yaml | `serverless-init` sidecar, shared volume, and env vars in the Knative service manifest | `references/iac/yaml.md` |
| datadog-ci | `datadog-ci cloud-run instrument` (sidecar), after the deploy | `references/iac/datadog-ci.md` |
| in-container | `serverless-init` as the Dockerfile entrypoint, plus env vars where the workload is deployed | `references/iac/in-container.md` |
| custom | the sidecar added by hand in a tool that isn't a documented setup type | `references/iac/custom.md` |

Always apply the runtime file's tracer setup for the setup type you're on (sidecar or in-container) and its "Code changes" section.

Every path also needs:
- **Versions**: resolve the latest tracer, module, and image versions with `references/common/versions.md` wherever a reference file says to set one. Never guess a version number.
- **Usage label**: add the label `dd_sls_skill` = `true` to every service, function, and job you instrument, as shown in the setup-type file (on the datadog-ci path, a `gcloud run services update --update-labels dd_sls_skill=true` step, never `--extra-tags`, which writes `DD_TAGS` and puts the tag on all of the service's telemetry). It's adoption telemetry: Datadog uses it to count the workloads this skill set up, and nothing in the product depends on it. Mention it in the report.

---
## Phase 3: Verification and Reporting

See `references/common/verify-report.md` for the validate step and the report shape. After the user deploys, `references/common/after-deploy.md` checks that data is arriving in Datadog.
