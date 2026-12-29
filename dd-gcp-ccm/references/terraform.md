# GCP Cloud Cost Management Terraform sections

The HCL that `scripts/gcp_ccm.py render` assembles in Phase 3 of `SKILL.md` in **terraform mode**
(the opt-in mode; the scripted default creates the same resources directly through
`gcp_ccm.py setup` and never reads this file). Every run creates a new
GCS bucket, so render always emits Sections 1, 2 and 3, plus whichever provider sections the Terraform
directory does not already define, and substitutes these placeholders:

| Placeholder | Source |
|---|---|
| `<EXPORT_PROJECT_ID>` | The project hosting the BigQuery billing export dataset |
| `<BILLING_ACCOUNT_ID>` | The GCP billing account, written the way Datadog stores it: with underscores (`XXXXXX_XXXXXX_XXXXXX`) |
| `<DATASET_NAME>` | The BigQuery billing export dataset |
| `<REGION>` | The dataset's location, from `billing-export`: the bucket must be colocated with it |
| `<BUCKET_NAME>` | From `bucket-name`: a new bucket |
| `<SERVICE_ACCOUNT_EMAIL>` | The Datadog service account `client_email`, from `accounts` |
| `<SERVICE_ACCOUNT_PROJECT>` | The project that service account lives in (from its email, `...@<project>.iam.gserviceaccount.com`) |
| `<DD_SITE>` | The Datadog site preflight confirmed |

