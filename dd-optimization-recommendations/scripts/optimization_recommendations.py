#!/usr/bin/env python3
"""Fetch Datadog optimization recommendations and print them as a short summary.

Subcommands (one per optimization kind; more kinds can be added later):

- `cost`  Cloud Cost Management recommendations. Datadog groups the org's
          open recommendations by provider and recommendation type server-side
          (POST /api/ui/cost/recommendations/aggregate-buckets through
          `pup api`), so the totals cover every resource. The script prints a
          "Cost Optimizations" section with one part per provider (AWS, Azure,
          Google Cloud, Anthropic, OpenAI, Cursor, ...), each listing its
          recommendations and their estimated savings, then a link to them in
          Datadog.
          Then a "Cost Anomalies" section: the org's unresolved Cloud Cost
          Management anomalies over the last seven days, biggest first
          (public GET /api/v2/cost/anomalies).
- `infrastructure`  Kubernetes and GPU optimizations, in an "Infrastructure
          Optimizations" section. Under a "Kubernetes" heading, "Workload
          Autoscaling": how many workloads Datadog Kubernetes Autoscaling can
          scale and their estimated monthly savings (the summary of
          GET /api/ui/orchestration/autoscaling/workloads/eligible). Then GPU
          optimizations from GPU Monitoring metrics (public
          /api/v1/query), under a "GPU" heading in an "Infrastructure
          Optimizations" section: "Ineffective Pods" (running pods whose GPU SM
          activity is between 1% and 50% over the last 15 minutes, GPU
          Monitoring's "Ineffective Pods" rule) and "Idle GPU Hours" (idle and
          total GPU hours over the last 24 hours, per cluster, from GPU
          Monitoring's idle-minutes metrics), and "GPU Health" (Fleet Health's
          faulty and degraded GPUs per cluster, from GPU Monitoring's hardware
          topology read API).
- `all`   Both sections, cost first.

Every call is a read through the user's own pup session; nothing is written.

Exit codes: 0 success (including "no recommendations"), 1 error.
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import shutil
import subprocess
import sys
import time
import urllib.parse
from typing import Any

# Datadog's UI aggregation for cost recommendations. It is not part of the
# public API, but it is the only route that groups server-side; the public
# list (/api/v2/cost/recommendations) has no group-by.
AGGREGATE_PATH = "/api/ui/cost/recommendations/aggregate-buckets"
PROVIDER_FIELD = "@cloud_provider"
TYPE_FIELD = "@recommendation_type"
# Only recommendations still to act on: not dismissed, in progress or completed.
VIEW = "open"
# Label for recommendations without a provider.
OTHER_PROVIDER = "Other"
DAYS_PER_MONTH = 30
# Display labels for `@cloud_provider` values; any other value is shown as-is.
PROVIDER_LABELS = {
    "aws": "AWS",
    "azure": "Azure",
    "gcp": "Google Cloud",
    "Oracle": "Oracle Cloud",
}
RECOMMENDATIONS_PAGE = "/cost/optimize/recommendations"
# Cloud Cost Management's anomalies: by default the latest stable seven days,
# biggest anomalous cost first. Only unresolved ones, with some actual cost, as on
# the Anomalies page's active list.
ANOMALIES_PATH = "/api/v2/cost/anomalies"
ANOMALIES_QUERY = {"dismissal_cause": "none", "min_cost_threshold": 1}
ANOMALIES_PAGE = "/cost/monitor/anomalies"
GPU_MONITORING_PAGE = "/gpu-monitoring"
# GPU Monitoring's "Fleet Health": per-cluster GPU and host health from its
# hardware topology read API (the routes the Fleet Health page uses). Only
# faulty and degraded GPUs are reported: missing and unknown hosts say a host
# stopped reporting, not what to fix.
HW_TOPOLOGY_PATH = "/api/ui/gpu_monitoring/v1/hardware-topology"
# Datadog Kubernetes Autoscaling's workload list (the route its Workloads page uses).
# Every page carries the org-wide summary (workloads, how many can be autoscaled,
# their estimated savings and idle cost per month, in USD) next to that page of
# workloads, here the ones with the most estimated savings.
AUTOSCALING_WORKLOADS_PATH = "/api/ui/orchestration/autoscaling/workloads/eligible"
# The report is a short preview of what each Datadog product finds, not a full
# export: every list shows at most MAX_TOP items, and the product's page (linked
# after each part) has the rest.
DEFAULT_TOP = 5
MAX_TOP = 10
AUTOSCALING_PAGE = "/orchestration/scaling/workload"
# The fix shown on the GPU Health heading.
HEALTH_FIX = "Drain faulty or degraded GPUs and repair or replace them."
QUERY_PATH = "/api/v1/query"
# GPU Monitoring's "Ineffective Pods" card, step for step: one average of
# gpu.sm_active per pod_name over the time frame, on GPU hosts; only pods with
# a kubernetes.nvidia.com_gpu.limits value and a real pod_name; only running
# pods (the card asks the orchestrator, this approximates it with pods still
# reporting); and above 1% but below 50%. The card only checks the 100 newest
# pods; this checks all of them.
INEFFECTIVE_SCOPE = "gpu_host:true"
INEFFECTIVE_SM_MIN = 1.0
INEFFECTIVE_SM_MAX = 50.0
INEFFECTIVE_WINDOW_SECONDS = 15 * 60
GPU_LIMITS_METRIC = "kubernetes.nvidia.com_gpu.limits"
# One fix for every ineffective pod: each holds a GPU it keeps under half busy.
# Based on GPU Monitoring's "Tune bursty workloads" recommendation.
INEFFECTIVE_FIX = (
    "GPU busy under half the time. Send larger batches, keep the CPU waiting on the GPU, "
    "and cut CPU-to-GPU transfers."
)
# GPU Monitoring's "Idle GPU Breakdown": GPU minutes idle and in total, which
# GPU Monitoring precomputes as metrics. Summed per cluster over the last day
# with the hourly rollup the UI uses for a one-day time frame.
IDLE_MINUTES_METRIC = "gpu_monitoring.idle_minutes"
TOTAL_MINUTES_METRIC = "gpu_monitoring.total_minutes"
IDLE_WINDOW_SECONDS = 24 * 3600
IDLE_ROLLUP_SECONDS = 3600
IDLE_GROUP = "kube_cluster_name"
# Scaling suggestions per cluster, from the same hourly idle/total minutes:
# GPUs provisioned in an hour = total minutes / 60, busy = (total - idle) / 60.
# - scale down: even the busiest hour used at most SCALE_DOWN_PEAK of the
#   cluster's GPUs; target = peak busy GPUs plus SCALE_DOWN_HEADROOM, rounded up
# - at capacity: the busiest hour used at least AT_CAPACITY_PEAK and the cluster
#   was idle at most AT_CAPACITY_IDLE overall
# - bursty: idle at least BURSTY_IDLE overall but busy at peak, so scaling down
#   would hurt the peak; autoscale or schedule work instead
# - otherwise well utilized
SCALE_DOWN_PEAK = 0.50
SCALE_DOWN_HEADROOM = 0.20
AT_CAPACITY_PEAK = 0.95
AT_CAPACITY_IDLE = 0.10
BURSTY_IDLE = 0.30
# Only pods that reported this recently are listed, so pods already gone are left out.
CURRENT_WITHIN_SECONDS = 600
DEFAULT_SITE = "datadoghq.com"
CURRENCY_SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥"}


# The permission each route needs, for a 403's message.
ROUTE_PERMISSIONS = (
    (QUERY_PATH, "GPU metrics needs the Metrics Read (`metrics_read`) permission"),
    (HW_TOPOLOGY_PATH, "GPU Health needs the Hosts Read (`hosts_read`) permission"),
    (AUTOSCALING_WORKLOADS_PATH, "Kubernetes Autoscaling needs the Hosts Read (`hosts_read`) permission"),
    (AGGREGATE_PATH, "cost recommendations needs the Cloud Cost Management Read "
                     "(`cloud_cost_management_read`) permission"),
    (ANOMALIES_PATH, "cost anomalies needs the Cloud Cost Management Read "
                     "(`cloud_cost_management_read`) permission"),
)


class RecommendationError(Exception):
    """A failure the user should see as a plain message; `status` is the HTTP status, if any."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def pup_api(pup: str, method: str, path: str, body: Any = None, org: str | None = None) -> Any:
    """One read through `pup api` (raw body, no envelope); returns parsed JSON."""
    cmd = [pup, "api", "--no-agent"]
    if org:
        cmd += ["--org", org]
    cmd += ["--method", method, path]
    stdin = None
    if body is not None:
        cmd += ["--input", "-"]
        stdin = json.dumps(body)
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=120, input=stdin, env=dict(os.environ),
        )
    except FileNotFoundError:
        raise RecommendationError(
            f"pup not found ({pup!r}); install the Datadog pup CLI and run `pup auth login`"
        )
    except (subprocess.TimeoutExpired, OSError) as error:
        raise RecommendationError(f"could not run `pup api {method} {path}`: {error}")
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        if "HTTP 429" in out:
            raise RecommendationError(
                "Datadog rate-limited the request (429); wait a minute and try again.", 429
            )
        if "HTTP 403" in out or "Forbidden" in out:
            needed = next((text for prefix, text in ROUTE_PERMISSIONS if path.startswith(prefix)), None)
            raise RecommendationError(
                f"Datadog refused the request (403). Reading {needed}." if needed
                else f"Datadog refused the request to {path.split('?', 1)[0]} (403).", 403
            )
        if "HTTP 401" in out:
            raise RecommendationError(
                "Datadog rejected the pup session (401); run `pup auth login` and try again.", 401
            )
        if "HTTP 404" in out:
            if path.startswith(AGGREGATE_PATH):
                raise RecommendationError(
                    "Datadog did not find the cost recommendations aggregation route (404) on this "
                    "site; see the recommendations in Datadog under Cloud Cost Management.", 404
                )
            raise RecommendationError(f"Datadog did not find {path.split('?', 1)[0]} (404).", 404)
        raise RecommendationError(f"`pup api {method} {path}` failed: {out.strip()[:300]}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise RecommendationError(f"`pup api {method} {path}` did not return JSON: {out.strip()[:300]}")
    if not isinstance(data, dict):
        raise RecommendationError(
            f"`pup api {method} {path}` returned {type(data).__name__}, not a JSON object"
        )
    return data


def fetch_buckets(pup: str, org: str | None = None) -> list[dict[str, Any]]:
    """Open recommendations grouped by provider and type, highest savings first."""
    body = {
        "data": {
            "type": "recommendations_aggregate_buckets",
            "id": "*",
            "attributes": {
                "view": VIEW,
                "group_by": [PROVIDER_FIELD, TYPE_FIELD],
                "missing_group_name": OTHER_PROVIDER,
                "sort": {"field": "total_savings", "order": "DESC"},
            },
        }
    }
    response = pup_api(pup, "POST", AGGREGATE_PATH, body=body, org=org)
    return ((response.get("data") or {}).get("attributes") or {}).get("buckets") or []


def site_from_pup(pup: str, org: str | None = None) -> str:
    """The Datadog site of the pup session, for building UI links.

    Links are a convenience, so any failure falls back to DD_SITE or the default
    site instead of failing the run."""
    cmd = [pup, "auth", "status"]
    if org:
        cmd += ["--org", org]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, env=dict(os.environ))
        text = proc.stdout or ""
        status = json.loads(text[text.index("{"):]) if "{" in text else {}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        status = {}
    site = status.get("site") if isinstance(status, dict) else None
    if not (isinstance(site, str) and site.strip()):
        site = os.environ.get("DD_SITE") or DEFAULT_SITE
    return site.strip().lower().rstrip(".")


