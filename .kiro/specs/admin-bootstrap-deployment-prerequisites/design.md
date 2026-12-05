# Design Document: Admin Bootstrap Deployment Prerequisites

## Overview

This design adds a narrow production deployment boundary around behavior that already exists in LUIM. The existing strict configuration checks, transactional bootstrap service, hidden password prompt, startup fallback, `/ready` endpoint, PII migration command, and secret scanner remain the sources of truth. New work is limited to making the production env-file path explicit, providing a non-secret preflight entry point, enforcing the deployment sequence in the canonical runbook, and adding verification tests for command ordering and secret exposure.

The workflow supports three documented targets:

- Provider-neutral Compose with externally managed PostgreSQL, Redis, and durable object storage.
- The existing single-VPS Compose deployment.
- Local Windows commands run from the repository root through `.venv\\Scripts\\python.exe`.

The workflow does not move secrets into source control, add a public Admin-registration route, change account semantics, or refactor unrelated deployment files.

## Existing Behavior to Preserve

- `luim.config.loader.load_config(..., strict=True)` and `AppConfig.strict_problems()` identify production configuration failures by setting name.
- `luim.security.secrets_check` rejects empty, placeholder, malformed, and insufficient production secrets without formatting their values.
- `luim.cli.main.admin_bootstrap` accepts `--email`, obtains the password with a hidden confirmation prompt, applies password policy before database work, and prints only a non-secret account identifier and MFA reminder.
- `luim.accounts.bootstrap.bootstrap_admin` owns uniqueness, password/breach validation, account creation, and the `auth.bootstrap_admin` audit transaction.
- `run_startup_bootstrap` is an exceptional backend-only fallback and uses the same bootstrap service.
- API startup installs log redaction and does not expose bootstrap password values to the frontend.
- `docker-compose.provider-neutral.yml` has no PostgreSQL or Redis service and uses external storage settings.

## Architecture

### 1. Production preflight boundary

Extend the existing `python -m luim.config.loader` command with an explicit `--env-file PATH` option. The option is passed to `read_environment()` and then to `load_config()` for the `prod` profile with strict checks enabled. The command must fail when the requested file is absent or unreadable instead of silently falling back to `.env` or the process environment.

The preflight output remains setting-oriented:

```text
[FAIL] prod strict checks failed:
  - DATABASE_URL: missing
  - LUIM_DATA_KEK: placeholder
```

It must never print values. Successful preflight returns zero. Any configuration or file error returns non-zero and occurs before the Compose `up` command.

The production env file path is retained as non-secret workflow state. Subsequent commands receive the same path; no secret value is copied into an argument, generated manifest, or diagnostic file.

### 2. Provider-neutral Compose environment boundary

Change the provider-neutral Compose anchor from a defaulted env file to a required explicit path:

```yaml
env_file:
  - ${LUIM_ENV_FILE:?set LUIM_ENV_FILE to the exact production env file}
```

The deployment invocation supplies both:

```text
docker compose --env-file <production-env-file> \
  -f docker-compose.provider-neutral.yml up -d --build
```

and a process environment value `LUIM_ENV_FILE=<production-env-file>`. The two paths must be identical. The Compose `--env-file` supplies interpolation values, while the service `env_file` supplies the same values to backend containers. Compose itself therefore stops before service creation when the path is missing or unreadable.

The Compose file continues to require `DATABASE_URL`, `REDIS_URL`, `S3_ENDPOINT`, `S3_BUCKET`, `S3_ACCESS_KEY`, and `S3_SECRET_KEY`, among other production settings. It continues to omit database, Redis, and object-storage provider containers and literal provider credentials.

A small command-construction helper may be added under `scripts/` if needed by the implementation. It must accept a path, validate it, set only the non-secret `LUIM_ENV_FILE` path control, and invoke Compose with an argument list rather than a shell command string. It must not become a second configuration loader.

### 3. Ordered deployment workflow

The canonical runbook defines the following gates. A command with a non-zero result stops the sequence and prevents later commands.

1. **Repository and env-file check**
   - Confirm the current working directory is the repository root.
   - Confirm the production env file is readable and excluded from source control.
   - On Windows, confirm `.venv\\Scripts\\python.exe` exists.
2. **Production preflight**
   - Run the strict production validator with the selected env-file path.
   - Do not start Compose when it fails.
3. **Backup gate for upgrades**
   - For an existing deployment, create and verify a recoverable database backup and application-storage backup before any migration.
   - Fresh installations may skip the upgrade backup only when the runbook identifies them as fresh and no existing data is at risk.
