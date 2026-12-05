# Design Document: Vercel Auth and User Access

## Overview

This design preserves the repository's existing session, CSRF, access-policy, and admin-bootstrap security model while moving toward a provider-neutral deployment in which one hosting platform serves both the Vite/React frontend and the FastAPI backend. Supabase provides the managed PostgreSQL database with `pgvector`; managed Redis and durable object storage are selected separately. The design covers the browser API and WebSocket origin contract, production CORS and cookie behavior, the `/api/access/check` failure, first-admin creation, public account flows, customized-course permissions, deployment, migration choices, and verification.

This is a planning artifact. It does not change application code, deployment files, or secrets. The target host, Supabase project details, backend origin, Redis, object storage, SMTP, and identity migration decision remain unresolved. The confirmed Vercel origins remain approved frontend origins during the transition and must remain in the documented allowlist unless the operator deliberately narrows it.

### Confirmed operator decisions

- The approved frontend origins are `https://ddi-agent-ai.vercel.app/` and `https://ddi-agent-ai-git-main-skondey.vercel.app/`. Configuration values must use normalized origins without trailing slashes: `https://ddi-agent-ai.vercel.app` and `https://ddi-agent-ai-git-main-skondey.vercel.app`.
- The first-admin email is `kondey@desertdiamondinc.com`. The first-admin password remains operator-supplied at bootstrap time and must not be stored in this design or in frontend configuration.
- All verified users may create customized courses. The backend must still require the applicable verified-account and course-policy checks, derive ownership from the authenticated subject, and enforce authorization server-side.
- SMTP configuration remains unresolved. Signup verification and password reset are not production-ready until SMTP is configured, or a deliberate local/no-mail verification plan is approved and documented.

### Current-state findings

- `frontend/src/api/client.ts` sends relative `/api/...` paths with `credentials: "include"`, keeps the access token in memory, refreshes once on `401`, and copies `__Host-ddi_csrf` to `X-CSRF-Token` for state-changing requests.
- `frontend/vite.config.ts` provides a loopback-only development proxy. That proxy is not available to a Vercel deployment.
- `frontend/src/auth/RequireAccess.tsx` calls `/api/access/check` before rendering protected pages and currently converts every failure into the generic “Could not check access” message.
- `frontend/src/api/courses.ts` derives the WebSocket URL from `window.location`, which points to Vercel rather than FastAPI when the deployments are separate.
- `luim/api/main.py`, `luim/security/origins.py`, and `luim/security/csrf.py` already implement exact-origin credentialed CORS and session-bound CSRF checks.
- `luim/api/routers/auth.py` already exposes registration, verification, sign-in, refresh, sign-out, MFA, and password-reset routes. `frontend/src/pages/public/routes.tsx` mounts the corresponding public pages.
- `luim/api/routers/access.py` intentionally returns `503 service_unavailable` when catalogue/runtime evaluation fails. The endpoint is a rendering hint, not an authorization bypass.
- `luim/accounts/bootstrap.py` already creates the first Admin transactionally, rejects an existing Admin or email, hashes the password, encrypts the address, and records an audit entry without logging credentials.
- `docker-compose.prod.yml`, `Caddyfile`, `config/profiles/prod.yaml`, and `DEPLOYMENT_GUIDE.md` assume a same-origin Caddy deployment today. The application can be adapted to a host that serves the frontend and FastAPI API together, while Supabase supplies the database and separate managed services supply Redis and object storage.
- The application is not a Supabase Auth application. It uses custom FastAPI routes, `AuthService`, SQLAlchemy, PostgreSQL, Redis-backed sessions/revocation and queues, Celery worker/beat processes, WebSockets, and application-managed file storage.
- `luim/api/routers/admin.py` already restricts user management to Admins and provides masked lookup, audited email reveal, role changes, deactivation, entitlement management, and security actions.
- `luim/api/routers/courses.py` protects course generation with the `STUDIO` policy. The existing access model names stored roles `student`, `lecturer`, and `admin`; the user-facing terms are Learner, Author, and Admin.

### Deployment diagnosis

The current Vite `/api` proxy is development-only and cannot host the production backend. Vercel-only hosting is insufficient for the current workload because the application requires a long-running FastAPI process, Celery worker and beat processes, Redis-backed sessions/queues, WebSocket upgrades, and durable object storage. A Vercel frontend can remain a confirmed origin, but the target production hosting platform must serve both the frontend and the long-running backend workload, or provide an equivalent managed service arrangement. The application cannot be treated as a Supabase Auth/Edge Functions application without a separate identity and runtime migration.

## Provider-neutral deployment contract and portability plan

### Deployment recommendation

Use one provider-neutral hosting platform for the frontend, FastAPI API, Celery worker, and Celery beat. Render, Railway, Fly.io, or a capable VPS are examples, not selections. Use Supabase for managed PostgreSQL and `pgvector`, select managed Redis separately for sessions, revocation, rate limits, and Celery, and select durable S3-compatible or provider object storage separately for application-managed files. The selected host must support long-running processes, WebSockets, private outbound connections, secret injection, health/readiness checks, and the storage interfaces required by the application.

The frontend and API may be same-origin behind the selected host's reverse proxy, or may use separate frontend and API subdomains on that host. The two confirmed Vercel origins remain approved origins during transition. Provider-specific service definitions, DNS records, secret-manager settings, Supabase connection settings, Redis settings, and object-storage settings are deployment inputs, not application behavior.

### Vercel-only limitation and compatibility gap

Vercel-only deployment is insufficient for the current worker/WebSocket workload. Vercel can serve the built frontend and can run request-oriented functions, but the existing architecture expects a persistent FastAPI/Gunicorn service, Celery worker and exactly one active beat process, Redis connectivity, WebSocket upgrades, and persistent object storage shared by API and workers. The current `AuthService` also owns custom password hashing, verification/reset tokens, refresh sessions, CSRF binding, MFA, lockout, audit events, and bootstrap-admin behavior. Supabase provides database and optional platform services, but those services do not automatically replace this application logic.

The Supabase compatibility gap is therefore explicit: the repository uses custom FastAPI/AuthService/SQLAlchemy/Postgres/Redis contracts, not Supabase Auth, and application identity records, sessions, audit data, queues, WebSockets, and file workflows are coupled to those contracts. Supabase PostgreSQL can be used as the database through the existing SQLAlchemy/PostgreSQL interface, subject to migration and `pgvector` readiness. Supabase Auth and Storage would be a larger identity and storage migration, not a configuration-only change.

### Migration choices

#### Choice A: Keep custom AuthService with Supabase PostgreSQL, lower risk

Keep the existing FastAPI auth routes, `AuthService`, password/token/session/MFA/CSRF behavior, SQLAlchemy models, audit model, Redis contracts, and first-admin CLI. Point `DATABASE_URL` at the Supabase PostgreSQL connection, verify PostgreSQL version/extensions and `pgvector` readiness, and migrate the existing schema and data using the repository migration sequence. Keep Redis, workers, WebSockets, and object storage as separate managed services. This choice minimizes behavior changes and preserves the confirmed first-admin and authorization model.

#### Choice B: Migrate identity and storage to Supabase Auth and Supabase Storage

Replace or adapt custom identity, sign-in, verification, reset, session, MFA, and possibly user-record flows around Supabase Auth, and replace application-managed file storage around Supabase Storage. Map existing roles, verification state, audit requirements, ownership, course permissions, and bootstrap-admin behavior into the new providers. Redis, worker/beat, WebSockets, and FastAPI authorization still remain required unless additional application changes are made. This choice may reduce custom identity/storage operations, but it has higher migration, security-review, data-mapping, and compatibility risk.

Choice A is the default lower-risk path. The operator must explicitly select Choice A or Choice B before implementation. Supabase service-role keys, database passwords, and all other Supabase credentials must remain server-side in the host's secret manager. They must never appear in `VITE_*` variables, browser code, source control, logs, or client bundles.