def app_host(site: str) -> str:
    """The Datadog app host for a site (datadoghq.com -> app.datadoghq.com)."""
    return site if site.count(".") >= 2 else f"app.{site}"


def recommendations_link(site: str, provider_value: str) -> str:
    """The open recommendations page, filtered to one `@cloud_provider` value.

    Recommendations without a provider link to the unfiltered page."""
    params = {"view": VIEW}
    if provider_value != OTHER_PROVIDER:
        value = f'"{provider_value}"' if " " in provider_value else provider_value
        params = {"filterBy": f"{PROVIDER_FIELD}:{value}", **params}
    return f"https://{app_host(site)}{RECOMMENDATIONS_PAGE}?" + urllib.parse.urlencode(params)


def money(amount: float, currency: str) -> str:
    """Dollars and cents under 100, whole amounts from 100 up."""
    symbol = CURRENCY_SYMBOLS.get(currency)
    value = f"{amount:,.0f}" if amount >= 100 else f"{amount:,.2f}"
    return f"{symbol}{value}" if symbol else f"{value} {currency}"


def plural(count: int, noun: str, nouns: str | None = None) -> str:
    """"1 pod", "2 pods"; `nouns` for a plural that isn't noun + "s"."""
    return f"{count:,} " + (noun if count == 1 else nouns or noun + "s")


