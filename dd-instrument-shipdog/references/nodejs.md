# Node.js (`dd-trace`)

Node.js 18+.

## Runtime and package manager

Use the Node version the project asks for (`.nvmrc`, `.node-version`, `engines` in `package.json`, a Volta pin). If the running `node` doesn't satisfy it, switch with the version manager on the machine (`fnm use`, `nvm use`, Volta) and use that version for installs and for running the service; say which version you used. With no version manager, a pnpm `devEngines.runtime` pin with `onFail: download` fetches that Node for pnpm itself; otherwise run on the Node you have (a newer major usually works) and say it's outside the declared range. Stop only if the install or the service actually fails.

Use the package manager the lockfile and the `packageManager` field name (`pnpm-lock.yaml`, `yarn.lock`, `package-lock.json`). If it isn't installed, `corepack enable` provides pnpm and Yarn. Node 25 and later don't ship Corepack: install it with `npm install -g corepack` (add `--force` if it collides with an existing Yarn), or run `npx corepack pnpm ...`. In a workspace, add `dd-trace` to the package that runs the server (for example `pnpm --filter <server> add dd-trace`), not only the root, and build the server's workspace dependencies the way the project's Dockerfile or CI does before starting it.

## Install

`dd-trace` **6.20.1+** or **5.131.1+**: the floors for agentless mode, log submission, and a security fix.

- Not installed: `npm install dd-trace@latest` (or the project's `yarn add`/`pnpm add`). It must land in `dependencies`, not `devDependencies`: production installs skip dev dependencies, so the deployed service would start without the tracer.
- Below the floor: upgrade within its major (`dd-trace@^5.131.1` or `^6.20.1`) and say so in the report.

## Load it first

Prefer a launch flag, on every launch command:

| Project | Command |
|---|---|
| CommonJS | `node --require dd-trace/init server.js` |
| ESM, Node 20.6+ | `node --import dd-trace/initialize.mjs server.js` |
| ESM, older Node | `node --loader dd-trace/loader-hook.mjs --require dd-trace/init server.js` |
| ts-node | `node --require dd-trace/init -r ts-node/register src/main.ts` |
| tsx | keep the runner: `NODE_OPTIONS="--require dd-trace/init" tsx src/main.ts` |
| Compiled or bundled | the flag on the output file, plus `--enable-source-maps`; see **TypeScript and bundled builds** |
| Next.js | `NODE_OPTIONS="--require dd-trace/init --enable-source-maps"` on `next start` and on a standalone `node server.js`; see **Next.js** |

Launch command not editable: `NODE_OPTIONS="--require dd-trace/init"`. Bundlers must leave `dd-trace` external: it instruments libraries by hooking module loading at runtime, which bundled code skips.

## TypeScript and bundled builds

When the service runs compiled output (`tsc`, `nest build`, esbuild, tsup, webpack, Nx), logpoints and stack traces reach the `.ts` lines only through source maps. Each of these breaks them on its own, so check all three in the deploy path:

1. **The build writes maps.** `"sourceMap": true` in the tsconfig the build uses (`tsc` leaves it off, and a shared base config may too), or the bundler's setting (`sourcemap: true` for esbuild, tsup, and Vite; `devtool: 'source-map'` for webpack). Check the production configuration as well: Nx and others override it there, often to `false`.
2. **The maps ship.** A Dockerfile stage or `files` list that copies only `*.js` leaves them behind; copy the whole output folder.
3. **Node uses them.** `--enable-source-maps` on the same launch commands as the tracer flag (or in `NODE_OPTIONS`), so error stack traces show `.ts` lines.

Place the verify logpoint in the `.ts` file. If it only fires on the compiled `.js`, the maps are missing: fix them rather than verifying on `dist/`. Say in the report which of the three you changed.

## Next.js

Next builds and runs the server itself, so the sections above apply with these differences:

- **Tracer:** load it with `NODE_OPTIONS` on `next start` and on the standalone `node server.js` (`output: 'standalone'`). Next's file tracing leaves `dd-trace` out of `.next/standalone`, so the Dockerfile's runner stage must install or copy it, or the container fails to start. Never import `dd-trace` from Edge code (`middleware.ts`, `proxy.ts`, routes with `runtime = 'edge'`): it runs only on the Node.js runtime.
- **Build:** keep the project's bundler. Turbopack (the default from Next 16) writes server source maps; a webpack build (`next build --webpack`, or Next 15 and earlier) needs `experimental.serverSourceMaps: true` in `next.config`.
- **Verify:** place the logpoint in a route handler (`app/**/route.ts`) whose path has no `[param]` or `(group)` folder, such as a health check, and send it requests. Live Debugger doesn't yet resolve those folder names in Next's maps, so a logpoint there can stay pending even when the setup is right. A logpoint on a `.next/` file means the maps aren't loading.
- **Report:** say that logpoints on routes under `[param]` or `(group)` folders may not apply yet, and that snapshots from Next's minified server code show short variable names. Don't turn off `serverMinification` on Turbopack to fix that: its unminified maps don't load in Live Debugger.

## Logs

If the app logs through one of the common logging libraries (`winston`, `pino`, or `bunyan` in `package.json`), `dd-trace` sends those logs to Datadog for you. Set `DD_AGENTLESS_LOG_SUBMISSION_ENABLED=true` too: agentless mode already turns it on, but the setting makes it visible in the config.

If the app logs only through `console` or its own helper, those lines aren't sent, so add Pino: `pino` in `dependencies`, and route the app's logging through it at the narrowest point. That's the helper every log call already goes through (a `log()` module, a framework logger such as Nest's `LoggerService` through `nestjs-pino`), or, when `console` calls are spread around, one wrapper installed at startup. Keep the levels and the console output the team reads, don't rewrite call sites, and say in the report which file changed and why.

