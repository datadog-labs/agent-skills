import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))

import _credentials  # noqa: E402


def test_helper_proof_is_stable_and_role_dependent():
    a = _credentials.helper_proof("nonce", "parent", "chal")
    b = _credentials.helper_proof("nonce", "parent", "chal")
    c = _credentials.helper_proof("nonce", "child", "chal")
    assert a == b
    assert a != c


def test_helper_proof_depends_on_the_nonce():
    assert _credentials.helper_proof("n1", "parent", "c") != \
           _credentials.helper_proof("n2", "parent", "c")


def test_vendor_label_reaches_the_prompt():
    vendor = _credentials.Vendor(name="CoreWeave", slug="coreweave",
                                 token_url="https://example.invalid/tokens")
    assert "CoreWeave" in vendor.invalid_token_message()
    assert vendor.tempfile_prefix() == "dd-coreweave-prompt-"
    assert vendor.helper_arg() == "coreweave-token"
