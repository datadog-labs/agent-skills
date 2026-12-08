# Runtime: .NET

Everything .NET-specific. Use it together with the setup-type file under `../iac/`.

## Detect

The function runtime is `dotnetX` (for example `dotnet8`).

## Documented setup types

Datadog CLI, Serverless Framework, AWS SAM, AWS CDK, Terraform, Custom. **Not SST v3.** .NET functions in an SST app are handled as an undocumented tool (SKILL.md Phase 1a).

## Library layer

| | Value |
|---|---|
| Layer name (x86_64) | `dd-trace-dotnet` |
| Layer name (arm64) | `dd-trace-dotnet-ARM` |
| Latest version | repo `dd-trace-dotnet-aws-lambda-layer`; strip the leading `v` from the tag (`v26` → `26`). See `../common/layer-versions.md`. |

## Layer version parameter by setup type

| Setup type | Parameter |
|---|---|
| AWS SAM | `dotnetLayerVersion` |
| AWS CDK | `dotnetLayerVersion` (TypeScript), `dotnet_layer_version` (Python), `DotnetLayerVersion` (Go) |
| Terraform | `datadog_dotnet_layer_version` |
| Datadog CLI | `-v` |

## Handler (Custom setup type)

Leave the handler unchanged. Set the env var `AWS_LAMBDA_EXEC_WRAPPER` to `/opt/datadog_wrapper`.

## Code changes required on every setup type

None.
