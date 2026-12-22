# Configure the environment

## Contents

- Choose the destination
- Shared variables
- Destination variables
- DDOT SDK activation variables
- Host attributes
- Docker Compose
- Kubernetes and Helm
- Dockerfile, systemd and other starts
- Env files
- Through an OpenTelemetry Collector
- Through a Datadog Agent

Every service is configured with the standard [OpenTelemetry SDK environment variables](https://opentelemetry.io/docs/specs/otel/configuration/sdk-environment-variables/). Upstream OTel SDKs and DDOT SDKs read the same variables, so this file applies to both.

## Choose the destination

| Destination | When | What the service sets | Who holds the API key |
|---|---|---|---|
| OpenTelemetry Collector: the DDOT Collector, which Datadog recommends, or an upstream OpenTelemetry Collector, such as OpenTelemetry Collector Contrib | One exists and the services can reach it. **Recommended for production.** | `OTEL_EXPORTER_OTLP_ENDPOINT=http://<collector>:4318` | The OpenTelemetry Collector |
| Datadog Agent with its OTLP HTTP receiver on | One exists, and no OpenTelemetry Collector does | `OTEL_EXPORTER_OTLP_ENDPOINT=http://<datadog-agent>:4318` | The Datadog Agent |
| Datadog OTLP intake | The user prefers it, or no OpenTelemetry Collector or Datadog Agent is practical yet, as in a trial or a first setup. Not on the `ddog-gov.com` sites, which have no OTLP intake | `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_EXPORTER_OTLP_HEADERS`, below | Each service |

Datadog [recommends](https://docs.datadoghq.com/opentelemetry/setup/otlp_ingest/) an OpenTelemetry Collector or a Datadog Agent in production, for metadata enrichment, signal processing and centralized sampling. They aren't required: the direct route works when the user prefers it or neither can run. Record the choice in `OPENTELEMETRY.md`.

## Shared variables

Set these on every in-scope service, whatever the destination and the SDK:

```sh
OTEL_SERVICE_NAME=checkout
OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=prod,service.version=1.4.0
OTEL_TRACES_EXPORTER=otlp
OTEL_METRICS_EXPORTER=otlp
OTEL_LOGS_EXPORTER=otlp          # none when logs are out of scope (step 4 of SKILL.md)
OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta
OTEL_PROPAGATORS=tracecontext,baggage
# Python, the Java SDK with autoconfiguration and a hand-built .NET SDK only: they default to grpc
OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
```

- `OTEL_RESOURCE_ATTRIBUTES` takes `deployment.environment.name=<env>,service.version=<version>`. Use values the project already defines, such as the version in its manifest or an environment name in its deployment config. Never commit an angle-bracket placeholder as a live value, because it becomes a real tag. When the container already sets `OTEL_RESOURCE_ATTRIBUTES`, merge into it.
- The Java agent, the OpenTelemetry Spring Boot starter, the .NET automatic instrumentation, Node.js and Go SDKs already default to `http/protobuf`. The Java SDK with autoconfiguration (`opentelemetry-sdk-extension-autoconfigure`) and the OpenTelemetry .NET SDK built in code do not: they default to `grpc`, and every export to the intake then fails with `gRPC status code 13`. Leave `OTEL_EXPORTER_OTLP_PROTOCOL` out for the others: the DDOT SDK for Node.js exports traces as `http/json` only, and a shared protocol variable would conflict with it after a swap.
- To keep a local start quiet without a key or a reachable endpoint, set `OTEL_SDK_DISABLED=true` in that environment only, such as a developer `.env`.
- Never pass `DD_APP_KEY` to a service: the app needs at most the API key, and an application key can read and change the organization's data.

## Destination variables

**Through an OpenTelemetry Collector or a Datadog Agent:**

```sh
OTEL_EXPORTER_OTLP_ENDPOINT=http://<collector-or-datadog-agent>:4318
```

Send no header and no key. The SDK appends `/v1/traces`, `/v1/metrics` and `/v1/logs`. The OpenTelemetry Collector's Datadog connector, or the Datadog Agent, computes the APM trace metrics.

**Direct to the Datadog OTLP intake:**

```sh
OTEL_EXPORTER_OTLP_ENDPOINT=https://otlp.<DD_SITE>
OTEL_EXPORTER_OTLP_HEADERS=dd-api-key=<KEY>,compute_stats=true
```

- `<DD_SITE>` is one of `datadoghq.com`, `us3.datadoghq.com`, `us5.datadoghq.com`, `datadoghq.eu`, `ap1.datadoghq.com`, `ap2.datadoghq.com` or `uk1.datadoghq.com`. The `ddog-gov.com` and `us2.ddog-gov.com` sites have no OTLP intake: send through a DDOT Collector, or an upstream OpenTelemetry Collector with the Datadog exporter and connector, or a Datadog Agent.
- `compute_stats=true` makes the traces intake compute the APM trace metrics. The metrics and logs intakes accept it too and ignore it, so one header string serves all three signals, and the deployment holds a single secret. Per-signal variables, such as `OTEL_EXPORTER_OTLP_TRACES_HEADERS`, are needed only when the signals go to different destinations.
- `OTEL_EXPORTER_OTLP_HEADERS` is one literal string: the layer must deliver it whole, with the key already inside. Each layer below shows how. The value is a secret even though most of it is not.
- The largest request is 15 MiB uncompressed for traces and 5.1 MiB for metrics and logs. A 413 means a batch is too large: lower `OTEL_BSP_MAX_EXPORT_BATCH_SIZE` or `OTEL_BLRP_MAX_EXPORT_BATCH_SIZE`.
- Datadog maps `service.name`, `deployment.environment.name` and `service.version` to metric tags by itself. The optional `dd-otel-metric-config={"resource_attributes_as_tags": true}` header, URL-encoded as `dd-otel-metric-config=%7B%22resource_attributes_as_tags%22%3Atrue%7D`, turns every other resource attribute into a metric tag, which can raise tag cardinality sharply; add it only when the user asks.

## DDOT SDK activation variables

Add these only to services that run a DDOT SDK. They are the only difference from the upstream configuration ([Using DDOT SDKs](https://docs.datadoghq.com/opentelemetry/instrument/ddot_sdks/)):

```sh
OTEL_TRACES_EXPORTER=otlp                 # already in the shared variables
DD_TRACE_OTEL_ENABLED=true
DD_METRICS_OTEL_ENABLED=true
DD_TRACE_OTEL_SEMANTICS_ENABLED=true
DD_LOGS_OTEL_ENABLED=true                 # see "Logs with DDOT SDKs" below
DD_LOGS_INJECTION=true
OTEL_TRACES_SPAN_METRICS_ENABLED=false    # compute_stats, the Collector's Datadog connector or the Datadog Agent computes the APM trace metrics
# Optional: the Datadog Agent that enables add-ons such as Live Debugger, Profiler and Remote Configuration
DD_AGENT_HOST=<datadog-agent-host>
```

**Routes.** DDOT SDKs work on every route, with the same destination variables as the upstream SDKs. Direct export to the OTLP intake works with the shared header: traces, APM trace metrics from `compute_stats=true`, runtime metrics and logs reach Datadog. This was tested with `dd-java-agent` 1.70.0, `dd-trace` 6.31.0 for Node.js and `ddtrace` 4.17.3 for Python, but Datadog's DDOT SDK documentation only describes export to an OpenTelemetry Collector, so an OpenTelemetry Collector stays the production recommendation. Each runtime reference lists the minimum DDOT SDK version.

**Without a Datadog Agent,** the DDOT SDKs log failed connections to `localhost:8126`, for their telemetry, diagnostics and Remote Configuration. They don't affect OTLP export: they mean the add-ons that need a Datadog Agent are off. Don't report them as export errors.

**Logs with DDOT SDKs.** With `DD_LOGS_OTEL_ENABLED=true`, the DDOT SDKs for Java, Node.js and Go export only the logs the app writes with the OpenTelemetry Logs API, not `java.util.logging`, Logback, Log4j, pino or winston. The DDOT SDKs for Python and .NET also export the `logging` module and `ILogger`. So the value depends on whether something tails the standard output:

| Language | Standard output tailed (an OpenTelemetry Collector or a Datadog Agent collects pod or container logs) | Nothing tails it (direct route, or a Collector that only receives OTLP) |
|---|---|---|
| Java, Go | `true` | `true`. Logging-library logs are not exported: keep the upstream SDK when the service needs them, or record logs as not configured |
| Python, .NET | `false`, or each line reaches Datadog twice | `true` |
| Node.js | `false`: `true` turns off log injection | `true` exports only OpenTelemetry Logs API logs: keep the upstream SDK when the service needs its pino or winston logs, or record logs as not configured |

## Host attributes

| Route and environment | Host attributes |
|---|---|
| Direct or OpenTelemetry Collector, Kubernetes | Add `k8s.node.name` from the downward API, as "Kubernetes and Helm" shows. Inside a pod the hostname is the pod name, so without it each pod shows up as a short-lived host. Datadog reads `k8s.node.name` before `host.name`. |
| Direct or OpenTelemetry Collector, systemd | Add `host.name=%H` to `OTEL_RESOURCE_ATTRIBUTES` in the unit; systemd replaces `%H` with the host name. The Java agent and Node.js detect it by themselves. |
| Datadog Agent, any environment | Send no host attributes: the Datadog Agent names the host itself, and a different `host.name`, `host.id` or `k8s.node.name` shows up as a second host. Leave `k8s.node.name` out, and turn off the SDK host detectors: `OTEL_JAVA_DISABLED_RESOURCE_PROVIDERS=io.opentelemetry.instrumentation.resources.HostResourceProvider,io.opentelemetry.instrumentation.resources.HostIdResourceProvider` for Java, `OTEL_NODE_RESOURCE_DETECTORS=env,process,serviceinstance` for Node.js, `OTEL_DOTNET_AUTO_HOST_RESOURCE_DETECTOR_ENABLED=false` for the .NET automatic instrumentation. Python and Go add no host attributes by default. |

## Docker Compose

Edit the `environment:` of each in-scope service in each Compose file the project runs. When all services use the map form, one `x-otel` extension field with a YAML anchor holds the shared entries:

```yaml
x-otel: &otel
  OTEL_TRACES_EXPORTER: otlp
  OTEL_METRICS_EXPORTER: otlp
  OTEL_LOGS_EXPORTER: otlp
  OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE: delta
  OTEL_PROPAGATORS: tracecontext,baggage
  # Direct route; through a Collector, use http://otel-collector:4318 and drop the header line
  OTEL_EXPORTER_OTLP_ENDPOINT: https://otlp.${DD_SITE:-datadoghq.com}
  OTEL_EXPORTER_OTLP_HEADERS: dd-api-key=${DD_API_KEY:-},compute_stats=true

services:
  checkout:
    environment:
      <<: *otel
      OTEL_SERVICE_NAME: checkout
      OTEL_RESOURCE_ATTRIBUTES: deployment.environment.name=local,service.version=1.4.0
```

Compose fills `${DD_API_KEY}` and `${DD_SITE}` from the shell or from the project's `.env`, which `dd-account-setup` writes, so the key never enters the Compose file. Without a key, the app still starts and its exports get 403. Do not add `env_file: .env` to an app service, because that file also holds `DD_APP_KEY`.

## Kubernetes and Helm

Kubernetes passes `${DD_API_KEY}` through as literal text, so the direct route reads the whole header string from a Secret:

```yaml
env:
  - name: NODE_NAME
    valueFrom:
      fieldRef:
        fieldPath: spec.nodeName
  - name: OTEL_SERVICE_NAME
    value: checkout
  - name: OTEL_RESOURCE_ATTRIBUTES   # after the variables it references
    value: deployment.environment.name=prod,service.version=1.4.0,k8s.node.name=$(NODE_NAME)
  - name: OTEL_EXPORTER_OTLP_ENDPOINT
    value: https://otlp.<DD_SITE>   # such as https://otlp.datadoghq.eu
  - name: OTEL_EXPORTER_OTLP_HEADERS   # direct route only
    valueFrom:
      secretKeyRef:
        name: datadog-otlp
        key: otlp-headers
  # ... the other shared variables
```

Give the user this command to create the Secret. The key travels through a pipe, so it never appears in the process list or the shell history. Add `-n <namespace>` when the services run outside the default namespace.

```sh
printf 'dd-api-key=%s,compute_stats=true' "$DD_API_KEY" \
  | kubectl create secret generic datadog-otlp --from-file=otlp-headers=/dev/stdin
```

- **Raw manifests or kustomize:** patch each container's `env:` once, preferably with one kustomize patch or a shared ConfigMap through `envFrom` for the non-secret values.
- **Helm:** add the entries to the chart's shared env block in `values.yaml`, or to a shared `envFrom` ConfigMap, so every template renders them, and make the endpoint a chart value.
- **Through an OpenTelemetry Collector:** for correlation with the Collector's pod logs and metrics, also set `k8s.pod.uid`, `k8s.pod.name`, `k8s.namespace.name`, `k8s.container.name` and `service.instance.id`, as rule S-08 of [ADAPT-EXISTING-CONFIG](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#s-08-configure-the-sdks-of-workloads-without-the-opentelemetry-operator) shows.

## Dockerfile, systemd and other starts

The non-secret variables are literal values, so a Dockerfile `ENV` line or a systemd `Environment=` line can hold them. Only the header string needs another source, because a Dockerfile `ENV` expands `${DD_API_KEY}` at build time, to an empty value, and systemd expands no variables:

- **systemd:** load the header from a root-owned file with `EnvironmentFile=-/etc/<service>/otel-headers.env`. The leading `-` lets the service start when the file is missing. Give the user this command, which writes the file without printing the key:

  ```sh
  sudo install -d -m 0755 /etc/<service>
  printf 'OTEL_EXPORTER_OTLP_HEADERS=dd-api-key=%s,compute_stats=true\n' "$DD_API_KEY" \
    | sudo install -m 0600 /dev/stdin /etc/<service>/otel-headers.env
  ```

- **`docker run`:** pass the header from a gitignored env file, written the same way, with `docker run --env-file otel-headers.env <image>`. Check that `git check-ignore otel-headers.env` prints the file name.
- **Amazon ECS on EC2 and other orchestrators:** map the whole header string from the platform's secret store, such as the `secrets` field of an ECS task definition.

## Env files

- `.env` holds keys, so it stays untracked: `git ls-files --error-unmatch .env` must fail.
- When the project keeps a `.env.example`, add `DD_API_KEY=` with no value, plus the non-secret `OTEL_*` entries. Quote any value that holds `<`, `>`, spaces, braces, commas or `=`, so the file stays shell-sourceable: `OTEL_RESOURCE_ATTRIBUTES="deployment.environment.name=local,service.version=1.4.0"`.
- Startup code that loads `.env` must not replace a non-empty environment variable with a blank file value, because that erases a value the deployment set.

## Through an OpenTelemetry Collector

**Detect it.** A Compose service or container running `datadog/ddot-collector`, `otel/opentelemetry-collector-contrib` or another OpenTelemetry Collector image; an `OpenTelemetryCollector` resource; Helm values of the `opentelemetry-collector` or `opentelemetry-kube-stack` charts; or an OpenTelemetry Collector configuration file with `receivers:` and `exporters:`.

**Check its pipeline** before routing services to it, and record what is missing as a change for its owner:

- an `otlp` receiver with the `http` protocol, on an address the services can reach, such as `0.0.0.0:4318`;
- an export to Datadog in the traces, metrics and logs pipelines, with the APM trace metrics computed before any sampling, as a pair that matches:
  - **DDOT Collector:** the `datadog` exporter, and the `datadog` connector in the traces pipeline ([C-01, C-02](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#c-01-export-to-datadog-with-the-datadog-exporter));
  - **upstream OpenTelemetry Collector:** the `otlp_http` exporter (formerly `otlphttp`) to `https://otlp.<DD_SITE>`, with the `dd-api-key` and `dd-otel-metric-config` headers, and the `span_metrics` connector (formerly `spanmetrics`) ([C-15, C-16](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#c-15-export-to-datadogs-otlp-intake-with-the-otlp-http-exporter)). The `datadog` connector produces no APM trace metrics through `otlp_http`. On the `ddog-gov.com` sites, which have no OTLP intake, use the DDOT Collector's pair;
- a `cumulative_to_delta` processor (formerly `cumulativetodelta`) in the metrics pipelines that receive cumulative metrics ([C-06](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#c-06-convert-cumulative-metrics-to-delta)).

The new component names need OpenTelemetry Collector Contrib v0.144.0 for `otlp_http`, v0.151.0 for `span_metrics` and v0.157.0 for `cumulative_to_delta`; later releases accept both names. An existing entry keeps its name, and a new one uses the former name when the Collector is older or its version is unknown.

**Recommend one** when none exists. Outside Kubernetes, the order of preference is a DDOT Collector service of the environment (for example a Compose service), then the [DDOT Collector bundled in the Datadog Agent](https://docs.datadoghq.com/opentelemetry/setup/ddot_collector/), then [OTLP ingest in the Datadog Agent](https://docs.datadoghq.com/opentelemetry/setup/otlp_ingest_in_the_agent/). When the user or a policy chooses upstream, an upstream OpenTelemetry Collector, such as OpenTelemetry Collector Contrib, takes the DDOT Collector's place with the same receivers and processors, and exports with `otlp_http` and `span_metrics` instead. ["Run the OpenTelemetry Collector outside Kubernetes"](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#run-the-opentelemetry-collector-outside-kubernetes) lists the configuration rules. On Kubernetes, point to the `k8s-otel` sub-skills of `dd-apm`. Moving a service from the direct route to a Collector later changes two variables: the endpoint, and the header removed.

**Also recommend a Datadog Agent** next to the OpenTelemetry setup, once and without pressure, whatever the route ([Datadog Agent when no workload needs it](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#choose-ddot-or-upstream-opentelemetry-for-each-component)). Traces, metrics and logs flow without it; it adds Datadog features without a new installation, such as integrations, Universal Service Monitoring, and the DDOT SDK features that use it, and some of them add to the Datadog bill. When an upstream-only policy covers the OpenTelemetry Collector, ask whether it also excludes the Datadog Agent before recommending one. When the user declines, don't repeat it. Never send the same signal through both an OpenTelemetry Collector and a Datadog Agent.

## Through a Datadog Agent

**Detect it.** A Datadog Agent shows up as a `DatadogAgent` resource, Datadog Helm values, or a Compose service running `datadog/agent` or `gcr.io/datadoghq/agent`. A service already sends through it when it runs a Datadog SDK (`ddtrace`, `dd-trace`, `dd-java-agent`, `dd-trace-go`), sits under SSI (`DD_APM_INSTRUMENTATION_ENABLED`, `apm.instrumentation.enabled`), or has `DD_AGENT_HOST`. OTLP to the Datadog Agent needs its OTLP HTTP receiver, which is on when one of these is set:

| Datadog Agent setup | Receiver setting |
|---|---|
| Docker or Compose | `DD_OTLP_CONFIG_RECEIVER_PROTOCOLS_HTTP_ENDPOINT` on the Datadog Agent, at an address the service can reach, such as `0.0.0.0:4318`. A gRPC endpoint alone opens no HTTP listener, and a `localhost` endpoint is unreachable from other containers. |
| Helm | `datadog.otlp.receiver.protocols.http.enabled: true` in the values file |
| Datadog Operator | `features.otlp.receiver.protocols.http.enabled: true` in the `DatadogAgent` |
| Manual DaemonSet | the same variable on the `agent` and `trace-agent` containers, with `containerPort: 4318` and `hostPort: 4318` on the `agent` container |

Logs through the Datadog Agent also need Datadog Agent 7.48.0 or later, `DD_LOGS_ENABLED=true` and `DD_OTLP_CONFIG_LOGS_ENABLED=true`, or `datadog.logs.enabled` and `datadog.otlp.logs.enabled` in Helm. Turning the receiver on is a Datadog Agent change, so make it only when the user agrees.

**Route the service to it** with `OTEL_EXPORTER_OTLP_ENDPOINT`, no header, and the host rules of "Host attributes":

- Compose: `OTEL_EXPORTER_OTLP_ENDPOINT: http://<datadog-agent-service>:4318`, or the port that the Datadog Agent's HTTP endpoint sets.
- Kubernetes and Helm: the node's Datadog Agent listens on the node IP, port 4318, so define `HOST_IP` first and reference it:

  ```yaml
  env:
    - name: HOST_IP
      valueFrom:
        fieldRef:
          fieldPath: status.hostIP
    - name: OTEL_EXPORTER_OTLP_ENDPOINT
      value: http://$(HOST_IP):4318
  ```
