# Implementation Plan: Vercel Auth and User Access

## Overview

This plan implements the existing `design.md` for the Vercel transition frontend, provider-neutral FastAPI deployment, Supabase PostgreSQL/`pgvector`, managed Redis, durable object storage, authentication readiness, first-admin bootstrap, and verified-user customized-course access.

The repository uses Python 3.12 with FastAPI, Pydantic, SQLAlchemy, Alembic, Celery, pytest, and Hypothesis, plus TypeScript/React/Vite with Vitest, fast-check, and Playwright. Frontend transport changes belong under `frontend/src/`; backend changes belong under `luim/`; tests belong under the existing `tests/` and `frontend/src/**/*.test.{ts,tsx}` conventions. Deployment artifacts and operator procedures belong under `docs/deployment/`, `scripts/`, and the repository configuration files named below.

Tasks describe future implementation only. No application code, deployment file, or secret is changed by creating this plan. Test sub-tasks are marked `*` as optional in the repository task format, but every implementation task has a corresponding validation task. Property tests must use the design property tag and run at least 100 generated cases when the harness supports it. Tasks marked `[BLOCKED/MANUAL]` require operator values, deployed infrastructure, external credentials, SMTP, or deployment access and cannot be completed honestly on a local checkout.

## Tasks

- [x] 1. Implement the frontend production API and WebSocket origin contract
  - [x] 1.1 Create the validated frontend origin resolver in `frontend/src/api/origin.ts`
    - Accept only normalized absolute `https://` API origins and matching optional `wss://` origins in production.
    - Preserve relative `/api/...` and development `ws://` behavior when the production origin is unset.
    - Reject paths, queries, fragments, wildcards, user-info, malformed origins, non-API paths, and mismatched WebSocket authorities before a request is sent.
    - Export typed `apiUrl` and `wsUrl` helpers used by all browser transports.
    - _Requirements: 1.1, 1.3, 1.4, 1.5_

  - [ ]* 1.2 Write the API URL property test in `frontend/src/api/origin.test.ts`
    - **Property 1: Validated API origin resolution**
    - Generate valid HTTPS origins and `/api/` paths, asserting exact-origin preservation, query encoding, and rejection of invalid origins or non-API paths.
    - Include the tag `Feature: vercel-auth-and-user-access, Property 1: Validated API origin resolution` and at least 100 cases.
    - **Validates: Requirements 1.1, 1.4, 1.5, 3.1**

  - [x] 1.3 Route every frontend HTTP request through the origin resolver
    - Update `frontend/src/api/client.ts` so `apiFetch` passes a resolved URL to `fetch` while retaining credentials, in-memory access tokens, refresh sharing, CSRF headers, safe error parsing, and abort behavior.
    - Update `frontend/src/api/auth.ts`, `courses.ts`, `practiceExam.ts`, `preferences.ts`, `voice.ts`, `programsApi.ts`, and any remaining API call sites to use the shared resolver instead of hidden relative-path exceptions.
    - Keep development requests relative and preserve existing public route names and API envelopes.
    - _Requirements: 1.1, 1.3, 1.5, 5.3_

  - [ ]* 1.4 Extend frontend client and call-site tests for absolute production URLs
    - Update `frontend/src/api/client.test.ts`, `auth.test.ts`, `courses.test.ts`, and related tests to verify absolute API requests in production configuration, relative requests in development, credential inclusion, one-refresh retry behavior, and no refresh-token persistence.
    - Add coverage for `courseFileUrl` and other resource URLs resolving against the same API origin.
    - _Requirements: 1.1, 1.3, 1.5, 2.4, 5.3_

  - [x] 1.5 Implement the configured WebSocket URL and first-message access-token flow
    - Update `frontend/src/api/courses.ts` and `frontend/src/runs/runEvents.ts` to resolve `/api/runs/{id}/events` through the backend WebSocket origin.
    - Update `frontend/src/runs/RunPage.tsx` or its current event consumer to send the short-lived access token as the first WebSocket message within the existing authentication timeout.
    - Keep refresh tokens, cookies, and access tokens out of the URL, query string, browser storage, analytics, and logs; use `wss://` for production and `ws://` only for development.
    - _Requirements: 1.2, 2.4, 6.3_

  - [ ]* 1.6 Write the WebSocket transport property and example tests
    - **Property 2: WebSocket origin and token separation**
    - Generate backend origins, run identifiers, and access tokens, asserting encoded `wss://`/development `ws://` selection and absence of token or cookie material from the URL.
    - Add a concrete first-message test that the token is sent after `open` and before application event handling.
    - Include the tag `Feature: vercel-auth-and-user-access, Property 2: WebSocket origin and token separation` and at least 100 property cases.
    - **Validates: Requirements 1.2, 2.4, 6.3**

  - [x] 1.7 Classify access-check transport failures in `frontend/src/auth/RequireAccess.tsx`
    - Build the query with `URLSearchParams` and call the shared API client with the encoded SPA route.
    - Distinguish documented denials, `503 service_unavailable` responses with request ids, other HTTP errors, network errors, and abort/unmount without exposing raw backend exception text.
    - Preserve safe redirects and keep access checks advisory to protected API authorization.
    - _Requirements: 3.1, 3.2, 3.5, 5.7, 7.3_

  - [ ]* 1.8 Test access-check classification and safe redirect behavior
    - Update `frontend/src/auth/RequireAccess.test.tsx` for encoded routes, documented denial redirects, page-handled denials, 503 retry messaging with request-id diagnostics, non-503 stable errors, network errors, and silent aborts.
    - Verify arbitrary backend `detail` text is not rendered as HTML.
    - _Requirements: 3.1, 3.2, 3.5, 5.7, 7.3_

  - [x] 1.9 Checkpoint: frontend transport and access-gate tests pass
    - Ensure all frontend type checks and targeted Vitest tests pass before continuing. Ask the user if implementation questions arise.

