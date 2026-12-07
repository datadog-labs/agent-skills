# Setup type: Custom — Datadog layers on the function definition

Tool-agnostic steps only. For layer names, the handler change, and code changes, use the runtime file under `../runtimes/`.

This matches the docs' Custom setup type. Use it only when:
- the user chose it for a tool that isn't a documented setup type (see SKILL.md Phase 1a), or
- you're auditing an existing hand-wired setup.

You add the Datadog layers, environment variables, and handler change directly to each function definition, in whatever syntax the project's tool uses. Don't add tool-specific Datadog integrations beyond what's described here.

## 1. Add the layers

Resolve the latest versions with `../common/layer-versions.md`. Every function gets the extension layer, plus its runtime's library layer if the runtime file lists one.

```
arn:<partition>:lambda:<region>:<account>:layer:<layer-name>:<version>
```

- `<partition>` / `<account>`: `aws` / `464622532012` in commercial regions; `aws-us-gov` / `002406178527` in GovCloud.
- `<region>`: the function's region. If the project deploys to more than one region, use the tool's region expression instead of a hard-coded value.
- `<layer-name>`:
  - extension: `Datadog-Extension` for x86_64, `Datadog-Extension-ARM` for arm64
  - library: from the runtime file

Append the Datadog layers to any existing layers list. Don't replace it.

## 2. Change the handler

Follow the runtime file's "Handler (Custom setup type)" section.

If the tool builds or bundles from the handler path, so redirecting it would break the build, use the runtime file's in-code wrapper instead. In that case, don't set `DD_LAMBDA_HANDLER`.

## 3. Set environment variables

Merge these into the function's existing environment variables, along with any variables the runtime file adds (for example `DD_LAMBDA_HANDLER`, `AWS_LAMBDA_EXEC_WRAPPER`, `DD_TRACE_ENABLED`):

| Variable | Value |
|---|---|
| `DD_SITE` | the site, from `../common/credentials.md` |
| `DD_API_KEY` | the API key source, from `../common/credentials.md` (or `DD_API_KEY_SECRET_ARN` if the project already uses a secret; never both) |

If you set `DD_API_KEY_SECRET_ARN`: When using a secret ARN, make sure each instrumented function's execution role allows `secretsmanager:GetSecretValue` on that secret, plus `kms:Decrypt` on its KMS key if the secret uses a customer-managed key. Merge these into the role's existing permissions. Without them the extension can't read the key and sends nothing. The Custom setup has no Datadog component to grant them for you.

## 4. Add the usage tag

Add `dd_sls_skill` = `true` to the function's tags, merging into any existing tags.

## 5. Validate

Run the tool's own non-deploying validation (for example a synth, `validate`, `preview` with no apply, or the project's type check), plus any runtime validation the runtime file lists. If there's no way to validate without deploying, say so. Never deploy.
