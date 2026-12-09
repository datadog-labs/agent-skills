# Setup type: Custom — the sidecar added by hand

Tool-agnostic steps only. For the tracer and code changes, use the runtime file under `../runtimes/` (the "Sidecar" section).

This matches the docs' "Other" tab. Use it only when:
- the user chose it for a tool that isn't a documented setup type (see SKILL.md Phase 1a), for example Pulumi, CDK for Terraform, Config Connector, or the v1 `google_cloud_run_service` Terraform resource, or
- you're auditing a sidecar someone already added by hand.

You add the same pieces the YAML setup type adds, in whatever syntax the project's tool uses. `yaml.md` shows every value in Knative form; translate them field for field. Don't add tool-specific Datadog integrations beyond what's described here.

## 1. Shared volume

An in-memory `emptyDir` volume named `shared-volume` (size limit `512Mi`), merged into the existing volumes.

## 2. Sidecar container

Appended to the service's containers:
- name `datadog-sidecar`, image `gcr.io/datadoghq/serverless-init:1` (see `../common/versions.md`)
- no ports
- environment variables:

  | Variable | Value |
  |---|---|
  | `DD_SITE` | the site, from `../common/credentials.md` |
  | `DD_API_KEY` | a Secret Manager reference in the tool's syntax, from `../common/credentials.md` |
  | `DD_SERVICE` | an existing `DD_SERVICE`, otherwise the service name |
  | `DD_SERVERLESS_LOG_PATH` | `/shared-volume/logs/*.log` |
  | `DD_HEALTH_PORT` | `5555` |
  | `FUNCTION_TARGET` | functions only: the function's entry point |

- a TCP startup probe on port `5555` (failure threshold 3, period 10s, timeout 1s)
- resource limits of 1 CPU and `512Mi` memory
- the `shared-volume` mounted at `/shared-volume`

## 3. App container

- make sure it declares the ingress port: with a sidecar, exactly one container must, and a single-container service often leaves it out (Cloud Run's default is 8080). Add it to the app container only if no container declares one, with the port the app listens on; if another container (for example an ingress proxy) already does, leave it as the ingress
- mount `shared-volume` at `/shared-volume`
- set `DD_SERVICE` to the same value as on the sidecar, plus the runtime file's variables
- remove `DD_AGENT_HOST` / `DD_TRACE_AGENT_URL` if present

## 4. Labels

Add `service` = `<SERVICE_NAME>` and `dd_sls_skill` = `true` to the service's labels, merging with existing ones. `<SERVICE_NAME>` must be a valid label value (lowercase letters, digits, `_`, `-`, at most 63 characters); if it isn't, ask the user for one (SKILL.md ground rules).

## 5. Validate

Run the tool's own non-deploying validation (for example `pulumi preview`, `cdktf synth`, `terraform validate`, or the project's type check), plus any runtime validation the runtime file lists. If there's no way to validate without deploying, say so. Never deploy.