- [x] 2. Add Vercel frontend build and runtime configuration without creating a backend proxy
  - [x] 2.1 Add public frontend environment declarations and Vercel build configuration
    - Update `frontend/src/vite-env.d.ts` with only `VITE_API_BASE_URL`, optional `VITE_API_WS_URL`, and existing non-secret feature flags.
    - Add the repository's Vercel frontend configuration (`vercel.json` at the configured project root) to build `frontend` and serve `frontend/dist` without rewrites that pretend Vercel hosts FastAPI, Celery, Redis, or WebSockets.
    - Add a non-secret `frontend/.env.production.example` documenting origin shape only; do not add backend credentials, Supabase service-role keys, database passwords, SMTP credentials, or bootstrap passwords.
    - _Requirements: 6.1, 6.2, 6.3, 6.5, 6.7_

  - [x] 2.2 Add production build validation and CI wiring
    - Extend the Vite build validation so production builds fail for a missing, malformed, non-HTTPS, path-bearing, wildcard, user-info-bearing, or mismatched API/WebSocket origin.
    - Add a CI command or script that runs the frontend type check, build, built-bundle secret scan, and existing built-origin checks without requiring deployment credentials.
    - Keep `LUIM_API_PROXY_TARGET` loopback-only and development-only in `frontend/vite.config.ts`.
    - _Requirements: 1.3, 1.4, 6.3, 6.5, 6.7_

  - [ ]* 2.3 Test Vercel configuration, build validation, and bundle safety
    - Add tests for `vercel.json`, public environment declarations, invalid-origin build failures, development proxy loopback enforcement, and the absence of server secrets or credential-like values in `frontend/dist`.
    - Reuse or extend `scripts/check-built-origins.mjs` only for built-asset checks; do not weaken its existing external-resource protections.
    - **Property 12: Production configuration does not expose secrets or invent origins**
    - Include the tag `Feature: vercel-auth-and-user-access, Property 12: Production configuration does not expose secrets or invent origins` for generated configuration inputs where applicable.
    - **Validates: Requirements 6.1, 6.2, 6.5, 6.7**

  - [x] 2.4 Checkpoint: frontend production build is locally reproducible
    - Ensure the production build, type check, configuration tests, and bundle checks pass with placeholder-free non-secret test origins only. Do not claim deployment readiness from this checkpoint.

