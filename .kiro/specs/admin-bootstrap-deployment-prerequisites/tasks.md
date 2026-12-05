# Implementation Plan: Admin Bootstrap Deployment Prerequisites

## Overview

Implement a provider-neutral deployment boundary that validates production configuration before startup, passes one explicit env-file through Compose, enforces migration and readiness gates before first-Admin creation, supports repository-root Windows invocation, and removes exceptional startup-bootstrap inputs after verification. Reconcile deployment documentation and add generated-value secret-safety coverage without introducing a public Admin-registration path or moving secrets into source control.

## Tasks

- [ ] 1. Implement the production preflight and Compose environment boundaries
  - [ ] 1.1 Extend `luim/config/loader.py` so the module CLI accepts `--env-file PATH`, validates that the selected file is readable before loading configuration, passes the exact path into strict `prod` validation, and returns non-zero setting-oriented diagnostics for all file/configuration failures.
    - Preserve the existing programmatic `env_file` API and masked diagnostic behavior.
    - Never include secret values in stdout, stderr, exceptions, or diagnostic files.
    - _Requirements: 1.1, 1.2, 1.3, 1.4_

  - [ ]* 1.2 Add property-based coverage for **Property 1: Production diagnostics identify failures without values** using generated missing, empty, placeholder, invalid, and secret values; assert setting names and non-zero results without matching secret values in any diagnostic channel.
    - Tag the test `Feature: admin-bootstrap-deployment-prerequisites, Property 1: Production diagnostics identify failures without values` and run it for at least 100 iterations.
    - **Validates: Requirements 1.1, 1.2, 1.3**

  - [ ]* 1.3 Add property-based coverage for **Property 2: The validated env-file path is propagated unchanged** with generated readable production env-file paths and ambient/default env states.
    - Assert every subsequent production command receives the selected path and never substitutes `.env`, `.env.production`, or an ambient path.
    - Tag the test `Feature: admin-bootstrap-deployment-prerequisites, Property 2: The validated env-file path is propagated unchanged` and run it for at least 100 iterations.
    - **Validates: Requirements 1.4**

  - [ ] 1.4 Update `docker-compose.provider-neutral.yml` to require `LUIM_ENV_FILE` for the backend service env-file and add the narrow Compose invocation adapter under `scripts/` with `compose_args()` and `run_compose()`.
    - Validate a regular readable env file before invoking Compose.
    - Build an argv list containing the same path in `--env-file` and `LUIM_ENV_FILE`, preserve the provider-neutral file, use the repository root as the working directory, and never interpolate a shell command string or secret value.
    - Keep PostgreSQL, Redis, and durable object-storage services externally managed with no literal provider credentials in committed Compose files.
    - _Requirements: 2.1, 2.2, 2.3, 2.4_

  - [ ]* 1.5 Add property-based coverage for **Property 3: Compose uses one explicit environment source** by generating operator-selected paths and inspecting the constructed argv and child environment.
    - Tag the test `Feature: admin-bootstrap-deployment-prerequisites, Property 3: Compose uses one explicit environment source` and run it for at least 100 iterations.
    - **Validates: Requirements 2.1, 2.2**

  - [ ]* 1.6 Extend `tests/deployment/test_provider_neutral_artifacts.py` or add a focused Compose invocation test for missing/unreadable env files, matching path controls, external dependency requirements, absence of provider services, and absence of credential-bearing connection strings.
    - **Validates: Requirements 2.3, 2.4**

- [ ] 2. Checkpoint - Ensure preflight and Compose boundary tests pass
  - Ensure all tests for the loader CLI, Compose contract, and command construction pass, and ask the user if questions arise.

