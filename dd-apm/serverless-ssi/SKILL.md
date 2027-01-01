---
name: serverless-ssi
description: Set up Datadog Single Step Instrumentation (SSI) on Amazon ECS Fargate, Google Cloud Run, Azure Container Apps, and code-based Azure Linux Web Apps using datadog-ci, Terraform modules, or the AWS CDK Construct. Covers compatibility, exclusions, and SSI vs. manual instrumentation trade-offs.
metadata:
  version: "1.0.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,apm,serverless,ssi,ecs-fargate,cloud-run,azure-container-apps,azure-app-service,datadog-ci,terraform,cdk
  alwaysApply: "false"
---

# Serverless Single Step Instrumentation (SSI)

Single Step Instrumentation (SSI) on Linux cloud-managed containers and Azure App Service pairs the Datadog Agent or `serverless-init` sidecar with automatic tracer injection through Datadog's first-party tools (`datadog-ci`, Terraform modules, or the AWS CDK Construct), without changing application code or rebuilding container images.

## SSI vs. manual instrumentation

Surface this trade-off up front if the user hasn't explicitly asked for SSI or no-code-change instrumentation:

- **SSI** minimizes application code and image changes, making instrumentation easy to enable, toggle, or remove. On container platforms, a `datadog-tracer` container stages the SDK at startup, adding cold-start latency (and memory overhead on Cloud Run unless using an ephemeral disk volume). Configuration is through environment variables; bundling a Datadog tracer package in the application disables SSI.
- **Manual instrumentation** is recommended when lowest startup latency and memory overhead matter (such as scale-to-zero workloads), or when the app needs programmatic tracer initialization, detailed SDK configuration, or custom instrumentation in code. Users should still use the same Datadog CLI, Terraform module, or AWS CDK Construct -- omitting the SSI option (or passing `--tracing manual`) -- so the tool still manages the Agent/`serverless-init` sidecar, environment variables, and Unified Service Tags while the tracer is installed in the application or container image. For full manual setup, use the sibling `dd-instrument-cloud-run`, `dd-instrument-azure-serverless`, or `dd-agent-install-ecs` skills.

## Compatibility and exclusions

| Platform | Supported languages | Architectures | Tools |
| --- | --- | --- | --- |
| **Amazon ECS Fargate** (Linux tasks) | Java, Node.js, .NET, Python, Ruby, PHP | x86_64, arm64 (.NET: x86_64 only) | `datadog-ci`, Terraform (`>= 1.3.0`), AWS CDK Construct (`>= 5.3.0`) |
| **Google Cloud Run** (container services and 2nd gen functions) | Java, Node.js, .NET, Python, Ruby, PHP | x86_64 | `datadog-ci`, Terraform (`>= 2.3.0`) |
| **Azure Container Apps** | Java, Node.js, .NET, Python, Ruby, PHP | x86_64 | `datadog-ci`, Terraform (`>= 1.3.0`) |
| **Azure App Service** (code-based Linux Web Apps) | Java, Node.js, .NET, Python, PHP | x86_64 | `datadog-ci` only |

Check Datadog's [SSI compatibility guide](https://docs.datadoghq.com/tracing/trace_collection/single-step-apm/compatibility/) (or the tool's validation output) for current supported runtime versions.

Exclusions and limits:
- **Go** is not supported for SSI on these platforms. Install `dd-trace-go` in the application image and use `--tracing manual` (or omit the IaC SSI block).
- **Azure App Service** supports code-based Linux Web Apps via `datadog-ci` only and requires access to the app's SCM (Kudu) site. Ruby, containerized Linux Web Apps, Windows Web Apps, Function Apps, and Terraform are not supported for SSI.
- **Google Cloud Run** supports container sidecar services and 2nd gen Cloud Run functions (not 1st gen Cloud Functions or Cloud Run jobs).
- **Azure Container Apps** does not support Container Apps jobs.
- **Runtime constraints**: Ruby does not support `musl`-based images (such as Alpine Linux), and `.NET` tracer versions earlier than `3.0` are not supported.
- **Other workloads**: route AWS Lambda to `dd-instrument-lambda`, 1st gen Cloud Functions or Cloud Run jobs to `dd-instrument-cloud-run`, Azure Functions or Windows/containerized App Service to `dd-instrument-azure-serverless`, and ECS on EC2 to `dd-agent-install-ecs`.

## Single-language vs. multi-language injection

- **Explicit language (primary path):** specify the language with `--language` (`datadog-ci`), `language` (Terraform), or `TracerLanguage` (AWS CDK Construct). This copies only one language tracer for a smaller image, lower memory overhead, and faster cold starts, and enables pinning the tracer version (`--tracer-version` / `tracer_version` / `tracerVersion`) or selecting `musl` (`--tracer-libc` / `tracer_libc` / `tracerLibc`).
- **Multi-language auto-detection (`datadog-ci` only):** omit `--language` with `--tracing inject` on ECS Fargate, Cloud Run, or Azure Container Apps to copy a composite tracer image that detects the runtime at startup (larger image, higher memory overhead, slower cold starts). Terraform and the AWS CDK Construct require an explicit language. On Azure Linux Web Apps, `datadog-ci aas instrument --apm-enabled` detects the runtime from `linuxFxVersion`.

