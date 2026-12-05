# Requirements Document

## Introduction

This feature defines a reliable, provider-neutral workflow for validating production configuration, starting the LUIM deployment, completing migrations, and creating the first Admin without exposing credentials. The workflow preserves the existing interactive CLI bootstrap and treats startup bootstrap as an exceptional, one-time fallback. The workflow also reconciles deployment documentation so operators receive one current sequence for VPS, provider-neutral Compose, and local Windows use.

## Glossary

- **Deployment Workflow**: The documented and executable sequence that validates configuration, starts LUIM services, applies migrations, verifies readiness, bootstraps the first Admin, and records non-secret evidence.
- **Production Env File**: An operator-owned file containing production configuration and secret values, excluded from source control and supplied explicitly to Compose.
- **Preflight Validator**: The LUIM configuration validation command or equivalent check that evaluates required production settings without displaying their values.
- **Provider-Neutral Compose Stack**: The Compose deployment defined by `docker-compose.provider-neutral.yml`, which uses externally managed PostgreSQL, Redis, and durable object storage.
- **Bootstrap CLI**: The `luim admin bootstrap` command that creates the first active Admin through an interactive password prompt.
- **Startup Bootstrap Fallback**: The backend-only startup path that uses `auth.bootstrap_admin_email` and `BOOTSTRAP_ADMIN_PASSWORD` when an interactive shell is unavailable.
- **Readiness Check**: The `/ready` health endpoint check that confirms the API can use required production dependencies.
- **Migration Sequence**: The ordered production database process that applies schema migration `0010`, completes and verifies the PII migration, and then applies migration `0011` through the current head.
- **Legacy Admin-Registration Documentation**: Any deployment instruction that directs an operator to create the first Admin through public registration or a path other than the Bootstrap CLI or Startup Bootstrap Fallback.
- **Secret**: A password, credential, token, key, connection string containing credentials, or other value whose disclosure could grant access or decrypt protected data.
- **Windows Virtual-Environment Executable**: The repository-local `.venv\\Scripts\\python.exe` executable used for Python commands on Windows.

## Requirements

### Requirement 1: Production preflight validation

**User Story:** As a deployment operator, I want required production configuration checked before startup, so that deployment failures occur before services are exposed and secret values remain protected.

#### Acceptance Criteria

1. WHEN an operator runs the Preflight Validator for the production profile, THE Preflight Validator SHALL report each missing, empty, placeholder, or invalid required setting by setting name.
2. WHEN the Preflight Validator reports a production configuration problem, THE Preflight Validator SHALL return a non-zero result before the Deployment Workflow starts the production stack.
3. THE Preflight Validator SHALL omit Secret values from standard output, standard error, exception messages, and diagnostic files.
4. WHEN the Preflight Validator succeeds, THE Deployment Workflow SHALL use the validated Production Env File for subsequent production commands.

### Requirement 2: Explicit provider-neutral Compose environment

**User Story:** As a deployment operator, I want Compose to use the intended production environment file explicitly, so that interpolation and runtime secret injection do not depend on an accidental shell state.

#### Acceptance Criteria

1. WHEN an operator starts the Provider-Neutral Compose Stack, THE Deployment Workflow SHALL pass the Production Env File explicitly through the Compose environment-file option.
2. WHEN the Provider-Neutral Compose Stack starts, THE Provider-Neutral Compose Stack SHALL use the same Production Env File for required interpolation values and backend runtime Secret injection.
3. IF the specified Production Env File is missing or unreadable, THEN THE Provider-Neutral Compose Stack SHALL stop before creating production services and SHALL identify the file problem without displaying Secret values.
4. THE Provider-Neutral Compose Stack SHALL require externally managed database, Redis, and durable object-storage connection settings without embedding provider credentials in committed Compose files.

### Requirement 3: Migration, readiness, and bootstrap order

**User Story:** As a deployment operator, I want each irreversible or access-changing step gated by the prior step, so that the first Admin is created only against a usable and correctly migrated database.

#### Acceptance Criteria

1. WHEN an existing production deployment is upgraded, THE Deployment Workflow SHALL require a recoverable database and application-storage backup before the Migration Sequence begins.
2. WHEN the Migration Sequence runs, THE Deployment Workflow SHALL apply schema migration `0010`, run the PII migration until complete, verify that no eligible plaintext PII remains, and then apply migration `0011` through the current head.
3. WHEN the Migration Sequence is incomplete or its verification fails, THEN THE Deployment Workflow SHALL prevent first-Admin bootstrap.
4. WHEN the API and its dependencies are started, THE Deployment Workflow SHALL require a successful Readiness Check before invoking the Bootstrap CLI or Startup Bootstrap Fallback.
5. WHEN the Bootstrap CLI or Startup Bootstrap Fallback succeeds, THE Deployment Workflow SHALL require verification of the active-Admin result and the `auth.bootstrap_admin` audit record before normal signed-in access and MFA enrollment.

### Requirement 4: Windows local invocation

**User Story:** As a Windows developer or operator, I want local Python commands to use the repository virtual environment, so that validation and deployment checks run with the project dependencies instead of a different system interpreter.

#### Acceptance Criteria

1. WHEN a Windows operator runs a LUIM Python module, THE Deployment Workflow SHALL invoke the Windows Virtual-Environment Executable from the repository root.
2. WHEN a Windows operator runs tests, migrations, configuration checks, or LUIM CLI commands, THE Deployment Workflow SHALL invoke those commands through the Windows Virtual-Environment Executable.
3. IF the Windows Virtual-Environment Executable is unavailable, THEN THE Deployment Workflow SHALL stop and identify the missing executable without silently falling back to a system Python interpreter.
4. THE Deployment Documentation SHALL show Windows command forms with `.venv\\Scripts\\python.exe` and shall identify the repository root as the command working directory.

