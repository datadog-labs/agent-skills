---
name: dd-instrument-shipdog
description: Datadog Shipdog setup for a Python or Node.js backend, with traces and logs sent straight to Datadog (no Agent needed) and Live Debugger, proven with a real logpoint. Use to set up or onboard to Shipdog, add logpoints or see live variable values, fix Live Debugger, or send traces and logs without an Agent. Not for installing the Agent, RUM, or adding log statements.
metadata:
  version: "0.10.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,shipdog,live-debugger,apm,logs,agentless,python,nodejs
  alwaysApply: "false"
---

# Datadog Shipdog backend setup

Shipdog gives a team traces, logs, and Live Debugger for their backend. This skill sets up one service for it. Today that means Python or Node.js in agentless mode: the tracer sends straight to Datadog with no Agent ([Node.js](https://docs.datadoghq.com/tracing/trace_collection/library_config/nodejs/#agentless-mode), [Python](https://docs.datadoghq.com/tracing/trace_collection/library_config/python/#agentless-mode)).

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
- Edit only what the setup needs: the user reviews the diff, and unrelated changes hide the setup. The setup includes routing logs through a logger the tracer sends (the language file). Suggest other products in the report instead, such as RUM (`dd-instrument-rum`) for the frontend.
- Done means verified (step 4). If something blocks verification, report the blocker.
- Write `Verified` only with step 4's evidence from this session: the script's `status=verified`, or this service's logpoint firing through the MCP tools after the org check. Never verify through a stand-in, such as a local agentless copy of the service. Otherwise report it as not verified, with the steps.

## 0. Check runtime and Git provider

Before installing anything, identify the service and check what runs it. If there are several services, ask which one. For Python, look for `requirements.txt`, `pyproject.toml`, or `Pipfile` and read `references/python.md`. For Node.js, look for `package.json` and a Node.js server entrypoint (a framework server such as `next start` counts), then read `references/nodejs.md`. For any other runtime, including Bun, Deno, and browser code, say this setup covers only Python and Node.js and stop without making changes.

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
- **Agent:** decide this yourself; don't ask. Grep the project for `DD_AGENT_HOST`, `DD_TRACE_AGENT_URL`, `DD_TRACE_AGENT_PORT`, a `datadog/agent` image, or a Datadog Helm chart, and run `curl -s -m 2 http://localhost:8126/info`.
  - No Agent anywhere (the normal Shipdog case): go agentless.
  - Project config sends to an Agent (any signal above, whether or not it answers): keep it. Never set `DD_AGENTLESS_ENABLED`, log submission, or `DD_API_KEY` in the app, and never remove or change its Agent host, port, or URL. `curl` its `/info` at the configured host and port, then read `references/agent.md`: it covers a ready Agent, an old or unready one, and one that doesn't answer from here. This decision holds for the whole run: an Agent that stops answering later is case 3 there, never a reason to go agentless.
  - An Agent answers locally but the project doesn't use it: a local Agent says nothing about where the service deploys. Go agentless and mention it in the report.
- **Logging library:** Node.js `winston`/`pino`/`bunyan` or only `console.log`; Python `logging`/`structlog`, `loguru`, or only `print`.
- **Existing values** of the variables in step 2. Reuse them.
- **MCP tools and debug skill (required):** run the `dd-coding-agent-mcp` skill now, for every coding agent the user has. Every time, have it install `assets/skills/datadog-debug.md` and `assets/skills/shipdog.md` from this skill's folder, so later sessions know which Datadog skill fits a problem on this service and how to watch a merged PR's release. Also have it check every agent's Datadog MCP entry: add one with Shipdog's toolsets (below) where it's missing, and add any missing Shipdog toolsets to an existing entry while keeping the ones already on, so no agent gets the skill without the tools it points to. It only writes config and copies a file on the user's machine: it needs no sign-in from you and no Datadog MCP tools in your own session, so run it even where those tools aren't available, such as a setup CLI. `datadog-debug` and `shipdog` are skills this skill ships, not missing ones. Never skip this step. If those writes are refused (a setup tool that keeps you inside the project, a permission prompt nobody answers, or a "sensitive file" error), don't retry them another way or point at files on your machine; add this follow-up instead: install the skills with `npx -y skills add datadog-labs/agent-skills --skill dd-instrument-shipdog --skill dd-coding-agent-mcp -g -y`, then ask the coding agent to run `dd-coding-agent-mcp` with Shipdog's toolsets and install `datadog-debug` and `shipdog` from `dd-instrument-shipdog`. If that skill isn't available, do neither yourself: finish the setup, verify with **No MCP tools** if the tools are missing, and add a warning to the report's follow-ups (`Warning: the dd-coding-agent-mcp skill is missing, so the Datadog MCP tools and the datadog-debug and shipdog skills weren't set up. Install it from https://github.com/datadog-labs/agent-skills and rerun.`). The user's reload and any sign-in happen later; don't wait on them. Step 4 verifies with a script, so missing tools never stop the setup; list the steps that skill reported as a follow-up.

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

**API key and site:** this skill doesn't create accounts or keys. Reuse `DD_API_KEY` and `DD_SITE` from the environment, an env file, or deploy secrets. If either is missing, run the `dd-account-setup` skill first (the onboarding orchestrator already does), or ask the user for them. For local runs, keep the key in the first existing of `.env.local`, `.env.development.local`, `.env.development`, `.env` (create `.env` if none), and make sure that file is gitignored. The launch examples in the language files load `.env`; if you used another file, point the launch command at that one. Keep only secrets there; everything else goes in committed config so a fresh clone starts. For deploys, tell the user to add the key to their platform's secret store and reference it by name.

**Redaction:** Shipdog orgs show variable values by default. Other orgs redact all but numbers and booleans in environments not named like pre-production (`dev`, `staging`, `test`, `qa`), and the MCP tools refuse logpoints there. Never rename a real production env to dodge it; tell the user someone with `live_debugger_redaction_write` can switch it to Targeted mode on the Live Debugger settings page.

Then follow the language file.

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
| 3 `org_mismatch` | Stop. The key in the env file and the OAuth sign-in are in different orgs. Report it; don't swap keys yourself. (With an application key, the org always matches; see 5.) |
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

## 5. Report

If step 0 found the repo's owner not listed, run the GitHub helper's `authorize --site <DD_SITE> --json` without `--open` right before sending the report, including a report that ends on a stop in step 4. After an `org_mismatch` stop, skip `authorize`, since its URL may connect GitHub to the wrong org; direct the user to **Integrations → GitHub** in the org that owns the key. Add `--continue` when other accounts are connected: the user still chooses the owner on GitHub's install screen.

- `minted: true`: give the user the URL to open while signed into the same Datadog org. It expires in about five minutes; they can ask their coding agent for a fresh URL. After installing, they can ask their agent to run `accounts --site <DD_SITE>` and, if their installation is unlinked and linkable (`NOT_LINKED_LINKABLE`), `link <installation_id> --site <DD_SITE>`.
- `minted: false` or `authorize` fails: report the helper's reason (`mint_error` or the command error) and direct the user to **Integrations → GitHub** in the same Datadog org. Don't share the public install URL: it can install the app without authorizing Datadog to link it.

Write for someone new to Datadog, in plain language. Never include the key.

1. One-line result first: `Verified: ledger-api (env dev) sends logs to Datadog; Live Debugger captured a snapshot showing items, discount, subtotal.` Only with the evidence **Rules** asks for. On failure: `Not verified: <step> failed with "<error>". <What to do>.` With an existing Agent you couldn't verify through, use the `Set up, not verified: the Agent at <host>:<port> …` line from `references/agent.md` instead, with its real host and port.
2. Each changed file, with why it's needed.
3. The launch command for each place the service runs.
4. Real follow-ups only, such as connecting the Git provider (step 0) or adding `DD_API_KEY` to deploy secrets.
5. For each coding agent, whether the Datadog MCP server and the `datadog-debug` and `shipdog` skills were added, or why not.
6. A section headed **For your developers**, since this setup only reaches the user's own coding agents. Each developer runs `npx -y skills add datadog-labs/agent-skills --skill dd-instrument-shipdog --skill dd-coding-agent-mcp -g -y` once, then asks their coding agent to run `dd-coding-agent-mcp` with Shipdog's toolsets and install `datadog-debug` and `shipdog` from `dd-instrument-shipdog`. After a PR merges, they ask it: `Shipdog, watch my PR <number>.`
