# Java

Load these guide rules first, as "The guide" in [SKILL.md](../SKILL.md) shows: S-01, S-03, S-07, S-10 and the section `### 2. Install or reuse one SDK` for the DDOT SDK, with S-09 when the image already contains a Java agent, and S-03, S-10 and S-14 for the upstream SDK. They hold the minimum versions, the settings, the limitations and the current workarounds, which this file doesn't repeat, and they win over it.

## Contents

- Choose the SDK
- Choose the upstream attach method
- Upstream OpenTelemetry SDK Java agent
- Spring Boot starter
- SDK with autoconfiguration
- DDOT SDK for Java (recommended)

Upstream Java traces, metrics and logs are all Stable, so no opt-in question applies to Java. Every method below reads its whole configuration from the variables in [deployment.md](deployment.md).

## Choose the SDK

Step 2 of `SKILL.md` makes this choice, in this order:

1. **DDOT SDK for Java (recommended by Datadog, in Preview):** follow "DDOT SDK for Java (recommended)" at the end of this file. It's written as the difference from the upstream setup. On a service with no SDK yet, install the DDOT SDK directly and skip what removes or replaces the upstream one.
2. **Upstream OpenTelemetry SDK:** when the user or a policy chooses it, or the service already runs it. Unless they say otherwise, the other sections describe this setup.

## Choose the upstream attach method

1. **Upstream OpenTelemetry SDK Java agent** (the default for the upstream SDK): it instruments common frameworks, HTTP clients and logging libraries with no code change. It needs Java 8 or later and a JVM that accepts a `-javaagent` option.
2. **An app that already uses the OpenTelemetry Spring Boot starter** keeps it; see "Spring Boot starter".
3. **SDK with autoconfiguration:** only when the JVM cannot take a `-javaagent` option, or when the app already builds its own SDK. It produces only the spans of the app and of the instrumentation libraries it wires itself.

## Upstream OpenTelemetry SDK Java agent

1. **Fetch the jar at build time, pinned.** Find the newest version in `https://repo1.maven.org/maven2/io/opentelemetry/javaagent/opentelemetry-javaagent/maven-metadata.xml` (the `<release>` element). Do not commit the jar, because the build can fetch this large binary itself. In a Dockerfile:

   ```dockerfile
   ARG OTEL_JAVAAGENT_VERSION=<version>
   ADD --chmod=755 https://repo1.maven.org/maven2/io/opentelemetry/javaagent/opentelemetry-javaagent/${OTEL_JAVAAGENT_VERSION}/opentelemetry-javaagent-${OTEL_JAVAAGENT_VERSION}.jar /otel/javaagent.jar
   ENV JAVA_TOOL_OPTIONS="-javaagent:/otel/javaagent.jar"
   ```

   Keep `--chmod=755`: without it, only root can read the downloaded jar, and in an image that runs as another user the JVM stops at startup with `Error opening zip file or JAR manifest missing`. `644` fails too, because it also applies to the `/otel` folder.

   Put these lines in the runtime stage, after any build step: every JVM that starts after this `ENV`, Maven and Gradle included, loads the agent. Without a Dockerfile, copy the same artifact (`io.opentelemetry.javaagent:opentelemetry-javaagent`) into the build output with the build tool, for example Maven's `dependency:copy` goal or a Gradle `Copy` task.
2. **Attach it without changing the start command.** Set `JAVA_TOOL_OPTIONS=-javaagent:<path to jar>` in the start surface. When `JAVA_TOOL_OPTIONS` already has a value, append to it. A start script that expands `${JAVA_TOOL_OPTIONS}` on the `java` command line loads the agent twice: remove that expansion, since the JVM already reads the variable.
3. **Configure it with the variables** from [deployment.md](deployment.md). In a container, or on the Datadog Agent route, also turn off the host detectors, as "Host attributes" shows.

Useful variables, all optional: `OTEL_INSTRUMENTATION_<NAME>_ENABLED=false` turns off one instrumentation, and `OTEL_JAVAAGENT_DEBUG=true` logs every span, for troubleshooting only.

The jar path is the only Java-agent-specific setting, so the Dockerfile keeps the same `JAVA_TOOL_OPTIONS` line after a swap.

## Spring Boot starter

The OpenTelemetry Spring Boot starter reads the same `OTEL_*` variables. When `OTEL_JAVA_GLOBAL_AUTOCONFIGURE_ENABLED=true` is set, keep it, with the shared `OTEL_EXPORTER_OTLP_PROTOCOL` (guide rule S-03). Keep the starter's settings in the deployment's environment, not in `application.properties` or `application.yaml`: a property set there overrides the variable. Remove `otel.exporter.otlp.*` endpoint, header, protocol and temporality properties that the variables now provide, and any code that adds exporter headers. In a container, or on the Datadog Agent route, turn off the host detectors, as "Host attributes" in [deployment.md](deployment.md) shows.

## SDK with autoconfiguration

Import the BOM `io.opentelemetry:opentelemetry-bom` and add `io.opentelemetry:opentelemetry-sdk-extension-autoconfigure` and `io.opentelemetry:opentelemetry-exporter-otlp`. Start the SDK once at startup, before the app serves requests:

```java
import io.opentelemetry.sdk.autoconfigure.AutoConfiguredOpenTelemetrySdk;

public final class OtelSetup {
  /** Starts the SDK from OTEL_* variables and registers it as the global OpenTelemetry instance. */
  public static void init() {
    AutoConfiguredOpenTelemetrySdk.initialize();
  }
}
```

This path needs the shared `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`: its default is `grpc`.

`initialize()` reads every `OTEL_*` variable, including `OTEL_RESOURCE_ATTRIBUTES` and `OTEL_SDK_DISABLED`, registers the global instance and adds a shutdown hook. Use no builder option that sets an exporter, endpoint or resource. Application code then gets its tracers and meters from `GlobalOpenTelemetry` or the OpenTelemetry API.

Application logs reach the SDK only through an appender, such as the OTel Logback or Log4j appender (`io.opentelemetry.instrumentation:opentelemetry-logback-appender-1.0` or `opentelemetry-log4j-appender-2.17`), installed with `OpenTelemetryAppender.install(GlobalOpenTelemetry.get())`. Record logs as not configured when the app has none.

## DDOT SDK for Java (recommended)

On any route. Where nothing tails the standard output, a service that needs its logging-library logs keeps the upstream OpenTelemetry Java agent ("Logs with DDOT SDKs" in [deployment.md](deployment.md)).

1. Fetch `dd-java-agent` instead of the upstream jar, pinned: `https://repo1.maven.org/maven2/com/datadoghq/dd-java-agent/<version>/dd-java-agent-<version>.jar`, to the same path, so `JAVA_TOOL_OPTIONS` stays the same. Replace a download of the latest release, such as `https://dtdg.co/latest-java-tracer`, with this URL, so that a rebuild doesn't change the SDK.
2. When the image already loads `dd-java-agent`, for example with `-javaagent` in its `ENTRYPOINT`, keep that attach method, set no `JAVA_TOOL_OPTIONS`, and apply guide rule S-09: one `-javaagent` per JVM, and no `-Ddd.*` system property that overrides a variable.
3. Add the DDOT SDK activation variables of [deployment.md](deployment.md).
4. After the swap, check that the service's server spans still arrive: `dd-java-agent` doesn't instrument every server that the upstream agent does.

For the Spring Boot starter or the SDK with autoconfiguration, swapping means removing it, then loading `dd-java-agent`. To swap back, reverse the steps.
