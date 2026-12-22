# Vercel

Vercel runs a backend as Vercel Functions: instances Vercel starts, reuses, and stops on its own. Read `nodejs.md` too; this file replaces its launch, verify, and report steps where they differ.

The Vercel deploy comes first. Set up `instrumentation.ts` below even when the repo also has a Dockerfile or another launch path; give those the tracer too, as `nodejs.md` says, but don't let them replace the Vercel setup or its verification.

## What works on Vercel Functions

| Product | Works | How |
|---|---|---|
| Traces | Yes | `dd-trace` in agentless mode at the floor in `nodejs.md`; on Vercel it holds each request open until spans are sent. |
| Logs | Pro and Enterprise plans | Vercel's Log Drain, through the [Datadog integration on the Vercel Marketplace](https://docs.datadoghq.com/integrations/vercel/). |
| Live Debugger | Not supported yet | Datadog doesn't support Dynamic Instrumentation in serverless environments, and Vercel Functions are one. |

So for the deployed service: don't set `DD_DYNAMIC_INSTRUMENTATION_ENABLED`, don't report Live Debugger as working there, and say it isn't supported on Vercel Functions yet.

## Stop first

- **Bun runtime:** `vercel.json` sets `bunVersion`, or the scripts run `bun run --bun`. Reply `Not set up: this app runs on Vercel's Bun runtime, which dd-trace doesn't support yet.`
- **Python functions** (`api/*.py`, or a Python framework at the root): reply `Not set up: this setup doesn't cover Python on Vercel Functions yet. Vercel's Log Drain to Datadog still sends its logs.`

## Already traced with `@vercel/otel`

If `instrumentation.ts` calls `registerOTel`, keep that tracer. Set `serviceName` to `process.env.VERCEL_PROJECT_NAME ?? process.env.DD_SERVICE`, with the existing name as the final fallback if needed. A service name the user gave is only that local fallback, never first. The deployed name must match the Vercel project so Trace Drain spans line up with its logs and metrics. Don't add `dd-trace`. Merge these [OpenTelemetry resource attributes](https://docs.datadoghq.com/source_code/service-mapping/opentelemetry/) into the existing `registerOTel` `attributes`:

| Attribute | Value on Vercel |
|---|---|
| `vcs.ref.head.revision` and `service.version` | Full `VERCEL_GIT_COMMIT_SHA` |
| `vcs.repository.url.full` | The real HTTPS Git remote without credentials, from `VERCEL_GIT_PROVIDER`, `VERCEL_GIT_REPO_OWNER`, and `VERCEL_GIT_REPO_SLUG` |
| `deployment.environment.name` | `VERCEL_ENV` |

Omit attributes you can't populate rather than setting them to `undefined` or a placeholder. Enable access to system environment variables on Vercel and use the same `traces` verification command below after the deploy. In the report, say Live Debugger isn't supported on Vercel Functions and list **Trace Drain** and **Log Drain** as follow-ups. Turn on Trace Drain before verifying the OpenTelemetry deploy.

## Configure Next.js

1. `dd-trace` in `dependencies` at the floor in `nodejs.md`.
2. Keep `dd-trace` out of the bundle in the existing `next.config.*`: on Next 15.5+, wrap the config with `withDatadogTurbopack` from `dd-trace/next`, which also instruments libraries Turbopack bundles; otherwise merge `dd-trace` into `serverExternalPackages` (Next 13.4 to 14: `experimental.serverComponentsExternalPackages`, plus `experimental.instrumentationHook: true`).
3. `instrumentation.ts` (or `.js`) next to `app/` or `pages/`, at the root or in `src/`. Merge into an existing `register()`. Adding the file turns off Vercel's default tracing for the project; say so in the report.

