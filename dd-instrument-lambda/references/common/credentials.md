# Datadog site and API key

Used by every Lambda reference file. Resolve both values before editing anything.

## Datadog site

Look for the site in this order and use the first one found:

1. A site the user stated in the request ("we're on EU", a pasted Datadog URL). This takes priority over the sources below, but is still verified like any other.
2. A site already configured in the project (`site:` under `custom.datadog`, `DD_SITE` / `DATADOG_SITE` in IaC, env files, or CI config).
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

**Verify the site before you use it anywhere, including before writing it into any config.** The site isn't just a label: the Datadog Lambda extension sends the API key to the configured site on every invocation, and the validation call below sends it too. A mistyped or hostile site (for example `datadoghq.co`) would receive the key. This applies whether the site came from the user, the project, or the shell.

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
- **`site NOT verified`** (either reason): don't write it into any file and don't send the key. Tell the user it isn't a documented Datadog site, suggest the closest documented one if there's an obvious typo, and ask them to confirm. Until they do, either make no edits or use the placeholder `<DATADOG_SITE>`. Never substitute a different site and carry on as if they'd confirmed it.
- **`site list UNAVAILABLE`** (no network, or you can't run the command at all): accept the site if it passes check 1 alone, except that **`us1.datadoghq.com` is never valid** (US1 is `datadoghq.com`), and a site you derived from a region name must match the conversion rule above exactly. Tell the user it wasn't checked against the live list, and recommend they confirm it once they can reach the docs. Treat anything else as failing.

Only after the site is verified, and only if an API key is available in the shell, check that the key and site match ([Validate API key](https://docs.datadoghq.com/api/latest/authentication/validate-api-key)):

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

**App URL.** Derive it from the site; don't look it up in a table:
- If the site is a bare domain with no regional prefix (e.g. `datadoghq.com`, `datadoghq.eu`, `ddog-gov.com`), the app URL is `https://app.<site>`.
- Otherwise (a regional prefix like `us3.`, `us5.`, `ap1.`), the app URL is `https://<site>` itself.

The Datadog API key settings page is `<app URL>/organization-settings/api-keys`.

## API key

Every Datadog component accepts the key either directly (`apiKey` / `DD_API_KEY`) or as an AWS Secrets Manager secret ARN (`apiKeySecretArn` / `DD_API_KEY_SECRET_ARN`).

Choose in this order:

1. **Reuse what the project already has.** If the project already references a Datadog API key — a Secrets Manager ARN, an SSM parameter, a CI secret, a Terraform variable, a `${env:...}` / `${ssm:...}` reference — wire the component to that same source. Keep the ARN form if that's what's already there.
2. **Otherwise, use the API key directly** (`apiKey` / `DD_API_KEY`) — not a secret ARN — and source it from wherever the project already keeps secrets:
   - Serverless Framework: `${env:DD_API_KEY}` or `${ssm:...}`
   - SAM: a `NoEcho` template parameter, passed at deploy time
   - CDK: `process.env.DD_API_KEY` / `os.environ["DD_API_KEY"]`
   - Terraform: a `sensitive = true` input variable
   - datadog-ci: the `DATADOG_API_KEY` environment variable (a CI secret in pipelines)
3. If the project has no such mechanism, use the literal placeholder `<DATADOG_API_KEY>` and record that you did, so you can tell the user in the report.

**Recommend a secret when you used a plain key (2 or 3).** A key passed as `apiKey` / `DD_API_KEY` is readable in the function's environment configuration by anyone who can view it, and with Terraform or CDK it can also end up in state or the synthesized template. Keep the plain key as the default, but in the report recommend storing it in AWS Secrets Manager instead, with the steps for this project:
1. Create the secret, reading the key from a file or prompt rather than the command line, for example `aws secretsmanager create-secret --name datadog/api-key --secret-string file://<file>` (then delete the file). Don't run it yourself.
2. Point the component at it instead of the plain key, never both: `apiKeySecretArn` (Serverless Framework, SAM), `DD_API_KEY_SECRET_ARN` (Terraform, SST, custom, `DATADOG_API_KEY_SECRET_ARN` for datadog-ci), or on CDK `apiKeySecret` (an `ISecret`, for example `Secret.fromSecretNameV2(this, "DatadogApiKey", "datadog/api-key")`) or `apiKeySecretArn`.
3. Grant each function's execution role `secretsmanager:GetSecretValue` on the secret (plus `kms:Decrypt` for a customer-managed KMS key), as the setup-type file describes for an existing secret; on CDK, pass the stack to `addLambdaFunctions` so the construct grants it.

Make that change only if the user asks for it.

**Never write a real API key value into a file that is committed to git** (IaC, `serverless.yml`, templates, CI config). Do not print a key value in your output or report.

**If the user pastes a key into the conversation,** treat it as exposed and never repeat it. Don't write it to any file, and don't echo it back anywhere: not in your messages, not in code blocks or commands (for example `gh secret set DD_API_KEY --body <key>`), and not in your report. Refer to it as "the key you shared", masked if you need to identify it (first and last 4 characters at most). Tell the user to store it themselves in the secret source you wired the component to, using a command that prompts for the value (for example `gh secret set DD_API_KEY` with no `--body`, or `aws ssm put-parameter --type SecureString` entered interactively). Recommend rotating it, since it was shared in plain text.

If the user doesn't have an API key yet, they can create one at the API key settings page above.
