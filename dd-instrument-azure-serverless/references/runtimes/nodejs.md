# Runtime: Node.js

Everything Node.js-specific. Use it together with the workload file under `../workloads/`.

## Detect

`package.json`, `node_version` in `application_stack`, `linuxFxVersion` `NODE|xx-lts`, `WEBSITE_NODE_DEFAULT_VERSION`, `FUNCTIONS_WORKER_RUNTIME=node`, or a `node` base image.

## Documented workloads

App Service Linux code, Windows code (site extension), Linux containers (App Service and Container Apps), Functions.

## Packages and versions

Resolve the newest `dd-trace` release whose `engines.node` supports the app's Node.js version; this check takes precedence over the unconditional latest in `../common/versions.md`. `dd-trace` 6.x requires Node.js 22 or later; for Node.js 18 or 20, use the newest 5.x (`npm view dd-trace dist-tags` lists it as `latest-node18`). If compatibility can't be verified, stop and ask. Functions also need `@datadog/serverless-compat` (latest).

Add them to `dependencies` in the app's `package.json` (not `devDependencies`: they're needed at runtime), then run `npm install` (or the yarn / pnpm equivalent) so the lockfile includes them; if you can't, record it and tell the user it's required before deploying.

Check the deploy actually installs dependencies: a Dockerfile `npm ci` / `npm install`, an Oryx remote build (`SCM_DO_BUILD_DURING_DEPLOYMENT=true`), or a CI step that runs `npm ci` before zipping. If none does, `--require dd-trace/init` crashes the app at startup with `Cannot find module`: add the install step (in a Dockerfile, `COPY package*.json ./` then `RUN npm ci --omit=dev` before the `CMD`; in CI, an `npm ci --omit=dev` before the package step) or, if you can't, tell the user.

## App Service, Linux code

Add `dd-trace`, and set the app setting:

```
NODE_OPTIONS=--require dd-trace/init
```

in the web app's `app_settings` / `appSettings`. On the Datadog CLI path, where no IaC sets the app's settings, pass it to the CLI instead: `-e "NODE_OPTIONS=--require dd-trace/init"` (quoted: the value contains a space). `-e` replaces the value, so if the app may already have `NODE_OPTIONS`, ask the user for it and pass both. If `NODE_OPTIONS` already exists, append `--require dd-trace/init` to its value (space-separated).

## App Service, Windows

The site extension provides `dd-trace`. **Don't add `dd-trace` to `package.json`**: the docs say an explicit dependency can override the extension's version. No `NODE_OPTIONS` either.

## Containers (App Service Linux container, Container Apps)

Load the tracer with `NODE_OPTIONS` in the Dockerfile:

```dockerfile
ENV NODE_OPTIONS="--require dd-trace/init"
```

(or on the app container's environment, if the project sets its variables there). If `NODE_OPTIONS` is already set, append to it. In-container, the `CMD` after `ENTRYPOINT ["/app/datadog-init"]` is the normal start command (`CMD ["node", "server.js"]`); the official `node` image's inherited `docker-entrypoint.sh` goes first in the `CMD` if the Dockerfile relied on it.

## Functions

Add `@datadog/serverless-compat` and `dd-trace`, and set the app setting:

```
languageWorkers__node__arguments=--require @datadog/serverless-compat/init --require dd-trace/init
```

If `languageWorkers__node__arguments` already exists, append both `--require` flags to its value. No code change. Don't use `NODE_OPTIONS` on a function app.

## ES modules

If the app is an ES module (`"type": "module"`, or an `.mjs` entry point), the tracer's initialization flags depend on the Node.js and `dd-trace` versions (`--import dd-trace/initialize.mjs` on current ones); check `https://docs.datadoghq.com/tracing/trace_collection/automatic_instrumentation/dd_libraries/nodejs/` and use the flags it gives for that version in place of `--require dd-trace/init`.

## Code changes required

None. Don't add `require('dd-trace').init()` as well.
