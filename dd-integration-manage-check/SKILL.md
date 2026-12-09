---
name: dd-integration-manage-check
description: Checks that the user can set up Datadog integrations before an integration skill changes anything. It makes sure the user has a Datadog account and credentials (through dd-account-setup, skipped when a Pup sign-in or DD_ACCESS_TOKEN already works), then checks that the user has the permissions the skill needs, Integrations Manage (manage_integrations) and Integrations Read (integrations_read) or a cloud's configuration permissions for AWS, Azure, GCP or OCI, through Pup or the DD_API_KEY and DD_APP_KEY pair. Stops with a short next step when either is missing. Use when a skill is about to create or change a Datadog integration account, before any setup step. Not for creating Datadog keys on their own (use dd-account-setup).
metadata:
  version: "1.0.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,integration,permissions,rbac,integrations-manage
  alwaysApply: "false"
  tools: pup,python3
---

# Datadog Integrations Manage check

**Estimated time:** < 1 minute (plus dd-account-setup when it runs)

`scripts/check_permission.py` (relative to this file) is the only implementation of these checks. Do not
reproduce its API calls. It prints one JSON object, never prints a secret and never prompts.

The calling skill passes its own flags: `--needs-keys` when it writes with `DD_API_KEY` and `DD_APP_KEY`,
`--provider <cloud>` when it configures a cloud integration, `--scope` for each extra OAuth scope it needs,
and the `--site`, `--org`, `--pup` and `--env-file` it uses. Use the same ones in every step below.

A passing check is recorded in the working directory, so a later skill asking for the same site, org,
credentials and no more than the same permissions and scopes returns at once without calling Datadog. Run it
at the start of every skill anyway: the recorded check is what makes the repeat free.

## Phase 0: Preflight

- **Pup** v2 or later on `PATH` (`pup --version`), except with `--needs-keys`, which does not use Pup. With
  no Pup and no `--pup`, the script checks the user's `DD_API_KEY` and `DD_APP_KEY` pair instead and reports
  `pup: pup_missing` or `pup: pup_outdated` alongside the result. With no keys either, it stops with that
  reason.
- **Python 3** on `PATH` (`command -v python3`; on Windows, `Get-Command python`). If it is missing, ask the
  user to install it and stop.

## Step 1: Account

- With `--needs-keys`: always run the **dd-account-setup** skill.
- Otherwise run `python3 scripts/check_permission.py --account-status [--site SITE] [--org SESSION] [--pup PATH]`.
  `account_setup: skip` (a `DD_ACCESS_TOKEN`, a valid stored Pup sign-in, or, when Pup cannot answer, a key
  pair the user already saved) → go to step 2. `run` → run the **dd-account-setup** skill.
- On a Government site (`ddog-gov.com`, `us2.ddog-gov.com`), which dd-account-setup does not cover, skip it
  and use the keys the user saved in `.env`. Never ask for key values in chat.
- If dd-account-setup fails, show its message and stop.

## Step 2: Permission

```bash
python3 scripts/check_permission.py [--needs-keys] [--provider aws|azure|gcp|oci|integrations ...] [--scope SCOPE ...] [--site SITE] [--org SESSION] [--pup PATH] [--env-file PATH] [--marker-file PATH] [--no-cache]
```

- **Permission sets:** without `--provider`, it requires Integrations Manage and Integrations Read
  (`integrations`). Each `--provider <cloud>` requires that cloud's Configuration Read, Configurations Manage
  and Configuration Edit instead (for example `aws_configuration_read`, `aws_configurations_manage`,
  `aws_configuration_edit`). Repeat `--provider` to check several sets at once; add `--provider integrations`
  to keep the default set too. The OCI set is assumed from the other clouds' pattern, because the OCI API
  reference lists no permissions.
