# Provider-neutral deployment contract

This document defines the production contract for the DDI Agent AI workload. It is an operator handoff document, not a provider selection. Complete every `[OPERATOR_INPUT: ...]` field before production approval. Do not replace a placeholder with a guessed provider, plan, region, URL, credential, SMTP setting, Redis endpoint, storage bucket, or Supabase project.

## Scope and hosting decision

The supported production shape is one hosting arrangement that can run the frontend, a long-running FastAPI API, a Celery worker, and exactly one active Celery beat. Supabase PostgreSQL with `pgvector`, managed Redis, and durable object storage are external dependencies. The arrangement must provide HTTPS ingress, private service-to-service networking, secret injection, WebSocket upgrades, health/readiness checks, logs, backups, and rollback controls.

Vercel is recorded as **frontend-transition hosting only**. It may build and serve the frontend and remain an approved transition origin while the API is hosted elsewhere. Vercel-only hosting is not the production runtime for this application.

Vercel-only, shared hosting, and ordinary cPanel plans cannot serve the complete workload because the application requires all of the following at the same time:

- A long-running FastAPI process for HTTP routes, authentication, readiness, and WebSockets.
- A long-running Celery worker for asynchronous course, media, mail, and maintenance work.
- Exactly one active Celery beat process for periodic jobs. Request-triggered functions alone cannot replace this singleton scheduler.
- Authenticated Redis connectivity for sessions, revocation, rate limits, and Celery queues.
- Durable storage shared by API and worker processes. Container or function-local files are not application storage.
- A reverse proxy or managed ingress that preserves HTTP-to-WebSocket upgrades and trusted forwarding headers.
- Private connectivity from application services to Supabase PostgreSQL, Redis, and object storage.
- Secret injection and rotation without exposing server secrets in frontend build variables.

Shared hosting and ordinary cPanel plans generally provide a web/PHP process and a control panel, but do not provide the required persistent Python services, Celery processes, private network, Redis access, WebSocket routing, container/process supervision, or durable shared object storage. A cPanel web directory and a static frontend therefore cannot replace the API, worker, beat, or ingress services.

A provider is acceptable only when its selected plan demonstrably satisfies this contract. A provider name by itself is not an approval.

## Operator inputs

Record values in the operator's deployment system or secret manager. Keep this document free of actual credentials and deployment-specific values.

| Input | Required value or decision |
|---|---|
| Hosting provider and plan | `[OPERATOR_INPUT: provider and plan]` |
| Region or placement | `[OPERATOR_INPUT: region or placement]` |
| Frontend deployment target | `[OPERATOR_INPUT: frontend host and deployment identifier]` |
| Canonical frontend origin | `[OPERATOR_INPUT: HTTPS frontend origin]` |
| Backend HTTPS origin | `[OPERATOR_INPUT: HTTPS API origin]` |
| Backend WSS origin | `[OPERATOR_INPUT: WSS API origin]` |
| CORS allowlist | `[OPERATOR_INPUT: exact frontend origins, normalized without trailing slash]` |
| Same-origin or cross-origin topology | `[OPERATOR_INPUT: topology and cookie decision]` |
| Supabase project | `[OPERATOR_INPUT: project identifier]` |
| Supabase connection mode | `[OPERATOR_INPUT: direct connection or pooler mode, including transaction/session mode]` |
| PostgreSQL connection secret | `[OPERATOR_SECRET: DATABASE_URL or equivalent server-side value]` |
| Redis service and connection secret | `[OPERATOR_INPUT/SECRET: managed Redis service and REDIS_URL]` |
| Object-storage service and connection secrets | `[OPERATOR_INPUT/SECRET: backend, bucket/container, endpoint, region, and credentials]` |
| SMTP service and secrets | `[OPERATOR_INPUT/SECRET: SMTP host, port, TLS mode, sender, and credentials]` |
| Secret-manager scope | `[OPERATOR_INPUT: secret store and runtime scopes]` |
| Backup destination and retention | `[OPERATOR_INPUT: database, object-storage, and configuration backup policy]` |
| Rollback image/configuration | `[OPERATOR_INPUT: immutable release identifier and compatible config version]` |

The frontend may receive only non-secret `VITE_*` configuration required to address the API. Supabase service-role keys, database passwords, Redis credentials, object-storage credentials, SMTP credentials, signing keys, encryption keys, and bootstrap passwords are server-side values and must never be put in `VITE_*` variables, source control, browser storage, URLs, or logs.

