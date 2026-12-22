# Azure Cloud Cost Management Terraform sections

The HCL that `scripts/azure_ccm.py render` assembles in Phase 3 of `SKILL.md`. Every run creates a new
resource group, storage account, container and both cost exports. The Datadog registration (Section 5)
goes in its own file and is applied second, after `configure-exports` has set the exports up the way
Datadog requires:

- `render --phase infra` writes Sections 0, 1, 3 and 4 to `datadog-azure-ccm.tf`, plus whichever
  provider sections the Terraform directory does not already define.
- `render --phase config` adds Section 5 in `datadog-azure-ccm-config.tf`.

Placeholders render substitutes:

| Placeholder | Source |
|---|---|
| `<TENANT_ID>`, `<CLIENT_ID>` | The selected integration's `tenant_name` and `client_id` |
| `<STORAGE_SUBSCRIPTION_ID>` | The subscription that holds the new resource group and storage account |
| `<RESOURCE_GROUP>`, `<STORAGE_ACCOUNT_NAME>`, `<CONTAINER_NAME>`, `<LOCATION>` | From `names` |
| `<SCOPE>` | `billing_account`, `subscription` or `resource_group` |
| `<SCOPE_ID_FIELD>`, `<SCOPE_ID_VALUE>`, `<SCOPE_VALUE>` | The cost scope, formatted per scope type |
| `<COST_READER_SCOPE>` | `/subscriptions/<subscription>` for Subscription and Resource Group scopes |
| `<ACTUAL_EXPORT_NAME>`, `<ACTUAL_EXPORT_PATH>`, `<AMORTIZED_EXPORT_NAME>`, `<AMORTIZED_EXPORT_PATH>` | From `names` |
| `<START_DATE>` | Today, `YYYY-MM-DDT00:00:00Z` |
| `<DD_SITE>` | The Datadog site preflight confirmed |

`render` rejects any value that could end a quoted HCL string or start a template, and checks each
against its Azure format first.

## Section 0: Resource Group

```hcl
resource "azurerm_resource_group" "ccm" {
  name     = "<RESOURCE_GROUP>"
  location = "<LOCATION>"
}
```

## Section 1: Storage Account and Container

```hcl
resource "azurerm_storage_account" "ccm_storage_account" {
  name                            = "<STORAGE_ACCOUNT_NAME>"
  resource_group_name             = azurerm_resource_group.ccm.name
  location                        = azurerm_resource_group.ccm.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  allow_nested_items_to_be_public = false
}

resource "azurerm_storage_container" "ccm_storage_container" {
  name                  = "<CONTAINER_NAME>"
  storage_account_id    = azurerm_storage_account.ccm_storage_account.id
  container_access_type = "private"
}

locals {
  ccm_storage_container_id = "${azurerm_storage_account.ccm_storage_account.id}/blobServices/default/containers/${azurerm_storage_container.ccm_storage_container.name}"
}
```

The container uses `storage_account_id` (AzureRM 4.9.0+; `storage_account_name` was removed in 5.x).
Its Resource Manager ID is built in `local.ccm_storage_container_id` so it does not depend on
`resource_manager_id` (removed in 5.x) or on the format of `id`, which differs between 4.x and 5.x.

## Section 3: Cost Exports

One for actual cost, one for amortized. `render` sets the resource type and scope field for the scope:
`azurerm_billing_account_cost_management_export` / `billing_account_id`,
`azurerm_subscription_cost_management_export` / `subscription_id`, or
`azurerm_resource_group_cost_management_export` / `resource_group_id`.

```hcl
resource "azurerm_<SCOPE>_cost_management_export" "actual_cost" {
  name                         = "<ACTUAL_EXPORT_NAME>"
  <SCOPE_ID_FIELD>             = "<SCOPE_ID_VALUE>"
  recurrence_type              = "Daily"
  recurrence_period_start_date = "<START_DATE>"
  recurrence_period_end_date   = "2124-01-01T00:00:00Z"

  export_data_storage_location {
    container_id     = local.ccm_storage_container_id
    root_folder_path = "<ACTUAL_EXPORT_PATH>"
  }

  export_data_options {
    type       = "ActualCost"
    time_frame = "MonthToDate"
  }

  lifecycle {
    ignore_changes = all
  }
}

resource "azurerm_<SCOPE>_cost_management_export" "amortized_cost" {
  name                         = "<AMORTIZED_EXPORT_NAME>"
  <SCOPE_ID_FIELD>             = "<SCOPE_ID_VALUE>"
  recurrence_type              = "Daily"
  recurrence_period_start_date = "<START_DATE>"
  recurrence_period_end_date   = "2124-01-01T00:00:00Z"

  export_data_storage_location {
    container_id     = local.ccm_storage_container_id
    root_folder_path = "<AMORTIZED_EXPORT_PATH>"
  }

  export_data_options {
    type       = "AmortizedCost"
    time_frame = "MonthToDate"
  }

  lifecycle {
    ignore_changes = all
  }
}
```

