#!/usr/bin/env python3
"""tf.py — Datadog GCP integration Terraform helper.

Subcommands
-----------
  delegate  Fetch (creating only when absent) the org's Datadog delegate service account.
  gen       Emit main.tf for a standalone project, every placeholder substituted.
  precheck  Query local state, the Datadog API, and GCP IAM before first apply.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import urllib.error
import urllib.request

# discover.py sits next to this script and resolves Google credentials for the GCP probe in
# precheck — the same chain discovery itself uses (google-auth ADC, then the gcloud CLI).
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import discover  # noqa: E402

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _die(msg: str, code: int = 1) -> None:
    print(f"✗ {msg}", file=sys.stderr)
    sys.exit(code)


_GCP_PROJECT_ID_RE = r"[a-z][a-z0-9-]{4,28}[a-z0-9]"
_PRINCIPAL_RE = r"[^@\s]+@[^@\s]+\.iam\.gserviceaccount\.com"


def _validate_host_project(project: str) -> None:
    if not re.fullmatch(_GCP_PROJECT_ID_RE, project):
        _die(f"--host-project must be a GCP project id (got {project!r})")


def _validate_principal(principal: str) -> None:
    if not re.fullmatch(_PRINCIPAL_RE, principal):
        _die(f"--principal must be a Datadog delegate service-account email like "
             f"delegate-...@datadog-....iam.gserviceaccount.com (got {principal!r}). "
             f"Fetch it with: scripts/tf.py delegate")


def _dd_env() -> tuple[str, str, str]:
    site = os.environ.get("DD_SITE", "")
    api_key = os.environ.get("DD_API_KEY", "")
    app_key = os.environ.get("DD_APP_KEY", "")
    missing = [n for n, v in [("DD_SITE", site), ("DD_API_KEY", api_key), ("DD_APP_KEY", app_key)] if not v]
    if missing:
        _die(f"missing required environment variable(s): {', '.join(missing)} — "
             f"source scripts/dd-env.sh first (. scripts/dd-env.sh || exit 1)")
    return site, api_key, app_key


def _curl(url: str, api_key: str, app_key: str, *, method: str = "GET",
          extra_args: list | None = None) -> tuple[str, str]:
    """Run curl with the auth headers on stdin, so keys never appear in argv.

    Returns (body, http_status).
    """
    cmd = ["curl", "-sS", "--max-time", "30", "-w", "\n%{http_code}", "-X", method, "-H", "@-", url]
    if extra_args:
        cmd[1:1] = extra_args
    result = subprocess.run(
        cmd,
        input=f"DD-API-KEY: {api_key}\nDD-APPLICATION-KEY: {app_key}\n",
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        _die(f"curl failed: {result.stderr.strip()}")
    body, _, status = result.stdout.rpartition("\n")
    return body, status.strip()


# ---------------------------------------------------------------------------
# delegate subcommand
# ---------------------------------------------------------------------------

def cmd_delegate(args: argparse.Namespace) -> None:
    """GET first; POST only on 404, so an existing delegate is reused rather than re-created.

    Endpoint: /api/v2/integration/gcp/sts_delegate —
    GET  https://docs.datadoghq.com/api/latest/gcp-integration/#list-delegate-account
    POST https://docs.datadoghq.com/api/latest/gcp-integration/#create-a-datadog-gcp-principal
    """
    site, api_key, app_key = _dd_env()
    url = f"https://api.{site}/api/v2/integration/gcp/sts_delegate"

    body, status = _curl(url, api_key, app_key)
    if status == "404":
        print("no delegate exists yet (HTTP 404) - creating one", file=sys.stderr)
        body, status = _curl(url, api_key, app_key, method="POST",
                             extra_args=["-H", "Content-Type: application/json", "-d", "{}"])
    if status != "200":
        print(f"✗ sts_delegate returned HTTP {status} - not creating anything. Response:",
              file=sys.stderr)
        if body:
            print(body, file=sys.stderr)
        print("403 means the app key lacks permission, 429 is rate limiting, 000 is a transport "
              "failure, 5xx is server-side. None of those mean 'no delegate exists', so a POST "
              "here could create one you did not intend. Resolve the error, then re-run.",
              file=sys.stderr)
        sys.exit(1)

    try:
        email = json.loads(body).get("data", {}).get("attributes", {}).get("delegate_account_email", "")
    except json.JSONDecodeError as exc:
        _die(f"sts_delegate returned invalid JSON: {exc}")
    if not re.fullmatch(_PRINCIPAL_RE, email or ""):
        # `curl -s | jq -r` on an error response prints null, which would silently become
        # member = "serviceAccount:null" in the Terraform — refuse anything not shaped right.
        _die(f"did not get a delegate service-account email; response was: {body[:500]}")
    print(email)


# ---------------------------------------------------------------------------
# gen subcommand
# ---------------------------------------------------------------------------

# The template is embedded here on purpose: one source of truth. references/terraform.md holds
# the same template for the add-to-an-existing-project case; change both together.
# Substitution markers use the form @@NAME@@ so raw HCL expressions stay untouched.
# Empty folder/project lists are fine: every for_each resource below just creates zero
# instances, so the one template covers the projects-only and folders-only variants.

_TEMPLATE = """\
# Datadog GCP integration — generated by tf.py gen (do not edit placeholders; regenerate instead).
# No root variables hold the Datadog keys: the datadog provider reads DD_API_KEY/DD_APP_KEY from
# the environment, so nothing secret lands in state or a saved plan. The google provider uses
# the application-default credentials scripts/gcp-setup.py established.

locals {
  folder_ids  = @@FOLDER_IDS@@
  project_ids = @@PROJECT_IDS@@
  project_id  = "@@HOST_PROJECT@@"
  # roles/browser is deliberately NOT here: Datadog requires it only in the service account's own
  # (host) project, and it is granted separately below. Granting it to every monitored scope both
  # over-permissions them and misses the host project when the host is out of monitoring scope.
  roles_to_assign = [
    "roles/cloudasset.viewer",
    "roles/compute.viewer",
    "roles/monitoring.viewer",
    "roles/serviceusage.serviceUsageConsumer",
  ]
  apis_to_enable = [
    "cloudasset.googleapis.com",
    "compute.googleapis.com",
    "monitoring.googleapis.com",
    "cloudresourcemanager.googleapis.com",
  ]
  datadog_site = "@@SITE@@"
}

terraform {
@@BACKEND_BLOCK@@
  required_providers {
    datadog = {
      source  = "DataDog/datadog"
      version = "~> 3.85.0"
    }
    google = {
      source = "hashicorp/google"
    }
  }
}

