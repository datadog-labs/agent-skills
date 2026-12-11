# Existing Datadog Agent

Read this when the project's config already sends to an Agent (step 1 **Agent**). Keep the Agent, reachable or not: never set agentless settings or remove the project's Agent config on your own. If the user wants agentless instead, they say so and remove the Agent settings.

Verify only through this Agent. When it can't be verified from here (cases 2 and 3), the result is "not verified": don't start a separate agentless copy, a local Agent, or any other stand-in to check Live Debugger.

The verify script (step 4) uses `DD_API_KEY` only for its org check. Export the org's key in the shell for that run if you have it; never add it to the app's config.

## What Live Debugger needs from the Agent

[Live Debugger requirements](https://docs.datadoghq.com/tracing/live_debugger/#requirements) for Node.js and Python:

| Need | Agent setting |
|---|---|
| Agent 7.49.0+ | image tag `7.49.0` or later, or a floating `7` / `latest` |
| Remote Configuration | on by default since 7.47.0 ([docs](https://docs.datadoghq.com/agent/guide/setup_remote_config/)); unset, or `DD_REMOTE_CONFIGURATION_ENABLED=true`, Helm `datadog.remoteConfiguration.enabled: true`. The Agent's API key also needs the Remote Configuration capability. |
| Live Debugger logs forwarded | `DD_LOGS_ENABLED=true` ([Docker](https://docs.datadoghq.com/containers/docker/log/)), Helm `datadog.logs.enabled: true` ([Kubernetes](https://docs.datadoghq.com/containers/kubernetes/log/)), or `DD_APM_DEBUGGER_LOGS_ENABLED_OVERRIDE=true` if log collection must stay off |

A ready Agent's `/info` reports `version` 7.49.0+ and its `endpoints` include `/v0.7/config` (Remote Configuration) and a `/debugger/` path. Check for the exact `/v0.7/config` entry: without it Remote Configuration is off, whatever else the Agent lists. Don't blame the Agent's API key unless it says so.

## Configure the app for the Agent

In every case below, keep the project's Agent host and port, and set everything in step 2 except `DD_AGENTLESS_ENABLED`, log submission, and `DD_API_KEY` (the Agent holds the key). Leave those out of the language file's launch examples too. Git metadata, the tracer floor, and `DD_DYNAMIC_INSTRUMENTATION_ENABLED=true` apply as usual.

## Cases

In cases 2 and 3, the report's first line is the case's `Set up, not verified: …` line, word for word with the Agent's host and port filled in. Put any other reason, such as no Docker here, after it.

1. **Agent answers and is ready:** configure the app, then run and verify as usual (steps 3 and 4). No app logs means the Agent's log collection is off; report it as a follow-up.
2. **Agent answers but is too old or lacks those endpoints:** configure the app anyway. If the repo defines the Agent, fix it there (case 3). Skip verification: a logpoint can't reach the app without Remote Configuration. Lead the report with `Set up, not verified: the Agent at <host>:<port> <is version X / has no Remote Configuration endpoint>.` and give the exact Agent change from the table, plus a restart. For no `/v0.7/config`, that's `DD_REMOTE_CONFIGURATION_ENABLED=true` (or `remote_configuration.enabled: true`) and an API key with the Remote Configuration capability.
3. **Agent configured but not reachable from here** (a compose service name, a Kubernetes service, a remote host): configure the app for that Agent. If the repo also defines the Agent (a compose `datadog/agent` service, Helm values, a `DatadogAgent` resource), fix its settings there to match the table: image 7.49.0+, Remote Configuration not disabled, logs enabled. Change nothing else about it. Lead the report with `Set up, not verified: the Agent at <host>:<port> doesn't answer from here.`, then what you changed in the Agent, or the table's settings for the user to apply where the Agent runs, and the steps to verify once it's up: rerun step 4's script, or follow **Neither** in step 4.
