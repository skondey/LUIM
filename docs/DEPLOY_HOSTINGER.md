# Deploy Luim on a Hostinger VPS

Target: Hostinger **KVM 4** VPS (4 vCPU, 16 GB RAM), Ubuntu 24.04. Shared/web hosting will not work: Luim needs Docker, long-running workers, Postgres and ffmpeg.

Stack (`docker-compose.prod.yml`): Caddy (HTTPS) → `api` (gunicorn + uvicorn workers) and `frontend` (nginx), plus `worker` (Celery), Postgres 16 + pgvector, Redis (password protected). Files live in the `ddi_storage` volume (local storage, no MinIO/S3 needed).

## 1. Create the VPS and log in with an SSH key

In hPanel choose Ubuntu 24.04 and add your public key (`ssh-keygen -t ed25519` on your PC, paste `~/.ssh/id_ed25519.pub`).

```bash
ssh root@<vps-ip>
adduser deploy && usermod -aG sudo deploy
rsync --archive --chown=deploy:deploy ~/.ssh /home/deploy
# Disable password and root SSH logins
sed -i 's/^#\?PasswordAuthentication .*/PasswordAuthentication no/; s/^#\?PermitRootLogin .*/PermitRootLogin no/' /etc/ssh/sshd_config
systemctl restart ssh
```

Open a second terminal and confirm `ssh deploy@<vps-ip>` works before closing the root session.

## 2. Firewall and updates

```bash
sudo apt update && sudo apt -y upgrade && sudo apt -y install unattended-upgrades fail2ban
sudo ufw default deny incoming && sudo ufw default allow outgoing
sudo ufw allow OpenSSH && sudo ufw allow 80/tcp && sudo ufw allow 443/tcp && sudo ufw allow 443/udp
sudo ufw enable
```

Docker publishes ports through iptables and bypasses ufw, so only Caddy publishes ports in the prod compose file; monitoring UIs bind to `127.0.0.1`. Also enable Hostinger's panel firewall with the same rules.

## 3. Install Docker Engine

```bash
curl -fsSL https://get.docker.com -o get-docker.sh && less get-docker.sh   # review, then:
sudo sh get-docker.sh
sudo usermod -aG docker deploy && newgrp docker
docker compose version
```

## 4. Clone and configure

```bash
sudo mkdir -p /opt/luim && sudo chown deploy:deploy /opt/luim
git clone <your-repo-url> /opt/luim && cd /opt/luim
cp .env.production.example .env.production && chmod 600 .env.production
nano .env.production
```

Fill at least: `LUIM_DOMAIN`, `ACME_EMAIL`, `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `JWT_SECRET`, `SECRET_KEY` (each `openssl rand -hex 32`), `DOCKER_GID` (`stat -c %g /var/run/docker.sock`), provider keys, `GRAFANA_ADMIN_PASSWORD`.

## 5. DNS

At your DNS provider create an **A record** `api.example.com → <vps-ip>` (plus AAAA if you use IPv6). Wait until `dig +short api.example.com` returns the VPS IP; Caddy needs it to obtain the Let's Encrypt certificate.

## 6. Start the stack

```bash
alias dc='docker compose --env-file .env.production -f docker-compose.prod.yml'
export LUIM_DOMAIN=api.example.com       # same value as in .env.production
dc up -d --build
dc ps                                   # all services healthy
dc exec api alembic upgrade head        # database migrations
curl -fsS https://$LUIM_DOMAIN/health    # {"status":"ok"}
curl -fsS https://$LUIM_DOMAIN/ready     # postgres/redis/storage "ok"
```

Read the Docker socket risk note on the `worker` service in `docker-compose.prod.yml` before enabling sandboxes.

## 7. First admin account

The first registration needs no token:

```bash
curl -fsS -X POST https://$LUIM_DOMAIN/api/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@example.com","password":"<long passphrase>","role":"admin"}'
```

Later accounts must be created by an admin (Bearer token from `POST /api/auth/login`).

## 8. Backups and monitoring

```bash
chmod +x scripts/*.sh
crontab -e
# 15 3 * * * cd /opt/luim && scripts/backup.sh >> /home/deploy/luim-backup.log 2>&1
docker compose --env-file .env.production -f docker-compose.monitoring.yml up -d   # optional
```

Details: [BACKUP_RECOVERY.md](BACKUP_RECOVERY.md). Grafana/Prometheus are reachable via `ssh -L 3000:127.0.0.1:3000 deploy@<vps-ip>`.

## 9. Update and rollback

```bash
cd /opt/luim
scripts/backup.sh                                   # always before an update
git fetch && git log --oneline HEAD..origin/main    # review
docker tag luim:latest luim:previous            # keep the running image
docker tag luim-frontend:latest luim-frontend:previous
git pull && dc up -d --build && dc exec api alembic upgrade head
```

Rollback (code only, schema unchanged):

```bash
git checkout <previous-commit>
docker tag luim:previous luim:latest && docker tag luim-frontend:previous luim-frontend:latest
dc up -d --no-build
```

If the update ran a migration, either `dc exec api alembic downgrade -1` (when the migration supports it) or restore the pre-update backup with `scripts/restore.sh <STAMP>`.
