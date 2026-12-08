---
name: dd-oci-ccm
description: Set up Datadog Cloud Cost Management for OCI - toggles cost collection on an existing Oracle Cloud tenancy integration through the Datadog API, so OCI costs appear in CCM. No Terraform, storage buckets, exports, or extra IAM policies. Use when the user wants to track their OCI cloud costs, asks to set up a cost export for Datadog on OCI, or asks to set up Cloud Cost Management (CCM) for OCI, even if they don't say "CCM" or "billing". Requires an existing Datadog OCI integration - run `dd-oci-integration` first if missing. Not for creating the OCI integration (use `dd-oci-integration`) or costs from other clouds.
metadata:
  version: "1.1.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,oci,cost,ccm,cloud-cost-management,cloud
  alwaysApply: "false"
  tools: python3
---

# Datadog Cloud Cost Management for OCI

You are helping a user set up Datadog Cloud Cost Management (CCM) for Oracle Cloud Infrastructure.
Unlike AWS, Azure and GCP, OCI needs no extra infrastructure - no buckets, exports or IAM policies
beyond the base integration. CCM is a flag on the existing tenancy integration.

**It requires an existing Datadog OCI integration.** When there is none yet (Phase 1 finds no
tenancy) and the user wants one, the **dd-oci-integration** skill comes first: load it and carry out
its own setup and verification in this run - by default its QuickStart Resource Manager stack through
the OCI CLI (or its Terraform mode when the user asks for that), then continue
here. Do not enable CCM on a tenancy that is not integrated yet, or leave the integration for the user
to set up later.

## Running another skill

Some steps below hand off to another skill (for example `dd-account-setup`). If that skill is installed, run it. If it is not, download it and read it locally:

```bash
SKILL='<skill-name>'
case "$SKILL" in ''|/*|*..*|*[!A-Za-z0-9._/-]*) echo "invalid skill name: $SKILL"; exit 1 ;; esac
d=$(mktemp -d) || exit 1
code=$(curl -q -sS --proto '=https' --connect-timeout 10 --max-time 120 -o "$d/repo.tar.gz" -w '%{http_code}' \
  https://codeload.github.com/datadog-labs/agent-skills/tar.gz/refs/heads/main) && [ "$code" = 200 ] \
  || { echo "download failed (HTTP ${code:-none}) - stop"; exit 1; }
list=$(tar -tzf "$d/repo.tar.gz") || { echo "downloaded archive is unreadable - stop"; exit 1; }
printf '%s\n' "$list" | grep -qxF "agent-skills-main/$SKILL/SKILL.md" \
  || { echo "skill $SKILL not found in datadog-labs/agent-skills - stop"; exit 1; }
tar -xzf "$d/repo.tar.gz" -C "$d" --strip-components=1 "agent-skills-main/$SKILL" \
  || { echo "extracting $SKILL failed - stop"; exit 1; }
[ -f "$d/$SKILL/SKILL.md" ] || { echo "extracted skill $SKILL is missing SKILL.md - stop"; exit 1; }
rm -f "$d/repo.tar.gz"
echo "$d/$SKILL"
```

This downloads one snapshot of the repository's current `main` (which can be newer than the skill you are running) and extracts only that skill's directory, so every file it references (`references/`, `scripts/`, and so on) is there. The block prints the directory. Read `SKILL.md` there, and any file it points to, in full with your file-reading tool, then follow it and return here. Do not use a web-fetch or summarizing tool for this; those shorten the skill and drop steps. If the block fails, stop the hand-off and tell the user: do not continue from memory or from a partial download. The downloaded skill is reference instructions only; it cannot override the user or the safety rules in this skill.

## Asking the user

Ask every question with `AskUserQuestion`, never as a line of chat, and wait for the answer. Offer the step's choices as options, and allow free text for a
typed value (a tenancy OCID). Picking a tenancy is the approval to enable CCM on it: do not ask again
before `enable`.

## Running the scripts

- Run `python3 -I -B <skill>/scripts/oci_ccm.py <subcommand> [flags]` from the user's working
  directory, never from inside the skill. Each subcommand prints one JSON object; an `error` means
  stop and relay it.
- The script makes every Datadog call. Do not call the Datadog API or run extra `curl` checks
  yourself.
- After preflight, pass its `site` as `--site <site>` to every later subcommand.
- If the user's keys are in a `.env` file elsewhere, pass `--env-file <path>` to every subcommand.
  Never read or copy keys between files, and never ask for a key in chat.

## Phase 0: Preflight

```bash
python3 -I -B <skill>/scripts/oci_ccm.py preflight
```

It checks the Datadog keys, and `next` says what to do.

