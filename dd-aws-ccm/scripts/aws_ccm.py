#!/usr/bin/env python3
"""Set up Datadog Cloud Cost Management (CCM) for AWS - every call and file this skill makes.

The agent asks the user every question (SKILL.md says which, and that each one goes through
the host's native question tool); this script does everything else, one subcommand per step,
and prints one JSON object for the agent to read. It never asks anything itself.

AWS credentials come from scripts/aws-setup.sh (a copy of dd-aws-integration's), which SKILL.md
runs directly because it may open a browser; pass the profile it verified as --aws-profile.

Subcommands, in the order SKILL.md runs them:

  preflight                  Terraform/OpenTofu, the pup session (or, on a government site, the
                             Datadog key pair) and site, aws/jq
  accounts                   AWS accounts integrated with Datadog (role, resource collection)
  enable-resource-collection Turn on extended_collection (only after the user said yes)
  existing-config            Whether the account already has a Legacy CUR or CUR 2.0 config
  bucket-name                A free bucket name, plus the default region, prefix and export name
  create-stack               Quickstart: the pinned aws_cloud_cost CloudFormation stack through
                             the aws CLI, then the Datadog registration POST
  render                     Write datadog-ccm.tf (and providers) from references/terraform.md
  plan                       terraform init + plan -out=tfplan, summarized for the approval
  apply                      Apply that saved plan (only after the user approved it)
  verify                     Read the registration back and recheck resource collection
  complete                   Best-effort completion callback for the Datadog UI

Datadog is called through the user's pup session on commercial sites: each invocation takes a
fresh OAuth access token from `pup auth token` and sends it as `Authorization: Bearer`, and
Terraform's Datadog provider authenticates through pup itself (DD_USE_PUP=true plus DD_ORG_UUID,
provider >= 4.31.0) - so the whole run stays in pup's org. The token is never printed, written to
a file, put on a command line, or included in output.

Datadog for Government sites (ddog-gov.com, us2.ddog-gov.com) are not covered by pup: there the
script uses a DD_API_KEY / DD_APP_KEY pair the user supplies, from the environment, --env-file or
a git-ignored .env.local / .env, and passes the same pair to Terraform. No key is ever printed,
put on a command line, or passed to Terraform as a variable; it is sent only as a request header
from inside this process.

The HCL comes from references/terraform.md, read at run time, so the 116-column CUR 2.0
query and every section stay exactly as that file has them.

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
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

SKILL_DIR = Path(__file__).resolve().parent.parent
TERRAFORM_MD = SKILL_DIR / "references" / "terraform.md"

DATADOG_SITES = {
    "datadoghq.com", "us3.datadoghq.com", "us5.datadoghq.com", "datadoghq.eu",
    "ap1.datadoghq.com", "ap2.datadoghq.com", "uk1.datadoghq.com",
    "ddog-gov.com", "us2.ddog-gov.com",
}
# Government sites: pup does not cover them, so the user supplies a DD_API_KEY / DD_APP_KEY pair.
GOV_SITES = {"ddog-gov.com", "us2.ddog-gov.com"}
KEY_NAMES = ("DD_API_KEY", "DD_APP_KEY")
# Commercial sites authenticate through pup: v2 or later, with the scopes the endpoints below need.
PUP_MIN_MAJOR = 2
PUP_SCOPES = ("cloud_cost_management_read", "cloud_cost_management_write",
              "integrations_read", "manage_integrations")
# use_pup (DD_USE_PUP) first shipped in the Datadog provider 4.31.0.
DATADOG_PROVIDER_FLOOR = (4, 31)
DATADOG_PROVIDER_FLOOR_GOV = (4, 11)
# What a new report is created with. Nothing here is asked: the user only names one when they want to.
DEFAULT_BUCKET_REGION = "us-east-1"
DEFAULT_PREFIX = "dd-reports"
DEFAULT_EXPORT_NAME = "cost-and-usage-report"
ENV_FILES = (".env.local", ".env")

ACCOUNTS_PATH = "/api/v2/integration/aws/accounts"
LEGACY_CONFIG_PATH = "/api/v2/cost/aws_cur_config"
VALIDATE_CCM_PATH = "/api/v2/integration/aws/validate_ccm_config"
CALLBACK_PATH = "/api/unstable/integration/aws/workflow/agentic_ccm"
ACCOUNTS_PAGE_LIMIT = 100  # the endpoint has no pagination

EXPORT_NAME_RE = re.compile(r"^[A-Za-z0-9!\-_.*'()]+$")
BUCKET_NAME_RE = re.compile(r"^(?!xn--)(?!.*\.\.)[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
AWS_ACCOUNT_RE = re.compile(r"^\d{12}$")
# Values render writes into quoted HCL strings: nothing that ends the string or starts a template.
PREFIX_RE = re.compile(r"^[A-Za-z0-9!\-_.*'()/]+$")
ROLE_NAME_RE = re.compile(r"^[\w+=,.@-]{1,64}$")
REGION_RE = re.compile(r"^[a-z]{2}(?:-[a-z]+)+-\d$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
HCL_UNSAFE = re.compile(r'["\\\n\r]|\$\{|%\{')

TFPLAN = "tfplan"
GENERATED_TF = "datadog-ccm.tf"
DEFAULT_TF_DIR = "dd-aws-ccm"  # beside dd-aws-integration's ./dd-aws-integration, in the directory the skill runs from
TF_DIR_GITIGNORE = """# Written by the dd-aws-ccm skill: keep Terraform state, the saved plan and any Datadog keys out of git.
.terraform/
*.tfstate
*.tfstate.*
tfplan
.env
.env.local
"""
GENERATED_PROVIDERS = "datadog-ccm-providers.tf"

# The CloudFormation quickstart: the same pinned aws_cloud_cost templates the Datadog UI's CCM
# flow links to (CloudFormation is the product's recommended method there), driven through the
# aws CLI. The template creates the bucket, the bucket policy, the report (CUR 2.0 data export or
# legacy CUR definition) and attaches Datadog's read policy to the integration role; the script
# then registers the report with Datadog - the same calls the UI fires after the stack completes.
# Split cost allocation data has no template parameter (the template pins it off), so it stays a
# terraform-mode option. Upgrades mean bumping the version and both digests together.
CCM_TEMPLATE_BASE = "https://datadog-cloudformation-template.s3.amazonaws.com/aws_cloud_cost/v0.0.5"
CCM_TEMPLATES = {
    "cur2": ("cur2-main.yaml", "d867930cebc29c3a61fbb2b0ef377599cb7ef5cf1814921b22d30f9e2a08fcf6"),
    "legacy": ("main.yaml", "985d2506f21e4456e068099e1fffaa54f2be5aa1837191241e929e59af49788e"),
}
CCM_STACK_NAME = "DatadogCCMIntegration"
CCM_STACK_REGION = "us-east-1"  # the Data Exports endpoint only exists there
CCM_WAIT_SECONDS = 15 * 60
CCM_POLL_SECONDS = 10
CCM_LOOKUP_BUDGET = 3


SPLIT_COST_COLUMNS = (
    "split_line_item_actual_usage, split_line_item_net_split_cost, split_line_item_net_unused_cost, "
    "split_line_item_parent_resource_id, split_line_item_public_on_demand_split_cost, "
    "split_line_item_public_on_demand_unused_cost, split_line_item_reserved_usage, "
    "split_line_item_split_cost, split_line_item_split_usage, split_line_item_split_usage_ratio, "
    "split_line_item_unused_cost"
)
IAM_PRINCIPAL_COLUMN = "line_item_iam_principal"


class CcmError(Exception):
    """A failure the user should see as one plain sentence."""


# ---------------------------------------------------------------------------- output


def emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=False))


def fail(message: str) -> int:
    emit({"error": message})
    return 1


# ---------------------------------------------------------------------------- site / urls


def app_base(site: str) -> str:
    """The Datadog app host, which is not app.<site> on every site."""
    return {
        "datadoghq.com": "https://app.datadoghq.com",
        "datadoghq.eu": "https://app.datadoghq.eu",
        "ddog-gov.com": "https://app.ddog-gov.com",
    }.get(site, f"https://{site}")


# ---------------------------------------------------------------------------- pup


def pup_status() -> dict[str, Any]:
    """pup's session, when pup is installed (`authenticated`, `site`, `scopes`, `token_type`)."""
    pup = shutil.which("pup")
    if not pup:
        return {}
    try:
        proc = subprocess.run([pup, "auth", "status"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    text = proc.stdout or ""
    try:
        return json.loads(text[text.index("{"):]) if "{" in text else {}
    except ValueError:
        return {}


def pup_version() -> tuple[int, ...] | None:
    """pup's version as (major, minor), or None when it cannot be read."""
    pup = shutil.which("pup")
    if not pup:
        return None
    try:
        proc = subprocess.run([pup, "--version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"(\d+)\.(\d+)", proc.stdout or "")
    if proc.returncode or not match:
        return None
    return int(match.group(1)), int(match.group(2))


class PupTokenError(CcmError):
    """pup could not hand out a token: `transient` when it timed out, not when the session is bad."""

    def __init__(self, message: str, transient: bool = False):
        super().__init__(message)
        self.transient = transient


def pup_token() -> str:
    """A fresh OAuth access token from the pup session (pup refreshes it when needed). It stays in
    this process: never printed, written to a file, put on a command line, or included in output."""
    pup = shutil.which("pup")
    if not pup:
        raise PupTokenError("pup is not installed; run `preflight` first")
    try:
        proc = subprocess.run([pup, "auth", "token", "--no-envelope"], capture_output=True,
                              text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise PupTokenError("`pup auth token` timed out; retry shortly", transient=True)
    except OSError:
        raise PupTokenError("could not run `pup auth token`", transient=True)
    token = (proc.stdout or "").strip()
    if token.startswith("{"):
        try:
            token = str(json.loads(token).get("access_token") or "").strip()
        except (ValueError, AttributeError):
            token = ""
    if proc.returncode != 0 or not token or any(c.isspace() for c in token):
        # stdout/stderr are not relayed: they could hold part of a token.
        raise PupTokenError("pup has no usable session token; run `preflight` first")
    return token


def current_user(site: str, token: str, timeout: int = 20) -> tuple[int | None, Any]:
    """GET /api/v2/current_user with the pup token. /api/v1/validate is API-key-only (403 here)."""
    return request(site, "GET", "/api/v2/current_user", {"Authorization": f"Bearer {token}"},
                   timeout=timeout)


def org_uuid(body: Any) -> str | None:
    """The org UUID from a /api/v2/current_user response."""
    org = (((((body or {}).get("data") or {}).get("relationships") or {}).get("org") or {})
           .get("data") or {})
    value = org.get("id")
    return str(value) if value and UUID_RE.match(str(value)) else None


# ---------------------------------------------------------------------------- keys and site


ENV_FILE: Path | None = None  # set from --env-file: a file elsewhere that already holds the pair


INTEGRATION_TF_DIRS = ("dd-aws-integration", ".")  # where dd-aws-integration's Terraform may live


def integration_tf_dir(aws_account_id: str | None) -> Path | None:
    """The directory whose Terraform already manages this account's datadog_integration_aws_account
    (./dd-aws-integration from dd-aws-integration, or the working directory), if any. Without an
    account, any directory managing an AWS integration."""
    for name in INTEGRATION_TF_DIRS:
        place = (Path.cwd() / name).resolve()
        if not place.is_dir():
            continue
        for path in sorted(place.glob("*.tf")):
            text = path.read_text(errors="replace")
            if 'resource "datadog_integration_aws_account"' in text and (
                    aws_account_id is None or aws_account_id in text):
                return place
    return None


def tf_dir(args: argparse.Namespace, aws_account_id: str | None = None) -> Path:
    """The directory the Terraform files go in: --dir when given; else the Terraform project that
    already manages this account's Datadog integration, so CCM joins it (same providers, same
    state); else ./dd-aws-ccm, a directory of its own. If ./dd-aws-ccm already holds the CCM setup
    of another AWS account, the account gets ./dd-aws-ccm-<aws_account_id> instead."""
    if args.dir:
        return Path(args.dir).expanduser().resolve()
    integration = integration_tf_dir(aws_account_id)
    if integration:
        # A project managing several accounts holds one CCM setup: its datadog-ccm.tf and resource
        # addresses belong to the first account, so a second account gets a directory of its own.
        existing = integration / GENERATED_TF
        if not (aws_account_id and existing.is_file()
                and aws_account_id not in existing.read_text(errors="replace")):
            return integration
    default = Path.cwd() / DEFAULT_TF_DIR
    existing = default / GENERATED_TF
    if aws_account_id and existing.is_file() and aws_account_id not in existing.read_text(errors="replace"):
        return Path.cwd() / f"{DEFAULT_TF_DIR}-{aws_account_id}"
    return default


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


def env_sources(directory: Path) -> list[Path]:
    """Where DD_SITE and, on a government site, the key pair are read from, after the shell
    environment: --env-file, then the Terraform directory's .env.local and .env, then
    ./dd-aws-ccm's, then those of the directory the skill runs from."""
    sources = ([ENV_FILE] if ENV_FILE else []) + [directory / filename for filename in ENV_FILES]
    # A pair kept in ./dd-aws-ccm is also read by a second account's ./dd-aws-ccm-<id>.
    for extra in (Path.cwd() / DEFAULT_TF_DIR, Path.cwd() / "dd-aws-integration", Path.cwd()):
        if extra.resolve() != directory:
            sources += [extra / filename for filename in ENV_FILES]
    return sources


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
    else .env (the last two in the Terraform directory), each variable separately.

    The file is read in place, never copied: the keys only reach this process's requests and the
    environment Terraform runs in. They are never printed. The keys are used on government sites
    only; commercial sites authenticate through pup."""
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
        raw = error.read()
        try:
            return error.code, json.loads(raw) if raw else None
        except ValueError:
            return error.code, {"errors": [raw.decode("utf-8", "replace")]} if raw else None
    except (urllib.error.URLError, OSError):
        return None, None
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, None


class Datadog:
    """The Datadog API, in the same org Terraform uses: through a fresh pup token (fetched once per
    invocation) on commercial sites, through the user's key pair on government sites."""

    def __init__(self, args: argparse.Namespace):
        env = load_env(tf_dir(args))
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
        session = pup_status()
        if not session.get("authenticated"):
            raise CcmError("pup is not signed in; run `preflight` first")
        if session.get("site") and session["site"] != site:
            raise CcmError(f"pup is signed in to {session['site']}, not {site}; run `preflight` first")
        self.auth = "pup"
        self._headers = {"Authorization": f"Bearer {pup_token()}"}

    def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        status, parsed = request(self.site, method, path, self._headers, body)
        if status is None:
            raise CcmError(f"could not reach api.{self.site} for {method} {path}")
        return status, parsed


# ---------------------------------------------------------------------------- accounts


def summarize_account(item: dict[str, Any]) -> dict[str, Any]:
    attributes = item.get("attributes") or {}
    auth = attributes.get("auth_config") or {}
    resources = attributes.get("resources_config") or {}
    role = auth.get("role_name")
    return {
        "account_config_id": item.get("id"),
        "aws_account_id": attributes.get("aws_account_id"),
        "auth": "role" if role else ("access_keys" if auth.get("access_key_id") else "unknown"),
        "role_name": role,
        "tags": attributes.get("account_tags") or [],
        "extended_collection": bool(resources.get("extended_collection")),
    }


def fetch_accounts(dd: Datadog, aws_account_id: str | None) -> list[dict[str, Any]]:
    path = ACCOUNTS_PATH
    if aws_account_id:
        path += "?" + urllib.parse.urlencode({"aws_account_id": aws_account_id})
    status, body = dd.call("GET", path)
    if status != 200:
        raise CcmError(f"listing the Datadog AWS integration accounts failed (HTTP {status})")
    return [summarize_account(item) for item in (body or {}).get("data") or []]


def terraform_manages_integration(directory: Path, aws_account_id: str) -> list[str]:
    """Local .tf files that manage the account's datadog_integration_aws_account."""
    hits = []
    for path in sorted(directory.glob("*.tf")):
        text = path.read_text(errors="replace")
        if 'resource "datadog_integration_aws_account"' in text and aws_account_id in text:
            hits.append(path.name)
    return hits


# ---------------------------------------------------------------------------- aws cli


AWS_PROFILE: str | None = None  # set from --aws-profile: the profile aws-setup.sh verified


def aws_env() -> dict[str, str]:
    """The environment for aws and Terraform. aws-setup.sh reports "ambient" for credentials
    that are not a named profile (environment keys, an instance role): those need no AWS_PROFILE."""
    env = dict(os.environ)
    if AWS_PROFILE and AWS_PROFILE != "ambient":
        env["AWS_PROFILE"] = AWS_PROFILE
    return env


def run_aws(args: list[str]) -> tuple[int, str, str]:
    aws = shutil.which("aws")
    if not aws:
        raise CcmError("the aws CLI is not installed")
    try:
        proc = subprocess.run([aws, *args], capture_output=True, text=True, timeout=60, env=aws_env())
    except subprocess.TimeoutExpired:
        raise CcmError(f"aws {args[0]} timed out")
    return proc.returncode, proc.stdout, proc.stderr


def caller_account() -> str:
    code, out, _ = run_aws(["sts", "get-caller-identity", "--query", "Account", "--output", "text"])
    if code != 0:
        raise CcmError("no usable AWS credentials (aws sts get-caller-identity failed)")
    return out.strip()


def require_identity(aws_account_id: str) -> None:
    have = caller_account()
    if have != aws_account_id:
        raise CcmError(
            f"the AWS credentials are for account {have}, not {aws_account_id}; "
            "run scripts/aws-setup.sh --account <id> and pass the profile it verified as --aws-profile"
        )


def default_bucket_name(aws_account_id: str) -> str:
    return f"dd-cost-and-usage-reports-{aws_account_id}"


def bucket_state(name: str) -> str:
    """free / ours / taken, from head-bucket: 404 is free; 200 is ours; 403 is someone else's."""
    code, _, err = run_aws(["s3api", "head-bucket", "--bucket", name])
    if code == 0:
        return "ours"
    if "404" in err or "Not Found" in err or "NoSuchBucket" in err:
        return "free"
    if "403" in err or "Forbidden" in err:
        return "taken"
    raise CcmError(f"could not check whether bucket {name} is free")


def hcl_sections() -> dict[str, list[str]]:
    """The ```hcl block of each section in references/terraform.md, by section number (e.g. "1b": [block])."""
    if not TERRAFORM_MD.is_file():
        raise CcmError(f"missing {TERRAFORM_MD}; the skill's references were not installed")
    sections: dict[str, list[str]] = {}
    current = None
    in_block = False
    lines: list[str] = []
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
    for key in ("1a", "1b", "2a", "2b", "3", "4", "5a", "5b"):
        if len(sections.get(key, [])) != 1:
            raise CcmError(f"references/terraform.md section {key} has an unexpected shape")
    return sections


def add_provider(block: str, resource_line: str) -> str:
    return block.replace(resource_line, resource_line + "\n  provider = aws.bucket_region", 1)


def substitute(block: str, values: dict[str, str]) -> str:
    for placeholder, value in values.items():
        block = block.replace(f"<{placeholder}>", value)
    return block


PROVIDERS_TERRAFORM = """terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.47.0"
    }
    datadog = {
      source  = "DataDog/datadog"
      version = ">= 4.31.0"
    }
  }
}
"""

PROVIDER_AWS = """provider "aws" {
  region              = "us-east-1"<PROFILE_LINE>
  allowed_account_ids = ["<AWS_ACCOUNT_ID>"]
}
"""

PROVIDER_AWS_BUCKET_REGION = """provider "aws" {
  alias               = "bucket_region"
  region              = "<BUCKET_REGION>"<PROFILE_LINE>
  allowed_account_ids = ["<AWS_ACCOUNT_ID>"]
}
"""

PROVIDER_DATADOG = """provider "datadog" {
  api_url = "https://api.<DD_SITE>/"
}
"""


def scan_project(directory: Path, gov: bool = False) -> dict[str, Any]:
    """What an existing Terraform project already has, so render does not duplicate it. On a
    commercial site the Datadog provider authenticates through pup, which needs >= 4.31.0."""
    found: dict[str, Any] = {
        "tf_files": [], "aws_provider": False, "aws_bucket_region_alias": False,
        "datadog_provider": False, "cur_access_policy": False,
        "low_pins": [], "required_providers": False, "declared_sources": set(),
    }
    for path in sorted(list(directory.glob("*.tf")) + list(directory.glob("*.tf.json"))):
        if path.name in (GENERATED_TF, GENERATED_PROVIDERS):
            continue
        found["tf_files"].append(path.name)
        text = path.read_text(errors="replace")
        if re.search(r'provider\s+"aws"', text):
            found["aws_provider"] = True
            if re.search(r'alias\s*=\s*"bucket_region"', text):
                found["aws_bucket_region_alias"] = True
        if re.search(r'provider\s+"datadog"', text):
            found["datadog_provider"] = True
        if re.search(r"\brequired_providers\s*\{", text):
            found["required_providers"] = True
        found["declared_sources"].update(
            m.lower() for m in re.findall(r'source\s*=\s*"([^"]+)"', text))
        if '"DatadogCURAccess"' in text:
            found["cur_access_policy"] = True
        datadog_floor = DATADOG_PROVIDER_FLOOR_GOV if gov else DATADOG_PROVIDER_FLOOR
        for provider, floor in (("hashicorp/aws", (5, 47)), ("DataDog/datadog", datadog_floor)):
            pin = re.search(
                r'source\s*=\s*"' + re.escape(provider) + r'"\s*\n\s*version\s*=\s*"[~=<>! ]*(\d+)\.(\d+)', text)
            if pin and (int(pin.group(1)), int(pin.group(2))) < floor:
                found["low_pins"].append(f"{path.name}: {provider} pinned below {floor[0]}.{floor[1]}.0")
    return found


def validate_render_args(args: argparse.Namespace) -> None:
    if not AWS_ACCOUNT_RE.match(args.aws_account_id):
        raise CcmError("--aws-account-id must be the 12-digit AWS account number")
    if not args.role_name:
        raise CcmError("--role-name is required; take it from `accounts` (auth_config.role_name), never guess it")
    if args.report_type == "cur2" and not args.account_config_id:
        raise CcmError("--account-config-id (the Datadog account config UUID) is required for CUR 2.0")
    if not args.site:
        args.site, _ = resolve_site(args, load_env(tf_dir(args, args.aws_account_id)))
    if args.site not in DATADOG_SITES:
        raise CcmError(f"{args.site or 'no site'} is not a Datadog site; run `preflight` first")
    # Every run creates a new report in a new bucket, so the names are always defaulted.
    if not args.bucket_name:
        args.bucket_name = default_bucket_name(args.aws_account_id)
    if not EXPORT_NAME_RE.match(args.export_name):
        raise CcmError("the export name may only contain letters, digits and ! - _ . * ' ( )")
    if not args.prefix or args.prefix.startswith("/") or args.prefix.endswith("/"):
        raise CcmError("the export path prefix must not be empty, start with / or end with /")
    if not BUCKET_NAME_RE.match(args.bucket_name):
        raise CcmError("the bucket name does not follow S3 bucket naming rules")
    if args.report_type == "legacy" and (args.split_cost_allocation or args.iam_principal):
        raise CcmError("the optional data additions only apply to CUR 2.0")
    if not PREFIX_RE.match(args.prefix):
        raise CcmError("the export path prefix may only contain letters, digits, / and ! - _ . * ' ( )")
    if not ROLE_NAME_RE.match(args.role_name):
        raise CcmError("--role-name is not a valid IAM role name; take it from `accounts`")
    if not REGION_RE.match(args.bucket_region):
        raise CcmError(f"{args.bucket_region} is not an AWS region")
    if args.account_config_id and not UUID_RE.match(args.account_config_id):
        raise CcmError("--account-config-id must be the Datadog account config UUID from `accounts`")
    for name, value in (("bucket name", args.bucket_name), ("export name", args.export_name),
                        ("prefix", args.prefix), ("role name", args.role_name), ("site", args.site)):
        if HCL_UNSAFE.search(value):
            raise CcmError(f"the {name} contains characters that cannot go into Terraform as-is")


def render_files(args: argparse.Namespace) -> dict[str, Any]:
    directory = tf_dir(args, args.aws_account_id)
    created = prepare_tf_dir(directory)
    out = directory / GENERATED_TF
    # A rerun regenerates this account's own file in a directory the script chose. Replacing a file
    # in a directory the user passed, or one that holds another account's setup, needs --force.
    if out.exists() and not args.force and (
            args.dir or args.aws_account_id not in out.read_text(errors="replace")):
        raise CcmError(f"{out.name} already exists in {directory}; pass --force to replace it")

    sections = hcl_sections()
    gov = args.site in GOV_SITES
    project = scan_project(directory, gov)
    off_region = args.bucket_region != "us-east-1"
    values = {
        "AWS_ACCOUNT_ID": args.aws_account_id,
        "AWS_ACCOUNT_CONFIG_ID": args.account_config_id or "",
        "DATADOG_INTEGRATION_ROLE_NAME": args.role_name,
        "EXPORT_NAME": args.export_name,
        "BUCKET_NAME": args.bucket_name,
        "EXPORT_PATH_PREFIX": args.prefix,
        "BUCKET_REGION": args.bucket_region,
        "DD_SITE": args.site,
    }
    notes: list[str] = []
    blocks: list[str] = []

    # Section 1a / 1b: a new bucket and its delivery policy
    for section, header in (("1a", 'resource "aws_s3_bucket" "cur_bucket" {'),
                            ("1b", 'resource "aws_s3_bucket_policy" "cur_bucket" {')):
        block = sections[section][0]
        if off_region:
            block = add_provider(block, header)
        blocks.append(block)

    # Section 2: the new report
    if args.report_type == "legacy":
        blocks.append(sections["2a"][0])
    else:
        block = sections["2b"][0]
        extra = []
        if args.split_cost_allocation:
            block = block.replace('INCLUDE_SPLIT_COST_ALLOCATION_DATA    = "FALSE"',
                                  'INCLUDE_SPLIT_COST_ALLOCATION_DATA    = "TRUE"', 1)
            extra.append(SPLIT_COST_COLUMNS)
            notes.append("Split cost allocation data is on: the user must also opt in to AWS Split Cost "
                         "Allocation in Cost Explorer preferences, or the columns stay empty.")
        if args.iam_principal:
            block = block.replace('INCLUDE_MANUAL_DISCOUNT_COMPATIBILITY = "FALSE"',
                                  'INCLUDE_MANUAL_DISCOUNT_COMPATIBILITY = "FALSE"\n'
                                  '          INCLUDE_IAM_PRINCIPAL_DATA            = "TRUE"', 1)
            extra.append(IAM_PRINCIPAL_COLUMN)
            notes.append("IAM principal data is on: AWS only fills line_item_iam_principal from 2026-04-08.")
        if extra:
            block = block.replace(" FROM COST_AND_USAGE_REPORT", ", " + ", ".join(extra) + " FROM COST_AND_USAGE_REPORT", 1)
        blocks.append(block)

    # Sections 3 and 4
    if project["cur_access_policy"]:
        notes.append("The project already defines a DatadogCURAccess policy: a second one collides. Update "
                     "the existing policy with the missing actions, or rename this one, before planning.")
    blocks.append(sections["3"][0])
    blocks.append(sections["4"][0])

    # Section 5
    if args.report_type == "legacy":
        blocks.append(sections["5a"][0])
    else:
        block = sections["5b"][0]
        block = block.replace("depends_on = [aws_iam_role_policy_attachment.datadog_cur_access]",
                              "depends_on = [aws_iam_role_policy_attachment.datadog_cur_access, "
                              "aws_bcmdataexports_export.datadog_cur]", 1)
        blocks.append(block)

    resources = substitute("\n\n".join(blocks) + "\n", values)

    # Providers: only what the project does not already have.
    provider_parts: list[str] = []
    if not project["required_providers"]:
        provider_parts.append(PROVIDERS_TERRAFORM)
    else:
        # A module allows one required_providers block, so a missing source has to go into the project's.
        for name, source, version in (("aws", "hashicorp/aws", "5.47.0"), ("datadog", "DataDog/datadog", "4.31.0")):
            if source.lower() not in project["declared_sources"]:
                notes.append(f'The project\'s required_providers block has no {name} entry: add '
                             f'{name} = {{ source = "{source}", version = ">= {version}" }} to it before '
                             f"planning. Terraform allows only one required_providers block, so render "
                             f"cannot add a second, and without it Terraform looks for hashicorp/{name}.")
    if not project["aws_provider"]:
        provider_parts.append(PROVIDER_AWS)
    else:
        notes.append(f'Reusing the project\'s aws provider: make sure it has allowed_account_ids = '
                     f'["{args.aws_account_id}"] and region us-east-1 (or an alias for it), and check '
                     'its version pin is >= 5.47.0 for CUR 2.0.')
    if off_region and not project["aws_bucket_region_alias"]:
        provider_parts.append(PROVIDER_AWS_BUCKET_REGION)
        if project["aws_provider"]:
            notes.append("Added an aws provider alias bucket_region: copy the project's profile / "
                         "assume_role settings into it, since an alias does not inherit them.")
    if not project["datadog_provider"]:
        provider_parts.append(PROVIDER_DATADOG)
    else:
        notes.append(f"Reusing the project's datadog provider: its api_url must be https://api.{args.site}/"
                     + ("." if gov else ", and it must not set api_key / app_key: the script has it "
                        "authenticate through pup (DD_USE_PUP, DD_ORG_UUID)."))
    for pin in project["low_pins"]:
        notes.append(f"{pin}: raise it and run `terraform init -upgrade` (CUR 2.0 needs aws >= 5.47.0; "
                     + ("datadog >= 4.11.0), or use Legacy CUR." if gov else
                        "authenticating through pup needs datadog >= 4.31.0)."))

    leftover = re.findall(r"<[A-Z][A-Z0-9_]+>", resources)
    if leftover:
        raise CcmError(f"render left placeholders unfilled: {', '.join(sorted(set(leftover)))}")

    out.write_text(resources)
    written = [out.name]
    providers_path = directory / GENERATED_PROVIDERS
    if provider_parts:
        profile_line = f'\n  profile             = "{AWS_PROFILE}"' if AWS_PROFILE and AWS_PROFILE != "ambient" else ""
        providers_path.write_text(substitute("\n".join(provider_parts), values).replace("<PROFILE_LINE>", profile_line))
        written.append(providers_path.name)
    elif providers_path.exists():
        providers_path.unlink()

    return {
        "dir": str(directory),
        "created_dir": created,
        "joined_integration_project": directory == integration_tf_dir(args.aws_account_id),
        "written": written,
        "scenario": "new bucket + new report",
        "report_type": args.report_type,
        "existing_project_files": project["tf_files"],
        "notes": notes,
    }


# ---------------------------------------------------------------------------- terraform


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


def terraform_env(args: argparse.Namespace, directory: Path) -> tuple[dict[str, str], list[str]]:
    """The environment Terraform runs in, and the secrets to scrub from its output.

    Commercial site: the Datadog provider authenticates through pup itself (DD_USE_PUP=true plus
    the org's DD_ORG_UUID; it runs `pup auth token` and refreshes), with no DD_API_KEY, DD_APP_KEY
    or DD_BEARER_TOKEN in its environment. DD_ORG (a named pup org session) passes through.
    Government site: the user's key pair, as the provider's DD_API_KEY / DD_APP_KEY."""
    loaded = load_env(directory)
    site, _ = resolve_site(args, loaded)
    if not site or site not in DATADOG_SITES:
        raise CcmError("no Datadog site; run `preflight` first")
    env = aws_env()
    env["TF_IN_AUTOMATION"] = "1"
    if site in GOV_SITES:
        keys = {name: value for name, value in loaded.items() if name in KEY_NAMES}
        missing = [name for name in KEY_NAMES if name not in keys]
        if missing:
            raise CcmError(f"{', '.join(missing)} not set; run `preflight`, then retry")
        env.update(keys)
        return env, list(keys.values())
    dd = Datadog(args)  # checks the pup session is signed in to this site, and takes a fresh token
    token = dd._headers["Authorization"].removeprefix("Bearer ")
    status, body = dd.call("GET", "/api/v2/current_user")
    if status in (401, 403):
        raise CcmError("pup's session was refused by Datadog; run `preflight` first")
    uuid = org_uuid(body) if status == 200 else None
    if not uuid:
        raise CcmError(f"could not read the Datadog org from /api/v2/current_user (HTTP {status}); retry shortly")
    for name in ("DD_API_KEY", "DD_APP_KEY", "DD_BEARER_TOKEN"):
        env.pop(name, None)
    env["DD_USE_PUP"] = "true"
    env["DD_ORG_UUID"] = uuid
    return env, [token]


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


def summarize_plan(plan: dict[str, Any]) -> dict[str, Any]:
    counts = {"create": 0, "update": 0, "delete": 0, "replace": 0}
    changes = []
    warnings = []
    for change in plan.get("resource_changes") or []:
        actions = (change.get("change") or {}).get("actions") or []
        if actions == ["no-op"] or actions == ["read"]:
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
        if change.get("type") == "datadog_integration_aws_account":
            after = (change.get("change") or {}).get("after") or {}
            for resources in after.get("resources_config") or []:
                if resources.get("extended_collection") is False:
                    warnings.append(f"{change.get('address')} would turn resource collection off: set "
                                    "extended_collection = true in it and re-plan before asking to apply.")
    return {"counts": counts, "changes": changes, "warnings": warnings}


# ---------------------------------------------------------------------------- commands


def cmd_preflight(args: argparse.Namespace) -> int:
    """Commercial sites: pup v2+, signed in to the resolved site, with the scopes this skill's
    endpoints need, and a token Datadog accepts (GET /api/v2/current_user). Terraform's Datadog
    provider authenticates through the same pup session, so everything lands in one org.

    Government sites: pup does not cover them, so a DD_API_KEY / DD_APP_KEY pair the user supplies
    (environment, --env-file, .env.local or .env), checked with /api/v1/validate and current_user."""
    directory = tf_dir(args, None) if args.dir else (integration_tf_dir(None) or tf_dir(args))
    env = load_env(directory)
    pup = pup_status()
    version = pup_version()
    site, site_source = resolve_site(args, env)
    result: dict[str, Any] = {
        "terraform": shutil.which("terraform"),
        "tofu": shutil.which("tofu"),
        "aws_cli": bool(shutil.which("aws")),
        "jq": bool(shutil.which("jq")),
        "pup": {"installed": bool(shutil.which("pup")),
                "version": ".".join(map(str, version)) if version else None,
                "authenticated": bool(pup.get("authenticated")), "site": pup.get("site")},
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
    gov = site in GOV_SITES
    result["government_site"] = gov

    if gov:
        # pup does not cover government sites: the user supplies the key pair.
        result["auth"] = "keys"
        result["keys"] = {name: ("set" if name in env else "unset") for name in KEY_NAMES}
        result["key_sources"] = key_sources(directory)
        result["env_file"] = str(ENV_FILE) if ENV_FILE else None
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

    # Commercial site: everything goes through the user's pup session.
    result["auth"] = "pup"
    if not result["pup"]["installed"] or version is None or version[0] < PUP_MIN_MAJOR:
        if not site:
            return done("ask_site")  # a government site would need no pup at all
        return done("install_pup")
    if not pup.get("authenticated"):
        result["login_command"] = (f"DD_SITE={site} pup auth login" if site else "pup auth login")
        return done("pup_login")
    if not site:
        return done("ask_site")
    if pup.get("site") and pup["site"] != site:
        result["login_command"] = f"DD_SITE={site} pup auth login"
        return done("pup_wrong_site")
    if pup.get("token_type") == "bearer":
        scopes = {item for item in pup.get("scopes") or [] if isinstance(item, str)}
        missing = [scope for scope in PUP_SCOPES if scope not in scopes]
        if missing:
            result["missing_scopes"] = missing
            result["login_command"] = f"DD_SITE={site} pup auth login --extra-scopes {','.join(missing)}"
            return done("pup_scopes_missing")
    try:
        token = pup_token()
    except PupTokenError as error:
        if error.transient:
            raise CcmError(f"{error}; this is not a sign-in problem - retry preflight shortly")
        result["login_command"] = f"DD_SITE={site} pup auth login"
        return done("pup_login")
    user, _ = current_user(site, token)
    result["current_user_status"] = user
    if user == 200:
        return done("continue")
    if user in (401, 403):
        result["login_command"] = f"DD_SITE={site} pup auth login"
        return done("pup_login")
    # A timeout, rate limit or outage says nothing about the session: never ask to sign in again.
    raise CcmError(f"could not check the pup session with Datadog (current_user HTTP {user}); "
                   "this is not a sign-in problem - retry preflight shortly")


def cmd_accounts(args: argparse.Namespace) -> int:
    accounts = fetch_accounts(Datadog(args), args.aws_account_id)
    emit({
        "accounts": accounts,
        "count": len(accounts),
        # The endpoint has no pagination: at the limit, ask for the 12-digit ID instead.
        "truncated": args.aws_account_id is None and len(accounts) >= ACCOUNTS_PAGE_LIMIT,
    })
    return 0


def cmd_enable_resource_collection(args: argparse.Namespace) -> int:
    places = {(Path.cwd() / name).resolve() for name in INTEGRATION_TF_DIRS} | {tf_dir(args, args.aws_account_id)}
    found = [(place, name) for place in sorted(places) if place.is_dir()
             for name in terraform_manages_integration(place, args.aws_account_id)]
    if found:
        ccm_dir = tf_dir(args, args.aws_account_id)
        terraform_dirs = sorted({str(place) for place, _ in found})
        emit({"action": "set_in_terraform", "files": [f"{place}/{name}" for place, name in found],
              "terraform_dirs": terraform_dirs,
              # The CCM files may go to a directory of their own (a shared project that already holds
              # another account's CCM): then this edit needs its own approved plan and apply there.
              "separate_from_ccm_dir": [d for d in terraform_dirs if d != str(ccm_dir)],
              "detail": "Terraform manages this integration: set extended_collection = true in its "
                        "resources_config instead of patching, or the next apply turns it back off."})
        return 0
    body = {"data": {"type": "account", "attributes": {"resources_config": {"extended_collection": True}}}}
    status, response = Datadog(args).call("PATCH", f"{ACCOUNTS_PATH}/{args.account_config_id}", body)
    enabled = bool(((((response or {}).get("data") or {}).get("attributes") or {})
                    .get("resources_config") or {}).get("extended_collection"))
    if status != 200 or not enabled:
        raise CcmError(f"turning on resource collection failed (HTTP {status})")
    emit({"action": "enabled", "extended_collection": True})
    return 0


def cmd_existing_config(args: argparse.Namespace) -> int:
    result: dict[str, Any] = {}
    dd = Datadog(args)
    status, body = dd.call("GET", LEGACY_CONFIG_PATH)
    if status != 200:
        raise CcmError(f"reading Legacy CUR configs failed (HTTP {status}); a failed read is not 'none'")
    legacy = []
    for item in (body or {}).get("data") or []:
        attributes = item.get("attributes") or {}
        if str(attributes.get("account_id")) == args.aws_account_id:
            legacy.append({key: attributes.get(key) for key in
                           ("bucket_name", "bucket_region", "report_name", "report_prefix", "status")})
    result["legacy"] = legacy

    status, body = dd.call("GET", f"{ACCOUNTS_PATH}/{args.account_config_id}/ccm_config")
    if status == 200:
        configs = (((body or {}).get("data") or {}).get("attributes") or {}).get("data_export_configs") or []
        result["cur2"] = configs
    elif status == 404:
        result["cur2"] = []
    elif status == 403:
        result["cur2"] = None
        result["cur2_forbidden"] = True
    else:
        raise CcmError(f"reading the CUR 2.0 config failed (HTTP {status})")

    if legacy or result.get("cur2"):
        result["state"] = "configured"
        result["format"] = "CUR 2.0" if result.get("cur2") else "Legacy CUR"
    elif result.get("cur2_forbidden"):
        result["state"] = "unknown_cur2_forbidden"
    else:
        result["state"] = "none"
    emit(result)
    return 0


def existing_report_names() -> tuple[set[str], bool]:
    """Names of the account's CUR 2.0 exports and Legacy CURs (both in us-east-1), and whether both
    lists could be read. AWS refuses a second report with the same name, and Datadog's own config
    check cannot see a report Datadog does not know about."""
    names: set[str] = set()
    complete = True
    for command, key, field in (
            (["bcm-data-exports", "list-exports", "--region", "us-east-1", "--output", "json"], "Exports", "ExportName"),
            (["cur", "describe-report-definitions", "--region", "us-east-1", "--output", "json"],
             "ReportDefinitions", "ReportName")):
        code, out, _ = run_aws(command)
        if code != 0:
            complete = False
            continue
        try:
            names.update(item.get(field) for item in json.loads(out or "{}").get(key) or [] if item.get(field))
        except ValueError:
            complete = False
    return names, complete


def free_export_name(wanted: str | None) -> dict[str, Any]:
    """An export name no existing report uses: the user's choice (refused if taken) or the default,
    with a numbered suffix when the default is taken."""
    taken, complete = existing_report_names()
    result: dict[str, Any] = {"export_name_checked": complete}
    if not complete:
        result["export_name_note"] = ("could not list the account's existing reports (needs "
                                      "bcm-data-exports:ListExports and cur:DescribeReportDefinitions); "
                                      "if apply says the report name already exists, rerun with another name")
    if wanted:
        if not EXPORT_NAME_RE.match(wanted):
            raise CcmError("the export name may only contain letters, digits and ! - _ . * ' ( )")
        if wanted in taken:
            raise CcmError(f"a report named {wanted} already exists in this account; this setup always "
                           "creates a new report, so ask for another name or use the default")
        result["export_name"] = wanted
        return result
    for attempt in range(0, 10):
        name = DEFAULT_EXPORT_NAME if attempt == 0 else f"{DEFAULT_EXPORT_NAME}-{attempt + 1}"
        if name not in taken:
            result["export_name"] = name
            return result
    raise CcmError("no free report name among cost-and-usage-report and its numbered variants")


def cmd_bucket_name(args: argparse.Namespace) -> int:
    """The names a new report is created with, so none has to be asked for: a free bucket and a
    report name no existing CUR 2.0 export or Legacy CUR in the account uses.

    The bucket is dd-cost-and-usage-reports-<account>; S3 names are global, so when that name is
    taken - by another account, or by a bucket left over in this one - a numbered suffix is added
    until a free name is found. A name the user chose (--bucket-name) is checked instead, and
    refused when it already exists: every run creates a new bucket, so it cannot be reused."""
    require_identity(args.aws_account_id)
    if args.bucket_name:
        if not BUCKET_NAME_RE.match(args.bucket_name):
            raise CcmError("the bucket name does not follow S3 bucket naming rules")
        state = bucket_state(args.bucket_name)
        if state != "free":
            raise CcmError(f"bucket {args.bucket_name} already exists ({'in this account' if state == 'ours' else 'in another account'}); "
                           "this setup always creates a new bucket, so ask for another name or use the default")
        emit({"bucket_name": args.bucket_name, "bucket_region": DEFAULT_BUCKET_REGION, "prefix": DEFAULT_PREFIX,
              **free_export_name(args.export_name), "checked": [{"name": args.bucket_name, "state": state}]})
        return 0
    base = default_bucket_name(args.aws_account_id)
    checked = []
    for attempt in range(0, 10):
        name = base if attempt == 0 else f"{base}-{attempt + 1}"
        state = bucket_state(name)
        checked.append({"name": name, "state": state})
        if state == "free":
            emit({"bucket_name": name, "bucket_region": DEFAULT_BUCKET_REGION, "prefix": DEFAULT_PREFIX,
                  **free_export_name(args.export_name), "checked": checked})
            return 0
    raise CcmError(f"no free bucket name among {', '.join(c['name'] for c in checked)}")


def cmd_render(args: argparse.Namespace) -> int:
    validate_render_args(args)
    emit(render_files(args))
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    directory = tf_dir(args)
    if not any(directory.glob("*.tf")):
        raise CcmError(f"no Terraform files in {directory}; run `render` first and pass its `dir` as --dir")
    binary = terraform_binary(args.binary)
    env, secrets = terraform_env(args, directory)
    init = run_terraform(binary, ["init", "-input=false", "-no-color"], directory, env, secrets)
    if init.returncode != 0:
        raise CcmError("terraform init failed:\n" + tail(init.stderr or init.stdout))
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
    emit(summary)
    return 0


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
        raise CcmError("terraform apply failed - do not verify or report success:\n"
                       + tail(applied.stderr or applied.stdout))
    emit({"applied": True, "output_tail": tail(applied.stdout, 15)})
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    if args.report_type == "cur2" and not args.account_config_id:
        raise CcmError("--account-config-id is required to verify a CUR 2.0 registration")
    dd = Datadog(args)
    result: dict[str, Any] = {"report_type": args.report_type}
    expected = {"report_name": args.export_name, "report_prefix": args.prefix,
                "bucket_name": args.bucket_name, "bucket_region": args.bucket_region}
    if args.report_type == "cur2":
        status, body = dd.call("GET", f"{ACCOUNTS_PATH}/{args.account_config_id}/ccm_config")
        result["status"] = status
        configs = (((body or {}).get("data") or {}).get("attributes") or {}).get("data_export_configs") or []
        result["registered"] = status == 200 and any(
            all(config.get(k) == v for k, v in expected.items()) and config.get("report_type") == "CUR2.0"
            for config in configs)
        if status in (403, 404):
            result["cur2_not_enabled"] = True  # offer Legacy CUR, reusing the bucket and IAM pieces
    else:
        status, body = dd.call("GET", LEGACY_CONFIG_PATH)
        result["status"] = status
        result["registered"] = status == 200 and any(
            str((item.get("attributes") or {}).get("account_id")) == args.aws_account_id
            and (item.get("attributes") or {}).get("bucket_name") == args.bucket_name
            for item in (body or {}).get("data") or [])
    accounts = fetch_accounts(dd, args.aws_account_id)
    result["extended_collection"] = bool(accounts and accounts[0]["extended_collection"])
    result["verified"] = bool(result["registered"] and result["extended_collection"])
    if result["verified"]:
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


# ---------------------------------------------------------------------------- CloudFormation quickstart


def validate_quickstart_prefix(prefix: str) -> None:
    if not prefix or prefix.startswith("/") or prefix.endswith("/"):
        raise CcmError("the export path prefix must not be empty, start with / or end with /")
    if not PREFIX_RE.match(prefix):
        raise CcmError("the export path prefix may only contain letters, digits, / and ! - _ . * ' ( )")


def validate_stack_args(args: argparse.Namespace) -> None:
    if not AWS_ACCOUNT_RE.match(args.aws_account_id or ""):
        raise CcmError("--aws-account-id must be 12 digits")
    if not REGION_RE.match(args.bucket_region):
        raise CcmError(f"{args.bucket_region} is not an AWS region")
    for name, value in (("bucket name", args.bucket_name), ("export name", args.export_name),
                        ("prefix", args.prefix), ("role name", args.role_name)):
        if not value or not isinstance(value, str):
            raise CcmError(f"the {name} is required (bucket-name prints defaults)")
        if name != "role name" and not (EXPORT_NAME_RE.match(value) or PREFIX_RE.match(value)):
            raise CcmError(f"the {name} has characters AWS rejects")
    validate_quickstart_prefix(args.prefix)
    if args.report_type == "cur2" and not UUID_RE.match(args.account_config_id or ""):
        raise CcmError("CUR 2.0 registration needs --account-config-id (the UUID from `accounts`)")
    if args.split_cost_allocation:
        raise CcmError("split cost allocation data has no CloudFormation parameter - use terraform mode "
                       "(render --split-cost-allocation)")


def download_ccm_template(report_type: str, destination: Path) -> str:
    name, expected = CCM_TEMPLATES[report_type]
    try:
        with urllib.request.urlopen(f"{CCM_TEMPLATE_BASE}/{name}", timeout=30) as response:
            content = response.read()
    except (urllib.error.URLError, OSError) as error:
        raise CcmError(f"downloading the CloudFormation template failed: {error}")
    digest = hashlib.sha256(content).hexdigest()
    if digest != expected:
        raise CcmError("the pinned CloudFormation template no longer matches its SHA-256 - it changed "
                       "upstream; re-pin the version and both digests together after reviewing the diff")
    destination.write_bytes(content)
    return digest


def ccm_stack_parameters(args: argparse.Namespace) -> list[dict[str, str]]:
    parameters = [
        {"ParameterKey": "CreateCloudCostReport", "ParameterValue": "true"},
        {"ParameterKey": "CreateCloudCostBucket", "ParameterValue": "true"},
        {"ParameterKey": "CloudCostBucketName", "ParameterValue": args.bucket_name},
        {"ParameterKey": "CloudCostBucketRegion", "ParameterValue": args.bucket_region},
        {"ParameterKey": "CloudCostReportPrefix", "ParameterValue": args.prefix},
        {"ParameterKey": "CloudCostReportName", "ParameterValue": args.export_name},
        {"ParameterKey": "DatadogIntegrationRole", "ParameterValue": args.role_name},
    ]
    if args.report_type == "cur2":
        parameters += [
            {"ParameterKey": "IncludeCapacityReservationData",
             "ParameterValue": "true" if args.capacity_reservation else "false"},
            {"ParameterKey": "IncludeIAMPrincipalData",
             "ParameterValue": "true" if args.iam_principal else "false"},
        ]
    return parameters


def ccm_stack_record() -> dict[str, Any] | None:
    code, out, err = run_aws(["cloudformation", "describe-stacks", "--stack-name", CCM_STACK_NAME,
                              "--region", CCM_STACK_REGION, "--output", "json"])
    if code != 0:
        if "does not exist" in err or "StackNotFound" in err:
            return None
        raise CcmError(f"could not check for the {CCM_STACK_NAME} stack: {tail(err)}")
    try:
        return json.loads(out)["Stacks"][0]
    except (ValueError, KeyError, IndexError):
        raise CcmError("describe-stacks returned unparseable output")


def ccm_stack_failure(status: str) -> CcmError:
    code, out, _ = run_aws(["cloudformation", "describe-stack-events", "--stack-name", CCM_STACK_NAME,
                            "--region", CCM_STACK_REGION, "--output", "json"])
    reason = ""
    events_error = ""
    if code == 0:
        try:
            for event in reversed(json.loads(out).get("StackEvents", [])):
                if "FAILED" in str(event.get("ResourceStatus", "")):
                    reason = str(event.get("ResourceStatusReason") or "")[:200]
                    break
        except ValueError as error:
            events_error = str(error)
    message = f"the {CCM_STACK_NAME} stack ended in {status}"
    if reason:
        return CcmError(f"{message}: {reason}")
    if events_error:
        return CcmError(f"{message}; its stack events were unreadable ({events_error}); run: aws "
                        f"cloudformation describe-stack-events --stack-name {CCM_STACK_NAME} --region "
                        f"{CCM_STACK_REGION}")
    return CcmError(f"{message}; run: aws cloudformation describe-stack-events --stack-name "
                    f"{CCM_STACK_NAME} --region {CCM_STACK_REGION}")


def wait_ccm_stack() -> dict[str, Any]:
    deadline = time.monotonic() + CCM_WAIT_SECONDS
    errors = 0
    while time.monotonic() < deadline:
        try:
            stack = ccm_stack_record()
        except CcmError:
            errors += 1
            if errors >= CCM_LOOKUP_BUDGET:
                raise
            time.sleep(CCM_POLL_SECONDS)
            continue
        errors = 0
        if stack is None:
            raise CcmError(f"the {CCM_STACK_NAME} stack disappeared mid-create")
        status = str(stack.get("StackStatus", ""))
        if status == "CREATE_COMPLETE":
            return stack
        if status in ("CREATE_FAILED", "ROLLBACK_COMPLETE", "ROLLBACK_FAILED",
                      "DELETE_COMPLETE", "DELETE_FAILED"):
            raise ccm_stack_failure(status)
        time.sleep(CCM_POLL_SECONDS)
    raise CcmError(f"timed out waiting for the {CCM_STACK_NAME} stack; run: aws cloudformation "
                   f"describe-stack-events --stack-name {CCM_STACK_NAME} --region {CCM_STACK_REGION}")


def validate_ccm_config(dd: Datadog, args: argparse.Namespace) -> None:
    """The same preflight the Datadog UI can run before registering: Datadog assumes the
    integration role and lists the bucket and the export. An empty issues list means the
    registration will be accepted; otherwise each issue says what is wrong, in its own words."""
    payload = {"data": {"type": "ccm_config_validation", "attributes": {
        "account_id": args.aws_account_id, "bucket_name": args.bucket_name,
        "bucket_region": args.bucket_region, "report_prefix": args.prefix,
        "report_name": args.export_name}}}
    status, body = dd.call("POST", VALIDATE_CCM_PATH, payload)
    if status != 200:
        detail = json.dumps(body) if isinstance(body, dict) else str(body or "")
        raise CcmError(f"validating the CCM config with Datadog returned HTTP {status}: "
                       f"{detail[-600:]}")
    issues = (((body or {}).get("data") or {}).get("attributes") or {}).get("issues") or []
    if issues:
        def _sanitize(text: str) -> str:
            return re.sub(r"\bECAAAS\b", "integration", text or "")
        lines = "; ".join(
            f"{issue.get('code')}: {_sanitize(issue.get('description') or '')}"
            for issue in issues
        )
        raise CcmError(f"Datadog will reject this registration as things stand: {lines}. Fix the "
                       "reported problem, then re-run setup - a completed stack is adopted, not "
                       "recreated. An auth backoff on the integration role clears by itself; wait "
                       "~15 minutes before re-running.")


def register_ccm_config(dd: Datadog, args: argparse.Namespace) -> str:
    """The same registration POST the Datadog UI fires when its CloudFormation stack completes."""
    if args.report_type == "cur2":
        validate_ccm_config(dd, args)
        path = f"/api/v2/integration/aws/accounts/{args.account_config_id}/ccm_config"
        payload = {"data": {"type": "account", "attributes": {"ccm_config": {"data_export_configs": [{
            "report_name": args.export_name, "report_prefix": args.prefix, "report_type": "CUR2.0",
            "bucket_name": args.bucket_name, "bucket_region": args.bucket_region}]}}},
            "meta": {"setup_method": "cloud-formation"}}
    else:
        path = LEGACY_CONFIG_PATH
        payload = {"data": {"type": "aws_cur_config_post_request", "attributes": {
            "account_id": args.aws_account_id, "bucket_name": args.bucket_name,
            "bucket_region": args.bucket_region, "report_name": args.export_name,
            "report_prefix": args.prefix}}}
    status, body = dd.call("POST", path, payload)
    if status not in (200, 201):
        detail = json.dumps(body) if isinstance(body, dict) else str(body or "no response body")
        raise CcmError(f"registering the report with Datadog returned HTTP {status}: "
                       f"{detail[-600:]}; "
                       "nothing was registered - relay this and stop")
    return str((((body or {}).get("data") or {}).get("id")) or "")


def ccm_stack_parameter(stack: dict[str, Any], key: str) -> str:
    for param in stack.get("Parameters") or []:
        if param.get("ParameterKey") == key:
            return str(param.get("ParameterValue"))
    raise CcmError(f"the {CCM_STACK_NAME} stack has no {key} parameter - cannot adopt it")


def ccm_stack_report_type(stack: dict[str, Any]) -> str:
    keys = {str(param.get("ParameterKey")) for param in stack.get("Parameters") or []}
    return "cur2" if {"IncludeCapacityReservationData", "IncludeIAMPrincipalData"} & keys else "legacy"


def adopt_ccm_stack(dd: Datadog, args: argparse.Namespace, stack: dict[str, Any]) -> dict[str, Any]:
    """A CREATE_COMPLETE stack whose registration never landed (a previous run stopped between
    create-stack and the POST, or the POST failed): register it as-is instead of recreating."""
    report_type = ccm_stack_report_type(stack)
    if args.report_type and args.report_type != report_type:
        raise CcmError(f"the existing {CCM_STACK_NAME} stack is a {report_type} stack, but "
                       f"--report-type {args.report_type} was passed - re-run with --report-type "
                       f"{report_type}, or delete the stack first to create a {args.report_type} one")
    bucket_name = ccm_stack_parameter(stack, "CloudCostBucketName")
    export_name = ccm_stack_parameter(stack, "CloudCostReportName")
    prefix = ccm_stack_parameter(stack, "CloudCostReportPrefix")
    bucket_region = ccm_stack_parameter(stack, "CloudCostBucketRegion")
    role_name = ccm_stack_parameter(stack, "DatadogIntegrationRole")
    names = argparse.Namespace(**{**vars(args), "report_type": report_type, "bucket_name": bucket_name,
                                  "export_name": export_name, "bucket_region": bucket_region,
                                  "prefix": prefix})
    config_id = register_ccm_config(dd, names)
    return {"stack": CCM_STACK_NAME, "stack_status": stack.get("StackStatus"),
            "region": CCM_STACK_REGION, "report_type": report_type,
            "bucket_name": bucket_name, "report_name": export_name,
            "bucket_region": bucket_region, "prefix": prefix, "role_name": role_name,
            "registered": True, "config_id": config_id, "adopted": True}


def run_quickstart_deployment(dd: Datadog, args: argparse.Namespace,
                              bucket_name: str, export_name: str, bucket_region: str,
                              prefix: str) -> dict[str, Any]:
    """The pinned aws_cloud_cost stack through the aws CLI, then the Datadog registration -
    everything after the answers are settled. Shared by create-stack and the compiled setup."""
    require_identity(args.aws_account_id)
    if dd.site in GOV_SITES:
        raise CcmError("the CloudFormation quickstart is not available on government sites - use "
                       "terraform mode (render / plan / apply)")
    if args.split_cost_allocation:
        raise CcmError("split cost allocation data has no CloudFormation parameter - use terraform "
                       "mode (render --split-cost-allocation)")
    stack = ccm_stack_record()
    if stack is not None:
        stack_status = str(stack.get("StackStatus", ""))
        if stack_status == "CREATE_IN_PROGRESS":
            stack = wait_ccm_stack()
            return adopt_ccm_stack(dd, args, stack)
        if stack_status == "CREATE_COMPLETE":
            return adopt_ccm_stack(dd, args, stack)
        raise CcmError(f"a {CCM_STACK_NAME} stack already exists in {stack_status} - "
                       f"a previous run ended before completing; delete it first (aws "
                       f"cloudformation delete-stack --stack-name {CCM_STACK_NAME} --region "
                       f"{CCM_STACK_REGION})")
    names = argparse.Namespace(**{**vars(args), "bucket_name": bucket_name, "export_name": export_name,
                                  "bucket_region": bucket_region, "prefix": prefix})
    with tempfile.TemporaryDirectory(prefix="dd-ccm-quickstart-") as tmp:
        template = Path(tmp) / CCM_TEMPLATES[args.report_type][0]
        digest = download_ccm_template(args.report_type, template)
        parameters = Path(tmp) / "parameters.json"
        parameters.write_text(json.dumps(ccm_stack_parameters(names)))
        code, out, err = run_aws(["cloudformation", "create-stack",
                                  "--stack-name", CCM_STACK_NAME, "--region", CCM_STACK_REGION,
                                  "--template-body", f"file://{template}",
                                  "--parameters", f"file://{parameters}",
                                  "--capabilities", "CAPABILITY_IAM", "CAPABILITY_NAMED_IAM",
                                  "--output", "json"])
        if code != 0:
            raise CcmError(f"create-stack failed: {tail(err or out)}")
    stack = wait_ccm_stack()
    config_id = register_ccm_config(dd, names)
    return {"stack": CCM_STACK_NAME, "stack_status": stack.get("StackStatus"),
            "region": CCM_STACK_REGION, "template_sha256": digest,
            "report_type": args.report_type, "bucket_name": bucket_name,
            "report_name": export_name, "bucket_region": bucket_region, "prefix": prefix,
            "registered": True, "config_id": config_id}


def cmd_create_stack(args: argparse.Namespace) -> int:
    validate_stack_args(args)
    dd = Datadog(args)
    result = run_quickstart_deployment(dd, args, args.bucket_name, args.export_name,
                                       args.bucket_region, args.prefix)
    result["next"] = "verify"
    emit(result)
    return 0


def cmd_setup(args: argparse.Namespace) -> int:
    """The compiled single command: the agent asks every question, passes the answers here, and
    follows the returned `next` state. Runs the whole quickstart flow - keys, identity, the
    account lookup, the duplicate gate, resource collection, the pinned stack, the registration -
    with no subcommand chain."""
    try:
        dd = Datadog(args)
    except CcmError as error:
        emit({"next": "preflight", "reason": str(error)})
        return 0
    if not args.report_type:
        emit({"next": "ask_report_type", "reason": "pass --report-type cur2 (recommended) or legacy"})
        return 0
    try:
        require_identity(args.aws_account_id)
    except CcmError as error:
        emit({"next": "aws_credentials", "reason": str(error)})
        return 0
    accounts = fetch_accounts(dd, args.aws_account_id)
    account = next((a for a in accounts if a.get("aws_account_id") == args.aws_account_id), None)
    if account is None:
        emit({"next": "not_integrated",
              "reason": "the account is not integrated with Datadog; run the dd-aws-integration "
                        "skill, then re-run setup"})
        return 0
    if account.get("auth") == "access_keys":
        emit({"next": "access_keys_auth",
              "reason": "CCM's read policy must attach to an IAM role; this account was integrated "
                        "with access keys - migrate it to a role, then re-run setup"})
        return 0
    config_id = args.account_config_id or account.get("account_config_id")
    role_name = args.role_name or account.get("role_name")
    if not config_id or not role_name:
        emit({"next": "missing_account_fields", "account": account})
        return 0
    status, body = dd.call("GET", LEGACY_CONFIG_PATH)
    if status != 200:
        raise CcmError(f"reading Legacy CUR configs failed (HTTP {status}); a failed read is not 'none'")
    legacy = [item for item in (body or {}).get("data") or []
              if str((item.get("attributes") or {}).get("account_id")) == args.aws_account_id]
    status, body = dd.call("GET", f"{ACCOUNTS_PATH}/{config_id}/ccm_config")
    if status in (200, 404):
        cur2 = ((((body or {}).get("data") or {}).get("attributes") or {}).get("data_export_configs") or [])
    elif status == 403 and legacy:
        cur2 = []
    elif status == 403 and args.report_type == "legacy":
        if not args.confirmed_no_cur2:
            emit({"next": "unknown_cur2_forbidden",
                  "reason": "the CUR 2.0 config could not be read (HTTP 403), so an existing CUR 2.0 "
                            "report cannot be ruled out; confirm in Cloud Cost Management settings that "
                            "no CUR 2.0 export is registered for the account, then re-run setup with "
                            "--confirmed-no-cur2"})
            return 0
        cur2 = []
    elif status == 403:
        emit({"next": "unknown_cur2_forbidden",
              "reason": "the CUR 2.0 config could not be read (HTTP 403), and a CUR 2.0 setup needs "
                        "that access; restore the Datadog user's permission to read the account's CCM "
                        "config, then re-run setup - or, if the org has no CUR 2.0 access to "
                        "restore, confirm in Cloud Cost Management settings that no CUR 2.0 export "
                        "is registered and re-run setup with --report-type legacy --confirmed-no-cur2"})
        return 0
    else:
        raise CcmError(f"reading the CUR 2.0 config failed (HTTP {status}); a failed read is not 'none'")
    if not account.get("extended_collection"):
        places = {(Path.cwd() / name).resolve() for name in INTEGRATION_TF_DIRS} | {tf_dir(args, args.aws_account_id)}
        found = [(place, name) for place in sorted(places) if place.is_dir()
                 for name in terraform_manages_integration(place, args.aws_account_id)]
        if found:
            if args.enable_resource_collection:
                emit({"next": "set_in_terraform",
                      "files": [f"{place}/{name}" for place, name in found],
                      "detail": "Terraform manages this integration: set extended_collection = true in "
                                "its resources_config, then run `terraform plan` and `terraform apply` "
                                "in the integration project; once `accounts` confirms the setting is "
                                "live, re-run setup"})
            else:
                emit({"next": "terraform_apply_required",
                      "files": [f"{place}/{name}" for place, name in found],
                      "detail": "Terraform manages this integration and extended_collection is still "
                                "false; run `terraform plan` and `terraform apply` in the integration "
                                "project, wait until `accounts` confirms the setting is live, then "
                                "re-run setup"})
            return 0
        if not args.enable_resource_collection:
            raise CcmError("CCM requires resource collection; obtain the user's approval and re-run "
                           "setup with --enable-resource-collection")
        body = {"data": {"type": "account", "attributes": {"resources_config": {"extended_collection": True}}}}
        status, response = dd.call("PATCH", f"{ACCOUNTS_PATH}/{config_id}", body)
        enabled = bool(((((response or {}).get("data") or {}).get("attributes") or {})
                        .get("resources_config") or {}).get("extended_collection"))
        if status != 200 or not enabled:
            raise CcmError(f"turning on resource collection failed (HTTP {status})")
    if legacy or cur2:
        emit({"next": "already_configured",
              "format": "CUR 2.0" if cur2 else "Legacy CUR",
              "report_type": "cur2" if cur2 else "legacy",
              "account_config_id": config_id,
              "legacy": [item.get("attributes") or {} for item in legacy],
              "cur2": cur2,
              "reason": "never add a second report; run `verify` instead, or pick a different account"})
        return 0
    if args.split_cost_allocation:
        raise CcmError("split cost allocation data has no CloudFormation parameter - use terraform "
                       "mode (render --split-cost-allocation)")
    validate_quickstart_prefix(args.prefix)
    stack = ccm_stack_record()
    if stack is not None:
        stack_status = str(stack.get("StackStatus", ""))
        if stack_status == "CREATE_IN_PROGRESS":
            stack = wait_ccm_stack()
            stack_status = "CREATE_COMPLETE"
        if stack_status == "CREATE_COMPLETE":
            names = argparse.Namespace(**{**vars(args), "account_config_id": config_id, "role_name": role_name})
            result = adopt_ccm_stack(dd, names, stack)
            result["account_config_id"] = config_id
            result["next"] = "verify"
            result["note"] = "a previous run already created the stack; this run registered it"
            emit(result)
            return 0
    chosen = free_export_name(args.export_name)
    if chosen.get("error"):
        raise CcmError(str(chosen["error"]))
    if args.bucket_name:
        if bucket_state(args.bucket_name) != "free":
            emit({"next": "bucket_name_taken", "bucket_name": args.bucket_name,
                  "reason": "every run creates a new bucket, and that name already exists; "
                            "pass a different --bucket-name"})
            return 0
        bucket_name = args.bucket_name
    else:
        base = default_bucket_name(args.aws_account_id)
        bucket_name = ""
        for attempt in range(0, 10):
            name = base if attempt == 0 else f"{base}-{attempt + 1}"
            if bucket_state(name) == "free":
                bucket_name = name
                break
        if not bucket_name:
            raise CcmError(f"no free bucket name among {base}..{base}-10")
    names = argparse.Namespace(**{**vars(args), "account_config_id": config_id, "role_name": role_name,
                                  "export_name": str(chosen.get("export_name") or args.export_name
                                                     or DEFAULT_EXPORT_NAME)})
    result = run_quickstart_deployment(dd, names, bucket_name,
                                       str(names.export_name), args.bucket_region, args.prefix)
    result["account_config_id"] = config_id
    result["export_name_checked"] = chosen["export_name_checked"]
    if chosen.get("export_name_note"):
        result["export_name_note"] = chosen["export_name_note"]
    result["next"] = "verify"
    emit(result)
    return 0


# ---------------------------------------------------------------------------- cli


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Set up Datadog Cloud Cost Management for AWS.")
    # Every subcommand finds the site the same way: --site, then DD_SITE (environment or --dir's
    # .env.local / .env), then pup's session. Commercial sites authenticate through pup; government
    # sites with the key pair from the same places.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", help="the Terraform directory (default: ./dd-aws-ccm; render prints the one it used)")
    common.add_argument("--site", help="the Datadog site (default: DD_SITE, then pup's session)")
    common.add_argument("--aws-profile", help="the AWS profile scripts/aws-setup.sh verified")
    common.add_argument("--env-file", help="government sites only: a .env file elsewhere that already holds "
                        "DD_API_KEY / DD_APP_KEY; read in place, never copied (commercial sites use pup)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("preflight", parents=[common],
                   help="check the pup session (or the government key pair), the site and the tools")

    p = sub.add_parser("accounts", parents=[common])
    p.add_argument("--aws-account-id")

    p = sub.add_parser("enable-resource-collection", parents=[common])
    p.add_argument("--account-config-id", required=True)
    p.add_argument("--aws-account-id", required=True)

    p = sub.add_parser("existing-config", parents=[common])
    p.add_argument("--account-config-id", required=True)
    p.add_argument("--aws-account-id", required=True)

    p = sub.add_parser("bucket-name", parents=[common])
    p.add_argument("--aws-account-id", required=True)
    p.add_argument("--bucket-name", help="a name the user chose: checked that it does not exist yet")
    p.add_argument("--export-name", help="a report name the user chose: checked that no report uses it yet")

    p = sub.add_parser("render", parents=[common])
    p.add_argument("--report-type", choices=["cur2", "legacy"], required=True)
    p.add_argument("--aws-account-id", required=True)
    p.add_argument("--account-config-id")
    p.add_argument("--role-name", required=True)
    p.add_argument("--bucket-name", help="default: dd-cost-and-usage-reports-<account>")
    p.add_argument("--bucket-region", default=DEFAULT_BUCKET_REGION)
    p.add_argument("--prefix", default=DEFAULT_PREFIX)
    p.add_argument("--export-name", default=DEFAULT_EXPORT_NAME)
    p.add_argument("--split-cost-allocation", action="store_true")
    p.add_argument("--iam-principal", action="store_true")
    p.add_argument("--force", action="store_true", help="replace an existing datadog-ccm.tf")

    p = sub.add_parser("setup", parents=[common])
    p.add_argument("--report-type", choices=["cur2", "legacy"])
    p.add_argument("--aws-account-id", required=True)
    p.add_argument("--account-config-id")
    p.add_argument("--role-name")
    p.add_argument("--bucket-name")
    p.add_argument("--bucket-region", default=DEFAULT_BUCKET_REGION)
    p.add_argument("--prefix", default=DEFAULT_PREFIX)
    p.add_argument("--export-name")
    p.add_argument("--capacity-reservation", action="store_true")
    p.add_argument("--iam-principal", action="store_true")
    p.add_argument("--split-cost-allocation", action="store_true")
    p.add_argument("--enable-resource-collection", action="store_true",
                   help="turn on extended_collection when the account's integration has it off")
    p.add_argument("--confirmed-no-cur2", action="store_true",
                   help="legacy only: the user confirmed no CUR 2.0 export is registered; continue "
                        "after a 403")

    p = sub.add_parser("create-stack", parents=[common])
    p.add_argument("--report-type", choices=["cur2", "legacy"], required=True)
    p.add_argument("--aws-account-id", required=True)
    p.add_argument("--account-config-id")
    p.add_argument("--role-name", required=True)
    p.add_argument("--bucket-name", required=True)
    p.add_argument("--bucket-region", default=DEFAULT_BUCKET_REGION)
    p.add_argument("--prefix", default=DEFAULT_PREFIX)
    p.add_argument("--export-name", default=DEFAULT_EXPORT_NAME)
    p.add_argument("--capacity-reservation", action="store_true",
                   help="CUR 2.0 only: include capacity reservation data in the export")
    p.add_argument("--iam-principal", action="store_true")
    p.add_argument("--split-cost-allocation", action="store_true",
                   help="refused: the CloudFormation template has no parameter for it - use terraform mode")

    for name in ("plan", "apply"):
        p = sub.add_parser(name, parents=[common])
        p.add_argument("--binary", choices=["terraform", "tofu"])

    p = sub.add_parser("verify", parents=[common])
    p.add_argument("--report-type", choices=["cur2", "legacy"], required=True)
    p.add_argument("--account-config-id")
    p.add_argument("--aws-account-id", required=True)
    p.add_argument("--bucket-name", required=True)
    p.add_argument("--bucket-region", required=True)
    p.add_argument("--prefix", required=True)
    p.add_argument("--export-name", required=True)

    sub.add_parser("complete", parents=[common])
    return parser.parse_args(argv)


COMMANDS = {
    "preflight": cmd_preflight, "accounts": cmd_accounts,
    "enable-resource-collection": cmd_enable_resource_collection,
    "existing-config": cmd_existing_config,
    "bucket-name": cmd_bucket_name, "render": cmd_render, "plan": cmd_plan, "apply": cmd_apply,
    "create-stack": cmd_create_stack, "setup": cmd_setup,
    "verify": cmd_verify, "complete": cmd_complete,
}


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    global AWS_PROFILE, ENV_FILE
    AWS_PROFILE = args.aws_profile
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
