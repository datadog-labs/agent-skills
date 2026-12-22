---
name: dd-azure-openai-onboarding
description: Connects an Azure OpenAI model deployment to Datadog so the user can run LLM-as-a-judge evaluations with their own Azure model in Agent Observability (LLM Observability). Use when the user wants Datadog evaluations to use Azure OpenAI, wants to add an Azure OpenAI account or LLM provider to Datadog, or asks to connect or configure the Datadog Azure OpenAI integration. Not for Azure OpenAI metrics (use dd-azure-integration), Azure costs (use dd-azure-ccm), tracing an application's LLM calls (use dd-instrument-llmo), OpenAI's own API (use dd-openai-onboarding), or changing an existing Azure OpenAI account.
metadata:
  version: "1.0.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,azure,openai,ai,integration,llm-observability,evaluations
  alwaysApply: "false"
  tools: pup,az,python3
---

# Datadog Azure OpenAI Integration

**Estimated time:** <5 minutes

This skill connects one Azure OpenAI model deployment to Datadog. Datadog then uses that model as the judge when
it runs LLM-as-a-judge evaluations in Agent Observability (also called LLM Observability).

**It collects no data.** If the user expects one of these, say so before starting and offer the right skill:

- Azure OpenAI usage, latency and token **metrics** → `dd-azure-integration`. The Azure OpenAI tile lists
  `azure.cognitiveservices_accounts.*` metrics, but the main Azure integration collects them, not this one.
- Azure **costs** → `dd-azure-ccm`.
- **Traces** of their application's Azure OpenAI calls → `dd-instrument-llmo`.

