# Python (Django, Flask, FastAPI)

Load these guide rules first, as "The guide" in [SKILL.md](../SKILL.md) shows: S-01, S-07 and S-10 for the DDOT SDK, and S-14 for the upstream SDK. They hold the minimum versions, the settings and the current workarounds, and win over this file.

## Contents

- Choose the SDK
- Packages
- Attach the SDK
- Logs
- DDOT SDK for Python (recommended)

The SDK reads its whole configuration from the variables in [deployment.md](deployment.md). Python needs `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`: `opentelemetry-distro` defaults to gRPC, which the Datadog intake refuses and port 4318 does not speak.

## Choose the SDK

Step 2 of `SKILL.md` makes this choice, in this order:

1. **DDOT SDK for Python (recommended by Datadog, in Preview):** follow "DDOT SDK for Python (recommended)" at the end of this file. It's written as the difference from the upstream setup. On a service with no SDK yet, install the DDOT SDK directly and skip what removes or replaces the upstream one.
2. **Upstream OpenTelemetry SDK:** when the user or a policy chooses it, or the service already runs it. Unless they say otherwise, the other sections describe this setup.

## Packages

Find the manifest the build installs from (`pyproject.toml` with its lockfile, `requirements.txt`, `Pipfile`, `setup.py` or `setup.cfg`) and add the packages with the project's manager (`uv add`, `poetry add`, `pipenv install`), or edit the manifest by hand when the project uses plain `pip`.

1. Always: `opentelemetry-distro` and `opentelemetry-exporter-otlp-proto-http`. The distro configures the SDK from the environment variables.
2. The instrumentations for the libraries the app uses: with the app's dependencies installed in an environment, run `opentelemetry-bootstrap -a requirements`. It prints one `opentelemetry-instrumentation-*` package per detected library, such as `opentelemetry-instrumentation-django`, `-flask`, `-fastapi`, `-requests` or `-psycopg2`. Add those to the manifest; do not use `-a install`, which installs them without recording them.
3. Logs, only when step 4 of `SKILL.md` included them: `opentelemetry-instrumentation-logging`.
4. `python-dotenv`, only when the app relies on a local `.env` and nothing in its startup path loads it.

The `opentelemetry-instrumentation-*` packages are 0.x Beta releases, and each one pairs with a single SDK release (for example, 0.66b2 with 1.45.2). Install them in one command and let the resolver pick the pair, or pin the pair the resolver chose. Pinning one from another release makes the resolver fail or downgrade the SDK. Record the Beta status in `OPENTELEMETRY.md`; the opt-in question still follows the status table, where Python traces and metrics are Stable.

## Attach the SDK

Auto-instrumentation runs from the module that the existing command loads first, so the start command stays the same. Add these two lines at the top of that module, before any framework import:

```python
from opentelemetry.instrumentation.auto_instrumentation import initialize

initialize()  # configures the SDK from OTEL_* variables and instruments installed libraries
```

| Framework | Where |
|---|---|
| Django | `manage.py`, and `wsgi.py` or `asgi.py`, after the `os.environ.setdefault("DJANGO_SETTINGS_MODULE", ...)` line, which the Django instrumentation needs, and before `django` is imported |
| Flask | the module that creates `app = Flask(...)`, or the one that defines `create_app()` |
| FastAPI | the module that `uvicorn` or `gunicorn` loads, before `from fastapi import FastAPI` |

- `initialize()` is safe to call from several entry points of one process; the second call only logs a warning.
- **Pre-fork servers:** with `gunicorn --preload`, or uWSGI without `lazy-apps`, the module loads once in the master, and the metric reader's thread does not survive the fork. Call `initialize()` from gunicorn's `post_fork` hook in `gunicorn.conf.py` instead, or turn on `lazy-apps`.
- **`.env` files:** when the app loads `.env`, load it before `initialize()`, with `load_dotenv(override=False)` or the project's equivalent, so a real environment variable is never replaced by a blank file value.
- Leave out `opentelemetry-instrument <command>`: it works the same way but changes the start command.
- `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS`, a comma-separated list such as `urllib3,requests`, turns off noisy instrumentations without code.

## Logs

Only when step 4 of `SKILL.md` included logs. With `opentelemetry-instrumentation-logging` installed and `OTEL_LOGS_EXPORTER=otlp`, `initialize()` attaches a handler to the root logger, and records from the standard `logging` module are exported; no code is needed. Do not set `OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED`: current SDK releases no longer support it and only log a warning.

Only records at or above the root logger's level are exported, and that level defaults to `WARNING`, so INFO logs need the app's own `logging.basicConfig(level=...)` or `dictConfig` to run. Python logs are not yet Stable; name them in `OPENTELEMETRY.md`.

## DDOT SDK for Python (recommended)

On any route ([deployment.md](deployment.md), "DDOT SDK activation variables"):

1. Replace `opentelemetry-distro`, `opentelemetry-exporter-otlp-proto-http` and the `opentelemetry-instrumentation-*` packages with `ddtrace[opentelemetry]`, version 4.17.0 or later. The extra installs the `opentelemetry-sdk` and OTLP exporter packages that its metrics and logs need. Keep `opentelemetry-api` when the app calls it.
   - With `ddtrace` 4.17.x and 4.18.0, also pin `opentelemetry-api<1.46`, `opentelemetry-sdk<1.46` and the `opentelemetry-exporter-otlp*` packages of the same line. The extra doesn't cap them, and these versions import `opentelemetry._logs._internal`, which `opentelemetry-api` 1.46 removed: the SDK then prints `OpenTelemetry Logs support is not available` and exports no logs. Checked with 4.18.0: no log handler with `opentelemetry-api` 1.46.2, and one with 1.45.3. This is a workaround for [dd-trace-py#22793](https://github.com/DataDog/dd-trace-py/issues/22793); comment the pin as such, and remove it once a `ddtrace` release supports 1.46.
2. Replace the two `initialize` lines with `import ddtrace.auto`, at the same place. When the service already starts with `ddtrace-run`, keep that command and add no `import ddtrace.auto`: both load the same SDK.
3. Add the DDOT SDK activation variables, with `DD_LOGS_OTEL_ENABLED` from "Logs with DDOT SDKs" in [deployment.md](deployment.md): `true` on the direct route, `false` when the standard output is tailed. Keep `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`: `ddtrace` 4.17.x exports metrics and logs over gRPC by default, and their export to an HTTP endpoint fails without an error. `DD_RUNTIME_METRICS_ENABLED=true` sends the runtime metrics over OTLP from `ddtrace` 4.18.0; older versions send them to a Datadog Agent through DogStatsD. When a Datadog Agent is reachable, also set `DD_TRACE_STATS_COMPUTATION_ENABLED=false`, or `ddtrace` 4.18.0 sends it a second set of APM RED metrics under the Datadog SDK names.
4. When the app calls only Datadog APIs, also `import opentelemetry.metrics` in the entry module: `ddtrace` 4.17.x and 4.18.0 set up OTLP metrics and logs on the first import of `opentelemetry` (OTEL-3485).

To swap back, reverse the four steps.
