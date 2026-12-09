# Setup type: Datadog CLI — `datadog-ci lambda instrument`

CLI-specific steps only. For code changes required by the function runtime (Go, Ruby), use the runtime file under `../runtimes/`. Because the CLI only changes the function configuration, those code changes still have to be deployed by the user's normal process.

`datadog-ci` updates the configuration of functions that are **already deployed**: it adds the Datadog layers and `DD_*` environment variables in place, with no redeploy. Use it when the functions aren't managed by IaC, or when they're deployed by a tool that isn't one of Datadog's documented setup types (see SKILL.md Phase 1a). For users with no IaC who'd rather not use a CLI, the docs' Datadog UI setup type (Remote instrumentation, under Serverless > AWS Lambda in Datadog) is another option. Mention it, but this skill doesn't perform it.

If a tool or framework still deploys these functions, its next deploy overwrites the Datadog configuration. In that case only option A below is valid. Tell the user this explicitly.

Because it changes live AWS resources, there are two ways to apply it. Ask the user which one they want:

- **A. Add it to the deploy pipeline (recommended for production).** The command runs after every normal deploy, so redeploys don't strip the instrumentation.
- **B. Run it once now** against functions in a dev or staging account.

## 1. Collect inputs

- Function names (`-f`, repeatable) or a regex (`--functions-regex`), and the AWS region (`-r`). Read them from the deploy scripts or CI config if possible; otherwise ask.
- Site and API key — from `../common/credentials.md`. `datadog-ci` reads them from the environment: `DATADOG_SITE` and `DATADOG_API_KEY` (or `DATADOG_API_KEY_SECRET_ARN` if the project already uses a secret).
- When using `DATADOG_API_KEY_SECRET_ARN`, make sure each instrumented function's **execution role** allows `secretsmanager:GetSecretValue` on that secret, plus `kms:Decrypt` on its KMS key if the secret uses a customer-managed key. Merge these into the role's existing permissions through the project's normal IAM configuration before instrumenting. The CLI changes the function configuration; it doesn't grant this access.

## 2. The command

```sh
npm install -g @datadog/datadog-ci @datadog/datadog-ci-plugin-lambda

export DATADOG_SITE="<DATADOG_SITE>"
export DATADOG_API_KEY="<DATADOG_API_KEY>"

datadog-ci lambda instrument \
  -f <function_name> \
  -r <aws_region> \
  --no-source-code-integration

aws lambda tag-resource \
  --region <aws_region> \
  --resource "$(aws lambda get-function --function-name <function_name> --region <aws_region> --query Configuration.FunctionArn --output text)" \
  --tags dd_sls_skill=true
```

- Do **not** pass `-v` / `-e` (layer versions) — `datadog-ci` defaults to the latest. If an existing command already pins them, update them with `../common/layer-versions.md`.
- Keep `--no-source-code-integration`: without it the CLI enables source code integration, tagging the functions and uploading Git metadata to Datadog on every run, and it prints a warning and skips the integration on a dirty or unpushed tree. Drop it only if the user asks for source code integration.
- Do not add other flags unless they already exist in the project.
- Run `aws lambda tag-resource` once per instrumented function (with `--functions-regex`, once per function the regex matches). It merges the usage tag into the function's existing tags.

### A. Pipeline

Add the commands as a step **after** the existing deploy step, in the same CI file and style. Install `datadog-ci` the way the pipeline installs other tools (prefer a pinned dev dependency over `npm install -g` if the repo has a `package.json`). Read `DATADOG_API_KEY` from the CI system's secret store (e.g. `${{ secrets.DATADOG_API_KEY }}`) — tell the user which secret name to create. Make sure the CI role has `lambda:GetFunction`, `lambda:UpdateFunctionConfiguration`, `lambda:ListTags`, and `lambda:TagResource` (plus `lambda:ListFunctions` when using `--functions-regex`), and `lambda:GetLayerVersion` on the Datadog extension and runtime library layer version ARNs. Attaching Datadog's cross-account layers fails with access denied without it.

### B. One-off run

1. Show the user the exact commands and run `datadog-ci lambda instrument` with `--dry-run` first.
2. Ask for explicit confirmation before running either command for real.
3. Tell the user that `datadog-ci lambda uninstrument` with the same arguments reverts the change (and `aws lambda untag-resource --resource <function_arn> --tag-keys dd_sls_skill` removes the tag), and that the next deploy from another tool may overwrite it.

## 3. Validate

- Pipeline: lint the CI file if the repo has a linter for it (e.g. `actionlint`).
- One-off: ``aws lambda get-function-configuration --function-name <function_name> --region <aws_region> --query '{Layers:Layers[*].Arn,Site:Environment.Variables.DD_SITE,EnvironmentVariableNames:keys(Environment.Variables)}'`` and confirm the `Datadog-Extension` layer, the configured site, and the required `DD_*` environment-variable **names** are present. Don't run it without `--query`: the unfiltered output prints `DD_API_KEY` and every other environment secret. Then confirm the tag with `aws lambda list-tags --resource <function_arn> --region <aws_region>` (`dd_sls_skill` = `true`).
