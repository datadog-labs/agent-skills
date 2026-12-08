# Setup type: AWS CDK — `DatadogLambda` construct

CDK-specific steps only. For each function's library layer parameter and code changes, use the runtime file under `../runtimes/`.

**Two different languages matter here. Don't confuse them:**
- the **CDK app language**, which the infrastructure code is written in. It decides which construct package and syntax to use below. Only TypeScript, Python, and Go are documented.
- the **function runtime**, which the Lambda code runs on. It decides which layer version props to set. Any supported runtime works, whatever the app language (for example, a TypeScript CDK app deploying Python functions).

The construct adds the Datadog layers to the functions you pass it, redirects handlers, and configures them to send metrics, traces, and logs to Datadog. Java and C# CDK apps aren't a documented setup type; handle them as described in SKILL.md Phase 1a. The examples below are for AWS CDK v2. For a CDK v1 app (TypeScript or Python only), use the v1 package `datadog-cdk-constructs` and its `Datadog` class, which takes the same props and is used the same way (`datadog.addLambdaFunctions([...])` / `datadog.add_lambda_functions([...])`). Go supports only CDK v2.

## 1. Install the construct library

**Pick the construct release from the project's `aws-cdk-lib` version first.** Each major release raises the `aws-cdk-lib` it needs (its `peerDependencies`) and, from 4.0.0, needs Node.js 22 or later. Installing one the project's `aws-cdk-lib` doesn't satisfy fails, or misbehaves when peer checks are bypassed. Read the `aws-cdk-lib` version from the project's lock file or manifest (`package-lock.json` / `package.json`, `requirements.txt`, `go.mod`), and for TypeScript and Python apps the Node.js version the build uses. Then use the newest release whose `aws-cdk-lib` floor and Node.js requirement the project meets. Look them up with `npm view datadog-cdk-constructs-v2@<major> version peerDependencies engines`; the table is a snapshot for when you can't:

| Project's `aws-cdk-lib` | Node.js | Construct release |
|---|---|---|
| `2.272.0` or later | 22 or later | **5.6.0** (5.4.0 and later need `^2.272.0`) |
| `2.269.0` – `2.271.x` | 22 or later | **5.3.0** (needs `^2.269.0`) |
| `2.264.0` – `2.268.x` | 22 or later | **5.2.0** (needs `^2.264.0`) |
| `2.261.0` – `2.263.x` | 22 or later | **5.1.0** (5.0.0 and 5.1.0 need `^2.261.0`) |
| `2.257.0` – `2.260.x` | 22 or later | **4.2.0** (needs `^2.257.0`) |
| `2.253.0` – `2.256.x` | 22 or later | **4.1.0** (4.0.0 and 4.1.0 need `^2.253.0`) |
| `2.245.0` – `2.252.x`, or later on Node.js 20 | 20.16 or later | **3.12.0** (needs `^2.245.0`) |
| older | | an older 3.x whose `peerDependencies` allow it, or tell the user to upgrade `aws-cdk-lib` |

The npm package, the PyPI package and the Go module share version numbers, and the Go module's import path carries the major (`.../ddcdkconstruct/v3`, `/v4`, `/v5`). Pin the release you picked:

| CDK app language | Package | Install |
|---|---|---|
| TypeScript | `datadog-cdk-constructs-v2` | `npm install datadog-cdk-constructs-v2@<VERSION> --save-dev --save-exact` (or the yarn/pnpm/bun equivalent, e.g. `yarn add -D -E`, `pnpm add -D -E`, `bun add -d --exact`) |
| Python | `datadog-cdk-constructs-v2` | add `datadog-cdk-constructs-v2==<VERSION>` to `requirements.txt` / `pyproject.toml` (or its `requirements.in`), then install |
| Go | `github.com/DataDog/datadog-cdk-constructs-go/ddcdkconstruct/v<MAJOR>` | `go get github.com/DataDog/datadog-cdk-constructs-go/ddcdkconstruct/v<MAJOR>@v<VERSION>` |

If the project already pins a construct release, keep its major unless its `aws-cdk-lib` now allows a newer one and the user wants the upgrade.

## 2. Instrument the functions

Create **one** `DatadogLambda` per stack and pass it every function to instrument. If the stack already has a `DatadogLambda` (or more than one), reuse it — consolidate duplicates into one.

Set the layer versions you resolve with `../common/layer-versions.md`. Construct 3.x requires them. From 4.2.0 the library layer props are optional and default to the versions bundled with that construct release; set them anyway, so they don't depend on which release gets installed. Set the extension version once. Then add one library layer prop for each function runtime in the stack, written in the CDK app language's casing (the runtime file's "AWS CDK" row gives all three spellings). Go functions have no library layer prop.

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
	"github.com/DataDog/datadog-cdk-constructs-go/ddcdkconstruct/v<MAJOR>" // the major you picked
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

- **`DD_*` variables a function already sets (construct 5.x).** From 5.0.0 the construct no longer sees variables set on a function before `addLambdaFunctions()` (its `environment` prop or `addEnvironment()`): construct defaults can overwrite them, and its `DD_TAGS` is replaced by the construct's merged tags. If an instrumented function sets a `DD_*` variable (often `DD_TAGS`), move it to `datadogLambda.setEnvironment(<fn>, "<KEY>", "<value>")` / `set_environment(...)` / `SetEnvironment(...)`, called before `addLambdaFunctions()`, keeping its value; a per-function `DD_TAGS` set that way is merged with the construct's `tags`. Leave other variables where they are. With 3.x and 4.x, leave them as they are.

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
