#!/usr/bin/env bash
# gcp-setup.sh — make a GCP project ready for Datadog Cloud Cost Management, via gcloud.
#
# The decision tree lives HERE, not in the agent — zero agent questions:
#   1. gcloud must be installed (exit 5 otherwise).
#   2. Google credentials: a signed-in gcloud account AND Application Default Credentials (what
#      Terraform's google provider uses). GOOGLE_APPLICATION_CREDENTIALS pointing at a file
#      counts as ADC. When either is missing, `gcloud auth login --update-adc` signs in once in
#      the browser and sets up both, bounded to GCP_LOGIN_TIMEOUT seconds (default 120).
#   3. The export project must be reachable with those credentials (exit 7 otherwise).
#   4. The BigQuery API: when it is not enabled, open its Console page
#      (https://console.cloud.google.com/marketplace/product/google/bigquery.googleapis.com)
#      for the project so the user clicks Enable, then wait until gcloud sees it enabled
#      (GCP_ENABLE_TIMEOUT seconds, default 300; exit 6 on timeout — re-run once enabled).
#   5. The BigQuery Data Transfer API: enabled with `gcloud services enable` (exit 8 on failure).
#   6. Its service agent (service-<project number>@gcp-sa-bigquerydatatransfer.iam.gserviceaccount.com),
#      which Google can create lazily: generated now so Terraform can grant it
#      roles/iam.serviceAccountTokenCreator on the Datadog service account (exit 8 on failure).
#
# Usage: gcp-setup.sh --project PROJECT_ID [--no-browser]
#   --project     the export project: it hosts the BigQuery billing export dataset
#   --no-browser  print the BigQuery page URL instead of opening it
#
# Prints progress lines, then one JSON line on success:
#   {"project": ..., "account": ..., "adc": "user|file", "apis": {"bigquery": "already_enabled|enabled_in_console",
#    "bigquerydatatransfer": "already_enabled|enabled"}, "transfer_agent": "service-...@gcp-sa-bigquerydatatransfer..."}
#
# Exit codes: 0 ok · 1 usage · 2 no Google credentials obtainable · 5 gcloud or python3 missing ·
#             6 the BigQuery API was not enabled in time · 7 project not found or not accessible ·
#             8 enabling the BigQuery Data Transfer API, or creating its service agent, failed
set -euo pipefail

log()  { printf '▸ %s\n' "$*"; }
ok()   { printf '✓ %s\n' "$*"; }
fail() { printf '✗ %s\n' "$*"; }

usage() {
  sed -n '2,/^set -euo pipefail$/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'
}

PROJECT=""
BROWSER=1
LOGIN_TIMEOUT="${GCP_LOGIN_TIMEOUT:-120}"
ENABLE_TIMEOUT="${GCP_ENABLE_TIMEOUT:-300}"
for value in "$LOGIN_TIMEOUT" "$ENABLE_TIMEOUT"; do
  case "$value" in ''|*[!0-9]*) fail "GCP_LOGIN_TIMEOUT / GCP_ENABLE_TIMEOUT must be numbers of seconds"; exit 1 ;; esac
done
while [ $# -gt 0 ]; do
  case "$1" in
    --project)    PROJECT="${2:?}"; shift 2 ;;
    --no-browser) BROWSER=0; shift ;;
    -h|--help)    usage; exit 0 ;;
    *) fail "unknown argument: $1"; exit 1 ;;
  esac
done
[ -n "$PROJECT" ] || { fail "--project is required"; exit 1; }
# Project IDs: 6-30 characters, lowercase letters, digits and hyphens, starting with a letter.
printf '%s' "$PROJECT" | grep -Eq '^[a-z][a-z0-9-]{4,28}[a-z0-9]$' \
  || { fail "'$PROJECT' is not a GCP project ID"; exit 1; }

command -v gcloud >/dev/null 2>&1 || { fail "the gcloud CLI is required — https://cloud.google.com/sdk/docs/install"; exit 5; }
command -v python3 >/dev/null 2>&1 || { fail "python3 is required to bound the browser sign-in"; exit 5; }

bounded() { # bounded SECONDS CMD... — run CMD, killing it after SECONDS (exit 124)
  python3 -c '
import subprocess, sys
try:
    result = subprocess.run(sys.argv[2:], timeout=int(sys.argv[1]))
except subprocess.TimeoutExpired:
    sys.exit(124)
except KeyboardInterrupt:
    sys.exit(130)
sys.exit(result.returncode)
' "$@"
}

open_url() { # open_url URL — open in the default browser, or just print it
  printf 'Open: %s\n' "$1"
  [ "$BROWSER" -eq 1 ] || return 0
  if command -v open >/dev/null 2>&1; then open "$1" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$1" >/dev/null 2>&1 || true
  fi
}

