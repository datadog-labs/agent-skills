#!/usr/bin/env bash
# List OCI profiles from ~/.oci/config, cross-referenced with the OCI tenancies
# already registered with Datadog, so the caller can pick profiles that are not
# yet integrated and skip the ones that are.
#
# Env inputs (required):
#   DD_SITE, DD_API_KEY, DD_APP_KEY
#
# Output: three labeled sections - "Already integrated", "Available", and
# "Incomplete". Each profile line is "<name>  tenancy=<ocid>  region=<region>".
# Exit codes: 0 on success (zero profiles is still success), 1 on hard errors
# (unreadable config, Datadog API non-200/404, missing credentials).
#
# https://docs.datadoghq.com/api/latest/oci-integration/#get-tenancy-configs

set -eu

cfg="$HOME/.oci/config"
if [ ! -r "$cfg" ]; then
  echo "no ~/.oci/config - go to the setup flow in Phase 1 of SKILL.md"
  exit 0
fi

: "${DD_SITE:?DD_SITE not set}"
: "${DD_API_KEY:?DD_API_KEY not set}"
: "${DD_APP_KEY:?DD_APP_KEY not set}"

# Ask Datadog which OCI tenancies are already registered via
# https://docs.datadoghq.com/api/latest/oci-integration/#get-tenancy-configs
# (GET /api/v2/integration/oci/tenancies). 404 means none; any other non-200 is
# a hard error and must not be treated as "nothing integrated" or the caller
# would silently offer to re-integrate an existing tenancy.
resp=$(printf 'DD-API-KEY: %s\nDD-APPLICATION-KEY: %s\n' "$DD_API_KEY" "$DD_APP_KEY" \
  | curl -sS -w '\n%{http_code}' -X GET -H @- \
      "https://api.${DD_SITE}/api/v2/integration/oci/tenancies")
dd_code=$(printf '%s' "$resp" | tail -1)
dd_body=$(printf '%s' "$resp" | sed '$d')

registered=""
case "$dd_code" in
  200)
    registered=$(printf '%s' "$dd_body" | python3 -I -c '
import json, sys
try:
    d = json.loads(sys.stdin.read())
except Exception:
    sys.exit(0)
for item in d.get("data", []):
    if item.get("type") == "oci_tenancy" and item.get("id"):
        print(item["id"])
')
    ;;
  404)
    : # no OCI tenancy currently integrated
    ;;
  *)
    echo "ERROR: Datadog tenancy lookup failed with HTTP $dd_code:" >&2
    printf '%s\n' "$dd_body" >&2
    exit 1
    ;;
esac

# Parse ~/.oci/config into one tab-separated line per profile. An OCI profile
# can contain a pass_phrase, so the file is never dumped - only the four fields
# that identify the profile are read out.
profiles=$(awk '
  /^\[/ { if (sec) emit(); sec=$0; gsub(/^\[|\]$/,"",sec); delete f; next }
  sec && /^[ \t]*[A-Za-z_]+[ \t]*=/ {
    k=$0; sub(/[ \t]*=.*/,"",k); gsub(/^[ \t]+|[ \t]+$/,"",k)
    v=$0; sub(/^[^=]*=[ \t]*/,"",v); gsub(/[ \t]+$/,"",v)
    f[k]=v
  }
  END { if (sec) emit() }
  function emit() {
    printf "%s\t%s\t%s\t%s\n", sec,
      (f["tenancy"] ? f["tenancy"] : "MISSING"),
      (f["region"]  ? f["region"]  : "MISSING"),
      (f["user"]    ? f["user"]    : "MISSING")
  }
' "$cfg")

integrated_out=""
available_out=""
incomplete_out=""
while IFS=$'\t' read -r name tenancy region user; do
  [ -z "$name" ] && continue
  line=$(printf '  %-20s tenancy=%s  region=%s' "$name" "$tenancy" "$region")
  if [ "$tenancy" = "MISSING" ] || [ "$region" = "MISSING" ] || [ "$user" = "MISSING" ]; then
    incomplete_out="${incomplete_out}${line}  (incomplete - missing fields)
"
  elif [ -n "$registered" ] && printf '%s\n' "$registered" | grep -qxF "$tenancy"; then
    integrated_out="${integrated_out}${line}
"
  else
    available_out="${available_out}${line}
"
  fi
done <<EOF
$profiles
EOF

echo "Profiles in ~/.oci/config:"
echo
if [ -n "$integrated_out" ]; then
  echo "Already integrated with Datadog (NOT selectable - do not re-integrate):"
  printf '%s' "$integrated_out"
  echo
fi
if [ -n "$available_out" ]; then
  echo "Available to integrate (select one or more):"
  printf '%s' "$available_out"
  echo
fi
if [ -n "$incomplete_out" ]; then
  echo "Incomplete profiles (fix ~/.oci/config before using):"
  printf '%s' "$incomplete_out"
  echo
fi
if [ -z "$integrated_out" ] && [ -z "$available_out" ] && [ -z "$incomplete_out" ]; then
  echo "(no profiles found)"
fi
