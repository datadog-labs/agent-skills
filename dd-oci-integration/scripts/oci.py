#!/usr/bin/env python3
"""Deterministic helpers for the Datadog OCI integration skill.

Single entry point, Python 3.11+ stdlib only; run as:

    python3 -I -B <skill>/scripts/oci.py <subcommand> [options]

DD_SITE / DD_API_KEY / DD_APP_KEY are loaded from the environment, then .env.local, then .env
(environment wins; first match per file). Key values are never printed, never passed as process
arguments, and leave this process only as in-process HTTP headers, as environment variables of
the helper processes this script starts (tf.py, verify.py, list-oci-profiles.sh), or as stack
variables inside a 0600 JSON file the OCI CLI reads (`--variables file://`). The heavy Terraform
work of terraform mode stays in the sibling tf.py this file drives.

Quickstart mode replicates the Datadog UI's OCI QuickStart with the OCI CLI instead of the
console: it downloads the same pinned datadog-integration release stack the tile's flow deploys
(SHA-256 verified), asks nothing the caller did not already answer (the tile's logs / events
toggles arrive as flags), creates the Oracle Resource Manager stack in the tenancy's home region,
runs the apply job to completion, diagnoses failures from the job logs and retries the transient
ones, and confirms the tenancy is registered - the stack itself writes the registration through
Datadog's API (Client-ID oci-orm-stack), so no separate registration call exists. No Terraform
files, no local state, no state backend.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

SCRIPTS = Path(__file__).resolve().parent
LIST_PROFILES = SCRIPTS / "list-oci-profiles.sh"
TF = SCRIPTS / "tf.py"
VERIFY = SCRIPTS / "verify.py"
ENV_KEYS = ("DD_SITE", "DD_API_KEY", "DD_APP_KEY")
KEY_FILES = (".env.local", ".env")
SITE_SUFFIXES = ("datadoghq.com", "datadoghq.eu", "ddog-gov.com")
SITE_CHARS = re.compile(r"^[A-Za-z0-9.-]+$")
TENANCY_RE = re.compile(r"^ocid1\.tenancy\.oc[123]\.[A-Za-z0-9._-]+$")
USER_RE = re.compile(r"^ocid1\.user\.[A-Za-z0-9._-]+$")
SUBNET_RE = re.compile(r"^ocid1\.subnet\.oc[0-9]\.")
HTTP_TIMEOUT = 20
EXIT_EXISTS = 3  # the tenancy is already registered - nothing to do
EXIT_PROFILE = 4  # no usable OCI CLI profile - the Phase 1 profile flow comes first

# Quickstart mode: the same pinned datadog-integration stack the Datadog UI's OCI QuickStart
# deploys (the tile's "Create OCI Stack" flow), driven through the OCI CLI instead of the
# Resource Manager console. The URL carries the release tag and the SHA-256 is verified on every
# download, so the stack is created from the exact bytes checked and never a mutable "latest"
# fetch. Upgrading means bumping both pins together, the same way the release pin is updated.
QUICKSTART_RELEASE = "datadog-integration-v1.2.8"
QUICKSTART_ZIP_URL = (
    "https://github.com/DataDog/oracle-cloud-integration/releases/download"
    "/%s/datadog-integration.zip" % QUICKSTART_RELEASE
)
QUICKSTART_ZIP_SHA256 = "b56ec827e79201a1de19e7f66ffb97659d4ecb85d2488263668c9bd0ba0b8572"
QUICKSTART_STACK_NAME = "datadog-integration"
QUICKSTART_TERRAFORM_VERSION = "1.5.x"
QUICKSTART_WAIT_SECONDS = 30 * 60
QUICKSTART_POLL_SECONDS = 30
QUICKSTART_JOB_CREATE_ATTEMPTS = 5
QUICKSTART_APPLY_ATTEMPTS = 3
TERRAFORM_REFUSED_FLAGS = (
    "no_events", "logs_only", "subnets", "existing_user", "existing_group",
    "no_regional_vaults", "existing_vault", "resource_compartment", "stack_compartment",
    "domain", "user_email", "defined_tags", "custom_site", "sequential",
)
# Registration is written by the stack itself (its restapi provider, Client-ID oci-orm-stack)
# during the apply, so a SUCCEEDED job is normally already registered - poll briefly for the
# entry to appear before treating a missing registration as a hard failure.
REGISTRATION_POLLS = 6
REGISTRATION_INTERVAL = 20
TENANCIES_PATH = "/api/v2/integration/oci/tenancies"

# What a failed apply job's logs are classified into, with the substrings that decide. The
# transient class is retried (a re-apply is idempotent: the stack's state lives in ORM); every
# other class stops with the diagnosis and the concrete fix, because re-running would fail the
# same way. The strings come from the stack's own pre_check.py, the published troubleshooting
# guide, and the OCI provider's error shapes.
TRANSIENT_LOG = (
    "no such host", "dial tcp", "timeout", "timed out", "toomanyrequests", "too many requests",
    "429", "throttl", "internalerror", "internalserv", "connection reset",
)
KEY_LOG = ("unexpected response code '403'", 'response code: 403', '"errors":["forbidden"]', "errors: [forbidden]")
VAULT_QUOTA_LOG = ("vault quota", "no vaults can be created", "virtual-vault-count", "vault-quota")
SCH_LIMIT_LOG = ("service connector hub", "serviceconnectorhub", "limit exceeded", "quota exceeded")
IAM_LOG = ("notauthenticated", "not authorized", "authorizationfailed", "notauthorizedornotfound",
           "must have permission", "insufficient permissions")
LEFTOVER_LOG = ("already exists",)


def die(message, code=1):
    print(message, file=sys.stderr)
    raise SystemExit(code)


def say(message):
    print(message, file=sys.stderr)


# ---------------------------------------------------------------- credentials and HTTP


def strip_quotes(value):
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def validate_site(site):
    site = (site or "").strip()
    if not SITE_CHARS.match(site) or not any(
        site == suffix or site.endswith("." + suffix) for suffix in SITE_SUFFIXES
    ):
        die(
            "DD_SITE %r is not a supported Datadog site - expected one of Datadog's domains or a "
            "subdomain of one, e.g. datadoghq.com, datadoghq.eu, us3.datadoghq.com, ddog-gov.com" % site
        )
    return site


def raw_env_values():
    """Unvalidated credential values: environment first, then .env.local, then .env.

    Dotenv parsing matches the bundled dd-env.sh: the key must sit at column 1, the FIRST line
    per key per file wins (an empty first assignment does not yield to a later one in the same
    file), trailing \\r is dropped, one layer of matching quotes is stripped.
    """
    values = {key: os.environ.get(key, "") for key in ENV_KEYS}
    for name in KEY_FILES:
        path = Path.cwd() / name
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        first_in_file = {}
        for line in lines:
            match = re.match(r"^(DD_SITE|DD_API_KEY|DD_APP_KEY)=(.*)$", line)
            if not match:
                continue
            key, raw = match.group(1), strip_quotes(match.group(2).rstrip("\r"))
            if key not in first_in_file:
                first_in_file[key] = raw
        for key, raw in first_in_file.items():
            if not values.get(key) and raw:
                values[key] = raw
    return values


def load_credentials(explicit_site=None):
    values = raw_env_values()
    if explicit_site:
        values["DD_SITE"] = validate_site(explicit_site)
    elif values["DD_SITE"]:
        values["DD_SITE"] = validate_site(values["DD_SITE"])
    else:
        values["DD_SITE"] = "datadoghq.com"
    return creds_or_die(values)


def creds_or_die(values):
    missing = [key for key in ("DD_API_KEY", "DD_APP_KEY") if not values.get(key)]
    if missing:
        die(
            ", ".join(missing)
            + " not set - run dd-account-setup (commercial sites) or supply directly (government sites)"
        )
    return values


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(_NoRedirects)


def request(method, url, headers=None, data=None, timeout=HTTP_TIMEOUT):
    req = urllib.request.Request(url, method=method, data=data)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as error:
        return None, "transport failure: %s" % (error,)


def datadog_headers(creds, app_key=True):
    headers = {"DD-API-KEY": creds["DD_API_KEY"]}
    if app_key:
        headers["DD-APPLICATION-KEY"] = creds["DD_APP_KEY"]
    return headers


def app_base(site):
    if site == "datadoghq.com":
        return "https://app.datadoghq.com"
    if site == "datadoghq.eu":
        return "https://app.datadoghq.eu"
    if site == "ddog-gov.com":
        return "https://app.ddog-gov.com"
    return "https://" + site


def validate_keys(creds):
    """Validate both keys against the site; returns (site, error). Mirrors the tile's own check."""
    status, _ = request(
        "GET", "https://api.%s/api/v1/validate" % creds["DD_SITE"],
        headers={"DD-API-KEY": creds["DD_API_KEY"]})
    if status != 200:
        return None, "the API key failed validation (HTTP %s) - it is invalid or belongs to a different site than DD_SITE=%s" % (status, creds["DD_SITE"])
    status, _ = request(
        "GET", "https://api.%s/api/v2/current_user" % creds["DD_SITE"],
        headers=datadog_headers(creds))
    if status != 200:
        return None, "the application key failed validation (HTTP %s) - it is wrong, from another org, or from another region" % status
    return creds["DD_SITE"], None


