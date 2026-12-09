# Runtime: Java

Everything Java-specific. Use it together with the setup-type file under `../iac/`.

## Detect

The function runtime is `javaXX` (for example `java21`).

## Documented setup types

Datadog CLI, Serverless Framework, AWS SAM, AWS CDK, Terraform, Custom. **Not SST v3.** Java functions in an SST app are handled as an undocumented tool (SKILL.md Phase 1a).

## Library layer

| | Value |
|---|---|
| Layer name (x86_64 and arm64) | `dd-trace-java`. The same layer serves both architectures. |
| Latest version | repo `datadog-lambda-java`; strip the leading `v` from the tag (`v28` → `28`). See `../common/layer-versions.md`. |

## Layer version parameter by setup type

| Setup type | Parameter |
|---|---|
| AWS SAM | `javaLayerVersion` |
| AWS CDK | `javaLayerVersion` (TypeScript), `java_layer_version` (Python), `JavaLayerVersion` (Go) |
| Terraform | `datadog_java_layer_version` |
| Datadog CLI | `-v` |

## Handler (Custom setup type)

Leave the handler unchanged. Set the env var `AWS_LAMBDA_EXEC_WRAPPER` to `/opt/datadog_wrapper`.

## Code changes required on every setup type

None.