### Provider and plan support boundary

The following deployment targets are supported only when the selected plan meets every capability in the contract:

| Target family | Supported deployment shape | Conditions |
|---|---|---|
| Hostinger KVM VPS, GoDaddy VPS, Webdock, Hetzner, DigitalOcean | One-host deployment for frontend, FastAPI API, worker, and beat, with Supabase PostgreSQL, managed Redis, and object storage attached | SSH or equivalent administration, long-running processes, WebSockets, private outbound networking, secret injection, public HTTPS, and capacity for the application services. Supabase replaces self-hosted Postgres/`pgvector`. |
| Render, Railway, Fly.io | Frontend service plus separate long-running FastAPI, worker, and beat services on the same hosting platform, with Supabase PostgreSQL, managed Redis, and object storage | The selected plan must support persistent services, WebSockets, private service networking, secret injection, health/readiness probes, and the required process separation. |
| Other managed container platform | Equivalent frontend, API, worker, and beat services, with Supabase PostgreSQL and separately selected Redis/object storage | The operator must prove every capability in the deployment contract before approval. |

A provider name alone does not establish support. The operator must select a plan that satisfies the capabilities, then record the selected plan and unresolved provider inputs before deployment. Supabase may replace self-hosted Postgres/`pgvector`; managed Redis, object storage, or TLS may replace local components only when they preserve the interfaces and durability required below.

Shared hosting, ordinary cPanel plans, PHP-only hosting, and Vercel-only deployment are unsupported for the current stack. These plans generally cannot run the Docker image, a persistent FastAPI/Gunicorn process, Celery worker and beat, Redis-backed session/queue workloads, WebSocket upgrades, reverse-proxy rules, private service networking, or the required durable object storage. A static frontend host may remain an approved origin, but it is not sufficient as the sole production host.

### Deployable units

The provider-neutral deployment consists of these logical units. A VPS may run several units in one Docker Compose project; a managed container provider should run them as separate services or jobs where required.

| Unit | Required responsibility | Scaling and state |
|---|---|---|
| FastAPI API | Run `luim.api.app:app` under Gunicorn/Uvicorn, expose HTTP API, access checks, auth, admin routes, health/readiness, and WebSocket upgrades. | Stateless application process except for configured persistent storage and external services. Scale only when session, database, Redis, and storage contracts remain shared. |
| Celery worker | Execute asynchronous course, mail, provider, and maintenance work. | Long-running process with access to Redis, Postgres, storage, and any required outbound providers. Run at least one when asynchronous features are enabled. |
| Celery beat | Enqueue periodic jobs such as entitlement expiry, retention, webhook cleanup, and cost reports. | Run exactly one active beat instance. A provider scheduler may replace the process only if it preserves the same schedule and queue semantics. |
| Supabase PostgreSQL with `pgvector` | Store application data, sessions and audit data as defined by the application migrations, and vector data. | Supabase project must provide a compatible PostgreSQL connection, required extensions including `pgvector`, private or restricted connectivity, backups, connection pooling appropriate to the workload, and a tested restore path. Never expose the database directly to the browser. |
| Redis | Provide session/revocation state, rate limits, cost caps, and the Celery broker. | Select separately as managed Redis or a private host service with authenticated access. Redis loss must follow the documented recovery behavior and must not expose Redis publicly. |
| Durable object storage | Store files under `STORAGE_PATH` or through the configured storage adapter, including generated course assets and other application-managed files. | Select separately as Supabase Storage, S3-compatible storage, or provider object storage only after confirming the application's adapter, shared access, durability, retention, and backup requirements. Ephemeral container storage is insufficient. |
| Reverse proxy/TLS ingress | Terminate HTTPS, redirect HTTP to HTTPS, route API and WebSocket traffic, and forward client scheme/host information safely. | Public ports 80 and 443 on a VPS, or the equivalent managed HTTPS ingress. The proxy must preserve WebSocket upgrades and must not expose internal service ports. |

### Network, domain, and WebSocket contract

The public frontend origins remain the normalized origins `https://ddi-agent-ai.vercel.app` and `https://ddi-agent-ai-git-main-skondey.vercel.app`. The production frontend and FastAPI API should be served by the selected hosting platform, with the backend HTTPS origin and matching WSS origin supplied by the operator. A same-origin host is preferred because it simplifies cookie topology; separate frontend and API subdomains on the same site remain supported. The Vercel origins remain approved transition origins and are not evidence that Vercel-only hosting can run the application.

For a VPS, the reverse proxy normally exposes TCP 80 for HTTP-to-HTTPS redirect and TCP 443 for HTTPS and WSS. The FastAPI process listens on an internal port. Supabase PostgreSQL and managed Redis use provider connection endpoints, and worker/beat do not need public listening ports. Managed platforms may assign internal ports, but the logical contract remains the same and no database, Redis, API, or worker port may be made public except through the intended HTTPS ingress.

The hosting platform must route `/api/*`, `/health`, and `/ready` to the FastAPI service. The route `/api/runs/{id}/events` must support an HTTP-to-WebSocket upgrade at the backend WSS origin. The proxy must forward the upgrade, preserve the request Origin, and preserve the external HTTPS scheme through trusted forwarding headers. The WebSocket handshake must validate the exact frontend Origin before accepting, then use the first-message access-token flow. The refresh token must never appear in the URL, query string, WebSocket message, or logs.

Credentialed CORS must allow only the two confirmed frontend origins during transition, with no wildcard. `app.public_base_url` must be one selected canonical frontend origin for verification and reset links. `VITE_API_BASE_URL` must be the operator-supplied backend HTTPS origin when the frontend and API are separate, and `VITE_API_WS_URL`, when set, must be the matching backend WSS origin. The frontend origin, backend origin, canonical frontend origin, hosting provider, and same-origin versus subdomain topology remain unresolved operator inputs.

### Configuration and secret contract

The following public build variables may be supplied to the selected hosting platform's frontend build, including a Vercel transition deployment:

| Variable | Required behavior |
|---|---|
| `VITE_API_BASE_URL` | Required for production; an absolute HTTPS backend origin with no path, query, fragment, wildcard, user-info, or trailing slash. |
| `VITE_API_WS_URL` | Optional; an absolute WSS origin matching the backend origin. When absent, derive WSS from the validated API origin. |
| `VITE_ANALYTICS_ENABLED` | Existing non-secret frontend flag; unchanged. |

The backend runtime must receive the production configuration through the selected hosting platform's secret/configuration mechanism. The minimum contract includes `LUIM_PROFILE=prod`, the Supabase `DATABASE_URL` or equivalent server-side PostgreSQL connection settings, Supabase project URL where the selected integration requires it, `REDIS_URL`, `STORAGE_BACKEND`, `STORAGE_PATH` or object-storage adapter settings, `JWT_SECRET`, `SECRET_KEY`, `LUIM_SIGNING_KEY`, `LUIM_DATA_KEK`, `LUIM_INDEX_KEY`, Stripe settings where billing is enabled, `app.public_base_url`, exact `security.cors_origins`, SMTP settings, production catalogue/legal/support settings, and any provider-specific forwarded-host or storage settings required by the chosen runtime. Supabase project URLs, service-role keys, database passwords, connection strings, and access tokens are server-only secrets or configuration and must never be exposed through `VITE_*` variables or client bundles. The exact environment-variable spelling for structured settings follows the existing configuration loader, such as `LUIM__SECTION__KEY` values where applicable.

The first-admin email remains `kondey@desertdiamondinc.com`. The bootstrap password is operator-supplied only through the interactive CLI or one-time backend secret configuration. Backend secrets, SMTP credentials, database credentials, encryption keys, signing keys, and bootstrap passwords must never be placed in Vercel `VITE_*` variables, source control, browser storage, or client bundles. Provider secret stores must support rotation without changing application code.

