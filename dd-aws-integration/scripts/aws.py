#!/usr/bin/env python3
"""Deterministic helpers for the Datadog AWS integration skill.

Single entry point, Python 3.11+ stdlib only; run as:

    python3 -I -B <skill>/scripts/aws.py <subcommand> [options]

DD_SITE / DD_API_KEY / DD_APP_KEY are loaded from the environment, then .env.local, then .env
(environment wins; first match per file). Key values are never printed, never passed as process
arguments, and leave this process only as HTTP headers or as environment variables of the
terraform / helper processes this script starts. The heavy lifting (state reconciliation,
Terraform rendering, policy-name recovery, sign-in) stays in the sibling scripts this file
drives: aws-setup.sh (credentials), tf.py (precheck / gen / fix), verify.py (registration check).

Quickstart mode replicates the Datadog UI's CloudFormation flow with the AWS CLI instead of the
console: it creates a Datadog setup workflow, generates the external ID, and runs the pinned
main_workflow.yaml stack whose Lambda reports progress back to Datadog - the backend creates the
account registration when the stack reaches CREATE_COMPLETE.
"""

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

SCRIPTS = Path(__file__).resolve().parent
AWS_SETUP = SCRIPTS / "aws-setup.sh"
TF = SCRIPTS / "tf.py"
VERIFY = SCRIPTS / "verify.py"
ENV_KEYS = ("DD_SITE", "DD_API_KEY", "DD_APP_KEY")
KEY_FILES = (".env.local", ".env")
SITE_SUFFIXES = ("datadoghq.com", "datadoghq.eu", "ddog-gov.com")
SITE_CHARS = re.compile(r"^[A-Za-z0-9.-]+$")
ACCOUNT_RE = re.compile(r"^[0-9]{12}$")
HTTP_TIMEOUT = 20
METRICS_WINDOW = 15 * 60
DEFAULT_TF_DIR = "./dd-aws-integration"
DEFAULT_METRIC = "aws.ec2.cpuutilization"
SPARK_LEVELS = "▁▂▃▄▅▆▇█"
EXIT_EXISTS = 3  # precheck: the account is already registered - nothing to do
EXIT_CONSOLE = 4  # the browser sign-in is gated until the user confirms console sign-in
# dd-account-setup owns the browser sign-in; setup-keys never opens one - it creates the pair
# directly through the already-authenticated pup session and dispatches to the skill when the
# session cannot (not logged in, missing key scopes, wrong site, or creation failed).
GOV_SITES = ("ddog-gov.com", "us2.ddog-gov.com")
# the scopes a session needs to create the pair; the same set account-setup.sh signs in with
KEY_SCOPES = ("api_keys_read", "api_keys_write", "org_app_keys_read", "org_app_keys_write", "user_app_keys")
MANUAL_SETUP_DOC = "https://docs.datadoghq.com/integrations/guide/aws-manual-setup/"
# The Datadog Forwarder Lambda (log forwarding inside this onboarding): the fixed names the
# registry module's defaults produce. The secret name is per-region, so every regional forwarder
# uses the same one; the function name is the module default and the collision check-forwarder
# and verify --forwarder-regions rely on.
FORWARDER_SECRET_NAME = "datadog-forwarder-api-key"
FORWARDER_FUNCTION_NAME = "DatadogForwarder"
REGION_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d+$")
LOGS_WINDOW = 15 * 60
# What the forwarder module creates in the account - the deployment-right preview, probed
# read-only via iam:SimulatePrincipalPolicy before the log questions are asked. Unlike
# Azure's LFO (whose ARM deployment right terraform plan never sees), the forwarder is plain
# Terraform, so plan/apply also surfaces any insufficiency; the probe exists so the choice to
# skip logs happens BEFORE the questions, not after a failed apply. Not exhaustive by design -
# the module may need a few more granular actions; apply fails loudly on those.
FORWARDER_ACTIONS = (
    "lambda:CreateFunction",
    "iam:CreateRole",
    "iam:CreatePolicy",
    "secretsmanager:CreateSecret",
    "logs:CreateLogGroup",
)

# The Datadog AWS account that gets sts:AssumeRole on the generated IAM role, for a commercial
# (partition "aws") account, keyed on DD_SITE. GovCloud-partition accounts, China-partition
# accounts, and us2.ddog-gov.com (US2-FED) are deliberately absent: Datadog publishes different
# ids for those and this skill does not carry the values - resolve them from MANUAL_SETUP_DOC
# with the page's DATADOG SITE selector set to the user's site, never by falling back to a
# commercial default.
TRUSTED_BY_SITE = {
    "ap1.datadoghq.com": "417141415827",
    "ap2.datadoghq.com": "412381753143",
    "ddog-gov.com": "392588925713",
    "uk1.datadoghq.com": "117348461845",
    "datadoghq.com": "464622532012",
    "us3.datadoghq.com": "464622532012",
    "us5.datadoghq.com": "464622532012",
    "datadoghq.eu": "464622532012",
}

# Quickstart mode: the same pinned main_workflow.yaml the Datadog UI's CloudFormation flow links
# to, driven through the AWS CLI. The URL carries the version, and the SHA-256 is verified on
# every download - the stack is created from the exact bytes checked, passed via --template-body
# (the template is under the 51,200-byte body limit), never a mutable "latest" fetch. Upgrading
# means bumping both pins together, the same way the release pin is updated.
QUICKSTART_TEMPLATE_VERSION = "v4.22.1"
QUICKSTART_TEMPLATE_URL = (
    "https://datadog-cloudformation-template-quickstart.s3.us-east-1.amazonaws.com"
    "/aws/%s/main_workflow.yaml" % QUICKSTART_TEMPLATE_VERSION
)
QUICKSTART_TEMPLATE_SHA256 = "ca6ed69e45ad4c57ace86ce3df0fad4ba35ed003df87e2485636792b183fe52a"
QUICKSTART_STACK_NAME = "DatadogIntegration"
QUICKSTART_ROLE_NAME = "DatadogIntegrationRole"
QUICKSTART_REGION_DEFAULT = "us-east-1"
QUICKSTART_WAIT_SECONDS = 30 * 60
QUICKSTART_POLL_SECONDS = 10
# Consecutive failed status reads wait_for_stack tolerates before giving up - a throttled or
# blipped describe-stacks response is not a terminal stack verdict.
QUICKSTART_LOOKUP_BUDGET = 3
def die(message, code=1):
    print(message, file=sys.stderr)
    raise SystemExit(code)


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
    return values


def require_keys(creds):
    missing = [key for key in ("DD_API_KEY", "DD_APP_KEY") if not creds.get(key)]
    if missing:
        die(
            ", ".join(missing)
            + " not set - run dd-account-setup (commercial sites) or supply directly (government sites)"
        )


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


def helper_environment(creds, terraform=False):
    """Environment for child helper processes: the loaded keys, never on a command line."""
    env = dict(os.environ)
    for key in ENV_KEYS:
        env[key] = creds[key]
    env["APP_BASE"] = app_base(creds["DD_SITE"])
    if terraform:
        env["TF_IN_AUTOMATION"] = "1"
    return env


# ---------------------------------------------------------------- shared child-script drivers


def run_command(command, **kwargs):
    return subprocess.run(command, capture_output=True, text=True, **kwargs)


def run_helper(script, arguments, env, capture_stdout=False):
    """Run a sibling python helper; keys reach it via the environment only."""
    command = [sys.executable, "-I", "-B", str(script)] + arguments
    if capture_stdout:
        result = subprocess.run(command, env=env, stdout=subprocess.PIPE, text=True)
        return result.returncode, result.stdout or ""
    return subprocess.run(command, env=env).returncode, ""


def aws_cli(arguments, profile=None):
    """Run an aws CLI read; returns CompletedProcess (credentials never on the command line)."""
    command = ["aws"]
    if profile:
        command += ["--profile", profile]
    return subprocess.run(command + arguments, capture_output=True, text=True)


def caller_identity(profile=None):
    # --output json: the caller's CLI default may be text/table/yaml, which json.loads
    # rejects - the identity is only trustworthy parsed, so ask for json explicitly
    # (aws-setup.sh's identity() does the same).
    result = aws_cli(["sts", "get-caller-identity", "--output", "json"], profile)
    if result.returncode != 0:
        return None, (result.stderr or result.stdout).strip()
    try:
        payload = json.loads(result.stdout)
        return payload, None
    except ValueError:
        return None, "sts get-caller-identity returned unparseable output"


def trusted_account_for(creds, profile=None):
    """The Datadog AWS account id for the verified site + the credentials' ARN partition.

    Returns (account_id, None) or (None, refusal) where refusal explains where the id must be
    read instead - GovCloud / China partitions and US2-FED have no entry in TRUSTED_BY_SITE on
    purpose, and a wrong trust policy is exactly the failure this prevents.
    """
    payload, error = caller_identity(profile)
    if error:
        return None, "could not read the AWS identity (%s) - fix the credentials, then re-run" % error
    arn = str(payload.get("Arn", ""))
    partition = arn.split(":")[1] if arn.count(":") >= 2 else ""
    if partition != "aws":
        return None, (
            "the credentials belong to partition %r, for which this skill carries no trusted "
            "account id - read it from %s with the page's DATADOG SITE selector set to the "
            "user's site (it distinguishes the commercial value from the GovCloud one); never "
            "fall back to a commercial default" % (partition, MANUAL_SETUP_DOC)
        )
    site = creds["DD_SITE"]
    if site not in TRUSTED_BY_SITE:
        return None, (
            "no trusted account id is carried for site %s - read it from %s with the page's "
            "DATADOG SITE selector set to this site; never fall back to a commercial default"
            % (site, MANUAL_SETUP_DOC)
        )
    return TRUSTED_BY_SITE[site], None


