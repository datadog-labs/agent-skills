# OCI integration Terraform template

Terraform mode only: the quickstart (the default) deploys Datadog's Resource Manager stack and writes
no Terraform at all.

## Contents

- [Placeholders](#placeholders) - the values to substitute before writing the file
- [Template](#template) - the root variables and module block
- [Module variables](#module-variables) - optional inputs for advanced setups
- [Existing-project notes](#existing-project-notes) - adding the integration to Terraform you already have

For a **standalone** project, do not emit this by hand: run `scripts/tf.py gen` (or `oci.py setup
--mode terraform`, which drives gen and plan) - it writes the same module block with every placeholder
substituted and refuses to leave one behind. This file is for the **existing-project** case.
`scripts/tf.py` embeds the same module block; change both together.

## Placeholders

| Placeholder | Source |
|---|---|
| `<DD_SITE>` | Phase 0 (`DD_SITE`) |
| `<TENANCY_OCID>` | Phase 1 - the profile's tenancy, validated by `oci.py setup` (or `TENANCY_OCID` printed by `scripts/check-oci-profile.sh`) |
| `<USER_OCID>` | Phase 1 - the profile's user, validated by `oci.py setup` (or `USER_OCID` printed by `scripts/check-oci-profile.sh`) |
| `<OCI_CLI_PROFILE>` | the profile the user picked in Phase 1 |
| `<LOGS_ENABLED>` | `true` unless the user opted out of log collection |

## Template

```hcl
variable "datadog_api_key" {
  description = "Datadog API key"
  type        = string
  sensitive   = true
}

variable "datadog_app_key" {
  description = "Datadog application key"
  type        = string
  sensitive   = true
}

module "datadog_oci" {
  source = "github.com/DataDog/oracle-cloud-integration//datadog-terraform-onboarding?ref=datadog-integration-v1.1.17"

  datadog_api_key = var.datadog_api_key
  datadog_app_key = var.datadog_app_key
  datadog_site    = "<DD_SITE>"

  tenancy_ocid      = "<TENANCY_OCID>"
  current_user_ocid = "<USER_OCID>"

  # Must match the profile validated in Phase 1. The module builds its own providers and otherwise
  # reads DEFAULT, which can be a different identity.
  config_file_profile = "<OCI_CLI_PROFILE>"

  logs_enabled = <LOGS_ENABLED>
}
```

The module creates the Datadog service user and group, the IAM policies granting Datadog read access to
metrics, logs, and resources, an API key for authentication, and the tenancy registration in Datadog.

## Module variables

Only include the ones the user needs:

| Variable | Description |
|---|---|
| `config_file_profile` | OCI CLI profile the module's providers use. Defaults to `DEFAULT`; set it to the profile validated in Phase 1 |
| `user_email` | Email address where OCI notifies the user about the created service user |
| `resource_compartment_ocid` | Compartment for Datadog resources. If null, a compartment named `Datadog` is created in the tenancy |
| `existing_user_id` | Use an existing OCI user instead of creating one |
| `existing_group_id` | Use an existing OCI group instead of creating one |
| `domain_id` | Identity domain OCID (for identity-domain tenancies) |
| `subnet_ocids` | Subnets for log collection, one OCID per line |
| `defined_tags` | Defined tags for created resources, `namespace.key:value` one per line. Leave blank unless the tenancy has mandatory tag defaults |
| `logs_only` | Create the integration with metric and resource collection disabled but available |
| `events_collection_enabled` | Collect OCI Events Service events. Defaults to `false` |
| `enable_regional_vaults` | Create a Vault/Key/Secret per subscribed region so each region's forwarder reads its API key locally. Defaults to `false`; existing installs must opt in explicitly |

`existing_user_id` and `existing_group_id` are an inseparable pair: pass both or neither.

## Existing-project notes

- Read the existing configuration first, and add only the two root variables and the module block. Do not
  run `tf.py gen` against that directory - it writes a standalone `main.tf`.
- If the project already declares `datadog_api_key` / `datadog_app_key`, reuse those variables instead of
  declaring them a second time.
- The module builds its own OCI and Datadog providers from `config_file_profile`; you do not need to add
  provider blocks for it.
- A modular layout works too: put the module block in its own file such as `datadog-oci-integration.tf`.
- State must be an encrypted remote backend configured before the first apply; this module records the
  Datadog API key in state. See the state-secret decision in Phase 3 of `SKILL.md`.
