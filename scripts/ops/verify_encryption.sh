#!/usr/bin/env bash
# DDI-Ai encryption verification (paid-access task 26.2; Req 16.1, 16.2, 16.3).
# Ops checklist for the VPS (CI cannot reach it). See DEPLOYMENT_GUIDE.md, "Verify encryption".
#
#   sudo -E scripts/ops/verify_encryption.sh --device /var/lib/ddi-secure.img \
#        --email encryption-test@example.com --canary-dir /srv/ddi-secure/storage
#
# Never prints secrets: no xtrace, no environment dumps, and the test email and the
# restic repository location are not echoed either.
set -euo pipefail

PROG="$(basename "$0")"

usage() {
  cat <<EOF
Usage: $PROG [options]

Runs these checks and prints PASS / FAIL / SKIP for each step.
Exit status: 0 all checks passed, 1 at least one FAIL, 2 usage error.

  tls     testssl.sh against https://\$DDI_DOMAIN: SSLv2, SSLv3, TLS 1.0 and TLS 1.1 refused,
          TLS 1.2 or TLS 1.3 offered; Strict-Transport-Security with max-age >= 31536000 and
          includeSubDomains on / and /health; plain HTTP answers with a permanent redirect
          to the same URL over HTTPS.
  raw     the raw device or loop image under the LUKS volume (NOT /dev/mapper/...) has a LUKS2
          header, and a raw byte read (grep -a) does not contain the test email.
  restic  'restic snapshots' opens the repository with the password from the environment and
          lists at least one snapshot; the raw repository files do not contain the test email.

Options:
  --domain HOST          public host name (default: \$DDI_DOMAIN)
  --device PATH          raw LUKS block device or loop image file, e.g. /dev/sdb or
                         /var/lib/ddi-secure.img (default: \$DDI_LUKS_DEVICE)
  --email ADDRESS        known test email address (default: \$DDI_TEST_EMAIL); never printed
  --canary-dir DIR       directory on the OPENED volume (e.g. \$DDI_SECURE_ROOT/storage). A
                         temporary file holding the test email is written there and synced
                         before the raw read, so the raw check has known plaintext to look for.
                         The directory must be on a LUKS mapping backed by --device. The file
                         is removed on exit. Recommended.
  --restic-repo-dir DIR  local copy of the restic repository to grep (default: \$RESTIC_REPOSITORY
                         when it is a local path)
  --only LIST            comma-separated subset of: tls,raw,restic (default: tls,raw,restic)
  -h, --help             show this help

Environment:
  DDI_DOMAIN, DDI_LUKS_DEVICE, DDI_TEST_EMAIL     defaults for the options above
  RESTIC_REPOSITORY or RESTIC_REPOSITORY_FILE     restic repository
  RESTIC_PASSWORD, RESTIC_PASSWORD_FILE or RESTIC_PASSWORD_COMMAND
                                                  repository password (never printed)
  TESTSSL                                         testssl.sh command (default: testssl.sh, else testssl)

Needs: curl, jq and testssl.sh (tls); grep, cryptsetup, findmnt and root (raw); restic and jq (restic).
EOF
}

die_usage() {
  printf '%s: %s\n' "$PROG" "$1" >&2
  printf "Try '%s --help'.\n" "$PROG" >&2
  exit 2
}

need_value() {
  [ -n "${2:-}" ] || die_usage "$1 needs a value"
}

DOMAIN="${DDI_DOMAIN:-}"
DEVICE="${DDI_LUKS_DEVICE:-}"
EMAIL="${DDI_TEST_EMAIL:-}"
CANARY_DIR=""
REPO_DIR=""
ONLY="tls,raw,restic"
TESTSSL="${TESTSSL:-}"
if [ -z "$TESTSSL" ]; then
  # Upstream ships testssl.sh; the Debian/Ubuntu package installs it as `testssl`.
  if command -v testssl.sh > /dev/null 2>&1 || ! command -v testssl > /dev/null 2>&1; then
    TESTSSL="testssl.sh"
  else
    TESTSSL="testssl"
  fi
fi

while [ "$#" -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --domain) need_value "$1" "${2:-}"; DOMAIN="$2"; shift 2 ;;
    --device) need_value "$1" "${2:-}"; DEVICE="$2"; shift 2 ;;
    --email) need_value "$1" "${2:-}"; EMAIL="$2"; shift 2 ;;
    --canary-dir) need_value "$1" "${2:-}"; CANARY_DIR="$2"; shift 2 ;;
    --restic-repo-dir) need_value "$1" "${2:-}"; REPO_DIR="$2"; shift 2 ;;
    --only) need_value "$1" "${2:-}"; ONLY="$2"; shift 2 ;;
    *) die_usage "unknown argument: $1" ;;
  esac
