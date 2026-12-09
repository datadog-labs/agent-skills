# Datadog site and API key

Used by every reference file in this skill. Resolve both values before editing anything.

## Datadog site

Look for the site in this order and use the first one found:

1. A site the user stated in the request ("we're on EU", a pasted Datadog URL). This takes priority over the sources below, but is still verified like any other.
2. A site already configured in the project (`datadog_site` on a Datadog Terraform module, `DD_SITE` / `DATADOG_SITE` in app settings, container env, Bicep or ARM parameters, env files, or CI config).
3. The `DD_SITE` or `DATADOG_SITE` environment variable in the current shell.
4. `pup auth status`, if `pup` is installed and authenticated.
5. Ask the user. Point them to the full, current list of sites at https://docs.datadoghq.com/getting_started/site/. The site is the domain they use to reach Datadog, with any leading `app.` removed.

Don't validate the site against a hard-coded list; Datadog adds sites over time. Normalize it (lowercase it, and drop any `https://`, leading `app.`, and trailing `/`).

**Turning a region name into a site.** Users often name the region ("US1", "EU", "US5") rather than the site. Convert it with this rule; don't guess:
- **US1** is `datadoghq.com`. It has **no** region prefix: `us1.datadoghq.com` is not a Datadog site.
- **EU** or **EU1** is `datadoghq.eu`.
- **Any other region name** (US3, US5, AP1, AP2, UK1, …) is the lowercase name followed by `.datadoghq.com`, for example US5 → `us5.datadoghq.com`.
- **Government** sites use `ddog-gov.com`. Ask rather than guess which one.

A site derived this way still goes through the verification below.

**Verify the site before you use it anywhere, including before writing it into any config.** The site isn't just a label: the collector (sidecar, extension, or compatibility layer) sends the API key to the configured site, and the validation call below sends it too. A mistyped or hostile site (for example `datadoghq.co`) would receive the key. This applies whether the site came from the user, the project, or the shell.

A site passes only if both are true:
1. **It's on one of Datadog's own domains:** exactly `datadoghq.com`, `datadoghq.eu`, or `ddog-gov.com`, or a single regional label in front of one of them (`us5.datadoghq.com`, `us2.ddog-gov.com`), but not `app.`, `api.`, `docs.`, or `www.`, which are hosts on a site rather than sites. This is what keeps other hostnames that appear on the docs page (`github.com`, analytics and CDN domains) from passing. It also rejects anything that isn't a plain lowercase hostname, so regex characters in the input (like `|` in `attacker.example/?x=|datadoghq.com`) can't match.
2. **It's listed on the docs' site page** as an exact hostname. Fetch it without credentials. This catches regional prefixes that don't exist, like `us1.datadoghq.com` or `us9.datadoghq.com`.

```bash
if [[ ! "$DD_SITE" =~ ^([a-z0-9][a-z0-9-]*\.)?(datadoghq\.com|datadoghq\.eu|ddog-gov\.com)$ ||
      "$DD_SITE" =~ ^(app|api|docs|www)\. ]]; then
  echo "site NOT verified: not a Datadog site domain"
elif ! page=$(curl -fsSL --compressed --max-time 20 https://docs.datadoghq.com/getting_started/site/); then
  echo "site list UNAVAILABLE: could not fetch the docs page"
elif printf '%s' "$page" | grep -E "(^|[^a-zA-Z0-9.-])$(printf '%s' "$DD_SITE" | sed 's/\./\\./g')([^a-zA-Z0-9.-]|$)" > /dev/null; then
  echo "site verified"
else
  echo "site NOT verified: not listed on the docs page"
fi
```