def helper_environment(creds, profile=None):
    """Environment for child helper processes: the loaded keys, never on a command line."""
    env = dict(os.environ)
    for key in ENV_KEYS:
        env[key] = creds[key]
    env["APP_BASE"] = app_base(creds["DD_SITE"])
    if profile:
        env["OCI_CLI_PROFILE"] = profile
    return env


# ---------------------------------------------------------------- child-script and CLI drivers


def run_helper(script, arguments, env, interpreter="sh"):
    """Run a sibling helper script; keys reach it via the environment only."""
    return subprocess.run([interpreter, str(script)] + arguments, env=env).returncode


def run_python(script, arguments, env):
    return subprocess.run([sys.executable, "-I", "-B", str(script)] + arguments, env=env).returncode


def oci_cli(arguments, profile=None, region=None):
    """Run an OCI CLI command; returns CompletedProcess. Credentials stay in ~/.oci/config."""
    command = ["oci"]
    if profile:
        command += ["--profile", profile]
    if region:
        command += ["--region", region]
    return subprocess.run(command + arguments, capture_output=True, text=True)


def oci_json(result, what):
    if result.returncode != 0:
        die("could not %s:\n%s" % (what, (result.stderr or result.stdout).strip()))
    if not (result.stdout or "").strip():
        return {"data": []}
    try:
        return json.loads(result.stdout)
    except ValueError:
        die("%s returned unparseable output:\n%s" % (what, (result.stdout or "")[:500]))


