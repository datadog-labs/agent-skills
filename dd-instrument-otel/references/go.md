# Go

Load these guide rules first, as "The guide" in [SKILL.md](../SKILL.md) shows: S-01, S-07, S-10 and O-06 for the DDOT SDK, and S-14 and O-08 for the upstream SDK. They hold the minimum versions, the settings and the current workarounds, and win over this file.

## Contents

- Choose the SDK
- Choose the setup
- Go version
- Compile-time instrumentation with otelc
- Traditional SDK setup
- Logs
- DDOT SDK for Go (recommended)

Go is compiled, so the SDK cannot be attached at startup. It's built into the binary, by a compile-time tool or by a traditional SDK setup in code. Either way, the SDK reads its whole configuration from the variables in [deployment.md](deployment.md).

## Choose the SDK

Step 2 of `SKILL.md` makes this choice, in this order:

1. **DDOT SDK for Go (recommended by Datadog, in Preview):** follow "DDOT SDK for Go (recommended)" at the end of this file. It's written as the difference from the upstream setup. On a service with no SDK yet, install the DDOT SDK directly and skip what removes or replaces the upstream one.
2. **Upstream OpenTelemetry SDK:** when the user or a policy chooses it, or the service already runs it. Unless they say otherwise, the other sections describe this setup.

## Choose the setup

Offer both setups to the user once, before installing anything, and recommend compile-time instrumentation:

