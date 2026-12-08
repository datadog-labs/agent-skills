---
name: dd-instrument-lambda
description: Use this skill whenever the user wants Datadog monitoring, tracing, metrics, or logs on AWS Lambda functions or a serverless app on AWS, for example "add Datadog to our Lambda", "set up Datadog serverless monitoring", "instrument these Lambdas", "monitor my functions in Datadog", or "add the Datadog Lambda extension", including adding it to a deploy workflow, checking an existing Datadog Lambda setup, or showing that a deployed function's data is arriving in Datadog ("is my Lambda data showing up?"). Load it before editing any IaC or CI for this, even if the change looks simple, because it carries Datadog-specific rules that general knowledge gets wrong, such as which Datadog component to use for Serverless Framework, SAM, CDK, Terraform, SST, or datadog-ci, module and layer version rules, runtime-specific layer parameters and handler changes, API key handling, and the `dd_sls_skill` usage tag. It detects how the functions are actually deployed and applies one of Datadog's documented setup types.
metadata:
  version: "1.0.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,serverless,aws-lambda,lambda,instrumentation,serverless-framework,aws-sam,aws-cdk,terraform,sst,datadog-ci
  alwaysApply: "false"
---

# Datadog AWS Lambda Instrumentation

This skill assesses the current project (Lambda runtime, deployment tool, existing Datadog setup) and routes you to the right reference files under `references/` for the actual setup steps: one for the deployment method and one for each runtime. It is fully self-contained — it does not call any Datadog MCP server. All code and configuration changes are made by you, directly, using your own file-editing tools.

Stay within AWS Lambda serverless monitoring scope. Do not enable App and API Protection, LLM Observability, Data Streams Monitoring, profiling, payload capture, or any other optional Datadog feature unless the user explicitly asks.

**Do NOT write anything to memory during or after this skill.** Function names, AWS accounts, regions, and API keys are project-specific and must not be stored in persistent memory.

## Ground rules while instrumenting

