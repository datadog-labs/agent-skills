# Setup type: In-Container — `serverless-init` as the image entrypoint

Steps for the Dockerfile and the deploy configuration only. For the tracer and the start command it needs, use the runtime file under `../runtimes/` (the "In-Container" section).

`serverless-init` is copied into the app image and becomes its entrypoint; it starts the app as a child process and ships its metrics, traces, and stdout/stderr logs. There's one container, no sidecar.

Use this for:
- **Jobs** (`google_cloud_run_v2_job`, `gcloud run jobs deploy`). It's the only documented setup for them. Cloud Run Jobs monitoring is in Preview and needs `serverless-init` 1.9.0 or later, which the `1` tag satisfies.
- **Services** whose owner asked for a single container, lower cost, or no sidecar, when the project builds a Dockerfile.

It needs a Dockerfile. A source deploy without one (`gcloud run deploy --source` with buildpacks), or a function, can't use it.

## 1. Change the Dockerfile

In the final stage of the Dockerfile:

```dockerfile
# 1-alpine on Alpine images
COPY --from=datadog/serverless-init:1 /datadog-init /app/datadog-init
ENTRYPOINT ["/app/datadog-init"]
CMD [<the app's start command, as the runtime file shows it>]
```

**Make sure the final image has CA certificates.** `serverless-init` sends everything over TLS and fails with `x509: certificate signed by unknown authority` (so no traces, metrics or logs reach Datadog) on images that ship without a CA bundle, such as the `node:*-slim` images, `scratch`, and some distroless variants. Check whether the final stage's base image has `/etc/ssl/certs/ca-certificates.crt` (`docker run --rm --entrypoint ls <base image> /etc/ssl/certs`); if it doesn't, or you can't check and it's a `-slim`, `scratch` or distroless image, copy the bundle from the `serverless-init` image next to the `datadog-init` copy:

```dockerfile
COPY --from=datadog/serverless-init:1 /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
```

Don't install packages for this, and don't change the base image.

**Before you finish, check the deploy configuration for arguments that override `CMD`** (gcloud `--args` or `--command`, manifest or Terraform `args` / `command`). If there are any, the `CMD` you write is never used: edit those arguments too, so they hold the same full list as your `CMD` (original entrypoint, then the wrapped start command). For example, `CMD ["docker-entrypoint.sh", "node", "worker.mjs", "--batch", "nightly"]` goes with `--args docker-entrypoint.sh,node,worker.mjs,--batch,nightly`, never with the original `--args worker.mjs,--batch,nightly`.

- `serverless-init` must be the top-level process, with the app's command passed to it as arguments. The `CMD` is the app's original start command in exec form (JSON array), wrapped as the runtime file says (for example `"ddtrace-run", "python", "main.py"` for Python).
- Check deployment-level startup overrides too: Terraform `containers.command` / `args`, manifest `command` / `args`, and gcloud `--command` / `--args` take precedence over the Dockerfile. If a command override exists, set it to `/app/datadog-init` and pass the complete original application command and arguments, wrapped as the runtime file requires, as the deployment arguments. If only arguments are overridden, ensure they supply that complete wrapped application command to the image entrypoint. Preserve all original application arguments. Overridden arguments replace the image's `CMD`, so once `/app/datadog-init` is the entrypoint they must also carry the original entrypoint (including one inherited from the base image, below) and the full command. For example, a `node` image job deployed with `--args worker.mjs,--batch,nightly` originally ran `docker-entrypoint.sh worker.mjs --batch nightly` (the entrypoint adds `node`); after the change it needs `--args docker-entrypoint.sh,node,worker.mjs,--batch,nightly`, or the job starts `datadog-init worker.mjs` and fails.
- If the image already has an `ENTRYPOINT`, keep it running by putting it first in the `CMD`: `ENTRYPOINT ["/app/datadog-init"]`, `CMD ["/docker-entrypoint.sh", <original CMD>]`. That includes one **inherited from the base image**, not just one written in this Dockerfile: many official images set one (`node`: `docker-entrypoint.sh`, `php`: `docker-php-entrypoint`, `nginx`: `/docker-entrypoint.sh`). Check with `docker image inspect --format '{{json .Config.Entrypoint}}' <base image>`; if you can't, say which base image you couldn't check and keep a known one for that image.
- If the original `CMD` is in shell form (`CMD python main.py`), convert it to exec form; don't drop arguments.
- Apply the runtime file's Dockerfile changes too (tracer install, `ENV` lines). Don't change the base image or unrelated build steps. Exception: when the deploy configuration also sets that variable (for example `NODE_OPTIONS` in gcloud `--set-env-vars`), its value replaces the image's `ENV`, so add the tracer flag to the deploy configuration's value instead and leave the Dockerfile's `ENV` unchanged, as the runtime file says.
- Never add `DD_API_KEY` as an `ENV` or `ARG`; it would be baked into the image.

