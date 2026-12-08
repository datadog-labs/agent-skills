---
name: verify-otel
description: Verify DDOT (Datadog OpenTelemetry) end-to-end on Kubernetes after install-otel or adapt-otel - one active DDOT SDK or OpenTelemetry SDK per pod, its effective configuration, receipt of each signal by the OpenTelemetry Collector and in Datadog, and no duplicates. Only use after adapt-otel changes are deployed.
metadata:
  version: "1.0.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,apm,kubernetes,opentelemetry,otel,ddot,verification
  alwaysApply: "false"
  tools: kubectl,curl,pup
---

# Verify DDOT on Kubernetes with OpenTelemetry

> **Before doing anything else:** Fully resolve all variables in `## Context to resolve before acting`. Do not begin Step 1 until every variable has a concrete value.

> **Silent failure risk:** a trace in Datadog doesn't prove that metrics and logs arrive, and a healthy OpenTelemetry Collector receiver doesn't prove that it received this workload's data. Verify each enabled signal on its own. A `blocked` or `untested` signal is not a pass.

## Triggers

Invoke this skill when:
- `adapt-otel` finished and its changes are deployed
- The user asks whether OpenTelemetry, DDOT, or the OpenTelemetry Operator injection works

Do NOT invoke this skill if:
- The changes aren't deployed yet — deploy them first
- The workloads use SSI — use `k8s-ssi/verify-ssi`

---

## The guide

The checks follow `## Verify and report` of Datadog's guide for coding agents, at the revision `adapt-otel` used:

### Claude runs

```bash
GUIDE_REV=056893859ed52c1455fc89f94692f54f452f1843
G=$(mktemp -d)/guide.md
curl -fsSL -o "$G" https://raw.githubusercontent.com/DataDog/opentelemetry-examples/$GUIDE_REV/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md
awk -v h="## Verify and report" '/^## /{p=($0==h)} p' "$G"
```

---

## Prerequisites

- [ ] `adapt-otel` is complete, and its changes are deployed
- [ ] The instrumented pods were created after the changes (the OpenTelemetry Operator injects only into new pods)

### Claude runs

```bash
pup --version && pup auth status --site <DD_SITE>
```

ERROR: `pup` not found — `brew tap datadog-labs/pack && brew install datadog-labs/pack/pup`.
ERROR: not authenticated — `pup auth login --site <DD_SITE>` (opens a browser tab for OAuth). Without a browser, use an application key: `export DD_APP_KEY=<your-app-key>`, set by the user in their shell.

---

## Context to resolve before acting

| Variable | How to resolve |
|---|---|
| `APP_NAMESPACE`, `APP_LABEL` | The namespace and the `app` label of each workload `adapt-otel` changed |
| `SERVICE_NAME` | `OTEL_SERVICE_NAME`, or the `resource.opentelemetry.io/service.name` pod annotation |
| `ENV` | `deployment.environment.name`: `OTEL_RESOURCE_ATTRIBUTES`, the `resource.opentelemetry.io/deployment.environment.name` annotation, or the OpenTelemetry Collector configuration (C-11) |
| `COLLECTOR_NAMESPACE` | The namespace of the `daemon` OpenTelemetry Collector, `opentelemetry-operator-system` with the installer |
| `SIGNALS` | The signals enabled for each workload in `adapt-otel` (traces, metrics, logs, runtime metrics) |
| `DD_SITE` | From `adapt-otel` |

---

## Step 1: One SDK is active, with the intended configuration

### Claude runs

```bash
POD=$(kubectl get pod -l app=<APP_LABEL> -n <APP_NAMESPACE> --sort-by=.metadata.creationTimestamp -o jsonpath='{.items[-1:].metadata.name}')
# Init containers: opentelemetry-auto-instrumentation-<language> with OpenTelemetry Operator injection; no datadog-lib-* (SSI)
kubectl get pod "$POD" -n <APP_NAMESPACE> -o jsonpath='{.spec.initContainers[*].name}{"\n"}{.spec.initContainers[*].image}{"\n"}'
# Effective environment. It can contain credentials: show only the variable names and non-secret values
kubectl get pod "$POD" -n <APP_NAMESPACE> -o yaml | grep -E '^\s+- name: (OTEL_|DD_)' -A1 | grep -vE 'KEY|TOKEN|HEADERS'
# DDOT SDK startup line
kubectl logs "$POD" -n <APP_NAMESPACE> | grep -m1 'DATADOG TRACER CONFIGURATION'
```

Check:
- the DDOT SDK image or package is the intended one, and exactly one loader is active (no `datadog-lib-*` init container next to `opentelemetry-auto-instrumentation-*`)
- the activation variables of the DDOT SDK are set (rule S-01), with `OTEL_SERVICE_NAME`, the resource attributes, and the OTLP endpoint
- the startup line shows the OTLP export and the service identity