4. **Stack startup**
   - Invoke Compose with the explicit `--env-file` and the matching `LUIM_ENV_FILE` value.
   - Use the provider-neutral file for managed dependencies and the existing VPS files for the single-VPS target.
5. **Migration gate**
   - Run `alembic upgrade 0010`.
   - Run `luim security migrate-pii` until its report is complete.
   - Verify that all eligible plaintext PII counts are zero. A machine-readable report or an existing non-secret completion result is preferred over parsing secret-bearing output.
   - Only after verification, run `alembic upgrade head` so migration `0011` and later migrations apply.
6. **Readiness gate**
   - Poll the public or protected API `/ready` endpoint until it returns success, with a bounded timeout and no credential output.
   - Do not invoke either bootstrap entry point until readiness succeeds.
7. **First Admin**
   - Prefer `luim admin bootstrap --email <operator-email>` through the API container.
   - The CLI prompts for a hidden, confirmed password and accepts no password option or piped password.
   - Use startup bootstrap only when an interactive shell is unavailable and both backend-only inputs are supplied by a protected runtime secret scope.
8. **Post-bootstrap verification gate**
   - Verify the expected active Admin, exactly one active Admin, the successful `auth.bootstrap_admin` audit entry, and the audit chain.
   - Complete MFA enrollment before declaring normal signed-in access ready.
9. **Fallback cleanup gate**
   - If startup bootstrap was used, remove `auth.bootstrap_admin_email`, delete or disable `BOOTSTRAP_ADMIN_PASSWORD`, restart the backend, and verify the inputs are absent from manifests, runtime environment listings, logs, backups, and operator evidence.

The workflow records only non-secret evidence: command name, timestamp, account identifier, readiness result, audit verification result, MFA result, and cleanup result. It never records the password, secret URL, session cookie, or secret-manager response.

## Components and Interfaces

### Configuration loader

`luim.config.loader.main(argv, env)` gains:

- `--env-file PATH`: the selected dotenv file for the requested profile.
- Existing `--profile prod`, `--validate`, and `--strict` behavior.

The file check happens before configuration loading. `load_config()` keeps its existing programmatic `env_file` API. The CLI must pass the selected path rather than relying on the default `.env`.

### Compose invocation adapter

If a helper is introduced, its narrow interface is:

```python
def compose_args(env_file: Path, *compose_args: str) -> list[str]: ...

def run_compose(repo_root: Path, env_file: Path, *compose_args: str) -> int: ...
```

`compose_args()` validates that `env_file` is a regular readable file and returns an argv containing:

```text
docker compose --env-file <same-path> -f docker-compose.provider-neutral.yml <compose_args...>
```

The adapter sets `LUIM_ENV_FILE` to the same path in the child process environment. It does not pass secret values through `argv`, logs, or generated files. It does not silently choose `.env.production` when the operator supplied another path.

### Bootstrap adapters

No new account-creation path is introduced.

- The CLI adapter remains `luim.cli.main.admin_bootstrap` and calls `bootstrap_admin(..., source="cli")`.
- The startup adapter remains `run_startup_bootstrap(..., source="startup")`.
- Both adapters continue to use the same store, hasher, envelope, breach checker, uniqueness checks, transaction, and audit action.

The deployment workflow treats a refused startup bootstrap as a failed fallback configuration when an input is present but invalid. An already-existing active Admin remains a safe no-op for repeated startup after cleanup.

### Readiness and verification adapters

The workflow uses the existing `/ready` endpoint and existing Admin audit endpoints. A readiness helper may return only a status enum such as `ready`, `timeout`, or `dependency_failure`; it must not return response bodies containing configuration or provider details.

Post-bootstrap verification returns a redacted record:

```python
@dataclass(frozen=True)
class BootstrapVerification:
    active_admin_ok: bool
    audit_entry_ok: bool
    audit_chain_ok: bool
    mfa_ready: bool
```

Normal signed-in access is enabled only when the required checks are true. The account email may be used by a protected operator verification channel, but it is not written to deployment evidence or audit details by the bootstrap operation.

## Data Models

The workflow state is non-secret and can be represented as:

```python
@dataclass(frozen=True)
class DeploymentInputs:
    repo_root: Path
    production_env_file: Path
    compose_file: Path
    profile: Literal["prod"] = "prod"

@dataclass(frozen=True)
class MigrationResult:
    schema_0010_ok: bool
    pii_complete: bool
    plaintext_remaining: int
    head_ok: bool

@dataclass(frozen=True)
class CleanupVerification:
    manifests_clear: bool
    runtime_environment_clear: bool
    logs_clear: bool
    backups_clear: bool
    evidence_clear: bool
```