# ---------------------------------------------------------------- ~/.oci/config profile


def read_profile(profile):
    """The selected profile's fields from ~/.oci/config. The file is never printed (it can hold
    a pass_phrase and points at a private key); only the required identifiers leave this function
    and a pass_phrase is reported as a boolean."""
    path = Path.home() / ".oci" / "config"
    if not path.is_file():
        return None, "no ~/.oci/config - create the profile first (scripts/profile-setup.py)"
    fields, inside = {}, False
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as error:
        return None, "cannot read ~/.oci/config: %s" % (error,)
    for line in lines:
        header = re.match(r"^\s*\[([^]]+)\]", line)
        if header:
            inside = header.group(1).strip() == profile
            continue
        if not inside:
            continue
        match = re.match(r"^\s*([A-Za-z_]+)\s*=\s*(.*)$", line)
        if match:
            fields.setdefault(match.group(1), match.group(2).strip())
    return fields, None


def profile_identity(profile):
    """Validate the profile's identifiers and authenticate it against OCI.

    Returns (identity, refusal) where identity holds the tenancy/user OCIDs and the home region
    (the QuickStart stack must be created there, whatever region the CLI profile defaults to).
    """
    fields, refusal = read_profile(profile)
    if refusal:
        return None, refusal
    if not fields:
        return None, "profile [%s] is not present in ~/.oci/config - create it first (scripts/profile-setup.py)" % profile
    missing = [name for name in ("user", "tenancy", "region", "key_file", "fingerprint") if not fields.get(name)]
    if missing:
        return None, "profile [%s] is incomplete - missing: %s (fix ~/.oci/config or re-run scripts/profile-setup.py)" % (profile, ", ".join(missing))
    if not TENANCY_RE.match(fields["tenancy"]):
        return None, "the tenancy in profile [%s] is %r - expected an ocid1.tenancy.oc1/oc2/oc3 OCID (the QuickStart supports the commercial, government, and DoD realms)" % (profile, fields["tenancy"])
    if not USER_RE.match(fields["user"]):
        return None, "the user in profile [%s] is %r - expected an ocid1.user OCID" % (profile, fields["user"])
    result = oci_cli(["iam", "region-subscription", "list", "--output", "json"], profile=profile)
    if result.returncode != 0:
        return None, "the OCI CLI rejected profile [%s]:\n%s\n  check the key_file is readable and the API key was not removed in the console" % (
            profile, (result.stderr or result.stdout).strip())
    try:
        subscriptions = json.loads(result.stdout).get("data", [])
    except ValueError:
        return None, "region-subscription list returned unparseable output for profile [%s]" % profile
    home = None
    for entry in subscriptions:
        if entry.get("is-home-region"):
            home = entry.get("region-name")
            break
    if not home:
        return None, "no home region in the tenancy's subscriptions - the QuickStart stack must be created in the home region"
    return {
        "tenancy": fields["tenancy"],
        "user": fields["user"],
        "profile_region": fields["region"],
        "home_region": home,
        "regions": [entry.get("region-name") for entry in subscriptions if entry.get("region-name")],
    }, None


# ---------------------------------------------------------------- Datadog tenancy lookups


def registered_tenancies(creds):
    """All OCI tenancies registered with Datadog, or (None, refusal) on anything but a clean
    200/404 - a lookup failure must never read as 'nothing is connected'."""
    status, body = request(
        "GET", "https://api.%s%s" % (creds["DD_SITE"], TENANCIES_PATH),
        headers=datadog_headers(creds))
    if status == 404:
        return [], None
    if status != 200:
        return None, "the tenancy listing failed (HTTP %s) - do NOT assume 'not connected':\n%s" % (status, body)
    try:
        payload = json.loads(body)
    except ValueError:
        return None, "the tenancy listing returned invalid JSON"
    return [entry for entry in payload.get("data", []) if entry.get("type") == "oci_tenancy"], None


def find_registration(creds, tenancy):
    entries, refusal = registered_tenancies(creds)
    if refusal:
        return None, refusal
    for entry in entries:
        if entry.get("id") == tenancy:
            return entry, None
    return None, None


# ---------------------------------------------------------------- quickstart (Resource Manager via CLI)


def download_stack(destination):
    """Download the pinned stack zip and verify its SHA-256 - the stack is created from the exact
    bytes checked, never a mutable 'latest' fetch. The zip is binary, so it is read as bytes and
    never round-tripped through the text-decoding HTTP helper."""
    try:
        request = urllib.request.Request(QUICKSTART_ZIP_URL, method="GET", headers={"User-Agent": "oci-quickstart-driver"})
        with urllib.request.urlopen(request, timeout=120) as resp:
            blob = resp.read()
    except urllib.error.HTTPError as error:
        die("could not download the pinned stack from %s (HTTP %s)" % (QUICKSTART_ZIP_URL, error.code))
    except (urllib.error.URLError, OSError) as error:
        die("could not download the pinned stack from %s: %s" % (QUICKSTART_ZIP_URL, error))
    if not blob:
        die("the pinned stack download from %s came back empty" % QUICKSTART_ZIP_URL)
    destination.write_bytes(blob)
    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    if digest != QUICKSTART_ZIP_SHA256:
        die(
            "SHA-256 mismatch for the downloaded stack: got %s, expected %s - the release %s "
            "was re-uploaded upstream or the pin is stale; do not deploy unverified bytes" % (
                digest, QUICKSTART_ZIP_SHA256, QUICKSTART_RELEASE)
        )
    return digest


