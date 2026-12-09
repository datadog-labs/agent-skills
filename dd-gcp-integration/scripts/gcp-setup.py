#!/usr/bin/env python3
"""gcp-setup.py — establish usable Google credentials for the Datadog GCP integration.

The decision tree lives HERE, not in the agent — zero agent questions:
  1. Application-default credentials that verify — GOOGLE_APPLICATION_CREDENTIALS pointing
     at a key file, or gcloud's ADC from a previous `gcloud auth application-default login` —
     are used as-is. The token is minted with the `google-auth` package when installed, else
     via `gcloud auth application-default print-access-token`; minting itself refreshes the
     credential, so an expired or revoked one fails here instead of inside Terraform.
  2. Otherwise → `gcloud auth application-default login --no-launch-browser` (bounded by
     --timeout, default 180s). gcloud prints a URL: the user opens it in any browser that can
     reach this machine's localhost, signs in, and the credentials land in gcloud's ADC file —
     which is what Terraform's google provider and scripts/discover.py read.

     How the code entry works depends on stdin:
       - a TTY (human terminal): gcloud runs in the foreground and the user types the
         verification code straight into its prompt.
       - no TTY (an agent shell): gcloud cannot read the code — it dies on EOF. The script
         then starts the sign-in DETACHED, with gcloud's stdin on a FIFO, prints the URL, and
         exits 6. The verification code is fed back later with `--submit-code`, which writes
         it to the waiting gcloud and finishes the verification. The FIFO write end is held
         by a `sleep` bounded by --timeout: past it gcloud sees EOF and the sign-in expires.
       - no TTY on Windows: print an interactive-terminal sign-in command and a setup
         continuation retaining --project; the POSIX detached flow is not used.

  There is no service-account-key creation path: minting a key file is worse for security than
  delegated ADC, and the integration itself needs none. gcloud CLI credentials
  (`gcloud auth login`) do not work for Terraform and are the goal only of --cli mode.

Usage: gcp-setup.py [--project HOST_PROJECT_ID] [--timeout SECONDS]
                     [--submit-code VERIFICATION_CODE] [--cli]
  --project      expected host project; verified against the Cloud Resource Manager API after
                 the credential resolves (exit 7 if the project is missing or inaccessible)
  --timeout      seconds to bound the browser sign-in (default 180)
  --submit-code  feed gcloud's verification code to a sign-in this script started detached
                 (no-TTY mode) and finish the setup
  --cli          sign in the gcloud CLI itself (`gcloud auth login`) - the credential store
                 the quickstart pyz shells out under - instead of application-default
                 credentials; the same detached browser flow, URL opened automatically

Exit codes: 0 ok · 2 no credentials obtainable · 5 gcloud missing (install recipe printed) ·
            6 sign-in unfinished: still waiting for the code (--submit-code), timed out, or
            failed mid-exchange — the printed output says which ·
            7 project mismatch or inaccessible
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

# Cloud Resource Manager v1: project lookup verifies both the credential and the project id.
PROJECTS_URL = "https://cloudresourcemanager.googleapis.com/v1/projects"
REQUEST_TIMEOUT = 30  # seconds for each HTTP request
GCLOUD_TIMEOUT = 30  # seconds for each token-minting gcloud call
GCP_PROJECT_ID_RE = r"[a-z][a-z0-9-]{4,28}[a-z0-9]"

# gcloud install recipe — Google's apt repository. The documented tarball URLs have gone stale
# before (across old and new naming, every architecture) and the docs install pages are
# JS-rendered, so the apt *Packages* index is the machine-readable source of truth for versions
# and artifacts. Printed verbatim when gcloud is missing.
INSTALL_RECIPE = """\
gcloud is required for browser sign-in when no application-default credentials exist.
Install it via Google's apt repository (do not scrape the docs install pages or probe the
tarball URLs - both have gone stale before):

  arch=$(dpkg --print-architecture)
  ver=$(curl -sS "https://packages.cloud.google.com/apt/dists/cloud-sdk/main/binary-${arch}/Packages" \\
    | grep '^Version:' | sort -V | tail -1 | cut -d' ' -f2-)
  curl -sS "https://packages.cloud.google.com/apt/doc/apt-key.gpg" | sudo gpg --dearmor --yes -o /usr/share/keyrings/cloud.google.gpg
  echo "deb [signed-by=/usr/share/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main" | sudo tee /etc/apt/sources.list.d/google-cloud-sdk.list
  sudo apt-get update -qq && sudo apt-get install -y "google-cloud-cli=${ver}"

