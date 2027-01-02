# Build and check export

## Contents

- Build
- Configuration check
- Smoke test
- Export check
- Datadog check
- No-secrets check

## Build

Run the lightest check the project already has: a typecheck, a build or its tests, such as `npm run build`, `npx tsc --noEmit`, `python -m compileall <package>`, `mvn -q -DskipTests package`, `./gradlew assemble` or `go build ./...` (`go tool otelc go build ./...` when the service uses `otelc`). When you run a linter or formatter, pass only the files you changed. Fix errors your edits caused and rerun until it passes.

## Configuration check

Before the smoke test, confirm the env-only design held:

1. **No telemetry setting in code.** This must list no source file, only configuration such as YAML, Dockerfiles or Markdown:

   ```sh
   git grep -lE 'otlp\.(datadoghq|ddog-gov)|setEndpoint\(|WithEndpoint(URL)?\(|addHeader\("dd-api-key|temporalityPreference|preferred_temporality|WithTemporalitySelector' -- \
     '*.js' '*.mjs' '*.cjs' '*.ts' '*.py' '*.java' '*.kt' '*.go' '*.cs'
   ```

   A match in a file this run did not change is earlier setup: report it, and change it only as step 2 of `SKILL.md` allows.
2. **One loader per service.** Each service has exactly one of: one `-javaagent`, in `JAVA_TOOL_OPTIONS` or in the start command of the image; one of `@opentelemetry/auto-instrumentations-node/register`, `dd-trace/init` or `dd-trace/initialize.mjs`; one of `initialize()`, `import ddtrace.auto` or the `ddtrace-run` command; for Go, one of `otelc` or `orchestrion` in the build, or one traditional `setupOTel` bootstrap, DDOT (`ddotel.NewTracerProvider`) or upstream, in builds without them; one `CORECLR_PROFILER`, with `DOTNET_STARTUP_HOOKS` set only for the upstream .NET automatic instrumentation.

## Smoke test

For a web server, run one bounded request and stop the server; never leave it running.

1. **Set the environment in this shell only,** without printing the key. On the direct route, read only the `DD_API_KEY` line, so `DD_APP_KEY` stays out of the app:

   ```sh
   [ -n "$DD_API_KEY" ] || DD_API_KEY=$(sed -n 's/^DD_API_KEY=//p' .env 2>/dev/null | tail -n 1)
   export OTEL_EXPORTER_OTLP_HEADERS="dd-api-key=$DD_API_KEY,compute_stats=true"
   export OTEL_EXPORTER_OTLP_ENDPOINT="https://otlp.$DD_SITE"
   ```

   On a route through an OpenTelemetry Collector or a Datadog Agent, export only `OTEL_EXPORTER_OTLP_ENDPOINT` with its address. Export the shared variables of [deployment.md](deployment.md) and the service's attach setting too (`JAVA_TOOL_OPTIONS`, `NODE_OPTIONS`), unless the existing start command or Compose file already sets them.
2. **Start the server** with its existing command in the background, with exporter logging turned up and short export intervals, and write its output to a gitignored file: `OTEL_LOG_LEVEL=info OTEL_METRIC_EXPORT_INTERVAL=5000 OTEL_BSP_SCHEDULE_DELAY=1000 <start command> > otel-smoke.log 2>&1 &`. Node.js and Go built with `otelc` print export errors only when `OTEL_LOG_LEVEL` is set.
3. **When the server is ready, request one local route** with the runtime's own HTTP client, because `curl` may be unavailable:
   - Node.js: `node -e "fetch('http://localhost:<port>/').then(r => console.log(r.status))"`
   - Python: `python -c "import urllib.request as u; print(u.urlopen('http://localhost:<port>/').status)"`
   - Java, Go or .NET: `curl -s -o /dev/null -w '%{http_code}\n' http://localhost:<port>/`, or one of the lines above when Node.js or Python is installed.
4. **Wait about 40 seconds,** because the SDKs retry a failed export before they report it: on an unreachable port, the errors took about 30 seconds. A Python process stopped by `SIGTERM` can also skip its final flush. Then stop the server with `kill -TERM <pid>`.
5. **Delete `otel-smoke.log`** when you are done.