- [x] 3. Enforce exact-origin CORS, cookie, CSRF, WebSocket, and access-check behavior in FastAPI
  - [x] 3.1 Configure the two confirmed Vercel origins through the backend configuration contract
    - Update the production configuration path used by `luim/config/schema.py`, `luim/config/loader.py`, `config/profiles/prod.yaml`, and `.env.production.example` so origins are normalized without trailing slashes and are supplied as exact values: `https://ddi-agent-ai.vercel.app` and `https://ddi-agent-ai-git-main-skondey.vercel.app`.
    - Keep `app.public_base_url` separate from `security.cors_origins`; do not invent the canonical frontend choice.
    - Validate cookie SameSite mode as Strict by default and require an explicit operator setting before permitting `SameSite=None`.
    - _Requirements: 2.1, 2.2, 2.5, 2.6, 6.1, 6.2, 6.7_

  - [ ]* 3.2 Write the exact credentialed-origin property test in `tests/security/test_cors_property.py`
    - **Property 3: Exact credentialed-origin matching**
    - Generate configured origin sets and request origins, asserting exact scheme/host/effective-port matches only, with no wildcard, suffix, scheme-changing, wrong-port, malformed, or `null` credentialed allow header.
    - Include the tag `Feature: vercel-auth-and-user-access, Property 3: Exact credentialed-origin matching` and at least 100 cases.
    - **Validates: Requirements 2.1, 2.5**

  - [x] 3.3 Preserve and explicitly validate cookie and CSRF policy in `luim/security/csrf.py`, `luim/security/origins.py`, and auth cookie helpers
    - Keep `__Host-ddi_rt` host-only, Secure, HttpOnly, SameSite-Strict, and Path `/` in the default topology.
    - Keep `__Host-ddi_csrf` host-only, Secure, JavaScript-readable, SameSite-Strict, and Path `/`.
    - Require the session-bound CSRF header/cookie pair or exact configured Origin/Referer fallback before state-changing cookie-authenticated handlers run; never silently weaken Strict cookies for Vercel URLs.
    - _Requirements: 2.2, 2.3, 2.6_

  - [ ]* 3.4 Write the session-bound CSRF property test in `tests/security/test_csrf_property.py`
    - **Property 4: Session-bound CSRF enforcement**
    - Generate valid and invalid state-changing requests, asserting only the matching session-bound token or valid exact-origin fallback reaches the handler and all missing, forged, duplicated, mismatched, and unallowlisted cases return 403 before mutation.
    - Include the tag `Feature: vercel-auth-and-user-access, Property 4: Session-bound CSRF enforcement` and at least 100 cases.
    - **Validates: Requirements 2.3, 2.6**

  - [x] 3.5 Enforce backend WebSocket Origin validation and first-message authentication in `luim/api/routers/runs.py`
    - Validate the request Origin against the same exact frontend allowlist before accepting the socket.
    - Require the short-lived access token as the first message, apply existing `RUN_VIEW` and owner/Admin filtering, and reject refresh-token or query-token transport.
    - Preserve non-sensitive close behavior and request correlation without logging token, cookie, or raw secret values.
    - _Requirements: 2.4, 2.5, 5.5, 7.2_

  - [ ]* 3.6 Add backend WebSocket integration tests
    - Test allowed and wrong origins, first-message access-token authentication, owner/Admin event filtering, reconnect behavior, and absence of refresh tokens in URLs, messages, and captured logs.
    - Use an isolated test app and fake session/store; do not call external Redis, SMTP, Supabase, or a deployed provider.
    - _Requirements: 2.4, 2.5, 5.5, 7.2_

  - [x] 3.7 Harden `/api/access/check` failure diagnostics and route normalization
    - Update `luim/api/routers/access.py` and the existing request/error correlation wiring to return safe `503 service_unavailable` responses with an opaque `request_id`, generic message, and `Cache-Control: no-store` when catalogue/runtime dependencies fail.
    - Reject absolute URLs, authority prefixes, traversal-like segments, malformed routes, empty interior segments, and unknown route patterns fail-closed without exposing protected data.
    - Preserve stable allow/deny bodies and keep direct endpoint authorization authoritative.
    - _Requirements: 3.2, 3.3, 3.4, 3.5, 7.3_

  - [ ]* 3.8 Write route normalization and default-denial property tests
    - **Property 5: Route normalization and default denial**
    - Generate malformed and valid known SPA routes, asserting malformed or unknown routes never grant access and valid routes resolve to their declared policy.
    - Include the tag `Feature: vercel-auth-and-user-access, Property 5: Route normalization and default denial` and at least 100 cases.
    - **Validates: Requirements 3.2, 3.4, 3.5**

  - [ ]* 3.9 Write the safe access-check failure property test
    - **Property 6: Safe access-check failure contract**
    - Generate dependency exceptions, asserting only the stable 503 code, generic message, and opaque request id are returned, with no exception text, credentials, protected data, or authorization grant.
    - Include the tag `Feature: vercel-auth-and-user-access, Property 6: Safe access-check failure contract` and at least 100 cases.
    - **Validates: Requirements 3.3, 3.5, 7.3**

  - [x] 3.10 Checkpoint: backend origin, CSRF, WebSocket, and access-check tests pass
    - Ensure targeted pytest suites cover middleware, route policy, diagnostics, and WebSocket behavior before deployment artifacts are added.

