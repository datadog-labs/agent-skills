# Runtime: Python

Everything Python-specific. Use it together with the setup-type file under `../iac/`.

## Detect

The function runtime is `python3.x` (for example `python3.12`).

## Documented setup types

Datadog CLI, Serverless Framework, AWS SAM, AWS CDK, Terraform, SST v3, Custom.

## Library layer

| | Value |
|---|---|
| Layer name (x86_64) | `Datadog-Python<NN>` — `python3.12` → `Datadog-Python312` |
| Layer name (arm64) | `Datadog-Python<NN>-ARM` |
| Latest version | repo `datadog-lambda-python`; the layer version is the tag's **minor** component (`v8.128.0` → `128`). See `../common/layer-versions.md`. |

## Layer version parameter by setup type

| Setup type | Parameter |
|---|---|
| AWS SAM | `pythonLayerVersion` |
| AWS CDK | `pythonLayerVersion` (TypeScript), `python_layer_version` (Python), `PythonLayerVersion` (Go) |
| Terraform | `datadog_python_layer_version` |
| Datadog CLI | `-v` |

## Handler (Custom setup type)

Set the function's handler to `datadog_lambda.handler.handler`, and the env var `DD_LAMBDA_HANDLER` to the original handler (for example `app.handler`).

Also set `DD_TRACE_ENABLED` to `true`.

## In-code wrapper (SST v3, or Custom when the handler can't be redirected)

```python
from datadog_lambda.wrapper import datadog_lambda_wrapper

@datadog_lambda_wrapper
def handler(event, context):
    # existing handler body, unchanged
```

When you use the wrapper, don't change the handler and don't set `DD_LAMBDA_HANDLER`, but do set `DD_TRACE_ENABLED` to `true` (the wrapper doesn't enable tracing by itself). The `datadog_lambda` module comes from the layer at runtime; don't add it to the dependencies.

## Code changes required on every setup type

None.
