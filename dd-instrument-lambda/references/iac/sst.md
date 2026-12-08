# Setup type: SST v3 — layers on `sst.aws.Function`

SST-specific steps only. For layer names, the in-code wrapper, and code changes, use the runtime file under `../runtimes/`. SST v3 is documented for Python, Node.js, and Go only; check the runtime file's "Documented setup types".

There's no Datadog SST component. You add the Datadog layers and environment variables to each `sst.aws.Function` and apply the Datadog wrapper in code. Keep the handler as it is, because SST builds from that path.

## 1. Add layers, environment variables, and the usage tag

Resolve the latest layer versions with `../common/layer-versions.md`. Merge into any existing `layers`, `environment`, `nodejs.install`, tags, and `transform`.

```ts
new sst.aws.Function("MyFunction", {
  handler: "index.handler",
  nodejs: {
    install: ["datadog-lambda-js", "dd-trace"],
  },
  environment: {
    DD_SITE: "<DATADOG_SITE>",
    DD_API_KEY: <DATADOG_API_KEY>,
  },
  layers: [
    // <PARTITION>/<PUBLISHER_ACCOUNT>: aws / 464622532012 (commercial) or aws-us-gov / 002406178527 (GovCloud)
    $interpolate`arn:<PARTITION>:lambda:${aws.getRegionOutput().name}:<PUBLISHER_ACCOUNT>:layer:<EXTENSION_LAYER_NAME>:<LATEST_EXTENSION_LAYER_VERSION>`,
    $interpolate`arn:<PARTITION>:lambda:${aws.getRegionOutput().name}:<PUBLISHER_ACCOUNT>:layer:<LIBRARY_LAYER_NAME>:<LATEST_LIBRARY_LAYER_VERSION>`,
  ],
  transform: {
    function: (args) => {
      args.tags = { ...args.tags, dd_sls_skill: "true" };
    },
  },
});
```

- `<PARTITION>` / `<PUBLISHER_ACCOUNT>`: `aws` / `464622532012` in commercial regions; `aws-us-gov` / `002406178527` in GovCloud. Layers from the wrong partition can't be attached, and the deploy fails.
- `<EXTENSION_LAYER_NAME>`: `Datadog-Extension` for x86_64, `Datadog-Extension-ARM` for arm64.
- `<LIBRARY_LAYER_NAME>`: from the runtime file. Leave this line out for Go, which has no library layer.
- `nodejs.install`: Node.js functions only (see `../runtimes/nodejs.md`). Leave the block out for other runtimes. Also add `datadog-lambda-js` and `dd-trace` to the project's `package.json` dependencies, and record the install command: `nodejs.install` only affects deploy packaging, so without them the wrapper import doesn't resolve in local type checks.
- Python functions: also set `DD_TRACE_ENABLED: "true"` in `environment`. The in-code wrapper doesn't enable tracing by itself.
- `DD_SITE` / `DD_API_KEY`: from `../common/credentials.md`. For the key, prefer an SST secret if the app already uses `sst.Secret` (for example `secret.value`). If the project already uses a Secrets Manager ARN, set `DD_API_KEY_SECRET_ARN` instead. Never set both. When using a secret ARN, make sure each instrumented function's execution role allows `secretsmanager:GetSecretValue` on that secret, plus `kms:Decrypt` on its KMS key if the secret uses a customer-managed key. Merge these into the role's existing permissions. Without them the extension can't read the key and sends nothing. There's no Datadog component here to grant them for you; in SST, add them through the function's `permissions` (or `link` the secret).
- Usage tag: set `dd_sls_skill` = `true` through `transform.function`, as shown.

## 2. Apply the runtime's code change

- Python and Node.js: apply the in-code wrapper from the runtime file.
- Go: apply the required code changes from `../runtimes/go.md`.

## 3. Validate

Run the project's type check (for example `npx tsc --noEmit`) on `sst.config.ts` and the edited handler files, plus any runtime validation the runtime file lists. Don't run `sst deploy` or `sst dev`.