- [x] 4. Prepare public auth readiness, first-admin bootstrap, and verified-user course authorization
  - [x] 4.1 Make signup, verification, sign-in, refresh, sign-out, and reset readiness explicit
    - Update `luim/api/routers/auth.py`, `luim/accounts/service.py`, `luim/accounts/mailer.py`, and configuration validation so public routes retain uniform enumeration-safe responses, stable invalid-link errors, rate limits, password policy, access-token-in-memory/refresh-cookie separation, and explicit SMTP readiness.
    - Make strict production readiness fail with a safe configuration error when SMTP host, port, sender, or required credentials are absent, unless the operator has explicitly approved and documented a local/no-mail verification plan.
    - Do not place SMTP credentials or tokens in frontend variables, logs, URLs, or response bodies.
    - _Requirements: 5.2, 5.3, 5.6, 6.4, 6.5, 7.1_

  - [ ]* 4.2 Add public authentication property tests
    - **Property 8: Public signup cannot elevate a role**
    - Generate registration bodies with absent, learner, author, admin, and unknown role fields, asserting successful signup creates only a student/Learner account.
    - **Property 9: Uniform public auth responses**
    - Generate existing/non-existing normalized addresses and invalid/expired verification/reset tokens, asserting uniform accepted responses and one stable link-invalid outcome.
    - Include both design property tags and at least 100 cases per property.
    - **Validates: Requirements 4.4, 5.1, 5.2**

  - [ ]* 4.3 Add auth-flow integration tests in `tests/accounts/test_auth_flows.py` and `tests/api/test_auth_routes.py`
    - Cover signup, verification, resend, login, MFA challenge/enrollment state, refresh rotation, sign-out, reset request/completion, public SPA routes, rate limits, uniform responses, cookie attributes, and SMTP-not-ready diagnostics.
    - Use a fake mailer and isolated stores; do not require production SMTP or deployment credentials.
    - _Requirements: 5.1, 5.2, 5.3, 5.6, 7.1_

  - [x] 4.4 Permit every verified user to create customized courses through server-side policy
    - Update `luim/api/routers/courses.py`, `luim/api/routers/programs.py`, `luim/access/decide.py`, and the applicable course policy/configuration so verified eligible students, lecturers, and admins can create customized courses.
    - Keep verification, account-state, policy, and entitlement checks authoritative; derive owner identity from the authenticated subject and reject or ignore browser-supplied role/owner fields.
    - Preserve existing Admin safeguards and do not grant access merely because the frontend access check succeeds.
    - _Requirements: 4.4, 5.4, 5.5, 5.7_

  - [ ]* 4.5 Write the course-policy property test
    - **Property 10: Policy-gated customized-course creation**
    - Generate authenticated subjects, verification/account states, configured course policies, and conflicting browser role/owner fields, asserting every verified eligible user may proceed while anonymous, unverified, or otherwise unauthorized subjects remain denied.
    - Include the tag `Feature: vercel-auth-and-user-access, Property 10: Policy-gated customized-course creation` and at least 100 cases.
    - **Validates: Requirements 4.4, 5.4, 5.5, 5.7**

  - [ ]* 4.6 Write the authenticated ownership property test
    - **Property 11: Authenticated ownership invariant**
    - Generate accepted course-generation requests with absent, conflicting, and arbitrary client ownership fields, asserting queued ownership always equals the authenticated subject id.
    - Include the tag `Feature: vercel-auth-and-user-access, Property 11: Authenticated ownership invariant` and at least 100 cases.
    - **Validates: Requirements 5.5**

  - [ ]* 4.7 Add customized-course authorization integration examples
    - Test unverified Learner denial, verified Learner acceptance, verified Author acceptance, verified Admin acceptance, anonymous denial, client-role rejection, client-owner rejection, and ownership of queued runs.
    - Test direct API enforcement independently from `/api/access/check` rendering behavior.
    - _Requirements: 4.4, 5.4, 5.5, 5.7, 7.1_

  - [x] 4.8 Add first-admin bootstrap documentation and non-secret automation
    - Reuse `luim/accounts/bootstrap.py` and the existing CLI; add a safe wrapper under `scripts/` only if needed to require an operator-supplied email and invoke `luim admin bootstrap` without accepting a password argument.
    - Update `DEPLOYMENT_GUIDE.md` and add `docs/deployment/first-admin.md` documenting `kondey@desertdiamondinc.com`, interactive password entry, transactional uniqueness, audit verification, MFA enrollment, one-time startup configuration removal, and secret-manager handling.
    - Do not hardcode a password, generate credentials into source, print secrets, or place bootstrap values in `VITE_*` configuration.
    - _Requirements: 4.1, 4.2, 4.5, 4.6, 6.5, 6.6_

  - [ ]* 4.9 Write the bootstrap uniqueness and atomicity property test
    - **Property 7: Bootstrap uniqueness and atomicity**
    - Generate concurrent valid first-admin attempts and audit failures against isolated stores, asserting at most one active Admin/audit pair and rollback on failed audit write.
    - Include the tag `Feature: vercel-auth-and-user-access, Property 7: Bootstrap uniqueness and atomicity` and at least 100 generated schedules or cases where practical.
    - **Validates: Requirements 4.1, 4.2, 4.6, 6.6**

  - [ ]* 4.10 Extend `tests/accounts/test_bootstrap.py` for the confirmed first-admin procedure
    - Verify the email is operator input, the password is never logged or accepted on the command line, MFA is required after bootstrap, startup values are removed before the next restart, and refusal codes remain stable.
    - _Requirements: 4.1, 4.2, 4.5, 4.6_

  - [x] 4.11 Checkpoint: auth, bootstrap, policy, and ownership tests pass
    - Ensure local isolated tests pass and record unresolved SMTP/provider credential requirements as blocked rather than treating them as local failures.