### Storage, migrations, bootstrap, and readiness contract

Supabase PostgreSQL must be provisioned before migration. The operator must confirm the Supabase project URL, server-side database connection or pooler settings, supported PostgreSQL version, `pgvector` extension readiness, connection limits, backups, and restore procedure. Managed Redis and durable object storage must be selected and tested separately. A host deployment must provide durable configuration for object-storage access; ephemeral container storage is insufficient. Encryption keys such as `LUIM_DATA_KEK` and `LUIM_INDEX_KEY` must be retained outside database and object-storage backups.

Before the first production migration, create and verify Supabase database and object-storage backups. Validate strict production configuration before starting traffic:

```text
python -m luim.config.loader --validate --profile prod --strict
```

Run the existing migration sequence from the backend unit, with the backup completed first:

```text
alembic upgrade 0010
luim security migrate-pii
alembic upgrade head
```

Bootstrap the first administrator through the existing CLI, using the confirmed email and an interactive password prompt where possible:

```text
luim admin bootstrap --email kondey@desertdiamondinc.com
```

If one-time startup bootstrap configuration is used instead, remove `auth.bootstrap_admin_email` and `BOOTSTRAP_ADMIN_PASSWORD` before the next production restart, verify that no second Admin is created, and complete MFA enrollment. All verified users may create customized courses after the existing verification, account-state, and server-side course-policy checks pass. The API must derive ownership and role from the authenticated subject for every provider.

The provider must expose or route these checks without leaking secrets:

- `/health` returns a liveness result for the API process.
- `/ready` verifies strict production configuration and the required database, Redis, catalogue/plan, legal, and other configured dependencies before traffic is admitted.
- Postgres readiness uses a private connection check such as `pg_isready`; Redis readiness uses a private authenticated ping; worker readiness uses the existing Celery inspection or provider health mechanism when a worker is required.
- A deployment smoke test verifies HTTPS API access, exact CORS headers, access-check behavior, authentication, and WSS upgrade/authentication. Health and readiness responses must not disclose credentials, connection strings, stack traces, or database contents.

### Portability and provider acceptance checklist

For each candidate provider, create a provider-specific deployment adapter without changing the application contract. The adapter must document the image/build source, service or process definitions, private networking, secret injection, persistent volume mappings, database/Redis/`pgvector` versions, ingress and WebSocket settings, health/readiness probes, logs, backup destination, and rollback target. The adapter is acceptable only after these checks pass:

1. The selected plan permits the frontend plus long-running FastAPI API, worker, and beat processes.
2. The selected Supabase project provides a compatible PostgreSQL connection and `pgvector` is enabled and tested for the application's migrations and vector queries.
3. The selected Redis service supports the required authenticated private connection and Celery usage.
4. The selected object storage survives container replacement, is available to every process that reads or writes files, and has a tested backup/restore path.
5. The hosting platform supplies public DNS/TLS for the frontend and backend origins and supports `/api/*`, health/readiness, and WSS routing.
6. The provider can inject and rotate all backend and Supabase secrets without exposing them to the frontend build.
7. The provider can run the strict configuration check, ordered migrations against Supabase, one-time Admin bootstrap, and worker/beat health checks.
8. The provider and Supabase can produce database and object-storage backups before migrations and restore them to a pinned prior release.
9. The provider can retain request-id logs without credentials, tokens, cookies, CSRF values, Supabase service-role keys, database passwords, or secret configuration.
10. The operator records the provider, plan, region, Supabase project and connection mode, Redis service, object-storage service, backend URL, SMTP status, canonical frontend origin, cookie topology, auth migration choice, DNS/TLS ownership, and backup/rollback evidence before production approval.

### Backup and rollback contract

Back up Supabase PostgreSQL with a tested logical or provider-native backup and back up durable object storage with the selected storage provider's procedure and an off-host copy. Include Redis persistence or document the controlled loss/rebuild behavior for sessions, revocation state, rate limits, and Celery queues. Keep encryption keys, Supabase service-role keys, database passwords, and signing keys in a separate protected secret store; a database or object-storage backup without those keys must not be treated as a complete recovery.

Deploy immutable image tags or digests and record the configuration version, migration version, provider resources, and frontend deployment version. Rollback must first stop new traffic or workers as needed, preserve logs, restore the previous API/frontend image and compatible configuration, and verify `/health`, `/ready`, CORS, authentication, access checks, course ownership, and WSS. Do not blindly downgrade a database migration. If a migration is not backward compatible, restore the pre-migration database and application storage backup or use the documented forward-fix path. Restart exactly one beat instance and verify worker queue behavior before reopening traffic.

## Design scope and acceptance mapping

The following identifiers provide traceability for this design in the absence of a separate requirements document.

### Requirement 1: Frontend origin contract

1.1 The production frontend SHALL send HTTP API requests to an operator-configured FastAPI origin rather than the Vite development proxy.

1.2 The production frontend SHALL send run-event WebSocket connections to the corresponding operator-configured backend WebSocket origin.

1.3 Development SHALL retain relative `/api` requests and the existing loopback Vite proxy.

1.4 A production build SHALL fail before deployment when the public API origin is absent, malformed, non-HTTPS, or contains an unapproved path.

1.5 Backend-relative `status_url` and `events_url` values SHALL resolve against the configured API origin and SHALL not redirect requests to an untrusted origin.

### Requirement 2: Cross-origin security

2.1 Credentialed HTTP requests SHALL be accepted only from exact configured origins; wildcard CORS SHALL not be supported.

2.2 The refresh cookie SHALL remain host-only, Secure, HttpOnly, SameSite-Strict, and Path=/ in the default same-site deployment. The CSRF cookie SHALL remain host-only, Secure, readable by the SPA, SameSite-Strict, and Path=/.

2.3 State-changing requests authenticated by the refresh cookie SHALL pass the existing session-bound CSRF or exact Origin/Referer check before the handler runs.

2.4 WebSocket authentication SHALL use a short-lived access token and SHALL never serialize the refresh token.

2.5 HTTP preflight, credentialed responses, and WebSocket upgrades SHALL be limited to the configured frontend origin and HTTPS deployment.

2.6 A truly cross-site frontend/backend topology SHALL require an explicit operator decision to use SameSite=None; the system SHALL not silently weaken SameSite-Strict.

### Requirement 3: Access-check reliability

3.1 `RequireAccess` SHALL call the backend-origin `/api/access/check` endpoint with a correctly encoded SPA route.

3.2 The access-check response SHALL retain the documented allow/deny body and stable denial codes.

3.3 A catalogue or runtime failure SHALL return a safe 503 response with a request correlation identifier and without exception details, protected data, or credentials.

3.4 Unknown, malformed, traversal-like, or absolute URL route values SHALL fail closed.

3.5 A successful access check SHALL never replace authorization on the protected API route that follows.

### Requirement 4: First Admin and user management

4.1 First-admin creation SHALL require an operator-provided email and password through the CLI or one-time startup configuration; no credential SHALL be hardcoded.

4.2 Concurrent bootstrap attempts SHALL create at most one active Admin and one corresponding audit event.

4.3 User search, email reveal, role changes, deactivation, entitlement changes, and security actions SHALL require an active Admin and SHALL be audited.

4.4 A user SHALL receive course-production permission only through the existing server-side role/policy path, never from browser-supplied role data. The course policy SHALL permit every verified user to create customized courses.

4.5 A bootstrap-created Admin SHALL be required to enroll MFA before normal signed-in access.

4.6 One-time startup bootstrap configuration SHALL be removed before the next production restart.

### Requirement 5: Account and customized-course access

5.1 Public signup SHALL create only a Learner/student account, regardless of submitted extra role fields.