provider "datadog" {
  # api_key and app_key are intentionally omitted: the provider picks them up from DD_API_KEY and
  # DD_APP_KEY. api_url is not a secret, so it stays explicit.
  api_url = "https://api.${local.datadog_site}"
}

# Direct child projects of each folder. This filter matches on immediate parent, so projects nested in
# sub-folders are NOT returned: they still inherit the folder-level IAM grants below, but they do not get
# API enablement from this config. List nested folders explicitly, or name their projects in project_ids.
#
# This is the Cloud Resource Manager v1 projects.list grammar, NOT the gcloud --filter grammar used during
# discovery: it runs server-side, has no AND/OR/NOT keywords (terms are space-separated and implicitly
# ANDed), requires parent.type alongside parent.id, and has no projectId field. Google-managed sys-*
# projects are therefore excluded client-side, in all_project_ids below.
data "google_projects" "folder_projects" {
  for_each = toset(local.folder_ids)
  filter   = "parent.type:folder parent.id:${each.value} lifecycleState:ACTIVE"
}

# The host project needs the IAM APIs regardless of whether it is monitored, because the service account
# below is created in it and Datadog impersonates that account.
resource "google_project_service" "host_project_iam_apis" {
  for_each = toset(["iam.googleapis.com", "iamcredentials.googleapis.com"])

  project = local.project_id
  service = each.value
}

# Combine explicit projects and folder projects into a single set
locals {
  all_project_ids = toset(
    concat(
      local.project_ids,
      flatten([
        for f in data.google_projects.folder_projects :
        [for p in f.projects : p.project_id if !startswith(p.project_id, "sys-")]
      ])
    )
  )
}

# Enable required GCP APIs for all projects
resource "google_project_service" "enabled_apis" {
  for_each = {
    for combo in setproduct(local.all_project_ids, local.apis_to_enable) :
    "${combo[0]}-${combo[1]}" => { project_id = combo[0], api = combo[1] }
  }

  project = each.value.project_id
  service = each.value.api
}

# Create the service account in the host project
resource "google_service_account" "datadog_gcp_service_account" {
  account_id   = "@@SA_ID@@"
  display_name = "Datadog Service Account"
  project      = local.project_id

  depends_on = [
    google_project_service.enabled_apis,
    google_project_service.host_project_iam_apis,
  ]
}

# Browser in the host project only - the project the service account itself lives in.
resource "google_project_iam_member" "datadog_host_project_browser" {
  project = local.project_id
  role    = "roles/browser"
  member  = "serviceAccount:${google_service_account.datadog_gcp_service_account.email}"

  depends_on = [google_service_account.datadog_gcp_service_account]
}

# Grant the Datadog delegate principal the ability to impersonate this service account
resource "google_service_account_iam_member" "datadog_gcp_service_account_token_creator" {
  service_account_id = google_service_account.datadog_gcp_service_account.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "serviceAccount:@@PRINCIPAL@@"

  depends_on = [
    google_project_service.enabled_apis,
    google_service_account.datadog_gcp_service_account,
  ]
}

# Assign roles to the service account in all explicit projects
resource "google_project_iam_member" "datadog_gcp_service_account_project_roles" {
  for_each = {
    for combo in setproduct(local.project_ids, local.roles_to_assign) :
    "${combo[0]}-${combo[1]}" => { project_id = combo[0], role = combo[1] }
  }

  project = each.value.project_id
  role    = each.value.role
  member  = "serviceAccount:${google_service_account.datadog_gcp_service_account.email}"

  depends_on = [
    google_project_service.enabled_apis,
    google_service_account.datadog_gcp_service_account,
  ]
}

# Assign roles to the service account in all folders
resource "google_folder_iam_member" "datadog_gcp_service_account_folder_roles" {
  for_each = {
    for combo in setproduct(local.folder_ids, local.roles_to_assign) :
    "${combo[0]}-${combo[1]}" => { folder_id = combo[0], role = combo[1] }
  }

  folder = each.value.folder_id
  role   = each.value.role
  member = "serviceAccount:${google_service_account.datadog_gcp_service_account.email}"

  depends_on = [
    google_project_service.enabled_apis,
    google_service_account.datadog_gcp_service_account,
  ]
}

# Register the integration with Datadog
resource "datadog_integration_gcp_sts" "datadog_integration" {
  depends_on = [
    google_project_service.enabled_apis,
    google_service_account.datadog_gcp_service_account,
    google_service_account_iam_member.datadog_gcp_service_account_token_creator,
    google_project_iam_member.datadog_gcp_service_account_project_roles,
    google_folder_iam_member.datadog_gcp_service_account_folder_roles,
  ]

  client_email                 = google_service_account.datadog_gcp_service_account.email
  automute                     = true
  resource_collection_enabled  = true
  is_per_project_quota_enabled = true
  is_global_location_enabled   = false
  metric_namespace_configs     = []
  monitored_resource_configs   = []
  account_tags                 = []
  region_filter_configs        = []
}
"""


# The Dataflow log-forwarding pipeline, written to datadog-gcp-log-forwarding.tf when
# --enable-log-forwarding is given. Same shape as the dd-gcp-log-forwarding skill's template
# (the pipeline IS the product; it is not reimplemented): a dedicated Datadog API key, a
# service account, a GCS staging bucket, the Pub/Sub topic/subscription and dead-letter queue,
# Secret Manager storage, and the log sinks on the chosen scopes feeding google_dataflow_job.
# The file reuses this project's google/datadog providers and local.datadog_site; its own
# locals are log_forwarding_-prefixed so they never collide with the integration's.
# Empty folder/project lists are fine: the for_each sinks just create zero instances.
#
# IMPORTANT, disclosed up front (SKILL.md Important Notes): the dedicated datadog_api_key's
# value is recorded in Terraform state (the provider returns the created key) and, through
# secret_data, again in the Secret Manager version - the same class of value as Azure's LFO
# API key. The Phase 1 encrypted remote backend gate exists for exactly this file.
_LOG_FORWARDING_TEMPLATE = """\
# Datadog GCP log forwarding — generated by tf.py gen --enable-log-forwarding (do not edit; regenerate).
# A Dataflow pipeline running Google's Cloud_PubSub_to_Datadog template, fed by Cloud Logging
# sinks on the chosen scopes through Pub/Sub, with a dead-letter queue, a GCS staging bucket,
# and a dedicated Datadog API key in Secret Manager. Reuses this project's providers and
# local.datadog_site; every local here is log_forwarding_-prefixed.

