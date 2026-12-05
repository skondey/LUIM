# Vercel Auth and User Access Deployment Checklist

**Scope:** final operator checklist and evidence template for the Vercel frontend transition and the provider-neutral FastAPI deployment.

**Status:** `BLOCKED/MANUAL` until the operator supplies deployment values, credentials, and evidence. This document records repository contracts and confirmed decisions; it does not prove that a deployment is live or secure.

**Primary references:** [deployment guide](../../DEPLOYMENT_GUIDE.md), [managed-cloud guide](../DEPLOY_CLOUD.md), [backup and recovery guide](../BACKUP_RECOVERY.md), [production profile](../../config/profiles/prod.yaml), [configuration validation guide](../../config/README.md), and the [design and acceptance mapping](../../.kiro/specs/vercel-auth-and-user-access/design.md).

## How to record status

Use only these statuses:

- `CONFIRMED` means a repository contract or operator decision is already recorded. It is not proof that a deployed service behaves correctly.
- `PASS` means the check was run against the named release and deployment, and the evidence link is attached.
- `FAIL` means the check was run and did not meet the contract.
- `BLOCKED/MANUAL` means an operator value, credential, deployed endpoint, external service, or human approval is still required.
- `N/A` means the operator explicitly documented why the check does not apply.

Do not mark a row `PASS` because a placeholder, example URL, local result, or source-code link exists. Do not put credentials, tokens, cookies, passwords, connection strings, or secret values in this file or in evidence links.

## 1. Operator inputs and approval record

Complete this table before production approval. Unresolved values remain `BLOCKED/MANUAL`.

