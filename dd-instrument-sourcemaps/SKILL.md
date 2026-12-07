---
name: dd-instrument-sourcemaps
description: "Configure frontend source map generation and upload to Datadog using Debug IDs via @datadog/{vite,webpack,rspack,rollup,esbuild}-plugin@^3.3.0 or @datadog/datadog-ci@^5.24.0 (Next.js and CLI esbuild). Default sourcemap setup for Browser SDK >= 7.6.0 without requiring service, releaseVersion, or minifiedPathPrefix. Not for setting up Browser RUM itself (use dd-instrument-rum) or legacy service/version matching (use dd-browser-sdk/setup-sourcemaps)."
metadata:
  version: "1.0.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,browser-sdk,rum,error-tracking,sourcemaps,debug-id,build-plugin,webpack,vite,rollup,esbuild,rspack,nextjs
---

# Datadog Frontend Source Maps (Debug ID Mode)

Configures frontend builds to emit source maps, inject Debug IDs into bundles and `.map` files, and upload them to Datadog when `DATADOG_API_KEY` (or `DD_API_KEY`) is set at build time.

## How it works

Debug ID mode embeds a `ddDebugId` (`DD_SOURCE_CODE_CONTEXT`) into each generated JS bundle and matching `.map` file. Datadog matches stack traces using that Debug ID, so **do not** collect, require, or configure `service`, `releaseVersion`, or `minifiedPathPrefix`, and **do not** require `datadogRum.init()` to define them—all three belong only to legacy URL-prefix matching (see `dd-browser-sdk/setup-sourcemaps` for older Browser SDKs `< 7.6.0`).

Two switches turn this on:
1. **Source map emission** in the bundler or framework (`sourcemap`, `devtool`, or `productionBrowserSourceMaps`).
2. **Debug ID injection + gated upload** via `@datadog/<bundler>-plugin@^3.3.0` (`sourcemaps: { debugId: true, upload: Boolean(...) }`) or `@datadog/datadog-ci@^5.24.0` (`sourcemaps inject` + `sourcemaps upload --debug-id`).

## Set up

Copy this checklist and tick items off as you go:
- [ ] 1. Locate app(s) and detect bundler, config format, and existing setup
- [ ] 2. Install `@datadog/<bundler>-plugin@^3.3.0` or `@datadog/datadog-ci@^5.24.0`
- [ ] 3. Enable source map emission (preserve `'hidden'` / `'hidden-source-map'`)
- [ ] 4. Wire Debug ID injection and env-gated upload
- [ ] 5. Identify CI/deploy secret location (no committed keys or `.env` writes)
- [ ] 6. Verify `.map` files and `ddDebugId` output with API keys unset

### 1. Inspect project, monorepo, and existing setup

Check the repo root first, then `apps/*` and `packages/*` if no bundler or Next.js config is at root:

```bash
find . -maxdepth 3 -not -path '*/node_modules/*' -not -path '*/.next/*' -not -path '*/dist/*' \
  \( -name 'vite.config.*' -o -name 'webpack.config.*' -o -name 'rspack.config.*' \
  -o -name 'rollup.config.*' -o -name 'esbuild.config.*' -o -name 'next.config.*' \)
```

- **Unsupported or missing bundler:** If no supported bundler config, `esbuild` build script, or `next.config.*` is detected, stop without editing files or introducing a bundler and report the unsupported setup.
- **Monorepos:** If multiple apps under `apps/*` or `packages/*` have separate frontend configs and no target was named, ask which app to instrument; when you cannot ask, list the detected apps and stop rather than guessing.
- **Bundler and version ranges:** Read `package.json` in the target app and workspace root:
  - Vite (`>= 5 <= 8`): `@datadog/vite-plugin` (`datadogVitePlugin`)
  - webpack (`>= 5 < 6`): `@datadog/webpack-plugin` (`datadogWebpackPlugin`)
  - Rspack (`1.x` or `2.x`): `@datadog/rspack-plugin` (`datadogRspackPlugin`)
  - Rollup (`>= 3 < 5`): `@datadog/rollup-plugin` (`datadogRollupPlugin`)
  - esbuild (`esbuild.config.*` or JS/TS build script): `@datadog/esbuild-plugin` (`datadogEsbuildPlugin`)
  - Next.js / Turbopack (`next.config.*`) or CLI-only `esbuild` in `package.json`: `@datadog/datadog-ci@^5.24.0`
  - If a bundler version is outside its supported range, stop and report the constraint.