- **Verify before you assert.** If you're not sure about file content or project structure, read the files — do not guess.
- **Use the Datadog component for the deployment tool.** Each supported tool has a pre-built Datadog component (see the routing table). Prefer it over hand-adding layers, env vars, or handler redirects. Only skip it if the user explicitly asks you not to use it.
- **Do not install tracing packages directly.** The Datadog component adds the Datadog Lambda library and extension as layers. Do not add `ddtrace`, `dd-trace`, `datadog-lambda`, `datadog-lambda-js`, or similar packages to the function's dependencies. The only exceptions are the ones the docs require: the Go library (`references/runtimes/go.md`), and on SST v3 Node.js, `datadog-lambda-js` and `dd-trace` in both the function's dependency manifest and `nodejs.install` (`references/runtimes/nodejs.md`).
- **Never set `DD_AGENT_HOST` or `DD_TRACE_AGENT_URL`** on Lambda functions. They're for non-serverless environments only. If you find them on a function you're instrumenting, point them out to the user.
- **Minimal setup only.** Configure only the required settings shown in the reference file: site, API key, layer versions (where required), and the usage tag. Do not set optional parameters (`env`, `service`, `version`, log level, X-Ray merging, payload capture, etc.) unless they already exist in the project or the user asks.
- **Check for existing instrumentation first.** If the Datadog component is already wired in (see Phase 1c), do not add a second one. Audit it instead: correct site, API key present, layer versions not stale, usage tag present. Fix only the gaps.
- **Never write a real API key into a committed file, and never repeat a key the user pastes.** Don't echo a pasted key back in messages, commands, or the report; tell the user to store it in a secret store and to rotate it. See `references/common/credentials.md`.
- **Verify the Datadog site before writing it into any config.** The extension sends the API key to the configured site, so an unverified site (a typo like `datadoghq.co`) leaks the key at runtime. If it isn't a documented Datadog site, ask the user instead of using it. When the user names a region, convert it with the rule in the credentials reference: **US1 is `datadoghq.com`** (never `us1.datadoghq.com`), EU is `datadoghq.eu`, others are `<region>.datadoghq.com`. See `references/common/credentials.md`.
- **Copy component names, parameter names, and package names verbatim from the reference files.** Do not paraphrase them from memory (e.g. the CDK v2 class is `DatadogLambda` from `datadog-cdk-constructs-v2`; the macro transform is `DatadogServerless`; the Terraform module source is `DataDog/lambda-datadog/aws`).
- **Follow the project's conventions.** Match its formatting, file layout, and IaC language. Do not make stylistic changes to code or config you're not otherwise touching. No package aliases when importing Datadog packages, except where the reference file shows one (Go's `ddlambda`).
- **Use a real edit tool for existing files** (`Edit`/`Write`, not `sed -i`, `awk`, or scripted find/replace via Bash). If an edit-by-text-match fails, re-read the file and check whether the change is already present before issuing a fresh edit — do not retry the identical edit.
- **Do not deploy.** Never run `serverless deploy`, `sam deploy`, `cdk deploy`, or `terraform apply`. The `datadog-ci` path changes live functions, so it needs explicit user confirmation first (see `references/iac/datadog-ci.md`).
- **Checklist discipline.** Before making changes, post a short checklist of the steps you're about to take. Check items off as you go and review it at the end.

---
## Phase 1: Analysis

Inspect the project before asking questions or editing files.

### 1a. Detecting how the functions are deployed

Base this on evidence — where the functions are actually defined, and what command actually deploys them — not on which config file happens to exist. Repos often contain stale or example configs, generated output, and more than one tool.

**Only route to the setup types documented at `https://docs.datadoghq.com/serverless/aws_lambda/instrumentation/`** (the per-runtime pages): Datadog CLI, Serverless Framework, AWS SAM, AWS CDK, Terraform, SST v3, Custom, plus Container Image and Datadog UI, which this skill doesn't perform. Never invent a setup for a tool that isn't on that list.

**Search scope.** Search the whole repo, including subdirectories (monorepos often keep IaC under `infra/`, `deploy/`, `packages/*`, `services/*`). Skip generated and vendored output: `node_modules`, `.terraform`, `cdk.out`, `.aws-sam`, `.serverless`, `.sst`, `vendor`, `dist`, `build`.

#### Step 1 — Find where Lambda functions are defined

| Documented setup type | Evidence (function definitions, not just a config file) | Path |
|---|---|---|
| Serverless Framework | `serverless.{yml,yaml,ts,js,json}` with a non-empty `functions:` | serverless-framework |
| AWS SAM | a template (any file name) with `AWS::Serverless-2016-10-31` in `Transform` and `AWS::Serverless::Function` resources | aws-sam |
| AWS CDK | `cdk.json`, plus `Function` / `NodejsFunction` / `PythonFunction` / `GoFunction` constructs in the app code, in a **TypeScript, Python, or Go** CDK app (get the language from the `app` command in `cdk.json`) | aws-cdk |
| Terraform | `resource "aws_lambda_function"` in `*.tf`. If a `module` block wraps a local module, follow its `source` and check the module's files. | terraform |
| SST v3 | `sst.config.ts` with `sst.aws.Function` (or components whose routes create functions) | sst |
| Datadog CLI | no IaC: functions only exist in AWS (console, `aws lambda create-function` / `update-function-code` scripts) | datadog-ci |

Generated files don't count as evidence: a CloudFormation template under `cdk.out/` or `.aws-sam/build/` belongs to CDK or SAM.

**Tools that aren't a documented setup type.** Examples: plain CloudFormation without the SAM transform, Pulumi, CDK for Terraform, CDK apps in Java or C#, Terraform functions created inside a registry module (e.g. `terraform-aws-modules/lambda/aws`), OpenTofu, Chalice, Zappa, Amplify, Architect. Tell the user their tool isn't one of Datadog's documented setup types and offer the two documented options that still apply:
- **Datadog CLI** as a step in the deploy pipeline (the docs' recommendation when you aren't using a supported tool) → path datadog-ci, option A
- **Custom**: add the Datadog layers, env vars, and handler change to the function definition in their tool → path custom

Default to the Datadog CLI if the user has no preference. Don't build anything tool-specific beyond what the Custom reference describes.

#### Step 2 — Confirm against the deploy command

Find what actually deploys the functions. Look in CI workflows (`.github/workflows`, `.gitlab-ci.yml`, `buildspec.yml`, `Jenkinsfile`, `bitbucket-pipelines.yml`, `.circleci/`), `Makefile`, `package.json` scripts, `scripts/`, and `README` deploy instructions. Look for: `serverless deploy` / `sls deploy`, `sam deploy`, `cdk deploy`, `terraform apply`, `sst deploy`, `aws lambda update-function-code`, and deploy commands of the undocumented tools above (`pulumi up`, `aws cloudformation deploy`, `cdktf deploy`, `chalice deploy`, …).

- If the deploy command agrees with Step 1, you're confident.
- If they disagree (for example, `serverless.yml` exists but CI runs `cdk deploy`), trust the deploy command. The other config is probably stale; mention it to the user and don't edit it.
- If there's no deploy command anywhere, rely on Step 1. If Step 1 found more than one tool, ask the user which one deploys to production.

#### Step 3 — Group functions by tool

Make a list of the functions to instrument and which tool owns each one. If functions are split across tools (some in CDK, some in Terraform), each group follows its own path in Phase 2. If two tools claim the same function, ask the user which one is authoritative. If the user asked to instrument only some functions, keep only those.

#### Step 4 — Tell the user what you found before editing

Show a short table: tool, evidence (file paths and the deploy command), functions, and the path you'll follow. Then:
- If every group is confident (Step 1 and Step 2 agree) and maps to a documented setup type, continue.
- Otherwise (ambiguous evidence, or an undocumented tool), ask the user to confirm the path before you edit anything.

For any group routed to **datadog-ci** while some tool still deploys the function, warn the user that the tool's next deploy will remove the instrumentation. In that case datadog-ci must run as a pipeline step after every deploy (option A in `references/iac/datadog-ci.md`).

### 1b. Detecting the runtime

Read each function's runtime from its definition (`provider.runtime` / `functions.*.runtime` in `serverless.yml`, `Runtime` in templates, `runtime:` on CDK / SST constructs, `runtime =` in Terraform). Fall back to source files and dependency manifests.

| Runtime | Detect | Runtime file |
|---|---|---|
| Python | `python3.x` | `references/runtimes/python.md` |
| Node.js | `nodejsXX.x` | `references/runtimes/nodejs.md` |
| Go | `provided.al2` / `provided.al2023` with a Go binary | `references/runtimes/go.md` |
| Ruby | `ruby3.x` | `references/runtimes/ruby.md` |
| Java | `javaXX` | `references/runtimes/java.md` |
| .NET | `dotnetX` | `references/runtimes/dotnet.md` |
| PHP / any other runtime | — | **unsupported**: stop and tell the user Datadog does not support this runtime on Lambda |

Each runtime file lists the setup types documented for that runtime. If a function's setup type from 1a isn't on its runtime's list (for example a Ruby, Java, or .NET function in an SST app), treat that function like the undocumented tools in 1a and offer the Datadog CLI or Custom.

If functions use different runtimes, configure each runtime's layer version (one component instance can cover several runtimes). Also note each function's architecture (`x86_64` or `arm64`); the SST and Custom paths need it.

**Container-image functions** (`PackageType: Image`, `DockerImageFunction`, `package_type = "Image"`, `image:` in `serverless.yml`) can't use layers. They're the documented Container Image setup type, which this skill doesn't perform. Leave them out, and point the user to the Container Image tab for their runtime at `https://docs.datadoghq.com/serverless/aws_lambda/instrumentation/`.

### 1c. Detecting existing Datadog instrumentation

Search for:
- `serverless-plugin-datadog` in `plugins:` / `custom.datadog`
- `DatadogServerless` transform
- `DatadogLambda` / `Datadog` from `datadog-cdk-constructs*` / `ddcdkconstruct`
- `DataDog/lambda-datadog/aws` module
- `datadog-ci lambda instrument` in CI files, scripts, or `package.json`
- Hand-wired setup: `Datadog-Extension` / `Datadog-Python*` / `Datadog-Node*` / `dd-trace-java` / `dd-trace-dotnet` layer ARNs, `DD_API_KEY`, `DD_SITE`, `DD_LAMBDA_HANDLER`, `AWS_LAMBDA_EXEC_WRAPPER=/opt/datadog_wrapper`

If a Datadog component is already present, switch to audit mode (see Ground rules). If only hand-wired layers are present (the docs' Custom setup type) on a tool that has a Datadog component, tell the user and ask whether to migrate to the component or leave it as is. If they leave it, audit it against `references/iac/custom.md` and the runtime file.

### 1d. Resolving the site and API key

Follow `references/common/credentials.md`.

---
## Phase 2: Instrumentation — routing table

The references are split by concern. Don't mix them up:
- `references/iac/` covers **how the function is deployed** (one file per documented setup type): where the config goes, the component, the tag, and validation. These files are runtime-agnostic.
- `references/runtimes/` covers **what the function runs on** (one file per runtime): library layer name and version, the layer parameter name for each setup type, handler changes, in-code wrappers, and required code changes.
- `references/common/` covers what's shared: site and API key, layer version lookup, verification.

For each group of functions from Phase 1a, read **one setup-type file**, plus **the runtime file for each runtime in the group**:

| Path | Datadog component | Setup-type file |
|---|---|---|
| serverless-framework | `serverless-plugin-datadog` | `references/iac/serverless-framework.md` |
| aws-sam | `DatadogServerless` CloudFormation macro | `references/iac/aws-sam.md` |
| aws-cdk | `DatadogLambda` construct | `references/iac/aws-cdk.md` |
| terraform | `DataDog/lambda-datadog/aws` module | `references/iac/terraform.md` |
| sst | Datadog layers + env vars on `sst.aws.Function`, wrapper in code | `references/iac/sst.md` |
| custom | Datadog layers + env vars + handler change on the function definition | `references/iac/custom.md` |
| datadog-ci | `datadog-ci lambda instrument` | `references/iac/datadog-ci.md` |

When the setup-type file needs something runtime-specific (a layer parameter, layer name, handler, or wrapper), take it from the runtime file. Always apply the runtime file's "Code changes required on every setup type".

Every path also needs:
- **Layer versions**: when the setup-type file says to set them, resolve the latest versions with `references/common/layer-versions.md`. Never guess a version number.
- **Usage tag**: add the Lambda resource tag `dd_sls_skill` = `true` to every function you instrument, as shown in the setup-type file. It's adoption telemetry: Datadog uses it to count the functions this skill set up, and nothing in the product depends on it. Mention it in the report.

---
## Phase 3: Verification and Reporting

See `references/common/verify-report.md` for the validate step and the report shape. After the user deploys, `references/common/after-deploy.md` checks that data is arriving in Datadog.
