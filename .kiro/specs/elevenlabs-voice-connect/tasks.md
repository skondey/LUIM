# Implementation Plan: ElevenLabs Voice Connect

## Overview

Python 3.12 (FastAPI, SQLAlchemy, Alembic, httpx, pytest + Hypothesis) and TypeScript (React, Vite, Vitest + fast-check + Testing Library, Playwright + axe-core), as in the design.

**Start condition.** This plan is implemented after the spec `luim-rebrand-and-custom-branding`. No task here starts until that spec's final checkpoint (task 13, the operator-run package rename through `scripts/rename_package.py`) has passed. Every path below therefore uses the renamed package `luim/...`; each `ddi_ai/...` path in the requirements and design maps to the matching `luim/...` path. The CLI is `luim` (with the deprecated `ddi` alias). Migration `migrations/versions/20270201_0013_elevenlabs_connections.py` has `revision = "0013"` and `down_revision = "0012"`, chaining on the rebrand's `migrations/versions/20270115_0012_branding_and_learning.py`.

**Who does what.** Implementation agents only create and edit text files. They do not run commands, move or delete directories, copy binary files or download anything. Every test run, every `git rm`, every external confirmation and every fixture recording belongs to the user at the checkpoints. Each checkpoint lists the exact PowerShell commands and waits for the user's results before the next task starts.

**Order.** Adapter, error classifier and contract fixtures; connector, Credential_Vault, tables and migration 0013; client factory and redaction; routing, billing in `VoiceHandler`, provider removal and configuration validation; voices, library, preview, link and API routes with the route policy snapshot; enrollment; privacy, PII and audit; frontend; documentation.

**Tests.** All test sub-tasks are required. Each property test implements one design Correctness Property with a single Hypothesis or fast-check test, runs at least 100 examples (`@settings(max_examples=100)` or `fc.assert(..., { numRuns: 100 })`), and starts with the tag comment `Feature: elevenlabs-voice-connect, Property N: <title>`. No test sends a request to the live ElevenLabs API (Req 33.12).

## Tasks

- [ ] 1. ElevenLabs adapter, error classifier and contract fixtures
  - [ ] 1.1 Implement the error classifier
    - Create `luim/elevenlabs/__init__.py` and `luim/elevenlabs/errors.py` with `ErrorClass`, the frozen `Classified` dataclass, the total `classify(status, body, *, headers, transport_error)` following the design's classifier table row by row (first match wins; `detail.status` read only from an object `detail`; the configurable `missing_permissions` set of decision A5; permission name kept only when it is one of the four Key_Permission names; `detail_status` cut to 64 characters of `[a-z0-9_]`; `Retry-After` parsed), and `ElevenLabsError(VoiceEngineError)` with `classified`, `account_kind` and `safe_message`. Make `invalid_key` and `missing_permission` errors also subclass `VoiceProviderAuthError`.
    - _Requirements: 4.6, 9.1, 9.2, 22.1, 22.2, 22.3, 22.4, 22.5_
  - [ ] 1.2 Implement the adapter and make `ElevenLabsProvider` delegate to it
    - Create `luim/elevenlabs/adapter.py` with `KeyLease`, `KeySupplier`, the frozen `AccountVoice`, `SharedVoice`, `SharedVoicePage`, `Quota` and `LibraryQuery`-input types, `ElevenLabsAdapter` (every method of the design), and the pure parsers `parse_voice`, `parse_shared_page`, `parse_subscription`, `parse_user_id` and `scrub`.
    - Rules: refuse a non-`https://` `base_url` unless a `MockTransport` is injected in the Test_Profile; send the key only in `xi-api-key`; call the `KeySupplier` once per HTTP request; quote every voice id and public owner id with `urllib.parse.quote(value, safe="")`; validation calls use `voice.elevenlabs.validation_timeout_seconds` with no retries; synthesis, clone and delete keep the backoff and `Retry-After` handling under `voice.elevenlabs.max_retries`; on failure read at most 4 KB, `scrub` the User_Key and Platform_Key, then `classify`. Parsers accept unknown fields, reject missing required fields with `request_rejected`, keep only `SOURCE_FIELD_ALLOWLIST` for shared voices, and drop every `GET /v1/user` field except `user_id`.
    - In `luim/voice_engine/providers/elevenlabs.py`, keep the `VoiceProvider` interface and the pure helpers (`sanitize_ssml`, `apply_pace`, `words_from_alignment`, `parse_retry_after`), move `_raise_for`, `_request` and `_headers` into the adapter, and route `_clone_voice`, `_synthesize*`, `describe_voice` and `_delete_voice` through it. `from_config` builds a platform adapter. Show the text "check ELEVENLABS_API_KEY" only in Admin-facing messages.
    - _Requirements: 6.4, 6.7, 13.3, 18.2, 18.3, 22.5, 22.8, 29.7, 30.3_
  - [ ] 1.3 Add the recorded contract fixtures, the transport guard and the contract test
    - Create `tests/fixtures/elevenlabs/` with the JSON bodies listed in the design (`voices_list.json`, `voice_premade.json`, `voice_cloned.json`, `voice_library_copy.json`, `voice_generated.json`, `shared_voices_page.json`, `add_shared_voice.json`, `subscription_ok.json`, `user.json`, `invalid_api_key.json`, `quota_exceeded.json`, `voice_not_found.json`, `missing_permission_403.json`, `ip_allowlist_403.json`, `add_voice_plan_not_allowed.json`, `add_voice_no_slot.json`). Write them from the documented shapes with fake ids and placeholder personal fields, and mark each `"synthetic": true`. Add `tests/fixtures/elevenlabs/README.md` with the recording method, the API reference pages and the date field to fill in when a fixture is recorded from a test account (assumptions A3, A4, A5, A9).
    - In `tests/conftest.py`, add an autouse transport guard that fails any test that opens a connection to an ElevenLabs host, and a `mock_elevenlabs` fixture that builds an `httpx.MockTransport` from scripted responses and records each request (URL, headers, key).
    - Create `tests/elevenlabs/test_adapter_contract.py`: parse each fixture with the adapter parsers and assert the typed results, the allowlist, the classifier result of each error fixture, that each recorded `preview_url` starts with `https://` and an entry of the design's default `voice.elevenlabs.preview_hosts` list (task 6.5 adds the same check through `preview.host_allowed`), and a warning listing fixtures still marked `synthetic`.
    - _Requirements: 12.5, 18.2, 22.1, 33.12_
  - [ ] 1.4 Write the classifier property test in `tests/elevenlabs/test_classifier_property.py`
    - **Property 10: Error classifier is total and honours `quota_exceeded`**. **Validates: Requirements 22.1, 33.6**
    - Generators: statuses 100–599 and none, `detail.status` from the known values and random text, body shapes (JSON object, JSON list, string `detail`, non-JSON, empty, truncated).
    - _Requirements: 22.1, 33.6_
  - [ ] 1.5 Write adapter property tests in `tests/elevenlabs/test_adapter_scrub_property.py` and `tests/elevenlabs/test_parser_allowlist_property.py`
    - **Property 3: Adapter scrubbing of ElevenLabs response text**. **Validates: Requirements 6.7**
    - **Property 24: Path parameters are encoded** (ids with `/`, `?`, `#`, `%`, `..` and non-ASCII; host and scheme equal the configured base URL). **Validates: Requirements 13.3, 30.3**
    - **Property 18: Source-field allowlist** (recorded fixtures plus generated extra fields; no `first_name`, email, social user name, rate or billing field). **Validates: Requirements 18.2, 18.3, 29.7**
    - _Requirements: 6.7, 13.3, 18.2, 18.3, 29.7, 30.3_

