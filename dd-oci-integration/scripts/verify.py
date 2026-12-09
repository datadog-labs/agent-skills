#!/usr/bin/env python3
"""verify.py — post-apply checks for the Datadog OCI integration.

Subcommands:
  tenancy  Confirm an OCI tenancy is registered in Datadog; print the entry.
  metrics  Poll the metrics API for the first datapoints from the tenancy.

Reads DD_SITE / DD_API_KEY / DD_APP_KEY from the environment (source dd-env.sh
first). Keys are passed to curl on stdin so they never appear in argv.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time


def _die(msg: str, code: int = 1) -> None:
    print(f"✗ {msg}", file=sys.stderr)
    sys.exit(code)


def _validate_tenancy(tenancy: str) -> None:
    if not re.fullmatch(r"ocid1\.tenancy\.[A-Za-z0-9._-]+", tenancy or ""):
        _die(f"--tenancy must be an ocid1.tenancy OCID (got {tenancy!r})")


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


def cmd_tenancy(args: argparse.Namespace) -> None:
    _validate_tenancy(args.tenancy)
    site, api_key, app_key = _env()

    # https://docs.datadoghq.com/api/latest/oci-integration/#get-tenancy-configs
    url = f"https://api.{site}/api/v2/integration/oci/tenancies"
    body, status = _curl(url, api_key, app_key)

    if status == "404":
        # No OCI tenancy is registered yet — the same as an empty listing.
        print(f"✗ tenancy {args.tenancy} is NOT registered on {site}", file=sys.stderr)
        print("  the apply may have failed, or the registration was removed since", file=sys.stderr)
        sys.exit(1)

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
    for entry in data.get("data", []):
        if entry.get("id") == args.tenancy:
            match = entry
            break

    if not match:
        print(f"✗ tenancy {args.tenancy} is NOT registered on {site}", file=sys.stderr)
        print("  the apply may have failed, or the registration was removed since", file=sys.stderr)
        sys.exit(1)

    print(json.dumps(match, indent=2))
    print(f"✓ tenancy {args.tenancy} registered on {site}", file=sys.stderr)


def cmd_metrics(args: argparse.Namespace) -> None:
    site, api_key, app_key = _env()

    # https://docs.datadoghq.com/api/latest/metrics/#query-timeseries-points
    url = f"https://api.{site}/api/v1/query"

    print(f"Polling '{args.query}' on {site} "
          f"(every {args.interval}s, up to {args.attempts} attempts)...", file=sys.stderr)

    for attempt in range(1, args.attempts + 1):
        now = int(time.time())
        extra = [
            "-G",
            "--data-urlencode", f"from={now - 900}",
            "--data-urlencode", f"to={now}",
            "--data-urlencode", f"query={args.query}",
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
        if any(p[1] is not None for s in series for p in (s.get("pointlist") or [])):
            elapsed = (attempt - 1) * args.interval
            print(f"✓ first datapoints arrived after {elapsed}s", file=sys.stderr)
            print(json.dumps(parsed, indent=2))
            return

        if attempt == args.attempts:
            app_base = os.environ.get("APP_BASE", f"https://{site}")
            print(f"✗ no datapoints after ~{(args.attempts - 1) * args.interval}s — nothing to chart yet.",
                  file=sys.stderr)
            print("  OCI metrics typically take 5-10 minutes to arrive after registration; re-run later", file=sys.stderr)
            print("  if that window has not passed.", file=sys.stderr)
            print(f"  Integration status: {app_base}/integrations/oracle-cloud-infrastructure", file=sys.stderr)
            print(f"  Metrics Explorer:   {app_base}/metric/explorer?exp_metric=oci.computeagent.cpu_utilization", file=sys.stderr)
            print("  Common causes: no compute instances reporting in the tenancy, the tenancy not in", file=sys.stderr)
            print("  monitoring scope, or the query matching no metric.", file=sys.stderr)
            sys.exit(2)

        time.sleep(args.interval)


def main() -> None:
    parser = argparse.ArgumentParser(prog="verify.py", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    ten = sub.add_parser("tenancy", help="Confirm the tenancy is registered in Datadog")
    ten.add_argument("--tenancy", required=True, help="tenancy OCID (ocid1.tenancy...)")
    ten.set_defaults(func=cmd_tenancy)

    met = sub.add_parser("metrics", help="Poll the metrics API for first datapoints")
    met.add_argument("--query", default="avg:oci.computeagent.cpu_utilization{*}",
                     help="metric query to probe (default: avg:oci.computeagent.cpu_utilization{*})")
    met.add_argument("--attempts", type=int, default=20, help="max poll attempts (default 20)")
    met.add_argument("--interval", type=int, default=15, help="seconds between attempts (default 15)")
    met.set_defaults(func=cmd_metrics)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