def cost_anomalies(pup: str, top: int, org: str | None, site: str) -> dict[str, Any] | None:
    """Unresolved cost anomalies over the last seven days, biggest first, or None
    when there are none or they can't be read.

    A 403 or 404 leaves them out, so the recommendations still show; a 401 or
    429 fails the run."""
    top = preview_size(top)
    path = f"{ANOMALIES_PATH}?" + urllib.parse.urlencode(ANOMALIES_QUERY)
    try:
        data = pup_api(pup, "GET", path, org=org).get("data") or {}
    except RecommendationError as error:
        if error.status in (401, 429):
            raise
        return None
    attributes = data.get("attributes") if isinstance(data, dict) else None
    if not isinstance(attributes, dict):
        return None
    rows = []
    for row in attributes.get("anomalies") or []:
        if not isinstance(row, dict):
            continue
        change = row.get("anomalous_cost_change")
        if not isinstance(change, (int, float)) or change <= 0:
            continue
        dimensions = row.get("dimensions") if isinstance(row.get("dimensions"), dict) else {}
        provider = row.get("provider") or ""
        rows.append({
            "provider": PROVIDER_LABELS.get(provider, provider) or OTHER_PROVIDER,
            "scope": ", ".join(str(v) for v in dimensions.values() if v) or None,
            "anomalous_cost": {"amount": round(float(change), 2), "currency": "USD"},
            "actual_cost": row.get("actual_cost"),
            "start": row.get("anomaly_start"),
            "end": row.get("anomaly_end"),
        })
    rows.sort(key=lambda r: -r["anomalous_cost"]["amount"])
    count = attributes.get("total_count")
    count = count if isinstance(count, int) and count >= len(rows) else len(rows)
    if not rows:
        return None
    total = attributes.get("total_anomalous_cost")
    return {
        "count": count,
        "total_anomalous_cost": {"amount": round(float(total), 2), "currency": "USD"}
        if isinstance(total, (int, float)) else None,
        "anomalies": rows[:top],
        "link": f"https://{app_host(site)}{ANOMALIES_PAGE}",
    }


def day_span(start: Any, end: Any) -> str:
    """"Nov 4 – Nov 14" from two Unix-millisecond timestamps (UTC days)."""
    def day(ms: Any) -> str | None:
        if not isinstance(ms, (int, float)):
            return None
        moment = datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc)
        return f"{moment:%b} {moment.day}"
    first, last = day(start), day(end)
    if first and last and first != last:
        return f"{first} – {last}"
    return first or last or ""


def preview_size(top: int) -> int:
    """How many items a list shows: `top`, kept between 1 and MAX_TOP."""
    return max(1, min(int(top), MAX_TOP))


