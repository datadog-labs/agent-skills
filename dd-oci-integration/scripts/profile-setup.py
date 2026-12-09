#!/usr/bin/env python3
"""profile-setup.py - create ~/.oci/config for the Datadog OCI integration.

The key pair is generated on this machine, so the private key never leaves it.
The user registers the public half in the OCI Console and pastes the Console's
config snippet back through a separate terminal window, coreweave-style: no
secret travels through the agent conversation, and nothing has to be copied
out of the terminal into a browser.

Flow:
  1. Generate ~/.oci/oci_api_key.pem (+ public key) if missing; print the
     public key and its fingerprint, and open the Console API-keys page in the
     user's browser (best effort).
  2. Collect the config snippet: in a new terminal window when the agent runs
     this script (stdin is not a TTY) - a tmux window, Terminal.app, a new
     Windows console, or a graphical emulator, whichever this platform
     offers - inline in the terminal otherwise. The
     user pastes the public key into the Console's "Paste public key" box,
     then pastes the snippet the Console displays. A pasted private key is
     rejected - the flow never needs one.
  3. Cross-check the snippet's fingerprint against the key on disk. A mismatch
     is reported here instead of failing later with NotAuthenticated on the
     first API call.
  4. Write ~/.oci/config (0600) with key_file pointing at the private key -
     announced with a flushed banner before anything else can print - and run
     scripts/check-oci-profile.sh. A NotAuthenticated there is usually the
     just-registered key still propagating on Oracle's side, so it is retried
     for a couple of minutes before giving up; every other failure is
     reported as-is and fails immediately.

Usage:
  python3 scripts/profile-setup.py
  python3 scripts/profile-setup.py --collect <result-file>   (internal)
"""

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

OCI_DIR = Path.home() / ".oci"
KEY = OCI_DIR / "oci_api_key.pem"
PUB = OCI_DIR / "oci_api_key_public.pem"
CONFIG = OCI_DIR / "config"
CONSOLE_URL = "https://cloud.oracle.com/identity/domains/my-profile/api-keys"
COLLECT_TIMEOUT = 900  # seconds the parent waits for the tmux window
AUTH_POLL_ATTEMPTS = 6   # total check runs when OCI answers NotAuthenticated
AUTH_POLL_INTERVAL = 30  # seconds between them (~2.5 min worst case)

SNIPPET_KEYS = ("user", "fingerprint", "tenancy", "region")


def die(msg):
    print(f"✗ profile-setup: {msg}", file=sys.stderr)
    sys.exit(1)


def run(cmd, text=True):
    return subprocess.run(cmd, capture_output=True, text=text)


def generate_keypair():
    OCI_DIR.mkdir(mode=0o700, exist_ok=True)
    if not KEY.exists():
        r = run(["openssl", "genrsa", "-out", str(KEY), "2048"])
        if r.returncode != 0:
            die(f"openssl genrsa failed: {r.stderr.strip()}")
        os.chmod(KEY, 0o600)
    # The public half is always derived from the private key on disk, so a private
    # key that already exists - possibly registered in the Console - is never
    # overwritten; only its missing public half is (re)created.
    if not PUB.exists():
        r = run(["openssl", "rsa", "-pubout", "-in", str(KEY), "-out", str(PUB)])
        if r.returncode != 0:
            die(f"openssl rsa pubout failed: {r.stderr.strip()}")
        os.chmod(PUB, 0o644)


def fingerprint_of(pem_path):
    r = run(["openssl", "rsa", "-pubout", "-outform", "DER", "-in", str(pem_path)], text=False)
    if r.returncode != 0:
        die(f"cannot read key {pem_path}: {r.stderr.decode(errors='replace').strip()}")
    # OCI's API-key fingerprint format IS the MD5 digest of the DER public key -
    # that is what the Console displays and what the pasted snippet carries, so
    # this must stay MD5. It identifies a key; it makes no security decision,
    # hence usedforsecurity=False.
    h = hashlib.md5(r.stdout, usedforsecurity=False).hexdigest()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def open_console_page():
    # webbrowser knows every platform's opener (`open`, xdg-open, Windows),
    # the way the coreweave skill opens its token page. Best effort: the
    # collection prompt prints the URL for when nothing opened.
    try:
        webbrowser.open(CONSOLE_URL, new=2)
    except Exception:
        pass


