# Runtime: PHP

Everything PHP-specific. Use it together with the workload file under `../workloads/`.

## Detect

`composer.json`, `php_version` in `application_stack`, `linuxFxVersion` `PHP|8.x`, or a `php` base image.

## Documented workloads

App Service Linux code, Linux containers (App Service and Container Apps). Not Windows App Service or Functions: stop for those and tell the user.

## App Service, Linux code

The tracer extension is installed when the app starts, by a startup script that the app's startup command runs. Add a script to the repo (for example `datadog-startup.sh`, deployed with the code), using the latest `dd-trace-php` release from `../common/versions.md`:

```bash
#!/usr/bin/env bash
echo "Setting up Datadog tracing for PHP"
DD_PHP_TRACER_VERSION=<VERSION>
DD_PHP_TRACER_URL=https://github.com/DataDog/dd-trace-php/releases/download/${DD_PHP_TRACER_VERSION}/datadog-setup.php

echo "Installing PHP tracer from ${DD_PHP_TRACER_URL}"
if curl -LO --fail "${DD_PHP_TRACER_URL}"; then
    eval "php datadog-setup.php --php-bin=all"
else
    echo "Downloading the tracer was unsuccessful"
fi

service nginx reload
```

- If the project ships its own NGINX config and already copies it in a startup step (`cp /home/site/wwwroot/default /etc/nginx/sites-available/default`), keep that line before the reload.
- Point the startup command at it through `bash`, since a zip deploy can drop the executable bit (`site_config.app_command_line = "bash /home/site/wwwroot/datadog-startup.sh"`, `appCommandLine`, or `az webapp config set --startup-file`, which the user runs). If a startup command already exists, run the existing one from the script after the tracer installs, rather than replacing it.
- Don't pass `--enable-appsec` or `--enable-profiling`.
- The docs' version of this script has a bare `return` after the failure message, which a non-sourced script rejects; it's left out here so the app still starts (untraced) if the download fails.

## Containers (App Service Linux container, Container Apps)

Install the extension in the image's final stage:

```dockerfile
RUN curl -LO https://github.com/DataDog/dd-trace-php/releases/latest/download/datadog-setup.php \
  && php datadog-setup.php --php-bin=all
```

- On Alpine, `apk add libgcc` first. The installer needs `curl`; install it first if the image lacks it.
- Don't pin a version here; the URL serves the latest. No `--enable-appsec` / `--enable-profiling`.
- In-container, the `CMD` after `ENTRYPOINT ["/app/datadog-init"]` is the image's start command (`CMD ["apache2-foreground"]`); the official `php` image's inherited `docker-php-entrypoint` goes first in the `CMD` if the Dockerfile relied on it.

## Code changes required

None.