5.2 Signup, verification, resend, login, and password-reset flows SHALL use uniform responses where account enumeration is possible and SHALL enforce rate limits and password policy.

5.3 Sign-in, refresh, sign-out, verification, and reset flows SHALL preserve the access-token-in-memory and refresh-token-in-cookie separation.

5.4 Only verified users SHALL create customized courses. Learners/students, Authors/lecturers, and Admins SHALL use the configured course-creation policy; the API SHALL continue to enforce verification, account state, and authenticated ownership.

5.5 The backend SHALL derive run ownership from the authenticated subject and SHALL ignore client-supplied ownership or role fields.

5.6 Signup, verification, sign-in, pending-verification, and reset pages SHALL remain public SPA routes and SHALL not be wrapped in `RequireAccess`.

5.7 Permission denials, backend unavailability, and browser transport failures SHALL remain distinguishable in API and UI diagnostics.

### Requirement 6: Deployment and configuration

6.1 The operator SHALL provide the canonical frontend origin, backend HTTPS origin, and exact CORS allowlist before production deployment.

6.2 `app.public_base_url` SHALL point to the user-facing frontend origin for verification and reset links; the browser API origin SHALL be configured separately.

6.3 Production SHALL not depend on the Vite proxy or a Vercel-only runtime to serve FastAPI, worker, beat, or WebSocket workloads.

6.4 API, WebSocket, email-link, health, readiness, Supabase database, Redis, and object-storage integrations SHALL be verified over their required secure interfaces after deployment.

6.5 Secrets SHALL remain in the selected hosting platform, Supabase, Redis, object-storage, and SMTP secret scopes appropriate to their use and SHALL not be exposed through `VITE_*` variables or client bundles.

6.6 Deployment and bootstrap procedures SHALL be repeatable without recreating an Admin or losing data.

6.7 The deployment checklist SHALL identify missing operator inputs rather than inventing values.

6.8 The production target SHALL use a Supabase project with a server-side database connection and verified `pgvector` readiness, plus separately selected Redis and durable object storage.

6.9 The operator SHALL explicitly select whether to keep custom `AuthService` or migrate identity/storage to Supabase Auth/Storage before implementation; the default lower-risk path SHALL keep custom `AuthService`.

### Requirement 7: Verification

7.1 Verification SHALL cover browser signup, email verification, sign-in, refresh, sign-out, reset, access checks, and customized-course permission outcomes.

7.2 Verification SHALL cover wrong-origin CORS, forged CSRF, unauthorized course creation, WebSocket authentication, and token exposure negatives.

7.3 Access-check diagnostics SHALL identify a controlled failure without exposing secrets or internal exception text.

7.4 Backups and rollback prerequisites SHALL be completed before production migrations or auth changes.

## Architecture

### Deployment topology

The preferred production topology uses one hosting platform for the frontend and backend services, with Supabase and separately selected managed services:

```mermaid
flowchart LR
  Browser[Browser]
  Host[Hosting platform\nFrontend + FastAPI API + WebSocket + worker/beat]
  Supabase[(Supabase PostgreSQL\npgvector)]
  Redis[(Managed Redis)]
  ObjectStore[(Managed object storage)]
  SMTP[SMTP provider]

  Browser -->|HTTPS fetch credentials include| Host
  Browser -->|WSS access token| Host
  Host --> Supabase
  Host --> Redis
  Host --> ObjectStore
  Host --> SMTP
```

The selected host may expose the frontend and API as one origin or as frontend/API subdomains on the same site. The existing `__Host-` cookies remain scoped to the backend host. The confirmed Vercel origins remain valid transition origins, but the production architecture must not assume that Vercel-only hosting can run FastAPI, worker/beat, WebSockets, Redis-backed sessions, and durable file workflows.

A frontend and backend on unrelated registrable domains are cross-site. The current SameSite-Strict cookies will not support that topology. The default design therefore prefers one host or custom same-site domains. If the operator deliberately chooses a cross-site topology, the backend must expose an explicit cookie policy setting that changes both session and CSRF cookies to `SameSite=None; Secure`, keeps exact Origin allowlisting and double-submit CSRF mandatory, and records the decision in the deployment review. The change must never be inferred from a Vercel or Supabase URL.

### Origin configuration contract

The frontend receives only public, non-secret build-time configuration:

| Variable | Scope | Contract |
|---|---|---|
| `VITE_API_BASE_URL` | Selected hosting platform frontend build, including a Vercel transition build | Required absolute `https://` backend origin when frontend and API are separate. The backend URL remains unresolved and must be supplied before a production build. No path, query, fragment, wildcard, or trailing slash. |
| `VITE_API_WS_URL` | Optional selected-host frontend build | Optional absolute `wss://` backend origin. When absent, derive `wss://` from `VITE_API_BASE_URL`. Must resolve to the same approved backend origin. |
| `VITE_ANALYTICS_ENABLED` | Existing frontend build flag | Unchanged; it is not a secret. |

Development leaves `VITE_API_BASE_URL` unset and uses relative paths through `LUIM_API_PROXY_TARGET`. Production build validation must reject a missing value, `http://`, a path-bearing value, a wildcard, a user-info component, or a value whose origin differs from the configured WebSocket origin.

Backend/operator configuration remains server-side:

| Setting | Value required from operator |
|---|---|
| `app.public_base_url` | One of the confirmed frontend origins, selected as the canonical user-facing origin. Used by verification/reset email links. |
| `security.cors_origins` | Exact confirmed frontend origins: `https://ddi-agent-ai.vercel.app` and `https://ddi-agent-ai-git-main-skondey.vercel.app`, with scheme/host/port only during transition. Never `*`. |
| Backend public origin | Unresolved DNS/TLS endpoint for the FastAPI service on the selected hosting platform. Supply it to the frontend as `VITE_API_BASE_URL` when the deployment is not same-origin. |
| Cookie SameSite mode | `Strict` for the preferred same-site topology; explicit `None` only after cross-site review. |
| SMTP and mail settings | Unresolved. Signup verification and password reset cannot be production-ready until SMTP is configured or a deliberate local/no-mail verification plan is approved. |
| `auth.bootstrap_admin_email` and `BOOTSTRAP_ADMIN_PASSWORD` | Use `kondey@desertdiamondinc.com` for the email. Supply the password only through the one-time startup bootstrap or interactive CLI, then remove the startup configuration and secret after success. |
| Redis and object storage | Unresolved managed services. Confirm private authenticated Redis, Celery support, durable file access, adapter compatibility, retention, and backup/restore. |
| Supabase project and database | Unresolved. Confirm project URL, server-side database connection or pooler, PostgreSQL compatibility, `pgvector` readiness, connection limits, and backup/restore. |
| Auth/storage migration choice | Explicitly choose Choice A, keep custom `AuthService` with Supabase PostgreSQL, or Choice B, migrate identity/storage to Supabase Auth/Storage. Choice A is the lower-risk default. |

`app.public_base_url` and `VITE_API_BASE_URL` must not be conflated. The first is the URL users open and receive in email links. The second is the API authority the browser contacts.

### Frontend API and WebSocket interfaces

Add a single origin resolver used by every browser transport. It accepts only endpoint paths beginning with `/api/` and returns either a relative path in development or an absolute URL based on the validated production origin.

```typescript
export interface PublicApiConfig {
  httpOrigin: string | null; // null means same-origin development
  wsOrigin: string | null;   // null means derive from window.location in development
}

export function apiUrl(path: string, config: PublicApiConfig): string;
export function wsUrl(path: string, config: PublicApiConfig): string;
```

`apiFetch` continues to set `credentials: "include"`, `Accept`, `Authorization`, and `X-CSRF-Token`. It must pass the resolved absolute URL to `fetch`; no call site may concatenate an unvalidated environment value. `courseFileUrl`, public branding fetches, SSE, and all existing API modules must use the same resolver rather than retaining hidden relative-path exceptions.