- [x] 5. Create provider-neutral one-host deployment artifacts
  - [x] 5.1 Create an external-services host stack artifact
    - Add `docker-compose.provider-neutral.yml` (or the repository-approved equivalent) for one host running frontend, FastAPI API, Celery worker, exactly one Celery beat, and HTTPS ingress.
    - Use externally supplied `DATABASE_URL` for Supabase PostgreSQL, `REDIS_URL` for managed Redis, and the configured durable object-storage adapter; do not start local Postgres or Redis in this stack.
    - Keep API/worker/beat internal except through intended HTTPS ingress, preserve WebSocket upgrades, add health/readiness checks, and prevent ephemeral container storage from being treated as durable application storage.
    - _Requirements: 6.3, 6.4, 6.8_

  - [x] 5.2 Add the provider-neutral deployment contract and adapter template
    - Add `docs/deployment/provider-neutral.md` and a provider adapter template under `docs/deployment/providers/` covering service definitions, private networking, secret injection/rotation, Supabase connection mode, `pgvector`, Redis, object storage, WSS routing, one active beat, health/readiness, backups, logs, and rollback.
    - Record Vercel as frontend-transition hosting only; document why Vercel-only, shared hosting, and ordinary cPanel plans cannot serve this workload.
    - Define operator-input placeholders without inventing provider, plan, region, URLs, SMTP, Redis, storage, or Supabase values.
    - _Requirements: 6.3, 6.7, 6.8, 6.9_

  - [x] 5.3 Add static deployment-artifact validation tests
    - Add tests under `tests/deployment/` that parse the provider-neutral compose/config artifacts and assert the frontend/API/worker/beat units exist, beat is singular, backend ports are not publicly exposed, external DB/Redis/storage settings are used, no committed secret values exist, and WebSocket/health routes are represented.
    - _Requirements: 6.3, 6.4, 6.5, 6.8_

  - [x] 5.4 Wire production readiness for required external dependencies
    - Update `luim/api/main.py` and readiness wiring so `/health` remains liveness-only and `/ready` validates strict production configuration, Supabase/PostgreSQL connectivity, `pgvector` readiness, authenticated Redis connectivity, catalogue/legal/plan inputs, SMTP readiness where required, and worker health where required.
    - Return safe readiness failures without credentials, connection strings, stack traces, database contents, or secret configuration.
    - _Requirements: 3.3, 6.4, 6.7, 6.8, 7.3_

  - [ ]* 5.5 Add readiness and configuration tests
    - Test healthy and failed dependency probes using mocks and isolated test stores, including missing catalogue inputs, SMTP-not-ready state, database/Redis failures, worker failure, safe response bodies, and no secret leakage.
    - _Requirements: 6.4, 6.5, 6.7, 6.8, 7.3_

  - [x] 5.6 Checkpoint: provider-neutral artifacts validate without deployment credentials
    - Ensure static artifact checks and mocked readiness tests pass. Leave real provider provisioning and credential checks blocked/manual.