def stack_variables(creds, identity, args):
    """The stack's Terraform variables, exactly the schema the console wizard submits: the ORM
    tenancy identifiers, the Datadog keys and site, the tile's logs / events toggles, and the
    wizard's optional overrides. Booleans ride as 'true'/'false' strings (the schema declares
    them as strings and Terraform coerces them); null-defaulted optionals are omitted entirely
    so the stack's own defaults apply."""
    variables = {
        "tenancy_ocid": identity["tenancy"],
        "region": identity["home_region"],
        "compartment_ocid": args.stack_compartment or identity["tenancy"],
        "current_user_ocid": identity["user"],
        "datadog_api_key": creds["DD_API_KEY"],
        "datadog_app_key": creds["DD_APP_KEY"],
        "datadog_site": creds["DD_SITE"],
        "logs_enabled": "false" if args.no_logs else "true",
        "events_collection_enabled": "false" if args.no_events else "true",
        "logs_only": "true" if args.logs_only else "false",
        "enable_regional_vaults": "false" if args.no_regional_vaults else "true",
        "apply_regional_stacks_sequentially": "true" if args.sequential else "false",
    }
    if args.subnets:
        variables["subnet_ocids"] = "\n".join(args.subnets)
    if args.existing_user and args.existing_group:
        variables["existing_user_id"] = args.existing_user
        variables["existing_group_id"] = args.existing_group
    if args.resource_compartment:
        variables["compartment_id"] = args.resource_compartment
    if args.domain:
        variables["domain_id"] = args.domain
    if args.user_email:
        variables["user_email"] = args.user_email
    if args.defined_tags:
        variables["defined_tags"] = "\n".join(args.defined_tags)
    if args.custom_site:
        variables["custom_datadog_site"] = args.custom_site
    if args.existing_vault:
        variables["existing_home_region_vault_id"] = args.existing_vault
    return variables


def summarize_variables(variables):
    """A printable summary - the values are the keys, so they are masked, not shown."""
    masked = dict(variables)
    for name in ("datadog_api_key", "datadog_app_key"):
        if name in masked:
            masked[name] = "***"
    return ", ".join("%s=%s" % (name, masked[name]) for name in sorted(masked))


def find_stack(display_name, compartment, home_region, profile):
    result = oci_cli(
        ["resource-manager", "stack", "list", "--compartment-id", compartment,
         "--display-name", display_name, "--output", "json"],
        profile=profile, region=home_region)
    stacks = oci_json(result, "list the %s stacks" % display_name).get("data", [])
    live = [stack for stack in stacks if stack.get("lifecycle-state") not in ("DELETED", "DELETING")]
    return (sorted(live, key=lambda stack: stack.get("time-created", "")) or [None])[-1]


def create_apply_job(stack_id, home_region, profile):
    """Job creation itself can be throttled or blip - Datadog's own regional-stack script retries
    it 5 times with a pause, and this mirrors that."""
    for attempt in range(1, QUICKSTART_JOB_CREATE_ATTEMPTS + 1):
        result = oci_cli(
            ["resource-manager", "job", "create-apply-job", "--stack-id", stack_id,
             "--execution-plan-strategy", "AUTO_APPROVED", "--query", "data.id", "--raw-output"],
            profile=profile, region=home_region)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
        say("job creation failed (attempt %d/%d): %s" % (
            attempt, QUICKSTART_JOB_CREATE_ATTEMPTS, (result.stderr or result.stdout).strip()[:300]))
        if attempt < QUICKSTART_JOB_CREATE_ATTEMPTS:
            time.sleep(6)
    die("could not start the apply job for stack %s after %d attempts" % (stack_id, QUICKSTART_JOB_CREATE_ATTEMPTS))


def job_state(job_id, home_region, profile):
    result = oci_cli(
        ["resource-manager", "job", "get", "--job-id", job_id, "--output", "json"],
        profile=profile, region=home_region)
    data = oci_json(result, "read the apply job").get("data")
    if isinstance(data, dict):
        return data.get("lifecycle-state", "")
    return ""


def job_log_text(job_id, home_region, profile):
    """The apply job's log entries as one blob - the debug evidence on failure."""
    result = oci_cli(
        ["resource-manager", "job", "get-job-logs", "--job-id", job_id, "--output", "json"],
        profile=profile, region=home_region)
    if result.returncode != 0:
        return (result.stderr or result.stdout).strip()
    try:
        entries = json.loads(result.stdout).get("data", [])
    except ValueError:
        return result.stdout
    return "\n".join(
        "%s %s" % (entry.get("level", ""), entry.get("message", ""))
        for entry in entries if entry.get("message"))