# The dedicated forwarding key: separate from DD_API_KEY (which only authenticates the
# provider), created by Terraform, and its value IS recorded in state (see Important Notes in
# SKILL.md) - covered by the same encrypted-remote-backend rule as any other secret in state.
resource "datadog_api_key" "logs_export" {
  name = "export-logs-to-datadog-api-key"
}

locals {
  log_forwarding_host_project = "@@LOGS_HOST_PROJECT@@"
  log_forwarding_region       = "@@LOGS_REGION@@"

  # The scopes whose logs are forwarded. Independent of the integration's monitored scope:
  # a subset or superset is fine, but never both a folder and a project inside it - the
  # folder sink already exports that project's logs, and the overlap doubles ingestion.
  log_forwarding_folder_ids  = <LOGS_FOLDERS>
  log_forwarding_project_ids = <LOGS_PROJECTS>

  log_forwarding_resource_name_prefix = "export-logs-to-datadog"
  log_forwarding_bucket_prefix        = "dataflow-temp"

  log_forwarding_max_workers            = <LOGS_MAX_WORKERS>
  log_forwarding_batch_size             = <LOGS_BATCH_SIZE>
  log_forwarding_parallelism            = <LOGS_PARALLELISM>
  log_forwarding_machine_type           = <LOGS_MACHINE_TYPE>
  log_forwarding_enable_dataflow_prime   = <LOGS_DATAFLOW_PRIME>
  log_forwarding_enable_streaming_engine = <LOGS_STREAMING_ENGINE>
  # Dataflow launches workers on the default network when both are null; the subnetwork is
  # always set explicitly (check-logs-network resolved it) because a default network may have
  # been converted to custom mode while keeping its name.
  log_forwarding_network          = null
  log_forwarding_subnetwork       = "@@LOGS_SUBNETWORK@@"
  log_forwarding_ip_configuration = <LOGS_IP_CONFIGURATION>

  log_forwarding_inclusion_filter  = <LOGS_INCLUSION_FILTER>
  log_forwarding_exclusion_filters = <LOGS_EXCLUSION_FILTERS>

  log_forwarding_bucket_name             = "${local.log_forwarding_bucket_prefix}-${local.log_forwarding_host_project}"
  log_forwarding_pubsub_topic_id        = "${local.log_forwarding_resource_name_prefix}-topic"
  log_forwarding_pubsub_dlq_topic_id    = "${local.log_forwarding_resource_name_prefix}-dlq"
  log_forwarding_secret_manager_name    = "${local.log_forwarding_resource_name_prefix}-api-key"
  log_forwarding_dataflow_job_name      = "${local.log_forwarding_resource_name_prefix}-job"
  log_forwarding_log_sink_name          = "${local.log_forwarding_resource_name_prefix}-log-sink"
  log_forwarding_datadog_intake_url     = "https://http-intake.logs.${local.datadog_site}"
}

resource "google_project_service" "log_forwarding_iam" {
  project            = local.log_forwarding_host_project
  service            = "iam.googleapis.com"
  disable_on_destroy = false
}

resource "google_service_account" "dataflow_service_account" {
  account_id   = "export-logs-to-datadog-sa"
  display_name = "Datadog Dataflow Service Account"
  project      = local.log_forwarding_host_project

  depends_on = [google_project_service.log_forwarding_iam]
}

resource "google_project_service" "log_forwarding_dataflow" {
  project            = local.log_forwarding_host_project
  service            = "dataflow.googleapis.com"
  disable_on_destroy = false
}

resource "google_project_service" "log_forwarding_pubsub" {
  project            = local.log_forwarding_host_project
  service            = "pubsub.googleapis.com"
  disable_on_destroy = false
}

resource "google_project_service" "log_forwarding_secretmanager" {
  project            = local.log_forwarding_host_project
  service            = "secretmanager.googleapis.com"
  disable_on_destroy = false
}

resource "google_storage_bucket" "dataflow_temp" {
  project  = local.log_forwarding_host_project
  name     = local.log_forwarding_bucket_name
  location = local.log_forwarding_region

  soft_delete_policy {
    retention_duration_seconds = 0
  }
}

resource "google_storage_bucket_iam_member" "dataflow_temp_admin" {
  bucket = google_storage_bucket.dataflow_temp.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.dataflow_service_account.email}"
}

resource "google_pubsub_topic" "logs" {
  project = local.log_forwarding_host_project
  name    = local.log_forwarding_pubsub_topic_id

  depends_on = [google_project_service.log_forwarding_pubsub]
}

resource "google_pubsub_subscription" "logs" {
  project = local.log_forwarding_host_project
  name    = "${local.log_forwarding_pubsub_topic_id}-subscription"
  topic   = google_pubsub_topic.logs.name
}

resource "google_pubsub_subscription_iam_member" "subscriber" {
  project      = local.log_forwarding_host_project
  subscription = google_pubsub_subscription.logs.name
  role         = "roles/pubsub.subscriber"
  member       = "serviceAccount:${google_service_account.dataflow_service_account.email}"
}

resource "google_pubsub_subscription_iam_member" "viewer" {
  project      = local.log_forwarding_host_project
  subscription = google_pubsub_subscription.logs.name
  role         = "roles/pubsub.viewer"
  member       = "serviceAccount:${google_service_account.dataflow_service_account.email}"
}

resource "google_pubsub_topic" "dead_letter" {
  project = local.log_forwarding_host_project
  name    = local.log_forwarding_pubsub_dlq_topic_id

  depends_on = [google_project_service.log_forwarding_pubsub]
}

resource "google_pubsub_topic_iam_member" "dead_letter_publisher" {
  project = local.log_forwarding_host_project
  topic   = google_pubsub_topic.dead_letter.name
  role    = "roles/pubsub.publisher"
  member  = "serviceAccount:${google_service_account.dataflow_service_account.email}"
}

resource "google_pubsub_subscription" "dead_letter" {
  project = local.log_forwarding_host_project
  name    = "${local.log_forwarding_pubsub_dlq_topic_id}-subscription"
  topic   = google_pubsub_topic.dead_letter.name

  # Nothing consumes this subscription and publishing does not count as activity, so without
  # this the default 31-day inactivity expiry deletes it and later failed logs are dropped.
  expiration_policy {
    ttl = ""
  }
}