done

IFS=',' read -r -a SELECTED <<< "$ONLY"
[ "${#SELECTED[@]}" -gt 0 ] || die_usage "--only needs at least one check"
for check in "${SELECTED[@]}"; do
  case "$check" in
    tls|raw|restic) ;;
    *) die_usage "unknown check in --only: $check (use tls, raw, restic)" ;;
  esac
done

want() {
  case ",$ONLY," in
    *",$1,"*) return 0 ;;
    *) return 1 ;;
  esac
}

if want tls && [ -n "$DOMAIN" ] && ! [[ "$DOMAIN" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]]; then
  die_usage "--domain must be a bare host name (no scheme, path or port)"
fi
if want raw || want restic; then
  [ -n "$EMAIL" ] || die_usage "a test email is required for the raw and restic checks (--email or DDI_TEST_EMAIL)"
  case "$EMAIL" in
    *@*.*) ;;
    *) die_usage "--email does not look like an email address" ;;
  esac
  [[ "$EMAIL" != *$'\n'* ]] || die_usage "--email must be a single line"
fi

FAILED=0
PASSED=0
pass() { PASSED=$((PASSED + 1)); printf 'PASS  %s\n' "$*"; }
fail() { FAILED=$((FAILED + 1)); printf 'FAIL  %s\n' "$*"; }
skip() { printf 'SKIP  %s\n' "$*"; }
info() { printf '      %s\n' "$*"; }
have() { command -v "$1" > /dev/null 2>&1; }

WORKDIR="$(mktemp -d)"
CANARY=""
cleanup() {
  if [ -n "$CANARY" ]; then
    rm -f -- "$CANARY"
    sync
  fi
  rm -rf -- "$WORKDIR"
}
trap cleanup EXIT

# ------------------------------------------------------------------ tls

protocol_label() {
  case "$1" in
    SSLv2) echo "SSLv2" ;;
    SSLv3) echo "SSLv3" ;;
    TLS1) echo "TLS 1.0" ;;
    TLS1_1) echo "TLS 1.1" ;;
    TLS1_2) echo "TLS 1.2" ;;
    TLS1_3) echo "TLS 1.3" ;;
    *) echo "$1" ;;
  esac
}

# testssl.sh flat JSON (--jsonfile): [{"id": "TLS1_2", "finding": "offered", ...}, ...]
testssl_finding() {
  jq -r --arg id "$1" 'map(select(.id == $id)) | first | .finding // empty' "$2" 2> /dev/null || true
}

check_protocols() {
  local json="$WORKDIR/testssl.json" rc=0 id finding modern=0
  if ! have "$TESTSSL"; then
    fail "tls: $TESTSSL not found (install testssl.sh or set TESTSSL)"
    return
  fi
  info "running testssl.sh protocol scan (about a minute)"
  "$TESTSSL" --quiet --color 0 --warnings off --protocols --jsonfile "$json" \
    "https://$DOMAIN" > "$WORKDIR/testssl.log" 2>&1 < /dev/null || rc=$?
  if [ ! -s "$json" ]; then
    fail "tls: testssl.sh produced no results (exit $rc); run it by hand against https://$DOMAIN"
    return
  fi
  for id in SSLv2 SSLv3 TLS1 TLS1_1; do
    finding="$(testssl_finding "$id" "$json")"
    case "$finding" in
      "not offered"*) pass "tls: $(protocol_label "$id") refused" ;;
      "") fail "tls: testssl.sh reported no result for $(protocol_label "$id")" ;;
      *) fail "tls: $(protocol_label "$id") accepted ($finding)" ;;
    esac
  done
  for id in TLS1_2 TLS1_3; do
    finding="$(testssl_finding "$id" "$json")"
    case "$finding" in
      offered*) pass "tls: $(protocol_label "$id") offered"; modern=1 ;;
      *) info "$(protocol_label "$id"): ${finding:-no result}" ;;
    esac
  done
  [ "$modern" -eq 1 ] || fail "tls: neither TLS 1.2 nor TLS 1.3 is offered"
}

