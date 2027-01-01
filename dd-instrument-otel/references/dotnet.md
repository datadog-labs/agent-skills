# .NET (ASP.NET Core, worker services)

Load these guide rules first, as "The guide" in [SKILL.md](../SKILL.md) shows: S-01, S-03, S-07, S-10 and the section `### 2. Install or reuse one SDK` for the DDOT SDK, and S-03, S-10 and S-14 for the upstream SDK. They hold the minimum versions, the settings, the limitations and the current workarounds, which this file doesn't repeat, and they win over it.

## Contents

- Choose the SDK
- Choose the upstream attach method
- Upstream OpenTelemetry .NET automatic instrumentation
- App that already builds its SDK
- DDOT SDK for .NET (recommended)

Traces, metrics and logs are all Stable in the upstream .NET SDK, so no opt-in question applies to .NET. The upstream automatic instrumentation marks each of its instrumentations Experimental, including `ILogger`: record it in `OPENTELEMETRY.md`. Every method below reads its whole configuration from the variables in [deployment.md](deployment.md).

## Choose the SDK

Step 2 of `SKILL.md` makes this choice, in this order:

1. **DDOT SDK for .NET (recommended by Datadog, in Preview):** follow "DDOT SDK for .NET (recommended)" at the end of this file. It's written as the difference from the upstream setup. On a service with no SDK yet, install the DDOT SDK directly and skip what removes or replaces the upstream one.
2. **Upstream OpenTelemetry SDK:** when the user or a policy chooses it, or the service already runs it. Unless they say otherwise, the other sections describe this setup.

## Choose the upstream attach method

1. **Upstream OpenTelemetry .NET automatic instrumentation** (the default for the upstream SDK): a CLR profiler and a startup hook, attached by environment variables, instrument ASP.NET Core, `HttpClient`, SQL clients, gRPC and `ILogger` with no code change and no change to the start command. It works with the supported .NET releases and .NET Framework 4.6.2 or later, on x64 and arm64; arm64 is experimental upstream.
2. **An app that already builds its SDK** with `OpenTelemetry.Extensions.Hosting` keeps it; see "App that already builds its SDK".

The upstream project also ships the `OpenTelemetry.AutoInstrumentation` NuGet package, for self-contained apps and dependency conflicts. It launches the app through a generated `instrument.sh <app>`, which changes the start command: use it only when method 1 can't install, and say why in `OPENTELEMETRY.md`.

## Upstream OpenTelemetry .NET automatic instrumentation

1. **Install it at build time, pinned.** Find the newest release with `gh api repos/open-telemetry/opentelemetry-dotnet-instrumentation/releases/latest -q .tag_name`. Pick the archive that matches the runtime image: `linux-glibc-x64`, `linux-glibc-arm64`, `linux-musl-x64` (Alpine) or `linux-musl-arm64`. The .NET images have no `unzip`, so extract it in a separate stage:

   ```dockerfile
   FROM debian:bookworm-slim AS otel-dotnet-auto
   ARG OTEL_DOTNET_AUTO_VERSION=<version>        # for example v1.20.0
   ARG OTEL_DOTNET_AUTO_PLATFORM=linux-glibc-x64
   RUN apt-get update && apt-get install -y --no-install-recommends unzip && rm -rf /var/lib/apt/lists/*
   ADD https://github.com/open-telemetry/opentelemetry-dotnet-instrumentation/releases/download/${OTEL_DOTNET_AUTO_VERSION}/opentelemetry-dotnet-instrumentation-${OTEL_DOTNET_AUTO_PLATFORM}.zip /tmp/otel.zip
   RUN unzip -q /tmp/otel.zip -d /otel-dotnet-auto

   # in the runtime stage
   COPY --from=otel-dotnet-auto /otel-dotnet-auto /otel-dotnet-auto
   ENV OTEL_DOTNET_AUTO_HOME=/otel-dotnet-auto \
       CORECLR_ENABLE_PROFILING=1 \
       CORECLR_PROFILER={918728DD-259F-4A6A-AC2B-B85E1B658318} \
       CORECLR_PROFILER_PATH=/otel-dotnet-auto/linux-x64/OpenTelemetry.AutoInstrumentation.Native.so \
       DOTNET_STARTUP_HOOKS=/otel-dotnet-auto/net/OpenTelemetry.AutoInstrumentation.StartupHook.dll
   ```

   This example is for x64. For an image built on both architectures, add `ARG TARGETARCH` to the extra stage, choose the archive from it (`amd64` is `x64`), and link the profiler directory to one name that `CORECLR_PROFILER_PATH` uses: `ln -s linux-<arch> /otel-dotnet-auto/native`. A wrong path loads no profiler.

   The profiler directory follows the archive: `linux-x64`, `linux-arm64`, `linux-musl-x64` or `linux-musl-arm64`. These are the variables that the upstream `instrument.sh` exports, so the start command stays the same. Do not source `instrument.sh` from an entrypoint script. When `DOTNET_STARTUP_HOOKS` already has a value, prepend the hook with a `:` separator. Without a Dockerfile, install the same archive with the upstream `otel-dotnet-auto-install.sh` and set the same variables in the start surface, such as the systemd unit.