def classify_failure(log_text):
    """A failed apply job's logs -> (kind, diagnosis, fix). 'transient' is retried; every other
    kind stops, because the same inputs would fail the same way."""
    lowered = log_text.lower()
    if any(marker in lowered for marker in TRANSIENT_LOG):
        return ("transient",
                "a transient OCI-side failure (throttling, DNS, or a timeout) interrupted the apply",
                "the apply is idempotent - the stack's state lives in Resource Manager, so re-running it resumes")
    if any(marker in lowered for marker in KEY_LOG):
        return ("keys",
                "Datadog rejected the stack's calls: the API or application key is invalid, revoked, or from another site/org",
                "create a fresh key pair, put it in .env.local/.env, and run setup again - the stack update carries the new values")
    if any(marker in lowered for marker in VAULT_QUOTA_LOG):
        return ("vault_quota",
                "the tenancy's vault quota is exhausted - the stack cannot create the datadog-vault",
                "free a vault (or cancel the pending deletion of a previous datadog-vault and pass --existing-vault <ocid>), then re-run setup")
    if any(marker in lowered for marker in SCH_LIMIT_LOG):
        return ("sch_limit",
                "a Service Connector Hub limit was hit - the tenancy needs roughly one hub per five compartments",
                "request a service limit increase (Connectors > connector pools) in the OCI console, then re-run setup")
    if any(marker in lowered for marker in IAM_LOG):
        return ("iam",
                "the OCI CLI user lacks a permission the stack needs (create users, groups, dynamic groups, or policies - typically the Identity Domain Administrator role plus policy rights in the root compartment)",
                "have the tenancy administrator run the setup, or grant the missing rights, then re-run")
    if any(marker in lowered for marker in LEFTOVER_LOG):
        return ("leftover",
                "a Datadog resource from a previous install already exists, so the stack refuses to create a duplicate",
                "this is a pre-June-2025 manual install or a partial run: remove the leftovers (the repo's oci-integration-cleanup tool) or pass --existing-user/--existing-group to adopt them")
    return ("unknown",
            "the apply job failed for a reason the logs below name",
            "read the log tail, fix what it names, and re-run setup")


