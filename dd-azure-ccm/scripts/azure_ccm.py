#!/usr/bin/env python3
"""Set up Datadog Cloud Cost Management (CCM) for Azure - every call and file this skill makes.

The agent asks the user every question (SKILL.md says which, and that each one goes through the
host's native question tool); this script does everything else, one subcommand per step, and
prints one JSON object for the agent to read. It never asks anything itself.

The Azure session comes from scripts/azure-setup.sh, which SKILL.md runs directly because it may
open a browser (az login).

Subcommands, in the order SKILL.md runs them:

  preflight                  Terraform/OpenTofu, az, site, and Datadog auth (pup session; key pair on gov)
  integrations               Azure tenants integrated with Datadog (client id, resource collection)
  enable-resource-collection Turn on resource collection (only after the user said yes)
  existing-config            Whether the tenant already has a Datadog Azure cost config for the scope
  register-providers         Register Microsoft.Storage / Microsoft.CostManagementExports (after a yes)
  names                      A free resource group and storage account name, and the export names
  render                     Write the Terraform: --phase infra (storage, exports, roles), then --phase config
  plan                       terraform init + plan -out=tfplan, summarized for the approval
  apply                      Apply that saved plan (only after the user approved it)
  configure-exports          Set both exports up as Datadog requires (partitioning etc.) and run them once
  verify                     Read the cost config back from Datadog and recheck resource collection
  complete                   Best-effort completion callback for the Datadog UI

Datadog auth depends on the site:
- Commercial sites: the user's pup session (pup v2+, `pup auth login`). Each invocation fetches a
  fresh OAuth token with `pup auth token` and calls Datadog with `Authorization: Bearer`; Terraform's
  Datadog provider (>= 4.31.0) gets DD_USE_PUP=true and DD_ORG_UUID and fetches its own token
  through pup. No API or application key is needed or read.
- Datadog for Government (ddog-gov.com, us2.ddog-gov.com), where pup does not apply: a DD_API_KEY /
  DD_APP_KEY pair the user created, from the environment, --env-file, or a git-ignored .env.local /
  .env. Terraform's provider uses the same pair, so the whole run stays in one org.
No token or key is ever printed, written to a file, put on a command line, or passed to Terraform as
a variable. Azure is called through `az` (az rest for the Cost Management Exports API), with the
session azure-setup.sh signed in.

The HCL comes from references/terraform.md, read at run time.

Exit codes: 0 done (the JSON says what was found), 1 error (`{"error": ...}` on stdout).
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
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SKILL_DIR = Path(__file__).resolve().parent.parent
TERRAFORM_MD = SKILL_DIR / "references" / "terraform.md"

DATADOG_SITES = {
    "datadoghq.com", "us3.datadoghq.com", "us5.datadoghq.com", "datadoghq.eu",
    "ap1.datadoghq.com", "ap2.datadoghq.com", "uk1.datadoghq.com",
    "ddog-gov.com", "us2.ddog-gov.com",
}
GOV_SITES = {"ddog-gov.com", "us2.ddog-gov.com"}
KEY_NAMES = ("DD_API_KEY", "DD_APP_KEY")
# What the Terraform process must not see on the pup path, so the provider authenticates through pup.
TERRAFORM_AUTH_VARS = ("DD_API_KEY", "DD_APP_KEY", "DD_BEARER_TOKEN", "DATADOG_API_KEY", "DATADOG_APP_KEY")
PUP_MIN_MAJOR = 2
# The scopes behind the endpoints this script calls: the Azure cost configs (read / create) and the
# Azure integration (list / turn on resource collection).
PUP_SCOPES = ("cloud_cost_management_read", "cloud_cost_management_write", "integrations_read",
              "manage_integrations")
DATADOG_PROVIDER_MIN = (4, 31, 0)  # the first Datadog provider with use_pup
ENV_FILES = (".env.local", ".env")

INTEGRATION_PATH = "/api/v1/integration/azure"
UC_CONFIG_PATH = "/api/v2/cost/azure_uc_config"
CALLBACK_PATH = "/api/unstable/integration/azure/workflow/agentic_ccm"

DEFAULT_LOCATION = "eastus"
DEFAULT_RESOURCE_GROUP = "rg-datadog-ccm"
DEFAULT_CONTAINER = "dd-exports"
# What `names` chose, per scope, so render uses the same names without the agent copying them over.
NAMES_FILE = ".dd-azure-ccm-names.json"
PLACEHOLDER_RE = re.compile(r"^\s*<[^>]*>\s*$")
NAME_FIELDS = ("location", "resource_group", "storage_account", "container", "actual_export_name",
               "actual_export_path", "amortized_export_name", "amortized_export_path")
DEFAULT_EXPORTS = {"actual": ("actual-export", "dd-actual-exports"),
                   "amortized": ("amortized-export", "dd-amortized-exports")}
EXPORTS_API_VERSION = "2025-03-01"
# What Datadog's validator requires of each export.
REQUIRED_DATA_VERSION = "2021-10-01"
SUPPORTED_DATA_VERSIONS = {"2021-10-01", "2021-01-01", "2020-01-01"}
EXPORTS_PORTAL = "https://portal.azure.com/#view/Microsoft_Azure_CostManagement/Menu/~/exports"

GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
BILLING_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9:_.-]{1,200}$")
RESOURCE_GROUP_RE = re.compile(r"^[A-Za-z0-9_.()-]{0,89}[A-Za-z0-9_()-]$")
STORAGE_ACCOUNT_RE = re.compile(r"^[a-z0-9]{3,24}$")
CONTAINER_RE = re.compile(r"^(?!.*--)[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
EXPORT_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{3,64}$")
EXPORT_PATH_RE = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*$")
LOCATION_RE = re.compile(r"^[a-z0-9]{3,30}$")
HCL_UNSAFE = re.compile(r'["\\\n\r]|\$\{|%\{')

TFPLAN = "tfplan"
GENERATED_TF = "datadog-azure-ccm.tf"
GENERATED_CONFIG = "datadog-azure-ccm-config.tf"
GENERATED_PROVIDERS = "datadog-azure-ccm-providers.tf"
DEFAULT_TF_DIR = "dd-azure-ccm"
INTEGRATION_TF_DIRS = ("dd-azure-integration", ".")  # where dd-azure-integration's Terraform may live
TF_DIR_GITIGNORE = """# Written by the dd-azure-ccm skill: keep Terraform state, the saved plan and any Datadog keys out of git.
.terraform/
*.tfstate
*.tfstate.*
tfplan
.env
.env.local
"""
ENV_FILE: Path | None = None  # set from --env-file (gov sites): a file elsewhere that already holds the pair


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
    """The environment pup runs in: pup keeps one session per site, so DD_SITE selects the site's.
    DD_ORG (a named pup org session), when set, passes through."""
    env = dict(os.environ)
    if site:
        env["DD_SITE"] = site
    return env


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


def pup_status(site: str | None = None) -> dict[str, Any]:
    """pup's session for the site (pup's default site when None), or {} when pup is missing or
    not signed in."""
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
        status = json.loads(text[text.index("{"):]) if "{" in text else {}
    except ValueError:
        return {}
    return status if isinstance(status, dict) else {}


def pup_token(site: str) -> str:
    """A fresh OAuth access token from the pup session for the site (pup refreshes it as needed).
    It stays inside this process: never printed, written to a file, or put on a command line."""
    pup = shutil.which("pup")
    if not pup:
        raise CcmError("pup is not installed; run `preflight` first")
    try:
        proc = subprocess.run([pup, "auth", "token", "--no-envelope"], capture_output=True, text=True,
                              timeout=60, env=pup_env(site))
    except (OSError, subprocess.TimeoutExpired):
        raise CcmError("`pup auth token` did not answer; run `preflight` first")
    token = (proc.stdout or "").strip()
    if token.startswith("{"):
        try:
            token = str((json.loads(token) or {}).get("access_token") or "").strip()
        except (ValueError, AttributeError):
            token = ""
    if proc.returncode != 0 or not token or any(c.isspace() for c in token):
        raise CcmError(f"pup has no usable Datadog session for {site}; run `preflight` "
                       f"(the fix is usually `DD_SITE={site} pup auth login`)")
    return token


def pup_org_uuid(site: str, token: str) -> str:
    """The org the pup session belongs to, which Terraform's provider needs with use_pup."""
    status, body = request(site, "GET", "/api/v2/current_user", {"Authorization": f"Bearer {token}"}, timeout=30)
    org = (((((body or {}).get("data") or {}).get("relationships") or {}).get("org") or {})
           .get("data") or {}).get("id") if status == 200 else None
    if not org:
        raise CcmError(f"could not read the pup session's org from Datadog (current_user HTTP {status}); "
                       "run `preflight`")
    return org



# ---------------------------------------------------------------------------- terraform directory


def terraform_manages_integration(directory: Path, tenant: str | None, client_id: str | None) -> list[str]:
    """Local .tf files that manage the datadog_integration_azure for this tenant and app registration.
    Terraform reads a directory as one module, so the ids are looked up across every .tf file."""
    files = {path.name: path.read_text(errors="replace") for path in sorted(directory.glob("*.tf"))}
    module = "\n".join(files.values())
    if tenant is not None and tenant.lower() not in module.lower():
        return []
    return [name for name, text in files.items()
            if 'resource "datadog_integration_azure"' in text
            and (client_id is None or client_id.lower() in module.lower()
                 or 'resource "azuread_application"' in module)]


def integration_tf_dir(tenant: str | None, client_id: str | None = None) -> Path | None:
    for name in INTEGRATION_TF_DIRS:
        place = (Path.cwd() / name).resolve()
        if place.is_dir() and terraform_manages_integration(place, tenant, client_id):
            return place
    return None


EXPORT_SCOPE_RE = re.compile(
    r'resource "azurerm_\w+_cost_management_export" "actual_cost" \{[^}]*?'
    r'(?:subscription_id|resource_group_id|billing_account_id)\s*=\s*"([^"]+)"', re.S)


def setup_scope(text: str) -> str | None:
    """The cost scope a datadog-azure-ccm.tf was written for: its actual-cost export's scope field.
    Not any quoted occurrence of the scope - a resource-group setup also quotes its subscription
    (the Cost Management Reader role), which must not make it the subscription scope's setup."""
    match = EXPORT_SCOPE_RE.search(text)
    return match.group(1).lower() if match else None


def is_setup_for(path: Path, scope: str) -> bool:
    return path.is_file() and setup_scope(path.read_text(errors="replace")) == scope.lower()


def tf_dir(args: argparse.Namespace, tenant: str | None = None, scope: str | None = None) -> Path:
    """Where the Terraform files go: --dir when given; else the Terraform project that already manages
    this tenant's integration, so CCM joins its providers and state, unless it already holds another
    scope's CCM setup; else ./dd-azure-ccm (./dd-azure-ccm-<n> when that holds another scope's)."""
    if not unset(getattr(args, "dir", None)):
        return Path(args.dir).expanduser().resolve()

    def belongs(directory: Path) -> bool:
        existing = directory / GENERATED_TF
        return not (scope and existing.is_file() and not is_setup_for(existing, scope))

    integration = integration_tf_dir(tenant, getattr(args, "client_id", None))
    if integration and belongs(integration):
        return integration
    default = Path.cwd() / DEFAULT_TF_DIR
    if belongs(default):
        return default
    for n in range(2, 20):
        candidate = Path.cwd() / f"{DEFAULT_TF_DIR}-{n}"
        if belongs(candidate):
            return candidate
    raise CcmError("too many dd-azure-ccm directories; pass --dir")