Secrets are intentionally absent from these models. The password exists only in the interactive prompt or protected backend secret scope and is consumed by the existing bootstrap service. The production env-file path is metadata, not a secret value.

The allowed workflow transitions are:

```text
unvalidated
  -> preflight_ok
  -> stack_ready
  -> migration_0010_ok
  -> pii_verified
  -> migration_head_ok
  -> api_ready
  -> admin_bootstrapped
  -> admin_audit_verified
  -> mfa_verified
  -> fallback_cleaned
```

A failed transition is terminal for that deployment attempt. In particular, `migration_0010_ok`, `pii_verified`, `migration_head_ok`, and `api_ready` are mandatory predecessors of bootstrap.

## Error Handling

- Missing or unreadable env files identify the file path and stop before Compose service creation.
- Invalid production settings identify setting names and a safe reason such as missing, empty, placeholder, or invalid. They never include values.
- Compose command failures report the command phase and exit status, not the command environment or rendered Compose configuration.
- Migration failures stop the workflow and prevent bootstrap. PII migration output contains counts and categories only.
- Readiness timeout reports the endpoint phase and timeout, not response bodies or URLs containing credentials.
- CLI password argument attempts fail through normal argument parsing or an explicit rejection before the store is called. Piped stdin is not read as a password.
- Startup fallback logs only setting names and stable refusal codes. It does not log the password, hash, email value, environment dump, or secret object representation.
- Cleanup is idempotent. Removing an already-removed startup input is success; finding either input after cleanup is failure.
- The secret scan checks tracked deployment files, documentation, examples, Compose files, test fixtures, generated frontend output when present, process-argument captures, logs, audit entries, exception text, and runtime diagnostics. It reports file/channel names and line numbers only, never matching content.
- Test-only values are generated in temporary runtime data. They are never committed as fixtures or embedded in documentation.

## Documentation Reconciliation

`docs/deployment/first-admin.md` remains the complete first-Admin runbook and is the preferred procedure. `DEPLOYMENT_GUIDE.md` is updated to link to it and to present the full dependency order rather than a shorter sequence that starts the stack and bootstraps before readiness.

Deployment documentation must:

- Label provider-neutral Compose, single-VPS, and local Windows commands separately.
- Show the exact explicit `--env-file` usage and matching `LUIM_ENV_FILE` path without showing a value.
- Show Windows commands from the repository root using `.venv\\Scripts\\python.exe`.
- Put backup, migration, PII verification, readiness, bootstrap, audit verification, MFA, and fallback cleanup in order.
- State that public registration creates Learners and is never the first-Admin procedure.
- Mark any retained legacy registration wording obsolete and link to the Bootstrap CLI or fallback runbook.
- Contain no password, generated credential, credential-bearing connection string, or real secret.

## Testing Strategy

### Unit and property tests

- Extend configuration loader tests for explicit env-file selection, missing-file failure, strict setting-only diagnostics, and non-zero status.
- Add command-construction tests for matching Compose `--env-file` and `LUIM_ENV_FILE` paths, no shell interpolation, and repository-root working directory.
- Extend existing bootstrap tests in `tests/accounts/test_bootstrap.py` for CLI/startup equivalence, password-policy-before-write, no partial state, and output/log redaction.
- Add workflow tests with fake subprocess and readiness adapters to verify migration and readiness gates.
- Add cleanup tests using temporary manifests, runtime listings, logs, backups, and evidence files.
- Keep property tests at a minimum of 100 iterations. Each property test is tagged with `Feature: admin-bootstrap-deployment-prerequisites, Property N: ...`.

### Example, edge-case, integration, and smoke tests

- Examples cover the successful ordered migration protocol, the active-Admin and audit verification sequence, and the three documentation command contexts.
- Edge cases cover missing/unreadable env files, missing Windows executable, password options, piped passwords, invalid startup inputs, incomplete PII migration, and readiness timeout.
- Integration tests use one or two representative Compose/readiness runs only when the required services are available.
- Smoke checks scan tracked deployment artifacts and documentation, inspect the provider-neutral Compose contract, verify the frontend bundle scanner, and confirm that no real credentials are required.

## Correctness Properties

*A property is a behavior that must hold for every valid execution of the deployment boundary. Properties bridge the human-readable requirements and automated tests; static documentation and infrastructure checks remain example or smoke tests where universal input generation would not add value.*