- [ ] 3. Implement the ordered deployment workflow through API readiness
  - [ ] 3.1 Create the deployment workflow module and non-secret state transitions for repository/env-file checks, Windows interpreter checks, preflight, upgrade backup gating, Compose startup, migration `0010`, complete PII migration with zero eligible plaintext remaining, migration through head, and bounded `/ready` polling.
    - Use explicit adapters for subprocesses and readiness so the workflow can be tested without starting services.
    - Make every failed gate terminal for that deployment attempt and prevent any bootstrap call until `api_ready`.
    - Keep workflow state limited to paths, statuses, counts, timestamps, and other non-secret evidence.
    - _Requirements: 1.2, 3.1, 3.2, 3.3, 3.4, 4.1, 4.2, 4.3_

  - [ ]* 3.2 Add property-based coverage for **Property 4: Deployment gates prevent premature bootstrap** with generated combinations of preflight, backup, migration, PII, head, and readiness outcomes.
    - Assert bootstrap is invokable only after all required predecessors succeed and that incomplete PII or failed readiness prevents it.
    - Tag the test `Feature: admin-bootstrap-deployment-prerequisites, Property 4: Deployment gates prevent premature bootstrap` and run it for at least 100 iterations.
    - **Validates: Requirements 1.2, 3.1, 3.2, 3.3, 3.4**

  - [ ]* 3.3 Add property-based coverage for **Property 5: Windows commands use the repository interpreter** with generated supported command families and repository roots.
    - Assert commands run from the repository root through `<repo-root>\\.venv\\Scripts\\python.exe`, and an absent executable fails without invoking system Python.
    - Tag the test `Feature: admin-bootstrap-deployment-prerequisites, Property 5: Windows commands use the repository interpreter` and run it for at least 100 iterations.
    - **Validates: Requirements 4.1, 4.2, 4.3**

  - [ ]* 3.4 Add workflow edge-case tests for fresh versus upgrade backup handling, missing Windows executable, incomplete PII reports, migration failures, readiness timeout, non-secret readiness results, and command ordering using fake subprocess/readiness adapters.
    - **Validates: Requirements 3.1, 3.2, 3.3, 3.4, 4.3**

- [ ] 4. Preserve and harden the interactive and startup bootstrap adapters
  - [ ] 4.1 Extend `luim/cli/main.py`, `luim/accounts/bootstrap.py`, and the API startup wiring only where needed to enforce password-only hidden confirmation, reject password options and piped-password input before database access, use the existing policy and breach checks before persistence, and keep startup inputs backend-only.
    - Keep CLI and startup creation on the shared transactional `bootstrap_admin` service with source-specific audit metadata.
    - Emit only stable refusal codes and non-secret account/result information; do not log passwords, hashes, email values, secret objects, environment dumps, or credential-bearing URLs.
    - Preserve safe no-op behavior when an active Admin already exists and refuse invalid or incomplete startup fallback configuration without exposing values.
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 6.1, 6.2, 6.5_

  - [ ]* 4.2 Extend `tests/accounts/test_bootstrap.py` with property-based coverage for **Property 6: Password validation precedes persistence** across generated passwords and breach-check results.
    - Assert policy or breach failures occur before store access, the CLI uses hidden interactive input, and startup uses only the protected secret scope.
    - Tag the test `Feature: admin-bootstrap-deployment-prerequisites, Property 6: Password validation precedes persistence` and run it for at least 100 iterations.
    - **Validates: Requirements 5.1, 5.2, 5.3**

  - [ ]* 4.3 Extend `tests/accounts/test_bootstrap.py` with property-based coverage for **Property 7: CLI and startup bootstrap are behaviorally equivalent** using isolated stores and valid bootstrap inputs.
    - Compare account state, validation, uniqueness, transaction outcome, and `auth.bootstrap_admin` audit semantics, allowing only the source field to differ.
    - Tag the test `Feature: admin-bootstrap-deployment-prerequisites, Property 7: CLI and startup bootstrap are behaviorally equivalent` and run it for at least 100 iterations.
    - **Validates: Requirements 5.4, 6.1**

  - [ ]* 4.4 Extend bootstrap tests with property-based coverage for **Property 8: Bootstrap refusal leaves no partial state** across active Admins, existing addresses, invalid input, and audit-write failures.
    - Assert neither a partial Admin nor an unmatched audit record remains after every refusal.
    - Tag the test `Feature: admin-bootstrap-deployment-prerequisites, Property 8: Bootstrap refusal leaves no partial state` and run it for at least 100 iterations.
    - **Validates: Requirements 5.5, 6.5**

  - [ ]* 4.5 Add property-based secret-channel tests for **Property 9: Bootstrap observables never disclose secrets** using generated passwords, credential-bearing URLs, keys, and startup values.
    - Capture CLI argv, stdout, stderr, logs, audit details, exceptions, frontend variables, browser-bundle text when present, and runtime diagnostics; assert no generated secret appears.
    - Tag the test `Feature: admin-bootstrap-deployment-prerequisites, Property 9: Bootstrap observables never disclose secrets` and run it for at least 100 iterations.
    - **Validates: Requirements 1.3, 5.6, 6.2, 8.2, 8.3, 8.6**