resource "google_pubsub_subscription_iam_member" "dead_letter_subscriber" {
  project      = local.log_forwarding_host_project
  subscription = google_pubsub_subscription.dead_letter.name
  role         = "roles/pubsub.subscriber"
  member       = "serviceAccount:${google_service_account.dataflow_service_account.email}"
}

resource "google_pubsub_subscription_iam_member" "dead_letter_viewer" {
  project      = local.log_forwarding_host_project
  subscription = google_pubsub_subscription.dead_letter.name
  role         = "roles/pubsub.viewer"
  member       = "serviceAccount:${google_service_account.dataflow_service_account.email}"
}

resource "google_secret_manager_secret" "datadog_api_key" {
  project   = local.log_forwarding_host_project
  secret_id = local.log_forwarding_secret_manager_name

  replication {
    auto {}
  }

  depends_on = [google_project_service.log_forwarding_secretmanager]
}

# This puts the dedicated key's value in state (see the datadog_api_key note above and
# SKILL.md Important Notes) - the provider cannot create a key without returning it.
resource "google_secret_manager_secret_version" "datadog_api_key" {
  secret      = google_secret_manager_secret.datadog_api_key.id
  secret_data = datadog_api_key.logs_export.key
}

resource "google_secret_manager_secret_iam_member" "datadog_api_key_accessor" {
  project   = local.log_forwarding_host_project
  secret_id = google_secret_manager_secret.datadog_api_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.dataflow_service_account.email}"
}

resource "google_project_iam_member" "dataflow_worker" {
  project = local.log_forwarding_host_project
  role    = "roles/dataflow.worker"
  member  = "serviceAccount:${google_service_account.dataflow_service_account.email}"
}

resource "google_logging_project_sink" "datadog" {
  for_each = toset(local.log_forwarding_project_ids)

  project     = each.value
  name        = local.log_forwarding_log_sink_name
  destination = "pubsub.googleapis.com/${google_pubsub_topic.logs.id}"

  filter = local.log_forwarding_inclusion_filter

  dynamic "exclusions" {
    for_each = local.log_forwarding_exclusion_filters
    content {
      name   = exclusions.value.name
      filter = exclusions.value.filter
    }
  }

  unique_writer_identity = true
}

resource "google_pubsub_topic_iam_member" "log_sink_publisher_project" {
  for_each = toset(local.log_forwarding_project_ids)

  project = local.log_forwarding_host_project
  topic   = google_pubsub_topic.logs.name
  role    = "roles/pubsub.publisher"
  member  = google_logging_project_sink.datadog[each.key].writer_identity
}

resource "google_logging_folder_sink" "datadog" {
  for_each = toset(local.log_forwarding_folder_ids)

  folder           = each.value
  name             = local.log_forwarding_log_sink_name
  destination      = "pubsub.googleapis.com/${google_pubsub_topic.logs.id}"
  include_children = true

  filter = local.log_forwarding_inclusion_filter

  dynamic "exclusions" {
    for_each = local.log_forwarding_exclusion_filters
    content {
      name   = exclusions.value.name
      filter = exclusions.value.filter
    }
  }
}

resource "google_pubsub_topic_iam_member" "log_sink_publisher_folder" {
  for_each = toset(local.log_forwarding_folder_ids)

  project = local.log_forwarding_host_project
  topic   = google_pubsub_topic.logs.name
  role    = "roles/pubsub.publisher"
  member  = google_logging_folder_sink.datadog[each.key].writer_identity
}

