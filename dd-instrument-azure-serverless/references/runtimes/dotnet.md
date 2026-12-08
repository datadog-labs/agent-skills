# Runtime: .NET

## Contents

- Detect
- Documented workloads
- App Service, Linux code
- App Service, Windows
- Containers (App Service Linux container, Container Apps)
- Functions
- Code changes required
- Editing the project file by hand

Everything .NET-specific. Use it together with the workload file under `../workloads/`.

## Detect

`*.csproj`, `dotnet_version` in `application_stack`, `linuxFxVersion` `DOTNETCORE|…`, `netFrameworkVersion`, `FUNCTIONS_WORKER_RUNTIME=dotnet` / `dotnet-isolated`, or an `mcr.microsoft.com/dotnet` base image.

## Documented workloads

App Service Linux code, Windows code (site extension), Linux containers (App Service and Container Apps), Functions.

The CLR profiling API allows one profiler at a time. If the app already runs another APM agent's profiler (`CORECLR_PROFILER` set to something else, Application Insights profiler, New Relic, Dynatrace), tell the user only one can run and ask before continuing.

## App Service, Linux code

Add the `Datadog.Trace.Bundle` NuGet package to the app's project (`dotnet add package Datadog.Trace.Bundle --version <VERSION>`, which updates the `.csproj`; or record it, and add it to the `.csproj` by hand as in [Editing the project file by hand](#editing-the-project-file-by-hand)). It copies the tracer into a `datadog/` folder in the publish output, which deploys to `/home/site/wwwroot/datadog`.

Then the CLR profiler settings, as app settings:

```
CORECLR_ENABLE_PROFILING=1
CORECLR_PROFILER={846F5F1C-F9AE-4B07-969E-05C26BC060D8}
CORECLR_PROFILER_PATH=/home/site/wwwroot/datadog/linux-x64/Datadog.Trace.ClrProfiler.Native.so
DD_DOTNET_TRACER_HOME=/home/site/wwwroot/datadog
```