def wait_for_job(job_id, home_region, profile, wait_seconds):
    """Poll the apply job to a terminal state; returns the state ('' on timeout)."""
    deadline = time.monotonic() + wait_seconds
    started = time.time()
    while True:
        state = job_state(job_id, home_region, profile)
        if state in ("SUCCEEDED", "FAILED", "CANCELED", "CANCELING"):
            return state
        if time.monotonic() >= deadline:
            return ""
        say("apply job %s: %s (%dmin elapsed of %dmin budget)" % (
            job_id, state or "UNKNOWN", int((time.time() - started) / 60), wait_seconds // 60))
        time.sleep(QUICKSTART_POLL_SECONDS)


def run_apply(stack_id, home_region, profile, wait_seconds, apply_attempts):
    """Run the apply job to completion, diagnosing and retrying transient failures - everything
    stays inside this command, with no handoff back to the skill."""
    for attempt in range(1, apply_attempts + 1):
        say("== apply (attempt %d/%d) ==" % (attempt, apply_attempts))
        job_id = create_apply_job(stack_id, home_region, profile)
        say("apply job %s started (the console flow waits up to 30 minutes; polling every %ds)" % (
            job_id, QUICKSTART_POLL_SECONDS))
        state = wait_for_job(job_id, home_region, profile, wait_seconds)
        if state == "SUCCEEDED":
            return job_id
        if state == "":
            die("apply job %s did not finish within %ds and has not been canceled - no new apply "
                "was submitted; monitor this job in Resource Manager until it finishes before "
                "retrying setup" % (job_id, wait_seconds))
        if state == "CANCELING":
            die("apply job %s is still CANCELING - no new apply was submitted; let the cancellation "
                "finish in Resource Manager before retrying setup" % job_id)
        log_text = job_log_text(job_id, home_region, profile)
        tail = [line for line in log_text.splitlines() if line.strip()][-25:]
        say("-- apply job %s ended %s; log tail:" % (job_id, state))
        for line in tail:
            say("   " + line)
        kind, diagnosis, fix = classify_failure(log_text)
        say("diagnosis: %s." % diagnosis)
        say("fix: %s." % fix)
        if kind == "transient" and attempt < apply_attempts:
            say("this is transient - retrying the apply in 30s")
            time.sleep(30)
            continue
        die("the QuickStart stack did not complete (job %s, %s)" % (job_id, kind))
    die("the QuickStart stack did not complete after %d apply attempts" % apply_attempts)


def confirm_registration(creds, tenancy):
    """The stack registers the tenancy itself during the apply; confirm it landed."""
    for attempt in range(1, REGISTRATION_POLLS + 1):
        entry, refusal = find_registration(creds, tenancy)
        if refusal:
            die(refusal)
        if entry is not None:
            return entry
        if attempt == REGISTRATION_POLLS:
            break
        say("registration not visible yet (%d/%d) - retrying in %ds" % (
            attempt, REGISTRATION_POLLS, REGISTRATION_INTERVAL))
        time.sleep(REGISTRATION_INTERVAL)
    die(
        "the stack succeeded but tenancy %s is not registered on %s - the stack's Datadog calls "
        "went somewhere else. Check that DD_SITE/DD_API_KEY/DD_APP_KEY point at the org you "
        "want (the stack wrote its registration through them), then inspect the apply job logs" % (
            tenancy, creds["DD_SITE"])
    )


def cmd_setup_quickstart(args):
    say("== keys ==")
    creds = load_credentials(args.site)
    site, refusal = validate_keys(creds)
    if refusal:
        die(refusal)

    say("")
    say("== profile ==")
    identity, refusal = profile_identity(args.profile)
    if refusal:
        die(refusal, EXIT_PROFILE)
    say("profile [%s]: tenancy %s, home region %s (%d subscribed regions)" % (
        args.profile, identity["tenancy"], identity["home_region"], len(identity["regions"])))

    say("")
    say("== existing ==")
    entry, refusal = find_registration(creds, identity["tenancy"])
    if refusal:
        die(refusal)
    stack_compartment = args.stack_compartment or identity["tenancy"]
    stack = find_stack(args.stack_name, stack_compartment, identity["home_region"], args.profile)
    if entry is not None and stack is None:
        say("tenancy %s is already registered on %s, and no %s stack exists here to adopt" % (
            identity["tenancy"], site, args.stack_name))
        say("- it was integrated by other means, so there is nothing to set up, and a second stack")
        say("would duplicate it. Confirm health with verify, or delete the registration first if")
        say("it should be redone")
        return EXIT_EXISTS
    if entry is not None:
        say("tenancy %s is already registered on %s - refreshing the existing %s stack" % (
            identity["tenancy"], site, args.stack_name))
        say("and re-applying it (this is how later-subscribed regions are provisioned; the apply")
        say("is idempotent)")

    say("")
    say("== stack ==")
    say("template: %s" % QUICKSTART_ZIP_URL)
    variables = stack_variables(creds, identity, args)
    say("variables: %s" % summarize_variables(variables))
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="dd-oci-quickstart-") as tmp:
        zip_path = Path(tmp) / "datadog-integration.zip"
        digest = download_stack(zip_path)
        say("sha256=%s (verified before anything touches the tenancy)" % digest)
        variables_path = Path(tmp) / "stack-variables.json"
        variables_path.write_text(json.dumps(variables), encoding="utf-8")

        if stack is None:
            result = oci_cli(
                ["resource-manager", "stack", "create",
                 "--compartment-id", stack_compartment,
                 "--display-name", args.stack_name,
                 "--description", "Datadog OCI integration QuickStart (%s)" % QUICKSTART_RELEASE,
                 "--config-source", str(zip_path),
                 "--variables", "file://%s" % variables_path,
                 "--terraform-version", QUICKSTART_TERRAFORM_VERSION,
                 "--wait-for-state", "ACTIVE", "--max-wait-seconds", "300", "--wait-interval-seconds", "5",
                 "--query", "data.id", "--raw-output"],
                profile=args.profile, region=identity["home_region"])
            if result.returncode != 0:
                die("stack create FAILED:\n%s" % (result.stderr or result.stdout).strip()[:500])
            stack_id = result.stdout.strip()
            say("stack %s created in %s (compartment %s)" % (
                args.stack_name, identity["home_region"], stack_compartment))
        else:
            stack_id = stack["id"]
            say("stack %s already exists (a previous run created it) - refreshing its config and" % args.stack_name)
            say("variables, then applying again; the apply is idempotent")
            result = oci_cli(
                ["resource-manager", "stack", "update", "--stack-id", stack_id, "--force",
                 "--config-source", str(zip_path),
                 "--variables", "file://%s" % variables_path,
                 "--terraform-version", QUICKSTART_TERRAFORM_VERSION],
                profile=args.profile, region=identity["home_region"])
            if result.returncode != 0:
                die("stack update FAILED:\n%s" % (result.stderr or result.stdout).strip()[:500])

    say("")
    run_apply(stack_id, identity["home_region"], args.profile, args.wait_seconds, args.apply_attempts)

    say("")
    say("== registration ==")
    entry = confirm_registration(creds, identity["tenancy"])
    say("registered: tenancy %s %r (site %s, config_version %s)" % (
        identity["tenancy"], entry.get("tenancy_name") or "?", site,
        entry.get("config_version") or entry.get("attributes", {}).get("config_version") or "?"))
    say("")
    say("next: python3 -I -B %s verify --tenancy %s --site %s" % (Path(__file__).resolve(), identity["tenancy"], site))
    say("then: python3 -I -B %s metrics (first OCI metrics usually take 5-10 minutes)" % Path(__file__).resolve())
    return 0


def cmd_setup_terraform(args):
    """Terraform mode: the pre-existing module flow, driven through tf.py, stopping at the saved
    plan for the user's approval - the apply is a separate step on purpose."""
    result = subprocess.run(["terraform", "version"], capture_output=True, text=True)
    if result.returncode != 0:
        die("terraform mode needs the terraform CLI - https://developer.hashicorp.com/terraform/install")

    say("== keys ==")
    creds = load_credentials(args.site)
    site, refusal = validate_keys(creds)
    if refusal:
        die(refusal)

    say("")
    say("== profile ==")
    identity, refusal = profile_identity(args.profile)
    if refusal:
        die(refusal, EXIT_PROFILE)

    say("")
    say("== precheck ==")
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(TF), "precheck", "--tenancy", identity["tenancy"],
         *(["--dir", args.dir] if args.dir else [])],
        env=helper_environment(creds, args.profile), stdout=subprocess.PIPE, text=True)
    if result.returncode != 0:
        say("precheck stopped (exit %d) - its output above says what already exists; act on it" % result.returncode)
        return result.returncode
    print(result.stdout, end="")
    try:
        precheck = json.loads(result.stdout)
    except ValueError:
        die("precheck returned invalid JSON - refusing to generate Terraform")
    if not isinstance(precheck, dict):
        die("precheck returned an invalid result - refusing to generate Terraform")
    action = precheck.get("action")
    if action not in ("clean_install", "update_in_place", "partial_rollback"):
        say(precheck.get("message") or "precheck refused setup - resolve its action before continuing")
        return EXIT_EXISTS if action == "import_needed" else 1

    say("")
    say("== generate ==")
    gen_args = ["gen", "--site", site, "--tenancy", identity["tenancy"], "--user", identity["user"],
                "--profile", args.profile]
    if args.dir:
        gen_args += ["--dir", args.dir]
    if args.no_logs:
        gen_args += ["--no-logs-enabled"]
    if args.force:
        gen_args += ["--force"]
    code = run_python(TF, gen_args, helper_environment(creds, args.profile))
    if code == 2:
        say("the module file already exists - re-run with --force only after reviewing what it replaces")
        return code
    if code != 0:
        return code

    say("")
    say("== plan ==")
    code = run_python(TF, ["plan", *(["--dir", args.dir] if args.dir else [])],
                      helper_environment(creds, args.profile))
    if code != 0:
        return code
    say("")
    say("the saved plan holds both Datadog keys in cleartext - show it to the user, and only after")
    say("their approval run: python3 -I -B %s apply %s" % (SCRIPTS / "oci.py", "--dir %s" % args.dir if args.dir else ""))
    return 0