## Service definitions

Run these as separate logical services even when a one-host deployment places them in one isolated project or container stack.

| Service | Required responsibility | Public exposure | State and dependencies |
|---|---|---|---|
| Frontend | Serve the built Vite/React application. | Public through the selected HTTPS frontend origin. | No server secrets. Uses the operator-supplied backend origin for API and WSS calls. |
| FastAPI API | Serve HTTP API, authentication, access checks, health/readiness, and WebSocket endpoints. | Only through intended HTTPS ingress. Do not publish its internal port directly. | Stateless process using Supabase PostgreSQL, Redis, object storage, and configured SMTP/provider integrations. |
| Celery worker | Consume asynchronous work and write results to shared external services. | No public listener. | Requires the same database, Redis, object storage, and provider secrets as its approved tasks. |
| Celery beat | Enqueue periodic tasks. | No public listener. | **Exactly one active instance.** A provider scheduler may replace it only after proving equivalent singleton and queue semantics. |
| HTTPS ingress/reverse proxy | Terminate TLS, route frontend/API/health traffic, and preserve WebSocket upgrades. | Public HTTPS only, with HTTP redirect if required. | Must forward trusted scheme/host information and must not expose internal ports. |
| Supabase PostgreSQL | Store application data and vector data. | Private or provider-restricted connection only. Never browser-accessible. | Must support the migration set, `pgvector`, backups, restore, and the chosen connection mode. |
| Managed Redis | Provide sessions, revocation, rate limits, cost caps, and Celery broker functions. | Private/authenticated connection only. Never browser-accessible. | Loss behavior must be documented. Do not treat Redis as the durable source of application files. |
| Durable object storage | Store generated files and other application-managed objects. | Via its authenticated adapter or private provider path. | Must be shared by API and worker, survive replacement, and have a tested backup/restore path. |

Do not add local Postgres or local Redis to the provider-neutral deployment. Do not use an ephemeral container filesystem as the durable storage implementation. Any provider-specific process names, image references, resource sizes, ports, domains, or service identifiers belong in the adapter file and must remain operator inputs until selected.

## Private networking and ingress

- Put the API, worker, and beat on the provider's private network or equivalent isolated service network.
- Permit outbound access only to the required Supabase, Redis, object-storage, SMTP, and application-provider endpoints. Record any firewall or egress policy in the adapter.
- Expose only the provider's intended HTTPS ingress. Do not expose FastAPI, Celery, PostgreSQL, Redis, monitoring dashboards, or worker control endpoints directly to the public internet.
- Route `/api/*`, `/health`, and `/ready` to the FastAPI service.
- Route the run-events WebSocket endpoint, including `/api/runs/{id}/events`, to FastAPI with an HTTP-to-WebSocket upgrade.
- Preserve the external HTTPS scheme and the original `Origin` through trusted proxy headers. Configure the application to trust forwarding headers only from the ingress path.
- Configure credentialed CORS with exact operator-supplied origins. Do not use a wildcard with credentials.
- The WebSocket handshake must validate the exact frontend origin and use the short-lived access-token flow. Never put a refresh token in a URL, query string, WebSocket message, or log.

The adapter must state how private networking, ingress, DNS, certificates, origin allowlists, internal service names, and WSS upgrades are configured. It must not claim that a frontend deployment proxy supplies the missing API, worker, beat, Redis, or storage runtime.

## Secret injection and rotation

Inject runtime secrets from the selected provider's secret manager or an equivalent protected runtime mechanism. Do not bake secrets into images, compose files, frontend bundles, deployment manifests committed to source control, or logs.

At minimum, the backend runtime must receive the existing production configuration, including `LUIM_PROFILE=prod`, `DATABASE_URL` or equivalent Supabase connection settings, `REDIS_URL`, storage adapter settings, application signing/encryption keys, `app.public_base_url`, exact CORS origins, SMTP settings, and any enabled provider credentials. Use the repository's established configuration naming and strict production validation.

For each secret, the adapter must record:

1. The secret-manager name or reference, without the secret value.
2. The services that consume it.
3. Whether a restart or rolling replacement is required.
4. The overlap period, if old and new values must coexist.
5. The validation and revocation steps.
6. The audit evidence that the old value was removed where applicable.

Rotate database, Redis, object-storage, SMTP, signing, encryption, and provider credentials through the secret manager. Restart or replace API and worker processes together when their shared credentials require it. Rotate `JWT_SECRET` or equivalent signing keys only with an explicit session-impact decision. Never print a connection string while diagnosing rotation.