- [ ] 2. Tables, migration 0013, Credential_Vault and the ElevenLabs_Connector
  - [ ] 2.1 Add the tables, the PII categories and the PII_Inventory entries
    - In `luim/db/tables.py`, add `elevenlabs_connections` and `narration_voices` with every column, CHECK constraint and index of the design's Data Models, and `users.default_narration_voice_id` (UUID NULL, FK `narration_voices.id` ON DELETE SET NULL). Mark `key_ct`, `key_last4` and `narration_voices.name` with `info=_pii(...)`.
    - In `luim/security/egress.py`, add the categories `PROVIDER_CREDENTIALS` and `VOICE_SOURCE_RECORDS`.
    - In `docs/privacy/pii_inventory.yaml`, add the four new entries of the design's PII_Inventory table (`elevenlabs_connections.key_ct`, `key_last4`, connection metadata, `narration_voices`), so that `scripts/check_pii_inventory.py` keeps passing.
    - _Requirements: 4.10, 11.4, 18.1, 28.1, 28.2, 28.3, 28.7, 29.5_
  - [ ] 2.2 Write migration 0013 and the shared profile classification
    - Create `luim/elevenlabs/voices.py` with `VoiceSource`, `CLONE_SOURCES`, the pure `is_legacy_profile(profile)` and the pure `migration_row_for(profile) -> dict | None` used by both the migration and its tests. Locate the marker that `link_provider_voice` writes into the profile's `consent` snapshot (decision D5) and use it for `linked_clone`; if no marker exists, classify every migrated ElevenLabs profile as `luim_clone` and log the count.
    - Create `migrations/versions/20270201_0013_elevenlabs_connections.py` (`revision = "0013"`, `down_revision = "0012"`): create both tables, constraints and indexes, add `users.default_narration_voice_id`, and insert `narration_voices` rows with one `INSERT … SELECT … WHERE NOT EXISTS` per the design (holding `platform`, availability `available` for active and `disabled` for revoked profiles, `voice_profile_id` set, `created_by = owner_id`). Update or delete no existing row, consent file, sample or narration file. `downgrade()` drops `users.default_narration_voice_id`, `narration_voices`, `elevenlabs_connections` and the `encryption_keys` row of category `provider_credentials`, and nothing else.
    - _Requirements: 2.4, 28.4, 28.5, 28.6, 28.7_
  - [ ] 2.3 Write migration tests in `tests/migrations/test_0013_classification_property.py` and `tests/migrations/test_0013_roundtrip.py`
    - **Property 17: Legacy_Voice_Profile classification and migration**. **Validates: Requirements 2.4, 28.4, 28.5**
    - `test_0013_roundtrip.py` (`integration` marker, Postgres): upgrade a 0012 schema seeded with fixture profiles, assert the inserted rows, a second upgrade inserts nothing, existing rows are unchanged, and downgrade to `0012` drops only the new objects.
    - _Requirements: 2.4, 28.4, 28.5_
  - [ ] 2.4 Implement the ElevenLabs_Connector
    - Create `luim/elevenlabs/connector.py` with `CATEGORY = "provider_credentials"`, `KEY_RE`, the pure `is_well_formed`, `mask_key`, `key_aad`, `account_fingerprint` (HMAC-SHA256 under the Platform index key) and `status_from`, and `ElevenLabsConnector` with `connect_or_rotate`, `check_again`, `revalidate`, `disconnect`, `record_failure`, `record_permission` and `get_view`.
    - Validation: the four steps of the design in order, each its own request; map outcomes to 422 rejected, 422 permission/IP-allowlist, 503 unreachable, else accepted with `status_from(perms)`. Refusal bodies carry only the fixed message and code.
    - Store and rotate in one transaction with `SELECT … FOR UPDATE`: first connect, same-account rotation (fingerprint match, or no fingerprint and every user-held voice found with `get_voice`), `AccountChangePrompt(count, names)` without confirmation, confirmed account change (`account_epoch += 1`, old-epoch voices `unavailable` "held in a different ElevenLabs account"), re-check of `unavailable` voices on reconnecting to the same account, ciphertext overwritten in place. `KeyUnavailableError` → 503 `credential_storage_unavailable` with an audit entry.
    - Disconnect in one transaction (`key_ct`/`key_last4` NULL, `state = disconnected`, `status` NULL, `key_version += 1`, `purge_after`, user-held voices `unavailable` "ElevenLabs disconnected"); on audit failure commit the deletion separately and use the audit retry path plus an Admin alert; on row update failure set the Redis flag `elevenlabs:blocked:<user_id>`, report, audit and alert.
    - Re-validation with `list_voices()` only; `elevenlabs.status_changed` on a change; expired keys handled as `invalid_key`. Write the audit entries `elevenlabs.connected`, `key_rotated`, `status_changed`, `disconnected` and `validation_failed` with no key material; connect and rotate share the transaction with their audit entry and roll back if it fails.
    - _Requirements: 4.2, 4.3, 4.4, 4.5, 4.6, 4.7, 4.8, 4.9, 4.10, 4.11, 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 5.8, 5.9, 6.1, 7.1, 7.2, 7.3, 7.4, 7.5, 7.6, 8.1, 8.2, 8.3, 8.5, 8.6, 9.1, 9.2, 9.4, 9.5, 9.6, 10.5, 26.1, 26.2, 26.4, 26.5, 26.6, 27.4, 28.1_
  - [ ] 2.5 Write connector tests in `tests/elevenlabs/test_key_format_property.py`, `test_vault_property.py`, `test_permissions_property.py`, `test_connection_state_property.py` and `test_connector.py`
    - **Property 1: Masked_Key reveals only the last four characters**. **Validates: Requirements 6.1, 33.1**
    - **Property 4: Credential_Vault round trip and row binding**. **Validates: Requirements 28.1, 28.2, 33.3**
    - **Property 7: Permission results determine Connection_Status**. **Validates: Requirements 5.4, 5.5, 5.6, 5.8**
    - **Property 6: Connection store state machine** (`RuleBasedStateMachine` over connect, rotate, check-again and disconnect with SQLite and a scripted mock transport). **Validates: Requirements 4.6, 4.7, 4.8, 4.10, 7.1, 7.2**
    - `test_connector.py` examples: vault unavailable (503, audit entry, nothing stored), audit failure on connect rolls back, audit failure on disconnect still deletes the key and retries, row update failure sets the block flag, reconnect to the same account marks found voices available, the 20-character probe text length.
    - _Requirements: 4.6, 4.7, 4.8, 4.9, 4.10, 5.3, 5.4, 5.5, 5.6, 5.8, 6.1, 7.1, 7.2, 8.5, 8.6, 26.5, 26.6, 28.1, 28.2, 33.1, 33.3_