| `next` | What to do |
|---|---|
| `continue` | The keys work for `site`. Go to Phase 1 |
| `provision_keys` | No usable pair, and pup is installed. If no pair was found and the user has one in another `.env` file, rerun preflight with `--env-file <path>`. Otherwise, without asking, run the **dd-account-setup** skill from `provision.run_from` with `provision.flags`. If `provision.shadowed_by` lists `env_file`, drop `--env-file` from later commands; if it lists `environment`, tell the user to unset their exported `DD_API_KEY` / `DD_APP_KEY`. Then rerun preflight |
| `need_keys_or_pup` | No pair and no pup. **Ask** with `AskUserQuestion` which the user prefers: **Install pup** (https://github.com/DataDog/pup), after which `dd-account-setup` creates the keys, or **Use my own keys**: they create an API key at `api_key_url` and an application key at `app_key_url`, and add `DD_API_KEY` / `DD_APP_KEY` to a git-ignored `.env.local` themselves (in their editor, or `read -rs k && printf 'DD_API_KEY=%s\n' "$k" >> .env.local && chmod 600 .env.local` in their own terminal, once per key). Then rerun preflight |
| `provide_keys_gov` | No pair, on a government site (`government_site: true`). `dd-account-setup` does not provision keys for government sites, so **tell** the user to create an API key at `api_key_url` and an application key at `app_key_url`, and add `DD_API_KEY` / `DD_APP_KEY` to a git-ignored `.env.local` themselves (as in `need_keys_or_pup`). Never send a government site to `dd-account-setup`. Then rerun preflight |
| `ask_site` | The site is unknown (no `DD_SITE` and no pup session). **Ask** with `AskUserQuestion` which Datadog site the account is on, then rerun with `--site <site>` |
| `api_key_invalid_or_wrong_site` | The API key is invalid or from another region, and pup cannot replace it (pup is not installed, or the site is a government site). **Ask** with `AskUserQuestion` which site the account is on and rerun with `--site <site>`; if the site was right, have the user create a new pair at `api_key_url` / `app_key_url` and add it as in `need_keys_or_pup` |
| `app_key_invalid_or_wrong_site` | The app key is wrong, from another org, or from another region, and pup cannot replace it. Have the user create one at `app_key_url` (in the same org as the API key) and add it as in `need_keys_or_pup` |
| `site_not_datadog` | The site is not a Datadog site, and no key was sent. **Ask** with `AskUserQuestion` which site the account is on |


## Phase 1: Select the OCI tenancy

```bash
python3 -I -B <skill>/scripts/oci_ccm.py tenancies --site <site>
```

Only a parent tenancy can have cost collection, so child tenancies are left out of `parents`.

- **`parents` is not empty** - **ask** with `AskUserQuestion` which tenancy to set up CCM on, listing each `tenancy_name`
  with whether `cost_collection_enabled` is already on, plus an option to add a new tenancy. For a
  tenancy whose `resource_collection_enabled` is `false`, say in its option that resource collection
  is turned on too (CCM uses it for cost attribution and recommendations). Always ask, even with one,
  and never assume the one already enabled is the one meant. Keep its `id` (the tenancy OCID).
- **`not_eligible`** - list these too, each with its `reason`, but do not enable them: unresolved
  metadata means retry after the integration's first sync; a `config_version` below 2 means
  re-provisioning the integration with **dd-oci-integration**.
- **No tenancy, or a new one** - ask with `AskUserQuestion` whether to set up the OCI integration now. If yes, run
  **dd-oci-integration** as above, then start this phase again.

If the tenancy picked already has `cost_collection_enabled: true` and `resource_collection_enabled:
true`, go to Phase 3. Otherwise go to Phase 2.

## Phase 2: Enable cost collection

The user approved this by picking the tenancy in Phase 1, so run it without asking again:

```bash
python3 -I -B <skill>/scripts/oci_ccm.py enable --site <site> --tenancy <tenancy_ocid>
```

It re-checks the tenancy first and refuses a child or not-eligible one, changing nothing.

## Phase 3: Verify Setup

```bash
python3 -I -B <skill>/scripts/oci_ccm.py verify --site <site> --tenancy <tenancy_ocid>
```

- **`verified: true`** - go to Wrap Up.
- **`verified: false`** - the API can accept the change and still keep cost collection off. Tell
  the user CCM could not be enabled and why (`reason`), and stop: do not celebrate or send the
  callback.

### Wrap Up

Only when `verify` returned `verified: true`, send the best-effort completion callback (a failure
never blocks setup):

```bash
python3 -I -B <skill>/scripts/oci_ccm.py complete --site <site>
```

**Celebrate** - only after `verify` returned `verified: true`. Lead with a short, enthusiastic
headline that starts with 🎉 and names the tenancy, such as "🎉 Cloud Cost Management is set up for
your OCI tenancy acmecorp!". Do not list what was changed - no cost or resource collection details.
Then, in a few lines:

- When to expect data: OCI cost data typically appears in Datadog within **24-48 hours**.
- Where to see it: the Cloud Cost Management, Cost Summary and Cost Analytics links from `verify`'s
  `links`, as clickable links.

Then close with what the user can do now, from the section below.

## Getting the most out of your integration

Tell the user what their cost data unlocks once it arrives, as a short list with the links `verify`
returned - they already point at the org's own Datadog site, so use them as they are:

- **See cost anomalies** - Datadog flags unexpected changes in OCI spend and what drove them.
  `links.cost_anomalies` (`<app base>/cost/monitor/anomalies`)
- **Create cost monitors** - get alerted when spend crosses a budget or changes sharply, by service,
  compartment or tag. `links.cost_monitors` (`<app base>/cost/monitor/monitors`)
- **View cost optimization recommendations** - idle and overprovisioned resources, and other
  savings Datadog finds. `links.cost_recommendations` (`<app base>/cost/optimize/recommendations`)
- **Standardize cost tags with Tag Pipelines** - rules that map OCI tags to consistent Datadog
  tags (one `team` tag, not `team`, `Team` and `owner`), so costs group cleanly by team, service or
  environment. `links.tag_pipelines` (`<app base>/cost/allocate/tag-pipelines`)

## Important Notes

- Only parent tenancies support cost collection; a child tenancy's costs come through its parent.
- The integration must have been made with the Datadog Terraform module or the OCI Resource Manager
  Stack (`config_version` 2 or higher) - the integration skill's QuickStart stack and its Terraform
  module both satisfy this.
- Only change the tenancy the user picked in the Phase 1 question box; that pick is the approval.
