# Runtime: Go

Everything Go-specific. Use it together with the workload file under `../workloads/`.

## Detect

`go.mod`, or a `golang` build stage.

## Documented workloads

Linux containers only (App Service Linux container, Container Apps; sidecar or in-container). Go isn't documented for App Service code apps or Functions: stop for those and tell the user (a container is the documented option).

Go has no automatic tracer injection (`--tracing inject` doesn't support it): the tracer must be compiled into the binary.

## Tracer package

Add `dd-trace-go` v2 to `go.mod`, at the latest version from `../common/versions.md`:

```
require github.com/DataDog/dd-trace-go/v2 v<VERSION>
```

Run `go get github.com/DataDog/dd-trace-go/v2/ddtrace/tracer` and `go mod tidy` (they update `go.sum`, which you don't hand-edit), or record them. Use the v2 path, not `gopkg.in/DataDog/dd-trace-go.v1`.

## Code changes

Start the tracer at the top of `main()`:

```go
import "github.com/DataDog/dd-trace-go/v2/ddtrace/tracer"

func main() {
	tracer.Start()
	defer tracer.Stop()

	// existing body, unchanged
}
```

- Add the import to the existing import block, without an alias.
- If `main` exits with `os.Exit` or `log.Fatal`, deferred calls don't run; leave it but mention it.

**Trace incoming requests.** `tracer.Start()` alone produces no request spans. For `net/http` servers, use the integration:

```go
import httptrace "github.com/DataDog/dd-trace-go/contrib/net/http/v2"
```

| The code has | Change |
|---|---|
| `mux := http.NewServeMux()` | `mux := httptrace.NewServeMux()` |
| handlers on `http.DefaultServeMux` (`http.HandleFunc(...)`, then `ListenAndServe(addr, nil)`) | create `mux := httptrace.NewServeMux()`, register the handlers on it, and pass `mux` to `ListenAndServe` |
| some other `http.Handler` `h` | `httptrace.WrapHandler(h, "<SERVICE_NAME>", "<resource>")` in its place |

- It's a separate module: `require github.com/DataDog/dd-trace-go/contrib/net/http/v2 v<VERSION>` (same version) and `go get github.com/DataDog/dd-trace-go/contrib/net/http/v2` (or record it).
- Keep the `httptrace` alias: the package is named `http`, so without it the import collides with `net/http` and the build fails.
- **Other routers:** a router doesn't produce request spans without its integration, so add the one for the router the app uses, as part of the setup. Each is a separate module at the tracer's version (`require … v<VERSION>`, then `go get` it, or record it):

  | Router | Module (`require` / `go get`) | Change |
  |---|---|---|
  | gin | `github.com/DataDog/dd-trace-go/contrib/gin-gonic/gin/v2` | `r.Use(gintrace.Middleware("<SERVICE_NAME>"))` right after `gin.New()` / `gin.Default()` |
  | echo v4 | `github.com/DataDog/dd-trace-go/contrib/labstack/echo.v4/v2` | `e.Use(echotrace.Middleware())` right after `echo.New()` |
  | chi v5 | `github.com/DataDog/dd-trace-go/contrib/go-chi/chi.v5/v2` | `r.Use(chitrace.Middleware())` right after `chi.NewRouter()`, before the routes |
  | gorilla/mux | `github.com/DataDog/dd-trace-go/contrib/gorilla/mux/v2` | `muxtrace.NewRouter()` in place of `mux.NewRouter()` |
  | fiber v2 | `github.com/DataDog/dd-trace-go/contrib/gofiber/fiber.v2/v2` | `app.Use(fibertrace.Middleware())` right after `fiber.New()` |

  Import each package with the alias shown (`gintrace`, `echotrace`, `chitrace`, `muxtrace`, `fibertrace`), since its package name matches the router's own. For a router not in this table, wrap its `http.Handler` with `httptrace.WrapHandler` as above if it exposes one; otherwise tell the user that dd-trace-go has no integration for it here and that requests won't produce spans until one is added.

## In-container

The `CMD` after `ENTRYPOINT ["/app/datadog-init"]` is the built binary (`CMD ["/app/server"]`).

## Validate

`go build ./...` (needs the module download; record it if it can't run).
