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
15 3 * * * cd /opt/luim && scripts/backup.sh >> /home/deploy/ddi-ai-backup.log 2>&1
```

Settings (environment or `.env.production`): `BACKUP_DIR` (default `./backups`), `BACKUP_RETENTION_DAYS` (default 14), `RCLONE_REMOTE` (optional off-site copy).

Off-site copies matter: a backup on the same VPS does not survive losing the VPS. Install rclone (`sudo apt install rclone`), run `rclone config` for Backblaze B2, S3, Google Drive, etc., then set e.g. `RCLONE_REMOTE=b2:ddi-ai-backups`. Hostinger's weekly VPS snapshots are a useful extra layer, not a replacement.

Windows/local Docker Desktop: `powershell -ExecutionPolicy Bypass -File scripts\backup.ps1`.

## Production migration guard

Production schema and PII migrations must run through the guarded wrapper, not as three independent shell commands:

```bash
scripts/migrate_external.sh --backup-marker backups/.migration-backup-complete
# or, when the operator has verified the backups interactively:
scripts/migrate_external.sh --confirm-backup
```

A marker is accepted only when it is a local, non-secret file containing all of
these statements:

```text
backup_complete=true
database_backup=<verified database backup identifier>
object_storage_backup=<verified object-storage backup identifier>
encryption_keys_external=true
```

Create the marker only after both backups are complete and verified. Keep
`LUIM_DATA_KEK`, `LUIM_INDEX_KEY`, signing keys, database credentials, and
provider credentials in a separate protected secret store. Never place those
keys in the marker or in a database/object-storage backup.

The wrapper runs exactly this sequence and stops on the first failure:

1. `alembic upgrade 0010`
2. `luim security migrate-pii`
3. `alembic upgrade head`

## Restore

```bash
scripts/restore.sh                    # lists available stamps
scripts/restore.sh 20250101T031500Z   # asks you to type 'restore'
```

The script verifies checksums, stops `api`/`worker`, runs `pg_restore --clean --if-exists`, and replaces the storage volume contents. It is a local restore helper, not an automatic migration rollback. Use it only with an application image and configuration known to be compatible with the restored database; do not blindly run `alembic downgrade` against an incompatible migration. For production migration rollback, follow the guidance below.

## Production migration rollback

1. Stop new traffic and workers as needed, preserve logs, and keep the migration failure evidence.
2. Restore the previous immutable API/frontend image and its compatible configuration. Restore encryption keys and other secrets from the separate protected secret store, never from the database or object-storage backup.
3. If the migration is backward-compatible, run the compatible application version and verify `/health`, `/ready`, authentication, access checks, course ownership, and WebSocket behavior.
4. If the migration is not backward-compatible, restore the pre-migration database and object-storage backups, or use a reviewed forward-fix migration. Do not guess at or blindly run `alembic downgrade`.
5. Start exactly one beat instance, verify worker queue behavior, and reopen traffic only after the health/readiness and application checks pass.

A restored database or object-storage backup without the matching encryption keys is not a complete recovery. Record the image digest, configuration version, migration revision, backup identifiers, restore result, and verification evidence.

## Disaster recovery (new VPS)

1. Provision the VPS following [DEPLOY_HOSTINGER.md](DEPLOY_HOSTINGER.md) steps 1-5 (restore `.env.production` from your password manager).
2. `dc up -d --build` and wait for healthy services.
3. Copy the backup files into `backups/` (or set `RCLONE_REMOTE`) and run `scripts/restore.sh <STAMP> --yes`.
4. Point DNS to the new IP, then check `/ready` and log in.

## Verify backups monthly

Restore the latest backup on a scratch machine (`docker compose -f docker-compose.prod.yml` with a test `.env.production`) and confirm that course and voice profile counts match production.
