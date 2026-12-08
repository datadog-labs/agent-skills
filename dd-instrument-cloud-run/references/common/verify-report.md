# Verification and reporting

## Verify

Run the validate step from the reference file you followed:

| Path | Validate with |
|---|---|
| terraform | `terraform init -backend=false` (if needed), then `terraform validate` |
| yaml | parse the manifest (`python3 -c 'import sys,yaml; yaml.safe_load(open(sys.argv[1]))' service.yaml`); never `gcloud run services replace` |
| datadog-ci | CI file lint (e.g. `actionlint`), or for a one-off run the `gcloud run services describe` check in `../iac/datadog-ci.md` |
| in-container | `docker build` of the changed Dockerfile (local only, never push), plus the deploy-side validation in `../iac/in-container.md` |
| custom | the tool's own non-deploying validation (`../iac/custom.md` step 5) |

Plus any validation the runtime file lists (for example `go build ./...`).

Fix any critical errors and re-run until it passes. If a step can't run (tool not installed, no Docker daemon, missing credentials), say so in the report. Do not claim it passed.

Then confirm, for every workload you instrumented:
- `serverless-init` covers it: the module wraps it, the manifest has the sidecar, the `datadog-ci` step names it, or its Dockerfile's entrypoint is `datadog-init`
- the tracer is installed and loaded as the runtime file says (package, start command or env var, code change)
- `DD_SITE` is set (on the Terraform path, `datadog_site` on the module, set even for US1) and was verified
- `DD_API_KEY` comes from a non-committed source, and the runtime service account can read it if it's a Secret Manager secret
- `DD_SERVICE` and the `service` label are set and match
- the `dd_sls_skill` label is present on the service (on the datadog-ci path, the `gcloud run services update --update-labels` step, not `--extra-tags` / `DD_TAGS`)
- no `DD_AGENT_HOST` or `DD_TRACE_AGENT_URL` remains on it
- any versions you set are the ones you resolved, not guessed
- Terraform only: a search of every `*.tf` file for `google_cloud_run_v2_service.<name>` finds nothing but the `moved` block's `from` line (outputs and IAM bindings often sit in other files)

Never claim data is flowing to Datadog. Nothing is sent until the user deploys (or runs `datadog-ci`) and the workload receives traffic or runs.

## Tell the user

1. What changed, file by file, including the `dd_sls_skill` label you added to each workload and what it's for: it lets Datadog count the workloads this skill set up. Nothing in Datadog depends on it, so they can remove it.
2. What they still need to do:
   - provide the API key (the variable, Secret Manager secret, or CI secret name you used), or replace any `<DATADOG_API_KEY>` placeholder. They can create a key at `<app URL>/organization-settings/api-keys`.
   - Secret Manager only, when the workload reads the key at runtime (a `secretKeyRef` / `value_source` / `--update-secrets` reference): create the secret if needed, and grant `roles/secretmanager.secretAccessor` to the runtime service account. Not when Terraform reads the secret with a data source and passes the value to `datadog_api_key`: then nothing at runtime reads it, and no grant is needed.
   - datadog-ci only: the permissions the CI identity needs (see `../iac/datadog-ci.md`).
   - set up the Datadog Google Cloud integration, if they haven't, so Cloud Run platform metrics and logs are collected too (the docs list it as the first step).
   - rebuild the image (when the Dockerfile or dependencies changed), deploy as usual, then send traffic or run the job.
   - jobs only: Cloud Run Jobs monitoring is in Preview.
3. Where to look once data arrives: the Serverless view at `<app URL>/serverless`, and traces at `<app URL>/apm/traces`.
4. An offer to show them the data arriving in Datadog once they've deployed and sent traffic (or run the job). When they take it, follow `after-deploy.md`.

## Report

```json
{
  "success": boolean,
  "groups": [
    {
      "workloadType": "service | function | job",
      "tool": "the tool that deploys these workloads, e.g. terraform, gcloud, cloud-build, cloud-deploy, pulumi, none",
      "setupType": "Datadog CLI | Terraform | YAML Deploy | In-Container | Other",
      "path": "terraform | yaml | datadog-ci | in-container | custom",
      "evidence": ["infra/main.tf", ".github/workflows/deploy.yml: terraform apply"],
      "workloads": ["service-name"]
    }
  ],
  "runtimes": ["python", "nodejs"],
  "message": "Human-friendly summary of what happened and what the user still needs to do"
}
```