- **Config syntax and existing setup:** Handle `.{js,ts,mjs,cjs,mts,cts}`, ESM (`import`) vs CJS (`require`), and `defineConfig(...)` or function configs. If `@datadog/*-plugin` or `datadog-ci sourcemaps` is already present, update it in place instead of adding a duplicate entry.

### 2. Install the dev dependency

Use the project's package manager (`npm install -D`, `yarn add -D`, `pnpm add -D`, or `bun add -d`) to add `@datadog/<bundler>-plugin@^3.3.0` (top-level `sourcemaps.debugId` first shipped in `3.3.0`; `3.0–3.2` do not recognize it, and `2.x` ignores env keys) or `@datadog/datadog-ci@^5.24.0` (`sourcemaps inject` first shipped in `5.24.0`) to `devDependencies`.

If the project already has `@datadog/<bundler>-plugin` or `@datadog/datadog-ci` installed, check the resolved version (`npm ls @datadog/<bundler>-plugin` or `npm ls @datadog/datadog-ci`) and upgrade it to `>= 3.3.0` / `>= 5.24.0` before editing the config.

### 3. Enable source map emission

Preserve `'hidden'` (`build.sourcemap: 'hidden'`, `output.sourcemap: 'hidden'`, `sourcemap: 'hidden'`) or `'hidden-source-map'` (`devtool: 'hidden-source-map'`) if already configured so deliberate hidden-map choices remain intact. Otherwise configure:

| Target | Setting |
|---|---|
| Vite | `build: { sourcemap: true }` |
| webpack / Rspack | `devtool: 'source-map'` |
| Rollup | `output: { sourcemap: true }` |
| esbuild (JS/TS) | `sourcemap: true` |
| esbuild (CLI) | `--sourcemap` |
| Next.js | `productionBrowserSourceMaps: true` in `next.config.*` |

### 4. Wire Debug ID injection and gated upload

**Build plugins (`vite`, `webpack`, `rspack`, `rollup`, `esbuild` JS/TS):**
Register the plugin **first** in `plugins` (at index 0, including inside `defineConfig(...)` or function configs) with top-level `sourcemaps`:

```js
// ESM example (vite.config.ts) — use require() for CJS projects or .cjs files
import { defineConfig } from 'vite';
import { datadogVitePlugin } from '@datadog/vite-plugin';

export default defineConfig({
  build: { sourcemap: true },
  plugins: [
    datadogVitePlugin({
      sourcemaps: {
        debugId: true,
        upload: Boolean(process.env.DATADOG_API_KEY || process.env.DD_API_KEY),
      },
    }),
  ],
});
```

- **Avoid** legacy `errorTracking.sourcemaps` without `debugId: true` (that form requires `service`, `releaseVersion`, and `minifiedPathPrefix`; an existing `errorTracking: { sourcemaps: { debugId: true } }` setup is already valid Debug ID mode and needs no migration), **avoid** `dryRun: true` (unreliable across plugin versions; env-gated `upload` is deterministic), and **never** commit `apiKey` literals because committed keys leak credentials.

**Next.js / Turbopack (`next.config.*`):**
Respect custom `distDir` in `next.config.*` (default `.next`), enable `productionBrowserSourceMaps: true`, and chain `datadog-ci` in the `build` script:

```json
{
  "scripts": {
    "build": "next build && datadog-ci sourcemaps inject .next/static && if [ -n \"${DATADOG_API_KEY:-}${DD_API_KEY:-}\" ]; then datadog-ci sourcemaps upload .next/static --debug-id; fi"
  }
}
```

Replace `.next` with `<distDir>` when customized.

**CLI-only esbuild:**
Ensure `--sourcemap` and `--outdir=<outdir>` (or `--outfile`) are passed, then chain `datadog-ci sourcemaps inject <outdir>` and `if [ -n "${DATADOG_API_KEY:-}${DD_API_KEY:-}" ]; then datadog-ci sourcemaps upload <outdir> --debug-id; fi` in the `build` script.

### 5. Build environment variables

Uploads use `DATADOG_API_KEY` (secret; `DD_API_KEY` also works) and `DATADOG_SITE` (for non-US1 orgs, e.g., `datadoghq.eu`, `us3.datadoghq.com`, `us5.datadoghq.com`, `ap1.datadoghq.com`, `ap2.datadoghq.com`, `ddog-gov.com`).

Inspect `.github/workflows/*.yml`, `.gitlab-ci.yml`, `vercel.json`, `netlify.toml`, and `Dockerfile` to tell the user where to configure `DATADOG_API_KEY` (and `DATADOG_SITE` if non-US1). **Never** commit keys or write them to `.env` files, because `.env` files can be committed or exposed during frontend builds.

