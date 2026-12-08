#!/usr/bin/env python3
"""Check that the signed-in Datadog user has the permissions an integration skill needs.

By default that is Integrations Manage and Integrations Read. With
--provider (repeatable), it is each cloud's configuration permissions
instead; --provider integrations adds the default set back. --scope
(repeatable) names extra OAuth scopes a stored Pup sign-in must carry.

A passing check records a marker in the working directory, so a later skill
asking for the same site, org, credentials and a subset of the same permissions
and scopes returns at once instead of calling Datadog again. A failed check
drops what those credentials had recorded.

Prints one JSON object and exits non-zero when a prerequisite is missing:
0 ok, 2 not signed in or rejected, 3 permission missing, 4 OAuth scope missing,
5 Pup missing or too old, 6 could not verify. Never prints a secret and never
prompts. --account-status only reports whether dd-account-setup can be
skipped, and always exits 0.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# Role permissions per checked set, by name and display name. The cloud sets are the
# permissions the Datadog API reference lists for the endpoints the cloud skills call.
# The OCI API pages list none, so the OCI set is assumed from the pattern of the
# other clouds in https://docs.datadoghq.com/account_management/rbac/permissions/#integrations.
PERMISSION_SETS = {
    "integrations": {"manage_integrations": "Integrations Manage", "integrations_read": "Integrations Read"},
    **{
        cloud: {
            f"{cloud}_configuration_read": f"{label} Configuration Read",
            f"{cloud}_configurations_manage": f"{label} Configurations Manage",
            f"{cloud}_configuration_edit": f"{label} Configuration Edit",
        }
        for cloud, label in (("aws", "AWS"), ("azure", "Azure"), ("gcp", "GCP"), ("oci", "OCI"))
    },
}
REQUIRED_SCOPES = ("integrations_read", "manage_integrations")
CREDENTIAL_VARS = ("DD_API_KEY", "DD_APP_KEY", "DD_SITE")
SCOPE_PATTERN = re.compile(r"[a-z][a-z0-9_]*")
# Where a passing check records its marker, so a later skill in the same working
# directory does not repeat it. Composed agents share a working directory but not a
# context, so this file is the only channel between them.
MARKER_FILE = ".dd-integration-manage-check.json"
# Long enough to cover a multi-integration run, short enough that a permission or org
# change during one is picked up on the next run.
MARKER_TTL_SECONDS = 600
# pup.cmd is the shim npm installs for the Pup package on Windows.
PUP_NAMES = {"pup", "pup.exe", "pup.cmd"}
PUP_URL = "https://github.com/DataDog/pup"
RBAC_DOCS_URL = "https://docs.datadoghq.com/account_management/rbac/permissions/"
EXPIRED_MESSAGE = "Your Pup sign-in expired. Run `pup auth refresh` (or `pup auth login`), then retry."

EXIT_CODES = {
    "ok": 0,
    "not_signed_in": 2,
    "auth_failed": 2,
    "permission_missing": 3,
    "oauth_scope_missing": 4,
    "pup_missing": 5,
    "pup_outdated": 5,
    "pup_invalid": 5,
    "permission_unverified": 6,
    "check_failed": 6,
}


class CheckFailed(Exception):
    def __init__(self, reason: str, message: str, **details: Any):
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.details = details


class RequestError(Exception):
    def __init__(self, http_status: int | None, detail: str):
        super().__init__(detail)
        self.http_status = http_status
        self.detail = detail


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if line.startswith("export "):
            line = line[len("export "):].strip()
        name, sep, value = line.partition("=")
        name = name.strip()
        if not sep or name not in CREDENTIAL_VARS:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if value:
            values[name] = value
    return values


def child_env(
    env_file: str | None, site: str | None, org: str | None, needs_keys: bool = False
) -> dict[str, str]:
    """The environment the caller's own Datadog calls see; shell values take precedence.

    Key mode fills missing key/site values from .env.local, then .env (or
    --env-file), as the key-based callers do. Pup-only callers run pup with
    the shell environment alone, so Pup mode reads a file only when the
    caller names it with --env-file; otherwise a saved DD_SITE could point
    the check at another site than the caller's stored session.
    """
    env = dict(os.environ)
    if needs_keys or env_file:
        paths = [Path(env_file)] if env_file else [Path(".env.local"), Path(".env")]
        for path in paths:
            for name, value in read_env_file(path).items():
                if not env.get(name):
                    env[name] = value
    if site:
        env["DD_SITE"] = site
    if org:
        env["DD_ORG"] = org
    return env


def sanitize(text: str, env: dict[str, str]) -> str:
    for name in ("DD_API_KEY", "DD_APP_KEY", "DD_ACCESS_TOKEN"):
        secret = env.get(name)
        if secret:
            text = text.replace(secret, "[REDACTED]")
    text = re.sub(r"(?i)(bearer\s+)\S+", r"\1[REDACTED]", text)
    return text.strip()[:500]


def resolve_pup(requested: str | None) -> str:
    """Absolute path of the Pup binary: --pup when given, else `pup` on PATH.

    The binary must be named pup, so a mistyped --pup cannot run another program.
    """
    path = shutil.which(requested or "pup")
    if path is None:
        raise CheckFailed(
            "pup_missing",
            f"Pup is not installed. Install it from {PUP_URL}, then retry.",
        )
    if Path(path).name.lower() not in PUP_NAMES:
        raise CheckFailed(
            "pup_invalid",
            "--pup must point to the Pup binary (a file named pup, pup.exe or pup.cmd). Fix the path, then retry.",
        )
    return str(Path(path).absolute())


def run_pup(pup: str, args: list[str], env: dict[str, str]) -> Any:
    try:
        result = subprocess.run(
            [pup, *args], capture_output=True, text=True, env=env, check=False
        )
    except OSError as error:
        raise RequestError(None, type(error).__name__) from error
    if result.returncode != 0:
        status = re.search(r"\bHTTP (\d{3})\b", result.stderr)
        raise RequestError(
            int(status.group(1)) if status else None,
            sanitize(result.stderr or result.stdout, env),
        )
    try:
        return json.loads(result.stdout) if result.stdout.strip() else {}
    except json.JSONDecodeError as error:
        raise RequestError(None, "Pup returned a non-JSON response.") from error


def pup_major_version(pup: str, env: dict[str, str]) -> int | None:
    try:
        result = subprocess.run(
            [pup, "--version"], capture_output=True, text=True, env=env, check=False
        )
    except OSError:
        return None
    match = re.search(r"(\d+)\.\d+", result.stdout)
    return int(match.group(1)) if match else None


def auth_kind(status: dict[str, Any], env: dict[str, str]) -> str:
    # Pup sends DD_ACCESS_TOKEN first, then a stored login, then API/APP keys.
    if env.get("DD_ACCESS_TOKEN"):
        return "access_token"
    if "scopes" in status or "token_type" in status:
        return "oauth_session"
    if status.get("auth_method") == "api_keys":
        return "api_keys"
    if status.get("auth_method") == "bearer_token":
        return "access_token"
    return str(status.get("auth_method") or "unknown")


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward credential headers to a redirect target.
        return None


def key_site(env: dict[str, str]) -> str:
    site = env.get("DD_SITE") or "datadoghq.com"
    suffixes = ("datadoghq.com", "datadoghq.eu", "ddog-gov.com", "datad0g.com")
    if not re.fullmatch(r"[A-Za-z0-9.-]+", site) or not any(
        site == suffix or site.endswith("." + suffix) for suffix in suffixes
    ):
        raise CheckFailed("check_failed", "DD_SITE must be a Datadog site domain. Fix it, then retry.")
    return site


def key_api(path: str, env: dict[str, str], site: str) -> Any:
    request = urllib.request.Request(
        f"https://api.{site}{path}",
        headers={"DD-API-KEY": env["DD_API_KEY"], "DD-APPLICATION-KEY": env["DD_APP_KEY"]},
        method="GET",
    )
    try:
        with urllib.request.build_opener(NoRedirects).open(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        # Do not expose response bodies, which can contain credential values.
        raise RequestError(error.code, f"Datadog returned HTTP {error.code}.") from error
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise RequestError(None, type(error).__name__) from error


def account_status(
    env: dict[str, str], pup_path: str | None = None, key_env: dict[str, str] | None = None
) -> dict[str, Any]:
    """Whether dd-account-setup can be skipped: a token, a valid stored OAuth sign-in,
    or, when Pup cannot answer, an API and APP key pair the user already has.

    The key pair is taken at face value here; the permission check that follows calls
    Datadog with it and reports not_signed_in or auth_failed if it does not work.
    """
    if env.get("DD_ACCESS_TOKEN"):
        return {"account_setup": "skip", "auth": "access_token"}
    try:
        status = run_pup(resolve_pup(pup_path), ["auth", "status", "--no-envelope", "--output", "json"], env)
    except (CheckFailed, RequestError):
        status = None
    if (
        isinstance(status, dict)
        and status.get("authenticated")
        and status.get("status") == "valid"
        and isinstance(status.get("scopes"), list)
        and status.get("scopes")
    ):
        return {"account_setup": "skip", "auth": "oauth_session", "site": status.get("site")}
    if key_env and key_env.get("DD_API_KEY") and key_env.get("DD_APP_KEY"):
        return {"account_setup": "skip", "auth": "api_keys"}
    return {"account_setup": "run"}


def join_labels(labels: list[str]) -> str:
    return labels[0] if len(labels) == 1 else f"{', '.join(labels[:-1])} and {labels[-1]}"


def credential_fingerprint(env: dict[str, str]) -> str:
    """A digest of the credentials in the environment, for the marker key.

    A recorded pass must not be reused once the token or key pair changes, and the
    marker file sits in the working directory, so this is a digest and never a value.
    A stored Pup sign-in leaves nothing in the environment and so cannot be told
    apart here; changing one takes an explicit `pup auth login`, and the marker
    expires either way.
    """
    values = [env.get(name) or "" for name in ("DD_ACCESS_TOKEN", "DD_API_KEY", "DD_APP_KEY")]
    if not any(values):
        return "session"
    digest = hashlib.sha256("\0".join(["dd-integration-manage-check", *values]).encode())
    return digest.hexdigest()[:12]


def format_marker(
    site: str | None,
    org: str,
    keys: bool,
    cred: str,
    perm_sets: tuple[str, ...],
    scopes: tuple[str, ...],
) -> str:
    return (
        f"dd-integration-manage-check passed: site={site} org={org} "
        f"keys={'yes' if keys else 'no'} cred={cred} perms={','.join(perm_sets)} "
        f"scopes={','.join(scopes) if scopes else 'none'}"
    )


def parse_marker(marker: str) -> dict[str, str] | None:
    prefix, sep, fields = marker.partition("dd-integration-manage-check passed:")
    if prefix.strip() or not sep:
        return None
    parsed = dict(
        field.split("=", 1) for field in fields.split() if field.count("=") >= 1
    )
    return parsed if {"site", "org", "keys", "cred", "perms"} <= parsed.keys() else None


def marker_covers(stored: str, wanted: str) -> bool:
    """Whether a recorded marker already proves what this run is about to check.

    Same site, org and credentials, and the wanted permission sets and scopes are
    subsets of the recorded ones: one broad orchestrator run then covers each
    narrower per-skill check.
    """
    have, want = parse_marker(stored), parse_marker(wanted)
    if not have or not want:
        return False
    if any(have.get(field) != want.get(field) for field in ("site", "org", "keys", "cred")):
        return False

    def members(fields: dict[str, str], name: str) -> set[str]:
        value = fields.get(name, "none")
        return set() if value in ("", "none") else set(value.split(","))

    return members(want, "perms") <= members(have, "perms") and members(
        want, "scopes"
    ) <= members(have, "scopes")


def read_markers(path: Path, now: float) -> list[dict[str, Any]]:
    """Unexpired markers recorded in path. An unreadable or malformed file is no cache."""
    try:
        stored = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    entries = stored.get("markers") if isinstance(stored, dict) else None
    if not isinstance(entries, list):
        return []
    return [
        entry
        for entry in entries
        if isinstance(entry, dict)
        and isinstance(entry.get("marker"), str)
        and isinstance(entry.get("expires"), (int, float))
        and entry["expires"] > now
    ]


def save_markers(path: Path, entries: list[dict[str, Any]]) -> None:
    """Replace the recorded markers. Never fatal: the cache is an optimisation, and a
    read-only working directory only costs the next skill a recheck."""
    try:
        path.write_text(json.dumps({"markers": entries[-20:]}, indent=2) + "\n")
    except OSError as error:
        print(
            f"note: could not record the check in {path} ({type(error).__name__}); "
            "the next skill will check again.",
            file=sys.stderr,
        )


def write_marker(path: Path, marker: str, now: float) -> None:
    entries = [entry for entry in read_markers(path, now) if entry["marker"] != marker]
    entries.append({"marker": marker, "expires": now + MARKER_TTL_SECONDS})
    save_markers(path, entries)


def forget_credential(path: Path, cred: str, now: float) -> None:
    """Drop every pass recorded for these credentials, after a check with them failed.

    A revoked permission, a rejected key or a signed-out session must not keep being
    waved through by an earlier pass for the rest of the marker's lifetime.
    """
    entries = read_markers(path, now)
    kept = [
        entry for entry in entries if (parse_marker(entry["marker"]) or {}).get("cred") != cred
    ]
    if len(kept) != len(entries):
        save_markers(path, kept)


def check(
    env: dict[str, str],
    pup_path: str | None = None,
    needs_keys: bool = False,
    perm_sets: tuple[str, ...] = ("integrations",),
    extra_scopes: tuple[str, ...] = (),
    key_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Check the permission sets against the credentials the calling skill uses.

    key_env is the environment to fall back to when Pup is absent or too old: the
    same API and APP key pair --needs-keys would use. Passing None disables the
    fallback, which is what the fallback's own recursive call does.
    """
    required = {name: label for key in perm_sets for name, label in PERMISSION_SETS[key].items()}
    if needs_keys:
        if not (env.get("DD_API_KEY") and env.get("DD_APP_KEY")):
            raise CheckFailed(
                "not_signed_in",
                "DD_API_KEY and DD_APP_KEY are required. Run the dd-account-setup skill, then retry.",
            )
        site = key_site(env)
        result: dict[str, Any] = {"site": site, "auth": "api_keys"}
        error_key = "request_error"

        def api(path: str) -> Any:
            return key_api(path, env, site)
    else:
        try:
            pup = resolve_pup(pup_path)
            major = pup_major_version(pup, env)
            if major is None or major < 2:
                raise CheckFailed(
                    "pup_outdated",
                    f"Pup 2 or later is required. Upgrade it from {PUP_URL}, then retry.",
                )
        except CheckFailed as failure:
            # No Pup, but the user already has a key pair: check its owner instead of
            # sending them to install Pup for a read-only check. A --pup path that does
            # not resolve is a caller mistake, not a missing install, so it still stops.
            if (
                failure.reason not in ("pup_missing", "pup_outdated")
                or pup_path
                or key_env is None
                or not (key_env.get("DD_API_KEY") and key_env.get("DD_APP_KEY"))
            ):
                raise
            fallback = check(key_env, None, True, perm_sets, extra_scopes, key_env=None)
            fallback["pup"] = failure.reason
            return fallback

        try:
            status = run_pup(pup, ["auth", "status", "--no-envelope", "--output", "json"], env)
        except RequestError as error:
            raise CheckFailed("check_failed", "Couldn't read Pup's sign-in status.", pup_error=error.detail) from error
        if not isinstance(status, dict) or not status.get("authenticated"):
            raise CheckFailed(
                "not_signed_in",
                "You're not signed in to Datadog. Run the dd-account-setup skill or "
                "`pup auth login`, then retry.",
            )
        site = status.get("site")
        auth = auth_kind(status, env)
        result = {"site": site, "auth": auth}
        if env.get("DD_ORG"):
            result["pup_org"] = env.get("DD_ORG")

        if auth == "oauth_session" and status.get("status") == "expired":
            raise CheckFailed("auth_failed", EXPIRED_MESSAGE, **result)
        # The integration endpoints need these OAuth scopes on a stored session, plus
        # whatever else the calling skill asked for with --scope (an Agent install or a
        # key the skill mints needs its own). The cloud permission sets are checked for
        # key-based writers, so their scopes are not required here.
        wanted_scopes = set(extra_scopes)
        if "integrations" in perm_sets:
            wanted_scopes |= set(REQUIRED_SCOPES)
        if wanted_scopes and auth == "oauth_session" and isinstance(status.get("scopes"), list):
            missing = sorted(wanted_scopes - set(status.get("scopes")))
            if missing:
                raise CheckFailed(
                    "oauth_scope_missing",
                    "Your Pup sign-in doesn't include the scopes this setup needs. Run "
                    f"`pup auth login --extra-scopes {','.join(sorted(wanted_scopes))}`, then retry.",
                    missing_scopes=missing,
                    **result,
                )

        error_key = "pup_error"

        def api(path: str) -> Any:
            return run_pup(pup, ["api", "--no-envelope", "--method", "GET", path], env)

    try:
        current = api("/api/v2/current_user")
    except RequestError as error:
        if error.http_status in (401, 403):
            raise CheckFailed(
                "auth_failed",
                "Datadog rejected your credentials. Run the dd-account-setup skill, then retry.",
                **result,
            ) from error
        raise CheckFailed(
            "check_failed", "Couldn't reach Datadog to read your user.", **{error_key: error.detail}, **result
        ) from error
    current = current if isinstance(current, dict) else {}
    data = current.get("data") if isinstance(current.get("data"), dict) else {}
    user_id = data.get("id")
    result["user"] = (data.get("attributes") or {}).get("handle")
    for item in current.get("included") or []:
        if isinstance(item, dict) and item.get("type") == "orgs":
            result["org"] = (item.get("attributes") or {}).get("name")
            break
    if not user_id:
        raise CheckFailed("check_failed", "Datadog returned no user for these credentials.", **result)

    try:
        permissions = api(f"/api/v2/users/{urllib.parse.quote(str(user_id), safe='')}/permissions")
    except RequestError as error:
        if error.http_status in (401, 403):
            raise CheckFailed(
                "permission_unverified",
                (
                    "Couldn't read your Datadog permissions. Verify these keys can read user permissions, then retry."
                    if needs_keys else
                    "Couldn't read your Datadog permissions. Run `pup auth login`, then retry."
                ),
                **result,
            ) from error
        raise CheckFailed(
            "check_failed", "Couldn't read your Datadog permissions.", **{error_key: error.detail}, **result
        ) from error
    data = permissions.get("data") if isinstance(permissions, dict) else None
    if not isinstance(data, list):
        raise CheckFailed(
            "check_failed", "Datadog returned an unexpected permissions response.", **result
        )
    names = {
        (item.get("attributes") or {}).get("name") for item in data if isinstance(item, dict)
    }
    missing = [label for name, label in required.items() if name not in names]
    if missing:
        who = result.get("user") or "user"
        what, them = (
            (f"the {missing[0]} permission", "it") if len(missing) == 1
            else (f"the {join_labels(missing)} permissions", "them")
        )
        raise CheckFailed(
            "permission_missing",
            f"Your Datadog user {who} doesn't have {what}. "
            f"Ask a Datadog admin to grant {them}, then retry. See {RBAC_DOCS_URL}",
            missing_permissions=[name for name in required if name not in names],
            **result,
        )

    org = f" in {result.get('org')}" if result.get("org") else ""
    result["message"] = (
        f"{result.get('user')} has the {join_labels(list(required.values()))} permissions{org} on {site}."
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--provider", action="append", choices=tuple(PERMISSION_SETS),
        help="check this cloud's configuration permissions instead of the integrations set (repeatable; "
        "'integrations' adds the default set)",
    )
    parser.add_argument(
        "--needs-keys", action="store_true",
        help="the caller writes with DD_API_KEY/DD_APP_KEY: check the key owner, ignoring Pup sessions and tokens",
    )
    parser.add_argument(
        "--account-status", action="store_true",
        help="only report whether dd-account-setup can be skipped (a token or a valid Pup sign-in)",
    )
    parser.add_argument(
        "--scope", action="append",
        help="OAuth scope a stored Pup sign-in must also carry, beyond the integration "
        "scopes (repeatable; for example agent_install_write, or the key scopes a skill "
        "needs to mint credentials)",
    )
    parser.add_argument("--env-file", help="read DD_API_KEY, DD_APP_KEY and DD_SITE from this file")
    parser.add_argument("--site", help="Datadog site the calling skill uses (sets DD_SITE)")
    parser.add_argument("--org", help="named pup session the calling skill uses (sets DD_ORG for pup)")
    parser.add_argument("--pup", help="path to the pup binary, when another pup shadows it on PATH")
    parser.add_argument(
        "--marker-file", default=MARKER_FILE,
        help=f"where a passing check is recorded, so a later skill can skip it (default {MARKER_FILE})",
    )
    parser.add_argument(
        "--no-cache", action="store_true", help="always call Datadog, ignoring a recorded marker",
    )
    args = parser.parse_args()
    if args.account_status and args.needs_keys:
        parser.error("--account-status cannot be combined with --needs-keys, which always runs dd-account-setup")
    extra_scopes = tuple(sorted({scope for scope in args.scope or []}))
    for scope in extra_scopes:
        if not SCOPE_PATTERN.fullmatch(scope):
            parser.error(f"--scope must be a Datadog OAuth scope name: {scope!r}")
    env = child_env(args.env_file, args.site, args.org, args.needs_keys)
    # The keys the --needs-keys path would use, for the fallback when Pup is absent.
    key_env = env if args.needs_keys else child_env(args.env_file, args.site, args.org, True)
    if args.account_status:
        print(json.dumps({"status": "ok", **account_status(env, args.pup, key_env)}, indent=2))
        return 0
    perm_sets = tuple(key for key in PERMISSION_SETS if key in (args.provider or ["integrations"]))
    marker_path = Path(args.marker_file)
    now = time.time()
    # key_env is env plus any credentials saved in a file, so the digest changes
    # whichever of them the check ends up using, including after a fallback.
    cred = credential_fingerprint(key_env)

    if not args.no_cache:
        # The site a Pup run resolves is only known after the check, so a cached hit has
        # to match on the site the caller named. Without one, nothing is assumed.
        wanted_site = args.site or env.get("DD_SITE") or ("datadoghq.com" if args.needs_keys else None)
        if wanted_site:
            wanted = format_marker(
                wanted_site,
                "default" if args.needs_keys else (env.get("DD_ORG") or "default"),
                args.needs_keys,
                cred,
                perm_sets,
                extra_scopes,
            )
            for entry in read_markers(marker_path, now):
                if marker_covers(entry["marker"], wanted):
                    print(json.dumps({
                        "status": "ok",
                        "reason": "ok",
                        "cached": True,
                        "site": wanted_site,
                        "marker": entry["marker"],
                        "message": "This check already passed in this working directory.",
                    }, indent=2))
                    return 0

    try:
        result = check(env, args.pup, args.needs_keys, perm_sets, extra_scopes, key_env)
        used_keys = result.get("auth") == "api_keys"
        org = "default" if used_keys else (env.get("DD_ORG") or "default")
        result["marker"] = format_marker(
            result.get("site"), org, used_keys, cred, perm_sets, extra_scopes
        )
        write_marker(marker_path, result["marker"], now)
        output = {"status": "ok", "reason": "ok", **result}
    except CheckFailed as failure:
        forget_credential(marker_path, cred, now)
        output = {
            "status": "failed",
            "reason": failure.reason,
            "message": failure.message,
            **failure.details,
        }
    print(json.dumps({key: value for key, value in output.items() if value is not None}, indent=2))
    return EXIT_CODES.get(output.get("reason"), 6)


if __name__ == "__main__":
    sys.exit(main())