- **OAuth scopes:** a stored Pup sign-in must also carry the `integrations_read` and `manage_integrations`
  scopes when the `integrations` set is checked. Cloud sets are checked for key-based writers
  (`--needs-keys`), so their scopes are not required. Add `--scope <name>` (repeatable) for every other scope
  the calling skill's own Pup calls need, for example `--scope agent_install_write` for a skill that installs
  the Agent, or the key scopes a skill that mints credentials uses. Scopes apply to a stored sign-in only: a
  `DD_ACCESS_TOKEN` or a key pair carries its own.
- **Caching:** the check is recorded in `.dd-integration-manage-check.json` in the working directory for ten
  minutes. `--marker-file PATH` moves it, `--no-cache` ignores it. Add the file to `.gitignore`. A record is
  bound to the credentials that passed (as a digest, never a value), so changing or removing a token or key
  pair re-checks. A run that asks for more than the recorded one re-checks, and a failed check drops every
  record for those credentials, so a revoked permission is never waved through by an earlier pass.

- **Default (Pup):** uses the credentials Pup would use, from the shell environment only:
  `DD_ACCESS_TOKEN`, then a stored `pup auth login` session, then `DD_API_KEY` and `DD_APP_KEY`. Run it in
  the same shell the calling skill runs Pup from. `--site` sets `DD_SITE`, `--org` selects a named
  `pup auth login --org` session, and `--pup` (a path to a file named `pup`, `pup.exe` or `pup.cmd`) replaces a shadowing `pup`
  on `PATH`. It reads an env file only when `--env-file` is given.
- **`--needs-keys`:** makes read-only HTTPS requests with only `DD_API_KEY` and `DD_APP_KEY`, and checks
  the application key owner. It ignores `DD_ACCESS_TOKEN`, Pup sessions, `--org` and `--pup`, and does
  not follow redirects. Missing values are filled from `.env.local`, then `.env` (or `--env-file`);
  shell values take precedence. The site defaults to `datadoghq.com`.

## Step 3: Result

- `status: ok` (exit 0): give the calling skill the `marker` line verbatim, for example
  `dd-integration-manage-check passed: site=datadoghq.com org=default keys=no cred=session perms=integrations scopes=none`.
  A later skill on the same site, Pup org and keys value, whose own sets are listed in `perms` and whose own
  scopes are listed in `scopes`, can skip its own Integrations Manage check with it.
- `cached: true` with `status: ok`: the same check already passed in this working directory. Treat it exactly
  like a fresh pass.
- Any other result: show the user the `message` as is, then **stop**. Do not continue the calling skill,
  retry with other credentials, or work around a missing permission.

| `reason` (exit) | Meaning |
|---|---|
| `not_signed_in` (2) | No Datadog credentials. The message says to run dd-account-setup or `pup auth login`. |
| `auth_failed` (2) | The stored Pup sign-in expired (run `pup auth refresh`), or Datadog rejected the credentials. |
| `permission_missing` (3) | The user lacks a permission in the checked sets (`missing_permissions` lists them; the message names them). Only a Datadog admin can grant them ([permissions](https://docs.datadoghq.com/account_management/rbac/permissions/#integrations)). |
| `oauth_scope_missing` (4) | The stored `pup auth login` session lacks a scope the setup needs (`missing_scopes` lists them). Ask before running the login command in the message, which names every scope the sign-in needs. |
| `pup_missing`, `pup_outdated` (5) | No usable Pup and no key pair to fall back on. Ask before installing or upgrading Pup ([github.com/DataDog/pup](https://github.com/DataDog/pup)). |
| `pup_invalid` (5) | `--pup` does not point to a file named `pup`, `pup.exe` or `pup.cmd`. Fix the path. |
| `permission_unverified`, `check_failed` (6) | The permissions could not be read, or Datadog's answer was malformed. Relay the message. |

## Known limit

The default mode checks Pup's identity; `--needs-keys` checks the application key owner. Use the one that
matches the calling skill's writes. A calling skill still handles a `403` from its own writes, including
restrictions on a scoped application key.

A stored Pup sign-in leaves nothing in the environment, so a recorded pass cannot tell one apart from
another (`cred=session`). Signing in as a different user inside the ten-minute window can therefore reuse
the earlier pass; `--no-cache` forces a fresh check.