def env_sources(directory: Path) -> list[Path]:
    """Where DD_SITE (any site) and the gov key pair are read from, after the shell environment:
    --env-file, then the Terraform directory's .env.local and .env, then ./dd-azure-ccm's, then
    ./dd-azure-integration's, then the working directory's."""
    sources = ([ENV_FILE] if ENV_FILE else []) + [directory / filename for filename in ENV_FILES]
    for extra in (Path.cwd() / DEFAULT_TF_DIR, Path.cwd() / "dd-azure-integration", Path.cwd()):
        if extra.resolve() != directory:
            sources += [extra / filename for filename in ENV_FILES]
    return sources


def keys_dir(args: argparse.Namespace) -> Path:
    if not unset(getattr(args, "dir", None)):
        return Path(args.dir).expanduser().resolve()
    if getattr(args, "mode", None) == "terraform":
        return integration_tf_dir(None) or tf_dir(args)
    if ENV_FILE:
        return Path.cwd()
    project = integration_tf_dir(None)
    if project:
        return project
    for name in [DEFAULT_TF_DIR, *(f"{DEFAULT_TF_DIR}-{n}" for n in range(2, 20))]:
        directory = Path.cwd() / name
        if directory.is_dir():
            return directory.resolve()
    return Path.cwd()


def prepare_tf_dir(directory: Path) -> bool:
    """Create the Terraform directory if missing, with a .gitignore for state, the plan and keys -
    only in a directory of this skill's own, never in the user's integration project. True when
    it was created now."""
    created = not directory.exists()
    directory.mkdir(parents=True, exist_ok=True)
    ignore = directory / ".gitignore"
    if directory.name.startswith(DEFAULT_TF_DIR) and not ignore.exists():
        ignore.write_text(TF_DIR_GITIGNORE)
    return created


def key_sources(directory: Path) -> dict[str, str | None]:
    """Where each key was found - "environment" or a file path - never its value."""
    found: dict[str, str | None] = {name: ("environment" if os.environ.get(name) else None) for name in KEY_NAMES}
    for path in env_sources(directory):
        if not path.is_file():
            continue
        for line in path.read_text(errors="replace").splitlines():
            match = re.match(r"^\s*(?:export\s+)?(DD_API_KEY|DD_APP_KEY)\s*=\s*(.*)$", line)
            if match and found[match.group(1)] is None and match.group(2).strip().strip("'\"").strip():
                found[match.group(1)] = str(path)
    return found


