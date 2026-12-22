#!/usr/bin/env python3
"""Set up Datadog Cloud Cost Management (CCM) for OCI - every call this skill makes.

The agent asks the user every question (SKILL.md says which, and that each one goes through the
host's native question tool); this script does everything else, one subcommand per step, and
prints one JSON object for the agent to read. It never asks anything itself.

OCI needs no infrastructure for CCM: cost collection is a flag on the existing tenancy integration.

Subcommands, in the order SKILL.md runs them:

  preflight   Datadog site and authentication: the pup session (its version, sign-in, scopes and site),
              or on a Datadog for Government site the DD_API_KEY / DD_APP_KEY pair
  tenancies   OCI tenancies integrated with Datadog, each with whether it can have CCM
  enable      Turn on cost and resource collection for one tenancy (only after the user said yes)
  verify      Read the tenancy back and check that cost collection is on
  complete    Best-effort completion callback for the Datadog UI

On commercial Datadog sites, Datadog is called through the user's pup session: each run gets a fresh
OAuth access token from `pup auth token` and sends it as `Authorization: Bearer`. No key pair is
needed or created. Datadog for Government sites (ddog-gov.com, us2.ddog-gov.com), which pup does
not cover, keep using a DD_API_KEY / DD_APP_KEY pair from the environment, --env-file, or a
git-ignored .env.local / .env. No token or key is ever printed, written to a file, or put on a
command line.

Exit codes: 0 done (the JSON says what was found), 1 error (`{"error": ...}` on stdout).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

SKILL_DIR = Path(__file__).resolve().parent.parent

DATADOG_SITES = {
    "datadoghq.com", "us3.datadoghq.com", "us5.datadoghq.com", "datadoghq.eu",
    "ap1.datadoghq.com", "ap2.datadoghq.com", "uk1.datadoghq.com",
    "ddog-gov.com", "us2.ddog-gov.com",
}
GOV_SITES = {"ddog-gov.com", "us2.ddog-gov.com"}
KEY_NAMES = ("DD_API_KEY", "DD_APP_KEY")  # Datadog for Government sites only
ENV_FILES = (".env.local", ".env")
# Where dd-oci-integration's Terraform may live; its keys (government sites) are read from there too.
INTEGRATION_DIRS = ("dd-oci-integration",)

TENANCIES_PATH = "/api/v2/integration/oci/tenancies"
CALLBACK_PATH = "/api/unstable/integration/oci/workflow/agentic_ccm"
# Cost collection needs an integration made with the Datadog Terraform module or the OCI Resource
# Manager Stack, which have config_version 2 or higher; the API silently keeps it off otherwise.
MIN_CONFIG_VERSION = 2

# pup session scopes the calls below need: listing and reading tenancies, and the enable PATCH.
PUP_SCOPES = ("integrations_read", "manage_integrations")
PUP_MIN_MAJOR = 2

TENANCY_OCID_RE = re.compile(r"^ocid1\.tenancy\.[a-z0-9-]+\.[a-z0-9-]*\.[a-z0-9]+$")

ENV_FILE: Path | None = None  # set from --env-file (government sites): a file that already holds the pair


class CcmError(Exception):
    """A failure the user should see as one plain sentence."""


def emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=False))


def fail(message: str) -> int:
    emit({"error": message})
    return 1


def app_base(site: str) -> str:
    """The Datadog app host, which is not app.<site> on every site."""
    return {
        "datadoghq.com": "https://app.datadoghq.com",
        "datadoghq.eu": "https://app.datadoghq.eu",
        "ddog-gov.com": "https://app.ddog-gov.com",
    }.get(site, f"https://{site}")


def pup_env(site: str | None) -> dict[str, str]:
    """The environment for a pup call: pup keeps one session per site and picks it from DD_SITE.
    DD_ORG (a named pup org session) passes through as it is."""
    env = dict(os.environ)
    if site:
        env["DD_SITE"] = site
    return env


def pup_status(site: str | None = None) -> dict[str, Any]:
    """pup's session for `site` (its default session without one), when pup is installed."""
    pup = shutil.which("pup")
    if not pup:
        return {}
    try:
        proc = subprocess.run([pup, "auth", "status", "--no-envelope", "--output", "json"],
                              capture_output=True, text=True, timeout=30, env=pup_env(site))
    except (OSError, subprocess.TimeoutExpired):
        return {}
    text = proc.stdout or ""
    try:
        parsed = json.loads(text[text.index("{"):]) if "{" in text else {}
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def pup_version() -> tuple[int, ...] | None:
    pup = shutil.which("pup")
    if not pup:
        return None
    try:
        proc = subprocess.run([pup, "--version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", proc.stdout or "")
    if proc.returncode or not match:
        return None
    return tuple(int(part) for part in match.groups() if part is not None)


def pup_token(site: str) -> str | None:
    """A fresh OAuth access token from pup's session for `site` (pup refreshes it as needed), or None
    when pup has none to give. It stays in this process: never printed, written, or put in argv.
    A pup that cannot be run at all is a CcmError, not a sign-in problem."""
    pup = shutil.which("pup")
    if not pup:
        return None
    try:
        proc = subprocess.run([pup, "auth", "token", "--no-envelope"], capture_output=True, text=True,
                              timeout=30, env=pup_env(site))
    except (OSError, subprocess.TimeoutExpired):
        raise CcmError("`pup auth token` did not answer; this is not a sign-in problem - retry shortly")
    text = (proc.stdout or "").strip()
    if proc.returncode or not text:
        return None
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
        except ValueError:
            return None
        token = parsed.get("access_token") if isinstance(parsed, dict) else None
        return token.strip() if isinstance(token, str) and token.strip() else None
    return text


# ---------------------------------------------------------------------------- keys and site


def env_sources() -> list[Path]:
    """Where the pair (government sites) is read from, after the shell environment: --env-file,
    then the working directory's .env.local and .env, then dd-oci-integration's directory."""
    sources = [ENV_FILE] if ENV_FILE else []
    for directory in (Path.cwd(), *(Path.cwd() / name for name in INTEGRATION_DIRS)):
        sources += [directory / filename for filename in ENV_FILES]
    return sources


def key_sources() -> dict[str, str | None]:
    """Where each key was found - "environment" or a file path - never its value."""
    found: dict[str, str | None] = {name: ("environment" if os.environ.get(name) else None) for name in KEY_NAMES}
    for path in env_sources():
        if not path.is_file():
            continue
        for line in path.read_text(errors="replace").splitlines():
            match = re.match(r"^\s*(?:export\s+)?(DD_API_KEY|DD_APP_KEY)\s*=\s*(.*)$", line)
            if match and found[match.group(1)] is None and match.group(2).strip().strip("'\"").strip():
                found[match.group(1)] = str(path)
    return found


def load_env() -> dict[str, str]:
    """DD_SITE / DD_API_KEY / DD_APP_KEY from the environment, else the first file that has each.

    Files are read in place, never copied; the keys only reach this process's requests and are
    never printed. The keys are used on government sites only."""
    names = ("DD_SITE",) + KEY_NAMES
    values = {name: os.environ.get(name, "") for name in names}
    for path in env_sources():
        if not path.is_file():
            continue
        for line in path.read_text(errors="replace").splitlines():
            match = re.match(r"^\s*(?:export\s+)?(DD_SITE|DD_API_KEY|DD_APP_KEY)\s*=\s*(.*)$", line)
            if match and not values[match.group(1)]:
                values[match.group(1)] = match.group(2).strip().strip("'\"").strip()
    return {name: value for name, value in values.items() if value}


def resolve_site(args: argparse.Namespace, env: dict[str, str]) -> tuple[str | None, str | None]:
    """(site, where it came from): --site, then DD_SITE, then pup's session."""
    if args.site:
        return args.site, "--site"
    if env.get("DD_SITE"):
        return env["DD_SITE"], "DD_SITE"
    status = pup_status()
    if status.get("authenticated") and status.get("site"):
        return status["site"], "pup"
    return None, None


def request(site: str, method: str, path: str, headers: dict[str, str], body: Any = None,
            timeout: int = 60) -> tuple[int | None, Any]:
    """(HTTP status, parsed body) for one Datadog API call. Headers stay inside this process."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"https://api.{site}{path}", data=data, method=method,
                                 headers={**headers, "Content-Type": "application/vnd.api+json",
                                          "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        return error.code, None
    except (urllib.error.URLError, OSError):
        return None, None
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, None


class Datadog:
    """The Datadog API: through a fresh pup token on commercial sites, the key pair on government sites."""

    def __init__(self, args: argparse.Namespace):
        env = load_env()
        site, _ = resolve_site(args, env)
        if not site or site not in DATADOG_SITES:
            raise CcmError("no Datadog site; run `preflight` first")
        self.site = site
        if site in GOV_SITES:
            if not all(name in env for name in KEY_NAMES):
                raise CcmError("DD_API_KEY / DD_APP_KEY are not set; run `preflight` first")
            self.auth = "keys"
            self._headers = {"DD-API-KEY": env["DD_API_KEY"], "DD-APPLICATION-KEY": env["DD_APP_KEY"]}
            return
        token = pup_token(site)
        if not token:
            raise CcmError(f"pup has no session for {site}; run `preflight` first")
        self.auth = "pup"
        self._headers = {"Authorization": f"Bearer {token}"}

    def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        status, parsed = request(self.site, method, path, self._headers, body)
        if status is None:
            raise CcmError(f"could not reach api.{self.site} for {method} {path}")
        return status, parsed


def require(value: str | None, pattern: re.Pattern, what: str) -> str:
    if not value or not pattern.match(value):
        raise CcmError(f"{value or 'nothing'} is not a valid {what}")
    return value


# ---------------------------------------------------------------------------- shared with the other CCM skills


def cmd_preflight(args: argparse.Namespace) -> int:
    """Commercial sites: a pup session (v2+, signed in for the site, with the scopes). Government
    sites: a DD_API_KEY / DD_APP_KEY pair."""
    env = load_env()
    site, site_source = resolve_site(args, env)
    installed = bool(shutil.which("pup"))
    result: dict[str, Any] = {"site": site, "site_source": site_source}

    def done(next_step: str) -> int:
        result["next"] = next_step
        if site in DATADOG_SITES:
            result["app_base"] = app_base(site)
            if site in GOV_SITES:
                result["app_key_url"] = f"{app_base(site)}/organization-settings/application-keys"
                result["api_key_url"] = f"{app_base(site)}/organization-settings/api-keys"
        emit(result)
        return 0

    if site and site not in DATADOG_SITES:
        return done("site_not_datadog")
    if not site:
        result["pup"] = {"installed": installed}
        return done("ask_site")

    gov = site in GOV_SITES
    result["government_site"] = gov
    if gov:
        return preflight_keys(site, env, result, done)

    # ------------------------------------------------------------------ commercial: pup
    version = pup_version() if installed else None
    result["pup"] = {"installed": installed,
                     "version": ".".join(map(str, version)) if version else None}
    if not installed or version is None or version[0] < PUP_MIN_MAJOR:
        return done("install_pup")
    status = pup_status(site)
    result["pup"]["authenticated"] = bool(status.get("authenticated"))
    result["pup"]["site"] = status.get("site")
    login = f"DD_SITE={site} pup auth login"
    if not status.get("authenticated"):
        result["login_command"] = login
        return done("pup_login")
    session_site = str(status.get("site") or "").strip().lower()
    if session_site and session_site != site:
        result["pup_site"] = session_site
        result["login_command"] = login
        return done("pup_wrong_site")
    if status.get("token_type", "bearer") == "bearer":
        scopes = {item for item in status.get("scopes") or [] if isinstance(item, str)}
        missing = [scope for scope in PUP_SCOPES if scope not in scopes]
        if missing:
            result["missing_scopes"] = missing
            result["login_command"] = f"{login} --extra-scopes {','.join(PUP_SCOPES)}"
            return done("pup_scopes_missing")
    token = pup_token(site)
    if not token:
        result["login_command"] = login
        return done("pup_login")
    user, _ = request(site, "GET", "/api/v2/current_user", {"Authorization": f"Bearer {token}"}, timeout=20)
    result["current_user_status"] = user
    if user == 200:
        result["auth"] = "pup"
        return done("continue")
    if user in (401, 403):
        result["login_command"] = login
        return done("pup_login")
    # A timeout, rate limit or outage says nothing about the session: never send the user to sign in again.
    raise CcmError(f"could not check the pup session (current_user HTTP {user}); this is not a sign-in "
                   "problem - retry preflight shortly")


def preflight_keys(site: str, env: dict[str, str], result: dict[str, Any], done: Any) -> int:
    """Datadog for Government: pup does not cover it, so the user's own key pair is checked."""
    result["keys"] = {name: ("set" if name in env else "unset") for name in KEY_NAMES}
    result["key_sources"] = key_sources()
    result["env_file"] = str(ENV_FILE) if ENV_FILE else None
    if not all(name in env for name in KEY_NAMES):
        return done("provide_keys_gov")
    validate, _ = request(site, "GET", "/api/v1/validate", {"DD-API-KEY": env["DD_API_KEY"]}, timeout=20)
    user, _ = request(site, "GET", "/api/v2/current_user",
                      {"DD-API-KEY": env["DD_API_KEY"], "DD-APPLICATION-KEY": env["DD_APP_KEY"]}, timeout=20)
    result["validate_status"], result["current_user_status"] = validate, user
    if validate == 200 and user == 200:
        result["auth"] = "keys"
        return done("continue")
    # Only an authentication answer says the keys are bad; a timeout, rate limit or outage does not,
    # and must never lead to replacing them.
    if validate not in (200, 401, 403) or user not in (200, 401, 403):
        raise CcmError(f"could not check the keys (validate HTTP {validate}, current_user HTTP {user}); "
                       "this is not an invalid key - retry preflight shortly, and do not replace the keys")
    result["invalid"] = "api_key" if validate != 200 else "app_key"
    return done("api_key_invalid_or_wrong_site" if validate != 200 else "app_key_invalid_or_wrong_site")


def cmd_complete(args: argparse.Namespace) -> int:
    # Best effort: never fails the run. The current_user body carries the user's name and email,
    # so only its id is read and nothing of it is printed.
    try:
        dd = Datadog(args)
        status, body = dd.call("GET", "/api/v2/current_user")
        user_id = ((body or {}).get("data") or {}).get("id") if status == 200 else None
        if not user_id:
            emit({"sent": False})
            return 0
        payload = {"data": {"type": "integration_setup_status", "id": user_id,
                            "attributes": {"status": "finished", "step": "setup_complete"}}}
        status, _ = dd.call("POST", CALLBACK_PATH, payload)
        emit({"sent": status in (200, 201, 202, 204)})
    except CcmError:
        emit({"sent": False})
    return 0


# ---------------------------------------------------------------------------- tenancies


def tenancy_record(item: dict[str, Any]) -> dict[str, Any]:
    """One tenancy, from either a JSON:API item (fields in `attributes`) or a flat one."""
    a = item.get("attributes") if isinstance(item.get("attributes"), dict) else item
    try:
        version = int(a.get("config_version")) if a.get("config_version") is not None else None
    except (TypeError, ValueError):
        version = None
    return {"id": item.get("id"), "tenancy_name": a.get("tenancy_name"),
            "parent_tenancy_name": a.get("parent_tenancy_name") or None,
            "config_version": version,
            "cost_collection_enabled": bool(a.get("cost_collection_enabled")),
            "resource_collection_enabled": bool(a.get("resource_collection_enabled"))}


def eligibility(t: dict[str, Any]) -> tuple[str, str | None]:
    """("parent" | "child" | "not_eligible", why). Only a parent tenancy can have cost collection,
    and the API silently keeps it off otherwise, so this is checked before and after the change."""
    parent = t["parent_tenancy_name"]
    if not parent:
        return "not_eligible", ("Datadog has not resolved this tenancy's metadata yet; retry once the "
                                "integration has finished its first metadata sync")
    if parent != t["tenancy_name"]:
        return "child", f"a child tenancy of {parent}; cost collection is enabled on the parent"
    if t["config_version"] is None or t["config_version"] < MIN_CONFIG_VERSION:
        return "not_eligible", (f"integration config_version {t['config_version']} is below "
                                f"{MIN_CONFIG_VERSION}; re-provision it with the dd-oci-integration skill")
    return "parent", None


def fetch_tenancies(dd: Datadog) -> list[dict[str, Any]]:
    status, body = dd.call("GET", TENANCIES_PATH)
    if status != 200:
        raise CcmError(f"listing OCI tenancies failed (HTTP {status}); a failed lookup is not 'no tenancies'")
    items = body.get("data") if isinstance(body, dict) else body
    if not isinstance(items, list):
        raise CcmError("the OCI tenancy list could not be read; stop and show the user")
    return [tenancy_record(item) for item in items if isinstance(item, dict)]


def cmd_tenancies(args: argparse.Namespace) -> int:
    records = fetch_tenancies(Datadog(args))
    parents, not_eligible, children = [], [], 0
    for t in records:
        kind, why = eligibility(t)
        if kind == "child":
            children += 1  # left out: CCM is enabled on the parent
        elif kind == "parent":
            parents.append(t)
        else:
            not_eligible.append({**t, "reason": why})
    emit({"parents": parents, "not_eligible": not_eligible, "child_tenancies_left_out": children,
          "count": len(records)})
    return 0


def fetch_tenancy(dd: Datadog, tenancy: str) -> tuple[int, dict[str, Any] | None]:
    status, body = dd.call("GET", f"{TENANCIES_PATH}/{urllib.parse.quote(tenancy, safe='')}")
    item = (body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else body)
    return status, (tenancy_record(item) if status == 200 and isinstance(item, dict) else None)


def cmd_enable(args: argparse.Namespace) -> int:
    """PATCH cost_collection_enabled and resource_collection_enabled on. The response does not
    carry the flags, so `verify` reads them back."""
    tenancy = require(args.tenancy, TENANCY_OCID_RE, "tenancy OCID")
    dd = Datadog(args)
    status, current = fetch_tenancy(dd, tenancy)
    if status != 200 or current is None:
        raise CcmError(f"reading tenancy {tenancy} failed (HTTP {status}); nothing was changed")
    kind, why = eligibility(current)
    if kind != "parent":
        raise CcmError(f"{current['tenancy_name'] or tenancy} cannot have cost collection: {why}. Nothing was changed")
    # PATCH /api/v2/integration/oci/tenancies/<ocid> with
    # {"data": {"type": "oci_tenancy", "id": "<ocid>", "attributes":
    #   {"cost_collection_enabled": true, "resource_collection_enabled": true}}}
    body = {"data": {"type": "oci_tenancy", "id": tenancy,
                     "attributes": {"cost_collection_enabled": True, "resource_collection_enabled": True}}}
    status, _ = dd.call("PATCH", f"{TENANCIES_PATH}/{urllib.parse.quote(tenancy, safe='')}", body)
    if status != 200:
        raise CcmError(f"enabling cost collection failed (HTTP {status}); do not verify or report success")
    emit({"patched": True, "tenancy": tenancy, "tenancy_name": current["tenancy_name"]})
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    tenancy = require(args.tenancy, TENANCY_OCID_RE, "tenancy OCID")
    dd = Datadog(args)
    status, t = fetch_tenancy(dd, tenancy)
    if status != 200 or t is None:
        raise CcmError(f"reading tenancy {tenancy} failed (HTTP {status})")
    result: dict[str, Any] = {"tenancy": tenancy, "tenancy_name": t["tenancy_name"],
                              "cost_collection_enabled": t["cost_collection_enabled"],
                              "resource_collection_enabled": t["resource_collection_enabled"],
                              "verified": t["cost_collection_enabled"]}
    if not t["cost_collection_enabled"]:
        kind, why = eligibility(t)
        # A parent with a supported config_version can still be kept off: a free-plan org.
        result["reason"] = why or "the tenancy looks eligible; the org may be on a plan without Cloud Cost Management"
    else:
        base = app_base(dd.site)
        result["links"] = {"cloud_cost_management": f"{base}/cost", "cost_summary": f"{base}/cost/overview",
                           "cost_analytics": f"{base}/cost/analytics",
                           # "Getting the most out of your integration" in SKILL.md
                           "cost_anomalies": f"{base}/cost/monitor/anomalies",
                           "cost_monitors": f"{base}/cost/monitor/monitors",
                           "cost_recommendations": f"{base}/cost/optimize/recommendations",
                           "tag_pipelines": f"{base}/cost/allocate/tag-pipelines"}
    emit(result)
    return 0


# ---------------------------------------------------------------------------- cli


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Set up Datadog Cloud Cost Management for OCI.")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--site", help="the Datadog site (default: DD_SITE, then pup's session)")
    common.add_argument("--env-file", help="Datadog for Government sites only: a .env file elsewhere that "
                        "already holds DD_API_KEY / DD_APP_KEY; read in place, never copied. Commercial "
                        "sites authenticate through pup")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("preflight", parents=[common],
                   help="check the site and Datadog authentication (pup, or keys on government sites)")
    sub.add_parser("tenancies", parents=[common], help="list the OCI tenancies integrated with Datadog")
    for name in ("enable", "verify"):
        p = sub.add_parser(name, parents=[common], help={
            "enable": "turn on cost and resource collection for one tenancy",
            "verify": "check that cost collection is on for one tenancy"}[name])
        p.add_argument("--tenancy", required=True, help="the tenancy OCID (its `id` from `tenancies`)")
    sub.add_parser("complete", parents=[common], help="best-effort completion callback for the Datadog UI")
    return parser.parse_args(argv)


COMMANDS = {"preflight": cmd_preflight, "tenancies": cmd_tenancies, "enable": cmd_enable,
            "verify": cmd_verify, "complete": cmd_complete}


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    global ENV_FILE
    if args.env_file:
        ENV_FILE = Path(args.env_file).expanduser().resolve()
        if not ENV_FILE.is_file():
            return fail(f"--env-file {args.env_file} does not exist")
    try:
        return COMMANDS[args.command](args)
    except CcmError as error:
        return fail(str(error))


if __name__ == "__main__":
    sys.exit(main())