def parse_snippet(text):
    vals = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("["):
            continue
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip().lower()
        if k in SNIPPET_KEYS:
            vals[k] = v.split("#")[0].strip()
    return vals


def read_block():
    """Read pasted lines until a blank line. Returns None when input closed
    (Ctrl-D) before anything was pasted; an empty string means the user
    pressed Enter without pasting anything."""
    lines = []
    eof = False
    while True:
        try:
            line = input()
        except EOFError:
            eof = True
            break
        if not line.strip():
            if any(l.strip() for l in lines):
                break
            continue  # ignore blank lines before the paste starts
        lines.append(line)
    if eof and not lines:
        return None
    return "\n".join(lines).strip()


def looks_like_private_key(text):
    return "PRIVATE KEY-----" in text.splitlines()[0] if text else False


def collect(pubkey_text, fp):
    """Interactive half; runs with a real TTY (inline or in the tmux window)."""
    bar = "=" * 70
    print(bar)
    print("Register this PUBLIC key in the OCI Console:")
    print(bar)
    print(pubkey_text)
    print(bar)
    print(f"Fingerprint: {fp}")
    print()
    print(f"The API-keys page should be open in your browser; if not, visit:")
    print(f"  {CONSOLE_URL}")
    print()
    print("STEP 1 - in the Console, click Add API Key -> 'Paste public key',")
    print("         and paste the whole key above (BEGIN and END lines).")
    print("         Do NOT choose 'Generate API key pair' - it registers a")
    print("         different key and the fingerprint check below will fail.")
    print()
    print("STEP 2 - the Console then shows a config snippet beginning with")
    print("         [DEFAULT]. Paste that snippet below, then press Enter on")
    print("         an empty line to finish.")
    print()

    while True:
        print("Paste here >")
        text = read_block()
        if text is None:
            print("✗ Input closed (Ctrl-D) before anything was pasted.")
            sys.exit(1)
        if not text:
            print("Nothing received - paste the snippet and press Enter on an")
            print("empty line (or close this window to cancel).")
            continue
        if looks_like_private_key(text):
            print("✗ That is a private key - this flow never needs one. If you")
            print("  used 'Generate API key pair' in the Console, delete that")
            print("  key entry there and use 'Paste public key' with the key")
            print("  above instead. Then paste the [DEFAULT] snippet here.")
            continue
        vals = parse_snippet(text)
        if all(k in vals for k in SNIPPET_KEYS):
            break
        missing = [k for k in SNIPPET_KEYS if k not in vals]
        print(f"✗ Incomplete snippet - missing: {', '.join(missing)}.")
        print("  Paste the [DEFAULT] snippet from the Console again, then press")
        print("  Enter on an empty line.")

    return {"snippet": text}


def collect_inline(pubkey_text, fp):
    return collect(pubkey_text, fp)