Pin a known-good literal version in place of ${ver} when reproducibility matters more than
freshness. Without sudo, the same Packages index lists the exact .deb Filename: for a direct
download; on non-Debian systems use the official install docs for that platform."""

try:  # google-auth is the preferred ADC reader; gcloud is the fallback.
    import google.auth as _google_auth
    from google.auth.transport.requests import Request as _GoogleRequest
except ImportError:  # google-auth or its Requests transport is missing
    _google_auth = None
    _GoogleRequest = None


def log(msg: str) -> None:
    print(f"▸ {msg}")


def ok(msg: str) -> None:
    print(f"✓ {msg}")


def fail(msg: str) -> None:
    print(f"✗ {msg}")


def usage() -> str:
    return __doc__


def _die(msg: str, code: int = 2) -> None:
    fail(msg)
    sys.exit(code)


def _google_auth_token() -> str:
    """Return an access token from ADC via google-auth, or "" when it cannot."""
    if _google_auth is None:
        return ""
    try:
        credentials, _project = _google_auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform.read-only"]
        )
        if not credentials.valid or not credentials.token:
            credentials.refresh(_GoogleRequest())
        return credentials.token or ""
    except Exception:
        # Any ADC problem (no ADC file, unreadable key, unreachable metadata server,
        # expired-and-revoked refresh token) falls through to the gcloud fallback.
        return ""


def _gcloud_adc_token() -> str:
    """Return an ADC access token minted by gcloud, or "" when it cannot.

    print-access-token refreshes the credential, so an expired/revoked one fails here.
    """
    try:
        proc = subprocess.run(
            ["gcloud", "auth", "application-default", "print-access-token"],
            capture_output=True, text=True, timeout=GCLOUD_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def resolve_token() -> tuple[str, str]:
    """Return (token, source) from ADC, trying google-auth first and gcloud last.

    The token never becomes an argument of any command and is never printed.
    """
    token = _google_auth_token()
    if token:
        return token, "adc via google-auth"
    token = _gcloud_adc_token()
    if token:
        return token, "adc via gcloud"
    return "", ""


def _http_status(url: str, token: str, method: str = "GET") -> tuple[int, str]:
    """Perform one authenticated request; return (http_status, body).

    The bearer token goes into a header built in this process, so it never reaches
    a command line or a log.
    """
    request = urllib.request.Request(url, method=method)
    request.add_header("Authorization", "Bearer " + token)
    request.add_header("Accept", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace") if exc.fp else ""
        return exc.code, detail
    except urllib.error.URLError as exc:
        return 0, str(exc.reason)


def _verify(token: str, source: str, project: str) -> dict:
    """Confirm the credential authenticates (and the project is accessible, when given).

    401 from Google means the token itself is bad. 403 means the token works but the
    credential lacks permission — fatal only for an explicit --project check: a
    credential that cannot list every org project can still be the right one for the
    projects the user picked, so the unscoped check only warns.
    """
    url = f"{PROJECTS_URL}/{project}" if project else f"{PROJECTS_URL}?filter=lifecycleState:ACTIVE"
    status, body = _http_status(url, token)
    if status == 401:
        _die("the credential minted a token Google rejects (HTTP 401) — sign in again", 2)
    if status == 403 and project:
        _die(
            f"HTTP 403 reading project {project} — the credential authenticates but lacks "
            f"permission for it. Grant it roles/resourcemanager.projectViewer (or use a "
            f"credential that has it) and re-run.",
            7,
        )
    if status == 404:
        _die(f"project {project} does not exist (or is not visible to this credential)", 7)
    if status == 403:
        # Unscoped listing denied: the token authenticates, so continue — discovery and
        # Terraform surface the same restriction with better context if it matters.
        log("credential authenticates but cannot list all projects (HTTP 403) — "
            "discovery may return partial results")
    elif status != 200:
        _die(f"unexpected HTTP {status} from Cloud Resource Manager: {body[:300]}", 2)

    project_number = ""
    if project:
        try:
            project_number = str(json.loads(body).get("projectNumber", ""))
        except ValueError:
            pass  # the status check already passed; a missing field is not fatal
    return {"project": project, "project_number": project_number, "auth": "adc", "source": source}


def _gcloud_present() -> bool:
    return shutil.which("gcloud") is not None


def _run_login(timeout: int, project: str = "", mode: str = "adc") -> str:
    """Start gcloud sign-in; return "ok", "timeout", "pending", or "manual".

    With a TTY on stdin, gcloud runs in the foreground and the user types the verification
    code into its prompt — "ok" or "timeout". Without one (an agent shell), gcloud cannot
    read the code and would die on EOF, so the sign-in is started detached on a FIFO and
    "pending" is returned: the code arrives later via --submit-code.
    """
    if mode == "cli":
        log("no signed-in gcloud CLI account — browser sign-in via 'gcloud auth login --no-launch-browser'")
    else:
        log("no application-default credentials — browser sign-in via "
            "'gcloud auth application-default login --no-launch-browser'")
    if not sys.stdin.isatty():
        if platform.system() == "Windows":
            return "manual"  # Windows has neither POSIX FIFOs nor pass_fds.
        return _start_detached_login(timeout, project, mode)
    # No capture: gcloud's URL must reach the user's terminal while the process waits
    # for the verification code. TimeoutExpired kills and reaps gcloud.
    try:
        proc = subprocess.run(
            _login_command(mode),
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError as exc:
        fail(f"could not run gcloud: {exc}")
        sys.exit(2)
    return "ok" if proc.returncode == 0 else "timeout"


# --- detached sign-in (no TTY on stdin) -------------------------------------
# State lives in one per-user directory under TMPDIR: login.fifo (gcloud's stdin),
# login.pid (the gcloud process), login.log (its output), login.json (the host project).


def _login_state_dir(mode: str = "adc") -> pathlib.Path:
    return pathlib.Path(tempfile.gettempdir()) / f"dd-gcp-{mode}-{os.getuid()}"


def _login_command(mode: str) -> list[str]:
    """The gcloud sign-in whose credential store the mode targets: gcloud's ADC file for the
    google provider and discover.py ("adc"), or the CLI credential store the quickstart pyz
    shells out under ("cli" - the pyz runs every gcloud command through it)."""
    if mode == "cli":
        return ["gcloud", "auth", "login", "--no-launch-browser"]
    return ["gcloud", "auth", "application-default", "login", "--no-launch-browser"]


def _validate_login_state(state: pathlib.Path, create: bool = False) -> bool:
    """Require a private, user-owned directory before touching sign-in files."""
    try:
        if create:
            state.mkdir(mode=0o700, exist_ok=True)
        info = state.lstat()  # Do not follow an attacker-provided directory symlink.
    except FileNotFoundError:
        return False
    except OSError as exc:
        _die(f"cannot access pending sign-in directory {state}: {exc}")
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077):
        _die(f"unsafe pending sign-in directory {state} — it must be a real directory "
             "owned by the current user with permissions 0700; choose a private TMPDIR")
    return True


def _pending_project(state: pathlib.Path, project: str) -> str:
    """Recover the original host project and reject a conflicting continuation."""
    _validate_login_state(state)
    try:
        saved = json.loads((state / "login.json").read_text())["project"]
    except FileNotFoundError:
        return project  # Compatibility with sign-ins started before project persistence.
    except (OSError, ValueError, KeyError, TypeError):
        _die("cannot read the pending sign-in's host project — let it expire and re-run")
    if not isinstance(saved, str) or (saved and not re.fullmatch(GCP_PROJECT_ID_RE, saved)):
        _die("invalid host project in pending sign-in state — let it expire and re-run")
    if saved and project and saved != project:
        _die(f"pending sign-in is for project {saved}, not {project}; "
             "finish that sign-in first", 7)
    return saved or project


def _login_pending(state: pathlib.Path) -> bool:
    """True when a detached sign-in's gcloud process is still alive."""
    if not _validate_login_state(state):
        return False
    try:
        pid = int((state / "login.pid").read_text().strip())
    except (OSError, ValueError):
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _clear_login_state(state: pathlib.Path) -> None:
    """Remove a detached sign-in's state files; cleanup is best-effort."""
    if not _validate_login_state(state):
        return
    for name in ("login.fifo", "login.pid", "login.log", "login.json"):
        path = state / name
        try:
            path.unlink()
        except FileNotFoundError:
            pass  # nothing left to clean from a previous run
        except OSError as exc:
            # A stale file we cannot remove must not abort credential setup, but
            # it should be visible so the leftover state can be investigated.
            log(f"could not remove {path}: {exc}")


