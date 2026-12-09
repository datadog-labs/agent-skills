#!/usr/bin/env bash
# azure-setup.sh — make an Azure subscription ready for Datadog Cloud Cost Management, via the az CLI.
#
# The decision tree lives HERE, not in the agent — zero agent questions:
#   1. The az CLI must be installed (exit 5 otherwise).
#   2. An az session signed in to the selected tenant: when the active session is for another
#      tenant, or there is none, `az login --tenant <TENANT>` signs in in the browser, bounded to
#      AZ_LOGIN_TIMEOUT seconds (default 120). Terraform's azurerm/azuread providers use this session.
#   3. The storage subscription must be reachable in that tenant (exit 7 otherwise).
#   4. The resource providers the setup needs (Microsoft.Storage, Microsoft.CostManagementExports)
#      are checked, not registered: registering changes the subscription, so the agent asks first and
#      `azure_ccm.py register-providers` registers them after a yes.
#
# Usage: azure-setup.sh --tenant TENANT_ID --subscription SUBSCRIPTION_ID
#
# Prints progress lines, then one JSON line on success:
#   {"tenant": ..., "subscription": ..., "user": ..., "unregistered_providers": [...]}
#
# Exit codes: 0 ok · 1 usage · 2 no Azure session for the tenant · 5 az or python3 missing ·
#             7 subscription not found or not accessible in the tenant
set -euo pipefail

log()  { printf '▸ %s\n' "$*"; }
ok()   { printf '✓ %s\n' "$*"; }
fail() { printf '✗ %s\n' "$*"; }

usage() {
  sed -n '2,/^set -euo pipefail$/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'
}

TENANT=""
SUBSCRIPTION=""
LOGIN_TIMEOUT="${AZ_LOGIN_TIMEOUT:-120}"
case "$LOGIN_TIMEOUT" in ''|*[!0-9]*) fail "AZ_LOGIN_TIMEOUT must be a number of seconds"; exit 1 ;; esac
while [ $# -gt 0 ]; do
  case "$1" in
    --tenant)       TENANT="${2:?}"; shift 2 ;;
    --subscription) SUBSCRIPTION="${2:?}"; shift 2 ;;
    -h|--help)      usage; exit 0 ;;
    *) fail "unknown argument: $1"; exit 1 ;;
  esac
done
GUID='^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'
printf '%s' "$TENANT" | grep -Eq "$GUID" || { fail "--tenant must be the tenant ID (a GUID)"; exit 1; }
printf '%s' "$SUBSCRIPTION" | grep -Eq "$GUID" || { fail "--subscription must be a subscription ID (a GUID)"; exit 1; }

command -v az >/dev/null 2>&1 || { fail "the Azure CLI is required — https://learn.microsoft.com/cli/azure/install-azure-cli"; exit 5; }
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

session_tenant() { az account show --query tenantId -o tsv 2>/dev/null || true; }

# --- 2. a session for the tenant ----------------------------------------------------------
if [ "$(session_tenant | tr 'A-F' 'a-f')" != "$(printf '%s' "$TENANT" | tr 'A-F' 'a-f')" ]; then
  log "signing in to Azure tenant $TENANT in the browser (az login --tenant), up to ${LOGIN_TIMEOUT}s"
  if bounded "$LOGIN_TIMEOUT" az login --tenant "$TENANT" --only-show-errors --output none; then
    :
  else
    rc=$?
    if [ "$rc" -eq 124 ]; then
      fail "the Azure sign-in did not finish within ${LOGIN_TIMEOUT} seconds"
      printf 'Sign in at https://portal.azure.com in this browser, then re-run: %q --tenant %q --subscription %q\n' \
        "$0" "$TENANT" "$SUBSCRIPTION"
    else
      fail "az login failed (exit $rc)"
    fi
    exit 2
  fi
fi

# --- 3. the subscription -------------------------------------------------------------------
az account set --subscription "$SUBSCRIPTION" --only-show-errors 2>/dev/null || {
  fail "subscription $SUBSCRIPTION was not found in tenant $TENANT, or this account cannot see it"
  exit 7
}
[ "$(session_tenant | tr 'A-F' 'a-f')" = "$(printf '%s' "$TENANT" | tr 'A-F' 'a-f')" ] || {
  fail "subscription $SUBSCRIPTION belongs to another tenant than $TENANT"
  exit 7
}
USER_NAME=$(az account show --query user.name -o tsv 2>/dev/null || true)
ok "Azure session ready — ${USER_NAME:-unknown user}, tenant $TENANT, subscription $SUBSCRIPTION"

# --- 4. resource providers (checked only) ---------------------------------------------------
UNREGISTERED=""
for ns in Microsoft.Storage Microsoft.CostManagementExports; do
  state=$(az provider show --namespace "$ns" --subscription "$SUBSCRIPTION" --query registrationState -o tsv 2>/dev/null || echo unknown)
  if [ "$state" = "Registered" ]; then
    ok "$ns is registered"
  else
    log "$ns is not registered ($state)"
    UNREGISTERED="${UNREGISTERED:+$UNREGISTERED,}\"$ns\""
  fi
done

printf '{"tenant":"%s","subscription":"%s","user":"%s","unregistered_providers":[%s]}\n' \
  "$TENANT" "$SUBSCRIPTION" "${USER_NAME:-}" "$UNREGISTERED"
