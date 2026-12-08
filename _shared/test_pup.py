import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))

import _pup  # noqa: E402


def test_refuse_gov_site_raises_for_gov():
    try:
        _pup.refuse_gov_site("ddog-gov.com")
    except _pup.SetupError as error:
        assert "Government" in str(error)
    else:
        raise AssertionError("ddog-gov.com must be refused")


def test_refuse_gov_site_allows_commercial():
    _pup.refuse_gov_site("datadoghq.com")
    _pup.refuse_gov_site("datad0g.com")


def test_sanitize_text_redacts_a_known_token():
    assert _pup.sanitize_text("key=abc123", token="abc123") == "key=[REDACTED]"


def test_sanitize_value_redacts_nested_secrets():
    cleaned = _pup.sanitize_value({"outer": {"api_key": "s3cret"}})
    assert cleaned["outer"]["api_key"] != "s3cret"


def test_parse_pup_version_parses_a_v2_string():
    assert _pup.parse_pup_version("pup version 2.4.3") == (2, 4, 3)


def test_parse_pup_version_fills_a_missing_patch():
    assert _pup.parse_pup_version("pup version 2.4") == (2, 4, 0)


def test_parse_pup_version_rejects_unparseable():
    assert _pup.parse_pup_version("not a version") is None