def pinned_profile(explicit=None):
    """The named profile the generated aws provider should pin, or None for ambient credentials.

    Explicit flag wins, then an ambient AWS_PROFILE / AWS_DEFAULT_PROFILE (aws-setup.sh verified
    through it), else the resolved credential source decides: a shared credentials/config file
    (e.g. the default profile a browser sign-in wrote) is worth pinning, env keys and instance
    roles are ambient and must stay ambient.
    """
    if explicit:
        return explicit
    ambient = os.environ.get("AWS_PROFILE") or os.environ.get("AWS_DEFAULT_PROFILE")
    if ambient:
        return ambient
    result = aws_cli(["configure", "list"])
    for line in (result.stdout or "").splitlines():
        fields = line.split()
        if fields and fields[0] == "access_key" and len(fields) >= 3:
            return "default" if fields[-1].startswith(("shared-", "config-file", "credentials-file")) else None
    return None


# ---------------------------------------------------------------- quickstart (CloudFormation via CLI)


def registered_accounts(creds):
    """Datadog's AWS registrations via List all AWS integration accounts. Returns
    (entries, None) or (None, refusal) - a non-200 is an error to surface, never 'not connected'."""
    status, body = request(
        "GET",
        "https://api.%s/api/v2/integration/aws/accounts" % creds["DD_SITE"],
        headers=datadog_headers(creds),
    )
    if status != 200:
        return None, "listing Datadog's AWS registrations returned HTTP %s: %s" % (
            status, (body or "")[:300],
        )
    try:
        return json.loads(body).get("data", []), None
    except ValueError:
        return None, "the registrations response was not parseable JSON"


def find_registration(creds, account):
    """The Datadog registration entry for the account, or None when the list has no match."""
    entries, refusal = registered_accounts(creds)
    if refusal:
        return None, refusal
    for entry in entries:
        if isinstance(entry, dict) and (entry.get("attributes") or {}).get("aws_account_id") == account:
            return entry, None
    return None, None


def quickstart_region(explicit, profile):
    """The region the stack is created in: explicit flag, then the CLI's configured region, then
    us-east-1 (the console flow's own default). IAM is global; the region only decides where the
    workflow-status Lambda and - when log forwarding is on - the Forwarder Lambda run."""
    if explicit:
        if not REGION_RE.match(explicit):
            die("--region %r is not an AWS region name" % explicit)
        return explicit
    configured = aws_cli(["configure", "get", "region"], profile)
    if configured.returncode == 0 and configured.stdout.strip():
        region = configured.stdout.strip()
        if REGION_RE.match(region):
            return region
    return QUICKSTART_REGION_DEFAULT


def download_quickstart_template(destination):
    """Fetch the pinned quickstart template and require its SHA-256 before anything runs against
    the account. The stack is created from these exact verified bytes via --template-body."""
    req = urllib.request.Request(QUICKSTART_TEMPLATE_URL, method="GET")
    try:
        with OPENER.open(req, timeout=HTTP_TIMEOUT) as resp:
            if resp.status != 200:
                die("download of the quickstart template returned HTTP %s" % resp.status)
            content = resp.read()
    except (urllib.error.HTTPError, urllib.error.URLError, OSError) as error:
        die("download of the quickstart template failed: %s" % (error,))
    digest = hashlib.sha256(content).hexdigest()
    if digest != QUICKSTART_TEMPLATE_SHA256:
        die(
            "SHA-256 mismatch for %s: got %s, expected %s - the pinned template changed upstream; "
            "re-pin both the version and the digest together after reviewing the diff"
            % (QUICKSTART_TEMPLATE_URL, digest, QUICKSTART_TEMPLATE_SHA256)
        )
    destination.write_bytes(content)
    return digest


def stack_lookup(stack_name, region, profile):
    """The stack's status record, or (None, None) when it does not exist, or (None, error)."""
    result = aws_cli(
        ["cloudformation", "describe-stacks", "--stack-name", stack_name,
         "--region", region, "--output", "json"],
        profile,
    )
    if result.returncode != 0:
        stderr = result.stderr or ""
        if "does not exist" in stderr or "StackNotFound" in stderr:
            return None, None
        return None, (stderr or result.stdout).strip()[:300]
    try:
        stacks = json.loads(result.stdout).get("Stacks", [])
    except ValueError:
        return None, "describe-stacks returned unparseable output"
    if not stacks:
        return None, None
    return stacks[0], None


def stack_parameter(stack, key):
    """One resolved parameter value from the stack's record, "" when absent. The masked
    NoEcho parameters read back as asterisks and are never requested through this."""
    for parameter in stack.get("Parameters", []):
        if parameter.get("ParameterKey") == key:
            return parameter.get("ParameterValue") or ""
    return ""


def external_id_from_role(role_name, profile):
    """The external ID out of an existing integration role's trust policy - the recovery path
    for a stack that completed while its registration did not: the ID was generated for the
    original run and the role is the only durable record of it. Returns (id, None) or
    (None, refusal)."""
    result = aws_cli(["iam", "get-role", "--role-name", role_name, "--output", "json"], profile)
    if result.returncode != 0:
        return None, "reading the role %s failed: %s" % (role_name, (result.stderr or result.stdout).strip()[:300])
    try:
        document = json.loads(result.stdout)["Role"]["AssumeRolePolicyDocument"]
    except (ValueError, KeyError, TypeError):
        return None, "the role %s response did not carry a parseable trust policy" % role_name
    if isinstance(document, str):
        try:
            document = json.loads(document)
        except ValueError:
            return None, "the role %s trust policy was not parseable JSON" % role_name
    for statement in document.get("Statement", []):
        condition = statement.get("Condition") or {}
        values = (condition.get("StringEquals") or {}).get("sts:ExternalId")
        if values:
            if isinstance(values, list) and values:
                return str(values[0]), None
            return str(values), None
    return None, "the role %s trust policy has no sts:ExternalId condition" % role_name


def stack_events_tail(stack_name, region, profile, limit=12):
    """The most recent stack events, failure diagnosis for a failed or rolled-back create."""
    result = aws_cli(
        ["cloudformation", "describe-stack-events", "--stack-name", stack_name,
         "--region", region, "--output", "json"],
        profile,
    )
    if result.returncode != 0:
        return
    try:
        events = json.loads(result.stdout).get("StackEvents", [])
    except ValueError:
        return
    for event in events[:limit]:
        status = event.get("ResourceStatus", "")
        if "FAILED" in status or "ROLLBACK" in status:
            print("  %s  %s  %s" % (
                event.get("ResourceType", ""), status,
                (event.get("ResourceStatusReason") or "").strip()[:200],
            ))


