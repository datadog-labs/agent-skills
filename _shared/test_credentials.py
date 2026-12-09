import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

SHARED = Path(__file__).resolve().parent
sys.path.insert(0, str(SHARED / "scripts"))

import _credentials  # noqa: E402
import _pup  # noqa: E402

unix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="POSIX file modes and unix sockets"
)

# The stub helper echoes this JSON message back to the setup process.
STUB_MESSAGE = "DD_TEST_HELPER_MESSAGE"

STUB_SETUP = '''
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _credentials


def main() -> int:
    endpoint, nonce = sys.argv[2], sys.argv[3]
    connection = _credentials.connect_helper(endpoint, nonce)
    try:
        _credentials.send_helper_message(
            connection, json.loads(os.environ["%s"])
        )
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
''' % STUB_MESSAGE


def vendored_helper(tmp_path: Path) -> Path:
    """Lay out `scripts/` the way the installer does on the user's machine.

    The shared modules land flat next to `setup.py`, which is what lets them
    import by bare name.
    """
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for rel in ["scripts/_pup.py", "scripts/_credentials.py"]:
        (tmp_path / rel).write_bytes((SHARED / rel).read_bytes())
    setup = scripts / "setup.py"
    setup.write_text(STUB_SETUP, encoding="utf-8")
    return setup


def stub_vendor(tmp_path: Path) -> _credentials.Vendor:
    return _credentials.Vendor(
        name="CoreWeave",
        slug="coreweave",
        token_url="https://example.invalid/tokens",
        token_pattern=re.compile(r"^CW-SECRET-\S+$"),
        helper_script=vendored_helper(tmp_path),
    )


def run_handshake(tmp_path, monkeypatch, message: dict) -> str:
    vendor = stub_vendor(tmp_path)
    monkeypatch.setenv(STUB_MESSAGE, json.dumps(message))
    helpers: list[subprocess.Popen] = []
    monkeypatch.setattr(
        _credentials,
        "launch_terminal",
        lambda command, _vendor: helpers.append(subprocess.Popen(command)),
    )
    try:
        return _credentials.receive_terminal_token(
            vendor, timeout=30, connect_timeout=30
        )
    finally:
        for helper in helpers:
            helper.wait(timeout=30)


def send_in_background(connection: socket.socket, payload: bytes) -> None:
    thread = threading.Thread(target=connection.sendall, args=(payload,))
    thread.daemon = True
    thread.start()


def test_helper_proof_is_stable_and_role_dependent():
    a = _credentials.helper_proof("nonce", "parent", "chal")
    b = _credentials.helper_proof("nonce", "parent", "chal")
    c = _credentials.helper_proof("nonce", "child", "chal")
    assert a == b
    assert a != c
    # Golden vector: the wire format is shared with the vendored helper, so a
    # change to it has to be a deliberate one.
    assert a == "2ed7e7bd9490141cf490f3f978ddc1b4efe82d30e5787fd8473d4d294ac00f0e"


def test_helper_proof_depends_on_the_nonce():
    assert _credentials.helper_proof("n1", "parent", "c") != \
           _credentials.helper_proof("n2", "parent", "c")


def test_vendor_label_reaches_the_prompt():
    vendor = _credentials.Vendor(name="CoreWeave", slug="coreweave",
                                 token_url="https://example.invalid/tokens",
                                 token_pattern=re.compile(r"^CW-SECRET-\S+$"))
    assert "CoreWeave" in vendor.invalid_token_message()
    assert vendor.tempfile_prefix() == "dd-coreweave-prompt-"
    assert vendor.helper_arg() == "coreweave-token"


def test_vendor_requires_a_token_pattern():
    with pytest.raises(TypeError):
        _credentials.Vendor(
            name="CoreWeave",
            slug="coreweave",
            token_url="https://example.invalid/tokens",
        )


def test_round_trip_returns_the_token_the_helper_sent(tmp_path, monkeypatch):
    token = run_handshake(
        tmp_path, monkeypatch, {"token": "CW-SECRET-abc123"}
    )
    assert token == "CW-SECRET-abc123"


def test_round_trip_rejects_a_token_of_the_wrong_shape(tmp_path, monkeypatch):
    with pytest.raises(_pup.SetupError) as caught:
        run_handshake(tmp_path, monkeypatch, {"token": "not-a-coreweave-token"})
    assert caught.value.reason == "credential_helper_invalid"
    assert caught.value.message == (
        "The credential helper did not return a valid CoreWeave token."
    )
    assert caught.value.recoverable is False


def test_round_trip_reraises_an_error_from_the_helper(tmp_path, monkeypatch):
    with pytest.raises(_pup.SetupError) as caught:
        run_handshake(
            tmp_path,
            monkeypatch,
            {
                "error": {
                    "reason": "credential_entry_cancelled",
                    "message": "The operator cancelled credential entry.",
                    "recoverable": False,
                }
            },
        )
    assert caught.value.reason == "credential_entry_cancelled"
    assert caught.value.message == "The operator cancelled credential entry."
    assert caught.value.recoverable is False


def test_receive_helper_message_rejects_an_oversized_payload():
    parent, helper = socket.socketpair()
    with parent, helper:
        send_in_background(helper, b"x" * (_credentials.HELPER_MESSAGE_LIMIT + 1))
        with pytest.raises(_pup.SetupError) as caught:
            _credentials.receive_helper_message(parent)
    assert caught.value.reason == "credential_helper_invalid"
    assert "oversized" in caught.value.message


def test_receive_helper_message_rejects_bytes_after_the_newline():
    parent, helper = socket.socketpair()
    with parent, helper:
        send_in_background(helper, b'{"token":"CW-SECRET-a"}\ntrailing')
        with pytest.raises(_pup.SetupError) as caught:
            _credentials.receive_helper_message(parent)
    assert caught.value.reason == "credential_helper_invalid"


def test_receive_helper_message_rejects_json_that_is_not_an_object():
    parent, helper = socket.socketpair()
    with parent, helper:
        send_in_background(helper, b"[1, 2]\n")
        with pytest.raises(_pup.SetupError) as caught:
            _credentials.receive_helper_message(parent)
    assert caught.value.reason == "credential_helper_invalid"


@unix_only
def test_the_socket_and_its_directory_are_private(monkeypatch):
    class Launched(Exception):
        pass

    modes: dict[str, int] = {}

    def record(command, _vendor):
        endpoint = Path(command[3])  # ... --credential-helper <endpoint> <nonce>
        modes["socket"] = stat.S_IMODE(os.stat(endpoint).st_mode)
        modes["directory"] = stat.S_IMODE(os.stat(endpoint.parent).st_mode)
        raise Launched

    monkeypatch.setattr(_credentials, "launch_terminal", record)
    vendor = _credentials.Vendor(
        name="CoreWeave",
        slug="coreweave",
        token_url="https://example.invalid/tokens",
        token_pattern=re.compile(r"^CW-SECRET-\S+$"),
    )
    with pytest.raises(Launched):
        _credentials.receive_terminal_token(vendor)
    assert modes == {"socket": 0o600, "directory": 0o700}
