---
name: adapt-otel
description: Adapt an existing Kubernetes setup to DDOT (Datadog OpenTelemetry) - applications with no instrumentation, upstream OpenTelemetry SDKs, Datadog SDKs, or a mix, and existing OpenTelemetry Collectors, OpenTelemetry Operator, or Datadog Agent - by inventorying it read-only, auditing it against the rules of Datadog's guide for coding agents, and preparing the changes in Git. Keeps the OpenTelemetry instrumentation in place. Only use when the dd-apm router selected the OpenTelemetry on Kubernetes path.
metadata:
  version: "1.1.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,apm,kubernetes,opentelemetry,otel,ddot,migration,opentelemetry-operator,opentelemetry-collector
  alwaysApply: "false"
  tools: kubectl,helm,curl,git,pup
---

# Adapt a Kubernetes setup to DDOT with OpenTelemetry

> **Before doing anything else:** Fully resolve all variables in `## Context to resolve before acting`. Do not begin Step 1 until every variable has a concrete value.

> **Common wrong approaches that LOOK like they work but silently fail:**
> - Removing the OpenTelemetry API calls or the OpenTelemetry instrumentation of the application — keep them: DDOT SDKs implement the OpenTelemetry API.
> - Reinstalling the OpenTelemetry Collectors, the OpenTelemetry Operator, or the Datadog Agent with the installer — adapt the installed ones; the installer stops on an existing operator.
> - Switching a workload to OTLP before checking that the OTLP endpoint answers from its namespace — its telemetry is dropped with no error in the application.
> - Leaving SSI enabled for the workloads that the OpenTelemetry Operator instruments — each of their pods needs the `admission.datadoghq.com/enabled: "false"` label (a label, not an annotation, with the value in quotes), or it gets two SDKs (A-04, O-05).
> - Setting a Helm list value (pipeline `receivers`/`processors`/`exporters`, `env`) with only the new items — Helm replaces lists: repeat the existing items.

## Triggers

Invoke this skill when:
- The `dd-apm` router selected **OpenTelemetry on Kubernetes**, and the cluster or the repository already has an OpenTelemetry Collector, the OpenTelemetry Operator, a Datadog Agent, or instrumented applications
- `install-otel` finished, and the applications need instrumentation
- The user asks to migrate workloads from upstream OpenTelemetry SDKs or from Datadog SDKs to DDOT SDKs

Do NOT invoke this skill if:
- The cluster runs neither an OpenTelemetry Collector, the OpenTelemetry Operator, nor a Datadog Agent, and none of them is to be reused: run `install-otel` first
- The user chose Datadog-native APM with SSI: use `k8s-ssi`

---

## The guide

This skill applies the rules of Datadog's guide for coding agents, at a pinned revision. Each rule has an ID (`C-xx` OpenTelemetry Collector, `O-xx` OpenTelemetry Operator, `S-xx` DDOT SDKs, `A-xx` Datadog Agent and Datadog Operator), a requirement, a fix, and conflicts. **Load only the sections and rules of the components you found**, not the whole 250 KB guide.

### Claude runs

```bash
GUIDE_REV=5c0005723a85606063b4a06e6a689883abe006d7
GUIDE_BASE=https://raw.githubusercontent.com/DataDog/opentelemetry-examples/$GUIDE_REV/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot
# One cache per guide revision, shared by the k8s-otel sub-skills: download only what is missing
GUIDE_DIR="${TMPDIR:-/tmp}/dd-apm-guide-$GUIDE_REV"; mkdir -p "$GUIDE_DIR"
for f in ADAPT-EXISTING-CONFIG.md values.yaml datadog-agent.yaml; do [ -s "$GUIDE_DIR/$f" ] || curl -fsSL -o "$GUIDE_DIR/$f" "$GUIDE_BASE/$f"; done
# The installer is one level up: ddot/install is a deprecated wrapper that pins no chart version. Cached as
# kube-stack-install: an `install` file in this cache can be that wrapper, left by an earlier version of this skill
KUBE_STACK_BASE=${GUIDE_BASE%/ddot}
[ -s "$GUIDE_DIR/kube-stack-install" ] || curl -fsSL -o "$GUIDE_DIR/kube-stack-install" "$KUBE_STACK_BASE/install"
G="$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md"
```