## Launch command without deploy config

With no deploy config, put the settings in `scripts.start`, along with the Git variables `dd-git-tagging` adds. Keep inherited Git, service, site, and environment values when the deploy calls this script. For Git tagging, use the supplied full `DD_GIT_COMMIT_SHA` or compute it locally, and set `DD_VERSION` to that same SHA. Apply the same fallback pattern to the repository URL.

```json
"start": "sha=${DD_GIT_COMMIT_SHA:-$(git rev-parse HEAD)}; DD_GIT_COMMIT_SHA=\"$sha\" DD_VERSION=\"$sha\" DD_ENV=\"${DD_ENV:-<env>}\" DD_SERVICE=\"${DD_SERVICE:-<service>}\" DD_SITE=\"${DD_SITE:-<site>}\" DD_AGENTLESS_ENABLED=true DD_DYNAMIC_INSTRUMENTATION_ENABLED=true DD_AGENTLESS_LOG_SUBMISSION_ENABLED=true node --env-file-if-exists=.env --require dd-trace/init server.js"
```

`dd-trace` doesn't read `.env` itself; `--env-file-if-exists` (Node 22.9+ or 20.19+) loads the key. On Node 20.6+ use `--env-file=.env` and note the file must exist. Node 18 has neither flag: drop it and load the file in the shell first (`key=$DD_API_KEY; [ -f .env ] && set -a && . ./.env && set +a; [ -n "$key" ] && export DD_API_KEY="$key"; node --require dd-trace/init server.js`), keeping a key already in the environment. If the key lives in another env file (step 2 of SKILL.md), load that file instead of `.env`. Don't add a `dotenv` import above the tracer: anything imported before it loads uninstrumented.

## Check

The startup `DATADOG TRACER CONFIGURATION` line shows `agent_url` even when agentless; ignore it and check `service`, `env`, `version`. In agentless mode, `connect ECONNREFUSED 127.0.0.1:8126` means `DD_AGENTLESS_ENABLED` isn't reaching the process; with an Agent it means the Agent isn't reachable (`agent.md` case 3). A missing key doesn't stop startup, only sending.
