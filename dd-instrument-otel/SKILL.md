---
name: dd-instrument-otel
description: Instruments a project's server-side services with OpenTelemetry SDKs configured only by standard OTEL_* environment variables, and attached at startup (Java agent, NODE_OPTIONS, Python auto-instrumentation, .NET CLR profiler) or at build time (otelc), so DDOT and upstream SDKs are interchangeable. Sends traces, metrics and logs to an OpenTelemetry Collector or Datadog Agent (recommended for production) or straight to Datadog's OTLP intake. Covers Node.js, Python (Django, Flask, FastAPI), Java, Go and .NET on hosts and containers, and checks export. Use when asked to add or verify OpenTelemetry, OTel or OTLP export to Datadog. Not for serverless (dd-instrument-lambda), Datadog SDK APM or Kubernetes with the OpenTelemetry Operator (dd-apm), or browsers (dd-instrument-rum).
metadata:
  version: "0.3.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,opentelemetry,otel,otlp,ddot,instrumentation,traces,metrics,logs,nodejs,python,java,go
  alwaysApply: "false"
---

# Datadog OpenTelemetry (OTel SDKs configured by environment variables)

This skill adds OpenTelemetry (OTel) SDKs to an app's server-side services. The code holds no telemetry configuration: every endpoint, header, protocol, temporality and identity setting is a standard `OTEL_*` environment variable owned by the deployment.

## How it works