The WebSocket helper must resolve `/api/runs/{id}/events` against the backend WebSocket origin. Prefer the existing backend-supported first-message authentication flow: open the socket without a token query parameter, then send `{ "token": accessToken }` as the first message within the server's authentication timeout. This avoids access-token leakage through browser history, reverse-proxy access logs, analytics, and copied URLs. If a compatibility path keeps the query token temporarily, the token must be an access token only, all proxy/application logs must redact the query, and the query path must be removed after the first-message flow is deployed. The refresh cookie is never placed in a WebSocket URL or message.

The backend WebSocket handler must validate the request Origin against the same exact allowlist before accepting the connection, then apply the existing `RUN_VIEW` policy and owner/Admin filtering. Caddy must pass the upgrade unchanged. WSS is mandatory for production.

### HTTP request flow

```mermaid
sequenceDiagram
  participant SPA as Hosted SPA
  participant API as FastAPI on selected host
  participant Gate as Access_Gate
  participant DB as Supabase Postgres/Redis

  SPA->>API: GET /api/auth/refresh, credentials include
  API-->>SPA: access token body + host-only cookies
  SPA->>API: GET /api/access/check?route=%2Fcourses%2Fnew
  API->>Gate: anonymous or access-token subject
  Gate->>DB: session/revocation/entitlement facts
  API-->>SPA: 200 allow/deny body, no-store
  SPA->>API: protected API request with Bearer + CSRF header when needed
  API->>Gate: authoritative policy decision
  Gate-->>API: allow or 401/402/403/404
  API-->>SPA: protected response or stable error envelope
```

### CORS, cookie, and CSRF behavior

- Configure `security.cors_origins` with the exact canonical frontend origin. Do not list the backend origin as a browser frontend origin unless a separate trusted UI really uses it.
- Keep `Access-Control-Allow-Origin` as the request's exact allowlisted origin, `Access-Control-Allow-Credentials: true`, `Vary: Origin`, and the existing allowed headers including `Authorization`, `Content-Type`, and `X-CSRF-Token`.
- Do not use `*` with credentials. Reject preflight from unknown origins with 403 and emit no cross-origin allow headers.
- Keep `__Host-ddi_rt` HttpOnly, Secure, SameSite-Strict, Path=/, and without Domain in the preferred topology. Keep `__Host-ddi_csrf` Secure, readable by JavaScript, SameSite-Strict, Path=/, without Domain. The CSRF token remains HMAC-bound to the session id.
- The frontend must never read or persist the refresh token. The access token remains module-memory only and is cleared when refresh fails.
- The existing CSRF middleware continues to require either the matching session-bound header/cookie token or an exact Origin/Referer fallback for state-changing cookie-authenticated requests. Cross-origin requests must include the browser Origin header; a forged Origin or missing token is rejected before a handler runs.
- Health and readiness endpoints may be called without credentials, but must not disclose configuration, secret state, or database details.

## Fix for `/api/access/check` “Could not check access”

### Failure classification

`RequireAccess` currently catches all rejected promises and renders one message. The implementation must classify the failure without leaking details:

1. **Wrong origin or missing API configuration:** the request is absent from FastAPI, returns a Vercel 404/HTML response, or throws a network error. Surface a retryable “backend connection is not configured or unavailable” state and log only a safe client diagnostic event.
2. **Backend 401/403/422:** preserve the API error code. A malformed route or authentication state is a protocol/configuration problem, not a catalogue outage.
3. **Backend 503 `service_unavailable`:** keep the generic user message, expose a retry action, and include the server `request_id` in diagnostics. Do not expose the Python exception.
4. **Backend 200 denial:** follow the documented redirect or page-handled denial. Do not treat a denial as a network error.

### Backend reliability contract

Keep `check_route` fail-closed. Improve the endpoint's safe error contract so a handled exception produces:

```json
{
  "error": "service_unavailable",
  "message": "Access checks are temporarily unavailable.",
  "request_id": "<opaque-correlation-id>"
}
```

The correlation id must be generated or propagated by the existing request/error middleware, included in the response and structured log context, and must not contain a user email, token, stack trace, or raw route. The endpoint must continue to return `Cache-Control: no-store`.

Before deployment, validate the `ConfigCatalogue` inputs and production billing/catalogue configuration during readiness. A missing or malformed plan/catalogue configuration must make readiness fail or identify the service as unavailable, rather than waiting for the first protected-page render. Catalogue exceptions must still return 503 at request time.

### Frontend access-check contract

`RequireAccess` must construct the query with `URLSearchParams`, call `apiFetch` through the shared origin resolver, and preserve the current safe redirects. It should render:

- documented denial: redirect or page-specific denial;
- `ApiError` with `status === 503`: retryable access-service message and request-id-aware telemetry;
- `ApiError` with another HTTP status: stable permission/error message, without raw server detail;
- `ApiError.code === "network_error"`: backend-origin configuration/availability message;
- abort/unmount: no state update.

The access check remains an optimization for SPA rendering. Every protected endpoint, including course generation, course reads, runs, and admin actions, continues through the Access_Gate.

## Authentication and authorization design

### Public account flow

The existing routes and pages remain the contract:

| User action | Frontend page | Backend endpoint | Expected security behavior |
|---|---|---|---|
| Sign up | `/sign-up` | `POST /api/auth/register` | Public, 202 for both new and existing addresses, learner/student role only, legal versions and password policy required. |
| Wait for email | `/verify-pending` | `POST /api/auth/verify/resend` | Public, rate-limited, uniform accepted response. |
| Verify email | `/verify?token=...` | `POST /api/auth/verify` | Public, one-time token, invalid/expired links use stable `link_invalid`. |
| Sign in | `/sign-in` | `POST /api/auth/sign-in` | Public, access token in response only, refresh/CSRF cookies set, MFA challenge or restricted enrollment as required. |
| Refresh | implicit | `POST /api/auth/refresh` | Cookie-only refresh, rotation and reuse detection, no refresh token in JSON. |
| Sign out | implicit | `POST /api/auth/sign-out` | Revoke current session, clear both cookies, clear in-memory access token. |
| Request reset | `/reset` | `POST /api/auth/password-reset` | Uniform accepted response, rate-limited, no account enumeration. |
| Complete reset | `/reset?token=...` | `POST /api/auth/password-reset/complete` | One-time token, password policy, invalidate existing sessions. |

The frontend must call these endpoints through the same `VITE_API_BASE_URL` resolver, including anonymous calls with `skipAuth: true` where already used. Email links must target `app.public_base_url`, not the backend origin, so the SPA receives the token and submits it to FastAPI.

### Role and permission matrix

| Actor | Public auth | View entitled course | Create customized course | Manage users/roles | Admin/security actions |
|---|---:|---:|---:|---:|---:|
| Anonymous | signup/sign-in/verify/reset only | No | No | No | No |
| Learner/student, unverified or MFA/terms restricted | Account-state routes only | No until state requirements pass | No | No | No |
| Learner/student, verified and eligible | Yes | Active entitlement or preview | Yes, after verification and required account-state checks | No | No |
| Author/lecturer, verified and eligible | Yes | Existing policy/ownership rules | Yes, after verification and required account-state checks; owns created runs/courses | No | No |
| Admin, verified and eligible | Yes | Admin/production bypasses as defined by policy | Yes, after verification and required account-state checks, subject to administrative policy | Yes, via `/api/admin/*` | Yes, subject to reauthentication and last-Admin guards |

The API must derive the role from the database-backed subject. Registration strips or ignores a client role. Course generation takes `owner_id` from the authenticated `AuthUser`; unknown owner fields are rejected by strict request models. Verification and account-state checks are required for every customized-course creator, while Admin role changes and any other entitlement changes remain the only supported ways to change administrative permissions. Each administrative action is audited.