ERROR: no injection init container — the pod predates the annotation, or the annotation doesn't name the right `Instrumentation`. Restart the workload (with user confirmation) and recheck, then `troubleshoot-otel`.
ERROR: both `datadog-lib-*` and `opentelemetry-auto-instrumentation-*` — SSI also instruments the pod: add the `admission.datadoghq.com/enabled: "false"` pod label (A-04, O-05).
ERROR: no startup line — with the DDOT SDK for Node.js, check the runtime version (Node.js 22 for 6.x); set `DD_TRACE_DEBUG=true` on one pod to see why it didn't load.

---

## Step 2: Generate identifiable traffic

### Claude runs

```bash
kubectl port-forward deployment/<DEPLOYMENT_NAME> 8099:<APP_PORT> -n <APP_NAMESPACE> &
sleep 2 && for i in $(seq 1 20); do curl -s -o /dev/null http://localhost:8099/<PATH>; done
sleep 60 && kill %1 2>/dev/null
```

---

## Step 3: The OpenTelemetry Collector receives each signal

### Claude runs

```bash
kubectl get pods -n <COLLECTOR_NAMESPACE>
kubectl logs -n <COLLECTOR_NAMESPACE> -l app.kubernetes.io/component=opentelemetry-collector --tail=200 | grep -iE 'error|refused|dropped' | head -20
```

Then in Datadog, the **OpenTelemetry Collector** dashboard shows accepted and sent telemetry with no refused or failed data. For data of this workload specifically, add a `debug` exporter temporarily to the pipeline only with user approval, and remove it after the check.

ERROR: export errors in the OpenTelemetry Collector logs — go to `troubleshoot-otel`.

---

## Step 4: Datadog receives each signal

### Claude runs

```bash
# Traces: the service, and its spans
DD_SITE=<DD_SITE> pup apm services list --env <ENV> --from 15m
DD_SITE=<DD_SITE> pup traces search --query "service:<SERVICE_NAME> env:<ENV>" --from 15m --limit 5
# Logs: with trace correlation (dd.trace_id or trace_id on the log)
DD_SITE=<DD_SITE> pup logs search --query "service:<SERVICE_NAME> env:<ENV>" --from 15m --limit 5
# Metrics: a metric the application emits, or a runtime metric when enabled (S-07)
DD_SITE=<DD_SITE> pup metrics query --query "avg:<METRIC_NAME>{service:<SERVICE_NAME>,env:<ENV>}" --from 15m
```

Check `service`, `env`, and `version` on each signal, and the OpenTelemetry semantic convention attributes on the spans (for example `http.response.status_code`, not `http.status_code`). For runtime metrics, record whether they traveled over OTLP or DogStatsD.

ERROR: the service is missing — wait a few minutes and send traffic again; then `troubleshoot-otel`.
ERROR: traces arrive but not metrics or logs — check that signal's exporter and protocol (S-03), then `troubleshoot-otel`.

---

## Step 5: No duplicates

- One trace tree per request: group the spans of the service by `operation_name` and `@otel.library.name` in Datadog. As many `http.client.request` spans as `okhttp.request` spans in a Java service means an upstream OpenTelemetry library and the DDOT SDK both instrument OkHttp.
- One copy of each log line (S-10): not both OTLP logs and the Datadog Agent tailing the same pod logs.
- No metric series reported by both the OpenTelemetry Collectors and the Datadog Agent (A-01).

### Claude runs

```bash
DD_SITE=<DD_SITE> pup traces search --query "service:<SERVICE_NAME> env:<ENV>" --from 15m --limit 50
```

---

## Step 6: Platform data

### Claude runs

```bash
DD_SITE=<DD_SITE> pup fleet agents list
```

Fleet Automation lists the Datadog Agents and the OpenTelemetry Collectors under the Kubernetes cluster name, when they're part of the setup. A setup with no Datadog Agent is valid.

---

## Done

Exit when, for each workload, ALL of the following are recorded:
- [ ] Step 1: one active SDK, the intended configuration, and the startup line
- [ ] Steps 3 and 4: each enabled signal received by the OpenTelemetry Collector and in Datadog, with `service`, `env`, and `version`, or marked `failed`, `blocked`, or `untested` with the reason
- [ ] Step 5: no duplicate spans, log lines, or metric series

If any check fails, go to `.claude/skills/dd-apm/k8s-otel/troubleshoot-otel/SKILL.md`.

When all checks are recorded, automatically proceed to `.claude/skills/dd-apm/k8s-otel/onboarding-summary-otel/SKILL.md` — do not ask the user for permission.

---

## Security constraints

- Never write a raw API key into any file or chat message
- Redact headers and credentials from the environment and logs you show
- Never run `kubectl delete`, restart a workload, or change a pipeline without user confirmation