- [ ] 5. Integrate post-bootstrap verification and fallback cleanup
  - [ ] 5.1 Add the `BootstrapVerification` and `CleanupVerification` adapters to the deployment workflow and wire them after bootstrap and MFA checks.
    - Verify the expected active Admin, exactly one active Admin, the successful `auth.bootstrap_admin` entry, the audit chain, and MFA readiness before normal signed-in access is enabled.
    - For startup fallback, remove the email setting, delete or disable `BOOTSTRAP_ADMIN_PASSWORD`, restart the backend through the adapter, and verify absence across manifests, runtime listings, logs, backups, and operator evidence.
    - Keep cleanup idempotent and record only redacted verification booleans and non-secret evidence.
    - _Requirements: 3.5, 6.3, 6.4_

  - [ ]* 5.2 Add property-based coverage for **Property 10: Fallback cleanup completes before restart** with generated successful bootstrap, audit, MFA, and restart outcomes.
    - Assert both startup inputs are removed or disabled before the simulated restart and cannot trigger another bootstrap.
    - Tag the test `Feature: admin-bootstrap-deployment-prerequisites, Property 10: Fallback cleanup completes before restart` and run it for at least 100 iterations.
    - **Validates: Requirements 6.3, 8.4**

  - [ ]* 5.3 Add property-based coverage for **Property 11: Cleanup proves absence across deployment evidence** using generated collections of manifests, runtime listings, logs, backups, and evidence files.
    - Assert cleanup passes only when both startup input names and values are absent from every collection, while failure output identifies channels without values.
    - Tag the test `Feature: admin-bootstrap-deployment-prerequisites, Property 11: Cleanup proves absence across deployment evidence` and run it for at least 100 iterations.
    - **Validates: Requirements 6.4**

  - [ ]* 5.4 Add property-based coverage for **Property 13: Post-bootstrap access waits for verification** using generated combinations of Admin, audit, audit-chain, and MFA results.
    - Assert normal signed-in access and MFA completion remain blocked until all required verification results succeed.
    - Tag the test `Feature: admin-bootstrap-deployment-prerequisites, Property 13: Post-bootstrap access waits for verification` and run it for at least 100 iterations.
    - **Validates: Requirements 3.5**

- [ ] 6. Reconcile canonical deployment documentation
  - [ ] 6.1 Update `docs/deployment/first-admin.md`, `docs/deployment/provider-neutral.md`, and `DEPLOYMENT_GUIDE.md` to present one dependency-ordered runbook.
    - Separate provider-neutral Compose, single-VPS, and local Windows command sections.
    - Show explicit Compose `--env-file` usage and matching `LUIM_ENV_FILE` path without a value, and show Windows commands from the repository root using `.venv\\Scripts\\python.exe`.
    - Put preflight, upgrade backup, migration `0010`, PII completion and verification, migration head, readiness, preferred Bootstrap CLI, audit verification, MFA enrollment, and fallback cleanup in order.
    - Replace legacy public-registration instructions or mark them obsolete and direct operators to the Bootstrap CLI or exceptional startup fallback; include no passwords, generated credentials, or credential-bearing connection strings.
    - _Requirements: 4.4, 7.1, 7.2, 7.3, 7.4, 7.5_

  - [ ]* 6.2 Add static documentation contract tests under `tests/deployment/` for preferred Bootstrap CLI linkage, ordered gate wording, explicit env-file and Windows command forms, obsolete legacy registration references, and absence of credential-bearing values.
    - Cover the three command contexts without invoking Docker or requiring deployment credentials.
    - **Validates: Requirements 4.4, 7.1, 7.2, 7.3, 7.4, 7.5**

