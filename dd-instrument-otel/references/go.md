# Go

## Contents

- Choose the attach method
- Go version
- Compile-time instrumentation with otelc
- Minimal bootstrap
- Logs
- Swap to the DDOT SDK for Go

Go is compiled, so the SDK cannot be attached at startup. It's built into the binary, by a compile-time tool or by a minimal bootstrap. Either way, the SDK reads its whole configuration from the variables in [deployment.md](deployment.md).

## Choose the attach method

1. **Compile-time instrumentation with `otelc`** (preferred): the [OpenTelemetry Go compile-time instrumentation](https://github.com/open-telemetry/opentelemetry-go-compile-instrumentation) tool adds the SDK and the library instrumentation when the binary is built, with no code change. Use it when the project can build with Go 1.26 or later and the app's HTTP server, clients and database drivers are in the [supported libraries](https://github.com/open-telemetry/opentelemetry-go-compile-contrib#supported-instrumentations).
2. **Minimal bootstrap:** when `otelc` does not fit, such as an older Go version, or an app that already registers its own `TracerProvider`.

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

## Minimal bootstrap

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

Only when step 4 of `SKILL.md` included logs, and only for an app that logs with `log/slog`. With `otelc`, check whether the pinned instrumentations include a `log/slog` bridge; when none does, record logs as not configured. With the minimal bootstrap, add `go.opentelemetry.io/otel/sdk/log`, `go.opentelemetry.io/otel/log/global` and `go.opentelemetry.io/contrib/bridges/otelslog`, then inside `setupOTel`, after the resource:

```go
logExp, err := autoexport.NewLogExporter(ctx)
if err != nil {
	return noop, err
}
lp := sdklog.NewLoggerProvider(sdklog.WithProcessor(sdklog.NewBatchProcessor(logExp)), sdklog.WithResource(res))
global.SetLoggerProvider(lp)
```

Add `lp.Shutdown(ctx)` to the returned shutdown. Then send slog records to `otelslog.NewHandler("<service-name>")`. That handler replaces console output, so when the app also needs its existing console handler, fan records out to both handlers rather than dropping one. Keep the bootstrap's `otel.SetErrorHandler` call: once `slog.SetDefault` takes over the `log` package, OTel's default error handler would send export errors into the OTLP pipeline, and Verify would find none on stderr. For other logging libraries, record logs as not configured.

## Swap to the DDOT SDK for Go

On any route ([deployment.md](deployment.md), "DDOT SDK activation variables"). Direct export to the Datadog intake was tested with Orchestrion v1.15.0 and `dd-trace-go` v2.12.0: server spans with the OpenTelemetry semantic conventions and the `compute_stats` trace metrics arrive. The DDOT SDK for Go is built in with [Orchestrion](https://github.com/DataDog/orchestrion), so the swap changes the build tool:

1. Replace `otelc` with Orchestrion: `go get -tool github.com/DataDog/orchestrion`, then `go tool orchestrion pin`, and build with `go tool orchestrion go build`. Use `dd-trace-go` v2.12.0 or later, which needs Go 1.26 and reads the shared `OTEL_EXPORTER_OTLP_ENDPOINT`.
2. `orchestrion pin` imports every integration (`github.com/DataDog/dd-trace-go/orchestrion/all/v2`) in `orchestrion.tool.go`. Import only the integrations the app needs, next to `github.com/DataDog/dd-trace-go/v2/orchestrion`, `github.com/DataDog/dd-trace-go/v2/ddtrace/tracer` and `github.com/DataDog/orchestrion`, for example `github.com/DataDog/dd-trace-go/contrib/net/http/v2`, so a framework and `net/http` don't both create a server span, and check the file again after each `pin`.
3. Add the DDOT SDK activation variables, with `DD_LOGS_OTEL_ENABLED=true`.
4. Before `dd-trace-go` v2.13.0, spans and attributes that the app creates with the OpenTelemetry API do not reach Datadog under Orchestrion ([orchestrion#936](https://github.com/DataDog/orchestrion/issues/936)); confirmed with v2.12.0. Check the release in use when the app relies on API spans.
5. **Runtime metrics need an import.** `dd-trace-go` sends the Go runtime metrics over OTLP only when the app links its OTLP metrics package; otherwise they go to DogStatsD, with no warning, even with `DD_RUNTIME_METRICS_ENABLED=true`, and are lost without a Datadog Agent. Add a blank import in package `main`, commented as a workaround for [dd-trace-go#6132](https://github.com/DataDog/dd-trace-go/issues/6132):

   ```go
   import _ "github.com/DataDog/dd-trace-go/v2/ddtrace/opentelemetry/metric" // workaround: dd-trace-go#6132
   ```

   With it and `DD_METRICS_OTEL_ENABLED=true`, `go.goroutine.count`, `go.memory.used` and the other `go.*` metrics arrive over OTLP; this was tested straight to the intake with Orchestrion v1.15.0 and `dd-trace-go` v2.12.0. When the same source also builds the upstream SDK (step 9), put the import in its own file with a build tag that only the Orchestrion build sets, such as `//go:build ddot` with `go tool orchestrion go build -tags ddot`, so upstream builds don't link `dd-trace-go`. Remove it once dd-trace-go#6132 is fixed.
6. **Logs:** the DDOT SDK for Go exports only OpenTelemetry Logs API records, so `log` and `log/slog` output needs standard output collection.
7. **Baggage:** `dd-trace-go` v2.12.0 doesn't map `baggage` from `OTEL_PROPAGATORS`: with `tracecontext,baggage` it logs `"baggage" is not supported` and drops W3C baggage. `DD_TRACE_PROPAGATION_STYLE` supports it and takes precedence, so also set `DD_TRACE_PROPAGATION_STYLE=tracecontext,baggage` on Go services, commented as a workaround; remove it once `dd-trace-go` maps `baggage`.
8. Expected warnings: `OTEL_LOGS_EXPORTER is not supported`, and, without a Datadog Agent, connection failures to `localhost:8126`. Neither stops OTLP export.
9. With the minimal bootstrap, keep it only in builds without Orchestrion, gated by `built.WithOrchestrion` from `github.com/DataDog/orchestrion/runtime/built`, so one image never runs two SDKs. Don't gate it on an `OTEL_*` variable, because both SDKs read them.

To swap back, reverse the steps.
