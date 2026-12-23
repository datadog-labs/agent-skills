---
name: dd-instrument-shipdog
description: Datadog Shipdog setup for a Python or Node.js backend, with traces and logs sent straight to Datadog, Live Debugger, and RUM for its browser frontend. Use to set up or onboard to Shipdog, add logpoints or see live variable values, fix Live Debugger, or send traces and logs without an Agent. Not for installing the Agent or adding log statements.
metadata:
  version: "0.16.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,shipdog,live-debugger,apm,logs,agentless,python,nodejs,vercel
  alwaysApply: "false"
---

# Datadog Shipdog setup

Shipdog gives a team traces, logs, and Live Debugger for their backend, and RUM for the browser app in front of it. This skill sets up one service for it, and its frontend. Today that means Python or Node.js in agentless mode: the tracer sends straight to Datadog with no Agent ([Node.js](https://docs.datadoghq.com/tracing/trace_collection/library_config/nodejs/#agentless-mode), [Python](https://docs.datadoghq.com/tracing/trace_collection/library_config/python/#agentless-mode)).

Live Debugger is the only Dynamic Instrumentation feature in scope. Its tracer switch is `DD_DYNAMIC_INSTRUMENTATION_ENABLED` (step 2); don't set up other Dynamic Instrumentation probes or suggest them in the report.

## Stop checks, before anything else

Run these before reading the project, editing a file, or installing anything. If one fails, reply with only its line, change nothing, and end.

1. **dd-git-tagging:** this skill needs it. It's present only when it's installed or its text is included in your prompt; a prompt that lists the installed skills without it means it's missing. If it's missing, reply `Not set up: dd-instrument-shipdog needs the dd-git-tagging skill installed alongside it.` Don't set Git metadata yourself (`DD_GIT_*`, `DD_TAGS` with git keys) or install the tracer.
2. **Site:** Live Debugger isn't available on the US1-FED or US2-FED sites. If `DD_SITE` is `ddog-gov.com` or `us2.ddog-gov.com`, reply `Not set up: Shipdog isn't available on <site>.`

## Rules

- A skill this one names counts as available when it's installed or when its text is included in your prompt. Follow included text directly; a Skill tool not listing it doesn't make it missing.
- Read the entrypoint, manifests, and deploy files before editing.
- Never write the API key value into a committed file, and never print it.
- One tracer init. If the project already loads `ddtrace`/`dd-trace`, keep that load and fix its version and settings, so the tracer's settings come from one place.
- Add dependencies to the manifest the deploy installs from, not only the local environment. Keep `node_modules/` and virtualenvs in `.gitignore`.
- Edit only what the setup needs. Route logs through a logger the tracer sends (see the language file). A browser frontend gets RUM (**Frontend: RUM**).
- Done means verified (step 4). If something blocks verification, report the blocker.
- Write `Verified` only with step 4's evidence from this session: the script's `status=verified`, or this service's logpoint firing through the MCP tools after the org check. Never verify through a stand-in, such as a local agentless copy of the service. Otherwise report it as not verified, with the steps.

## 0. Check runtime and Git provider

Before installing anything, identify the service and check what runs it. If there are several services, ask which one.

- **Command-line tool:** if nothing listens for requests and people run it in a terminal (a `bin` entry or an argument parser), reply `Not set up: this is a command-line tool, not a service for Shipdog to instrument.` and change nothing. If it calls an LLM SDK, add the LLM Observability line from **Other products**.
- **No backend:** if nothing serves requests (the only scripts run `vite`, `vite dev`, or `vite preview` and there's no server code, such as SvelteKit `+server`/`+page.server` files, a Node adapter, or a server entrypoint; a Next.js app with `output: 'export'`, or with no route handlers, `pages/api/`, server actions, database client, or server code that runs per request such as `getServerSideProps` or `cookies()`), there is nothing for the tracer: skip steps 1 to 4, set up the browser app in **Frontend: RUM**, and say in the report that the project has no backend code for traces or Live Debugger. With no browser app either, reply `Not set up: this project has no backend or browser code for Shipdog to instrument.` and change nothing. Never add a route or start a server just to have something to verify.
- **Runtime:** check what launches the deployed server, not just the local scripts or lockfile. This setup supports only Python and Node.js. If the deploy runs Bun, say it's unsupported and stop without edits, even if Node.js runs locally. Tell the user to switch the deployed runtime to Node.js (including the image if it uses one), then rerun setup. For Python, look for `requirements.txt`, `pyproject.toml`, or `Pipfile` and read `references/python.md`. For Node.js, look for `package.json` and a Node.js server entrypoint (a framework server such as `next start` counts), then read `references/nodejs.md`. For other runtimes, including Deno, stop without edits and name the supported runtimes.
- **AWS Lambda:** if the service deploys as Lambda functions (`serverless.yml` with `provider.name: aws`, a SAM `template.yaml` with `AWS::Serverless::Function`, CDK or Terraform Lambda resources, or an app wrapped in Mangum or `serverless-http`), stop without making changes, even when a Dockerfile or compose file runs it locally. Lambda freezes the process between invocations, so an agentless tracer loses data; Datadog instruments Lambda with its extension instead. Reply `Not set up: <service> runs on AWS Lambda, which this setup doesn't cover. Use dd-instrument-lambda: npx skills add datadog-labs/agent-skills --skill dd-instrument-lambda -g -y`, then name the files that show Lambda. Leave which Datadog features work on Lambda to `dd-instrument-lambda`.

Live Debugger places logpoints by file and line, so Datadog must see the service's source. [Source code integration](https://docs.datadoghq.com/source_code/) has two halves: connecting the Git provider to Datadog (`dd-github-onboarding` for GitHub, now), and tagging the service's telemetry with the commit (`dd-git-tagging`, in step 2). For a GitHub repo (`git config --get remote.origin.url`), connect GitHub as best effort; it never blocks the setup:

- If `dd-github-onboarding` isn't available, install it: `npx skills add datadog-labs/agent-skills --skill dd-github-onboarding -g -y`, then read the `SKILL.md` it installed.
- Run its `accounts --json` check with `--site <DD_SITE>`, which also works from `DD_API_KEY` and `DD_APP_KEY` when `pup` isn't signed in. Don't ask the skill's questions, start its `wait` poll, or wait for the user. A connection only helps if it covers this repo, so match the remote's owner (`acme` in `github.com/acme/api`), ignoring case, against the accounts and installations it lists:
  - **Owner is a connected account:** connected. Say so in the report.
  - **Owner's installation is `NOT_LINKED_LINKABLE`:** the user already installed the app there, so run `link <installation_id> --site <DD_SITE>` instead of a new install, and report it. If the link fails, warn with its error, as in the next bullet.
  - **Owner's installation has another status**, such as `NOT_LINKED_MISSING_PERMISSIONS` or suspended: don't start a new install. Warn in the report with the status and its fix: someone who owns the GitHub org links it from **Integrations → GitHub**, or an owner unsuspends the app on GitHub.
  - **Owner not listed:** not connected; defer `authorize` until step 5. If other accounts are connected, warn: `GitHub is connected for <accounts>, but not for <owner>, which owns this repo, so Live Debugger can't show this repo's code yet.`
- If skill installation is refused or fails, `pup` is missing, or the check errors, report why and give a follow-up: install and run the skill, or connect GitHub under **Integrations → GitHub** in Datadog.

For another provider, tell the user to connect it under **Integrations** in Datadog. Continue either way, and say in the report which happened.

## 1. Inspect

- **Launch commands:** every place the service starts (`scripts.start`, `Procfile`, Dockerfile `CMD`, compose, Kubernetes, a gunicorn/uvicorn command). Each one gets the tracer.
  - Instrument platform launch overrides as well as launch paths still used locally or elsewhere: Render `startCommand` for native services or `dockerCommand` for Docker, Fly `[processes]`, and Railway `startCommand`. Put the tracer (`ddtrace-run` or the Node flag) in the effective command, or use `NODE_OPTIONS` in the runtime environment. Deployed commands get the key from the platform, so never require a local env file there.
  - If the platform has no config in the repo, confirm the platform, runtime, and launch command from the project or ask the user. A URL in the README could be a demo; confirm it belongs to this service.
  - **Render, native:** give the full **Settings → Start Command** to paste, keeping the real entrypoint and options. For compiled TypeScript built to `dist/index.js`: `DD_GIT_COMMIT_SHA="$RENDER_GIT_COMMIT" DD_VERSION="$RENDER_GIT_COMMIT" node --enable-source-maps --import dd-trace/initialize.mjs dist/index.js`.
  - **Render, Docker:** instrument the Dockerfile launcher unless a **Docker Command** override is active. If there's an override, give the replacement command for that field.
  - **Railway, Dockerfile or image overrides:** use a shell so the variables expand and the first assignment isn't treated as the executable. For compiled TypeScript built to `dist/index.js`: `/bin/sh -c 'DD_GIT_COMMIT_SHA="$RAILWAY_GIT_COMMIT_SHA" DD_VERSION="$RAILWAY_GIT_COMMIT_SHA" exec node --enable-source-maps --import dd-trace/initialize.mjs dist/index.js'`. Keep the real entrypoint and options.
  - Give the user the settings for the platform's runtime environment, including `DD_API_KEY`, then say to redeploy and run the verification command with the deployed `DD_ENV`. If the deployed command calls a project script such as `npm start`, make its Git and environment defaults apply only when unset or empty. A local `git rev-parse` or `DD_ENV=dev` must not replace values inherited from the deploy. Say which dashboard changes still need to be made.
  - For Docker builds that copy project files, including builds run directly in CI, keep the local key file out of every build context that could copy it. Add its exact context-relative path (for example, `backend/.env.local`) to the effective ignore file: `<Dockerfile>.dockerignore` if present, otherwise the context's `.dockerignore`. Do this even if the user hasn't created the key file yet. Keep secret-free examples.
- **Vercel:** the project deploys to Vercel when `.vercel/project.json` exists, CI runs `vercel deploy` or an implicit deploy such as `vercel --prod` or `vercel --prebuilt`, the environment has `VERCEL=1`, or the user says so. Then read `references/vercel.md` before step 2: Vercel is the deploy that counts even when a Dockerfile or other launch path also exists, its traces check replaces step 4's logpoint, and its report line replaces `Verified`. A `vercel.json`, `vercel pull`, or `vercel build` alone isn't evidence of a deploy.
- **Scale to zero:** the tracer polls for logpoints only while an instance runs. When the app stops idle instances (`fly.toml` with `auto_stop_machines` set to `"stop"` or `"suspend"` and `min_machines_running = 0`, a free Render plan, Railway's sleep setting, Replit Autoscale), verify as usual and say in the report that logpoints only reach a running instance. Don't change the setting: it costs the user money.
- **Agent:** decide this yourself; don't ask. Grep the project for `DD_AGENT_HOST`, `DD_TRACE_AGENT_URL`, `DD_TRACE_AGENT_PORT`, a `datadog/agent` image, or a Datadog Helm chart, and run `curl -s -m 2 http://localhost:8126/info`.
  - No Agent anywhere (the normal Shipdog case): go agentless.
  - Project config sends to an Agent (any signal above, whether or not it answers): keep it. Never set `DD_AGENTLESS_ENABLED`, log submission, or `DD_API_KEY` in the app, and never remove or change its Agent host, port, or URL. `curl` its `/info` at the configured host and port, then read `references/agent.md`: it covers a ready Agent, an old or unready one, and one that doesn't answer from here. This decision holds for the whole run: an Agent that stops answering later is case 3 there, never a reason to go agentless.
  - An Agent answers locally but the project doesn't use it: a local Agent says nothing about where the service deploys. Go agentless and mention it in the report.
- **Logging library:** Node.js `winston`/`pino`/`bunyan` or only `console.log`; Python `logging`/`structlog`, `loguru`, or only `print`.
- **Existing values** of the variables in step 2. Reuse them.
- **MCP tools and debug skill (required, every run):** run the `dd-coding-agent-mcp` skill now, for every coding agent the user has.
  - Have it install the two skills bundled here: `assets/skills/datadog-debug.md` and `assets/skills/shipdog.md`.
  - Have it give every agent's Datadog MCP entry Shipdog's toolsets (below): add an entry where there's none, and add missing toolsets to an existing one while keeping the ones already on. No agent should get the skills without the tools they point to.
  - It only writes config and copies files on the user's machine, so it needs no sign-in and no Datadog MCP tools in your own session. Run it even when you don't have those tools.
  - If those writes are refused, don't retry them another way; give the **For your developers** commands from the report as the follow-up instead.
  - If `dd-coding-agent-mcp` isn't available, do neither yourself: finish the setup, verify with **No MCP tools** if the tools are missing, and add this to the report's follow-ups: `Warning: the dd-coding-agent-mcp skill is missing, so the Datadog MCP tools and the datadog-debug and shipdog skills weren't set up. Install it from https://github.com/datadog-labs/agent-skills and rerun.`
  - The user reloads and signs in later; don't wait on them. Step 4 verifies with a script, so missing tools never stop the setup. List the steps that skill reported as follow-ups.

  | Shipdog product | Toolset |
  |---|---|
  | Logs search and verification | `core` |
  | Traces | `apm` |
  | Errors from the service | `error-tracking` |
  | Live Debugger logpoints and snapshots | `live-debugger` |
  | Watching merged PRs and their release verdicts | `bits-release` |

  Ask for all five: `core,apm,error-tracking,live-debugger,bits-release`.

## 2. Configure

Set these where the service's runtime environment is defined (Dockerfile `ENV`, compose, Kubernetes, platform config). With no deploy config, put them in the launch command itself; the language file shows how. With an Agent (step 1), `references/agent.md` says which rows to leave out.

| Variable | Value |
|---|---|
| `DD_AGENTLESS_ENABLED` | `true`: send straight to Datadog, no Agent |
| `DD_DYNAMIC_INSTRUMENTATION_ENABLED` | `true`: Live Debugger on from startup (the tracer reads this one setting for it) |
| Log submission | Node.js `DD_AGENTLESS_LOG_SUBMISSION_ENABLED=true`; Python: the OpenTelemetry log settings in `python.md` |
| `DD_SITE` | the org's site, such as `datadoghq.com` or `datadoghq.eu`; see **API key and site** |
| `DD_SERVICE` | package or project name, lowercase with hyphens |
| `DD_ENV` | `dev` unless one exists (see redaction below) |
| `DD_VERSION` | the full commit SHA, the same value as `DD_GIT_COMMIT_SHA` below (set both from one variable at build or launch). Bits Release spots deploys by version, so it must map to one commit: never the app's version field, which repeats across deploys, unless every release bumps it and tags its commit |
| `DD_API_KEY` | secret; see **API key and site** |

**Git metadata** ties telemetry and logpoints to source. Run the `dd-git-tagging` skill with `DD_SERVICE` and `DD_ENV`. Until the service runs, its check reports `no_spans`, so do its inspect and configure steps now, in the same files as the variables above. Step 4's script confirms the tags; run `dd-git-tagging`'s own check only when you verify without the script.

**API key and site:** this skill doesn't create accounts or keys. Reuse `DD_API_KEY` and `DD_SITE` from the environment, an env file, or deploy secrets. If either is missing, run the `dd-account-setup` skill first (the onboarding orchestrator already does), or ask the user for them. For local runs, use the key already exported to the process when available. Otherwise prefer the first existing untracked file from `.env.local`, `.env.development.local`, `.env.development`, `.env`; if none exists, prefer creating an untracked `.env` or `.env.local`. Check the exact path with `git ls-files --error-unmatch -- <file>` before every write, including fallback paths. A tracked file stays tracked even after it's added to `.gitignore`. Confirm Git and Docker ignore the chosen file before putting the key there. If no candidate can be kept untracked and ignored, don't write a key file: ask the user to supply `DD_API_KEY` in the process environment. Keep existing env-file flags that load application settings. Remove only flags added solely to load the Datadog key; if you add a flag for a safe key file, don't replace the application's existing env files. Keep only secrets there; everything else goes in committed config so a fresh clone starts. For deploys, name the exact place for the key on the platform the project deploys to, and say to redeploy afterwards: Vercel, the project's **Environment Variables**; Render, the service's **Environment** page (a new `sync: false` key in an existing `render.yaml` is never prompted for); Railway, a service variable, sealed; Fly.io, `fly secrets set DD_API_KEY=...`; Replit, **Secrets** and the deployment's production secrets; an image built in CI, a CI secret passed when the container starts, never baked into the image.

**Redaction:** Shipdog orgs show variable values by default. Other orgs redact all but numbers and booleans in environments not named like pre-production (`dev`, `staging`, `test`, `qa`), and the MCP tools refuse logpoints there. Never rename a real production env to dodge it; tell the user someone with `live_debugger_redaction_write` can switch it to Targeted mode on the Live Debugger settings page.

Then follow the language file.

For Fly.io, if the Dockerfile gets its commit from a build arg, pass the current SHA through the existing deploy command. If the user deploys manually, include the command that passes it in the report (`fly deploy --build-arg GIT_SHA="$(git rev-parse HEAD)"`, using the Dockerfile's arg name). Declaring `ARG` alone leaves the deployed commit tag empty.

## 3. Run

Start the service with the edited launch command and leave it running. Hit an endpoint every few seconds through step 4: Live Debugger sees a service only after the tracer reports it, up to a minute after the first request.

## 4. Verify

**Script first.** Run this skill's `scripts/verify_shipdog.mjs` (Node.js 18 or newer) with the project root as the working directory, while the service keeps getting requests. Like the launch commands, it uses an exported `DD_API_KEY`, else the one in the project's env file:

```sh
node <this skill's folder>/scripts/verify_shipdog.mjs --service <DD_SERVICE> --env <DD_ENV> --file <path from the repo root> --line <executable line in a request handler>
```

Python: pass `--method <handler name>` instead of `--line`. Compiled TypeScript: pass the `.ts` source file, not the build output.

The script needs `DD_SITE`, the service's `DD_API_KEY`, and `DD_ACCESS_TOKEN` (or `DD_APP_KEY`) in the environment, and never prints them. Live Debugger accepts application key logins only from Datadog's own orgs. Prefer the token and never create an application key just to verify.

The script confirms the service's key and those credentials belong to the same org, places a logpoint through the Datadog MCP server, waits up to three minutes for its snapshot, and disables the logpoint. A slow run takes about six minutes, so give the command a 10-minute timeout; if your shell kills it sooner, it still disables the logpoint. Act on its exit code and quote the reason from its last line (`SHIPDOG_VERIFY status=...`):

| Exit | Do |
|---|---|
| 0 `verified` | Report `Verified`, with the event id. The same line confirms app logs (`logs=seen`) and Git metadata from the snapshot's tags (`git=tagged` with the commit, and `version_is_commit=yes`). `span_git=tagged` means the service's spans carry that commit and the repository too. Report `logs=none`, `git=untagged`, or `version_is_commit=no` as a follow-up with the value it shows; fix the wiring and rerun where you can. For `span_git`: `untagged` (spans lack that commit or the repository) means fix `DD_GIT_*` and rerun; `no_spans` means send more requests and rerun; `unknown` means the credentials can't search spans, so report it. |
| 2 `not_reporting` | Recheck that the variables reach the process, the key, and the site. Send requests and rerun once. |
| 3 `org_mismatch` | Stop. Report that the org check couldn't confirm a match, and quote the script's reason. Don't swap keys yourself. |
| 4 `blocked` | An org setting or permission blocks Live Debugger. Relay the reason and stop. If the server names a missing permission, ask an admin to check that permission on the verifying credentials. |
| 5 `no_snapshot` | Pick a line every request hits, send requests, and rerun once. If it still fails and the reason says the org-check log wasn't searchable either, report both possible causes, the line never ran or logs from the key are hidden (index exclusion, log restriction, or quota), with the setup otherwise in place. |
| 1 `usage` | No application key or token: use **MCP tools** below. Keys rejected (HTTP 401/403 in the reason): report it and stop. |
| 6 `error` | Anything else, such as a network failure. Use **MCP tools** below if you have them; otherwise report `Not verified` with the reason. |
| 7 `oauth_required` | Live Debugger refuses application key logins for this org. Verify with **MCP tools** below, which sign in with OAuth, or rerun with `DD_ACCESS_TOKEN`; don't retry with another application key. |

**MCP tools** (no application key, such as after a browser sign-in). Check the org first: the sign-in uses whichever org the browser was in. Run `node <this skill's folder>/scripts/verify_shipdog.mjs marker --service <DD_SERVICE>`, then `search_datadog_logs` for the marker it prints, and nothing else (last 15 minutes), retrying for up to two minutes. Another org can have a service with the same name, so finding the service's logs proves nothing. Not found: stop and report `Not verified: the Datadog MCP sign-in is for a different org than the service's API key.` Tell the user to sign the Datadog server in to the org that owns the key (`/mcp` in Claude Code: clear its sign-in, then authenticate), in a private window if the browser is signed in elsewhere, and rerun. If that server is one they use for another org every day, have them disable it for this project and add a project-level Datadog entry signed in to the key's org, so their usual sign-in keeps working. Found:

1. `create_debugger_session` (`session_name: "Shipdog setup check"`). Keep `session_id`.
2. `discover_datadog_logpoint` with `service_name` = `DD_SERVICE`. If the service is missing or not enabled, send requests, wait 30 seconds, retry up to three times.
3. `create_datadog_logpoint` with `service_name` and `environment` as discover returned them, `file_path` relative to the repo root, the `session_id`, a `purpose`, and a `message_template` interpolating one variable in scope. Python: `logpoint_type: method` with `method_name` when discover lists `method_logpoints`. Node.js: `line` with an executable `line_number` inside the handler. A "not reported active yet" warning is normal. On an error, call `list_datadog_session_logpoints` before retrying: the logpoint may exist anyway.
4. Keep sending requests. Poll `list_datadog_session_logpoints` until the status is `active` and `last_fired_at` is set (up to two minutes).
5. Run the returned `logs_query` through `search_datadog_logs` (last 15 minutes, `extra_fields: ["event_id"]`, without which ids are omitted). Pass an event id (starts with `AwAA`) to `get_datadog_debugger_snapshot` and confirm variable values. No log search tool: give the user the `logs_url` and treat `last_fired_at` as the pass.
6. `disable_datadog_logpoints` with the `session_id`.

| Error says | Do |
|---|---|
| MCP write is not enabled | An org admin turns it on under **Organization Settings → MCP Server**. Stop and report. |
| Remote Configuration is not currently available | An org admin enables it under **Organization Settings → Remote Configuration**. Stop and report. |
| missing permission (`live_debugger_write`, `mcp_write`) | Report it. Stop. |
| strict redaction mode | See **Redaction**. Stop and report. |
| service not found / no instances | Recheck that the variables reach the process, the key, and the site. Send more requests. |

**Neither** (no application key and no MCP tools): count the setup as a soft success and don't wait on the user. Lead the report with `Set up, not verified in Datadog: no application key or Datadog MCP tools to place a logpoint.`, then these steps: open Live Debugger in Datadog, start a Debug Session on the service and env, add a logpoint on the handler, send a request, and look for a snapshot with variable values.

**Logs:** without the script, make the app log a line, then search logs for `service:<DD_SERVICE> -source:(dd_debugger OR shipdog-verify)` (snapshots and the org-check marker are logs too), with `search_datadog_logs` or the [Search logs](https://docs.datadoghq.com/api/latest/logs/#search-logs-post) API. A line should appear within a couple of minutes. None means the logs aren't reaching a logger the tracer sends: fix that per the language file and check again.

**Git metadata:** without the script, run `dd-git-tagging`'s confirm step. The skill must be installed (see **Stop checks**), but spans that are still untagged don't fail the setup, since logpoints still work by file path; report it as a follow-up.

## Frontend: RUM

After step 4, if the repo has a browser app (a Vite, Next.js, Nuxt, Angular, Svelte, or plain HTML app the deploy builds, including one the server serves from its build output), set it up with RUM so the user sees both sides:

- Run the `dd-instrument-rum` skill on that app only. If it isn't available, install it: `npx skills add datadog-labs/agent-skills --skill dd-instrument-rum -g -y`, then read the `SKILL.md` it installed. Follow it for the RUM application, credentials, init, and build check; don't set RUM up from memory.
- Hand it the RUM application the user supplied, if any. An existing RUM init means RUM is already set up: keep it as it is.
- A Next.js app that also serves requests gets both: the tracer on the server (steps 1 to 4) and RUM in the browser.
- RUM never blocks the backend setup. If `dd-instrument-rum` stops, such as on a site it doesn't support or without credentials, leave the frontend unchanged and report its reason as a follow-up. Keep `dd-trace` and `ddtrace` out of the frontend and RUM out of the server.

## Other products

Before the report, look for these in the repo; for the CI rows, read the steps in `.github/workflows`, `.gitlab-ci.yml`, or `.circleci/config.yml`, and the scripts they call. Name each match as a follow-up with its skill (`npx skills add datadog-labs/agent-skills --skill <skill> -g -y`); don't set them up, since each touches CI, the frontend build, or the LLM code.

| The repo has | Suggest |
|---|---|
| An LLM SDK: `openai`, `@anthropic-ai/sdk` or `anthropic`, `ai` or `@ai-sdk/*`, `langchain` | LLM Observability (`dd-instrument-llmo`). It uses the same tracer and also sends without an Agent. |
| A CI step that runs tests, including browser tests: `pytest`, `jest`, `vitest`, `mocha`, `playwright test`, `npm test`, or a script that calls them | Test Optimization (`dd-instrument-test-optimization`) |
| A CI step that produces coverage: `coverage report`, `pytest --cov`, `c8`, `nyc`, `vitest --coverage`, a Codecov upload | Code Coverage (`dd-instrument-code-coverage`) |
| A bundled browser app (Vite, webpack, Next.js, Nuxt, Angular) | Source map upload (`dd-instrument-sourcemaps`), so RUM errors show the original code. `dd-instrument-rum` doesn't upload them. |

If one is already set up (`llmobs` in the tracer init or `DD_LLMOBS_*`; `DD_CIVISIBILITY_*`, `dd-trace/ci`, or `datadog-ci junit upload` in CI; `DataDog/coverage-upload-github-action` or `datadog-ci coverage upload` in CI; a `@datadog/*-plugin` or `datadog-ci sourcemaps upload`), say it's already there instead of suggesting it. One line each.

## 5. Report

If step 0 found the repo's owner not listed, run the GitHub helper's `authorize --site <DD_SITE> --json` without `--open` right before sending the report, including a report that ends on a stop in step 4. After an `org_mismatch` stop, skip `authorize`, since its URL may connect GitHub to the wrong org; direct the user to **Integrations → GitHub** in the org that owns the key. Add `--continue` when other accounts are connected: the user still chooses the owner on GitHub's install screen.

- `minted: true`: give the user the URL to open while signed into the same Datadog org. It expires in about five minutes; they can ask their coding agent for a fresh URL. After installing, they can ask their agent to run `accounts --site <DD_SITE>` and, if their installation is unlinked and linkable (`NOT_LINKED_LINKABLE`), `link <installation_id> --site <DD_SITE>`.
- `minted: false` or `authorize` fails: report the helper's reason (`mint_error` or the command error) and direct the user to **Integrations → GitHub** in the same Datadog org. Don't share the public install URL: it can install the app without authorizing Datadog to link it.

Write for someone new to Datadog, in plain language. Never include the key.

1. A one-line result as the final message's first line. On Vercel, use the line from `references/vercel.md`. Elsewhere: `Verified: <service> (env <env>) sends logs to Datadog; Live Debugger captured a snapshot showing <variables>.`, only with the evidence **Rules** asks for. Step 4 checks the service running here, not the deployed one, so when the project has deploy config or names where it deploys, add a second line: `Deployed: not checked yet.`, then the step 4 verification command to run once the deploy is live. Use the deployed service and `DD_ENV`, with `--method <handler name>` for Python or `--line <executable line>` for Node.js. Say its `commit=` should match the deployed commit. On failure: `Not verified: <step> failed with "<error>". <What to do>.` With an existing Agent you couldn't verify through, use the `Set up, not verified: the Agent at <host>:<port> …` line from `references/agent.md` instead, with its real host and port.
2. Each changed file, with why it's needed.
3. The launch command for each place the service runs.
4. The frontend: RUM set up (the file with the init), already there and kept, or skipped and why. Leave this out when there is no browser app.
5. Real follow-ups only, such as connecting the Git provider (step 0), adding `DD_API_KEY` to deploy secrets, or the matches from **Other products**.
6. For each coding agent, whether the Datadog MCP server and the `datadog-debug` and `shipdog` skills were added, or why not.
7. A section headed **For your developers**, since this setup only reaches the user's own coding agents. Each developer runs `npx -y skills add datadog-labs/agent-skills --skill dd-instrument-shipdog --skill dd-coding-agent-mcp -g -y` once, then asks their coding agent to run `dd-coding-agent-mcp` with Shipdog's toolsets and install `datadog-debug` and `shipdog` from `dd-instrument-shipdog`. After a PR merges, they ask it: `Shipdog, watch my PR <number>.`