def load_env(directory: Path) -> dict[str, str]:
    """DD_SITE / DD_API_KEY / DD_APP_KEY from the environment, else --env-file, else .env.local,
    else .env (the last two in the Terraform directory), each variable separately. The keys are used
    only on a government site; commercial sites authenticate through pup.

    The file is read in place, never copied: the keys only reach this process's requests and the
    environment Terraform runs in. They are never printed."""
    names = ("DD_SITE",) + KEY_NAMES
    values = {name: os.environ.get(name, "") for name in names}
    for path in env_sources(directory):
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
                                 headers={**headers, "Content-Type": "application/json",
                                          "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        try:
            raw = error.read()
        except OSError:
            raw = b""
        try:
            return error.code, json.loads(raw) if raw else None
        except ValueError:
            return error.code, None
    except (urllib.error.URLError, OSError):
        return None, None
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, None


class Datadog:
    """The Datadog API. Commercial sites: a fresh pup OAuth token, fetched once per invocation, as a
    bearer token - the same pup session Terraform's provider uses. Government sites: the key pair
    Terraform uses. Either way, one org throughout."""

    def __init__(self, args: argparse.Namespace):
        env = load_env(keys_dir(args))
        site, _ = resolve_site(args, env)
        if not site or site not in DATADOG_SITES:
            raise CcmError("no Datadog site; run `preflight` first")
        self.site = site
        if site in GOV_SITES:
            if not all(name in env for name in KEY_NAMES):
                raise CcmError("DD_API_KEY / DD_APP_KEY are not set; run `preflight` first")
            self.auth = "keys"
            self._headers = {"DD-API-KEY": env["DD_API_KEY"], "DD-APPLICATION-KEY": env["DD_APP_KEY"]}
        else:
            self.auth = "pup"
            self._headers = {"Authorization": f"Bearer {pup_token(site)}"}

    def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        status, parsed = request(self.site, method, path, self._headers, body)
        if status is None:
            raise CcmError(f"could not reach api.{self.site} for {method} {path}")
        return status, parsed


def terraform_binary(choice: str | None) -> str:
    if choice:
        path = shutil.which(choice)
        if not path:
            raise CcmError(f"{choice} is not installed")
        return path
    found = [name for name in ("terraform", "tofu") if shutil.which(name)]
    if not found:
        raise CcmError("neither terraform nor tofu is installed")
    if len(found) > 1:
        raise CcmError("both terraform and tofu are installed; pass --binary with the user's choice")
    return shutil.which(found[0]) or found[0]


def scrub(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


def run_terraform(binary: str, args: list[str], directory: Path, env: dict[str, str],
                  secrets: list[str], timeout: int = 900) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run([binary, *args], cwd=directory, env=env, capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CcmError(f"{Path(binary).name} {args[0]} timed out")
    proc.stdout = scrub(proc.stdout, secrets)
    proc.stderr = scrub(proc.stderr, secrets)
    return proc


def tail(text: str, lines: int = 40) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


def require(value: str | None, pattern: re.Pattern, what: str) -> str:
    if not value or not pattern.match(value):
        raise CcmError(f"{value or 'nothing'} is not a valid {what}")
    return value


def open_page(url: str, browser: bool) -> bool:
    if not browser:
        return False
    try:
        return webbrowser.open(url)
    except webbrowser.Error:
        return False


def substitute(block: str, values: dict[str, str]) -> str:
    for placeholder, value in values.items():
        block = block.replace(f"<{placeholder}>", value)
    return block


def hcl_blocks(text: str, kind: str) -> list[tuple[str, str]]:
    """(label, body) for each top-level `kind "label" { ... }` block, matching braces."""
    blocks = []
    for match in re.finditer(r'\b' + kind + r'\s+"([^"]+)"(?:\s+"([^"]+)")?\s*\{', text):
        depth, k = 1, match.end()
        while k < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[k], 0)
            k += 1
        label = match.group(1) if match.group(2) is None else f"{match.group(1)}.{match.group(2)}"
        blocks.append((label, text[match.end():k - 1]))
    return blocks


def json_providers(data: Any) -> list[tuple[str, bool]]:
    """(name, aliased) for each provider configuration in a parsed .tf.json file. Terraform JSON allows
    `provider` as an object of name -> config (or list of configs), or as a list of such objects."""
    raw = data.get("provider") if isinstance(data, dict) else None
    groups = raw if isinstance(raw, list) else [raw] if isinstance(raw, dict) else []
    found = []
    for group in groups:
        for name, config in (group.items() if isinstance(group, dict) else []):
            for one in config if isinstance(config, list) else [config]:
                found.append((name, isinstance(one, dict) and "alias" in one))
    return found


def as_list(value: Any) -> list:
    """Terraform JSON allows a block as an object or a list of objects."""
    return value if isinstance(value, list) else [value] if value else []


def json_required_sources(data: Any) -> tuple[bool, set[str]]:
    """(has a required_providers block, the provider sources it declares) for a parsed .tf.json file."""
    terraform = data.get("terraform") if isinstance(data, dict) else None
    blocks = [block.get("required_providers") for block in as_list(terraform) if isinstance(block, dict)]
    items = [item for required in blocks for item in as_list(required) if isinstance(item, dict)]
    sources = {spec["source"].lower() for item in items for spec in item.values()
               if isinstance(spec, dict) and spec.get("source")}
    return bool(items), sources



# ---------------------------------------------------------------------------- shared with dd-gcp-ccm


def cmd_preflight(args: argparse.Namespace) -> int:
    """Commercial sites: pup v2+, signed in for the site, with the scopes this script's endpoints
    need, and a token Datadog accepts. Government sites: a DD_API_KEY / DD_APP_KEY pair the user
    created, which Terraform's provider uses too. Read-only.
    --mode az (default) needs no Terraform binary; --mode terraform does."""
    directory = keys_dir(args)
    env = load_env(directory)
    site, site_source = resolve_site(args, env)
    result: dict[str, Any] = {
        "terraform": shutil.which("terraform"),
        "tofu": shutil.which("tofu"),
        "az": bool(shutil.which("az")),
        "jq": bool(shutil.which("jq")),
        "site": site,
        "site_source": site_source,
    }
    if result["terraform"] and result["tofu"]:
        result["binary"] = "ask"  # the user picks
    else:
        result["binary"] = "terraform" if result["terraform"] else ("tofu" if result["tofu"] else None)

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
    if result["binary"] is None and args.mode == "terraform":
        return done("install_terraform")
    if not site:
        return done("ask_site")  # no --site, no DD_SITE, and no pup session to take it from

    gov = site in GOV_SITES
    result["government_site"] = gov
    if gov:
        return preflight_keys(result, env, directory, done)

    # Commercial site: the pup session is the only Datadog credential.
    result["auth"] = "pup"
    version = pup_version()
    result["pup"] = {"installed": bool(shutil.which("pup")),
                     "version": ".".join(map(str, version)) if version else None}
    if version is None or version[0] < PUP_MIN_MAJOR:
        return done("install_pup")
    status = pup_status(site)
    result["pup"].update(authenticated=bool(status.get("authenticated")), site=status.get("site"))
    result["login_command"] = f"DD_SITE={site} pup auth login"
    if not status.get("authenticated"):
        return done("pup_login")
    if status.get("site") and status["site"] != site:
        result["pup_site"] = status["site"]
        return done("pup_wrong_site")
    if status.get("token_type") == "bearer":
        scopes = {item for item in status.get("scopes") or [] if isinstance(item, str)}
        missing = [scope for scope in PUP_SCOPES if scope not in scopes]
        if missing:
            result["missing_scopes"] = missing
            result["login_command"] = f"DD_SITE={site} pup auth login --extra-scopes {','.join(missing)}"
            return done("pup_scopes_missing")
    try:
        token = pup_token(site)
    except CcmError:
        return done("pup_login")
    user, _ = request(site, "GET", "/api/v2/current_user", {"Authorization": f"Bearer {token}"}, timeout=20)
    result["current_user_status"] = user
    if user == 200:
        result.pop("login_command", None)
        return done("continue")
    if user in (401, 403):
        return done("pup_login")
    # A timeout, rate limit or outage says nothing about the session: never send the user to sign in.
    raise CcmError(f"could not check the pup session (current_user HTTP {user}); this is not a sign-in "
                   "problem - retry preflight shortly")


def preflight_keys(result: dict[str, Any], env: dict[str, str], directory: Path, done) -> int:
    """Government sites, where pup does not apply: the key pair the user created."""
    site = result["site"]
    result.update(auth="keys", keys={name: ("set" if name in env else "unset") for name in KEY_NAMES},
                  key_sources=key_sources(directory), env_file=str(ENV_FILE) if ENV_FILE else None)
    if not all(name in env for name in KEY_NAMES):
        return done("provide_keys_gov")
    validate, _ = request(site, "GET", "/api/v1/validate", {"DD-API-KEY": env["DD_API_KEY"]}, timeout=20)
    user, _ = request(site, "GET", "/api/v2/current_user",
                      {"DD-API-KEY": env["DD_API_KEY"], "DD-APPLICATION-KEY": env["DD_APP_KEY"]}, timeout=20)
    result["validate_status"], result["current_user_status"] = validate, user
    if validate == 200 and user == 200:
        return done("continue")
    # Only an authentication answer says the keys are bad; a timeout, rate limit or outage does not,
    # and must never lead to replacing them.
    if validate not in (200, 401, 403) or user not in (200, 401, 403):
        raise CcmError(f"could not check the keys (validate HTTP {validate}, current_user HTTP {user}); "
                       "this is not an invalid key - retry preflight shortly, and do not replace the keys")
    result["invalid"] = "api_key" if validate != 200 else "app_key"
    return done("api_key_invalid_or_wrong_site" if validate != 200 else "app_key_invalid_or_wrong_site")


def cmd_plan(args: argparse.Namespace) -> int:
    emit(do_plan(args))
    return 0


def do_plan(args: argparse.Namespace) -> dict[str, Any]:
    directory = tf_dir(args)
    if not any(directory.glob("*.tf")):
        raise CcmError(f"no Terraform files in {directory}; run `render` first and pass its `dir` as --dir")
    binary = terraform_binary(args.binary)
    env, secrets = terraform_env(args, directory)
    init = run_terraform(binary, ["init", "-input=false", "-no-color"], directory, env, secrets)
    if init.returncode != 0:
        raise CcmError("terraform init failed:\n" + tail(init.stderr or init.stdout))
    if env.get("DD_USE_PUP"):
        check_provider_version(directory)
    plan = run_terraform(binary, ["plan", "-input=false", "-no-color", f"-out={TFPLAN}"], directory, env, secrets)
    if plan.returncode != 0:
        raise CcmError("terraform plan failed - fix the error and re-plan; do not apply:\n"
                       + tail(plan.stderr or plan.stdout))
    show = run_terraform(binary, ["show", "-json", TFPLAN], directory, env, secrets)
    if show.returncode != 0:
        raise CcmError("could not read the saved plan")
    summary = summarize_plan(json.loads(show.stdout))
    readable = run_terraform(binary, ["show", "-no-color", TFPLAN], directory, env, secrets)
    summary.update({"plan_file": str(directory / TFPLAN), "plan_text": readable.stdout})
    return summary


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



# ---------------------------------------------------------------------------- azure


def run_az(args: list[str], timeout: int = 180) -> tuple[int, str, str]:
    az = shutil.which("az")
    if not az:
        raise CcmError("the az CLI is not installed; run scripts/azure-setup.sh first")
    try:
        proc = subprocess.run([az, *args, "--only-show-errors"], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CcmError(f"az {args[0]} timed out")
    return proc.returncode, proc.stdout, proc.stderr


def az_json(args: list[str]) -> Any:
    code, out, err = run_az([*args, "-o", "json"])
    if code != 0:
        raise CcmError(f"az {' '.join(args[:3])} failed: {(err or out).strip()[-300:]}")
    try:
        return json.loads(out or "null")
    except ValueError:
        raise CcmError(f"az {' '.join(args[:3])} returned something that is not JSON")


def az_rest(method: str, url: str, body: Any = None) -> tuple[bool, Any, str]:
    """(ok, parsed body, error text) for one Azure Resource Manager call through `az rest`, which
    signs it with the az session; the body goes through a temporary file, not the command line.
    One az-side authentication hiccup ("Interactive authentication is needed") is retried once:
    az's silent token refresh can fail on the first process after expiry and succeed on the next."""
    def once() -> tuple[int, str, str]:
        args = ["rest", "--method", method, "--url", url]
        path = None
        if body is not None:
            import tempfile
            fd, path = tempfile.mkstemp(suffix=".json")
            with os.fdopen(fd, "w") as handle:
                json.dump(body, handle)
            args += ["--body", f"@{path}", "--headers", "Content-Type=application/json"]
        try:
            return run_az(args)
        finally:
            if path:
                os.unlink(path)

    code, out, err = once()
    if code != 0 and "Interactive authentication" in (err or out or ""):
        time.sleep(3)
        code, out, err = once()
    if code != 0:
        return False, None, (err or out).strip()[-400:]
    try:
        return True, json.loads(out) if out.strip() else None, ""
    except ValueError:
        return True, None, ""


def scope_from(args: argparse.Namespace) -> dict[str, str]:
    """The cost scope: its type, its ARM id (Datadog's `scope`, and the export's scope) and the
    subscription the Cost Management Reader role goes on."""
    kind = args.scope_type
    if kind == "billing_account":
        account = require(args.billing_account_id, BILLING_ACCOUNT_RE, "billing account ID")
        value = f"/providers/Microsoft.Billing/billingAccounts/{account}"
        return {"type": kind, "value": value, "field": "billing_account_id", "cost_reader": ""}
    subscription = require(args.subscription_id, GUID_RE, "subscription ID (a GUID)")
    if kind == "subscription":
        value = f"/subscriptions/{subscription}"
        return {"type": kind, "value": value, "field": "subscription_id", "cost_reader": value}
    group = require(args.cost_resource_group, RESOURCE_GROUP_RE, "resource group name")
    return {"type": kind, "value": f"/subscriptions/{subscription}/resourceGroups/{group}",
            "field": "resource_group_id", "cost_reader": f"/subscriptions/{subscription}"}


def add_scope_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--scope-type", choices=["billing_account", "subscription", "resource_group"], required=True)
    p.add_argument("--billing-account-id")
    p.add_argument("--subscription-id", help="the cost scope's subscription (subscription and resource_group scopes)")
    p.add_argument("--cost-resource-group", help="the resource group to track (resource_group scope)")


# ---------------------------------------------------------------------------- integrations


def fetch_integrations(dd: Datadog) -> list[dict[str, Any]]:
    status, body = dd.call("GET", INTEGRATION_PATH)
    if status != 200 or not isinstance(body, list):
        raise CcmError(f"listing Azure integrations failed (HTTP {status}); a failed lookup is not 'no integrations'")
    return [{"tenant_name": item.get("tenant_name"), "client_id": item.get("client_id"),
             "resource_collection_enabled": bool(item.get("resource_collection_enabled"))} for item in body]


def cmd_integrations(args: argparse.Namespace) -> int:
    integrations = fetch_integrations(Datadog(args))
    emit({"integrations": integrations, "count": len(integrations)})
    return 0


def cmd_enable_resource_collection(args: argparse.Namespace) -> int:
    tenant = require(args.tenant, GUID_RE, "tenant ID")
    client_id = require(args.client_id, GUID_RE, "client ID")
    places = {(Path.cwd() / name).resolve() for name in INTEGRATION_TF_DIRS}
    found = [(place, name) for place in sorted(places) if place.is_dir()
             for name in terraform_manages_integration(place, tenant, client_id)]
    if found:
        emit({"action": "set_in_terraform", "files": [f"{place}/{name}" for place, name in found],
              "terraform_dirs": sorted({str(place) for place, _ in found}),
              "detail": "Terraform manages this integration: set resource_collection_enabled = true in its "
                        "datadog_integration_azure instead, or the next apply turns it back off."})
        return 0
    # PUT /api/v1/integration/azure with
    # {"tenant_name": "<tenant>", "client_id": "<client>", "resource_collection_enabled": true}
    body = {"tenant_name": tenant, "client_id": client_id, "resource_collection_enabled": True}
    status, _ = Datadog(args).call("PUT", INTEGRATION_PATH, body)
    if status not in (200, 204):
        raise CcmError(f"turning on resource collection failed (HTTP {status})")
    emit({"action": "enabled", "resource_collection_enabled": True})
    return 0


def uc_configs(dd: Datadog) -> list[dict[str, Any]]:
    """Every export record of every Datadog Azure cost config: the actual and amortized records of a
    config pair live in data[].attributes.configs[]."""
    status, body = dd.call("GET", UC_CONFIG_PATH)
    if status != 200 or not isinstance((body or {}).get("data"), list):
        raise CcmError(f"reading Azure cost configs failed (HTTP {status}); a failed read is not 'none'")
    records = []
    for pair in body["data"]:
        configs = ((pair or {}).get("attributes") or {}).get("configs")
        if not isinstance(configs, list):
            raise CcmError("an Azure cost config has no configs list; stop and show the user")
        for c in configs:
            records.append({k: c.get(k) for k in ("account_id", "client_id", "scope", "dataset_type",
                                                  "export_name", "export_path", "storage_account",
                                                  "storage_container", "status", "error_messages")})
    return records


def cmd_existing_config(args: argparse.Namespace) -> int:
    tenant = require(args.tenant, GUID_RE, "tenant ID")
    records = [r for r in uc_configs(Datadog(args)) if (r["account_id"] or "").lower() == tenant.lower()]
    scope = scope_from(args)["value"] if args.scope_type else None
    same = [r for r in records if scope and (r["scope"] or "").lower() == scope.lower()]
    overlapping = [r for r in records if scope and r not in same and r["scope"]
                   and (scope.lower().startswith(r["scope"].lower()) or r["scope"].lower().startswith(scope.lower()))]
    state = "configured" if same else ("tenant_has_configs" if records else "none")
    emit({"state": state, "same_scope": same, "overlapping": overlapping, "tenant_configs": records})
    return 0


def cmd_register_providers(args: argparse.Namespace) -> int:
    subscription = require(args.subscription, GUID_RE, "subscription ID")
    done = []
    for namespace in args.namespace:
        if namespace not in ("Microsoft.Storage", "Microsoft.CostManagementExports"):
            raise CcmError(f"{namespace} is not a provider this setup needs")
        code, _, err = run_az(["provider", "register", "--namespace", namespace,
                               "--subscription", subscription, "--wait"], timeout=900)
        if code != 0:
            raise CcmError(f"registering {namespace} failed (needs */register/action): {err.strip()[-200:]}")
        done.append(namespace)
    emit({"registered": done})
    return 0


# ---------------------------------------------------------------------------- names


def existing_setup(args: argparse.Namespace, scope: str) -> dict[str, Any] | None:
    """This scope's setup from an earlier attempt, when its datadog-azure-ccm.tf is already in a
    Terraform directory this skill writes to: a retry reuses its names, so the plan only adds what is
    still missing instead of a second storage account."""
    places = ([Path(args.dir).expanduser().resolve()] if getattr(args, "dir", None) else
              [(Path.cwd() / name).resolve() for name in INTEGRATION_TF_DIRS]
              + [Path.cwd() / DEFAULT_TF_DIR] + [Path.cwd() / f"{DEFAULT_TF_DIR}-{n}" for n in range(2, 20)])
    for place in places:
        path = place / GENERATED_TF
        if not path.is_file():
            continue
        if not is_setup_for(path, scope):
            continue
        text = path.read_text(errors="replace")

        def first(pattern: str) -> str | None:
            match = re.search(pattern, text, re.S)
            return match.group(1) if match else None

        found = {
            "dir": str(place),
            "resource_group": first(r'resource "azurerm_resource_group" "ccm" \{[^}]*?name\s*=\s*"([^"]+)"'),
            "location": first(r'resource "azurerm_resource_group" "ccm" \{[^}]*?location\s*=\s*"([^"]+)"'),
            "storage_account": first(r'resource "azurerm_storage_account" "ccm_storage_account" \{[^}]*?name\s*=\s*"([^"]+)"'),
            "container": first(r'resource "azurerm_storage_container" "ccm_storage_container" \{[^}]*?name\s*=\s*"([^"]+)"'),
        }
        for kind in ("actual", "amortized"):
            block = first(r'"' + kind + r'_cost" \{(.*?)\n\}')
            found[f"{kind}_export_name"] = re.search(r'name\s*=\s*"([^"]+)"', block).group(1) if block else None
            path_match = re.search(r'root_folder_path\s*=\s*"/?([^"]+)"', block or "")
            found[f"{kind}_export_path"] = path_match.group(1) if path_match else None
        if found["storage_account"] and found["resource_group"]:
            return found
    return None


def storage_name_free(name: str, subscription: str) -> bool:
    """`az storage account check-name` is broken in azure-cli 2.94.0 (_permission_help_string
    TypeError), so this is the Storage checkNameAvailability call it stands for."""
    ok, body, _ = az_rest("post",
                          f"https://management.azure.com/subscriptions/{subscription}"
                          f"/providers/Microsoft.Storage/checkNameAvailability?api-version=2023-05-01",
                          {"name": name, "type": "Microsoft.Storage/storageAccounts"})
    return bool((body or {}).get("nameAvailable"))


def group_exists(name: str, subscription: str) -> bool:
    code, out, err = run_az(["group", "exists", "--name", name, "--subscription", subscription])
    if code != 0:
        raise CcmError(f"could not check resource group {name}: {err.strip()[-200:]}")
    return out.strip().lower() == "true"


def choose_names(args: argparse.Namespace, tenant: str, subscription: str, scope: str) -> tuple[dict[str, Any], bool]:
    """(names, reused) for this scope. An earlier attempt's names - its Terraform or what a previous
    run recorded - are reused so a retry adds only what is still missing; explicit flags win over
    them. Otherwise the resource group is rg-datadog-ccm (first free numbered variant), the storage
    account name is derived from tenant/subscription/scope and checked for availability (it is
    global), and names the user chose are checked instead of the defaults."""
    earlier = existing_setup(args, scope)
    if not earlier:
        recorded = recorded_names(scope)
        if recorded.get("resource_group") and recorded.get("storage_account"):
            earlier = recorded
    if earlier:
        merged = dict(earlier)
        for field in NAME_FIELDS:
            if not unset(getattr(args, field, None)):
                merged[field] = getattr(args, field)
        merged.setdefault("location", DEFAULT_LOCATION)
        for field, default in (("container", DEFAULT_CONTAINER),
                               ("actual_export_name", DEFAULT_EXPORTS["actual"][0]),
                               ("actual_export_path", DEFAULT_EXPORTS["actual"][1]),
                               ("amortized_export_name", DEFAULT_EXPORTS["amortized"][0]),
                               ("amortized_export_path", DEFAULT_EXPORTS["amortized"][1])):
            if unset(merged.get(field)):
                merged[field] = default
        record_names(scope, merged)
        return merged, True

    result: dict[str, Any] = {"location": args.location or DEFAULT_LOCATION, "container": DEFAULT_CONTAINER}
    for kind, (name, path) in DEFAULT_EXPORTS.items():
        result[f"{kind}_export_name"] = getattr(args, f"{kind}_export_name") or name
        result[f"{kind}_export_path"] = getattr(args, f"{kind}_export_path") or path
        require(result[f"{kind}_export_name"], EXPORT_NAME_RE, f"{kind} export name")
        require(result[f"{kind}_export_path"], EXPORT_PATH_RE, f"{kind} export path")
    if args.container:
        result["container"] = require(args.container, CONTAINER_RE, "container name")

    if args.resource_group:
        require(args.resource_group, RESOURCE_GROUP_RE, "resource group name")
        if group_exists(args.resource_group, subscription):
            raise CcmError(f"resource group {args.resource_group} already exists; this setup creates a new one, "
                           "so ask for another name or use the default")
        result["resource_group"] = args.resource_group
    else:
        for n in range(1, 20):
            name = DEFAULT_RESOURCE_GROUP if n == 1 else f"{DEFAULT_RESOURCE_GROUP}-{n}"
            if not group_exists(name, subscription):
                result["resource_group"] = name
                break
        else:
            raise CcmError("no free rg-datadog-ccm resource group name")

    if args.storage_account:
        require(args.storage_account, STORAGE_ACCOUNT_RE, "storage account name (3-24 lowercase letters and digits)")
        if not storage_name_free(args.storage_account, subscription):
            raise CcmError(f"storage account name {args.storage_account} is taken; storage account names are global, "
                           "so ask for another name or use the default")
        result["storage_account"] = args.storage_account
    else:
        seed = f"{tenant}:{subscription}:{scope}".lower()
        for n in range(10):
            candidate = "ddccm" + hashlib.sha256(f"{seed}:{n}".encode()).hexdigest()[:12]
            if storage_name_free(candidate, subscription):
                result["storage_account"] = candidate
                break
        else:
            raise CcmError("no free storage account name")
    record_names(scope, result)
    return result, False


def cmd_names(args: argparse.Namespace) -> int:
    tenant = require(args.tenant, GUID_RE, "tenant ID")
    subscription = require(args.storage_subscription, GUID_RE, "storage subscription ID")
    names, reused = choose_names(args, tenant, subscription, scope_from(args)["value"])
    emit({"reused": reused, **names})
    return 0


def unset(value: Any) -> bool:
    """A flag left out, or given as a template placeholder such as <resource_group>."""
    return value is None or (isinstance(value, str) and bool(PLACEHOLDER_RE.match(value)))


def recorded_names(scope: str) -> dict[str, Any]:
    try:
        data = json.loads((Path.cwd() / NAMES_FILE).read_text())
    except (OSError, ValueError):
        return {}
    entry = data.get(scope.lower()) if isinstance(data, dict) else None
    return entry if isinstance(entry, dict) else {}


def record_names(scope: str, result: dict[str, Any]) -> None:
    path = Path.cwd() / NAMES_FILE
    try:
        data = json.loads(path.read_text())
        data = data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        data = {}
    data[scope.lower()] = {k: result.get(k) for k in NAME_FIELDS}
    try:
        path.write_text(json.dumps(data, indent=2) + "\n")
    except OSError:
        pass  # render then falls back to the first-choice defaults, or the flags the agent passes


def default_names(tenant: str, subscription: str, scope: str, location: str | None) -> dict[str, Any]:
    """The names `names` picks first, computed offline (no availability check)."""
    seed = f"{tenant}:{subscription}:{scope}".lower()
    names = {"location": location or DEFAULT_LOCATION, "resource_group": DEFAULT_RESOURCE_GROUP,
             "storage_account": "ddccm" + hashlib.sha256(f"{seed}:0".encode()).hexdigest()[:12],
             "container": DEFAULT_CONTAINER}
    for kind, (name, path) in DEFAULT_EXPORTS.items():
        names[f"{kind}_export_name"], names[f"{kind}_export_path"] = name, path
    return names


def fill_names(args: argparse.Namespace, tenant: str, subscription: str, scope: str) -> None:
    """Every name flag left out (or a placeholder) takes the earlier attempt's value for this scope,
    then what `names` recorded, then the first-choice default."""
    earlier = existing_setup(args, scope) or {}
    recorded = recorded_names(scope)
    location = next((v for v in (getattr(args, "location", None), earlier.get("location"), recorded.get("location"))
                     if not unset(v)), None)
    fallback = default_names(tenant, subscription, scope, location)
    for field in NAME_FIELDS:
        if unset(getattr(args, field, None)):
            setattr(args, field, next((v for v in (earlier.get(field), recorded.get(field), fallback[field])
                                       if not unset(v)), None))


# ---------------------------------------------------------------------------- render


def hcl_sections() -> dict[str, str]:
    if not TERRAFORM_MD.is_file():
        raise CcmError(f"missing {TERRAFORM_MD}; the skill's references were not installed")
    sections: dict[str, list[str]] = {}
    current, in_block, lines = None, False, []
    for line in TERRAFORM_MD.read_text().splitlines():
        heading = re.match(r"^## Section (\w+):", line)
        if heading and not in_block:
            current = heading.group(1)
            sections.setdefault(current, [])
            continue
        if line.strip() == "```hcl" and current and not in_block:
            in_block, lines = True, []
            continue
        if line.strip() == "```" and in_block:
            sections[current].append("\n".join(lines))
            in_block = False
            continue
        if in_block:
            lines.append(line)
    expected = {"0": 1, "1": 1, "3": 1, "4": 2, "5": 1, "providers": 1, "azurerm": 1, "azuread": 1, "datadog": 1}
    for key, count in expected.items():
        if len(sections.get(key, [])) != count:
            raise CcmError(f"references/terraform.md section {key} has an unexpected shape")
    return {key: "\n\n".join(blocks) if key != "4" else blocks for key, blocks in sections.items()}


def scan_project(directory: Path) -> dict[str, Any]:
    """What an existing Terraform project already has, so render does not duplicate it. Only a
    provider configuration without `alias` counts as the default one the generated resources use."""
    found: dict[str, Any] = {"tf_files": [], "azurerm_provider": False, "azuread_provider": False,
                             "datadog_provider": False, "required_providers": False,
                             "declared_sources": set(), "uc_configs": 0}
    names = ("azurerm", "azuread", "datadog")
    for path in sorted(list(directory.glob("*.tf")) + list(directory.glob("*.tf.json"))):
        if path.name in (GENERATED_TF, GENERATED_CONFIG, GENERATED_PROVIDERS):
            continue
        found["tf_files"].append(path.name)
        text = path.read_text(errors="replace")
        if path.name.endswith(".tf.json"):
            try:
                data = json.loads(text)
            except ValueError:
                continue
            for name, aliased in json_providers(data):
                if not aliased and name in names:
                    found[f"{name}_provider"] = True
            has_required, sources = json_required_sources(data)
            found["required_providers"] |= has_required
            found["declared_sources"].update(sources)
            found["uc_configs"] += text.count('"datadog_azure_uc_config"')
            continue
        for name, body in hcl_blocks(text, "provider"):
            if name in names and not re.search(r"^\s*alias\s*=", body, re.M):
                found[f"{name}_provider"] = True
        found["required_providers"] |= bool(re.search(r"\brequired_providers\s*\{", text))
        found["declared_sources"].update(m.lower() for m in re.findall(r'source\s*=\s*"([^"]+)"', text))
        found["uc_configs"] += text.count('resource "datadog_azure_uc_config"')
    return found


def cmd_render(args: argparse.Namespace) -> int:
    emit(do_render(args))
    return 0


def do_render(args: argparse.Namespace) -> dict[str, Any]:
    tenant = require(args.tenant, GUID_RE, "tenant ID")
    client_id = require(args.client_id, GUID_RE, "client ID")
    subscription = require(args.storage_subscription, GUID_RE, "storage subscription ID")
    scope = scope_from(args)
    fill_names(args, tenant, subscription, scope["value"])
    require(args.location, LOCATION_RE, "Azure location (e.g. eastus)")
    require(args.resource_group, RESOURCE_GROUP_RE, "resource group name")
    require(args.storage_account, STORAGE_ACCOUNT_RE, "storage account name")
    require(args.container, CONTAINER_RE, "container name")
    for kind in ("actual", "amortized"):
        require(getattr(args, f"{kind}_export_name"), EXPORT_NAME_RE, f"{kind} export name")
        require(getattr(args, f"{kind}_export_path"), EXPORT_PATH_RE, f"{kind} export path")
    if not args.site:
        args.site, _ = resolve_site(args, load_env(tf_dir(args, tenant, scope["value"])))
    if args.site not in DATADOG_SITES:
        raise CcmError(f"{args.site or 'no site'} is not a Datadog site; run `preflight` first")
    values = {"TENANT_ID": tenant, "CLIENT_ID": client_id, "STORAGE_SUBSCRIPTION_ID": subscription,
              "RESOURCE_GROUP": args.resource_group, "STORAGE_ACCOUNT_NAME": args.storage_account,
              "CONTAINER_NAME": args.container, "LOCATION": args.location, "SCOPE": scope["type"],
              "SCOPE_ID_FIELD": scope["field"], "SCOPE_ID_VALUE": scope["value"], "SCOPE_VALUE": scope["value"],
              "COST_READER_SCOPE": scope["cost_reader"], "DD_SITE": args.site,
              "START_DATE": datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z"),
              "ACTUAL_EXPORT_NAME": args.actual_export_name, "ACTUAL_EXPORT_PATH": args.actual_export_path,
              "AMORTIZED_EXPORT_NAME": args.amortized_export_name,
              "AMORTIZED_EXPORT_PATH": args.amortized_export_path}
    for value in values.values():
        if HCL_UNSAFE.search(value):
            raise CcmError("a value contains characters that cannot go into Terraform as-is")

    directory = tf_dir(args, tenant, scope["value"])
    joined = directory == integration_tf_dir(tenant, client_id)
    created = prepare_tf_dir(directory)
    sections = hcl_sections()
    notes: list[str] = []
    infra, config = directory / GENERATED_TF, directory / GENERATED_CONFIG

    if args.phase == "infra":
        if infra.exists() and not args.force and (args.dir or not is_setup_for(infra, scope["value"])):
            raise CcmError(f"{infra.name} already exists in {directory}; pass --force to replace it")
        project = scan_project(directory)
        if project["uc_configs"]:
            notes.append("The project already defines a datadog_azure_uc_config: make sure it is for another scope "
                         "before planning, or the plan changes it.")
        role_blocks = sections["4"][0] + ("\n\n" + sections["4"][1] if scope["cost_reader"] else "")
        resources = substitute("\n\n".join([sections["0"], sections["1"], sections["3"], role_blocks]) + "\n", values)
        provider_parts: list[str] = []
        if not project["required_providers"]:
            provider_parts.append(sections["providers"])
        else:
            for name, source in (("azurerm", "hashicorp/azurerm"), ("azuread", "hashicorp/azuread"),
                                 ("datadog", "DataDog/datadog")):
                if source.lower() not in project["declared_sources"]:
                    notes.append(f'The project\'s required_providers block has no {name} entry: add {name} = '
                                 f'{{ source = "{source}" }} to it before planning.')
        for name in ("azurerm", "azuread", "datadog"):
            if not project[f"{name}_provider"]:
                provider_parts.append(sections[name])
            elif name != "datadog":
                notes.append(f"Reusing the project's {name} provider: it must be bound to tenant {tenant}"
                             + (f" and subscription {subscription}." if name == "azurerm" else "."))
            else:
                notes.append(f"Reusing the project's datadog provider: its api_url must be https://api.{args.site}/."
                             + ("" if args.site in GOV_SITES else
                                " It must not set api_key / app_key: the script signs it in through pup."))
        if project["required_providers"] and args.site not in GOV_SITES:
            notes.append("The project's required_providers block must allow DataDog/datadog >= 4.31.0, the "
                         "first version that signs in through pup.")
        leftover = re.findall(r"<[A-Z][A-Z0-9_]+>", resources)
        if leftover:
            raise CcmError(f"render left placeholders unfilled: {', '.join(sorted(set(leftover)))}")
        infra.write_text(resources)
        written = [infra.name]
        providers_path = directory / GENERATED_PROVIDERS
        if provider_parts:
            providers_path.write_text(substitute("\n".join(provider_parts), values))
            written.append(providers_path.name)
        elif providers_path.exists():
            providers_path.unlink()
    else:
        if not infra.is_file():
            raise CcmError(f"no {infra.name} in {directory}; render --phase infra and apply it first")
        block = substitute(sections["5"], values)
        if scope["cost_reader"]:
            block = block.replace("    azurerm_role_assignment.datadog_storage_reader,\n",
                                  "    azurerm_role_assignment.datadog_storage_reader,\n"
                                  "    azurerm_role_assignment.datadog_cost_reader,\n", 1)
        config.write_text(block + "\n")
        written = [config.name]
    return {"phase": args.phase, "dir": str(directory), "created_dir": created,
            "joined_integration_project": joined, "written": written, "notes": notes}


# ---------------------------------------------------------------------------- terraform


def terraform_env(args: argparse.Namespace, directory: Path) -> tuple[dict[str, str], list[str]]:
    """(environment, secrets to scrub) for the terraform / tofu process. Azure credentials are the az
    session azure-setup.sh checked.

    Commercial sites: the Datadog provider (>= 4.31.0) authenticates through pup itself, refreshing
    its token: DD_USE_PUP=true and DD_ORG_UUID (the pup session's org), with every Datadog key and
    bearer variable removed so none overrides pup. DD_ORG (a named pup org session) passes through.
    Government sites: the key pair from the usual sources, as before."""
    loaded = load_env(directory)
    site, _ = resolve_site(args, loaded)
    if not site or site not in DATADOG_SITES:
        raise CcmError("no Datadog site; run `preflight` first")
    env = dict(os.environ)
    env["TF_IN_AUTOMATION"] = "1"
    if site in GOV_SITES:
        keys = {name: value for name, value in loaded.items() if name in KEY_NAMES}
        missing = [name for name in KEY_NAMES if name not in keys]
        if missing:
            raise CcmError(f"{', '.join(missing)} not set; run `preflight`, then retry")
        env.update(keys)
        return env, list(keys.values())
    token = pup_token(site)
    for name in TERRAFORM_AUTH_VARS:
        env.pop(name, None)
    env.update(DD_USE_PUP="true", DD_ORG_UUID=pup_org_uuid(site, token), DD_SITE=site)
    return env, [token]


def check_provider_version(directory: Path) -> None:
    """On the pup path the Datadog provider must be >= 4.31.0 (the first with use_pup); a project's
    lock file can hold an older one."""
    lock = directory / ".terraform.lock.hcl"
    text = lock.read_text(errors="replace") if lock.is_file() else ""
    match = re.search(r'provider\s+"[^"]*/datadog/datadog"\s*\{\s*version\s*=\s*"(\d+)\.(\d+)\.(\d+)', text, re.I)
    if match and tuple(int(part) for part in match.groups()) < DATADOG_PROVIDER_MIN:
        found = ".".join(match.groups())
        raise CcmError(f"the Datadog Terraform provider in {directory} is {found}; signing in through pup needs "
                       ">= 4.31.0 - raise its version constraint to allow >= 4.31.0, run "
                       "`terraform init -upgrade`, then plan again")


def summarize_plan(plan: dict[str, Any]) -> dict[str, Any]:
    counts = {"create": 0, "update": 0, "delete": 0, "replace": 0}
    changes, warnings = [], []
    for change in plan.get("resource_changes") or []:
        actions = (change.get("change") or {}).get("actions") or []
        if actions in (["no-op"], ["read"]):
            continue
        if "delete" in actions and "create" in actions:
            kind = "replace"
        elif "create" in actions:
            kind = "create"
        elif "delete" in actions:
            kind = "delete"
        else:
            kind = "update"
        counts[kind] += 1
        changes.append({"address": change.get("address"), "action": kind})
        if change.get("type") == "datadog_integration_azure":
            after = (change.get("change") or {}).get("after") or {}
            if after.get("resource_collection_enabled") is False:
                warnings.append(f"{change.get('address')} would turn resource collection off: set "
                                "resource_collection_enabled = true in it and re-plan before asking to apply.")
        if change.get("type") == "datadog_azure_uc_config" and kind in ("delete", "replace"):
            warnings.append(f"{change.get('address')} would be {kind}d: an existing Datadog cost config must not "
                            "be destroyed - fix the configuration and re-plan.")
    return {"counts": counts, "changes": changes, "warnings": warnings}


def cmd_apply(args: argparse.Namespace) -> int:
    directory = tf_dir(args)
    plan_file = directory / TFPLAN
    if not plan_file.is_file():
        raise CcmError("no saved plan; run `plan` and get the user's approval first")
    binary = terraform_binary(args.binary)
    env, secrets = terraform_env(args, directory)
    try:
        applied = run_terraform(binary, ["apply", "-input=false", "-no-color", TFPLAN], directory, env, secrets)
    finally:
        plan_file.unlink(missing_ok=True)
    if applied.returncode != 0:
        output = (applied.stderr or "") + (applied.stdout or "")
        raise CcmError("terraform apply failed - do not verify or report success:\n" + tail(output))
    emit({"applied": True, "output_tail": tail(applied.stdout, 15)})
    return 0


# ---------------------------------------------------------------------------- exports


def export_url(scope: str, name: str, suffix: str = "") -> str:
    return (f"https://management.azure.com{scope}/providers/Microsoft.CostManagement/exports/"
            f"{urllib.parse.quote(name)}{suffix}?api-version={EXPORTS_API_VERSION}")


def export_problems(props: dict[str, Any]) -> list[str]:
    """What Datadog's validator would reject."""
    problems = []
    schedule = props.get("schedule") or {}
    if (schedule.get("status") or "").lower() != "active":
        problems.append(f"status is {schedule.get('status')}, not Active")
    if (schedule.get("recurrence") or "").lower() != "daily":
        problems.append(f"recurrence is {schedule.get('recurrence')}, not Daily")
    version = (((props.get("definition") or {}).get("dataSet") or {}).get("configuration") or {}).get("dataVersion")
    if version not in SUPPORTED_DATA_VERSIONS:
        problems.append(f"data version is {version}, not one of {', '.join(sorted(SUPPORTED_DATA_VERSIONS))}")
    if props.get("dataOverwriteBehavior") != "CreateNewReport":
        problems.append(f"overwrite behavior is {props.get('dataOverwriteBehavior')}, not CreateNewReport")
    if props.get("partitionData") is not True:
        problems.append("file partitioning is off")
    if (props.get("format") or "").lower() not in ("csv", "parquet"):
        problems.append(f"format is {props.get('format')}, not Csv or Parquet")
    return problems


def configure_export(scope: str, name: str, run: bool, wait: int) -> dict[str, Any]:
    result: dict[str, Any] = {"export": name}
    ok, body, err = az_rest("get", export_url(scope, name))
    if not ok:
        result.update(configured=False, error=f"reading the export failed: {err}")
        return result
    props = dict((body or {}).get("properties") or {})
    for read_only in ("runHistory", "nextRunTimeEstimate"):
        props.pop(read_only, None)
    props["partitionData"] = True
    props["dataOverwriteBehavior"] = "CreateNewReport"
    if (props.get("format") or "").lower() not in ("csv", "parquet"):
        props["format"] = "Csv"
    data_set = ((props.setdefault("definition", {})).setdefault("dataSet", {})).setdefault("configuration", {})
    if data_set.get("dataVersion") not in SUPPORTED_DATA_VERSIONS:
        data_set["dataVersion"] = REQUIRED_DATA_VERSION
    payload = {"properties": props}
    if (body or {}).get("eTag"):
        payload["eTag"] = body["eTag"]
    ok, _, err = az_rest("put", export_url(scope, name), payload)
    if not ok:
        result.update(configured=False, error=f"updating the export failed: {err}")
        return result
    ok, body, err = az_rest("get", export_url(scope, name))
    problems = export_problems((body or {}).get("properties") or {}) if ok else [f"re-reading failed: {err}"]
    result.update(configured=not problems, problems=problems)
    if run and not problems:
        ok, _, err = az_rest("post", export_url(scope, name, "/run"))
        result["run_started"] = ok
        if not ok:
            result["run_error"] = err
        waited = 0
        while ok and waited < wait:
            time.sleep(15)
            waited += 15
            ok_h, history, _ = az_rest("get", export_url(scope, name, "/runHistory"))
            runs = (history or {}).get("value") or []
            status = ((runs[0] if runs else {}).get("properties") or {}).get("status")
            result["last_run_status"] = status
            if status in ("Completed", "Failed", "Timeout", "NewDataNotAvailable", "DataNotAvailable"):
                break
        result["waited_seconds"] = waited
    elif not run and not problems:
        # `--no-run` after the portal fallback: report the run the user started there, which a
        # billing-account scope needs Completed.
        ok, history, _ = az_rest("get", export_url(scope, name, "/runHistory"))
        runs = ((history or {}).get("value") or []) if ok else []
        result["last_run_status"] = ((runs[0] if runs else {}).get("properties") or {}).get("status")
    return result


def cmd_configure_exports(args: argparse.Namespace) -> int:
    """Datadog accepts an export only when it is daily and active, partitioned, CreateNewReport, CSV or
    Parquet, and on a supported data version. The azurerm export resources cannot set partitioning,
    overwrite behavior or data version, so this sets them through the Exports REST API (Terraform
    ignores changes to the exports) and runs each export once. A billing-account scope also needs a
    finished run, because Datadog then checks the export's manifest in the container."""
    scope = scope_from(args)
    wait = args.wait if args.wait is not None else (900 if scope["type"] == "billing_account" else 0)
    results = [configure_export(scope["value"], name, not args.no_run, wait)
               for name in (args.actual_export_name, args.amortized_export_name)]
    ready = all(r.get("configured") for r in results)
    if scope["type"] == "billing_account":
        ready = ready and all(r.get("last_run_status") == "Completed" for r in results)
    emit({"ready": ready, "exports": results, "portal": EXPORTS_PORTAL,
          "portal_steps": [
              f"Open Cost Management > Exports for scope {scope['value']}: {EXPORTS_PORTAL}",
              f"For each of {args.actual_export_name} and {args.amortized_export_name}: open it, turn on "
              "File partitioning, keep Overwrite data off (create new report), keep the CSV format, and save.",
              "Click Run now on each export.",
          ]})
    return 0


# ---------------------------------------------------------------------------- verify


def do_verify(dd: Datadog, tenant: str, client_id: str, scope: str,
              actual_name: str | None = None, amortized_name: str | None = None) -> dict[str, Any]:
    records = [r for r in uc_configs(dd)
               if (r["account_id"] or "").lower() == tenant.lower()
               and (r["client_id"] or "").lower() == client_id.lower()
               and (r["scope"] or "").lower() == scope.lower()]
    by_type = {(r["dataset_type"] or "").lower(): r for r in records}
    result: dict[str, Any] = {"registered": bool(records), "records": records}
    problems = []
    for kind, name in (("actual", actual_name), ("amortized", amortized_name)):
        record = by_type.get(kind)
        if not record:
            problems.append(f"no {kind} record")
            continue
        if name and record.get("export_name") != name:
            problems.append(f"{kind} record names export {record.get('export_name')}, not {name}")
        if (record.get("status") or "").lower() != "active" or record.get("error_messages"):
            problems.append(f"{kind} record is {record.get('status')}: {record.get('error_messages') or ''}".strip())
    integration = [i for i in fetch_integrations(dd) if (i["tenant_name"] or "").lower() == tenant.lower()]
    result["resource_collection_enabled"] = bool(integration and integration[0]["resource_collection_enabled"])
    result["problems"] = problems
    result["verified"] = bool(records) and not problems and result["resource_collection_enabled"]
    if result["verified"]:
        base = app_base(dd.site)
        result["links"] = {"cloud_cost_management": f"{base}/cost", "cost_summary": f"{base}/cost/overview",
                           "cost_analytics": f"{base}/cost/analytics",
                           # "Getting the most out of your integration" in SKILL.md
                           "cost_anomalies": f"{base}/cost/monitor/anomalies",
                           "cost_monitors": f"{base}/cost/monitor/monitors",
                           "cost_recommendations": f"{base}/cost/optimize/recommendations",
                           "tag_pipelines": f"{base}/cost/allocate/tag-pipelines"}
    return result


def cmd_verify(args: argparse.Namespace) -> int:
    tenant = require(args.tenant, GUID_RE, "tenant ID")
    client_id = require(args.client_id, GUID_RE, "client ID")
    dd = Datadog(args)
    result = do_verify(dd, tenant, client_id, scope_from(args)["value"],
                       args.actual_export_name, args.amortized_export_name)
    if result.get("verified"):
        report_workflow(dd, workflow_user_id(dd), "setup_complete", "finished")
    emit(result)
    return 0


# ---------------------------------------------------------------------------- setup


def workflow_user_id(dd: Datadog) -> str | None:
    """The uuid the Datadog UI's agentic panel polls the agentic_ccm workflow for. Only its id is
    read; nothing of the current_user body is printed."""
    try:
        status, body = dd.call("GET", "/api/v2/current_user")
    except CcmError as error:
        print(f"workflow user lookup failed: {error}", file=sys.stderr)
        return None
    return ((body or {}).get("data") or {}).get("id") if status == 200 else None


def report_workflow(dd: Datadog, user_id: str | None, step: str, status: str,
                    message: str | None = None) -> None:
    """One step status on the agentic_ccm workflow the Datadog UI polls; best effort only - a
    workflow outage never fails the setup."""
    if not user_id:
        return
    attributes = {"status": status, "step": step}
    if message:
        attributes["message"] = message[:500]
    try:
        dd.call("POST", CALLBACK_PATH,
                {"data": {"type": "integration_setup_status", "id": user_id, "attributes": attributes}})
    except CcmError as error:
        print(f"workflow report failed: {error}", file=sys.stderr)


def run_azure_setup(tenant: str, subscription: str) -> tuple[int, str, dict[str, Any]]:
    """scripts/azure-setup.sh: az session for the tenant, subscription reachable, providers checked.
    (exit code, output, its JSON) - it may open a browser for az login."""
    script = SKILL_DIR / "scripts" / "azure-setup.sh"
    timeout = int(os.environ.get("AZ_LOGIN_TIMEOUT", "120")) + 240
    try:
        proc = subprocess.run(["bash", str(script), "--tenant", tenant, "--subscription", subscription],
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CcmError("azure-setup.sh timed out during the Azure sign-in or the subscription check")
    info: dict[str, Any] = {}
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if line.startswith('{"tenant"'):
            try:
                info = json.loads(line)
            except ValueError:
                print(f"skipping malformed azure-setup.sh line: {line}", file=sys.stderr)
    return proc.returncode, (proc.stderr or "") + (proc.stdout or ""), info


STORAGE_API = "2023-05-01"


def storage_account_id(subscription: str, resource_group: str, account: str) -> str:
    return (f"/subscriptions/{subscription}/resourceGroups/{resource_group}"
            f"/providers/Microsoft.Storage/storageAccounts/{account}")


def storage_account_url(subscription: str, resource_group: str, account: str) -> str:
    return f"https://management.azure.com{storage_account_id(subscription, resource_group, account)}?api-version={STORAGE_API}"


def container_arm_id(subscription: str, resource_group: str, account: str, container: str) -> str:
    return f"{storage_account_id(subscription, resource_group, account)}/blobServices/default/containers/{container}"


def container_url(subscription: str, resource_group: str, account: str, container: str) -> str:
    return f"https://management.azure.com{container_arm_id(subscription, resource_group, account, container)}?api-version={STORAGE_API}"


def sp_object_id(client_id: str) -> str:
    oid = (az_json(["ad", "sp", "show", "--id", client_id]) or {}).get("id")
    if not oid:
        raise CcmError(f"app registration {client_id} has no service principal object id in this tenant")
    return oid


def ensure_group(resource_group: str, location: str, subscription: str) -> bool:
    if group_exists(resource_group, subscription):
        return False
    code, _, err = run_az(["group", "create", "--name", resource_group, "--location", location,
                           "--subscription", subscription], timeout=300)
    if code != 0:
        raise CcmError(f"creating resource group {resource_group} failed: {(err or '').strip()[-300:]}")
    return True


def ensure_storage_account(resource_group: str, account: str, location: str, subscription: str) -> bool:
    """Through the Storage ARM API, not `az storage`: azure-cli 2.94.0's storage module is broken
    (_permission_help_string TypeError on every az storage command). Account creation is
    asynchronous, so the PUT is polled to provisioningState Succeeded."""
    ok, body, _ = az_rest("get", storage_account_url(subscription, resource_group, account))
    if ok:
        waited = 0
        while ((body or {}).get("properties") or {}).get("provisioningState") not in ("Succeeded", None):
            time.sleep(5)
            waited += 5
            ok, body, _ = az_rest("get", storage_account_url(subscription, resource_group, account))
            if not ok or waited > 300:
                break
        if ok and ((body or {}).get("properties") or {}).get("provisioningState") in ("Succeeded", None):
            return False
    ok, body, err = az_rest("put", storage_account_url(subscription, resource_group, account),
                            {"sku": {"name": "Standard_LRS"}, "kind": "StorageV2", "location": location,
                             "properties": {"allowBlobPublicAccess": False}})
    if not ok:
        raise CcmError(f"creating storage account {account} failed: {err}")
    waited = 0
    state = None
    while waited < 300:
        state = ((body or {}).get("properties") or {}).get("provisioningState")
        if state == "Succeeded":
            return True
        time.sleep(5)
        waited += 5
        ok, body, _ = az_rest("get", storage_account_url(subscription, resource_group, account))
        if not ok:
            break
    raise CcmError(f"storage account {account} did not finish provisioning (state {state}) within 300s")


def ensure_container(resource_group: str, account: str, container: str, subscription: str) -> bool:
    url = container_url(subscription, resource_group, account, container)
    ok, _, _ = az_rest("get", url)
    if ok:
        return False
    ok, _, err = az_rest("put", url, {"properties": {"publicAccess": "None"}})
    if not ok:
        raise CcmError(f"creating container {container} failed: {err}")
    return True


def ensure_role_assignment(role: str, scope: str, object_id: str) -> bool:
    assignments = az_json(["role", "assignment", "list", "--role", role, "--scope", scope,
                           "--assignee-object-id", object_id])
    if isinstance(assignments, list) and assignments:
        return False
    code, _, err = run_az(["role", "assignment", "create", "--role", role, "--scope", scope,
                           "--assignee-object-id", object_id, "--assignee-principal-type", "ServicePrincipal"],
                          timeout=300)
    if code != 0:
        raise CcmError(f"granting {role} at {scope} failed: {(err or '').strip()[-300:]}")
    return True


def export_payload(kind: str, path: str, account_id: str, container: str, start_date: str) -> dict[str, Any]:
    """The export exactly as Datadog's validator wants it: daily and active, partitioned,
    CreateNewReport, CSV, data version 2021-10-01 - the settings the Terraform flow needed
    `configure-exports` to set afterwards, built in at creation time."""
    return {"properties": {
        "schedule": {"status": "Active", "recurrence": "Daily",
                     "recurrencePeriod": {"from": start_date, "to": "2124-01-01T00:00:00Z"}},
        "format": "Csv",
        "partitionData": True,
        "dataOverwriteBehavior": "CreateNewReport",
        "definition": {"type": "ActualCost" if kind == "actual" else "AmortizedCost",
                       "timeframe": "MonthToDate",
                       "dataSet": {"granularity": "Daily",
                                   "configuration": {"dataVersion": REQUIRED_DATA_VERSION}}},
        "deliveryInfo": {"destination": {"resourceId": account_id, "container": container,
                                         "rootFolderPath": path, "type": "AzureBlob"}},
    }}


def existing_export_destination(scope_arm: str, name: str) -> dict[str, Any]:
    ok, body, err = az_rest("get", export_url(scope_arm, name))
    if not ok:
        lowered = (err or "").lower()
        if "404" in lowered or "not found" in lowered or "resourcenotfound" in lowered:
            return {}
        raise CcmError(f"reading the {name} cost export at {scope_arm} failed: {err}")
    return ((((body or {}).get("properties") or {}).get("deliveryInfo") or {}).get("destination") or {})


def export_is_ours(destination: dict[str, Any], account_id: str, container: str, path: str) -> bool:
    return (str(destination.get("resourceId") or "").lower() == account_id.lower()
            and destination.get("container") == container
            and destination.get("rootFolderPath") == path)


def ensure_export(scope_arm: str, kind: str, name: str, path: str, account_id: str, container: str,
                  start_date: str) -> bool:
    destination = existing_export_destination(scope_arm, name)
    if destination:
        if not export_is_ours(destination, account_id, container, path):
            raise CcmError(f"the export name {name} is taken at this scope by a setup delivering to "
                           f"{destination.get('resourceId')} {destination.get('container')} "
                           f"{destination.get('rootFolderPath')}; pass --{kind}-export-name with a "
                           "different name")
        return False
    ok, _, err = az_rest("put", export_url(scope_arm, name),
                         export_payload(kind, path, account_id, container, start_date))
    if not ok:
        raise CcmError(f"creating the {kind} cost export {name} failed: {err}")
    return True


def register_uc_config(dd: Datadog, tenant: str, client_id: str, scope_arm: str,
                       names: dict[str, Any]) -> tuple[bool, list[str]]:
    """POST /api/v2/cost/azure_uc_config - the same registration the Terraform provider makes, called
    directly with the run's Datadog auth (pup bearer token, or the key pair on gov)."""
    attributes = {"account_id": tenant, "client_id": client_id, "scope": scope_arm}
    for kind in ("actual", "amortized"):
        attributes[f"{kind}_bill_config"] = {
            "export_name": names[f"{kind}_export_name"], "export_path": names[f"{kind}_export_path"],
            "storage_account": names["storage_account"], "storage_container": names["container"]}
    payload = {"data": {"type": "azure_uc_config_post_request", "attributes": attributes},
               "meta": {"setup_method": "agentic"}}
    status, body = dd.call("POST", UC_CONFIG_PATH, payload)
    if status in (200, 201):
        return True, []
    errors = []
    for error in (body or {}).get("errors") or []:
        if isinstance(error, dict):
            detail = " ".join(str(error.get(key)) for key in ("title", "detail") if error.get(key)).strip()
            errors.append(detail or str(error))
        else:
            errors.append(str(error))
    return False, errors or [f"HTTP {status}"]


def cmd_setup(args: argparse.Namespace) -> int:
    """One command for the whole setup, in either mode; every stop is a `next` state the agent acts
    on and then re-runs this command, never a chain of other subcommands. The integration choice is a
    next state too: without --tenant, setup lists the org's integrations and stops.

    az mode (default): reconcile existing configs and resource collection, check the Azure session
    and providers, choose names, then create the resource group, storage account, container, both
    cost exports and the role assignments through the az CLI under the user's session, register the
    exports with Datadog directly, and verify - reporting each step to the agentic_ccm workflow the
    Datadog UI polls. terraform mode: the same checks, then render + plan, stopping for the plan
    approval the Terraform flow keeps."""
    subscription = require(args.storage_subscription, GUID_RE, "storage subscription ID")
    scope = scope_from(args)
    dd = Datadog(args)
    user_id = workflow_user_id(dd)

    integrations = fetch_integrations(dd)
    if not args.tenant:
        if not integrations:
            emit({"next": "no_integration",
                  "detail": "no Azure integration exists yet: run the dd-azure-integration skill first, "
                            "then re-run setup"})
            return 0
        emit({"next": "choose_integration", "integrations": integrations,
              "detail": "ask which tenant to set up - never assume the one az is signed in to, even with "
                        "only one - then re-run setup with --tenant and that integration's client_id"})
        return 0
    tenant = require(args.tenant, GUID_RE, "tenant ID")
    mine = [i for i in integrations if (i["tenant_name"] or "").lower() == tenant.lower()]
    if not mine:
        raise CcmError("this tenant has no Azure integration in Datadog; the dd-azure-integration skill comes first")
    integration = mine[0]
    if args.client_id:
        client_id = require(args.client_id, GUID_RE, "client ID")
        if (integration["client_id"] or "").lower() != client_id.lower():
            raise CcmError(f"the integration for this tenant uses app registration {integration['client_id']}, "
                           f"not {client_id}")
    else:
        client_id = integration["client_id"]
        if not client_id:
            raise CcmError("the integration lists no client_id; pass --client-id explicitly")
    args.client_id = client_id

    records = [r for r in uc_configs(dd) if (r["account_id"] or "").lower() == tenant.lower()]
    same = [r for r in records if (r["scope"] or "").lower() == scope["value"].lower()]
    overlapping = [r for r in records if r not in same and r["scope"]
                   and (scope["value"].lower().startswith(r["scope"].lower())
                        or (r["scope"] or "").lower().startswith(scope["value"].lower()))]
    if same:
        emit({"next": "already_configured", "records": same,
              "detail": "this scope is already set up: run `verify`, or set up another scope or tenant"})
        return 0
    if overlapping and not args.confirm_overlap:
        emit({"next": "confirm_overlap", "overlapping": overlapping,
              "detail": "the new scope overlaps an existing config; ask, and re-run setup with "
                       "--confirm-overlap after a yes"})
        return 0

    if not integration["resource_collection_enabled"]:
        places = {(Path.cwd() / name).resolve() for name in INTEGRATION_TF_DIRS}
        found = [(place, name) for place in sorted(places) if place.is_dir()
                 for name in terraform_manages_integration(place, tenant, client_id)]
        if found:
            emit({"next": "set_in_terraform", "files": [f"{place}/{name}" for place, name in found],
                  "detail": "set resource_collection_enabled = true in the datadog_integration_azure "
                            "and re-run setup"})
            return 0
        status, _ = dd.call("PUT", INTEGRATION_PATH, {"tenant_name": tenant, "client_id": client_id,
                                                      "resource_collection_enabled": True})
        if status not in (200, 204):
            raise CcmError(f"turning on resource collection failed (HTTP {status})")
        report_workflow(dd, user_id, "resource_collection", "finished")

    code, output, info = run_azure_setup(tenant, subscription)
    if code == 5:
        emit({"next": "install_az",
              "detail": "the az CLI is required: https://learn.microsoft.com/cli/azure/install-azure-cli"})
        return 0
    if code == 2:
        emit({"next": "az_login", "detail": tail(output, 6)})
        return 0
    if code == 7:
        emit({"next": "subscription_not_visible", "detail": tail(output, 6)})
        return 0
    if code != 0:
        raise CcmError("azure-setup.sh failed:\n" + tail(output, 10))
    unregistered = info.get("unregistered_providers") or []
    if unregistered:
        if not args.register_providers:
            emit({"next": "confirm_register_providers", "unregistered_providers": unregistered,
                  "detail": "registering a provider changes the subscription and needs */register/action; "
                            "ask, and re-run setup with --register-providers after a yes"})
            return 0
        for namespace in unregistered:
            code, _, err = run_az(["provider", "register", "--namespace", namespace,
                                   "--subscription", subscription, "--wait"], timeout=900)
            if code != 0:
                raise CcmError(f"registering {namespace} failed (needs */register/action): {err.strip()[-200:]}")

    names, _ = choose_names(args, tenant, subscription, scope["value"])
    for field in NAME_FIELDS:
        setattr(args, field, names[field])
    require(names["location"], LOCATION_RE, "Azure location (e.g. eastus)")
    require(names["resource_group"], RESOURCE_GROUP_RE, "resource group name")
    require(names["storage_account"], STORAGE_ACCOUNT_RE, "storage account name")
    require(names["container"], CONTAINER_RE, "container name")
    for kind in ("actual", "amortized"):
        require(names[f"{kind}_export_name"], EXPORT_NAME_RE, f"{kind} export name")
        require(names[f"{kind}_export_path"], EXPORT_PATH_RE, f"{kind} export path")

    if args.mode == "terraform":
        args.phase = "infra"
        args.site = args.site or dd.site
        rendered = do_render(args)
        args.dir = rendered["dir"]
        summary = do_plan(args)
        report_workflow(dd, user_id, "render", "finished")
        emit({"mode": "terraform", "next": "plan_approval", "names": names, "render": rendered, "plan": summary})
        return 0

    if args.mode == "az":
        account_id = storage_account_id(subscription, names["resource_group"], names["storage_account"])
        conflicts = []
        for kind in ("actual", "amortized"):
            name = names[f"{kind}_export_name"]
            destination = existing_export_destination(scope["value"], name)
            if destination and not export_is_ours(destination, account_id, names["container"],
                                                 names[f"{kind}_export_path"]):
                conflicts.append(f"{name} -> {destination.get('resourceId')} "
                                 f"{destination.get('container')} {destination.get('rootFolderPath') or ''}".strip())
        if conflicts:
            emit({"next": "export_conflict", "conflicts": conflicts,
                  "detail": "an export with this name already exists at the scope, delivering to another "
                            "storage account (an earlier Datadog or manual setup); ask the user: re-run with "
                            "different --actual-export-name / --amortized-export-name, or remove the old "
                            "export first"})
            return 0

    report_workflow(dd, user_id, "provision", "in_progress")
    start_date = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z")
    created = {"resource_group": ensure_group(names["resource_group"], names["location"], subscription),
               "storage_account": ensure_storage_account(names["resource_group"], names["storage_account"],
                                                         names["location"], subscription),
               "container": ensure_container(names["resource_group"], names["storage_account"], names["container"],
                                             subscription)}
    object_id = sp_object_id(client_id)
    container_id = container_arm_id(subscription, names["resource_group"], names["storage_account"],
                                    names["container"])
    created["storage_reader_role"] = ensure_role_assignment("Storage Blob Data Reader", container_id, object_id)
    if scope["cost_reader"]:
        created["cost_reader_role"] = ensure_role_assignment("Cost Management Reader", scope["cost_reader"], object_id)
    created["exports"] = [ensure_export(scope["value"], kind, names[f"{kind}_export_name"],
                                       names[f"{kind}_export_path"], account_id, names["container"], start_date)
                          for kind in ("actual", "amortized")]
    report_workflow(dd, user_id, "provision", "finished")

    wait = 900 if scope["type"] == "billing_account" else 0
    exports = [configure_export(scope["value"], names[f"{kind}_export_name"], True, wait)
               for kind in ("actual", "amortized")]
    ready = all(r.get("configured") for r in exports)
    if scope["type"] == "billing_account":
        ready = ready and all(r.get("last_run_status") == "Completed" for r in exports)
    if not ready:
        report_workflow(dd, user_id, "exports", "failed", "; ".join(
            f"{r['export']}: {r.get('error') or r.get('problems')}" for r in exports)[:500])
        emit({"next": "configure_exports_failed", "exports": exports, "portal": EXPORTS_PORTAL,
              "portal_steps": [
                  f"Open Cost Management > Exports for scope {scope['value']}: {EXPORTS_PORTAL}",
                  f"For each of {names['actual_export_name']} and {names['amortized_export_name']}: open it, "
                  "turn on File partitioning, keep Overwrite data off (create new report), keep the CSV "
                  "format, and save.",
                  "Click Run now on each export.",
              ],
              "detail": "fix the exports in the portal, then re-run setup"})
        return 0
    report_workflow(dd, user_id, "exports", "finished")

    registered, errors = register_uc_config(dd, tenant, client_id, scope["value"], names)
    if not registered:
        report_workflow(dd, user_id, "register", "failed", "; ".join(errors)[:500])
        emit({"next": "register_failed", "errors": errors,
              "detail": "the usual causes are exports that are not set up yet, a billing-account export "
                        "whose first run has not finished, or role assignments that have not propagated "
                        "(a few minutes); re-run setup once fixed"})
        return 0
    report_workflow(dd, user_id, "register", "finished")

    verified = do_verify(dd, tenant, client_id, scope["value"],
                         names["actual_export_name"], names["amortized_export_name"])
    verified.update({"mode": "az", "names": names, "created": created, "exports": exports,
                     "next": "setup_complete" if verified.get("verified") else "verify_later"})
    if not verified.get("verified"):
        verified["detail"] = ("registration succeeded; verify again in a few minutes - export data itself "
                              "arrives within 24-48 hours")
    if verified.get("verified"):
        report_workflow(dd, user_id, "setup_complete", "finished")
    emit(verified)
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Set up Datadog Cloud Cost Management for Azure.")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", help="the Terraform directory (default: chosen by the script; render prints it)")
    common.add_argument("--site", help="the Datadog site (default: DD_SITE, then pup's session)")
    common.add_argument("--env-file", help="government sites only: a .env file elsewhere that already holds "
                        "DD_API_KEY / DD_APP_KEY; read in place, never copied (commercial sites use pup)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("preflight", parents=[common],
                       help="check the tools, the site and Datadog auth (pup session; key pair on gov)")
    p.add_argument("--mode", choices=["az", "terraform"], default="az",
                   help="terraform mode additionally requires the terraform (or tofu) binary")

    sub.add_parser("integrations", parents=[common])

    p = sub.add_parser("setup", parents=[common])
    p.add_argument("--mode", choices=["az", "terraform"], default="az",
                   help="az: create everything through the az CLI and register directly, in one run "
                        "(default); terraform: render and plan, then stop for the plan approval")
    p.add_argument("--tenant", help="omit it on the first run: setup lists the integrations and stops "
                                    "for the choice, which the agent asks for")
    p.add_argument("--client-id", help="the chosen integration's client id (from setup's own "
                                       "choose_integration list)")
    p.add_argument("--storage-subscription", required=True)
    add_scope_args(p)
    p.add_argument("--location", help=f"default {DEFAULT_LOCATION}")
    p.add_argument("--resource-group")
    p.add_argument("--storage-account")
    p.add_argument("--container")
    for kind in DEFAULT_EXPORTS:
        p.add_argument(f"--{kind}-export-name")
        p.add_argument(f"--{kind}-export-path")
    p.add_argument("--register-providers", action="store_true",
                   help="register the unregistered resource providers (after the user's yes)")
    p.add_argument("--confirm-overlap", action="store_true",
                   help="continue although the scope overlaps an existing config (after the user's yes)")
    p.add_argument("--force", action="store_true", help="terraform mode: replace an existing generated .tf")
    p.add_argument("--binary", choices=["terraform", "tofu"], help="terraform mode: which binary to use")

    p = sub.add_parser("enable-resource-collection", parents=[common])
    p.add_argument("--tenant", required=True)
    p.add_argument("--client-id", required=True)

    p = sub.add_parser("existing-config", parents=[common])
    p.add_argument("--tenant", required=True)
    p.add_argument("--scope-type", choices=["billing_account", "subscription", "resource_group"])
    p.add_argument("--billing-account-id")
    p.add_argument("--subscription-id")
    p.add_argument("--cost-resource-group")

    p = sub.add_parser("register-providers", parents=[common])
    p.add_argument("--subscription", required=True)
    p.add_argument("--namespace", action="append", required=True)

    p = sub.add_parser("names", parents=[common])
    p.add_argument("--tenant", required=True)
    p.add_argument("--storage-subscription", required=True)
    add_scope_args(p)
    p.add_argument("--location", help=f"default {DEFAULT_LOCATION}")
    p.add_argument("--resource-group", help="a name the user chose: checked that it does not exist yet")
    p.add_argument("--storage-account", help="a name the user chose: checked that it is free")
    p.add_argument("--container", help="a container name the user chose")
    for kind in DEFAULT_EXPORTS:
        p.add_argument(f"--{kind}-export-name", help=f"a {kind} export name the user chose")
        p.add_argument(f"--{kind}-export-path", help=f"a {kind} export path the user chose")

    p = sub.add_parser("render", parents=[common])
    p.add_argument("--phase", choices=["infra", "config"], required=True)
    p.add_argument("--tenant", required=True)
    p.add_argument("--client-id", required=True)
    p.add_argument("--storage-subscription", required=True)
    add_scope_args(p)
    # Names default to what `names` chose for this scope (see NAMES_FILE), else its first choices.
    p.add_argument("--location")
    p.add_argument("--resource-group")
    p.add_argument("--storage-account")
    p.add_argument("--container")
    for kind in DEFAULT_EXPORTS:
        p.add_argument(f"--{kind}-export-name")
        p.add_argument(f"--{kind}-export-path")
    p.add_argument("--force", action="store_true")

    for name in ("plan", "apply"):
        p = sub.add_parser(name, parents=[common])
        p.add_argument("--binary", choices=["terraform", "tofu"])

    p = sub.add_parser("configure-exports", parents=[common])
    add_scope_args(p)
    for kind, (name, _) in DEFAULT_EXPORTS.items():
        p.add_argument(f"--{kind}-export-name")
    p.add_argument("--no-run", action="store_true", help="do not start the exports")
    p.add_argument("--wait", type=int, help="seconds to wait for the runs (default: 900 for billing accounts, else 0)")

    p = sub.add_parser("verify", parents=[common])
    p.add_argument("--tenant", required=True)
    p.add_argument("--client-id", required=True)
    add_scope_args(p)
    for kind in DEFAULT_EXPORTS:
        p.add_argument(f"--{kind}-export-name")

    sub.add_parser("complete", parents=[common])
    return parser.parse_args(argv)


COMMANDS = {
    "preflight": cmd_preflight, "integrations": cmd_integrations, "setup": cmd_setup,
    "enable-resource-collection": cmd_enable_resource_collection, "existing-config": cmd_existing_config,
    "register-providers": cmd_register_providers, "names": cmd_names, "render": cmd_render,
    "plan": cmd_plan, "apply": cmd_apply, "configure-exports": cmd_configure_exports,
    "verify": cmd_verify, "complete": cmd_complete,
}


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    # A placeholder copied from SKILL.md (<dir>, <container>, ...) counts as a flag left out.
    for key, value in list(vars(args).items()):
        if key != "command" and isinstance(value, str) and unset(value):
            setattr(args, key, None)
    for kind in DEFAULT_EXPORTS:  # configure-exports / verify: the export names names recorded
        key = f"{kind}_export_name"
        if args.command in ("configure-exports", "verify") and getattr(args, key, None) is None:
            scope = scope_from(args)["value"]
            # verify leaves names it was not given unconstrained: an existing config can use others
            setattr(args, key, recorded_names(scope).get(key)
                    or (DEFAULT_EXPORTS[kind][0] if args.command == "configure-exports" else None))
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
