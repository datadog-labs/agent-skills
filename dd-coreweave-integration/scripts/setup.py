#!/usr/bin/env python3
"""Interactive Datadog CoreWeave integration setup."""

from __future__ import annotations

import argparse
import getpass
import json
import re
import sys
import warnings
from pathlib import Path
from typing import Any, TextIO

# `python -I` drops the script's folder from sys.path; add it back for the
# shared modules the installer places next to this file from `_shared/scripts/`.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _accounts import accounts_status, existing_account  # noqa: E402
from _credentials import Vendor, credential_helper, prompt_for_token  # noqa: E402
from _pup import (  # noqa: E402
    VENDOR_SECRET_PATTERNS,
    SetupError,
    pup_api,
    sanitize_text,
    validate_pup,
)

TOKEN_URL = "https://console.coreweave.com/tokens"
ACCOUNTS_PATH = "/api/v2/integration-interfaces/coreweave-cloud/accounts"
TOKEN_PATTERN = re.compile(r"^CW-SECRET-\S+$")

VENDOR = Vendor(
    name="CoreWeave",
    slug="coreweave",
    token_url=TOKEN_URL,
    token_pattern=TOKEN_PATTERN,
)

# Redacts a CoreWeave token secret wherever it appears, not only where the
# shared key/value patterns already catch it.
VENDOR_SECRET_PATTERNS.append((r"CW-SECRET-\S+", "[REDACTED_COREWEAVE_TOKEN]"))


def _account_summary(value: Any) -> list[dict[str, Any]]:
    items = value.get("data", []) if isinstance(value, dict) else []
    result = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        attributes = item.get("attributes", {})
        settings = attributes.get("settings", {}) if isinstance(attributes, dict) else {}
        tags = settings.get("account_tags", []) if isinstance(settings, dict) else []
        dataflows = attributes.get("dataflows", {}) if isinstance(attributes, dict) else {}
        metrics = dataflows.get("coreweave-cloud-metrics", {})
        logs = dataflows.get("coreweave-cloud-logs", {})
        if not isinstance(metrics, dict):
            metrics = {}
        if not isinstance(logs, dict):
            logs = {}
        result.append(
            {
                "id": item.get("id"),
                "name": attributes.get("name"),
                "account_tags": sorted(tags) if isinstance(tags, list) else [],
                # Unset values follow the schema defaults: metrics on, logs off.
                "metrics_config_enabled": metrics.get("enabled") is not False,
                "logs_config_enabled": logs.get("enabled") is True,
            }
        )
    return result


def _list_accounts() -> list[dict[str, Any]]:
    return _account_summary(pup_api("GET", ACCOUNTS_PATH))


def _read_token_from_tty(tty: TextIO) -> str:
    tty.write(
        "\nThis is a local terminal session. No AI agent is running here, and the token you paste is not visible to the agent.\n"
        "\nCreate a CoreWeave Token Secret at:\n"
        f"  {TOKEN_URL}\n"
        "The token owner needs Observability Viewer; billing metrics also "
        "need Billing Viewer.\n"
    )
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass(
                "Paste the CoreWeave token: ",
                stream=tty,
            )
            token = token.strip()
    except getpass.GetPassWarning as error:
        raise SetupError(
            "secure_credential_input_unavailable",
            (
                "Terminal echo could not be disabled; credential entry was "
                "aborted before reading input."
            ),
            recoverable=False,
        ) from error
    except (EOFError, KeyboardInterrupt) as error:
        raise SetupError(
            "credential_entry_cancelled",
            "CoreWeave token entry was cancelled.",
        ) from error
    if not TOKEN_PATTERN.fullmatch(token):
        raise SetupError(
            "invalid_coreweave_token",
            "The token must start with CW-SECRET- and contain no whitespace.",
        )
    return token


