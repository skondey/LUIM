#!/usr/bin/env bash
# Run the production external-database migration sequence safely.
#
# This wrapper must run from the backend environment, where `alembic` and
# `luim` are installed and configured. It deliberately accepts only fixed
# command arguments so secrets are not interpolated into a shell command.
#
# Provide either a verified marker created after both backups complete:
#   scripts/migrate_external.sh --backup-marker backups/.migration-backup-complete
#
# Or make an interactive operator confirmation:
#   scripts/migrate_external.sh --confirm-backup
#
# The marker format is documented in docs/BACKUP_RECOVERY.md. Encryption keys
# must remain in a separate protected secret store and must not be copied into
# database or object-storage backups.
set -euo pipefail

usage() {
  cat >&2 <<'EOF'
Usage:
  scripts/migrate_external.sh --backup-marker PATH
  scripts/migrate_external.sh --confirm-backup

Exactly one backup prerequisite is required. The migration steps run in this
order: alembic upgrade 0010, luim security migrate-pii, alembic upgrade head.
EOF
}

fail() {
  printf 'migration guard: %s\n' "$1" >&2
  exit 2
}

marker=''
confirm=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --backup-marker)
      [ "$#" -ge 2 ] || fail '--backup-marker requires a path'
      [ -z "$marker" ] || fail 'backup marker and confirmation cannot both be supplied'
      [ "$confirm" -eq 0 ] || fail 'backup marker and confirmation cannot both be supplied'
      marker=$2
      shift 2
      ;;
    --confirm-backup)
      [ -z "$marker" ] || fail 'backup marker and confirmation cannot both be supplied'
      confirm=1
      shift
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    *)
      usage
      fail "unknown argument: $1"
      ;;
  esac
done

[ -n "$marker" ] || [ "$confirm" -eq 1 ] || {
  usage
  fail 'a verified backup marker or operator confirmation is required'
}

if [ -n "$marker" ]; then
  [ -f "$marker" ] || fail 'backup marker is not a regular file'
  grep -Eq '^backup_complete=true[[:space:]]*$' "$marker" || \
    fail 'backup marker is not marked complete'
  grep -Eq '^database_backup=.+$' "$marker" || \
    fail 'backup marker does not identify a database backup'
  grep -Eq '^object_storage_backup=.+$' "$marker" || \
    fail 'backup marker does not identify an object-storage backup'
  grep -Eq '^encryption_keys_external=true[[:space:]]*$' "$marker" || \
    fail 'backup marker must confirm encryption keys remain outside backups'
  printf 'migration guard: verified backup marker accepted\n'
else
  [ -t 0 ] || fail 'operator confirmation requires an interactive terminal'
  printf 'Confirm that verified database and object-storage backups exist, and that encryption keys remain outside them.\n'
  printf "Type 'BACKUP CONFIRMED' to continue: "
  read -r answer
  [ "$answer" = 'BACKUP CONFIRMED' ] || fail 'operator confirmation did not match'
fi

run_step() {
  local label=$1
  shift
  printf 'migration step: %s\n' "$label"
  if ! "$@"; then
    printf 'migration stopped after: %s\n' "$label" >&2
    printf '%s\n' 'Do not blindly downgrade an incompatible migration. Follow the rollback guidance in docs/BACKUP_RECOVERY.md.' >&2
    exit 1
  fi
}

run_step 'alembic upgrade 0010' alembic upgrade 0010
run_step 'luim security migrate-pii' luim security migrate-pii
run_step 'alembic upgrade head' alembic upgrade head

printf 'migration sequence complete\n'
