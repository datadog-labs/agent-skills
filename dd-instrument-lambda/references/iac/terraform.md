# Setup type: Terraform — `DataDog/lambda-datadog/aws` module

Terraform-specific steps only. For each function's layer variable and code changes, use the runtime file under `../runtimes/`.

The module wraps the `aws_lambda_function` resource. It adds the Datadog layers, redirects the handler, and configures the function to send metrics, traces, and logs to Datadog.

## 1. Pick the module version

Find the `hashicorp/aws` provider version. If `.terraform.lock.hcl` exists, use the locked `version`. Otherwise use the **lowest** version the `required_providers` constraint allows (`~> 5.60` → 5.60.0, `>= 5.80, < 6.0` → 5.80.0):

| `hashicorp/aws` provider | Module version |
|---|---|
| `>= 6.0.0` | the latest 4.x release — look it up with `curl -fsSI https://github.com/DataDog/terraform-aws-lambda-datadog/releases/latest \| grep -io '/tag/[^[:space:]]*' \| cut -d/ -f3`, strip the leading `v` |
| `5.x` (`>= 5.77.0`) | `3.2.2`, **only if it supports every function's runtime.** `3.2.2` has library layers for Python, Node.js, Java, and .NET (Go needs only the extension), but **not Ruby**. If any function to instrument is Ruby, don't use the module: tell the user, and offer upgrading the AWS provider to >= 6 (for the latest 4.x, which supports Ruby), the Datadog CLI, or Custom. Check this before replacing any resource. |
| older than `5.77.0` | if the constraint also allows `>= 5.77.0` (e.g. `~> 5.60`), raise its lower bound to `~> 5.77` as part of the change and tell the user; otherwise stop and tell the user to upgrade the AWS provider first |

## 2. Replace each `aws_lambda_function` with the module

```hcl
module "<function_name>_datadog" {
  source  = "DataDog/lambda-datadog/aws"
  version = "<MODULE_VERSION>"

  environment_variables = {
    "DD_API_KEY" : var.datadog_api_key
    "DD_SITE" : "<DATADOG_SITE>"
  }

  tags = {
    "dd_sls_skill" : "true"
  }

  # every argument from the original aws_lambda_function, unchanged
}
```

- Move every argument from the original `aws_lambda_function` into the module, unchanged. Arguments that are **blocks** on the resource become **variables** on the module, e.g. `environment { variables = {...} }` → `environment_variables = {...}`, `vpc_config { ... }` → `vpc_config_subnet_ids` / `vpc_config_security_group_ids`. Check the module's `variables.tf` for the exact name of each one: `https://github.com/DataDog/terraform-aws-lambda-datadog/blob/main/variables.tf`.
- Merge `DD_API_KEY` and `DD_SITE` into any existing environment variables. Set them **in `environment_variables`**, not elsewhere.
- `DD_API_KEY` — from `../common/credentials.md`. If there's no existing source, add a variable:

  ```hcl
  variable "datadog_api_key" {
    type      = string
    sensitive = true
  }
  ```

  If the project already uses a Secrets Manager ARN, set `DD_API_KEY_SECRET_ARN` instead. Never both. When using a secret ARN, make sure each instrumented function's execution role allows `secretsmanager:GetSecretValue` on that secret, plus `kms:Decrypt` on its KMS key if the secret uses a customer-managed key. Merge these into the role's existing permissions. Without them the extension can't read the key and sends nothing. The `lambda-datadog` module doesn't grant them, so add them to the function's existing IAM role (for example an `aws_iam_role_policy`).
- Merge `dd_sls_skill` into any existing `tags` map.
- Do **not** set `datadog_extension_layer_version` or the runtime's library layer variable (the runtime file's "Terraform" row). The module defaults to the latest. If the project already pins them, update them with `../common/layer-versions.md`.

## 3. Fix references to the old resource

Update every reference to the old resource (`aws_lambda_function.<name>.<attr>`) to the module (`module.<function_name>_datadog.<attr>`). References are often in other files (`outputs.tf`, API Gateway, permissions, event source mappings, other modules' inputs) and in the file you edited too, for example a log group named `"/aws/lambda/${aws_lambda_function.<name>.function_name}"` next to the function. After replacing, search **every** `.tf` file in the project, the edited one included, with your search tool (the equivalent of `grep -rn 'aws_lambda_function\.<name>\.' --include='*.tf' .`). The only remaining match may be the `from` line of the `moved` block below; any other match means the change isn't finished. Only use attributes that exist in the module's outputs: `https://github.com/DataDog/terraform-aws-lambda-datadog/blob/main/outputs.tf` (for example `arn`, `function_name`, `invoke_arn`, `qualified_arn`, `version`). If something references an attribute that isn't an output, stop and tell the user.

Add a `moved` block for each replaced resource so Terraform doesn't destroy and recreate the function. Use the unindexed form below only for resources without `count` or `for_each`. For a repeated resource, keep the repetition on the module, and add a separate `moved` block for every existing instance, with the key or index on the module. For `for_each`, `aws_lambda_function.worker["a"]` → `module.worker_datadog["a"].aws_lambda_function.this`; for `count`, `aws_lambda_function.worker[0]` → `module.worker_datadog[0].aws_lambda_function.this`. Enumerate every existing key or index:

```hcl
moved {
  from = aws_lambda_function.<name>
  to   = module.<function_name>_datadog.aws_lambda_function.this
}
```

## 4. Validate

Run `terraform init -backend=false` (if the module isn't downloaded yet) and `terraform validate`. Fix any errors. Do not run `plan` against remote state or `apply`.
