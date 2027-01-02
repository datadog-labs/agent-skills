# Configure the environment

"Guide rule" and "guide section" refer to Datadog's guide at the revision that `SKILL.md` pins: load them as "The guide" in [SKILL.md](../SKILL.md) shows.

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
- Set `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf` on every service, whatever the SDK: some default to `grpc`, and their exports to the intake or to port 4318 fail (guide rule S-03).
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

Send each log line to Datadog once. Upstream SDKs export the logs of the usual logging libraries while the app keeps printing them, so first check whether something collects the standard output: an OpenTelemetry Collector with a `file_log` receiver, or a Datadog Agent with container log collection on (`DD_LOGS_CONFIG_CONTAINER_COLLECT_ALL`, `datadog.logs.containerCollectAll`, or an `ad.datadoghq.com/<container>.logs` annotation or label). Look outside the project too: another collector on the same Docker host or node can tail every container, and sends a second copy. Report it, and don't change it.

- **Nothing collects it,** as on the direct route by default: keep `OTEL_LOGS_EXPORTER=otlp`.
- **Something collects it:** choose a path with guide rule S-14, "send each log line once". Excluding a container from the collection is a change for the owner of the OpenTelemetry Collector or the Datadog Agent.

**Log source.** When the SDK exports the logs, with DDOT and upstream SDKs, add `datadog.log.source=<source>` to `OTEL_RESOURCE_ATTRIBUTES`: `java`, `python`, `nodejs`, `go` or `csharp`. It selects the Datadog log integration pipeline. Leave it out when the SDK exports no application logs, as the DDOT SDKs for Java, Node.js and Go do for the logging libraries. Logs that a Datadog Agent tails take their source from the log annotation or label of the container: set `source` and `service` there.

## DDOT SDK activation variables

Add these only to services that run a DDOT SDK. They are the only difference from the upstream configuration:

1. **The whole list of guide rule S-01,** including the items for the service's language. Write each `name` and `value` in the form of the deployment layer. Never set only a part of the list.
2. **`DD_LOGS_OTEL_ENABLED`** from "Logs with DDOT SDKs" below.
3. **Runtime metrics,** from guide rule S-07: the setting, and the minimum version that sends them over OTLP. Older versions send them through DogStatsD, so without a Datadog Agent they are lost.
4. **`DD_AGENT_HOST`,** only when a Datadog Agent runs: it enables features such as Live Debugger, the Continuous Profiler and Remote Configuration.

Check the SDK version against the minimums of the guide section `### 2. Install or reuse one SDK`.

**Routes.** DDOT SDKs work on every route, with the same destination variables as the upstream SDKs. Direct export to the OTLP intake works with the shared header: traces, APM RED metrics from `compute_stats=true`, metrics and logs reach Datadog. This was tested with `dd-java-agent` 1.70.0, `dd-trace` 6.31.0 for Node.js and `ddtrace` 4.17.3 for Python, and [go.md](go.md) and [dotnet.md](dotnet.md) give the Go and .NET versions. An OpenTelemetry Collector stays the recommendation wherever one can run.

**Without a Datadog Agent,** the DDOT SDKs log failed connections to `localhost:8126`. They mean that the features that need a Datadog Agent are off, not that OTLP export fails: don't report them as export errors.

**Logs with DDOT SDKs.** The value depends on the language and on whether something tails the standard output:

- **Something tails it:** use the "When the standard output is tailed" column of guide rule S-10, and its minimum versions for log injection.
- **Nothing tails it,** as on the direct route: set `DD_LOGS_OTEL_ENABLED=true`. For the languages whose logging library S-10 says isn't captured, such as Java, Node.js and Go, the logging-library logs don't reach Datadog. Keep the upstream SDK when the service needs them, or record these logs as not configured. When no one can answer, keep the DDOT SDK and record them.

## Moving from a Datadog SDK to a DDOT SDK

The binary stays the same, but the data changes. Before the swap, load guide rule S-13, tell the user what changes for the service's language, move one service first, and compare it before and after. Cover each of these points of S-13:

- **Trace volume and cost:** they can grow, because the sampling of the Datadog Agent no longer applies. Record the ingested spans first.
- **Services that start the traces and keep a Datadog SDK,** such as an `nginx` proxy with the Datadog module: without the two sampling variables of S-13, the request counts of the moved services are too low. Tell the user that these variables raise the ingested volume. The proxy is another service, so change it only after the user agrees. When no one can answer, leave it as it is, and record in `OPENTELEMETRY.md` and the summary the two variables to set, and that the request counts stay too low until then.
- **Monitors, SLOs and dashboards:** operation names, resources, HTTP tags and runtime metric names can change. List what uses the old names, and update it first.
- **Service identity:** it must not change. When `DD_SERVICE` isn't set, use the service name that Datadog shows today.
- **Datadog features in use:** keep their settings and `DD_AGENT_HOST`.

On the direct route, no OpenTelemetry Collector can sample after the RED metrics are computed. To reduce the volume there, set `DD_TRACE_SAMPLE_RATE`, then check the RED metrics against a known number of requests: this combination is untested.

Until these are ready, keep the service on its Datadog SDK. Don't turn off part of the activation variables to keep the old names: a service runs either a DDOT SDK or a Datadog SDK.

## Host attributes

In a container, the host detectors of the upstream SDKs make Datadog show each container or pod as a host. **Turn them off on every upstream SDK that runs in a container,** whatever the route, and on every upstream SDK that sends through a Datadog Agent, with the setting of guide rule S-14 for its language. DDOT SDKs don't need it. Then name the host by route:

| Route and environment | Host attributes |
|---|---|
| Direct or OpenTelemetry Collector, Kubernetes | Add `k8s.node.name` from the downward API, as "Kubernetes and Helm" shows. Datadog reads `k8s.node.name` before `host.name`. |
| Direct, Docker or Docker Compose | The telemetry has no host. To link it to one, add `host.name=<name of the machine>` to `OTEL_RESOURCE_ATTRIBUTES`, with the name that Datadog already shows for that machine. When you don't know that name, set nothing, and say so in `OPENTELEMETRY.md`. Through an OpenTelemetry Collector, the OpenTelemetry Collector names the host. |
| Direct or OpenTelemetry Collector, systemd | Add `host.name=%H` to `OTEL_RESOURCE_ATTRIBUTES` in the unit; systemd replaces `%H` with the host name. The upstream OpenTelemetry Java agent and Node.js detect it by themselves: keep their host detectors on. |
| Datadog Agent, any environment | Send no host attributes: the Datadog Agent names the host itself, and a different `host.name`, `host.id` or `k8s.node.name` shows up as a second host. Leave `k8s.node.name` out, and turn off the host detectors, above. One exception: a Go service built with `otelc` can't turn its detector off, so set its `host.name` to the exact name that `agent hostname` prints (guide rule O-08). |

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

Apply the guide section `### Prevent double instrumentation in Docker` to each service that this skill instruments: Single Step Instrumentation on Docker injects a Datadog SDK into every new container.

## Kubernetes and Helm

### Resource attributes

