---
name: dd-optimization-recommendations
description: Gives a short preview of the optimizations Datadog already finds for the user's org, in two sections, with links to the Datadog pages that hold the full lists. Cost Optimizations covers the top open Cloud Cost Management recommendations (AWS, Azure, Google Cloud, Anthropic, OpenAI, Cursor), totaled per provider and recommendation type, and unresolved cost anomalies from the last seven days. Infrastructure Optimizations covers Kubernetes Autoscaling savings estimates plus GPU Monitoring's ineffective GPU pods, idle GPU hours per cluster, and faulty or degraded GPUs from Fleet Health. Read-only, reads through the user's pup session. Use when the user asks how to cut costs, what to optimize, what Datadog recommends for their cloud or AI spend, whether costs spiked unexpectedly, which Kubernetes workloads are overprovisioned, or which GPU workloads are wasting GPUs. Not for setting up Cloud Cost Management, GPU Monitoring, or a cost integration.
metadata:
  version: "0.1.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,cost,ccm,anomalies,kubernetes,autoscaling,gpu,recommendations,optimization
  alwaysApply: "false"
  tools: pup, python3
---

# Datadog optimization recommendations

Give the user a short preview of the optimizations Datadog's products already find for
their org: the top few items from each, with a link to the product page that has the full
list. It is a sneak peek, not an export: every list stops at 10 items at most. In two
sections:

- **Cost Optimizations**: the top **open** Cloud Cost Management recommendations (not
  dismissed, in progress or completed) for each provider. Datadog generates them daily for each source the org
  sends cost data from and totals the savings per provider and recommendation type across all
  resources. Each line is one recommendation and its estimated savings.
- **Cost Anomalies**: Cloud Cost Management's unresolved cost anomalies (not marked
  expected or otherwise resolved) from the last seven days: how many there are and how far
  they ran above expected cost, then the biggest ones by provider and the service or tag
  they were found on, with the days they covered. Left out when there are none.
- **Infrastructure Optimizations**, under **Kubernetes**, **Workload Autoscaling**: Datadog
  Kubernetes Autoscaling's summary for the org: how many Kubernetes workloads it can
  autoscale, out of all of them, and the monthly savings it estimates from rightsizing them.
  Under it, the workloads with the most estimated savings (cluster/namespace/name), each
  with its savings and the CPU and memory it uses out of what it requests. The user turns
  autoscaling on from the Kubernetes Autoscaling page it links to. Left out when the org
  has no workloads to autoscale.
- **Infrastructure Optimizations**, under **GPU**: where GPUs are wasted, from GPU
  Monitoring.
  - **Ineffective Pods**: GPU Monitoring's "Ineffective Pods" card, step for step: running
    pods that request GPUs through Kubernetes and whose GPU streaming multiprocessors were
    busy more than 1% but less than 50% of the time (`gpu.sm_active`, averaged per pod over
    the last 15 minutes). The card checks only the 100 newest pods; this checks all of them,
    so the list can be longer than the card's count. Pods without a Kubernetes GPU request
    are never listed, as on the card. Pods are ordered by wasted GPU capacity (the unused
    share of each GPU times the GPUs requested), so a pod holding 8 GPUs at 25% comes before
    one holding a single GPU at 5%; pods with more than one GPU show the count. The section heading carries one fix that applies to all
    of them, since they share the same problem.
  - **Idle GPU Hours**: how many GPU hours sat idle in the last 24 hours, out of the total,
    overall and per cluster, biggest idle first. GPU time not tagged with a cluster counts in
    the overall total but is not listed. This is GPU Monitoring's "Idle GPU
    Breakdown", from its `gpu_monitoring.idle_minutes` and `gpu_monitoring.total_minutes`
    metrics. Each cluster also gets a suggestion, from its hourly GPUs provisioned and busy (each
    hour's busy GPUs compared with that same hour's GPUs, so resizing does not skew it):
    - **scale down** when even its busiest hour used 50% or less of its GPUs, to the peak
      busy GPUs plus 20% headroom;
    - **at capacity** when its busiest hour used 95% or more and it was idle 10% or less;
      add GPUs only if workloads are queuing, which GPU metrics cannot see;
    - **autoscale** when it was idle 30% or more but busy at peak, so scaling down would
      hurt the peak;
    - **no change** otherwise. These well-utilized clusters are left out of the list but
      still count in the idle-hours total.
  - **GPU Health**: GPU Monitoring's Fleet Health, per cluster: faulty and degraded GPUs,
    the ones to drain and repair. Missing, unknown and departed hosts are left out, since
    they only say a host stopped reporting. When an org doesn't have Fleet Health, this
    part is left out.

