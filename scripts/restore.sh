#!/usr/bin/env bash
# DDI-Ai restore (task 33.3). DESTRUCTIVE: replaces the database and the storage volume contents.
#
#   scripts/restore.sh <STAMP>             # e.g. 20250101T031500Z (files in BACKUP_DIR)
#   scripts/restore.sh <STAMP> --yes       # skip the confirmation prompt
#   RCLONE_REMOTE=b2:ddi-ai-backups scripts/restore.sh <STAMP>   # fetch from off-site first
set -euo pipefail

cd "$(dirname "$0")/.."
ENV_FILE="${ENV_FILE:-.env.production}"
COMPOSE=(docker compose --env-file "$ENV_FILE" -f docker-compose.prod.yml)
BACKUP_DIR="${BACKUP_DIR:-./backups}"

STAMP="${1:-}"
if [ -z "$STAMP" ]; then
  echo "usage: $0 <STAMP> [--yes]" >&2
  echo "available:" >&2
  ls -1 "$BACKUP_DIR" 2>/dev/null | sed -n 's/^ddi-ai-db-\(.*\)\.dump$/  \1/p' >&2
  exit 2
fi
case "$STAMP" in *[!0-9TZ]*) echo "invalid stamp: $STAMP" >&2; exit 2 ;; esac

DB_FILE="$BACKUP_DIR/ddi-ai-db-$STAMP.dump"
STORAGE_FILE="$BACKUP_DIR/ddi-ai-storage-$STAMP.tar.gz"
SUM_FILE="$BACKUP_DIR/ddi-ai-$STAMP.sha256"

if [ ! -f "$DB_FILE" ] && [ -n "${RCLONE_REMOTE:-}" ]; then
  mkdir -p "$BACKUP_DIR"
  rclone copy "$RCLONE_REMOTE" "$BACKUP_DIR" --include "ddi-ai-*$STAMP*"
fi
[ -f "$DB_FILE" ] || { echo "missing $DB_FILE" >&2; exit 1; }
[ -f "$STORAGE_FILE" ] || { echo "missing $STORAGE_FILE" >&2; exit 1; }
if [ -f "$SUM_FILE" ]; then ( cd "$BACKUP_DIR" && sha256sum -c "$(basename "$SUM_FILE")" ); fi

if [ "${2:-}" != "--yes" ]; then
  read -r -p "This OVERWRITES the database and storage with backup $STAMP. Type 'restore' to continue: " answer
  [ "$answer" = "restore" ] || { echo "aborted"; exit 1; }
fi

echo "stopping api and worker"
"${COMPOSE[@]}" stop api worker

echo "restoring database"
"${COMPOSE[@]}" exec -T postgres pg_restore -U ddi_ai -d ddi_ai --clean --if-exists --no-owner < "$DB_FILE"

echo "restoring storage"
# One-off api container (the service is stopped): wipe and unpack the storage volume.
"${COMPOSE[@]}" run --rm -T --no-deps --entrypoint sh api -c \
  'find /app/storage -mindepth 1 -delete && tar -xzf - -C /app' < "$STORAGE_FILE"

echo "starting api and worker"
"${COMPOSE[@]}" up -d api worker
"${COMPOSE[@]}" exec -T api alembic upgrade head

echo "restore of $STAMP complete; check: curl -fsS https://\$DDI_DOMAIN/ready"
