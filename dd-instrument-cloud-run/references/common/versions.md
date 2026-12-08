# Resolving the latest versions

Use this whenever a reference file says to set a version, or when you find an existing pinned version during an audit. Never guess or reuse a version number from memory; they change often.

## Lookups

GitHub release tag (strip the leading `v`):

```sh
curl -fsSI https://github.com/DataDog/<repoName>/releases/latest | grep -io '/tag/[^[:space:]]*' | cut -d/ -f3 | grep .
```

Package registries:

```sh
curl -fsS https://pypi.org/pypi/ddtrace/json | python3 -c 'import json,sys; print(json.load(sys.stdin)["info"]["version"])'
curl -fsS https://registry.npmjs.org/dd-trace/latest | python3 -c 'import json,sys; print(json.load(sys.stdin)["version"])'
```

| What | Where it's used | Lookup |
|---|---|---|
| Terraform module `DataDog/cloud-run-datadog/google` | terraform | GitHub repo `terraform-google-cloud-run-datadog`, then apply the provider rule in `../iac/terraform.md` |
| Python `ddtrace` | runtimes/python.md | PyPI |
| Node.js `dd-trace` | runtimes/nodejs.md | npm |
| Go `github.com/DataDog/dd-trace-go/v2` | runtimes/go.md | GitHub repo `dd-trace-go` |
| .NET tracer (`TRACER_VERSION`) | runtimes/dotnet.md | GitHub repo `dd-trace-dotnet` |
| Java agent, Ruby gem, PHP extension | runtimes/java.md, ruby.md, php.md | none: the docs use the latest-download URL or an unpinned gem, so don't pin them |
| `serverless-init` image | yaml, custom, in-container | none: use the major tag `1` (see below) |

## The `serverless-init` image tag

Images are tagged `1` / `1-alpine` (latest minor release, no breaking changes), `1.x.x` (an exact version), and `latest` (may include breaking changes). When you write the image yourself (yaml, custom, in-container), use the tag **`1`**: `gcr.io/datadoghq/serverless-init:1` for a sidecar, `datadog/serverless-init:1` in a Dockerfile `COPY --from=`, or `datadog/serverless-init:1-alpine` there when the app image is Alpine (musl); the glibc build fails at startup on Alpine. Don't pass `--sidecar-image` to `datadog-ci`, and don't set `datadog_sidecar.image` on the Terraform module; both default to a current image. If the project already pins an exact `1.x.x`, keep it only if it meets the workload's minimum supported version. Cloud Run Jobs require `1.9.0` or later; replace an older pin with the documented `1` tag (`1-alpine` on Alpine) rather than retaining an unsupported version.

## If a lookup fails

Empty output (exit status 1) means the lookup failed. Do **not** guess a version. Retry once. If it still fails:
- Python `ddtrace`, Node.js `dd-trace`, Go: add the dependency without a version and run the install command (`pip install ddtrace`, `npm install dd-trace`, `go get github.com/DataDog/dd-trace-go/v2/ddtrace/tracer`, plus `go get github.com/DataDog/dd-trace-go/contrib/net/http/v2` when you add the `net/http` integration) so the package manager resolves it.
- .NET: stop and ask the user for the tracer version; the Dockerfile download needs one.
- Terraform module: stop and ask the user for the module version.
