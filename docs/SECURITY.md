# Security

## Built in

- **Auth**: JWT (HS256) for the web UI; `create_app` refuses the prod profile without a strong `JWT_SECRET`. Optional `X-API-Key` gateway keys (`DDI_API_KEYS` holds sha256 digests only; `DDI_API_KEY_REQUIRED=true` makes a key or Bearer token mandatory on `/api/*`).
- **Rate limits**: 100 requests/min per client IP (`DDI_RATE_LIMIT_PER_MINUTE`, per gunicorn worker), plus the stricter login limiter.
- **Headers**: nosniff, `X-Frame-Options: DENY`, `Referrer-Policy`, `CSP default-src 'none'` on the API, HSTS on HTTPS. The SPA's nginx sends its own CSP.
- **Network**: only Caddy publishes ports (80/443, automatic Let's Encrypt). Postgres/Redis sit on an internal network; Redis requires a password; `/metrics` is blocked at Caddy.
- **Containers**: non-root uid 10001, `no-new-privileges`, resource limits, log rotation.
- **Errors**: unhandled exceptions return `{"error":"internal_error","request_id":...}`; tracebacks stay in logs. `/ready` reports `ok`/`fail` only.

## Known risk: Docker socket in the worker

The worker mounts `/var/run/docker.sock` to start code sandboxes. That is root-equivalent access to the host. Preferred: run sandboxes on a dedicated, disposable host and set `DOCKER_HOST=tcp://<host>:2376` with TLS client certs; or remove the mount if sandboxes are not used.

## Docker-in-Docker (`sandbox.allow_dind`)

Docker lessons run a privileged `docker:dind` sidecar, which can take over the Docker host. It is enabled only in the `dev` profile (Docker Desktop's VM on a workstation). Never enable it on the shared VPS. Use it only on a dedicated, disposable sandbox host, and acknowledge that with `sandbox.dind_dedicated_host: true`. The prod strict checks (`AppConfig.strict_problems`) refuse `allow_dind: true` without that flag, so a misconfigured prod deploy fails to start.

## Scans (run before each release)

```bash
pip install bandit==1.8.0 pip-audit==2.7.3        # unverified pins; dev tools only
bandit -c pyproject.toml -r ddi_ai                # config in [tool.bandit]
pip-audit -r requirements-prod.txt
docker build -t ddi-ai:scan .
trivy image --severity HIGH,CRITICAL --ignore-unfixed ddi-ai:scan
trivy fs --scanners secret,misconfig .            # leaked secrets, Dockerfile/compose issues
cd frontend && npm audit --omit=dev
```

Release gate: no HIGH/CRITICAL findings without a written exception.

## Secrets handling

- Never commit `.env` or `.env.production` (both gitignored and excluded by `.dockerignore`, so they never enter an image).
- `.env.production`: `chmod 600`, owned by the deploy user; keep a copy in a password manager.
- Generate secrets with `openssl rand -hex 32`; rotate `JWT_SECRET` (logs everyone out), DB/Redis passwords and provider keys at least yearly and after any suspected leak.
- Give API keys only as raw values to clients; store only their sha256 in `DDI_API_KEYS`.
- Logs: the gunicorn access log omits query strings; never log request bodies (voice data, consents).

## Server hardening checklist

SSH keys only, root login disabled, ufw (22/80/443), fail2ban, unattended-upgrades, Hostinger panel firewall, monthly `docker compose pull` of base images and rebuild.