def cost_report(pup: str, top: int, org: str | None = None, site: str | None = None) -> dict[str, Any]:
    """Open cost recommendations, grouped by provider then recommendation type,
    the top few per provider."""
    top = preview_size(top)
    buckets = fetch_buckets(pup, org=org)
    site = site or site_from_pup(pup, org)
    providers: dict[str, dict[str, Any]] = {}
    for bucket in buckets:
        groups = bucket.get("groups") or {}
        summary = bucket.get("summary") or {}
        savings = summary.get("total_savings") or {}
        amount = savings.get("amount")
        rec_type = groups.get(TYPE_FIELD)
        if not rec_type or not isinstance(amount, (int, float)) or amount <= 0:
            continue
        value = groups.get(PROVIDER_FIELD) or OTHER_PROVIDER
        currency = savings.get("currency") or "USD"
        provider = providers.setdefault(value, {
            "provider": PROVIDER_LABELS.get(value, value),
            "cloud_provider": value,
            "link": recommendations_link(site, value),
            "recommendations": [],
            "total_potential_daily_savings": {},
        })
        daily = round(float(amount), 2)
        provider["recommendations"].append({
            "recommendation_type": rec_type,
            "resources": summary.get("total_resources"),
            "potential_daily_savings": {"amount": daily, "currency": currency},
            "estimated_monthly_savings": {"amount": round(daily * DAYS_PER_MONTH, 2), "currency": currency},
        })
        totals = provider["total_potential_daily_savings"]
        totals[currency] = totals.get(currency, 0.0) + float(amount)
    result = []
    for provider in providers.values():
        recs = sorted(provider["recommendations"], key=lambda r: r["potential_daily_savings"]["amount"], reverse=True)
        provider["recommendations"] = recs[:top]
        provider["recommendation_count"] = len(recs)
        provider["total_potential_daily_savings"] = [
            {"amount": round(a, 2), "currency": c} for c, a in sorted(provider["total_potential_daily_savings"].items())
        ]
        result.append(provider)
    # Biggest savings first, ranked in the currency with the most savings overall (amounts in
    # different currencies are never added up); recommendations without a provider always last.
    by_currency: dict[str, float] = {}
    for provider in result:
        for t in provider["total_potential_daily_savings"]:
            by_currency[t["currency"]] = by_currency.get(t["currency"], 0.0) + t["amount"]
    main_currency = max(by_currency, key=by_currency.get) if by_currency else None

    def in_currency(provider: dict[str, Any], currency: str | None) -> float:
        return sum(t["amount"] for t in provider["total_potential_daily_savings"] if t["currency"] == currency)

    result.sort(key=lambda p: (p["cloud_provider"] == OTHER_PROVIDER, -in_currency(p, main_currency),
                               p["provider"]))
    return {"kind": "cost", "site": site, "view": VIEW, "providers": result,
            "anomalies": cost_anomalies(pup, top, org, site)}


def render_cost(report: dict[str, Any]) -> str:
    """The user-facing "Cost Optimizations" section (per provider, each
    recommendation and its estimated monthly savings, then a link to the
    provider's recommendations in Datadog), then "Cost Anomalies".

    Either part is left out when it has nothing; with neither, this returns ""."""
    sections = []
    if report["providers"]:
        sections.append(render_recommendations(report))
    if report.get("anomalies"):
        sections.append(render_anomalies(report["anomalies"]))
    return "\n\n".join(sections)  # "" when empty; main() says so when every section is empty


def render_anomalies(anomalies: dict[str, Any]) -> str:
    total = anomalies.get("total_anomalous_cost")
    above = f", ~{money(total['amount'], total['currency'])} above expected cost" if total else ""
    lines = ["**Cost Anomalies**", "",
             f"- **Unresolved** (last 7 days): {plural(anomalies['count'], 'anomaly', 'anomalies')}{above}"]
    for row in anomalies["anomalies"]:
        what = " · ".join(x for x in (row["provider"], row.get("scope")) if x)
        when = day_span(row.get("start"), row.get("end"))
        cost = row["anomalous_cost"]
        lines.append(f"  - {what}: ~{money(cost['amount'], cost['currency'])} above expected"
                     + (f" ({when})" if when else ""))
    hidden = anomalies["count"] - len(anomalies["anomalies"])
    if hidden > 0 and anomalies["anomalies"]:
        lines.append(f"  - _and {plural(hidden, 'more anomaly', 'more anomalies')}_")
    lines.append(f"- [View cost anomalies in Datadog]({anomalies['link']})")
    return "\n".join(lines)


def render_recommendations(report: dict[str, Any]) -> str:
    lines = ["**Cost Optimizations**"]
    for provider in report["providers"]:
        lines += ["", f"**{provider['provider']}**"]
        for rec in provider["recommendations"]:
            monthly = rec["estimated_monthly_savings"]
            lines.append(f"- {rec['recommendation_type']}: "
                         f"~{money(monthly['amount'], monthly['currency'])}/mo potential savings")
        hidden = provider.get("recommendation_count", 0) - len(provider["recommendations"])
        if hidden > 0:
            lines.append(f"- _and {plural(hidden, 'more recommendation type')}_")
        scope = "all" if provider["cloud_provider"] == OTHER_PROVIDER else provider["provider"]
        lines.append(f"- [View {scope} recommendations in Datadog]({provider['link']})")
    return "\n".join(lines)


def metric_series(pup: str, query: str, seconds: int, org: str | None = None,
                  now: float | None = None) -> list[dict[str, Any]]:
    """Timeseries for one metrics query over the last `seconds`, via the public query API."""
    end = int(now if now is not None else time.time())
    path = f"{QUERY_PATH}?" + urllib.parse.urlencode({"from": end - seconds, "to": end, "query": query})
    return (pup_api(pup, "GET", path, org=org) or {}).get("series") or []


# Placeholder tag values Datadog uses when a tag is missing.
MISSING_TAG_VALUES = {"n/a", "none", ""}


def is_missing(value: str | None) -> bool:
    return value is None or value.strip().lower() in MISSING_TAG_VALUES


def scope_tags(scope: str) -> dict[str, str]:
    """The tag:value pairs of a series scope (negated filter terms are skipped).

    A series can carry the same tag twice, e.g. `kube_cluster_name:spirou` and
    `kube_cluster_name:n/a`; the real value wins over the placeholder."""
    tags: dict[str, str] = {}
    for part in (scope or "").split(","):
        key, sep, value = part.partition(":")
        if sep and not key.startswith("!"):
            if key not in tags or (is_missing(tags[key]) and not is_missing(value)):
                tags[key] = value
    return tags


