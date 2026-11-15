# Changelog

## Unreleased

### Changed: the code package, CLI, env names, images, containers and networks are named LUIM

The Python package `ddi_ai` is now `luim`. The console command `ddi` is now `luim`, and the Docker images, containers and networks use `luim` names. The old `ddi` command and `DDI_` env names keep working for at least one release, with deprecation notices.

Existing env files need no edit, and no data moves. Postgres rows, Redis keys, storage files and Caddy certificates stay where they are. The upgrade steps are in [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md#upgrading-from-the-ddi-ai-names).

#### Renamed names

| Item | Before | After |
|---|---|---|
| Python package | `ddi_ai` | `luim` |
| Distribution and frontend package names | `ddi-ai`, `ddi-ai-voice-studio` | `luim`, `luim-voice-studio` |
| Console command | `ddi` | `luim`. `ddi` stays as a deprecated alias. |
| Nested env prefix | `DDI__` | `LUIM__`. `DDI__` is still read. |
| Flat env variables | `DDI_PROFILE`, `DDI_CONFIG_DIR`, `DDI_DATA_KEK`, `DDI_INDEX_KEY`, `DDI_SIGNING_KEY`, `DDI_WEBHOOK_SECRET`, `DDI_API_KEYS`, `DDI_API_KEY_REQUIRED`, `DDI_RATE_LIMIT_PER_MINUTE`, `DDI_GEOIP_CITY_DB` | Same names with `LUIM_`. `DDI_` is still read. |
| Test switches | `DDI_E2E`, `DDI_E2E_UI_URL`, `DDI_UPDATE_SNAPSHOT`, `DDI_UPDATE_GOLDEN`, `DDI_TEST_DIND` | `LUIM_E2E`, `LUIM_E2E_UI_URL`, `LUIM_UPDATE_SNAPSHOT`, `LUIM_UPDATE_GOLDEN`, `LUIM_TEST_DIND`. `DDI_` is still read. |
| Compose variables | `DDI_SECURE_ROOT`, `DDI_DOMAIN`, `DDI_IMAGE_TAG` | `LUIM_SECURE_ROOT`, `LUIM_DOMAIN`, `LUIM_IMAGE_TAG`. `DDI_` is still read. |
| Image profile | `ENV DDI_PROFILE=prod` | `ENV LUIM_DEFAULT_PROFILE=prod` |
| Images | `ddi-ai`, `ddi-ai-frontend` | `luim`, `luim-frontend` |
| Containers (`docker-compose.yml`) | `ddi-ai-postgres`, `ddi-ai-redis` | `luim-postgres`, `luim-redis` |
| Networks | `ddi-edge`, `ddi-backend`, `ddi-monitoring` | `luim-edge`, `luim-backend`, `luim-monitoring` |
| Caddy site address | `{$DDI_DOMAIN}` | `{$LUIM_DOMAIN}` |
| Grafana dashboard | uid `ddi-ai-api`, provider and tag `ddi-ai`, file `ddi-ai.yml`, mount `ddi-ai.json` | uid `luim-api`, title "LUIM API", provider and tag `luim`, file `luim.yml`, mount `luim.json` |
| Celery app name and hard-coded logger names | `ddi_ai`, `ddi_ai.orchestrator`, ... | `luim`, `luim.orchestrator`, ... (the audit logger is not renamed) |

#### Names that keep their values

These are Stable_Legacy_Names. The code reads them under the old values, so stored data, alerts, receivers and log routing keep matching.

| Name | Why it stays |
|---|---|
| Celery task names, including `ddi_ai.scripts.generate_lesson_script` | Messages queued before the upgrade still run with their arguments. |
| Redis key prefixes `ddi:run:`, `ddi:auth:` and the other key prefixes | Run checkpoints and sessions keep their keys. |
| Legacy package name `ddi_ai` in LLM cache keys | Responses cached before the rename are reused. |
| Alembic revision ids, `down_revision` values and the `alembic_version` table | Migration history is unchanged. |
| Prometheus metrics `ddi_*` and job `ddi-api` | Alert rules and dashboards keep matching. |
| Webhook headers `X-DDI-Signature` and `X-DDI-Timestamp` | Webhook receivers keep working. |
| Audit logger `ddi_ai.access.audit` | Log routing keeps matching. |
| Event names `ddi.audit_purge` and `ddi.ledger_erase` | Recorded events keep their names. |
| Export format `ddi-ai-export` | Existing exports keep their format name. |
| Backup prefix `ddi-ai-` (`BACKUP_PREFIX` in `scripts/backup.sh` and `scripts/restore.sh`) | Existing backups and restic snapshots stay in the same set. |
| Sandbox names `ddi-sbx-` and `DDI_REGISTRY` | Sandbox containers keep their names. |
| Named volumes `postgres_data`, `redis_data`, `caddy_data`, `caddy_config`, `prometheus_data`, `grafana_data`; bind-mount root `/srv/ddi-secure` | Data stays on the same volumes and paths. |
| Storage key prefixes `ddi-ai.pref.`, `ddi.sidebar.`, `ddi.voice.` | Read by the storage key migrator. |

Internal identifiers keep their values so that no user is signed out and no data becomes unreadable. These are the KEK and DEK context strings `ddi-ai:kek:v1` and `ddi-ai:dek:<category>`, the CSRF context `ddi-ai:csrf:v1:`, the cookies `__Host-ddi_csrf` and `__Host-ddi_rt`, the JWT issuer `ddi-ai`, and the Postgres database, user and dev password `ddi_ai`.

#### Deprecated names

- **`ddi` command.** It writes one deprecation line to standard error, then runs `luim` with the same arguments, output and exit status. It is kept in the first release that ships `luim`. Its earliest removal is the second release that ships `luim`, and the changelog announces the removal before it happens.
- **`DDI_` env names, including `DDI__`.** The app reads them as fallbacks and logs one warning per variable for each process start. If a `DDI_` name and its `LUIM_` name are both set, the `LUIM_` value is used and the `DDI_` name is ignored with a warning. The earliest removal is the same release as for the `ddi` command.
- **`DDI_SECURE_ROOT`, `DDI_DOMAIN` and `DDI_IMAGE_TAG`.** The compose files read these as fallbacks when the `LUIM_` name is unset.
