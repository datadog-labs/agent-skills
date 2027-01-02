# Node.js (server side)

Load these guide rules first, as "The guide" in [SKILL.md](../SKILL.md) shows: S-01, S-03, S-07, S-10 and the section `### 2. Install or reuse one SDK` for the DDOT SDK, and S-03, S-10 and S-14 for the upstream SDK. They hold the minimum versions, the settings, the limitations and the current workarounds, which this file doesn't repeat, and they win over it.

## Contents

- Choose the SDK
- Pick the release line
- Packages
- Attach the SDK
- Logs
- DDOT SDK for Node.js (recommended)

Browser code never exports to Datadog; see step 1 of `SKILL.md`. The SDK reads its whole configuration from the variables in [deployment.md](deployment.md).

## Choose the SDK

Step 2 of `SKILL.md` makes this choice, in this order:

1. **DDOT SDK for Node.js (recommended by Datadog, in Preview):** follow "DDOT SDK for Node.js (recommended)" at the end of this file. It's written as the difference from the upstream setup. On a service with no SDK yet, install the DDOT SDK directly and skip what removes or replaces the upstream one.
2. **Upstream OpenTelemetry SDK:** when the user or a policy chooses it, or the service already runs it. Unless they say otherwise, the other sections describe this setup.

## Pick the release line

Read the project's Node.js version from `engines.node`, `.nvmrc`, `.node-version` or the Dockerfile `FROM node:` tag. Compare it with the range the current SDK supports: `npm view @opentelemetry/sdk-node engines.node`.

- **Inside the range:** install the `latest` packages.
- **Older Node.js** (18.19 or later, or 20.6 or later): install the newest `@opentelemetry/auto-instrumentations-node` whose `@opentelemetry/sdk-node` dependency supports it (`npm view @opentelemetry/auto-instrumentations-node@<version> dependencies`, then `npm view @opentelemetry/sdk-node@<version> engines.node`), and take every other `@opentelemetry/*` package from that line.
- **Older still:** record the service as skipped with the reason.

Install every `@opentelemetry/*` package from one line. Mixing lines installs duplicate SDK packages whose versions are not tested together.

## Packages

Use the project's package manager (the lockfile tells you: `package-lock.json`, `pnpm-lock.yaml`, `yarn.lock` or `bun.lock`).

- Always: `@opentelemetry/auto-instrumentations-node`. It depends on `@opentelemetry/sdk-node` and the OTLP exporters, and its `register` entry starts the SDK from the environment variables.
- ESM apps: also `@opentelemetry/instrumentation`, from the same line, as a direct dependency (see "Attach the SDK").
- Code that calls the OpenTelemetry API: `@opentelemetry/api`. Application code depends only on the API, never on the SDK.

The `sdk-node` and exporter packages are 0.x, and their READMEs call them experimental. Record that in `OPENTELEMETRY.md`. The opt-in question still follows the status table, where Node.js traces and metrics are Stable.

## Attach the SDK

Instrumentation patches modules as they load, so the SDK starts before the app's own code, from `NODE_OPTIONS` in the existing start surface: the deployment layer's env, the runtime stage of the Dockerfile, or the existing package script. The user still runs the same command.

- **CommonJS** (no `"type": "module"`, or TypeScript compiled to CommonJS):

  ```sh
  NODE_OPTIONS=--require @opentelemetry/auto-instrumentations-node/register
  ```

- **ESM** (`"type": "module"`, `.mjs`, or TypeScript compiled to ESM): imports are hoisted and ESM modules need the loader hook too:

  ```sh
  NODE_OPTIONS=--experimental-loader=@opentelemetry/instrumentation/hook.mjs --require @opentelemetry/auto-instrumentations-node/register
  ```

  The loader resolves the hook from the app's own `node_modules`, and pnpm does not hoist transitive packages, so without the direct `@opentelemetry/instrumentation` dependency the app fails with `ERR_MODULE_NOT_FOUND`.

- When `NODE_OPTIONS` already has a value, append to it.
- Node.js resolves the `--require` package from the working directory, so the process must start from the directory that holds the app's `node_modules`, as a Dockerfile `WORKDIR` or a systemd `WorkingDirectory=` sets. Otherwise it fails with `Cannot find module '@opentelemetry/auto-instrumentations-node/register'`. When it cannot, use the absolute path of the `register.js` file.
- In a Dockerfile, set `NODE_OPTIONS` after the install and build steps. An earlier `ENV NODE_OPTIONS` makes `npm ci` itself load the hook before it is installed, and the build fails.
- **When `NODE_OPTIONS` cannot be used,** such as Next.js, which loads instrumentation from `register()` in `instrumentation.ts` when `process.env.NEXT_RUNTIME === 'nodejs'`: start the SDK there with no options except the instrumentations, so the environment still configures everything:

  ```js
  // telemetry.js: the SDK reads every setting from OTEL_* variables
  const { NodeSDK } = require('@opentelemetry/sdk-node');
  const { getNodeAutoInstrumentations } = require('@opentelemetry/auto-instrumentations-node');

  new NodeSDK({ instrumentations: [getNodeAutoInstrumentations()] }).start();
  ```

  Load it with `await import('./telemetry')` from `register()`. Pass no exporter, reader, resource or URL option: each one overrides its variable.

Useful variables, all optional:

- `OTEL_NODE_ENABLED_INSTRUMENTATIONS` or `OTEL_NODE_DISABLED_INSTRUMENTATIONS`, comma-separated names without the `@opentelemetry/instrumentation-` prefix, such as `http,express,pg`, to cut noisy spans.
- `OTEL_NODE_RESOURCE_DETECTORS`, to leave out the host detector in a container or on the Datadog Agent route ([deployment.md](deployment.md), "Host attributes").
- `OTEL_LOG_LEVEL=info`: Node.js prints export errors only when it is set; Verify sets it.

When the app loads `.env` with `dotenv`, the variables it loads arrive after the SDK started. Set the `OTEL_*` variables in the deployment layer, not in a `.env` that only the app reads.

## Logs

Only when step 4 of `SKILL.md` included logs, with `OTEL_LOGS_EXPORTER=otlp`. Guide rule S-14 lists the logging libraries that the auto-instrumentations capture, and the package that `winston` needs. `console.log` output isn't captured, so an app that logs only to the console sends no logs; record that in `OPENTELEMETRY.md`.

## DDOT SDK for Node.js (recommended)

On any route. Where nothing tails the standard output, a service that needs its pino or winston logs keeps the upstream SDK ("Logs with DDOT SDKs" in [deployment.md](deployment.md)). Where it is tailed, pino's `hostname` attribute replaces the host of each log in Datadog: report it, with the fix of guide rule S-10.

1. Replace `@opentelemetry/auto-instrumentations-node` with `dd-trace`, on the release line that supports the project's Node.js version, from the guide section `### 2. Install or reuse one SDK`. On an unsupported runtime it doesn't load, and doesn't say so.
2. Replace the `NODE_OPTIONS` entry with `--require dd-trace/init` for CommonJS, or `--import dd-trace/initialize.mjs` for ESM.
3. Add the DDOT SDK activation variables of [deployment.md](deployment.md).
4. When the app creates spans with the OpenTelemetry API, register the DDOT SDK's provider once at startup, the workaround of S-01, with a guard: `if (global._ddtrace) new (require('dd-trace').TracerProvider)().register();`. The guard keeps the line inert under the upstream SDK, which never sets `global._ddtrace`. Comment it as a workaround.

To swap back, reverse the four steps.
