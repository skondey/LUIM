# Luim Deployment Guide

Luim ships as one Docker image (`Dockerfile`: FastAPI under gunicorn/uvicorn on port 8080; the same image runs the Celery worker and Celery beat) plus an nginx image for the web UI (`frontend/Dockerfile`). Files are stored on local disk (`STORAGE_PATH`). In production, Postgres, Redis, `storage/` and the backup staging directory are bind mounts under `LUIM_SECURE_ROOT`, an opened LUKS2 volume (see [Encrypted volume](#encrypted-volume-luks2)). No MinIO or object store is required.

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
| `docs/deployment/first-admin.md` | First-admin bootstrap, audit verification, MFA enrollment, and one-time secret cleanup |


## Deployment order

1. [Secrets](#secrets): fill in `.env.production`.
2. [Encrypted volume](#encrypted-volume-luks2): create, open and mount the LUKS2 volume at `LUIM_SECURE_ROOT`.
3. [Operator-supplied configuration](#operator-supplied-configuration): plans, caps, legal documents, Knowledge_Base, CORS origins and the rest. The prod profile refuses to start without them.
4. [GeoLite2 database](#geolite2-database) (optional) and [analytics](#analytics-and-the-cookie-banner) (optional).
5. Start the stack, then run the [migrations in order](#database-migrations), including the PII migration. Take the [backup](#back-up-before-you-migrate) first.
6. [Bootstrap the first Admin](#bootstrap-the-first-admin).
7. [Stripe webhook](#stripe-webhook).
8. [restic backups](#backups-with-restic).
9. [Verify encryption](#verify-encryption).

All commands below run from the repository root on the VPS (e.g. `/opt/luim`). The examples use this alias:

```bash
alias dc='docker compose --env-file .env.production -f docker-compose.prod.yml -f docker-compose.operator.yml'
```

`docker-compose.operator.yml` is the small override file from [Operator files in the containers](#operator-files-in-the-containers). Drop the second `-f` if you do not use one.

## Quick start (VPS)

```bash
cp .env.production.example .env.production && chmod 600 .env.production   # fill in values (see Secrets)
# LUKS2 volume opened and mounted at LUIM_SECURE_ROOT, operator config filled in (see below)
dc up -d --build
dc exec api alembic upgrade 0010                 # not head: see "Database migrations"
dc exec api luim security migrate-pii
dc exec api luim admin bootstrap --email kondey@desertdiamondinc.com
curl -fsS https://<your-domain>/health
```

## Secrets

All secrets live in `.env.production` (never committed, `chmod 600`). Keep that file, and a copy of `LUIM_DATA_KEK` and `LUIM_INDEX_KEY` in a password manager, **off** the LUKS volume and out of the backups (Req 16.3): a copy of the database, storage and backups alone must not be enough to decrypt anything.

`docker-compose.prod.yml` refuses to start while `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `LUIM_DOMAIN`, `ACME_EMAIL`, `JWT_SECRET`, `SECRET_KEY`, `LUIM_SIGNING_KEY`, `LUIM_DATA_KEK`, `LUIM_INDEX_KEY`, `STRIPE_SECRET_KEY` or `STRIPE_WEBHOOK_SECRET` is empty. The prod profile also exits at startup if a required secret is missing, still equals a placeholder from the example files, or is shorter than 32 characters; it names the setting, never the value.

Generate random values with either command (both give URL-safe output, which matters for the two passwords that end up inside `DATABASE_URL` and `REDIS_URL`):

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # 64 characters
openssl rand -hex 32                                             # 64 hex characters
```

| Key | Purpose | How to get it |
|-----|---------|---------------|
| `LUIM_DOMAIN`, `ACME_EMAIL` | Public host name served by Caddy; contact address for Let's Encrypt | your DNS name and an email address |
| `POSTGRES_PASSWORD` | Postgres password (interpolated into `DATABASE_URL`) | `openssl rand -hex 32` |
| `REDIS_PASSWORD` | Redis password (interpolated into `REDIS_URL`) | `openssl rand -hex 32` |
| `DOCKER_GID` | gid owning `/var/run/docker.sock` (worker sandboxes) | `stat -c %g /var/run/docker.sock` |
| `JWT_SECRET` | Signs session tokens; >= 32 characters | `token_urlsafe(48)` |
| `SECRET_KEY` | Application secret; >= 32 characters | `token_urlsafe(48)` |
| `LUIM_SIGNING_KEY` | Signs course-file URLs; >= 32 characters | `token_urlsafe(48)` |
| `LUIM_DATA_KEK` | Key-encryption key that wraps the data keys for emails, voice recordings and embeddings, MFA secrets and other encrypted fields; >= 32 characters (an AES-256 key is derived from it with HKDF) | `token_urlsafe(48)`. Never change or lose it once data is encrypted: every encrypted field becomes unreadable. |
| `LUIM_INDEX_KEY` | HMAC key for the email blind index used by sign-in lookups; >= 32 characters | `token_urlsafe(48)`. Changing it breaks every email lookup. |
| `STRIPE_SECRET_KEY` | Stripe API key | Stripe Dashboard → Developers → API keys (live mode) |
| `STRIPE_WEBHOOK_SECRET` | Verifies webhook signatures (`whsec_...`) | shown when you create the endpoint in [Stripe webhook](#stripe-webhook) |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | Outgoing mail login (host, port and from address are `email.*` settings) | your mail provider |
| `BOOTSTRAP_ADMIN_PASSWORD` | Optional, with `auth.bootstrap_admin_email`; remove after first start | choose a strong password |
| `ANTHROPIC_API_KEY`, `ELEVENLABS_API_KEY`, `BRAVE_SEARCH_API_KEY`, optional `OPENAI_API_KEY`, `CARTESIA_API_KEY`, `REPLICATE_API_TOKEN` | LLM (including the Platform Assistant), voice and search providers | provider dashboards |
| `LUIM_API_KEYS` | Optional: comma-separated **sha256 hex digests** of API keys, not the raw keys | `printf %s "$KEY" \| sha256sum` |
| `GRAFANA_ADMIN_PASSWORD` | Monitoring stack | `token_urlsafe(48)` |
| `ASSISTANT_EVAL_API_KEY` | CI only (live adversarial Assistant run); leave unset in production | — |

The restic repository password is **not** in `.env.production`; see [Backups with restic](#backups-with-restic).

## Encrypted volume (LUKS2)

Postgres, Redis, `storage/` and the backup staging directory must sit on a LUKS2 volume mounted at `LUIM_SECURE_ROOT` (default `/srv/ddi-secure`) (Req 16.2). Use a spare disk if the plan has one, otherwise a loop image file. Keep the passphrase in a password manager; without it the data is lost.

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

Set `LUIM_SECURE_ROOT` in `.env.production` if you mount somewhere other than `/srv/ddi-secure`.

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

- `config/profiles/prod.yaml` (or a copy pointed to by `LUIM_CONFIG_DIR`). The `config/` directory is copied into the image, so rebuild after a change (`dc up -d --build`).
- Or scalar values as `LUIM__SECTION__KEY` variables in `.env.production`, e.g. `LUIM__BILLING__USD_PER_CREDIT=<value>`.

Shape of the list settings (placeholders, not suggested values; per-type plan rules are in `luim/billing/plans.py`, and invalid plan entries are left off the pricing page and logged):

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
dc run --rm --no-deps api python -m luim.config.loader --validate --profile prod --strict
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

## Replacing the Default branding

The Default branding comes from `config/branding/default.json` and the image files it references under `design/luim/assets/`. The API image carries `config/`, and the web UI image carries the first-paint fallback. After you replace `config/branding/default.json` or a Default image file, rebuild **both** images, or the first-paint fallback in the web UI stops matching the server:

```bash
dc up -d --build      # rebuilds the api, worker, beat and frontend images and restarts them
```

## GeoLite2 database

Sign-in records an approximate location ("City, Country") for the session list, looked up offline in a MaxMind GeoLite2-City database (`luim/accounts/device.py`). It is optional: without it, sessions show no location and sign-in works normally.

1. Create a free MaxMind account, accept the GeoLite2 licence, and download `GeoLite2-City.mmdb` (or keep it current with `geoipupdate`).
2. Place it at `./geoip/GeoLite2-City.mmdb` on the host and mount `./geoip` into the api container (override file above).
3. Set `LUIM_GEOIP_CITY_DB=/app/geoip/GeoLite2-City.mmdb` in `.env.production`.

The lookup needs the optional `geoip2` Python package. It is not in the requirements files, so the current image logs `GeoLite2 lookup disabled` once and records no location until `geoip2` is added to `requirements-prod.txt` and the image is rebuilt.

## Analytics and the cookie banner

Analytics is off by default (`analytics.enabled: false`). To turn it on, set it in **both** places, because no API exposes the backend flag to the browser:

- backend: `analytics.enabled: true` in the prod config;
- frontend (build time): create `frontend/.env.production` containing `VITE_ANALYTICS_ENABLED=true`, then rebuild the frontend image (`dc up -d --build frontend`). Vite reads it during `npm run build`.

With only the frontend flag set, the banner shows but the backend answers 404 on `POST /api/privacy/cookie-consent`. Leave both unset to run without analytics or a consent banner.

## Database migrations

Run the migrations in this order. The backup comes first.

### Back up before you migrate

On an existing deployment, take a database and storage backup before you run any migration in production, and before the upgrade step. Run it from the repository root:

```bash
scripts/backup.sh
```

The script writes a Postgres dump and a storage tarball to `BACKUP_DIR`. Check that both files exist, then keep a copy off the host with restic (see [Backups with restic](#backups-with-restic)) before you continue.

### Restore the backup

Use this procedure if the upgrade must be undone or the data must be recovered. Restoring replaces the current database and the contents of the storage volume:

1. List the backups that are on the host: `scripts/restore.sh` with no argument prints the available stamps.
2. Restore the stamp you need: `scripts/restore.sh <STAMP>`. Add `--yes` to skip the confirmation prompt.
3. If the backup exists only in the restic repository, first load the restic environment and run `restic restore latest --target /tmp/restore`. The files are then under `/tmp/restore/srv/ddi-secure/backups`. Set `BACKUP_DIR=/tmp/restore/srv/ddi-secure/backups` and run step 2 again.

Restoring also needs the same `LUIM_DATA_KEK` and `LUIM_INDEX_KEY` from your password manager.

### Data loss from the downgrade

Running the downgrade of this release's migration deletes all Org_Branding, User_Branding_Override, Brand_Asset, Lesson_Completion, Learning_Event, Saved_List, Weekly_Goal, Milestone_Text, Display_Name and Certificate completion data recorded after the upgrade. Restore the backup instead of downgrading if you need that data.

### Steps

```bash
# 1. Schema up to 0010 (0005 accounts/sessions ... 0010 voice encryption)
dc exec api alembic upgrade 0010

# 2. Encrypt existing plaintext PII with LUIM_DATA_KEK: emails (email_ct + email_hmac blind index),
#    display names, voice files (*.enc) and voice embeddings (embedding_ct). Prints counts only.
dc exec api luim security migrate-pii --dry-run
dc exec api luim security migrate-pii            # resumable and idempotent; exits non-zero until complete

# 3. Verify: both must report nothing left
dc exec api luim security migrate-pii --dry-run
dc exec postgres psql -U ddi_ai -d ddi_ai -c \
  "SELECT count(*) AS users_without_ciphertext FROM users WHERE email_ct IS NULL OR email_hmac IS NULL;"   # expect 0

# 4. Drop the plaintext email column (0011)
dc exec api alembic upgrade head
```

Migration 0011 refuses to run (and changes nothing) while any `users` row has `email_ct IS NULL`. After it, plaintext emails are gone from the database; a downgrade cannot restore them (decrypt `email_ct` with the KEK or restore a pre-upgrade backup).

The application no longer reads or writes `users.email`: accounts are looked up by `email_hmac` and the address is decrypted from `email_ct`. Apply 0011 (step 4) once `migrate-pii` has run and step 3 reports nothing left. Only `luim security migrate-pii` reads the plaintext column, and only while it exists. On a fresh install 0011 passes its check with zero users, so `alembic upgrade head` can follow `migrate-pii` directly.

## Bootstrap the first Admin

Follow the [first-admin runbook](docs/deployment/first-admin.md) for the complete procedure. The confirmed first-admin email is `kondey@desertdiamondinc.com`.

Use the existing CLI from the API container:

```bash
dc exec api luim admin bootstrap --email kondey@desertdiamondinc.com
```

The command accepts the email only. It does not accept a password argument. It prompts for the password interactively with hidden input and confirmation, applies the password policy and breach check, and creates the Admin only when no active Admin exists. The check, insert, and `auth.bootstrap_admin` audit entry are committed as one transaction. Verify the audit entry and hash chain, then enroll MFA before normal signed-in access.

Use startup configuration only for an isolated one-time start when an interactive shell is unavailable. Set `auth.bootstrap_admin_email` to the confirmed address and provide `BOOTSTRAP_ADMIN_PASSWORD` through the backend secret manager, never through a `VITE_*` variable. After successful creation and verification, remove both the startup email and password secret before the next production restart. Do not print, commit, or include either value in deployment output.

## Stripe webhook

In the Stripe Dashboard (live mode) → Developers → Webhooks → Add endpoint:

- Endpoint URL: `https://<your-domain>/api/billing/webhook`
- Events to send (the ones `luim/billing/webhooks.py` handles):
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
sudo install -m 600 /dev/null /root/.luim-restic-password
python3 -c "import secrets; print(secrets.token_urlsafe(48))" | sudo tee /root/.luim-restic-password > /dev/null

# Repository settings (root-only)
sudo install -m 600 /dev/null /root/.luim-restic.env
sudoedit /root/.luim-restic.env
#   RESTIC_REPOSITORY=sftp:backup@<backup-host>:/srv/restic/luim    # or s3:..., b2:..., rclone:<remote>:<path>
#   RESTIC_PASSWORD_FILE=/root/.luim-restic-password
#   plus the backend credentials, e.g. AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY or B2_ACCOUNT_ID / B2_ACCOUNT_KEY

sudo bash -c 'set -a; . /root/.luim-restic.env; set +a; restic init'
```

Nightly job, e.g. `/usr/local/sbin/luim-backup` (`chmod 700`), run from root's crontab (`15 3 * * * /usr/local/sbin/luim-backup >> /var/log/luim-backup.log 2>&1`):

```bash
#!/usr/bin/env bash
set -euo pipefail
mountpoint -q /srv/ddi-secure                       # never back up an unmounted volume
cd /opt/luim && scripts/backup.sh
set -a; . /root/.luim-restic.env; set +a
# The tag stays "ddi-ai" so existing snapshots remain in the same retention set.
restic backup /srv/ddi-secure/backups --tag ddi-ai
restic forget --tag ddi-ai --keep-daily 14 --keep-weekly 8 --prune   # pick your own retention
restic check
```

Restore and disaster recovery: [docs/BACKUP_RECOVERY.md](docs/BACKUP_RECOVERY.md) (`restic restore latest --target <dir>`, then `scripts/restore.sh`). Restoring also needs the same `LUIM_DATA_KEK` and `LUIM_INDEX_KEY` from your password manager.

## Verify encryption

`scripts/ops/verify_encryption.sh` is the ops checklist for Req 16.1–16.3 (CI cannot reach the VPS). Run it after the first deployment and after any change to Caddy, the volume or backups. Each step prints `PASS`, `FAIL` or `SKIP`; the exit status is 1 if anything failed. It never prints secrets, the test email or the restic repository location.

| Check | What it asserts |
|-------|-----------------|
| `tls` | `testssl.sh` against the `--domain` host over HTTPS: SSLv2, SSLv3, TLS 1.0 and TLS 1.1 refused, TLS 1.2 or 1.3 offered; `Strict-Transport-Security` with `max-age >= 31536000` and `includeSubDomains` on `/` and `/health`; plain HTTP gets a permanent redirect to the same URL over HTTPS |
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
sudo bash -c 'set -a; . /root/.luim-restic.env; set +a; \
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

## Upgrading from the ddi-ai names

This upgrade renames the code package to `luim`, the CLI to `luim`, the env variables to `LUIM_`, and the images, containers and networks to `luim` names. No data moves. Existing env files work without edits. The old `DDI_` names still work, but they are deprecated: the app logs a warning for each `DDI_` variable it reads, once per process start. If a `DDI_` name and its `LUIM_` name are both set, the `LUIM_` value is used and the `DDI_` value is ignored with a warning. Rename the variables in `.env.production` when convenient.

Run the steps of this section during the upgrade. The backup comes first: see [Back up before you migrate](#back-up-before-you-migrate).

### Renamed variables

| Previous name | Current name | Notes |
|---|---|---|
| `DDI__<SECTION>__<KEY>` | `LUIM__<SECTION>__<KEY>` | Nested settings, e.g. `LUIM__BILLING__USD_PER_CREDIT` |
| `DDI_PROFILE` | `LUIM_PROFILE` | |
| `DDI_CONFIG_DIR` | `LUIM_CONFIG_DIR` | |
| `DDI_DATA_KEK` | `LUIM_DATA_KEK` | Same value, new name |
| `DDI_INDEX_KEY` | `LUIM_INDEX_KEY` | Same value, new name |
| `DDI_SIGNING_KEY` | `LUIM_SIGNING_KEY` | Same value, new name |
| `DDI_WEBHOOK_SECRET` | `LUIM_WEBHOOK_SECRET` | Same value, new name |
| `DDI_API_KEYS` | `LUIM_API_KEYS` | Same value, new name |
| `DDI_API_KEY_REQUIRED` | `LUIM_API_KEY_REQUIRED` | |
| `DDI_RATE_LIMIT_PER_MINUTE` | `LUIM_RATE_LIMIT_PER_MINUTE` | |
| `DDI_GEOIP_CITY_DB` | `LUIM_GEOIP_CITY_DB` | |
| `DDI_E2E`, `DDI_E2E_UI_URL`, `DDI_UPDATE_SNAPSHOT`, `DDI_UPDATE_GOLDEN`, `DDI_TEST_DIND` | `LUIM_E2E`, `LUIM_E2E_UI_URL`, `LUIM_UPDATE_SNAPSHOT`, `LUIM_UPDATE_GOLDEN`, `LUIM_TEST_DIND` | Test runs only |
| `DDI_SECURE_ROOT` | `LUIM_SECURE_ROOT` | Compose. Default `/srv/ddi-secure` is unchanged. |
| `DDI_DOMAIN` | `LUIM_DOMAIN` | Compose and Caddy |
| `DDI_IMAGE_TAG` | `LUIM_IMAGE_TAG` | Compose |

The image's built-in default profile moves from `ENV DDI_PROFILE=prod` to `ENV LUIM_DEFAULT_PROFILE=prod`. Operators do not set it.

### The `luim` command and the `ddi` alias

Use `luim` in every command, for example `dc exec api luim security migrate-pii`. The `ddi` command still runs. It writes one deprecation line to standard error and then behaves exactly like `luim`. It is kept in the first release that ships `luim`. The earliest release that removes it is the second release that ships `luim`, and the changelog announces the removal first. The `DDI_` env fallbacks follow the same schedule.

### Keep the checkout directory, the project name and the bind-mount root

Compose names each named volume `<project>_<volume>`. The project name is `COMPOSE_PROJECT_NAME`, or the checkout directory name when that variable is unset. The upgraded stack finds its data only when both stay the same. Keep these unchanged:

- the checkout directory name, or `COMPOSE_PROJECT_NAME`;
- the bind-mount root, `LUIM_SECURE_ROOT` (or `DDI_SECURE_ROOT`), default `/srv/ddi-secure`, with its `postgres`, `redis`, `storage` and `backups` folders.

Postgres and Redis data in the production file sit in bind mounts under the secure root, so they do not depend on the project name. The named volumes `caddy_data`, `caddy_config`, `prometheus_data` and `grafana_data` do. In the local `docker-compose.yml`, `postgres_data` and `redis_data` are named volumes too.

If you must change the checkout directory name or `COMPOSE_PROJECT_NAME`, copy the named volumes before you start the renamed stack. This is a different step from the one-time copy into the LUKS volume in [Encrypted volume](#encrypted-volume-luks2).

1. Take the backup described in [Back up before you migrate](#back-up-before-you-migrate).
2. With the old stack still running, record the originals. Use the Postgres row count per table and the Redis key count:

   ```bash
   dc exec postgres psql -U ddi_ai -d ddi_ai -At -c "SELECT table_name, (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I', table_name), false, true, '')))[1]::text::bigint FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name;"
   dc exec redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli DBSIZE'
   ```

3. Stop the old stack with `dc down`. The named volumes stay.
4. Copy each named volume to its new name. Find the names with `docker volume ls`:

   ```bash
   docker run --rm -v <old-project>_caddy_data:/from -v <new-project>_caddy_data:/to alpine cp -a /from/. /to/
   ```

   Repeat the command for `caddy_config`, `prometheus_data` and `grafana_data`. In the local `docker-compose.yml`, repeat it for `postgres_data` and `redis_data` too.

5. Compare the copies with the originals from step 2 before you start the renamed stack. For the local file, run a temporary container on each copied volume and run the same queries. Stop each container when you are done:

   ```bash
   docker run -d --rm --name luim-copy-check-pg -v <new-project>_postgres_data:/var/lib/postgresql/data pgvector/pgvector:pg16
   docker exec luim-copy-check-pg psql -U ddi_ai -d ddi_ai -At -c "<the query from step 2>"
   docker stop luim-copy-check-pg

   docker run -d --rm --name luim-copy-check-redis -v <new-project>_redis_data:/data redis:7-alpine redis-server --appendonly yes
   docker exec luim-copy-check-redis redis-cli DBSIZE
   docker stop luim-copy-check-redis
   ```

   In the production file, Postgres and Redis do not move, so compare their counts with step 2 after the stack starts.

6. Start the renamed stack only when every count matches. If a count differs, do not start the stack. Restore from the backup instead.
7. Remove the old volumes with `docker volume rm` after the renamed stack has run and you have checked it.

### Containers and networks

- Local development: `docker compose up -d postgres redis` recreates the containers as `luim-postgres` and `luim-redis` on the same volumes. The production file sets no container names, so its containers keep their names.
- Compose creates the `luim-edge` and `luim-backend` networks. The old `ddi-edge` and `ddi-backend` networks stay in place, unused, until you remove them.
- After the renamed stack and the monitoring stack run, remove the old networks: `docker network rm ddi-edge ddi-backend ddi-monitoring`.

### Monitoring stack

The monitoring stack joins the edge network, so restart it around the upgrade:

```bash
# before the upgrade: stop the monitoring stack
docker compose --env-file .env.production -f docker-compose.monitoring.yml down

# after the main stack is up on luim-edge: start it again
docker compose --env-file .env.production -f docker-compose.monitoring.yml up -d
```

The Grafana dashboard uid changes from `ddi-ai-api` to `luim-api`. Its URL changes from `/d/ddi-ai-api/...` to `/d/luim-api/...`, so update any bookmarks.

### Logs and your own scripts

- Logger names are now under `luim.*`, for example `luim.orchestrator`. The audit logger keeps the name `ddi_ai.access.audit`. Update any log filter or routing rule that matches on logger names.
- Replace `ddi_ai` module paths in scripts, cron jobs and aliases that you own:

| Previous | Replacement |
|---|---|
| `python -m ddi_ai.<module>` | `python -m luim.<module>` |
| `celery -A ddi_ai.workers.celery_app ...` | `celery -A luim.workers.celery_app ...` |
| `from ddi_ai.<module> import ...` | `from luim.<module> import ...` |
| `ddi <command>` | `luim <command>` |

`ddi_ai` import paths keep working only in a release that ships the compatibility shim. `python -m ddi_ai` never works through the shim.
