---
last_reviewed: 2026-11-02
review_interval_months: 12
owner: <incident lead name>
---

# Incident-response runbook

Covers security incidents on the DDI-Ai platform: account or Admin takeover,
token or key leaks, personal-data breaches, Audit_Log tampering, payment or
webhook abuse and compromised dependencies (Req 23.3).

Placeholders in `<angle brackets>` are filled in by the operator. Do not
commit real passwords, tokens or keys to this file.

`scripts/check_runbook_freshness.py` fails CI when `last_reviewed` above is
more than 12 months old. Review this runbook at least every 12 months and
after every SEV1 or SEV2 incident. Update `last_reviewed` when the review is
done.

## 1. Roles and contact routes

One person can hold more than one role in a small team. The Incident Lead
must always be named.

| Role | Responsibilities | Named person | Contact route |
| --- | --- | --- | --- |
| Incident Lead | Declares the incident and its severity, owns the timeline and decisions, and closes the incident | `<name>` | `<on-call email>`, `<on-call phone>` |
| Security Engineer | Containment and investigation, evidence preservation | `<name>` | `<security email>`, `<on-call phone>` |
| Platform Admin | Runs the Admin_Console emergency actions (needs an Admin account with MFA) | `<name>` | `<admin email>`, `<on-call phone>` |
| Data Protection Officer / Privacy Lead | Assesses the risk to people and decides on user and authority notification | `<name>` | `<DPO email>` |
| Communications Lead | Writes user notices and the status page | `<name>` | `<comms email>` |
| Legal counsel | Advises on notification duties and contracts | `<name>` | `<legal email>` |

External contacts:

| Party | Contact route |
| --- | --- |
| Supervisory authority (data protection) | `<authority name>`, `<breach-report URL or email>` |
| Hosting provider | `<hosting provider support route>` |
| Payment_Provider (Stripe) | `<payment provider security contact>` |
| LLM / voice providers | `<provider security contacts>` |
| Users | `<support email>`, in-app notice, `<status page URL>` |

Incident channel (out-of-band, not on the platform itself): `<incident chat channel>`.
Backup channel if it is unavailable: `<backup channel, e.g. phone bridge>`.

## 2. Severity classes

| Class | Examples | Response |
| --- | --- | --- |
| SEV1 Critical | Confirmed personal-data breach; leaked JWT signing key or `JWT_SECRET`; Admin account takeover; Audit_Log hash chain verification fails; active attacker in the platform | Incident Lead engaged within `<15 minutes>`; containment starts at once; DPO informed at once |
| SEV2 High | Suspected breach under investigation; anomaly alerts with signs of real abuse (failed sign-in bursts, refresh-token reuse, export bursts, webhook signature failures); leaked provider API key | Incident Lead engaged within `<1 hour>`; DPO informed the same day |
| SEV3 Medium | One user account compromised and contained; vulnerability with a fix available but not exploited | Handled within `<1 business day>` |
| SEV4 Low | Policy or hardening finding with no exposure | Ticket in the normal backlog |

Raise the class as soon as new facts justify it. Never lower it without
the Incident Lead's decision recorded in the timeline.

## 3. Detection and declaring an incident

Sources:

- Anomaly alerts (Req 23.1): Admin email and `GET /api/admin/alerts`.
  Acknowledge with `POST /api/admin/alerts/{id}/acknowledge` once someone owns it.
- Operations alerts in `docs/RUNBOOK.md` (Prometheus).
- CI vulnerability and secret scans.
- Reports from users, providers or researchers to `<security email>`.

On declaring:

1. Open the incident log in `<incident tracker>` and record **T0**, the UTC
   time the team became aware of a likely personal-data breach. The 72-hour
   authority deadline (section 7) counts from T0.
2. Assign the roles in section 1 and set the severity class.
3. Record every action with its UTC time, who did it and the result.

## 4. Containment

All `/api/admin/*` calls need an Admin access token (`Authorization: Bearer <access token>`)
or the Admin's session cookie with the `X-CSRF-Token` header. Every action,
accepted or refused, is written to the Audit_Log.

### 4.1 One account

- Deactivate it: `POST /api/admin/users/{user_id}/deactivate` with
  `{"reason": "<10-500 characters, no PII>"}`. This revokes the user's
  Sessions. The last active Admin and your own account cannot be deactivated.
- Remove a wrongly granted role: `PUT /api/admin/users/{user_id}/role`.
- Revoke an Entitlement obtained by fraud: `POST /api/admin/entitlements/{entitlement_id}/revoke`.
- A user can revoke one of their own Sessions with `DELETE /api/me/sessions/{session_id}`.

### 4.2 Revoke all Sessions (Req 23.2)

Use when:

- session cookies or tokens may have been stolen from more than one user
  (for example an XSS finding, a leaked log or database backup, or a
  compromised reverse proxy);
- an Admin account was taken over;
- together with a key rotation (4.3) after a signing-key leak.

Every user, the acting Admin included, is signed out and must sign in again.

Steps:

1. Re-authenticate with password and MFA code (valid 5 minutes, bound to
   your Session): `POST /api/privacy/reauth` with `{"password": "...", "code": "<TOTP code>"}`.