### Requirement 5: Interactive password-only first-Admin bootstrap

**User Story:** As a deployment operator, I want the first Admin password entered interactively, so that the password does not enter command history, process arguments, or deployment files.

#### Acceptance Criteria

1. WHEN an operator runs the Bootstrap CLI, THE Bootstrap CLI SHALL accept the Admin email as an explicit input and SHALL request the password through hidden interactive input with confirmation.
2. IF an operator supplies a password option, password-bearing command argument, or piped password to the Bootstrap CLI, THEN THE Bootstrap CLI SHALL reject the invocation without creating an Admin.
3. WHEN the Bootstrap CLI receives a password, THE Bootstrap CLI SHALL apply the existing password policy and breach check before any database write.
4. WHEN no active Admin exists and the supplied email is eligible, THE Bootstrap CLI SHALL create one verified active Admin and one successful `auth.bootstrap_admin` audit record in one transaction.
5. IF an active Admin exists, the supplied email already belongs to an account, or the audit write fails, THEN THE Bootstrap CLI SHALL refuse the operation without leaving a partial Admin or audit result.
6. THE Bootstrap CLI SHALL report only non-secret result information, such as the created account identifier and the MFA enrollment reminder.

### Requirement 6: Exceptional startup bootstrap and cleanup

**User Story:** As a deployment operator without an interactive shell, I want a controlled fallback for first-Admin creation, so that an isolated startup can complete bootstrap without turning a temporary password into steady-state configuration.

#### Acceptance Criteria

1. WHEN an interactive shell is unavailable and the backend supplies both `auth.bootstrap_admin_email` and `BOOTSTRAP_ADMIN_PASSWORD` through a protected runtime Secret scope, THE Startup Bootstrap Fallback SHALL use the same validation, uniqueness, transaction, and audit behavior as the Bootstrap CLI.
2. WHILE the Startup Bootstrap Fallback is configured, THE Deployment Workflow SHALL keep its email and password inputs in backend-only runtime configuration and SHALL exclude them from frontend configuration, browser bundles, and client-visible environment values.
3. WHEN the Startup Bootstrap Fallback has succeeded and the active-Admin, audit, and MFA checks are complete, THE Deployment Workflow SHALL remove the startup email configuration and delete or disable `BOOTSTRAP_ADMIN_PASSWORD` before the next production restart.
4. WHEN cleanup of Startup Bootstrap Fallback inputs is complete, THE Deployment Workflow SHALL verify that the removed inputs are absent from deployment manifests, runtime environment listings, logs, backups, and operator evidence.
5. IF either required Startup Bootstrap Fallback input is absent or invalid, THEN THE Startup Bootstrap Fallback SHALL refuse creation and SHALL identify the configuration setting without displaying a Secret value.

### Requirement 7: Canonical deployment documentation

**User Story:** As a deployment operator, I want one canonical first-Admin procedure, so that outdated registration instructions cannot cause an unsecured or nonfunctional bootstrap attempt.

#### Acceptance Criteria

1. WHEN an operator reads deployment documentation for first-Admin creation, THE Deployment Documentation SHALL identify the Bootstrap CLI as the preferred procedure and link to its complete runbook.
2. WHEN deployment documentation describes the production sequence, THE Deployment Documentation SHALL present preflight validation, explicit Compose environment-file use, backup and Migration Sequence, Readiness Check, first-Admin bootstrap, audit verification, MFA enrollment, and fallback cleanup in dependency order.
3. IF Legacy Admin-Registration Documentation exists, THEN THE Deployment Documentation SHALL replace it or clearly mark it as obsolete and direct the operator to the Bootstrap CLI or Startup Bootstrap Fallback.
4. THE Deployment Documentation SHALL describe the password as operator-supplied and SHALL not contain a password, generated credential, or credential-bearing connection string.
5. THE Deployment Documentation SHALL distinguish provider-neutral Compose deployment commands from single-VPS commands and local Windows commands.

### Requirement 8: Secret-handling checks

**User Story:** As a maintainer, I want automated checks for credential exposure, so that source changes and deployment artifacts preserve the existing security behavior.

#### Acceptance Criteria

1. THE Security Checks SHALL verify that committed deployment artifacts, documentation, example configuration, Compose files, and test fixtures contain no real production Secret values or credential-bearing connection strings.
2. WHEN bootstrap tests capture command arguments, standard output, standard error, logs, audit records, or exception text, THE Security Checks SHALL verify that the supplied password and other Secret values are absent.
3. WHEN bootstrap tests exercise command-line parsing, THE Security Checks SHALL verify that the Bootstrap CLI accepts no password option and does not read a password from command arguments, URLs, or frontend variables.
4. WHEN tests exercise Startup Bootstrap Fallback cleanup, THE Security Checks SHALL verify that the temporary startup inputs are removed before the next simulated production restart and are not emitted in runtime diagnostics.
5. THE Security Checks SHALL use generated or isolated test-only values for password and Secret assertions and SHALL not add those values to tracked files.
6. IF a proposed deployment artifact exposes a Secret value through output, source control, a process argument, a frontend variable, a browser bundle, or a runtime diagnostic, THEN THE Security Checks SHALL fail the validation run.