Extract what a step needs:

```bash
# A level-2 section, for example "## Adapt applications" or "## Known gaps"
awk -v h="## Adapt applications" '/^## /{p=($0==h)} p' "$G"
# The introduction of a rule section, before its first rule
awk -v h="## OpenTelemetry Collector rules" '/^## /{p=($0==h)} /^### /{if(p)exit} p' "$G"
# One rule, by ID
awk -v id="C-03" '/^## /{p=0} /^### [A-Z]-[0-9][0-9]:/{p=(index($0,"### " id ":")==1)} p' "$G"
# The requirement, recommendation, and conflicts lines of rules, for the audit of Step 2: much smaller than whole rules.
# Also keeps the first line of each nested bullet, and lists the other bullets of the rule as "(also)" lines, such as
# "**Node.js: register the TracerProvider of the DDOT SDK.**" in S-01: load the whole rule when one applies
for id in C-01 C-02 C-03; do
  awk -v id="$id" '/^## /{p=0} /^### [A-Z]-[0-9][0-9]:/{p=(index($0,"### " id ":")==1)} p' "$G" \
    | awk '/^```/{c=!c; next} c{next}
      /^### /{print; next}
      /^- \*\*(Requirement|Recommendation|Conflicts)/{q=1; t=1; print; next}
      /^- \*\*/{q=0; t=0; if ($0 !~ /^- \*\*(Why|Fix|Docs)/) print "  (also) " $0; next}
      /^[^ ]/{q=0; t=0; next}
      /^$/{t=0; next}
      q && /^  - \*\*/{t=1; print; next}
      q && /^  - /{t=0; next}
      q && t'