# ---------------------------------------------------------------- subcommands


def cmd_preflight(args):
    creds = load_credentials(args.site)
    site, refusal = validate_keys(creds)
    if refusal:
        die(refusal)
    print("site=%s" % site)
    print("app_base=%s" % app_base(site))
    tools = [("oci", "the OCI CLI - https://docs.oracle.com/iaas/Content/API/SDKDocs/cliinstall.htm"),
             ("terraform", "terraform (terraform mode only) - https://developer.hashicorp.com/terraform/install")]
    for name, hint in tools:
        found = subprocess.run(["sh", "-c", "command -v %s" % name], capture_output=True, text=True).stdout.strip()
        print("%s=%s" % (name, found or ("MISSING (%s)" % hint)))
    say("✓ preflight: keys validated for %s" % site)
    return 0


def cmd_profiles(args):
    creds = load_credentials(args.site)
    _, refusal = validate_keys(creds)
    if refusal:
        die(refusal)
    return run_helper(LIST_PROFILES, [], helper_environment(creds), interpreter="bash")


def cmd_check_existing(args):
    if not TENANCY_RE.match(args.tenancy or ""):
        die("--tenancy must be an ocid1.tenancy.oc1/oc2/oc3 OCID (got %r)" % args.tenancy)
    creds = load_credentials(args.site)
    entries, refusal = registered_tenancies(creds)
    if refusal:
        die(refusal)
    for entry in entries:
        print(json.dumps(entry, indent=2))
        if entry.get("id") == args.tenancy:
            say("✗ tenancy %s is already registered on %s - nothing to set up" % (args.tenancy, creds["DD_SITE"]))
            return EXIT_EXISTS
    say("✓ tenancy %s is not registered on %s" % (args.tenancy, creds["DD_SITE"]))
    return 0


def cmd_setup(args):
    if args.mode == "quickstart":
        for forbidden in ("dir", "force"):
            if getattr(args, forbidden):
                die("--%s is a terraform-mode flag (this run is --mode quickstart)" % forbidden)
        if args.subnets and not all(SUBNET_RE.match(ocid) for ocid in args.subnets):
            die("--subnets must be ocid1.subnet.oc[0-9].* OCIDs (comma-separated, at most one per region)")
        if bool(args.existing_user) != bool(args.existing_group):
            die("--existing-user and --existing-group are an inseparable pair - pass both or neither")
        return cmd_setup_quickstart(args)
    for forbidden in TERRAFORM_REFUSED_FLAGS:
        if getattr(args, forbidden):
            die("--%s is a quickstart-mode flag (this run is --mode terraform)" % forbidden.replace("_", "-"))
    for forbidden, default in (("stack_name", QUICKSTART_STACK_NAME),
                               ("wait_seconds", QUICKSTART_WAIT_SECONDS),
                               ("apply_attempts", QUICKSTART_APPLY_ATTEMPTS)):
        if getattr(args, forbidden) != default:
            die("--%s is a quickstart-mode flag (this run is --mode terraform)" % forbidden.replace("_", "-"))
    return cmd_setup_terraform(args)


def cmd_plan(args):
    creds = load_credentials(args.site)
    return run_python(TF, ["plan", *(["--dir", args.dir] if args.dir else [])], helper_environment(creds))


def cmd_apply(args):
    creds = load_credentials(args.site)
    return run_python(TF, ["apply", *(["--dir", args.dir] if args.dir else [])], helper_environment(creds))


def cmd_verify(args):
    if not TENANCY_RE.match(args.tenancy or ""):
        die("--tenancy must be an ocid1.tenancy OCID (got %r)" % args.tenancy)
    creds = load_credentials(args.site)
    return run_python(VERIFY, ["tenancy", "--tenancy", args.tenancy], helper_environment(creds))


