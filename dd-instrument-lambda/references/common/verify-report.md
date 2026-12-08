# Verification and reporting

## Verify

Run the validate step from the reference file you followed:

| Deployment tool | Validate with |
|---|---|
| serverless-framework | `serverless print > /dev/null`, then `serverless print --path plugins` (never print the resolved `custom.datadog`) |
| aws-sam | `sam validate` |
| aws-cdk | `cdk synth --quiet` (project-local CLI); check layers and tag with `grep -c` on `cdk.out/*.template.json` |
| terraform | `terraform validate` |
| sst | type check (`npx tsc --noEmit`) |
| custom | the tool's own non-deploying validation (`../iac/custom.md` step 5) |
| datadog-ci | CI file lint, or `aws lambda get-function-configuration` with the `--query` from `../iac/datadog-ci.md` (layers, site, and variable names only) after a one-off run |

Fix any critical errors and re-run until it passes. If a step can't run (tool not installed, missing credentials), say so in the report. Do not claim it passed.

Then confirm, for every function you instrumented:
- the Datadog component covers it (it's in `addLambdaFunctions`, uses the module, matches the `datadog-ci` filter, etc.), or on the sst / custom paths, it has the layers, env vars, and handler change or in-code wrapper
- the site is set
- the API key comes from a non-committed source
- the `dd_sls_skill:true` tag is present
- any layer versions you set are the ones you resolved, not guessed
- the runtime file's "Code changes required on every setup type" are applied (Go, Ruby), along with any validation it lists (e.g. `go build`)

Never claim data is flowing to Datadog. Nothing is sent until the user deploys (or runs `datadog-ci`) and invokes the function.

## Tell the user

1. What changed, file by file, including the `dd_sls_skill` resource tag you added to each function and what it's for: it lets Datadog count the functions this skill set up. Nothing in Datadog depends on it, so they can remove it.
2. What they still need to do:
   - provide the API key (the variable, parameter, env var, or CI secret name you used), or replace any `<DATADOG_API_KEY>` placeholder. They can create a key at `<app URL>/organization-settings/api-keys`.
   - SAM only: install the `DatadogServerless` macro stack, if it isn't already installed.
   - if the key is passed as a plain value (`apiKey` / `DD_API_KEY`, not a secret ARN): that it's readable in the function's configuration, and the steps to move it to Secrets Manager (`credentials.md`, "Recommend a secret").
   - deploy as usual, then invoke the function.
3. Where to look once data arrives, in the Serverless view: `<app URL>/serverless/aws/lambda`.
4. An offer to show them the data arriving in Datadog once they've deployed and invoked the function. When they take it, follow `after-deploy.md`.

## Report

```json
{
  "success": boolean,
  "groups": [
    {
      "tool": "the tool that deploys these functions, e.g. serverless-framework, aws-sam, aws-cdk, terraform, sst, pulumi, none",
      "setupType": "Serverless Framework | AWS SAM | AWS CDK | Terraform | SST v3 | Custom | Datadog CLI",
      "path": "serverless-framework | aws-sam | aws-cdk | terraform | sst | custom | datadog-ci",
      "evidence": ["infra/template.yaml", ".github/workflows/deploy.yml: sam deploy"],
      "functions": ["function-name"]
    }
  ],
  "runtimes": ["python", "nodejs"],
  "message": "Human-friendly summary of what happened and what the user still needs to do"
}
```