## Setup by platform

Prefer Terraform or the AWS CDK Construct when the repository already manages the workload with IaC; `datadog-ci` modifies live resources, so subsequent IaC deploys overwrite its changes unless `datadog-ci` runs as a post-deploy pipeline step. Confirm with the user before running mutating CLI commands or deployments, and keep API keys out of committed files (use secret stores or environment variables).

### Amazon ECS Fargate

- **`datadog-ci`** (pass `--ecs-service` and `--cluster` to deploy the new revision; `--container-name` when multiple app containers exist; task execution role needs `secretsmanager:GetSecretValue`):
  ```bash
  export DD_SITE=<DATADOG_SITE> # defaults to datadoghq.com
  npx -y @datadog/datadog-ci@latest ecs-fargate instrument \
    --task-definition <TASK_DEFINITION> \
    --region <AWS_REGION> \
    --api-key-secret-arn <SECRET_ARN> \
    --tracing inject \
    --language <LANGUAGE> # omit for multi-language auto-detection
  ```
- **Terraform** (`DataDog/ecs-datadog/aws//modules/ecs_fargate`, `version = "~> 1.3"`):
  ```hcl
  dd_apm                 = { enabled = true }
  dd_apm_instrumentation = { language = "<LANGUAGE>" } # optional: container_name, tracer_version, tracer_libc
  ```
- **AWS CDK Construct** (`datadog-cdk-constructs-v2` `>= 5.3.0`, `DatadogECSFargate`):
  ```ts
  ecsDatadog.fargateTaskDefinition(this, "DatadogTask", { /* FargateTaskDefinitionProps */ }, {
    apm: { isEnabled: true },
    apmInstrumentation: { language: TracerLanguage.NODEJS }, // optional: containerName, tracerVersion, tracerLibc
  });
  ```

### Google Cloud Run

- **`datadog-ci`**:
  ```bash
  export DD_API_KEY=<DATADOG_API_KEY> DD_SITE=<DATADOG_SITE>
  npx -y @datadog/datadog-ci@latest cloud-run instrument \
    -p <GCP_PROJECT> -r <GCP_REGION> -s <SERVICE_NAME> \
    --tracing inject \
    --language <LANGUAGE> # omit for multi-language auto-detection
  ```
- **Terraform** (`DataDog/cloud-run-datadog/google`, `version = "~> 2.3"`):
  ```hcl
  datadog_apm_instrumentation = { language = "<LANGUAGE>" } # optional: tracer_version, tracer_libc, volume_medium = "DISK"
  ```
- Cloud Run stages the tracer in an in-memory volume by default. To trade memory overhead for a 10 GiB ephemeral disk volume, set `--tracer-volume-medium disk` or `volume_medium = "DISK"` (requires the second-generation execution environment and `BETA` launch stage).

### Azure Container Apps

- **`datadog-ci`** (pass `--container-name` when multiple app containers exist):
  ```bash
  export DD_API_KEY=<DATADOG_API_KEY> DD_SITE=<DATADOG_SITE>
  npx -y @datadog/datadog-ci@latest container-app instrument \
    --subscription-id <SUBSCRIPTION_ID> \
    --resource-group <RESOURCE_GROUP> \
    --name <CONTAINER_APP_NAME> \
    --tracing inject \
    --language <LANGUAGE> # omit for multi-language auto-detection
  ```
- **Terraform** (`DataDog/container-app-datadog/azurerm`, `version = "~> 1.4"`, SSI added in `v1.3.0`):
  ```hcl
  datadog_apm_instrumentation = { language = "<LANGUAGE>" } # optional: container_name, tracer_version, tracer_libc
  ```

### Azure App Service (code-based Linux Web Apps)

- **`datadog-ci` only** (configuration persists across code deployments):
  ```bash
  export DD_API_KEY=<DATADOG_API_KEY> DD_SITE=<DATADOG_SITE>
  npx -y @datadog/datadog-ci@latest aas instrument \
    -s <SUBSCRIPTION_ID> -g <RESOURCE_GROUP> -n <APP_SERVICE_NAME> \
    --apm-enabled
  ```

## Key constraints and verification

- **Existing manual tracers**: remove `ddtrace`, `dd-trace`, or other manually installed Datadog tracers before enabling SSI; injection backs off if a tracer is already present.
- **Agent host env vars**: on Cloud Run and Azure serverless, do not set `DD_AGENT_HOST` or `DD_TRACE_AGENT_URL` -- they route traces away from `serverless-init`.
- **Unified Service Tags**: configure `service`, `env`, and `version` through the tool (`--service`, `--env`, `--version` in `datadog-ci`, except Cloud Run which uses `--service-tag`, or the Terraform/CDK parameters).
- **Switch to manual or remove**: keep the sidecar with `--tracing manual` (or re-run `aas instrument` without `--apm-enabled`, or remove the IaC SSI block). Remove Datadog completely with `<subcommand> uninstrument` or by replacing the Terraform module or AWS CDK Construct.
- **Verify**: after deployment and traffic, check traces with `pup` (see the parent `dd-apm` skill) or APM Services. If traces are missing, inspect the `datadog-tracer` and Datadog Agent sidecar logs (or SCM/Kudu and application logs on Azure App Service).
