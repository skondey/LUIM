# Provider adapter template

Copy this file to a provider-specific adapter only after the operator selects a provider and plan. Replace each placeholder with an operator-supplied value or an explicit `not applicable` decision. Do not invent provider names, plans, regions, URLs, SMTP settings, Redis endpoints, storage identifiers, Supabase values, or credentials.

Related contract: [`../provider-neutral.md`](../provider-neutral.md).

## 1. Operator record

| Field | Operator input |
|---|---|
| Adapter name | `[OPERATOR_INPUT: provider adapter name]` |
| Provider | `[OPERATOR_INPUT: provider]` |
| Plan or service tier | `[OPERATOR_INPUT: plan]` |
| Region or placement | `[OPERATOR_INPUT: region]` |
| Release/image source | `[OPERATOR_INPUT: immutable image repository and release identifier]` |
| Configuration version | `[OPERATOR_INPUT: config version]` |
| Deployment owner | `[OPERATOR_INPUT: owner/team]` |
| Approval date | `[OPERATOR_INPUT: date]` |

## 2. Service definitions

Record the provider resource or process for each logical service. Keep internal service names and ports private unless the provider requires a public HTTPS ingress.

| Logical service | Provider resource/process | Release/image | Internal port or command | Public? | Health/readiness check |
|---|---|---|---|---|---|
| Frontend | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT: intended HTTPS ingress only]` | `[OPERATOR_INPUT]` |
| FastAPI API | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT: no direct backend port]` | `/health`, `/ready` |
| Celery worker | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` | No public listener | `[OPERATOR_INPUT]` |
| Celery beat | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` | No public listener | `[OPERATOR_INPUT]` |
| HTTPS ingress | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` | Intended HTTPS ingress | `[OPERATOR_INPUT]` |

Confirm here that there is one API service path, at least one worker when asynchronous features are enabled, and **exactly one active beat**. If a provider scheduler replaces Celery beat, describe the equivalent singleton mechanism and disable the duplicate process.

## 3. Network and ingress

- Private network or isolation boundary: `[OPERATOR_INPUT: network/project/security group]`
- API-to-Supabase path: `[OPERATOR_INPUT: private/restricted path and TLS behavior]`
- API/worker/beat-to-Redis path: `[OPERATOR_INPUT: private/restricted path and TLS behavior]`
- Object-storage path: `[OPERATOR_INPUT: private/restricted path and TLS behavior]`
- Public frontend origin: `[OPERATOR_INPUT: canonical HTTPS origin]`
- Public backend origin: `[OPERATOR_INPUT: HTTPS API origin]`
- Public WSS origin: `[OPERATOR_INPUT: WSS API origin]`
- Exact CORS origins: `[OPERATOR_INPUT: normalized allowlist]`
- DNS ownership: `[OPERATOR_INPUT: owner and change procedure]`
- Certificate/TLS ownership: `[OPERATOR_INPUT: provider or operator and renewal procedure]`
- Ingress forwarding trust: `[OPERATOR_INPUT: trusted proxy/forwarded-header configuration]`

Verify and record that:

- `/api/*`, `/health`, and `/ready` route to FastAPI.
- `/api/runs/{id}/events` preserves the HTTP-to-WebSocket upgrade.
- The request `Origin` reaches the application for exact validation.
- Internal API, worker, beat, PostgreSQL, Redis, and admin ports are not public.
- Refresh tokens never appear in WSS URLs, messages, or logs.

## 4. Secret injection and rotation

| Secret/configuration class | Secret-manager reference | Consumers | Rotation/restart procedure | Validation evidence |
|---|---|---|---|---|
| Supabase database connection | `[OPERATOR_SECRET: reference only]` | API, worker, migration job | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` |
| Redis connection | `[OPERATOR_SECRET: reference only]` | API, worker, beat | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` |
| Object storage credentials | `[OPERATOR_SECRET: reference only]` | API, worker, backup job | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` |
| SMTP credentials | `[OPERATOR_SECRET: reference only]` | API/worker as configured | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` |
| Signing/encryption keys | `[OPERATOR_SECRET: reference only]` | Backend services | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` |
| Provider/application credentials | `[OPERATOR_SECRET: reference only]` | Approved service only | `[OPERATOR_INPUT]` | `[OPERATOR_INPUT]` |
| Bootstrap password | `[OPERATOR_SECRET: one-time reference only]` | Bootstrap operation only | `[OPERATOR_INPUT: remove before next restart]` | `[OPERATOR_INPUT]` |

Confirm that no server secret is exposed through `VITE_*`, source control, image layers, deployment logs, browser storage, URLs, or readiness responses. Record the overlap and revocation steps for every rotated credential. Do not place actual values in this adapter.

## 5. Supabase connection mode and `pgvector`

- Supabase project identifier: `[OPERATOR_INPUT: project identifier]`
- Connection mode: `[OPERATOR_INPUT: direct, session-capable pooler, or transaction pooler]`
- Migration connection mode: `[OPERATOR_INPUT]`
- TLS requirement: `[OPERATOR_INPUT]`
- SQLAlchemy pool size/limits: `[OPERATOR_INPUT]`
- Database URL secret reference: `[OPERATOR_SECRET: reference only]`
- PostgreSQL compatibility evidence: `[OPERATOR_INPUT: test or provider evidence]`
- `pgvector` enabled/version evidence: `[OPERATOR_INPUT]`
- Vector query/index smoke-test evidence: `[OPERATOR_INPUT]`
- Backup/restore evidence: `[OPERATOR_INPUT]`

Confirm that `pgvector` is enabled before migrations and that the selected pooler mode is compatible with the application's driver, migrations, transactions, and prepared-statement behavior. Do not treat Supabase Auth or Supabase Storage as selected unless the operator records a separate migration decision.

## 6. Redis

- Service: `[OPERATOR_INPUT: managed/private Redis service]`
- `REDIS_URL` secret reference: `[OPERATOR_SECRET: reference only]`
- TLS/authentication: `[OPERATOR_INPUT]`
- Private network rule: `[OPERATOR_INPUT]`
- Connection limit and eviction policy: `[OPERATOR_INPUT]`
- Persistence/failover behavior: `[OPERATOR_INPUT]`
- Celery broker smoke test: `[OPERATOR_INPUT]`
- Session/revocation recovery behavior: `[OPERATOR_INPUT]`

Confirm that Redis is not public and that its loss behavior is documented separately from PostgreSQL and object-storage recovery. Do not record the endpoint or password here.

## 7. Durable object storage

- Backend/adapter: `[OPERATOR_INPUT]`
- Bucket/container reference: `[OPERATOR_INPUT: identifier only]`
- Endpoint/region: `[OPERATOR_INPUT: secret/config reference, not a guessed value]`
- API credential reference: `[OPERATOR_SECRET: reference only]`
- Worker credential reference: `[OPERATOR_SECRET: reference only]`
- Encryption and retention: `[OPERATOR_INPUT]`
- Upload/read/delete smoke test: `[OPERATOR_INPUT]`
- Backup/export procedure: `[OPERATOR_INPUT]`
- Restore evidence: `[OPERATOR_INPUT]`
- Ephemeral-volume exclusion evidence: `[OPERATOR_INPUT]`

Confirm that API and worker access the same durable storage and that generated files remain available after container replacement. Do not use a local container filesystem as the durable backend.

## 8. One active beat

- Beat owner/process: `[OPERATOR_INPUT]`
- Singleton mechanism or lease: `[OPERATOR_INPUT]`
- Schedule source and release: `[OPERATOR_INPUT]`
- Failover procedure: `[OPERATOR_INPUT]`
- Duplicate-scheduler prevention: `[OPERATOR_INPUT]`
- Worker queue validation: `[OPERATOR_INPUT]`
- Evidence that exactly one beat is active: `[OPERATOR_INPUT]`

A provider scheduler must not run alongside Celery beat for the same periodic jobs. Document task idempotency and retry behavior for failover.

## 9. Health, readiness, and smoke checks

| Check | Procedure or provider probe | Expected safe result | Evidence |
|---|---|---|---|
| API liveness `/health` | `[OPERATOR_INPUT]` | API process responds; no dependency details required | `[OPERATOR_INPUT]` |
| Production readiness `/ready` | `[OPERATOR_INPUT]` | Required configuration and dependencies pass | `[OPERATOR_INPUT]` |
| Supabase/PostgreSQL | `[OPERATOR_INPUT]` | Private authenticated connection and `pgvector` pass | `[OPERATOR_INPUT]` |
| Redis | `[OPERATOR_INPUT]` | Private authenticated ping and queue path pass | `[OPERATOR_INPUT]` |
| Worker | `[OPERATOR_INPUT]` | Required worker health/inspection passes | `[OPERATOR_INPUT]` |
| Catalogue/legal/plan inputs | `[OPERATOR_INPUT]` | Strict configuration passes | `[OPERATOR_INPUT]` |
| SMTP, when required | `[OPERATOR_INPUT]` | Configured readiness/smoke path passes | `[OPERATOR_INPUT]` |
| HTTP API/CORS | `[OPERATOR_INPUT]` | Exact origin behavior passes; no wildcard credentials | `[OPERATOR_INPUT]` |
| WSS | `[OPERATOR_INPUT]` | Upgrade and access-token authentication pass | `[OPERATOR_INPUT]` |

Readiness failures may expose only a dependency category and request ID. They must not expose credentials, connection strings, stack traces, secret configuration, or database contents.

## 10. Logs and monitoring

- Log destination: `[OPERATOR_INPUT]`
- Retention: `[OPERATOR_INPUT]`
- Access roles: `[OPERATOR_INPUT]`
- Request/deployment correlation fields: `[OPERATOR_INPUT]`
- Redaction configuration: `[OPERATOR_INPUT]`
- API error/latency alerts: `[OPERATOR_INPUT]`
- Worker queue/failure alerts: `[OPERATOR_INPUT]`
- Beat ownership alert: `[OPERATOR_INPUT]`
- PostgreSQL/Redis/storage alerts: `[OPERATOR_INPUT]`
- TLS/backup alerts: `[OPERATOR_INPUT]`

Verify that logs redact access and refresh tokens, cookies, CSRF values, API keys, SMTP credentials, database/Redis URLs, Supabase service-role keys, storage credentials, signing/encryption keys, bootstrap passwords, and private request content.

## 11. Backups and restore

- PostgreSQL backup method: `[OPERATOR_INPUT]`
- PostgreSQL retention/off-site copy: `[OPERATOR_INPUT]`
- Object-storage backup method: `[OPERATOR_INPUT]`
- Object-storage retention/off-site copy: `[OPERATOR_INPUT]`
- Redis persistence or rebuild decision: `[OPERATOR_INPUT]`
- Encryption/signing key recovery: `[OPERATOR_INPUT]`
- Backup verification/checksum: `[OPERATOR_INPUT]`
- Isolated restore target: `[OPERATOR_INPUT]`
- Latest restore evidence: `[OPERATOR_INPUT]`

Complete and test the backup before migrations. A data backup without the separately protected keys is not a complete recovery. Do not store actual backup credentials or secret values in this file.

## 12. Rollback

- Previous immutable frontend release: `[OPERATOR_INPUT]`
- Previous immutable API/worker/beat release: `[OPERATOR_INPUT]`
- Compatible configuration version: `[OPERATOR_INPUT]`
- Database migration state: `[OPERATOR_INPUT]`
- Object-storage state: `[OPERATOR_INPUT]`
- Traffic drain/switch procedure: `[OPERATOR_INPUT]`
- Worker drain procedure: `[OPERATOR_INPUT]`
- Beat stop/start and singleton procedure: `[OPERATOR_INPUT]`
- Forward-fix versus restore decision: `[OPERATOR_INPUT]`
- Rollback smoke-test evidence: `[OPERATOR_INPUT]`

Preserve failed-release logs before rollback. Do not blindly downgrade a database migration. Restore data only through the tested procedure, then verify `/health`, `/ready`, CORS, authentication, access checks, ownership, object access, WSS, worker queues, and one active beat before reopening traffic.

## 13. Approval

- [ ] Provider and plan satisfy the long-running service contract.
- [ ] Private networking and ingress controls are verified.
- [ ] Secret injection and rotation are verified without frontend exposure.
- [ ] Supabase connection mode, PostgreSQL compatibility, and `pgvector` are verified.
- [ ] Redis and durable object storage are verified.
- [ ] WSS, health, readiness, logs, backups, and restore checks are verified.
- [ ] One active beat is verified.
- [ ] Rollback evidence is attached.
- [ ] All placeholders are complete or explicitly marked as a deliberate blocker.

Approval owner: `[OPERATOR_INPUT]`

Approval record: `[OPERATOR_INPUT]`