- [ ] 3. Client factory and key redaction
  - [ ] 3.1 Implement the client factory and the per-request key supplier
    - Create `luim/elevenlabs/client_factory.py` with `ElevenLabsClientFactory` (`platform()`, `for_user(user_id, *, expect_epoch, allow_restricted)`, `provider(route, run_owner_id, epoch)`) and `UserKeySupplier` implementing the six steps of the design (Redis block flag, connected row with ciphertext, epoch match, status, decrypt with `key_aad`, `redactor.remember_secret`). `platform()` raises `VoiceProviderConfigError` without a Platform_Key. In the Test_Profile `provider()` returns the `FakeVoiceProvider` or an adapter over the injected `MockTransport`; outside it a non-`None` transport is refused at construction.
    - Wire one factory instance into `luim/api/wiring.py` and the worker context.
    - _Requirements: 1.7, 6.4, 19.6, 19.8, 23.2, 23.4, 23.5, 23.6, 33.12_
  - [ ] 3.2 Extend the Log_Redactor for ElevenLabs keys
    - In `luim/security/redactor.py`, add `remember_secret(value)` and the keyed BLAKE2b 5-gram hash set of design decision 8 (random per-process salt, LRU of 256 keys, 15 minutes after last use), applied inside `_redact_once` before the existing patterns. Add `xi-api-key` to the sensitive header and field names.
    - _Requirements: 6.2, 6.3_
  - [ ] 3.3 Write redaction and supplier tests in `tests/security/test_redactor_elevenlabs_property.py` and `tests/elevenlabs/test_client_factory.py`
    - **Property 2: Log_Redactor removes every key fragment and is idempotent**. **Validates: Requirements 6.2, 6.3, 26.4, 33.2**
    - `test_client_factory.py` examples: the supplier refuses after disconnect, on an epoch change, on the block flag and on `restricted` unless allowed; a same-account rotation is used by the next request; a transport outside the Test_Profile is refused.
    - _Requirements: 6.2, 6.3, 19.8, 23.2, 23.4, 23.5, 23.6, 26.4, 33.2_

- [ ] 4. Narration routing, billing, provider removal and configuration
  - [ ] 4.1 Implement the Narration_Router decision, the charging rule and the guard
    - Create `luim/elevenlabs/router.py` with `BillingMode`, `RouteInput`, `Route`, `Stop`, the pure `decide(i)` implementing the six-row decision table of the design, the pure `narration_charge(mode, chars, usd_per_1k) -> Charge(meter, usd, note)`, and `NarrationGuard.check()` that re-reads the connection row (state, `account_epoch`) for `key_kind = user` and the profile status and consent for Clone_Source voices in one query, raising `NarrationStopped` with `elevenlabs_disconnected`, `elevenlabs_account_changed` or `voice_consent_revoked`.
    - _Requirements: 1.7, 5.7, 15.6, 19.2, 19.3, 19.4, 19.5, 19.6, 19.8, 19.9, 20.1, 20.4, 20.7, 20.9, 23.2, 23.5, 24.7_
  - [ ] 4.2 Write routing and charging property tests in `tests/elevenlabs/test_router_property.py` and `tests/elevenlabs/test_charging_property.py`
    - **Property 8: Narration_Router matches the reference decision table** (reference table written separately inside the test). **Validates: Requirements 1.7, 5.7, 15.6, 19.2, 19.3, 19.4, 19.5, 19.6, 19.8, 19.9, 33.4**
    - **Property 9: Credit charging rule** (step sequences, character counts, prices; a fake `BillingMeter` records `before_step`, `record` and cap calls). **Validates: Requirements 20.1, 20.2, 20.3, 20.4, 20.7, 20.8, 20.9, 33.5**
    - _Requirements: 19.2–19.9, 20.1–20.4, 20.7–20.9, 33.4, 33.5_
  - [ ] 4.3 Remove the In_App_Voice_Providers and add the configuration validation
    - In `luim/voice_engine/providers/registry.py`, remove `_xtts_factory`, `_piper_factory`, `piper_available` and `PIPER_MISSING_WARNING`; `default_registry` registers `elevenlabs` only and `registry_for(config)` adds `fake` only when `config.profile == "test"`; `stock_provider_from_config` and `narration_provider_from_config` return ElevenLabs (Fake in the Test_Profile). Remove every import of `providers/piper.py` and `providers/xtts.py` so that the files can be deleted at checkpoint 5, and remove the `piper-tts` and XTTS optional dependencies from `pyproject.toml` and `requirements*.txt` where present.
    - In `luim/config/schema.py`, add the `VoiceSection` validator that, outside the Test_Profile, lists every failing `voice.engine_provider`, `voice.default_provider` and `voice.stock_voice.provider` with "permitted value: elevenlabs" and no secret. Turn `voice.alternate_provider`, `voice.fallback_chain`, `voice.xtts`, `voice.piper` and `voice.required` into ignored `Any | None` fields with one deprecation warning each at startup, and do the same for `CARTESIA_API_KEY` in `luim/config/loader.py` and `luim/security/secrets_check.py`. Add the new settings with their ranges: `voice.elevenlabs.base_url`, `links`, `preview_hosts`, `preview.max_bytes` (65 536–20 971 520), `preview.timeout_seconds` (1–30), `validation_timeout_seconds` (1–60), `usd_per_1k_chars` (≥ 0 or null, with the one-release fallback to `voice.stock_voice.usd_per_1k_chars` and a deprecation warning), `missing_permissions`, and `rate_limits.*` (each ≥ 1). Out-of-range values refuse startup naming the setting and range.
    - In `config/base.yaml`, drop `alternate_provider: cartesia` and the fallback chain and set the defaults: `links` of decision OQ10, `preview_hosts: ["storage.googleapis.com/eleven-public-prod/"]`, `preview.max_bytes: 5242880`, `preview.timeout_seconds: 10`, `validation_timeout_seconds: 10`, `usd_per_1k_chars: null`, the Req 27 rate limits. Add a startup check that each link is `https://` on an `elevenlabs.io` host. In `config/profiles/dev.yaml`, set `engine_provider: elevenlabs` and `stock_voice.provider: elevenlabs`.
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.8, 10.3, 12.5, 27.1, 27.2, 28.6, 32.1, 32.2, 32.4_
  - [ ] 4.4 Write provider-removal tests in `tests/config/test_provider_validation_property.py` and `tests/voice_engine/test_elevenlabs_only.py`
    - **Property 26: Provider configuration validation**. **Validates: Requirements 1.3, 32.2**
    - `test_elevenlabs_only.py` examples: registry names per profile; no Piper, XTTS or Fake instance outside the Test_Profile, including without `piper-tts`; one deprecation warning per legacy setting; range refusals for each new setting; the `base.yaml` defaults, including `preview.max_bytes == 5242880`; the link host check. Update the existing tests in `tests/unit/` that assert Piper or XTTS registration; the Piper and XTTS test files are removed at checkpoint 5.
    - _Requirements: 1.1–1.6, 1.8, 32.1, 32.2, 33.11_
  - [ ] 4.5 Implement the narration voice records and run resolution
    - Extend `luim/elevenlabs/voices.py` with `NarrationVoiceRecord`, `resolve_for_run(run)` in the design's order (run voice, legacy `voice_profile_id` mapped to its clone row or `VoiceStop(legacy_voice_profile)`, the owner's default, the platform default Premade_Voice or `VoiceStop(no_default_voice)`; unavailable or disabled rows → `VoiceStop(voice_unavailable)`), `mark_unavailable(voice_id, reason)` and `disable_for_profile(profile_id)`, each writing the Audit_Log entry with Voice_Source, ElevenLabs voice id and holding kind.
    - _Requirements: 2.5, 3.1, 3.2, 11.4, 11.6, 14.4, 22.3, 24.6, 26.3_
  - [ ] 4.6 Rework `VoiceHandler` for routing, billing and stops
    - In `luim/orchestrator/phases.py`: plan-only or no scripts → "narration skipped"; delete the `voice.required` branch of `_skip`; `_refuse(ctx, cause, fix)` writes `state["execute"]["narration"] = {"stopped": True, "cause", "fix"}` and leaves the run resumable with files untouched.
    - At narration start: `resolve_for_run`, `decide`, then in order the Run_Owner match, `connector.revalidate(max_age=None)` for `key_kind = user`, `get_voice` once with the routed key, `check_voice_ready` for Clone_Source consent, `usd_per_1k_chars` present for `platform_credits`, the quota comparison for `user_elevenlabs`, and the comparison with `run.params["narration_billing_estimate"]` (pause with `awaiting_narration_confirmation`). Record the voice, Voice_Source_Record id, Billing_Mode, key kind and epoch once in run state; a resumed run re-resolves only after a connection or billing stop.
    - Replace `_tts_price` with `narration_charge`: call `_meter_step`/`_meter_record` only when `charge.meter` is true, attach `elevenlabs_credit_check` only for platform modes, and record characters, `cost_usd = "0"` and the note under `user_elevenlabs`.
    - Per-lesson errors: `quota_exceeded`, `voice_not_found` (with `mark_unavailable`), `invalid_key`/`missing_permission` (with `connector.record_failure`) and `NarrationStopped` stop before the next lesson; `rate_limited`/`unavailable` after retries mark the lesson failed; no other voice, key or provider is tried. Platform_Key failures show non-Admins "the LUIM voice service is unavailable". Keep `is_fake_voice` as a second guard.
    - _Requirements: 1.8, 3.1, 3.2, 3.3, 3.4, 3.5, 9.4, 19.1, 20.1, 20.4, 20.6, 20.7, 20.8, 21.2, 21.3, 21.4, 21.5, 22.2, 22.3, 22.4, 22.6, 22.7, 22.8, 23.1, 23.3, 23.7, 24.3_
  - [ ] 4.7 Update the Voice_Producer for provenance, fingerprints and the guard
    - In `luim/agents/voice_producer.py`, add `voice_source`, `elevenlabs_voice_id`, `holding` and `voice_source_record_id` to `voice_descriptor`, `write_narrator` and the lesson timing file for new narration; write the Piper licence note only when a legacy descriptor is rewritten unchanged; add `elevenlabs_voice_id` and `holding` to `narration_fingerprint`; call `NarrationGuard.check()` before each chunk; append the course slug to the voice row's `course_refs` when `narrator.json` is written. Keep the temp-then-rename write so a re-narrated lesson replaces its files only when complete.
    - _Requirements: 2.1, 2.3, 18.4, 18.5, 18.6, 23.2, 24.7_
  - [ ] 4.8 Write narration tests in `tests/agents/test_fingerprint_voice_property.py`, `tests/elevenlabs/test_guard_property.py`, `tests/elevenlabs/test_quota_precheck_property.py` and `tests/orchestrator/test_voice_handler_elevenlabs.py`
    - **Property 19: Narration fingerprint tracks voice and account**. **Validates: Requirements 18.5**
    - **Property 20: Per-request guard stops at once and never switches** (lesson and chunk counts, commit positions, event kinds; the mock transport records the key of each request). **Validates: Requirements 22.7, 23.2, 23.4, 23.5, 23.6, 24.7**
    - **Property 21: Quota pre-check**. **Validates: Requirements 21.2, 21.3, 21.4**
    - `test_voice_handler_elevenlabs.py` examples: every stop cause of the design's stop table with its fix, resume from narration without repeating phases, plan-only skip, dev profile stop without keys, `price_not_configured`, billing-mode change pause, Legacy_Narration files byte-identical after a non-narrating QA run, `narrator.json` provenance fields.
    - _Requirements: 1.8, 2.1, 2.6, 3.1–3.5, 18.4, 18.5, 20.6, 21.2–21.5, 22.2–22.8, 23.2–23.7, 24.3, 24.7, 33.11_

