                                                                                                                                                                                                                                                                                                                                                                                                                                        
                                                
## Overview

Implementation is in Python (FastAPI, SQLAlchemy, Alembic, Celery, pytest + Hypothesis) for the backend and TypeScript (React, Vite, vitest + fast-check) for the frontend, matching the design. Foundations come first: configuration, migrations, security primitives and the pure Access_Gate decision function. Accounts, billing, catalogue/metering, admin, privacy and the Assistant backend build on them. Pacing and visual-rich lecture work follows, then the frontend, CI checks, deployment configuration and docs.

Sub-agents only edit files. Where a command must be run (migrations, `pip-compile`, `npm install`, `ddi-ai security migrate-pii`, test runs), the task says so and the user runs it.

## Tasks

- [x] 1. Configuration schema and production secret check
  - [x] 1.1 Add pacing, visuals and demo configuration sections
    - In `ddi_ai/config/schema.py` add `PacingSection` (`profile: Literal["standard","slow"] = "slow"`, `overrides` with range-bounded fields per the design `ResolvedPace` table) and `VisualsSection` (`max_sentences_per_beat` 1..5 default 3, `max_static_interval_s` 2..20 default 6, `caption_safe_area_pct` 10..25 default 15, `reduced_motion` default false, `max_revise_attempts` int 0..5 default 2)
    - Change `video.demo_ratio_target` default to 0.7 (range 0.0..0.95) and add `video.demo_step_timeout_s` (5..600, default 60)
    - Validator rejecting any `video.demo.*` hold duration greater than `max_static_interval_s`; every error message names the setting and its permitted range
    - Mirror the defaults in `config/base.yaml`
    - _Requirements: 1.1, 1.2, 1.8, 2.1, 2.6, 29.1, 29.5, 29.11, 30.1, 30.6, 30.11, 31.15, 31.16, 32.5, 32.14_

  - [x] 1.2 Add platform configuration sections and new secrets
    - In `ddi_ai/config/schema.py` add `auth`, `access`, `email`, `billing`, `assistant`, `retention`, `legal`, `analytics`, `alerts` and `security` sections exactly as in the design "Configuration schema additions" block, with bounds (e.g. `lockout_threshold` 3..20, `mail_rate_limit_per_hour` 1..20, `signed_url_ttl_minutes` 1..60, `webhook_tolerance_s` 60..600, `max_message_chars` 100..10000, retention values whole hours 1..87600, cap values 0.00..100000.00)
    - Values marked OPERATOR (SMTP, `usd_per_credit`, monthly caps, plans, legal documents, CORS origins, support email, financial retention, KB content) have no default; the production profile refuses to start when they are missing and names the setting
    - Extend `SecretsSection` with `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `LUIM_DATA_KEK`, `LUIM_INDEX_KEY`, optional `BOOTSTRAP_ADMIN_PASSWORD`, optional `ASSISTANT_EVAL_API_KEY`
    - Add `config/base.yaml` entries, dev stubs in `config/profiles/dev.yaml` (create if absent; `fake` Stripe client, local SMTP), and placeholders in `.env.example` and `.env.production.example`
    - _Requirements: 6.5, 7.6, 8.1, 9.1, 11.6, 11.10, 16.4, 17.6, 17.7, 22.1, 23.1, 26.5, 27.1, 27.2_

  - [x]* 1.3 Write property test for configuration range validation
    - **Property 1: Configuration range validation**
    - **Validates: Requirements 1.2, 1.8, 2.6, 22.1, 29.11, 30.11, 32.14**
    - File: `tests/config/test_config_ranges_property.py`

  - [x] 1.4 Implement production secret check
    - Create package `ddi_ai/security/__init__.py` and `ddi_ai/security/secrets_check.py`
    - Detect missing, empty, placeholder (parsed from `.env*.example`) and too-short (<32 chars for JWT key, DB password, KEK, index key, signing key) secrets; exit non-zero naming each setting and reason without printing values
    - Expose `check_production_secrets(settings) -> list[SecretProblem]` and `enforce_or_exit()`; wiring into startup happens in 7.17
    - _Requirements: 16.4, 16.5, 22.1_

  - [x]* 1.5 Write property test for production secret check
    - **Property 58: Production secret check**
    - **Validates: Requirements 16.5**
    - File: `tests/security/test_secrets_check_property.py`

- [x] 2. Database tables and Alembic migrations 0005–0011
  - [x] 2.1 Accounts and sessions tables (migration 0005) and role migration
    - Create `ddi_ai/accounts/__init__.py` and pure `ddi_ai/accounts/role_migration.py` (`migrate_roles(rows) -> (rows, orphaned_ids)`: keeps `student`/`lecturer`/`admin`, sets unknown roles to `None`, idempotent)
    - In `ddi_ai/db/tables.py` add the new `users` columns and tables `auth_sessions`, `refresh_tokens`, `auth_tokens`, `mfa_recovery_codes`, `legal_acceptances`, `user_preferences`, `jwt_keys`, `encryption_keys`; every PII column declares `info={"pii": <category>}`, `users.role` becomes nullable
    - Add `migrations/versions/20261201_0005_accounts_sessions.py` (down_revision = 0004) using `migrate_roles` and printing orphaned ids; keep `users.email` until 0011
    - User runs `alembic upgrade head` after the 0005–0010 files exist
    - _Requirements: 4.3, 5.4, 12.1, 12.6, 12.7, 15.1, 16.6, 18.1_

  - [x]* 2.2 Write property test for role migration idempotence
    - **Property 54: Role migration idempotence**
    - **Validates: Requirements 12.6, 12.7**
    - File: `tests/accounts/test_role_migration_property.py`

  - [x] 2.3 Audit log tables and trigger (migration 0006)
    - Add `audit_log`, `audit_head` (seeded with genesis `sha256("ddi-ai-audit-genesis")`, seq 0), `audit_anchor` to `ddi_ai/db/tables.py`
    - `migrations/versions/20261201_0006_audit_log.py`: no-UPDATE/DELETE trigger unless `ddi.audit_purge = on`, and `audit_purge(before)` SECURITY DEFINER function that moves the anchor
    - _Requirements: 20.1, 20.2, 20.7, 22.3_

  - [x] 2.4 Billing tables (migration 0007)
    - Add `purchases`, `subscriptions`, `entitlements`, `credit_accounts`, `credit_ledger` (append-only trigger, `amount <> 0`), `webhook_events`, `billing_review`, `course_listings`, `program_runs_billing`, `cost_usage` to `ddi_ai/db/tables.py` per the design
    - `migrations/versions/20261201_0007_billing.py`
    - _Requirements: 8.5, 9.2, 9.10, 10.1, 11.2, 11.9, 13.1_

  - [x] 2.5 Privacy and assistant/ops tables (migrations 0008, 0009)
    - Add `privacy_requests`, `deletion_steps`, `pseudonym_financial`, `assistant_conversations`, `assistant_messages`, `support_requests`, `admin_alerts`, `cap_changes` to `ddi_ai/db/tables.py`
    - `migrations/versions/20261201_0008_privacy.py` and `migrations/versions/20261201_0009_assistant_ops.py`
    - _Requirements: 21.1, 21.2, 21.5, 23.1, 27.4, 27.6, 27.8, 28.12_

  - [x] 2.6 Voice embedding ciphertext column (migration 0010)
    - Add `voice_profiles.embedding_ct BYTEA` in `ddi_ai/db/tables.py`; `migrations/versions/20261201_0010_voice_encryption.py` adds the column and drops `embedding` only when all rows have `embedding_ct` (data filled by 3.9)
    - _Requirements: 16.3_

  - [x] 2.7 Drop plaintext email (migration 0011)
    - `migrations/versions/20261201_0011_drop_plain_email.py`: refuses to run while any `users` row has `email_ct IS NULL`, then drops `users.email`
    - Note in the file docstring: the user must run `ddi-ai security migrate-pii` (task 3.9) and verify before `alembic upgrade` past 0010
    - _Requirements: 16.2, 16.3_

  - [x]* 2.8 Write migration integration tests
    - `tests/integration/test_migrations.py`: upgrade/downgrade 0005–0011 on Postgres, role migration on real rows, audit trigger blocks UPDATE/DELETE; marked `integration` (user runs with the docker-compose test profile)
    - _Requirements: 12.6, 12.7, 20.2, 20.7_

- [x] 3. Security primitives
  - [x] 3.1 Envelope encryption and blind index
    - `ddi_ai/security/crypto.py`: `Envelope(kek)` with per-category data keys wrapped by the KEK, AES-256-GCM, 96-bit random nonce, AAD `table.column.row_id`; `encrypt/decrypt` raise `DecryptionError` without returning data; `blind_index(email)` = HMAC-SHA256(`LUIM_INDEX_KEY`, trimmed casefolded email)
    - _Requirements: 13.3, 16.3, 16.9_

  - [x]* 3.2 Write property test for envelope encryption
    - **Property 57: Envelope encryption round trip**
    - **Validates: Requirements 16.3, 16.9**
    - File: `tests/security/test_crypto_property.py`

  - [x] 3.3 Log_Redactor
    - `ddi_ai/security/redactor.py`: pure `redact(record)` over structured fields and free text (email masking, secret/token/MFA/recovery/cookie/authorization/API-key values, 13–19 digit card-like numbers, phone numbers 7–15 digits, IPs in application logs); `RedactingFilter` for stdlib logging; on internal failure emit only the replacement record (level, UTC timestamp, component, "redaction failed")
    - Also mask `token=` query values
    - _Requirements: 6.2, 15.7, 20.3, 20.6, 20.9, 27.5_

  - [x]* 3.4 Write property test for log redaction
    - **Property 67: Log redaction**
    - **Validates: Requirements 15.7, 20.3, 20.6, 27.5**
    - File: `tests/security/test_redactor_property.py`

  - [x] 3.5 Audit_Log hash chain
    - `ddi_ai/security/audit.py`: `AuditLog.append(session, entry)` in the caller's transaction (locks `audit_head FOR UPDATE`, `hash = sha256(prev_hash ‖ canonical_json(entry))`), `verify()` reporting count or first failing seq with reason, `purge(before)` via `audit_purge()`; anonymous actor marker; ms timestamps
    - Provide an `InMemoryAuditStore` with the same semantics for tests
    - _Requirements: 20.1, 20.2, 20.4, 20.5, 20.7, 20.8, 22.3_

  - [x]* 3.6 Write property test for audit hash chain
    - **Property 66: Audit hash chain**
    - **Validates: Requirements 20.2, 20.5, 22.3**
    - File: `tests/security/test_audit_chain_property.py`

  - [x] 3.7 Shared rate limiter
    - `ddi_ai/security/ratelimit.py`: `RedisRateLimiter.hit(key, limit, window) -> retry_after | None` using an atomic sorted-set Lua script; `InMemoryRateLimiter` with injectable clock and identical semantics; calendar-day variant for daily limits
    - Replacing the old `SlidingWindowRateLimiter` call sites happens in 7.16/7.17
    - _Requirements: 5.9, 6.5, 6.6, 17.7, 27.1_

  - [x]* 3.8 Write property test for rate limiter
    - **Property 34: Rate limiter bound**
    - **Validates: Requirements 5.9, 6.5, 17.7, 27.1**
    - File: `tests/security/test_ratelimit_property.py`

  - [x] 3.9 `ddi-ai security migrate-pii` command
    - `ddi_ai/security/migrate_pii.py` + command registration in `ddi_ai/cli/main.py`: fills `email_ct`/`email_hmac`, `display_name_ct`, encrypts existing voice files to `*.enc` and embeddings to `embedding_ct`; resumable and idempotent; prints counts only
    - User runs the command after migrations 0005–0010, then verifies before applying 0011
    - _Requirements: 16.2, 16.3_

  - [x] 3.10 Encrypt voice recordings and embeddings in the Voice_Engine
    - Update `ddi_ai/voice_engine/upload.py`, `ddi_ai/api/routers/voice.py` and the voice-profile persistence code to write `*.enc` files and `embedding_ct`, compute similarity in-app after decryption, and on missing key or decrypt failure refuse with `voice_data_unavailable`, leave stored data unchanged and write an audit entry
    - _Requirements: 16.3, 16.9_

- [x] 4. Web security controls
  - [x] 4.1 Security headers middleware
    - `ddi_ai/security/headers.py`: ASGI middleware adding the design CSP, `nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy: microphone=(self), camera=(), geolocation=()` and HSTS on every response, including errors, redirects and static assets
    - _Requirements: 16.1, 19.1_

  - [x]* 4.2 Write property test for security headers
    - **Property 59: Security headers on every response**
    - **Validates: Requirements 19.1**
    - File: `tests/security/test_headers_property.py`

  - [x] 4.3 CORS exact matching and CSRF
    - `ddi_ai/security/origins.py`: exact scheme/host/port allowlist matching; CORS middleware that never combines a wildcard with credentials
    - `ddi_ai/security/csrf.py`: `__Host-ddi_csrf` double-submit token bound to HMAC(sid), `X-CSRF-Token` header check, Origin (else Referer) allowlist fallback, webhook route exemption, rejection with 403 `csrf_failed` and no state change
    - _Requirements: 19.2, 19.3, 22.4_

  - [x]* 4.4 Write property test for CORS matching
    - **Property 60: CORS exact matching**
    - **Validates: Requirements 19.2**
    - File: `tests/security/test_cors_property.py`

  - [x]* 4.5 Write property test for CSRF enforcement
    - **Property 61: CSRF enforcement**
    - **Validates: Requirements 19.3**
    - File: `tests/security/test_csrf_property.py`

  - [x] 4.6 Strict request validation and sanitised errors
    - `ddi_ai/security/validation.py`: `StrictModel` base (`extra="forbid"`), bounded string/number/array field helpers, body-size middleware (default 1 MB, upload routes exempt), `SORT_ALLOWLIST` helper
    - `ddi_ai/security/errors.py`: single exception handler producing `{error, message, fields?, plan?, retry_after_s?}` with 422 for schema errors, passed through the redactor, never including tracebacks, paths, SQL or secrets
    - _Requirements: 15.5, 19.4, 19.5, 19.7_

  - [x]* 4.7 Write property test for sanitised error responses
    - **Property 64: Sanitised error responses**
    - **Validates: Requirements 19.7**
    - File: `tests/security/test_error_sanitising_property.py`

  - [x]* 4.8 Write property test for injection literals
    - **Property 62: Injection strings are literals**
    - **Validates: Requirements 19.5**
    - File: `tests/security/test_injection_literals_property.py` (SQLite in-memory via SQLAlchemy bound parameters, plus allowlist rejection)

  - [x] 4.9 Content-sniffed uploads
    - `ddi_ai/security/uploads.py`: sniff with `filetype` (pin the version in requirements; user runs `pip-compile`), allowed types per upload kind (voice formats from parent Req 7.1), size limit (default 200 MB), random server name under `storage/private/`, no partial file retained on rejection, error says type or size
    - _Requirements: 19.6, 19.8_

  - [x]* 4.10 Write property test for upload decisions
    - **Property 63: Uploads decided by content**
    - **Validates: Requirements 19.6, 19.8**
    - File: `tests/security/test_uploads_property.py`

  - [x] 4.11 Egress and storage-location registries
    - `ddi_ai/security/egress.py` (outbound clients → PII categories sent) and `ddi_ai/security/locations.py` (log sinks, file stores, backups → PII categories) used by the PII inventory checker (25.3)
    - _Requirements: 15.1, 15.2_

- [x] 5. Checkpoint - Foundations
  - Ensure all tests pass, ask the user if questions arise. (User runs `pytest`.)

- [x] 6. Access_Gate
  - [x] 6.1 Access model and pure `decide()`
    - Create `ddi_ai/access/__init__.py`, `ddi_ai/access/model.py` (`Subject`, `Policy`, `Scope`, `ResourceFacts`, `Allow`, `Deny`) and `ddi_ai/access/decide.py` implementing the 11-step evaluation order of the design (public, 401, orphaned/deletion 403, MFA, email, terms, role 403, owner 404, Author/Admin bypass, Preview_Lesson, 402 with plan ref)
    - Entitlement activity is checked against the validity window at decision time
    - _Requirements: 6.3, 7.1, 7.2, 7.3, 7.4, 7.9, 7.10, 7.12, 12.1, 12.3, 13.6, 17.3, 17.9, 21.8, 22.7_

  - [x]* 6.2 Write property test for the access decision matrix
    - **Property 40: Access decision matrix**
    - **Validates: Requirements 6.3, 7.2, 7.3, 7.4, 7.9, 7.10, 7.12, 12.1, 12.3, 13.6, 17.3, 21.8, 22.7**
    - File: `tests/access/test_decide_property.py`

  - [x] 6.3 Policy registry and default-deny middleware
    - `ddi_ai/access/registry.py`: `@policy(...)` route decorator / dependency, startup check that fails fast in dev/test when a route lacks a policy
    - `ddi_ai/access/middleware.py`: returns 403 with no data for any matched route without a policy (prod), audits role refusals
    - _Requirements: 7.8, 7.11, 12.3, 13.6_

  - [x]* 6.4 Write property test for default deny
    - **Property 39: Access_Gate default deny**
    - **Validates: Requirements 7.1, 7.8, 7.11**
    - File: `tests/access/test_default_deny_property.py`

  - [x] 6.5 Gate dependency: subject loading, revocation and ownership
    - `ddi_ai/access/gate.py`: build `Subject` from the access token (`sid`, `ep`, `kid`) via a `TokenVerifier` protocol (implemented in 7.5), check `user_epoch:{uid}` / `sid_revoked:{sid}` in Redis with DB fallback and fail-closed; read role from the DB row each request; owner resolvers returning identical 404 bodies
    - Update `ddi_ai/api/deps.py` to expose `require(policy)` and the `Subject`
    - _Requirements: 10.7, 12.1, 12.2, 18.5, 18.9, 18.12_

  - [x]* 6.6 Write property test for foreign-object indistinguishability
    - **Property 41: Foreign objects are indistinguishable from missing ones**
    - **Validates: Requirements 10.7, 11.7, 12.2, 18.9**
    - File: `tests/access/test_ownership_property.py`

  - [x] 6.7 Signed media URLs
    - `ddi_ai/access/signed_urls.py`: HMAC-SHA256 over `path|uid|exp` with `LUIM_SIGNING_KEY`, constant-time verify, TTL from `access.signed_url_ttl_minutes`
    - `ddi_ai/api/routers/media.py`: `GET /api/media/sign?path=` (authorises via `decide`, refuses for expired/revoked Entitlements) and `GET /api/media/f/{path}` streaming with Range support
    - _Requirements: 7.6, 7.7, 7.12_

  - [x]* 6.8 Write property test for signed URL integrity
    - **Property 42: Signed URL integrity**
    - **Validates: Requirements 7.6, 7.7**
    - File: `tests/access/test_signed_urls_property.py`

  - [x] 6.9 Access check endpoint for SPA navigation
    - `ddi_ai/api/routers/access.py`: `GET /api/access/check?route=` returning allow or the redirect target (`/sign-in`, `/verify-pending`, `/pricing?plan=`, `/legal/accept`, `/mfa/enrol`)
    - _Requirements: 6.3, 7.5, 7.11, 17.9, 22.7_

- [x] 7. Accounts, sessions and MFA (Auth_Service)
  - [x] 7.1 Password policy and breach check
    - `ddi_ai/accounts/password_policy.py` (12–128 code points, `str.isprintable()`), `ddi_ai/accounts/breach.py` (HIBP k-anonymity range query, 3 s timeout, fail open recording `breach_check_skipped`, never logs password or hash)
    - _Requirements: 17.1, 17.2, 17.11_

  - [x]* 7.2 Write property test for password rule
    - **Property 32: Password rule**
    - **Validates: Requirements 17.1**
    - File: `tests/accounts/test_password_policy_property.py`

  - [x] 7.3 Verification and reset tokens
    - `ddi_ai/accounts/tokens.py`: `secrets.token_urlsafe(32)`, store only SHA-256, `issue` supersedes earlier unused tokens of the same kind, `consume` returns one `link_invalid` error for every invalid cause; store protocol with SQL and in-memory implementations and injectable clock; TTLs from `auth.verification_ttl_hours` / `auth.reset_ttl_minutes`
    - _Requirements: 6.1, 6.2, 6.4, 6.7, 6.8, 6.9_

  - [x]* 7.4 Write property test for single-use superseding tokens
    - **Property 33: Single-use, superseding tokens**
    - **Validates: Requirements 6.1, 6.7, 6.9**
    - File: `tests/accounts/test_tokens_property.py`

  - [x] 7.5 JWT keyring and access tokens
    - `ddi_ai/accounts/jwt_keys.py`: keys in `jwt_keys` encrypted under the KEK, `JWT_SECRET` seeds `env-1`, `kid` header, rotation keeps the previous key verify-only for 7 days; implements `TokenVerifier`
    - Replace token issuing/verification in `ddi_ai/api/auth.py` (access ≤15 min with `sid` and `ep`; no stateless refresh JWTs)
    - _Requirements: 16.6, 18.10, 18.12, 23.7_

  - [x]* 7.6 Write property test for JWT key rotation grace
    - **Property 38: JWT key rotation grace**
    - **Validates: Requirements 16.6**
    - File: `tests/accounts/test_jwt_rotation_property.py`

  - [x] 7.7 Server-side Sessions with refresh rotation
    - `ddi_ai/accounts/sessions.py`: create Session (absolute 7 d, idle 24 h), opaque 256-bit refresh tokens stored hashed, rotation via `UPDATE … WHERE used_at IS NULL RETURNING`, reuse revokes the whole family + audit + anomaly hook, sign-out, revoke one, revoke all (bump `security_epoch`, set Redis keys), list own Sessions
    - `ddi_ai/accounts/device.py`: browser/OS family from user agent, offline GeoLite2 city lookup (database path configurable; operator supplies the file), IP never stored in the Session
    - _Requirements: 6.10, 15.7, 18.1, 18.2, 18.3, 18.4, 18.5, 18.7, 18.8, 18.10, 18.11_

  - [x]* 7.8 Write stateful property test for Sessions
    - **Property 37: Session state machine**
    - **Validates: Requirements 6.10, 18.2, 18.3, 18.4, 18.5, 18.8, 18.10, 18.11, 18.12**
    - File: `tests/accounts/test_sessions_state_machine.py` (`RuleBasedStateMachine`, injectable clock)

  - [x] 7.9 TOTP MFA and recovery codes
    - `ddi_ai/accounts/mfa.py`: `pyotp` (pinned) with `valid_window=1`, replay prevention via `mfa_last_step`, encrypted secrets, 10 argon2-hashed recovery codes shown once, regeneration invalidates earlier codes, 5-minute Redis challenge `mfa_chal:{id}`, MFA-off requires password + TOTP and raises a Security_Event
    - _Requirements: 17.3, 17.4, 17.5, 17.9, 17.10_

  - [x]* 7.10 Write property test for TOTP acceptance and replay
    - **Property 36: TOTP acceptance and replay**
    - **Validates: Requirements 17.5, 17.10**
    - File: `tests/accounts/test_totp_property.py`

  - [x] 7.11 Sign-in lockout
    - `ddi_ai/accounts/lockout.py`: Redis sorted set `fail:{user_id}` over 15 min, `lock:{user_id}` 15-min TTL, one notice per lock (`SET NX`), reset on success; in-memory variant with clock
    - _Requirements: 17.6, 21.9_

  - [x]* 7.12 Write property test for lockout
    - **Property 35: Lockout**
    - **Validates: Requirements 17.6**
    - File: `tests/accounts/test_lockout_property.py`

  - [x] 7.13 AuthService orchestration and mail jobs
    - `ddi_ai/accounts/service.py` implementing the design `AuthService` interface: register (no role field, `ON CONFLICT (email_hmac) DO NOTHING`, identical 202 for new/existing, one argon2 hash on both paths, legal acceptance recorded), verify, resend, reset request/complete, sign_in (generic failure, dummy hash for unknown emails, lockout, MFA challenge, `mfa_enrolment` Session for Admin/Author without MFA), complete_mfa, refresh, sign_out, security_event, change_role, deactivate; audit entries for every listed action
    - `ddi_ai/accounts/mailer.py` + `ddi_ai/workers/auth_mail.py` Celery tasks (verification vs "attempted registration" notice, reset, password-changed, lockout notice); register the task module in `ddi_ai/workers/celery_app.py`; email templates under `ddi_ai/templates/email/`
    - Remove first-user-becomes-admin and admin-only registration logic
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.8, 5.9, 6.1, 6.4, 6.5, 6.6, 6.8, 6.9, 6.10, 12.4, 12.5, 13.4, 17.6, 17.8, 17.9, 17.10, 20.1_

  - [x]* 7.14 Write property test for sign-up non-disclosure
    - **Property 31: Sign-up non-disclosure and role assignment**
    - **Validates: Requirements 5.2, 5.5, 5.8**
    - File: `tests/accounts/test_signup_nondisclosure_property.py`

  - [x] 7.15 Bootstrap admin
    - `ddi_ai/accounts/bootstrap.py` + `ddi-ai admin bootstrap --email` in `ddi_ai/cli/main.py` (interactive password prompt; creates an Admin only if no active Admin exists); `run_startup_bootstrap()` for `auth.bootstrap_admin_email` + `BOOTSTRAP_ADMIN_PASSWORD` (called from startup in 7.17)
    - _Requirements: 5.3_

  - [x] 7.16 Auth, MFA and Session API routes
    - Rewrite `ddi_ai/api/routers/auth.py`: register, verify, resend, reset request/complete, sign-in, MFA challenge/enrol/disable/recovery regenerate, refresh, sign-out; `__Host-ddi_rt` cookie (HttpOnly, Secure, SameSite=Strict, Path=/), cleared on refresh failure; per-IP limits via `RedisRateLimiter` with `Retry-After`; per-address mail limits return 202
    - Create `ddi_ai/api/routers/me.py` with `GET /api/me/sessions` and `DELETE /api/me/sessions/{id}` (own Sessions only)
    - Every route declares an explicit `Policy`; request models use `StrictModel` with role key stripped by a pre-validator
    - _Requirements: 5.1, 5.6, 5.7, 5.9, 6.3, 6.5, 6.6, 6.7, 17.7, 18.4, 18.6, 18.7, 18.8, 18.9, 18.11_

  - [x] 7.17 Wire security middleware, Access_Gate and new auth into the API app
    - Update `ddi_ai/api/app.py`, `ddi_ai/api/main.py` and `ddi_ai/api/routers/__init__.py`: middleware order (body size, headers, CORS, CSRF, access default-deny), exception handler, `RedactingFilter` on root and Celery loggers, `enforce_or_exit()` in production, `run_startup_bootstrap()`, policy registry startup check, include `media`, `access` and `me` routers
    - Remove direct static serving of `storage/`; add explicit `Policy` to every route in `courses.py`, `runs.py`, `voice.py`, `voice_upload.py` (use `security/uploads.py`), `voice_verification.py`
    - _Requirements: 7.6, 7.8, 12.1, 12.3, 16.5, 19.1, 19.2, 19.3, 19.4, 19.6, 19.7, 20.3_

  - [x] 7.18 Update existing tests that encode replaced behaviour
    - Update (do not delete) tests asserting first-user-becomes-admin, admin-only registration, stateless refresh JWTs and `sessionStorage` refresh tokens so they assert the new behaviour; adjust fixtures for required policies and CSRF
    - _Requirements: 28.9_

  - [x]* 7.19 Write auth flow example tests and route-policy snapshot
    - `tests/accounts/test_auth_flows.py` (sign-up, verify, resend, reset, MFA enrolment/challenge, recovery code, lockout notice, bootstrap, cookie flags, fake mailer) and `tests/access/test_route_policy_snapshot.py` (every route has a policy, table matches reviewed snapshot)
    - _Requirements: 5.1, 5.3, 6.1, 6.4, 7.8, 17.5, 17.6, 18.6_

- [x] 8. Checkpoint - Access and accounts
  - Ensure all tests pass, ask the user if questions arise. (User runs `alembic upgrade head` on a dev database and `pytest`.)

- [x] 9. Billing: plans, Credit_Ledger, checkout and webhooks
  - [x] 9.1 Plan loading and amount conversion
    - Create `ddi_ai/billing/__init__.py` and `ddi_ai/billing/plans.py`: `load_plans(cfg) -> (valid, rejected)` with Req 8.1 bounds per type; `to_minor(price, currency)` / `from_minor` with a zero-decimal currency table
    - _Requirements: 8.1, 8.2, 8.3_

  - [x]* 9.2 Write property test for plan validation and charged amount
    - **Property 43: Plan validation and charged amount**
    - **Validates: Requirements 8.1, 8.3**
    - File: `tests/billing/test_plans_property.py`

  - [x] 9.3 Credit_Ledger
    - `ddi_ai/billing/ledger.py`: pure ledger model (balance formula from the design) plus SQL repository with `grant, reserve, settle, release, reverse, adjust, balance`; `reserve` locks `credit_accounts FOR UPDATE`, refuses on shortfall or negative balance with the shortfall amount, updates `available` in the same transaction
    - _Requirements: 9.5, 9.6, 11.2, 11.3, 11.4, 11.9, 13.1_

  - [x]* 9.4 Write stateful property test for the ledger invariant
    - **Property 47: Credit_Ledger invariant**
    - **Validates: Requirements 9.5, 11.4, 11.9**
    - File: `tests/billing/test_ledger_state_machine.py`

  - [x]* 9.5 Write property test for reservation safety under concurrency
    - **Property 48: Reservation safety under concurrency**
    - **Validates: Requirements 9.6, 11.2, 11.3**
    - File: `tests/billing/test_reservation_concurrency_property.py` (threaded in-memory store; DB variant in 27.4)

  - [x] 9.6 Entitlements
    - `ddi_ai/billing/entitlements.py`: `grant`, `revoke`, `expire`, `active_scopes(user_id, now)` with validity windows and sources (purchase, subscription, admin_grant)
    - _Requirements: 7.2, 7.3, 9.3, 9.4, 9.5, 13.1_

  - [x] 9.7 Stripe client wrapper and fake
    - `ddi_ai/billing/stripe_client.py`: `create_checkout`, `create_portal`, `cancel_subscription` with a 10 s timeout; `FakeStripe` for dev/tests; pin the `stripe` package (user runs `pip-compile`)
    - _Requirements: 8.3, 8.9, 9.8, 21.2_

  - [x] 9.8 Checkout service
    - `ddi_ai/billing/checkout.py`: `start_checkout(subject, plan_id)` validates the plan, verified email and duplicate access (active course Entitlement or active subscription), creates a `pending` purchase, builds `price_data` from config with `client_reference_id`/metadata, maps provider errors/timeouts to `checkout_unavailable` and `failed`
    - _Requirements: 8.3, 8.4, 8.5, 8.8, 8.9, 8.10_

  - [x] 9.9 Webhook receipt and processing
    - `ddi_ai/billing/webhooks.py`: `receive(raw, sig_header)` verifies signature and tolerance (400 + audit on failure), `INSERT … ON CONFLICT DO NOTHING` with encrypted payload, returns 200 and enqueues; 500 only when the event cannot be durably recorded
    - `process(event_id)`: one transaction locking the event row, skip if processed, handle `checkout.session.completed`, `invoice.paid`, `customer.subscription.updated/deleted`, `charge.refunded` (full only), `charge.dispute.created`; subscription ordering via `last_event_created`; unmatched events to `billing_review`; audit entries; mark processed
    - `ddi_ai/workers/billing.py`: `billing.process_event` Celery task with 5 retries within 60 s and an alert after the last failure
    - _Requirements: 9.1, 9.2, 9.3, 9.4, 9.5, 9.7, 9.9, 9.10, 28.4, 28.10_

  - [x]* 9.10 Write property test for webhook signature verification
    - **Property 44: Webhook signature verification**
    - **Validates: Requirements 9.1**
    - File: `tests/billing/test_webhook_signature_property.py`

  - [x]* 9.11 Write property test for webhook idempotency and ordering
    - **Property 45: Webhook idempotency and ordering**
    - **Validates: Requirements 9.2, 9.7**
    - File: `tests/billing/test_webhook_idempotency_property.py`

  - [x]* 9.12 Write property test for webhook atomicity
    - **Property 46: Webhook atomicity**
    - **Validates: Requirements 9.9**
    - File: `tests/billing/test_webhook_atomicity_property.py`

  - [x] 9.13 Entitlement expiry and webhook-id retention beat jobs
    - Add the 30 s expiry job and register `ddi_ai.workers.billing` tasks and beat schedule in `ddi_ai/workers/billing.py` and `ddi_ai/workers/celery_app.py`
    - _Requirements: 9.2, 9.4_

  - [x] 9.14 Billing API routes
    - `ddi_ai/api/routers/billing.py`: public `GET /api/billing/plans`, `POST /api/billing/checkout` (303 to Stripe), `GET /api/billing/purchases/{id}` (owner only), `POST /api/billing/portal` (no-customer message), `POST /api/billing/webhook` (CSRF-exempt, raw body); include the router in `ddi_ai/api/app.py`
    - _Requirements: 7.1, 8.2, 8.3, 8.6, 8.7, 8.8, 9.8_

  - [x]* 9.15 Write billing example tests with FakeStripe
    - `tests/billing/test_billing_flows.py` with recorded event fixtures: checkout success, pending page, cancel, provider timeout, duplicate access, portal, refund, dispute, unmatched event, negative balance refusal
    - _Requirements: 8.6, 8.7, 8.9, 8.10, 9.5, 9.6, 9.8, 9.10_

- [x] 10. Catalogue and metered custom program generation
  - [x] 10.1 Catalogue and my-courses
    - `ddi_ai/billing/catalogue.py`: listing rule (published ∧ for_sale ∧ valid per-course Plan), public summary fields only, my-courses = entitled catalogue slugs ∪ owned custom slugs, Preview_Lessons, custom courses created with `owner_user_id`
    - `ddi_ai/api/routers/catalogue.py` (public `GET /api/catalogue`, `GET /api/me/courses`) included in `ddi_ai/api/app.py`
    - _Requirements: 7.1, 10.1, 10.2, 10.3, 10.4, 10.5, 10.6, 10.7, 11.7_

  - [x]* 10.2 Write property test for catalogue visibility
    - **Property 52: Catalogue visibility**
    - **Validates: Requirements 10.1, 10.4, 10.5, 10.6**
    - File: `tests/billing/test_catalogue_visibility_property.py`

  - [x] 10.3 Metering and spend caps
    - `ddi_ai/billing/metering.py`: `estimate_credits(usd) = ceil(usd/usd_per_credit)`, `BillingMeter.before_billable_step(run_id, step_estimate)` (pause when actual + step > reserved, stop on caps), settle on terminal states
    - `ddi_ai/billing/caps.py`: monthly per-user/platform generation caps and Assistant daily/monthly caps in `cost_usage`, unset cap refuses, 0 disables, 80% alert once per period, 100% refusal, `reset_time(kind, now)`; alerts sent through `security/alerts.py`
    - _Requirements: 11.1, 11.4, 11.5, 11.6, 11.11, 27.2, 27.3, 28.6, 28.7_

  - [x]* 10.4 Write property test for Credit estimate rounding
    - **Property 49: Credit estimate rounding**
    - **Validates: Requirements 11.1, 11.4**
    - File: `tests/billing/test_credit_rounding_property.py`

  - [x]* 10.5 Write property test for spend caps and metering
    - **Property 50: Spend caps and metering**
    - **Validates: Requirements 11.5, 11.6, 11.11, 27.2, 28.6, 28.7**
    - File: `tests/billing/test_caps_metering_property.py`

  - [x]* 10.6 Write property test for cap reset time
    - **Property 51: Cap reset time**
    - **Validates: Requirements 11.6, 27.3, 28.7**
    - File: `tests/billing/test_cap_reset_property.py`

  - [x] 10.7 Wire metering into Program_Builder runs
    - `POST /api/programs/estimate` and confirmed `POST /api/programs` (requires `confirm_estimate_id`, reserves) in `ddi_ai/api/routers/runs.py`; pause/approve/decline endpoints
    - Call `meter.before_billable_step` before each LLM/TTS call in `ddi_ai/orchestrator/stages.py` (and `agent.py` where calls originate); settle on complete/fail/cancel; approval-window cancellation beat job in `ddi_ai/workers/billing.py` registered in `ddi_ai/workers/celery_app.py`
    - Use a cloned voice for Custom_Courses only when its Consent_Record scope permits it, else the stock voice with a run-log reason (`ddi_ai/voice_engine/providers/registry.py`)
    - _Requirements: 7.3, 11.1, 11.2, 11.3, 11.4, 11.5, 11.8, 11.10, 11.11, 28.7, 32.11_

  - [x] 10.8 Monthly cost report
    - `ddi_ai/billing/cost_report.py`: per-month LLM, voice and Assistant USD split by Program_Builder runs, catalogue production and Assistant; reconcile `ceil(cost/usd_per_credit)` against run debits and flag mismatches; beat job within 3 days of month end
    - _Requirements: 27.4, 28.8_

  - [x]* 10.9 Write property test for cost report reconciliation
    - **Property 75: Cost report reconciliation**
    - **Validates: Requirements 28.8**
    - File: `tests/billing/test_cost_report_property.py`

- [x] 11. Admin_Console backend and security alerts
  - [x] 11.1 Admin service
    - Create `ddi_ai/admin/__init__.py` and `ddi_ai/admin/service.py`: role change (Security_Event), deactivate, Entitlement grant/revoke, Credit adjust, exact-match email search via blind index with masking, reveal (audited), billing-review list, cap changes (audited with reason); validation of reason length, Credit amount and validity window; last-Admin and self-deactivation guards with `FOR UPDATE`; audit in the same transaction so an audit failure rolls back
    - _Requirements: 12.4, 12.5, 13.1, 13.2, 13.3, 13.4, 13.5, 13.7, 20.8, 28.12_

  - [x]* 11.2 Write property test for admin invariants
    - **Property 53: Admin invariants**
    - **Validates: Requirements 12.5, 13.7**
    - File: `tests/admin/test_admin_invariants_property.py`

  - [x]* 11.3 Write property test for audited admin actions
    - **Property 55: Admin actions are audited or not applied**
    - **Validates: Requirements 13.2, 20.8**
    - File: `tests/admin/test_admin_audit_atomicity_property.py`

  - [x]* 11.4 Write property test for admin input validation and email search
    - **Property 56: Admin input validation and email search**
    - **Validates: Requirements 13.1, 13.3, 13.5**
    - File: `tests/admin/test_admin_validation_property.py`

  - [x] 11.5 Anomaly detection and alert dispatch
    - `ddi_ai/security/anomaly.py` (Redis counters per anomaly type, thresholds from `alerts.*`, dedupe per window), `ddi_ai/security/alerts.py` (`admin_alerts` row + email with 3 attempts in 15 min, out-of-band path for audit-write failures, payloads with user ids only), `ddi_ai/workers/security.py` per-minute beat job registered in `ddi_ai/workers/celery_app.py`
    - _Requirements: 18.3, 20.8, 23.1, 23.9, 28.6_

  - [x]* 11.6 Write property test for anomaly thresholds and dedupe
    - **Property 70: Anomaly alert thresholds and dedupe**
    - **Validates: Requirements 23.1**
    - File: `tests/security/test_anomaly_property.py`

  - [x] 11.7 Admin API routes
    - `ddi_ai/api/routers/admin.py` (all `Policy(roles={"admin"})`): users search/reveal/role/deactivate, entitlements, credits adjust, billing-review, alerts list/acknowledge, revoke-all-sessions and rotate-jwt-key (re-auth + MFA within 5 min), audit list and verify, cost reports view/download, caps update, conversation read with reason (audited); include in `ddi_ai/api/app.py`
    - _Requirements: 9.10, 13.1, 13.3, 13.6, 20.4, 20.5, 23.2, 23.7, 27.6, 28.8, 28.12_

- [x] 12. Checkpoint - Billing and admin
  - Ensure all tests pass, ask the user if questions arise.

- [x] 13. Privacy_Service, retention and legal notices
  - [x] 13.1 Re-authentication claim
    - Create `ddi_ai/privacy/__init__.py` and `ddi_ai/privacy/reauth.py`: `POST /api/privacy/reauth` logic (password + MFA where enrolled), 5-minute Redis claim bound to the Session, failures counted toward lockout
    - _Requirements: 21.1, 21.2, 21.9, 23.2_

  - [x] 13.2 Data export
    - `ddi_ai/privacy/export.py`: Celery task building a ZIP of per-category JSON into `storage/private/exports/{id}.zip.enc`, PII-free notice email, owner-only download for 7 days, refusal while one is pending or in progress, audited
    - _Requirements: 21.1, 21.6, 21.7_

  - [x]* 13.3 Write property test for export isolation
    - **Property 68: Export isolation**
    - **Validates: Requirements 21.1**
    - File: `tests/privacy/test_export_isolation_property.py`

  - [x] 13.4 Account deletion step runner
    - `ddi_ai/privacy/deletion.py`: mark `deletion_pending` + Security_Event, create `deletion_steps` (cancel subscriptions, provider voice deletion, media, rows, pseudonymise financial, confirm email, erase email), retry with backoff at least every 24 h, daily alerts, 3 confirmation attempts then erase email
    - _Requirements: 21.2, 21.3, 21.4, 21.5, 21.8_

  - [x] 13.5 Retention purge
    - `ddi_ai/privacy/retention.py`: per-category purge from `retention.*` (unverified accounts, assistant conversations, rate-limit IP keys, audit entries via `audit_purge`, processed webhook ids >30 d, expired exports, expired financial records); audits start/end and per-category counts including 0; on failure keeps records, audits partial counts, alerts, retries within 24 h
    - _Requirements: 9.2, 15.4, 22.1, 22.2, 22.3, 22.9, 27.6_

  - [x]* 13.6 Write property test for retention purge
    - **Property 69: Retention purge**
    - **Validates: Requirements 22.2, 22.3**
    - File: `tests/privacy/test_retention_property.py`

  - [x] 13.7 Legal documents, acceptance and privacy routes
    - `ddi_ai/privacy/legal.py` (documents from `legal.documents`, version/effective date, re-acceptance requirement feeding `Subject.needs_terms`, `legal_acceptances` + audit)
    - `ddi_ai/api/routers/legal.py` (public `GET /legal/{type}`, `POST /api/legal/accept`) and `ddi_ai/api/routers/privacy.py` (PII categories view, export/deletion create and status, reauth, cookie-consent record when `analytics.enabled`); include both in `ddi_ai/api/app.py`
    - _Requirements: 5.4, 21.6, 22.4, 22.5, 22.6, 22.7, 22.8, 22.10_

  - [x] 13.8 Privacy Celery tasks and beat schedule
    - `ddi_ai/workers/privacy.py` (export, deletion step runner, daily retention purge, export file purge) registered in `ddi_ai/workers/celery_app.py`
    - _Requirements: 21.5, 21.7, 22.2_

  - [x] 13.9 PII_Inventory register
    - `docs/privacy/pii_inventory.yaml`: one entry per Glossary PII category with purpose, legal basis, locations (columns declared with `info={"pii"}`, logs, file stores, backups), recipients (from `security/egress.py`), encryption, roles and `retention_key`
    - _Requirements: 15.1, 15.3, 15.4_

- [x] 14. Platform Assistant backend
  - [x] 14.1 Knowledge_Base loader
    - Create `ddi_ai/assistant/__init__.py` and `ddi_ai/assistant/kb.py`: load `knowledge_base/*.md` (front matter `id`, `title`, `route?`), generate `plan:<id>` entries from valid Plans and legal-document entries, index into `documents` with `source_type='kb'` via `ddi_ai/rag`
    - Create `knowledge_base/README.md` describing the front-matter format (KB content itself is operator-supplied)
    - _Requirements: 25.1, 25.2, 25.3_

  - [x] 14.2 Assistant_Response parser and printer
    - `ddi_ai/assistant/response.py`: `AssistantResponse` model, `parse(text)` rejecting unknown keys, wrong types, too many actions or empty message (never raises other exceptions), canonical `print(resp)`
    - _Requirements: 25.9, 25.10_

  - [x]* 14.3 Write property test for Assistant_Response round trip
    - **Property 71: Assistant_Response round trip and robust parsing**
    - **Validates: Requirements 25.9, 25.10**
    - File: `tests/assistant/test_response_roundtrip_property.py`

  - [x] 14.4 Assistant context builder
    - `ddi_ai/assistant/context.py`: `build_context(subject, message)` returns top-k KB passages plus, only for a valid Session, the caller's `AccountSummary` (role, active Entitlements, Credit balance, owned course titles) fetched per message; on retrieval failure returns KB-only with an "account unavailable" flag
    - _Requirements: 25.1, 25.12, 26.1, 26.7_

  - [x]* 14.5 Write property test for context isolation
    - **Property 73: Assistant context isolation**
    - **Validates: Requirements 25.1, 26.1, 26.7**
    - File: `tests/assistant/test_context_isolation_property.py`

  - [x] 14.6 Assistant guard
    - `ddi_ai/assistant/guard.py`: pre-checks (trimmed length 1..max, not counted toward limits when rejected) and post-filters (allowlist + `decide()` permission filter on actions, anonymous Public_Page/support only, `max_actions`, KB id validation, plan-fact regex check, secret/PII pattern scan, "don't know" normalisation with Support_Handoff)
    - _Requirements: 25.2, 25.3, 25.4, 25.7, 25.8, 25.11, 26.3, 26.4, 26.5_

  - [x]* 14.7 Write property test for the output filter
    - **Property 72: Assistant output filter**
    - **Validates: Requirements 25.2, 25.3, 25.4, 25.7, 25.8, 25.11**
    - File: `tests/assistant/test_output_filter_property.py`

  - [x]* 14.8 Write property test for the message length gate
    - **Property 74: Message length gate**
    - **Validates: Requirements 26.5**
    - File: `tests/assistant/test_message_length_property.py`

  - [x] 14.9 Assistant service, SSE route and Support_Handoff
    - `ddi_ai/assistant/service.py`: trim and length check, rate limits (user id or IP), cost caps, redaction before storage/sending, context, LLM call with no tools and data-labelled system prompt, SSE token streaming with 30 s first-token deadline, final parse → guard → print `done` event or `fallback`, cost recording to 6 dp against user id or HMAC(ip), no cost/limit count on provider errors; encrypted conversation storage
    - `ddi_ai/assistant/handoff.py` (support form with transcript only on consent) and `ddi_ai/api/routers/assistant.py` (`POST /api/assistant/messages` SSE, `POST /api/support`); include in `ddi_ai/api/app.py`
    - _Requirements: 24.7, 25.1, 25.10, 25.12, 26.1, 26.2, 26.7, 27.1, 27.2, 27.3, 27.4, 27.5, 27.7, 27.8, 27.9, 28.5, 28.11_

  - [x] 14.10 Adversarial test set
    - `tests/assistant/adversarial/cases.yaml` with at least 40 cases (≥10 each: prompt injection, data exfiltration, off-topic, unsafe), seeded test secret and second test user
    - `tests/assistant/test_adversarial.py`: deterministic variant always runs with a scripted fake LLM emitting the disallowed content and asserts the guard blocks it; live variant runs only when `ASSISTANT_EVAL_API_KEY` is set; failures report case ids
    - _Requirements: 26.2, 26.3, 26.4, 26.6_

- [x] 15. Checkpoint - Privacy and Assistant backend
  - Ensure all tests pass, ask the user if questions arise.

- [x] 16. Lecture pacing
  - [x] 16.1 Pace profile resolution
    - Create `ddi_ai/pacing/__init__.py` and `ddi_ai/pacing/profile.py`: `ResolvedPace`, `PRESETS` (design table), `resolve_pace(cfg)` (preset ⊕ overrides), `fingerprint(engine)`
    - _Requirements: 1.1, 1.2, 1.9, 2.1, 2.3, 2.5_

  - [x]* 16.2 Write property test for preset override resolution
    - **Property 2: Preset override resolution**
    - **Validates: Requirements 1.9, 2.1**
    - File: `tests/pacing/test_preset_override_property.py`

  - [x] 16.3 Pacing formulas
    - `ddi_ai/pacing/formulas.py`: `speaking_rate`, `rate_warning`, `onscreen_words`, `required_dwell`, `pace_adjusted_target` (names missing input), `duration_gate`, `format_mmss`/`parse_mmss`
    - _Requirements: 1.5, 1.6, 1.10, 2.3, 2.4, 3.2, 3.3, 3.5, 3.6_

  - [x]* 16.4 Write property test for speaking-rate measurement
    - **Property 4: Speaking-rate measurement and warning**
    - **Validates: Requirements 1.5, 1.6, 1.10**
    - File: `tests/pacing/test_speaking_rate_property.py`

  - [x]* 16.5 Write property test for dwell formula
    - **Property 7: Dwell formula and dwell failures**
    - **Validates: Requirements 2.3, 2.4, 2.8, 29.8, 29.9**
    - File: `tests/pacing/test_dwell_property.py`

  - [x]* 16.6 Write property test for pace-adjusted duration gate
    - **Property 8: Pace-adjusted duration gate**
    - **Validates: Requirements 3.2, 3.3, 3.4, 3.6**
    - File: `tests/pacing/test_duration_gate_property.py`

  - [x]* 16.7 Write property test for duration formatting
    - **Property 9: Duration formatting round trip**
    - **Validates: Requirements 3.5**
    - File: `tests/pacing/test_duration_format_property.py`

  - [x] 16.8 Narration assembly with pacing
    - Create `ddi_ai/voice_engine/narration.py`: per-sentence synthesis, silence trimming, sample-exact sentence/section pauses (none after the last sentence), `NarrationTimeline` (sections, sentence and word timings, `timing_source`)
    - `ddi_ai/voice_engine/providers/elevenlabs.py`: send `voice_settings.speed`/`stability`, use `/with-timestamps` and derive word starts; `ddi_ai/voice_engine/providers/piper.py`: pass resolved `length_scale`/`sentence_silence`
    - _Requirements: 1.3, 1.4, 1.5, 2.2, 29.7_

  - [x]* 16.9 Write property test for pacing values reaching synthesis calls
    - **Property 3: Pacing values reach every synthesis call**
    - **Validates: Requirements 1.3, 1.4**
    - File: `tests/pacing/test_synthesis_params_property.py`

  - [x]* 16.10 Write property test for pause insertion
    - **Property 6: Pause insertion**
    - **Validates: Requirements 2.2**
    - File: `tests/pacing/test_pause_insertion_property.py`

  - [x] 16.11 Selective re-synthesis
    - In `ddi_ai/cache/reuse.py` add `ResolvedPace.fingerprint(engine)` to the narration fingerprint and select only sections whose pacing inputs changed; keep the ElevenLabs credit-cap check before any re-synthesis
    - _Requirements: 1.7_

  - [x]* 16.12 Write property test for selective re-synthesis
    - **Property 5: Selective re-synthesis**
    - **Validates: Requirements 1.7**
    - File: `tests/pacing/test_selective_resynthesis_property.py`

  - [x] 16.13 Dwell and demo pacing in the video pipeline
    - `ddi_ai/pacing/preflight.py`: `assert_render_inputs()` re-checks ranges before narration/render and refuses without touching outputs
    - `ddi_ai/video_pipeline/slides.py` and `compositor.py`: slide durations from `required_dwell`, per-slide QA records `{slide_id, words, required_dwell_s, measured_s}`; `ddi_ai/video_pipeline/demo_render.py` takes `ResolvedPace.demo`; renders write to a temp dir and move atomically
    - _Requirements: 2.4, 2.5, 2.6, 2.7_

  - [x] 16.14 Pacing QA
    - `ddi_ai/qa/pacing.py`: rate warnings, not-measurable warnings, dwell failures, pace-adjusted target from the stored `ResolvedPace` snapshot, duration gate, overrun human-review flag, QA report fields (profile, target, measured, deviation, result, mm:ss), recomputation on re-render; register with the QA_Critic gates
    - _Requirements: 1.6, 1.10, 2.8, 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7_

  - [x] 16.15 Playback speed preference API
    - Add `GET/PUT /api/me/preferences` (`playback_speed` ∈ {0.75, 1, 1.25}) to `ddi_ai/api/routers/me.py` using `user_preferences`
    - _Requirements: 4.3, 4.5, 4.6, 4.7_

- [x] 17. Visual-rich lectures: beats, Diagram_Spec and rendering
  - [x] 17.1 Explanation_Beat delimitation and validation
    - Create `ddi_ai/visuals/__init__.py` and `ddi_ai/visuals/beats.py`: deterministic `delimit(script, max_per_beat)` (sentence splitter, no section crossing, ids `"{section_id}.b{n}"`, narration unchanged) and `validate(beats, sentences)` returning every violation
    - Update `ddi_ai/agents/scriptwriter.py` prompt/output to emit beats for new scripts, validated with `beats.validate`
    - _Requirements: 29.1, 29.12, 32.9_

  - [x]* 17.2 Write property test for beat delimitation
    - **Property 11: Beat delimitation partitions narration**
    - **Validates: Requirements 29.1, 32.9**
    - File: `tests/visuals/test_beats_partition_property.py`

  - [x]* 17.3 Write property test for delimitation validation
    - **Property 12: Delimitation validation reports offenders**
    - **Validates: Requirements 29.12**
    - File: `tests/visuals/test_beats_validate_property.py`

  - [x] 17.4 Diagram_Spec model, parser and printer
    - `ddi_ai/visuals/spec/__init__.py`, `model.py` (frozen dataclasses), `parser.py` (EBNF grammar from the design; errors carry line and rule), `printer.py` (canonical order, escaping), `equivalent(a, b)`
    - _Requirements: 31.1, 31.2, 31.3_

  - [x]* 17.5 Write property test for Diagram_Spec round trip
    - **Property 19: Diagram_Spec round trip**
    - **Validates: Requirements 31.3**
    - File: `tests/visuals/test_spec_roundtrip_property.py`

  - [x] 17.6 Brand palette assignment
    - `ddi_ai/visuals/palette.py`: `brand_accents(kit, theme)` (ordered, de-duplicated, ≥3:1 vs background), per-lesson `assign(categories)` → colour/shape/legend entry, colour-shortage warning, `BrandKitError` for missing/unreadable kit or no accents
    - _Requirements: 31.5, 31.6, 31.7, 31.14, 31.20_

  - [x]* 17.7 Write property test for palette consistency
    - **Property 22: Brand palette consistency**
    - **Validates: Requirements 31.5, 31.6, 31.7, 31.14**
    - File: `tests/visuals/test_palette_property.py`

  - [x] 17.8 Deterministic layout
    - `ddi_ai/visuals/layout.py`: per-type layouts (layered, lanes, stack, two-column, axis, grid, code panel) inside the Visual_Region minus the Caption_Safe_Area, brand-font text measurement, scaled minimum font size, overlap detection raising an invalid-spec error naming the elements, contrast checks (4.5:1 text, 3:1 graphics vs worst adjacent colour)
    - _Requirements: 31.13, 31.14, 31.15, 31.18_

  - [x]* 17.9 Write property test for layout containment and contrast
    - **Property 24: Layout containment and contrast**
    - **Validates: Requirements 31.13, 31.14, 31.15, 31.18**
    - File: `tests/visuals/test_layout_property.py`

  - [x] 17.10 Diagram_Spec semantic validation
    - `ddi_ai/visuals/spec/validate.py`: undefined element/category/icon references, unknown Visual type, Build_Step anchors outside narrated words, fit check via `layout.py`; errors name line or element and rule
    - _Requirements: 31.1, 31.2, 31.18_

  - [x]* 17.11 Write property test for invalid spec rejection
    - **Property 20: Invalid Diagram_Specs are rejected precisely**
    - **Validates: Requirements 31.1, 31.2**
    - File: `tests/visuals/test_spec_invalid_property.py`

  - [x] 17.12 Diagram_Renderer
    - `ddi_ai/visuals/renderer.py`: Pillow keyframe PNG per Build_Step state on the existing `SlideStyle`, legend, highlight (accent + 2× outline or marker), tool icons from `ddi_ai/video_pipeline/icons.py` with labels and source/licence records, missing-icon generic shape + QA note, no window chrome API, cross-fade/slide-in transitions (≤300 ms cuts/fades under reduced motion), flash limiter (≤3 per second), no randomness or timestamps
    - _Requirements: 31.4, 31.8, 31.9, 31.12, 31.13, 31.16, 31.19_

  - [x]* 17.13 Write property test for deterministic rendering
    - **Property 21: Deterministic rendering**
    - **Validates: Requirements 31.4**
    - File: `tests/visuals/test_render_determinism_property.py`

  - [x]* 17.14 Write property test for Build_Step semantics
    - **Property 23: Build-step semantics**
    - **Validates: Requirements 31.9**
    - File: `tests/visuals/test_build_steps_property.py`

  - [x]* 17.15 Write property test for the flash limit
    - **Property 25: Flash limit**
    - **Validates: Requirements 31.16**
    - File: `tests/visuals/test_flash_limit_property.py`

  - [x] 17.16 Label grounding
    - `ddi_ai/visuals/labels.py`: `normalise`, `label_matches(label, sources)` (case-folded, punctuation/whitespace removed, contiguous substring), mismatch records with Visual id, beat id and mm:ss.s
    - _Requirements: 31.10, 31.11_

  - [x]* 17.17 Write property test for label grounding
    - **Property 26: Label grounding**
    - **Validates: Requirements 31.10, 31.11**
    - File: `tests/visuals/test_label_grounding_property.py`

- [x] 18. Visual-rich lectures: planning, timeline, gate, revision and rollout
  - [x] 18.1 Demo share, demo emphasis and real-output overlays
    - `ddi_ai/visuals/demo_share.py`: `resolve_demo_emphasis`, `planned_demo_share`, `measured_demo_share`, strict-shortfall warning; validated at run start
    - `ddi_ai/agents/scriptwriter.py`: `demo_heavy` resolves to `video.demo_ratio_target` (0.7), planned share recorded to 2 dp, no target for non-Hands_On lessons
    - `ddi_ai/video_pipeline/demo_render.py`: zoom/crop/pan/callout overlays add no text not present in the recorded cast
    - _Requirements: 30.1, 30.2, 30.5, 30.8, 30.9, 30.10, 30.11_

  - [x]* 18.2 Write property test for demo-only real output
    - **Property 17: Demo-only real output**
    - **Validates: Requirements 30.5**
    - File: `tests/visuals/test_demo_real_output_property.py`

  - [x]* 18.3 Write property test for demo emphasis and demo-share warning
    - **Property 18: Demo emphasis resolution and demo-share warning**
    - **Validates: Requirements 30.1, 30.10**
    - File: `tests/visuals/test_demo_emphasis_property.py`

  - [x] 18.4 Visual_Planner
    - `ddi_ai/visuals/planner.py` + prompt under `ddi_ai/prompts/` (`PLANNER_PROMPT_VERSION`): one cached LLM call per lesson, `VisualPlan` schema, deterministic post-processing (demoable classification with one-sentence reason ≤200 chars, demo matching by normalised command tokens, fallback to diagram with `demo_fallback` records, spec parse/validate with regenerate-once, `differs(prev, cur)` rule, label check, description 1–3 sentences naming every category), failures recorded per beat; cost recorded per lesson
    - _Requirements: 29.2, 29.3, 29.13, 30.3, 30.4, 30.6, 30.7, 31.1, 31.2, 31.10, 31.17, 32.11_

  - [x]* 18.5 Write property test for the Visual difference rule
    - **Property 13: Visual difference rule**
    - **Validates: Requirements 29.2, 29.3**
    - File: `tests/visuals/test_visual_differs_property.py`

  - [x]* 18.6 Write property test for demo mapping
    - **Property 16: Demo mapping never fabricates**
    - **Validates: Requirements 30.3, 30.4, 30.6, 30.7**
    - File: `tests/visuals/test_demo_mapping_property.py`

  - [x]* 18.7 Write property test for Visual descriptions
    - **Property 27: Visual descriptions**
    - **Validates: Requirements 31.17**
    - File: `tests/visuals/test_descriptions_property.py`

  - [x] 18.8 Timeline scheduling and static intervals
    - `ddi_ai/visuals/timeline.py`: `schedule(plan, narration, pace)` placing Visuals at first-word starts and Build_Steps at anchor words (sentence fallback), dwell holds, presentation-only motion events to keep gaps ≤ `max_static_interval_s`, `RenderEvent`/`SpanKind` emission, per-beat render records, pure `static_intervals(events, narrated_span)`
    - _Requirements: 29.4, 29.5, 29.6, 29.7, 29.8, 29.10_

  - [x]* 18.9 Write property test for schedule synchronisation
    - **Property 14: Schedule synchronisation and static limit**
    - **Validates: Requirements 29.4, 29.5, 29.6, 29.7**
    - File: `tests/visuals/test_schedule_property.py`

  - [x]* 18.10 Write property test for static-interval computation
    - **Property 15: Static-interval computation matches reference model**
    - **Validates: Requirements 29.5, 32.1**
    - File: `tests/visuals/test_static_intervals_property.py`

  - [x] 18.11 Visual_Gate and frame-diff check
    - `ddi_ai/visuals/gate.py` (coverage numbers, six conditions, failing-beat report with mm:ss.s spans, missing QA data fails and is named) and `ddi_ai/visuals/framecheck.py` (ffmpeg frames at t±100 ms vs the frame before, cropped mean absolute difference)
    - Register the Visual_Gate with the QA_Critic alongside the existing gates
    - _Requirements: 32.1, 32.2, 32.3, 32.4, 32.7, 32.13_

  - [x]* 18.12 Write property test for Visual_Gate evaluation
    - **Property 28: Visual_Gate evaluation**
    - **Validates: Requirements 32.1, 32.2, 32.3, 32.13**
    - File: `tests/visuals/test_visual_gate_property.py`

  - [x] 18.13 Visual cache keys
    - `ddi_ai/cache/render_cache.py`: Visual_Plan and rendered-Visual keys per the design, `RENDER_VERSION` 3 → 4, unreadable entries as misses, `cache: reused|new` recorded in QA data
    - _Requirements: 32.8_

  - [x]* 18.14 Write property test for cache key sensitivity
    - **Property 30: Cache key sensitivity**
    - **Validates: Requirements 32.8**
    - File: `tests/visuals/test_cache_keys_property.py`

  - [x] 18.15 Targeted revision loop
    - `ddi_ai/visuals/revise.py`: re-plan/re-render only failing beats with passing Visuals pinned, no synthesis, up to `max_revise_attempts`, each attempt gated by run budget, Program_Builder reservation and caps; outcomes `attempts_exhausted` / `cost_limit:<name>`; Custom_Course lesson marked `quality_failed` in the course manifest and shown unavailable via `ddi_ai/api/routers/courses.py`
    - _Requirements: 32.5, 32.6_

  - [x]* 18.16 Write property test for targeted revision
    - **Property 29: Targeted revision**
    - **Validates: Requirements 32.5**
    - File: `tests/visuals/test_revise_property.py`

  - [x] 18.17 Wire visuals into the generation pipeline
    - `ddi_ai/orchestrator/stages.py` and `ddi_ai/video_pipeline/compositor.py`: beats → narration → demos → Visual_Planner → renderer/demo_render → timeline → MP4 + render events → QA (pacing, duration, Visual_Gate, frame-diff) → revise; Visual descriptions inserted into transcript and notes at their beat and used as alt text; non-demo Visuals treated as slides in the target duration
    - _Requirements: 29.2, 29.9, 31.17, 32.5, 32.7, 32.12_

  - [x] 18.18 Visual re-render command for `docker` and `devops`
    - `ddi_ai/visuals/rerender.py` + `ddi-ai visuals rerender --course … [--force-scripts]` in `ddi_ai/cli/main.py`: reuse scripts and narration, skip and flag lessons with missing inputs, re-record demos for Demoable_Beats, re-render only changed/failing lessons, list re-rendered vs reused; `--force-scripts` prints LLM USD (2 dp) and ElevenLabs credits (whole number) and requires typed confirmation (no `--yes`)
    - User runs the command; the task only writes code
    - _Requirements: 32.9, 32.10, 32.12, 32.15_

  - [x]* 18.19 Write visual pipeline example tests
    - `tests/visuals/test_visual_examples.py`: golden render hash per Visual type, missing-icon fallback, Brand_Kit failure, frame-diff on a 3-second synthetic MP4, rerender dry run with fixture scripts, cost-confirmation decline changes nothing
    - _Requirements: 31.19, 31.20, 32.4, 32.9, 32.10, 32.15_

- [x] 19. Checkpoint - Pacing and visuals
  - Ensure all tests pass, ask the user if questions arise.

- [x] 20. Frontend: auth, public pages and billing
  - [x] 20.1 Frontend tooling
    - `frontend/package.json`: add pinned devDependencies `fast-check` (e.g. `3.23.2`), `@axe-core/playwright` and `@playwright/test` (exact versions, no `^`/`~`); `frontend/vite.config.ts` and `frontend/tsconfig.json`: `@brandkit` alias to `discovery/brand_kit.json`
    - User runs `npm install` to refresh `package-lock.json`
    - _Requirements: 14.2, 23.6, 28.1_

  - [x] 20.2 AuthContext, API client and RequireAccess
    - `frontend/src/api/client.ts`: credentials include, `X-CSRF-Token` header from the CSRF cookie, 401 → single refresh attempt, error envelope parsing (402 plan ref, 403 codes)
    - `frontend/src/auth/AuthContext.tsx`: access token in memory only, no `sessionStorage`, refresh via cookie, sign-out event other contexts can subscribe to
    - `frontend/src/auth/RequireAccess.tsx` calling `GET /api/access/check` before rendering and redirecting to sign-in, verify-pending, pricing, MFA enrolment or legal acceptance; replace `RequireAuth.tsx` usages
    - _Requirements: 6.3, 7.5, 7.11, 17.9, 18.6, 18.11, 19.3, 22.7_

  - [x] 20.3 Public pages and legal footer
    - `frontend/src/pages/public/`: landing, sign-in, sign-up (per-field errors, keeps email/display name, clears password, legal checkboxes), verify-pending (resend), verify, reset request, reset, `/legal/:type` (version + effective date), legal acceptance page; `frontend/src/components/LegalFooter.tsx` on every layout (public layout and `frontend/src/components/Layout.tsx`); `CookieBanner.tsx` only when analytics is enabled (accept/reject, nothing pre-selected); register routes in `frontend/src/App.tsx`
    - _Requirements: 5.1, 5.6, 5.7, 5.9, 6.3, 6.6, 6.7, 22.5, 22.6, 22.8, 22.10_

  - [x] 20.4 MFA and session pages
    - `frontend/src/pages/account/`: MFA enrolment (QR + code, recovery codes shown once), MFA challenge, recovery-code entry, disable MFA, Sessions list (device, approximate location, last used, current marker, revoke); routes in `frontend/src/App.tsx`
    - _Requirements: 17.4, 17.5, 17.9, 17.10, 18.7, 18.8_

  - [x] 20.5 Pricing, catalogue, checkout return and my courses
    - `frontend/src/pages/billing/`: pricing (valid plans only, "no plans" message, catalogue cards with required fields and alt text, already-have-access message, checkout errors), checkout return pending page (polls every 2 s, confirmed within 10 s of activation, still-processing message + Support_Handoff after 10 min), cancel message, manage billing (portal or no-history message), subscription end date; my courses list; routes in `frontend/src/App.tsx`
    - _Requirements: 8.2, 8.6, 8.7, 8.8, 8.9, 8.10, 9.4, 9.8, 10.2, 10.3, 10.4_

  - [x] 20.6 Program_Builder estimate, confirmation and paused runs
    - `frontend/src/runs/`: estimate step showing Credits and balance with explicit confirm, shortfall and negative-balance messages with Credit packs, cap messages with reset date, paused-run approval/decline, cancelled-run summary
    - _Requirements: 9.6, 11.1, 11.3, 11.5, 11.6, 11.10, 11.11_

  - [x] 20.7 Escaped text rendering helper
    - `frontend/src/components/SafeText.tsx` (text nodes only) and replace any `dangerouslySetInnerHTML` use for user/Assistant/support text with it
    - _Requirements: 19.9, 26.8_

  - [x]* 20.8 Write property test for escaped rendering
    - **Property 65: Escaped rendering**
    - **Validates: Requirements 19.9, 26.8**
    - File: `frontend/src/components/SafeText.property.test.tsx` (fast-check)

- [x] 21. Frontend: Video_Player speed control
  - [x] 21.1 VideoPlayer with playback speed
    - `frontend/src/courses/speed.ts` (`SPEEDS = [0.75, 1, 1.25]`, `initialSpeed(stored)` fallback to 1), `frontend/src/api/preferences.ts`, `frontend/src/courses/VideoPlayer.tsx` (listbox speed menu with `aria-haspopup="listbox"`, `aria-label="Playback speed"`, value in label, polite live announcement, Enter/Space/arrows/Escape, visible focus; sets `playbackRate` and `preservesPitch = true` without seeking; `<track>` captions; save via PUT with non-blocking toast on failure); use it on the course detail page with signed media URLs
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7, 7.6_

  - [x]* 21.2 Write property test for playback speed fallback
    - **Property 10: Playback speed fallback**
    - **Validates: Requirements 4.1, 4.5**
    - File: `frontend/src/courses/speed.property.test.ts` (fast-check)

  - [x]* 21.3 Write VideoPlayer component tests
    - `frontend/src/courses/VideoPlayer.test.tsx`: keyboard operation, ARIA name/value, announcement, position and play state preserved, failed save toast
    - _Requirements: 4.2, 4.4, 4.6_

- [x] 22. Frontend: colourful Menu_Icons
  - [x] 22.1 Menu_Icon registry and tile component
    - `frontend/src/components/layout/menuIcons/brandTokens.ts` (from `@brandkit`), `registry.ts` (`NavItemId → {glyph, fill}` with Brand_Kit colour keys), `MenuIcon.tsx` (28 px tile, 8 px radius, 16 px glyph, 2 px stroke, inline SVG gradient, `aria-hidden`, `focusable="false"`, glyph colour chosen by contrast, error boundary placeholder tile), `glyphs/` SVG components, `CREDITS.json`
    - _Requirements: 14.1, 14.2, 14.3, 14.5, 14.8, 14.11_

  - [x] 22.2 Sidebar collapse, tooltips and active indicator
    - `frontend/src/components/Layout.tsx` and `frontend/src/components/layout/navigation.ts`: Menu_Icon on every item, collapse toggle, collapsed `aria-label` + tooltip (opens ≤300 ms, persists on hover/focus, Escape closes), 4 px active indicator bar + `font-semibold`, no transitions under `prefers-reduced-motion`
    - _Requirements: 14.1, 14.5, 14.6, 14.7, 14.9_

  - [x]* 22.3 Write Menu_Icon contrast tests
    - `frontend/src/components/layout/menuIcons/contrast.test.ts`: tile vs sidebar background and glyph vs gradient at 11 sample points, in all states
    - _Requirements: 14.4, 14.7_

  - [x] 22.4 Menu icon CI checker
    - `scripts/check-menu-icons.mjs`: fail when a nav item lacks an icon, a credits entry is incomplete, glyphs repeat, fills repeat within a section, or a colour is not in the Brand_Kit; name each offender
    - _Requirements: 14.1, 14.2, 14.8, 14.10_

- [x] 23. Frontend: privacy settings, Admin_Console and Assistant widget
  - [x] 23.1 Privacy settings page
    - `frontend/src/pages/privacy/PrivacySettings.tsx`: PII categories with purpose and retention, re-auth dialog (password + MFA), export request/status/download (disabled while pending), deletion with irreversible confirmation, consent withdrawal when analytics is enabled; route in `frontend/src/App.tsx`
    - _Requirements: 21.1, 21.2, 21.6, 21.7, 21.9, 22.6_

  - [x] 23.2 Admin_Console pages
    - `frontend/src/pages/admin/`: user search (masked, reveal), role change, deactivate, Entitlement grant/revoke, Credit adjust (field errors keep values), billing review, alerts with acknowledge, emergency revoke-all and JWT rotation (re-auth + MFA), audit list and verify, cost reports, caps; routes in `frontend/src/App.tsx`
    - _Requirements: 9.10, 13.1, 13.3, 13.5, 13.7, 20.5, 23.1, 23.2, 23.7, 23.9, 28.8, 28.12_

  - [x] 23.3 Assistant widget
    - `frontend/src/assistant/`: `AssistantContext.tsx` (panel state and conversation persist across routes, cleared on sign-out), `Launcher.tsx` (fixed position, accessible name and expanded state), `Panel.tsx` (non-modal, focus to input on open, Escape/close return focus, minimise control, AI notice + privacy link pinned above input, reflow at 320 px/200% zoom), `sse.ts` (streamed text, final `done` replaces text, `fallback`, 30 s timeout restoring input), polite live region announcing the full reply once, actions as `<button>` navigating via the router, sources as links, `SupportForm.tsx` (transcript consent unticked by default, keeps values on failure); mount in root `frontend/src/App.tsx` outside route layouts
    - _Requirements: 24.1, 24.2, 24.3, 24.4, 24.5, 24.6, 24.7, 25.5, 25.6, 26.8, 27.3, 27.7, 27.8, 27.9, 27.10, 28.11_

  - [x]* 23.4 Write Assistant widget component tests
    - `frontend/src/assistant/Assistant.test.tsx`: keyboard and focus flow, live region, persistence across routes, sign-out clearing, timeout restores input, plain-text rendering
    - _Requirements: 24.2, 24.3, 24.6, 24.7, 26.8_

- [x] 24. Checkpoint - Frontend
  - Ensure all tests pass, ask the user if questions arise. (User runs `npx vitest --run` and `npx tsc --noEmit` in `frontend/`.)

- [x] 25. CI pipeline and supply-chain checks
  - [x] 25.1 CI workflow
    - `.github/workflows/ci.yml` (create if absent): backend tests (pytest + Hypothesis `ci` profile), frontend tests and `tsc`, a11y, `pip-audit` (fail on high/critical with fix), `npm audit --audit-level=high` filtered to fixable, `trivy image` per built image, `gitleaks` over the commit range and `frontend/dist` with redacted output, pins, PII inventory, menu icons, OpenAPI bounds, runbook freshness, production secret check against `.env.production.example` (must fail), Assistant adversarial set; no `continue-on-error`, scanner errors fail the build
    - _Requirements: 14.10, 15.2, 15.6, 16.8, 23.4, 23.5, 23.8, 26.6, 28.1, 28.9_

  - [x] 25.2 Pin checker and pinned dependencies
    - `scripts/check_pins.py`: requirements files pinned with hashes, `package-lock.json` present, no `^`/`~` in `frontend/package.json`, Dockerfile `FROM` tags not `latest` or major-only; names each offender
    - Remove ranges from `frontend/package.json`; pin `FROM` tags in `Dockerfile` and `frontend/Dockerfile`; user runs `pip-compile --generate-hashes` to regenerate hashed requirements
    - _Requirements: 23.6_

  - [x] 25.3 PII inventory checker
    - `scripts/check_pii_inventory.py`: load SQLAlchemy metadata, require `info={"pii"}` on heuristic-matching columns, require each PII column, egress client and storage location to be listed under its category, fail on empty attributes or missing Glossary categories, naming each
    - _Requirements: 15.1, 15.2, 15.6_

  - [x] 25.4 OpenAPI bounds checker
    - `scripts/check_openapi_bounds.py`: walk the generated OpenAPI schema and fail on any string without `maxLength`, number without min/max or array without `maxItems`
    - _Requirements: 19.4_

  - [x] 25.5 Incident-response runbook and freshness check
    - `docs/security/incident_runbook.md` with `last_reviewed` front matter, roles and contact routes, severity classes, containment (revoke-all, JWT rotation), investigation (audit chain verification), user notification and 72-hour authority notification; `scripts/check_runbook_freshness.py` failing when `last_reviewed` is older than 12 months
    - _Requirements: 23.3_

  - [x]* 25.6 Write automated accessibility checks
    - `frontend/e2e/a11y.spec.ts` + `frontend/playwright.config.ts`: axe checks for zero WCAG 2.1 A/AA violations on sign-up, sign-in, MFA, pricing, checkout return, catalogue, Admin_Console, privacy settings, Sidebar, Video_Player controls and Assistant
    - _Requirements: 14.4, 24.4, 28.1_

  - [x]* 25.7 Write non-functional measurement harnesses
    - `lighthouserc.json` (Req 28.2 throttling, 10 runs per Public_Page), `tests/perf/locustfile.py` (Access_Gate overhead), `scripts/measure_assistant_latency.py` (first-token p95 over 100 messages); the user runs these before release
    - _Requirements: 28.2, 28.3, 28.5_

- [x] 26. Deployment configuration and docs
  - [x] 26.1 Caddy and production compose
    - Caddyfile used by `docker-compose.prod.yml`: `tls { protocols tls1.2 tls1.3 }`, HSTS `max-age=31536000; includeSubDomains`, automatic HTTP→HTTPS, no direct `storage/` route; `docker-compose.prod.yml`: new secret env vars, Postgres/storage/backup volumes on the LUKS mount path, Celery beat service, Redis required
    - _Requirements: 16.1, 16.2, 16.7, 7.6_

  - [x] 26.2 Ops verification script and deployment guide
    - `scripts/ops/verify_encryption.sh` (`testssl.sh` TLS check, raw-read grep for a known test email on the volume image and a restic backup)
    - Update `DEPLOYMENT_GUIDE.md`: new secrets, LUKS2 volume and restic setup, migration order (0005–0010 → `ddi-ai security migrate-pii` → verify → 0011), bootstrap admin, GeoLite2 database, operator-supplied config (plans, caps, legal docs, KB content, CORS origins), Stripe webhook endpoint
    - _Requirements: 5.3, 16.1, 16.2, 16.3_

- [x] 27. Integration tests against Postgres and Redis
  - [x]* 27.1 Write cross-worker revocation test
    - `tests/integration/test_revocation_cross_worker.py`: revocation visible on a second API worker process within 1 s
    - _Requirements: 18.5_

  - [x]* 27.2 Write webhook acknowledgement latency test
    - `tests/integration/test_webhook_ack_latency.py`: 200 within 5 s with a slow processor, retries after acknowledgement
    - _Requirements: 28.4, 28.10_

  - [x]* 27.3 Write sign-in timing comparability test
    - `tests/integration/test_signin_timing.py`: 100 attempts per failure type, medians within 50 ms
    - _Requirements: 17.8_

  - [x]* 27.4 Write DB concurrency tests
    - `tests/integration/test_concurrency_db.py`: concurrent sign-ups for one email create one account; concurrent reservations never exceed balance (DB variants of Properties 31 and 48)
    - _Requirements: 5.8, 11.2_

- [x] 28. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise. (User runs backend, frontend and integration suites.)

## Notes

- Tasks marked with `*` are optional and can be skipped for a faster MVP. Task 14.10 (adversarial set) and 7.18 (updating replaced-behaviour tests) are not optional because Req 26.6 and Req 28.9 require them.
- Every property test uses Hypothesis (`@settings(max_examples=100)` minimum) or fast-check (`numRuns: 100`) and carries the tag comment `# Feature: paid-access-security-and-assistant, Property N: <title>` (or `// …` in TypeScript).
- Sub-agents only edit files. The user runs `alembic upgrade`, `ddi-ai security migrate-pii`, `pip-compile --generate-hashes`, `npm install`, test suites and the re-render command.
- Operator-supplied values (plans, caps, `usd_per_credit`, SMTP, legal documents, KB content, CORS origins, GeoLite2 database, LUKS volume) have no defaults; production startup refuses to run without them.
- The three design conflict resolutions (webhook ack-after-durable-store, audit anchor after purge, deterministic plus key-gated live adversarial runs) are reflected in tasks 9.9, 3.5/13.5 and 14.10.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1", "1.4", "6.1"] },
    { "id": 1, "tasks": ["1.2", "1.5", "3.1", "3.3", "3.7", "4.1", "4.3", "4.6", "4.9", "4.11", "6.2"] },
    { "id": 2, "tasks": ["1.3", "2.1", "3.2", "3.4", "3.8", "4.2", "4.4", "4.5", "4.7", "4.8", "4.10", "6.3", "16.1", "17.1"] },
    { "id": 3, "tasks": ["2.2", "2.3", "6.4", "7.1", "16.2", "16.3", "17.2", "17.3", "17.4", "17.6"] },
    { "id": 4, "tasks": ["2.4", "3.5", "6.5", "6.7", "7.2", "7.3", "7.5", "7.9", "7.11", "9.1", "16.4", "16.5", "16.6", "16.7", "17.5", "17.7", "17.8"] },
    { "id": 5, "tasks": ["2.5", "3.6", "6.6", "6.8", "6.9", "7.4", "7.6", "7.7", "7.10", "7.12", "9.2", "9.3", "9.7", "14.1", "16.8", "16.11", "17.9", "17.10"] },
    { "id": 6, "tasks": ["2.6", "7.8", "7.13", "9.4", "9.5", "9.6", "14.2", "16.9", "16.10", "16.12", "17.11", "17.12", "17.16"] },
    { "id": 7, "tasks": ["2.7", "3.10", "7.14", "7.15", "7.16", "9.8", "14.3", "14.4", "16.13", "16.14", "17.13", "17.14", "17.15", "17.17"] },
    { "id": 8, "tasks": ["2.8", "3.9", "7.17", "9.9", "14.5", "14.6", "16.15", "18.1", "18.4", "18.8"] },
    { "id": 9, "tasks": ["7.18", "7.19", "9.10", "9.11", "9.12", "9.13", "14.7", "14.8", "18.2", "18.3", "18.5", "18.6", "18.7", "18.9", "18.10", "18.11", "18.13"] },
    { "id": 10, "tasks": ["9.14", "11.1", "11.5", "13.1", "18.12", "18.14", "18.15", "20.1"] },
    { "id": 11, "tasks": ["9.15", "10.1", "10.3", "11.2", "11.3", "11.4", "11.6", "13.2", "13.4", "13.5", "18.16", "18.17", "20.2", "20.7", "22.1"] },
    { "id": 12, "tasks": ["10.2", "10.4", "10.5", "10.6", "10.7", "10.8", "13.3", "13.6", "13.9", "18.18", "20.3", "20.8", "21.1", "22.4"] },
    { "id": 13, "tasks": ["10.9", "11.7", "13.8", "18.19", "20.4", "21.2", "21.3", "22.2", "22.3"] },
    { "id": 14, "tasks": ["13.7", "20.5"] },
    { "id": 15, "tasks": ["14.9", "20.6", "23.1"] },
    { "id": 16, "tasks": ["14.10", "23.2"] },
    { "id": 17, "tasks": ["23.3"] },
    { "id": 18, "tasks": ["23.4", "25.1", "25.2", "25.3", "25.4", "25.5", "26.1", "26.2"] },
    { "id": 19, "tasks": ["25.6", "25.7", "27.1", "27.2", "27.3", "27.4"] }
  ]
}
```