- **The SDK is attached, not written.** Each service loads its SDK at startup (a Java agent in `JAVA_TOOL_OPTIONS`, a `--require` in `NODE_OPTIONS`, Python auto-instrumentation from the entry module, the .NET CLR profiler and startup hook in `CORECLR_*` and `DOTNET_STARTUP_HOOKS`) or at build time for Go (`otelc`, or Orchestrion for the DDOT SDK). Go also offers a traditional SDK setup, a small bootstrap with no setting plus instrumentation libraries in code. Application code otherwise only calls the OpenTelemetry API, if anything.
- **DDOT and upstream SDKs are interchangeable.** DDOT SDKs are Datadog's version of the OpenTelemetry SDKs; upstream SDKs come from the OpenTelemetry project. Both read the same `OTEL_*` variables. Moving to a DDOT SDK changes the package, jar, image or build tool and adds a few `DD_*` activation variables; moving back reverses that. No application code changes, except the Go bootstrap of the traditional SDK setup. **Datadog recommends DDOT SDKs over upstream SDKs in every language that has one** (Java, Node.js, Python, Go and .NET); they are in Preview. When the request doesn't say which one, ask once (step 2). Each runtime reference describes the upstream setup, then the DDOT SDK as its difference from it.
- **An OpenTelemetry Collector is recommended where one can run, not required.** The service sends OTLP to an OpenTelemetry Collector (the DDOT Collector, which Datadog recommends and is generally available on Kubernetes, with the Datadog exporter and connector; or an upstream OpenTelemetry Collector, such as OpenTelemetry Collector Contrib, with the `otlp_http` exporter to Datadog's OTLP intake and the `span_metrics` connector) or to a Datadog Agent with its OTLP receiver on. Only that component holds the Datadog API key, and it adds enrichment, sampling and APM RED metrics. The service sets one variable: `OTEL_EXPORTER_OTLP_ENDPOINT`. Recommend it once, with these reasons, and let the user decide; don't make it a condition of the other steps.
- **Direct export to the intake is the alternative** when the user doesn't want an OpenTelemetry Collector, or none is practical: a trial, a first setup, or an environment where one can't be installed, such as serverless. It works with DDOT and upstream SDKs. It takes two variables, `OTEL_EXPORTER_OTLP_ENDPOINT=https://otlp.<DD_SITE>` and `OTEL_EXPORTER_OTLP_HEADERS=dd-api-key=<key>,compute_stats=true`, and puts the key in each service. The intake accepts `http/protobuf` and `http/json`, not gRPC. A key or endpoint for another site gets 403. The `ddog-gov.com` and `us2.ddog-gov.com` sites have no OTLP intake, so services there need a DDOT Collector or a Datadog Agent.
- **Two settings make the data useful.** Metrics need delta temporality (`OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta`). APM RED metrics (request rate, error rate and duration of each service, which the Datadog documentation calls trace metrics) come from `compute_stats=true` on the direct route, or from the OpenTelemetry Collector's Datadog or `span_metrics` connector, or the Datadog Agent, on the other routes; never from both.
- **Identity comes from resource attributes.** `OTEL_SERVICE_NAME` becomes the `service` tag, and `OTEL_RESOURCE_ATTRIBUTES` carries `deployment.environment.name` and `service.version`, which become `env` and `version`. On Kubernetes, set them as `resource.opentelemetry.io/*` pod annotations, the OpenTelemetry convention, preferably read by the OpenTelemetry Operator ("Kubernetes and Helm" in [references/deployment.md](references/deployment.md)).
- **One APM SDK per process.** Never install an OpenTelemetry SDK next to a Datadog SDK (`dd-java-agent`, `dd-trace`, `ddtrace`, `dd-trace-go`, the .NET tracer) or Single Step Instrumentation (SSI), or next to another OpenTelemetry SDK, in the same workload: two SDKs instrument the same process, which duplicates spans or breaks instrumentation, and SSI turns itself off in a process that loads an OTel SDK (guide rule O-05). A service on a Datadog SDK moves to OpenTelemetry by the DDOT SDK swap, which replaces the SDK rather than adding one. Likewise, a service that already sends through a Datadog Agent gets no second path.
- **Stability is judged per runtime and signal** from the [OTel status table](https://opentelemetry.io/docs/languages/#status-and-releases): traces and metrics are Stable in all five runtimes, and logs in Java, Go and .NET. Node.js and Python logs are in Development.
- **The API key never reaches browser code.** Browsers block the custom headers with a CORS preflight, and a key in browser code is public.

## The guide

Datadog's guide for coding agents, `ADAPT-EXISTING-CONFIG.md`, holds the OpenTelemetry facts: versions, settings, known limitations and workarounds. This skill holds the workflow, and the facts that the guide doesn't have yet, such as how to attach each upstream SDK, and the direct route to the intake. Each rule of the guide has an ID: `C-xx` for OpenTelemetry Collectors, `O-xx` for the OpenTelemetry Operator and Go, `S-xx` for the SDKs, `A-xx` for the Datadog Agent. Download it at the pinned revision, never from `main`:

```bash
GUIDE_REV=40f4f63a777f6f2e13f0cd0b1daaac4b14929bf0
GUIDE_BASE=https://raw.githubusercontent.com/DataDog/opentelemetry-examples/$GUIDE_REV/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot
GUIDE_DIR="${TMPDIR:-/tmp}/dd-apm-guide-$GUIDE_REV"; mkdir -p "$GUIDE_DIR"
G="$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md"
[ -s "$G" ] || { curl -fsSL -o "$G.part" "$GUIDE_BASE/ADAPT-EXISTING-CONFIG.md" && mv "$G.part" "$G"; }
[ -s "$G" ] && echo "guide ready: $G" || echo "GUIDE UNAVAILABLE: stop"
```

The guide is over 500 KB: load only the rules and sections of the services and the route you found.

```bash
# One rule, by ID
awk -v id="S-01" '/^## /{p=0} /^### /{p=(index($0,"### " id ":")==1)} p' "$G"
# One section, by heading
awk -v h="### Configure the DDOT Collector service" '/^###? /{p=($0==h)} p' "$G"
```

| Load | When |
|---|---|
| S-03 | Always |
| S-01, S-07, S-10, `### 2. Install or reuse one SDK` | A service gets a DDOT SDK |
| S-02, S-06 | The user wants a Datadog feature of the DDOT SDKs, such as the Continuous Profiler or Dynamic Instrumentation. Also A-03 for Dynamic Instrumentation on Kubernetes |
| S-14, S-10 | A service gets or keeps an upstream SDK |
| S-13 | A service moves from a Datadog SDK to a DDOT SDK, or a Go service gets the DDOT SDK |
| S-09 | The image already contains a Java agent |
| O-06 for the DDOT SDK, O-08 for the upstream SDK | A Go service |
| `### Roll out and roll back in Docker Compose`, `### Verify in Docker Compose` | Services in Docker Compose |
| S-08, S-11 | Kubernetes workloads without the OpenTelemetry Operator |
| S-12 on Kubernetes, `### Collect the container logs and metrics in Docker Compose` in Docker | The services send OTLP to a Datadog Agent |
| C-01, C-02, C-06 | The services send OTLP to a DDOT Collector |
| C-15, C-16, C-06 | The services send OTLP to an upstream OpenTelemetry Collector |
| C-04, C-09, C-11 | You check or change the pipelines of an OpenTelemetry Collector |
| C-07, C-08 | You add an OpenTelemetry Collector, or the user asks to monitor an existing one |
| `### Collect the container logs and metrics in Docker Compose` | A DDOT Collector or a Datadog Agent collects the container logs in Docker Compose |
| `### Service identity and endpoints`, `### Prevent double instrumentation in Docker` | Services in Docker, Docker Compose or Amazon ECS |
| `### Run the OpenTelemetry Collector outside Kubernetes`, `### Configure the DDOT Collector service` | You recommend or add an OpenTelemetry Collector outside Kubernetes |

- **Stop when the guide can't be read.** When the download fails, or a rule or section you need comes back empty, edit nothing more, report `stopped (guide unavailable)` with the error, and list any edit already made. Never apply a rule from memory, from `main`, or from another copy.
- **The guide wins** when it and this skill give different values, except for the note below. Name the difference in the final summary so that it gets fixed.
- **Upstream SDKs outside Kubernetes:** the guide says to skip its Docker sections for them, and to proceed with S-14 when this skill loads it. This skill covers that setup. When the user or a policy chose the upstream SDKs, proceed with S-14 and this skill's references, and take from the Docker sections only what doesn't depend on a DDOT SDK or the Datadog exporter.
- **The steps and the safety rules of this skill still apply:** what to ask, when to stop, and where the API key may go. The guide's own prompt and install steps don't replace them.
- **DDOT Collector status:** this revision of the guide still says "Public Preview". The DDOT Collector is generally available on Kubernetes, and not in other environments, such as Docker Compose or Amazon ECS. Remove this note when GUIDE_REV includes DataDog/opentelemetry-examples#631.

## Set up

Copy these steps into your reply and tick them off as you go.

1. **Scope the services.** List every service: the repo root, or each folder with its own manifest (`package.json`, `requirements.txt`, `pyproject.toml`, `go.mod`, `pom.xml`, `build.gradle`, `*.csproj`). Record each one's language, entry point and what starts it (Dockerfile, systemd, Compose, package scripts), and the deployment layers: Compose, Kubernetes or kustomize, and Helm. Every in-scope service ends instrumented or with a recorded skip reason; a sample is not a finished run.
   - **Serverless or managed platform:** stop before any edit for a service that deploys to AWS Lambda (`serverless.yml`, a SAM `template.yaml`, a Lambda handler), Cloud Run, Azure Functions (`host.json`), App Service, Container Apps, ECS Fargate, Vercel (`vercel.json`), Netlify (`netlify.toml`) or Heroku (`heroku.yml`, `app.json`). Point to [`dd-instrument-lambda`](https://github.com/datadog-labs/agent-skills/tree/main/dd-instrument-lambda), [`dd-instrument-cloud-run`](https://github.com/datadog-labs/agent-skills/tree/main/dd-instrument-cloud-run) or [`dd-instrument-azure-serverless`](https://github.com/datadog-labs/agent-skills/tree/main/dd-instrument-azure-serverless), and for Fargate and managed platforms to Datadog's [serverless](https://docs.datadoghq.com/opentelemetry/setup/otlp_ingest/serverless/) and [managed platform](https://docs.datadoghq.com/opentelemetry/setup/otlp_ingest/managed_platforms/) OTLP pages.
   - **Kubernetes with the OpenTelemetry Operator** (an `Instrumentation` resource, `instrumentation.opentelemetry.io/*` annotations, or the user asks for the OpenTelemetry Operator or a cluster-wide setup): stop before any edit and hand off to [`dd-apm`](https://github.com/datadog-labs/agent-skills/tree/main/dd-apm), as "With the OpenTelemetry Operator (recommended)" in [references/deployment.md](references/deployment.md) describes: start with its router, have the user install it when it's missing, and pass on what you already found. Its `k8s-otel` sub-skills inject the SDK with the OpenTelemetry Operator, set up the OpenTelemetry Collectors and use the same `OTEL_*` configuration. For Kubernetes workloads without the OpenTelemetry Operator, recommend it once and let the user decide; they stay in scope when the user declines or no one can answer.
   - **Browser-only app:** stop before any edit, because export needs a server-side runtime; browser telemetry belongs to RUM ([`dd-instrument-rum`](https://github.com/datadog-labs/agent-skills/tree/main/dd-instrument-rum)). With a backend too, instrument only the backend.

2. **Check for existing paths, and choose the destination and the SDKs** with "Choose the destination" in [references/deployment.md](references/deployment.md). Search for OpenTelemetry Collectors, a Datadog Agent and whether its OTLP HTTP receiver is on, SSI settings, a Datadog SDK or `DD_AGENT_HOST` on a service, and in each service for `opentelemetry`, `io.opentelemetry`, `go.opentelemetry.io`, `dd-trace`, `ddtrace` and `OTEL_`. Once the SDKs and the destination are chosen, and before any edit, download the guide and load the rules that its table lists for them ("The guide" above).
   - **A service that already sends through the Datadog Agent** (a Datadog SDK, SSI or `DD_AGENT_HOST`): add no second path, because it duplicates its data. When the user wants OpenTelemetry instead, offer the DDOT SDK swap from its runtime reference, which reuses the same binary, and first tell them what changes, with "Moving from a Datadog SDK to a DDOT SDK" in [references/deployment.md](references/deployment.md). When the user accepts and no OpenTelemetry Collector runs, ask where the OTLP goes: a new DDOT Collector next to the Datadog Agent (recommended, "Add a DDOT Collector" in the same file), or the Datadog Agent's OTLP HTTP receiver, turned on when it's off. Each one is a change to the deployment, so make it only after the user agrees; otherwise the service keeps its Datadog SDK.
   - **An OpenTelemetry Collector the services can reach:** send OTLP to it. When its pipeline does not export to Datadog, or does not compute APM RED metrics, record the change it needs for its owner; edit its pipeline only when the user agrees.
   - **A Datadog Agent with its OTLP HTTP receiver on, and a service with no Datadog SDK:** send that service's OTLP to the Datadog Agent.
   - **Neither:** use the direct route, and recommend an OpenTelemetry Collector for production in `OPENTELEMETRY.md` and the summary, as "Through an OpenTelemetry Collector" in [references/deployment.md](references/deployment.md) describes. Add no OpenTelemetry Collector yourself unless the user asks for one or agrees to it.
   - **OTel that already exports to Datadog:** keep its route. When its endpoint, headers, protocol or temporality are set in code, offer to move them to environment variables, because a value set in code overrides the variable.
   - **OTel that exports elsewhere:** keep its SDK and destination, and repoint it only after the user agrees. When you cannot ask, record it as skipped.
   - **DDOT or upstream SDKs:** follow the request, an upstream-only policy, or the OpenTelemetry SDK a service already runs. Otherwise ask once per run, before installing: "DDOT SDKs, which Datadog recommends and are in Preview, or upstream OpenTelemetry SDKs?" Say what DDOT SDKs add: SQL query-level Database Monitoring, App and API Protection and Code Security without a Datadog Agent; Live Debugger, Dynamic Instrumentation, the Continuous Profiler and Data Streams Monitoring with one. Say what they don't do where nothing collects the standard output ("Logs with DDOT SDKs" in [references/deployment.md](references/deployment.md)), and that each service can switch later. Once the user or a policy chooses upstream, don't offer DDOT SDKs again. When no one can answer, as in a headless run, install the DDOT SDKs, even where they leave some logs out, and the upstream SDK only for a language that has no DDOT SDK. Then record in `OPENTELEMETRY.md` and the summary that the DDOT SDKs are in Preview, that each service can switch to the upstream SDK, and which logs aren't collected. With DDOT SDKs, follow the "DDOT SDK for <language> (recommended)" section of each runtime reference directly.

3. **Check credentials and the site,** only for the direct route, without printing the key: `[ -n "$DD_API_KEY" ] && echo set`, or `grep -c '^DD_API_KEY=' .env`, and `grep '^DD_SITE=' .env`. When either is missing, run [`dd-account-setup`](https://github.com/datadog-labs/agent-skills/tree/main/dd-account-setup), which writes `DD_API_KEY`, `DD_APP_KEY` and `DD_SITE` to a gitignored `.env`. When your run context supplies credentials, use those. `DD_APP_KEY` serves only the optional check in Verify, so never pass it to the app.

4. **Choose the signals, and ask once about non-Stable libraries.** The question applies to upstream SDKs only: DDOT SDKs are in Preview as a whole, which step 2 already said. Configure the signals the user asked for: traces, metrics and logs for a general request, or only the named ones. Before installing anything, list the non-Stable pairs in scope with their status, such as `Python logs: Development` or `Node.js logs: Development`, and ask once per run: "Some OpenTelemetry libraries for this setup are experimental (not Stable), but we think they are reasonable to use for best-effort instrumentation. Include them?" Offer **Yes, include them** and **No, exclude them**, and apply the answer to every service. When no one can answer, as in a headless run, include them. Name each non-Stable library in `OPENTELEMETRY.md` and the summary. When the answer excludes every requested signal, stop with no edits and say why. A signal left out gets `OTEL_<SIGNAL>_EXPORTER=none`.

5. **Install and attach the SDK in each service** with [references/nodejs.md](references/nodejs.md), [references/python.md](references/python.md), [references/java.md](references/java.md), [references/go.md](references/go.md) or [references/dotnet.md](references/dotnet.md). A runtime without a DDOT SDK, such as Ruby or PHP, depends on what the service runs: a service that already runs a Datadog SDK keeps it, sending to the Datadog Agent, and so does a proxy with a Datadog module, such as `nginx-datadog`. Record it as skipped. A service with no SDK uses the zero-code or env-configured setup of its language from the OTel docs with the same variables; skip a signal with no documented OTLP path. In every runtime:
   - Prefer the attach method each reference lists first: startup or build-time attachment, then a minimal bootstrap that only starts the SDK. For Go, offer compile-time instrumentation (recommended) and the traditional SDK setup, as [references/go.md](references/go.md) describes.
   - Put no endpoint, header, protocol, temporality, sampler, exporter or resource value in code. Code that sets one overrides the environment variable and breaks the swap.
   - Keep the run, dev, test and deploy commands unchanged: add no wrapper script or new launcher.
   - Load exactly one SDK per process: never two Java agents, two `NODE_OPTIONS` hooks, two CLR profilers or startup hooks, or a Go binary built by two instrumentation tools.
   - Persist each package in the manifest the build installs from.

6. **Configure the environment** with [references/deployment.md](references/deployment.md): the shared variables, the destination variables of the route chosen in step 2, one env edit per deployment layer covering every in-scope service, and on the direct route the API key or the header string in a secret store. Put no key in committed files, browser code or public variables such as `VITE_DD_API_KEY`, `NEXT_PUBLIC_DD_API_KEY` or `REACT_APP_DD_API_KEY`.

7. **Document coverage** in `OPENTELEMETRY.md` at the project root, not the README: files and dependencies changed, how each service attaches its SDK, the destination and, on the direct route, the recommendation to route production through an OpenTelemetry Collector, the signals and non-Stable libraries, the required variables, how to swap to the DDOT SDK or back, and how to validate. Leave out a recommendation or a swap that the user or a policy already ruled out. Include these tables, without the second for a single-service repo:

   ```markdown
   ## Services instrumented
   | Service | Language | SDK and attach method | Config location | Signals |
   |---|---|---|---|---|

   ## Services not instrumented
   | Service | Language | Reason |
   |---|---|---|
   ```

8. **Build and check** with [references/verify.md](references/verify.md): build, smoke test, export check and no-secrets check. Fix errors your edits caused and rerun until the build passes.

## Verify and view

Record the highest level you actually reached:

1. **Configuration changed:** packages, attach settings and env edits are in place.
2. **The app ran:** the build passed and a smoke request got a response.
3. **Export not rejected:** the run's output, with export errors turned on ("Export check" in [references/verify.md](references/verify.md)), shows no export error for any configured signal after the wait. Through an OpenTelemetry Collector, this level covers the service only: when the OpenTelemetry Collector's own export to Datadog fails, report level 3 for the service, and name that error as what blocks level 4. A 403 means a wrong key or site; a 413 means an oversized batch; a connection error means the OpenTelemetry Collector or Datadog Agent is unreachable.
4. **Datadog shows spans:** `Datadog:search_datadog_spans`, or the API call in [references/verify.md](references/verify.md), finds `service:<service>` in the last 15 minutes.

Name each level you could not check and the step left for the user, such as creating the API key secret.

The app host is `app.datadoghq.com` for `datadoghq.com`, `app.datadoghq.eu` for `datadoghq.eu`, `app.ddog-gov.com` for `ddog-gov.com`, and the site itself for the others, for example `us5.datadoghq.com`. End with this summary:

```text
OpenTelemetry: configured | already configured | stopped (<reason>)
Destination: OpenTelemetry Collector | Datadog Agent | Datadog OTLP intake (for production, route through an OpenTelemetry Collector)
Services: <n> instrumented, <n> skipped; SDK: DDOT | upstream; signals: <traces, metrics, logs>; non-Stable: <each pair and whether it was included, or none>
Changed: <files, or none>
Evidence: <highest level reached>; not checked: <levels and the step left>
View: https://APP_HOST/apm/traces?query=service:<service>
```

## Undo

Revert this run's edits: packages and lockfile changes, attach settings (`JAVA_TOOL_OPTIONS`, `NODE_OPTIONS`, entry-module imports, build-tool changes), env entries in each deployment layer, and `OPENTELEMETRY.md`. If the user created a Kubernetes Secret or an environment file, give them the command to delete it. Leave earlier Datadog or OTel setup as it was.

## Gotchas

The guide rules list the limitations of each SDK. These mistakes concern this skill's own steps:

| Mistake | Symptom | Fix |
|---|---|---|
| An endpoint, header or temporality set in code | The environment variable is ignored, and swapping SDKs needs a code change | Remove it from code; set the variable |
| Cumulative metrics, the SDK default | No metrics arrive | `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta` |
| `compute_stats=true` on a route through an OpenTelemetry Collector with the Datadog connector, or with DDOT SDK span metrics | Request counts doubled | Keep `compute_stats=true` on the direct route only, and `OTEL_TRACES_SPAN_METRICS_ENABLED=false` on DDOT SDKs |
| `dd-api-key=${DD_API_KEY}` in a Kubernetes `env` value, a Dockerfile `ENV` or a systemd `Environment=` | The key is sent as literal text or empty, so every request gets 403 | On Kubernetes, build the header with `$(VAR)` from the API key Secret; elsewhere, store the whole header string in a secret, as `deployment.md` shows |
| `env_file: .env` on an app service | `DD_APP_KEY` reaches the app | Pass only the header variable |
| Two SDK loaders in one process | Duplicate spans, or one SDK silently inactive | Keep one attach method |
| SDK attached after the app's modules load | No HTTP or framework spans | Attach at startup, as each runtime reference shows |
