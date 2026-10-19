# DDI-Ai Deployment Guide

DDI-Ai ships as one Docker image (`Dockerfile`: FastAPI under gunicorn/uvicorn on port 8080; the same image runs the Celery worker) plus an nginx image for the web UI (`frontend/Dockerfile`). Files are stored on local disk (`STORAGE_PATH`, a Docker volume in production); no MinIO or object store is required.

## Pick a target

| Target | Guide |
|--------|-------|
| Single VPS (recommended: Hostinger KVM 4, Ubuntu 24.04). Shared hosting will not work. | [docs/DEPLOY_HOSTINGER.md](docs/DEPLOY_HOSTINGER.md) |
| Managed cloud (AWS ECS, Cloud Run, Azure Container Apps) | [docs/DEPLOY_CLOUD.md](docs/DEPLOY_CLOUD.md) |
| Local development | [LOCAL_SETUP.md](LOCAL_SETUP.md) |

## Files

| File | Purpose |
|------|---------|
| `docker-compose.prod.yml` | api, worker, frontend, Postgres + pgvector, Redis (password), Caddy (auto-HTTPS) |
| `Caddyfile` | TLS, `/api/*` `/health` `/ready` → api, everything else → frontend, `/metrics` blocked |
| `.env.production.example` | Every production key (copy to `.env.production`, `chmod 600`) |
| `gunicorn.conf.py` | 4 workers (`GUNICORN_WORKERS`), 300 s timeout, trusted proxy IPs |
| `docker-compose.monitoring.yml`, `monitoring/` | Prometheus, Alertmanager, Grafana dashboard and alerts |
| `scripts/backup.sh`, `scripts/restore.sh`, `scripts/backup.ps1` | Database + storage backups |

## Quick start (VPS)

```bash
cp .env.production.example .env.production   # fill in values
docker compose --env-file .env.production -f docker-compose.prod.yml up -d --build
docker compose --env-file .env.production -f docker-compose.prod.yml exec api alembic upgrade head
curl -fsS https://<your-domain>/health
```

## Endpoints

- `GET /health`: liveness (always 200 while the process runs)
- `GET /ready`: Postgres, Redis and storage checks (503 if any fails)
- `GET /metrics`: Prometheus metrics (internal network only)
- `/api/*`: application API (JWT Bearer; optional `X-API-Key`)

## Operations

- [docs/RUNBOOK.md](docs/RUNBOOK.md): checks, alerts, common problems
- [docs/BACKUP_RECOVERY.md](docs/BACKUP_RECOVERY.md): backups, restore, disaster recovery
- [docs/SECURITY.md](docs/SECURITY.md): hardening, scans (bandit, pip-audit, Trivy), secrets