check_hsts() {
  local path header age
  for path in / /health; do
    header="$(curl -sS -o /dev/null -D - --max-time 20 "https://$DOMAIN$path" 2> /dev/null \
      | tr -d '\r' | grep -i '^strict-transport-security:' | head -n 1 || true)"
    if [ -z "$header" ]; then
      fail "hsts: no Strict-Transport-Security header on https://$DOMAIN$path"
      continue
    fi
    age="$(grep -ioE 'max-age="?[0-9]+' <<< "$header" | grep -oE '[0-9]+' | head -n 1 || true)"
    if [ -z "$age" ] || [ "$age" -lt 31536000 ]; then
      fail "hsts: max-age ${age:-missing} on $path (needs >= 31536000)"
    elif ! grep -qi 'includesubdomains' <<< "$header"; then
      fail "hsts: includeSubDomains missing on $path"
    else
      pass "hsts: max-age=$age with includeSubDomains on $path"
    fi
  done
}

check_redirect() {
  local probe="/ddi-verify-redirect?probe=1" out code location
  out="$(curl -sS -o /dev/null --max-time 20 -w '%{http_code} %{redirect_url}' \
    "http://$DOMAIN$probe" 2> /dev/null || true)"
  code="${out%% *}"
  location="${out#* }"
  case "$code" in
    301|308)
      if [ "$location" = "https://$DOMAIN$probe" ]; then
        pass "http: plain HTTP gets a permanent redirect ($code) to the same URL over HTTPS"
      else
        fail "http: redirect ($code) goes to $location, not https://$DOMAIN$probe"
      fi
      ;;
    *) fail "http: plain HTTP answered ${code:-nothing} instead of a permanent redirect to HTTPS" ;;
  esac
}

check_tls() {
  echo "== TLS and HSTS"
  if [ -z "$DOMAIN" ]; then
    fail "tls: no domain (set DDI_DOMAIN or pass --domain)"
    return
  fi
  local tool
  for tool in curl jq; do
    if ! have "$tool"; then
      fail "tls: $tool is not installed"
      return
    fi
  done
  check_protocols
  check_hsts
  check_redirect
}

# ------------------------------------------------------------------ raw

same_file() {
  [ -n "$1" ] && [ -n "$2" ] && [ "$(readlink -f -- "$1")" = "$(readlink -f -- "$2")" ]
}

# Write the canary on the opened volume; return 1 (after a FAIL) if the raw read would be meaningless.
plant_canary() {
  local source status backing
  if [ ! -d "$CANARY_DIR" ] || [ ! -w "$CANARY_DIR" ]; then
    fail "raw: --canary-dir $CANARY_DIR is not a writable directory (run as root)"
    return 1
  fi
  if ! have findmnt || ! have cryptsetup; then
    fail "raw: findmnt and cryptsetup are needed to confirm that $CANARY_DIR is on $DEVICE"
    return 1
  fi
  source="$(findmnt -n -o SOURCE --target "$CANARY_DIR" 2> /dev/null | head -n 1 || true)"
  status="$(cryptsetup status "$source" 2> /dev/null || true)"
  if [ -z "$status" ]; then
    fail "raw: $CANARY_DIR is not on an opened LUKS mapping (mounted from ${source:-unknown})"
    return 1
  fi
  # "device:" is the backing block device (a /dev/loopN for images); "loop:" is the image file.
  backing="$(awk '$1 == "device:" || $1 == "loop:" { print $2 }' <<< "$status")"
  local match=1 candidate
  while IFS= read -r candidate; do
    if same_file "$candidate" "$DEVICE"; then
      match=0
    fi
  done <<< "$backing"
  if [ "$match" -ne 0 ]; then
    fail "raw: $CANARY_DIR is on $source, which is not backed by $DEVICE"
    return 1
  fi
  CANARY="$(mktemp "$CANARY_DIR/.ddi-encryption-canary.XXXXXX")"
  printf 'ddi-ai encryption canary %s\n' "$EMAIL" > "$CANARY"
  sync
  if grep -qF -- "$EMAIL" "$CANARY"; then
    info "canary with the test email written through the opened mapping $source and synced"
    return 0
  fi
  fail "raw: could not read the canary back from $CANARY_DIR"
  return 1
}

