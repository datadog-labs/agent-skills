# Setup type: AWS CDK — `DatadogLambda` construct

CDK-specific steps only. For each function's library layer parameter and code changes, use the runtime file under `../runtimes/`.

**Two different languages matter here. Don't confuse them:**
- the **CDK app language**, which the infrastructure code is written in. It decides which construct package and syntax to use below. Only TypeScript, Python, and Go are documented.
- the **function runtime**, which the Lambda code runs on. It decides which layer version props to set. Any supported runtime works, whatever the app language (for example, a TypeScript CDK app deploying Python functions).

The construct adds the Datadog layers to the functions you pass it, redirects handlers, and configures them to send metrics, traces, and logs to Datadog. Java and C# CDK apps aren't a documented setup type; handle them as described in SKILL.md Phase 1a. The examples below are for AWS CDK v2. For a CDK v1 app (TypeScript or Python only), use the v1 package `datadog-cdk-constructs` and its `Datadog` class, which takes the same props and is used the same way (`datadog.addLambdaFunctions([...])` / `datadog.add_lambda_functions([...])`). Go supports only CDK v2.

## 1. Install the construct library

Add it to the CDK app's dependency manifest with the project's package manager:

| CDK app language | Package | Install |
|---|---|---|
| TypeScript | `datadog-cdk-constructs-v2` | `npm install datadog-cdk-constructs-v2 --save-dev` (or the yarn/pnpm/bun equivalent) |
| Python | `datadog-cdk-constructs-v2` | add to `requirements.txt` / `pyproject.toml`, then install |
| Go | `github.com/DataDog/datadog-cdk-constructs-go/ddcdkconstruct/v3` | `go get github.com/DataDog/datadog-cdk-constructs-go/ddcdkconstruct/v3` |

## 2. Instrument the functions

Create **one** `DatadogLambda` per stack and pass it every function to instrument. If the stack already has a `DatadogLambda` (or more than one), reuse it — consolidate duplicates into one.

Layer versions are **required** by the construct. Resolve them with `../common/layer-versions.md`. Set the extension version once. Then add one library layer prop for each function runtime in the stack, written in the CDK app language's casing (the runtime file's "AWS CDK" row gives all three spellings). Go functions have no library layer prop.

CDK app in TypeScript:

```typescript
import { DatadogLambda } from "datadog-cdk-constructs-v2";

const datadogLambda = new DatadogLambda(this, "DatadogLambda", {
  <libraryLayerProp>: <LATEST_LIBRARY_LAYER_VERSION>, // one per function runtime, from the runtime file
  extensionLayerVersion: <LATEST_EXTENSION_LAYER_VERSION>,
  site: "<DATADOG_SITE>",
  apiKey: process.env.DD_API_KEY,
});
datadogLambda.addLambdaFunctions([<LAMBDA_FUNCTIONS>]);
```

CDK app in Python:

```python
from datadog_cdk_constructs_v2 import DatadogLambda

datadog_lambda = DatadogLambda(self, "DatadogLambda",
    <library_layer_prop>=<LATEST_LIBRARY_LAYER_VERSION>,  # one per function runtime, from the runtime file
    extension_layer_version=<LATEST_EXTENSION_LAYER_VERSION>,
    site="<DATADOG_SITE>",
    api_key=os.environ.get("DD_API_KEY"),
)
datadog_lambda.add_lambda_functions([<LAMBDA_FUNCTIONS>])
```

CDK app in Go:

```go
import (
	"github.com/DataDog/datadog-cdk-constructs-go/ddcdkconstruct/v3"
)

datadogLambda := ddcdkconstruct.NewDatadogLambda(
	stack,
	jsii.String("DatadogLambda"),
	&ddcdkconstruct.DatadogLambdaProps{
		<LibraryLayerProp>:    jsii.Number(<LATEST_LIBRARY_LAYER_VERSION>), // one per function runtime, from the runtime file
		ExtensionLayerVersion: jsii.Number(<LATEST_EXTENSION_LAYER_VERSION>),
		Site:                  jsii.String("<DATADOG_SITE>"),
		ApiKey:                jsii.String(os.Getenv("DD_API_KEY")),
	})
datadogLambda.AddLambdaFunctions(&[]interface{}{<LAMBDA_FUNCTIONS>}, nil)
```

- `site` / `apiKey` — from `../common/credentials.md`. If the project already uses a Secrets Manager ARN, use `apiKeySecretArn` / `api_key_secret_arn` / `ApiKeySecretArn` instead. Never both. With a secret ARN, the construct grants each function read access to the secret **only if you pass the stack as the second argument**: `datadogLambda.addLambdaFunctions([...], this)` (TypeScript), `add_lambda_functions([...], self)` (Python), or `AddLambdaFunctions(&[]interface{}{...}, stack)` (Go). Without it, the functions can't read the key and send nothing. If the secret uses a customer-managed KMS key, also add `kms:Decrypt` on that key to each function's role; the construct's grant doesn't cover it.
- `<LAMBDA_FUNCTIONS>` — the existing function construct variables in that stack.

Do not add other construct props unless they already exist.

## 3. Add the usage tag

Tag each instrumented function with the CDK `Tags` API:

```typescript
import { Tags } from "aws-cdk-lib";
Tags.of(myFunction).add("dd_sls_skill", "true");
```

```python
from aws_cdk import Tags
Tags.of(my_function).add("dd_sls_skill", "true")
```

```go
awscdk.Tags_Of(myFunction).Add(jsii.String("dd_sls_skill"), jsii.String("true"), nil)
```

## 4. Validate

Run `cdk synth --quiet` using the project-local CDK CLI (`npx cdk synth --quiet`, or the project's script with `--quiet`) rather than a globally installed one. `--quiet` keeps the synthesized template off stdout: with `apiKey` read from the environment, the template contains the real key. Fix any errors. Confirm the Datadog layers and the tag by counting matches instead of printing the template, for example `grep -c 'Datadog-Extension' cdk.out/*.template.json` and `grep -c 'dd_sls_skill' cdk.out/*.template.json`. Don't print or share `cdk.out/` contents.
