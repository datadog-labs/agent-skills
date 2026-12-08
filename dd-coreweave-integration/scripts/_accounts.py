# GENERATED FROM _shared/scripts/_accounts.py - DO NOT EDIT HERE.
# Edit the shared copy and run `python3 _shared/sync.py`.
"""Shared Datadog account helpers for the onboarding skills.

Matching an existing Datadog account by name, and the read-only account report
behind `--list-accounts`. This file is the source of truth: edit it here, and
`_shared/sync.py` vendors it into each consuming skill.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from _pup import SetupError, validate_pup


def existing_account(
    accounts: list[dict[str, Any]],
    account_name: str,
    *,
    vendor: str,
) -> dict[str, Any] | None:
    """The account named `account_name`, or None. Raises when the name is ambiguous."""
    matches = [account for account in accounts if account.get("name") == account_name]
    if len(matches) > 1:
        raise SetupError(
            "duplicate_datadog_accounts",
            f"Multiple Datadog {vendor} accounts are named {account_name}.",
            recoverable=False,
            details={"account_ids": [item.get("id") for item in matches]},
        )
    if not matches:
        return None
    return matches[0]


def accounts_status(
    list_accounts: Callable[[], list[dict[str, Any]]],
) -> dict[str, Any]:
    """Read-only report behind --list-accounts: no credential is requested, nothing is written."""
    identity = validate_pup()
    return {
        "status": "accounts",
        "site": identity.get("site"),
        "org": identity.get("org"),
        "accounts": list_accounts(),
    }
