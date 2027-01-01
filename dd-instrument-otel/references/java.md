# Java

Load these guide rules first, as "The guide" in [SKILL.md](../SKILL.md) shows: S-01, S-07 and S-10 for the DDOT SDK, S-09 when the image already contains a Java agent, and S-14 for the upstream SDK. They hold the minimum versions, the settings and the current workarounds, and win over this file.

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
   ADD https://repo1.maven.org/maven2/io/opentelemetry/javaagent/opentelemetry-javaagent/${OTEL_JAVAAGENT_VERSION}/opentelemetry-javaagent-${OTEL_JAVAAGENT_VERSION}.jar /otel/javaagent.jar
   ENV JAVA_TOOL_OPTIONS="-javaagent:/otel/javaagent.jar"
   ```

   Put these lines in the runtime stage, after any build step: every JVM that starts after this `ENV`, Maven and Gradle included, loads the agent. Without a Dockerfile, copy the same artifact (`io.opentelemetry.javaagent:opentelemetry-javaagent`) into the build output with the build tool, for example Maven's `dependency:copy` goal or a Gradle `Copy` task.
2. **Attach it without changing the start command.** Set `JAVA_TOOL_OPTIONS=-javaagent:<path to jar>` in the start surface. When `JAVA_TOOL_OPTIONS` already has a value, append to it. A start script that expands `${JAVA_TOOL_OPTIONS}` on the `java` command line loads the agent twice: remove that expansion, since the JVM already reads the variable.
3. **Configure it with the variables** from [deployment.md](deployment.md). The agent exports traces, metrics and logs over OTLP `http/protobuf` by default, and captures Logback, Log4j and `java.util.logging` records as OTLP logs. In a container, or on the Datadog Agent route, also set `OTEL_JAVA_DISABLED_RESOURCE_PROVIDERS` as "Host attributes" shows.

Useful variables, all optional: `OTEL_INSTRUMENTATION_<NAME>_ENABLED=false` turns off one instrumentation, and `OTEL_JAVAAGENT_DEBUG=true` logs every span, for troubleshooting only.

The jar path is the only Java-agent-specific setting, so the Dockerfile keeps the same `JAVA_TOOL_OPTIONS` line after a swap.

## Spring Boot starter

The OpenTelemetry Spring Boot starter reads the same `OTEL_*` variables, and defaults to `http/protobuf`, unlike the SDK with autoconfiguration. With `OTEL_JAVA_GLOBAL_AUTOCONFIGURE_ENABLED=true`, a library that calls `GlobalOpenTelemetry.get()` builds a second SDK that defaults to `grpc`: the shared `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf` covers it, so keep both variables. It captures Logback records as OTLP logs by default. Keep its settings in the deployment's environment, not in `application.properties` or `application.yaml`: a property set there overrides the variable. Remove `otel.exporter.otlp.*` endpoint, header, protocol and temporality properties that the variables now provide, and any code that adds exporter headers. In a container, or on the Datadog Agent route, set `OTEL_JAVA_DISABLED_RESOURCE_PROVIDERS` as "Host attributes" in [deployment.md](deployment.md) shows.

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

Set `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf` for this path: unlike the upstream OpenTelemetry Java agent, the autoconfigure module defaults to `grpc`, which the Datadog intake refuses (`Failed to export … Server responded with gRPC status code 13`) and port 4318 does not speak.

`initialize()` reads every `OTEL_*` variable, including `OTEL_RESOURCE_ATTRIBUTES` and `OTEL_SDK_DISABLED`, registers the global instance and adds a shutdown hook. Use no builder option that sets an exporter, endpoint or resource. Application code then gets its tracers and meters from `GlobalOpenTelemetry` or the OpenTelemetry API.

Application logs reach the SDK only through an appender, such as the OTel Logback or Log4j appender (`io.opentelemetry.instrumentation:opentelemetry-logback-appender-1.0` or `opentelemetry-log4j-appender-2.17`), installed with `OpenTelemetryAppender.install(GlobalOpenTelemetry.get())`. Record logs as not configured when the app has none.

## DDOT SDK for Java (recommended)

On any route ([deployment.md](deployment.md), "DDOT SDK activation variables"). On the direct route, or wherever nothing tails the standard output, a service that needs its Logback, Log4j or `java.util.logging` logs keeps the upstream OpenTelemetry Java agent (step 4).

1. Fetch `dd-java-agent` 1.68.0 or later instead of the upstream jar: `https://repo1.maven.org/maven2/com/datadoghq/dd-java-agent/<version>/dd-java-agent-<version>.jar`, to the same path, so `JAVA_TOOL_OPTIONS` stays the same. Check that the JVM loads exactly one `-javaagent`. When the image already loads `dd-java-agent`, for example with `-javaagent` in its `ENTRYPOINT`, keep that attach method and set no `JAVA_TOOL_OPTIONS`. Replace a download of the latest release, such as `https://dtdg.co/latest-java-tracer`, with the pinned URL above, so that a rebuild doesn't change the SDK.
2. Add the DDOT SDK activation variables, with `DD_LOGS_OTEL_ENABLED=true`.
3. Find every `-Ddd.*` system property in `JAVA_TOOL_OPTIONS`, `JDK_JAVA_OPTIONS`, start scripts and the image `ENTRYPOINT` or `CMD`. A system property overrides the environment variable of the same setting, so remove or align it.
4. `dd-java-agent` does not export Logback, Log4j 2 or `java.util.logging` records over OTLP, only OpenTelemetry Logs API records: collect those logs from the standard output.
5. `dd-java-agent` doesn't instrument every server the upstream OpenTelemetry Java agent does; for example, it creates no spans for the JDK's `com.sun.net.httpserver`. After the swap, check that the service's server spans still arrive.

For the Spring Boot starter or the SDK with autoconfiguration, swapping means removing it, then loading `dd-java-agent`. To swap back, reverse the steps.
