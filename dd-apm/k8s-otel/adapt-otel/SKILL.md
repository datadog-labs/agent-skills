---
name: adapt-otel
description: Adapt an existing Kubernetes setup to DDOT (Datadog OpenTelemetry) - applications with no instrumentation, upstream OpenTelemetry SDKs, Datadog SDKs, or a mix, and existing OpenTelemetry Collectors, OpenTelemetry Operator, or Datadog Agent - by inventorying it read-only, auditing it against the rules of Datadog's guide for coding agents, and preparing the changes in Git. Keeps the OpenTelemetry instrumentation in place. Only use when the dd-apm router selected the OpenTelemetry on Kubernetes path.
metadata:
  version: "1.0.0"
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
GUIDE_REV=056893859ed52c1455fc89f94692f54f452f1843
GUIDE_BASE=https://raw.githubusercontent.com/DataDog/opentelemetry-examples/$GUIDE_REV/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot
GUIDE_DIR=$(mktemp -d)
for f in ADAPT-EXISTING-CONFIG.md values.yaml datadog-agent.yaml; do curl -fsSL -o "$GUIDE_DIR/$f" "$GUIDE_BASE/$f"; done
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
# The requirement, recommendation, and conflicts lines of rules, for the audit of Step 2: much smaller than whole rules
for id in C-01 C-02 C-03; do
  awk -v id="$id" '/^## /{p=0} /^### [A-Z]-[0-9][0-9]:/{p=(index($0,"### " id ":")==1)} p' "$G" \
    | awk '/^### /{print; next} /^- \*\*(Requirement|Recommendation|Conflicts)/{q=1} /^- \*\*/&&!/^- \*\*(Requirement|Recommendation|Conflicts)/{q=0} /^$/{q=0} q'
done
# The link targets that a section uses ([text][ref])
grep -E '^\[[^]]+\]: ' "$G"
```

Relative links resolve against `$GUIDE_BASE`: `values.yaml` and `datadog-agent.yaml` (downloaded above) are the reference configuration. Read image versions from them, never from prose.

| Section | Rules | Load when |
|---|---|---|
| `## Instructions for coding agents` | — | Always, Step 1 |
| `## Adapt applications` | — | Always, for each application |
| `## OpenTelemetry Collector rules` | C-01 to C-14 | An OpenTelemetry Collector exists, or one is added (C-14) |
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

An error that a resource type doesn't exist means its operator isn't installed. When the `opentelemetry-kube-stack-install-options` ConfigMap exists, the installer deployed the setup: record its `DD_INSTALL_FLOW`. An installer release can deploy older values than the guide's reference at `GUIDE_REV`: compare `helm get values` with `values.yaml` in Step 2, for example the `env` of each language section of `instrumentation`. The installer refuses to switch an installation from `upstream` to `ddot`, so the change is a change of the Helm values, not a new run of the installer (Step 3). When `CLUSTER_ACCESS` is `no`, ask the user how the Datadog Agent is installed and its version, whether an OpenTelemetry Collector or the OpenTelemetry Operator exists, and who owns each; until they answer, the rules that depend on them are `blocked`.

For the applications that already report to Datadog APM, record the `service`, `env`, and `version` in effect (S-11):

```bash
pup apm services list --env <ENV> --from 1d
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

Load the section introductions and the rules of the components in the inventory (table in `## The guide`), and `## Known gaps`. When there's no OTLP receiver, load C-14 first: it chooses where the OpenTelemetry Collector runs. Audit with the requirement, recommendation, and conflicts lines of each rule (command in `## The guide`), and load a whole rule only for its fix, in Step 3. Check the rendered `OpenTelemetryCollector` and `Instrumentation` resources (`kubectl get -o json`), not only the Helm values: the chart's presets add receivers and processors.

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
| Datadog Agent (S-02, A-01 to A-06) | Add a Datadog Agent deployed alongside the OpenTelemetry setup, only for the DDOT SDK add-ons, when the cluster has none. It collects no core OpenTelemetry telemetry | No Datadog Agent: the add-ons (Live Debugger, Dynamic Instrumentation, Continuous Profiler, Data Streams Monitoring) are off |
| DDOT Full Host Profiler | Not added: the DDOT SDKs have the Continuous Profiler | Add it when the user asks for whole-host profiling (Limited Availability) |
| Kubernetes events (A-01) | Keep them in the Datadog Agent when no OpenTelemetry Collector collects them | The `kubernetesEvents` preset of the `cluster` OpenTelemetry Collector |

---

## Step 3: Prepare the changes in Git

Work on a new branch of each repository you change; don't change the cluster directly. Start from the configuration the cluster runs: when the repository doesn't hold the Helm values of a release, for example after the installer, save them with `helm get values <release> -n <namespace> -o yaml` and adapt that file. Apply, in order:

1. **Applications**, one at a time, following `### 2. Install or reuse one SDK`, `### 3. Move compatible configuration to environment variables`, and `### 4. Configure destinations and preserve optional features` of `## Adapt applications`, with the S-xx rules. Exactly one loader activates instrumentation per application. Check the runtime against the SDK version: for example the DDOT SDK for Node.js 6.x needs Node.js 22, and on Node.js 20 it doesn't load and doesn't log it.
2. **The OpenTelemetry Collectors** (C-xx), **the OpenTelemetry Operator and `Instrumentation`** (O-xx), and **the Datadog Agent** (A-xx).
3. **Workload annotations** (O-05): the `instrumentation.opentelemetry.io/inject-<language>` annotation, the `resource.opentelemetry.io/*` annotations for the service identity, and, when SSI stays enabled for other workloads, the `admission.datadoghq.com/enabled: "false"` pod label.

While writing the changes:
- **Helm lists are replaced, not merged:** repeat every existing item of an overridden list. With indexed `--set` flags, add the new items with the next indexes, in the same place.
- **Unknown values are placeholders** (`<K8S_CLUSTER_NAME>`), listed in the report. API and application keys come from Kubernetes Secrets.
- **Workarounds get a comment** next to the setting: what it works around, the issue link, and what to remove once it's fixed.
- **Changes in another team's repository** are `blocked` findings with the owner and the exact change, not skipped.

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

Record `ROLLOUT_TIME` (`date -u +%Y-%m-%dT%H:%M:%SZ`) when the workloads restart, for `verify-otel`: the old pods keep sending telemetry while they terminate.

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
- Never remove the OpenTelemetry instrumentation, an explicit disable, or a secondary exporter without user approval
- Redact headers and credentials from the output you show or keep
