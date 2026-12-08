<!-- GENERATED FROM _shared/references/pup-preflight.md - DO NOT EDIT HERE. Edit the shared copy and run `python3 _shared/sync.py`. -->

# Pup preflight

Run this before any setup step. Where a check offers a remedy, ask before
applying it; where it does not, stop and tell the user rather than continuing
with a workaround.

## Datadog for Government is not supported

If `pup auth status` reports a `ddog-gov.com` site, stop and tell the user to
set up the integration from the Datadog app instead. The skill's setup script
refuses Government sites too.

## Pup is installed and authenticated

Installed and authenticated. The setup flow performs its Datadog requests
through `pup api`, which owns authentication selection, OAuth refresh, site,
and organization selection, and it validates Pup itself before touching
anything:

```bash
pup auth status
```

- `authenticated: true` → use the reported `site`. The organization in the
  response is where the account will be registered. If it may not be the
  intended one, have the user run `DD_SITE=<site> pup auth login` and pick the
  organization in the browser flow; do not ask them to type an organization
  name or an org UUID.
- `pup` is missing → ask before installing it:
  `brew tap datadog-labs/pack && brew install datadog-labs/pack/pup` (macOS or
  Linux with Homebrew),
  `curl -fsSL https://raw.githubusercontent.com/DataDog/pup/main/install.sh | sh`,
  or `npm install -g @datadog/pup` (Windows or anywhere with npm); see
  https://github.com/DataDog/pup. Then have the user run
  `DD_SITE=<site> pup auth login`.
- `authenticated: false` → **do not declare the user unauthenticated yet.** Pup
  reports the session for the site in `DD_SITE` (default `datadoghq.com`), so a
  user logged into another site (EU `datadoghq.eu`, or staging `datad0g.com`)
  shows as unauthenticated under the default. Ask which site they authenticated
  for, then re-run with `DD_SITE=<site>`. Never guess a site. Still `false` →
  **stop** and ask the user to run `DD_SITE=<site> pup auth login` themselves
  (it needs a browser). Do not run the login on their behalf, and do not ask
  them to create or export Datadog API or application keys.

## Pup is version 2 or newer

Some setup scripts use Pup v2 CLI flags (such as `--no-envelope`), and Pup 1.x
fails against them with an opaque `pup_request_failed`. Check:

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
sudo install -m 0755 ./pup /usr/local/bin/pup
```

Then have the user run `DD_SITE=<site> pup auth login` themselves; do not run
the login on their behalf.

## Python 3.9 or later is on PATH

The flow runs a Python setup script that needs Python 3.9 or later, so confirm
it before starting:

```bash
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || echo "NEED python3 >= 3.9"
```

On Windows, in PowerShell:

```powershell
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
  "NEED python 3.9 or later"
} else {
  python -c "import sys; sys.exit(sys.version_info < (3, 9))"
  if ($LASTEXITCODE -ne 0) { "NEED python 3.9 or later" }
}
```

If Python 3.9 or later is not found, ask the user to install it and stop.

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