`render` rejects any value that could end a quoted HCL string or start a template (`"`, `\`, `${`, `%{`,
newlines), and checks each against its GCP format first.

## Section 1: GCS Bucket

```hcl
resource "google_storage_bucket" "billing_bucket" {
  project  = "<EXPORT_PROJECT_ID>"
  name     = "<BUCKET_NAME>"
  location = "<REGION>"

  public_access_prevention = "enforced"

  soft_delete_policy {
    retention_duration_seconds = 0
  }
}
```

`public_access_prevention = "enforced"` blocks all public access through IAM or ACLs. Soft delete is
off (`retention_duration_seconds = 0`), matching the CCM settings UI. `project` is explicit so the
bucket lands in the export project even when an existing `google` provider defaults to another one.

## Section 2: IAM Bindings

The predefined roles Datadog documents for GCP Cloud Cost Management
(https://docs.datadoghq.com/cloud_cost_management/setup/google_cloud/). `roles/bigquery.admin` is broad:
it grants full BigQuery control over the whole export project, so `SKILL.md` has the agent say so before
the user approves the plan.

```hcl
resource "google_project_iam_member" "ccm_export_project_role_binding" {
  project = "<EXPORT_PROJECT_ID>"
  role    = "roles/bigquery.admin"
  member  = "serviceAccount:<SERVICE_ACCOUNT_EMAIL>"
}

resource "google_bigquery_dataset_access" "ccm_export_dataset_role_binding" {
  project       = "<EXPORT_PROJECT_ID>"
  dataset_id    = "<DATASET_NAME>"
  role          = "roles/bigquery.dataEditor"
  user_by_email = "<SERVICE_ACCOUNT_EMAIL>"
}

resource "google_storage_bucket_iam_member" "ccm_bucket_reader_binding" {
  bucket = google_storage_bucket.billing_bucket.name
  role   = "roles/storage.legacyObjectReader"
  member = "serviceAccount:<SERVICE_ACCOUNT_EMAIL>"
}

resource "google_storage_bucket_iam_member" "ccm_bucket_writer_binding" {
  bucket = google_storage_bucket.billing_bucket.name
  role   = "roles/storage.legacyBucketWriter"
  member = "serviceAccount:<SERVICE_ACCOUNT_EMAIL>"
}

data "google_project" "ccm_export_project" {
  project_id = "<EXPORT_PROJECT_ID>"
}

resource "google_service_account_iam_member" "ccm_transfer_agent_token_creator" {
  service_account_id = "projects/<SERVICE_ACCOUNT_PROJECT>/serviceAccounts/<SERVICE_ACCOUNT_EMAIL>"
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:service-${data.google_project.ccm_export_project.number}@gcp-sa-bigquerydatatransfer.iam.gserviceaccount.com"
}
```

Datadog moves the billing data with a BigQuery Data Transfer job in the export project, which runs as
the Datadog service account. The export project's BigQuery Data Transfer service agent
(`service-<project number>@gcp-sa-bigquerydatatransfer.iam.gserviceaccount.com`) therefore needs
`roles/iam.serviceAccountTokenCreator` on the Datadog service account; without it Datadog rejects the
registration. The grant is on the service account, in the project it lives in, so applying it needs
`iam.serviceAccounts.setIamPolicy` there (Service Account Admin). `scripts/gcp-setup.sh` makes sure the
service agent exists before Terraform runs.

The dataset grant uses `google_bigquery_dataset_access`, which adds one access entry and keeps the
dataset's others. It is not `google_bigquery_dataset_iam_member`: the Google provider docs warn that the
`google_bigquery_dataset_iam_*` resources remove authorized-view permissions from the dataset, which
would break other consumers of a billing-export dataset the user already had.

## Section 3: Register the GCP cost config with Datadog

`service_account` is the Datadog service account's `client_email` as a literal: the IAM bindings above
grant that same account, so the registration and the grants always name one account.

`billing_account_id` and `export_prefix` are written exactly as Datadog stores them. Datadog turns the
dashes in a billing account ID into underscores, and fills in `export_prefix` with
`datadog_cloud_cost_detailed_usage_export` when it is unset. The provider does not absorb either
change, so sending any other form makes the apply fail with "Provider produced inconsistent result
after apply" even though Datadog created the config.

```hcl
resource "datadog_gcp_uc_config" "gcp_uc_config" {
  billing_account_id  = "<BILLING_ACCOUNT_ID>"
  bucket_name         = google_storage_bucket.billing_bucket.name
  export_dataset_name = "<DATASET_NAME>"
  export_prefix       = "datadog_cloud_cost_detailed_usage_export"
  export_project_name = "<EXPORT_PROJECT_ID>"
  service_account     = "<SERVICE_ACCOUNT_EMAIL>"

  depends_on = [
    google_project_iam_member.ccm_export_project_role_binding,
    google_bigquery_dataset_access.ccm_export_dataset_role_binding,
    google_storage_bucket_iam_member.ccm_bucket_reader_binding,
    google_storage_bucket_iam_member.ccm_bucket_writer_binding,
    google_service_account_iam_member.ccm_transfer_agent_token_creator,
  ]
}
```

## Section providers: Required providers

Emitted only when the Terraform directory has no `required_providers` block: Terraform allows one per
module, so for a project that has one, render names any missing entry for the agent to add instead.
The Datadog provider needs 4.31.0 or later, the first release that authenticates through pup; on a
commercial site render also flags a project pin or lock file below it.

```hcl
terraform {
  required_providers {
    google = {
      source = "hashicorp/google"
    }
    datadog = {
      source  = "DataDog/datadog"
      version = ">= 4.31.0"
    }
  }
}
```

## Section google: Google provider

Emitted only when the directory has no `google` provider. It uses Application Default Credentials,
which `scripts/gcp-setup.sh` sets up.

```hcl
provider "google" {
  project = "<EXPORT_PROJECT_ID>"
}
```

## Section datadog: Datadog provider

Emitted only when the directory has no `datadog` provider. The provider does not read `DD_SITE`, so
`api_url` names the site; without it the provider defaults to US1. Credentials stay out of the block:
on a commercial site the provider authenticates through the user's pup session (`plan` and `apply` set
`DD_USE_PUP=true` and `DD_ORG_UUID` and remove any Datadog key variables from Terraform's environment);
on a Datadog for Government site it reads the user's `DD_API_KEY` / `DD_APP_KEY` from that environment.

```hcl
provider "datadog" {
  api_url = "https://api.<DD_SITE>/"
}
```
