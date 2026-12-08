# Setup type: AWS SAM — `DatadogServerless` CloudFormation macro

SAM-specific steps only. For each function's library layer parameter and code changes, use the runtime file under `../runtimes/`.

The macro transforms the SAM template at deploy time to add the Datadog layers, redirect handlers, and configure the functions to send metrics, traces, and logs to Datadog.

## 1. Make sure the macro is installed in the target account and region

The macro is a CloudFormation stack that must exist once per AWS account and region before the first deploy. Don't create it yourself; tell the user to run this with their AWS credentials if it's not already installed (they can check with `aws cloudformation describe-stacks --stack-name datadog-serverless-macro`):

```sh
aws cloudformation create-stack \
  --stack-name datadog-serverless-macro \
  --template-url https://datadog-cloudformation-template.s3.amazonaws.com/aws/serverless-macro/latest.yml \
  --capabilities CAPABILITY_AUTO_EXPAND CAPABILITY_IAM
```

## 2. Add the transform

Add `DatadogServerless` **after** `AWS::Serverless-2016-10-31` under `Transform`. If `Transform` is currently a single string, convert it to a list:

```yaml
Transform:
  - AWS::Serverless-2016-10-31
  - Name: DatadogServerless
    Parameters:
      stackName: !Ref "AWS::StackName"
      <libraryLayerParam>: <LATEST_LIBRARY_LAYER_VERSION>
      extensionLayerVersion: <LATEST_EXTENSION_LAYER_VERSION>
      site: "<DATADOG_SITE>"
      apiKey: !Ref DatadogApiKey
```

- `<libraryLayerParam>`: one line per function runtime in the template, using the runtime file's "AWS SAM" parameter. Go has none.
- Layer versions are **required** for the macro. Resolve them with `../common/layer-versions.md`.
- `site`: from `../common/credentials.md`.
- `apiKey`: from `../common/credentials.md`. If there's no existing key source, add a parameter and reference it:

  ```yaml
  Parameters:
    DatadogApiKey:
      Type: String
      NoEcho: true
  ```

  If the project already uses a Secrets Manager ARN, use `apiKeySecretArn` instead. Never set both.

  **With `apiKeySecretArn`, grant the functions access to the secret.** The macro doesn't: its docs say to add `secretsmanager:GetSecretValue` to the execution role yourself. Without it, the deploy succeeds but the extension can't read the key, so no telemetry arrives and nothing fails visibly. First check whether the template already grants it. If not, add the SAM policy template to each instrumented function's `Properties.Policies`, merging with existing entries. SAM doesn't support `Policies` under `Globals.Function`, so never put it there:

  ```yaml
  Policies:
    - AWSSecretsManagerGetSecretValuePolicy:
        SecretArn: !Ref DatadogApiKeySecretArn
  ```

  If the secret uses a customer-managed KMS key, also add `- KMSDecryptPolicy: { KeyId: <key-id> }`. A function with an explicit `Role` doesn't use `Policies`, so grant the permission on that role instead.

Don't add other macro parameters unless they already exist, except `exclude` when the user asked to instrument only some functions. The macro instruments every eligible function in the template by default, so add the logical ID of every eligible function outside the requested scope to `exclude` (a list), merging with any existing entries. Container-image functions (`PackageType: Image`) are skipped by the macro automatically and don't need to be excluded.

## 3. Add the usage tag

Add the tag **only to instrumented functions**. Use `Globals.Function.Tags` (merging into an existing map) only when every function in the template is instrumented. If any function is excluded or uses a container image, add the tag to each instrumented `AWS::Serverless::Function`'s `Properties.Tags` instead. The global form, for when every function is instrumented:

```yaml
Globals:
  Function:
    Tags:
      dd_sls_skill: "true"
```

## 4. Validate

Run `sam validate` (add `--lint` if the project already uses it) and fix any errors. If `samconfig.toml` passes parameter overrides, tell the user to add `DatadogApiKey` to them.