All verified users may create customized courses after the required account-state checks pass. The frontend route may render only after `/api/access/check`; the API remains authoritative. The backend may retain role-specific policy evaluation for implementation and audit purposes, but the policy must not require a paid `Program_Builder` entitlement or an Author/Admin role solely to permit a verified user to create a customized course. Created runs and courses remain owned by the authenticated subject.

### First-admin bootstrap

Use the existing secure CLI as the normal path with the confirmed operator email:

```text
luim admin bootstrap --email kondey@desertdiamondinc.com
```

The command prompts for the password twice, applies password and breach checks, creates the Admin only when no active Admin exists, marks the email verified because the operator owns the address, encrypts the address and stores the blind index, and appends `auth.bootstrap_admin` atomically. The password, hash, email, and secret values do not enter logs or audit payloads.

The unattended path is permitted only for an isolated first start:

1. Set `auth.bootstrap_admin_email` in the operator configuration and `BOOTSTRAP_ADMIN_PASSWORD` in the backend secret environment.
2. Start the backend once and confirm the audit entry and Admin id through an authenticated Admin check.
3. Remove both values from the configuration and secret manager, restart the backend, and verify startup does not create another account.
4. Sign in, complete MFA enrollment, rotate or remove any temporary operator credentials, and store recovery codes securely.

Never put `BOOTSTRAP_ADMIN_PASSWORD`, `JWT_SECRET`, `SECRET_KEY`, `LUIM_DATA_KEK`, `LUIM_INDEX_KEY`, SMTP credentials, or provider keys in Vercel environment variables or any `VITE_*` variable. Do not print them in deployment output.

Admin management uses existing `/api/admin` routes. The backend must retain the service-level role re-check even when the route has `ADMIN_ONLY`, preserve the last-active-Admin and self-deactivation guards, and write the audit entry before returning sensitive read results. User views expose masked email by default; full email reveal is a separately audited operation. No admin UI request can create or elevate an account by submitting a `role` field to signup.

## Data Models

### Public frontend configuration

```typescript
interface PublicApiConfig {
  httpOrigin: string | null;
  wsOrigin: string | null;
  mode: 'development' | 'production';
}
```

`httpOrigin` and `wsOrigin` contain normalized origins only. They do not contain credentials, secrets, cookies, access tokens, or arbitrary endpoint paths. A null origin is permitted only for development same-origin requests.

### Access-check response

```typescript
interface AccessAllowed {
  allow: true;
}

interface AccessDenied {
  allow: false;
  reason: string;
  redirect: string | null;
}

type AccessCheck = AccessAllowed | AccessDenied;
```

A 200 response uses one of the two access-check shapes. Error responses use the existing API error envelope and may add an opaque `request_id` for a 503. The body never contains protected course, entitlement, user, or catalogue data.

### Auth and permission projections

```typescript
interface AuthUser {
  id: string;
  role: 'student' | 'lecturer' | 'admin';
  email_verified: boolean;
}

interface SessionResponse {
  status: 'signed_in' | 'mfa_enrolment_required';
  access_token: string;
  token_type: 'bearer';
  expires_in: number;
  access_expires_at: string;
}
```

The refresh token and session-bound CSRF token are transport cookies, not JSON model fields. Course-generation requests contain course inputs only; ownership and role are server-derived. Admin user views contain masked email by default and expose a full email only through the separately audited reveal operation.

### Safe diagnostic context

```python
@dataclass(frozen=True)
class RequestDiagnostic:
    request_id: str
    code: str
    route_template: str
```

`RequestDiagnostic` contains no raw route parameters, email, token, cookie, exception text, or secret. The same `request_id` is returned in a safe error envelope and attached to structured logs.

## Error Handling

- **Configuration errors:** fail the production frontend build for invalid API origins and fail backend strict validation/readiness for missing required operator settings. Never fall back to localhost in production.
- **Browser transport errors:** map fetch failures to `ApiError.code === "network_error"`; aborts remain silent when a component unmounts. The UI provides retry without exposing the raw exception.
- **CORS/CSRF errors:** return stable 403 envelopes and do not invoke the protected handler. No token, origin, cookie, or request body is logged.
- **Authentication errors:** return stable 401 codes. A failed refresh clears the in-memory access token and notifies session-expired listeners; refresh cookies are cleared by the backend.
- **Authorization errors:** preserve 402/403/404 access codes and safe redirects. A 200 access-check denial is not treated as a transport failure.
- **Access-service failures:** return 503 `service_unavailable` with `request_id`, `Cache-Control: no-store`, and a generic message. Log the exception type and request id only; never return a traceback.
- **WebSocket failures:** reject an unallowlisted Origin before accepting; close unauthenticated or unauthorized connections with the existing non-sensitive close behavior. Reconnect through REST snapshot first, then WSS, without persisting the access token.
- **Bootstrap/admin failures:** preserve stable refusal codes such as `admin_exists`, `email_exists`, `last_admin`, `self_deactivation`, and `not_recorded`. Transaction rollback leaves no partial account, role, entitlement, or audit state.

## Components and interfaces

### Frontend changes proposed by this design

| Component | Responsibility |
|---|---|
| `frontend/src/api/origin.ts` | Validate `VITE_API_BASE_URL`/`VITE_API_WS_URL`, normalize origins, resolve only approved API paths. |
| `frontend/src/api/client.ts` | Use `apiUrl` for fetch, retain credentials, bearer, CSRF, refresh sharing, and safe error parsing. |
| `frontend/src/api/courses.ts` | Use the configured WebSocket origin and first-message access-token authentication. |
| `frontend/src/pages/RunPage.tsx` | Send the access token as the first WebSocket message, reconnect through the configured origin, and refresh snapshots through `apiFetch`. |
| `frontend/src/auth/RequireAccess.tsx` | Use encoded backend-origin calls and distinguish denial, 503, and network errors. |
| `frontend/src/vite-env.d.ts` | Declare only the public Vite variables. No secret declaration is allowed. |
| Build validation | Fail production builds for invalid/missing origins; preserve relative development behavior. |

### Backend changes proposed by this design

| Component | Responsibility |
|---|---|
| `luim/security/origins.py` | Continue exact scheme/host/port matching; use the configured frontend origin for HTTP and WebSocket checks. |
| `luim/security/csrf.py` and auth cookie helpers | Keep Strict cookies by default; make any cross-site `None` choice explicit and validated. |
| `luim/api/routers/access.py` | Preserve stable allow/deny responses, add safe request-id diagnostics for handled failures, and keep fail-closed behavior. |
| `luim/api/routers/runs.py` | Validate WebSocket Origin before accepting, prefer first-message access-token auth, and retain `RUN_VIEW`/owner policy checks. |
| `luim/api/main.py` and readiness wiring | Validate catalogue/config readiness and install the same CORS/CSRF/security middleware for the separate deployment. |
| `luim/accounts/bootstrap.py` | Reuse existing transactional bootstrap; no credential-generation shortcut or hardcoded fallback. |
| `luim/api/routers/admin.py` and `luim/admin/service.py` | Reuse existing Admin-only user-management and audit boundaries. |
| `luim/api/routers/courses.py` / `programs.py` | Keep role/entitlement policies and authenticated ownership assignment authoritative. |

### Error contract

All frontend API errors must remain representable as `ApiError` with `status`, stable `code`, optional field errors, retry delay, request id, and no secret body retention in logs. The frontend may show a generic message derived from the code, but it must not render arbitrary backend `detail` text into an HTML context. The backend must use the existing error envelope for CORS, CSRF, auth, access, and availability errors.

## Data and security invariants