`ignore_changes = all` keeps Terraform from undoing what `configure-exports` sets afterwards through
the Exports REST API - file partitioning, `CreateNewReport`, CSV and data version `2021-10-01`, which
Datadog requires and the `azurerm` export resources cannot set.

## Section 4: Role Assignments

```hcl
data "azuread_service_principal" "datadog" {
  client_id = "<CLIENT_ID>"
}

resource "azurerm_role_assignment" "datadog_storage_reader" {
  scope                = local.ccm_storage_container_id
  role_definition_name = "Storage Blob Data Reader"
  principal_id         = data.azuread_service_principal.datadog.object_id
}
```

For Subscription and Resource Group scopes, `render` also adds:

```hcl
resource "azurerm_role_assignment" "datadog_cost_reader" {
  scope                = "<COST_READER_SCOPE>"
  role_definition_name = "Cost Management Reader"
  principal_id         = data.azuread_service_principal.datadog.object_id
}
```

It is not needed for Billing Account scope.

## Section 5: Datadog Azure UC Config

`client_id` is the selected integration's literal client ID, so the registration names the same app
registration whose service principal the role assignments grant.

```hcl
resource "datadog_azure_uc_config" "azure_uc_config" {
  account_id = "<TENANT_ID>"
  client_id  = "<CLIENT_ID>"
  scope      = "<SCOPE_VALUE>"

  actual_bill_config {
    export_name       = "<ACTUAL_EXPORT_NAME>"
    export_path       = "<ACTUAL_EXPORT_PATH>"
    storage_account   = azurerm_storage_account.ccm_storage_account.name
    storage_container = azurerm_storage_container.ccm_storage_container.name
  }

  amortized_bill_config {
    export_name       = "<AMORTIZED_EXPORT_NAME>"
    export_path       = "<AMORTIZED_EXPORT_PATH>"
    storage_account   = azurerm_storage_account.ccm_storage_account.name
    storage_container = azurerm_storage_container.ccm_storage_container.name
  }

  depends_on = [
    azurerm_role_assignment.datadog_storage_reader,
    azurerm_<SCOPE>_cost_management_export.actual_cost,
    azurerm_<SCOPE>_cost_management_export.amortized_cost,
  ]
}
```

For Subscription and Resource Group scopes, `render` adds `azurerm_role_assignment.datadog_cost_reader`
to `depends_on`.

## Section providers: Required providers

Emitted only when the directory has no `required_providers` block.

```hcl
terraform {
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = ">= 4.9.0, < 6.0.0"
    }
    azuread = {
      source = "hashicorp/azuread"
    }
    datadog = {
      source  = "DataDog/datadog"
      version = ">= 4.31.0"
    }
  }
}
```

## Section azurerm: AzureRM provider

Bound to the selected tenant and the storage subscription, so Terraform never acts on whatever the
active `az` session points at. It authenticates with the Azure CLI session `scripts/azure-setup.sh`
checks.

```hcl
provider "azurerm" {
  features {}
  subscription_id = "<STORAGE_SUBSCRIPTION_ID>"
  tenant_id       = "<TENANT_ID>"
}
```

## Section azuread: AzureAD provider

```hcl
provider "azuread" {
  tenant_id = "<TENANT_ID>"
}
```

## Section datadog: Datadog provider

The provider does not read `DD_SITE`; without `api_url` it defaults to US1. Credentials stay out of
the block. On commercial sites the provider (>= 4.31.0) authenticates through the user's pup session:
the script sets `DD_USE_PUP=true` and `DD_ORG_UUID` and removes any Datadog keys from Terraform's
environment. On government sites it reads the `DD_API_KEY` / `DD_APP_KEY` pair from the environment.

```hcl
provider "datadog" {
  api_url = "https://api.<DD_SITE>/"
}
```
