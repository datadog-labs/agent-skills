# Runtime: Go

Everything Go-specific. Use it together with the setup-type file under `../iac/`.

## Detect

`go.mod`, a `golang` build stage, or a function `--runtime goXXX`.

## Documented workload types

Services (sidecar and in-container), functions, jobs.

Go has no automatic tracer injection: the tracer must be compiled into the binary on every setup type.

## Tracer package

Add `dd-trace-go` v2 to `go.mod`, at the latest version from `../common/versions.md` (GitHub repo `dd-trace-go`):

```
require github.com/DataDog/dd-trace-go/v2 v<LATEST_DD_TRACE_GO_VERSION>
```

Run `go get github.com/DataDog/dd-trace-go/v2/ddtrace/tracer` and `go mod tidy` (they update `go.sum`, which you don't hand-edit); if you can't, record them and tell the user they're required before building. Use the v2 module path, `github.com/DataDog/dd-trace-go/v2`; not the v1 path `gopkg.in/DataDog/dd-trace-go.v1`.

## Code changes required on every setup type

Start the tracer at the top of `main()`, and stop it when `main` returns:

```go
import "github.com/DataDog/dd-trace-go/v2/ddtrace/tracer"

func main() {
	tracer.Start()
	defer tracer.Stop()

	// existing body, unchanged
}
```

- Add the import to the existing import block, without an alias.
- **Functions** have no `main` you own: call `tracer.Start()` in the package's `init()`, where the function is registered (`functions.HTTP(...)`), without a deferred `Stop`.
- If `main` exits with `os.Exit` or `log.Fatal`, deferred calls don't run; leave that code as is but mention it to the user.

**Trace incoming requests.** Go doesn't patch libraries automatically: `tracer.Start()` alone produces no request spans. For anything that serves HTTP through the standard library's `net/http`, also use the `net/http` integration the docs list, imported as:

```go
import httptrace "github.com/DataDog/dd-trace-go/contrib/net/http/v2"
```

Then, depending on how requests reach the code:

| The code has | Change |
|---|---|
| `mux := http.NewServeMux()` | `mux := httptrace.NewServeMux()` |
| handlers on `http.DefaultServeMux` (`http.HandleFunc(...)`, then `ListenAndServe(addr, nil)`) | create `mux := httptrace.NewServeMux()`, register the handlers on it, and pass `mux` to `ListenAndServe` |
| some other `http.Handler` `h` (`ListenAndServe(addr, h)`, `&http.Server{Handler: h}`) | `httptrace.WrapHandler(h, "<SERVICE_NAME>", "<resource>")` in its place |
| a function (`functions.HTTP("Name", fn)`) | `functions.HTTP("Name", httptrace.WrapHandler(http.HandlerFunc(fn), "<SERVICE_NAME>", "Name").ServeHTTP)` |

- It's a separate module: add `require github.com/DataDog/dd-trace-go/contrib/net/http/v2 v<LATEST_DD_TRACE_GO_VERSION>` (same version as the tracer) and run `go get github.com/DataDog/dd-trace-go/contrib/net/http/v2` (or record it, as above).
- Keep the `httptrace` alias; the package is named `http` and would clash with `net/http`.
- If the service uses another router (gin, echo, chi, gorilla/mux, …), don't guess: tell the user that dd-trace-go has a contrib integration for it, and add it only if they ask. Without one, requests won't produce spans.
- Jobs don't serve requests and don't need it.

Don't add the profiler unless the user asks.

## In-Container

The `CMD` after `ENTRYPOINT ["/app/datadog-init"]` is the built binary:

```dockerfile
ENTRYPOINT ["/app/datadog-init"]
CMD ["/app/server"]
```

## Validate

`go build ./...` in the module directory (it needs the module download, so record it if it can't run).
