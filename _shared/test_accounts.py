import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))

import _accounts  # noqa: E402


def test_existing_account_returns_none_when_nothing_matches():
    assert _accounts.existing_account([], "prod", vendor="CoreWeave") is None


def test_existing_account_returns_the_single_match():
    rows = [{"name": "prod", "id": "1"}, {"name": "dev", "id": "2"}]
    assert _accounts.existing_account(rows, "prod", vendor="CoreWeave")["id"] == "1"


def test_existing_account_refuses_an_ambiguous_name():
    rows = [{"name": "prod", "id": "1"}, {"name": "prod", "id": "2"}]
    try:
        _accounts.existing_account(rows, "prod", vendor="CoreWeave")
    except _accounts.SetupError as error:
        assert "Multiple Datadog CoreWeave accounts are named prod" in str(error)
        assert error.reason == "duplicate_datadog_accounts"
        assert error.recoverable is False
        assert error.details == {"account_ids": ["1", "2"]}
    else:
        raise AssertionError("an ambiguous account name must be refused")


def test_accounts_status_reports_identity_and_accounts(monkeypatch):
    monkeypatch.setattr(
        _accounts, "validate_pup", lambda: {"site": "datadoghq.com", "org": "acme"}
    )
    rows = [{"name": "prod", "id": "1"}]
    assert _accounts.accounts_status(lambda: rows) == {
        "status": "accounts",
        "site": "datadoghq.com",
        "org": "acme",
        "accounts": rows,
    }