def wait_for_stack(stack_name, region, profile):
    """Poll the stack until it reaches a terminal status. Returns True on CREATE_COMPLETE. A
    throttled or blipped describe-stacks response is retried, not treated as terminal - a
    single bad read must not abandon a stack that is still creating."""
    deadline = time.monotonic() + QUICKSTART_WAIT_SECONDS
    consecutive_errors = 0
    reported = ""
    while time.monotonic() < deadline:
        stack, error = stack_lookup(stack_name, region, profile)
        if error:
            consecutive_errors += 1
            if consecutive_errors >= QUICKSTART_LOOKUP_BUDGET:
                print("could not read the stack status %d times in a row (last: %s)" % (consecutive_errors, error))
                print("the stack may still be creating - check it with:")
                print("  aws cloudformation describe-stacks --stack-name %s --region %s" % (stack_name, region))
                return False
            time.sleep(QUICKSTART_POLL_SECONDS)
            continue
        consecutive_errors = 0
        if stack is None:
            print("the stack %s disappeared mid-create - nothing to wait for" % stack_name)
            return False
        status = stack.get("StackStatus", "")
        if status != reported:
            print("stack: %s" % status)
            reported = status
        if status == "CREATE_COMPLETE":
            return True
        if status in ("CREATE_FAILED", "ROLLBACK_COMPLETE", "ROLLBACK_FAILED", "DELETE_COMPLETE", "DELETE_FAILED"):
            print("stack creation ended in %s - recent events:" % status)
            stack_events_tail(stack_name, region, profile)
            print("full events: aws cloudformation describe-stack-events --stack-name %s --region %s" % (stack_name, region))
            return False
        time.sleep(QUICKSTART_POLL_SECONDS)
    print("timed out after %d minutes waiting for the stack - check its events with:" % (QUICKSTART_WAIT_SECONDS // 60))
    print("  aws cloudformation describe-stack-events --stack-name %s --region %s" % (stack_name, region))
    return False


def print_stack_outputs(stack):
    for output in stack.get("Outputs", []):
        print("  %-22s %s" % (output.get("OutputKey", ""), output.get("OutputValue", "")))


def quickstart_stack_parameters(creds, site, external_id, workflow_id, install_forwarder, role_name):
    """The stack parameters in the console quickcreate URL's exact names. APIKey / APPKey travel
    through a 0600 parameters file read by the CLI (file://), never the command line; the
    template marks both NoEcho, so describe-stacks masks them afterwards."""
    parameters = [
        {"ParameterKey": "APIKey", "ParameterValue": creds["DD_API_KEY"]},
        {"ParameterKey": "APPKey", "ParameterValue": creds["DD_APP_KEY"]},
        {"ParameterKey": "DatadogSite", "ParameterValue": site},
        {"ParameterKey": "WorkflowId", "ParameterValue": workflow_id},
        {"ParameterKey": "ExternalId", "ParameterValue": external_id},
        {"ParameterKey": "InstallLambdaLogForwarder", "ParameterValue": "true" if install_forwarder else "false"},
    ]
    if role_name:
        parameters.append({"ParameterKey": "IAMRoleName", "ParameterValue": role_name})
    return parameters


def generate_external_id(creds):
    """A fresh external ID via the public Generate a new external ID endpoint - the same purpose
    the UI's internal generate_cloudformation_external_id serves, on an endpoint that accepts
    API-key auth. Returns (external_id, None) or (None, refusal)."""
    status, body = request(
        "POST",
        "https://api.%s/api/v2/integration/aws/generate_new_external_id" % creds["DD_SITE"],
        headers=dict(datadog_headers(creds), **{"Content-Type": "application/json"}),
        data=b"{}",
    )
    if status != 200:
        return None, "generating the external ID returned HTTP %s: %s" % (status, (body or "")[:300])
    try:
        external_id = str(json.loads(body)["data"]["attributes"]["external_id"]).strip()
    except (ValueError, KeyError, TypeError):
        return None, "the external-ID response was not the expected JSON:API shape"
    if not external_id:
        return None, "the external-ID response carried an empty value"
    return external_id, None


def logs_services(creds):
    """The org's log-ready service IDs (the autosubscription source menu). Returns
    (ids, None) or (None, refusal) - the caller decides whether unavailability blocks."""
    status, body = request(
        "GET",
        "https://api.%s/api/v2/integration/aws/logs/services" % creds["DD_SITE"],
        headers=datadog_headers(creds),
    )
    if status != 200:
        return None, "listing the AWS log services returned HTTP %s" % status
    try:
        ids = json.loads(body)["data"]["attributes"]["logs_services"]
    except (ValueError, KeyError, TypeError):
        return None, "the log services response was not the expected JSON:API shape"
    return [str(item) for item in ids], None


def validate_log_sources(creds, sources):
    """Names the registration accepts: checked against the org's own catalog when it is
    reachable, passed through with a warning when it is not (the create call rejects invalid
    names loudly either way)."""
    if not sources:
        return []
    catalog, refusal = logs_services(creds)
    if refusal:
        print("note: %s - the source names could not be pre-checked" % refusal)
        return sources
    unknown = [name for name in sources if name not in catalog]
    if unknown:
        die("log source(s) %s are not in this org's catalog (%s)" % (", ".join(unknown), ", ".join(catalog)))
    return sources


def forwarder_arn_from_stack(stack, partition, region, account):
    """The stack's DatadogForwarderArn output, with the same fallback ARN the UI builds when the
    output is missing (the forwarder template's function name)."""
    for output in stack.get("Outputs", []):
        if output.get("OutputKey") == "DatadogForwarderArn" and output.get("OutputValue"):
            return output["OutputValue"]
    return "arn:%s:lambda:%s:%s:function:DatadogForwarder" % (partition, region, account)


def create_registration(creds, account, partition, role_name, external_id, cspm, forwarder_arn=None, sources=()):
    """Register the completed stack's account with Datadog - the same POST /api/v2/integration/
    aws/accounts call the Datadog UI fires when the workflow reports stack_complete. Returns
    (config_id, None) or (None, refusal)."""
    attributes = {
        "aws_account_id": account,
        "aws_partition": partition,
        "account_tags": ["aws_account:%s" % account],
        "auth_config": {"role_name": role_name, "external_id": external_id},
    }
    if cspm:
        attributes["resources_config"] = {
            "cloud_security_posture_management_collection": True,
            "extended_collection": True,
        }
    if forwarder_arn:
        attributes["logs_config"] = {
            "lambda_forwarder": {"lambdas": [forwarder_arn], "sources": list(sources)}
        }
    payload = {"data": {"type": "account", "attributes": attributes}}
    status, body = request(
        "POST",
        "https://api.%s/api/v2/integration/aws/accounts" % creds["DD_SITE"],
        headers=dict(datadog_headers(creds), **{"Content-Type": "application/json"}),
        data=json.dumps(payload).encode("utf-8"),
    )
    if status not in (200, 201):
        if status == 409:
            return None, "the account got registered while the stack was running (HTTP 409) - run verify, nothing more to create"
        return None, "creating the registration returned HTTP %s: %s" % (status, (body or "")[:400])
    try:
        config_id = str(json.loads(body)["data"]["id"])
    except (ValueError, KeyError, TypeError):
        return None, "the registration response was not the expected JSON:API shape: %s" % (body or "")[:200]
    return config_id, None


def create_quickstart_stack(stack_name, region, template_path, parameters_path, profile):
    """aws cloudformation create-stack from the verified template bytes and the 0600 parameters
    file - both passed as file:// paths so no value, secret or not, rides the command line."""
    return aws_cli(
        ["cloudformation", "create-stack",
         "--stack-name", stack_name,
         "--region", region,
         "--template-body", "file://%s" % template_path,
         "--parameters", "file://%s" % parameters_path,
         "--capabilities", "CAPABILITY_IAM", "CAPABILITY_NAMED_IAM",
         "--output", "json"],
        profile,
    )


# ---------------------------------------------------------------- key creation through pup


def pup_session(site):
    """pup's session for the TARGET site, from `pup auth status --site`, or {} when pup is
    missing or the command fails. Only a successful (exit 0, JSON) response is parsed; a failed
    command's output is never trusted. authenticated/site/scopes/has_refresh are used; none are
    secrets. Querying the site explicitly keeps an ambient session for another org from
    passing the gate."""
    if not shutil.which("pup"):
        return {}
    try:
        proc = run_command(
            [shutil.which("pup"), "auth", "status", "--site", site, "-o", "json"], timeout=30
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if proc.returncode != 0:
        return {}
    text = proc.stdout or ""
    try:
        return json.loads(text[text.index("{"):]) if "{" in text else {}
    except ValueError:
        return {}


def is_supported_site(site):
    try:
        validate_site(site)
        return True
    except SystemExit:
        return False


def setup_keys_hint(site):
    """The keys_unset guidance. An invalid site never yields a bare `setup-keys` suggestion -
    that would provision against whatever ambient site wins - it asks for a valid site first."""
    if not is_supported_site(site):
        return (
            "DD_SITE %r is not a supported Datadog site - fix it (or pass --site) before creating "
            "keys; then run `setup-keys --site <site>`. If that reports neither the environment "
            "nor pup can produce keys, invoke the dd-account-setup skill" % site
        )
    return (
        "on a commercial site run `setup-keys --site %s` - it checks the pup session (logged in, "
        "key creation scopes, matching site) and creates the pair through pup; only when it "
        "reports neither works, invoke the dd-account-setup skill. On ddog-gov.com or "
        "us2.ddog-gov.com ask the user for the keys directly" % site
    )


def env_file_writable(path):
    """(ok, reason): refuse a git-tracked or unignored env file before any key is created.

    A key file must never be committable: tracked fails outright, and untracked-but-unignored
    would be swept in by a later `git add -A`, so it fails too. Outside a git repository there
    is nothing to commit and the check passes; a git failure that is NOT 'no repository' is
    treated as a refusal rather than as proof the file is safe.
    """
    def git(args):
        try:
            return run_command(["git"] + args)
        except OSError as error:
            return subprocess.CompletedProcess(args, 128, stdout="", stderr=str(error))

    tracked = git(["ls-files", "--error-unmatch", str(path)])
    if tracked.returncode == 0:
        return False, "%s is git-tracked - keys must never land in a committed file" % path
    no_repo = tracked.returncode == 128 and "not a git repository" in (tracked.stderr or "") + (tracked.stdout or "")
    if no_repo:
        return True, ""
    if tracked.returncode != 1:
        return False, "git could not check whether %s is tracked (exit %d)" % (path, tracked.returncode)
    ignored = git(["check-ignore", "-q", str(path)])
    if ignored.returncode == 0:
        return True, ""
    if ignored.returncode != 1:
        return False, "git could not check whether %s is ignored (exit %d)" % (path, ignored.returncode)
    return False, "%s is not git-ignored - add it to .gitignore before creating keys in it" % path


def pup_created(proc, attribute):
    """'id' or 'key' of the created key from a pup create's stdout envelope, or None."""
    if proc is None or proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout or "")["data"]
        return str(data["id"]) if attribute == "id" else str(data["attributes"][attribute])
    except (ValueError, KeyError, TypeError):
        return None


def write_env_file(path, site, api_key, app_key):
    """Rewrite the env file with the new pair, keeping unrelated lines; 0600, atomic.

    Any existing DD_SITE/DD_API_KEY/DD_APP_KEY lines are replaced so the file cannot hold two
    competing pairs. The staging file is created exclusively (O_EXCL, 0600) in the target
    directory, so it cannot follow a symlink or inherit another file's permissions, and is
    removed on every failure path. The key values go nowhere but this file.
    """
    lines = []
    if path.exists():
        lines = [
            line for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
            if not line.startswith(("DD_SITE=", "DD_API_KEY=", "DD_APP_KEY="))
        ]
    lines += ["DD_SITE=%s" % site, "DD_API_KEY=%s" % api_key, "DD_APP_KEY=%s" % app_key]
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write("\n".join(lines) + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def dispatch_account_setup(reason):
    print("%s - neither the environment nor pup can produce keys here" % reason)
    print("invoke the dd-account-setup skill, then re-run preflight")
    return 1


def cmd_setup_keys(args):
    ambient = raw_env_values()
    site = validate_site(args.site or ambient.get("DD_SITE") or "datadoghq.com")
    print("target site: %s" % site)
    if site in GOV_SITES:
        print("government site - account-setup does not provision keys there")
        print("ask the user for DD_API_KEY and DD_APP_KEY directly")
        return 1
    if not shutil.which("pup"):
        return dispatch_account_setup("pup is not installed")
    session = pup_session(site)
    if not session:
        return dispatch_account_setup("pup's session status could not be read for %s" % site)
    if not session.get("authenticated"):
        return dispatch_account_setup("pup is not logged in")
    if session.get("has_refresh") is False:
        return dispatch_account_setup("pup's session cannot refresh and may already be expired")
    session_site = str(session.get("site") or "")
    if not session_site or session_site.lower() != site.lower():
        if session_site:
            print(
                "pup session is on %s, not the target %s - keys would land in the wrong org; re-login "
                "with `pup auth login --site %s --extra-scopes %s`" % (session_site, site, site, ",".join(KEY_SCOPES))
            )
            return dispatch_account_setup("the pup session is on another site")
        return dispatch_account_setup("pup's session status did not name a site, so the org cannot be confirmed")
    missing_scopes = [scope for scope in KEY_SCOPES if scope not in (session.get("scopes") or [])]
    if missing_scopes:
        print("pup session lacks the key-creation scopes: %s" % ", ".join(missing_scopes))
        return dispatch_account_setup("it cannot create the pair without a scoped sign-in")
    env_file = Path.cwd() / ".env.local"
    writable, reason = env_file_writable(env_file)
    if not writable:
        print(reason)
        return dispatch_account_setup("the target env file is not safe for keys")
    key_name = "dd-aws-integration-%s" % time.strftime("%Y%m%d-%H%M%S")
    print("creating DD_API_KEY and DD_APP_KEY through the authenticated pup session (no browser, no sign-in)")
    print("keys land in %s and never print" % env_file)
    pup = shutil.which("pup")
    env = dict(os.environ)
    env["DD_SITE"] = site
    env.pop("DD_OUTPUT", None)
    env.pop("PUP_OUTPUT", None)  # the output format is pinned with -o json below, not inherited

    def create(kind):
        """Run one pup create; returns (proc, error) with exactly one of them set."""
        try:
            return run_command(
                [pup, kind, "create", "--name", key_name, "-o", "json"], env=env, timeout=60
            ), None
        except (OSError, subprocess.TimeoutExpired) as error:
            return None, error

    def report_failure(label, proc, error, redact=()):
        if error is not None:
            print("%s creation failed: %s" % (label, error))
            return
        print("%s creation failed (exit %d)" % (label, proc.returncode))
        for line in (proc.stderr or "").splitlines()[:5]:
            clean = line
            for secret in redact:
                clean = clean.replace(secret, "<redacted>")
            if clean.strip():
                print("  " + clean)

    api, api_error = create("api-keys")
    api_key = pup_created(api, "key")
    if api_key is None:
        report_failure("api key", api, api_error)
        return dispatch_account_setup("pup could not create the pair with the current session")
    api_id = pup_created(api, "id")
    app, app_error = create("app-keys")  # only after the api key exists
    app_key = pup_created(app, "key")
    if app_key is None:
        report_failure("app key", app, app_error, redact=(api_key,))
        if api_id:
            print("the api key WAS created (id %s, name %s) - delete it, or it stays live and unused" % (api_id, key_name))
        return dispatch_account_setup("pup could not create the pair with the current session")
    try:
        write_env_file(env_file, site, api_key, app_key)
    except OSError as error:
        app_id = pup_created(app, "id")
        print("could not write %s: %s" % (env_file, error))
        print("both keys are live (api id %s, app id %s) - delete them or record them safely" % (api_id, app_id))
        return dispatch_account_setup("the created pair could not be persisted")
    overrides = [key for key in ("DD_API_KEY", "DD_APP_KEY") if os.environ.get(key)]
    if overrides:
        print(
            "note: %s is also set in the shell environment, which takes precedence over %s - clear "
            "it before re-running preflight, or the pair can be mixed" % (" and ".join(overrides), env_file)
        )
    print("keys created and written to %s - re-run preflight to validate the pair" % env_file)
    return 0


# ---------------------------------------------------------------- subcommands


def cmd_preflight(args):
    creds = load_credentials(args.site)
    site = creds["DD_SITE"]
    print("DD_SITE=%s   APP_BASE=%s" % (site, app_base(site)))
    print(
        "DD_API_KEY=%s   DD_APP_KEY=%s"
        % ("set" if creds["DD_API_KEY"] else "UNSET", "set" if creds["DD_APP_KEY"] else "UNSET")
    )
    print(
        "terraform: %s" % (shutil.which("terraform") or "MISSING - https://developer.hashicorp.com/terraform/install")
    )
    print("aws CLI:   %s" % (shutil.which("aws") or "MISSING - required by the credentials step"))
    if not creds["DD_API_KEY"] or not creds["DD_APP_KEY"]:
        missing = [key for key in ("DD_API_KEY", "DD_APP_KEY") if not creds[key]]
        print("verdict: keys_unset - %s not set (site %s)" % (" and ".join(missing), site))
        print(setup_keys_hint(site))
        return 1
    status, _ = request(
        "GET", "https://api.%s/api/v1/validate" % site, headers=datadog_headers(creds, app_key=False)
    )
    print("validate:     HTTP %s" % status)
    if status is None:
        print("verdict: unreachable - resolve network access to api.%s, then re-run" % site)
        return 1
    if status == 403:
        print("verdict: api_key_invalid - the key is invalid or from another region; fix DD_SITE (--site), re-check")
        return 1
    if status != 200:
        print("verdict: unexpected - validate returned HTTP %s; do not draw any conclusion" % status)
        return 1
    status_user, body = request(
        "GET", "https://api.%s/api/v2/current_user" % site, headers=datadog_headers(creds)
    )
    print("current_user: HTTP %s" % status_user)
    if status_user == 200:
        print("verdict: ok - both keys are good for %s" % site)
        return 0
    if status_user == 403:
        print(
            "verdict: app_key_invalid - get one at %s/organization-settings/application-keys" % app_base(site)
        )
        return 1
    print("verdict: unexpected - validate %s, current_user %s; response:" % (status, status_user))
    print(body)
    return 1


def console_gate(console_ready, profile):
    """The browser sign-in needs a browser session in the same browser: a cold one is what
    turns the OAuth callback into a 400 or a timeout. Refuse to start it until the user has
    confirmed (via --console-ready) that they have logged in in the browser; credentials
    that already verify skip the browser flow and the gate with it.
    """
    payload, _ = caller_identity(profile)
    if payload is not None or console_ready:
        return True
    print("Your AWS session has expired, please login in the browser.")
    print("Ask the user to login in the browser, then ask Continue or Abandon; on Continue")
    print("re-run with --console-ready")
    return False


def cmd_sign_in(args):
    """aws-setup.sh without --account: sign in and discover the account from the session."""
    if not console_gate(args.console_ready, args.profile):
        return EXIT_CONSOLE
    arguments = [str(AWS_SETUP)]
    if args.region:
        arguments += ["--region", args.region]
    if args.profile:
        arguments += ["--profile", args.profile]
    return subprocess.run(arguments).returncode


def cmd_discover(args):
    payload, error = caller_identity(args.aws_profile)
    if error:
        print("could not read the AWS identity - the credentials step signs in when they are missing:")
        print("  %s" % error)
        return 1
    print("account:   %s" % payload.get("Account", ""))
    print("arn:       %s" % payload.get("Arn", ""))
    print("partition: %s" % str(payload.get("Arn", "")).split(":")[1] if str(payload.get("Arn", "")).count(":") >= 2 else "(unknown)")
    return 0


def cmd_trusted_account(args):
    creds = load_credentials(args.site)
    require_keys(creds)
    trusted, refusal = trusted_account_for(creds, args.aws_profile)
    if refusal:
        print(refusal)
        return 1
    print("trusted account id: %s (site %s, partition aws)" % (trusted, creds["DD_SITE"]))
    return 0


def credentials_step(account, profile):
    """aws-setup.sh: sign in / verify, matching the account. Passthrough stdio (browser flow)."""
    arguments = [str(AWS_SETUP), "--account", account]
    if profile:
        arguments += ["--profile", profile]
    return subprocess.run(arguments).returncode


def configured_role_name(tf_dir):
    """The role name an existing main.tf already manages - a rerun must keep it, not fall
    back to the default name and reconfigure the working role's registration and policies."""
    main = Path(tf_dir, "main.tf")
    if not main.is_file():
        return None
    match = re.search(
        r'aws_auth_config_role\s*\{\s*role_name\s*=\s*"([^"]+)"', main.read_text(errors="replace")
    )
    return match.group(1) if match else None


def precheck_step(creds, account, tf_dir, role_name, profile):
    """tf.py precheck: reconcile local state, Datadog's registrations, and IAM names.

    Returns the parsed JSON verdict dict, or None on a hard failure (already relayed).
    """
    arguments = ["precheck", "--account", account, "--dir", tf_dir]
    if role_name:
        arguments += ["--role-name", role_name]
    if profile:
        arguments += ["--aws-profile", profile]
    code, stdout = run_helper(TF, arguments, helper_environment(creds), capture_stdout=True)
    if code != 0:
        return None
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    print("precheck produced no JSON verdict - do not assume 'nothing exists'")
    return None


def cmd_setup_quickstart(args):
    """The Datadog UI's CloudFormation flow, driven with the AWS CLI instead of the console:
    generate the external ID and a workflow id, create the pinned main_workflow.yaml stack
    (its Lambda reports progress to Datadog along the way), wait for CREATE_COMPLETE, then make
    the same registration POST the UI fires on stack_complete. One round trip, no browser, no
    Terraform."""
    if not ACCOUNT_RE.match(args.account or ""):
        die("account id %r is not 12 digits - find it with the discover subcommand" % args.account)
    sources = [item.strip() for item in (args.log_sources or "").split(",") if item.strip()]
    stack_name = args.stack_name or QUICKSTART_STACK_NAME
    role_name = args.role_name or QUICKSTART_ROLE_NAME

    print("== keys ==")
    creds = load_credentials(args.site)
    if cmd_preflight(argparse.Namespace(site=args.site)) != 0:
        return 1
    site = creds["DD_SITE"]

    print()
    print("== credentials ==")
    if not console_gate(args.console_ready, args.aws_profile):
        return EXIT_CONSOLE
    code = credentials_step(args.account, args.aws_profile)
    if code != 0:
        print("credentials step stopped (exit %s) - relay its output above; it says what to do next" % code)
        return code
    payload, error = caller_identity(args.aws_profile)
    if error:
        print("could not read the AWS identity after the credentials step: %s" % error)
        return 1
    arn = str(payload.get("Arn", ""))
    partition = arn.split(":")[1] if arn.count(":") >= 2 else ""
    if partition != "aws":
        print(
            "the credentials belong to partition %r - the quickstart template bucket this skill "
            "pins is the commercial one; use the AWS integration tile in the Datadog UI for "
            "GovCloud / China accounts" % partition
        )
        return 1
    if str(payload.get("Account", "")) != args.account:
        print("the verified credentials belong to account %s, not %s" % (payload.get("Account"), args.account))
        return 1

    print()
    print("== existing ==")
    entry, refusal = find_registration(creds, args.account)
    if refusal:
        print(refusal)
        return 1
    if entry is not None:
        print("account %s is already registered on %s (config_id %s) - nothing to set up, and a" % (args.account, site, entry.get("id")))
        print("second registration would duplicate it. Confirm health with verify, or delete the")
        print("registration first if it should be redone")
        return EXIT_EXISTS

    region = quickstart_region(args.region, args.aws_profile)
    stack, error = stack_lookup(stack_name, region, args.aws_profile)
    if error:
        print("could not check for an existing %s stack in %s: %s" % (stack_name, region, error))
        return 1
    adopted = None
    if stack is not None:
        if stack.get("StackStatus", "").endswith("_IN_PROGRESS"):
            print("a %s stack is still %s in %s - wait for it to finish, then re-run setup," % (
                stack_name, stack.get("StackStatus", ""), region))
            print("which adopts the CREATE_COMPLETE stack instead of deleting it")
            return 1
        if stack.get("StackStatus") != "CREATE_COMPLETE":
            print("a %s stack already exists in %s (status %s) - a previous Datadog quickstart run" % (stack_name, region, stack.get("StackStatus", "")))
            print("ended before completing. Delete it first (aws cloudformation delete-stack")
            print("--stack-name %s --region %s) or pass a different --stack-name; never stack a" % (stack_name, region))
            print("second integration over it")
            return 1
        stack_site = stack_parameter(stack, "DatadogSite")
        if stack_site and stack_site != site:
            print("the existing %s stack targets %s, not %s - use the original site's keys or" % (
                stack_name, stack_site, site))
            print("reconcile the stack before registering, since adopting it would register a role")
            print("whose trust still targets %s" % stack_site)
            return 1
        adopted = stack
        role_name = stack_parameter(stack, "IAMRoleName") or QUICKSTART_ROLE_NAME
        print("a %s stack already exists in CREATE_COMPLETE - a previous run finished the stack" % stack_name)
        print("but not the registration. Completing the registration from the existing stack")
        print("(role %s, external ID read back from its trust policy; the original run's log" % role_name)
        print("sources and CSM choice were not recorded - pass --log-sources / --cspm to set them now)")
        external_id, refusal = external_id_from_role(role_name, args.aws_profile)
        if refusal:
            print(refusal)
            return 1

    if adopted is None:
        print()
        print("== workflow ==")
        workflow_id = str(uuid.uuid4())
        external_id, refusal = generate_external_id(creds)
        if refusal:
            print(refusal)
            return 1
        print("workflow_id=%s" % workflow_id)
        print("external_id: generated (public generate_new_external_id endpoint)")

        print()
        print("== create stack ==")
        print("template: %s" % QUICKSTART_TEMPLATE_URL)
        install_forwarder = bool(args.enable_log_forwarding)
        if install_forwarder:
            print("the Forwarder Lambda runs in %s and bills per invocation - it forwards logs from" % region)
            print("that region only, and each autosubscribed source adds Datadog ingestion cost")
        os.umask(0o077)
        with tempfile.TemporaryDirectory(prefix="dd-aws-quickstart-") as tmp:
            template_path = Path(tmp) / "main_workflow.yaml"
            digest = download_quickstart_template(template_path)
            print("sha256=%s (verified before anything touches the account)" % digest)
            parameters = quickstart_stack_parameters(
                creds, site, external_id, workflow_id, install_forwarder,
                args.role_name,
            )
            parameters_path = Path(tmp) / "parameters.json"
            parameters_path.write_text(json.dumps(parameters), encoding="utf-8")
            result = create_quickstart_stack(stack_name, region, template_path, parameters_path, args.aws_profile)
            if result.returncode != 0:
                print("create-stack FAILED:")
                print((result.stderr or result.stdout).strip()[:500])
                return 1
            print("stack %s creation started in %s (role %s, forwarder %s)" % (
                stack_name, region, role_name, "on" if install_forwarder else "off"))

        print()
        print("== wait ==")
        if not wait_for_stack(stack_name, region, args.aws_profile):
            return 1
        stack, error = stack_lookup(stack_name, region, args.aws_profile)
        if error:
            print("could not read the finished stack's record: %s" % error)
            return 1
    if stack:
        print_stack_outputs(stack)
    has_forwarder = any(
        output.get("OutputKey") == "DatadogForwarderArn" and output.get("OutputValue")
        for output in (stack or {}).get("Outputs", [])
    )
    if args.enable_log_forwarding and not has_forwarder:
        print("log forwarding was requested, but the stack has no DatadogForwarderArn output -")
        print("reconcile the stack (redeploy it with the forwarder) before registering")
        return 1
    sources = validate_log_sources(creds, sources)

    print()
    print("== register ==")
    forwarder_arn = forwarder_arn_from_stack(stack or {}, partition, region, args.account) if has_forwarder else None
    config_id, refusal = create_registration(
        creds, args.account, partition, role_name, external_id, args.cspm,
        forwarder_arn=forwarder_arn, sources=sources,
    )
    if refusal:
        print(refusal)
        return 1
    print("registered: account %s, config_id %s (site %s)" % (args.account, config_id, site))
    print()
    print("next: verify --account %s --site %s%s%s" % (
        args.account, site,
        " --forwarder-regions %s" % region if forwarder_arn else "",
        " --aws-profile %s" % shlex.quote(args.aws_profile) if args.aws_profile else ""))
    print("then: metrics --account %s --site %s (first AWS metrics usually take 10-15 minutes)" % (args.account, site))
    return 0


def cmd_setup(args):
    mode = (getattr(args, "mode", None) or "quickstart").lower()
    if mode not in ("quickstart", "terraform"):
        die("--mode %r is not one of: quickstart, terraform" % args.mode)
    if mode == "quickstart":
        for flag, value in (("--regions", getattr(args, "regions", None)),
                            ("--forwarder-regions", getattr(args, "forwarder_regions", None)),
                            ("--trusted-account", getattr(args, "trusted_account", None)),
                            ("--dir", getattr(args, "dir", None)),
                            ("--force", getattr(args, "force", False))):
            if value:
                die("%s is a terraform-mode flag - re-run with --mode terraform or drop it" % flag)
        return cmd_setup_quickstart(args)
    for flag, value in (("--stack-name", getattr(args, "stack_name", None)),
                        ("--cspm", getattr(args, "cspm", False)),
                        ("--region", getattr(args, "region", None))):
        if value:
            die("%s is a quickstart-mode flag - re-run with --mode quickstart or drop it" % flag)
    if not ACCOUNT_RE.match(args.account or ""):
        die("account id %r is not 12 digits - find it with the discover subcommand" % args.account)
    tf_dir = args.dir or DEFAULT_TF_DIR

    print("== keys ==")
    creds = load_credentials(args.site)
    if cmd_preflight(argparse.Namespace(site=args.site)) != 0:
        return 1

    print()
    print("== credentials ==")
    if not console_gate(args.console_ready, args.aws_profile):
        return EXIT_CONSOLE
    code = credentials_step(args.account, args.aws_profile)
    if code != 0:
        print("credentials step stopped (exit %s) - relay its output above; it says what to do next" % code)
        return code

    print()
    print("== trusted account ==")
    if args.trusted_account:
        if not ACCOUNT_RE.match(args.trusted_account):
            die("--trusted-account %r is not 12 digits" % args.trusted_account)
        trusted = args.trusted_account
        print("using the explicitly given trusted account %s" % trusted)
    else:
        trusted, refusal = trusted_account_for(creds, args.aws_profile)
        if refusal:
            print(refusal)
            return 1
        print("trusted account id: %s (site %s, partition aws)" % (trusted, creds["DD_SITE"]))

    print()
    print("== existing ==")
    verdict = precheck_step(creds, args.account, tf_dir, args.role_name, args.aws_profile)
    if verdict is None:
        return 1
    action = verdict.get("action", "")
    print("action: %s" % action)
    print(verdict.get("message", ""))
    if action == "import_needed":
        datadog = verdict.get("datadog", {})
        print("the account is already integrated with Datadog - nothing to set up, and applying would")
        print("duplicate or fight whatever manages it. Check health with verify; the registration's")
        print("config_id is %s" % datadog.get("config_id", "(see the precheck output above)"))
        return EXIT_EXISTS
    if action not in ("clean_install", "update_in_place", "partial_rollback", "name_collision_resolved"):
        return 1
    role_name = args.role_name
    if action == "name_collision_resolved":
        role_name = verdict.get("resolved_role_name") or role_name
    elif role_name is None and action in ("update_in_place", "partial_rollback"):
        # keep the working integration's names: an earlier run may have resolved a
        # date-suffixed role name, and regenerating with the default would reconfigure
        # (and collide with) the objects already in place.
        local_role_name = configured_role_name(tf_dir)
        role_name = local_role_name or (verdict.get("datadog") or {}).get("role_name")
        if local_role_name:
            print("reusing the role name %s from %s/main.tf" % (role_name, tf_dir))
        elif role_name:
            print("reusing the role name %s from the Datadog registration" % role_name)

    print()
    print("== generate ==")
    if args.enable_log_forwarding:
        # the privilege gate, before anything is generated: the agent should have skipped logs
        # at question time when the probe reported missing rights; a denied set here is a stop.
        payload_id, id_error = caller_identity(args.aws_profile)
        if id_error:
            print("could not read the AWS identity for the forwarder rights probe:")
            print("  %s" % id_error)
            return 1
        verdict, detail = forwarder_permissions(args.aws_profile, payload_id.get("Arn", ""))
        if verdict == "denied":
            print("forwarder deployment rights MISSING: %s" % detail)
            print("skip log forwarding: proceed metrics-only (re-run without --enable-log-forwarding),")
            print("ask for the actions above, and re-run with the flag once they are granted")
            return 1
        if verdict == "unprobeable":
            print("note: the forwarder rights could not be probed (%s) - the apply fails loudly if" % detail)
            print("they are genuinely missing")
        else:
            print("forwarder deployment rights probed: allowed")
    arguments = [
        "gen",
        "--site", creds["DD_SITE"],
        "--account", args.account,
        "--trusted-account", trusted,
        "--dir", tf_dir,
    ]
    if args.regions:
        arguments += ["--regions", args.regions]
    if role_name:
        arguments += ["--role-name", role_name]
    pin = pinned_profile(args.aws_profile)
    if pin:
        arguments += ["--aws-profile", pin]
    if args.enable_log_forwarding:
        arguments += ["--enable-log-forwarding", "--forwarder-regions", args.forwarder_regions]
        if args.log_sources:
            arguments += ["--log-sources", args.log_sources]
    if args.force:
        arguments += ["--force"]
    code, _ = run_helper(TF, arguments, helper_environment(creds))
    if code == 2:
        print("%s/main.tf (or datadog-aws-log-forwarding.tf) already exists - re-run with --force only after reviewing what it replaces" % tf_dir)
        return 2
    if code != 0:
        return code

    print()
    print("== init ==")
    if not shutil.which("terraform"):
        die("MISSING terraform - https://developer.hashicorp.com/terraform/install")
    init = subprocess.run(
        ["terraform", "-chdir=%s" % tf_dir, "init", "-input=false"],
        env=helper_environment(creds, terraform=True),
    )
    if init.returncode != 0:
        print("terraform init failed - resolve the error above, then re-run")
        return 1

    print()
    print("== plan ==")
    return cmd_plan(argparse.Namespace(site=creds["DD_SITE"], dir=tf_dir))


def cmd_generate(args):
    creds = load_credentials(args.site)
    require_keys(creds)
    if not ACCOUNT_RE.match(args.account or ""):
        die("account id %r is not 12 digits" % args.account)
    if not ACCOUNT_RE.match(args.trusted_account or ""):
        die("--trusted-account %r is not 12 digits (or use setup, which resolves it)" % args.trusted_account)
    arguments = [
        "gen",
        "--site", creds["DD_SITE"],
        "--account", args.account,
        "--trusted-account", args.trusted_account,
        "--dir", args.dir or DEFAULT_TF_DIR,
    ]
    if args.regions:
        arguments += ["--regions", args.regions]
    if args.role_name:
        arguments += ["--role-name", args.role_name]
    if args.aws_profile:
        arguments += ["--aws-profile", args.aws_profile]
    if args.enable_log_forwarding:
        arguments += ["--enable-log-forwarding", "--forwarder-regions", args.forwarder_regions]
        if args.log_sources:
            arguments += ["--log-sources", args.log_sources]
    if args.force:
        arguments += ["--force"]
    return run_helper(TF, arguments, helper_environment(creds))[0]


def cmd_fix(args):
    creds = load_credentials()
    require_keys(creds)
    arguments = ["fix", "--dir", args.dir or DEFAULT_TF_DIR]
    if args.aws_profile:
        arguments += ["--aws-profile", args.aws_profile]
    return run_helper(TF, arguments, helper_environment(creds))[0]


def terraform_environment(site):
    creds = load_credentials(site)
    require_keys(creds)
    return creds, helper_environment(creds, terraform=True)


def cmd_plan(args):
    tf_dir = args.dir or DEFAULT_TF_DIR
    Path(tf_dir, "tfplan").unlink(missing_ok=True)  # a stale plan must not survive a new one
    if not shutil.which("terraform"):
        die("MISSING terraform - https://developer.hashicorp.com/terraform/install")
    creds, env = terraform_environment(args.site)
    print("terraform plan -out=tfplan in %s (DD_SITE=%s, keys from the loader, umask 077)" % (tf_dir, creds["DD_SITE"]))
    os.umask(0o077)
    result = subprocess.run(["terraform", "-chdir=%s" % tf_dir, "plan", "-out=tfplan"], env=env)
    if result.returncode != 0:
        die("terraform plan FAILED - do not proceed to apply")
    print("plan saved to %s/tfplan - show it to the user and wait for explicit confirmation before apply" % tf_dir)
    return 0


def cmd_apply(args):
    tf_dir = args.dir or DEFAULT_TF_DIR
    if not Path(tf_dir, "tfplan").is_file():
        die("no %s/tfplan saved plan - run the plan subcommand first; never apply an unreviewed plan" % tf_dir)
    if not shutil.which("terraform"):
        die("MISSING terraform - https://developer.hashicorp.com/terraform/install")
    creds, env = terraform_environment(args.site)
    print("terraform apply tfplan in %s (DD_SITE=%s, keys from the loader)" % (tf_dir, creds["DD_SITE"]))
    try:
        result = subprocess.run(["terraform", "-chdir=%s" % tf_dir, "apply", "tfplan"], env=env)
    finally:
        Path(tf_dir, "tfplan").unlink(missing_ok=True)  # the plan file goes away on every exit path
    if result.returncode != 0:
        die("terraform apply FAILED - do NOT verify or report success")
    print("apply complete")
    return 0


def parse_forwarder_regions(value):
    """Validate and split a comma-separated forwarder-region list (order preserved)."""
    regions = [region.strip() for region in (value or "").split(",") if region.strip()]
    for region in regions:
        if not REGION_RE.match(region):
            die("forwarder region %r is not an AWS region name" % region)
    if len(set(regions)) != len(regions):
        die("forwarder region list repeats a region: %s" % value)
    return regions


def simulate_source_arn(arn):
    """The permanent identity ARN simulate-principal-policy accepts. The API rejects the
    temporary STS session ARN an assumed role carries (arn:PART:sts::ACCOUNT:assumed-role/
    ROLE/SESSION); it wants the role itself (arn:PART:iam::ACCOUNT:role/ROLE). IAM-user ARNs
    pass through unchanged; anything unrecognizable passes through and the probe reports the
    API's own complaint rather than a guess."""
    match = re.match(r"^arn:([a-z0-9-]+):sts::(\d{12}):assumed-role/(.*)$", arn or "")
    if not match:
        return arn
    partition, account, role_and_session = match.groups()
    role = role_and_session.rsplit("/", 1)[0]
    if not role:
        return arn
    return "arn:%s:iam::%s:role/%s" % (partition, account, role)


def forwarder_permissions(profile, arn):
    """(verdict, detail): probe the forwarder deployment rights read-only via
    iam:SimulatePrincipalPolicy. 'ok', 'denied' (with the missing actions), or 'unprobeable'
    (the identity cannot simulate) - never guessed; an unprobeable set is surfaced honestly,
    and since the forwarder is plain Terraform the apply still fails loudly if truly missing."""
    result = aws_cli(
        [
            "iam", "simulate-principal-policy",
            "--policy-source-arn", simulate_source_arn(arn),
            "--action-names", *FORWARDER_ACTIONS,
            "--resource-arns", "*",
            "--output", "json",
        ],
        profile,
    )
    if result.returncode != 0:
        return "unprobeable", (result.stderr or result.stdout).strip()[:300]
    try:
        evaluations = json.loads(result.stdout).get("EvaluationResults", [])
    except ValueError:
        return "unprobeable", "simulate returned unparseable output"
    denied = [
        item.get("EvalActionName", "")
        for item in evaluations
        if isinstance(item, dict) and item.get("EvalDecision") != "allowed"
    ]
    if denied:
        return "denied", ", ".join(denied)
    return "ok", ""


def cmd_check_existing(args):
    """Quickstart mode's duplicate gate: reconcile Datadog's registrations with the account.
    HTTP 200 from the list call is required before any conclusion - any other code is an error
    to surface, not 'not connected'. Exit 3 mirrors the terraform precheck's already-registered
    stop."""
    if not ACCOUNT_RE.match(args.account or ""):
        die("account id %r is not 12 digits" % args.account)
    creds = load_credentials(args.site)
    require_keys(creds)
    entry, refusal = find_registration(creds, args.account)
    if refusal:
        print(refusal)
        return 1
    if entry is None:
        print("account %s is not registered with Datadog on %s - nothing to reconcile" % (args.account, creds["DD_SITE"]))
        return 0
    config_id = entry.get("id", "")
    attributes = entry.get("attributes") or {}
    print("account %s is already registered on %s" % (args.account, creds["DD_SITE"]))
    print("config_id:   %s" % config_id)
    print("role_name:   %s" % ((attributes.get("auth_config") or {}).get("role_name", "")))
    print("confirm health with: verify --account %s --site %s" % (args.account, creds["DD_SITE"]))
    return EXIT_EXISTS


def cmd_check_forwarder(args):
    """The read-only gather before the log questions: an existing DatadogForwarder in each
    target region (the registry module creates a function with that default name, so one that
    is already there means the apply would collide - decide by what the existing forwarder
    already serves, never by guesswork), the forwarder deployment rights (capability-probed),
    and the CLI's configured region as the region suggestion. There is no cross-account
    control plane to choose here, unlike Azure's LFO: the forwarder runs in the integrated
    account itself, once per region with logs."""
    regions = parse_forwarder_regions(args.regions)
    payload, error = caller_identity(args.aws_profile)
    if error:
        print("could not read the AWS identity - fix the credentials first:")
        print("  %s" % error)
        return 1
    account = payload.get("Account", "")
    arn = payload.get("Arn", "")

    configured = aws_cli(["configure", "get", "region"], args.aws_profile)
    if configured.returncode == 0 and configured.stdout.strip():
        print("region suggestion: %s (the CLI's configured region; the forwarder must run in every region with logs)" % configured.stdout.strip())

    verdict, detail = forwarder_permissions(args.aws_profile, arn)
    if verdict == "denied":
        print("forwarder deployment rights MISSING: %s" % detail)
        print("skip log forwarding: proceed metrics-only, ask for these actions, and re-run with")
        print("--enable-log-forwarding once they are granted")
        return 1
    if verdict == "unprobeable":
        print("forwarder deployment rights could NOT be probed (%s)" % detail)
        print("the set is not guessed either way - the forwarder is plain Terraform, so the plan and")
        print("apply surface any genuinely missing right; proceed with the user informed of that")
    else:
        print("forwarder deployment rights probed: the forwarder module's core actions are allowed")

    found, unreadable = [], []
    for region in regions:
        result = aws_cli(
            ["lambda", "get-function", "--region", region, "--function-name", FORWARDER_FUNCTION_NAME, "--output", "json"],
            args.aws_profile,
        )
        if result.returncode != 0:
            stderr = result.stderr or ""
            if "ResourceNotFound" in stderr:
                continue
            unreadable.append(region)
            continue
        try:
            arn_found = json.loads(result.stdout)["Configuration"]["FunctionArn"]
        except (ValueError, KeyError):
            unreadable.append(region)
            continue
        found.append((region, arn_found))
    if unreadable:
        print("could not read the forwarder function in %s - a DatadogForwarder there would not be seen" % ", ".join(unreadable))
    if found:
        print("an existing %s function was found:" % FORWARDER_FUNCTION_NAME)
        for region, arn_found in found:
            print("  %s: %s" % (region, arn_found))
        print("the generated module deploys a function with that same default name, so an apply in")
        print("these regions would collide. Check whether the existing forwarder already serves")
        print("account %s (the integration's logs_config lists its ARN); if it does, do not" % account)
        print("generate a forwarder for that region - registering the existing ARN instead is the")
        print("merge rule in references/terraform.md. For regions with no forwarder, continue as is")
        return 0
    print("no %s function in %s - the generated forwarder will be the first" % (FORWARDER_FUNCTION_NAME, ", ".join(regions)))
    return 0


def cmd_seed_forwarder_key(args):
    """Seed the Datadog API key into the forwarder secret, out-of-band, after apply. Terraform
    created only the empty secret container; the value reaches Secrets Manager through a 0600
    temp file (file:// - never on the aws argv, never in ps or history) and is deleted on exit,
    so neither Terraform state nor the saved plan ever holds the key."""
    creds = load_credentials(args.site)
    if not creds.get("DD_API_KEY"):
        die("DD_API_KEY not set - it is the value being seeded; run setup-keys or supply it in .env.local")
    regions = parse_forwarder_regions(args.regions)
    os.umask(0o077)
    handle, path = tempfile.mkstemp(prefix="dd-forwarder-key.", suffix=".secret")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(creds["DD_API_KEY"])
        failed = []
        for region in regions:
            result = aws_cli(
                [
                    "secretsmanager", "put-secret-value",
                    "--region", region,
                    "--secret-id", FORWARDER_SECRET_NAME,
                    "--secret-string", "file://%s" % path,
                ],
                args.aws_profile,
            )
            if result.returncode != 0:
                failed.append(region)
                print("seeding FAILED in %s - the forwarder there cannot read its API key:" % region)
                print("  %s" % (result.stderr or result.stdout).strip()[:400])
            else:
                print("seeded: %s" % region)
        if failed:
            die("fix and re-run seed-forwarder-key before verifying - a forwarder whose secret has no value is non-functional")
    finally:
        Path(path).unlink(missing_ok=True)
    seeded_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print("SEEDED_AT=%s" % seeded_at)
    print("keep this timestamp - pass it as `verify --since` so only events from now on count")
    return 0


def forwarder_arn(region, account, profile):
    """The region's DatadogForwarder ARN, verified to belong to the account and region."""
    result = aws_cli(
        ["lambda", "get-function", "--region", region, "--function-name", FORWARDER_FUNCTION_NAME, "--output", "json"],
        profile,
    )
    if result.returncode != 0:
        return None, "no %s function in %s for these credentials" % (FORWARDER_FUNCTION_NAME, region)
    try:
        arn = json.loads(result.stdout)["Configuration"]["FunctionArn"]
    except (ValueError, KeyError):
        return None, "could not read the %s ARN in %s" % (FORWARDER_FUNCTION_NAME, region)
    if arn.split(":")[3:5] != [region, account]:
        return None, "forwarder %s is not in account %s / region %s - wrong credentials?" % (arn, account, region)
    return arn, None


def parse_since(value):
    """--since as epoch milliseconds: an ISO 8601 timestamp (the SEEDED_AT seed-forwarder-key
    printed), defaulting to the last 15 minutes."""
    if not value:
        return int((time.time() - LOGS_WINDOW) * 1000)
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError:
        die("--since must be an ISO 8601 timestamp, e.g. the SEEDED_AT printed by seed-forwarder-key")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return int(parsed.timestamp() * 1000)


def verify_forwarder_logs(creds, account, regions, since, profile):
    """Per region: resolve the forwarder ARN, then search Datadog for events this forwarder
    sent since `since`. The ARN stamp (@aws.invoked_function_arn) is specific to the account
    and region, so the check works for any subscribed source."""
    failures = 0
    for region in regions:
        arn, error = forwarder_arn(region, account, profile)
        if error:
            print("%s: %s" % (region, error))
            failures += 1
            continue
        status, body = request(
            "POST",
            "https://api.%s/api/v2/logs/events/search" % creds["DD_SITE"],
            headers=dict(datadog_headers(creds), **{"Content-Type": "application/json"}),
            data=json.dumps(
                {
                    "filter": {"query": "@aws.invoked_function_arn:\"%s\"" % arn,
                               "from": datetime.datetime.fromtimestamp(since / 1000, datetime.timezone.utc).isoformat(),
                               "to": "now"},
                    "page": {"limit": 25},
                }
            ).encode("utf-8"),
        )
        if status is None:
            print("%s: log search failed - %s" % (region, body))
            failures += 1
            continue
        if status != 200:
            print("%s: log search failed with HTTP %s - that is an API error, not 'no logs yet':" % (region, status))
            print(body[:400])
            failures += 1
            continue
        try:
            events = json.loads(body).get("data", [])
        except ValueError:
            print("%s: could not parse the log search response:" % region)
            print(body[:400])
            failures += 1
            continue
        if events:
            print("%s: verified - %d event(s) from %s since the seeding" % (region, len(events), FORWARDER_FUNCTION_NAME))
        else:
            print("%s: no events yet - subscriptions may still be settling; give it a few minutes and re-run" % region)
    return failures


def cmd_verify(args):
    if not ACCOUNT_RE.match(args.account or ""):
        die("account id %r is not 12 digits" % args.account)
    creds = load_credentials(args.site)
    require_keys(creds)
    code = run_helper(VERIFY, ["account", "--account", args.account], helper_environment(creds))[0]
    if code != 0:
        return code
    if args.forwarder_regions:
        regions = parse_forwarder_regions(args.forwarder_regions)
        failures = verify_forwarder_logs(creds, args.account, regions, parse_since(args.since), args.aws_profile)
        if failures:
            return 1
    return 0


def series_name(series):
    """Label a series by its grouping tag (host) when one is present - the metric's
    display name is shared by every host in the response, so returning it before
    looking at the scope makes two hosts' sparklines indistinguishable."""
    values = [str(series.get(key, "")) for key in ("display_name", "scope")]
    for value in values:
        match = re.search(r"(?:^|[: ])host:([^, ]+)", value)
        if match:
            return match.group(1)
    for value in values:
        if value:
            return value
    return "series"


def sparkline(points):
    values = [v for _, v in points if v is not None]
    if not values:
        return ""
    low, high = min(values), max(values)
    span = (high - low) or 1.0
    return "".join(SPARK_LEVELS[min(int((v - low) / span * (len(SPARK_LEVELS) - 1)), len(SPARK_LEVELS) - 1)] for v in values)


def cmd_metrics(args):
    creds = load_credentials(args.site)
    require_keys(creds)
    site = creds["DD_SITE"]
    query = args.query or "avg:%s{aws_account:%s} by {host}" % (DEFAULT_METRIC, args.account)
    now = int(time.time())
    status, body = request(
        "GET",
        "https://api.%s/api/v1/query?from=%d&to=%d&query=%s" % (site, now - METRICS_WINDOW, now, urllib.parse.quote(query)),
        headers=datadog_headers(creds),
    )
    if status is None:
        print("metric query failed - %s" % body)
        return 1
    if status != 200:
        print("metric query failed with HTTP %s - that is NOT 'metrics still propagating':" % status)
        print(body)
        return 1
    try:
        payload = json.loads(body)
    except ValueError:
        print("could not parse the metrics response:")
        print(body)
        return 1
    if payload.get("status") == "error":
        print("metric query returned an error status - that is NOT 'metrics still propagating':")
        print(payload.get("error") or body)
        return 1
    series = payload.get("series") if isinstance(payload, dict) else None
    if not isinstance(series, list):
        print("metrics response has no series list - that is NOT 'metrics still propagating':")
        print(body[:400])
        return 1
    if not series:
        print("no series yet - metrics are still propagating; first AWS metrics usually take 10-15 minutes")
        print("Metrics Explorer: %s/metric/explorer?exp_metric=%s" % (app_base(site), DEFAULT_METRIC))
        return 0
    ranked = []
    for item in series:
        points = [(p[0], p[1]) for p in (item.get("pointlist") or []) if len(p) >= 2]
        values = [v for _, v in points if v is not None]
        if values:
            ranked.append((sum(values) / len(values), series_name(item), points))
    ranked.sort(key=lambda row: (-row[0], row[1]))
    print("query: %s (last 15 minutes)" % query)
    for average, name, points in ranked[:3]:
        values = [v for _, v in points if v is not None]
        print(
            "  %-30s avg %s  min %s  max %s  %s"
            % (name, "%g" % average, "%g" % min(values), "%g" % max(values), sparkline(points))
        )
    return 0


# ---------------------------------------------------------------- entry point


def build_parser():
    parser = argparse.ArgumentParser(prog="aws.py", description="Datadog AWS integration helpers")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_log_arguments(target):
        target.add_argument("--enable-log-forwarding", action="store_true", dest="enable_log_forwarding",
                            help="deploy the Datadog Forwarder Lambda (log forwarding) in the same onboarding")
        target.add_argument("--forwarder-regions", default="", dest="forwarder_regions",
                            help="comma-separated region(s) the Forwarder Lambda runs in (required with --enable-log-forwarding)")
        target.add_argument("--log-sources", default="", dest="log_sources",
                            help="comma-separated sources Datadog auto-subscribes to the forwarder (required with --enable-log-forwarding; never defaulted)")

    pre = sub.add_parser("preflight", help="load and validate both DD keys, resolve APP_BASE, check tools")
    pre.add_argument("--site", help="DD_SITE override (else loaded, default datadoghq.com)")
    pre.set_defaults(func=cmd_preflight)

    setup_keys = sub.add_parser("setup-keys", help="create the DD key pair through the authenticated pup session (no browser)")
    setup_keys.add_argument("--site", help="DD_SITE override (else loaded, default datadoghq.com)")
    setup_keys.set_defaults(func=cmd_setup_keys)

    run = sub.add_parser("setup", help="the whole flow: quickstart runs the pinned CloudFormation stack end to end, terraform stops at the saved plan")
    run.add_argument("--mode", choices=("quickstart", "terraform"), default="quickstart",
                     help="quickstart: the Datadog UI's CloudFormation flow driven through the AWS CLI (default); terraform: render and plan a local project")
    run.add_argument("--account", required=True, help="12-digit AWS account id (discover finds it)")
    run.add_argument("--regions", default="", help="comma-separated regions to monitor (terraform mode; default: all)")
    run.add_argument("--region", help="region the quickstart stack is created in (default: the CLI's configured region, else us-east-1)")
    run.add_argument("--stack-name", default=None, help="quickstart CloudFormation stack name (default DatadogIntegration)")
    run.add_argument("--cspm", action="store_true",
                     help="enable Cloud Security Management compliance scanning for the account (quickstart mode; sets the registration's resources_config)")
    run.add_argument("--trusted-account", help="12-digit Datadog trusted account id (default: resolved from site + partition)")
    run.add_argument("--role-name", help="IAM role name override (terraform default datadog-aws-integration-role, quickstart default DatadogIntegrationRole)")
    run.add_argument("--aws-profile", help="named AWS profile to verify and pin (else ambient credentials)")
    run.add_argument("--dir", help="Terraform directory (default ./dd-aws-integration)")
    run.add_argument("--site", help="DD_SITE override (else loaded, default datadoghq.com)")
    add_log_arguments(run)
    run.add_argument("--force", action="store_true", help="overwrite an existing main.tf (review what it replaces first)")
    run.add_argument("--console-ready", action="store_true", help="the user confirmed they are signed in to the AWS console - required to start the browser sign-in when no credentials verify")
    run.set_defaults(func=cmd_setup)

    sign = sub.add_parser("sign-in", help="establish AWS credentials (browser sign-in via aws login when none verify)")
    sign.add_argument("--region", help="region for the browser sign-in (default us-east-1)")
    sign.add_argument("--profile", help="named AWS profile to verify or refresh")
    sign.add_argument("--console-ready", action="store_true", help="the user confirmed they are signed in to the AWS console - required to start the browser sign-in")
    sign.set_defaults(func=cmd_sign_in)

    disc = sub.add_parser("discover", help="current AWS identity: account id, arn, partition")
    disc.add_argument("--aws-profile", help="named AWS profile")
    disc.set_defaults(func=cmd_discover)

    trusted = sub.add_parser("trusted-account", help="resolve the Datadog trusted AWS account id for site + partition")
    trusted.add_argument("--site", help="DD_SITE override")
    trusted.add_argument("--aws-profile", help="named AWS profile")
    trusted.set_defaults(func=cmd_trusted_account)

    gen = sub.add_parser("generate", help="render the Terraform configuration (the generate step alone)")
    gen.add_argument("--account", required=True)
    gen.add_argument("--trusted-account", required=True)
    gen.add_argument("--site", help="DD_SITE override")
    gen.add_argument("--regions", default="")
    gen.add_argument("--role-name")
    gen.add_argument("--aws-profile")
    gen.add_argument("--dir", help="Terraform directory (default ./dd-aws-integration)")
    add_log_arguments(gen)
    gen.add_argument("--force", action="store_true")
    gen.set_defaults(func=cmd_generate)

    plan = sub.add_parser("plan", help="terraform plan -out=tfplan with keys from the loader (umask 077)")
    plan.add_argument("--dir", help="Terraform directory (default ./dd-aws-integration)")
    plan.add_argument("--site", help="DD_SITE override")
    plan.set_defaults(func=cmd_plan)

    app = sub.add_parser("apply", help="apply the saved plan; the plan file is removed on every exit path")
    app.add_argument("--dir", help="Terraform directory (default ./dd-aws-integration)")
    app.add_argument("--site", help="DD_SITE override")
    app.set_defaults(func=cmd_apply)

    fix = sub.add_parser("fix", help="recover from an apply 409 on the integration's policy names")
    fix.add_argument("--dir", help="Terraform directory (default ./dd-aws-integration)")
    fix.add_argument("--aws-profile")
    fix.set_defaults(func=cmd_fix)

    ver = sub.add_parser("verify", help="confirm the AWS account is registered with Datadog; --forwarder-regions also verifies log forwarding per region")
    ver.add_argument("--account", required=True)
    ver.add_argument("--forwarder-regions", default="", dest="forwarder_regions",
                     help="comma-separated forwarder region(s) to also verify (forwarder ARN + its events since --since)")
    ver.add_argument("--since", default="", help="ISO 8601 timestamp counting events from (default: last 15 minutes); pass the SEEDED_AT seed-forwarder-key printed")
    ver.add_argument("--site", help="DD_SITE override")
    ver.add_argument("--aws-profile", help="named AWS profile")
    ver.set_defaults(func=cmd_verify)

    check = sub.add_parser("check-forwarder", help="read-only: find an existing DatadogForwarder in the target region(s) before generating (the module would collide)")
    check.add_argument("--regions", required=True, help="comma-separated forwarder region(s) to check")
    check.add_argument("--aws-profile", help="named AWS profile")
    check.set_defaults(func=cmd_check_forwarder)

    existing = sub.add_parser("check-existing", help="read-only: is the account already registered with Datadog (quickstart mode's duplicate gate)")
    existing.add_argument("--account", required=True, help="12-digit AWS account id")
    existing.add_argument("--site", help="DD_SITE override (else loaded, default datadoghq.com)")
    existing.set_defaults(func=cmd_check_existing)

    seed = sub.add_parser("seed-forwarder-key", help="after apply: seed the DD API key into the forwarder secret (out-of-band; never in state, never on argv)")
    seed.add_argument("--regions", required=True, help="comma-separated forwarder region(s) to seed")
    seed.add_argument("--aws-profile", help="named AWS profile")
    seed.add_argument("--site", help="DD_SITE override (else loaded)")
    seed.set_defaults(func=cmd_seed_forwarder_key)

    met = sub.add_parser("metrics", help="query aws.ec2.cpuutilization and render sparklines from real data")
    met.add_argument("--account", required=True)
    met.add_argument("--query", help="override the metric query")
    met.add_argument("--site", help="DD_SITE override")
    met.set_defaults(func=cmd_metrics)

    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