def _open_collect_window(command):
    """Open a user-visible terminal window running the collection helper,
    trying every door this platform offers - the same ladder the coreweave
    skill uses: a tmux window (works headless and over SSH), Terminal.app on
    macOS, a new console on Windows, WSL's Windows Terminal or a graphical
    emulator on Linux. Returns True when a window was opened."""
    if os.environ.get("TMUX") and shutil.which("tmux"):
        # Only when running inside a tmux session: the user is then attached
        # to this server and a new window is guaranteed visible (it also works
        # headless). A server we are not attached to might have no watcher.
        # Keep the window around after the helper exits (crash included), so
        # the user can read what happened instead of the window vanishing.
        window_cmd = (
            f"{shlex.join(command)};"
            " echo; echo '(window closes in 2 minutes)'; sleep 120"
        )
        if run(["tmux", "new-window", "-n", "oci-profile", window_cmd]).returncode == 0:
            return True
        # No server running or it cannot host a window - a real terminal below.
    if sys.platform == "win32":
        try:
            subprocess.Popen(
                command,
                creationflags=0x00000010,  # CREATE_NEW_CONSOLE
                close_fds=True,
            )
            return True
        except OSError:
            return False
    if sys.platform == "darwin":
        command_text = "exec " + shlex.join(command)
        # AppleScript does not understand JSON's \uXXXX escapes.
        apple_script = (
            'tell application "Terminal"\n'
            f"  do script {json.dumps(command_text, ensure_ascii=False)}\n"
            "  activate\n"
            "end tell"
        )
        result = subprocess.run(
            ["osascript", "-e", apple_script],
            capture_output=True, text=True, timeout=15, check=False,
        )
        return result.returncode == 0
    if sys.platform.startswith("linux"):
        distro = os.environ.get("WSL_DISTRO_NAME")
        if distro:
            wsl_command = ["wsl.exe", "-d", distro, "--exec", *command]
            # No title argument on start: only a quoted first argument is
            # treated as a title, and an unquoted one would run as the program.
            for windows_command in (
                ["wt.exe", *wsl_command],
                ["cmd.exe", "/c", "start", *wsl_command],
            ):
                if shutil.which(windows_command[0]):
                    try:
                        subprocess.Popen(windows_command, start_new_session=True)
                    except OSError:
                        continue
                    return True
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return False
        # x-terminal-emulator goes last: it can resolve to an emulator whose
        # -e takes a single command string, which would mangle the helper.
        candidates = (
            (["gnome-terminal"], ["--"]),
            (["konsole"], ["-e"]),
            (["xterm"], ["-e"]),
            (["x-terminal-emulator"], ["-e"]),
        )
        for executable, separator in candidates:
            if shutil.which(executable[0]):
                try:
                    subprocess.Popen(
                        [*executable, *separator, *command],
                        start_new_session=True,
                    )
                except OSError:
                    continue
                return True
    return False