- **`site verified`:** use it.
- **`site NOT verified`** (either reason): don't write it into any file and don't send the key. Tell the user it isn't a documented Datadog site, suggest the closest documented one if there's an obvious typo, and ask them to confirm. Until they do, either make no edits or use the placeholder `<DATADOG_SITE>`. On the Terraform module path the placeholder fails the module's `datadog_site` validation, so say the change isn't deployable until the site is confirmed (or use a required variable with no default instead). Never substitute a different site and carry on as if they'd confirmed it.
- **`site list UNAVAILABLE`** (no network, or you can't run the command at all): accept the site if it passes check 1 alone, except that **`us1.datadoghq.com` is never valid** (US1 is `datadoghq.com`), and a site you derived from a region name must match the conversion rule above exactly. Tell the user it wasn't checked against the live list, and recommend they confirm it once they can reach the docs. Treat anything else as failing.

Only after the site is verified, and only if an API key is available in the shell, check that the key and site match ([Validate API key](https://docs.datadoghq.com/api/latest/authentication/#validate-api-key)):

```bash
printf 'DD-API-KEY: %s\n' "$DD_API_KEY" \
  | curl -sS --max-time 20 -o /dev/null -w "validate: HTTP %{http_code}\n" \
      -H @- "https://api.${DD_SITE}/api/v1/validate"
```

| Result | Meaning | What to do |
|---|---|---|
| `200` | The key is valid for this site | Continue |
| `403` | The key is invalid, or belongs to a different site | Ask the user which site the key belongs to, fix the site, and re-check |
| connection error | The site is listed but unreachable from here (network or proxy) | Tell the user and continue with the site as given |

If no key is available locally (the common case, since the key usually lives in a secret store), skip the check and use the site as given.

**Where the site goes matters on the Terraform path.** Both Datadog modules' `datadog_site` defaults to `datadoghq.com`, and the App Service docs' Terraform example leaves it out. For any other site you must set it; otherwise the key is sent to US1, rejected, and nothing arrives. The modules also validate it against a fixed list (`datadoghq.com`, `datadoghq.eu`, `us3.datadoghq.com`, `us5.datadoghq.com`, `ap1.datadoghq.com`, `ap2.datadoghq.com`, `uk1.datadoghq.com`, `ddog-gov.com`, `us2.ddog-gov.com`); a verified site that isn't on it fails `terraform plan`, so tell the user instead of using the module.

**App URL.** Derive it from the site; don't look it up in a table:
- If the site is a bare domain with no regional prefix (e.g. `datadoghq.com`, `datadoghq.eu`, `ddog-gov.com`), the app URL is `https://app.<site>`.
- Otherwise (a regional prefix like `us3.`, `us5.`, `ap1.`), the app URL is `https://<site>` itself.

The Datadog API key settings page is `<app URL>/organization-settings/api-keys`.

## API key

Every collector reads the key from `DD_API_KEY`: an **app setting** on App Service and Functions (the Linux sidecar reads the app's settings by name), and a **container environment variable** on Container Apps, where it should come from a Container Apps **secret**. Prefer a secret source wherever the setup allows it.

Choose in this order:

1. **Reuse what the project already has.** If the project already provides a Datadog API key (a Terraform variable, a Bicep `@secure()` parameter, a Container Apps secret, a Key Vault reference in an app setting, a CI secret), wire Datadog to that same source.
2. **Otherwise, use the normal secret mechanism for the setup:**

   | Setup | API key source |
   |---|---|
   | Datadog Terraform module (either) | a `sensitive = true` input variable passed to `datadog_api_key`. The module takes a string; the Container Apps module stores it as the Container App secret `dd-api-key` itself |
   | Terraform, Function App (`app_settings`) | `DD_API_KEY = var.datadog_api_key`, from a `sensitive = true` variable |
   | Bicep / ARM | a `@secure()` parameter (`"type": "securestring"` in ARM), supplied at deploy time, never with a value in a committed `.bicepparam` or parameters file |
   | Bicep / ARM / Custom, Container Apps | a Container Apps secret (`secrets: [{ name: 'dd-api-key', value: datadogApiKey }]` under `configuration`) referenced with `secretRef: 'dd-api-key'` on the sidecar's (or, in-container, the app's) `DD_API_KEY`. The docs' Bicep example puts the key in a plain `value`; the module and the CLI both use the secret, so use the secret |
   | Datadog CLI | the `DD_API_KEY` environment variable in the CI job, from the CI system's secret store |
   | No IaC (app settings the user sets) | the user sets `DD_API_KEY` themselves (portal, or a Key Vault reference); give them the setting name, never a command with the value in it |

3. If the project has no such mechanism, use the literal placeholder `<DATADOG_API_KEY>` and record that you did, so you can tell the user in the report.

**Key Vault references** (`@Microsoft.KeyVault(SecretUri=…)` or `@Microsoft.KeyVault(VaultName=…;SecretName=…)` as an app setting's value) are standard App Service and Functions behavior, but Datadog's docs don't show them. App Service resolves them with the app's managed identity and passes app settings to every container, including the Linux sidecar. Use one only if the project already uses Key Vault references for its other app settings, or the user says the Datadog key is in that Key Vault. With a Datadog Terraform module, pass the reference string as `datadog_api_key` (the module sets it as `DD_API_KEY`) instead of adding a variable (don't declare a `datadog_api_key` variable at all: an unset required variable makes every `terraform apply` fail), for example `datadog_api_key = "@Microsoft.KeyVault(SecretUri=${data.azurerm_key_vault.<name>.vault_uri}secrets/<secret>/)"`. The app's managed identity needs read access to the secret (`Key Vault Secrets User`, or an access policy with `get`): point the existing role assignment or access policy at `module.<name>.identity[0].principal_id`. Tell the user to confirm the sidecar gets the resolved value (`DD_LOG_LEVEL=debug` on a test slot shows an invalid-key error otherwise).

**Never write a real API key value into a file that is committed to git** (Terraform, `*.tfvars`, Bicep, `.bicepparam`, ARM parameter files, Dockerfiles, CI config, a committed `local.settings.json`). Never put `DD_API_KEY` in a Dockerfile `ENV` or `ARG`; it ends up in the image. Do not print a key value in your output or report.

**If the user pastes a key into the conversation,** treat it as exposed and never repeat it. Don't write it to any file, and don't echo it back anywhere: not in your messages, not in code blocks or commands (for example `gh secret set DD_API_KEY --body <key>` or `az functionapp config appsettings set --settings DD_API_KEY=<key>`), and not in your report. Refer to it as "the key you shared", masked if you need to identify it (first and last 4 characters at most). Tell the user to store it themselves in the secret source you wired Datadog to, using a command that prompts for or reads the value (for example `gh secret set DD_API_KEY` with no `--body`, or `az keyvault secret set --vault-name <vault> --name datadog-api-key --file <file>` from a file they delete afterwards). Recommend rotating it, since it was shared in plain text.

If the user doesn't have an API key yet, they can create one at the API key settings page above.