## Supabase PostgreSQL and `pgvector`

Supabase is used as the managed PostgreSQL dependency. It is not, by this contract, a replacement for the custom FastAPI authentication, application authorization, Celery, Redis, WebSocket, or object-storage runtime.

The operator must select and record one supported Supabase connection mode:

- **Direct connection:** use when the host's network and connection limits support the application's SQLAlchemy pool and migration operations.
- **Session-capable pooler connection:** use when pooling is required and the selected mode supports the application's long-lived connections and migrations.
- **Transaction pooler connection:** use only after confirming that the application's drivers, migrations, prepared statements, and transaction behavior are compatible. Do not assume transaction pooling is interchangeable with a direct connection.

The adapter must record the chosen mode, TLS requirement, pool sizing, migration connection choice, connection limit evidence, and the server-side secret reference. Do not commit the Supabase hostname, project URL, password, or pooler URL.

Before traffic is admitted:

1. Confirm PostgreSQL version compatibility with the repository migrations.
2. Enable and verify the `pgvector` extension in the Supabase project.
3. Verify the vector type, indexes, and application vector queries used by the release.
4. Run the repository's ordered migrations only after a recoverable backup exists.
5. Test a restore and a read/write smoke check from the API runtime.
6. Confirm that the browser has no direct database credentials or Supabase service-role access.

If the operator chooses Supabase Auth or Supabase Storage, record that as a separate migration decision. It is not implied by using Supabase PostgreSQL here.

## Redis

Use a managed or privately hosted authenticated Redis service supplied through `REDIS_URL`. Keep it off the public internet and restrict access to the API, worker, beat, and approved administrative path. Confirm TLS and authentication requirements, maximum connections, eviction behavior, persistence expectations, and provider failover behavior.

Redis is used for session/revocation state, rate limits, cost controls, and Celery broker traffic. The adapter must document which data can be rebuilt after Redis loss, how queued work is handled, and how sessions are invalidated or restored. Do not use Redis as the only copy of durable files or database records.

Validate an authenticated private ping from the runtime and a Celery enqueue/consume smoke check. Do not place a Redis URI or password in this document or in a client-visible variable.

## Durable object storage

Select an object-storage adapter supported by the application and record only its operator-managed references. The selected storage must be durable, shared by API and worker, encrypted according to the operator's policy, protected by least-privilege credentials, and covered by retention and restore procedures.

The adapter must specify:

- Storage backend and server-side bucket/container reference.
- Endpoint/region configuration held as operator input.
- Separate read/write permissions for API, worker, and backup process where supported.
- Upload size, content-type, retention, and deletion policy.
- Backup/export method and restore validation.
- Behavior when the provider is unavailable.

Ephemeral container volumes, frontend public assets, local temporary directories, and browser storage do not satisfy this requirement. Never expose storage credentials or presigned URLs in logs. Presigned URLs, if the application uses them, must be short-lived and scoped to the intended object operation.

## One active beat

Run exactly one active Celery beat for the deployment. Multiple active beat instances can enqueue duplicate periodic work. The adapter must identify the process or provider scheduler that owns the singleton role and explain how failover preserves the one-active-beat invariant.

Before enabling traffic, verify that:

- The beat schedule is loaded from the intended release.
- A second deployment cannot run the schedule concurrently.
- Worker queues are reachable through the same authenticated Redis service.
- A replacement or failover has a clear lease, lock, or provider-level singleton mechanism.
- Logs identify the beat instance without logging credentials.

If a provider-native scheduler replaces Celery beat, document the equivalent task dispatch, retry, idempotency, and singleton guarantees. Do not run both schedulers for the same periodic tasks.

## Health and readiness

Keep liveness and readiness separate:

- `/health` is liveness-only. It confirms that the API process can answer and must not require every external dependency.
- `/ready` is the admission check. In production it must validate strict configuration and the dependencies required for traffic, including Supabase/PostgreSQL connectivity, `pgvector` readiness, authenticated Redis connectivity, configured catalogue/legal/plan inputs, required SMTP readiness, and worker health where the deployed features require a worker.

Readiness failures must be safe. Responses may identify a dependency category and request correlation ID, but must not contain credentials, connection strings, secret configuration, database contents, or stack traces. The ingress must send traffic only to ready API instances. Worker and beat health must be checked separately from API liveness, with exactly one beat still active.