def collect_via_terminal(pubkey_text, fp, result_file):
    command = [sys.executable, os.path.abspath(__file__), "--collect", str(result_file)]
    if not _open_collect_window(command):
        # Nothing can host the window (headless host, no tmux server, no
        # display). Hand the whole script to the user instead of dying after
        # the key pair exists: the inline path (stdin is a TTY) needs no
        # window and reuses that key pair.
        die(
            "cannot open a terminal window for the paste prompt. Have the"
            f" user run `{shlex.join(command)}` in their own terminal"
            " instead - it prompts inline, reuses the key pair already on"
            " disk, and loses nothing."
        )
    print("▸ waiting for input in the new terminal window 'oci-profile'"
          " (timeout %d min)..." % (COLLECT_TIMEOUT // 60))
    for _ in range(COLLECT_TIMEOUT):
        if result_file.exists():
            time.sleep(0.5)  # let the writer finish
            result = json.loads(result_file.read_text())
            if "error" in result:
                die(f"the input window failed:\n{result['error']}")
            return result
        time.sleep(1)
    run(["tmux", "kill-window", "-t", "oci-profile"])  # best effort
    die("timed out waiting for the terminal window; re-run when ready")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--collect", metavar="RESULT_FILE", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.collect:  # helper: interactive half, runs inside the tmux window
        generate_keypair()
        pubkey = PUB.read_text().strip()
        path = Path(args.collect)
        try:
            result = collect(pubkey, fingerprint_of(KEY))
        except SystemExit as exc:
            # Ctrl-D / EOF: publish an error result so the polling parent stops
            # immediately instead of waiting out the full timeout window.
            path.write_text(json.dumps({"error": f"Input collection exited with status {exc.code}"}))
            os.chmod(path, 0o600)
            raise
        except Exception:
            import traceback
            path.write_text(json.dumps({"error": traceback.format_exc()}))
            os.chmod(path, 0o600)
            print("✗ Something went wrong - the error above was reported.")
            raise
        path.write_text(json.dumps(result))
        os.chmod(path, 0o600)
        print()
        print("✓ Received. You can close this window (or press Enter).")
        try:
            input()
        except EOFError:
            # No terminal is attached to stdin (the window is already closing) -
            # there is nothing to wait for; say so instead of failing silently.
            print("(no terminal to wait on - closing)")
        return

    key_was_reused = KEY.exists()
    generate_keypair()
    pubkey = PUB.read_text().strip()
    fp = fingerprint_of(KEY)
    open_console_page()

    print(f"✓ key pair ready at {KEY}" + (" (reusing existing)" if key_was_reused else ""))
    print(f"✓ fingerprint: {fp}")

    if sys.stdin.isatty():
        result = collect_inline(pubkey, fp)
    else:
        result_file = OCI_DIR / ".profile-setup-result.json"
        result_file.unlink(missing_ok=True)
        result = collect_via_terminal(pubkey, fp, result_file)
        result_file.unlink(missing_ok=True)

    vals = parse_snippet(result["snippet"])
    missing = [k for k in SNIPPET_KEYS if k not in vals]
    if missing:
        die(f"snippet is missing: {', '.join(missing)}")

    norm = lambda f: f.replace(":", "").lower()
    if norm(vals["fingerprint"]) != norm(fp):
        die(
            f"fingerprint mismatch: the Console registered"
            f" {vals['fingerprint']}, but the key on this machine is {fp}."
            " Every API call would fail with NotAuthenticated. Delete the key"
            " entry in the Console and re-add it with 'Paste public key' using"
            " the key shown in the oci-profile window."
        )
    print("✓ fingerprint matches the key on this machine")

    # Write the profile the user selected (OCI_CLI_PROFILE), not always DEFAULT,
    # so the config and the validation below use the same identity.
    profile = os.environ.get("OCI_CLI_PROFILE") or "DEFAULT"
    lines = [f"[{profile}]"]
    lines += [f"{k}={vals[k]}" for k in SNIPPET_KEYS]
    lines.append(f"key_file={KEY}")
    CONFIG.write_text("\n".join(lines) + "\n")
    os.chmod(CONFIG, 0o600)
    # Loud on purpose, and flushed before the check runs: when this script is
    # run in the background, its own stdout is block-buffered while the check
    # subprocess writes straight to the same file, so an unflushed line here
    # used to appear BELOW the check's failure and read as if the config was
    # never written.
    bar = "=" * 70
    print()
    print(bar)
    print(f"✓ CONFIG WRITTEN: {CONFIG} (0600, profile [{profile}])")
    print(bar)
    print(flush=True)

    here = Path(__file__).resolve().parent
    check = here / "check-oci-profile.sh"
    if check.exists():
        verify_profile(check)
    print("▸ next: sh scripts/check-oci-profile.sh")


def run_check(check):
    """Run check-oci-profile.sh, returning (rc, output). Output is captured and
    echoed by the caller rather than inherited, so it can never interleave
    ahead of this script's own buffered stdout."""
    env = dict(os.environ)
    env["PATH"] = f"{Path.home() / 'bin'}:{env.get('PATH', '')}"
    r = subprocess.run(["sh", str(check)], env=env, capture_output=True, text=True)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def verify_profile(check):
    """Run check-oci-profile.sh, tolerating the propagation window in which
    Oracle's identity service answers NotAuthenticated for a key registered
    moments ago - it typically starts accepting it within a minute or two.
    NotAuthenticated is retried; every other failure is echoed and fails
    immediately, preserving the check's own exit code."""
    shown_failure = False
    for attempt in range(1, AUTH_POLL_ATTEMPTS + 1):
        rc, out = run_check(check)
        if rc == 0:
            print(out, end="", flush=True)
            return
        if "NotAuthenticated" not in out:
            print(out, end="", flush=True)
            sys.exit(rc)
        if not shown_failure:  # the full error once, so the cause is on record
            print(out, end="")
            shown_failure = True
        if attempt < AUTH_POLL_ATTEMPTS:
            print(
                f"▸ the Console registered this key moments ago; OCI can take a"
                f" minute or two to accept it. Retrying in {AUTH_POLL_INTERVAL}s"
                f" (attempt {attempt + 1}/{AUTH_POLL_ATTEMPTS})...",
                flush=True,
            )
            time.sleep(AUTH_POLL_INTERVAL)
    print(
        f"✗ profile-setup: still NotAuthenticated after {AUTH_POLL_ATTEMPTS}"
        f" attempts (~{(AUTH_POLL_ATTEMPTS - 1) * AUTH_POLL_INTERVAL}s) - the"
        f" config is complete and the key is on disk; Oracle just has not"
        f" accepted the registration yet. Re-run 'sh {check}' in a few"
        f" minutes; nothing done so far is lost.",
        file=sys.stderr,
        flush=True,
    )
    sys.exit(1)


if __name__ == "__main__":
    main()
