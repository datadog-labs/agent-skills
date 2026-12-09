# Runtime: Python

Everything Python-specific. Use it together with the setup-type file under `../iac/`.

## Detect

`requirements.txt` / `pyproject.toml`, a `python` base image, or a function `--runtime python3xx`.

## Documented workload types

Services (sidecar and in-container), functions, jobs.

## Tracer package

Resolve the newest `ddtrace` release whose `Requires-Python` supports the app's deployed Python runtime and the project's declared Python constraint. This compatibility check takes precedence over the unconditional `latest` lookup and unversioned-install fallback in `../common/versions.md`; if compatibility cannot be verified, stop and ask. Add the compatible version to the app's dependencies:

```text
ddtrace==<LATEST_COMPATIBLE_DDTRACE_VERSION>
```

- `requirements.txt`: add the line, unless it's a compiled lockfile. If there's a `requirements.in` next to it, or its header says it was generated (`pip-compile`, `uv pip compile`), add `ddtrace` to `requirements.in` instead and run the exact command from the header to regenerate the `.txt` (if you can't, record it and tell the user it's required before building; see the lockfile ground rule in SKILL.md). Never hand-edit a compiled `requirements.txt`: with `--hash` lines, pip runs in hash mode and rejects an unhashed line.
- `pyproject.toml`: add it to the project's dependencies in the format the file already uses, and run the lock command (`poetry lock`, `uv lock`, …), or record it and tell the user it's required before building.

Make sure the image installs those dependencies (it usually does with `pip install -r requirements.txt`). Don't add `datadog-lambda`.

## Sidecar (terraform, yaml, datadog-ci, custom)

Start the app with `ddtrace-run` in front of its existing command, wherever the start command lives:

| Start command in | Change |
|---|---|
| Dockerfile `CMD` / `ENTRYPOINT` | `CMD ["ddtrace-run", "python", "app.py"]`, `CMD ["ddtrace-run", "gunicorn", "-b", ":8080", "main:app"]` |
| `Procfile` (source deploys with buildpacks) | `web: ddtrace-run gunicorn -b :$PORT main:app` |
| `--command` / `--args` or the container `command` in IaC | prepend `ddtrace-run` to the command |

Keep every original argument. If there's no start command anywhere you can edit (a source deploy with no `Procfile` that relies on the buildpack's default entrypoint), ask the user how the app is started instead of guessing.

## In-Container

The `CMD` after `ENTRYPOINT ["/app/datadog-init"]` is the `ddtrace-run`-wrapped command:

```dockerfile
ENTRYPOINT ["/app/datadog-init"]
CMD ["ddtrace-run", "python", "path/to/app.py"]
```

## Functions

Add `ddtrace` to `requirements.txt`, or to `requirements.in` when the project compiles its `requirements.txt` from one, as above. A function has no start command you control, so nothing would load the tracer; load it in code instead, in the module that defines the function (usually `main.py`), before any other import:

```python
import ddtrace.auto  # noqa: F401  (before the other imports)

import functions_framework
```

A module docstring and `from __future__ import ...` lines must stay first (Python rejects a `__future__` import after other code); put `import ddtrace.auto` right after them.

Don't add `ddtrace-run` or change the entry point.

## Code changes required on every setup type

Functions only: the `import ddtrace.auto` line above. Services and jobs need nothing beyond the package and start command.