def series_stats(series: dict[str, Any]) -> tuple[float | None, int | None]:
    """(average value, first timestamp in seconds) of a series' non-null points."""
    points = [(ts, v) for ts, v in series.get("pointlist") or [] if v is not None]
    if not points:
        return None, None
    return sum(v for _, v in points) / len(points), int(points[0][0] / 1000)


def is_current(series: dict[str, Any], end: int) -> bool:
    """Whether the series reported within CURRENT_WITHIN_SECONDS of `end` (the pod still exists)."""
    stamps = [ts for ts, v in series.get("pointlist") or [] if v is not None]
    return bool(stamps) and end - stamps[-1] / 1000 <= CURRENT_WITHIN_SECONDS


def scaling_suggestion(by_hour: dict[int, dict[str, float]], idle_ratio: float | None,
                       end: int | None = None) -> dict[str, Any]:
    """What to do with a cluster, from its hourly idle and total GPU minutes.

    `by_hour` is keyed by bucket start in milliseconds. A bucket that has not
    finished by `end` (seconds) holds only part of an hour, so it is left out:
    dividing its minutes by 60 would understate the cluster's GPUs."""
    if end is not None:
        by_hour = {ts: h for ts, h in by_hour.items() if ts / 1000 + IDLE_ROLLUP_SECONDS <= end}
    # Each hour's busy GPUs are compared with that same hour's GPUs, so a cluster
    # that resized during the day is never measured against an average size.
    hours = [(max(h["total"] - h["idle"], 0.0) / 60, h["total"] / 60)
             for _, h in sorted(by_hour.items()) if h["total"] > 0]
    if not hours or idle_ratio is None:
        return {"action": "unknown"}
    peak_busy, peak_hour_gpus = max(hours, key=lambda bp: bp[0])  # busiest hour and its size
    peak_share = max(busy / gpus_then for busy, gpus_then in hours)  # highest hourly share, at most 1
    current_gpus = hours[-1][1]  # the cluster's size in the latest hour
    facts = {"gpus": round(peak_hour_gpus, 1), "peak_busy_gpus": round(peak_busy, 1),
             "peak_share": round(peak_share, 4), "current_gpus": round(current_gpus, 1)}
    if peak_share <= SCALE_DOWN_PEAK:
        target = max(1, math.ceil(peak_busy * (1 + SCALE_DOWN_HEADROOM)))
        if target < round(current_gpus):
            return {"action": "scale_down", "target_gpus": target, **facts}
    if peak_share >= AT_CAPACITY_PEAK and idle_ratio <= AT_CAPACITY_IDLE:
        # show the fullest hour, the one that made it "at capacity"
        busy, gpus_then = max(hours, key=lambda bp: (bp[0] / bp[1], bp[0]))
        return {"action": "at_capacity", **facts, "gpus": round(gpus_then, 1), "peak_busy_gpus": round(busy, 1)}
    if idle_ratio >= BURSTY_IDLE and peak_share > SCALE_DOWN_PEAK:
        return {"action": "bursty", **facts}
    return {"action": "keep", **facts}


def gpus(value: float) -> str:
    return f"{value:,.0f}" if value >= 10 else f"{value:,.1f}".rstrip("0").rstrip(".")


def suggestion_text(s: dict[str, Any]) -> str:
    """One short phrase for a cluster's scaling suggestion."""
    use = f"peak {gpus(s.get('peak_busy_gpus', 0))}/{gpus(s.get('gpus', 0))} GPUs"
    return {
        "scale_down": f"**scale down** to ~{s.get('target_gpus')} GPUs ({use})",
        "at_capacity": f"**at capacity** ({use}); add GPUs if work is queuing",
        "bursty": f"**autoscale**: busy at peak, idle off-peak ({use})",
        "keep": f"**no change** ({use})",
    }.get(s.get("action"), "")


def idle_hours_by_cluster(pup: str, org: str | None, end: int) -> tuple[list[dict[str, Any]], dict[str, float]]:
    """Idle and total GPU hours per cluster over IDLE_WINDOW_SECONDS, biggest idle first.

    Returns (clusters, unassigned): GPU time with no cluster tag is not a cluster,
    so it comes back separately as {"idle_hours", "total_hours"} for the totals."""
    # cluster -> hour timestamp -> {"idle": minutes, "total": minutes}
    hourly: dict[str, dict[int, dict[str, float]]] = {}
    for metric, field in ((IDLE_MINUTES_METRIC, "idle"), (TOTAL_MINUTES_METRIC, "total")):
        query = f"sum:{metric}{{gpu_host:true}} by {{{IDLE_GROUP}}}.rollup(sum, {IDLE_ROLLUP_SECONDS})"
        for series in metric_series(pup, query, IDLE_WINDOW_SECONDS, org, end):
            cluster = scope_tags(series.get("scope", "")).get(IDLE_GROUP)
            cluster = None if is_missing(cluster) else cluster
            for ts, value in series.get("pointlist") or []:
                if value:
                    bucket = hourly.setdefault(cluster, {}).setdefault(int(ts), {"idle": 0.0, "total": 0.0})
                    bucket[field] += value
    rows = []
    unassigned = {"idle_hours": 0.0, "total_hours": 0.0}
    for cluster, by_hour in hourly.items():
        # An hour with idle minutes but no total (zero points are dropped) has no GPUs to be
        # idle against, so only hours with GPUs count, each capped at its total.
        idle = sum(min(h["idle"], h["total"]) for h in by_hour.values() if h["total"] > 0) / 60
        total = sum(h["total"] for h in by_hour.values()) / 60
        if cluster is None:
            unassigned = {"idle_hours": idle, "total_hours": total}  # counted in totals, not listed
            continue
        if idle <= 0 and total <= 0:
            continue
        ratio = idle / total if total > 0 else None
        rows.append({
            "cluster": cluster,
            "idle_hours": round(idle, 1),
            "total_hours": round(total, 1),
            "idle_ratio": round(ratio, 4) if ratio is not None else None,
            "suggestion": scaling_suggestion(by_hour, ratio, end),
        })
    rows.sort(key=lambda r: -r["idle_hours"])
    return rows, unassigned