## 2. Set the environment variables where the workload is deployed

| Variable | Value |
|---|---|
| `DD_SITE` | the verified site, from `../common/credentials.md` |
| `DD_API_KEY` | a Secret Manager reference, from `../common/credentials.md` |
| `DD_SERVICE` | an existing `DD_SERVICE` if the project has one, otherwise the service or job name |
| `DD_LOGS_ENABLED` | `true` (lets `serverless-init` forward stdout and stderr) |

Plus any environment variables the runtime file adds. `DD_SITE`, `DD_SERVICE`, and `DD_LOGS_ENABLED` may go in the Dockerfile as `ENV` instead, if that's how the project sets its other variables; `DD_API_KEY` never does.

Set them, and the labels in step 3, wherever the project defines the workload:

- **Terraform** (`google_cloud_run_v2_service` or `google_cloud_run_v2_job`): `env` blocks on the app container (for a job, under `template { template { containers { ... } } }`). For the key:

  ```hcl
  env {
    name = "DD_API_KEY"
    value_source {
      secret_key_ref {
        secret  = "datadog-api-key"   # or the project's existing secret
        version = "latest"
      }
    }
  }
  ```

  If the project manages IAM in Terraform, add a `google_secret_manager_secret_iam_member` granting `roles/secretmanager.secretAccessor` to the runtime service account.
- **gcloud** (`gcloud run deploy`, `gcloud run jobs deploy`): add flags to the existing command:

  ```sh
  --update-env-vars DD_SITE=<DATADOG_SITE>,DD_SERVICE=<SERVICE_NAME>,DD_LOGS_ENABLED=true \
  --update-secrets DD_API_KEY=datadog-api-key:latest \
  --update-labels service=<SERVICE_NAME>,dd_sls_skill=true
  ```

  Use the `--update-*` forms. If the command already uses `--set-env-vars`, `--set-secrets`, or `--labels`, append to those lists instead; adding a second, conflicting form fails, and introducing a `--set-*` form replaces every existing value.
- **A manifest** (`kind: Service` or `kind: Job`): `env` on the container (`valueFrom.secretKeyRef` for the key, as in `yaml.md`) and `metadata.labels`.

Remove `DD_AGENT_HOST` / `DD_TRACE_AGENT_URL` from the workload if present.

## 3. Labels

Add `service` = `<SERVICE_NAME>` and `dd_sls_skill` = `true` to the service or job's labels (Terraform `labels`, `--update-labels`, or `metadata.labels`), merging with existing ones. `<SERVICE_NAME>` must be a valid label value (lowercase letters, digits, `_`, `-`, at most 63 characters); if it isn't, ask the user for one (SKILL.md ground rules).

## 4. Jobs

Tell the user to create the retention filter the Cloud Run Jobs docs require: query `@origin:cloudrunjobs`, span retention rate 100% (APM > Retention Filters, or `datadog_apm_retention_filter` if they manage Datadog in Terraform). Datadog builds the job executions and tasks views from these traces, so without it they stay empty.

Tell the user that a job's run isn't a request, so the tracer's automatic instrumentation won't create one top-level span per task; the docs recommend creating a root span with the tracer's custom instrumentation API for end-to-end visibility. Don't add that code unless they ask.

## 5. Validate

- `docker build` the changed Dockerfile locally (never push). If Docker isn't available, say so.
- Terraform: `terraform validate`. gcloud: re-read the command and confirm each flag appears once. Manifest: parse it as YAML.
