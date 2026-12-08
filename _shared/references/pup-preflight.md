# Pup preflight

Run this before any setup step. Every check below is a hard gate: if one
fails, stop and tell the user, rather than continuing with a workaround.

## Datadog for Government is not supported

**Datadog for Government is not supported.** If `pup auth status` reports a
`ddog-gov.com` site, stop and tell the user to set up the integration from the
Datadog app instead. The script refuses Government sites too.

## Pup is installed and authenticated

**Pup.** Installed and authenticated. The setup flow performs its Datadog
requests through `pup api`, which owns authentication selection, OAuth
refresh, site, and organization selection:

```bash
pup auth status
```

- `authenticated: true` → use the reported `site`. The organization in the
  response is where the account will be registered. If it may not be the
  intended one, run `pup auth login` and have the user select the organization
  in the browser flow; do not ask them to type an organization name or an org
  UUID.
- `pup` is missing → ask before installing it:
  `brew tap datadog-labs/pack && brew install datadog-labs/pack/pup` (macOS or
  Linux with Homebrew),
  `curl -fsSL https://raw.githubusercontent.com/DataDog/pup/main/install.sh | sh`,
  or `npm install -g @datadog/pup` (Windows or anywhere with npm); see
  https://github.com/DataDog/pup. Then run `pup auth login`.
- `authenticated: false` → **do not declare the user unauthenticated yet.** Pup
  reports the session for the site in `DD_SITE` (default `datadoghq.com`), so a
  user logged into another site (EU `datadoghq.eu`, or staging `datad0g.com`)
  shows as unauthenticated under the default. Ask which site they authenticated
  for, then re-run with `DD_SITE=<site>`. Never guess a site. Still `false` →
  ask before running `DD_SITE=<site> pup auth login` (it needs a browser), and
  do not ask the user to create or export Datadog API or application keys.

## Pup is version 2 or newer

**Pup version.** The setup scripts use Pup v2 CLI flags (such as
`--no-envelope`); Pup 1.x fails with an opaque `pup_request_failed`. Check:

```bash
pup --version
```

A major version of 2 or later is required. If it is older, ask before
upgrading. When the environment allows it, upgrade with the official
installer or npm as above. Some workspaces block piping a remote script to a
shell (`curl | sh`), and `/usr/local/bin` may not be user-writable; there,
install from the release archive in a fresh empty directory instead (replace
`2.4.3` and the platform suffix with the latest release):

```bash
VERSION=2.4.3
curl -fsSLO "https://github.com/DataDog/pup/releases/download/v${VERSION}/pup_${VERSION}_Linux_x86_64.tar.gz" &&
curl -fsSLO "https://github.com/DataDog/pup/releases/download/v${VERSION}/pup_${VERSION}_checksums.txt" &&
grep "pup_${VERSION}_Linux_x86_64.tar.gz$" "pup_${VERSION}_checksums.txt" | sha256sum -c - &&
tar -xzf "pup_${VERSION}_Linux_x86_64.tar.gz" &&
sudo install -m 0755 ./pup /usr/local/bin/pup &&
pup auth login
```

## Python 3 is on PATH

**Python.** The flow runs a Python setup script, so confirm `python3` is on
`PATH` before starting:

```bash
command -v python3 || echo "MISSING python3"
```

On Windows, in PowerShell (no output means Python is missing):

```powershell
Get-Command python -ErrorAction SilentlyContinue
```

If Python 3 is not found, ask the user to install it and stop.

## Confirm the logged-in Datadog org

Before gathering anything else, ask whether to set up the integration for the
Datadog org the user is currently logged in to. Read the org's name from the
same pup session and site this run uses with `pup api /api/v2/current_user`
(the `name` of the `orgs` entry under `included`; the site is the one `pup auth
status` reported). Then ask once with the host's native selector:

> Do you want to set up this integration for the Datadog org **<org name>** on
> **<site>**?

- **Yes** → continue.
- **No** → stop. Have the user sign pup into the right org (see the pup step
  above), then ask again. Never continue on an org the user did not confirm.
