#!/bin/sh
# check-oci-profile.sh — validate one OCI CLI profile and print its identifiers.
#
# Reads OCI_CLI_PROFILE (default DEFAULT) and ~/.oci/config. An OCI profile can
# contain a pass_phrase, so the file is never dumped: only field names, their
# present/MISSING state, and the tenancy/user/region identifiers are printed.
#
# On success prints machine-readable lines:
#   PROFILE=...  TENANCY_OCID=...  USER_OCID=...  REGION=...
# and exits 0. Any incomplete, malformed, or unauthenticated profile exits 1.
#
# The `oci` CLI is optional: when it is absent, the authentication probe is
# skipped and terraform plan surfaces any auth error later.

set -eu

cfg="$HOME/.oci/config"
prof="${OCI_CLI_PROFILE:-DEFAULT}"

if [ ! -r "$cfg" ]; then
  printf '✗ check-oci-profile.sh: missing or unreadable %s\n' "$cfg" >&2
  exit 1
fi

# Read one key from the selected profile. Never prints the whole file.
field() {
  awk -v p="[$prof]" -v k="$1" '
    /^\[/ { inp = ($0 == p); next }
    inp && $0 ~ "^[ \t]*" k "[ \t]*=" {
      sub(/^[^=]*=[ \t]*/, ""); sub(/[ \t]+$/, ""); print; exit
    }
  ' "$cfg"
}

bad=0
for k in user tenancy region key_file fingerprint; do
  v=$(field "$k")
  case "$k" in
    fingerprint)
      if [ -n "$v" ]; then present="present"; else present="MISSING"; bad=1; fi
      printf '%-12s %s\n' "$k" "$present" ;;
    *)
      printf '%-12s %s\n' "$k" "${v:-MISSING}"
      [ -n "$v" ] || bad=1 ;;
  esac
done

if [ -n "$(field pass_phrase)" ]; then
  printf 'note: this profile has a pass_phrase; it is deliberately not printed\n'
fi

keyf=$(field key_file)
case "$keyf" in
  "~/"*) keyf="$HOME/${keyf#\~/}" ;;
esac
if [ -n "$keyf" ] && [ -r "$keyf" ]; then
  printf 'key_file     readable\n'
else
  printf 'key_file     NOT readable: %s\n' "${keyf:-<unset>}"
  bad=1
fi

tenancy=$(field tenancy)
user=$(field user)
region=$(field region)

case "$tenancy" in
  ocid1.tenancy.*) : ;;
  *)
    printf '✗ check-oci-profile.sh: tenancy in %s is not an ocid1.tenancy OCID\n' "$cfg" >&2
    bad=1 ;;
esac
case "$user" in
  ocid1.user.*) : ;;
  *)
    printf '✗ check-oci-profile.sh: user in %s is not an ocid1.user OCID\n' "$cfg" >&2
    bad=1 ;;
esac

if [ "$bad" -ne 0 ]; then
  printf '✗ check-oci-profile.sh: profile [%s] in %s is incomplete - fix it before continuing\n' \
    "$prof" "$cfg" >&2
  exit 1
fi

if command -v oci >/dev/null 2>&1; then
  if out=$(oci --profile "$prof" iam region-subscription list 2>&1); then
    printf '✓ oci: authenticated with profile [%s]\n' "$prof" >&2
  else
    printf '✗ check-oci-profile.sh: oci authentication failed for profile [%s]:\n%s\n' \
      "$prof" "$out" >&2
    exit 1
  fi
else
  printf 'note: oci CLI not installed - skipping the authentication check (terraform plan will surface auth errors)\n' >&2
fi

printf 'PROFILE=%s\n' "$prof"
printf 'TENANCY_OCID=%s\n' "$tenancy"
printf 'USER_OCID=%s\n' "$user"
printf 'REGION=%s\n' "$region"
printf '✓ check-oci-profile.sh: profile [%s] is complete\n' "$prof"
