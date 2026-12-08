# Resolving the latest versions

Use this whenever a reference file says to set a version, or when you find an existing pinned version during an audit. Never guess or reuse a version number from memory; they change often.

## Lookups

GitHub release tag (strip the leading `v`):

```sh
curl -fsSI https://github.com/DataDog/<repoName>/releases/latest | grep -io '/tag/[^[:space:]]*' | cut -d/ -f3 | grep .
```

Package registries:

```sh
curl -fsS https://pypi.org/pypi/<package>/json | python3 -c 'import json,sys; d=json.load(sys.stdin)["info"]; print(d["version"], d["requires_python"])'
curl -fsS https://registry.npmjs.org/<package>/latest | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["version"], d.get("engines"))'
curl -fsS https://api.nuget.org/v3-flatcontainer/<package-lowercase>/index.json | python3 -c 'import json,sys; print([v for v in json.load(sys.stdin)["versions"] if "-" not in v][-1])'
```

| What | Where it's used | Lookup |
|---|---|---|
| Terraform module `DataDog/web-app-datadog/azurerm` | app-service-linux, app-service-windows | GitHub repo `terraform-azurerm-web-app-datadog`, then the provider rule below |
| Terraform module `DataDog/container-app-datadog/azurerm` | container-apps | GitHub repo `terraform-azurerm-container-app-datadog`, then the provider rule below |
| Python `ddtrace` | runtimes/python.md | PyPI, then the `requires_python` rule in the runtime file |
| Python `datadog-serverless-compat` | runtimes/python.md (Functions) | PyPI |
| Node.js `dd-trace` | runtimes/nodejs.md | npm, then the `engines.node` rule in the runtime file |
| Node.js `@datadog/serverless-compat` | runtimes/nodejs.md (Functions) | npm |
| .NET `Datadog.Trace.Bundle` | runtimes/dotnet.md (App Service Linux code) | NuGet |
| .NET `Datadog.AzureFunctions` | runtimes/dotnet.md (Functions) | NuGet |
| .NET tracer tarball / `.deb` (`TRACER_VERSION`) | runtimes/dotnet.md (containers) | GitHub repo `dd-trace-dotnet` |
| Go `github.com/DataDog/dd-trace-go/v2` | runtimes/go.md | GitHub repo `dd-trace-go` |
| PHP `datadog-setup.php` | runtimes/php.md (App Service Linux code) | GitHub repo `dd-trace-php` |
| Java agents, Ruby gem | runtimes/java.md, ruby.md | none: the docs use the latest-download URLs or an unpinned gem, so don't pin them |
| `datadog-ci` and its plugins | the Datadog CLI path | npm `@datadog/datadog-ci` (pin it where the pipeline installs it) |
| `serverless-init` image | Bicep / ARM / Custom sidecars, In-Container | none: use the major tag `1` (see below) |

## Terraform module and provider versions

Both modules need Terraform `>= 1.5.0` and an `azurerm` provider 4.x or later; the web app module also needs the `Azure/azapi` provider `>= 2.5.0`. The minimum `azurerm` version depends on the module release, and for the web app module on the submodule:

| Module | Releases | Needs `hashicorp/azurerm` |
|---|---|---|
| `DataDog/web-app-datadog/azurerm//modules/linux` | 1.3.0 and later | `>= 4.77.0` |
| | 1.0.2 to 1.2.0 | `>= 4.57.0` |
| | 1.0.0, 1.0.1 | `>= 4.36.0` |
| `DataDog/web-app-datadog/azurerm//modules/windows` | 1.4.1 and later | `>= 5.0.1` |
| | 1.3.0, 1.4.0 | `>= 4.77.0` |
| | 1.0.2 to 1.2.0 | `>= 4.57.0` |
| | 1.0.0, 1.0.1 | `>= 4.24.0` |
| `DataDog/container-app-datadog/azurerm` | 1.1.0 and later | `>= 4.70.0` |
| | 1.0.0, 1.0.1 | `>= 4.49.0` |

A release newer than this table can raise the minimum again. Before pinning a release, read its constraint: `curl -fsS https://raw.githubusercontent.com/DataDog/<repoName>/v<X.Y.Z>/modules/<linux|windows>/versions.tf` for the web app module, `.../v<X.Y.Z>/versions.tf` for the container app module. If that lookup fails, use the table.

Pin the latest module release (`version = "<X.Y.Z>"`) whose minimum, for the submodule you use, the project's `azurerm` constraint allows (a Windows app on `~> 4.80` gets 1.4.0, not 1.4.1). Don't copy the docs' `~> 1.0`: it floats to releases that need a newer provider than the project may allow. If the constraint allows a newer `azurerm` minor than its lock file pins (for example `~> 4.40` with 4.45 locked, and the module needs 4.57), run `terraform init -upgrade` to update the lock (or record it); that stays inside the user's constraint. If the constraint excludes every module release (for example `~> 3.0`, or `= 4.20.0`), **don't use the module and don't change the constraint yourself**: tell the user that the module needs `azurerm` `>= <version>`, that a major provider upgrade (3.x to 4.x, or 4.x to 5.x) has breaking changes for their other resources, and ask whether to upgrade or use another setup (the Datadog CLI as a pipeline step, or Custom).

## The `serverless-init` image tag

Images are tagged `1` / `1-alpine` (latest minor release, no breaking changes), `1.x.x` (an exact version), and `latest` (may include breaking changes). When you write the image yourself (Bicep, ARM, Custom, In-Container), use the tag **`1`**: `index.docker.io/datadog/serverless-init:1` for a sidecar, `datadog/serverless-init:1` in a Dockerfile `COPY --from=`, or `datadog/serverless-init:1-alpine` there when the app image is Alpine (musl). The docs' examples use `:latest`; a project that already uses `latest` can keep it. Don't pass `--sidecar-image` to `datadog-ci` and don't set `sidecar_image` / `datadog_sidecar.image` on the modules; they default to a current image.

## If a lookup fails

Empty output (exit status 1) means the lookup failed. Do **not** guess a version. Retry once. If it still fails:
- Python, Node.js, Go packages: add the dependency without a version and run the install command (`pip install ddtrace datadog-serverless-compat`, `npm install dd-trace @datadog/serverless-compat`, `go get github.com/DataDog/dd-trace-go/v2/ddtrace/tracer`) so the package manager resolves it.
- .NET packages: `dotnet add package <name>` without `--version` resolves the latest. A Dockerfile tarball download needs a version: stop and ask.
- Terraform modules: stop and ask the user for the module version.
