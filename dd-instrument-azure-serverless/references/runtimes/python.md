# Runtime: Python

Everything Python-specific. Use it together with the workload file under `../workloads/`.

## Detect

`requirements.txt` / `pyproject.toml`, `python_version` in `application_stack`, `linuxFxVersion` `PYTHON|3.x`, `FUNCTIONS_WORKER_RUNTIME=python`, or a `python` base image.

## Documented workloads

App Service Linux code, Linux containers (App Service and Container Apps), Functions. **Not** Windows App Service: stop for it and tell the user.

## Packages and versions

Resolve the newest `ddtrace` release whose `Requires-Python` supports the app's Python version and the project's declared constraint; this check takes precedence over the unconditional latest in `../common/versions.md`. If compatibility can't be verified, stop and ask. Functions also need `datadog-serverless-compat`, which requires Python 3.10 or later: on an older Functions runtime, stop for that app and tell the user.

How to add them:
- `requirements.txt`: add `ddtrace==<VERSION>` (and, for Functions, `datadog-serverless-compat==<VERSION>`), unless it's a compiled lockfile. If there's a `requirements.in` next to it, or its header says it was generated (`pip-compile`, `uv pip compile`), add them to `requirements.in` instead and run the exact command from the header to regenerate the `.txt` (or record it and tell the user it's required before deploying). Never hand-edit a compiled `requirements.txt`: with `--hash` lines, pip rejects an unhashed line.
- `pyproject.toml`: add them in the format the file uses and run the lock command (`poetry lock`, `uv lock`), or record it.

Check the app's dependencies are actually installed at deploy time: App Service and Functions run `pip install -r requirements.txt` during a remote build (`SCM_DO_BUILD_DURING_DEPLOYMENT=true`, the default for `az webapp up` and the Oryx build), or CI installs them into the package (`pip install --target .python_packages/lib/site-packages` for Functions). If the deploy zips the code with neither, tell the user the new packages won't be installed.

## App Service, Linux code

Start the app with `ddtrace-run` in front of its startup command, wherever the startup command is set:

| Startup command in | Change |
|---|---|
| Terraform `site_config.app_command_line` | `"ddtrace-run gunicorn --bind=0.0.0.0 --timeout 600 app:app"` |
| Bicep / ARM `siteConfig.appCommandLine` | the same |
| `az webapp config set --startup-file` / `az webapp up --startup-file` in CI or scripts | the same, in that flag |
| a startup script (`startup.sh`) the command runs | prefix the `gunicorn` / `uvicorn` / `python` line inside it |

Keep every original argument. **If no startup command is set anywhere**, App Service's Oryx build generates one at runtime (for example `gunicorn --bind=0.0.0.0 --timeout 600 app:app` for a Flask `app` in `app.py`, or `<project>.wsgi` for Django). Set an explicit one with `ddtrace-run` in front only when you can identify the app object unambiguously from the code (the module and the WSGI/ASGI variable name); otherwise ask the user for their start command. With the Datadog CLI path and no IaC, the startup command is changed with `az webapp config set --startup-file`, which the user runs: give them the exact command.

## Containers (App Service Linux container, Container Apps)

Sidecar: start the app with `ddtrace-run` in front of the Dockerfile's command, keeping every argument: `CMD ["ddtrace-run", "gunicorn", "-b", ":8080", "main:app"]`. If a deployment-level command override exists (Container Apps `command` / `args`, App Service `app_command_line`), prefix that instead.

In-container: the `CMD` after `ENTRYPOINT ["/app/datadog-init"]` is the `ddtrace-run`-wrapped command:

```dockerfile
ENTRYPOINT ["/app/datadog-init"]
CMD ["ddtrace-run", "gunicorn", "-b", ":8080", "main:app"]
```

Make sure the image installs the requirements (`pip install -r requirements.txt`); it usually does.

## Functions

Add both packages to `requirements.txt` (above). Start the compatibility layer and load the tracer at the top of the app's entry point, before any other import:

```python
from datadog_serverless_compat import start
start()

import ddtrace.auto  # noqa: E402, F401

import azure.functions as func
```

- **v2 programming model** (decorators on a `func.FunctionApp()` in `function_app.py`): put it at the top of `function_app.py`.
- **v1 programming model** (a `function.json` and `__init__.py` per function): the docs show one entry point, and v1 has one per function. Stop for that app and ask the user how they want it handled rather than adding `start()` to every function.
- A module docstring and `from __future__ import ...` lines must stay first; put the block right after them.

No app settings beyond the workload file's. Don't add `ddtrace-run`.

## Code changes required

Functions: the block above. App Service code and containers: none beyond the package and the start command.
