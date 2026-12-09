# Setup type: Datadog CLI — `datadog-ci cloud-run instrument`

CLI-specific steps only. For the tracer and code changes, use the runtime file under `../runtimes/` (the "Sidecar" section). Those changes still ship through the user's normal build and deploy; the CLI only changes the service configuration.

`datadog-ci` updates the configuration of a service that is **already deployed**: it adds the `serverless-init` sidecar, the shared log volume and mounts, the Datadog environment variables, and the `service` label, creating a new revision. It works for services and for 2nd gen functions (pass the Cloud Run service behind the function, which you look up as section 1 says; it isn't always the function's name). Use it when the workload is deployed with `gcloud run deploy`, `gcloud functions deploy`, or a source deploy, or by a tool that isn't one of Datadog's documented setup types (see SKILL.md Phase 1a). It doesn't support jobs.

If a tool still deploys the workload, its next deploy can replace the configuration the CLI added. In that case only option A below is valid. Tell the user this explicitly.

Because it changes live GCP resources, there are two ways to apply it. Ask the user which one they want:

- **A. Add it to the deploy pipeline (recommended for production).** The command runs after every normal deploy, so redeploys don't strip the instrumentation.
- **B. Run it once now** against a service in a dev or staging project.

## 1. Collect inputs

- The GCP project (`-p`), the service or function names (`-s`, repeatable), and the region (`-r`). Read them from the deploy command if possible; otherwise ask.
- **Functions deployed through the Cloud Functions API** (`gcloud functions deploy`, `google_cloudfunctions2_function`): `-s` takes the Cloud Run **service** behind the function, which isn't always the function's name (IDs with uppercase letters or underscores are normalized, e.g. `helloWorld` → `helloworld`). Resolve it with `gcloud functions describe <function> --region <gcp_region> --project <gcp_project> --format='value(serviceConfig.service)'` and use the last path component; in a pipeline, run that lookup in the step itself.
- **Cloud Run functions deployed with `gcloud run deploy ... --function`**: these are plain Cloud Run services with no Cloud Functions API resource, so `gcloud functions describe` fails. Use the service name from the deploy command.
- For a function, use the same service name in every command below (`instrument`, the `FUNCTION_TARGET` update, the label, `describe`).
- Site and API key — from `../common/credentials.md`. The plugin reads them from the environment: **`DD_API_KEY`** for the key (it does not read `DATADOG_API_KEY`), and `DATADOG_SITE`, then `DD_SITE`, for the site (it defaults to `datadoghq.com` when neither is set). Set both to the verified site, so a `DATADOG_SITE` inherited from the shell or CI can't override it.
- `DD_SERVICE` is optional. When unset, the CLI uses the Cloud Run service name. Set it only if the project already uses a different service name for Datadog. The CLI writes it as the `service` label, so it must be a valid label value (lowercase letters, digits, `_`, `-`, at most 63 characters); if it isn't, ask the user for one (SKILL.md ground rules).

## 2. The command

```sh
npm install -g @datadog/datadog-ci @datadog/datadog-ci-plugin-cloud-run

export DD_SITE="<DATADOG_SITE>"
export DATADOG_SITE="<DATADOG_SITE>"   # the CLI prefers DATADOG_SITE over DD_SITE
export DD_API_KEY="<DATADOG_API_KEY>"

datadog-ci cloud-run instrument \
  -p <gcp_project> \
  -s <service_name> \
  -r <gcp_region> \
  --no-source-code-integration

gcloud run services update <service_name> --project <gcp_project> --region <gcp_region> \
  --update-labels dd_sls_skill=true
```

- Keep `--no-source-code-integration`: without it the CLI enables source code integration and uploads Git metadata to Datadog by default, even with `--dry-run`. Drop it only if the user asks for source code integration.
- The usage label goes on the service as a Cloud Run label: `--update-labels` merges it into the existing labels, as the IaC setup types do. Do **not** pass `--extra-tags "dd_sls_skill:true"`: it writes the `DD_TAGS` environment variable, which puts the tag on every span, metric, and log the service sends, and replaces any `DD_TAGS` already set. Run the label command once per service (`-s`). If an existing `datadog-ci cloud-run instrument` command passes `--extra-tags "dd_sls_skill:true"`, remove that tag from it (keep any others) and add the label command.
- Do **not** pass `--sidecar-image`: the CLI defaults to a current `serverless-init`.
- Do **not** pass `--tracing inject` (automatic tracer injection); the tracer is installed in the app (runtime file). Go can't be injected at all.
- Do not add other flags (`--env`, `--version`, `--service-tag`, `--log-level`, `--llmobs`, `--env-vars`, sidecar sizing, …) unless they already exist in the project.

**Functions:** the sidecar needs `FUNCTION_TARGET` set to the function's entry point (the `--entry-point` of `gcloud functions deploy`, or `build_config.function_target` / `entry_point` in Terraform), and the CLI doesn't copy it from the app container. Set it on the sidecar right after the instrument command:

