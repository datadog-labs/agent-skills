# Configure the environment

## Contents

- Choose the destination
- Shared variables
- Destination variables
- Logs with upstream SDKs
- DDOT SDK activation variables
- Moving from a Datadog SDK to a DDOT SDK
- Host attributes
- Docker Compose
- Kubernetes and Helm
- Dockerfile, systemd and other starts
- Env files
- Through an OpenTelemetry Collector
- Through a Datadog Agent

Every service is configured with the standard [OpenTelemetry SDK environment variables](https://opentelemetry.io/docs/specs/otel/configuration/sdk-environment-variables/). DDOT SDKs and upstream OpenTelemetry SDKs read the same variables, so this file applies to both.

## Choose the destination

| Destination | When | What the service sets | Who holds the API key |
|---|---|---|---|
| OpenTelemetry Collector: the DDOT Collector, which Datadog recommends and is generally available on Kubernetes, or an upstream OpenTelemetry Collector, such as OpenTelemetry Collector Contrib | One exists and the services can reach it. **Recommended for production.** | `OTEL_EXPORTER_OTLP_ENDPOINT=http://<collector>:4318` | The OpenTelemetry Collector |
| Datadog Agent with its OTLP HTTP receiver on | One exists, and no OpenTelemetry Collector does | `OTEL_EXPORTER_OTLP_ENDPOINT=http://<datadog-agent>:4318` | The Datadog Agent |
| Datadog OTLP intake | The user prefers it, or no OpenTelemetry Collector or Datadog Agent is practical: a trial, a first setup, or an environment where one can't be installed, such as serverless. Not on the `ddog-gov.com` sites, which have no OTLP intake | `OTEL_EXPORTER_OTLP_ENDPOINT` and `OTEL_EXPORTER_OTLP_HEADERS`, below | Each service |

Datadog [recommends](https://docs.datadoghq.com/opentelemetry/setup/otlp_ingest/) an OpenTelemetry Collector or a Datadog Agent in production, for metadata enrichment, signal processing and centralized sampling. They aren't required: the direct route works when the user prefers it or neither can run. Record the choice in `OPENTELEMETRY.md`.

## Shared variables

Set these on every in-scope service, whatever the destination and the SDK:

```sh
OTEL_SERVICE_NAME=checkout
OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=prod,service.version=1.4.0
OTEL_TRACES_EXPORTER=otlp
OTEL_METRICS_EXPORTER=otlp
OTEL_LOGS_EXPORTER=otlp          # none when logs are out of scope, or for "Logs with upstream SDKs" below
OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta
OTEL_PROPAGATORS=tracecontext,baggage
OTEL_SEMCONV_STABILITY_OPT_IN=http,database,rpc,messaging   # the stable semantic conventions
OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf   # some SDKs default to grpc
```

- `OTEL_RESOURCE_ATTRIBUTES` takes `deployment.environment.name=<env>,service.version=<version>`. Use values the project already defines, such as the version in its manifest or an environment name in its deployment config. Never commit an angle-bracket placeholder as a live value, because it becomes a real tag. When the container already sets `OTEL_RESOURCE_ATTRIBUTES`, merge into it.
- Set `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf` on every service. The defaults differ: Python, the Java SDK with autoconfiguration (`opentelemetry-sdk-extension-autoconfigure`) and the OpenTelemetry .NET SDK built in code default to `grpc`, and their exports to the intake or to port 4318 then fail, some without an error. For the other SDKs the setting changes nothing harmful: `dd-trace` 6.32.0 (Node.js) and `ddtrace` 4.18.0 (Python) exported with it to an HTTP receiver ([S-03](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#s-03-use-a-compatible-otlp-transport)).
- To keep a local start quiet without a key or a reachable endpoint, set `OTEL_SDK_DISABLED=true` in that environment only, such as a developer `.env`.
- Never pass `DD_APP_KEY` to a service: the app needs at most the API key, and an application key can read and change the organization's data.

## Destination variables

**Through an OpenTelemetry Collector or a Datadog Agent:**

```sh
OTEL_EXPORTER_OTLP_ENDPOINT=http://<collector-or-datadog-agent>:4318
```

Send no header and no key. The SDK appends `/v1/traces`, `/v1/metrics` and `/v1/logs`. The OpenTelemetry Collector's Datadog connector, or the Datadog Agent, computes the APM RED metrics: the request rate, error rate and duration of each service, which the Datadog documentation calls trace metrics.

**Direct to the Datadog OTLP intake.** Only this route sets `OTEL_EXPORTER_OTLP_HEADERS`; never set it when the endpoint is an OpenTelemetry Collector or a Datadog Agent:

```sh
OTEL_EXPORTER_OTLP_ENDPOINT=https://otlp.<DD_SITE>
OTEL_EXPORTER_OTLP_HEADERS=dd-api-key=<KEY>,compute_stats=true
```

- `<DD_SITE>` is one of `datadoghq.com`, `us3.datadoghq.com`, `us5.datadoghq.com`, `datadoghq.eu`, `ap1.datadoghq.com`, `ap2.datadoghq.com` or `uk1.datadoghq.com`. The `ddog-gov.com` and `us2.ddog-gov.com` sites have no OTLP intake: send through a DDOT Collector, or an upstream OpenTelemetry Collector with the Datadog exporter and connector, or a Datadog Agent.
- `compute_stats=true` makes the traces intake compute the APM RED metrics. The metrics and logs intakes accept it too and ignore it, so one header string serves all three signals, and the deployment holds a single secret. Per-signal variables, such as `OTEL_EXPORTER_OTLP_TRACES_HEADERS`, are needed only when the signals go to different destinations.
- `OTEL_EXPORTER_OTLP_HEADERS` is one string, and the SDK expands no variable in it: the layer must deliver it whole, with the key already inside. Each layer below shows how. The value is a secret even though most of it is not.
- The largest request is 15 MiB uncompressed for traces and 5.1 MiB for metrics and logs. A 413 means a batch is too large: lower `OTEL_BSP_MAX_EXPORT_BATCH_SIZE` or `OTEL_BLRP_MAX_EXPORT_BATCH_SIZE`.
- Datadog maps `service.name`, `deployment.environment.name` and `service.version` to metric tags by itself. The optional `dd-otel-metric-config={"resource_attributes_as_tags": true}` header, URL-encoded as `dd-otel-metric-config=%7B%22resource_attributes_as_tags%22%3Atrue%7D`, turns every other resource attribute into a metric tag, which can raise tag cardinality sharply; add it only when the user asks.

## Logs with upstream SDKs

Send each log line to Datadog once ([S-14](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#s-14-configure-the-upstream-opentelemetry-sdks)). The upstream SDKs export the logs of the usual logging libraries, while the app keeps printing them. So first check whether something collects the standard output: an OpenTelemetry Collector with a `file_log` receiver, or a Datadog Agent with container log collection on (`DD_LOGS_CONFIG_CONTAINER_COLLECT_ALL`, `datadog.logs.containerCollectAll`, or an `ad.datadoghq.com/<container>.logs` annotation or label).

- **Nothing collects it,** as on the direct route by default: keep `OTEL_LOGS_EXPORTER=otlp`.
- **Something collects it:** set `OTEL_LOGS_EXPORTER=none` on the service, and have the app print JSON logs with the trace and span IDs, so they link to their traces. To export over OTLP instead, exclude the container from the collection, which is a change for the owner of the OpenTelemetry Collector or the Datadog Agent.

This applies to upstream SDKs only. DDOT SDKs keep `OTEL_LOGS_EXPORTER=otlp` and use `DD_LOGS_OTEL_ENABLED`, below.

**Log source.** Add `datadog.log.source=<source>` to `OTEL_RESOURCE_ATTRIBUTES` when the SDK exports the logs, with DDOT and upstream SDKs: `java`, `python`, `nodejs`, `go` or `csharp`. It sets the `source` tag, which selects the Datadog log integration pipeline; without it, the logs get `source:otlp_log_ingestion`.

## DDOT SDK activation variables

Add these only to services that run a DDOT SDK. They are the only difference from the upstream configuration ([Using DDOT SDKs](https://docs.datadoghq.com/opentelemetry/instrument/ddot_sdks/)):

```sh
OTEL_TRACES_EXPORTER=otlp                 # already in the shared variables
DD_TRACE_OTEL_ENABLED=true
DD_METRICS_OTEL_ENABLED=true
DD_TRACE_OTEL_SEMANTICS_ENABLED=true
DD_LOGS_OTEL_ENABLED=true                 # see "Logs with DDOT SDKs" below
DD_LOGS_INJECTION=true
OTEL_TRACES_SPAN_METRICS_ENABLED=false    # compute_stats, the OpenTelemetry Collector or the Datadog Agent computes the APM RED metrics
DD_RUNTIME_METRICS_ENABLED=true           # .NET, Node.js and Python: runtime metrics; Java and Go don't need it
# Optional: the Datadog Agent that enables add-ons such as Live Debugger, Profiler and Remote Configuration
DD_AGENT_HOST=<datadog-agent-host>
```

**Routes.** DDOT SDKs work on every route, with the same destination variables as the upstream SDKs. Direct export to the OTLP intake works with the shared header: traces, APM RED metrics from `compute_stats=true`, metrics and logs reach Datadog. This was tested with `dd-java-agent` 1.70.0, `dd-trace` 6.31.0 for Node.js and `ddtrace` 4.17.3 for Python, and [go.md](go.md) and [dotnet.md](dotnet.md) give the Go and .NET versions. An OpenTelemetry Collector stays the recommendation wherever one can run. Each runtime reference lists the minimum DDOT SDK version.

**Without a Datadog Agent,** the DDOT SDKs log failed connections to `localhost:8126`, for their telemetry, diagnostics and Remote Configuration. They don't affect OTLP export: they mean the add-ons that need a Datadog Agent are off. Don't report them as export errors.

**Logs with DDOT SDKs.** With `DD_LOGS_OTEL_ENABLED=true`, the DDOT SDKs for Java, Node.js and Go export only the logs the app writes with the OpenTelemetry Logs API, not `java.util.logging`, Logback, Log4j, pino or winston. The DDOT SDKs for Python and .NET also export the `logging` module and `ILogger`. So the value depends on whether something tails the standard output:

| Language | Standard output tailed (an OpenTelemetry Collector or a Datadog Agent collects pod or container logs) | Nothing tails it (direct route, or an OpenTelemetry Collector that only receives OTLP) |
|---|---|---|
| Java, Go | `true` | `true`. Logging-library logs are not exported: keep the upstream SDK when the service needs them, or record logs as not configured |
| Python, .NET | `false`, or each line reaches Datadog twice | `true` |
| Node.js | `true` from `dd-trace` 5.139.0 (v5 line) or 6.28.0 (v6 line). On older versions, `false`: `true` turns off log injection there | `true` exports only OpenTelemetry Logs API logs: keep the upstream SDK when the service needs its pino or winston logs, or record logs as not configured |

When no one can answer, keep the DDOT SDK and record those logs as not configured.

**Runtime metrics with DDOT SDKs** go over OTLP from `dd-java-agent` 1.63.0 (Java), `dd-trace` 5.107.0 (Node.js), `ddtrace` 4.18.0 (Python), `dd-trace-go` v2.10.0 (Go, with the import that [go.md](go.md) shows) and the .NET tracer 3.44.0. Older versions send them through DogStatsD, so they are lost without a Datadog Agent.

## Moving from a Datadog SDK to a DDOT SDK

The binary stays the same, but the data changes. Tell the user before the swap, move one service first, and compare it before and after ([S-13](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#s-13-migrate-workloads-from-the-datadog-sdks)):

- **Trace volume and cost can grow.** The sampling rates that the Datadog Agent computes, about 10 traces per second per Datadog Agent, no longer apply. Without sampling settings, a DDOT SDK keeps every trace. Record `datadog.estimated_usage.apm.ingested_spans` for the service first. To reduce the volume, sample in the OpenTelemetry Collector after the connector that computes the RED metrics. On the direct route, set `DD_TRACE_SAMPLE_RATE`, then check the RED metrics against a known number of requests, because this combination is untested.
- **Request counts can be too low while another service keeps a Datadog SDK.** When that service starts the traces, such as an `nginx` proxy with the Datadog module, the Datadog Agent gives it a sampling rate. The services behind it follow its decision and don't export the dropped traces, so the OpenTelemetry Collector never counts those requests. In a test, a third of them were missing. Set both variables on the service that starts the traces, and tell the user that it raises the ingested volume:

  ```sh
  DD_TRACE_SAMPLE_RATE=1
  DD_TRACE_RATE_LIMIT=100000   # traces per second; a sample rate turns on this limit, 100 by default
  ```

  Without the second one, a load test at up to 347 requests per second counted 2,041 of 4,735 requests; with it, all of them.
- **Python: turn off the client-side stats.** When a Datadog Agent is reachable, `ddtrace` 4.18.0 also sends it APM RED metrics under the old names, such as `trace.flask.request.hits`, even with `OTEL_TRACES_SPAN_METRICS_ENABLED=false`. Set `DD_TRACE_STATS_COMPUTATION_ENABLED=false`.
- **Monitors, SLOs and dashboards can stop matching.** In Python, Node.js, .NET and Go, some Datadog APM operation names and their RED metrics change, for example `trace.flask.request.hits` becomes `trace.http.server.request.hits`. In every language, HTTP tags follow the OpenTelemetry semantic conventions, HTTP client spans and server spans without a route get the method only as their Datadog APM resource, such as `GET`, and runtime metrics take OpenTelemetry names, such as `jvm.memory.used`. List what uses the old names, and update it first.
- **The service identity must not change.** Give `OTEL_SERVICE_NAME`, `service.version` and `deployment.environment.name` the values of `DD_SERVICE`, `DD_VERSION` and `DD_ENV`, and keep those variables with the same values, because they can take precedence. When `DD_SERVICE` isn't set, use the service name that Datadog shows today.
- **The Datadog features need their settings.** Keep `DD_AGENT_HOST` and the variables of the features in use, such as `DD_PROFILING_ENABLED`.

Until these are ready, keep the service on its Datadog SDK. Don't turn off part of the activation variables to keep the old names: a service runs either a DDOT SDK or a Datadog SDK.

## Host attributes

In a container, the host detectors of the upstream SDKs report the container ID or the pod name as `host.name`, and Datadog can show each one as a host. **Turn them off on every upstream SDK that runs in a container,** whatever the route, and on every SDK that sends through a Datadog Agent:

| Upstream SDK | Setting |
|---|---|
| OpenTelemetry Java agent, Spring Boot starter | `OTEL_JAVA_DISABLED_RESOURCE_PROVIDERS=io.opentelemetry.instrumentation.resources.HostResourceProvider,io.opentelemetry.instrumentation.resources.HostIdResourceProvider` |
| Node.js | `OTEL_NODE_RESOURCE_DETECTORS=container,process,serviceinstance,env`, with `env` last so that `OTEL_RESOURCE_ATTRIBUTES` takes precedence |
| .NET automatic instrumentation | `OTEL_DOTNET_AUTO_HOST_RESOURCE_DETECTOR_ENABLED=false` |
| Python, Go | None: they add no host attributes by default |

DDOT SDKs set no `host.name` in containers, so they don't need these. Then name the host by route:

| Route and environment | Host attributes |
|---|---|
| Direct or OpenTelemetry Collector, Kubernetes | Add `k8s.node.name` from the downward API, as "Kubernetes and Helm" shows. Datadog reads `k8s.node.name` before `host.name`. |
| Direct, Docker or Docker Compose | The telemetry has no host. To link it to one, add `host.name=<name of the machine>` to `OTEL_RESOURCE_ATTRIBUTES`, with the name that Datadog already shows for that machine. Through an OpenTelemetry Collector, the OpenTelemetry Collector names the host. |
| Direct or OpenTelemetry Collector, systemd | Add `host.name=%H` to `OTEL_RESOURCE_ATTRIBUTES` in the unit; systemd replaces `%H` with the host name. The upstream OpenTelemetry Java agent and Node.js detect it by themselves: keep their host detectors on. |
| Datadog Agent, any environment | Send no host attributes: the Datadog Agent names the host itself, and a different `host.name`, `host.id` or `k8s.node.name` shows up as a second host. Leave `k8s.node.name` out, and turn off the host detectors, above. |

## Docker Compose

Edit the `environment:` of each in-scope service in each Compose file the project runs. One `x-otel` extension field with a YAML anchor holds the shared entries. It needs the map form (`KEY: value`), because YAML can't merge into the list form (`- KEY=value`). For a service that uses the list form, convert its `environment:` to a map, quote the values `"true"`, `"false"` and numbers, and tell the user that these lines only change form. To leave the lists as they are, repeat the entries in each service instead:

```yaml
x-otel: &otel
  OTEL_TRACES_EXPORTER: otlp
  OTEL_METRICS_EXPORTER: otlp
  OTEL_LOGS_EXPORTER: otlp
  OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE: delta
  OTEL_PROPAGATORS: tracecontext,baggage
  OTEL_SEMCONV_STABILITY_OPT_IN: http,database,rpc,messaging
  OTEL_EXPORTER_OTLP_PROTOCOL: http/protobuf
  # Keep one of the two routes:
  # 1. Through an OpenTelemetry Collector (recommended) or a Datadog Agent: the endpoint only, no header and no key
  OTEL_EXPORTER_OTLP_ENDPOINT: http://<collector-service>:4318
  # 2. Direct to Datadog, with neither: replace the line above with these two. The header is for this route only
  # OTEL_EXPORTER_OTLP_ENDPOINT: https://otlp.${DD_SITE:-datadoghq.com}
  # OTEL_EXPORTER_OTLP_HEADERS: dd-api-key=${DD_API_KEY:-},compute_stats=true

services:
  checkout:
    environment:
      <<: *otel
      OTEL_SERVICE_NAME: checkout
      OTEL_RESOURCE_ATTRIBUTES: deployment.environment.name=local,service.version=1.4.0
```

On the direct route, Compose fills `${DD_API_KEY}` and `${DD_SITE}` from the shell or from the project's `.env`, which `dd-account-setup` writes, so the key never enters the Compose file. Without a key, the app still starts and its exports get 403. Do not add `env_file: .env` to an app service, because that file also holds `DD_APP_KEY`. Add each upstream SDK's host detector setting ("Host attributes") to its service.

When `docker system info --format '{{.DefaultRuntime}}'` prints `dd-shim`, Single Step Instrumentation injects a Datadog SDK into every new container: set `DD_INSTRUMENT_SERVICE_WITH_APM=false` on each service that this skill instruments.

## Kubernetes and Helm

### Resource attributes

Follow the [OpenTelemetry conventions for Kubernetes](https://opentelemetry.io/docs/specs/semconv/non-normative/k8s-attributes/): the service identity lives in `resource.opentelemetry.io/<attribute>` annotations on the **pod template** (`spec.template.metadata.annotations`). They are the single source of these values: the OpenTelemetry Operator, the `k8s_attributes` processor of an OpenTelemetry Collector and the variables below all read them, so the SDK's telemetry and the pod's logs and metrics carry the same identity.

```yaml
spec:
  template:
    metadata:
      annotations:
        resource.opentelemetry.io/service.name: checkout
        resource.opentelemetry.io/service.namespace: shop
        resource.opentelemetry.io/service.version: "1.4.0"   # update it on every release
        # One value per environment, from the tooling that renders the manifests (Helm values, kustomize overlays)
        resource.opentelemetry.io/deployment.environment.name: prod
        resource.opentelemetry.io/k8s.cluster.name: prod-eu-1
```

When the workload already has `tags.datadoghq.com/service`, `version` or `env` labels, or `DD_SERVICE`, `DD_VERSION` or `DD_ENV`, use their values, so the service keeps its name and history in Datadog.

| Resource attribute | Datadog use | Source |
|---|---|---|
| `service.name` | `service` tag | Annotation |
| `service.namespace` | Groups the services of an application; strongly recommended | Annotation; the conventions default to the Kubernetes namespace |
| `service.version` | `version` tag | Annotation; the OpenTelemetry Operator and `k8s_attributes` default to the container image tag |
| `deployment.environment.name` | `env` tag; strongly recommended | Annotation |
| `k8s.cluster.name` | Kubernetes Explorer and dashboards | Annotation: a pod can't read its cluster name |
| `service.instance.id` | Tells replicas apart | Computed as `<namespace>.<pod>.<container>`. Set no annotation for it. Some SDKs, such as the upstream OpenTelemetry Java agent, generate a random one otherwise |
| `k8s.namespace.name`, `k8s.pod.name`, `k8s.pod.uid` | Link the telemetry to its pod | Downward API |
| `k8s.node.name` | Host of the telemetry | Downward API, except through a Datadog Agent ("Host attributes") |
| `k8s.container.name` | Container name; finds the container in a pod that has several | Literal, equal to the container's `name`: the downward API can't read it |
| `datadog.log.source` | `source` log tag, which selects the log integration pipeline | Annotation, such as `java`, when all the containers of the pod have the same source. The OpenTelemetry Operator and `k8s_attributes` read it. Without them, also add it to `OTEL_RESOURCE_ATTRIBUTES` when the SDK exports the logs |

The rest of the Kubernetes and host context (`k8s.deployment.name` and the other workload names, `container.id`, `container.image.name`, `container.image.tags`, `host.id`, `cloud.provider`) comes from the `k8s_attributes` and `resource_detection` processors of an OpenTelemetry Collector. Don't set it by hand; it's one more reason to recommend an OpenTelemetry Collector ([C-03](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#c-03-enrich-the-telemetry-with-the-resource-attributes-datadog-needs)).

### With the OpenTelemetry Operator (recommended)

Recommend the [OpenTelemetry Operator](https://opentelemetry.io/docs/platforms/kubernetes/operator/) once, before editing manifests, and let the user decide. It implements the conventions: it reads the annotations, adds the pod, node and container attributes, and injects the result with the rest of the `OTEL_*` configuration, so the manifests hold no attribute variables. It injects the SDK too, or, with `instrumentation.opentelemetry.io/inject-sdk`, only the configuration when the SDK is already in the image, as for Go.

When the user accepts, stop and hand off to [`dd-apm`](https://github.com/datadog-labs/agent-skills/tree/main/dd-apm):

1. **Start with its router,** `dd-apm/SKILL.md`, "OpenTelemetry on Kubernetes", not with a sub-skill. It picks `k8s-otel/install-otel` for a cluster with no OpenTelemetry Collector, OpenTelemetry Operator or Datadog Agent, and `k8s-otel/adapt-otel` otherwise, then `verify-otel`.
2. **When `dd-apm` isn't installed,** give the user the install command and wait: `npx skills add datadog-labs/agent-skills --skill dd-apm --full-depth -y`. Don't reproduce its steps from memory. When the user doesn't want to install it, or no one can answer, continue with "Without the OpenTelemetry Operator" only for workloads that the OpenTelemetry Operator doesn't instrument. Record the others as skipped, with this handoff as the next step: a second SDK would break them.
3. **Pass on what this run already knows,** so the user isn't asked twice: the services with their languages and manifests, the namespaces, the choice of DDOT or upstream SDKs when it's made, the service name, version and environment of each service, the signals, the SDKs already in place, the Datadog site, and any OpenTelemetry Collector or Datadog Agent found. Never pass on the API key itself, only where it is stored.

Set no `OTEL_SERVICE_NAME` or `OTEL_RESOURCE_ATTRIBUTES` on the containers it instruments, because they take precedence over the annotations.

### Without the OpenTelemetry Operator

When the user declines, or no one can answer, add the annotations above and read them back in each container's `env`, as rule [S-08](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#s-08-configure-the-sdks-of-workloads-without-the-opentelemetry-operator) of ADAPT-EXISTING-CONFIG does. Record the OpenTelemetry Operator recommendation in `OPENTELEMETRY.md`.

Also add this **label** to the pod template. It stops the Datadog Cluster Agent's Admission Controller from injecting a second SDK, or `DD_*` variables that override the identity:

```yaml
spec:
  template:
    metadata:
      labels:
        admission.datadoghq.com/enabled: "false"   # keep the quotes
```

It stops every injection, `DD_AGENT_HOST` and feature settings included. When a Datadog Agent runs in the cluster, look for injected `DD_*` variables in a running pod first (`kubectl get pod <pod> -n <namespace> -o yaml | grep -o 'name: DD_.*'`, which prints names only), and set in the manifest the ones a DDOT SDK still needs.

```yaml
env:
  - name: OTEL_SERVICE_NAME
    valueFrom: { fieldRef: { fieldPath: "metadata.annotations['resource.opentelemetry.io/service.name']" } }
  - name: OTEL_RESOURCE_ATTRIBUTES_SERVICE_NAMESPACE
    valueFrom: { fieldRef: { fieldPath: "metadata.annotations['resource.opentelemetry.io/service.namespace']" } }
  - name: OTEL_RESOURCE_ATTRIBUTES_SERVICE_VERSION
    valueFrom: { fieldRef: { fieldPath: "metadata.annotations['resource.opentelemetry.io/service.version']" } }
  - name: OTEL_RESOURCE_ATTRIBUTES_DEPLOYMENT_ENVIRONMENT_NAME
    valueFrom: { fieldRef: { fieldPath: "metadata.annotations['resource.opentelemetry.io/deployment.environment.name']" } }
  - name: OTEL_RESOURCE_ATTRIBUTES_K8S_CLUSTER_NAME
    valueFrom: { fieldRef: { fieldPath: "metadata.annotations['resource.opentelemetry.io/k8s.cluster.name']" } }
  - name: OTEL_RESOURCE_ATTRIBUTES_POD_NAMESPACE
    valueFrom: { fieldRef: { fieldPath: metadata.namespace } }
  - name: OTEL_RESOURCE_ATTRIBUTES_POD_NAME
    valueFrom: { fieldRef: { fieldPath: metadata.name } }
  - name: OTEL_RESOURCE_ATTRIBUTES_POD_UID
    valueFrom: { fieldRef: { fieldPath: metadata.uid } }
  - name: OTEL_RESOURCE_ATTRIBUTES_NODE_NAME   # leave out through a Datadog Agent, with its entry below
    valueFrom: { fieldRef: { fieldPath: spec.nodeName } }
  - name: OTEL_RESOURCE_ATTRIBUTES_CONTAINER_NAME
    value: checkout   # must equal this container's name
  - name: OTEL_RESOURCE_ATTRIBUTES   # after the variables it references
    value: >-
      service.namespace=$(OTEL_RESOURCE_ATTRIBUTES_SERVICE_NAMESPACE),service.version=$(OTEL_RESOURCE_ATTRIBUTES_SERVICE_VERSION),service.instance.id=$(OTEL_RESOURCE_ATTRIBUTES_POD_NAMESPACE).$(OTEL_RESOURCE_ATTRIBUTES_POD_NAME).$(OTEL_RESOURCE_ATTRIBUTES_CONTAINER_NAME),deployment.environment.name=$(OTEL_RESOURCE_ATTRIBUTES_DEPLOYMENT_ENVIRONMENT_NAME),k8s.cluster.name=$(OTEL_RESOURCE_ATTRIBUTES_K8S_CLUSTER_NAME),k8s.namespace.name=$(OTEL_RESOURCE_ATTRIBUTES_POD_NAMESPACE),k8s.pod.name=$(OTEL_RESOURCE_ATTRIBUTES_POD_NAME),k8s.pod.uid=$(OTEL_RESOURCE_ATTRIBUTES_POD_UID),k8s.node.name=$(OTEL_RESOURCE_ATTRIBUTES_NODE_NAME),k8s.container.name=$(OTEL_RESOURCE_ATTRIBUTES_CONTAINER_NAME)
  - name: OTEL_EXPORTER_OTLP_ENDPOINT
    value: http://<collector>.<namespace>:4318   # direct route: https://otlp.<DD_SITE>
  # Direct route to Datadog only: leave out the next two entries through an OpenTelemetry Collector or a Datadog Agent
  - name: OTLP_DD_API_KEY
    valueFrom:
      secretKeyRef:
        name: datadog-secret
        key: api-key
  - name: OTEL_EXPORTER_OTLP_HEADERS   # after OTLP_DD_API_KEY
    value: dd-api-key=$(OTLP_DD_API_KEY),compute_stats=true
  # ... the other shared variables
```

A missing annotation gives an empty value, without an error. When the project has no value for an annotation, such as the cluster name, remove its variable and its `OTEL_RESOURCE_ATTRIBUTES` entry too.

- **Raw manifests or kustomize:** patch each container's `env:` once, preferably with one kustomize patch. A shared ConfigMap through `envFrom` can hold the literal, non-secret values, but not `OTEL_RESOURCE_ATTRIBUTES`: Kubernetes doesn't expand `$(VAR)` in a ConfigMap.
- **Helm:** render the annotations and the `env` entries from one shared template, with the environment, the cluster name and the endpoint as chart values.

### API key Secret, direct route only

Use the Secret of Datadog's Kubernetes documentation, `datadog-secret` with the key `api-key`, which the Datadog Agent setup also uses. Kubernetes expands `$(VAR)`, not `${VAR}`, from a variable defined earlier in the same `env` list, so the manifest builds the header and the Secret holds only the API key. The variable isn't named `DD_API_KEY`, because the DDOT SDKs read that one and can send telemetry straight to Datadog with it.

A pod reads Secrets only from its own namespace, and the Datadog Agent often runs in another one. Check with `kubectl get secret datadog-secret -n <namespace>`, and reuse the name and key the project already has. When it's missing, give the user this command. The key travels through a pipe, so it never appears in the process list or the shell history:

```sh
printf '%s' "$DD_API_KEY" \
  | kubectl create secret generic datadog-secret -n <namespace> --from-file=api-key=/dev/stdin
```

## Dockerfile, systemd and other starts

The non-secret variables are literal values, so a Dockerfile `ENV` line or a systemd `Environment=` line can hold them. On the direct route only, the header string needs another source, because a Dockerfile `ENV` expands `${DD_API_KEY}` at build time, to an empty value, and systemd expands no variables:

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
- an export to Datadog in the traces, metrics and logs pipelines, with the APM RED metrics computed before any sampling, as a pair that matches:
  - **DDOT Collector:** the `datadog` exporter, and the `datadog` connector in the traces pipeline ([C-01, C-02](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#c-01-export-to-datadog-with-the-datadog-exporter));
  - **upstream OpenTelemetry Collector:** the `otlp_http` exporter (formerly `otlphttp`) to `https://otlp.<DD_SITE>`, with the `dd-api-key` and `dd-otel-metric-config` headers, and the `span_metrics` connector (formerly `spanmetrics`) ([C-15, C-16](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#c-15-export-to-datadogs-otlp-intake-with-the-otlp-http-exporter)). The `datadog` connector produces no APM RED metrics through `otlp_http`. On the `ddog-gov.com` sites, which have no OTLP intake, use the DDOT Collector's pair;
- a `cumulative_to_delta` processor (formerly `cumulativetodelta`) in the metrics pipelines that receive cumulative metrics ([C-06](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#c-06-convert-cumulative-metrics-to-delta)).

Export to Datadog's OTLP intake with `otlp_http` needs OpenTelemetry Collector Contrib v0.154.0 or later ([C-15](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#c-15-export-to-datadogs-otlp-intake-with-the-otlp-http-exporter)). The new component names appeared in v0.144.0 for `otlp_http`, v0.151.0 for `span_metrics` and v0.157.0 for `cumulative_to_delta`; later releases accept both names. An existing entry keeps its name, and a new one uses the former name when the OpenTelemetry Collector is older or its version is unknown.

**Recommend one** when none exists. Outside Kubernetes, the order of preference is a DDOT Collector service of the environment (for example a Compose service that runs `datadog/ddot-collector`; it's in Preview), then the [DDOT Collector bundled in the Datadog Agent](https://docs.datadoghq.com/opentelemetry/setup/ddot_collector/), then [OTLP ingest in the Datadog Agent](https://docs.datadoghq.com/opentelemetry/setup/otlp_ingest_in_the_agent/). When the user or a policy chooses upstream, an upstream OpenTelemetry Collector, such as OpenTelemetry Collector Contrib, takes the DDOT Collector's place with the same receivers and processors, and exports with `otlp_http` and `span_metrics` instead. ["Run the OpenTelemetry Collector outside Kubernetes"](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#run-the-opentelemetry-collector-outside-kubernetes) lists the configuration rules. On Kubernetes, point to `dd-apm`, as "With the OpenTelemetry Operator (recommended)" describes. Moving a service from the direct route to an OpenTelemetry Collector later changes two variables: the endpoint, and the header removed.

**Add a DDOT Collector** outside Kubernetes only when the user asks for one or agrees to it. Start its `config.yaml` from ["Containers outside Kubernetes"](https://github.com/DataDog/opentelemetry-examples/blob/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md#containers-outside-kubernetes) of the guide, and pin the image. This Compose service was tested with `datadog/ddot-collector:7.87.0`:

```yaml
services:
  ddot-collector:
    image: datadog/ddot-collector:7.87.0   # check for a newer release
    command: ["--config=/etc/otelcol/config.yaml"]
    restart: always
    environment:
      DD_API_KEY: ${DD_API_KEY}
      DD_SITE: ${DD_SITE:-datadoghq.com}
      DD_ENV: ${DD_ENV:-local}
      DD_HOSTNAME: ${DD_HOSTNAME:-my-host}   # the same value as the Datadog Agent of this host, when there is one
      DD_OTELCOLLECTOR_CONVERTER_FEATURES: pprof,zpages   # the configuration declares cumulative_to_delta itself
    volumes:
      - ./ddot-collector/config.yaml:/etc/otelcol/config.yaml:ro
```

Send the services to `http://ddot-collector:4318`, and add it to their `depends_on`. Attach it to the network of the services when the project names its networks. Check that `docker compose config -q` passes, and that `docker compose logs ddot-collector` shows no exporter error.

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
