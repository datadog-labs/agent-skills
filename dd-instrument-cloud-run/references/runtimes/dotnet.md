# Runtime: .NET

Everything .NET-specific. Use it together with the setup-type file under `../iac/`.

## Detect

`*.csproj`, an `mcr.microsoft.com/dotnet` base image, or a function `--runtime dotnetX`.

## Documented workload types

Services (sidecar and in-container), functions, jobs.

The tracer version comes from `../common/versions.md` (GitHub repo `dd-trace-dotnet`, strip the `v`). Set it as the `ARG` default so the build works without extra flags.

## Sidecar (terraform, yaml, datadog-ci, custom)

For a .NET service deployed from source without a Dockerfile, stop and ask the user to provide a Dockerfile-based build before editing the deployment configuration. The Datadog CLI adds the sidecar but can't install the tracer or enable the CLR profiler in the buildpack-generated app image. (Functions use the NuGet approach below instead.)

Install the tracer in the final stage of the Dockerfile, and enable the CLR profiler.

Standard Linux (glibc) image:

```dockerfile
ARG TRACER_VERSION=<LATEST_DOTNET_TRACER_VERSION>
RUN curl -L -s "https://github.com/DataDog/dd-trace-dotnet/releases/download/v${TRACER_VERSION}/datadog-dotnet-apm_${TRACER_VERSION}_amd64.deb" --output datadog-dotnet-apm.deb && \
   dpkg -i datadog-dotnet-apm.deb
ENV CORECLR_ENABLE_PROFILING=1 \
    CORECLR_PROFILER={846F5F1C-F9AE-4B07-969E-05C26BC060D8} \
    CORECLR_PROFILER_PATH=/opt/datadog/Datadog.Trace.ClrProfiler.Native.so \
    DD_DOTNET_TRACER_HOME=/opt/datadog
```

Alpine (musl) image:

```dockerfile
ARG TRACER_VERSION=<LATEST_DOTNET_TRACER_VERSION>
ADD https://github.com/DataDog/dd-trace-dotnet/releases/download/v${TRACER_VERSION}/datadog-dotnet-apm-${TRACER_VERSION}-musl.tar.gz /tmp/datadog-dotnet-apm.tar.gz
RUN mkdir -p /dd_tracer/dotnet/ && tar -xzvf /tmp/datadog-dotnet-apm.tar.gz -C /dd_tracer/dotnet/ && rm /tmp/datadog-dotnet-apm.tar.gz
ENV CORECLR_ENABLE_PROFILING=1 \
    CORECLR_PROFILER={846F5F1C-F9AE-4B07-969E-05C26BC060D8} \
    CORECLR_PROFILER_PATH=/dd_tracer/dotnet/linux-musl-x64/Datadog.Trace.ClrProfiler.Native.so \
    DD_DOTNET_TRACER_HOME=/dd_tracer/dotnet
```

Add these as new instructions after the final stage's existing ones (before `USER`, `ENTRYPOINT` and `CMD`); don't fold them into the Dockerfile's existing `RUN` or `ENV` lines, so the original instructions stay unchanged. The glibc install needs `curl` in the image; if the final stage doesn't have it, install it first the way the Dockerfile installs other packages. The `CORECLR_*` variables are what turn on automatic instrumentation (see `https://docs.datadoghq.com/tracing/trace_collection/automatic_instrumentation/dd_libraries/dotnet-core/`); `serverless-init` can't set them from a separate container.

## In-Container

`serverless-init` sets the profiler up itself when it finds the tracer under `/dd_tracer/dotnet/`. Copy the whole `serverless-init` image (not just `/datadog-init`) so its `dotnet.sh` installer is available:

```dockerfile
COPY --from=datadog/serverless-init:1 / /app/
RUN --mount=type=secret,id=github-token,env=GITHUB_TOKEN \
    chmod +x /app/dotnet.sh && /app/dotnet.sh
ENTRYPOINT ["/app/datadog-init"]
CMD ["dotnet", "<App>.dll"]
```

This replaces the `COPY --from=datadog/serverless-init:1 /datadog-init /app/datadog-init` line in `../iac/in-container.md`. Tell the user the build needs `--secret id=github-token,env=GITHUB_TOKEN` if GitHub rate-limits the installer.

`RUN --mount=type=secret` needs BuildKit, so check how the project builds the image. On a builder without BuildKit (for example the plain `docker build` step of `gcr.io/cloud-builders/docker` without `DOCKER_BUILDKIT=1`), the Dockerfile won't parse: drop the `--mount=type=secret,id=github-token,env=GITHUB_TOKEN` part and tell the user the installer may then be rate-limited, or use the tarball install below instead. For Alpine images, copy from `datadog/serverless-init:1-alpine` instead. For Alpine or arm64 images, use the tarball install from the Sidecar section (into `/dd_tracer/dotnet/`, with `-musl` or `.arm64` in the file name) instead of `dotnet.sh`, without the `ENV` lines.

## Functions

Add the `Datadog.Trace.Bundle` NuGet package to the project (run `dotnet add package Datadog.Trace.Bundle`, or record it and tell the user it's required before building), and set these environment variables on the function where the setup-type file sets them:

```
CORECLR_ENABLE_PROFILING=1
CORECLR_PROFILER={846F5F1C-F9AE-4B07-969E-05C26BC060D8}
CORECLR_PROFILER_PATH=/layers/google.dotnet.publish/publish/bin/datadog/linux-x64/Datadog.Trace.ClrProfiler.Native.so
DD_DOTNET_TRACER_HOME=/layers/google.dotnet.publish/publish/bin/datadog
```

## Code changes required on every setup type

None.
