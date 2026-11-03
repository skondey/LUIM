# DDI-Ai Deployment Guide

DDI-Ai ships as one Docker image (`Dockerfile`: FastAPI under gunicorn/uvicorn on port 8080; the same image runs the Celery worker and Celery beat) plus an nginx image for the web UI (`frontend/Dockerfile`). Files are stored on local disk (`STORAGE_PATH`). In production, Postgres, Redis, `storage/` and the backup staging directory are bind mounts under `DDI_SECURE_ROOT`, an opened LUKS2 volume (see [Encrypted volume](#encrypted-volume-luks2)). No MinIO or object store is required.

## Pick a target

| Target | Guide |
|--------|-------|
| Single VPS (recommended: Hostinger KVM 4, Ubuntu 24.04). Shared hosting will not work. | [docs/DEPLOY_HOSTINGER.md](docs/DEPLOY_HOSTINGER.md) |
| Managed cloud (AWS ECS, Cloud Run, Azure Container Apps) | [docs/DEPLOY_CLOUD.md](docs/DEPLOY_CLOUD.md) |
| Local development | [LOCAL_SETUP.md](LOCAL_SETUP.md) |

The sections below cover the single-VPS stack in `docker-compose.prod.yml`.

## Files

| File | Purpose |
|------|---------|
| `docker-compose.prod.yml` | api, worker, beat, frontend, Postgres + pgvector, Redis (password, required), Caddy (auto-HTTPS) |
| `Caddyfile` | TLS 1.2/1.3 only, HSTS, HTTP→HTTPS redirect, `/api/*` `/health` `/ready` → api, everything else → frontend, `/metrics` blocked, no direct `storage/` route |
| `.env.production.example` | Every production key (copy to `.env.production`, `chmod 600`) |
| `config/profiles/prod.yaml` | Production profile; operator-supplied settings go here (baked into the image at build) |
| `knowledge_base/` | Platform Assistant Knowledge_Base entries (`*.md`, operator-supplied; see its README) |
| `gunicorn.conf.py` | 4 workers (`GUNICORN_WORKERS`), 300 s timeout, trusted proxy IPs |
| `docker-compose.monitoring.yml`, `monitoring/` | Prometheus, Alertmanager, Grafana dashboard and alerts |
| `scripts/backup.sh`, `scripts/restore.sh`, `scripts/backup.ps1` | Database + storage backups |
| `scripts/ops/verify_encryption.sh` | TLS/HSTS check, raw-read check of the LUKS volume, restic repository check |

## Deployment order

1. [Secrets](#secrets): fill in `.env.production`.
2. [Encrypted volume](#encrypted-volume-luks2): create, open and mount the LUKS2 volume at `DDI_SECURE_ROOT`.
3. [Operator-supplied configuration](#operator-supplied-configuration): plans, caps, legal documents, Knowledge_Base, CORS origins and the rest. The prod profile refuses to start without them.
4. [GeoLite2 database](#geolite2-database) (optional) and [analytics](#analytics-and-the-cookie-banner) (optional).
5. Start the stack, then run the [migrations in order](#database-migrations), including the PII migration.
6. [Bootstrap the first Admin](#bootstrap-the-first-admin).
7. [Stripe webhook](#stripe-webhook).
8. [restic backups](#backups-with-restic).
9. [Verify encryption](#verify-encryption).

All commands below run from the repository root on the VPS (e.g. `/opt/ddi-ai`). The examples use this alias:

```bash
alias dc='docker compose --env-file .env.production -f docker-compose.prod.yml -f docker-compose.operator.yml'
```

`docker-compose.operator.yml` is the small override file from [Operator files in the containers](#operator-files-in-the-containers). Drop the second `-f` if you do not use one.

## Quick start (VPS)

```bash
cp .env.production.example .env.production && chmod 600 .env.production   # fill in values (see Secrets)
# LUKS2 volume opened and mounted at DDI_SECURE_ROOT, operator config filled in (see below)
dc up -d --build
dc exec api alembic upgrade 0010                 # not head: see "Database migrations"
dc exec api ddi security migrate-pii
dc exec api ddi admin bootstrap --email <admin-email>
curl -fsS https://<your-domain>/health
```

## Secrets

All secrets live in `.env.production` (never committed, `chmod 600`). Keep that file, and a copy of `DDI_DATA_KEK` and `DDI_INDEX_KEY` in a password manager, **off** the LUKS volume and out of the backups (Req 16.3): a copy of the database, storage and backups alone must not be enough to decrypt anything.

`docker-compose.prod.yml` refuses to start while `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `DDI_DOMAIN`, `ACME_EMAIL`, `JWT_SECRET`, `SECRET_KEY`, `DDI_SIGNING_KEY`, `DDI_DATA_KEK`, `DDI_INDEX_KEY`, `STRIPE_SECRET_KEY` or `STRIPE_WEBHOOK_SECRET` is empty. The prod profile also exits at startup if a required secret is missing, still equals a placeholder from the example files, or is shorter than 32 characters; it names the setting, never the value.

Generate random values with either command (both give URL-safe output, which matters for the two passwords that end up inside `DATABASE_URL` and `REDIS_URL`):

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # 64 characters
openssl rand -hex 32                                             # 64 hex characters
```

| Key | Purpose | How to get it |
|-----|---------|---------------|
| `DDI_DOMAIN`, `ACME_EMAIL` | Public host name served by Caddy; contact address for Let's Encrypt | your DNS name and an email address |
| `POSTGRES_PASSWORD` | Postgres password (interpolated into `DATABASE_URL`) | `openssl rand -hex 32` |
| `REDIS_PASSWORD` | Redis password (interpolated into `REDIS_URL`) | `openssl rand -hex 32` |
| `DOCKER_GID` | gid owning `/var/run/docker.sock` (worker sandboxes) | `stat -c %g /var/run/docker.sock` |
| `JWT_SECRET` | Signs session tokens; >= 32 characters | `token_urlsafe(48)` |
| `SECRET_KEY` | Application secret; >= 32 characters | `token_urlsafe(48)` |
| `DDI_SIGNING_KEY` | Signs course-file URLs; >= 32 characters | `token_urlsafe(48)` |
| `DDI_DATA_KEK` | Key-encryption key that wraps the data keys for emails, voice recordings and embeddings, MFA secrets and other encrypted fields; >= 32 characters (an AES-256 key is derived from it with HKDF) | `token_urlsafe(48)`. Never change or lose it once data is encrypted: every encrypted field becomes unreadable. |
| `DDI_INDEX_KEY` | HMAC key for the email blind index used by sign-in lookups; >= 32 characters | `token_urlsafe(48)`. Changing it breaks every email lookup. |
| `STRIPE_SECRET_KEY` | Stripe API key | Stripe Dashboard → Developers → API keys (live mode) |
| `STRIPE_WEBHOOK_SECRET` | Verifies webhook signatures (`whsec_...`) | shown when you create the endpoint in [Stripe webhook](#stripe-webhook) |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | Outgoing mail login (host, port and from address are `email.*` settings) | your mail provider |
| `BOOTSTRAP_ADMIN_PASSWORD` | Optional, with `auth.bootstrap_admin_email`; remove after first start | choose a strong password |
| `ANTHROPIC_API_KEY`, `ELEVENLABS_API_KEY`, `BRAVE_SEARCH_API_KEY`, optional `OPENAI_API_KEY`, `CARTESIA_API_KEY`, `REPLICATE_API_TOKEN` | LLM (including the Platform Assistant), voice and search providers | provider dashboards |
| `DDI_API_KEYS` | Optional: comma-separated **sha256 hex digests** of API keys, not the raw keys | `printf %s "$KEY" \| sha256sum` |
| `GRAFANA_ADMIN_PASSWORD` | Monitoring stack | `token_urlsafe(48)` |
| `ASSISTANT_EVAL_API_KEY` | CI only (live adversarial Assistant run); leave unset in production | — |

The restic repository password is **not** in `.env.production`; see [Backups with restic](#backups-with-restic).

## Encrypted volume (LUKS2)

Postgres, Redis, `storage/` and the backup staging directory must sit on a LUKS2 volume mounted at `DDI_SECURE_ROOT` (default `/srv/ddi-secure`) (Req 16.2). Use a spare disk if the plan has one, otherwise a loop image file. Keep the passphrase in a password manager; without it the data is lost.

```bash
sudo apt install cryptsetup

# Option A: a spare disk (check the name with lsblk; this ERASES it)
sudo cryptsetup luksFormat --type luks2 /dev/sdb
sudo cryptsetup open /dev/sdb ddi-secure

# Option B: a loop image file on the root disk (size it for database + storage + backups)
sudo fallocate -l <size, e.g. 80G> /var/lib/ddi-secure.img
sudo chmod 600 /var/lib/ddi-secure.img
sudo cryptsetup luksFormat --type luks2 /var/lib/ddi-secure.img
sudo cryptsetup open /var/lib/ddi-secure.img ddi-secure      # attaches a loop device itself

# Both options
sudo mkfs.ext4 -L ddi-secure /dev/mapper/ddi-secure
sudo mkdir -p /srv/ddi-secure
sudo chattr +i /srv/ddi-secure          # while unmounted, nothing (Docker included) can create files here
sudo mount /dev/mapper/ddi-secure /srv/ddi-secure

# Directories and ownership (same as the docker-compose.prod.yml header)
sudo mkdir -p /srv/ddi-secure/{postgres,redis,storage,backups}
sudo chown 10001:10001 /srv/ddi-secure/storage                                       # app image uid
sudo chown 999:999 /srv/ddi-secure/backups && sudo chmod 700 /srv/ddi-secure/backups  # postgres uid
```

Set `DDI_SECURE_ROOT` in `.env.production` if you mount somewhere other than `/srv/ddi-secure`.

**After every reboot** the volume is locked. Docker restarts the containers (`restart: unless-stopped`); without the `chattr +i` above, Docker would create empty bind-mount directories on the unencrypted root disk and Postgres would initialise a new, unencrypted database there. Unlock and restart:

```bash
sudo cryptsetup open /var/lib/ddi-secure.img ddi-secure      # or /dev/sdb
sudo mount /dev/mapper/ddi-secure /srv/ddi-secure
mountpoint -q /srv/ddi-secure && dc up -d
```

**Upgrading a deployment that used Docker named volumes:** take a backup (`scripts/backup.sh`), stop the stack (`dc down`), copy each old volume into the matching directory, e.g. `docker run --rm -v <old-volume>:/from:ro -v /srv/ddi-secure/postgres:/to alpine cp -a /from/. /to/` (find the names with `docker volume ls`), start the stack, check it, and only then delete the old volumes (`docker volume rm`). Old volumes are on the unencrypted disk: remove them once the copy is verified.

## Operator-supplied configuration

These settings have **no defaults**. The repository ships no prices, plans, legal texts or Knowledge_Base entries; you supply them. The prod profile refuses to start and names each missing setting.

| Setting | What to supply |
|---------|----------------|
| `app.public_base_url` | e.g. `https://<your-domain>`; checkout return URLs derive from it |
| `email.smtp_host`, `email.smtp_port`, `email.from_address` | your outgoing mail server and sender address |
| `billing.usd_per_credit` | USD per Credit (> 0); estimates convert as `ceil(usd / usd_per_credit)` |
| `billing.monthly_caps_usd.per_user`, `billing.monthly_caps_usd.platform` | monthly spend caps in USD (0.00–100000.00); unset refuses runs |
| `billing.plans` | list of plans; `[]` means "no plans on offer" |
| `legal.documents` | one `terms`, one `privacy` and one `cookies` document |
| `security.cors_origins` | exact origins, e.g. `["https://<your-domain>"]`; never `*`, no path or trailing slash |
| `assistant.support.email` | where support requests go |
| `retention.financial_records` | your legal retention period for financial records, in whole hours |
| Knowledge_Base content | at least one `*.md` entry (other than `README.md`) in `assistant.knowledge_base_dir` (default `knowledge_base/`) while the Assistant is enabled; format in [knowledge_base/README.md](knowledge_base/README.md) |

These are not enforced at startup but should be set before going live:

| Setting | Effect when left empty |
|---------|------------------------|
| `llm.pricing` | your per-model rates (USD per 1M tokens: `input_per_mtok`, `output_per_mtok`); without them costs use LiteLLM's table or a conservative estimate |
| `voice.stock_voice.voice_id` | required for real narration with the stock voice |
| `voice.stock_voice.usd_per_1k_chars` | your voice provider's rate per 1,000 characters; null records narration cost as 0 with a warning |
| `voice.default_profile_id` | null uses the stock voice; a profile id must be active with consent covering narration |
| `assistant.caps_usd` | has defaults (`user_day`, `anon_ip_day`, `platform_month`); review them against your budget |

Where to set them:

- `config/profiles/prod.yaml` (or a copy pointed to by `DDI_CONFIG_DIR`). The `config/` directory is copied into the image, so rebuild after a change (`dc up -d --build`).
- Or scalar values as `DDI__SECTION__KEY` variables in `.env.production`, e.g. `DDI__BILLING__USD_PER_CREDIT=<value>`.

Shape of the list settings (placeholders, not suggested values; per-type plan rules are in `ddi_ai/billing/plans.py`, and invalid plan entries are left off the pricing page and logged):

```yaml
billing:
  usd_per_credit: <USD per Credit>
  monthly_caps_usd: {per_user: <USD>, platform: <USD>}
  plans:   # type: course | subscription | credit_pack
    - {id: <plan-id>, type: subscription, name: <name>, price: <amount>, currency: <ISO 4217 code>, period_months: <n>, credits: <n>}
    - {id: <plan-id>, type: credit_pack, name: <name>, price: <amount>, currency: <code>, credits: <n>}
    - {id: <plan-id>, type: course, name: <name>, price: <amount>, currency: <code>, course_slug: <slug>}
legal:
  documents:   # path: markdown file relative to the repo root (/app in the containers)
    - {type: terms, version: "<version>", effective_date: YYYY-MM-DD, path: legal/terms.md, requires_reacceptance: false}
    - {type: privacy, version: "<version>", effective_date: YYYY-MM-DD, path: legal/privacy.md, requires_reacceptance: false}
    - {type: cookies, version: "<version>", effective_date: YYYY-MM-DD, path: legal/cookies.md, requires_reacceptance: false}
security:
  cors_origins: ["https://<your-domain>"]
```

Do not put prices or Credit amounts in Knowledge_Base markdown: the Assistant states them only from the generated `plan:*` entries.

Check the configuration before starting:

```bash
dc run --rm --no-deps api python -m ddi_ai.config.loader --validate --profile prod --strict
```

### Operator files in the containers

The image contains `config/`, but not `knowledge_base/`, your legal documents or the GeoLite2 database. Mount them read-only into the app containers with an override file next to `docker-compose.prod.yml` (compose merges `volumes` by container path, so the storage mounts stay):

```yaml
# docker-compose.operator.yml
services:
  api:
    volumes:
      - ./knowledge_base:/app/knowledge_base:ro
      - ./legal:/app/legal:ro
      - ./geoip:/app/geoip:ro          # only if you use GeoLite2
  worker:
    volumes:
      - ./knowledge_base:/app/knowledge_base:ro
      - ./legal:/app/legal:ro
  beat:
    volumes:
      - ./knowledge_base:/app/knowledge_base:ro
      - ./legal:/app/legal:ro
```

## GeoLite2 database

Sign-in records an approximate location ("City, Country") for the session list, looked up offline in a MaxMind GeoLite2-City database (`ddi_ai/accounts/device.py`). It is optional: without it, sessions show no location and sign-in works normally.

1. Create a free MaxMind account, accept the GeoLite2 licence, and download `GeoLite2-City.mmdb` (or keep it current with `geoipupdate`).
2. Place it at `./geoip/GeoLite2-City.mmdb` on the host and mount `./geoip` into the api container (override file above).
3. Set `DDI_GEOIP_CITY_DB=/app/geoip/GeoLite2-City.mmdb` in `.env.production`.

The lookup needs the optional `geoip2` Python package. It is not in the requirements files, so the current image logs `GeoLite2 lookup disabled` once and records no location until `geoip2` is added to `requirements-prod.txt` and the image is rebuilt.

## Analytics and the cookie banner

Analytics is off by default (`analytics.enabled: false`). To turn it on, set it in **both** places, because no API exposes the backend flag to the browser:

- backend: `analytics.enabled: true` in the prod config;
- frontend (build time): create `frontend/.env.production` containing `VITE_ANALYTICS_ENABLED=true`, then rebuild the frontend image (`dc up -d --build frontend`). Vite reads it during `npm run build`.

With only the frontend flag set, the banner shows but the backend answers 404 on `POST /api/privacy/cookie-consent`. Leave both unset to run without analytics or a consent banner.

## Database migrations

Run the migrations in this order. Take a backup first on an existing deployment (`scripts/backup.sh`). The `docker-compose.prod.yml` header comment points here.

```bash
# 1. Schema up to 0010 (0005 accounts/sessions ... 0010 voice encryption)
dc exec api alembic upgrade 0010

# 2. Encrypt existing plaintext PII with DDI_DATA_KEK: emails (email_ct + email_hmac blind index),
#    display names, voice files (*.enc) and voice embeddings (embedding_ct). Prints counts only.
dc exec api ddi security migrate-pii --dry-run
dc exec api ddi security migrate-pii            # resumable and idempotent; exits non-zero until complete

# 3. Verify: both must report nothing left
dc exec api ddi security migrate-pii --dry-run
dc exec postgres psql -U ddi_ai -d ddi_ai -c \
  "SELECT count(*) AS users_without_ciphertext FROM users WHERE email_ct IS NULL OR email_hmac IS NULL;"   # expect 0

# 4. Drop the plaintext email column (0011)
dc exec api alembic upgrade head
```

Migration 0011 refuses to run (and changes nothing) while any `users` row has `email_ct IS NULL`. After it, plaintext emails are gone from the database; a downgrade cannot restore them (decrypt `email_ct` with the KEK or restore a pre-upgrade backup).

The application no longer reads or writes `users.email`: accounts are looked up by `email_hmac` and the address is decrypted from `email_ct`. Apply 0011 (step 4) once `migrate-pii` has run and step 3 reports nothing left. Only `ddi security migrate-pii` reads the plaintext column, and only while it exists. On a fresh install 0011 passes its check with zero users, so `alembic upgrade head` can follow `migrate-pii` directly.

## Bootstrap the first Admin

```bash
dc exec api ddi admin bootstrap --email <admin-email>
```

The command prompts for the password (hidden, asked twice), applies the password policy and breach check, and creates the Admin only when no active Admin exists. Enrol MFA at the first sign-in.

Alternative without a shell: set `auth.bootstrap_admin_email` in the config and `BOOTSTRAP_ADMIN_PASSWORD` in `.env.production`, start the stack once, then remove both and restart.

## Stripe webhook

In the Stripe Dashboard (live mode) → Developers → Webhooks → Add endpoint:

- Endpoint URL: `https://<your-domain>/api/billing/webhook`
- Events to send (the ones `ddi_ai/billing/webhooks.py` handles):
  - `checkout.session.completed`
  - `checkout.session.async_payment_succeeded`
  - `invoice.paid`
  - `customer.subscription.updated`
  - `customer.subscription.deleted`
  - `charge.refunded`
  - `charge.dispute.created`
- Copy the signing secret (`whsec_...`) into `STRIPE_WEBHOOK_SECRET` and restart the api and worker (`dc up -d api worker`).

The endpoint is public and authenticated only by the `Stripe-Signature` header (signatures older than `billing.webhook_tolerance_s`, default 300 s, are rejected). It answers 400 for a bad signature or payload, 200 once the event is stored, and 500 when it could not be stored, so Stripe retries. Entitlements are granted by the verified webhook, never by the checkout return URL. Configure the Stripe Customer Portal in the Dashboard as well; the "manage billing" button opens it. `billing.provider` must stay `stripe` in production (the `fake` provider is refused).

## Celery beat

The `beat` service in `docker-compose.prod.yml` schedules the periodic jobs: Entitlement expiry, webhook-id purge, security alerts, privacy deletions and retention, and the cost report. It only enqueues; the `worker` service executes them, so both must run.

- Run exactly **one** beat instance. Do not scale it (`--scale beat=2` would run every job twice).
- Check it: `dc ps beat` (healthy once its schedule file exists) and `dc logs --tail 50 beat`.
- It has no access to `storage/` or the Docker socket.

## Backups with restic

`scripts/backup.sh` writes a Postgres dump and a storage tarball to `BACKUP_DIR`. Set `BACKUP_DIR=/srv/ddi-secure/backups` in `.env.production` so the staging copies stay on the LUKS volume. Copy them off the host **only** through restic, which encrypts the repository (Req 16.2). Leave `RCLONE_REMOTE` unset: it copies the dumps off-host unencrypted. To use an rclone-supported store, point restic at it instead (`RESTIC_REPOSITORY=rclone:<remote>:<path>`).

```bash
sudo apt install restic

# Repository password: root-only file, NOT on the LUKS volume, NOT in .env.production.
# Keep a copy in a password manager; without it the backups cannot be restored.
sudo install -m 600 /dev/null /root/.ddi-restic-password
python3 -c "import secrets; print(secrets.token_urlsafe(48))" | sudo tee /root/.ddi-restic-password > /dev/null

# Repository settings (root-only)
sudo install -m 600 /dev/null /root/.ddi-restic.env
sudoedit /root/.ddi-restic.env
#   RESTIC_REPOSITORY=sftp:backup@<backup-host>:/srv/restic/ddi-ai    # or s3:..., b2:..., rclone:<remote>:<path>
#   RESTIC_PASSWORD_FILE=/root/.ddi-restic-password
#   plus the backend credentials, e.g. AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY or B2_ACCOUNT_ID / B2_ACCOUNT_KEY

sudo bash -c 'set -a; . /root/.ddi-restic.env; set +a; restic init'
```

Nightly job, e.g. `/usr/local/sbin/ddi-backup` (`chmod 700`), run from root's crontab (`15 3 * * * /usr/local/sbin/ddi-backup >> /var/log/ddi-ai-backup.log 2>&1`):

```bash
#!/usr/bin/env bash
set -euo pipefail
mountpoint -q /srv/ddi-secure                       # never back up an unmounted volume
cd /opt/ddi-ai && scripts/backup.sh
set -a; . /root/.ddi-restic.env; set +a
restic backup /srv/ddi-secure/backups --tag ddi-ai
restic forget --tag ddi-ai --keep-daily 14 --keep-weekly 8 --prune   # pick your own retention
restic check
```

Restore and disaster recovery: [docs/BACKUP_RECOVERY.md](docs/BACKUP_RECOVERY.md) (`restic restore latest --target <dir>`, then `scripts/restore.sh`). Restoring also needs the same `DDI_DATA_KEK` and `DDI_INDEX_KEY` from your password manager.

## Verify encryption

`scripts/ops/verify_encryption.sh` is the ops checklist for Req 16.1–16.3 (CI cannot reach the VPS). Run it after the first deployment and after any change to Caddy, the volume or backups. Each step prints `PASS`, `FAIL` or `SKIP`; the exit status is 1 if anything failed. It never prints secrets, the test email or the restic repository location.

| Check | What it asserts |
|-------|-----------------|
| `tls` | `testssl.sh` against `https://$DDI_DOMAIN`: SSLv2, SSLv3, TLS 1.0 and TLS 1.1 refused, TLS 1.2 or 1.3 offered; `Strict-Transport-Security` with `max-age >= 31536000` and `includeSubDomains` on `/` and `/health`; plain HTTP gets a permanent redirect to the same URL over HTTPS |
| `raw` | the raw device or image under the volume has a LUKS2 header, and `grep -a` over the raw bytes does not find the test email |
| `restic` | `restic snapshots` opens the repository with the password from the environment and lists at least one snapshot; the raw repository files do not contain the test email |

Preparation:

```bash
sudo apt install testssl.sh jq curl          # Ubuntu installs the tool as `testssl`; the script finds either name
```

Use a test email address that you control, e.g. sign up `encryption-test@<your-domain>` so the address is stored by the platform and appears in the next backup (run the nightly backup job once). `--canary-dir` also writes a temporary file containing the address through the opened mapping and syncs it, so the raw read always has known plaintext to miss. The script checks that the directory is on a LUKS mapping backed by `--device` and removes the file on exit.

```bash
# TLS and the raw volume (root: the raw device and cryptsetup need it). Reads the whole device.
sudo bash scripts/ops/verify_encryption.sh --only tls,raw \
  --domain <your-domain> \
  --device /var/lib/ddi-secure.img \
  --email encryption-test@<your-domain> \
  --canary-dir /srv/ddi-secure/storage

# restic, with the repository settings loaded from the root-only env file
sudo bash -c 'set -a; . /root/.ddi-restic.env; set +a; \
  bash scripts/ops/verify_encryption.sh --only restic --email encryption-test@<your-domain>'
```

Pass the spare disk (e.g. `/dev/sdb`) instead of the image for option A; never the opened `/dev/mapper/ddi-secure` mapping. For a remote repository the raw-file grep is skipped unless you copy the repository locally (e.g. `rclone copy` or `sftp`) and pass `--restic-repo-dir <copy>`. `bash scripts/ops/verify_encryption.sh --help` lists every option.

## Endpoints

- `GET /health`: liveness (always 200 while the process runs)
- `GET /ready`: Postgres, Redis and storage checks (503 if any fails)
- `GET /metrics`: Prometheus metrics (internal network only)
- `POST /api/billing/webhook`: Stripe events (signature-authenticated)
- `/api/*`: application API (JWT Bearer; optional `X-API-Key`)

## Operations

- [docs/RUNBOOK.md](docs/RUNBOOK.md): checks, alerts, common problems
- [docs/BACKUP_RECOVERY.md](docs/BACKUP_RECOVERY.md): backups, restore, disaster recovery
- [docs/SECURITY.md](docs/SECURITY.md): hardening, scans (bandit, pip-audit, Trivy), secrets