def _open_url(url: str) -> str:
    """Best-effort, OS-agnostic browser launch. Returns the opener used, or "" on failure.

    'open' on macOS, os.startfile on Windows, 'xdg-open' everywhere else. A successful
    spawn is NOT proof a browser appeared — a headless xdg-open exits 0 having done
    nothing — so callers always print the URL alongside this.
    """
    system = platform.system()
    if system == "Darwin":
        cmd = ["open", url]
    elif system == "Windows":
        startfile = getattr(os, "startfile", None)  # exists only on Windows
        if startfile is None:
            return ""
        try:
            startfile(url)
        except OSError:
            return ""
        return "os.startfile"
    else:
        cmd = ["xdg-open", url]
    try:
        subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return ""
    return cmd[0]


def _start_detached_login(timeout: int, project: str = "", mode: str = "adc") -> str:
    """Start gcloud's sign-in detached, with its stdin on a FIFO; return "pending"."""
    state = _login_state_dir(mode)
    _validate_login_state(state, create=True)
    if _login_pending(state):
        _pending_project(state, project)
        ok("a sign-in from a previous run is still waiting — submit its code with "
           "--submit-code, or let it expire and re-run")
        return "pending"
    _clear_login_state(state)
    (state / "login.json").write_text(json.dumps({"project": project}))
    fifo = state / "login.fifo"
    os.mkfifo(fifo, 0o600)

    # Open the read end first and nonblocking (an O_RDONLY open succeeds without a writer),
    # then restore blocking mode so gcloud's code prompt blocks instead of returning EAGAIN.
    # The write end is opened nonblocking because the read end already exists; it is given to
    # a `sleep` that holds it open for --timeout seconds — when the sleep exits, gcloud sees
    # EOF on stdin and the sign-in expires.
    read_fd = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    try:
        os.set_blocking(read_fd, True)
        write_fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
    except OSError:
        os.close(read_fd)
        fail(f"could not set up the sign-in FIFO in {state}")
        sys.exit(2)
    try:
        log_file = (state / "login.log").open("w")
    except OSError as exc:
        os.close(read_fd)
        os.close(write_fd)
        fail(f"could not write {state / 'login.log'}: {exc}")
        sys.exit(2)
    try:
        subprocess.Popen(
            ["sleep", str(timeout)],
            stdin=subprocess.DEVNULL, stdout=write_fd, stderr=subprocess.DEVNULL,
            pass_fds=(write_fd,), start_new_session=True,
        )
        gcloud = subprocess.Popen(
            _login_command(mode),
            stdin=read_fd, stdout=log_file, stderr=subprocess.STDOUT,
            pass_fds=(read_fd,), start_new_session=True,
        )
    except OSError as exc:
        log_file.close()
        os.close(read_fd)
        os.close(write_fd)
        fail(f"could not run gcloud: {exc}")
        sys.exit(2)
    log_file.close()
    os.close(read_fd)
    os.close(write_fd)
    (state / "login.pid").write_text(f"{gcloud.pid}\n")

    # gcloud prints the URL as soon as it starts; wait briefly for it so the caller does not
    # have to dig through the log. Non-blocking, O_NONBLOCK-free reads of a regular file.
    url = ""
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            text = (state / "login.log").read_text(errors="replace")
        except OSError:
            text = ""
        match = re.search(r"https://\S+", text)
        if match:
            url = match.group(0)
            break
        if gcloud.poll() is not None:  # died before printing (e.g. broken install)
            break
        time.sleep(0.5)

    ok("sign-in started and waiting for the verification code (non-interactive session)")
    if url:
        opener = _open_url(url)
        hint = f" (tried to open it with {opener})" if opener else ""
        print(f"Open this URL and sign in{hint}, then submit the code it shows:\n  {url}")
    else:
        print(f"Find the sign-in URL in {state / 'login.log'}")
    project_arg = f" --project {project}" if project else ""
    print(f"Then run: gcp-setup.py{project_arg} --submit-code <the verification code from the browser>")
    print(f"The sign-in expires in {timeout} seconds (--timeout to change it).")
    return "pending"