The post-deployment smoke check must cover HTTPS API access, exact CORS headers, authentication, access checks, `/health`, `/ready`, and WSS upgrade/authentication. Record the command or provider check in the adapter without recording response secrets.

## Logs and observability

Centralize API, worker, beat, ingress, and deployment logs in the selected provider's protected logging system. Retain request IDs and deployment/release identifiers so an operator can correlate a failed readiness check, HTTP request, WebSocket session, and worker task.

Redact access tokens, refresh tokens, cookies, CSRF values, API keys, SMTP credentials, database and Redis URLs, Supabase service-role keys, object-storage credentials, encryption keys, and bootstrap passwords. Do not log request bodies containing credentials or generated private content. Restrict log access by operator role and record the retention period in the adapter.

Monitor API error rate and latency, readiness failures, worker queue age/failure, beat ownership, Redis health, PostgreSQL connection saturation, storage failures, ingress certificate status, and backup success. Alerts must link to a runbook action without placing secret values in the alert payload.

## Backups and recovery

Before migrations or a release that changes persistence:

1. Create a recoverable Supabase PostgreSQL backup using the selected provider-supported method.
2. Back up durable object storage, including metadata required to restore object references.
3. Confirm that encryption/signing keys and secret-manager references are recoverable separately from data backups.
4. Record backup IDs, timestamps, retention, off-site destination, and checksum or provider verification evidence.
5. Test restoration on an isolated target before declaring the backup usable.

Document Redis persistence or the deliberate rebuild behavior for sessions, revocation state, rate limits, and queued tasks. A Redis snapshot does not replace the database or object-storage backup. Do not claim that an ephemeral host disk is a backup.

The operator must complete these placeholders in the adapter:

- `[OPERATOR_INPUT: backup schedule and retention]`
- `[OPERATOR_INPUT: database backup and restore procedure]`
- `[OPERATOR_INPUT: object-storage backup and restore procedure]`
- `[OPERATOR_INPUT: key and secret recovery procedure]`
- `[OPERATOR_INPUT: isolated restore evidence]`

## Rollback

Deploy immutable image digests or release identifiers for the frontend, API, worker, and beat. Record the corresponding configuration version and migration version. A rollback must be a controlled release action, not an unreviewed rebuild from a mutable branch.

1. Preserve logs, request IDs, queue state, and the failed release details.
2. Stop or drain new traffic and asynchronous work as the release procedure requires.
3. Restore the previous compatible frontend/API/worker/beat release and configuration.
4. Keep exactly one active beat while workers are resumed.
5. Verify `/health`, `/ready`, CORS, authentication, access checks, ownership checks, object access, and WSS.
6. Check queue behavior and scheduled-task ownership before reopening traffic.
7. Do not blindly downgrade a database migration. Use a backward-compatible forward fix, or restore the pre-migration database and object-storage state according to the tested procedure.

The adapter must record the previous release identifier, compatible database state, traffic-switch method, worker drain method, beat ownership method, and rollback validation evidence. SMTP, Redis, storage, and Supabase values remain operator inputs and must not be guessed during rollback.

## Provider acceptance checklist

Approve the deployment only when the operator has evidence for every item:

- [ ] The selected plan runs frontend, API, worker, and one active beat as long-lived services.
- [ ] API, worker, beat, database, Redis, and administrative ports are private except for intended HTTPS ingress.
- [ ] Secret injection and rotation do not expose server secrets to frontend builds or logs.
- [ ] The chosen Supabase connection mode, PostgreSQL compatibility, `pgvector`, pool limits, and TLS behavior are verified.
- [ ] Managed Redis is authenticated, private, and validated for sessions and Celery.
- [ ] Durable object storage is shared, durable, least-privilege, and restorable.
- [ ] WSS routing preserves upgrades and exact-origin validation.
- [ ] `/health` is liveness-only and `/ready` is a safe dependency admission check.
- [ ] Backups and isolated restores cover PostgreSQL, object storage, and required keys.
- [ ] Logs retain useful correlation identifiers and redact secrets.
- [ ] Immutable release rollback was exercised or evidence for a tested rollback path is attached.
- [ ] Provider, plan, region, origins, SMTP, Redis, storage, Supabase, and DNS/TLS values are recorded by the operator in the adapter or secret manager.

Use [`providers/adapter-template.md`](providers/adapter-template.md) to create the provider-specific handoff. The template deliberately contains placeholders rather than provider-specific values.
