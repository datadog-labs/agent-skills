# Python (Django, Flask, FastAPI)

Load these guide rules first, as "The guide" in [SKILL.md](../SKILL.md) shows: S-01, S-03, S-07, S-10 and the section `### 2. Install or reuse one SDK` for the DDOT SDK, and S-03, S-10 and S-14 for the upstream SDK. They hold the minimum versions, the settings, the limitations and the current workarounds, which this file doesn't repeat, and they win over it.

## Contents

- Choose the SDK
- Packages
- Attach the SDK
- Logs
- DDOT SDK for Python (recommended)

The SDK reads its whole configuration from the variables in [deployment.md](deployment.md).

## Choose the SDK

Step 2 of `SKILL.md` makes this choice, in this order:

1. **DDOT SDK for Python (recommended by Datadog, in Preview):** follow "DDOT SDK for Python (recommended)" at the end of this file. It's written as the difference from the upstream setup. On a service with no SDK yet, install the DDOT SDK directly and skip what removes or replaces the upstream one.
2. **Upstream OpenTelemetry SDK:** when the user or a policy chooses it, or the service already runs it. Unless they say otherwise, the other sections describe this setup.

## Packages

Find the manifest the build installs from (`pyproject.toml` with its lockfile, `requirements.txt`, `Pipfile`, `setup.py` or `setup.cfg`) and add the packages with the project's manager (`uv add`, `poetry add`, `pipenv install`), or edit the manifest by hand when the project uses plain `pip`.

1. Always: `opentelemetry-distro` and `opentelemetry-exporter-otlp-proto-http`. The distro configures the SDK from the environment variables.
2. The instrumentations for the libraries the app uses: with the app's dependencies installed in an environment, run `opentelemetry-bootstrap -a requirements`. It prints one `opentelemetry-instrumentation-*` package per detected library, such as `opentelemetry-instrumentation-django`, `-flask`, `-fastapi`, `-requests` or `-psycopg2`. Add to the manifest the ones for the libraries that the app itself uses. The command also lists standard library modules, such as `sqlite3` and `asyncio`, and libraries that only other packages use: leave those out, unless the app uses them. Do not use `-a install`, which installs them all without recording them.
3. Logs, only when step 4 of `SKILL.md` included them: `opentelemetry-instrumentation-logging`.
4. Metrics, when in scope: `opentelemetry-instrumentation-system-metrics`, for the runtime metrics (guide rule S-14). `opentelemetry-bootstrap` doesn't list it. Its metrics can count as custom metrics: say so in `OPENTELEMETRY.md`.
5. `python-dotenv`, only when the app relies on a local `.env` and nothing in its startup path loads it.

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

On any route:

1. Replace `opentelemetry-distro`, `opentelemetry-exporter-otlp-proto-http` and the `opentelemetry-instrumentation-*` packages with `ddtrace[opentelemetry]`, and the `opentelemetry-*` pins of guide rule S-01 with their comment. The pins are also needed with the released `ddtrace` 4.18.0: it set up no log handler with `opentelemetry-api` 1.46.2, and one with 1.45.3. Keep `opentelemetry-api` when the app calls it.
2. Replace the two `initialize` lines with `import ddtrace.auto`, at the same place. When the service already starts with `ddtrace-run`, keep that command and add no `import ddtrace.auto`: both load the same SDK.
3. Add the DDOT SDK activation variables of [deployment.md](deployment.md), with the Python items of S-01, such as the client-side stats setting when a Datadog Agent is reachable.
4. Unless the app already imports `opentelemetry`, add `import opentelemetry.metrics` to the entry module, as S-01 explains, including when the app calls no telemetry API at all. Without it, `ddtrace` 4.18.0 sends traces but no runtime metrics and no OTLP logs, and prints no warning. Check that `cpython.gc.collections` arrives.

To swap back, reverse the four steps.