- No access token, refresh token, password, password hash, API key, cookie value, CSRF value, or encryption key is written to browser storage, frontend build output, application logs, audit entries, analytics payloads, or exception messages.
- Refresh cookies are sent only to the backend host. Same-site custom domains are used to keep SameSite-Strict viable; CORS still protects the cross-origin API.
- The backend treats `/api/access/check` as advisory navigation state. Direct API policy enforcement remains mandatory.
- Public auth responses are uniform where an address or account state could be enumerated. Invalid reset/verification links have one stable error code.
- Admin user searches use the existing blind index and return masked addresses. Decryption is limited to the audited reveal operation.
- A course run's owner is the authenticated subject id. Browser payloads cannot select another owner or elevate role.
- Production readiness fails or reports unavailable when required operator configuration is missing; it never substitutes a localhost or fabricated backend origin.

## Testing Strategy

Use the existing frontend Vitest/Testing Library setup, backend pytest setup, and Playwright only for the deployed browser boundary. Property tests should run at least 100 generated cases per property when the test harness supports it. Unit/property tests cover pure URL, origin, CSRF, route, role, and ownership logic; integration tests cover FastAPI middleware, database transactions, mail/session flows, WebSocket upgrades, and admin audit behavior; smoke tests cover build/configuration/secrets/backup checks.

The dual approach is intentional: properties cover broad input variation and security invariants, while examples and integration tests cover external services, browser cookie behavior, deployment topology, and one-time setup. No property test should call production SMTP, Postgres, Redis, Vercel, Caddy, or an external provider; use isolated stores and mocks for pure logic and run one or two staging examples for infrastructure behavior.

## Deployment plan

1. **Collect operator inputs.** Retain the confirmed frontend origins `https://ddi-agent-ai.vercel.app` and `https://ddi-agent-ai-git-main-skondey.vercel.app`. Select the hosting provider and plan capable of serving the frontend, FastAPI API, worker, and beat. Obtain the Supabase project URL and server-side database connection, `pgvector` readiness, managed Redis, durable object storage, SMTP settings, exact CORS allowlist, canonical frontend origin, cookie topology, and explicit Choice A or Choice B auth/storage migration decision.
2. **Provision Supabase.** Create or select the Supabase project, confirm PostgreSQL compatibility and `pgvector` readiness, choose direct or pooler connection settings appropriate for SQLAlchemy, configure server-side secrets, and test backup/restore. Never expose the Supabase service-role key or database password to the browser or frontend build.
3. **Provision the hosting platform.** Create frontend, FastAPI, worker, and exactly one beat process on the selected host. Configure private service networking or secure outbound connections to Supabase, Redis, object storage, SMTP, and any external providers. Confirm WebSocket support and health/readiness routing.
4. **Configure frontend and backend origins.** Use the host-served frontend and API origins where available. Keep the two confirmed Vercel origins in the transition CORS allowlist. Set `app.public_base_url` to the selected canonical frontend origin and configure `security.cors_origins` exactly. Use Strict cookies for the preferred same-site topology unless the operator explicitly approves the cross-site None alternative.
5. **Validate configuration before startup.** Run the existing strict production configuration validation. Confirm no placeholder origins, missing legal/mail settings, missing catalogue/plan inputs, weak secrets, missing Supabase `pgvector`, missing Redis, or missing object-storage settings remain. Confirm readiness includes the catalogue dependencies needed by `/api/access/check`.
6. **Back up and migrate.** Back up Supabase PostgreSQL and object storage first, preserve `LUIM_DATA_KEK` and `LUIM_INDEX_KEY`, run the documented migrations against the Supabase connection, and verify the object-storage adapter and encrypted data access before starting traffic.
7. **Bootstrap the first Admin.** Use `kondey@desertdiamondinc.com` with the interactive CLI where possible. If startup bootstrap is used, set one-time inputs in the host secret manager, start once, verify the result, remove them, restart, and complete MFA. Do not copy the password or Supabase credentials into Vercel, frontend variables, or source control.
8. **Verify direct hosted-origin calls.** Confirm browser API requests target the selected host or configured backend origin, carry credentials, receive exact CORS headers for the confirmed transition origins, and do not rely on a Vercel-only proxy. Confirm WebSocket requests use WSS and the hosted backend origin.
9. **Verify auth and permissions.** Execute the verification matrix below with test accounts and controlled mail after SMTP or the approved local/no-mail plan is in place. Confirm every verified-user course-creation outcome and Admin outcomes independently. Do not use production customer credentials.
10. **Enable monitoring and rollback readiness.** Retain request-id logs without secret values, keep Supabase/Redis/object-storage backup and restore instructions available, and document the exact environment values, migration version, host image versions, provider resources, and frontend deployment version used for deployment.

## Verification plan

### Automated tests

| Area | Test type | Coverage |
|---|---|---|
| Origin resolver and URL joining | Unit/property | Valid origins, invalid origins, path/query rejection, route encoding, relative development fallback. |
| CORS and CSRF | Property plus integration | Exact origin matching, preflight, credentials, session-bound token, wrong-origin and forged-token rejection. |
| Access check | Unit plus integration | All stable denial codes, malformed/unknown routes, controlled catalogue failure, request id, no-store, no protected data. |
| Auth routes | Integration | Signup, verification, resend, sign-in, MFA, refresh rotation, sign-out, reset, uniform responses, rate limits. |
| Bootstrap/admin | Concurrency/integration | One-admin race, no hardcoded credential, audit atomicity, role/deactivation guards, masked search and audited reveal. |
| Course permissions | Property plus integration | Student/lecturer/admin policy matrix, verified-user eligibility, customized-course creation for every verified role, authenticated owner, browser role-field rejection. |
| WebSocket | Integration | Origin validation, first-message token, owner/Admin filtering, reconnect, no refresh token in URL/logs. |
| Build/deployment | Smoke | Production Vite build, bundle secret scan, strict backend config validation, HTTPS health/readiness. |

### Manual/staging verification matrix

1. Open the deployed frontend from the canonical origin and verify `/sign-up`, `/sign-in`, `/verify`, `/verify-pending`, and `/reset` load without an access check.
2. Register a new address. Confirm a uniform accepted response, a verification email whose link uses the frontend origin, and a student/Learner account that cannot create customized courses until verification completes.
3. Verify the email, sign in, observe refresh and CSRF cookies, and confirm no refresh token appears in JSON, storage, URL, or logs. Complete MFA enrollment for the bootstrap Admin and any required test account.
4. Visit a protected page. Confirm the request to `/api/access/check` goes to the backend origin and returns either `allow` or a documented denial. Force a catalogue failure in staging and verify the retryable 503 state plus request id.
5. Sign in as an unverified Learner, verified Learner, verified Author, and verified Admin. Verify every verified account can create a customized course, while unverified accounts cannot, and confirm ownership is assigned from the authenticated subject.
6. As an Admin, search a user and confirm masked email. Perform an audited reveal, role change, entitlement grant, and deactivation. Confirm a non-Admin receives 403 and the last Admin cannot be removed.
7. Send a preflight from an unlisted origin and a state-changing request with a forged CSRF token. Confirm 403 and no state change. Confirm a listed origin receives only its own `Access-Control-Allow-Origin` value.
8. Start a course run and verify the WebSocket uses WSS, sends an access token as its first message, receives only the owner's events unless the caller is Admin, and reconnects through the backend origin.
9. Repeat backend restart/bootstrap checks with the one-time bootstrap inputs removed. Confirm no second Admin appears and existing sessions/data remain intact.
10. Run the repository encryption and backup verification procedures before declaring the deployment complete.

## Unresolved operator inputs

The following values or decisions remain unresolved and must be supplied before implementation/deployment:

