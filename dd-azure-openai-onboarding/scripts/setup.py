#!/usr/bin/env python3
"""Connect an Azure OpenAI deployment to Datadog for Agent Observability evaluations."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any

ACCOUNTS_PATH = "/api/v2/integration-interfaces/azure-openai/accounts"
# Azure OpenAI GA API version. Evaluations need structured output, which Azure
# supports from 2024-08-01-preview; the test request proves it for the deployment.
DEFAULT_API_VERSION = "2024-10-21"
MIN_API_VERSION = "2024-08-01"
API_VERSION_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}(?:-preview)?")
GUID_PATTERN = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
# az is a .cmd file on Windows, so every value passed to it is checked first.
GROUP_PATTERN = re.compile(r"[\w.()-]{1,90}")
NAME_PATTERN = re.compile(r"[A-Za-z0-9][\w.-]{0,63}")
# Datadog accepts only this in resource_id, and calls https://<it>.openai.azure.com.
SUBDOMAIN_PATTERN = re.compile(r"[A-Za-z0-9-]+")
PUBLIC_AZURE_SUFFIXES = (
    ".openai.azure.com",
    ".cognitiveservices.azure.com",
    ".services.ai.azure.com",
)
OPENAI_KINDS = {"OpenAI", "AIServices"}
RESOURCE_GRAPH_URL = (
    "https://management.azure.com/providers/Microsoft.ResourceGraph/resources"
    "?api-version=2021-03-01"
)
# Users can see hundreds of subscriptions; this names only those worth offering.
SUBSCRIPTIONS_QUERY = """resources
| where type =~ 'microsoft.cognitiveservices/accounts' and kind in~ ('OpenAI', 'AIServices')
| summarize resources = count() by subscriptionId
| join kind=leftouter (
    resourcecontainers
    | where type =~ 'microsoft.resources/subscriptions'
    | project subscriptionId, name
  ) on subscriptionId