- [ ] 6. Add Supabase connection, `pgvector`, migration, backup, and rollback automation
  - [x] 6.1 Create a server-side Supabase verification utility
    - Add a script under `scripts/` that reads server-side configuration without printing secrets, validates the Supabase PostgreSQL URL/connection mode, checks PostgreSQL compatibility and `pgvector` availability, verifies connection limits needed by SQLAlchemy, and reports safe actionable failures.
    - Support a dry-run/configuration mode for CI and a live check mode for an operator-provided deployment environment.
    - _Requirements: 6.4, 6.8, 6.9_

  - [ ]* 6.2 Test Supabase verification with mocked connections
    - Cover valid configuration, malformed/placeholder URLs, missing `pgvector`, incompatible extension/version, refused connections, and secret-safe output without contacting Supabase from local property tests.
    - _Requirements: 6.5, 6.8_

  - [x] 6.3 Create ordered migration and backup guards for the external database
    - Add a script or command wrapper under `scripts/` that requires a completed database/object-storage backup marker or operator confirmation before running `alembic upgrade 0010`, `luim security migrate-pii`, and `alembic upgrade head` in order.
    - Add rollback guidance that restores a compatible application image/configuration and never blindly downgrades an incompatible database migration; preserve encryption keys outside backups.
    - _Requirements: 6.4, 6.6, 7.4_

  - [ ]* 6.4 Test migration ordering and backup guards without a live deployment
    - Use mocked commands or an isolated migration database to verify ordering, refusal when the backup prerequisite is absent, safe output, and no secret interpolation into logs.
    - _Requirements: 6.4, 6.6, 7.4_

  - [~] 6.5 [BLOCKED/MANUAL] Provision and validate operator-owned Supabase, Redis, and object-storage resources
    - Supply the Supabase project, server-side connection/pooler mode, PostgreSQL version, enabled `pgvector`, connection limits, backup/restore procedure, managed Redis endpoint/authentication, durable object-storage adapter, retention, and backup/restore evidence.
    - This task requires provider accounts and deployment credentials and cannot be completed from the repository alone.
    - _Requirements: 6.4, 6.7, 6.8, 6.9, 7.4_

  - [x] 6.6 Checkpoint: migration and rollback automation is ready for operator execution
    - Ensure local script tests pass and confirm no production migration is run until task 6.5 inputs and backup evidence are supplied.