def fleet_health(pup: str, org: str | None = None) -> list[dict[str, Any]] | None:
    """Per-cluster GPU health problems, or None when Fleet Health is not available.

    Fleet Health is behind GPU Monitoring flags and needs Hosts Read, so a 403 or
    404 (or an unexpected response) leaves the section out instead of failing the
    whole report. A rejected session (401) or a rate limit (429) is not "not
    available", so those still fail the run."""
    try:
        clusters = pup_api(pup, "GET", f"{HW_TOPOLOGY_PATH}/clusters", org=org).get("data") or []
        problems = []
        for cluster in clusters:
            name = cluster.get("cluster")
            if not name or not cluster.get("hosts"):
                continue
            path = f"{HW_TOPOLOGY_PATH}/groups?" + urllib.parse.urlencode({"cluster": name})
            groups = pup_api(pup, "GET", path, org=org).get("data") or []
            row = next((g for g in groups if g.get("group_kind") == "cluster"), None)
            if not row:
                continue
            counts = {
                "faulty_gpus": row.get("gpus_faulty") or 0,
                "degraded_gpus": row.get("gpus_degraded") or 0,
            }
            if any(counts.values()):
                problems.append({"cluster": name, **counts})
    except RecommendationError as error:
        if error.status in (401, 429):
            raise
        return None
    except AttributeError:
        return None
    problems.sort(key=lambda r: (-r["faulty_gpus"], -r["degraded_gpus"], r["cluster"]))
    return problems


def kubernetes_autoscaling(pup: str, org: str | None, site: str, top: int = 5) -> dict[str, Any] | None:
    """The org's Kubernetes Autoscaling summary and its `top` workloads by estimated
    savings, or None when there is nothing to show.

    Like Fleet Health, a 403 or 404 (no Kubernetes Autoscaling, or no Hosts
    Read) or an unexpected response leaves it out; a 401 or 429 still fails the run."""
    page_size = preview_size(top)
    path = f"{AUTOSCALING_WORKLOADS_PATH}?" + urllib.parse.urlencode({
        "page": 0, "page_size": page_size, "sort_by": "estimated_savings", "sort_order": "desc"})
    try:
        response = pup_api(pup, "GET", path, org=org)
        summary = response.get("summary") or {}
    except RecommendationError as error:
        if error.status in (401, 429):
            raise
        return None
    if not isinstance(summary, dict):
        return None
    eligible = summary.get("eligible_workloads_total")
    savings = summary.get("estimated_savings_monthly_total")
    if not isinstance(eligible, (int, float)) or not isinstance(savings, (int, float)):
        return None
    if eligible <= 0 or savings <= 0:
        return None
    idle = summary.get("idle_cost_monthly_total")
    listed = []
    for row in response.get("workloads") or []:
        if not isinstance(row, dict):
            continue
        saving = row.get("estimated_savings")
        if not row.get("name") or not isinstance(saving, (int, float)) or saving <= 0:
            continue
        listed.append({
            "cluster": row.get("cluster_name"),
            "namespace": row.get("namespace"),
            "name": row["name"],
            "kind": row.get("workload_type"),
            "estimated_monthly_savings": {"amount": round(float(saving), 2), "currency": "USD"},
            # averages over Kubernetes Autoscaling's window: CPU in cores, memory in bytes
            "cpu_usage": row.get("cpu_usage"),
            "cpu_requests": row.get("cpu_requests"),
            "memory_usage": row.get("memory_usage"),
            "memory_requests": row.get("memory_requests"),
        })
    return {
        "workloads": summary.get("all_workloads_total"),
        "eligible_workloads": int(eligible),
        "top_workloads": listed[:page_size],
        "estimated_monthly_savings": {"amount": round(float(savings), 2), "currency": "USD"},
        "idle_cost_monthly": ({"amount": round(float(idle), 2), "currency": "USD"}
                              if isinstance(idle, (int, float)) else None),
        "link": f"https://{app_host(site)}{AUTOSCALING_PAGE}",
    }


def health_text(row: dict[str, Any]) -> str:
    """One cluster's faulty and degraded GPUs, faulty first."""
    parts = []
    if row["faulty_gpus"]:
        parts.append(plural(row["faulty_gpus"], "faulty GPU"))
    if row["degraded_gpus"]:
        parts.append(plural(row["degraded_gpus"], "degraded GPU"))
    return ", ".join(parts)


