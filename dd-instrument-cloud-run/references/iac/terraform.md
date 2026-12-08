# Setup type: Terraform — `DataDog/cloud-run-datadog/google` module

Terraform-specific steps only. For the tracer and code changes, use the runtime file under `../runtimes/` (the "Sidecar" section).

The module wraps the `google_cloud_run_v2_service` resource, for services and for 2nd gen functions defined with `build_config`. It adds the `serverless-init` sidecar, the shared log volume and its mounts, the Datadog environment variables, and the `service` label. It does **not** wrap `google_cloud_run_v2_job` (use `in-container.md`), `google_cloudfunctions2_function` (use `datadog-ci.md`), or the v1 `google_cloud_run_service` resource (an undocumented tool; see SKILL.md Phase 1a).

## 1. Pick the module version

Check the `hashicorp/google` provider version constraint (in `required_providers`, and `.terraform.lock.hcl` if present). Each module release needs a minimum provider version:

| Highest `hashicorp/google` version the constraint allows | Module version |
|---|---|
| `7.43.0` or later, including `8.x` | the latest release — look it up with `../common/versions.md` (repo `terraform-google-cloud-run-datadog`), strip the leading `v` |
| `7.33.x` – `7.42.x` | `2.2.0` |
| `7.21.x` – `7.32.x` | `2.1.0` |
| `7.19.x` – `7.20.x` | `2.0.0` |
| `7.7.x` – `7.18.x` | `1.1.4` |
| `7.1.x` – `7.6.x` | `1.1.1` |
| `7.0.x`, `6.x`, or older | **stop**: every module release needs provider `7.1.0` or later. Tell the user, and offer to upgrade the provider (their decision: it's a major version) or to use the Datadog CLI in the pipeline instead. Don't change the provider constraint yourself. |

Use the exact version the table gives for the project's provider constraint (for example `version = "2.1.0"` for `= 7.21.0`), not a range and not a newer release. If `.terraform.lock.hcl` locks a provider older than the module's minimum while the constraint allows a newer one, tell the user that `terraform init -upgrade` will update the lock file; don't hand-edit it.

## 2. Replace each `google_cloud_run_v2_service` with the module

```hcl
module "<service_name>" {
  source  = "DataDog/cloud-run-datadog/google"
  version = "<MODULE_VERSION>"

  datadog_api_key = var.datadog_api_key
  datadog_site    = "<DATADOG_SITE>"

  labels = {
    dd_sls_skill = "true"
  }

  # every argument from the original google_cloud_run_v2_service, converted as below
}
```

**Converting the resource's arguments.** Every argument of `google_cloud_run_v2_service` is available on the module, but blocks become object-typed variables:
- A block becomes an object: `template { ... }` → `template = { ... }`, `scaling { ... }` → `scaling = { ... }`.
- A block that can repeat becomes a list of objects: `containers { ... } containers { ... }` → `containers = [{ ... }, { ... }]`; the same for `volumes`, `volume_mounts`, `traffic`, `env`.
- Nested blocks inside those follow the same rule: `resources { limits = {...} }` → `resources = { limits = {...} }`, `ports { container_port = 8080 }` → `ports = { container_port = 8080 }`, `value_source { secret_key_ref { ... } }` → `value_source = { secret_key_ref = { ... } }`.
- Keep `count`, `for_each`, `depends_on`, and `providers` on the module block. A `lifecycle` block can't go on a module: if the resource has one, stop and tell the user before converting.
- Check exact names against the module's variables: `https://github.com/DataDog/terraform-google-cloud-run-datadog/blob/main/resource_variables.tf`.

**Datadog arguments:**
- `datadog_api_key` — from `../common/credentials.md`. It takes a string. Pick its source in this order:
  1. **If the project already reads the key from Secret Manager in Terraform** (a `google_secret_manager_secret_version` data source), pass that data source's `.secret_data`, and **add no `variable` block**: a `datadog_api_key` variable nothing reads is new, unused input. Terraform reads that secret, not the service, so **don't add a `google_secret_manager_secret_iam_member` (or any other IAM resource) for it** either: the module receives the value, and an extra IAM resource changes infrastructure the user didn't ask to change (see `../common/credentials.md`).
  2. **Otherwise**, pass a sensitive variable:

     ```hcl
     variable "datadog_api_key" {
       type      = string
       sensitive = true
     }
     ```

  Never both.
- `datadog_site` — always set it to the verified site. It defaults to `datadoghq.com`, so leaving it out sends the key to US1 for every other site.
- `datadog_service` — **leave it out unless the app container already sets `DD_SERVICE`**, and then set it to that value. Don't set it to the service's `name`, even to be explicit: the module already defaults it to `name` and sets the matching `service` label, so the extra argument only adds a setting the user didn't have. The module writes this value as a label, so an existing `DD_SERVICE` that isn't a valid label value (lowercase letters, digits, `_`, `-`, at most 63 characters) fails the apply; ask the user for one (SKILL.md ground rules).
- `labels` — merge `dd_sls_skill = "true"` into any existing `labels` map.
- Leave log collection at its default (`datadog_enable_logging` is `true`, which adds the shared volume, the mounts, and `DD_SERVERLESS_LOG_PATH`). The app must write log files under `/shared-volume/logs/` for the sidecar to ship them; tell the user that, and don't change the app's logging unless they ask.
- Don't set `datadog_env`, `datadog_version`, `datadog_tags`, `datadog_log_level`, `datadog_sidecar`, or `datadog_apm_instrumentation` (automatic tracer injection) unless they already exist or the user asks. The tracer is installed in the app instead (runtime file).

**The app container:**
- Exactly one container in `template.containers` must have a `ports` object; it's the one the module treats as the app. If the original resource had no `ports` block (Cloud Run then defaults to 8080), add `ports = { container_port = 8080 }`, or the port the app actually listens on.
- Remove `DD_API_KEY`, `DD_SITE`, and `DD_SERVICE` from the container's `env` and set them through the module arguments above instead. Remove `DD_AGENT_HOST` / `DD_TRACE_AGENT_URL` if present.
- Put the runtime file's environment variables (for example `NODE_OPTIONS`, `JAVA_TOOL_OPTIONS`) where they take effect at runtime. **If the container's `env` in Terraform already sets the variable, append the tracer flag to that value there and leave the Dockerfile unchanged**: a container `env` value replaces the image's `ENV`, so a flag added only to the Dockerfile never reaches the running container. Otherwise use a Dockerfile `ENV` when the project builds a Dockerfile, or the container's `env` when it doesn't. Not both: setting `JAVA_TOOL_OPTIONS` in both places silently drops whatever else the Dockerfile's value contained (for example `-Xmx512m`).
- If an existing container is already a Datadog sidecar (`serverless-init` image), remove it; the module adds its own.

**Functions** (`build_config` present): keep `build_config` as an object; the module requires `build_config.function_target`. Keep the container's `base_image_uri`.

## 3. Fix references to the old resource

References usually live in **other files** than the resource (`outputs.tf`, `iam.tf`, `dns.tf`, …), and a single missed one breaks `terraform plan`. So search every `*.tf` file in the Terraform root and its local modules for `google_cloud_run_v2_service.<name>` — don't rely on the file you're editing — and update each hit to the module (`module.<service_name>.<attr>`): outputs, IAM members (`google_cloud_run_v2_service_iam_member`), domain mappings, and so on. Search again afterwards: the only remaining hit must be the `from` line of the `moved` block. The module re-exports the resource's attributes as outputs, for example `name`, `id`, `uri`, `location`, `project`, `latest_ready_revision`: `https://github.com/DataDog/terraform-google-cloud-run-datadog/blob/main/outputs.tf`. If something references an attribute that isn't an output, stop and tell the user.

Add a `moved` block for each replaced resource so Terraform updates the service in place instead of destroying and recreating it. Keep the same `name` on the module as on the resource.

```hcl
moved {
  from = google_cloud_run_v2_service.<name>
  to   = module.<service_name>.google_cloud_run_v2_service.this
}
```

If the resource used `count` or `for_each`, the module keeps it, and you need one `moved` block per existing instance with the key on the module: `google_cloud_run_v2_service.<name>["a"]` → `module.<service_name>["a"].google_cloud_run_v2_service.this`.

## 4. Validate

Run `terraform init -backend=false` (if the module isn't downloaded yet) and `terraform validate`. Fix any errors. Do not run `plan` against remote state or `apply`.