active_account() { gcloud auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null | head -1; }
user_ok()        { gcloud auth print-access-token >/dev/null 2>&1; }
adc_kind() { # adc_kind — "file" for a GOOGLE_APPLICATION_CREDENTIALS file, "user" for working ADC, else nothing
  if [ -n "${GOOGLE_APPLICATION_CREDENTIALS:-}" ] && [ -f "$GOOGLE_APPLICATION_CREDENTIALS" ]; then echo file; return; fi
  gcloud auth application-default print-access-token >/dev/null 2>&1 && echo user || true
}
api_enabled() { # api_enabled SERVICE — exit 0 when SERVICE is enabled on PROJECT
  [ -n "$(gcloud services list --enabled --project "$PROJECT" \
    --filter="config.name=$1" --format='value(config.name)' 2>/dev/null)" ]
}

# --- 1-2. credentials -----------------------------------------------------------------
ADC=$(adc_kind)
if ! user_ok || [ -z "$ADC" ]; then
  log "signing in to Google in the browser (gcloud auth login --update-adc), up to ${LOGIN_TIMEOUT}s"
  if bounded "$LOGIN_TIMEOUT" gcloud auth login --update-adc --brief; then
    :
  else
    rc=$?
    if [ "$rc" -eq 124 ]; then
      fail "the Google sign-in did not finish within ${LOGIN_TIMEOUT} seconds"
      printf 'Sign in at https://console.cloud.google.com in this browser, then re-run: %q --project %q\n' "$0" "$PROJECT"
    else
      fail "gcloud auth login failed (exit $rc)"
    fi
    exit 2
  fi
  ADC=$(adc_kind)
fi
user_ok && [ -n "$ADC" ] || { fail "no usable Google credentials after sign-in"; exit 2; }
ACCOUNT=$(active_account)
ok "Google credentials ready — ${ACCOUNT:-unknown account} (Terraform uses ${ADC} credentials)"

# --- 3. project -----------------------------------------------------------------------
gcloud projects describe "$PROJECT" --format='value(projectId)' >/dev/null 2>&1 || {
  fail "project $PROJECT was not found, or ${ACCOUNT:-this account} cannot see it"
  printf 'Check the project ID, or sign in as an account with access: gcloud auth login --update-adc\n'
  exit 7
}
ok "project $PROJECT is accessible"

# --- 4. BigQuery API, enabled by the user in the Console --------------------------------
if api_enabled bigquery.googleapis.com; then
  BQ=already_enabled
  ok "BigQuery API already enabled"
else
  log "the BigQuery API is not enabled on $PROJECT — click Enable on the page that opens"
  open_url "https://console.cloud.google.com/marketplace/product/google/bigquery.googleapis.com?project=$PROJECT"
  waited=0
  until api_enabled bigquery.googleapis.com; do
    if [ "$waited" -ge "$ENABLE_TIMEOUT" ]; then
      fail "the BigQuery API is still not enabled after ${ENABLE_TIMEOUT} seconds"
      printf 'Enable it on that page, then re-run: %q --project %q\n' "$0" "$PROJECT"
      exit 6
    fi
    sleep 5; waited=$((waited + 5))
  done
  BQ=enabled_in_console
  ok "BigQuery API enabled"
fi

# --- 5. BigQuery Data Transfer API, enabled with gcloud --------------------------------
if api_enabled bigquerydatatransfer.googleapis.com; then
  DT=already_enabled
  ok "BigQuery Data Transfer API already enabled"
else
  log "enabling the BigQuery Data Transfer API on $PROJECT"
  gcloud services enable bigquerydatatransfer.googleapis.com --project "$PROJECT" >/dev/null 2>&1 || {
    fail "could not enable the BigQuery Data Transfer API (needs serviceusage.services.enable on $PROJECT)"
    exit 8
  }
  DT=enabled
  ok "BigQuery Data Transfer API enabled"
fi

# --- 6. the Data Transfer service agent ------------------------------------------------
# generateServiceIdentity is idempotent: it returns the agent, creating it if Google has not yet.
# The access token goes to curl on stdin as a header, never on its command line.
AGENT=$(printf 'Authorization: Bearer %s\n' "$(gcloud auth print-access-token)" | curl -sS -X POST -H @- \
  -H 'Content-Type: application/json' -d '{}' \
  "https://serviceusage.googleapis.com/v1beta1/projects/$PROJECT/services/bigquerydatatransfer.googleapis.com:generateServiceIdentity" \
  | python3 -c '
import json, sys, time
try:
    body = json.load(sys.stdin)
except ValueError:
    sys.exit(1)
email = (body.get("response") or {}).get("email") or body.get("email")
print(email or "")
' 2>/dev/null || true)
if [ -z "$AGENT" ]; then
  NUMBER=$(gcloud projects describe "$PROJECT" --format='value(projectNumber)' 2>/dev/null || true)
  [ -n "$NUMBER" ] || { fail "could not create the BigQuery Data Transfer service agent for $PROJECT"; exit 8; }
  AGENT="service-${NUMBER}@gcp-sa-bigquerydatatransfer.iam.gserviceaccount.com"
  log "could not confirm the Data Transfer service agent; expecting $AGENT"
else
  ok "BigQuery Data Transfer service agent ready — $AGENT"
fi

printf '{"project":"%s","account":"%s","adc":"%s","apis":{"bigquery":"%s","bigquerydatatransfer":"%s"},"transfer_agent":"%s"}\n' \
  "$PROJECT" "${ACCOUNT:-}" "$ADC" "$BQ" "$DT" "$AGENT"