def _build_payload(
    account_name: str,
    tags: list[str],
    token: str,
    *,
    metrics_enabled: bool = True,
    logs_enabled: bool = True,
) -> bytes:
    return json.dumps(
        {
            "data": {
                "type": "integration-account",
                "attributes": {
                    "name": account_name,
                    "authentication": {
                        "auth_type": "coreweave_api_token",
                        "api_token": token,
                    },
                    "settings": {
                        "account_tags": tags,
                    },
                    "dataflows": {
                        "coreweave-cloud-metrics": {"enabled": metrics_enabled},
                        "coreweave-cloud-logs": {"enabled": logs_enabled},
                    },
                },
            }
        },
        separators=(",", ":"),
    ).encode()


def _register_account(
    *,
    account_name: str,
    tags: list[str],
    token: str,
    metrics_enabled: bool = True,
    logs_enabled: bool = True,
) -> tuple[dict[str, Any], list[str]]:
    payload = _build_payload(
        account_name,
        tags,
        token,
        metrics_enabled=metrics_enabled,
        logs_enabled=logs_enabled,
    )
    try:
        pup_api(
            "POST",
            ACCOUNTS_PATH,
            payload=payload,
            token=token,
        )
    except SetupError as error:
        try:
            match = existing_account(
                _list_accounts(), account_name, vendor=VENDOR.name
            )
        except SetupError as reconciliation_error:
            raise SetupError(
                "ambiguous_datadog_post",
                (
                    "Pup's POST result is ambiguous and account reconciliation "
                    "also failed. No second POST was attempted."
                ),
                recoverable=False,
                details={
                    "post_error": error.as_dict(token=token),
                    "reconciliation_error": reconciliation_error.as_dict(),
                },
            ) from error
        if match:
            return match, ["post_reported_error_but_account_exists"]
        # Only an explicit client-error response proves nothing was written.
        # A transport failure, 5xx, 408, or 429 may still have been committed,
        # and the account may not be listed yet, so a rerun could duplicate it.
        status = error.details.get("http_status")
        if isinstance(status, int) and 400 <= status < 500 and status not in {408, 429}:
            raise SetupError(
                "datadog_create_failed",
                (
                    "Datadog rejected the CoreWeave account request, and no "
                    "exact account exists. No retry was attempted."
                ),
                details={"pup_error": error.as_dict(token=token)},
            ) from error
        raise SetupError(
            "ambiguous_datadog_post",
            (
                "Pup's POST result is ambiguous and no exact account is visible "
                "yet. No second POST was attempted."
            ),
            recoverable=False,
            details={"post_error": error.as_dict(token=token)},
        ) from error
    match = existing_account(_list_accounts(), account_name, vendor=VENDOR.name)
    if not match:
        raise SetupError(
            "datadog_account_not_visible",
            "Datadog accepted the account, but exact registration verification failed.",
        )
    return match, []


def _normalize_tags(values: list[str]) -> list[str]:
    tags = sorted({value.strip() for value in values})
    if any(not tag or any(character.isspace() for character in tag) for tag in tags):
        raise SetupError(
            "invalid_account_tags",
            "Tags must be non-empty and contain no whitespace.",
            recoverable=False,
        )
    return tags