Use `scripts/setup.py` relative to this file. It owns every Azure CLI and Datadog call, the Azure sign-in, the test
request, duplicate prevention, one-shot registration and secret redaction. It registers the account through the
[Azure OpenAI Integration](https://docs.datadoghq.com/api/latest/azure-openai-integration/) API. Do not run `az`
or `pup api` yourself except where this file says to. **Never run `az cognitiveservices account keys list`**: it
prints the keys. On Windows, use `python` instead of `python3`.

Ask every question with the host's native question tool (such as `AskUserQuestion`), never as a line of chat.

## Phase 0: Preflight

**Datadog for Government is not supported.** If `pup auth status` reports a `ddog-gov.com` site, stop and tell the
user to set up the integration from the Datadog app instead. Do not suggest a commercial Datadog site or org as an
alternative, even if they have one: their LLM content may have to stay in Government. The script refuses Government
sites too.

**Python.** Confirm Python 3 is on `PATH`. If it is missing, ask the user to install it and stop.

**Pup.** Version 2 or later, signed in. Check with `pup --version` and `pup auth status`:

- Missing or older than v2 → ask before installing or upgrading it: `brew tap datadog-labs/pack && brew install
  datadog-labs/pack/pup` (Homebrew) or `npm install -g @datadog/pup` (anywhere with npm); see
  https://github.com/DataDog/pup.
- `authenticated: false` → ask before running `pup auth login`. Do not ask for Datadog API or application keys.
- Pup's session on a site other than `datadoghq.com` → set `DD_SITE` to that site.
- The user chose a named Pup session → set `DD_ORG` to its name.

Use the same `DD_SITE` and `DD_ORG` for **every** `pup` and script command from here on, including the org lookup
below. Otherwise the user could confirm one org while setup connects another.

**Confirm the Datadog org.** Read its name with `pup api /api/v2/current_user` (the `name` of the `orgs` entry
under `included`), then ask once:

> Do you want to set up this integration for the Datadog org **<org name>** on **<site>**?

On **No**, stop: have the user sign pup in to the right org, then ask again.

### Azure account setup

The script reads the key through the user's own Azure CLI session, so nobody has to copy or paste it. Check the
CLI and the session together. This opens nothing:

```bash
python3 -I -B <SKILL_DIR>/scripts/setup.py --sign-in
```

- **`signed_in`** → continue. Mention which Azure user it found.
- **`azure_cli_missing`** → the Azure CLI is not installed. Ask **May I install the Azure CLI?** with the options
  `Install the Azure CLI` and `Stop without installing`. On approval, run `details.install.command`, then run
  `--sign-in` again. If there is no `command`, give the user the `details.install.docs` page, wait until they have
  installed it, then run `--sign-in` again. If they decline, point them to the
  [Azure OpenAI tile](https://app.datadoghq.com/integrations/azure-openai) (on their Datadog site), where they can
  enter the key themselves.
- **`azure_login_required`** → ask for approval once:
  - **Title:** `Approve Azure sign-in in your browser`
  - **Question:** *May I open the Azure sign-in page in your browser? It signs in the Azure CLI on this machine,
    with your own Azure account. I use that session to find your Azure OpenAI deployments.*
  - **Options:** `Approve and open the Azure sign-in` / `Cancel without signing in`

  On approval, run this with a command timeout of at least 5 minutes:

  ```bash
  python3 -I -B <SKILL_DIR>/scripts/setup.py --sign-in --browser-approved
  ```

  With no browser on this machine (SSH, a container), add `--device-code` and run it **in the background**: read
  its output for the address and code, give both to the user, and wait up to 10 minutes. If the user works in
  another Azure tenant, add `--tenant <TENANT_ID>`.
- **`azure_login_timeout`** or **`azure_login_failed`** → offer to try again, or to use `--device-code`.

## Workflow

1. **Find the deployments**, read-only:

   ```bash
   python3 -I -B <SKILL_DIR>/scripts/setup.py --discover
   ```

   It looks in one subscription: the Azure CLI's current one. **Offer the user's other subscriptions** whenever this
   one has no deployment to offer in step 2, or not the one they want. That includes a subscription with resources but
   no usable model:
   - Say what was found here and why it cannot be used, then ask which subscription to look in, with up to four others
     from `subscriptions_with_resources` (most resources first; the tool adds Other). Rerun with `--subscription <ID>`.
   - If that list is `null`, Azure could not be searched: ask for the subscription ID.
   - Stop only when no other subscription is left to try.

   A resource with `deployments_error` could not be read, so its deployments are unknown. Say that, not that it has none.

2. **Ask which deployment Datadog should use.** Offer only deployments with `usable: true`, `connected: false` and
   no `problem` on their resource. Label each `<deployment> (<model>) on <resource>`. Datadog recommends a
   GPT-4o mini class model for evaluations, so list small models first.
   - If the one the user wants is already `connected`, say so and go to
     [Getting the Most Out of Your Integration](#getting-the-most-out-of-your-integration).
   - If nothing can be offered, offer the other subscriptions as in step 1. If there are none left, explain why from
     each resource's `problem` ([Results and recovery](#results-and-recovery)) or because no OpenAI chat model is
     deployed, and stop.

3. **Ask for approval** once:
   - **Title:** `Approve Azure OpenAI integration setup`
   - **Question:**

     > May I connect **<deployment>** (<model>) on **<resource>** to the Datadog org **<org name>**? It will:
     >
     > - Read the resource's API key through your Azure CLI session.
     > - Send one small test request to the deployment, billed to your Azure account.
     > - Register the deployment in Datadog, which stores the key and uses it to run your evaluations.
     >
     > Evaluations you create later send the LLM content they check to this model, and use its tokens. The key is
     > never visible to me, and is not printed, passed as a command argument or written to a file.
   - **Options:** `Approve and connect the deployment` / `Cancel without making changes`

   If the user mentions HIPAA or health data, tell them that they are responsible for having a business associate
   agreement that covers this Azure OpenAI account.

4. **Run setup**, with a command timeout of at least 5 minutes. Killing it during registration leaves the outcome
   unknown:

   ```bash
   python3 -I -B <SKILL_DIR>/scripts/setup.py --subscription <SUBSCRIPTION_ID> \
     --resource-group "<RESOURCE_GROUP>" --resource "<RESOURCE>" --deployment "<DEPLOYMENT>"
   ```

   Take every value from the `--discover` output. The Datadog account is named
   `azure-openai-<resource>-<deployment>`; pass `--account-name` only if the user wants another name. The script
   uses Azure OpenAI API version `2024-10-21`; pass `--api-version` only if the user asks for a specific one.

5. **Act on `status`**: `complete` and `already_configured` → celebrate. `error` → see below.

If the user pastes a key into chat, do not use it or repeat it. Tell them to regenerate it in the Azure portal, on
the resource's **Keys and Endpoint** page, and wait until they have done so **before** running setup. Setup registers
the resource's current KEY 1, so regenerating that key afterwards would stop evaluations from working.

## Results and recovery

Report the script's status, warnings and reason. Unless the table says otherwise, nothing was created in Datadog.

| Result | Action |
| --- | --- |
| `complete` | The deployment passed the test request and is registered. Celebrate. |
| warning `post_reported_error_but_account_exists` | The account exists although the request reported an error. Celebrate. |
| warning `network_rules_may_block_datadog` | The resource only accepts chosen networks. The test passed from this machine, but Datadog calls from its own addresses. Tell the user to allow [Datadog's IP ranges](https://docs.datadoghq.com/api/latest/ip-ranges/) on the resource if evaluations fail. |
| `already_configured` | This deployment is already connected, and its key was not read. |
| `azure_keys_forbidden` | The user's Azure role cannot read keys. They need a role that allows it on the resource, such as **Cognitive Services User**, or someone who has one. Never assign the role yourself. |
| `azure_key_access_disabled` | The resource does not allow API keys, which Datadog needs. Ask the user to choose another resource, or to have its owner enable key access. |
| `azure_network_private` | The resource has no public access, so Datadog cannot reach it. Choose another resource. |
| `azure_endpoint_unsupported` | The resource has no custom subdomain or is in a sovereign Azure cloud. Choose another resource. |
| `azure_model_unsupported`, `azure_structured_output_unsupported` | Evaluations need an OpenAI chat model that supports [structured output](https://learn.microsoft.com/azure/ai-foundry/openai/how-to/structured-outputs). Choose another deployment. |
| `azure_deployment_not_found`, `azure_resource_not_found` | Run `--discover` again and use its values. A deployment created minutes ago may need a little longer. |
| `azure_key_rejected` | Azure refused the key it had just returned; it may have been regenerated. Rerun once. |
| `azure_test_forbidden` | Usually the resource's network rules block this machine. The user can allow it, or run setup from an allowed network. |
| `azure_test_rate_limited` | The deployment is out of quota. Wait a minute and rerun, or choose another deployment. |
| `azure_test_failed` | The deployment could not be reached or had an error. Relay the details and rerun once that is fixed. |
| `azure_login_required`, `azure_cli_missing` | Go back to [Azure account setup](#azure-account-setup). |
| `datadog_account_name_conflict` | Another deployment already uses this name. Ask for a different one and pass `--account-name`. |
| `datadog_create_failed` | Datadog refused the account. Relay the message. |
| `ambiguous_datadog_post`, `datadog_account_not_visible` | The account **may exist**, so do not rerun setup yet. After a minute, run `setup.py --list-accounts`. If the deployment is listed, it worked. If not, send the user to the integration tile to check. |
| `duplicate_datadog_accounts` | Several accounts already use this deployment. Send the user to the integration tile to clean them up. |
| `pup_not_authenticated`, `pup_authentication_failed`, `pup_scopes_missing`, `pup_cli_missing`, `pup_cli_outdated` | Fix Pup as in [Phase 0](#phase-0-preflight). |
| Any other reason | Relay the message and reason, and rerun once the cause is fixed. |

This skill does not change existing accounts. If the Azure key is regenerated later, evaluations stop working until
the user updates the key in the Azure OpenAI tile in Datadog.

## Getting the Most Out of Your Integration

Celebrate as soon as setup returns `complete`. There is no data to wait for, and the test request already proved that
the model answers.

Start with a headline such as "🎉 Datadog can now run evaluations with your Azure OpenAI deployment
**<deployment>**!". Do not list what was set up. Then suggest, with links from the script's `links`:

- **Send LLM traces first**, if their application does not yet. An evaluator checks the traces of one *application*,
  and the Evaluations page asks for its name: the `ml_app` value the app sends (`DD_LLMOBS_ML_APP`), not an Azure
  resource or deployment. An application appears in Datadog once it has sent traces. Offer `dd-instrument-llmo`.
- **Create an evaluator** on the Evaluations page (`links.evaluations`), choosing that application and this Azure
  OpenAI account as the judge. Use **Test and preview** on sample spans before publishing it.
- **Keep an eye on token use**: evaluations run on their Azure quota and bill. Sampling fewer spans lowers it.
