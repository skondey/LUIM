#!/usr/bin/env bash
# DDI-Ai backup (task 33.3): Postgres custom-format dump + storage tarball.
#
#   scripts/backup.sh                      # run from the repo root on the VPS
#   cron: 15 3 * * * cd /opt/ddi-ai && scripts/backup.sh >> /var/log/ddi-ai-backup.log 2>&1
#
# Settings (env or .env.production): BACKUP_DIR (./backups), BACKUP_RETENTION_DAYS (14),
# RCLONE_REMOTE (optional, e.g. b2:ddi-ai-backups -> off-site copy via rclone).
set -euo pipefail

cd "$(dirname "$0")/.."
ENV_FILE="${ENV_FILE:-.env.production}"
COMPOSE=(docker compose --env-file "$ENV_FILE" -f docker-compose.prod.yml)

# Read KEY=value from the env file without executing it.
env_value() {
  [ -f "$ENV_FILE" ] || return 0
  grep -E "^$1=" "$ENV_FILE" | tail -n1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//'
}

BACKUP_DIR="${BACKUP_DIR:-$(env_value BACKUP_DIR)}"; BACKUP_DIR="${BACKUP_DIR:-./backups}"
RETENTION="${BACKUP_RETENTION_DAYS:-$(env_value BACKUP_RETENTION_DAYS)}"; RETENTION="${RETENTION:-14}"
RCLONE_REMOTE="${RCLONE_REMOTE:-$(env_value RCLONE_REMOTE)}"

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
umask 077

DB_FILE="$BACKUP_DIR/ddi-ai-db-$STAMP.dump"
STORAGE_FILE="$BACKUP_DIR/ddi-ai-storage-$STAMP.tar.gz"

echo "[$(date -u +%FT%TZ)] dumping database -> $DB_FILE"
"${COMPOSE[@]}" exec -T postgres pg_dump -U ddi_ai -d ddi_ai -Fc > "$DB_FILE.partial"
mv "$DB_FILE.partial" "$DB_FILE"

echo "[$(date -u +%FT%TZ)] archiving storage -> $STORAGE_FILE"
"${COMPOSE[@]}" exec -T api tar -czf - -C /app storage > "$STORAGE_FILE.partial"
mv "$STORAGE_FILE.partial" "$STORAGE_FILE"

# Integrity: the dump must list, the tarball must read.
"${COMPOSE[@]}" exec -T postgres pg_restore --list < "$DB_FILE" > /dev/null
tar -tzf "$STORAGE_FILE" > /dev/null
( cd "$BACKUP_DIR" && sha256sum "$(basename "$DB_FILE")" "$(basename "$STORAGE_FILE")" > "ddi-ai-$STAMP.sha256" )

echo "[$(date -u +%FT%TZ)] pruning backups older than $RETENTION days"
find "$BACKUP_DIR" -maxdepth 1 -type f -name 'ddi-ai-*' -mtime "+$RETENTION" -print -delete

if [ -n "$RCLONE_REMOTE" ]; then
  if command -v rclone > /dev/null; then
    echo "[$(date -u +%FT%TZ)] copying to $RCLONE_REMOTE"
    rclone copy "$BACKUP_DIR" "$RCLONE_REMOTE" --include "ddi-ai-*$STAMP*"
    rclone delete "$RCLONE_REMOTE" --min-age "${RETENTION}d" --include 'ddi-ai-*'
  else
    echo "WARNING: RCLONE_REMOTE is set but rclone is not installed; off-site copy skipped" >&2
  fi
fi

echo "[$(date -u +%FT%TZ)] backup complete: $STAMP"