- [ ] 7. Add repository and runtime secret-safety validation
  - [ ] 7.1 Extend the existing secret-checking path under `luim/security/` and deployment test utilities to scan tracked deployment artifacts, documentation, examples, Compose files, generated frontend output when present, process-argument captures, logs, audit records, exception text, and runtime diagnostics.
    - Use generated or isolated test-only values, report only channel/file names and line numbers, and fail when a real secret or credential-bearing connection string is exposed.
    - Ensure the check never prints matching content and never requires a real production credential.
    - _Requirements: 8.1, 8.5, 8.6_

  - [ ]* 7.2 Add property-based coverage for **Property 12: Repository secret checks fail on exposure** using generated tracked-artifact and fixture contents containing real-secret-shaped values and credential-bearing URLs.
    - Assert validation fails, identifies only the channel or file, and omits the matched value from output.
    - Tag the test `Feature: admin-bootstrap-deployment-prerequisites, Property 12: Repository secret checks fail on exposure` and run it for at least 100 iterations.
    - **Validates: Requirements 7.4, 8.1, 8.5, 8.6**

- [ ] 8. Run integrated verification of the deployment boundary
  - [ ]* 8.1 Add one or two automated integration tests using fake or available Compose/readiness services to verify the complete successful sequence and the non-zero-stop behavior without requiring production credentials.
    - Assert the recorded evidence contains only non-secret phase results and account identifiers.
    - _Requirements: 1.2, 2.1, 3.1, 3.2, 3.4, 3.5, 6.3, 6.4_

  - [ ]* 8.2 Add deployment smoke tests that inspect the provider-neutral Compose contract, scan tracked deployment artifacts and documentation, and confirm frontend bundle checks do not expose bootstrap inputs.
    - _Requirements: 2.3, 2.4, 6.2, 6.4, 7.3, 7.4, 8.1, 8.6_

- [ ] 9. Final checkpoint - Ensure all tests pass
  - Ensure the full targeted test suite and secret-safety checks pass, verify no task introduced a real credential or public Admin-registration path, and ask the user if questions arise.

## Notes

- Tasks marked with `*` are optional verification tasks and may be skipped for a faster MVP; required implementation and documentation tasks remain necessary.
- Property-based tasks are included because the design defines 13 correctness properties. Each property task maps directly to its design property and acceptance criteria and should use at least 100 iterations.
- The workflow must preserve existing configuration loading, transactional bootstrap, redaction, readiness, migration, and secret-scanning sources of truth rather than creating parallel account or configuration semantics.
- No task starts a development server, deploys to an environment, or adds credentials to source control. Integration and smoke checks must use fakes, isolated temporary data, or already-available test services.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1", "1.4", "4.1", "7.1"] },
    { "id": 1, "tasks": ["1.2", "1.3", "1.5", "1.6"] },
    { "id": 2, "tasks": ["2"] },
    { "id": 3, "tasks": ["3.1"] },
    { "id": 4, "tasks": ["3.2", "3.3", "3.4", "4.2", "4.3", "4.4", "4.5"] },
    { "id": 5, "tasks": ["5.1", "6.1"] },
    { "id": 6, "tasks": ["5.2", "5.3", "5.4", "6.2", "7.2"] },
    { "id": 7, "tasks": ["8.1", "8.2"] },
    { "id": 8, "tasks": ["9"] }
  ]
}
```
