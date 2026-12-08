# Runtime: PHP

Everything PHP-specific. Use it together with the setup-type file under `../iac/`.

## Detect

`composer.json`, or a `php` base image.

## Documented workload types

Services (sidecar and in-container) and jobs. PHP isn't documented for Cloud Run functions: if a PHP function is in scope, stop for it and tell the user.

## Tracer (every setup type)

For a PHP service deployed from source without a Dockerfile, stop and ask the user to provide a Dockerfile-based build before editing the deployment configuration. The Datadog CLI adds the sidecar but cannot install the PHP tracer extension into the buildpack-generated app image.

Install the tracer extension in the final stage of the Dockerfile:

```dockerfile
RUN curl -LO https://github.com/DataDog/dd-trace-php/releases/latest/download/datadog-setup.php \
  && php datadog-setup.php --php-bin=all
```

- On Alpine, install `libgcc` first (`apk add libgcc`).
- The installer needs `curl`; if the image doesn't have it, install it first the way the Dockerfile installs other packages.
- Don't pass `--enable-appsec` or `--enable-profiling` unless the user asks.
- Don't pin a version; the URL serves the latest.

## In-Container

The `CMD` after `ENTRYPOINT ["/app/datadog-init"]` is the image's normal start command, for example:

```dockerfile
ENTRYPOINT ["/app/datadog-init"]
CMD ["apache2-foreground"]
```

## Code changes required on every setup type

None.