**Docker Compose.** Build the images first, because `docker compose up -d` reuses an existing image: `docker compose build <services>`, then `docker compose up -d`, the same request, `docker compose logs <service> > otel-smoke.log` and `docker compose down`, unless the user wants the project left running. Pass `OTEL_LOG_LEVEL` and the short intervals in a temporary override file. When the Compose file runs prebuilt images from a registry, a change to a Dockerfile or to the code has no effect until new images are published: build and test them locally, and name their publication in the summary as a step left for the user.

**Kubernetes.** Ask before you deploy to a cluster that the user didn't name for tests. Turn the log level up with `kubectl set env deployment/<name> -n <namespace> OTEL_LOG_LEVEL=info`, and remove it after the check with `OTEL_LOG_LEVEL-`. After each change, wait for `kubectl rollout status`, so that you read the logs of the new pod. Send the request with `kubectl port-forward`, or from a pod. A command started in an instrumented container inherits its attach settings, so clear them, or the test client is instrumented too and adds its own spans: `kubectl exec deployment/<name> -n <namespace> -- env NODE_OPTIONS= node -e "<request>"`, and the same with `JAVA_TOOL_OPTIONS=`. Then read `kubectl logs deployment/<name> -n <namespace>`.

## Export check

Search the captured output for exporter failures, for example `grep -inE 'export|otlp' otel-smoke.log | grep -iE 'fail|error|\b4[0-9]{2}\b|refused|timed out|timeout'`. An empty output proves nothing until export errors are turned on: set `OTEL_LOG_LEVEL` for Node.js, which reports them through its diagnostic logger (as `Forbidden` rather than `403`), and for Go built with `otelc` (guide rule O-08), which reports `OpenTelemetry SDK error`. The traditional Go setup reports them on standard error, Python as a logged warning or error, which prints only when the app has its own logging handler, such as `logging.basicConfig()`, and Java agents in their own log. When Python also exports its logs, each of these messages is exported too, so the errors go on while the endpoint fails. Two DDOT SDKs need more:

