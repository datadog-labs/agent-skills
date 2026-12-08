# Setup type: Serverless Framework — `serverless-plugin-datadog`

Plugin-specific steps only. For code changes required by the function runtime (Go, Ruby), use the runtime file under `../runtimes/`.

The plugin adds the Datadog Lambda library and extension layers, redirects the handler, and configures the functions to send metrics, traces, and logs to Datadog.

## 1. Install the plugin

Install it with the project's package manager so it's persisted in `package.json` (the deploy reads plugins from there):

```sh
serverless plugin install --name serverless-plugin-datadog
```

If the project uses a non-npm package manager, or `serverless plugin install` isn't available, add it as a dev dependency with the project's manager instead (`yarn add -D`, `pnpm add -D`, `bun add -d`) and add it to `plugins:` by hand.

Make sure `serverless-plugin-datadog` appears under `plugins:` in `serverless.yml`.

If the project already has `serverless-plugin-datadog`, don't change its version in `package.json`, even when asked to bring the setup up to date: the plugin bundles current layer versions, so removing a pinned layer (below) is what updates the extension, and a plugin upgrade (especially a new major version) can change deploy behavior the user didn't ask to change. If a newer plugin release exists, say so in the report and let the user decide.

## 2. Configure `custom.datadog`

```yaml
custom:
  datadog:
    site: <DATADOG_SITE>
    apiKey: <DATADOG_API_KEY>
```

- `site` — from `../common/credentials.md`.
- `apiKey` — from `../common/credentials.md`: `apiKey: ${env:DD_API_KEY}` unless the project already keeps the key elsewhere. Use `apiKeySecretArn` only if the project already references a Datadog API key secret ARN. Never introduce a new secret, or a `<DATADOG_API_KEY_SECRET_ARN>` placeholder, for a project that has none, even when its IAM role is managed outside the project. Never both.
- **With `apiKeySecretArn`, grant the functions access to the secret.** The plugin doesn't: its docs say to add `secretsmanager:GetSecretValue` to the execution role yourself. Without it, the deploy succeeds but the extension can't read the key, so no telemetry arrives and nothing fails visibly. First check whether the project already grants it, in `provider.iam.role.statements` or in any custom `role:` the functions use. If not, add a statement to the role the instrumented functions use, merging with existing statements:

  ```yaml
  provider:
    iam:
      role:
        statements:
          - Effect: Allow
            Action: secretsmanager:GetSecretValue
            Resource: <DATADOG_API_KEY_SECRET_ARN>
  ```

  If the secret uses a customer-managed KMS key, also allow `kms:Decrypt` on that key.
- Do **not** set layer versions (`datadogLambdaExtension`, `datadogLambdaLayerNode`, etc.) — the plugin bundles the latest versions. If the project already pins one, update it to the latest using `../common/layer-versions.md`.

Do not add other `custom.datadog` options unless they already exist, except `exclude` when the user asked to instrument only some functions. The plugin instruments **every** function in the service by default, so in that case add every function key outside the requested scope to `custom.datadog.exclude` (merging with any existing list) so the plugin leaves those functions untouched:

```yaml
custom:
  datadog:
    exclude:
      - <function-key-not-requested>
```

## 3. Add the usage tag

Add the tag under `provider.tags` so it applies to every function in the service. Merge into the existing map if there is one:

```yaml
provider:
  tags:
    dd_sls_skill: "true"
```

If the user asked to instrument only some functions, put it under each of those functions' `tags:` instead (and exclude the rest, as in step 2).

## 4. Validate

Validate without printing the resolved configuration: `serverless print` resolves `${env:…}` / `${ssm:…}` references, so its full output contains the real API key. Run `serverless print > /dev/null` (errors still go to stderr and set the exit status), then confirm the plugin is wired with `serverless print --path plugins` and the site with `serverless print --path custom.datadog.site`. Never print `custom.datadog` as a whole or `custom.datadog.apiKey`. If it needs AWS credentials or env vars that aren't available, say so and skip — do not run `deploy` or `package` against a real account.