### Property 1: Production diagnostics identify failures without values

For any production configuration and any generated secret values, preflight SHALL identify every missing, empty, placeholder, or invalid required setting by name, return non-zero when a problem exists, and omit all secret values from stdout, stderr, exceptions, and diagnostics.

**Validates: Requirements 1.1, 1.2, 1.3**

### Property 2: The validated env-file path is propagated unchanged

For any readable production env-file path that passes preflight, every subsequent production command SHALL use that same path, and no command SHALL substitute an ambient or default env-file path.

**Validates: Requirements 1.4**

### Property 3: Compose uses one explicit environment source

For any operator-selected production env-file path, the provider-neutral Compose invocation SHALL pass that path through `--env-file`, set `LUIM_ENV_FILE` to the same path, and use it for backend runtime injection.

**Validates: Requirements 2.1, 2.2**

### Property 4: Deployment gates prevent premature bootstrap

For any deployment state, bootstrap SHALL be invokable only when preflight, required upgrade backups, migration `0010`, complete PII migration with zero eligible plaintext remaining, migration `0011` through head, and `/ready` have all succeeded.

**Validates: Requirements 1.2, 3.1, 3.2, 3.3, 3.4**

### Property 5: Windows commands use the repository interpreter

For any supported Windows Python command family, the generated invocation SHALL use `<repo-root>\\.venv\\Scripts\\python.exe` from `<repo-root>`, and if that executable is absent the command SHALL fail without invoking system Python.

**Validates: Requirements 4.1, 4.2, 4.3**

### Property 6: Password validation precedes persistence

For any password and breach-check result, the Bootstrap CLI SHALL reject a policy or breach failure before database access or account creation, and a supplied password SHALL enter the system only through hidden interactive input or the protected startup secret scope.

**Validates: Requirements 5.1, 5.2, 5.3**

### Property 7: CLI and startup bootstrap are behaviorally equivalent

For any valid bootstrap input and isolated store, the CLI and Startup Bootstrap Fallback SHALL produce the same account validation, uniqueness outcome, active/verified Admin state, transaction result, and `auth.bootstrap_admin` audit semantics, differing only in the recorded source.

**Validates: Requirements 5.4, 6.1**

### Property 8: Bootstrap refusal leaves no partial state

For any existing active Admin, existing account email, invalid bootstrap input, or audit-write failure, the bootstrap operation SHALL create neither a partial Admin nor an unmatched audit record.

**Validates: Requirements 5.5, 6.5**

### Property 9: Bootstrap observables never disclose secrets

For any generated password, credential-bearing URL, key, or protected startup value, CLI arguments, stdout, stderr, logs, audit details, exceptions, frontend variables, browser bundles, and runtime diagnostics SHALL contain none of those secret values.

**Validates: Requirements 1.3, 5.6, 6.2, 8.2, 8.3, 8.6**

### Property 10: Fallback cleanup completes before restart

For any successful startup fallback followed by successful Admin, audit, and MFA verification, cleanup SHALL remove or disable both startup inputs before the next production restart, and the simulated restart SHALL not bootstrap from either input.

**Validates: Requirements 6.3, 8.4**

### Property 11: Cleanup proves absence across deployment evidence

For any collection of deployment manifests, runtime environment listings, logs, backups, and operator evidence, cleanup verification SHALL pass only when `auth.bootstrap_admin_email` and `BOOTSTRAP_ADMIN_PASSWORD` are absent from every collection.

**Validates: Requirements 6.4**

### Property 12: Repository secret checks fail on exposure

For any tracked deployment artifact or test fixture containing a real secret or credential-bearing connection string, the security validation SHALL return failure and identify the channel or file without printing the matching value.

**Validates: Requirements 7.4, 8.1, 8.5, 8.6**

### Property 13: Post-bootstrap access waits for verification

For any bootstrap result, normal signed-in access and MFA completion SHALL remain blocked until the active-Admin result, successful `auth.bootstrap_admin` audit entry, and audit-chain verification all succeed.

**Validates: Requirements 3.5**

## Traceability Notes

Requirements 2.3, 2.4, 4.4, 7.1, 7.2, 7.3, and 7.5 are covered by focused edge-case, integration, example, or smoke checks because they describe filesystem behavior, committed Compose structure, command documentation, or repository-wide documentation contracts rather than a high-value generated-input property. Requirements 3.5 is covered by the post-bootstrap verification gate and the `BootstrapVerification` result; it is intentionally not folded into the migration/readiness property because it protects a distinct post-creation boundary.