```sh
gcloud run services update <function_service_name> --project <gcp_project> --region <gcp_region> \
  --container datadog-sidecar --update-env-vars FUNCTION_TARGET=<entry_point>
```

### A. Pipeline

Add the command as a step **after** the existing deploy step, in the same CI file and style, so it runs against the revision that was just deployed. The job must already be authenticated to GCP the way the deploy step is (for example `google-github-actions/auth`); reuse that.

For a function deployed with `gcloud functions deploy`, resolve its service in the same step, every run, instead of hard-coding a name. In GitHub Actions:

```yaml
- name: Instrument with Datadog
  env:
    DD_SITE: datadoghq.com
    DATADOG_SITE: datadoghq.com
    DD_API_KEY: ${{ secrets.DD_API_KEY }}
  run: |
    SERVICE=$(gcloud functions describe <function> --region <gcp_region> --project <gcp_project> --format='value(serviceConfig.service)')
    datadog-ci cloud-run instrument -p <gcp_project> -s "${SERVICE##*/}" -r <gcp_region> --no-source-code-integration
    gcloud run services update "${SERVICE##*/}" --project <gcp_project> --region <gcp_region> --update-labels dd_sls_skill=true
```

Keep the rest of section 2 (the install, both site variables, the flags) as shown there.

- Install `datadog-ci` the way the pipeline installs other tools (prefer a pinned dev dependency over `npm install -g` if the repo has a `package.json`). In Cloud Build, each step runs in its own image and doesn't inherit the deploy step's tools: run `datadog-ci` in a Node image step (for example `node:22`) with `entrypoint: bash`, and the `gcloud` commands (the function lookup, the `FUNCTION_TARGET` update, the label) in `gcr.io/google.com/cloudsdktool/cloud-sdk` steps around it. Steps share `/workspace`, so a lookup step can write the resolved service name to a file there (for example `/workspace/dd_service`) for the next step to read. In GitHub Actions, `gcloud` is on GitHub-hosted runners; on others, add `google-github-actions/setup-gcloud`.
- Set both `DD_SITE` and `DATADOG_SITE` to the verified site in the step's environment (the CLI reads `DATADOG_SITE` first, so an inherited value would otherwise override yours), and `DD_API_KEY` from the CI system's secret store (e.g. `${{ secrets.DD_API_KEY }}` in GitHub Actions; in Cloud Build, `availableSecrets.secretManager` plus `secretEnv: ['DD_API_KEY']` on the step). Tell the user which secret to create.
- Tell the user the CI identity needs permission to update the service, which it normally already has if it deploys it: `run.services.get` and `run.services.update` (for example `roles/run.developer`), plus `iam.serviceAccounts.actAs` on the service's runtime service account (`roles/iam.serviceAccountUser`).

### B. One-off run

1. Show the user the exact command and run it with `--dry-run` first.
2. Ask for explicit confirmation before running it for real.
3. Tell the user that `datadog-ci cloud-run uninstrument` with the same `-p`, `-s`, and `-r` reverts the change (and `gcloud run services update … --remove-labels dd_sls_skill` removes the label), and that the next deploy from another tool may overwrite it.

## 3. Runtime environment variables on functions and source deploys

When the runtime file needs an environment variable on the app (for example `NODE_OPTIONS` for Node.js, `JAVA_TOOL_OPTIONS` for Java functions) and there's no Dockerfile to put it in, add it to the existing deploy command:

- **If the command already has `--set-env-vars`, append the variable to that flag's list** (`--set-env-vars "APP_MODE=production,JAVA_TOOL_OPTIONS=-javaagent:..."`). Don't add `--update-env-vars` next to it: gcloud rejects `--set-env-vars` and `--update-env-vars` in one command, so the deploy fails.
- Otherwise add `--update-env-vars`. Never introduce `--set-env-vars` where it wasn't used: it replaces every environment variable on the service, including the ones the CLI added.

The value of `NODE_OPTIONS` (`--require dd-trace/init`) contains a space, so quote the whole flag value: `--update-env-vars "NODE_OPTIONS=--require dd-trace/init"`, or `--set-env-vars "EXISTING=value,NODE_OPTIONS=--require dd-trace/init"`. Unquoted, the shell splits it and the deploy fails or the variable is truncated. (If any value contains a comma, use gcloud's alternate delimiter: `"^@^A=x,y@B=z"`.)

For a function managed in Terraform (`google_cloudfunctions2_function`), there's no deploy command to edit: merge the variable into the resource's `service_config.environment_variables` map instead (keeping the existing entries). A change made only with gcloud would be removed by the next `terraform apply`, and so would the sidecar, which is why the instrument step must run after every apply.

## 4. Validate

- Pipeline: lint the CI file if the repo has a linter for it (e.g. `actionlint`).
- One-off: confirm the sidecar is present without printing environment values:

  ```sh
  gcloud run services describe <service_name> --project <gcp_project> --region <gcp_region> \
    --format='value(spec.template.spec.containers[].name,spec.template.spec.containers[].image)'
  ```

  The output should list `datadog-sidecar` with a `serverless-init` image.