def cmd_metrics(args):
    creds = load_credentials(args.site)
    extra = []
    if args.query:
        extra += ["--query", args.query]
    if args.attempts:
        extra += ["--attempts", str(args.attempts)]
    if args.interval:
        extra += ["--interval", str(args.interval)]
    return run_python(VERIFY, ["metrics"] + extra, helper_environment(creds))


def comma_list(value):
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def main():
    parser = argparse.ArgumentParser(prog="oci.py", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    def site_flag(p):
        p.add_argument("--site", default=None, help="Datadog site (default: $DD_SITE, then .env.local/.env, else datadoghq.com)")

    p = sub.add_parser("preflight", help="Load and validate the keys; check the tools")
    site_flag(p)
    p.set_defaults(func=cmd_preflight)

    p = sub.add_parser("profiles", help="List OCI CLI profiles cross-referenced with Datadog")
    site_flag(p)
    p.set_defaults(func=cmd_profiles)

    p = sub.add_parser("check-existing", help="Is the tenancy already registered with Datadog?")
    p.add_argument("--tenancy", required=True, help="tenancy OCID (ocid1.tenancy...)")
    site_flag(p)
    p.set_defaults(func=cmd_check_existing)

    p = sub.add_parser("setup", help="The whole flow in one command")
    p.add_argument("--mode", choices=("quickstart", "terraform"), default="quickstart",
                   help="quickstart (default): the pinned Resource Manager stack via the OCI CLI; "
                        "terraform: the module flow through tf.py, stopping at the saved plan")
    p.add_argument("--profile", default=os.environ.get("OCI_CLI_PROFILE") or "DEFAULT",
                   help="OCI CLI profile (default: $OCI_CLI_PROFILE, else DEFAULT)")
    site_flag(p)
    # the tile's toggles
    p.add_argument("--no-logs", action="store_true", help="disable log collection (the tile enables it by default)")
    p.add_argument("--no-events", action="store_true", help="disable event collection (the tile enables it by default)")
    p.add_argument("--logs-only", action="store_true",
                   help="metrics/resources/events off but available (logs only) - the schema's uncommon variant")
    # the ORM wizard's optional sections
    p.add_argument("--subnets", type=comma_list, default=[],
                   help="existing subnet OCIDs, comma-separated (at most one per region); default: a new VCN and subnet per region")
    p.add_argument("--existing-user", default=None, help="OCID of an existing OCI user (pair with --existing-group)")
    p.add_argument("--existing-group", default=None, help="OCID of an existing OCI group (pair with --existing-user)")
    p.add_argument("--no-regional-vaults", action="store_true",
                   help="keep the vault only in the home region (default: a vault per subscribed region, as Datadog recommends)")
    p.add_argument("--existing-vault", default=None,
                   help="OCID of an existing home-region datadog-vault to reuse (vault-quota escape hatch)")
    p.add_argument("--resource-compartment", default=None,
                   help="existing compartment for all Datadog resources (default: a 'Datadog' compartment is created)")
    p.add_argument("--stack-compartment", default=None,
                   help="compartment for the Resource Manager stack itself (default: the tenancy root)")
    p.add_argument("--domain", default=None, help="identity domain OCID for the created user/group (needs --user-email)")
    p.add_argument("--user-email", default=None, help="notification email for the created user (with --domain)")
    p.add_argument("--defined-tags", type=comma_list, default=[],
                   help="defined tags for all resources, comma-separated namespace.key:value entries")
    p.add_argument("--custom-site", default=None,
                   help="custom intake host base for DNS-failover sites (custom_datadog_site)")
    p.add_argument("--sequential", action="store_true",
                   help="apply regional stacks one at a time (low concurrent-job-limit tenancies)")
    # the run
    p.add_argument("--stack-name", default=QUICKSTART_STACK_NAME, help="stack display name (default: datadog-integration)")
    p.add_argument("--wait-seconds", type=int, default=QUICKSTART_WAIT_SECONDS,
                   help="apply wait budget per attempt (default: %d)" % QUICKSTART_WAIT_SECONDS)
    p.add_argument("--apply-attempts", type=int, default=QUICKSTART_APPLY_ATTEMPTS,
                   help="max apply attempts on transient failure (default: %d)" % QUICKSTART_APPLY_ATTEMPTS)
    # terraform mode
    p.add_argument("--dir", default=None, help="terraform mode: project directory (default: tf.py's own)")
    p.add_argument("--force", action="store_true", help="terraform mode: overwrite an existing main.tf")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("plan", help="terraform mode: init and save a plan (tf.py plan)")
    p.add_argument("--dir", default=None)
    site_flag(p)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("apply", help="terraform mode: apply the saved plan (tf.py apply)")
    p.add_argument("--dir", default=None)
    site_flag(p)
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("verify", help="Confirm the tenancy is registered (verify.py tenancy)")
    p.add_argument("--tenancy", required=True, help="tenancy OCID (ocid1.tenancy...)")
    site_flag(p)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("metrics", help="Poll for the first OCI metrics (verify.py metrics)")
    p.add_argument("--query", default=None, help="override the metric query")
    p.add_argument("--attempts", type=int, default=None, help="max poll attempts")
    p.add_argument("--interval", type=int, default=None, help="seconds between attempts")
    site_flag(p)
    p.set_defaults(func=cmd_metrics)

    args = parser.parse_args()
    code = args.func(args)
    raise SystemExit(code if isinstance(code, int) else 0)


if __name__ == "__main__":
    main()
