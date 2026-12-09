# Runtime: Node.js

Everything Node.js-specific. Use it together with the setup-type file under `../iac/`.

## Detect

The function runtime is `nodejsXX.x` (for example `nodejs22.x`).

## Documented setup types

Datadog CLI, Serverless Framework, AWS SAM, AWS CDK, Terraform, SST v3, Custom.

## Library layer

| | Value |
|---|---|
| Layer name (x86_64 and arm64) | `Datadog-Node<NN>-x` — `nodejs22.x` → `Datadog-Node22-x`. The same layer serves both architectures. |
| Latest version | repo `datadog-lambda-js`; the layer version is the tag's **minor** component (`v12.143.0` → `143`). See `../common/layer-versions.md`. |

## Layer version parameter by setup type

| Setup type | Parameter |
|---|---|
| AWS SAM | `nodeLayerVersion` |
| AWS CDK | `nodeLayerVersion` (TypeScript), `node_layer_version` (Python), `NodeLayerVersion` (Go) |
| Terraform | `datadog_node_layer_version` |
| Datadog CLI | `-v` |

## Handler (Custom setup type)

Set the function's handler to `/opt/nodejs/node_modules/datadog-lambda-js/handler.handler`, and the env var `DD_LAMBDA_HANDLER` to the original handler (for example `index.handler`).

## In-code wrapper (SST v3, or Custom when the handler can't be redirected)

CommonJS:

```js
const { datadog } = require("datadog-lambda-js");

module.exports.handler = datadog(handler);
```

ESM:

```js
import { datadog } from "datadog-lambda-js";

export const handler = datadog(originalHandler);
```

Wrap the existing exported handler without changing its body or export name. When you use the wrapper, don't change the handler and don't set `DD_LAMBDA_HANDLER`.

**SST v3 only:** add `datadog-lambda-js` and `dd-trace` to the function's dependency manifest (`package.json`), so the wrapper import resolves during local type checks and builds, **and** to its `nodejs.install` list, as shown in `../iac/sst.md`. `nodejs.install` only controls deploy packaging; it doesn't install anything into the project.

**Custom with a bundler** (esbuild, webpack, Rollup, …): mark `datadog-lambda-js` as external in the bundler config (for example, merge `"datadog-lambda-js"` into esbuild's `external` list). The Datadog layer provides it at runtime, and it isn't available during the local build. Don't add it to the function's dependencies.

## Code changes required on every setup type

None.