`scripts/optimization_recommendations.py` makes every API call and does all the
formatting, so do not query the API or reshape the data yourself. It only reads: it never
changes a recommendation, a workload, or any other Datadog setting.

## Phase 0: Preflight

**`pup` and the org.** The script reads through the user's pup session:

```bash
pup auth status
```

- `authenticated: true` → note the reported `site`, and continue.
- `authenticated: false` → pup reports the session for `DD_SITE` (default
  `datadoghq.com`) or a named `--org` session. Ask which site or org they use — with
  `AskUserQuestion`, one option per common site, the org session name typed into the
  question's built-in **Other** choice — and re-run
  with `DD_SITE=<site>` or `--org <name>`. Still `false` → ask them to run
  `pup auth login` (it needs a browser), then continue.

**Python.** Confirm `python3` is on `PATH` (`command -v python3`).

**Permissions.** Cost recommendations and cost anomalies need **Cloud Cost Management
Read** (`cloud_cost_management_read`), GPU metrics need **Metrics Read** (`metrics_read`), and
GPU Health and Kubernetes Autoscaling need **Hosts Read** (`hosts_read`). A missing cost
or metrics permission shows up as a 403; relay it and stop. Without Hosts Read, those two
parts are just left out, as they are for an org that doesn't use them.

## Phase 1: Fetch and report

Run the script. Add `--org <name>` if Phase 0 needed a named session, and prefix
`DD_SITE=<site>` if it needed a site:

```bash
python3 -I -B <skill>/scripts/optimization_recommendations.py all
```

- Replace `<skill>` with this skill's directory.
- Use `cost` (recommendations and anomalies) or `infrastructure` instead of `all` when the
  user asks about only one of them.
- `--top <n>` sets how many items to show per provider, in the anomaly list, per GPU pod
  list, per list of clusters and in the Kubernetes workload list: 1 to 10, default 5.
  There is no way to list everything; a longer list ends with an "and N more" line, and the
  link after it opens the full list in Datadog. If the user wants all of them, send them to
  that link.
- `--json` prints the extracted data instead of Markdown, if you need the raw numbers.

The script prints ready-to-show Markdown: a **Cost Optimizations** section with one
heading per provider, a **Cost Anomalies** section, and an **Infrastructure Optimizations** section with a
**Kubernetes** and a **GPU** heading, each ending with a link to Datadog. A section or part with nothing to act on is
left out. Say nothing about one that is missing: do not point out that it is absent, or
guess why.

Show it to the user as it is, with no caveats or notes before or after it: do not reword
the recommendations, pod or cluster lines, recompute the amounts, or add detail of your
own. Keep the links in the answer; they are where the user acts on each item. If the user
asks, the monthly cost figure is Datadog's daily savings estimate times 30, the GPU scaling
suggestions come from the last 24 hours only, and the links open whichever org the user's
browser is logged into on the pup session's site.

### When nothing comes back

These are real answers, not errors. Tell the user what they usually mean, and do not guess
which:

- **"No cost recommendations found."** The org does not send cost data to Cloud Cost
  Management yet, the prerequisites for recommendations are missing (see
  <https://docs.datadoghq.com/cloud_cost_management/recommendations/>), or the data is new:
  recommendations run daily, so a just-connected source can take a day or more.
- **"No unresolved cost anomalies."** Cloud Cost Management found no unexpected cost
  changes in the last seven days that are still open, or the org doesn't send it cost
  data yet.
- **"No Kubernetes workloads to autoscale."** The org has no Kubernetes workloads that
  Datadog Kubernetes Autoscaling can scale, usually because no Datadog Agent runs in its
  Kubernetes clusters. See <https://docs.datadoghq.com/containers/autoscaling/>.
- **"No GPUs reporting to GPU Monitoring."** No Datadog Agent with GPU Monitoring is
  running on a GPU node. See <https://docs.datadoghq.com/gpu_monitoring/setup/>.
- **"No GPU optimizations found."** GPUs report to GPU Monitoring, but no running GPU pod
  is ineffective, no cluster needs resizing, and no GPU is faulty or degraded.

With `all`, these lines appear only when neither section has anything to show. When
only one section is printed, present just that one.

### Errors

The script exits `1` and prints a one-line `error:` message: no pup, a rejected session
(401), a missing permission (403), the cost recommendations summary not being available on
this Datadog site (404), or another API failure. Relay the message, and fix the pup session
or permission before retrying. Do not retry silently. On a 404, send the user to **Cloud
Cost Management → Recommendations** in Datadog instead.
