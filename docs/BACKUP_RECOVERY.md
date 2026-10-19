# Backup and Recovery

| What | How | Where |
|------|-----|-------|
| Postgres (courses, users, voice profiles, runs) | `pg_dump -Fc` inside the `postgres` container | `backups/ddi-ai-db-<STAMP>.dump` |
| Files (videos, audio, voice samples, consents) | tarball of `/app/storage` from the `api` container | `backups/ddi-ai-storage-<STAMP>.tar.gz` |
| Checksums | `sha256sum` of both | `backups/ddi-ai-<STAMP>.sha256` |

Redis holds queues and caches; it is not backed up. In-flight runs may need to be restarted after a restore. `.env.production` holds secrets: keep a copy in your password manager, not next to the backups.

## Daily backup (VPS)

```bash
scripts/backup.sh
# cron, 03:15 UTC daily:
15 3 * * * cd /opt/ddi-ai && scripts/backup.sh >> /home/deploy/ddi-ai-backup.log 2>&1
```

Settings (environment or `.env.production`): `BACKUP_DIR` (default `./backups`), `BACKUP_RETENTION_DAYS` (default 14), `RCLONE_REMOTE` (optional off-site copy).

Off-site copies matter: a backup on the same VPS does not survive losing the VPS. Install rclone (`sudo apt install rclone`), run `rclone config` for Backblaze B2, S3, Google Drive, etc., then set e.g. `RCLONE_REMOTE=b2:ddi-ai-backups`. Hostinger's weekly VPS snapshots are a useful extra layer, not a replacement.

Windows/local Docker Desktop: `powershell -ExecutionPolicy Bypass -File scripts\backup.ps1`.

## Restore

```bash
scripts/restore.sh                    # lists available stamps
scripts/restore.sh 20250101T031500Z   # asks you to type 'restore'
```

The script verifies checksums, stops `api`/`worker`, runs `pg_restore --clean --if-exists`, replaces the storage volume contents, starts the services and runs `alembic upgrade head`. With `RCLONE_REMOTE` set it fetches missing files from off-site first.

## Disaster recovery (new VPS)

1. Provision the VPS following [DEPLOY_HOSTINGER.md](DEPLOY_HOSTINGER.md) steps 1-5 (restore `.env.production` from your password manager).
2. `dc up -d --build` and wait for healthy services.
3. Copy the backup files into `backups/` (or set `RCLONE_REMOTE`) and run `scripts/restore.sh <STAMP> --yes`.
4. Point DNS to the new IP, then check `/ready` and log in.

## Verify backups monthly

Restore the latest backup on a scratch machine (`docker compose -f docker-compose.prod.yml` with a test `.env.production`) and confirm that course and voice profile counts match production.