done
# The link targets that a section uses ([text][ref])
grep -E '^\[[^]]+\]: ' "$G"
```

Relative links resolve against `$GUIDE_BASE`: `values.yaml` and `datadog-agent.yaml` (downloaded above) are the reference configuration. Read image versions from them, never from prose.

| Section | Rules | Load when |
|---|---|---|
| `## Instructions for coding agents` | — | Always, Step 1 |
| `## Adapt applications` | — | Always, for each application |
| `## OpenTelemetry Collector rules` | C-01 to C-14 (there's no C-05) | An OpenTelemetry Collector exists, or one is added (C-14) |
| `## OpenTelemetry Operator and \`Instrumentation\` rules` | O-01 to O-06 | The OpenTelemetry Operator or an `Instrumentation` exists, or the user wants injection |
| `## DDOT SDK environment rules` | S-01 to S-13 | Always, for the workloads; S-08 without the OpenTelemetry Operator, S-09 for a Java agent bundled in the image, S-12 for OTLP to the Datadog Agent, S-13 from Datadog SDKs |
| `## Datadog Agent and Datadog Operator rules` | A-01 to A-06 | A Datadog Agent, a Datadog Operator, or the `datadog` Helm chart exists |
| `## Known gaps` | — | Always, Step 3 |

---

## Context to resolve before acting

Do not ask the user for information you can find yourself.

| Variable | How to resolve |
|---|---|
| `CLUSTER_ACCESS` | `kubectl config current-context` succeeds and `kubectl get ns` works: `yes`; otherwise `no`. Confirm the context with the user before reading the cluster |
| `APPLICATIONS` | The services of the repository: Dockerfiles, dependency manifests, Kubernetes manifests, Helm charts, Kustomize overlays |
| `COMPONENT_OWNERS` | For each component found in Step 1, the repository that deploys it: this one, an Argo CD `Application` or Flux source, or another team's (ask) |
| `DD_SITE` | An existing Datadog configuration (`spec.global.site`, `datadog.site`, `DD_SITE`), or ask |
| `K8S_CLUSTER_NAME` | `spec.global.clusterName` of the `DatadogAgent`, `datadog.clusterName`, the OpenTelemetry Collector's `k8s.cluster.name`, or ask (C-10, A-06) |
| `DEPLOY_TOOLS` | The tools the repository deploys with, such as `helmfile`, `kustomize`, or `skaffold`, and their pinned versions (`.mise.toml`, `.tool-versions`, CI files): check that each is installed (`command -v`), or ask the user to install it, before Step 3. A different version than the pinned one only matters when a command of the repository fails with it: record it |

---

## Step 1: Inventory, read-only

Load `## Instructions for coding agents` and `### 1. Inspect the existing setup` of `## Adapt applications`. Change nothing in this step.

**In the repository**, for each application: runtime and version, image build, SDK packages and resolved versions, activation (Java agent, `--require`, CLR profiler, Orchestrion, `ddtrace-run`), code that registers a `TracerProvider`, `MeterProvider`, or `LoggerProvider`, every `OTEL_*` and `DD_*` setting, destinations, and upstream OpenTelemetry instrumentation libraries wired in code. Then the Kubernetes components: OpenTelemetry Collector configurations, `Instrumentation` and `OpenTelemetryCollector` custom resources, `instrumentation.opentelemetry.io/*` annotations, `DatadogAgent` custom resources, `datadog` and `datadog-operator` Helm values.

**In the cluster**, when `CLUSTER_ACCESS` is `yes`:

### Claude runs

```bash
# One command per type: a combined `kubectl get a,b,c` fails as a whole when one type doesn't exist, and hides the others
for type in datadogagents opentelemetrycollectors instrumentations; do kubectl get "$type" --all-namespaces; done
helm list --all-namespaces
# Installed with the OpenTelemetry Kube Stack DDOT installer: its options, including DD_INSTALL_FLOW (upstream or ddot)
kubectl get configmap opentelemetry-kube-stack-install-options -n opentelemetry-operator-system -o jsonpath='{.data}' 2>/dev/null
kubectl get daemonsets,deployments --all-namespaces \
  -o custom-columns='NS:.metadata.namespace,NAME:.metadata.name,IMAGES:.spec.template.spec.containers[*].image'
kubectl get applications.argoproj.io --all-namespaces 2>/dev/null
kubectl get kustomizations.kustomize.toolkit.fluxcd.io,helmreleases.helm.toolkit.fluxcd.io --all-namespaces 2>/dev/null
```

Also record, for the audit and the rollout:
- **The middleware** that the charts or the cluster run next to the applications, such as databases, message brokers, and caches: its `app.kubernetes.io/name` label, often the one of the application, from which the OpenTelemetry Collector derives `service.name`, so that its logs show under the application's service (C-03); and its storage, `emptyDir`, in memory, or a PersistentVolumeClaim (Step 4).
- **The existing metrics**: `prometheus.io/scrape` pod annotations, and what scrapes them today, if anything (C-12).
- **How each workload reaches the Datadog Agent today**: a hostPath socket volume (`/var/run/datadog/apm.socket`, `dsd.socket`), `DD_AGENT_HOST` or `DD_TRACE_AGENT_URL`, or the Admission Controller (`admission.datadoghq.com/*` labels, injected `DD_*` variables); and the namespace of the `DatadogAgent`. The DDOT SDK add-ons, such as the Continuous Profiler and Remote Configuration, keep using that path: a working socket mount needs no `DD_AGENT_HOST`, so keep it as it is. When a rule's fix names a host such as `datadog-agent.datadog.svc`, take the namespace and the Service name from the `DatadogAgent`, not from the example (S-02).
- **The health of each application before the change**, so that `verify-otel` tells a pre-existing failure from one that the migration causes. Drive the main flows first, the same ones as `verify-otel` Step 2, preferably with the repository's load generator or end-to-end scenario, or from a `curl` pod in the cluster when the application's Service isn't reachable from your machine, such as a checkout that writes to a database and publishes to a broker: an idle application logs no errors, and a broker that refuses the application's user only shows when it publishes. Before relying on the load generator, check that its pods run and that the nodes are healthy: an image built for another architecture than the nodes' (`kubectl get nodes -o jsonpath='{.items[*].status.nodeInfo.architecture}'`) crashes or runs under emulation, and a headless browser under emulation can fill the node's disk with core dumps until the kubelet evicts pods (`DiskPressure` in `kubectl describe node`). Then, with the user's confirmation, scale it to 0, drive the same flows with a `curl` loop in a pod of the cluster, and record the substitution:

### Claude runs

```bash
# Errors of each workload before the change, for example a message broker that refuses the application's user
kubectl logs deployment/<DEPLOYMENT_NAME> -n <APP_NAMESPACE> --since=1h --all-containers | grep -iE 'error|exception|refused|denied' | sort | uniq -c | sort -rn | head
kubectl get statefulsets,deployments -n <APP_NAMESPACE> -o json | jq -r '.items[] | "\(.metadata.name) name-label=\(.spec.template.metadata.labels["app.kubernetes.io/name"] // "-") volumes=\([.spec.template.spec.volumes[]? | .name + ":" + (keys - ["name"] | join(","))] | join(" ")) pvc-templates=\(.spec.volumeClaimTemplates // [] | length)"'
```

Report the pre-existing failures in the inventory: they're not findings of the guide, but the user decides whether to fix them in the same change.

An error that a resource type doesn't exist means its operator isn't installed. When the `opentelemetry-kube-stack-install-options` ConfigMap exists, the installer deployed the setup: record its `DD_INSTALL_FLOW`. An installer release can deploy older values than the guide's reference at `GUIDE_REV`: compare `helm get values` with `values.yaml` in Step 2, for example the `env` of each language section of `instrumentation`. The installer refuses to switch an installation from `upstream` to `ddot`, so the change is a change of the Helm values, not a new run of the installer (Step 3). When `CLUSTER_ACCESS` is `no`, ask the user how the Datadog Agent is installed and its version, whether an OpenTelemetry Collector or the OpenTelemetry Operator exists, and who owns each; until they answer, the rules that depend on them are `blocked`.

For the applications that already report to Datadog APM, record the `service`, `env`, and `version` in effect (S-11). Scope the query to this cluster: services of the same names from other clusters or earlier tests of the same organization also show in `pup apm services list`:

```bash
pup traces search --query "kube_cluster_name:<K8S_CLUSTER_NAME>" --from 1d --limit 200 | jq -r '.data[]?.attributes | "\(.service) \(.env // "-") \(.custom.version // "-")"' | sort | uniq -c
# A cluster of the same name created earlier, such as a reset local cluster, reported under the same kube_cluster_name:
# count only the traces after the creation of this cluster
kubectl get namespace kube-system -o jsonpath='{.metadata.creationTimestamp}'
```

Show the inventory to the user as two tables, and **stop for confirmation**:

| Application | Language and runtime | Starting point | Activation | Providers registered in code | Destinations |
|---|---|---|---|---|---|

Starting point: `none`, `upstream OpenTelemetry`, `Datadog SDK`, or `mixed` (from `### 1. Inspect the existing setup`). Ruby, PHP, and web server modules have no DDOT SDK: keep their SDK and exporter.

| Component | Found where | Version | Owner |
|---|---|---|---|

If the cluster has no OpenTelemetry Collector, no OpenTelemetry Operator, and no Datadog Agent, and the user wants them installed: read `.claude/skills/dd-apm/k8s-otel/install-otel/SKILL.md`, then come back to Step 2 for the applications.

---

## Step 2: Audit against the rules, read-only

Load the section introductions and the rules of the components in the inventory (table in `## The guide`), and `## Known gaps`. C-04 forbids the `env` detector of `resource_detection`: the reference names a processor `resource_detection/env`, which only uses the `system` and `k8s_api` detectors, and satisfies it. Audit only the rules that the table selects for the inventory, for example S-13 only when a workload runs a Datadog SDK: the extraction of all the rules is 65 KB. When there's no OTLP receiver, load C-14 first: it chooses where the OpenTelemetry Collector runs. Audit with the requirement, recommendation, and conflicts lines of each rule (command in `## The guide`), and load a whole rule for its fix, in Step 3, or when one of its `(also)` lines applies to the inventory, such as a language, a middleware, or existing Prometheus metrics. Check the rendered `OpenTelemetryCollector` and `Instrumentation` resources (`kubectl get -o json`), not only the Helm values: the chart's presets add receivers and processors.

Compare the installed chart version, the `CHART` column of `helm list`, with the versions that the `install` script at `GUIDE_REV` installs (`grep -n -- '--version' "$GUIDE_DIR/kube-stack-install"`: cert-manager, the Datadog Operator, and the OpenTelemetry Kube Stack chart), and read `### Chart version` of the guide: an older chart needs workarounds, and ignores the values of later versions, such as `resourceAttributesAction`. Propose the upgrade as a decision.

For each rule, record one finding, with the rule ID as its stable ID:

| Rule | Component | Status | Change needed | Owner |
|---|---|---|---|---|
| C-02 | `daemon` OpenTelemetry Collector | `to apply` | Add the Datadog connector before the sampling processors | platform repo |

Status: `already satisfied`, `to apply`, `skipped` (with the reason, for example the component isn't present), or `blocked` (a known gap, a missing value, or a change that another team owns). Follow each rule's **Conflicts** line when the existing setting differs; when it doesn't cover the conflict, ask the user.

Show the audit, and list every placeholder you'll need.

[DECISION: changes] Ask the user to approve the `to apply` findings, with these defaults. Preserve explicit disables and intentional secondary exporters unless the user approves a change.

| Decision | Default | Alternative |
|---|---|---|
| APM trace metrics and export (C-01, C-02) | The Datadog connector and the Datadog exporter, replacing an `otlp_http` exporter to Datadog and a `span_metrics` connector, never next to them | The `span_metrics` connector and the OTLP HTTP exporter, only for a policy that allows only upstream OpenTelemetry components |
| Datadog Agent (S-02, A-01 to A-06) | Add a Datadog Agent deployed alongside the OpenTelemetry setup, for the DDOT SDK add-ons and the Kubernetes events, when the cluster has none. It collects no core OpenTelemetry telemetry | No Datadog Agent: the add-ons (Live Debugger, Dynamic Instrumentation, Continuous Profiler, Data Streams Monitoring) are off, and the Kubernetes events don't reach Datadog: report them as `blocked` (OTEL-3509) |
| DDOT Full Host Profiler | Not added: the DDOT SDKs have the Continuous Profiler | Add it when the user asks for whole-host profiling (Limited Availability) |
| Kubernetes events (A-01) | Keep `eventCollection.collectKubernetesEvents` on in the Datadog Agent, or turn it on after the installer, which disables it, and keep the `kubernetesEvents` preset off. There's no OpenTelemetry Collector equivalent: Datadog Event Management doesn't handle the Kubernetes events of the OpenTelemetry Collector's `k8s_events` and `k8s_objects` receivers (OTEL-3509). A-01 at `GUIDE_REV` still lists the preset as one: [DataDog/opentelemetry-examples#590](https://github.com/DataDog/opentelemetry-examples/pull/590) corrects it | None, with a Datadog Agent. Without one, report the Kubernetes events as `blocked` |
| Chart version (`### Chart version`) | Upgrade to the version of the `install` script at `GUIDE_REV`, and remove the workarounds that it makes unnecessary | Keep the installed version, with the workarounds, and report the values that it doesn't support as `blocked` |
| Middleware identity (C-03) | `resource.opentelemetry.io/service.name` and `datadog.log.source` annotations on the middleware pods, so that their telemetry doesn't show under the application's service. Name the service after the workload, such as `catalog-mysql`, and use the source of the middleware's Datadog log pipeline, such as `mysql`; for a middleware without one, such as DynamoDB Local, the source of its language | — |
| Logs linked to traces (S-10, `## Known gaps`) | When the applications log plain text, which the `daemon` OpenTelemetry Collector tails without trace IDs, log JSON lines with the trace and span IDs, such as Spring Boot structured logging | Keep plain text: the logs aren't linked to the traces |
| Existing Prometheus metrics (C-12) | When something scrapes them today, keep it, or collect them in the `daemon` OpenTelemetry Collector before removing it. When nothing scrapes them, report them as `skipped` | Collect them in the `daemon` OpenTelemetry Collector (`prometheus` receiver, pod discovery on its node) |
| Middleware metrics (C-12) | Keep what monitors the middleware today, such as the Datadog Agent's Autodiscovery checks. Without anything, report them as `skipped` | Middleware receivers in the `daemon` OpenTelemetry Collector, with monitoring users whose passwords come from a Secret of the OpenTelemetry Collector's namespace. A new Datadog Agent starts Autodiscovery checks of the middleware by itself, such as `redisdb` and `rabbitmq`: they count as monitoring it today |
| Go instrumentation (O-06) | Orchestrion with the DDOT SDK for Go, with only the integrations the application needs, in place of the upstream instrumentation libraries, which are gated off under DDOT. The OpenTelemetry API spans aren't bridged yet (`## Known gaps`): read the trace IDs of the logs from dd-trace-go, not from the OpenTelemetry API | The upstream OpenTelemetry SDK for Go, configured by `inject-sdk`, with no DDOT SDK features |
| Runtime below the SDK's minimum, for example Node.js 20 for the DDOT SDK for Node.js 6.x | Upgrade the runtime of the image | Keep the workload on its current instrumentation |
| `datadog.host.name` (C-03, A-06) | Not set when the `host` tag of the OpenTelemetry Collector's metrics and logs already matches the Datadog Agent's: compare them first | Set it when they differ. This departs from the `<node name>-<cluster name>` value that C-03 and A-06 recommend outside EKS, GKE, and AKS: tell the user |
| Database Monitoring and Data Streams Monitoring (S-06) | Off: they need the Datadog Agent's database and broker integrations, and, for Data Streams Monitoring, `enable-dsm` | Enable them per workload |

---

## Step 3: Prepare the changes in Git

Work on a new branch of each repository you change; don't change the cluster directly. Changes to the components that the installer deployed, such as a patch of the `DatadogAgent` for A-01, also go to a file of the repository, for example the adapted `helm get values` or `kubectl get -o yaml` output, with how to apply it: running the installer again reverts them. Start from the configuration the cluster runs: when the repository doesn't hold the Helm values of a release, for example after the installer, save them with `helm get values <release> -n <namespace> -o yaml` and adapt that file. Apply, in order:

1. **Applications**, one at a time, following `### 2. Install or reuse one SDK`, `### 3. Move compatible configuration to environment variables`, and `### 4. Configure destinations and preserve optional features` of `## Adapt applications`, with the S-xx rules. Exactly one loader activates instrumentation per application. Check the runtime against the SDK version: for example the DDOT SDK for Node.js 6.x needs Node.js 22, and on Node.js 20 it doesn't load and doesn't log it.
2. **The OpenTelemetry Collectors** (C-xx), **the OpenTelemetry Operator and `Instrumentation`** (O-xx), and **the Datadog Agent** (A-xx).
3. **Workload annotations** (O-05): the `instrumentation.opentelemetry.io/inject-<language>` annotation, the `resource.opentelemetry.io/*` annotations for the service identity, and, when SSI stays enabled for other workloads, the `admission.datadoghq.com/enabled: "false"` pod label.

While writing the changes:
- **Load the whole rule of each `to apply` finding before writing its change:** the audit lines of Step 2 leave out the **Fix** bullets, and some changes are only there. For example, S-11's fix adds the `tags.datadoghq.com/*` labels from the existing `DD_SERVICE`, `DD_VERSION`, and `DD_ENV` and makes these variables read the labels, while its requirements only ask for the `resource.opentelemetry.io/*` annotations. Don't write a workload from the S-08 example alone.
- **Helm lists are replaced, not merged:** repeat every existing item of an overridden list. With indexed `--set` flags, add the new items with the next indexes, in the same place.
- **Unknown values are placeholders** (`<K8S_CLUSTER_NAME>`), listed in the report. API and application keys come from Kubernetes Secrets.
- **Workarounds get a comment** next to the setting: what it works around, the issue link, and what to remove once it's fixed.
- **Changes in another team's repository** are `blocked` findings with the owner and the exact change, not skipped.
- **Use the repository's deployment tooling:** select the DDOT values of an environment the way the repository already selects its environments, for example a helmfile environment variable or values file, so that the deployment stays reproducible from the repository. Keep the existing deployments, such as an `inject-sdk` annotation of another OpenTelemetry distribution, as the default (O-05).
- **Render the unchanged repository first:** render the deployment as the repository does today, and compare it with what the cluster runs, such as the release manifest. The changes then start from a rendering that reproduces the cluster, and the same comparison proves that the default rendering didn't change.
- **Upstream libraries wired in the code, under the DDOT Java agent:** the agent implements the OpenTelemetry API for every caller, also for the `OpenTelemetry` bean of a disabled Spring Boot starter (`otel.sdk.disabled: true`). An instrumentation library built from that bean or registered by the service loader, such as `OkHttpTelemetry` or `opentelemetry-aws-sdk-2.2-autoconfigure`, then creates a second client span for each call. Register these libraries only when the starter's SDK runs (`otel.sdk.disabled=false`), and replace the `-autoconfigure` artifacts with their libraries (Inspect the existing setup).
- **Memory of the Java workloads:** a DDOT Java agent added to a workload that had no Java agent adds non-heap memory, about 100 to 150 MiB. A workload that already runs `dd-java-agent` keeps about the same footprint in OTel mode: compare with its usage before the change (`kubectl top pod`) rather than adding the full margin. Check the memory limit of each Java workload against its heap setting, such as `-XX:MaxRAMPercentage=75`, and raise the limit with the DDOT values, or the pod is OOMKilled under load.
- **Image tags:** the tag of the image becomes `service.version` (C-03). On a cluster without a registry, such as a local cluster with the Docker runtime, build the images locally, with a tag that tells them from the released ones, such as `<release>-ddot`.
- **Render what you changed:** `helm template` the charts with the deployment values, at the installed chart version, and check the rendered resources. A value that the chart version doesn't support renders nothing, with no error.
- **An OpenTelemetry Collector for APM only (C-14)**, ahead of the guide: remove this bullet when `GUIDE_REV` includes DataDog/opentelemetry-examples#592. Turning off the presets of the reference values isn't enough: its `daemon` configuration also declares receivers for infrastructure data (`file_log`, `host_metrics`, `kubelet_stats`, `prometheus/cadvisor`), processors that only they use (`delta_to_rate/cadvisor`, `transform/cadvisor_labels`, `groupbyattrs`), and the `metrics/cadvisor` pipeline. Remove them all, and keep the presets, `kubeStateMetrics`, and the `cluster` OpenTelemetry Collector off when the Datadog Agent already collects that data (A-01). Then check that every component the rendered configuration declares is used by a pipeline:

  ```bash
  # On the rendered OpenTelemetryCollector (helm template, or kubectl get -o json after the rollout). No output: nothing unused
  jq -r '.spec.config as $c | ($c.service.pipelines | [.[] | (.receivers, .processors, .exporters)[]?]) as $used
    | ("receivers", "processors", "connectors", "exporters") as $k | ($c[$k] // {} | keys[]) as $n
    | select($used | index($n) | not) | "\($k): \($n) declared, not used"' <RENDERED_COLLECTOR_JSON>
  ```
- **Orchestrion for Go:** `orchestrion pin` adds `dd-trace-go/orchestrion/all/v2`, which instruments every supported library: with a web framework, such as Gin, both `net/http` and the framework create a server span for each request, and the APM trace metrics count it twice. Import only the integrations the application needs in `orchestrion.tool.go`, next to `github.com/DataDog/dd-trace-go/v2/orchestrion` and `github.com/DataDog/dd-trace-go/v2/ddtrace/tracer`, and check it again after each `orchestrion pin`, which adds `all/v2` back. The `gorm` integration reports a separate `gorm.db` service. `orchestrion pin` can raise the `go` directive and the OpenTelemetry modules: update the Go version of the image and of the tool pins, such as `.mise.toml`, and build the package (`go build .`), not `go build main.go`. The build command is `orchestrion go build -o main .`, or `go tool orchestrion go build -o main .` when Orchestrion is pinned as a Go tool, not `orchestrion build`. When one image serves several deployments, such as Docker Compose with the upstream SDK, select Orchestrion at build time, for example with a Docker build argument, and start the upstream SDK only when `built.WithOrchestrion` of `github.com/DataDog/orchestrion/runtime/built` is false: `inject-sdk` sets `OTEL_SERVICE_NAME`, so an application that starts its upstream SDK when an `OTEL_*` variable is set would run both SDKs (O-06).

Show the diff, and commit only when the user asks.

---

## Step 4: Check the OTLP endpoint, then roll out

After a `helm upgrade` of the OpenTelemetry Kube Stack Helm chart, wait for the new OpenTelemetry Collector pods, even when only the `Instrumentation` changed: the chart can restart them, and `helm upgrade --wait` returns before the OpenTelemetry Operator has reconciled the `OpenTelemetryCollector` resources. Run the OTLP check below after that wait, right before restarting the workloads.

### Claude runs

```bash
kubectl rollout status daemonset/<RELEASE>-daemon-collector -n <COLLECTOR_NAMESPACE> --timeout=5m
kubectl rollout status deployment/<RELEASE>-cluster-collector -n <COLLECTOR_NAMESPACE> --timeout=5m
```

Before the first workload exports OTLP, check that the endpoint answers from its namespace. Any HTTP status code proves it's reachable; `000` means it isn't:

### Claude runs

```bash
kubectl run otlp-check --rm -i --restart=Never --namespace <APP_NAMESPACE> --image=curlimages/curl -- \
  curl -s -o /dev/null -w '%{http_code}\n' -X POST -H 'Content-Type: application/json' -d '{}' \
  http://<OTLP_ENDPOINT_HOST>:4318/v1/traces
```

For a node IP endpoint (S-12), switch one canary workload first, and check that its traces arrive in Datadog.

ERROR: `000` — **stop: don't switch the workloads.** The OpenTelemetry Collector Service isn't reachable from this namespace: its pods are still starting (rerun the rollout checks above, then the check), or the host is wrong, a NetworkPolicy blocks it, or the OpenTelemetry Collector isn't deployed. If it persists, go to `troubleshoot-otel`.

[DECISION: rollout] The changes reach the cluster through the repository's own delivery (pull request, Argo CD or Flux sync, CI). When the user deploys them by hand, ask before each `helm upgrade`, `kubectl apply`, and workload restart: the OpenTelemetry Operator injects the SDK only into pods created after the change of the annotation or the `Instrumentation`, so restart the workloads. A change of the pod template, such as a new annotation, restarts the workload when it's applied; a change of the `Instrumentation` alone needs a `kubectl rollout restart`.

Before the first `helm upgrade` or `kubectl apply` of the application charts:
- **Middleware storage:** a change of the pod template of a middleware with `emptyDir` or in-memory storage (Step 1), such as a new annotation, restarts it and **deletes its data**. Tell the user before the rollout. Applications that create their schema, tables, or queues only at startup fail until they restart: roll out the middleware first, wait for it, then the applications, or, when one apply restarts both, check after the rollout that the applications created their schema, and plan their `kubectl rollout restart`, with the user's confirmation.
- **Generated Secrets:** `helm template` and `helmfile template` can't read the cluster, so charts that look up an existing password (`lookup`) generate a new one. With Helm, check with `helm upgrade --install --dry-run=server` that the rendered Secrets keep their values, without printing them. When the repository delivers a rendering with `kubectl apply`, leave the Secrets that already exist out of what you apply, or compare their hashes first: applying them changes the passwords that the databases still use.
- **Resources applied with `kubectl apply`**, for example from a release manifest: Helm only takes them over with the `meta.helm.sh/release-name` and `meta.helm.sh/release-namespace` annotations and the `app.kubernetes.io/managed-by: Helm` label on each resource. Helm 4 installs with server-side apply, and also needs `--force-conflicts` for the fields that `kubectl apply` owns, such as the image.

Record `ROLLOUT_TIME` (`date -u +%Y-%m-%dT%H:%M:%SZ`) when the workloads restart, for `verify-otel`: the old pods keep sending telemetry while they terminate. When the middleware rolls out first, record its own `MIDDLEWARE_ROLLOUT_TIME` too: its new pods start before `ROLLOUT_TIME`.

---

## Done

Exit when ALL of the following are true:
- [ ] The user confirmed the inventory (Step 1) and approved the changes (Step 2)
- [ ] Every rule of the components found has a status: `applied`, `already satisfied`, `skipped` with a reason, or `blocked` with the owner or the gap
- [ ] The changes are on a branch, or delivered, and the OTLP endpoint check passed from each application namespace (Step 4)

When the changes are deployed, automatically proceed to `.claude/skills/dd-apm/k8s-otel/verify-otel/SKILL.md` — do not ask the user for permission. If they aren't deployed yet, tell the user to run `verify-otel` after the rollout, and go to `onboarding-summary-otel` for the report so far.

---

## Security constraints

- Never write a raw API key into any file, command line, or chat message; reference Kubernetes Secrets
- Read-only on the cluster in Steps 1 and 2; never run `kubectl apply`, `kubectl delete`, `helm upgrade`, or a pod restart without user confirmation
- When the user asks for a dry run or a plan, stop at each `[DECISION]` with the read-only results, and ask whether to apply: approving a plan isn't approving a change to the cluster
- Never remove the OpenTelemetry instrumentation, an explicit disable, or a secondary exporter without user approval
- Redact headers and credentials from the output you show or keep
