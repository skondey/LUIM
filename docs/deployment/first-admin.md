# First-admin bootstrap

This runbook creates the first Luim Admin after the database migrations have completed. The confirmed operator email is:

```text
kondey@desertdiamondinc.com
```

The password is supplied by the operator at bootstrap time. Never record it in this document, source control, deployment output, logs, URLs, browser storage, or frontend configuration.

## Preconditions

Complete these checks before bootstrapping:

- The production configuration passes the strict validation check.
- The database migrations and PII migration have completed successfully.
- The API container can reach the production database and has the server-side encryption and index keys.
- A recoverable database backup exists before any production data change.
- The operator is using a protected shell or deployment console, and the terminal session is not being recorded with input.

## Interactive bootstrap (preferred)

Run the existing CLI inside the API container:

```bash
dc exec api luim admin bootstrap --email kondey@desertdiamondinc.com
```

The command requires the operator-supplied email and accepts no password option. Do not add `--password`, put a password in the command history, or pipe a password into the command. The CLI prompts for the password with hidden input and asks for confirmation. The password policy and breach check run before the database write.

The bootstrap implementation performs the active-Admin check, account insert, and `auth.bootstrap_admin` audit append transactionally. Database-level serialization means concurrent bootstrap attempts can create at most one active Admin. A pre-existing active Admin or account with the supplied email is refused without changing that account. An audit-write failure rolls back the account insert.

A successful CLI response contains only the new account identifier and the MFA reminder. It must not contain the password, password hash, email address, encryption keys, database URL, or any other secret.

## Verify the result and audit trail

After the command succeeds, verify all of the following through the protected Admin Console or an authenticated server-side operational channel:

1. The account for `kondey@desertdiamondinc.com` is the intended active Admin.
2. Exactly one active Admin exists. Do not use a client-supplied role or ownership value for this check.
3. The audit list contains one successful `auth.bootstrap_admin` entry for the new account. The entry should identify the account by ID and identify the source as `cli`; it must not contain the email or password.
4. The audit chain verification succeeds.

The Admin API provides the checks after sign-in:

```text
GET  /api/admin/audit?action=auth.bootstrap_admin
POST /api/admin/audit/verify
```

The audit verification response must report `ok: true`. Keep the redacted response or request ID as deployment evidence, not credentials or session cookies. If the audit entry is missing, the chain does not verify, or the active-Admin count is unexpected, stop and investigate before enrolling MFA or enabling normal access.

## MFA enrollment

Sign in with the bootstrap-created Admin and complete MFA enrollment immediately, before normal signed-in access:

1. Start the Admin sign-in flow with the operator-supplied password.
2. Use the restricted MFA-enrollment session if the application requests enrollment before full access.
3. Enroll a TOTP authenticator and confirm the current code.
4. Store the one-time recovery codes in the approved password manager or secret vault. Do not put them in source control, tickets, logs, deployment output, or frontend variables.
5. Confirm that a new sign-in requires MFA and that the Admin Console and audit verification remain available.

## One-time startup fallback

Use startup bootstrap only for an isolated first start when an interactive shell is unavailable. Configure both values on the backend only:

- `auth.bootstrap_admin_email=kondey@desertdiamondinc.com` in the backend configuration.
- `BOOTSTRAP_ADMIN_PASSWORD` as a protected backend runtime secret.

The startup path reuses the same transactional bootstrap implementation. It must not be configured in a frontend build or in any `VITE_*` variable. Do not print the secret while loading it, and do not place it in a committed `.env` file.

After the Admin is created and the audit and MFA checks pass:

1. Remove `auth.bootstrap_admin_email` from the backend configuration.
2. Delete or disable `BOOTSTRAP_ADMIN_PASSWORD` in the backend secret manager.
3. Restart the production backend.
4. Verify that startup does not create another Admin and that the original Admin remains active.
5. Confirm that the removed value is absent from deployment manifests, runtime environment listings, logs, backups, and operator evidence.

The startup email and password are one-time bootstrap inputs. Retaining them after the next production restart weakens the deployment boundary and is not an acceptable steady-state configuration.

## Secret-manager rules

Keep all backend secrets in the selected deployment platform's server-side secret manager or an equivalent protected runtime scope. This includes the bootstrap password when the one-time startup fallback is used, database and Redis credentials, SMTP credentials, signing keys, encryption keys, provider keys, MFA recovery codes, and any Supabase service-role credentials.

Frontend build configuration may contain only approved non-secret `VITE_*` values, such as the public API origin. Never put the bootstrap email/password pair, `BOOTSTRAP_ADMIN_PASSWORD`, database URLs, Supabase credentials, Redis credentials, signing keys, encryption keys, MFA secrets, or recovery codes in `VITE_*` variables. These values must never reach the browser bundle.

Rotate or remove temporary bootstrap-related secret references after completion. When reporting the procedure, record the command, timestamp, account ID, audit verification result, MFA enrollment result, and cleanup confirmation without recording the password or any secret value.
