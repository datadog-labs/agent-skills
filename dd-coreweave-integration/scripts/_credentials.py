# GENERATED FROM _shared/scripts/_credentials.py - DO NOT EDIT HERE.
# Edit the shared copy and run `python3 _shared/sync.py`.
"""Shared terminal credential helper for the Datadog onboarding skills.

The setup script never reads a vendor token itself: it opens a separate,
user-visible terminal, authenticates it over a private socket, and receives
the token back from it. This file is the source of truth: edit it here, and
`_shared/sync.py` vendors it into each consuming skill.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, TextIO

from _pup import SetupError, sanitize_text

WINDOWS_CREATE_NEW_CONSOLE = 0x00000010
HELPER_MESSAGE_LIMIT = 16384
HELPER_CHALLENGE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
HELPER_CONNECT_TIMEOUT = 60

# The process re-executed as the credential helper. The vendored copy of this
# file sits in the skill's `scripts/` directory, next to the `setup.py` that
# understands `--credential-helper`.
DEFAULT_HELPER_SCRIPT = Path(__file__).resolve().parent / "setup.py"


@dataclass(frozen=True)
class Vendor:
    """What the credential helper needs per integration.

    Everything else in this module was byte-identical across the skills it was
    extracted from; keeping the differences in one object is what makes the
    rest shareable.

    `helper_script` is the one deployment detail here rather than a vendor
    fact: it is where the per-skill wiring lives, the path of the `setup.py`
    that the vendored copy of this module re-executes as the helper.
    """

    name: str  # "CoreWeave", user-facing, appears in prompts and errors
    slug: str  # "coreweave", argv-safe, appears in helper args and temp paths
    token_url: str  # where the user mints the credential
    # The only check on the shape of the secret, so it has no default: a
    # permissive pattern would let a bad credential through to the prompt's
    # caller and surface as a confusing failure at account registration.
    token_pattern: re.Pattern[str]
    # "token" for CoreWeave, "admin key" for OpenAI: the noun the error message
    # uses for the credential.
    credential_label: str = "token"
    helper_script: Path = DEFAULT_HELPER_SCRIPT

    def helper_arg(self) -> str:
        return f"{self.slug}-token"

    def tempfile_prefix(self) -> str:
        return f"dd-{self.slug}-prompt-"

    def invalid_token_message(self) -> str:
        return (
            "The credential helper did not return a valid "
            f"{self.name} {self.credential_label}."
        )


def open_tty() -> TextIO:
    device = "CONOUT$" if sys.platform == "win32" else "/dev/tty"
    try:
        tty = open(device, "w", encoding="utf-8", buffering=1)
    except OSError as error:
        raise SetupError(
            "interactive_tty_required",
            (
                "Run this script in a user-visible interactive terminal; "
                "credential entry cannot use redirected or captured input."
            ),
            recoverable=False,
        ) from error
    if not os.isatty(tty.fileno()):
        tty.close()
        raise SetupError(
            "interactive_tty_required",
            "The credential prompt requires a controlling TTY.",
            recoverable=False,
        )
    return tty


def launch_terminal(command: list[str], vendor: Vendor) -> None:
    if sys.platform == "win32":
        try:
            subprocess.Popen(
                command,
                creationflags=WINDOWS_CREATE_NEW_CONSOLE,
                close_fds=True,
            )
        except OSError as error:
            raise SetupError(
                "terminal_launch_failed",
                "Windows could not open a console for secure credential entry.",
                details={"error_type": type(error).__name__},
            ) from error
        return

    if sys.platform == "darwin":
        command_text = "exec " + shlex.join(command)
        apple_script = (
            'tell application "Terminal"\n'
            # AppleScript does not understand JSON's \uXXXX escapes.
            f"  do script {json.dumps(command_text, ensure_ascii=False)}\n"
            "  activate\n"
            "end tell"
        )
        result = subprocess.run(
            ["osascript", "-e", apple_script],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if result.returncode != 0:
            raise SetupError(
                "terminal_launch_failed",
                "macOS Terminal could not be opened for secure credential entry.",
                details={
                    "exit_code": result.returncode,
                    "stderr": sanitize_text(result.stderr),
                },
            )
        return

    if sys.platform.startswith("linux"):
        distro = os.environ.get("WSL_DISTRO_NAME")
        if distro:
            wsl_command = ["wsl.exe", "-d", distro, "--exec", *command]
            for windows_command in [
                ["wt.exe", *wsl_command],
                # No title argument: start only treats a quoted first argument
                # as a title, and an unquoted one would be run as the program.
                ["cmd.exe", "/c", "start", *wsl_command],
            ]:
                if shutil.which(windows_command[0]):
                    try:
                        subprocess.Popen(windows_command, start_new_session=True)
                    except OSError:
                        continue
                    return
        if os.environ.get("TMUX") and shutil.which("tmux"):
            # Inside a tmux session, a new tmux window is a user-visible
            # terminal even on headless hosts with no DISPLAY, and it beats a
            # graphical emulator that may open where the user cannot see it.
            try:
                result = subprocess.run(
                    [
                        "tmux",
                        "new-window",
                        "-n",
                        vendor.helper_arg(),
                        "exec " + shlex.join(command),
                    ],
                    start_new_session=True,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                if result.returncode == 0:
                    return
            except (OSError, subprocess.TimeoutExpired):
                pass  # Fall through to the graphical candidates below.
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            raise SetupError(
                "terminal_launch_failed",
                "No graphical display and no tmux session are available to "
                "open a credential terminal.",
            )
        # x-terminal-emulator goes last: it can resolve to an emulator whose
        # -e takes a single command string, which would mangle the helper.
        candidates = [
            (["gnome-terminal"], ["--"]),
            (["konsole"], ["-e"]),
            (["xterm"], ["-e"]),
            (["x-terminal-emulator"], ["-e"]),
        ]
        for executable, separator in candidates:
            if shutil.which(executable[0]):
                try:
                    subprocess.Popen(
                        [*executable, *separator, *command],
                        start_new_session=True,
                    )
                except OSError:
                    continue
                return
        raise SetupError(
            "terminal_launch_failed",
            "No supported graphical Linux terminal emulator was found.",
            details={
                "supported": [
                    "gnome-terminal",
                    "konsole",
                    "xterm",
                    "x-terminal-emulator",
                ]
            },
        )

    raise SetupError(
        "terminal_launch_unsupported",
        f"Opening a credential terminal is unsupported on {sys.platform}.",
        recoverable=False,
    )


def receive_helper_result(
    server: socket.socket,
    vendor: Vendor,
    *,
    endpoint: str,
    nonce: str,
    timeout: int,
    connect_timeout: int,
) -> str:
    server.listen(1)
    server.settimeout(connect_timeout)
    launch_terminal(
        [
            sys.executable,
            str(vendor.helper_script),
            "--credential-helper",
            endpoint,
            nonce,
        ],
        vendor,
    )
    try:
        connection, _ = server.accept()
    # Before Python 3.10, socket.timeout is not a TimeoutError; from 3.10 it is
    # a deprecated alias. Catch both so timeouts are classified on any version.
    except (socket.timeout, TimeoutError) as error:
        raise SetupError(
            "terminal_helper_not_connected",
            "The credential terminal did not start or could not connect back.",
        ) from error
    with connection:
        connection.settimeout(timeout)
        try:
            hello = receive_helper_message(connection)
            challenge = hello.get("challenge")
            if (
                not isinstance(challenge, str)
                or not HELPER_CHALLENGE_PATTERN.fullmatch(challenge)
            ):
                raise SetupError(
                    "credential_helper_invalid",
                    "The credential helper response could not be authenticated.",
                    recoverable=False,
                )
            send_helper_message(
                connection,
                {"proof": helper_proof(nonce, "parent", challenge)},
            )
            helper_auth = receive_helper_message(connection)
            if not hmac.compare_digest(
                str(helper_auth.get("proof", "")),
                helper_proof(nonce, "helper", challenge),
            ):
                raise SetupError(
                    "credential_helper_invalid",
                    "The credential helper response could not be authenticated.",
                    recoverable=False,
                )
            send_helper_message(connection, {"ready": True})
            result = receive_helper_message(connection)
        except (socket.timeout, TimeoutError) as error:
            raise SetupError(
                "credential_entry_timeout",
                "Timed out waiting for credential entry in the new terminal.",
            ) from error
        except OSError as error:
            raise SetupError(
                "credential_helper_invalid",
                "The credential helper connection failed.",
                recoverable=False,
            ) from error
    if isinstance(result.get("error"), dict):
        error = result["error"]
        raise SetupError(
            str(error.get("reason", "credential_entry_failed")),
            str(error.get("message", "Credential entry failed.")),
            recoverable=bool(error.get("recoverable", True)),
        )
    token = result.get("token")
    if not isinstance(token, str) or not vendor.token_pattern.fullmatch(token):
        raise SetupError(
            "credential_helper_invalid",
            vendor.invalid_token_message(),
            recoverable=False,
        )
    return token


def receive_helper_message(connection: socket.socket) -> dict[str, Any]:
    payload = bytearray()
    while len(payload) <= HELPER_MESSAGE_LIMIT:
        chunk = connection.recv(min(4096, HELPER_MESSAGE_LIMIT + 1 - len(payload)))
        if not chunk:
            raise SetupError(
                "credential_helper_invalid",
                "The credential helper disconnected before returning a response.",
                recoverable=False,
            )
        payload.extend(chunk)
        if b"\n" in payload:
            encoded, separator, extra = payload.partition(b"\n")
            if separator and not extra:
                break
            raise SetupError(
                "credential_helper_invalid",
                "The credential helper returned an invalid response.",
                recoverable=False,
            )
    else:
        encoded = b""
    if len(payload) > HELPER_MESSAGE_LIMIT:
        raise SetupError(
            "credential_helper_invalid",
            "The credential helper returned an oversized response.",
            recoverable=False,
        )
    try:
        result = json.loads(encoded)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise SetupError(
            "credential_helper_invalid",
            "The credential helper returned an invalid response.",
            recoverable=False,
        ) from error
    if not isinstance(result, dict):
        raise SetupError(
            "credential_helper_invalid",
            "The credential helper returned an invalid response.",
            recoverable=False,
        )
    return result


def receive_terminal_token(
    vendor: Vendor,
    *,
    timeout: int = 300,
    connect_timeout: int = HELPER_CONNECT_TIMEOUT,
) -> str:
    nonce = secrets.token_urlsafe(32)
    if sys.platform == "win32":
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.bind(("127.0.0.1", 0))
            endpoint = str(server.getsockname()[1])
            return receive_helper_result(
                server,
                vendor,
                endpoint=endpoint,
                nonce=nonce,
                timeout=timeout,
                connect_timeout=connect_timeout,
            )

    # Unix socket paths are limited to ~104 bytes, which a deep TMPDIR (common
    # in agent sandboxes) can exceed, so keep the private directory under /tmp.
    with tempfile.TemporaryDirectory(
        prefix=vendor.tempfile_prefix(),
        dir="/tmp",
    ) as directory:
        os.chmod(directory, 0o700)
        socket_path = str(Path(directory) / "credential.sock")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(socket_path)
            os.chmod(socket_path, 0o600)
            return receive_helper_result(
                server,
                vendor,
                endpoint=socket_path,
                nonce=nonce,
                timeout=timeout,
                connect_timeout=connect_timeout,
            )


def send_helper_message(
    connection: socket.socket,
    value: dict[str, Any],
) -> None:
    encoded = json.dumps(value, separators=(",", ":")).encode() + b"\n"
    connection.sendall(encoded)


def helper_proof(nonce: str, role: str, challenge: str) -> str:
    message = f"{role}:{challenge}".encode()
    return hmac.new(nonce.encode(), message, "sha256").hexdigest()


def connect_helper(endpoint: str, nonce: str) -> socket.socket:
    family = socket.AF_INET if sys.platform == "win32" else socket.AF_UNIX
    address: tuple[str, int] | str
    if family == socket.AF_INET:
        address = ("127.0.0.1", int(endpoint))
    else:
        address = endpoint
    client = socket.socket(family, socket.SOCK_STREAM)
    try:
        client.settimeout(10)
        client.connect(address)
        challenge = secrets.token_urlsafe(32)
        send_helper_message(client, {"challenge": challenge})
        parent_auth = receive_helper_message(client)
        if not hmac.compare_digest(
            str(parent_auth.get("proof", "")),
            helper_proof(nonce, "parent", challenge),
        ):
            raise SetupError(
                "credential_helper_invalid",
                "The credential setup process could not be authenticated.",
                recoverable=False,
            )
        send_helper_message(
            client,
            {"proof": helper_proof(nonce, "helper", challenge)},
        )
        ready = receive_helper_message(client)
        if ready != {"ready": True}:
            raise SetupError(
                "credential_helper_invalid",
                "The credential setup process could not be authenticated.",
                recoverable=False,
            )
        client.settimeout(None)
        return client
    except (OSError, TimeoutError, SetupError):
        client.close()
        raise


def watch_parent(
    connection: socket.socket,
    prompt_complete: threading.Event,
) -> None:
    try:
        while connection.recv(1):
            pass
    except (OSError, TimeoutError):
        # Not ignored: a socket error means the parent went away, the same
        # signal as EOF, and is handled below. Raising here would only end this
        # daemon thread and leave the main thread blocked in getpass.
        pass
    if not prompt_complete.is_set():
        os._exit(1)


def credential_helper(
    endpoint: str,
    nonce: str,
    *,
    read_token: Callable[[TextIO], str],
) -> int:
    try:
        connection = connect_helper(endpoint, nonce)
    except (OSError, TimeoutError, SetupError) as error:
        print(
            "Could not connect securely to the setup process: "
            f"{type(error).__name__}.",
            file=sys.stderr,
        )
        return 1
    prompt_complete = threading.Event()
    watchdog = threading.Thread(
        target=watch_parent,
        args=(connection, prompt_complete),
        daemon=True,
    )
    watchdog.start()
    try:
        try:
            with open_tty() as tty:
                token = read_token(tty)
                tty.write("\nCredential received. You may close this terminal.\n")
            result: dict[str, Any] = {"token": token}
            exit_code = 0
        except SetupError as error:
            result = {"error": error.as_dict()}
            exit_code = 1
        prompt_complete.set()
        try:
            send_helper_message(connection, result)
        except (OSError, TimeoutError) as error:
            print(
                "Could not return the credential to the setup process: "
                f"{type(error).__name__}.",
                file=sys.stderr,
            )
            return 1
        return exit_code
    finally:
        prompt_complete.set()
        connection.close()


def open_token_page(vendor: Vendor) -> None:
    url = vendor.token_url
    if os.environ.get("WSL_DISTRO_NAME") and shutil.which("explorer.exe"):
        try:
            subprocess.Popen(["explorer.exe", url], start_new_session=True)
            return
        except OSError:
            pass  # Non-fatal: the credential terminal also prints the URL.
    webbrowser.open(url, new=2)
    # Headless and remote hosts often have no visible browser; stderr keeps
    # the JSON contract on stdout while still surfacing the URL to the
    # operator (the credential terminal prints it too).
    print(f"If no browser opened, create the token at: {url}", file=sys.stderr)


def prompt_for_token(vendor: Vendor) -> str:
    open_token_page(vendor)
    return receive_terminal_token(vendor)