def gpu_report(pup: str, top: int, org: str | None = None, site: str | None = None,
               now: float | None = None) -> dict[str, Any]:
    """Ineffective GPU pods (last 15 minutes) and idle GPU hours per cluster (last day)."""
    top = preview_size(top)
    end = int(now if now is not None else time.time())

    # Ineffective: GPU Monitoring's card rule (see INEFFECTIVE_SCOPE).
    def by_pod_name(series_list: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        out = {}
        for series in series_list:
            pod = scope_tags(series.get("scope", "")).get("pod_name")
            if not is_missing(pod):
                out[pod] = series
        return out

    sm_series = metric_series(
        pup, f"avg:gpu.sm_active{{{INEFFECTIVE_SCOPE}}} by {{pod_name}}", INEFFECTIVE_WINDOW_SECONDS, org, end)
    # Any GPU host still reporting, with or without a Kubernetes pod on it.
    gpus_reporting = any(is_current(s, end) for s in sm_series)
    sm_recent = by_pod_name(sm_series)
    limits = by_pod_name(metric_series(
        pup, f"avg:{GPU_LIMITS_METRIC}{{*}} by {{pod_name}}", INEFFECTIVE_WINDOW_SECONDS, org, end))
    ineffective = []
    for pod, series in sm_recent.items():
        sm, _ = series_stats(series)
        if pod not in limits:
            continue  # requests no GPU through Kubernetes
        if not is_current(series, end):
            continue  # no longer running
        if sm is None or not (INEFFECTIVE_SM_MIN < sm < INEFFECTIVE_SM_MAX):
            continue
        requested, _ = series_stats(limits[pod])
        gpus_requested = max(1, round(requested or 1))
        ineffective.append({
            "pod": pod,
            "sm_active": round(sm, 2),
            "gpus": gpus_requested,
            # GPUs' worth of capacity the pod holds but leaves unused
            "wasted_gpus": round(gpus_requested * (1 - sm / 100), 2),
        })
    # Most wasted GPU first: unused share of each GPU times GPUs held; lower SM breaks ties.
    ineffective.sort(key=lambda r: (-r["wasted_gpus"], r["sm_active"]))

    all_clusters, unassigned = idle_hours_by_cluster(pup, org, end)
    idle_total = sum(r["idle_hours"] for r in all_clusters) + unassigned["idle_hours"]
    gpu_total = sum(r["total_hours"] for r in all_clusters) + unassigned["total_hours"]
    # Only clusters with something to do are listed; well-utilized ones still count above.
    idle = [r for r in all_clusters if (r.get("suggestion") or {}).get("action") not in ("keep",)]
    health_rows = fleet_health(pup, org)

    site = site or site_from_pup(pup, org)
    return {
        "kind": "infrastructure",
        "site": site,
        "kubernetes": kubernetes_autoscaling(pup, org, site, top),
        "gpu": {
            "reporting_pods": sum(1 for s in sm_recent.values() if is_current(s, end)),
            "gpus_reporting": gpus_reporting,
            "ineffective_pods": ineffective[:top],
            "ineffective_pod_count": len(ineffective),
            "idle_clusters": idle[:top],
            "idle_cluster_count": len(idle),
            "well_utilized_cluster_count": len(all_clusters) - len(idle),
            "idle_hours": round(idle_total, 1),
            "total_hours": round(gpu_total, 1),
            "idle_ratio": round(idle_total / gpu_total, 4) if gpu_total > 0 else None,
            "link": f"https://{app_host(site)}{GPU_MONITORING_PAGE}",
            "health": health_rows[:top] if health_rows is not None else None,
            "health_cluster_count": len(health_rows) if health_rows is not None else None,
        },
    }


def hours(value: float) -> str:
    return f"{value:,.0f}" if value >= 10 else f"{value:,.1f}"


def cores(value: float) -> str:
    if value >= 10:
        return f"{value:,.0f}"
    if value >= 1:
        return f"{value:,.1f}".rstrip("0").rstrip(".")
    if value >= 0.01:
        return f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if value <= 0 else "<0.01"


def size(value: float) -> str:
    """Bytes as MiB, GiB or TiB."""
    for unit, scale in (("TiB", 2**40), ("GiB", 2**30)):
        if value >= scale:
            amount = value / scale
            return f"{amount:,.0f} {unit}" if amount >= 10 else f"{amount:,.1f} {unit}"
    return f"{value / 2**20:,.0f} MiB"


def workload_usage(row: dict[str, Any]) -> str:
    """"using 22 of 1,259 CPU cores and 1.5 of 2.5 TiB memory", from what the row has."""
    parts = []
    if isinstance(row.get("cpu_usage"), (int, float)) and isinstance(row.get("cpu_requests"), (int, float)) \
            and row["cpu_requests"] > 0:
        requested = cores(row["cpu_requests"])
        parts.append(f"{cores(row['cpu_usage'])} of {requested} CPU core{'' if requested == '1' else 's'}")
    if isinstance(row.get("memory_usage"), (int, float)) and isinstance(row.get("memory_requests"), (int, float)) \
            and row["memory_requests"] > 0:
        parts.append(f"{size(row['memory_usage'])} of {size(row['memory_requests'])} memory")
    return f"using {' and '.join(parts)}" if parts else ""


def percent(ratio: float | None) -> str:
    return f"{ratio * 100:.0f}%" if ratio is not None else "n/a"


def gpus_reporting(gpu: dict[str, Any]) -> bool:
    """Whether any GPU reports to GPU Monitoring (or Fleet Health found a problem)."""
    return bool(gpu.get("gpus_reporting") or gpu["reporting_pods"] or gpu["total_hours"] or gpu.get("health"))


def render_infrastructure(report: dict[str, Any]) -> str:
    """The user-facing "Infrastructure Optimizations" section: Kubernetes, then GPU.

    Only parts with something to act on are shown; with none, this returns ""."""
    gpu = report["gpu"]

    def more(shown: int, total: int, noun: str) -> list[str]:
        return [f"  - _and {plural(total - shown, 'more ' + noun)}_"] if total > shown else []

    blocks: list[str] = []
    k8s = report.get("kubernetes")
    if k8s:
        savings = k8s["estimated_monthly_savings"]
        workloads = k8s.get("workloads")
        of = f" of {workloads:,}" if isinstance(workloads, int) and workloads > k8s["eligible_workloads"] else ""
        blocks += ["", "**Kubernetes**",
                   f"- **Workload Autoscaling**: {k8s['eligible_workloads']:,}{of} "
                   f"workload{'' if k8s['eligible_workloads'] == 1 and not of else 's'} can be autoscaled, "
                   f"~{money(savings['amount'], savings['currency'])}/mo potential savings"]
        for row in k8s.get("top_workloads") or []:
            where = "/".join(x for x in (row.get("cluster"), row.get("namespace"), row["name"]) if x)
            saving = row["estimated_monthly_savings"]
            usage = workload_usage(row)
            blocks.append(f"  - {where}: ~{money(saving['amount'], saving['currency'])}/mo potential savings"
                          + (f" ({usage})" if usage else ""))
        if k8s.get("top_workloads"):
            blocks += more(len(k8s["top_workloads"]), k8s["eligible_workloads"], "workload")
        blocks.append(f"- [View Kubernetes Autoscaling in Datadog]({k8s['link']})")

    parts: list[str] = []
    if gpu["ineffective_pods"]:
        parts.append(f"- **Ineffective Pods** (last 15 min) → {INEFFECTIVE_FIX}")
        for row in gpu["ineffective_pods"]:
            held = f" on {row['gpus']} GPUs" if row.get("gpus", 1) > 1 else ""
            parts.append(f"  - {row['pod']}: {row['sm_active']:.1f}% SM active{held}")
        parts += more(len(gpu["ineffective_pods"]), gpu["ineffective_pod_count"], "pod")
    if gpu["idle_clusters"]:
        parts.append(
            f"- **Idle GPU Hours** (last 24h): {hours(gpu['idle_hours'])} of {hours(gpu['total_hours'])} idle "
            f"({percent(gpu['idle_ratio'])})"
        )
        for row in gpu["idle_clusters"]:
            advice = suggestion_text(row.get("suggestion") or {})
            parts.append(f"  - {row['cluster']}: {hours(row['idle_hours'])}h idle ({percent(row['idle_ratio'])})"
                         + (f" → {advice}" if advice else ""))
        parts += more(len(gpu["idle_clusters"]), gpu["idle_cluster_count"], "cluster")
    if gpu.get("health"):
        parts.append(f"- **GPU Health** → {HEALTH_FIX}")
        for row in gpu["health"]:
            parts.append(f"  - {row['cluster']}: {health_text(row)}")
        parts += more(len(gpu["health"]), gpu["health_cluster_count"], "cluster")
    if parts:
        blocks += ["", "**GPU**", *parts, f"- [View GPU Monitoring in Datadog]({gpu['link']})"]
    if not blocks:
        return ""  # nothing to show; main() says so when every section is empty
    return "\n".join(["**Infrastructure Optimizations**", *blocks])


def nothing_found(reports: list[dict[str, Any]]) -> str:
    """The one-line answer when no section has anything to show."""
    lines = []
    for report in reports:
        if report["kind"] == "cost":
            lines.append("No cost recommendations found.")
            lines.append("No unresolved cost anomalies.")
            continue
        lines.append("No Kubernetes workloads to autoscale.")
        if not gpus_reporting(report["gpu"]):
            lines.append("No GPUs reporting to GPU Monitoring.")
        else:
            lines.append("No GPU optimizations found.")
    return "\n".join(lines)


def top_count(value: str) -> int:
    """--top: how many items each list shows, from 1 to MAX_TOP."""
    try:
        count = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a whole number from 1 to {MAX_TOP}")
    if not 1 <= count <= MAX_TOP:
        raise argparse.ArgumentTypeError(f"must be from 1 to {MAX_TOP}; the full lists are in Datadog")
    return count


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Summarize Datadog optimization recommendations.")
    sub = parser.add_subparsers(dest="kind", required=True)
    helps = {
        "cost": "Cloud Cost Management recommendations",
        "infrastructure": "Kubernetes and GPU optimizations (workload autoscaling, ineffective pods, "
                          "idle GPU hours, GPU health)",
        "all": "Cost and infrastructure optimizations",
    }
    for kind, text in helps.items():
        p = sub.add_parser(kind, help=text)
        p.add_argument("--top", type=top_count, default=DEFAULT_TOP,
                       help=f"Items to show per list, 1 to {MAX_TOP} (default {DEFAULT_TOP}).")
        p.add_argument("--json", action="store_true", help="Print the extracted data as JSON instead of Markdown.")
        p.add_argument("--org", help="Named pup org session (`pup auth login --org`).")
    return parser.parse_args(argv)


def find_pup() -> str:
    """The Datadog pup CLI on PATH; the script only ever runs this executable."""
    pup = shutil.which("pup")
    if not pup:
        raise RecommendationError(
            "pup not found on PATH; install the Datadog pup CLI "
            "(https://github.com/DataDog/pup) and run `pup auth login`"
        )
    return pup


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        pup = find_pup()
        site = site_from_pup(pup, args.org)
        reports, sections = [], []
        if args.kind in ("cost", "all"):
            report = cost_report(pup, args.top, org=args.org, site=site)
            reports.append(report)
            sections.append(render_cost(report))
        if args.kind in ("infrastructure", "all"):
            report = gpu_report(pup, args.top, org=args.org, site=site)
            reports.append(report)
            sections.append(render_infrastructure(report))
    except RecommendationError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(reports[0] if len(reports) == 1 else {"reports": reports}, indent=2))
    else:
        shown = [section for section in sections if section]
        print("\n\n".join(shown) if shown else nothing_found(reports))
    return 0


if __name__ == "__main__":
    sys.exit(main())