2. **Configure it with the variables** from [deployment.md](deployment.md). In a container, or on the Datadog Agent route, turn off the host detector, as "Host attributes" in [deployment.md](deployment.md) shows.
3. **Format the log messages,** when logs are in scope: set `OTEL_DOTNET_AUTO_LOGS_INCLUDE_FORMATTED_MESSAGE=true`. Without it, Datadog shows each `ILogger` message as its template, such as `Request finished {Protocol} {Method} ...`; the arguments only arrive as attributes. The framework's own `Microsoft.*` and `System.Net.Http` logs are exported too, at their configured level. Search the code for `ClearProviders()` too: it also removes the OpenTelemetry provider, and no log is exported (guide rule S-14).
4. **Add the app's own sources.** Spans from an app-defined `ActivitySource`, and metrics from an app-defined `Meter`, are exported only when listed by name: `OTEL_DOTNET_AUTO_TRACES_ADDITIONAL_SOURCES=<name>,<name>` and `OTEL_DOTNET_AUTO_METRICS_ADDITIONAL_SOURCES=<name>,<name>`. Search the code for `new ActivitySource(` and `new Meter(` to find the names.
5. **Set the metric interval,** when metrics are in scope: `OTEL_METRIC_EXPORT_INTERVAL=10000`, which Datadog recommends for the .NET runtime metrics (guide rule S-14).

Useful variables, all optional: `OTEL_DOTNET_AUTO_LOGGER=console` sends the instrumentation's own diagnostics to the standard output instead of files under `/var/log/opentelemetry/dotnet`, for the smoke test only: at the default level it logs every export, and `Export succeeded for https://<endpoint>/v1/<signal>` confirms each signal. `OTEL_DOTNET_AUTO_<SIGNAL>_<ID>_INSTRUMENTATION_ENABLED=false` turns off one instrumentation, such as `OTEL_DOTNET_AUTO_LOGS_ILOGGER_INSTRUMENTATION_ENABLED=false`.

At startup it logs one warning per QUIC instrument, such as `Measurements from Instrument 'msquic.connection.created' ... will be ignored`: the runtime's QUIC meter isn't subscribed, so no `msquic.*` metric is exported. Don't report them as errors.

Tested with v1.20.0 on .NET 10 (arm64), with only the variables of [deployment.md](deployment.md), no `OTEL_EXPORTER_OTLP_PROTOCOL`, straight to the Datadog intake: ASP.NET Core server spans, `HttpClient` client spans, spans and tags from the app's `ActivitySource`, APM RED metrics from `compute_stats`, the app's `Meter` counter, `dotnet.*` runtime metrics, `http.client.*` metrics and `ILogger` logs with trace and span IDs all arrived.

## App that already builds its SDK

Keep `OpenTelemetry.Extensions.Hosting` and the instrumentation packages. Find each `AddOtlpExporter(...)` call and remove the options that set an endpoint, headers, protocol or temporality, so the call reads the variables; remove `ConfigureResource` calls that hard-code the service name, version or environment. This path needs the shared `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`: its default is `grpc`. Don't add the automatic instrumentation on top: that is two SDKs in one process.

To swap such an app to the DDOT SDK, move it to the automatic instrumentation first, then follow the swap below.

## DDOT SDK for .NET (recommended)

On any route. Tested with the .NET tracer 3.60.0 on .NET 10, straight to the Datadog intake: the spans of the app's `ActivitySource`, its `Meter` metrics, the runtime metrics and its `ILogger` logs with trace IDs all reached Datadog, with no source list.

1. **Install the .NET tracer instead of the upstream archive.** Find the newest version with `gh api repos/DataDog/dd-trace-dotnet/releases/latest -q .tag_name`. The release archive follows the runtime image: `datadog-dotnet-apm-<version>.tar.gz` (glibc x64), `datadog-dotnet-apm-<version>.arm64.tar.gz` or `datadog-dotnet-apm-<version>-musl.tar.gz`. It is a `.tar.gz`, so the extra stage isn't needed. This example is for glibc x64. For arm64, change the archive name and remove the `LD_PRELOAD` line, because the profiler is off there (guide rule S-06). For an image built on both, choose the archive from `TARGETARCH`:

   ```dockerfile
   ARG DD_TRACE_DOTNET_VERSION=<version>
   ADD https://github.com/DataDog/dd-trace-dotnet/releases/download/v${DD_TRACE_DOTNET_VERSION}/datadog-dotnet-apm-${DD_TRACE_DOTNET_VERSION}.tar.gz /tmp/datadog.tgz
   RUN mkdir -p /opt/datadog && tar -xzf /tmp/datadog.tgz -C /opt/datadog && rm /tmp/datadog.tgz
   # LD_PRELOAD is only for the Continuous Profiler: remove it without DD_PROFILING_ENABLED=true
   ENV CORECLR_ENABLE_PROFILING=1 \
       CORECLR_PROFILER={846F5F1C-F9AE-4B07-969E-05C26BC060D8} \
       CORECLR_PROFILER_PATH=/opt/datadog/Datadog.Trace.ClrProfiler.Native.so \
       DD_DOTNET_TRACER_HOME=/opt/datadog \
       LD_PRELOAD=/opt/datadog/linux-x64/Datadog.Linux.ApiWrapper.x64.so
   ```

2. **Remove `DOTNET_STARTUP_HOOKS` and `OTEL_DOTNET_AUTO_HOME`,** and the `OTEL_DOTNET_AUTO_*` variables: the upstream startup hook would start a second SDK. `CORECLR_PROFILER` must hold the Datadog CLSID, not the upstream one.
3. **Add the DDOT SDK activation variables** of [deployment.md](deployment.md). With `DD_LOGS_OTEL_ENABLED=true`, the framework's own `Microsoft.*` logs are exported too, at their configured level.
4. **Runtime metrics:** S-07 describes a startup warning to ignore, and about 40 `msquic.*` metrics, all zero for an HTTP/1.1 app: mention them in `OPENTELEMETRY.md` as a custom-metrics cost.
5. **Without a Datadog Agent,** the tracer also logs `Error sending telemetry data` in its logs under `/var/log/datadog/dotnet`. It doesn't affect OTLP export.

To swap back, reverse the steps.