def run_setup(
    *,
    account_name: str,
    tags: list[str],
    metrics_enabled: bool = True,
    logs_enabled: bool = True,
) -> dict[str, Any]:
    name = account_name.strip()
    if not name:
        raise SetupError(
            "invalid_account_name",
            "Datadog integration account name cannot be empty.",
            recoverable=False,
        )
    if not metrics_enabled and not logs_enabled:
        raise SetupError(
            "no_data_selected",
            "Enable metrics, logs, or both; otherwise the account collects nothing.",
            recoverable=False,
        )
    selected_tags = _normalize_tags(tags)
    pup_identity = validate_pup()
    existing = existing_account(_list_accounts(), name, vendor=VENDOR.name)
    if existing:
        return {
            "status": "already_configured",
            "account": existing,
            "datadog_auth": {"provider": "pup", **pup_identity},
            "credential_requested": False,
        }

    token: str | None = None
    try:
        token = prompt_for_token(VENDOR)
        account, registration_warnings = _register_account(
            account_name=name,
            tags=selected_tags,
            token=token,
            metrics_enabled=metrics_enabled,
            logs_enabled=logs_enabled,
        )
        result = {
            "status": "complete",
            "account": account,
            "datadog_auth": {"provider": "pup", **pup_identity},
            "credential_storage": "memory_only",
            "metrics_collection_requested": metrics_enabled,
            "logs_collection_requested": logs_enabled,
        }
        if metrics_enabled:
            result["metric_query"] = "coreweave.*"
        if registration_warnings:
            result["warnings"] = registration_warnings
        return result
    except SetupError:
        raise
    except Exception as error:
        raise SetupError(
            "unexpected_setup_error",
            "Setup failed without persisting the CoreWeave token.",
            details={
                "error_type": type(error).__name__,
                "message": sanitize_text(str(error), token=token),
            },
        ) from error


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str):  # type: ignore[override]
        # argparse would print usage and exit; keep the JSON output contract.
        raise SetupError("invalid_arguments", message, recoverable=False)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = _ArgumentParser(
        description="Set up the Datadog CoreWeave Cloud integration."
    )
    parser.add_argument("--account-name", required=False)
    parser.add_argument(
        "--list-accounts",
        action="store_true",
        help="Read-only: report the existing Datadog CoreWeave accounts and exit, "
             "without requesting a token or writing anything.",
    )
    parser.add_argument(
        "--tag",
        action="append",
        default=[],
        help="Datadog account tag; repeat for multiple tags.",
    )
    parser.add_argument(
        "--disable-metrics",
        action="store_true",
        help="Do not collect CoreWeave metrics (on by default).",
    )
    parser.add_argument(
        "--disable-logs",
        action="store_true",
        help="Do not collect CoreWeave logs (on by default).",
    )
    # Logs used to be opt-in; keep the old flag working as a no-op.
    parser.add_argument("--enable-logs", action="store_true", help=argparse.SUPPRESS)
    args, unknown = parser.parse_known_args(
        list(sys.argv[1:] if argv is None else argv)
    )
    if unknown:
        raise SetupError(
            "unexpected_arguments",
            f"Unsupported arguments: {' '.join(unknown)}.",
            recoverable=False,
        )
    if not args.list_accounts and not args.account_name:
        raise SetupError(
            "invalid_arguments",
            "--account-name is required unless --list-accounts is set.",
            recoverable=False,
        )
    return args


def emit(value: dict[str, Any]) -> None:
    print(json.dumps(value, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == "--credential-helper":
        if len(arguments) != 3:
            print("Invalid credential-helper invocation.", file=sys.stderr)
            return 1
        return credential_helper(
            arguments[1], arguments[2], read_token=_read_token_from_tty
        )
    try:
        args = parse_args(arguments)
        if args.list_accounts:
            emit(accounts_status(_list_accounts))
            return 0
        emit(
            run_setup(
                account_name=args.account_name,
                tags=args.tag,
                metrics_enabled=not args.disable_metrics,
                logs_enabled=not args.disable_logs,
            )
        )
        return 0
    except SetupError as error:
        emit({"status": "error", "error": error.as_dict()})
        return 1
    except KeyboardInterrupt:
        emit(
            {
                "status": "error",
                "error": SetupError(
                    "setup_cancelled",
                    "Setup was cancelled.",
                ).as_dict(),
            }
        )
        return 130
    except Exception as error:
        # run_setup sanitizes failures after the token is read, so anything
        # reaching here happened before a credential was requested.
        emit(
            {
                "status": "error",
                "error": SetupError(
                    "unexpected_setup_error",
                    "Setup failed unexpectedly.",
                    details={
                        "error_type": type(error).__name__,
                        "message": sanitize_text(str(error)),
                    },
                ).as_dict(),
            }
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