| project id = subscriptionId, name, resources
| order by resources desc"""
AZ_INSTALL_URL = "https://learn.microsoft.com/cli/azure/install-azure-cli"
AZ_TIMEOUT = 120
LOGIN_TIMEOUT = 180
DEVICE_LOGIN_TIMEOUT = 600
TEST_TIMEOUT = 90


# Datadog for Government is out of scope for the agentic onboarding skills.
GOV_SITE = "ddog-gov.com"


class SetupError(Exception):
    def __init__(
        self,
        reason: str,
        message: str,
        *,
        recoverable: bool = True,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.recoverable = recoverable
        self.details = details or {}

    def as_dict(self, *, token: str | None = None) -> dict[str, Any]:
        value = {
            "reason": self.reason,
            "message": _sanitize_text(self.message, token=token),
            "recoverable": self.recoverable,
            "details": _sanitize_value(self.details, token=token),
        }
        return {key: item for key, item in value.items() if item not in (None, {})}


def _sanitize_text(value: str | None, *, token: str | None = None) -> str | None:
    if not value:
        return None
    sanitized = value
    for secret in [token]:
        if secret:
            sanitized = sanitized.replace(secret, "[REDACTED]")
    sanitized = re.sub(
        r"(?i)([\"']?(?:api[_-]?token|api[_-]?key|app[_-]?key|token|secret)"
        r"[\"']?\s*[=:]\s*)"
        r"(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[^\s,;}]+)",
        r"\1[REDACTED]",
        sanitized,
    )
    return (
        f"{sanitized[:2000]}…[truncated]"
        if len(sanitized) > 2000
        else sanitized
    )


def _sanitize_value(
    value: Any,
    *,
    field: str | None = None,
    token: str | None = None,
) -> Any:
    normalized = re.sub(r"[^a-z0-9]+", "_", (field or "").lower()).strip("_")
    if normalized in {"api_token", "api_key", "app_key", "token", "secret"}:
        return "[REDACTED]"
    if isinstance(value, str):
        return _sanitize_text(value, token=token)
    if isinstance(value, list):
        return [_sanitize_value(item, token=token) for item in value]
    if isinstance(value, dict):
        return {
            key: _sanitize_value(item, field=str(key), token=token)
            for key, item in value.items()
        }
    return value


def _pup_base(command: str) -> list[str]:
    return ["pup", command, "--no-envelope", "--output", "json"]


def _run_pup(
    command: list[str],
    *,
    payload: bytes | None = None,
    token: str | None = None,
) -> Any:
    # No client-side timeout: wait for Datadog to answer (or time out on the
    # server) or for the caller to kill the command. Abandoning a POST locally
    # would only make its outcome ambiguous.
    try:
        result = subprocess.run(
            command,
            input=payload,
            capture_output=True,
            check=False,
        )
    except OSError as error:
        raise SetupError(
            "pup_transport_error",
            "Pup could not complete the authenticated Datadog request.",
            details={
                "command": command[:2],
                "error_type": type(error).__name__,
                "message": _sanitize_text(str(error), token=token),
            },
        ) from error
    stdout = result.stdout.decode(errors="replace")
    stderr = result.stderr.decode(errors="replace")
    if result.returncode != 0:
        # Pup reports API errors on stderr as "Error: HTTP <status> <url>: ...".
        status = re.search(r"\bHTTP (\d{3})\b", stderr)
        raise SetupError(
            "pup_request_failed",
            "Pup rejected or could not complete the Datadog request.",
            details={
                "command": command[:2],
                "exit_code": result.returncode,
                "http_status": int(status.group(1)) if status else None,
                "stdout": _sanitize_text(stdout, token=token),
                "stderr": _sanitize_text(stderr, token=token),
            },
        )
    if not stdout.strip():
        return {}
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as error:
        raise SetupError(
            "pup_response_invalid",
            "Pup returned a non-JSON Datadog response.",
            details={"stdout": _sanitize_text(stdout, token=token)},
        ) from error


def _pup_api(
    method: str,
    path: str,
    *,
    payload: bytes | None = None,
    token: str | None = None,
) -> Any:
    command = _pup_base("api")
    command.extend(["--method", method])
    if payload is not None:
        command.extend(["--input", "-"])
    command.append(path)
    return _run_pup(
        command,
        payload=payload,
        token=token,
    )


def _pup_version() -> tuple[int, int, int] | None:
    """Parse `pup --version` output such as "pup 2.4.3"; None when unreadable."""
    try:
        result = subprocess.run(
            ["pup", "--version"],
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    stdout = result.stdout.decode(errors="replace") if result.stdout else ""
    if result.returncode:
        return None
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", stdout)
    if not match:
        return None
    return (
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)) if match.group(3) else 0,
    )


def _refuse_gov_site(site: str) -> None:
    """Raise when the Datadog site is Datadog for Government, which is out of scope."""
    site = site.strip().lower()
    if site == GOV_SITE or site.endswith("." + GOV_SITE):
        raise SetupError(
            "datadog_gov_unsupported",
            f"This onboarding skill does not support Datadog for Government ({site}). "
            "Set up the integration from the Datadog app instead.",
            details={"site": site},
        )


def _validate_pup() -> dict[str, Any]:
    if shutil.which("pup") is None:
        raise SetupError(
            "pup_cli_missing",
            (
                "Pup is not installed. Install it with `brew tap datadog-labs/pack && "
                "brew install datadog-labs/pack/pup`, `curl -fsSL "
                "https://raw.githubusercontent.com/DataDog/pup/main/install.sh | sh`, "
                "or `npm install -g @datadog/pup` (see https://github.com/DataDog/pup), then run `pup auth login`."
            ),
            recoverable=False,
        )
    version = _pup_version()
    if version is None or version[0] < 2:
        # The scripts rely on v2-only CLI flags such as --no-envelope; older
        # Pup versions fail on the first request with an opaque error.
        raise SetupError(
            "pup_cli_outdated",
            "Pup 2 or later is required; the installed Pup is too old.",
            recoverable=True,
            details={
                "installed_version": ".".join(str(part) for part in version)
                if version
                else None,
                "remediation": (
                    "Upgrade Pup from https://github.com/DataDog/pup/releases "
                    "(download the release archive, verify its checksum, and "
                    "install it, for example "
                    "`sudo install -m 0755 ./pup /usr/local/bin/pup`), then "
                    "rerun setup."
                ),
            },
        )
    status_command = [
        "pup",
        "auth",
        "status",
        "--no-envelope",
        "--output",
        "json",
    ]
    status = _run_pup(status_command)
    if not isinstance(status, dict) or not status.get("authenticated"):
        raise SetupError(
            "pup_not_authenticated",
            "Authenticate to Datadog with `pup auth login`.",
        )
    _refuse_gov_site(str(status.get("site") or ""))
    if status.get("token_type") == "bearer":
        scopes = {
            item for item in status.get("scopes", [])
            if isinstance(item, str)
        }
        required = {"integrations_read", "manage_integrations"}
        missing = sorted(required - scopes)
        if missing:
            raise SetupError(
                "pup_scopes_missing",
                "Pup's OAuth session lacks required integration permissions.",
                details={
                    "missing_scopes": missing,
                    "remediation": (
                        "Run `pup auth login --extra-scopes "
                        "integrations_read,manage_integrations`."
                    ),
                },
            )
    try:
        _pup_api("GET", "/api/v2/current_user")
    except SetupError as error:
        raise SetupError(
            "pup_authentication_failed",
            (
                "Pup could not authenticate to Datadog. Run `pup auth refresh`; "
                "if that fails, run `pup auth login`."
            ),
            details={"pup_error": error.as_dict()},
        ) from error
    return {
        "site": status.get("site"),
        "org": status.get("org"),
        "token_type": status.get("token_type"),
    }



def _account_summary(value: Any) -> list[dict[str, Any]]:
    items = value.get("data") if isinstance(value, dict) else None
    result = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        attributes = item.get("attributes")
        attributes = attributes if isinstance(attributes, dict) else {}
        settings = attributes.get("settings")
        settings = settings if isinstance(settings, dict) else {}
        result.append(
            {
                "id": item.get("id"),
                "name": attributes.get("name"),
                "resource_id": settings.get("resource_id"),
                "deployment_id": settings.get("deployment_id"),
                "api_version": settings.get("model_version"),
            }
        )
    return result


def _list_accounts() -> list[dict[str, Any]]:
    return _account_summary(_pup_api("GET", ACCOUNTS_PATH))


def _matches(account: dict[str, Any], resource_id: str, deployment: str) -> bool:
    # Azure resource and deployment names are case-insensitive.
    return (
        str(account.get("resource_id") or "").lower() == resource_id.lower()
        and str(account.get("deployment_id") or "").lower() == deployment.lower()
    )


def _existing_account(
    accounts: list[dict[str, Any]], *, resource_id: str, deployment: str
) -> dict[str, Any] | None:
    matches = [item for item in accounts if _matches(item, resource_id, deployment)]
    if len(matches) > 1:
        raise SetupError(
            "duplicate_datadog_accounts",
            f"Several Datadog accounts already use deployment {deployment} on {resource_id}.",
            recoverable=False,
            details={"account_ids": [item.get("id") for item in matches]},
        )
    return matches[0] if matches else None


# ---------------------------------------------------------------- Azure CLI


def _az_install_hint() -> dict[str, str]:
    hint = {"docs": AZ_INSTALL_URL}
    if sys.platform == "darwin" and shutil.which("brew"):
        hint["command"] = "brew install azure-cli"
    elif sys.platform == "win32" and shutil.which("winget"):
        hint["command"] = "winget install --exact --id Microsoft.AzureCLI"
    return hint


def _az_path() -> str:
    az = shutil.which("az")
    if not az:
        raise SetupError(
            "azure_cli_missing",
            "The Azure CLI (az) is not installed.",
            details={"install": _az_install_hint()},
        )
    return az


def _run_az(args: list[str]) -> tuple[int, str, str]:
    try:
        result = subprocess.run(
            [_az_path(), *args, "--only-show-errors"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=AZ_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise SetupError(
            "azure_cli_timeout", f"az {' '.join(args[:3])} did not finish in time."
        ) from error
    except OSError as error:
        raise SetupError(
            "azure_cli_failed",
            "The Azure CLI could not be started.",
            details={"error_type": type(error).__name__},
        ) from error
    return (
        result.returncode,
        result.stdout.decode(errors="replace"),
        result.stderr.decode(errors="replace"),
    )


def _az_json(args: list[str], *, not_found: str = "azure_resource_not_found") -> Any:
    code, out, err = _run_az([*args, "--output", "json"])
    if code != 0:
        # Only stderr is reported: stdout of a key command could hold a key.
        details = {"command": "az " + " ".join(args[:4]), "stderr": _sanitize_text(err)}
        if "AuthorizationFailed" in err or "does not have authorization" in err:
            raise SetupError(
                "azure_permission_denied",
                "The signed-in Azure user is not allowed to do this.",
                details=details,
            )
        if "NotFound" in err or "was not found" in err:
            raise SetupError(not_found, "Azure could not find it.", details=details)
        if "az login" in err or "AADSTS" in err:
            raise SetupError(
                "azure_login_required", "The Azure sign-in has expired.", details=details
            )
        raise SetupError("azure_cli_failed", "The Azure CLI command failed.", details=details)
    try:
        return json.loads(out or "null")
    except json.JSONDecodeError as error:
        raise SetupError(
            "azure_cli_failed",
            "The Azure CLI returned something that is not JSON.",
            details={"command": "az " + " ".join(args[:4])},
        ) from error


def _az_session() -> dict[str, Any] | None:
    """The active Azure session, or None when the user has to sign in."""
    # `az account show` reads a cached file, so also prove the token still
    # refreshes. --query keeps the token itself out of the output.
    code, _, _ = _run_az(
        ["account", "get-access-token", "--query", "expiresOn", "--output", "tsv"]
    )
    if code != 0:
        return None
    account = _az_json(["account", "show"])
    account = account if isinstance(account, dict) else {}
    user = account.get("user")
    return {
        "user": user.get("name") if isinstance(user, dict) else None,
        "tenant": account.get("tenantId"),
        "subscription": account.get("id"),
        "subscription_name": account.get("name"),
    }


def _require_az_session() -> dict[str, Any]:
    session = _az_session()
    if session is None:
        raise SetupError(
            "azure_login_required",
            "No working Azure sign-in. Ask for approval, then run --sign-in --browser-approved.",
        )
    return session


def sign_in(
    *, browser_approved: bool, device_code: bool = False, tenant: str | None = None
) -> dict[str, Any]:
    """Reuse a working az session, or sign in with a bounded `az login`."""
    az = _az_path()
    session = _az_session()
    if session and (not tenant or tenant.lower() == str(session["tenant"]).lower()):
        return {"status": "signed_in", "azure": session, "browser_opened": False}
    if not browser_approved:
        raise SetupError(
            "azure_login_required",
            "Azure needs a browser sign-in. Ask for approval, then rerun with --browser-approved.",
        )
    command = [az, "login", "--output", "none"]
    if tenant:
        command += ["--tenant", tenant]
    if device_code:
        # az prints the address and code as a warning, so keep warnings on.
        command.append("--use-device-code")
    else:
        command.append("--only-show-errors")
    timeout = DEVICE_LOGIN_TIMEOUT if device_code else LOGIN_TIMEOUT
    # Without this, az asks for a subscription in the terminal after sign-in.
    env = {**os.environ, "AZURE_CORE_LOGIN_EXPERIENCE_V2": "off"}
    try:
        # az's messages go to stderr; stdout stays reserved for the JSON result.
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=sys.stderr, env=env,
            timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise SetupError(
            "azure_login_timeout",
            f"The Azure sign-in did not finish within {timeout} seconds.",
        ) from error
    except OSError as error:
        raise SetupError("azure_login_failed", "az login could not be started.") from error
    session = _az_session() if result.returncode == 0 else None
    if session is None:
        raise SetupError(
            "azure_login_failed",
            "az login did not produce a working Azure session.",
            details={"exit_code": result.returncode},
        )
    return {"status": "signed_in", "azure": session, "browser_opened": not device_code}


def _resource_summary(item: Any) -> dict[str, Any]:
    """What setup needs from one Azure OpenAI resource, and why it cannot be used."""
    item = item if isinstance(item, dict) else {}
    properties = item.get("properties")
    properties = properties if isinstance(properties, dict) else {}
    host = urllib.parse.urlsplit(str(properties.get("endpoint") or "")).hostname or ""
    subdomain = str(properties.get("customSubDomainName") or "")
    acls = properties.get("networkAcls")
    acls = acls if isinstance(acls, dict) else {}
    problem = None
    if not host.endswith(PUBLIC_AZURE_SUFFIXES) or not SUBDOMAIN_PATTERN.fullmatch(subdomain):
        problem = "azure_endpoint_unsupported"
    elif properties.get("disableLocalAuth") is True:
        problem = "azure_key_access_disabled"
    elif properties.get("publicNetworkAccess") == "Disabled":
        problem = "azure_network_private"
    return {
        "resource": item.get("name"),
        "resource_group": item.get("resourceGroup"),
        # Datadog builds the URL from this, and it can differ from the name.
        "resource_id": subdomain or None,
        "problem": problem,
        "network_restricted": acls.get("defaultAction") == "Deny",
    }


def _deployment_summary(item: Any) -> dict[str, Any]:
    item = item if isinstance(item, dict) else {}
    properties = item.get("properties")
    properties = properties if isinstance(properties, dict) else {}
    model = properties.get("model")
    model = model if isinstance(model, dict) else {}
    capabilities = properties.get("capabilities")
    capabilities = capabilities if isinstance(capabilities, dict) else {}
    # Foundry resources also host other vendors' models. Azure under-reports
    # structured output (gpt-4.1-mini has no flag), so the test request decides it.
    openai = model.get("format") in (None, "OpenAI")
    chat = not capabilities or str(capabilities.get("chatCompletion")).lower() == "true"
    return {
        "deployment": item.get("name"),
        "model": model.get("name"),
        "model_version": model.get("version"),
        "usable": openai and chat,
    }


def _az_items(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _subscriptions_with_resources() -> list[dict[str, Any]] | None:
    """Subscriptions that hold Azure OpenAI resources, or None when Azure cannot say."""
    with tempfile.TemporaryDirectory(prefix="dd-azure-openai-") as directory:
        # A file, because the query's quotes and pipes do not survive az.cmd on Windows.
        body = os.path.join(directory, "query.json")
        with open(body, "w", encoding="utf-8") as handle:
            json.dump({"query": SUBSCRIPTIONS_QUERY}, handle)
        try:
            found = _az_json(
                ["rest", "--method", "post", "--url", RESOURCE_GRAPH_URL, "--body", f"@{body}"]
            )
        except SetupError:
            return None  # Only a convenience: the user can still name a subscription.
    rows = found.get("data") if isinstance(found, dict) else None
    return [
        {"id": row.get("id"), "name": row.get("name"), "resources": row.get("resources")}
        for row in _az_items(rows)
        if isinstance(row, dict)
    ]


def discover(*, subscription: str | None = None) -> dict[str, Any]:
    """Read-only: Azure OpenAI deployments in one subscription and what is connected."""
    identity = _validate_pup()
    session = _require_az_session()
    accounts = _list_accounts()
    chosen = subscription or str(session["subscription"])
    scope = ["--subscription", chosen]
    resources = [
        _resource_summary(item)
        # The empty group overrides a default one in the user's az config, which would hide the rest.
        for item in _az_items(
            _az_json(["cognitiveservices", "account", "list", "--resource-group", "", *scope])
        )
        if isinstance(item, dict) and item.get("kind") in OPENAI_KINDS
    ]

    def add_deployments(resource: dict[str, Any]) -> None:
        try:
            found = _az_json(
                ["cognitiveservices", "account", "deployment", "list",
                 "--name", str(resource["resource"]),
                 "--resource-group", str(resource["resource_group"]), *scope]
            )
        except SetupError as error:
            # One unreadable resource must not hide the others.
            resource["deployments"] = []
            resource["deployments_error"] = error.reason
            return
        resource["deployments"] = [_deployment_summary(item) for item in _az_items(found)]
        for deployment in resource["deployments"]:
            deployment["connected"] = any(
                _matches(account, str(resource["resource_id"]), str(deployment["deployment"]))
                for account in accounts
            )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(add_deployments, resources))
    return {
        "status": "discovered",
        "site": identity.get("site"),
        "azure": session,
        "subscription": chosen,
        "subscriptions_with_resources": _subscriptions_with_resources(),
        "resources": resources,
        "accounts": accounts,
    }


PROBLEMS = {
    "azure_endpoint_unsupported": (
        "Datadog can only call resources at https://<name>.openai.azure.com. This one has no "
        "custom subdomain, or is in a sovereign Azure cloud."
    ),
    "azure_key_access_disabled": (
        "API key access is disabled on this resource (disableLocalAuth), and Datadog "
        "signs in with a key."
    ),
    "azure_network_private": (
        "Public network access is disabled on this resource, so Datadog cannot reach it."
    ),
}


def _load_target(
    *, subscription: str, resource_group: str, resource: str, deployment: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    target = [
        "--name", resource, "--resource-group", resource_group, "--subscription", subscription,
    ]
    found = _resource_summary(_az_json(["cognitiveservices", "account", "show", *target]))
    if found["problem"]:
        raise SetupError(found["problem"], PROBLEMS[found["problem"]], recoverable=False)
    model = _deployment_summary(
        _az_json(
            ["cognitiveservices", "account", "deployment", "show",
             "--deployment-name", deployment, *target],
            not_found="azure_deployment_not_found",
        )
    )
    if not model["usable"]:
        raise SetupError(
            "azure_model_unsupported",
            f"Deployment {deployment} ({model['model']}) is not an OpenAI chat model.",
        )
    return found, model


def _read_key(*, subscription: str, resource_group: str, resource: str) -> str:
    try:
        keys = _az_json(
            ["cognitiveservices", "account", "keys", "list", "--name", resource,
             "--resource-group", resource_group, "--subscription", subscription]
        )
    except SetupError as error:
        if error.reason == "azure_permission_denied":
            raise SetupError(
                "azure_keys_forbidden",
                "The signed-in Azure user cannot read this resource's keys. The Cognitive "
                "Services User role can; Cognitive Services OpenAI User and OpenAI "
                "Contributor cannot.",
            ) from error
        raise
    keys = keys if isinstance(keys, dict) else {}
    key = keys.get("key1") or keys.get("key2")
    if not isinstance(key, str) or not re.fullmatch(r"\S{16,}", key):
        raise SetupError("azure_key_unavailable", "Azure returned no usable key.")
    return key


# ---------------------------------------------------------------- test request


def _test_deployment(
    *, resource_id: str, deployment: str, api_version: str, token: str
) -> None:
    """Send the kind of request evaluations send: chat with a strict JSON schema."""
    url = (
        f"https://{resource_id}.openai.azure.com/openai/deployments/"
        f"{urllib.parse.quote(deployment, safe='')}/chat/completions?"
        + urllib.parse.urlencode({"api-version": api_version})
    )
    # No token limit: models disagree on its name (max_tokens or
    # max_completion_tokens), and the schema keeps the answer to a few tokens.
    body = {
        "messages": [{"role": "user", "content": "Connection test. Set ok to true."}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "connection_test",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {"ok": {"type": "boolean"}},
                    "required": ["ok"],
                    "additionalProperties": False,
                },
            },
        },
    }
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    request.add_header("Content-Type", "application/json")
    request.add_unredirected_header("api-key", token)
    try:
        with urllib.request.urlopen(request, timeout=TEST_TIMEOUT) as response:
            answer = json.loads(response.read().decode("utf-8", "replace"))
        content = json.loads(answer["choices"][0]["message"]["content"])
        if not isinstance(content["ok"], bool):
            raise TypeError("ok is not a boolean")
    except urllib.error.HTTPError as error:
        text = error.read().decode("utf-8", "replace")
        reason, message = {
            401: ("azure_key_rejected", "Azure rejected the resource's key."),
            403: ("azure_test_forbidden", "Azure refused the test request, usually because of "
                  "the resource's network rules."),
            404: ("azure_deployment_not_found", "Azure has no such deployment at this endpoint "
                  "and API version."),
            429: ("azure_test_rate_limited", "The deployment is out of quota right now."),
        }.get(error.code, ("azure_test_failed", "The test request failed."))
        if error.code == 400:
            reason = "azure_structured_output_unsupported"
            message = ("Azure rejected the structured-output test request. The model or the API "
                       "version probably does not support structured output.")
        raise SetupError(
            reason,
            message,
            details={"http_status": error.code, "response": _sanitize_text(text, token=token)},
        ) from error
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise SetupError(
            "azure_structured_output_unsupported",
            "The deployment answered, but not with the structured output that was requested.",
        ) from error
    except OSError as error:
        raise SetupError(
            "azure_test_failed",
            "The deployment could not be reached from this machine.",
            details={"error_type": type(error).__name__},
        ) from error


# ---------------------------------------------------------------- registration


def _build_payload(
    *, account_name: str, resource_id: str, deployment: str, api_version: str, token: str
) -> bytes:
    # The integration has no data flow that can be toggled, so none is sent.
    return json.dumps(
        {
            "data": {
                "type": "integration-account",
                "attributes": {
                    "name": account_name,
                    "authentication": {"auth_type": "bearer_token", "token": token},
                    "settings": {
                        "resource_id": resource_id,
                        "deployment_id": deployment,
                        "model_version": api_version,
                    },
                },
            }
        },
        separators=(",", ":"),
    ).encode()


def _register_account(
    *, account_name: str, resource_id: str, deployment: str, api_version: str, token: str
) -> tuple[dict[str, Any], list[str]]:
    payload = _build_payload(
        account_name=account_name,
        resource_id=resource_id,
        deployment=deployment,
        api_version=api_version,
        token=token,
    )

    def registered() -> dict[str, Any] | None:
        return _existing_account(
            _list_accounts(), resource_id=resource_id, deployment=deployment
        )

    try:
        _pup_api("POST", ACCOUNTS_PATH, payload=payload, token=token)
    except SetupError as error:
        details = {"post_error": error.as_dict(token=token)}
        try:
            match = registered()
        except SetupError as lookup_error:
            raise SetupError(
                "ambiguous_datadog_post",
                "The registration result is unknown and the accounts could not be listed. "
                "No second request was sent.",
                recoverable=False,
                details={**details, "lookup_error": lookup_error.as_dict(token=token)},
            ) from error
        if match:
            return match, ["post_reported_error_but_account_exists"]
        # Only an explicit client error proves nothing was written. A transport
        # failure, 5xx, 408 or 429 may still have been committed.
        status = error.details.get("http_status")
        if isinstance(status, int) and 400 <= status < 500 and status not in {408, 429}:
            raise SetupError(
                "datadog_create_failed",
                "Datadog rejected the account, and none was created.",
                details=details,
            ) from error
        raise SetupError(
            "ambiguous_datadog_post",
            "The registration result is unknown and the account is not listed yet. "
            "No second request was sent.",
            recoverable=False,
            details=details,
        ) from error
    # The POST succeeded, so no failure from here on may suggest that nothing was created.
    try:
        match = registered()
    except SetupError as error:
        if error.reason == "duplicate_datadog_accounts":
            raise
        raise SetupError(
            "datadog_account_not_visible",
            "Datadog accepted the account, but the accounts could not be listed to confirm it.",
            recoverable=False,
            details={"lookup_error": error.as_dict(token=token)},
        ) from error
    if not match:
        raise SetupError(
            "datadog_account_not_visible",
            "Datadog accepted the account, but it is not listed yet.",
            recoverable=False,
        )
    return match, []


def _links(site: Any) -> dict[str, str]:
    if not isinstance(site, str) or not site.strip():
        return {}
    site = site.strip().lower()
    host = site if site.count(".") >= 2 else f"app.{site}"
    return {
        "evaluations": f"https://{host}/llm/evaluations",
        "integrations": f"https://{host}/llm/settings/integrations",
    }


def run_setup(
    *,
    subscription: str,
    resource_group: str,
    resource: str,
    deployment: str,
    account_name: str | None = None,
    api_version: str = DEFAULT_API_VERSION,
) -> dict[str, Any]:
    identity = _validate_pup()
    _require_az_session()
    target, model = _load_target(
        subscription=subscription,
        resource_group=resource_group,
        resource=resource,
        deployment=deployment,
    )
    resource_id = target["resource_id"]
    name = (account_name or "").strip() or f"azure-openai-{resource_id}-{deployment}"
    accounts = _list_accounts()
    result: dict[str, Any] = {
        "resource_id": resource_id,
        "deployment": deployment,
        "model": model["model"],
        "site": identity.get("site"),
        "links": _links(identity.get("site")),
    }
    existing = _existing_account(accounts, resource_id=resource_id, deployment=deployment)
    if existing:
        return {"status": "already_configured", "account": existing, **result}
    if any(account.get("name") == name for account in accounts):
        raise SetupError(
            "datadog_account_name_conflict",
            f"Another Azure OpenAI account is already named {name}.",
        )

    token: str | None = None
    try:
        token = _read_key(
            subscription=subscription, resource_group=resource_group, resource=resource
        )
        _test_deployment(
            resource_id=resource_id, deployment=deployment, api_version=api_version, token=token
        )
        account, notes = _register_account(
            account_name=name,
            resource_id=resource_id,
            deployment=deployment,
            api_version=api_version,
            token=token,
        )
    except SetupError as error:
        # Re-raise with the key scrubbed from anything a step attached.
        raise SetupError(
            error.reason,
            _sanitize_text(error.message, token=token) or error.message,
            recoverable=error.recoverable,
            details=_sanitize_value(error.details, token=token),
        ) from error
    except Exception as error:
        raise SetupError(
            "unexpected_setup_error",
            "Setup failed unexpectedly. The key was not stored.",
            details={
                "error_type": type(error).__name__,
                "message": _sanitize_text(str(error), token=token),
            },
        ) from error
    if target["network_restricted"]:
        # The test ran from this machine; Datadog calls from other addresses.
        notes = [*notes, "network_rules_may_block_datadog"]
    result.update(status="complete", account=account, test_request="passed")
    if notes:
        result["warnings"] = notes
    return result


# ---------------------------------------------------------------- command line


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str):  # type: ignore[override]
        # argparse would print usage and exit; keep the JSON output contract.
        raise SetupError("invalid_arguments", message, recoverable=False)


def _check(value: str | None, pattern: re.Pattern[str], flag: str) -> None:
    if value is not None and not pattern.fullmatch(value):
        raise SetupError("invalid_arguments", f"{flag} is not valid.", recoverable=False)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = _ArgumentParser(
        description="Connect an Azure OpenAI deployment to Datadog.", allow_abbrev=False
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--sign-in", action="store_true",
                      help="Reuse or establish the Azure CLI session.")
    mode.add_argument("--discover", action="store_true",
                      help="Read-only: list Azure OpenAI deployments and connected accounts.")
    mode.add_argument("--list-accounts", action="store_true",
                      help="Read-only: list the Datadog Azure OpenAI accounts.")
    parser.add_argument("--browser-approved", action="store_true",
                        help="With --sign-in: the user approved the browser sign-in.")
    parser.add_argument("--device-code", action="store_true",
                        help="With --sign-in: sign in with a code, for hosts without a browser.")
    parser.add_argument("--tenant", help="With --sign-in: tenant ID to sign in to.")
    parser.add_argument("--subscription", help="Azure subscription ID.")
    parser.add_argument("--resource-group")
    parser.add_argument("--resource", help="Azure OpenAI resource name.")
    parser.add_argument("--deployment", help="Model deployment name.")
    parser.add_argument("--account-name", help="Datadog account name.")
    parser.add_argument("--api-version", default=DEFAULT_API_VERSION)
    args = parser.parse_args(argv)
    _check(args.tenant, GUID_PATTERN, "--tenant")
    _check(args.subscription, GUID_PATTERN, "--subscription")
    _check(args.resource_group, GROUP_PATTERN, "--resource-group")
    _check(args.resource, NAME_PATTERN, "--resource")
    _check(args.deployment, NAME_PATTERN, "--deployment")
    _check(args.api_version, API_VERSION_PATTERN, "--api-version")
    if args.api_version[:10] < MIN_API_VERSION:
        raise SetupError(
            "invalid_arguments",
            "--api-version must be 2024-08-01-preview or later, for structured output.",
            recoverable=False,
        )
    if not (args.sign_in or args.discover or args.list_accounts):
        missing = [
            f"--{name}" for name in ("subscription", "resource-group", "resource", "deployment")
            if not getattr(args, name.replace("-", "_"))
        ]
        if missing:
            raise SetupError(
                "invalid_arguments", f"Setup needs {', '.join(missing)}.", recoverable=False
            )
    return args


def emit(value: dict[str, Any]) -> None:
    print(json.dumps(value, indent=2, sort_keys=True))


def _run(args: argparse.Namespace) -> dict[str, Any]:
    if args.sign_in:
        return sign_in(
            browser_approved=args.browser_approved,
            device_code=args.device_code,
            tenant=args.tenant,
        )
    if args.discover:
        return discover(subscription=args.subscription)
    if args.list_accounts:
        identity = _validate_pup()
        return {
            "status": "accounts", "site": identity.get("site"), "accounts": _list_accounts()
        }
    return run_setup(
        subscription=args.subscription,
        resource_group=args.resource_group,
        resource=args.resource,
        deployment=args.deployment,
        account_name=args.account_name,
        api_version=args.api_version,
    )


def main(argv: list[str] | None = None) -> int:
    try:
        emit(_run(parse_args(list(sys.argv[1:] if argv is None else argv))))
        return 0
    except SetupError as error:
        emit({"status": "error", "error": error.as_dict()})
        return 1
    except KeyboardInterrupt:
        emit({"status": "error",
              "error": SetupError("setup_cancelled", "Setup was cancelled.").as_dict()})
        return 130
    except Exception as error:
        # run_setup scrubs failures after the key is read, so anything reaching
        # here happened before that.
        emit({"status": "error",
              "error": SetupError(
                  "unexpected_setup_error", "Setup failed unexpectedly.",
                  details={"error_type": type(error).__name__,
                           "message": _sanitize_text(str(error))}).as_dict()})
        return 1


if __name__ == "__main__":
    sys.exit(main())