def _gcloud_cli_token() -> str:
    """The signed-in gcloud CLI account's access token, or "" when there is none. The pyz
    shells out to gcloud under this credential store, so it - not ADC - is what "cli" mode
    resolves and verifies."""
    try:
        proc = subprocess.run(
            ["gcloud", "auth", "print-access-token"],
            capture_output=True, text=True, timeout=GCLOUD_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _mode_token(mode: str) -> tuple[str, str]:
    if mode == "cli":
        token = _gcloud_cli_token()
        return token, ("gcloud cli" if token else "")
    return resolve_token()


def _submit_code(code: str, project: str, wait_seconds: int = 90, mode: str = "adc") -> int:
    """Feed the verification code to a waiting detached sign-in and finish the setup."""
    if platform.system() == "Windows":
        return _manual_login(project)
    state = _login_state_dir(mode)
    if not _login_pending(state):
        fail("no pending gcloud sign-in — run gcp-setup.py first (it prints the sign-in URL)")
        return 6
    project = _pending_project(state, project)
    fifo = state / "login.fifo"

    # O_WRONLY on a FIFO without a reader raises ENXIO; open nonblocking with retries so a
    # gcloud that dies between the pending check and the write is reported, not hung on.
    fd = None
    for _ in range(50):
        try:
            fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
            break
        except OSError:
            if not _login_pending(state):
                fail("the waiting gcloud sign-in exited before the code was submitted — "
                     "re-run gcp-setup.py for a fresh URL")
                return 6
            time.sleep(0.1)
    if fd is None:
        fail("could not reach the waiting gcloud sign-in — re-run gcp-setup.py")
        return 6
    try:
        os.write(fd, (code.strip() + "\n").encode())
    finally:
        os.close(fd)

    # gcloud exchanges the code and writes the credential; poll until a token resolves.
    token, source = "", ""
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        token, source = _mode_token(mode)
        if token:
            break
        if not _login_pending(state):
            # gcloud exited: give the credential it may have just written one final read,
            # then stop waiting — a dead gcloud will never produce a token.
            time.sleep(1)
            token, source = _mode_token(mode)
            break
        time.sleep(1)

    if not token:
        try:
            tail = (state / "login.log").read_text(errors="replace").strip().splitlines()
        except OSError:
            tail = []
        _clear_login_state(state)
        fail("the code was submitted but no credential resolved within "
             f"{wait_seconds} seconds — gcloud's last output:")
        for line in tail[-10:]:
            print(f"  {line}")
        print("Re-run gcp-setup.py for a fresh sign-in URL.")
        return 6
    _clear_login_state(state)
    return _finish(token, source, project)


def _manual_login(project: str) -> int:
    """Provide an interactive Windows handoff without invoking POSIX facilities."""
    print("Open an interactive PowerShell or Command Prompt on this machine and run:")
    print("  gcloud auth application-default login --no-launch-browser")
    print("Complete sign-in there, then re-run setup:")
    project_arg = f" --project {project}" if project else ""
    print(f"  python3 scripts/gcp-setup.py{project_arg}")
    return 6


def _finish(token: str, source: str, project: str) -> int:
    """Verify the resolved credential and print the ready card; 0 on success."""
    result = _verify(token, source, project)
    ok(f"Google credentials ready ({result['source']})"
       + (f" — project {result['project']}" if result["project"] else ""))
    print(json.dumps(result))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gcp-setup.py", description="Establish Google credentials for the Datadog GCP integration.")
    parser.add_argument("--project", help="expected host project id, verified after the credential resolves")
    parser.add_argument("--timeout", type=int, default=180, help="seconds to bound browser sign-in (default 180)")
    parser.add_argument("--submit-code", dest="submit_code", metavar="CODE",
                        help="feed gcloud's verification code to a detached sign-in and finish")
    parser.add_argument("--cli", action="store_true",
                        help="sign in the gcloud CLI itself (gcloud auth login) - the credential "
                             "the quickstart pyz runs under - instead of application-default "
                             "credentials")
    args = parser.parse_args(argv)
    mode = "cli" if args.cli else "adc"

    if args.project and not re.fullmatch(GCP_PROJECT_ID_RE, args.project):
        _die(f"--project must be a GCP project id (got {args.project!r})", 2)

    if args.submit_code:
        return _submit_code(args.submit_code, args.project or "", mode=mode)

    token, source = _mode_token(mode)
    if token:
        return _finish(token, source, args.project or "")

    if not _gcloud_present():
        print(INSTALL_RECIPE)
        _die("gcloud is not installed and no application-default credentials exist", 5)

    outcome = _run_login(args.timeout, args.project or "", mode)
    if outcome == "pending":
        return 6  # the detached path printed what to do next (--submit-code)
    if outcome == "manual":
        return _manual_login(args.project or "")

    if outcome != "ok":
        fail(f"'{' '.join(_login_command(mode))}' did not finish within {args.timeout} seconds")
        print("Sign in via the URL gcloud printed — in a browser that can reach this machine's")
        print("localhost (use SSH port forwarding, e.g. ssh -L, when the browser runs elsewhere).")
        print("Then re-run this script. The browser session cookie makes the retry land without")
        print("another prompt.")
        return 6

    token, source = _mode_token(mode)
    if not token:
        _die("sign-in completed but no credential resolves — run "
             f"'{' '.join(_login_command(mode))}' manually and inspect its output", 2)
    return _finish(token, source, args.project or "")


if __name__ == "__main__":
    sys.exit(main())