Follow the [OpenTelemetry conventions for Kubernetes](https://opentelemetry.io/docs/specs/semconv/non-normative/k8s-attributes/): the service identity lives in `resource.opentelemetry.io/<attribute>` annotations on the **pod template** (`spec.template.metadata.annotations`), the single source that the OpenTelemetry Operator, the `k8s_attributes` processor and the SDK variables read. Guide rule S-08 gives the annotations, and S-11 the values to keep when the workload already has `tags.datadoghq.com/*` labels or `DD_SERVICE`, `DD_VERSION` or `DD_ENV`.

- Also set `resource.opentelemetry.io/service.namespace`, which groups the services of an application; the conventions default to the Kubernetes namespace.
- Take `deployment.environment.name` and `k8s.cluster.name` from the tooling that renders the manifests, such as Helm values or kustomize overlays.
- Don't set the rest of the Kubernetes and host context by hand, such as `k8s.deployment.name`, `container.id` or `cloud.provider`: the processors of an OpenTelemetry Collector add it (guide rule C-03). It's one more reason to recommend one.

### With the OpenTelemetry Operator (recommended)

Recommend the [OpenTelemetry Operator](https://opentelemetry.io/docs/platforms/kubernetes/operator/) once, before editing manifests, and let the user decide. It implements the conventions: it reads the annotations, adds the pod, node and container attributes, and injects the result with the rest of the `OTEL_*` configuration, so the manifests hold no attribute variables. It injects the SDK too, or, with `instrumentation.opentelemetry.io/inject-sdk`, only the configuration when the SDK is already in the image, as for Go.

When the user accepts, stop and hand off to [`dd-apm`](https://github.com/datadog-labs/agent-skills/tree/main/dd-apm):

1. **Start with its router,** `dd-apm/SKILL.md`, "OpenTelemetry on Kubernetes", not with a sub-skill. It picks `k8s-otel/install-otel` for a cluster with no OpenTelemetry Collector, OpenTelemetry Operator or Datadog Agent, and `k8s-otel/adapt-otel` otherwise, then `verify-otel`.
2. **When `dd-apm` isn't installed,** give the user the install command and wait: `npx skills add datadog-labs/agent-skills --skill dd-apm --full-depth -y`. Don't reproduce its steps from memory. When the user doesn't want to install it, or no one can answer, continue with "Without the OpenTelemetry Operator" only for workloads that the OpenTelemetry Operator doesn't instrument. Record the others as skipped, with this handoff as the next step: a second SDK would break them.
3. **Pass on what this run already knows,** so the user isn't asked twice: the services with their languages and manifests, the namespaces, the choice of DDOT or upstream SDKs when it's made, the service name, version and environment of each service, the signals, the SDKs already in place, the Datadog site, and any OpenTelemetry Collector or Datadog Agent found. Never pass on the API key itself, only where it is stored.

Set no `OTEL_SERVICE_NAME` or `OTEL_RESOURCE_ATTRIBUTES` on the containers it instruments, because they take precedence over the annotations.

### Without the OpenTelemetry Operator

When the user declines, or no one can answer, apply guide rule S-08 to each container: the annotations, the `admission.datadoghq.com/enabled: "false"` label, and the `env` entries that read the annotations back. In `OPENTELEMETRY.md`, record that the OpenTelemetry Operator was recommended, and whether the user declined it or no one could answer.

The label stops every injection of the Datadog Cluster Agent, `DD_AGENT_HOST` and feature settings included. When a Datadog Agent runs in the cluster, look for injected `DD_*` variables in a running pod first (`kubectl get pod <pod> -n <namespace> -o yaml | grep -o 'name: DD_.*'`, which prints names only), and set in the manifest the ones a DDOT SDK still needs.

Adapt the `env` block of S-08:

- **Every service:** add the shared variables that it doesn't have: `OTEL_TRACES_EXPORTER`, `OTEL_METRICS_EXPORTER`, `OTEL_LOGS_EXPORTER` and `OTEL_PROPAGATORS`.
- **Upstream SDK:** leave out the "DDOT SDK configuration" group, and add the variables of guide rule S-14 for its language.
- **Through a Datadog Agent:** use the endpoint of guide rule S-12, and leave out the node name variable and its `k8s.node.name` entry ("Host attributes"). A Go service built with `otelc` can't leave `host.name` out: keep the variable, and set `host.name` to the exact name that `agent hostname` prints in the Datadog Agent's pod (guide rule O-08). The node name alone can show up as a second host.
- **Direct route only:** set the endpoint to `https://otlp.<DD_SITE>`, and add the header, built from the API key Secret:

  ```yaml
  - name: OTLP_DD_API_KEY
    valueFrom:
      secretKeyRef:
        name: datadog-secret
        key: api-key
  - name: OTEL_EXPORTER_OTLP_HEADERS   # after OTLP_DD_API_KEY
    value: dd-api-key=$(OTLP_DD_API_KEY),compute_stats=true
  ```

A missing annotation gives an empty value, without an error. Kubernetes expands `$(VAR)` only for variables defined earlier in the list. When the project has no value for an annotation, such as the cluster name or the service namespace, remove its variable and its `OTEL_RESOURCE_ATTRIBUTES` entry too.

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

- an `otlp` receiver with the `http` protocol, on an address the services can reach, such as `0.0.0.0:4318` (guide rule C-09);
- no processor that replaces the identity, the host or the environment of the services with its own (guide rules C-04, C-11);
- an export to Datadog in the traces, metrics and logs pipelines, with the APM RED metrics computed before any sampling, as a pair that matches. Never mix the two pairs:
  - **DDOT Collector:** the `datadog` exporter with the `datadog` connector (guide rules C-01, C-02);
  - **upstream OpenTelemetry Collector:** the `otlp_http` exporter with the `span_metrics` connector (guide rules C-15, C-16), or the DDOT Collector's pair on the sites that have no OTLP intake;
- a `cumulative_to_delta` processor in the metrics pipelines that receive cumulative metrics (guide rule C-06).

Component names changed: `otlp_http` (formerly `otlphttp`) in v0.144.0, `span_metrics` (formerly `spanmetrics`) in v0.151.0, and `cumulative_to_delta` (formerly `cumulativetodelta`) in v0.157.0. Later releases accept both names. An existing entry keeps its name, and a new one uses the former name when the OpenTelemetry Collector is older or its version is unknown.

**Recommend one** when none exists. Outside Kubernetes, follow the order of preference and the rules of the guide section `### Run the OpenTelemetry Collector outside Kubernetes`. On Kubernetes, point to `dd-apm`, as "With the OpenTelemetry Operator (recommended)" describes. Moving a service from the direct route to an OpenTelemetry Collector later changes two variables: the endpoint, and the header removed.

**Add a DDOT Collector** outside Kubernetes only when the user asks for one or agrees to it. Use the service and the `config.yaml` of the guide section `### Configure the DDOT Collector service`, with the pinned image. Then apply the guide section `### Service identity and endpoints` to the services, and attach the DDOT Collector to their network when the project names its networks. Check that `docker compose config -q` passes, and that `docker compose logs ddot-collector` shows no exporter error.

**Also recommend a Datadog Agent** next to the OpenTelemetry setup, once and without pressure, whatever the route (guide section `### Choose DDOT or upstream OpenTelemetry for each component`, "Datadog Agent when no workload needs it"). Traces, metrics and logs flow without it; it adds Datadog features without a new installation, such as integrations, Universal Service Monitoring, and the DDOT SDK features that use it, and some of them add to the Datadog bill. When an upstream-only policy covers the OpenTelemetry Collector, ask whether it also excludes the Datadog Agent before recommending one. When the user declines, or already ruled out a Datadog Agent, leave it out. Never send the same signal through both an OpenTelemetry Collector and a Datadog Agent.

## Through a Datadog Agent

**Detect it.** A Datadog Agent shows up as a `DatadogAgent` resource, Datadog Helm values, or a Compose service running `datadog/agent` or `gcr.io/datadoghq/agent`. A service already sends through it when it runs a Datadog SDK (`ddtrace`, `dd-trace`, `dd-java-agent`, `dd-trace-go`), sits under SSI (`DD_APM_INSTRUMENTATION_ENABLED`, `apm.instrumentation.enabled`), or has `DD_AGENT_HOST`. OTLP to the Datadog Agent needs its OTLP HTTP receiver, which is on when one of these is set:

| Datadog Agent setup | Receiver setting |
|---|---|
| Docker or Compose | `DD_OTLP_CONFIG_RECEIVER_PROTOCOLS_HTTP_ENDPOINT` on the Datadog Agent, at an address the service can reach, such as `0.0.0.0:4318`. A gRPC endpoint alone opens no HTTP listener, and a `localhost` endpoint is unreachable from other containers. When `/proc` of the host is mounted, the receiver also needs `pid: host`, or `HOST_PROC=/proc` when a policy forbids it, which hides the processes of the host from the Datadog Agent (guide section `### Collect the container logs and metrics in Docker Compose`). |
| Helm | `datadog.otlp.receiver.protocols.http.enabled: true` in the values file |
| Datadog Operator | Guide rule S-12 |
| Manual DaemonSet | the same variable on the `agent` and `trace-agent` containers, with `containerPort: 4318` and `hostPort: 4318` on the `agent` container |

Logs through the Datadog Agent also need Datadog Agent 7.48.0 or later, `DD_LOGS_ENABLED=true` and `DD_OTLP_CONFIG_LOGS_ENABLED=true`, or `datadog.logs.enabled` and `datadog.otlp.logs.enabled` in Helm. Turning the receiver on is a Datadog Agent change, so make it only when the user agrees. Then check that it runs: `agent status` in the Datadog Agent's container must show `Collector status: Running` under `OTLP`. `Status: Enabled` also shows when the receiver failed to start.

**Route the service to it** with `OTEL_EXPORTER_OTLP_ENDPOINT`, no header, and the host rules of "Host attributes":

- Compose: `OTEL_EXPORTER_OTLP_ENDPOINT: http://<datadog-agent-service>:4318`, or the port that the Datadog Agent's HTTP endpoint sets.
- Kubernetes and Helm: the endpoint of guide rule S-12. With OTLP ingest, it's the node IP, which `HOST_IP` reads from `status.hostIP`. Check first that the Datadog Agent's container has a `hostPort` for the OTLP port. When it doesn't, use its Service, if it has this port and `internalTrafficPolicy: Local`.
