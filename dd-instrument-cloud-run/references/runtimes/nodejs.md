# Runtime: Node.js

Everything Node.js-specific. Use it together with the setup-type file under `../iac/`.

## Detect

`package.json`, a `node` base image, or a function `--runtime nodejsXX`.

## Documented workload types

Services (sidecar and in-container), functions, jobs.

## Tracer package

Resolve the newest `dd-trace` release whose `engines.node` supports the app's deployed Node.js runtime. For Node.js, this compatibility check takes precedence over the unconditional `latest` lookup and unversioned-install fallback in `../common/versions.md`; if compatibility cannot be verified, stop and ask. Add the compatible version to `dependencies` in the app's `package.json` (not `devDependencies`: it's needed at runtime):

```json
"dd-trace": "^<LATEST_COMPATIBLE_DD_TRACE_VERSION>"
```

Run `npm install 'dd-trace@^<LATEST_COMPATIBLE_DD_TRACE_VERSION>'` (or the yarn / pnpm equivalent the project uses), replacing the placeholder with the resolved compatible version, so the lockfile includes that version; if you can't, record it and tell the user it's required before building. Don't add `datadog-lambda-js`.

Make sure the image actually installs dependencies (`npm ci` / `npm install` in the Dockerfile, or a buildpack build). If the Dockerfile copies the source and runs `node` without installing anything, `--require dd-trace/init` crashes every container at startup with `Cannot find module`: add the install step (`COPY package*.json ./` then `RUN npm ci --omit=dev`, matching the project's package manager) before you set `NODE_OPTIONS`.

## Loading the tracer (every setup type)

Load the tracer before the app with the `NODE_OPTIONS` environment variable on the app container.

**Before you edit the Dockerfile, check whether the deploy configuration already sets `NODE_OPTIONS` on the app container** (a Terraform container `env` entry, the manifest's app container `env`, or `--set-env-vars` / `--update-env-vars`). If it does, add the tracer flag to that value, keep its existing flags, and don't touch the Dockerfile at all: that value replaces the image's `ENV` at runtime. Only when the deploy configuration doesn't set it, use a Dockerfile `ENV` as below.

```dockerfile
ENV NODE_OPTIONS="--require dd-trace/init"
```

- First find where `NODE_OPTIONS` takes effect at runtime. A value set on the app container by the deploy configuration (the manifest's app container `env`, the Terraform container `env`, or `--set-env-vars` / `--update-env-vars` on the deploy command) overrides the image's `ENV`. If the deploy configuration already sets `NODE_OPTIONS`, add the tracer flag there, keeping its existing flags, and leave the Dockerfile's `NODE_OPTIONS` unchanged; a flag added only to the Dockerfile never reaches the running container. On a `gcloud` command line the flag value then contains a space, so quote the whole flag value, for example `--set-env-vars "DATASET=inventory,NODE_OPTIONS=--enable-source-maps --import dd-trace/initialize.mjs"`; unquoted, the shell splits it and `gcloud` rejects the command or truncates the variable. If any value contains a comma, use gcloud's alternate delimiter: `"^@^A=x,y@B=z"`.
- Otherwise (and only then: never in both places), if the project builds a Dockerfile, put it there as an `ENV` line in the final (runtime) stage, **after** the step that installs dependencies (`RUN npm ci` / `npm install` / `yarn install` / `pnpm install`). npm, yarn and pnpm are Node processes and read `NODE_OPTIONS` too: if the tracer flag is set before `dd-trace` is installed, the install step itself fails with `Cannot find module` / `ERR_MODULE_NOT_FOUND` and the image never builds.
- With no Dockerfile (functions, source deploys), set it on the app container where the setup-type file sets environment variables: the Terraform container `env`, the manifest's app container `env`, or `--update-env-vars` on the deploy command (see `../iac/datadog-ci.md` section 3, including how to quote the space in the value).
- If `NODE_OPTIONS` is already set, keep its existing flags and add `--require dd-trace/init` (space-separated) instead of replacing them. In a Dockerfile where the existing `ENV NODE_OPTIONS` comes before the install step, leave that line unchanged and add a new `ENV NODE_OPTIONS="<existing flags> --require dd-trace/init"` line after the install step; the later `ENV` wins at runtime:

  ```dockerfile
  ENV NODE_OPTIONS="--enable-source-maps --max-old-space-size=384"
  COPY package.json package-lock.json ./
  RUN npm ci --omit=dev
  ENV NODE_OPTIONS="--enable-source-maps --max-old-space-size=384 --require dd-trace/init"
  ```
- If the app is an ES module (`"type": "module"` in `package.json`, or `.mjs` entry point), select the initialization flags for the deployed Node.js version and compatible `dd-trace` release. Use `--import dd-trace/initialize.mjs` only when supported by both. Older runtimes such as Node.js 16 need `--require dd-trace/init --loader dd-trace/loader-hook.mjs` instead; verify the exact version-specific flags at `https://docs.datadoghq.com/tracing/trace_collection/automatic_instrumentation/dd_libraries/nodejs/`.

Don't add `require('dd-trace').init()` to the code as well; `NODE_OPTIONS` already initializes it.

## In-Container

The `CMD` after `ENTRYPOINT ["/app/datadog-init"]` is the app's normal start command, for example:

```dockerfile
ENTRYPOINT ["/app/datadog-init"]
CMD ["node", "server.js"]
```

## Code changes required on every setup type

None beyond the package and `NODE_OPTIONS`.