### 6. Verify locally (no upload)

Run the production build with both key variables unset so no local credential triggers an upload:

```bash
env -u DATADOG_API_KEY -u DD_API_KEY <build command>
```

Check the output directory (`dist/`, `build/`, `<distDir>/static/`, or `<outdir>/`):
1. `.map` files exist: `find <output_dir> -name '*.map' | head -n 5`
2. Built `.js`/`.mjs` bundles contain `ddDebugId` (`DD_SOURCE_CODE_CONTEXT`):
   `find <output_dir> \( -name '*.js' -o -name '*.mjs' \) -exec grep -l -E "ddDebugId|DD_SOURCE_CODE_CONTEXT" {} + | head -n 5`

## Verify and view

Record the highest evidence level reached:
1. **Configuration changed:** plugin or `datadog-ci` and source map settings saved.
2. **Build and Debug IDs verified:** `env -u DATADOG_API_KEY -u DD_API_KEY <build command>` passed, `.map` files exist, and `.js`/`.mjs` bundles contain `ddDebugId`.
3. **Upload executed:** CI or an approved build with `DATADOG_API_KEY` uploaded `.map` files.
4. **Un-minified stack traces in Datadog:** deployed browser errors resolve to original source lines.

Map `DATADOG_SITE` (default `datadoghq.com`) to `APP_HOST`: `app.datadoghq.com` (US1), `app.datadoghq.eu` (EU1), `app.ddog-gov.com` (US1-FED), or `<DATADOG_SITE>` directly for `us3`/`us5`/`ap1`/`ap2`.

End with this summary:

```text
Sourcemaps (Debug ID): configured | updated
Target: <app path> (<bundler or framework>)
Changed: <files>
Secrets to set in <detected CI/deploy provider>: DATADOG_API_KEY (and DATADOG_SITE if non-US1)
Evidence: <highest level reached>; not checked: <remaining levels>
View: https://<APP_HOST>/source-code/setup/sourcemaps (and https://<APP_HOST>/error-tracking)
```

## Gotchas

| Mistake | Symptom | Fix |
|---|---|---|
| Using `errorTracking.sourcemaps` without `debugId: true` | Legacy form requires `service`, `releaseVersion`, and `minifiedPathPrefix` | Use top-level `sourcemaps: { debugId: true, upload: Boolean(...) }` (existing `errorTracking.sourcemaps.debugId: true` is also valid) |
| Installing `@datadog/*-plugin@<3.3.0` | `2.x` ignores env keys; `3.0–3.2` do not support top-level `sourcemaps.debugId` | Upgrade to `@datadog/<bundler>-plugin@^3.3.0` |
| Installing `@datadog/datadog-ci@<5.24.0` | `sourcemaps inject` is unavailable before `5.24.0` | Upgrade to `@datadog/datadog-ci@^5.24.0` |
| Overwriting `'hidden'` / `'hidden-source-map'` | Exposes `sourceMappingURL` publicly | Keep existing hidden sourcemap settings |
| Pointing `datadog-ci` at `.next` instead of `<distDir>/static` | Misses client chunks or scans server files | Target `<distDir>/static` (`.next/static` by default) |
| Relying on `dryRun: true` for safe testing | Some versions upload anyway if key is set | Test with `env -u DATADOG_API_KEY -u DD_API_KEY <build command>` |

## Verification checklist

- [ ] Target app located (root or `apps/*` / `packages/*`) and bundler version checked
- [ ] No `service`, `releaseVersion`, or `minifiedPathPrefix` added or required
- [ ] `@datadog/<bundler>-plugin@^3.3.0` or `@datadog/datadog-ci@^5.24.0` in `devDependencies` (verified `>= 3.3.0` / `>= 5.24.0`)
- [ ] Source map emission enabled (`'hidden'` / `'hidden-source-map'` preserved)
- [ ] Plugin registered first with `sourcemaps: { debugId: true, upload: Boolean(process.env.DATADOG_API_KEY || process.env.DD_API_KEY) }`, or Next.js/CLI esbuild chained with `datadog-ci sourcemaps inject` + gated `upload --debug-id`
- [ ] No API keys committed or written to `.env` files; CI/deploy secret target reported
- [ ] `env -u DATADOG_API_KEY -u DD_API_KEY <build command>` passes, `.map` files exist, and `.js`/`.mjs` bundles contain `ddDebugId`