- **Terraform module and Datadog CLI:** they add these settings themselves (the module whenever `application_stack.dotnet_version` is set; the CLI when it detects .NET). Don't add them again.
- **Bicep / ARM / Custom:** add them to the app settings next to the Datadog ones. (The docs' Bicep comments show `/datadog/tracer` paths; those are for containers. Code apps use `/home/site/wwwroot/datadog`, as above.)

## App Service, Windows

The site extension provides the tracer. Add nothing to the app, and no `CORECLR_*` settings.

## Containers (App Service Linux container, Container Apps)

The tracer version comes from `../common/versions.md` (GitHub repo `dd-trace-dotnet`). Set it as the `ARG` default.

**Sidecar.** Install the tracer in the final stage and turn on the profiler in the image:

```dockerfile
ARG TRACER_VERSION=<VERSION>
RUN mkdir -p /datadog/tracer /home/LogFiles/dotnet
ADD https://github.com/DataDog/dd-trace-dotnet/releases/download/v${TRACER_VERSION}/datadog-dotnet-apm-${TRACER_VERSION}.tar.gz /datadog/tracer
RUN cd /datadog/tracer && tar -zxf datadog-dotnet-apm-${TRACER_VERSION}.tar.gz && rm datadog-dotnet-apm-${TRACER_VERSION}.tar.gz
ENV CORECLR_ENABLE_PROFILING=1 \
    CORECLR_PROFILER={846F5F1C-F9AE-4B07-969E-05C26BC060D8} \
    CORECLR_PROFILER_PATH=/datadog/tracer/Datadog.Trace.ClrProfiler.Native.so \
    DD_DOTNET_TRACER_HOME=/datadog/tracer
```

- Alpine (musl): use `datadog-dotnet-apm-${TRACER_VERSION}-musl.tar.gz`. arm64: use `datadog-dotnet-apm-${TRACER_VERSION}.arm64.tar.gz`. Keep the same `CORECLR_PROFILER_PATH`: every archive has `Datadog.Trace.ClrProfiler.Native.so` at its root, a loader that picks the architecture-specific profiler, so no per-architecture path is needed.
- `DD_DOTNET_TRACER_HOME=/datadog/tracer` matches the Datadog CLI's setting for containers (`--dotnet`). On the Terraform module, don't set `container_config.is_dotnet` (see `../workloads/app-service-linux.md`); the image's `ENV` covers it.
- **App Service** containers: the docs recommend writing .NET logs to `/home/LogFiles/dotnet` (created above).

**In-container.** Copy the whole `serverless-init` image (not just `/datadog-init`) so its `dotnet.sh` installer is available:

```dockerfile
COPY --from=datadog/serverless-init:1 / /app/
RUN --mount=type=secret,id=github-token,env=GITHUB_TOKEN \
    chmod +x /app/dotnet.sh && /app/dotnet.sh
ENTRYPOINT ["/app/datadog-init"]
CMD ["dotnet", "<App>.dll"]
```

This replaces the `COPY --from=… /datadog-init` line in the workload file. `RUN --mount=type=secret` needs BuildKit; without it, drop the `--mount` part and tell the user the installer may be rate-limited by GitHub. For Alpine or arm64, use the tarball install into `/dd_tracer/dotnet/` instead of `dotnet.sh`, without the `ENV` lines (`serverless-init` sets the profiler up when it finds the tracer there).

## Functions

Add the **`Datadog.AzureFunctions`** NuGet package (`dotnet add package Datadog.AzureFunctions --version <VERSION>`, or record it and add it by hand as in [Editing the project file by hand](#editing-the-project-file-by-hand)). Not `Datadog.Trace.Bundle`, and not `Datadog.Serverless.Compat`.

Start the compatibility layer in code:

- **Isolated worker** (`FUNCTIONS_WORKER_RUNTIME=dotnet-isolated`, a `Program.cs` that builds a host): call it first thing, before the host is built:

  ```csharp
  Datadog.Serverless.CompatibilityLayer.Start();

  var host = new HostBuilder()
      .ConfigureFunctionsWebApplication()
      .Build();
  ```

- **In-process** (`FUNCTIONS_WORKER_RUNTIME=dotnet`): add `Microsoft.Azure.Functions.Extensions` and a `FunctionsStartup` class (or reuse the existing one) whose `Configure` calls `Datadog.Serverless.CompatibilityLayer.Start();`, with `[assembly: FunctionsStartup(typeof(<Namespace>.Startup))]` and `using Datadog.Serverless;`.

Then the profiler app settings for the app's OS:

```
# Linux
CORECLR_ENABLE_PROFILING=1
CORECLR_PROFILER={846F5F1C-F9AE-4B07-969E-05C26BC060D8}
CORECLR_PROFILER_PATH=/home/site/wwwroot/datadog/linux-x64/Datadog.Trace.ClrProfiler.Native.so
DD_DOTNET_TRACER_HOME=/home/site/wwwroot/datadog

# Windows
CORECLR_ENABLE_PROFILING=1
CORECLR_PROFILER={846F5F1C-F9AE-4B07-969E-05C26BC060D8}
CORECLR_PROFILER_PATH_64=C:\home\site\wwwroot\datadog\win-x64\Datadog.Trace.ClrProfiler.Native.dll
CORECLR_PROFILER_PATH_32=C:\home\site\wwwroot\datadog\win-x86\Datadog.Trace.ClrProfiler.Native.dll
DD_DOTNET_TRACER_HOME=C:\home\site\wwwroot\datadog
```

## Code changes required

Functions only: the `Start()` call above.

## Editing the project file by hand

When you can't run `dotnet add package`, add the package to the `.csproj` yourself, as a line of its own:

- **Insert a whole new line** in the `<ItemGroup>` that holds the other `<PackageReference>` entries, for example `<PackageReference Include="Datadog.AzureFunctions" Version="<VERSION>" />`. Anchor the edit on a complete existing line, through its closing `/>`, and put your line before or after it. Never split an existing line, and never end the text you replace in the middle of a line: dropping one space there (`Include="Microsoft.Azure.Functions.Worker"Version="2.52.0"`) makes the file invalid XML, and `dotnet build` fails with `MSB4025: The project file could not be loaded`.
- **Leave every existing line byte-for-byte unchanged**, including its spacing.
- **Read the `.csproj` back** after the edit. Each `<PackageReference>` must be a complete element with a space between its attributes. Fix anything that isn't before you go on.

Add code the same way: the `CompatibilityLayer.Start();` call in `Program.cs` goes on new lines before the existing statement, which stays as it was (`var builder = FunctionsApplication.CreateBuilder(args);`, not `var builder =FunctionsApplication…`).
