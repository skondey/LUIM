# Runbook

All commands from `/opt/ddi-ai` with:

```bash
alias dc='docker compose --env-file .env.production -f docker-compose.prod.yml'
```

## Quick checks

```bash
dc ps                                  # status + health of every service
curl -fsS https://$DDI_DOMAIN/ready    # which dependency is failing
dc logs --tail=200 -f api worker       # each response carries X-Request-ID; grep logs for it
docker stats --no-stream               # CPU/memory against the compose limits
df -h /var/lib/docker                  # disk (videos and backups grow fast)
```

## Alerts

| Alert | First steps |
|-------|-------------|
| ServiceDown | `dc ps api`; `dc logs --tail=200 api`. Config errors (missing `JWT_SECRET`, bad `DATABASE_URL`) show at startup. `dc up -d api`. |
| HighErrorRate (5xx > 5%) | `/ready` to find a failing dependency; `dc logs api | grep -i error`; check provider status pages (LLM/TTS). Roll back if it started with a deploy. |
| HighLatencyP99 (> 30 s) | `docker stats`; long generation calls belong in the worker. Raise `GUNICORN_WORKERS` only if CPU and memory allow. |

## Common problems

- **Certificate not issued**: DNS A record wrong or ports 80/443 blocked (ufw / Hostinger firewall). `dc logs caddy`.
- **429 for everyone**: the API is not seeing real client IPs; check `FORWARDED_ALLOW_IPS` and that traffic goes through Caddy.
- **Postgres full or slow**: `dc exec postgres psql -U ddi_ai -c "SELECT pg_size_pretty(pg_database_size('ddi_ai'));"`.
- **Redis auth errors**: `REDIS_PASSWORD` changed without recreating containers: `dc up -d --force-recreate redis api worker`.
- **Worker cannot start sandboxes**: `DOCKER_GID` must match `stat -c %g /var/run/docker.sock`.
- **Disk full**: prune old images `docker image prune -a --filter until=168h`, reduce `BACKUP_RETENTION_DAYS`, move old course media off the server.

## Routine tasks

- Migrations: `dc exec api alembic upgrade head`
- Restart one service: `dc restart worker`
- Rotate a secret: edit `.env.production`, `dc up -d --force-recreate api worker` (rotating `JWT_SECRET` logs everyone out)
- Backup / restore: [BACKUP_RECOVERY.md](BACKUP_RECOVERY.md)
- Update / rollback: [DEPLOY_HOSTINGER.md](DEPLOY_HOSTINGER.md#9-update-and-rollback)
- Security scans: [SECURITY.md](SECURITY.md)