1. **Compile-time instrumentation (recommended):** a build tool adds the SDK and the library instrumentation when the binary is built, with no code change. It's now the common way to instrument Go: [`otelc`](https://github.com/open-telemetry/opentelemetry-go-compile-instrumentation) for the upstream SDK, and [Orchestrion](https://github.com/DataDog/orchestrion) for the DDOT SDK ("DDOT SDK for Go (recommended)"). It needs Go 1.26 or later, and the app's HTTP server, clients and database drivers in the [supported libraries](https://github.com/open-telemetry/opentelemetry-go-compile-contrib#supported-instrumentations).
2. **Traditional SDK setup:** a small `otel.go` starts the SDK from the `OTEL_*` variables, with no setting in code, and the app wraps its handlers and clients with the OpenTelemetry instrumentation libraries, such as `otelhttp`. Moving between the upstream SDK and the DDOT SDK replaces that bootstrap code ("DDOT SDK for Go (recommended)"). It fits any supported Go version, an app that already registers its own `TracerProvider`, libraries that the compile-time tools don't cover, and teams that want the instrumentation visible in the code and the build command unchanged.

When no one can answer, as in a headless run, use compile-time instrumentation when it fits, with Orchestrion for the DDOT SDK or `otelc` for the upstream SDK, and the traditional SDK setup otherwise. Record the choice and its reason in `OPENTELEMETRY.md`.

## Go version

Each OTel module release, `otelc` and `contrib` modules included, requires a minimum Go version, and `go get` raises the `go` line in `go.mod` to match. After `go get`, compare that line with its old value. When it rose, revert and pick older releases whose `.mod` files (`https://proxy.golang.org/<module>/@v/<version>.mod`) allow the project's Go version, or ask the user before upgrading Go. Check the build image too: the official `golang` images set `GOTOOLCHAIN=local`, so a `FROM golang:<version>` older than the `go` line fails to build instead of downloading a newer toolchain. Keep all `go.opentelemetry.io/otel*` modules on the same release.

## Compile-time instrumentation with otelc

1. **Add `otelc` as a tool dependency,** so the build pins its version in `go.mod`:

   ```sh
   go get -tool go.opentelemetry.io/otelc/tool/cmd/otelc
   ```

2. **Pin the instrumentations:** `go tool otelc pin` writes `otel.instrumentation.go` with one blank import per supported library the module uses. Commit it with `go.mod` and `go.sum`. When the app uses a web framework, keep either the framework's or `net/http`'s server instrumentation, not both, or every request gets two server spans. Check the file again after each `pin`.
3. **Build with it.** Prefix the existing `go build` in the Dockerfile or build script, so `docker build` and the other commands the user runs stay the same:

   ```dockerfile
   RUN go tool otelc go build -o /app ./cmd/server
   ```

   When a Makefile or CI step owns the `go build` command, keep it and add `otelc` through the toolchain instead: put `otelc` on the build's `PATH` with `go install go.opentelemetry.io/otelc/tool/cmd/otelc@<version>`, the version pinned in `go.mod`, run `otelc setup` once, then set `GOFLAGS="-toolexec=otelc toolexec"` for the build.
4. **Configure it** with the variables from [deployment.md](deployment.md). `OTEL_GO_DISABLED_INSTRUMENTATIONS`, a comma-separated list such as `nethttp`, turns instrumentations off at run time.

## Traditional SDK setup

Modules: `go.opentelemetry.io/otel`, `go.opentelemetry.io/otel/sdk`, `go.opentelemetry.io/otel/sdk/metric`, `go.opentelemetry.io/contrib/exporters/autoexport` and `go.opentelemetry.io/contrib/propagators/autoprop`, plus the HTTP server instrumentation: `go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp`, or the router's own contrib package, such as `.../github.com/gin-gonic/gin/otelgin`.

Create `otel.go` in package `main`. It holds no setting: `autoexport` creates the exporters from `OTEL_TRACES_EXPORTER`, `OTEL_METRICS_EXPORTER` and `OTEL_EXPORTER_OTLP_*`, temporality included, `autoprop` reads `OTEL_PROPAGATORS`, and `resource.WithFromEnv` reads `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES`.

```go
package main

import (
	"context"
	"errors"
	"fmt"
	"os"

	"go.opentelemetry.io/contrib/exporters/autoexport"
	"go.opentelemetry.io/contrib/propagators/autoprop"
	"go.opentelemetry.io/otel"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
)

// setupOTel starts the SDK from OTEL_* variables.
func setupOTel(ctx context.Context) (func(context.Context) error, error) {
	noop := func(context.Context) error { return nil }
	if os.Getenv("OTEL_SDK_DISABLED") == "true" {
		return noop, nil
	}
	// Report export errors on stderr even after slog.SetDefault redirects the log package.
	otel.SetErrorHandler(otel.ErrorHandlerFunc(func(err error) {
		fmt.Fprintln(os.Stderr, "opentelemetry:", err)
	}))
	res, err := resource.New(ctx,
		resource.WithFromEnv(), // OTEL_SERVICE_NAME and OTEL_RESOURCE_ATTRIBUTES
		resource.WithTelemetrySDK(),
		resource.WithContainer(), // container.id, which tells replicas apart
		resource.WithProcessPID(),
	)
	if errors.Is(err, resource.ErrPartialResource) {
		otel.Handle(err) // for example, a malformed OTEL_RESOURCE_ATTRIBUTES entry; keep the rest
	} else if err != nil {
		return noop, err
	}
	spanExp, err := autoexport.NewSpanExporter(ctx)
	if err != nil {
		return noop, err
	}
	reader, err := autoexport.NewMetricReader(ctx)
	if err != nil {
		return noop, err
	}
	tp := sdktrace.NewTracerProvider(sdktrace.WithBatcher(spanExp), sdktrace.WithResource(res))
	mp := sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader), sdkmetric.WithResource(res))
	otel.SetTracerProvider(tp)
	otel.SetMeterProvider(mp)
	otel.SetTextMapPropagator(autoprop.NewTextMapPropagator())
	return func(ctx context.Context) error {
		return errors.Join(tp.Shutdown(ctx), mp.Shutdown(ctx))
	}, nil
}
```

`resource.WithProcess` is left out because it also sends the command-line arguments, which can hold secrets. Host attributes come from the environment ([deployment.md](deployment.md), "Host attributes").

**Wire it into main.** Call `setupOTel` first in `main`, and run the returned shutdown when the server stops, so the last batch is flushed. When `main` already handles `SIGTERM` or uses `signal.NotifyContext`, call the shutdown there; a plain `defer` runs only when `main` returns. Log a setup error and keep serving, because telemetry must not stop the app. Wrap the root handler where the server is built, for example `http.ListenAndServe(addr, otelhttp.NewHandler(mux, "server"))`, or add the router's contrib middleware.

## Logs

Only when step 4 of `SKILL.md` included logs, and only for an app that logs with `log/slog`. With `otelc`, check whether the pinned instrumentations include a `log/slog` bridge; when none does, record logs as not configured. With the traditional SDK setup, add `go.opentelemetry.io/otel/sdk/log`, `go.opentelemetry.io/otel/log/global` and `go.opentelemetry.io/contrib/bridges/otelslog`, then inside `setupOTel`, after the resource:

```go
logExp, err := autoexport.NewLogExporter(ctx)
if err != nil {
	return noop, err
}
lp := sdklog.NewLoggerProvider(sdklog.WithProcessor(sdklog.NewBatchProcessor(logExp)), sdklog.WithResource(res))
global.SetLoggerProvider(lp)
```

Add `lp.Shutdown(ctx)` to the returned shutdown. Then send slog records to `otelslog.NewHandler("<service-name>")`. That handler replaces console output, so when the app also needs its existing console handler, fan records out to both handlers rather than dropping one. Keep the bootstrap's `otel.SetErrorHandler` call: once `slog.SetDefault` takes over the `log` package, OTel's default error handler would send export errors into the OTLP pipeline, and Verify would find none on stderr. For other logging libraries, record logs as not configured.

## DDOT SDK for Go (recommended)

On any route, with the variables of [deployment.md](deployment.md), "DDOT SDK activation variables", and `DD_LOGS_OTEL_ENABLED=true`. Use `dd-trace-go` v2.12.0 or later, which needs Go 1.26 and reads the shared `OTEL_EXPORTER_OTLP_ENDPOINT`. How the swap goes depends on the setup:

- **Compile-time instrumentation:** the swap changes the build tool, from `otelc` to Orchestrion. No code changes.
- **Traditional SDK setup:** the swap replaces the bootstrap code, `setupOTel`, with the DDOT SDK's. The instrumentation libraries, such as `otelhttp`, stay: they use the global providers that either bootstrap installs.

### From compile-time instrumentation, with Orchestrion

Direct export to the Datadog intake was tested with Orchestrion v1.15.0 and `dd-trace-go` v2.12.0: server spans with the OpenTelemetry semantic conventions and the APM RED metrics from `compute_stats` arrive.

1. Replace `otelc` with [Orchestrion](https://github.com/DataDog/orchestrion): `go get -tool github.com/DataDog/orchestrion`, then `go tool orchestrion pin`, and build with `go tool orchestrion go build`.
2. `orchestrion pin` imports every integration (`github.com/DataDog/dd-trace-go/orchestrion/all/v2`) in `orchestrion.tool.go`. Import only the integrations the app needs, next to `github.com/DataDog/dd-trace-go/v2/orchestrion`, `github.com/DataDog/dd-trace-go/v2/ddtrace/tracer` and `github.com/DataDog/orchestrion`, for example `github.com/DataDog/dd-trace-go/contrib/net/http/v2`, so a framework and `net/http` don't both create a server span, and check the file again after each `pin`.
3. With `dd-trace-go` v2.12.0, spans and attributes that the app creates with the OpenTelemetry API do not reach Datadog under Orchestrion ([orchestrion#936](https://github.com/DataDog/orchestrion/issues/936)). Check whether the release in use fixes it when the app relies on API spans.
4. **Runtime metrics need an import.** `dd-trace-go` sends the Go runtime metrics over OTLP only when the app links its OTLP metrics package; otherwise they go to DogStatsD, with no warning, even with `DD_RUNTIME_METRICS_ENABLED=true`, and are lost without a Datadog Agent. Add a blank import in package `main`, commented as a workaround for [dd-trace-go#6132](https://github.com/DataDog/dd-trace-go/issues/6132):

   ```go
   import _ "github.com/DataDog/dd-trace-go/v2/ddtrace/opentelemetry/metric" // workaround: dd-trace-go#6132
   ```

   With it and `DD_METRICS_OTEL_ENABLED=true`, `go.goroutine.count`, `go.memory.used` and the other `go.*` metrics arrive over OTLP; this was tested straight to the intake with Orchestrion v1.15.0 and `dd-trace-go` v2.12.0. When the same source also builds the upstream SDK, put the import in its own file with a build tag that only the Orchestrion build sets, such as `//go:build ddot` with `go tool orchestrion go build -tags ddot`, so upstream builds don't link `dd-trace-go`. Remove it once dd-trace-go#6132 is fixed.
5. **Logs:** under Orchestrion, the DDOT SDK for Go exports only OpenTelemetry Logs API records, so `log` and `log/slog` output needs standard output collection.

### From the traditional SDK setup

Replace `setupOTel` in `otel.go` with this one, which starts the DDOT SDK from the `DD_*` and `OTEL_*` variables, with no setting in code. Modules: `github.com/DataDog/dd-trace-go/v2`, plus `go.opentelemetry.io/contrib/propagators/autoprop` and `go.opentelemetry.io/otel/log/global`, already in the upstream bootstrap. Drop the upstream SDK modules that nothing else imports, with `go mod tidy`.

```go
package main

import (
	"context"

	ddotel "github.com/DataDog/dd-trace-go/v2/ddtrace/opentelemetry"
	ddotellog "github.com/DataDog/dd-trace-go/v2/ddtrace/opentelemetry/log"
	_ "github.com/DataDog/dd-trace-go/v2/ddtrace/opentelemetry/metric" // the tracer installs the global MeterProvider, with the Go runtime metrics
	"go.opentelemetry.io/contrib/propagators/autoprop"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/log/global"
)

// setupOTel starts the DDOT SDK for Go from DD_* and OTEL_* variables.
func setupOTel(ctx context.Context) (func(context.Context) error, error) {
	tp := ddotel.NewTracerProvider() // starts the Datadog tracer
	otel.SetTracerProvider(tp)
	otel.SetTextMapPropagator(autoprop.NewTextMapPropagator()) // otelhttp and the other libraries extract with it
	if err := ddotellog.Start(ctx); err != nil { // no-op unless DD_LOGS_OTEL_ENABLED=true
		otel.Handle(err)
	} else if lp := ddotellog.GetGlobalLoggerProvider(); lp != nil {
		global.SetLoggerProvider(lp) // ddotellog.Start doesn't set it, and otelslog reads it
	}
	return func(context.Context) error {
		err := ddotellog.Stop()
		tp.Shutdown() // stops the tracer and flushes the spans and metrics
		return err
	}, nil
}
```

Wire it into `main` the same way as the upstream bootstrap. Tested straight to the Datadog intake with `dd-trace-go` v2.12.0 and the `otelhttp` and `otelslog` libraries, configured only by the variables: `otelhttp` server spans with the OpenTelemetry semantic conventions, parented to the incoming `traceparent`; spans and attributes that the app creates with the OpenTelemetry API, which the Orchestrion route drops with this version; APM RED metrics from `compute_stats` that match the requests; the app's `Meter` counters and the `go.*` runtime metrics; and `log/slog` records sent through `otelslog`, with their trace and span IDs.

**Keep both SDKs in one source,** when the user wants to switch without editing code: put the upstream bootstrap in `otel.go` with `//go:build !ddot` and this one in `otel_ddot.go` with `//go:build ddot`, then build the DDOT SDK with `go build -tags ddot`. One binary then never links two SDKs. Don't choose between them with an `OTEL_*` variable, because both SDKs read them.

### Both setups

- **Baggage:** `dd-trace-go` v2.12.0 doesn't map `baggage` from `OTEL_PROPAGATORS`: with `tracecontext,baggage` it logs `"baggage" is not supported` and drops W3C baggage. `DD_TRACE_PROPAGATION_STYLE` supports it and takes precedence, so also set `DD_TRACE_PROPAGATION_STYLE=tracecontext,baggage` on Go services, commented as a workaround; remove it once `dd-trace-go` maps `baggage`.
- **Expected warnings:** `OTEL_LOGS_EXPORTER is not supported`; `Both "OTEL_PROPAGATORS" and "DD_TRACE_PROPAGATION_STYLE" are set` with the baggage workaround; and, without a Datadog Agent, connection failures to `localhost:8126`. None of them stops OTLP export.
- **One SDK per binary:** with compile-time instrumentation, a traditional `setupOTel` stays only in builds without Orchestrion, gated by `built.WithOrchestrion` from `github.com/DataDog/orchestrion/runtime/built` or a build tag.

To swap back, reverse the steps.