resource "google_dataflow_job" "datadog_export" {
  project               = local.log_forwarding_host_project
  name                  = local.log_forwarding_dataflow_job_name
  template_gcs_path     = "gs://dataflow-templates-${local.log_forwarding_region}/latest/Cloud_PubSub_to_Datadog"
  temp_gcs_location     = "gs://${google_storage_bucket.dataflow_temp.name}"
  region                = local.log_forwarding_region
  service_account_email = google_service_account.dataflow_service_account.email
  max_workers           = local.log_forwarding_max_workers
  network               = local.log_forwarding_network
  subnetwork            = local.log_forwarding_subnetwork
  ip_configuration      = local.log_forwarding_ip_configuration

  parameters = {
    inputSubscription     = google_pubsub_subscription.logs.id
    url                   = local.log_forwarding_datadog_intake_url
    apiKeySource          = "SECRET_MANAGER"
    apiKeySecretId        = "${google_secret_manager_secret.datadog_api_key.id}/versions/latest"
    outputDeadletterTopic = google_pubsub_topic.dead_letter.id
    batchCount            = local.log_forwarding_batch_size
    parallelism           = local.log_forwarding_parallelism
  }

  additional_experiments = concat(
    local.log_forwarding_enable_dataflow_prime ? ["enable_prime"] : [],
    local.log_forwarding_enable_streaming_engine ? ["enable_streaming_engine"] : []
  )

  machine_type = local.log_forwarding_enable_dataflow_prime ? null : local.log_forwarding_machine_type

  depends_on = [
    google_project_service.log_forwarding_dataflow,
    google_storage_bucket_iam_member.dataflow_temp_admin,
    google_pubsub_subscription_iam_member.subscriber,
    google_pubsub_subscription_iam_member.viewer,
    google_pubsub_topic_iam_member.dead_letter_publisher,
    google_secret_manager_secret_version.datadog_api_key,
    google_secret_manager_secret_iam_member.datadog_api_key_accessor,
    google_project_iam_member.dataflow_worker,
  ]
}
"""

LOG_FORWARDING_FILE = "datadog-gcp-log-forwarding.tf"


def _hcl_string(value: str) -> str:
    """Render a string as an HCL literal, escaping what HCL would otherwise interpret:
    backslash, double quote, ${ (interpolation) and %{ (directive)."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("${", "$${").replace("%{", "%%{")
    return f'"{escaped}"'


def _hcl_list(values: list[str]) -> str:
    """Render a python list of ids as an HCL list literal."""
    if not values:
        return "[]"
    return "[" + ", ".join(f'"{v}"' for v in values) + "]"


def _hcl_object_list(entries: list[dict]) -> str:
    """Render a list of {name, filter} dicts as an HCL object list literal."""
    if not entries:
        return "[]"
    rendered = ", ".join(
        "{ name = %s, filter = %s }" % (_hcl_string(e["name"]), _hcl_string(e["filter"])) for e in entries
    )
    return "[" + rendered + "]"


def _split_ids(value: str) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def _strip_folder_prefix(folder: str) -> str:
    return folder.rsplit("/", 1)[-1]  # accept both `folders/123` and `123`


def cmd_gen(args: argparse.Namespace) -> None:
    if not args.host_project:
        _die("--host-project is required")
    _validate_host_project(args.host_project)
    if not args.principal:
        _die("--principal is required (fetch it with: scripts/tf.py delegate)")
    _validate_principal(args.principal)

    folders = [_strip_folder_prefix(f) for f in _split_ids(args.folders)]
    for folder in folders:
        if not folder.isdigit():
            _die(f"folder ids must be numeric (got {folder!r}; 'folders/123' and '123' both work)")
    projects = _split_ids(args.projects)
    for project in projects:
        if not re.fullmatch(_GCP_PROJECT_ID_RE, project):
            _die(f"project ids must be GCP project ids (got {project!r})")

    if not folders and not projects:
        _die("at least one monitored project or folder is required (--projects or --folders)")
    if folders and not projects and not args.allow_empty_projects:
        _die(
            "folders were given but no projects: folder-level IAM is inherited by every descendant "
            "project, but API enablement is per-project, so an empty project list ships an "
            "integration that collects nothing. Run 'python3 scripts/discover.py expand-folders "
            f"--folders {','.join(folders)}' and pass the expanded project ids as --projects. "
            "Pass --allow-empty-projects only if the folders genuinely contain no projects."
        )

    if args.sa_id is not None:
        if not args.sa_id or '"' in args.sa_id:
            _die("--sa-id must be a non-empty id without double quotes")

    log_forwarding_content = None
    backend_block = ""
    if args.enable_log_forwarding:
        log_forwarding_content = _render_log_forwarding(args, folders, projects)
        if not args.backend_bucket:
            _die(
                "--enable-log-forwarding needs --backend-bucket: the dedicated API key the "
                "pipeline file creates IS recorded in Terraform state, so state goes to an "
                "encrypted, access-controlled GCS remote backend - run scripts/gcp.py "
                "setup-backend first (it creates the bucket and prints the flag values)"
            )
    if args.backend_bucket:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-_.]{1,62}[a-z0-9]", args.backend_bucket):
            _die(f"--backend-bucket: {args.backend_bucket!r} is not a valid GCS bucket name")
        prefix = args.backend_prefix or "dd-gcp-integration"
        if '"' in prefix:
            _die("--backend-prefix must not contain double quotes")
        backend_block = (
            "  # State is remote, encrypted at rest and access-controlled - not a local file. "
            "Mandatory when\n  # log forwarding is on: the dedicated API key it creates is "
            "recorded in state (see\n  # datadog-gcp-log-forwarding.tf).\n"
            "  backend \"gcs\" {\n"
            f"    bucket = \"{args.backend_bucket}\"\n"
            f"    prefix = \"{prefix}\"\n"
            "  }\n"
        )

    content = (
        _TEMPLATE
        .replace("@@SITE@@", args.site)
        .replace("@@HOST_PROJECT@@", args.host_project)
        .replace("@@PRINCIPAL@@", args.principal)
        .replace("@@SA_ID@@", args.sa_id)
        .replace("@@FOLDER_IDS@@", _hcl_list(folders))
        .replace("@@PROJECT_IDS@@", _hcl_list(projects))
        .replace("@@BACKEND_BLOCK@@", backend_block)
    )

    # Sanity: no placeholder may survive
    if re.search(r"<[A-Z_]+>", content):
        _die("internal error: a placeholder survived generation", 3)
    if "@@" in content:
        _die("internal error: an @@-marker survived generation", 3)

    out_dir = pathlib.Path(args.dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "main.tf"

    stale_log_path = out_dir / LOG_FORWARDING_FILE
    if stale_log_path.exists() and not args.enable_log_forwarding:
        _die(
            f"{stale_log_path} exists from a previous --enable-log-forwarding run, but this "
            "generate is metrics-only: Terraform would keep loading the pipeline file and "
            "provisioning log forwarding"
            + ("" if args.backend_bucket else
               " - whose dedicated API key is recorded in state, which this run's main.tf would "
               "no longer place on the encrypted remote backend")
            + ". Re-run with --enable-log-forwarding --backend-bucket <bucket> to regenerate it, "
            "or delete the file by hand - and review the destroy that implies in the next plan", 1
        )

    if out_path.exists() and not args.force:
        _die(f"{out_path} already exists — pass --force to overwrite", 2)

    out_path.write_text(content)

    print(
        f"✓ wrote {out_path} "
        f"(site {args.site} · host project {args.host_project} · "
        f"{len(projects)} project(s) · {len(folders)} folder(s))"
    )
    if log_forwarding_content is not None:
        log_path = out_dir / LOG_FORWARDING_FILE
        if log_path.exists() and not args.force:
            out_path.unlink()  # main.tf was rewritten above; do not leave the pair half-updated
            _die(f"{log_path} already exists — pass --force to overwrite both files", 2)
        log_path.write_text(log_forwarding_content)
        print(f"✓ wrote {log_path} (Dataflow pipeline in {args.logs_region})")
        print("  the dedicated forwarding API key this file creates IS recorded in Terraform state -")
        print("  see the encrypted remote backend note before apply")
    print("next: terraform init && terraform plan -out=tfplan   # then apply only after review")


def _render_log_forwarding(args: argparse.Namespace, integration_folders: list[str],
                           integration_projects: list[str]) -> str:
    """Render datadog-gcp-log-forwarding.tf from the user's --logs-* choices, defaulting the
    scopes to the integration's. Validation stops generation rather than shipping a pipeline
    that forwards nothing, double-exports overlapping scopes, or lands in the wrong network."""
    region = (args.logs_region or "").strip()
    if not re.fullmatch(r"[a-z][a-z0-9-]*", region):
        _die("--logs-region is required with --enable-log-forwarding (the GCP region for the "
             "Dataflow job and staging bucket, e.g. us-central1 - run check-logs-network first)")

    logs_folders = [_strip_folder_prefix(f) for f in _split_ids(args.logs_folders)]
    for folder in logs_folders:
        if not folder.isdigit():
            _die(f"--logs-folders: {folder!r} is not a numeric folder id")
    logs_projects = _split_ids(args.logs_projects)
    for project in logs_projects:
        if not re.fullmatch(_GCP_PROJECT_ID_RE, project):
            _die(f"--logs-projects: {project!r} is not a GCP project id")
    if not logs_folders and not logs_projects:
        # a pipeline with no sinks forwards nothing; default to the integration's scope
        if integration_folders or integration_projects:
            logs_folders = integration_folders
            logs_projects = integration_projects
            print(f"note: log forwarding defaults to the integration's scope "
                  f"({len(logs_projects)} project(s), {len(logs_folders)} folder(s))", file=sys.stderr)
        else:
            _die("log forwarding needs scopes to forward from: pass --logs-projects or --logs-folders")

    host_project = (args.logs_host_project or args.host_project).strip()
    if not re.fullmatch(_GCP_PROJECT_ID_RE, host_project):
        _die(f"--logs-host-project: {host_project!r} is not a GCP project id")

    subnetwork = (args.logs_subnetwork or "").strip()
    if not subnetwork:
        _die("--logs-subnetwork is required with --enable-log-forwarding (check-logs-network "
             "resolves it, e.g. regions/us-central1/subnetworks/default)")
    if '"' in subnetwork:
        _die("--logs-subnetwork must not contain double quotes")
    if args.logs_ip_configuration not in (None, "", "WORKER_IP_PRIVATE"):
        _die("--logs-ip-configuration must be WORKER_IP_PRIVATE or omitted (null)")

    exclusions = []
    for entry in args.logs_exclusion_filter or []:
        if "=" not in entry:
            _die(f"--logs-exclusion-filter entries must be name=filter (got {entry!r})")
        name, _, rule = entry.partition("=")
        name = name.strip()
        if not name or '"' in name:
            _die(f"--logs-exclusion-filter name must be non-empty without quotes (got {name!r})")
        exclusions.append({"name": name, "filter": rule.strip()})

    for value, flag in ((args.logs_max_workers, "--logs-max-workers"),
                        (args.logs_batch_size, "--logs-batch-size"),
                        (args.logs_parallelism, "--logs-parallelism")):
        if value < 1:
            _die(f"{flag} must be >= 1")
    machine_type = args.logs_machine_type.strip() if args.logs_machine_type else ""
    if machine_type and '"' in machine_type:
        _die("--logs-machine-type must not contain double quotes")

    content = (
        _LOG_FORWARDING_TEMPLATE
        .replace("@@LOGS_HOST_PROJECT@@", host_project)
        .replace("@@LOGS_REGION@@", region)
        .replace("<LOGS_FOLDERS>", _hcl_list(logs_folders))
        .replace("<LOGS_PROJECTS>", _hcl_list(logs_projects))
        .replace("<LOGS_MAX_WORKERS>", str(args.logs_max_workers))
        .replace("<LOGS_BATCH_SIZE>", str(args.logs_batch_size))
        .replace("<LOGS_PARALLELISM>", str(args.logs_parallelism))
        .replace("<LOGS_MACHINE_TYPE>", _hcl_string(machine_type) if machine_type else "null")
        .replace("<LOGS_DATAFLOW_PRIME>", "true" if args.logs_dataflow_prime else "false")
        .replace("<LOGS_STREAMING_ENGINE>", "true" if args.logs_streaming_engine else "false")
        .replace("@@LOGS_SUBNETWORK@@", subnetwork)
        .replace("<LOGS_IP_CONFIGURATION>",
                  '"WORKER_IP_PRIVATE"' if args.logs_ip_configuration else "null")
        .replace("<LOGS_INCLUSION_FILTER>", _hcl_string(args.logs_inclusion_filter.strip()))
        .replace("<LOGS_EXCLUSION_FILTERS>", _hcl_object_list(exclusions))
    )
    if "@@" in content or re.search(r"<[A-Z_]+>", content):
        _die("internal error: a marker survived log-forwarding generation", 3)
    return content


# ---------------------------------------------------------------------------
# precheck subcommand
# ---------------------------------------------------------------------------

def _run(cmd: list, **kwargs) -> "subprocess.CompletedProcess":
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


# IAM resources the integration template creates (tf.py gen and references/terraform.md).
_INTEGRATION_RESOURCES = {
    ("google_service_account", "datadog_gcp_service_account"),
    ("google_project_iam_member", "datadog_gcp_service_account_project_roles"),
    ("google_project_iam_member", "datadog_host_project_browser"),
    ("google_folder_iam_member", "datadog_gcp_service_account_folder_roles"),
    ("google_service_account_iam_member", "datadog_gcp_service_account_token_creator"),
    ("google_project_service", "enabled_apis"),
    ("google_project_service", "host_project_iam_apis"),
}


def _has_tf_files(dir_path: pathlib.Path) -> bool:
    return any(dir_path.glob("*.tf")) or any(dir_path.glob("*.tf.json"))


def _default_precheck_dir() -> pathlib.Path:
    """The standalone project tf.py gen writes, else the current project, else the gen default."""
    standalone = pathlib.Path("./dd-gcp-integration")
    if _has_tf_files(standalone):
        return standalone
    if _has_tf_files(pathlib.Path(".")):
        return pathlib.Path(".")
    return standalone


def _resource_type_name(address: str) -> tuple[str, str] | None:
    """Split a `terraform state list` address into (type, name); None for data sources."""
    addr = re.sub(r"^(module\.[^.\[]+(\[[^\]]*\])?\.)+", "", address)
    m = re.fullmatch(r"([A-Za-z0-9_]+)\.([A-Za-z0-9_-]+)(\[.*\])?", addr)
    if not m or m.group(1) == "data":
        return None
    return m.group(1), m.group(2)


def _state_resources(module: dict):
    """Walk Terraform's JSON state, including resources in nested modules."""
    yield from module.get("resources", [])
    for child in module.get("child_modules", []):
        yield from _state_resources(child)


def _registration_matches(values: dict, dd: dict, host_project: str) -> bool:
    """Match the actual Datadog account; labels alone do not establish ownership."""
    if dd["registered"]:
        if dd.get("config_id") and values.get("id"):
            return values["id"] == dd["config_id"]
        return bool(dd.get("client_email")) and values.get("client_email") == dd["client_email"]
    # A registration removed from Datadog still identifies this host's local resources.
    email = values.get("client_email")
    return isinstance(email, str) and email.endswith(f"@{host_project}.iam.gserviceaccount.com")


def _check_local_state(dir_path: pathlib.Path, host_project: str, dd: dict) -> dict:
    if not _has_tf_files(dir_path):
        return {
            "configured": False, "has_state": False, "has_registration": False,
            "has_integration_resources": False, "addresses": [],
        }

    env = {**os.environ, "TF_IN_AUTOMATION": "1"}

    # init quietly — a project is "present" if it has configuration; .terraform/ may simply
    # not exist yet on a fresh clone with a remote backend.
    init = _run(["terraform", "init", "-input=false"], cwd=str(dir_path), env=env)
    if init.returncode != 0:
        # init failure is a hard failure — we can't proceed
        _die(f"terraform init failed:\n{init.stderr.strip()}")

    state = _run(["terraform", "state", "list"], cwd=str(dir_path), env=env)
    output = state.stdout.strip()
    stderr = state.stderr.strip()

    # Empty state conditions
    empty_patterns = ["No state file", "Backend initialization required", "no state"]
    is_empty = (
        state.returncode != 0
        and any(p.lower() in stderr.lower() for p in empty_patterns)
    ) or (state.returncode == 0 and not output)

    if state.returncode != 0 and not is_empty:
        _die(f"terraform state list failed (possible backend/auth problem) — do NOT treat this "
             f"as 'nothing exists':\n{stderr}")

    addresses = [a for a in output.splitlines() if a] if output else []
    resources = [r for r in map(_resource_type_name, addresses) if r]
    registration_addresses = {
        address for address in addresses
        if (parsed := _resource_type_name(address)) and parsed[0] == "datadog_integration_gcp_sts"
    }
    has_registration = False
    if registration_addresses:
        shown = _run(["terraform", "show", "-json"], cwd=str(dir_path), env=env)
        if shown.returncode != 0:
            _die("terraform show -json failed — cannot verify the local registration's identity")
        try:
            root = json.loads(shown.stdout).get("values", {}).get("root_module", {})
            has_registration = any(
                resource.get("mode") == "managed"
                and resource.get("type") == "datadog_integration_gcp_sts"
                and resource.get("address") in registration_addresses
                and _registration_matches(resource.get("values", {}), dd, host_project)
                for resource in _state_resources(root)
            )
        except (ValueError, AttributeError, TypeError):
            # State JSON can contain sensitive values: never include it in diagnostics.
            _die("terraform show -json returned invalid state — cannot verify registration identity")
    has_integration_resources = has_registration or any(r in _INTEGRATION_RESOURCES for r in resources)
    return {
        "configured": True,
        "has_state": bool(addresses),
        "has_registration": has_registration,
        "has_integration_resources": has_integration_resources,
        "addresses": addresses,
    }


def _check_datadog_api(site: str, host_project: str, sa_id: str) -> dict:
    """Look for an existing registration from this host project.

    Prefer an exact client_email match for the requested service account. A
    client_email in the same host project (any service-account name) still means the project
    is already integrated — through a manual setup or a different tool — and must be surfaced,
    not silently re-created.

    Endpoint: GET /api/v2/integration/gcp/accounts —
    https://docs.datadoghq.com/api/latest/gcp-integration/#list-all-gcp-sts-enabled-service-accounts
    """
    _, api_key, app_key = _dd_env()
    url = f"https://api.{site}/api/v2/integration/gcp/accounts"
    body, status = _curl(url, api_key, app_key)

    if status == "404":
        # An org that has never configured a GCP STS account can answer the accounts listing
        # with 404 "Datadog GCP Integration not found" instead of 200 with an empty array.
        # That is "not registered", not a failure. Everything else (401/403/5xx) stays fatal
        # so a permission or transport problem is never mistaken for a clean install.
        print("• accounts listing returned 404 — treating it as 'no GCP accounts configured'",
              file=sys.stderr)
        return {"registered": False, "config_id": None, "client_email": None}

    if status != "200":
        print(f"✗ Datadog API returned HTTP {status} — do NOT assume 'not connected':", file=sys.stderr)
        if body:
            print(f"  Response: {body[:200]}", file=sys.stderr)
        sys.exit(1)

    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        _die(f"Datadog API returned invalid JSON: {exc}")

    expected = f"{sa_id}@{host_project}.iam.gserviceaccount.com"
    host_domain = f"@{host_project}.iam.gserviceaccount.com"
    match = None
    for entry in data.get("data", []):
        email = entry.get("attributes", {}).get("client_email", "")
        if email == expected:
            match = entry
            break
        if match is None and email.endswith(host_domain):
            match = entry  # Keep the fallback, but search for the requested account first.

    if not match:
        return {"registered": False, "config_id": None, "client_email": None}

    return {
        "registered": True,
        "config_id": match.get("id"),
        "client_email": match.get("attributes", {}).get("client_email"),
    }


def _check_gcp_service_account(host_project: str, sa_id: str) -> dict:
    """Probe for the service account in the host project via the same credential chain as discover.py.

    Returns {"email", "exists", "error"} — exists is None when the probe could not run.
    """
    email = f"{sa_id}@{host_project}.iam.gserviceaccount.com"
    try:
        token = discover.resolve_token()
        request = urllib.request.Request(
            f"https://iam.googleapis.com/v1/projects/{host_project}/serviceAccounts/{email}"
        )
        request.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                response.read()
            return {"email": email, "exists": True, "error": None}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace") if exc.fp else ""
            if exc.code == 404:
                return {"email": email, "exists": False, "error": None}
            return {"email": email, "exists": None, "error": f"HTTP {exc.code}: {detail[:200]}"}
    except discover.DiscoveryError as exc:
        return {"email": email, "exists": None, "error": str(exc)[:200]}
    except Exception as exc:  # noqa: BLE001 — the probe is informational, never fatal
        return {"email": email, "exists": None, "error": str(exc)[:200]}


def _decide_action(local: dict, dd: dict, gcp_sa: dict) -> tuple[str, str]:
    registered = dd["registered"]
    has_registration = local["has_registration"]

    if registered and has_registration:
        return "update_in_place", "Integration exists in both Datadog and local Terraform state."

    if registered:
        return "import_needed", (
            f"Integration already registered in Datadog (config_id={dd['config_id']}); "
            "nothing to do — the account is connected."
        )

    # Only this integration's own resources count; unrelated resources in a shared project
    # mean nothing about it, and are never a reason to destroy anything.
    if local["has_integration_resources"]:
        return "partial_rollback", (
            "Local Terraform state has resources from this integration but the service account "
            "is not registered in Datadog; the plan re-creates the registration."
        )

    # clean_install candidate
    if gcp_sa.get("exists") is True:
        return "sa_collision", (
            f"Service account '{gcp_sa['email']}' already exists in the host project but the "
            "integration is not registered; choose a different --sa-id or import the existing "
            "service account."
        )

    return "clean_install", "No prior integration found; ready for a fresh terraform apply."


def cmd_precheck(args: argparse.Namespace) -> None:
    _validate_host_project(args.host_project)
    site, _, _ = _dd_env()

    dir_path = pathlib.Path(args.dir) if args.dir else _default_precheck_dir()

    print(f"Querying Datadog API for {args.sa_id}@{args.host_project}.iam.gserviceaccount.com ...",
          file=sys.stderr)
    dd = _check_datadog_api(site, args.host_project, args.sa_id)

    print(f"Checking local Terraform state in {dir_path} ...", file=sys.stderr)
    local = _check_local_state(dir_path, args.host_project, dd)

    print(f"Probing GCP service account '{args.sa_id}' in project {args.host_project} ...",
          file=sys.stderr)
    gcp_sa = _check_gcp_service_account(args.host_project, args.sa_id)

    action, message = _decide_action(local, dd, gcp_sa)

    result = {
        "host_project": args.host_project,
        "dir": str(dir_path),
        "local": local,
        "datadog": dd,
        "gcp_sa": gcp_sa,
        "action": action,
        "message": message,
    }

    print(json.dumps(result))

    # Human-readable summary to stderr
    print("", file=sys.stderr)
    print(f"  dir     : {dir_path}", file=sys.stderr)
    print(f"  local   : configured={local['configured']} has_state={local['has_state']} "
          f"has_registration={local['has_registration']}", file=sys.stderr)
    print(f"  datadog : registered={dd['registered']} config_id={dd['config_id']}", file=sys.stderr)
    print(f"  gcp_sa  : exists={gcp_sa['exists']} email={gcp_sa['email']}", file=sys.stderr)
    print(f"  action  : {action}", file=sys.stderr)
    print(f"  message : {message}", file=sys.stderr)


# ---------------------------------------------------------------------------
# CLI wiring
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(prog="tf.py", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    # --- delegate ---
    del_p = sub.add_parser("delegate", help="Fetch the org's Datadog delegate service-account email")
    del_p.set_defaults(func=cmd_delegate)

    # --- gen ---
    gen_p = sub.add_parser("gen", help="Emit main.tf for the Datadog GCP integration")
    gen_p.add_argument("--site", default="datadoghq.com")
    gen_p.add_argument("--host-project", required=True, dest="host_project",
                       help="project that holds the Datadog service account")
    gen_p.add_argument("--principal", required=True,
                       help="Datadog delegate service-account email (from: scripts/tf.py delegate)")
    gen_p.add_argument("--projects", default="",
                       help="comma-separated GCP project ids to monitor")
    gen_p.add_argument("--folders", default="",
                       help="comma-separated folder ids to monitor ('folders/123' or '123')")
    gen_p.add_argument("--sa-id", default="datadog-integration", dest="sa_id",
                       help="service account id (default datadog-integration)")
    gen_p.add_argument("--allow-empty-projects", action="store_true", dest="allow_empty_projects",
                       help="allow folders with no project list (normally an error: API "
                            "enablement is per-project)")
    gen_p.add_argument("--enable-log-forwarding", action="store_true", dest="enable_log_forwarding",
                       help="also emit datadog-gcp-log-forwarding.tf (Dataflow pipeline, Pub/Sub, "
                            "sinks, Secret Manager) - the dedicated API key it creates IS recorded in state")
    gen_p.add_argument("--logs-region", default="", dest="logs_region",
                       help="GCP region for the Dataflow job and staging bucket (required with "
                            "--enable-log-forwarding)")
    gen_p.add_argument("--logs-host-project", default="", dest="logs_host_project",
                       help="project hosting the pipeline (default: the integration host project)")
    gen_p.add_argument("--logs-projects", default="", dest="logs_projects",
                       help="comma-separated projects to forward logs from (default: the integration's)")
    gen_p.add_argument("--logs-folders", default="", dest="logs_folders",
                       help="comma-separated folders to forward logs from (default: the integration's)")
    gen_p.add_argument("--logs-subnetwork", default="", dest="logs_subnetwork",
                       help="worker subnetwork, e.g. regions/us-central1/subnetworks/default (required; "
                            "check-logs-network resolves it)")
    gen_p.add_argument("--logs-ip-configuration", default="", dest="logs_ip_configuration",
                       help="WORKER_IP_PRIVATE when org policy forbids external IPs (default: null)")
    gen_p.add_argument("--logs-inclusion-filter", default="", dest="logs_inclusion_filter",
                       help="Cloud Logging filter applied to every sink (empty forwards everything)")
    gen_p.add_argument("--logs-exclusion-filter", action="append", default=[], dest="logs_exclusion_filter",
                       metavar="NAME=FILTER",
                       help="named exclusion filter (repeatable), e.g. exclude-debug=severity=DEBUG")
    gen_p.add_argument("--logs-max-workers", type=int, default=5, dest="logs_max_workers",
                       help="maximum Dataflow worker VMs (default 5)")
    gen_p.add_argument("--logs-batch-size", type=int, default=100, dest="logs_batch_size",
                       help="log entries per batch sent to Datadog (default 100)")
    gen_p.add_argument("--logs-parallelism", type=int, default=1, dest="logs_parallelism",
                       help="processing parallelism factor (default 1)")
    gen_p.add_argument("--logs-machine-type", default="", dest="logs_machine_type",
                       help="worker machine type (default: auto-selected, null)")
    gen_p.add_argument("--logs-dataflow-prime", action="store_true", dest="logs_dataflow_prime",
                       help="use Dataflow Prime (default off)")
    gen_p.add_argument("--logs-streaming-engine", action=argparse.BooleanOptionalAction,
                       default=True, dest="logs_streaming_engine",
                       help="use Streaming Engine (default on; --no-logs-streaming-engine to disable)")
    gen_p.add_argument("--backend-bucket", default="", dest="backend_bucket",
                       help="GCS bucket for encrypted remote state (required with "
                            "--enable-log-forwarding: state then holds the dedicated API key)")
    gen_p.add_argument("--backend-prefix", default="", dest="backend_prefix",
                       help="state object prefix inside the bucket (default dd-gcp-integration)")
    gen_p.add_argument("--dir", default="./dd-gcp-integration")
    gen_p.add_argument("--force", action="store_true")
    gen_p.set_defaults(func=cmd_gen)

    # --- precheck ---
    pre_p = sub.add_parser("precheck", help="Check state before first apply")
    pre_p.add_argument("--host-project", required=True, dest="host_project")
    pre_p.add_argument(
        "--dir", default=None,
        help="Terraform project to inspect (default: ./dd-gcp-integration if it has .tf files, "
             "else the current directory if it does)",
    )
    pre_p.add_argument("--sa-id", default="datadog-integration", dest="sa_id")
    pre_p.set_defaults(func=cmd_precheck)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