```ts
export async function register() {
  if (process.env.NEXT_RUNTIME !== 'nodejs') return
  const env = process.env
  env.DD_SERVICE = env.VERCEL_PROJECT_NAME ?? env.DD_SERVICE ?? '<DD_SERVICE>'
  env.DD_ENV ??= env.VERCEL_ENV ?? 'dev'
  env.DD_AGENTLESS_ENABLED ??= 'true'
  // The Log Drain already ships stdout; tracer log submission would send every line twice.
  env.DD_AGENTLESS_LOG_SUBMISSION_ENABLED ??= 'false'
  if (env.VERCEL_GIT_COMMIT_SHA) {
    env.DD_GIT_COMMIT_SHA = env.VERCEL_GIT_COMMIT_SHA
    env.DD_VERSION = env.VERCEL_GIT_COMMIT_SHA
  }
  const gitHosts = new Map([
    ['github', 'github.com'],
    ['gitlab', 'gitlab.com'],
    ['bitbucket', 'bitbucket.org'],
  ])
  const gitHost = gitHosts.get(env.VERCEL_GIT_PROVIDER ?? '')
  if (gitHost && env.VERCEL_GIT_REPO_OWNER && env.VERCEL_GIT_REPO_SLUG) {
    env.DD_GIT_REPOSITORY_URL ??= `https://${gitHost}/${env.VERCEL_GIT_REPO_OWNER}/${env.VERCEL_GIT_REPO_SLUG}`
  }
  const tracer = 'dd-trace/initialize.mjs'
  await import(/* webpackIgnore: true */ tracer)
}
```

   The variable import keeps the bundler away. Never assign a possibly-undefined value to `process.env`: Node stores it as `"undefined"`. Outside Vercel (local runs), the `VERCEL_*` values are empty, so `dd-git-tagging`'s local values apply.
4. Never import `dd-trace` from Edge code: `middleware.ts` before Next 16, or routes with `export const runtime = 'edge'`; list those routes as untraced in the report.
5. **Service name:** on Vercel it's the Vercel project name (`VERCEL_PROJECT_NAME`): Datadog's Vercel integration groups logs, log-based metrics, and Error Tracking under it, and traces must match to line up. Locally, where Vercel doesn't set it, the snippet falls back to the name the user gave. If those differ, say so in the report and suggest renaming one, since the deployed service will appear under the project name.
6. **API key:** the Marketplace integration adds `DD_API_KEY` and `DD_SITE` to the project. Without it, the user adds both under the project's **Environment Variables**, then redeploys. For local runs, keep the key in an untracked env file as SKILL.md says.
7. **Server source maps**, so server stack traces point at the source: a webpack build (`next build --webpack`, or Next 15 and earlier) needs `experimental.serverSourceMaps: true`, and since Vercel doesn't pass `--enable-source-maps`, call `process.setSourceMapsEnabled(true)` after the `NEXT_RUNTIME` check.

**Not Next.js** (Express or plain functions on Vercel): make the tracer the entry file's first import (`require('dd-trace/init')`, or `import 'dd-trace/initialize.mjs'` for ESM), and put the settings above in the project's environment variables.

## Run and verify

Don't deploy to Vercel yourself. Read the build command and the scripts it calls before running it: if it runs migrations, skip them or point them at a local database, never a shared one. If the build can't run safely here, or required environment variables are missing, say local verification is blocked instead of calling it passed. Then start the built app locally (`next start`) with the same settings, send it requests, and prove the tracer setup with traces instead of a logpoint:

```sh
node <this skill's folder>/scripts/verify_shipdog.mjs traces --service <DD_SERVICE> --env <local DD_ENV> --commit "$(git rev-parse HEAD)"
```

`status=traced` means spans arrived tagged with the commit and repository: the report's first line says `traces verified locally`. It says nothing about Vercel yet. On `untagged` (8), fix `DD_GIT_*` and rerun. If the script cannot search traces without `DD_ACCESS_TOKEN` or `DD_APP_KEY`, say traces aren't verified and point the user to Trace Explorer for the service, environment, and commit. Don't fall back to a Live Debugger logpoint on Vercel, even when MCP tools are available.

## Report

Lead with `Set up for Vercel, not verified on Vercel: traces verified locally; Live Debugger isn't supported on Vercel Functions yet.`, saying `traces configured, not verified locally` instead when the local check didn't pass. This line replaces SKILL.md's `Verified:` line, even when a local check passed. Then:

1. Install the Datadog integration from the [Vercel Marketplace](https://vercel.com/marketplace/datadog) (Pro or Enterprise; drains are billed by Vercel) and turn on **Log Drain**. **Trace Drain** is optional when `dd-trace` sends traces.
2. Check that `DD_API_KEY` and `DD_SITE` are in the project's **Environment Variables**, then redeploy.
3. To check the Vercel deploy, record `since=$(date -u +%Y-%m-%dT%H:%M:%SZ)` before sending traffic to the deployed URL. Then run `node <this skill's folder>/scripts/verify_shipdog.mjs traces --service <Vercel project name> --env <deployed Datadog environment> --commit <deployed commit> --since "$since"`. For `dd-trace`, use the deployed `DD_ENV` if set, otherwise `VERCEL_ENV`. With `@vercel/otel`, use the value of the `deployment.environment.name` resource attribute, typically `production` or `preview`. The cutoff excludes older spans from the same commit. If the commit is missing, turn on **Enable access to System Environment Variables** in the project settings, which `VERCEL_GIT_COMMIT_SHA` needs, and redeploy.
4. The Hobby plan has no drains. With `dd-trace`, set `DD_AGENTLESS_LOG_SUBMISSION_ENABLED=true` for best-effort logs. With `@vercel/otel`, this setup doesn't forward Hobby logs; don't install a second tracer.