| Input | Required value or decision | Status | Owner / evidence |
|---|---|---:|---|
| Canonical frontend origin (`app.public_base_url`) | Operator-selected user-facing HTTPS origin. It must be one exact origin, with no path or trailing slash. | `BLOCKED/MANUAL` | No value supplied. Attach deployment configuration and a browser link. |
| Backend HTTPS origin | Operator-supplied absolute HTTPS origin used by the production frontend. | `BLOCKED/MANUAL` | No value supplied. Attach deployment configuration and an HTTPS request result. |
| Backend WSS origin | Operator-supplied matching `wss://` origin, or documented derivation from the backend HTTPS origin. | `BLOCKED/MANUAL` | No value supplied. Attach a successful WSS handshake/authentication trace with secrets redacted. |
| Frontend/API topology | Same-origin, same-site subdomains, or explicitly approved cross-site topology. | `BLOCKED/MANUAL` | Operator decision and cookie-domain diagram required. |
| Hosting provider, plan, region, and release identifier | Provider and plan must support frontend, long-running FastAPI, Celery worker, exactly one beat, WebSockets, private networking, secret injection, and readiness probes. | `BLOCKED/MANUAL` | Provider console or deployment record required. |
| DNS and TLS ownership | Owner, certificate source, renewal path, and public hostnames. | `BLOCKED/MANUAL` | DNS/TLS record and HTTPS certificate evidence required. |
| Supabase project and connection mode | Project, server-side connection/pooler mode, PostgreSQL version, connection limits, `pgvector`, backup and restore method. | `BLOCKED/MANUAL` | Supabase console or operator run evidence required. Never link credentials. |
| Redis service | Managed service/plan, private endpoint, authentication, TLS, persistence or controlled-loss decision. | `BLOCKED/MANUAL` | Provider evidence and redacted authenticated ping required. |
| Durable object storage | Adapter, bucket/container, private access policy, shared API/worker access, retention, and backup/restore path. | `BLOCKED/MANUAL` | Storage-provider evidence and restore test required. |
| SMTP | Host, port, sender, authentication, TLS policy, deliverability owner, and test mailbox. | `BLOCKED/MANUAL` | Redacted configuration and test-mail evidence required. |
| Auth/storage migration choice | Choice A: keep custom AuthService and use Supabase PostgreSQL; or Choice B: migrate identity/storage to Supabase services. | `BLOCKED/MANUAL` | Explicit operator decision and migration record required. Choice A is the lower-risk default. |
| First-admin email | `kondey@desertdiamondinc.com` | `CONFIRMED` | Repository contract. See [first-admin procedure](../../DEPLOYMENT_GUIDE.md#bootstrap-the-first-admin). |
| First-admin password | Entered interactively or through a one-time server-side secret only. Never record it here. | `BLOCKED/MANUAL` | Bootstrap operator evidence and MFA enrollment evidence required. |
| Staging test accounts and mail hooks | Isolated non-customer accounts and a controlled verification/reset mailbox. | `BLOCKED/MANUAL` | Test-environment configuration evidence required. |

## 2. Origins and CORS allowlist

### Confirmed Vercel transition origins

These are the two confirmed exact CORS origins. Configuration must omit trailing slashes:

1. `https://ddi-agent-ai.vercel.app`
2. `https://ddi-agent-ai-git-main-skondey.vercel.app`

**Status:** `CONFIRMED` as repository/operator decisions. The list is not evidence that either Vercel deployment is the canonical production frontend or that Vercel can run the backend workload.

The backend must allow only these exact origins during the transition. Do not use `*`, suffix matching, scheme substitution, a path-bearing value, or a `null` origin for credentialed requests. The canonical frontend origin is a separate operator input and must not be invented from this list.

### Origin checks

- [ ] `BLOCKED/MANUAL` Record the selected canonical frontend origin and verify `app.public_base_url` contains no path, query, fragment, wildcard, credentials, or trailing slash.
- [ ] `BLOCKED/MANUAL` Record the backend HTTPS origin and verify it is absolute HTTPS with no path, query, fragment, wildcard, credentials, or trailing slash.
- [ ] `BLOCKED/MANUAL` Record the matching backend WSS origin and verify authority/port matches the backend HTTPS origin.
- [ ] `BLOCKED/MANUAL` Set `VITE_API_BASE_URL` only to the backend HTTPS origin. Keep server secrets out of all `VITE_*` variables and bundles.
- [ ] `BLOCKED/MANUAL` Set `VITE_API_WS_URL` only when needed, and only to the matching WSS origin.
- [ ] `BLOCKED/MANUAL` Verify production requests do not depend on the Vite development proxy.
- [ ] `BLOCKED/MANUAL` Verify API and WebSocket origin values resolve relative backend URLs without redirecting to an untrusted authority.
- [ ] `BLOCKED/MANUAL` Run a wrong-origin preflight and credentialed request. Confirm no credentialed `Access-Control-Allow-Origin` header is returned.
- [ ] `BLOCKED/MANUAL` Run allowed-origin preflight and credentialed requests. Confirm the exact requesting origin, credentials, and allowed methods/headers are returned.

**Repository references:** [production CORS values](../../config/profiles/prod.yaml), [origin configuration](../../luim/config/schema.py), [CORS application wiring](../../luim/api/main.py), [frontend origin contract](../../frontend/src/api/origin.ts).

## 3. Cookie topology, CSRF, and transport rules

The default supported topology is same-origin or same-site and keeps cookies host-only:

| Cookie / transport | Required contract | Status |
|---|---|---:|
| `__Host-ddi_rt` refresh cookie | Host-only, `Secure`, `HttpOnly`, `SameSite=Strict`, `Path=/`, and no `Domain`. Refresh tokens never appear in response bodies, URLs, WebSocket messages, browser storage, analytics, or logs. | `CONFIRMED` contract; deployed attributes `BLOCKED/MANUAL` |
| `__Host-ddi_csrf` CSRF cookie | Host-only, `Secure`, readable by the SPA, `SameSite=Strict`, `Path=/`, and no `Domain`. | `CONFIRMED` contract; deployed attributes `BLOCKED/MANUAL` |
| State-changing cookie-authenticated requests | Require the session-bound CSRF cookie/header pair or the existing exact-origin `Origin`/`Referer` fallback before the handler runs. | `BLOCKED/MANUAL` |
| Cross-site topology | `SameSite=None` is prohibited unless the operator explicitly approves the topology and records the security decision. The application must not silently weaken `Strict`. | `BLOCKED/MANUAL` |
| Access token | In memory only. Use the short-lived access token for API and first-message WebSocket authentication. | `BLOCKED/MANUAL` |

- [ ] `BLOCKED/MANUAL` Capture redacted `Set-Cookie` attributes from sign-in, refresh, and CSRF issuance.
- [ ] `BLOCKED/MANUAL` Confirm refresh-token rotation and sign-out invalidate the prior session/token as applicable.
- [ ] `BLOCKED/MANUAL` Send a forged, missing, duplicated, and mismatched CSRF request and confirm `403` before mutation.
- [ ] `BLOCKED/MANUAL` Confirm no refresh token or CSRF secret appears in browser storage, URLs, WebSocket frames, telemetry, or logs.

**Repository references:** [auth cookie contract](../../luim/api/routers/auth.py), [CSRF middleware](../../luim/security/csrf.py), [origin middleware](../../luim/security/origins.py), [API client](../../frontend/src/api/client.ts).

## 4. SMTP and public authentication readiness

SMTP is unresolved. Signup verification and password reset are not production-ready until SMTP is configured and tested, or an explicit local/no-mail verification plan is approved and recorded. A local/no-mail plan must not be treated as production email readiness.

- [ ] `BLOCKED/MANUAL` Configure SMTP host, port, sender, TLS/authentication, and server-side credentials in the provider secret scope.
- [ ] `BLOCKED/MANUAL` Send a staging verification email and password-reset email to controlled test mailboxes.
- [ ] `BLOCKED/MANUAL` Confirm links use the selected canonical frontend origin, expire correctly, and do not contain passwords or refresh tokens.
- [ ] `BLOCKED/MANUAL` Confirm public signup, resend, login, verification, reset request, and reset completion retain uniform enumeration-safe responses and rate limits.
- [ ] `BLOCKED/MANUAL` Confirm strict production readiness refuses missing SMTP configuration unless the approved no-mail plan is explicitly documented.
- [ ] `BLOCKED/MANUAL` Confirm SMTP credentials and mail tokens are absent from logs, response bodies, URLs, `VITE_*` variables, and bundles.

**Repository references:** [production SMTP requirements](../../DEPLOYMENT_GUIDE.md#operator-supplied-configuration), [auth routes](../../luim/api/routers/auth.py), [mailer](../../luim/accounts/mailer.py).

## 5. Supabase PostgreSQL and `pgvector`

Supabase is a database dependency in the provider-neutral design, not an automatic replacement for the custom FastAPI/AuthService identity model. Supabase service-role keys and database credentials are server-only.

- [ ] `BLOCKED/MANUAL` Confirm the Supabase project, region, PostgreSQL version, private/restricted connection path, pooler mode, and connection limits.
- [ ] `BLOCKED/MANUAL` Enable and verify the `pgvector` extension required by migrations and vector queries.
- [ ] `BLOCKED/MANUAL` Run a server-side connectivity and compatibility check without printing the URL or credentials.
- [ ] `BLOCKED/MANUAL` Verify SQLAlchemy connection-pool sizing against Supabase limits for API, worker, beat, and migration jobs.
- [ ] `BLOCKED/MANUAL` Create a database backup before migration and prove that a restore can be performed with the retained encryption keys.
- [ ] `BLOCKED/MANUAL` Confirm the browser cannot connect directly to PostgreSQL and no Supabase service-role key is in a frontend build.
- [ ] `BLOCKED/MANUAL` Record the selected identity/storage migration choice and any data mapping or compatibility review.

**Repository references:** [database and storage configuration](../../config/profiles/prod.yaml), [configuration validation](../../config/README.md), [cloud dependency guidance](../DEPLOY_CLOUD.md), [migration procedure](../../DEPLOYMENT_GUIDE.md#database-migrations).

## 6. Redis and durable object storage

### Redis

- [ ] `BLOCKED/MANUAL` Provision authenticated private Redis with TLS where supported and record the redacted endpoint identity, not the URL or password.
- [ ] `BLOCKED/MANUAL` Verify API, worker, and beat can use the same Redis contract for sessions, revocation, rate limits, and Celery.
- [ ] `BLOCKED/MANUAL` Verify Redis readiness uses an authenticated private ping and exposes only a safe failure response.
- [ ] `BLOCKED/MANUAL` Decide whether Redis persistence is required. If queues/sessions are intentionally rebuildable, record the controlled loss and recovery behavior.
- [ ] `BLOCKED/MANUAL` Verify Redis is not publicly exposed and credentials do not appear in logs or frontend configuration.

### Object storage

- [ ] `BLOCKED/MANUAL` Select durable object storage or a supported adapter. Ephemeral container storage is not acceptable.
- [ ] `BLOCKED/MANUAL` Verify API and worker share the same bucket/path and access policy for generated course files and other application-managed files.
- [ ] `BLOCKED/MANUAL` Verify private access, encryption, retention, deletion, size limits, and signed-download behavior.
- [ ] `BLOCKED/MANUAL` Create and restore an object-storage backup before migration or release changes.
- [ ] `BLOCKED/MANUAL` Confirm storage credentials remain server-side and are excluded from browser bundles and logs.

**Repository references:** [storage configuration](../../config/profiles/prod.yaml), [cloud storage guidance](../DEPLOY_CLOUD.md), [backup procedure](../../DEPLOYMENT_GUIDE.md#backups-with-restic).

## 7. Strict configuration and readiness

Run the strict validation from the backend release environment before admitting traffic:

```text
python -m luim.config.loader --validate --profile prod --strict
```

- [ ] `BLOCKED/MANUAL` Strict validation passes with real server-side configuration, not example values.
- [ ] `BLOCKED/MANUAL` Confirm required production keys are present and non-placeholder, including database, Redis, storage, signing/encryption keys, CORS, public base URL, catalogue/legal/support settings, and SMTP or the approved no-mail plan.
- [ ] `BLOCKED/MANUAL` Confirm all secrets are injected by the host secret manager and can be rotated without source changes.
- [ ] `BLOCKED/MANUAL` Confirm readiness checks required database/`pgvector`, Redis, storage, catalogue/plan/legal settings, SMTP where required, and worker health where required.
- [ ] `BLOCKED/MANUAL` Confirm readiness failure responses contain no credentials, connection strings, stack traces, protected data, or secret configuration.

`/health` is liveness only. `/ready` is the dependency/readiness gate. A local passing result does not prove production readiness.

**Repository references:** [health/readiness wiring](../../luim/api/app.py), [strict config documentation](../../config/README.md), [production guide](../../DEPLOYMENT_GUIDE.md#operator-supplied-configuration).

## 8. Backups, migration order, and rollback

### Required backup gate

Before any production migration or release that changes data shape:

- [ ] `BLOCKED/MANUAL` Back up Supabase PostgreSQL and verify the dump is readable.
- [ ] `BLOCKED/MANUAL` Back up durable object storage and verify the copy is readable.
- [ ] `BLOCKED/MANUAL` Copy backups off-host or to the provider's protected backup target.
- [ ] `BLOCKED/MANUAL` Retain `LUIM_DATA_KEK`, `LUIM_INDEX_KEY`, signing keys, database credentials, service-role keys, and backup encryption keys in a separate protected secret store. Never put them in the backup or this document.
- [ ] `BLOCKED/MANUAL` Record backup timestamps, release/configuration version, migration version, retention, and restore owner.

### Ordered migration

Run from the backend unit only after the backup gate passes:

```text
alembic upgrade 0010
luim security migrate-pii
alembic upgrade head
```

- [ ] `BLOCKED/MANUAL` Confirm the commands ran in exactly this order and the PII migration completed before the final migration.
- [ ] `BLOCKED/MANUAL` Confirm the migration output contains counts/status only and no credentials or plaintext sensitive values.
- [ ] `BLOCKED/MANUAL` Confirm API, worker, and beat use a migration-compatible release.

### Rollback

- [ ] `BLOCKED/MANUAL` Record immutable frontend/API/worker/beat image tags or digests and the last known-good configuration.
- [ ] `BLOCKED/MANUAL` Stop or drain new traffic and workers as needed, preserve logs, and restore the compatible application release.
- [ ] `BLOCKED/MANUAL` Do not blindly downgrade an incompatible database migration. Use the documented forward fix or restore the pre-migration database and object-storage backup.
- [ ] `BLOCKED/MANUAL` Restart exactly one beat instance and verify worker queues before reopening traffic.
- [ ] `BLOCKED/MANUAL` After rollback or restore, recheck health, readiness, CORS, authentication, access checks, ownership, customized-course permissions, and WSS.
- [ ] `BLOCKED/MANUAL` Perform a restore drill on an isolated target and link the redacted result.

**Repository references:** [migration procedure](../../DEPLOYMENT_GUIDE.md#database-migrations), [backup/recovery runbook](../BACKUP_RECOVERY.md), [backup script](../../scripts/backup.sh), [restore script](../../scripts/restore.sh), [provider rollback guidance](../DEPLOY_CLOUD.md).

## 9. Secret scans and release artifact checks

- [ ] `BLOCKED/MANUAL` Scan the repository and deployment manifests for private keys, passwords, tokens, database URLs, SMTP credentials, Supabase service-role keys, Redis credentials, object-storage credentials, refresh tokens, and bootstrap passwords.
- [ ] `BLOCKED/MANUAL` Build the frontend and scan `frontend/dist` for server secrets and credential-like values.
- [ ] `BLOCKED/MANUAL` Run the built-origin/resource check:

  ```text
  node scripts/check-built-origins.mjs frontend/dist
  ```

- [ ] `BLOCKED/MANUAL` Confirm only non-secret frontend variables are exposed: `VITE_API_BASE_URL`, optional `VITE_API_WS_URL`, and approved feature flags.
- [ ] `BLOCKED/MANUAL` Confirm scans and logs redact cookies, authorization headers, CSRF values, access/refresh tokens, request bodies containing credentials, and provider secrets.

A scan result is evidence only when it identifies the exact release/build and command output. Do not attach raw secret-bearing scan output.

**Repository reference:** [built-asset check](../../scripts/check-built-origins.mjs).

## 10. Health, readiness, CORS, and CSRF smoke checks

Run these against the deployed release using a non-customer staging account and redact headers/cookies before attaching evidence.

| Check | Expected result | Status / evidence |
|---|---|---|
| `GET /health` | `200`, liveness only, no secret or dependency detail | `BLOCKED/MANUAL` |
| `GET /ready` with all dependencies available | `200` and safe readiness result | `BLOCKED/MANUAL` |
| `GET /ready` with a controlled dependency failure | `503` and safe generic diagnostics; no credentials, stack trace, or connection string | `BLOCKED/MANUAL` |
| Allowed-origin preflight | Exact requesting origin and required credentialed headers only | `BLOCKED/MANUAL` |
| Wrong-origin preflight/request | No credentialed allow header and no state change | `BLOCKED/MANUAL` |
| Missing/forged CSRF on cookie-authenticated mutation | `403` before handler mutation | `BLOCKED/MANUAL` |
| Valid session-bound CSRF mutation | Expected application response and audit behavior | `BLOCKED/MANUAL` |
| HTTP to HTTPS | Permanent redirect without changing the intended host/path | `BLOCKED/MANUAL` |
| TLS/HSTS | Approved TLS versions and HSTS policy for the production host | `BLOCKED/MANUAL` |

**Repository reference:** [encryption/TLS verification script](../../scripts/ops/verify_encryption.sh).

## 11. Access checks and authorization

`/api/access/check` is a rendering hint. Direct protected API authorization remains authoritative.

- [ ] `BLOCKED/MANUAL` Verify a known allowed SPA route returns its documented allow body for an eligible authenticated user.
- [ ] `BLOCKED/MANUAL` Verify a documented denial returns its stable denial code/body and safe redirect or page handling.
- [ ] `BLOCKED/MANUAL` Verify catalogue/runtime failure returns only the stable `503 service_unavailable` contract, an opaque request id, and `Cache-Control: no-store`.
- [ ] `BLOCKED/MANUAL` Verify absolute URLs, authority prefixes, traversal-like routes, malformed routes, empty interior segments, and unknown routes fail closed.
- [ ] `BLOCKED/MANUAL` Verify a successful access check cannot bypass direct API authorization.
- [ ] `BLOCKED/MANUAL` Verify permission denial, backend unavailability, and browser transport failure remain distinguishable without rendering raw backend exception text.

**Repository references:** [access-check route](../../luim/api/routers/access.py), [access policy middleware](../../luim/access/middleware.py), [frontend access gate](../../frontend/src/auth/RequireAccess.tsx).

## 12. Customized-course permissions and ownership

The required policy is that every verified eligible user may create customized courses. The backend, not the browser, enforces verification, account state, policy, entitlement, and ownership.

| Subject/state | Expected customized-course result | Status |
|---|---|---:|
| Anonymous | Denied | `BLOCKED/MANUAL` |
| Unverified Learner/student | Denied | `BLOCKED/MANUAL` |
| Verified Learner/student | Allowed when the configured account/course policy permits | `BLOCKED/MANUAL` |
| Verified Author/lecturer | Allowed when the configured account/course policy permits | `BLOCKED/MANUAL` |
| Verified Admin | Allowed, while existing Admin safeguards remain | `BLOCKED/MANUAL` |
| Any client-supplied role or owner conflicting with the session | Ignore/reject client value; derive subject and owner server-side | `BLOCKED/MANUAL` |

- [ ] `BLOCKED/MANUAL` Test all rows through the direct course-generation API, independently of `/api/access/check`.
- [ ] `BLOCKED/MANUAL` Confirm queued run ownership equals the authenticated subject id for absent, conflicting, and arbitrary client ownership fields.
- [ ] `BLOCKED/MANUAL` Confirm browser success cannot grant access to another user's course or run.
- [ ] `BLOCKED/MANUAL` Confirm denial diagnostics do not reveal protected course data or internal exceptions.

**Repository references:** [course routes](../../luim/api/routers/courses.py), [program routes](../../luim/api/routers/programs.py), [access decision logic](../../luim/access/decide.py).

## 13. WebSocket behavior

The run-events endpoint is `/api/runs/{id}/events`. The reverse proxy must preserve HTTPS-to-WSS upgrade and the request `Origin` header.

- [ ] `BLOCKED/MANUAL` Connect to the operator-supplied backend WSS origin from each approved frontend origin.
- [ ] `BLOCKED/MANUAL` Confirm wrong or missing Origin is rejected before socket acceptance.
- [ ] `BLOCKED/MANUAL` Confirm the short-lived access token is sent as the first message after `open`, within the authentication timeout.
- [ ] `BLOCKED/MANUAL` Confirm the refresh token is never in the URL, query string, WebSocket message, browser storage, telemetry, or logs.
- [ ] `BLOCKED/MANUAL` Confirm owner/Admin event filtering is enforced server-side and unauthorized run subscriptions close safely.
- [ ] `BLOCKED/MANUAL` Confirm reconnect behavior does not reuse or expose a refresh token and does not bypass access policy.
- [ ] `BLOCKED/MANUAL` Confirm the proxy routes WebSocket upgrades and does not expose internal API, worker, Redis, or database ports.

**Repository references:** [run WebSocket route](../../luim/api/routers/runs.py), [frontend course transport](../../frontend/src/api/courses.ts), [run event consumer](../../frontend/src/runs/runEvents.ts).

## 14. First Admin and MFA

- [ ] `CONFIRMED` Use `kondey@desertdiamondinc.com` as the operator-confirmed first-admin email.
- [ ] `BLOCKED/MANUAL` Supply the password interactively through `luim admin bootstrap --email kondey@desertdiamondinc.com`, or use a one-time server-side secret configuration. Never pass it as a command-line argument or commit it.
- [ ] `BLOCKED/MANUAL` Verify bootstrap is transactional, creates at most one active Admin under concurrent attempts, and records the corresponding audit event.
- [ ] `BLOCKED/MANUAL` Enroll MFA before normal signed-in access for the bootstrap-created Admin.
- [ ] `BLOCKED/MANUAL` Remove one-time `auth.bootstrap_admin_email` and `BOOTSTRAP_ADMIN_PASSWORD` configuration before the next production restart.
- [ ] `BLOCKED/MANUAL` Confirm no password, MFA secret, recovery code, or bootstrap environment value appears in logs, backups, URLs, frontend variables, or evidence.

**Repository references:** [bootstrap command](../../DEPLOYMENT_GUIDE.md#bootstrap-the-first-admin), [bootstrap implementation](../../luim/accounts/bootstrap.py), [auth/MFA routes](../../luim/api/routers/auth.py).

## 15. Evidence index and release approval

Attach one redacted evidence link per row. A repository reference explains the intended contract but does not satisfy deployed evidence. If evidence is unavailable, leave the status `BLOCKED/MANUAL`.

| Evidence item | Required artifact | Status | Evidence link |
|---|---|---:|---|
| Operator inputs | Completed Section 1 with owner and deployment release | `BLOCKED/MANUAL` | Not supplied |
| Canonical origins and Vercel CORS | Redacted deployed config plus allowed/wrong-origin results | `BLOCKED/MANUAL` | Not supplied |
| Cookie topology and CSRF | Redacted response attributes and forged/valid CSRF results | `BLOCKED/MANUAL` | Not supplied |
| SMTP | Controlled verification/reset delivery and readiness result | `BLOCKED/MANUAL` | Not supplied |
| Supabase/`pgvector` | Redacted connectivity, extension, limits, backup, and restore result | `BLOCKED/MANUAL` | Not supplied |
| Redis | Authenticated private ping and worker/beat connectivity result | `BLOCKED/MANUAL` | Not supplied |
| Object storage | Shared API/worker read-write and restore result | `BLOCKED/MANUAL` | Not supplied |
| Strict config/readiness | Exact command output and `/health`/`/ready` results for the release | `BLOCKED/MANUAL` | Not supplied |
| Backup/migration/rollback | Backup IDs, ordered migration output, restore/rollback drill | `BLOCKED/MANUAL` | Not supplied |
| Secret scans/build | Redacted scan summary and built-origin check output | `BLOCKED/MANUAL` | Not supplied |
| Auth and first-admin/MFA | Staging auth matrix, bootstrap audit, MFA enrollment | `BLOCKED/MANUAL` | Not supplied |
| Access checks | Allow, deny, malformed-route, and controlled-503 results | `BLOCKED/MANUAL` | Not supplied |
| Customized-course permissions | Direct API results for every subject/state row | `BLOCKED/MANUAL` | Not supplied |
| WebSocket | Origin, first-message auth, owner filtering, reconnect, and token non-exposure results | `BLOCKED/MANUAL` | Not supplied |
| Final approval | Named approver, release digest, date, and all exceptions | `BLOCKED/MANUAL` | Not supplied |

### Approval rule

Do not approve production while any required operator input, credential-dependent check, backup/restore check, or deployed security check remains `BLOCKED/MANUAL`. A source link, example value, local test, or placeholder is not completed evidence.