- **DDOT SDK for Node.js:** `dd-trace` 6.32.0 prints nothing when the OTLP endpoint answers with an error such as 403, even with `DD_TRACE_DEBUG=true`. It prints failed connections only with `OTEL_LOG_LEVEL=debug`, not `info` ([dd-trace-js#11973](https://github.com/DataDog/dd-trace-js/issues/11973)). Its output can't prove level 3. Look at what reaches the OpenTelemetry Collector, or at Datadog ("Datadog check"). When you can do neither, stop at level 2 and say so.
- **DDOT SDK for Go:** set `DD_LOGGING_RATE=0` for the check. By default, `dd-trace-go` v2.12.0 groups its errors and prints the first failed trace export only after a minute. No debug setting is needed.

The .NET automatic instrumentation and the .NET tracer write theirs to files, under `/var/log/opentelemetry/dotnet` and `/var/log/datadog/dotnet`: for the smoke test, set `OTEL_DOTNET_AUTO_LOGGER=console` on the upstream path, or read the files.

| Symptom | Meaning | Fix |
|---|---|---|
| 403 on every signal | The key does not belong to this site, or the endpoint is another site's | Match `DD_SITE` and the key |
| 413 | The request is larger than the intake accepts | Lower `OTEL_BSP_MAX_EXPORT_BATCH_SIZE` or `OTEL_BLRP_MAX_EXPORT_BATCH_SIZE` |
| No error, but counters and histograms are missing in Datadog | Cumulative temporality: the intake answers with a success, then drops them | Set `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta` |
| Connection refused or reset, or an HTTP/2 error, on Python; `gRPC status code 13` on the Java SDK with autoconfiguration | gRPC sent to an HTTP endpoint | Set `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf` |
| Connection refused on the OpenTelemetry Collector or Datadog Agent route | The receiver is off or unreachable from the service | Check the receiver address, as [deployment.md](deployment.md) shows |

**What reaches an OpenTelemetry Collector.** When you can change its configuration for a test, add the `debug` exporter with `verbosity: detailed` to its pipelines, next to the existing exporters, in a temporary copy or override. Check one trace across the services, the metrics and the logs, and their `service.name`, `deployment.environment.name` and `host.name`. Keep the `debug` exporter out of the final changes: it prints every record, which can hold personal data. Don't do this on a shared or production OpenTelemetry Collector.

Ignore the failed connections to `localhost:8126` of a DDOT SDK without a Datadog Agent: they aren't OTLP export errors. No failure after the wait, for each configured signal, is level 3 evidence. A signal that is never sent also shows no failure, so look for proof that each one leaves the process where the SDK can give it: for the upstream .NET automatic instrumentation, one `Export succeeded for .../v1/<signal>` line for each of `traces`, `metrics` and `logs`. Where it can't, say that the signal's arrival is unconfirmed until the Datadog check. Without a key on the direct route, the exports get 403, so stop at level 2 and name the step left for the user, such as creating the API key secret.

## Datadog check

This step needs an application key with the `apm_read` scope. When the Datadog MCP server is connected, call `Datadog:search_datadog_spans` with the query `service:<service>` over the last 15 minutes. Otherwise, use the [Get a list of spans](https://docs.datadoghq.com/api/latest/spans/#get-a-list-of-spans) endpoint (`GET /api/v2/spans/events`). The keys reach `curl` through a pipe, so they never appear in the process list, and an unknown site sends no keys:

```sh
[ -n "$DD_APP_KEY" ] || DD_APP_KEY=$(sed -n 's/^DD_APP_KEY=//p' .env 2>/dev/null | tail -n 1)
case "$DD_SITE" in
  datadoghq.com|us3.datadoghq.com|us5.datadoghq.com|datadoghq.eu|ap1.datadoghq.com|ap2.datadoghq.com|uk1.datadoghq.com|ddog-gov.com|us2.ddog-gov.com) API_HOST="api.$DD_SITE" ;;
  *) API_HOST= ;;
esac
if [ -n "$API_HOST" ] && [ -n "$DD_APP_KEY" ]; then
  keys() { echo "DD-API-KEY: $DD_API_KEY"; echo "DD-APPLICATION-KEY: $DD_APP_KEY"; }
  keys | curl -sS -G -w ' HTTP %{http_code}\n' -H @- "https://$API_HOST/api/v2/spans/events" \
    --data-urlencode "filter[query]=service:<service>" \
    --data-urlencode 'filter[from]=now-15m' --data-urlencode 'page[limit]=1'
fi
```

A 200 with a non-empty `data` array is level 4. A new service can take a few minutes to appear, so query once a minute for up to 10 minutes after the smoke request; when nothing arrives, stop at level 3 and give the link. A 403 means the application key lacks `apm_read`. On a route through an OpenTelemetry Collector, spans that reach it but not Datadog point to its pipeline: check its logs for exporter errors.

**Request counts.** When a service moved from a Datadog SDK, or a service on a Datadog SDK calls it, compare `trace.<operation name>.hits` with the requests in an access log over the same few minutes, at normal traffic and at the peak. Wait two minutes after the window, because the last metrics arrive late. A lower count points to the sampling of the service that starts the traces ("Moving from a Datadog SDK to a DDOT SDK" in [deployment.md](deployment.md)). Metrics that keep arriving under the old operation names point to an SDK that still computes its own.

## No-secrets check

Run these before you report. Each prints a file name or a warning, never a key:

```sh
git ls-files | grep -E '(^|/)\.env(\.local)?$|otel-headers\.env$'
[ -n "$DD_API_KEY" ] && printf '%s\n' "$DD_API_KEY" | git grep --untracked -l -F -f -
[ -n "$DD_APP_KEY" ] && printf '%s\n' "$DD_APP_KEY" | git grep --untracked -l -F -f -
git grep --untracked -l -E '(VITE|NEXT_PUBLIC|REACT_APP)_DD_API_KEY'
```

Each command must list nothing: the first lists tracked env and header files, the next two list files that hold a key, and the last lists public frontend key variables. Also confirm that every file that sets `OTEL_EXPORTER_OTLP_HEADERS` gets the key from a secret or from run-time expansion, and runs only on the server.