- [ ] 5. Checkpoint: backend core
  - Operator steps, before any test run (file deletions the agents cannot do):
    - `git rm luim/voice_engine/providers/piper.py luim/voice_engine/providers/xtts.py tests/unit/test_piper_wiring.py tests/unit/test_piper_provider.py tests/unit/test_xtts_provider.py docker-compose.xtts.yml docs/voice_xtts.md`
  - Commands:
    - `.\.venv\Scripts\python.exe -m pytest -m "not integration" tests\elevenlabs tests\security tests\config tests\voice_engine tests\agents tests\orchestrator tests\migrations -q`
    - `.\.venv\Scripts\python.exe -m pytest -m "not integration" -q`
    - `.\.venv\Scripts\python.exe scripts\check_pii_inventory.py`
    - `docker compose up -d postgres redis`
    - `.\.venv\Scripts\python.exe -m alembic upgrade head`
    - `.\.venv\Scripts\python.exe -m pytest -m integration tests\migrations\test_0013_roundtrip.py -q`
  - Ensure all tests pass, ask the user if questions arise. Stop here and wait for the user's command output before starting task 6.

- [ ] 6. Voices, Voice_Library, previews, linking and the API routes
  - [ ] 6.1 Implement the Voice_Picker data in `voices.py`
    - Extend `luim/elevenlabs/voices.py` with the pure `classify_account_voice(v)` per the design's rule, `list_for_user(user)` (account voices with the User_Key cached in Redis per user for 60 s, else platform premade and published voices; stored rows, candidates, default id, banners and preview tokens), `refresh` limited to once per 60 s, `select(user, elevenlabs_voice_id, holding)` (409 `link_required` for an unlinked clone, no Consent_Record for `premade`/`library`/`generated`) and `set_default(user, voice_id)` (422 for unavailable or legacy). Write the Audit_Log entry on create and delete.
    - _Requirements: 11.1, 11.2, 11.3, 11.4, 11.7, 14.1, 14.2, 14.3, 14.4, 14.5, 18.1, 24.4, 26.3_
  - [ ] 6.2 Implement the Voice_Library search and the shared-voice add
    - Create `luim/elevenlabs/library.py` with `LibraryQuery` bounds, `search(user, q)` (User_Key with an `active` connection, else Platform_Key; always sends `page_size`, default 20, max 100; preview URLs replaced by tokens; 10 s timeout and 5xx → 503 `voice_library_unavailable` with `retry: true`), and `add_shared_voice(user, public_owner_id, voice_id, name)` (409 `elevenlabs_not_connected` without an `active` connection; existing row returned with no ElevenLabs call; else fetch the source fields once, add, store a `library` row held in the user's account with allowlisted `source_fields`; failure causes from `ADD_VOICE_CAUSES` and the fallback text; Voices write `missing` recorded through `connector.record_permission`). Admins reach the same function with `holding = platform`.
    - _Requirements: 12.1, 12.2, 12.3, 12.8, 13.1, 13.2, 13.3, 13.4, 13.5, 13.6, 13.7, 18.1, 18.2, 18.3, 26.3_
  - [ ] 6.3 Implement the preview tokens and the Preview_Proxy
    - Create `luim/elevenlabs/preview.py` with `sign`, `verify` (HMAC-SHA256 with an HKDF key from the data KEK, `info = b"luim:preview-token"`, bound to the user id, 1 hour expiry, 404 on any mismatch), `host_allowed` and `fetch`: `https` only, no userinfo, port 443 only, no IP literal, manual redirects up to 3 with each hop re-checked, no key or cookie sent, `preview.timeout_seconds`, `Content-Length` above `preview.max_bytes` (default 5242880) refused and the stream cut at `max_bytes`, audio content types only. Responses send the allowlisted `Content-Type`, `Cache-Control: private, max-age=3600`, `X-Content-Type-Options: nosniff` and `Content-Disposition: inline`; every refusal is 404 `preview_not_available`. No synthesis is used.
    - _Requirements: 12.4, 12.5, 12.6, 12.7, 30.4_
  - [ ] 6.4 Update voice linking, the public-figure block and the CLI
    - In `luim/api/routers/voice_verification.py`, look the voice up with `for_user` for an `active` connection, else `platform()`; add the pure `link_decision(info, caller, profile, body) -> Link | Offer | Refuse`; add `is_own_voice` and `save_as` to `LinkProviderVoiceRequest`; with a matching `save_as` create the Narration_Voice through `voices.select` without changing the profile; store a `Link` held in the user's account with `holding = user`; keep today's link rules and the clone-description check.
    - Search `luim/` for the existing public-figure check (name list, prompt filter or moderation call). If none exists, create `luim/voice_engine/public_figure.py` with a configured name list applied at clone and link time for Clone_Source voices only (decision D4), and call it from linking and clone activation.
    - In `luim/cli/main.py`, make `luim voice link` call the same function with the Platform_Key.
    - _Requirements: 15.1, 15.2, 15.3, 15.4, 15.5, 15.6, 15.7, 15.8, 24.1, 24.2, 24.5_
  - [ ] 6.5 Write voice, preview and library property tests in `tests/elevenlabs/test_voice_classification_property.py`, `tests/elevenlabs/test_preview_property.py` and `tests/elevenlabs/test_connection_state_property.py`
    - **Property 15: Account voice classification**. **Validates: Requirements 14.1**
    - **Property 16: Link decision**. **Validates: Requirements 15.3, 15.5, 15.7**
    - **Property 11: Preview_Proxy fetches only allowlisted HTTPS hosts** (URLs, redirect chains up to 5 hops, host case, port, userinfo, IP literals, punycode, content types, sizes, tokens). **Validates: Requirements 12.5, 12.6, 30.4**
    - **Property 14: Narration voice uniqueness and idempotent library add** (add a second state machine to the existing file covering adds, selections and deletions). **Validates: Requirements 13.6**
    - In `tests/elevenlabs/test_adapter_contract.py`, add the case that every recorded fixture `preview_url` passes `preview.host_allowed` with the default allowlist.
    - _Requirements: 12.5, 12.6, 13.6, 14.1, 15.3, 15.5, 15.7, 30.4_
  - [ ] 6.6 Implement the ElevenLabs and narration voice routers
    - Create `luim/api/routers/elevenlabs.py` with `GET`, `PUT`, `DELETE /api/elevenlabs/connection` and `POST /api/elevenlabs/connection/check`, and `luim/api/routers/narration_voices.py` with `GET /api/voices/narration`, `POST /api/voices/narration/refresh`, `POST /api/voices/narration`, `PUT /api/voices/narration/default`, `DELETE /api/voices/narration/{id}`, `GET /api/voices/library`, `POST /api/voices/library/add` and `GET /api/voices/preview/{token}`, each with the policy, `StrictModel` body or query bounds, responses, errors and rate limits of the design's API table.
    - The connect route checks the format before any call (422), requires `tts_probe_ack: true`, and returns 409 `account_change_confirmation_required {count, names}`. `GET` re-validates when the last validation is older than 5 minutes. Connection routes send `Cache-Control: no-store`. Rate limits use `app.state.auth_rate_limiter` and answer 429 with `Retry-After` and no ElevenLabs call; validation routes fail closed (503) when Redis is down, library and preview fall back to the per-process limiter. Another user's object answers 404 with the unknown-object body.
    - _Requirements: 4.1, 4.2, 4.3, 4.11, 5.9, 6.1, 9.3, 9.5, 10.1, 10.2, 10.5, 11.1, 11.4, 11.7, 12.1, 12.8, 13.5, 14.5, 25.1, 25.4, 25.5, 27.1, 27.2, 27.3, 27.4, 30.1, 30.2, 30.6_
  - [ ] 6.7 Update Program_Builder, the course voice change and the Admin routes
    - In `luim/api/routers/programs.py`, add `narration_voice_id: UUID | None` to `ProgramRequest`, remove the forced `STOCK_VOICE` and its log line, resolve the route with `decide(metered=True)` in `estimate_program`, exclude narration from the estimate and reservation under `user_elevenlabs` with the text "narration is billed to your ElevenLabs plan", refuse `platform_credits` without `voice.elevenlabs.usd_per_1k_chars`, store `run.params["narration_billing_estimate"]`, and add `POST /api/programs/{run_id}/confirm-narration`.
    - In `luim/api/routers/courses.py`, accept `narration_voice_id` on `POST /api/courses/{slug}/voice`; 422 for an Admin naming another user's user-held voice and for a Legacy_Voice_Profile; the estimate returns characters, Billing_Mode and quota or Credits/USD.
    - In `luim/api/routers/admin.py`, add `POST /api/admin/voices/library/add` and `POST`/`DELETE /api/admin/voices/{id}/publish` (`ADMIN_ONLY`, platform-held `premade`/`library`/`generated` only, audited), and add `elevenlabs: {"connected", "status"}` to the user detail with no Masked_Key. Add `narration_usable` and `legacy_reason` to the voice profile list responses.
    - _Requirements: 2.4, 2.5, 11.5, 19.7, 20.5, 20.6, 21.1, 23.3, 23.7, 25.6, 25.7, 26.3_
  - [ ] 6.8 Update route policies, register the routers and edit the route policy snapshot
    - In `luim/api/routers/access.py`, move the user-scoped voice-profile routes from `STUDIO` to `SIGNED_IN` with an owner check in the handler, keep Platform_Account cloning limited to Authors and Admins in the handler, and add the policies of every new route. Register the new routers in `luim/api/app.py`/`luim/api/wiring.py` behind the existing CSRF middleware.
    - Hand-edit `tests/access/route_policies.snapshot.json` so the diff contains exactly the rows of the design's API table (policy, CSRF flag, rate limit).
    - _Requirements: 25.1, 25.2, 25.3, 30.1_
  - [ ] 6.9 Write API and access tests in `tests/elevenlabs/test_key_format_property.py`, `tests/access/test_elevenlabs_isolation_property.py`, `tests/elevenlabs/test_validation_response_property.py`, `tests/api/test_elevenlabs_api.py` and `tests/access/test_elevenlabs_access.py`
    - **Property 5: Key format check gates every ElevenLabs call** (add to the existing file; route-level: 422, zero mock requests, no row change). **Validates: Requirements 4.2, 4.3**
    - **Property 22: Isolation of another user's objects**. **Validates: Requirements 25.4**
    - **Property 23: Failed validation responses carry no ElevenLabs data**. **Validates: Requirements 27.4**
    - Examples: response shapes, `Cache-Control: no-store`, 429 with `Retry-After` and no ElevenLabs call for each limited route, fail-closed validation limiter, CSRF rejection for every state-changing route, Learner 403 for Platform_Account cloning, Admin 422 for another user's voice, Admin_Console fields, publish rules, Program_Builder estimate under `user_elevenlabs`, preview 404 cases, and the route policy snapshot match.
    - _Requirements: 4.2, 4.3, 19.7, 20.5, 25.3, 25.4, 25.6, 25.7, 27.3, 27.4, 30.1, 30.6, 33.10_
  - [ ] 6.10 Write the mocked-transport integration flows in `tests/integration/test_elevenlabs_flows.py`
    - `integration` marker, Postgres and Redis from docker compose, ElevenLabs through the `mock_elevenlabs` transport only. Cover connect; rotate to the same and to a different account (prompt, confirm); disconnect; missing permissions; invalid and expired keys; IP-allowlist 403; quota exceeded; voice not found; a Shared_Voice no longer shared; ElevenLabs 5xx and timeouts; disconnect while a run is queued and while it narrates; consent revocation while narrating; billing-mode change requiring confirmation. Each test also asserts the Audit_Log entries of Req 26.
    - _Requirements: 7.3, 7.4, 7.5, 8.1, 8.4, 9.1, 9.2, 13.5, 22.2, 22.3, 22.6, 23.1, 23.2, 23.3, 23.5, 23.7, 24.7, 26.1, 26.2, 26.3, 33.8_

- [ ] 7. Checkpoint: API and routes
  - Commands:
    - `.\.venv\Scripts\python.exe -m pytest -m "not integration" tests\elevenlabs tests\api tests\access -q`
    - `.\.venv\Scripts\python.exe -m pytest -m "not integration" -q`
    - `docker compose up -d postgres redis`
    - `.\.venv\Scripts\python.exe -m alembic upgrade head`
    - `.\.venv\Scripts\python.exe -m pytest -m integration tests\integration\test_elevenlabs_flows.py tests\migrations -q`
  - Ensure all tests pass, ask the user if questions arise. Stop here and wait for the user's command output before starting task 8.

- [ ] 8. One-minute enrollment and account-aware cloning
  - [ ] 8.1 Implement the enrollment changes and the clone account selection
    - In `luim/config/schema.py` and `config/base.yaml`, set `voice.enrollment.min_total_seconds` to default 60 with the range 30–600.
    - Add the pure `enrollment_accepted(seconds, target) -> bool` (`seconds >= target`) in `luim/voice_engine/preprocessing.py` and saturate the duration part of the quality score at the configured target instead of `TARGET_ENROLLMENT_SECONDS`.
    - In `luim/api/routers/voice.py`, measure Clean_Speech after silence trim when preprocessing is installed, else the raw duration with the warning `length_not_measured_after_cleanup`; reject short enrollments with 422 `{"measured_seconds", "missing_seconds"}` and store nothing. In `luim/api/routers/voice_upload.py`, use the same function for clip approval. Add `GET /api/voice/enrollment/config` returning `{target_seconds, prompt_ids, extra_prompt_ids}` and add it to the route policy snapshot.
    - Clone activation: `for_user` with an `active` connection (holding `user`, no retry with the Platform_Key), else the Platform_Key for `STUDIO` roles, else 403 for Learners at start and activate with no sample stored. Set the LUIM clone description prefix in both accounts; store a `luim_clone` Narration_Voice on success; on missing Voices write, plan, voice slot or quota failures keep the profile `pending_verification` and the samples and show the cause.
    - In the revoke and delete paths, call `voices.disable_for_profile` before purging samples, then delete the ElevenLabs voice with the holding account's key; for a user-held voice without a usable key keep the profile disabled, tell the user the voice remains in their ElevenLabs account, and audit the outcome.
    - _Requirements: 16.1, 16.2, 16.3, 16.4, 16.5, 16.6, 16.7, 16.8, 16.9, 17.1, 17.5, 17.6, 17.7, 17.9, 17.10, 24.1, 24.6, 25.3_
  - [ ] 8.2 Write enrollment tests in `tests/voice/test_enrollment_minimum_property.py` and `tests/api/test_enrollment_elevenlabs.py`
    - **Property 12: Enrollment minimum is a monotonic threshold** (microphone and upload paths give the same answer). **Validates: Requirements 17.7, 17.9, 17.11, 33.7**
    - Examples: clean-speech measurement, raw fallback warning, 422 body, upload approval, config endpoint, setting range refusal, clone in the user's account versus the Platform_Account, no Platform_Key retry after a User_Key clone failure, Learner 403 with no sample stored, clone failure keeps `pending_verification`, revocation disables rows in both accounts and the "remains in your ElevenLabs account" outcome.
    - _Requirements: 16.1, 16.2, 16.5, 16.6, 16.7, 16.8, 16.9, 17.1, 17.5, 17.6, 17.7, 17.9, 17.11, 24.6, 33.7, 33.10_

- [ ] 9. Privacy, PII_Inventory, audit and secret scan
  - [ ] 9.1 Implement export, deletion and retention for the new data
    - In `luim/privacy/export.py`, add `elevenlabs.json` with the Connection_Metadata without `key_ct`, `key_last4` or the Masked_Key, and every `narration_voices` row of the user with `source_fields`.
    - In `luim/privacy/deletion.py`, add a step before `delete_rows` that deletes each `luim_clone` row with `holding = user` at ElevenLabs with the User_Key; a missing or rejected key marks the step "not deletable by LUIM" and the confirmation states that the voices remain in the user's ElevenLabs account. Then delete the connection row and the user's `narration_voices` rows. Delete no `library`, `premade`, `generated` or `linked_clone` voice at ElevenLabs.
    - In `luim/privacy/retention.py` (and the purger list used by `luim/workers/privacy.py`), add purgers for `elevenlabs_connections` rows with `purge_after < now()` and for soft-deleted `narration_voices` rows with empty `course_refs` older than the retention period.
    - _Requirements: 8.2, 18.6, 29.1, 29.2, 29.3, 29.4_
  - [ ] 9.2 Amend the PII_Inventory and add the ElevenLabs secret-scan rule
    - In `docs/privacy/pii_inventory.yaml`, amend the voice recordings entry: recipient is the user's own ElevenLabs_Account when an `active` connection exists, else the Platform_Account.
    - Create `.gitleaks.toml` that extends the default gitleaks rules and adds an `elevenlabs-api-key` rule with the placeholder prefix `TO-BE-SET-BY-OPERATOR` (decision A8). Pass `--config .gitleaks.toml` in the gitleaks steps of `.github/workflows/ci.yml`. Create `scripts/check_elevenlabs_secret_rule.py`, which exits 1 with a reminder while the placeholder is present, and add it as a `checks` step in `ci.yml`.
    - _Requirements: 29.5, 29.6, 30.7_
  - [ ] 9.3 Write privacy and leak tests in `tests/privacy/test_elevenlabs_deletion_property.py`, `tests/privacy/test_elevenlabs_export.py` and `tests/security/test_elevenlabs_key_leak.py`
    - **Property 25: Account deletion deletes only LUIM clones in the user's account**. **Validates: Requirements 29.2, 29.4**
    - Examples: export contents without key material; "not deletable by LUIM" with a missing or rejected key; retention purgers; `scripts/check_pii_inventory.py` passes with the new columns.
    - Leak check: a test run with a sentinel User_Key scans API responses, run state, captured logs, Audit_Log rows, metrics labels, cache keys and the export for any 5-character window of the key.
    - _Requirements: 6.1, 6.2, 18.6, 26.4, 29.1, 29.2, 29.3, 29.4, 29.5, 33.9_

- [ ] 10. Frontend
  - [ ] 10.1 Implement the API clients
    - Create `frontend/src/api/elevenlabs.ts` with typed calls for every route of the design's API table. The key is a function argument only: never stored, never in a URL, never logged.
    - In `frontend/src/api/voice.ts`, add the link fields (`is_own_voice`, `save_as`, the offer result), `narration_usable`/`legacy_reason`, and `getEnrollmentConfig()`. In `frontend/src/api/courses.ts`, send `narration_voice_id` and read the Billing_Mode and quota of the estimate. In `frontend/src/runs/programsApi.ts`, add `narration_voice_id`, the narration billing note and `confirmNarration(runId, billingMode)`.
    - _Requirements: 6.4, 6.5, 11.5, 15.3, 20.5, 21.1, 23.7_
  - [ ] 10.2 Implement the ElevenLabs settings section and the status banner
    - Create `frontend/src/pages/settings/ElevenLabsSection.tsx` and mount it in the rebrand's Settings view under `frontend/src/views/settings/`. Include the API-key-only explanation; the key field (`type="password"`, `autocomplete="off"`, `spellcheck={false}`, `autoCapitalize="off"`, visible label, errors linked with `aria-describedby` and announced in a polite live region), cleared in a `finally` after every submit; the 20-character notice with the checkbox that sets `tts_probe_ack`; Connect, Replace key, Check again and Disconnect; the permission list by ElevenLabs permission name; the quota in the user's locale and UTC with the read time, or the "quota not available" texts; links from config with "(opens in a new tab)" in the accessible name; the statement that plans, credits and premium voices are bought on ElevenLabs. Show the account-change prompt and the disconnect confirmation (with the Req 8.4 text) as modal dialogs that trap focus, close on Escape and return focus to the trigger; move focus to the result heading after connect, rotate and disconnect.
    - Create `frontend/src/components/voice/ElevenLabsStatusBanner.tsx` and show it on the settings section and on `frontend/src/pages/RunPage.tsx` for `invalid` and `restricted` with the cause and action.
    - _Requirements: 4.1, 5.6, 5.8, 6.5, 6.6, 7.4, 8.4, 9.3, 10.1, 10.2, 10.3, 10.4, 10.5, 30.5, 31.2, 31.3, 31.6, 31.7_
  - [ ] 10.3 Write settings tests in `frontend/src/pages/settings/ElevenLabsSection.test.tsx` and `frontend/src/api/elevenlabs.test.ts`
    - Key field attributes; field cleared after success and after failure; spies on `localStorage`, `sessionStorage`, IndexedDB and `document.cookie` record no write of the key; no request URL contains the key; permission list, quota and banner states; modal focus trap, Escape and focus return; live-region announcements; external link names.
    - _Requirements: 6.5, 6.6, 9.3, 10.1, 10.3, 31.2, 31.3, 31.6, 31.7, 33.9_
  - [ ] 10.4 Implement the Voice_Picker, the Voice_Library view and the preview button
    - Create `frontend/src/components/voice/VoicePicker.tsx`: groups by Voice_Source, holding account label, availability reason (unavailable rows not selectable), default selection, Refresh, the status banner, and the link flow hand-off for "cloned voice not yet linked".
    - Create `frontend/src/components/voice/VoiceLibrary.tsx`: search box and filter selects (language, accent, gender, age, use case, category), 20 per page, "Add to my ElevenLabs voices" or a "Connect ElevenLabs" link, add-failure causes, "Voice_Library is unavailable right now" with Retry, live-region announcements, keyboard operable in a logical order with a visible focus indicator of at least 3:1.
    - Create `frontend/src/components/voice/PreviewButton.tsx`: `<button aria-pressed>` named "Play preview of {name}", plays only on click from the proxy URL, "preview not available" on error. Render every ElevenLabs string as React text.
    - _Requirements: 11.1, 11.2, 11.3, 11.4, 11.7, 12.1, 12.2, 12.6, 12.7, 12.8, 13.1, 13.2, 13.5, 14.3, 14.5, 30.5, 31.4, 31.5_
  - [ ] 10.5 Write Voice_Picker tests in `frontend/src/components/voice/VoicePicker.test.tsx`, `VoiceLibrary.test.tsx` and `PreviewButton.test.tsx`
    - Grouping and labels, unavailable rows not selectable with the reason, default selection, connected versus not-connected add controls, filters passed to the API, paging, unavailable-library retry, preview accessible name and `aria-pressed`, no playback without a click, "preview not available", and ElevenLabs strings containing markup rendered as text.
    - _Requirements: 11.1, 11.7, 12.2, 12.6, 12.7, 12.8, 13.1, 13.2, 30.5, 31.4, 31.5_
  - [ ] 10.6 Implement the enrollment UI, the link offer and the legacy profile label
    - In `frontend/src/audio/prompts.ts`, export `DEFAULT_PROMPT_IDS` (8 ids covering `calm`, `phonetic`, `question`, `numbers`, `emphasis`, `energetic`, `technical`) and `EXTRA_PROMPT_IDS` (4 unused ids). Create the pure `frontend/src/components/enrollmentProgress.ts` (`formatProgress(seconds, target)` → `m:ss of m:ss`).
    - In `frontend/src/components/VoiceEnrollmentMicrophone.tsx`, remove `INSTANT_CLONE_TARGET_SECONDS`, read `target_seconds` from the config endpoint, show the progress text, keep `PRE_ROLL_MS`, the capture settings, the 30 s auto-stop and the per-prompt estimate, and after a 422 "too short" keep the takes and offer the extra prompts. Show the 403 "connect an ElevenLabs account" message for Learners.
    - In `frontend/src/components/LinkElevenLabsVoice.tsx`, add the "this is my own voice" choice, the refusal text for someone else's voice, and the offer to save as `library`, `premade` or `generated`. In `frontend/src/pages/ProfilesPage.tsx` and `ProfileDetailPage.tsx`, show "not usable for narration" with the fix for legacy profiles.
    - _Requirements: 2.4, 15.3, 15.4, 15.5, 15.7, 16.9, 17.2, 17.3, 17.4, 17.8_
  - [ ] 10.7 Write enrollment UI tests in `frontend/src/components/enrollmentProgress.test.ts`, `frontend/src/audio/prompts.test.ts`, `VoiceEnrollmentMicrophone.test.tsx` and `LinkElevenLabsVoice.test.tsx`
    - **Property 13: Enrollment progress format**. **Validates: Requirements 17.3**
    - Examples: the default set has 8 prompts covering the seven styles and the extras are unused; the target comes from the server; takes kept and extras offered after a 422; pre-roll kept; the link offer and refusal; the legacy label.
    - _Requirements: 2.4, 15.3, 15.5, 15.7, 17.2, 17.3, 17.4, 17.8_
  - [ ] 10.8 Add the voice choice to the new-course form, Program_Builder and the course voice change
    - Use `VoicePicker` in `frontend/src/pages/NewCoursePage.tsx` and `newCourseForm.ts` (including the rebrand's Create view in `frontend/src/views/create/` and the Program_Builder prefill), sending `narration_voice_id`.
    - In `frontend/src/runs/EstimateStep.tsx`, show the Billing_Mode and "narration is billed to your ElevenLabs plan" when narration is excluded. In `frontend/src/runs/PausedRunPanel.tsx`, show the `awaiting_narration_confirmation` state with the new Billing_Mode and estimate and a Confirm button calling `confirmNarration`.
    - In `frontend/src/pages/courseEdit/NarrationVoiceSection.tsx`, replace the profile select with `VoicePicker` and show characters, Billing_Mode and the remaining quota or the Credits/USD estimate.
    - _Requirements: 11.5, 20.5, 21.1, 23.3, 23.7_
  - [ ] 10.9 Write voice-choice tests in `frontend/src/runs/EstimateStep.test.tsx`, `frontend/src/runs/PausedRunPanel.test.tsx` and `frontend/src/pages/courseEdit/NarrationVoiceSection.test.tsx`
    - Update the existing tests: `narration_voice_id` sent from each form, the `user_elevenlabs` estimate note, the paused confirmation flow, and the course voice estimate with quota versus Credits.
    - _Requirements: 11.5, 20.5, 21.1, 23.7_
  - [ ] 10.10 Write the accessibility end-to-end suite in `frontend/e2e/elevenlabs.a11y.spec.ts`
    - With the API mocked through `page.route` (no ElevenLabs request), run axe with the WCAG 2.1 A and AA tags on the ElevenLabs settings section (connected, restricted, invalid, disconnected), the Voice_Picker, the Voice_Library with filters, and the Enrollment_UI: zero violations, keyboard-only walkthroughs, focus return after both modal dialogs, live-region announcements, external link names, and the visible focus indicator.
    - _Requirements: 31.1, 31.2, 31.3, 31.5, 31.6, 31.7_

- [ ] 11. Checkpoint: frontend (and the enrollment and privacy backend)
  - Commands:
    - `.\.venv\Scripts\python.exe -m pytest -m "not integration" tests\voice tests\api tests\privacy tests\security -q`
    - `.\.venv\Scripts\python.exe -m pytest -m "not integration" -q`
    - `.\.venv\Scripts\python.exe scripts\check_pii_inventory.py`
    - `Push-Location frontend`
    - `npm.cmd test`
    - `npx.cmd tsc --noEmit`
    - `npx.cmd vite build`
    - `npx.cmd playwright test e2e/elevenlabs.a11y.spec.ts`
    - `Pop-Location`
  - Ensure all tests pass, ask the user if questions arise. Stop here and wait for the user's command output before starting task 12.

- [ ] 12. Documentation
  - [ ] 12.1 Write the voice documentation and update the operator docs
    - Create `docs/VOICE_ENROLLMENT.md`: connecting an ElevenLabs account by API key, the Key_Permissions and how to fix a `restricted` key, the IP allowlist note, the three Billing_Modes, the 1-minute enrollment with 8 prompts and 4 extras, the Voice_Sources and consent rules, and the removal of the In_App_Voice_Providers with the behaviour of Legacy_Narration. State no ElevenLabs price, plan name or plan limit.
    - Update `README.md`, `DEPLOYMENT_GUIDE.md`, `.env.example` and `.env.production.example`: remove XTTS, Piper and `CARTESIA_API_KEY` setup, document `ELEVENLABS_API_KEY`, the new `voice.elevenlabs.*` settings with their defaults (including `preview.max_bytes: 5242880`), the operator confirmation of `voice.elevenlabs.links`, the secret-scan prefix step, and the fixture recording procedure of `tests/fixtures/elevenlabs/README.md`.
    - _Requirements: 32.1, 32.3, 32.4_
  - [ ] 12.2 Write the documentation text checks in `tests/docs/test_elevenlabs_docs.py`
    - Assert that `docs/VOICE_ENROLLMENT.md` covers each Req 32.3 topic, and that it, the `config/base.yaml` comments and the frontend UI strings of the new components contain no price pattern (currency amounts), no ElevenLabs plan name from a fixed list and no plan limit.
    - _Requirements: 32.3, 32.4_

- [ ] 13. Final checkpoint: full backend, frontend, end-to-end and axe
  - Operator steps:
    1. Confirm the three URLs of `voice.elevenlabs.links` in `config/base.yaml` (decision OQ10) and report any change.
    2. Replace `TO-BE-SET-BY-OPERATOR` in `.gitleaks.toml` with the key prefix seen in a test-account ElevenLabs key (decision A8). Do not paste a full key anywhere.
    3. Optional: record real fixtures from an ElevenLabs test account as described in `tests\fixtures\elevenlabs\README.md`, replace ids and personal fields, and set `"synthetic": false` (assumptions A3, A4, A5, A9).
  - Commands:
    - `.\.venv\Scripts\python.exe scripts\check_elevenlabs_secret_rule.py`
    - `.\.venv\Scripts\python.exe scripts\check_pii_inventory.py`
    - `.\.venv\Scripts\python.exe scripts\check_brand_literals.py`
    - `.\.venv\Scripts\python.exe scripts\check_package_rename.py`
    - `.\.venv\Scripts\python.exe -m pytest -m "not integration" -q`
    - `docker compose up -d postgres redis`
    - `.\.venv\Scripts\python.exe -m alembic upgrade head`
    - `.\.venv\Scripts\python.exe -m pytest -m integration -q`
    - `Push-Location frontend`
    - `npm.cmd test`
    - `npx.cmd tsc --noEmit`
    - `npx.cmd vite build`
    - `npx.cmd playwright test e2e`
    - `Pop-Location`
    - `node scripts\check-built-origins.mjs frontend\dist`
  - Ensure all tests pass, ask the user if questions arise. Wait for the user's results and fix any reported failure before marking this task complete.

## Notes

- All sub-tasks are required, test sub-tasks included. None carries the optional `*` marker.
- Related properties are grouped into one test sub-task to keep the list compact. Each property is still its own test, named after the design's Correctness Property.
- Implementation agents do not run commands. Every test run, the `git rm` of the Piper and XTTS files at checkpoint 5, the link confirmation, the secret-scan prefix and any fixture recording happen at the checkpoints and need the user's results before work continues.
- Until the operator sets the secret-scan prefix at the final checkpoint, `scripts/check_elevenlabs_secret_rule.py` fails on purpose and names the step.
- Each `ddi_ai/...` path in the requirements and design corresponds to the `luim/...` path used here.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1", "2.1", "3.2", "4.1"] },
    { "id": 1, "tasks": ["1.2", "2.2", "4.2"] },
    { "id": 2, "tasks": ["1.3", "2.3", "2.4", "4.3"] },
    { "id": 3, "tasks": ["1.4", "1.5", "2.5", "3.1", "4.4"] },
    { "id": 4, "tasks": ["3.3", "4.5"] },
    { "id": 5, "tasks": ["4.6"] },
    { "id": 6, "tasks": ["4.7"] },
    { "id": 7, "tasks": ["4.8"] },
    { "id": 8, "tasks": ["6.3"] },
    { "id": 9, "tasks": ["6.1", "6.2"] },
    { "id": 10, "tasks": ["6.4", "6.6"] },
    { "id": 11, "tasks": ["6.5", "6.7"] },
    { "id": 12, "tasks": ["6.8"] },
    { "id": 13, "tasks": ["6.9", "6.10"] },
    { "id": 14, "tasks": ["8.1", "9.1", "9.2"] },
    { "id": 15, "tasks": ["8.2", "9.3"] },
    { "id": 16, "tasks": ["10.1"] },
    { "id": 17, "tasks": ["10.2", "10.6"] },
    { "id": 18, "tasks": ["10.3", "10.4", "10.7"] },
    { "id": 19, "tasks": ["10.5", "10.8"] },
    { "id": 20, "tasks": ["10.9"] },
    { "id": 21, "tasks": ["10.10"] },
    { "id": 22, "tasks": ["12.1"] },
    { "id": 23, "tasks": ["12.2"] }
  ]
}
```