2. `POST /api/admin/security/revoke-all-sessions` with `{"confirm": true}`.
3. Check the answer: `sessions_revoked` is the count and `recorded` says
   whether the Audit_Log entry `admin.revoke_all_sessions` was written.
4. Check the entry's `propagated` detail (`GET /api/admin/audit?action=admin.revoke_all_sessions&limit=1`).
   If it is `false`, Redis was not updated and access tokens issued before
   the action may stay valid until they expire. Restore Redis, then run the
   action again.
5. A `503 revoke_failed` answer means the revocation was not committed: retry.

### 4.3 Rotate the JWT signing key (Req 23.7)

Use when:

- the signing key, `JWT_SECRET`, the key store or a backup containing them
  may have leaked;
- someone with access to the keys leaves the team;
- as a routine rotation on the schedule `<rotation schedule>`.

New tokens are signed with the new key. The previous key keeps verifying
tokens for the grace period (Req 16.6), so a leaked key alone stays usable
for that time. After a confirmed leak, rotate and then revoke all Sessions (4.2).

Steps:

1. Re-authenticate as in 4.2 step 1.
2. `POST /api/admin/security/rotate-jwt-key` with `{"confirm": true}`.
3. The answer holds only the new `kid` (never key material). Note the `kid`
   in the incident log. A `503 rotation_failed` answer means nothing changed: retry.
4. If `JWT_SECRET` itself leaked, replace it in the secret store
   (`.env.production` on the server, never in git) and redeploy: it seeds key `env-1`.

### 4.4 Other containment

- Rotate leaked provider credentials (Payment_Provider, LLM, voice, mail,
  storage) in the provider consoles, then update the secret store and redeploy.
- Block abusive source addresses at the reverse proxy (Caddy) or the host firewall.
- Take a database and storage backup before changing data
  (`scripts/backup.sh`, see `docs/BACKUP_RECOVERY.md`) and keep it as evidence.
- Do not delete logs, Audit_Log rows or affected files.

## 5. Investigation

1. **Verify the Audit_Log hash chain (Req 20.5):** `POST /api/admin/audit/verify`.
   The answer is `{"ok", "verified", "failed_seq", "reason"}`.
   - `ok: true`: `verified` entries recomputed correctly.
   - `ok: false`: treat as SEV1 tampering. Entries from `failed_seq` on are
     untrusted. Compare them with the latest backup and record `failed_seq`
     and `reason` in the incident log.
   Run it at the start of the investigation and again before closing.
2. **Read the Audit_Log:** `GET /api/admin/audit` with `limit` (1-500),
   `before_seq` for paging and the filters `action`, `actor_id` and
   `target_id`. Useful actions: `admin.*` (role changes, deactivations,
   Entitlement and Credit changes, email reveals, `admin.revoke_all_sessions`,
   `admin.rotate_jwt_key`), `session.revoked_all` and the `auth.*` entries.
3. **Review alerts:** `GET /api/admin/alerts?include_acknowledged=true`.
4. **Application logs:** match requests by the `X-Request-ID` response header.
   Logs are redacted, so they hold user ids, not email addresses.
5. **Scope the breach:** which PII categories (`docs/privacy/pii_inventory.yaml`),
   how many users, which time window, and whether data was encrypted with keys
   that stayed safe. Record user ids only, never addresses, in the incident log.
6. Keep the evidence (backups, log exports, the incident log) under
   `<evidence storage location>` with restricted access.

## 6. Notifying affected users

When a personal-data breach is likely to put people's rights and freedoms at
high risk, tell the affected users **without undue delay**. The DPO decides,
and the decision and its reasons go in the incident log either way.

The notice, in plain language, states:

- what happened and when, as far as known;
- which of their data is affected;
- the likely consequences;
- what we did and are doing about it;
- what they should do (for example sign in again, change the password,
  watch for phishing);
- the contact route `<support email>`.

Send it by email to the account address and as an in-app notice. Do not put
other users' data in a notice. Template: `<notice template location>`.

## 7. Notifying the supervisory authority (72 hours)

For a personal-data breach, notify the supervisory authority **within 72
hours of T0** (section 3), unless the DPO records that the breach is unlikely
to result in a risk to people. If the 72 hours pass, notify anyway and give
the reasons for the delay.

Send to `<authority name>` via `<breach-report URL or email>`:

- the nature of the breach, the categories and approximate numbers of people
  and records concerned;
- the DPO's name and contact route;
- the likely consequences;
- the measures taken or proposed, including steps to limit harm.

If not everything is known yet, send what is known within 72 hours and send
the rest in phases. Record every breach in the internal breach register
`<breach register location>`, including the ones not notified.

## 8. Recovery and closing

1. Confirm the cause is removed (patched, credentials rotated, access removed).
2. Run `POST /api/admin/audit/verify` again and record the result.
3. Restore service and watch the alerts for `<48 hours>`.
4. The Incident Lead closes the incident in the incident log.
5. Hold a blameless review within `<10 business days>` for SEV1 and SEV2:
   timeline, cause, what worked, follow-up actions with owners. Update this
   runbook and its `last_reviewed` date.