- Hosting provider and plan: select Render, Railway, Fly.io, a capable VPS, or an equivalent platform that serves frontend, long-running FastAPI, worker, and beat processes with WebSockets and secret injection. Vercel-only and shared/cPanel hosting remain unsupported for the current workload.
- Supabase project URL, project identifier, server-side database connection or pooler settings, PostgreSQL compatibility, `pgvector` enablement/readiness, connection limits, backup destination, and restore procedure.
- Managed Redis service and connection: authenticated private access, Celery compatibility, session/revocation/rate-limit behavior, persistence or controlled-loss recovery, and backup/restore expectations.
- Durable object-storage service and adapter choice: Supabase Storage, S3-compatible storage, or provider storage; confirm shared API/worker access, retention, encryption, migration, and backup/restore.
- Public HTTPS frontend and FastAPI origins, matching WSS origin when separate, DNS/TLS ownership, and whether the host will use one same-origin route or separate same-site subdomains.
- Which confirmed frontend origin is the canonical `app.public_base_url` for verification and password-reset links. Both confirmed Vercel origins must remain in the exact credentialed CORS allowlist during transition unless the operator narrows the list deliberately.
- Whether the selected frontend and backend domains share the same registrable site. If not, explicit approval is required for `SameSite=None; Secure` cookies and the associated CSRF review.
- SMTP host, port, sender, and credentials. Signup verification and password reset cannot be considered production-ready until SMTP is configured or a deliberate local/no-mail verification plan is approved and documented.
- Explicit auth/storage migration choice: Choice A keeps custom `AuthService` with Supabase PostgreSQL and is the lower-risk default; Choice B migrates identity/storage to Supabase Auth/Storage and requires a separate migration and security review.
- The one-time bootstrap password and whether the interactive CLI or one-time startup configuration will be used. The first-admin email is confirmed as `kondey@desertdiamondinc.com`.
- Production catalogue, billing plan, legal document, Knowledge_Base, and support configuration required by the prod profile.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system—an executable statement of what the system must preserve across varied inputs. The properties below were selected after classifying the acceptance criteria. URL, policy, origin, CSRF, role, and ownership invariants are consolidated where one property subsumes a narrower duplicate; deployment and browser-boundary checks remain examples, integration tests, or smoke tests because they depend on external infrastructure.*

### Property 1: Validated API origin resolution

For any valid absolute HTTPS API origin and any endpoint path beginning with `/api/`, resolving the endpoint SHALL produce a URL with exactly the configured origin, preserve the endpoint path and query encoding, and contain no alternate authority, user-info, or duplicate-origin component; for any invalid origin or non-API path, resolution SHALL fail before a request is sent.

**Validates: Requirements 1.1, 1.4, 1.5, 3.1**

### Property 2: WebSocket origin and token separation

For any valid backend HTTPS origin, run identifier, and non-empty short-lived access token, the WebSocket builder SHALL produce a `wss://` URL for the encoded run path and SHALL not include a refresh token, cookie value, or access token in the URL when first-message authentication is enabled; the corresponding HTTP development origin SHALL produce `ws://` only in development.

**Validates: Requirements 1.2, 2.4, 6.3**

### Property 3: Exact credentialed-origin matching

For any configured origin set and any request Origin, credentialed CORS SHALL allow the request only when scheme, host, and effective port exactly match a configured entry; wildcard, suffix, scheme-changing, wrong-port, malformed, and `null` origins SHALL receive no credentialed allow header.

**Validates: Requirements 2.1, 2.5**

### Property 4: Session-bound CSRF enforcement

For any state-changing method carrying a refresh-session cookie, the request SHALL reach the handler only when the CSRF header equals the readable CSRF cookie and the session-bound HMAC token, or when the exact configured Origin/Referer fallback is valid; a missing, mismatched, duplicated, forged, or unallowlisted token/origin SHALL produce 403 before state changes.

**Validates: Requirements 2.3, 2.6**

### Property 5: Route normalization and default denial

For any route string containing an absolute URL, authority prefix, traversal segment, invalid character, empty interior segment, or unknown SPA pattern, route normalization or resolution SHALL fail closed and SHALL not return `allow: true` or protected route data; every valid known route SHALL resolve to its declared policy.

**Validates: Requirements 3.2, 3.4, 3.5**

### Property 6: Safe access-check failure contract

For any exception raised by an access catalogue or route decision dependency, the access-check endpoint SHALL return a no-store 503 response containing only the stable service-unavailable code, safe message, and opaque request id, and SHALL omit exception text, credentials, protected resource data, and authorization grants.

**Validates: Requirements 3.3, 3.5, 7.3**

### Property 7: Bootstrap uniqueness and atomicity

For any concurrent sequence of valid first-admin bootstrap attempts against one store, at most one attempt SHALL create an active Admin and its matching audit entry; every other attempt SHALL leave accounts and audit state unchanged with a stable refusal, and a failed audit write SHALL roll back the account creation.

**Validates: Requirements 4.1, 4.2, 4.6, 6.6**

### Property 8: Public signup cannot elevate a role

For any valid registration body containing no role, a learner role, an author role, an admin role, or unknown extra role data, successful self-registration SHALL create a student/Learner account only; no client field SHALL create Admin, Author, entitlement, or course-production permission.

**Validates: Requirements 4.4, 5.1**

### Property 9: Uniform public auth responses

For any pair of normalized addresses where one exists and one does not, signup, verification-resend, and password-reset request flows SHALL use the documented uniform accepted response whenever the flow could disclose account existence; invalid or expired verification/reset tokens SHALL map to the same stable link-invalid outcome without revealing account state.

**Validates: Requirements 5.2**

### Property 10: Policy-gated customized-course creation

For any authenticated subject and course-creation request, the effective decision SHALL depend on the server-side verification/account state and configured course policy—not on browser-supplied role or owner fields; every verified user who satisfies the required account-state checks may proceed, while an anonymous, unverified, or otherwise unauthorized subject remains denied.

**Validates: Requirements 4.4, 5.4, 5.5, 5.7**

### Property 11: Authenticated ownership invariant

For any accepted course-generation request, the queued run owner SHALL equal the authenticated subject id and SHALL remain unchanged when the request contains arbitrary rejected, absent, or conflicting client ownership fields; the owner id SHALL not be taken from request JSON.

**Validates: Requirements 5.5**

### Property 12: Production configuration does not expose secrets or invent origins

For any production build/configuration, public frontend variables SHALL contain only approved non-secret origins and feature flags; missing backend origin, placeholder origin, local fallback, secret-bearing variable, or server secret in the client bundle SHALL fail validation or be absent from output, while backend email links SHALL use the explicitly configured frontend public base URL.

**Validates: Requirements 6.1, 6.2, 6.5, 6.7**

## Test classification reflection

The initial prework identified several overlapping candidates. Property 1 subsumes access-check URL joining and API URL normalization. Property 2 subsumes WebSocket protocol selection and token transport. Property 3 covers all exact-origin CORS variants, so separate wildcard/suffix properties are unnecessary. Property 4 combines token, cookie, Origin, and Referer acceptance/rejection because they are one CSRF decision. Property 10 subsumes role, verification, entitlement, and browser-field authorization checks; Property 11 keeps the distinct owner-integrity invariant. Browser deployment, cookie attributes, email delivery, proxy upgrades, readiness, bundle scans, and backup/rollback checks remain integration, example, edge-case, or smoke tests rather than redundant property tests.

## Implementation notes

- Preserve existing public route names and API envelopes unless a compatibility test requires an additive field.
- Do not add a Vercel server-side proxy as a substitute for backend CORS. Direct browser-to-backend requests make the origin, cookie, WebSocket, and readiness contract testable.
- Do not use a hardcoded backend hostname, fallback production origin, bootstrap password, or test credential.
- Do not bypass server-side verification/account-state checks or administrative policies as a frontend workaround for an access-check failure. Configure the course policy so every verified user can create customized courses without trusting browser-supplied role or owner fields.
- Run frontend unit/property tests with the repository's existing Vitest setup and backend tests with the repository's existing pytest setup. Use Playwright only for the deployed/browser boundary.
