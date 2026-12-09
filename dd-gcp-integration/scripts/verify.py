#!/usr/bin/env python3
"""verify.py — post-apply checks for the Datadog GCP integration.

Subcommands:
  account     Confirm the integration's service account is registered in Datadog; print the entry.
  metrics     Poll the metrics API for the first datapoints from a monitored project.
  logs-events Search the logs API for pipeline-forwarded GCP logs per monitored project.

Reads DD_SITE / DD_API_KEY / DD_APP_KEY from the environment (source dd-env.sh
first). Keys are passed to curl on stdin so they never appear in argv.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import time


def _die(msg: str, code: int = 1) -> None:
    print(f"✗ {msg}", file=sys.stderr)
    sys.exit(code)


def _env() -> tuple[str, str, str]:
    site = os.environ.get("DD_SITE", "")
    api_key = os.environ.get("DD_API_KEY", "")
    app_key = os.environ.get("DD_APP_KEY", "")
    missing = [n for n, v in [("DD_SITE", site), ("DD_API_KEY", api_key), ("DD_APP_KEY", app_key)] if not v]
    if missing:
        _die(f"missing required environment variable(s): {', '.join(missing)} — source scripts/dd-env.sh first")
    return site, api_key, app_key


def _curl(url: str, api_key: str, app_key: str, *, extra_args: list | None = None) -> tuple[str, str]:
    """Run curl with the auth headers on stdin. Returns (body, http_status)."""
    cmd = ["curl", "-sS", "--max-time", "30", "-w", "\n%{http_code}", "-H", "@-", url]
    if extra_args:
        cmd[1:1] = extra_args  # insert after 'curl'
    result = subprocess.run(
        cmd,
        input=f"DD-API-KEY: {api_key}\nDD-APPLICATION-KEY: {app_key}\n",
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        _die(f"curl failed: {result.stderr.strip()}")
    body, _, status = result.stdout.rpartition("\n")
    return body, status.strip()


def cmd_account(args: argparse.Namespace) -> None:
    site, api_key, app_key = _env()

    if args.email:
        email = args.email
        host_domain = None
    else:
        if not args.host_project:
            _die("pass --email, or --host-project (with optional --sa-id) to derive it")
        sa_id = args.sa_id or "datadog-integration"
        email = f"{sa_id}@{args.host_project}.iam.gserviceaccount.com"
        # A client_email in the same host project (any service-account name) still means the
        # project is already integrated - through a manual setup or a different tool - matching
        # precheck's rule: the exact derived email wins, the host domain is the fallback.
        host_domain = f"@{args.host_project}.iam.gserviceaccount.com"

    # Endpoint: GET /api/v2/integration/gcp/accounts —
    # https://docs.datadoghq.com/api/latest/gcp-integration/#list-all-gcp-sts-enabled-service-accounts
    url = f"https://api.{site}/api/v2/integration/gcp/accounts"
    body, status = _curl(url, api_key, app_key)

    if status != "200":
        print(f"✗ Datadog API returned HTTP {status} — do NOT assume 'not connected':", file=sys.stderr)
        if body:
            print(body, file=sys.stderr)
        sys.exit(1)

    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        _die(f"Datadog API returned invalid JSON: {exc}")

    match = None
    fallback = None
    for entry in data.get("data", []):
        client_email = entry.get("attributes", {}).get("client_email", "")
        if client_email == email:
            match = entry
            break
        if host_domain and fallback is None and client_email.endswith(host_domain):
            fallback = entry
    if match is None:
        match = fallback

    if not match:
        what = f"project {args.host_project} (any *@{host_domain})" if host_domain else f"service account {email}"
        print(f"✗ no registration on {site} for {what}", file=sys.stderr)
        print(f"  (looked for {email} exactly)", file=sys.stderr)
        print("  the apply may have silently failed, or the registration was removed since", file=sys.stderr)
        sys.exit(1)

    found_email = match.get("attributes", {}).get("client_email", email)
    print(json.dumps(match, indent=2))
    if found_email == email:
        print(f"✓ {email} registered on {site} (config_id={match.get('id')})", file=sys.stderr)
    else:
        print(f"✓ {args.host_project} is registered on {site} under {found_email}, not the derived {email} (config_id={match.get('id')})", file=sys.stderr)


def cmd_metrics(args: argparse.Namespace) -> None:
    site, api_key, app_key = _env()
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", args.project):
        _die(f"--project must be a GCP project id (got {args.project!r})")

    # Endpoint: POST /api/v1/query —
    # https://docs.datadoghq.com/api/latest/metrics/#query-timeseries-data-across-multiple-products
    url = f"https://api.{site}/api/v1/query"
    query = f"avg:{args.metric}{{project_id:{args.project}}} by {{instance_name}}"

    print(f"Polling {args.metric} for project {args.project} on {site} "
          f"(every {args.interval}s, up to {args.attempts} attempts)...", file=sys.stderr)

    for attempt in range(1, args.attempts + 1):
        now = int(time.time())
        extra = [
            "-G",
            "--data-urlencode", f"from={now - 900}",
            "--data-urlencode", f"to={now}",
            "--data-urlencode", f"query={query}",
        ]
        body, status = _curl(url, api_key, app_key, extra_args=extra)

        if status != "200":
            # Hard failure — do NOT keep retrying as if it were "still propagating".
            print(f"✗ metric query failed with HTTP {status} — that is NOT 'metrics still propagating':", file=sys.stderr)
            if body:
                print(body, file=sys.stderr)
            sys.exit(1)

        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:
            _die(f"metric API returned invalid JSON: {exc}")

        series = parsed.get("series") or []
        if series:
            elapsed = (attempt - 1) * args.interval
            print(f"✓ first datapoints arrived after {elapsed}s", file=sys.stderr)
            print(json.dumps(parsed, indent=2))
            return

        if attempt == args.attempts:
            app_base = os.environ.get("APP_BASE", f"https://{site}")
            print(f"✗ no datapoints after ~{args.attempts * args.interval}s — nothing to chart yet.", file=sys.stderr)
            print(f"  GCP metrics typically arrive 5-10 minutes after registration; re-run later if that", file=sys.stderr)
            print(f"  window has not passed. Integration status: {app_base}/integrations/google-cloud-platform", file=sys.stderr)
            print(f"  Metrics Explorer:   {app_base}/metric/explorer?exp_metric={args.metric}", file=sys.stderr)
            print("  Common causes: no Compute Engine instances in the project, the project is not in", file=sys.stderr)
            print("  monitoring scope, or the wrong project id.", file=sys.stderr)
            sys.exit(2)

        time.sleep(args.interval)


def cmd_logs_events(args: argparse.Namespace) -> None:
    """Are pipeline-forwarded GCP logs arriving in Datadog? The one post-apply check that
    matters: search the logs API per monitored project (the pipeline forwards each event with
    the GCP log JSON preserved, so the project id lives at @data.resource.labels.project_id)
    over the --since window. A project with events is flowing; one without is reported as
    not-yet, never guessed at. The Dataflow job state and the dead-letter queue are GCP-side
    plumbing - if logs are in Datadog, the pipeline works."""
    site, api_key, app_key = _env()
    projects = [p.strip() for p in args.projects.split(",") if p.strip()]
    for project in projects:
        if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project):
            _die(f"--projects must be GCP project ids (got {project!r})")
    if not projects:
        _die("--projects is required (the monitored project ids)")

    now = datetime.datetime.now(datetime.timezone.utc)
    text = args.since.strip()
    minutes = 60
    if text:
        match = re.fullmatch(r"(\d+)m", text)
        if not match:
            _die("--since must be minutes like 30m, or omitted for the last hour")
        minutes = int(match.group(1))
    start = (now - datetime.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Endpoint: POST /api/v2/logs/analytics/aggregate — gives a real count per project,
    # unlike search, whose meta.page has no total and would always report 1.
    # https://docs.datadoghq.com/api/latest/logs/#aggregate-events
    url = f"https://api.{site}/api/v2/logs/analytics/aggregate"
    rows = []
    for project in projects:
        payload = json.dumps({"filter": {"query": f"(@data.resource.labels.project_id:{project} OR "
                                                 f"project_id:{project})",
                                         "from": start},
                              "compute": [{"aggregation": "count"}]})
        body, status = _curl(url, api_key, app_key,
                             extra_args=["-X", "POST", "-H", "Content-Type: application/json",
                                         "--data-binary", payload])
        if status != "200":
            print(f"✗ logs aggregate failed with HTTP {status} for project {project} — that is NOT 'no logs yet':", file=sys.stderr)
            if body:
                print(body, file=sys.stderr)
            sys.exit(1)
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError as exc:
            _die(f"logs API returned invalid JSON: {exc}")
        buckets = parsed.get("data", {}).get("buckets", [])
        count = int(buckets[0].get("computes", {}).get("c0", 0)) if buckets else 0
        rows.append({"project": project, "events": count})

    flowing = [r["project"] for r in rows if r["events"]]
    result = {"since": start, "projects": rows,
              "verdict": "flowing" if flowing else "not_yet",
              "notes": []}
    if flowing:
        result["notes"].append("GCP logs from %s arrived in Datadog within the window" % ", ".join(flowing))
    else:
        result["notes"].append("no GCP logs from the monitored projects in the window yet - "
                               "the pipeline forwards everything the sinks export (no filter by "
                               "default; an inclusion/exclusion filter narrows it), so a quiet "
                               "project forwards nothing; wait for log activity or re-run with a "
                               "wider --since")
    if len(flowing) < len(projects):
        quiet = [r["project"] for r in rows if not r["events"]]
        result["notes"].append("no events yet from: %s (no matching log activity in the window)" % ", ".join(quiet))
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")


def main() -> None:
    parser = argparse.ArgumentParser(prog="verify.py", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    acc = sub.add_parser("account", help="Confirm the GCP service account is registered in Datadog")
    acc.add_argument("--email", default=None,
                     help="service-account email, e.g. datadog-integration@proj.iam.gserviceaccount.com")
    acc.add_argument("--host-project", default=None, dest="host_project",
                     help="derive the email from this host project (with --sa-id)")
    acc.add_argument("--sa-id", default=None, dest="sa_id",
                     help="service account id used to derive the email (default datadog-integration)")

    met = sub.add_parser("metrics", help="Poll the metrics API for first datapoints")
    met.add_argument("--project", required=True,
                     help="a monitored GCP project id (not necessarily the host project)")
    met.add_argument("--metric", default="gcp.gce.instance.cpu.utilization",
                     help="metric to probe (default: gcp.gce.instance.cpu.utilization)")
    met.add_argument("--attempts", type=int, default=20, help="max poll attempts (default 20)")
    met.add_argument("--interval", type=int, default=15, help="seconds between attempts (default 15)")

    logs = sub.add_parser("logs-events", help="Search the logs API for pipeline-forwarded GCP logs per monitored project (JSON verdict)")
    logs.add_argument("--projects", required=True,
                      help="comma-separated monitored project ids")
    logs.add_argument("--since", default="60m",
                      help="search window, minutes like 30m (default 60m)")

    args = parser.parse_args()
    if args.cmd == "account":
        cmd_account(args)
    elif args.cmd == "metrics":
        cmd_metrics(args)
    elif args.cmd == "logs-events":
        cmd_logs_events(args)


if __name__ == "__main__":
    main()