check_raw() {
  echo "== Raw read of the LUKS volume"
  if [ -z "$DEVICE" ]; then
    fail "raw: no device (set DDI_LUKS_DEVICE or pass --device)"
    return
  fi
  if [ ! -e "$DEVICE" ]; then
    fail "raw: $DEVICE does not exist"
    return
  fi
  if [ ! -r "$DEVICE" ]; then
    fail "raw: $DEVICE is not readable (run as root)"
    return
  fi
  if have cryptsetup; then
    if cryptsetup isLuks --type luks2 "$DEVICE" 2> /dev/null; then
      pass "raw: $DEVICE has a LUKS2 header"
    elif cryptsetup isLuks "$DEVICE" 2> /dev/null; then
      fail "raw: $DEVICE is LUKS1; LUKS2 is required"
    else
      fail "raw: $DEVICE is not a LUKS container (pass the underlying device or image, not /dev/mapper/...)"
    fi
  else
    skip "raw: cryptsetup is not installed; LUKS header not checked"
  fi
  if [ -n "$CANARY_DIR" ]; then
    plant_canary || return 0
  else
    info "no --canary-dir: the raw read only looks for the email as already stored by the platform"
  fi
  info "reading all of $DEVICE (can take several minutes per 100 GB)"
  local rc=0
  # -z: NUL-separated records, so long zero-filled regions do not become one huge line.
  LC_ALL=C grep -a -z -q -F -- "$EMAIL" "$DEVICE" || rc=$?
  case "$rc" in
    0) fail "raw: the test email is readable in a raw read of $DEVICE (NOT encrypted at rest)" ;;
    1) pass "raw: the test email does not appear in a raw read of $DEVICE" ;;
    *) fail "raw: reading $DEVICE failed (grep exit $rc)" ;;
  esac
}

# ------------------------------------------------------------------ restic

check_restic() {
  echo "== restic backup repository"
  if [ -z "${RESTIC_REPOSITORY:-}" ] && [ -z "${RESTIC_REPOSITORY_FILE:-}" ]; then
    fail "restic: RESTIC_REPOSITORY (or RESTIC_REPOSITORY_FILE) is not set"
    return
  fi
  if [ -z "${RESTIC_PASSWORD:-}" ] && [ -z "${RESTIC_PASSWORD_FILE:-}" ] && [ -z "${RESTIC_PASSWORD_COMMAND:-}" ]; then
    fail "restic: no repository password in the environment (RESTIC_PASSWORD, RESTIC_PASSWORD_FILE or RESTIC_PASSWORD_COMMAND)"
    return
  fi
  local tool
  for tool in restic jq; do
    if ! have "$tool"; then
      fail "restic: $tool is not installed"
      return
    fi
  done

  local snaps="$WORKDIR/snapshots.json" rc=0 count latest
  # stdin from /dev/null: restic must never prompt for (or echo) a password here.
  restic snapshots --no-lock --json > "$snaps" 2> "$WORKDIR/restic.err" < /dev/null || rc=$?
  if [ "$rc" -ne 0 ]; then
    fail "restic: 'restic snapshots' failed (exit $rc): wrong password or unreachable repository"
  else
    count="$(jq 'length' "$snaps" 2> /dev/null || true)"
    if [ -z "$count" ]; then
      fail "restic: could not parse the snapshot list"
    elif [ "$count" -eq 0 ]; then
      fail "restic: the repository opens but has no snapshots (run a backup first)"
    else
      latest="$(jq -r 'map(.time) | max' "$snaps" 2> /dev/null || true)"
      pass "restic: repository opens with the configured password; $count snapshot(s), latest ${latest:-unknown}"
    fi
  fi

  local dir="$REPO_DIR"
  if [ -z "$dir" ]; then
    case "${RESTIC_REPOSITORY:-}" in
      local:*) dir="${RESTIC_REPOSITORY#local:}" ;;
      /*) dir="$RESTIC_REPOSITORY" ;;
    esac
  fi
  if [ -z "$dir" ]; then
    skip "restic: repository is not a local path; copy it (e.g. rclone copy) and pass --restic-repo-dir to grep its raw files"
    return
  fi
  if [ ! -f "$dir/config" ] || [ ! -d "$dir/data" ]; then
    fail "restic: $dir does not look like a restic repository (no config file or data/ directory)"
    return
  fi
  rc=0
  LC_ALL=C grep -r -a -z -q -F -- "$EMAIL" "$dir" || rc=$?
  case "$rc" in
    0) fail "restic: the test email is readable in the raw repository files under $dir" ;;
    1) pass "restic: the test email does not appear in the raw repository files under $dir" ;;
    *) fail "restic: reading the repository files under $dir failed (grep exit $rc)" ;;
  esac
}

# ------------------------------------------------------------------ main

echo "DDI-Ai encryption verification, $(date -u +%FT%TZ)"
if want tls; then check_tls; fi
if want raw; then check_raw; fi
if want restic; then check_restic; fi

echo
if [ "$FAILED" -gt 0 ]; then
  echo "RESULT: FAIL ($FAILED failed, $PASSED passed)"
  exit 1
fi
echo "RESULT: PASS ($PASSED passed)"