- [ ] 7. Complete deployed end-to-end verification and final deployment checklist
  - [~] 7.1 Add the deployed browser verification suite in `frontend/e2e/auth-access.spec.ts`
    - Cover public signup, verification-pending, verification, sign-in, refresh, sign-out, reset request/completion, protected access checks, controlled 503 diagnostics, customized-course permission outcomes for verified roles, wrong-origin CORS, forged CSRF, WebSocket authentication, and token-exposure negatives.
    - Read base URL, API origin, test accounts, and mail-verification hooks from external test configuration; never commit credentials or use production customer accounts.
    - _Requirements: 3.1, 3.2, 3.3, 5.1, 5.2, 5.3, 5.4, 5.7, 7.1, 7.2, 7.3_

  - [ ]* 7.2 Add local contract tests for the end-to-end verification harness
    - Validate required environment-variable names, test-account isolation, route coverage metadata, secret redaction, and that the suite refuses to run against an unspecified or production customer environment.
    - _Requirements: 6.5, 7.1, 7.2_

  - [x] 7.3 Add the final deployment checklist and evidence template
    - Add `docs/deployment/vercel-auth-user-access-checklist.md` covering operator inputs, canonical frontend/backend/WSS origins, the two confirmed Vercel CORS origins, cookie topology, SMTP, Supabase/`pgvector`, Redis, object storage, strict config/readiness, backup/rollback, first-admin/MFA, migration order, secret scans, health/readiness, CORS/CSRF, access checks, customized-course permissions, WebSocket behavior, and evidence links.
    - Mark unresolved values and credential-dependent checks as `BLOCKED/MANUAL`; do not use placeholder values as completed evidence.
    - _Requirements: 6.1, 6.2, 6.4, 6.5, 6.6, 6.7, 6.8, 6.9, 7.1, 7.2, 7.3, 7.4_

  - [~] 7.4 [BLOCKED/MANUAL] Execute the deployed auth, access, security, migration, and rollback verification matrix
    - Run the Playwright suite and operator checks only after deployment credentials, SMTP/test-mail access, Supabase, Redis, durable storage, DNS/TLS, and backup evidence are available.
    - Record results for signup, verification, sign-in, refresh, sign-out, reset, access-check 200/503 behavior, all verified-user course-creation roles, wrong-origin CORS, forged CSRF, WSS first-message auth, token non-exposure, first-admin uniqueness/MFA, migration/backup, and rollback readiness.
    - This task is not locally executable and must remain blocked until operator inputs are supplied.
    - _Requirements: 6.4, 6.6, 6.7, 6.8, 6.9, 7.1, 7.2, 7.3, 7.4_

  - [~] 7.5 Final checkpoint: deployment evidence is complete and safe to approve
    - Ensure all local tests and static checks pass, all blocked/manual items have explicit owners and evidence, no secrets are committed or exposed, and the final checklist identifies any remaining deployment limitation.

## Notes

- Tasks marked with `*` are optional test sub-tasks in the repository task format; they are included for every code or artifact change and should be completed for full coverage.
- The implementation must not add a Vercel backend proxy or imply that Vercel-only hosting can run FastAPI, Celery worker/beat, Redis-backed sessions, WebSockets, or durable file workflows.
- The confirmed transition frontend origins are `https://ddi-agent-ai.vercel.app` and `https://ddi-agent-ai-git-main-skondey.vercel.app`. Configuration entries must omit trailing slashes. The canonical `app.public_base_url`, backend origin, WSS origin, provider, plan, SMTP settings, Supabase project, Redis, object storage, and auth/storage migration choice remain operator inputs.
- `kondey@desertdiamondinc.com` is the confirmed first-admin email. The password must be entered interactively or through a one-time server-side secret and must never be committed, logged, passed in a URL, or exposed through `VITE_*` variables.
- No local test may call production SMTP, Supabase, Redis, object storage, Vercel, Caddy, or another external provider. Use mocks, isolated stores, local databases, and staging-only Playwright execution.
- The provider-neutral stack must run frontend, API, worker, and exactly one beat process while using Supabase PostgreSQL/`pgvector`, managed Redis, and durable object storage as external dependencies. Do not add local Postgres or Redis to that artifact.
- Every property test must use its design property number/title tag and at least 100 generated cases. The twelve design properties are consolidated as written in `design.md`; do not add redundant properties for narrower variants.
- Test commands are single-run commands, not watch commands. Suggested local commands are `npm --prefix frontend run typecheck`, `npm --prefix frontend test -- --run`, and the repository's targeted `pytest` commands. Deployed/manual tasks require operator execution and credentials.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1", "2.1", "3.1", "4.1", "4.4", "5.1", "5.2", "6.1", "6.3", "7.3"] },
    { "id": 1, "tasks": ["1.2", "3.2", "4.2", "5.3", "6.2", "7.2"] },
    { "id": 2, "tasks": ["1.3", "1.5", "2.2", "3.3", "3.5", "3.7", "4.8", "5.4", "6.4"] },
    { "id": 3, "tasks": ["1.4", "1.6", "1.7", "2.3", "3.4", "3.6", "3.8", "3.9", "4.3", "4.5", "4.6", "4.7", "4.9", "4.10", "5.5"] },
    { "id": 4, "tasks": ["1.8", "1.9", "2.4", "3.10", "4.11", "5.6", "6.5", "6.6"] },
    { "id": 5, "tasks": ["7.1"] },
    { "id": 6, "tasks": ["7.4"] },
    { "id": 7, "tasks": ["7.5"] }
  ]
}
```
