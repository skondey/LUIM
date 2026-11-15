# Requirements Document

## Introduction

LUIM narrates courses with ElevenLabs voices only. The in-app voices (the stock Piper voice, XTTS, the Cartesia/OpenVoice/F5-TTS/PlayHT configuration values and the offline `fake` provider outside the test profile) are removed from narration. Courses already narrated with those voices stay playable until they are re-narrated.

Each user can connect their own ElevenLabs account from the LUIM UI. ElevenLabs offers third-party access only through API keys, with no OAuth flow ([ElevenLabs API Authentication](https://elevenlabs.io/docs/api-reference/authentication); [Why can't I access my voices via third-party services?](https://elevenlabs.io/docs/help-center/product/voices/my-voices/why-cant-i-access-my-voices-via-third-party-services)). The user pastes an API key once. LUIM validates the key at ElevenLabs, checks its permissions, stores it encrypted, never shows it again except for its last 4 characters, and deletes it when the user disconnects. Narration for that user's runs is then billed to the user's ElevenLabs plan. Plans, credits and premium voices are bought on ElevenLabs: LUIM links out to ElevenLabs and processes no ElevenLabs payment. LUIM shows the user's ElevenLabs character quota when the key allows it.

A user who does not connect still narrates with the platform's ElevenLabs key. Metered runs pay for that narration in LUIM Credits through the existing Credit flow. When a user's own key narrates, LUIM charges no Credits for narration; LLM and other costs keep their existing metering.

A user picks a voice in one of these ways:
- browse, search and preview the ElevenLabs Voice Library and add a shared voice to their own ElevenLabs account
- pick a premade voice or a voice already in their ElevenLabs "My Voices"
- link a voice they cloned on ElevenLabs
- record or upload their own short sample in LUIM, which is cloned (Instant Voice Clone) in their own ElevenLabs account, or in the platform account when they are not connected

The recording needed for an Instant Voice Clone drops from 3 minutes to about 1 minute of clean speech, with fewer prompts. The noise pre-roll, the cleanup chain and the quality score stay.

Consent and safety rules stay as they are. Cloning one's own voice still needs the signed consent and the self-attestation (or live verification). Cloning someone else's voice still needs live verification or is refused. Library and premade voices need no clone consent, but LUIM records where each one came from. A voice in one user's ElevenLabs account is never usable by anyone else.

This spec builds on, and keeps the guarantees of:
- `.kiro/specs/ddi-ai-autonomous-course-creator` (the parent spec: Voice_Engine, consent Req 11)
- `.kiro/specs/author-voice-and-video-quality-fix` (attestation mode, cleanup chain, quality score, bugfix 2.19 to 2.21, 3.4, 3.5)
- `.kiro/specs/paid-access-security-and-assistant` (roles, Access_Gate, Credits, Credit_Ledger, Audit_Log, Log_Redactor, PII_Inventory, CSRF, CSP, rate limits, WCAG 2.1 AA, data subject rights)
- `.kiro/specs/luim-rebrand-and-custom-branding` (product name LUIM, clone description prefix of its Requirement 5)

Terms defined in those glossaries keep their meaning here. Paths below use the current package name `ddi_ai/`. The rebrand spec renames the package to `luim/`, so each `ddi_ai/...` path moves to the matching `luim/...` path.

This spec amends the following earlier requirements. Each amendment is stated again in the requirement that makes it:
- parent Req 6.8 (3 to 5 minutes of audio for instant cloning) becomes about 1 minute (Requirement 17)
- parent Req 9.2 and 9.3 (Cartesia, PlayHT, Azure, XTTS-v2, F5-TTS, StyleTTS2 and OpenVoice adapters) and Req 17.12 (fallback to an alternate provider) no longer apply to narration (Requirement 1)
- paid-access Req 11.1 (estimate including voice synthesis) excludes narration billed to a connected ElevenLabs account (Requirement 20)
- paid-access Req 11.8 and Req 12.1 (Learners narrate with the stock voice only; Learners have no voice studio access) are widened so that Learners can choose ElevenLabs voices for their own Custom_Courses (Requirement 25, Open Question 1)
- author-voice bugfix 2.21 (stop before rendering when a named profile is unusable) now applies to every run, including runs without a voice profile (Requirement 3)

## Findings from the repository

These findings come from reading the code and specs listed in the task. They shape the requirements below.

1. **Providers.** `ddi_ai/voice_engine/providers/registry.py` registers `fake`, `elevenlabs`, `xtts` and `piper`. `_piper_factory` silently returns the `fake` provider (a test tone) when `piper-tts` is not installed. No Cartesia or OpenVoice adapter exists; those names appear only as configuration and database values: `VoiceProvider` in `ddi_ai/config/schema.py` (`elevenlabs`, `cartesia`, `xtts`, `f5tts`, `playht`), `VOICE_PROVIDERS` in `ddi_ai/db/tables.py` and `VoiceProviderName` in `ddi_ai/models/voice.py` (`elevenlabs`, `cartesia`, `xtts`, `openvoice`, `other`), `CARTESIA_API_KEY` in `ddi_ai/config/loader.py` and `ddi_ai/security/secrets_check.py`.
2. **Configuration.** `config/base.yaml` sets `voice.alternate_provider: cartesia` and `voice.fallback_chain: [cloned_voice, alternate_provider, stock_voice]`, but no runtime code reads `fallback_chain` or `alternate_provider` (they are only validated in `schema.py`). `config/profiles/dev.yaml` sets `voice.engine_provider: fake` and `voice.stock_voice.provider: piper`. `config/profiles/test.yaml` sets `engine_provider: fake`.
3. **Single platform key.** `ElevenLabsProvider` (`ddi_ai/voice_engine/providers/elevenlabs.py`) takes one key. `from_config` reads only `config.secrets.elevenlabs_api_key` (`ELEVENLABS_API_KEY`). The key is a `SecretStr`, is redacted from provider error text and is hidden in `__repr__`. Nothing supports a per-user key yet.
4. **Error mapping.** `ElevenLabsProvider._raise_for` turns every 401/403 into `VoiceProviderAuthError` with the text "check ELEVENLABS_API_KEY". ElevenLabs uses HTTP 400/401 with a `detail.status` value such as `invalid_api_key`, `voice_not_found` or `quota_exceeded` ([API error code 400 or 401](https://elevenlabs.io/docs/help-center/technical/api-error-code-400-or-401)). An exhausted quota is therefore reported today as a bad platform key. ElevenLabs also rejects a key used from an address outside its IP allowlist with 403 ([API Authentication](https://elevenlabs.io/docs/api-reference/authentication)).
5. **Voice lookup.** `describe_voice` calls `GET /v1/voices/{voice_id}` and returns `category`, `is_owner`, `sharing.original_voice_id` and `description`. `verify_stock_voice` accepts only the `premade` category.
6. **Linking.** `link_provider_voice` in `ddi_ai/api/routers/voice_verification.py` accepts only `cloned` or `professional` voices owned by the platform key's account. It refuses Voice Library voices (`is_owner` false or `original_voice_id` set) with 422, and premade or generated voices too. It always uses the platform key. The CLI `ddi voice link` calls the same function.
7. **Narration path.** `VoiceHandler` in `ddi_ai/orchestrator/phases.py` narrates with a voice profile, or with `voice.stock_voice` when the run names none. When the stock voice is unusable and `voice.required` is false, `_skip` records "narration skipped" and the run continues without narration. `is_fake_voice` refuses fake-backed profiles outside the `test` profile. `elevenlabs_credit_check` enforces `voice.elevenlabs.credit_cap` (bugfix 2.19). `_tts_price` prices narration only for the stock-voice provider, from `voice.stock_voice.usd_per_1k_chars`; with no price, narration is recorded as $0 with a warning.
8. **Metering.** `RunMeter` (`ddi_ai/billing/run_meter.py`) meters Program_Builder runs only (`run.params["billing"] == "program_builder"`). `VoiceHandler` calls `_meter_step` before each priced lesson and `_meter_record` after it. `RunMeter.record` also adds the cost to the monthly per-user and platform caps (`CostUsage`). Narration through a user's own key must therefore skip both the Credit charge and the platform caps.
9. **Program_Builder.** `ddi_ai/api/routers/programs.py` forces `voice_profile_id = "stock"` and logs "narration uses the stock voice" (paid-access Req 11.8). `ProgramRequest` has no voice field.
10. **Who owns voices.** Every voice route uses `studio_user = require_user(STUDIO)` (Authors and Admins). `voice_profiles.owner_id` holds the user id. `POST /api/courses/{slug}/voice` (`ddi_ai/api/routers/courses.py`) lets an Admin name any user's profile by id.
11. **Recording length.** `VoiceEnrollmentSection.min_total_seconds` defaults to 180 s ("Req 6.8: 3-5 minutes"). The microphone endpoint sums raw WAV durations before cleanup. `voice_upload.py` sums approved clip durations against the same setting. `frontend/src/components/VoiceEnrollmentMicrophone.tsx` has `INSTANT_CLONE_TARGET_SECONDS = 180` and requires all 15 prompts of `frontend/src/audio/prompts.ts`. `PRE_ROLL_MS = 3000` in `frontend/src/audio/preroll.ts`. The quality score in `ddi_ai/voice_engine/preprocessing.py` already saturates its duration part at `TARGET_ENROLLMENT_SECONDS = 60`.
12. **Encryption.** `ddi_ai/security/crypto.py` provides `Envelope`: one AES-256-GCM data key per category, wrapped by the KEK from `DDI_DATA_KEK` (`LUIM_DATA_KEK` after the rebrand), with field AAD `table.column.row_id`. The categories in use include `email`, `voice` and `mfa`. `VoiceVault` refuses with 503 `voice_data_unavailable` when the key is missing.
13. **Data.** `ddi_ai/db/tables.py` has no table for third-party credentials. The latest migration is `20261201_0011_drop_plain_email.py`. PII columns are marked with `info={"pii": ...}` and checked against `docs/privacy/pii_inventory.yaml` by `scripts/check_pii_inventory.py`. The inventory already lists `elevenlabs` as a recipient of names and voice recordings.
14. **Rate limits and CSRF.** A shared `RedisRateLimiter` (`app.state.auth_rate_limiter`) and a per-process global limiter exist (`ddi_ai/api/app.py`). CSRF protection is described by paid-access Req 19.3.
15. **Clone description.** LUIM clones carry the description prefix `"DDI-Ai voice profile "` today. Rebrand Requirement 5 changes it to `"LUIM voice profile "` and keeps the old prefix recognised.
16. **Public-figure block and synthesis audit.** Author-voice bugfix 3.5 requires the public-figure block, synthesis audit logging and rate limits to stay in force. A text search of `ddi_ai/` found no code named after a public-figure check. The design must locate the current implementation or add one; this spec only requires that the guarantee stays.
17. **Previews.** The ElevenLabs voice objects include a `preview_url` hosted outside LUIM ([Get voice](https://elevenlabs.io/docs/api-reference/get-voice)). The production CSP in `frontend/nginx.conf` allows only `'self'` sources, so the browser cannot play those URLs directly.
18. **Narrator record.** `write_narrator` writes `courses/<slug>/narration/narrator.json` with the voice descriptor (and the Piper licence note for Piper narration). Narration fingerprints use the profile id or `stock:<provider>:<voice id>`, so a voice change re-synthesises.

## Glossary

- **Platform**: The LUIM web application (FastAPI backend, React dashboard, storage, workers). Same meaning as Platform in the paid-access and rebrand specs.
- **ElevenLabs**: The third-party text-to-speech and voice-cloning service at `api.elevenlabs.io`. After this feature it is the only service that produces narration.
- **ElevenLabs_Account**: An account at ElevenLabs with its own plan, character quota, voice slots and My_Voices.
- **Platform_Account**: The ElevenLabs_Account of the Platform operator, reached with the Platform_Key.
- **Platform_Key**: The ElevenLabs API key in the `ELEVENLABS_API_KEY` environment variable.
- **User_Key**: An ElevenLabs API key that a LUIM user pasted to connect their own ElevenLabs_Account.
- **ElevenLabs_Connection**: The stored link between one LUIM user and one ElevenLabs_Account: the encrypted User_Key plus Connection_Metadata. A user has at most one.
- **Connection_Status**: The state of an ElevenLabs_Connection: `active` (the key works and has the Required_Permissions), `restricted` (the key works but lacks a Required_Permission) or `invalid` (ElevenLabs rejects the key, for example because it was revoked or expired).
- **Connection_Metadata**: The non-secret data of an ElevenLabs_Connection: Masked_Key, Connection_Status, Key_Permission results, connected, last validated and last rotated times, the last error code, and the Account_Fingerprint.
- **Account_Fingerprint**: An HMAC under the Platform index key of the ElevenLabs user id returned by ElevenLabs. Used only to tell whether a new User_Key belongs to the same ElevenLabs_Account. Stored only when the User_Key can read the user id.
- **Masked_Key**: The text `••••` followed by the last 4 characters of a User_Key. The only form in which any part of a User_Key leaves the backend.
- **Key_Permission**: An ElevenLabs API key permission that LUIM uses: Voices read, Voices write, Text to Speech, and User read.
- **Required_Permission**: Voices read and Text to Speech. Voices write is needed only to clone or add voices. User read is needed only to show the quota and compute the Account_Fingerprint.
- **ElevenLabs_Connector**: The backend component that validates, stores, rotates and deletes User_Keys and calls ElevenLabs with them.
- **Credential_Vault**: The Envelope encryption of User_Keys under a dedicated data key category `provider_credentials`, with AAD bound to the owning row.
- **Voice_Library**: The ElevenLabs catalogue of voices that other ElevenLabs users share publicly.
- **Shared_Voice**: A voice listed in the Voice_Library.
- **Premade_Voice**: A voice ElevenLabs provides to every account (category `premade`).
- **My_Voices**: The voices in one ElevenLabs_Account: clones, generated voices and Shared_Voices added to that account.
- **Voice_Source**: How a Narration_Voice came to exist. One of: `premade`, `library` (a Shared_Voice added to an account), `generated` (made with ElevenLabs voice design in the account), `luim_clone` (cloned by LUIM from enrollment audio) or `linked_clone` (cloned by the user on ElevenLabs and linked with attestation).
- **Clone_Source**: A Voice_Source of `luim_clone` or `linked_clone`. A Clone_Source is someone's likeness and needs a Consent_Record.
- **Narration_Voice**: A voice a user may narrate with: an ElevenLabs voice id, the ElevenLabs_Account it lives in (Platform_Account or the owner's own account), its Voice_Source, its owner and its Voice_Source_Record.
- **Voice_Source_Record**: The stored provenance of a Narration_Voice: ElevenLabs voice id, Voice_Source, holding account, the sharing and licence fields ElevenLabs returned (for `library`), the user who added or linked it and the UTC time.
- **Voice_Picker**: The UI where a user browses, previews and selects Narration_Voices, including its Voice_Library view.
- **Preview_Proxy**: The backend endpoint that fetches an ElevenLabs preview audio file and serves it from the Platform origin.
- **Narration_Router**: The part of the narration phase (today `VoiceHandler`) that chooses the key and Narration_Voice for a run and enforces the checks of Requirements 19 to 23.
- **Billing_Mode**: How a run's narration is paid: `user_elevenlabs` (User_Key, billed to the user's ElevenLabs plan), `platform_credits` (Platform_Key, metered Program_Builder run, paid in Credits) or `platform_unmetered` (Platform_Key, Catalogue or Admin run, cost recorded on the run).
- **Run_Owner**: The user in `run.params["owner_id"]` of a generation run.
- **In_App_Voice_Provider**: Any narration provider other than ElevenLabs: Piper, XTTS, the `cartesia`, `openvoice`, `f5tts`, `playht` and `other` values, and the `fake` provider outside the Test_Profile.
- **Fake_Provider**: The offline `fake` provider in `ddi_ai/voice_engine/providers/fake.py` (a deterministic test tone).
- **Test_Profile**: The configuration profile `test` (`config/profiles/test.yaml`).
- **Legacy_Narration**: Narration audio that an In_App_Voice_Provider produced before this feature.
- **Legacy_Voice_Profile**: A voice profile stored with a provider other than `elevenlabs`, or with a `fake-` provider voice id.
- **Clean_Speech**: Enrollment audio left after the author-voice cleanup chain (high-pass, spectral noise reduction, de-click, silence trim, loudness normalisation; bugfix 2.8).
- **Enrollment_Target**: The configured amount of Clean_Speech an Instant Voice Clone needs (`voice.enrollment.min_total_seconds`, default 60 s).
- **Prompt_Set**: The sentences the microphone enrollment asks the speaker to read.
- **ElevenLabs_Quota**: The `character_count` and `character_limit` of an ElevenLabs_Account and the reset time `next_character_count_reset_unix`, as returned by `GET /v1/user/subscription` ([Get user subscription](https://elevenlabs.io/docs/api-reference/user/subscription/get)).
- **ElevenLabs_Error_Status**: The `detail.status` value in an ElevenLabs error response, such as `invalid_api_key`, `voice_not_found` or `quota_exceeded`.
- **Voice_Studio**: The voice enrollment, consent and profile pages and routes (today `STUDIO`: Authors and Admins).
- **Consent_Record**, **Self_Attestation**, **Live_Verification**: As defined by the parent and author-voice specs (signed consent; the ticked statement "This is my own voice and I have the right to clone it"; the live random-phrase check).
- **Learner**, **Author**, **Admin**, **Credit**, **Credit_Ledger**, **Program_Builder**, **Custom_Course**, **Access_Gate**, **Billing_Service**, **Audit_Log**, **Log_Redactor**, **PII_Inventory**, **Privacy_Service**, **Retention_Policy**: As defined by the paid-access spec.
- **Admin_Console**, **CI_Pipeline**: As defined by the paid-access spec.
- **Voice_Engine**: As defined by the parent spec (`ddi_ai/voice_engine/`).
- **Voice_Producer**: The narration synthesiser in `ddi_ai/agents/voice_producer.py` that chunks, synthesises, stitches and saves lesson narration and writes `narrator.json`.
- **QA_Critic**: As defined by the parent spec: the component that runs the quality gates before a lesson is published.
- **RunMeter**: The synchronous Program_Builder meter in `ddi_ai/billing/run_meter.py` (`before_step`, `record`, `settle`).
- **Frontend**: The React dashboard in `frontend/`.
- **Enrollment_UI**: The microphone enrollment page and component (`frontend/src/pages/EnrollMicrophonePage.tsx`, `frontend/src/components/VoiceEnrollmentMicrophone.tsx`).
- **CLI**: The `ddi` command (`luim` after the rebrand).
- **Test_Suite**: The backend (pytest with Hypothesis) and frontend (Vitest with fast-check, end-to-end) automated tests.

## Requirements

### Part A: ElevenLabs is the only narration provider

### Requirement 1: Remove the In_App_Voice_Providers from narration

**User Story:** As the platform owner, I want every new narration to come from ElevenLabs, so that courses never ship with the app's own synthetic voices or a test tone.

#### Acceptance Criteria

1. THE Voice_Engine SHALL offer ElevenLabs as the only provider for narration, voice cloning and voice previews.
2. WHILE the active configuration profile is the Test_Profile, THE Voice_Engine SHALL also offer the Fake_Provider.
3. IF the configuration outside the Test_Profile sets `voice.engine_provider`, `voice.default_provider` or `voice.stock_voice.provider` to any value other than `elevenlabs`, THEN THE Platform SHALL refuse to start and SHALL name each failing setting and the permitted value, without printing any secret.
4. THE Platform SHALL ignore the values of the settings `voice.alternate_provider`, `voice.fallback_chain`, `voice.xtts.*`, `voice.piper.*` and `CARTESIA_API_KEY`.
5. IF a setting listed in criterion 4 is present at startup, THEN THE Platform SHALL log one deprecation warning naming that setting.
6. WHEN narration is requested outside the Test_Profile, THE Voice_Engine SHALL build no Piper, XTTS or Fake_Provider instance, including when `piper-tts` is not installed.
7. THE Voice_Engine SHALL send narration only to the Platform_Account or to the Run_Owner's ElevenLabs_Account, as selected by Requirement 19.
8. WHILE the active configuration profile is the dev profile (`config/profiles/dev.yaml`), THE Narration_Router SHALL narrate through ElevenLabs and SHALL stop the run before narration under Requirement 3 when neither a Platform_Key nor an `active` ElevenLabs_Connection of the Run_Owner exists.

### Requirement 2: Existing narration and Legacy_Voice_Profiles

**User Story:** As a learner, I want courses that were already narrated to keep playing, so that the change of voice provider does not break what I bought.

#### Acceptance Criteria

1. THE Platform SHALL keep serving Legacy_Narration, the lesson videos built from Legacy_Narration and the `narrator.json` records of those courses unchanged until the lesson is re-narrated.
2. WHEN this feature is deployed, THE Platform SHALL start no re-narration, re-render or QA run without an explicit request from an Author or Admin.
3. WHEN a lesson with Legacy_Narration is re-narrated, THE Narration_Router SHALL narrate the lesson with an ElevenLabs Narration_Voice and SHALL replace the Legacy_Narration only after the new narration is complete for that lesson.
4. THE Platform SHALL keep every Legacy_Voice_Profile row, the profile's Consent_Record, revocation path and deletion path, and SHALL show the profile in the Voice_Studio as "not usable for narration" with the instruction to record again or link an ElevenLabs voice.
5. IF a run, a course voice change or a default-voice setting names a Legacy_Voice_Profile, THEN THE Platform SHALL refuse the request before any synthesis with HTTP 422 (API) or a run stop (orchestrator) and a message stating that the profile was made with an In_App_Voice_Provider and naming the fix.
6. WHEN a course with Legacy_Narration passes through QA again without re-narration, THE QA_Critic SHALL evaluate the existing narration with the same gates that applied before this feature.

### Requirement 3: No usable ElevenLabs voice stops the run before narration

**User Story:** As an author, I want a run without a usable voice to stop with a clear reason, so that no silent or test-tone video is ever rendered.

#### Acceptance Criteria

1. IF a run reaches narration and the Narration_Router finds no usable Narration_Voice for the run, THEN THE Narration_Router SHALL stop the run before any lesson is synthesised or rendered, whatever `voice.required` says.
2. WHEN the Narration_Router stops a run under criterion 1, THE Narration_Router SHALL record in the run log and show in the run view a reason that names the cause (no Platform_Key, empty `voice.stock_voice.voice_id`, Connection_Status not `active`, voice not found, Legacy_Voice_Profile, consent not in force) and one action that fixes the cause.
3. WHEN a run is stopped under criterion 1, THE Platform SHALL leave every existing narration file, lesson video and published version of the course unchanged.
4. WHEN a run stopped under criterion 1 is resumed after the cause is fixed, THE Narration_Router SHALL continue from narration without repeating earlier completed phases.
5. THE Narration_Router SHALL record "narration skipped" only for runs in `plan-only` mode or runs with no lesson scripts.

### Part B: Connecting an ElevenLabs account

### Requirement 4: Connect an ElevenLabs account with an API key

**User Story:** As a user, I want to paste my ElevenLabs API key once, so that LUIM can narrate with my ElevenLabs voices and plan.

#### Acceptance Criteria

1. WHILE a user is signed in, THE Platform SHALL show an "ElevenLabs" section in the user's settings with a key field, a short explanation that ElevenLabs connects by API key only, and links that open the ElevenLabs pages for creating an API key and for plans.
2. WHEN a user submits a User_Key, THE ElevenLabs_Connector SHALL treat the submission as well-formed only if the trimmed value has 16 to 256 characters drawn from letters, digits, `_` and `-`.
3. IF a submitted User_Key is not well-formed under criterion 2, THEN THE ElevenLabs_Connector SHALL return HTTP 422 naming the format rule, call no ElevenLabs endpoint and store nothing.
4. WHEN a well-formed User_Key is submitted, THE ElevenLabs_Connector SHALL validate the key at ElevenLabs under Requirement 5 before storing anything.
5. WHEN validation finds the key accepted by ElevenLabs, THE ElevenLabs_Connector SHALL encrypt the User_Key with the Credential_Vault, store the ElevenLabs_Connection with the Connection_Metadata, and return the Connection_Metadata with the Masked_Key.
6. IF ElevenLabs answers a validation request with ElevenLabs_Error_Status `invalid_api_key`, or with an HTTP 401 response that Requirement 22.1 classifies as `invalid_key`, THEN THE ElevenLabs_Connector SHALL return HTTP 422 with the message "ElevenLabs did not accept this API key", store nothing and keep any existing ElevenLabs_Connection unchanged.
7. IF ElevenLabs answers HTTP 403 to every validation request of Requirement 5.1 to 5.3, THEN THE ElevenLabs_Connector SHALL return HTTP 422 with a message stating that the key lacks permission or is limited by an IP allowlist that excludes the Platform, store nothing and keep any existing ElevenLabs_Connection unchanged.
8. IF ElevenLabs does not answer a validation request within the configured timeout (`voice.elevenlabs.validation_timeout_seconds`, default 10 s), returns HTTP 5xx, or cannot be reached, THEN THE ElevenLabs_Connector SHALL return HTTP 503 with a message stating that ElevenLabs could not be reached and the key was not saved, and SHALL store nothing.
9. IF the Credential_Vault data key is unavailable, THEN THE ElevenLabs_Connector SHALL return HTTP 503 with the code `credential_storage_unavailable`, store nothing and record the refusal in the Audit_Log.
10. THE ElevenLabs_Connector SHALL keep at most one ElevenLabs_Connection per user.
11. WHEN a user who already has an ElevenLabs_Connection submits a User_Key, THE ElevenLabs_Connector SHALL treat the submission as a key rotation under Requirement 7.

### Requirement 5: Validate and report Key_Permissions

**User Story:** As a user, I want LUIM to tell me which permissions my key is missing, so that I can fix the key in ElevenLabs instead of guessing.

#### Acceptance Criteria

1. WHEN the ElevenLabs_Connector validates a User_Key, THE ElevenLabs_Connector SHALL determine Voices read with a request that consumes no ElevenLabs characters (default: list the account's voices).
2. WHEN the ElevenLabs_Connector validates a User_Key, THE ElevenLabs_Connector SHALL determine User read by requesting the account's subscription and SHALL record the ElevenLabs_Quota when the request succeeds.
3. WHEN the ElevenLabs_Connector validates a User_Key, THE ElevenLabs_Connector SHALL determine Text to Speech by synthesising one fixed text of at most 20 characters with a Premade_Voice, after the connect form has told the user that this check uses at most 20 characters of the user's ElevenLabs quota, and SHALL discard the audio.
4. THE ElevenLabs_Connector SHALL report Voices write as "not checked" at connection time and SHALL determine Voices write on the first clone or add request under Requirements 13 and 16.
5. WHEN validation finishes, THE ElevenLabs_Connector SHALL store each Key_Permission result as `granted`, `missing` or `not_checked` in the Connection_Metadata.
6. IF Voices read or Text to Speech is `missing`, THEN THE ElevenLabs_Connector SHALL store the connection with Connection_Status `restricted` and SHALL show the user each missing permission by the ElevenLabs permission name, with the instruction to edit the key's permissions in ElevenLabs and validate again.
7. WHILE an ElevenLabs_Connection has Connection_Status `restricted`, THE Narration_Router SHALL treat the connection as unusable for narration under Requirement 19.
8. IF User read is `missing`, THEN THE Platform SHALL keep the connection `active` when the Required_Permissions are granted, and SHALL show "quota not available: the key has no User read permission" in place of the ElevenLabs_Quota.
9. WHEN a user selects "Check again", THE ElevenLabs_Connector SHALL re-run criteria 1 to 5 with the stored User_Key, subject to the rate limit of Requirement 27.

### Requirement 6: Keep the User_Key secret

**User Story:** As a user, I want my ElevenLabs key never to be shown or leaked, so that nobody can spend my ElevenLabs plan.

#### Acceptance Criteria

1. THE Platform SHALL return a User_Key only as the Masked_Key in API responses, HTML, error messages, run logs, run state, exports and Assistant context.
2. THE Platform SHALL keep the User_Key and every substring of the User_Key longer than 4 characters out of application logs, error reports, Audit_Log entries and entry details, metrics labels, run state, cache keys, storage object names and backups other than the encrypted database column.
3. THE Log_Redactor SHALL replace with the fixed redaction marker of paid-access Req 20.3 every value of the `xi-api-key` header, every field named like an API key, and every exact User_Key value that the ElevenLabs_Connector has decrypted in the current process.
4. THE ElevenLabs_Connector SHALL decrypt a User_Key only in the backend process that sends the ElevenLabs request, only for the duration of that request, and SHALL send the key only in the `xi-api-key` header to the configured ElevenLabs base URL over HTTPS.
5. THE Frontend SHALL hold a typed User_Key only in the key field's in-memory state, SHALL write the key to no localStorage, sessionStorage, IndexedDB, cookie, URL or service-worker cache, and SHALL clear the field after each submission whether the submission succeeds or fails.
6. THE Frontend SHALL render the key field as a password-type input with browser autocomplete and spellcheck turned off, so that the browser offers no saved value and sends the text to no spellcheck service.
7. WHEN an ElevenLabs error response is passed on to a user or a log, THE ElevenLabs_Connector SHALL first remove the User_Key and the Platform_Key from the response text.

### Requirement 7: Rotate the User_Key

**User Story:** As a user, I want to replace my ElevenLabs key, so that I can rotate keys or switch to a key with different permissions without losing my voices.

#### Acceptance Criteria

1. WHEN a user with an ElevenLabs_Connection submits a new User_Key, THE ElevenLabs_Connector SHALL validate the new key under Requirement 5 and keep using the old key until validation succeeds.
2. IF validation of the new key fails, THEN THE ElevenLabs_Connector SHALL keep the old key and the Connection_Metadata unchanged and return the failure of Requirement 4.6 to 4.8.
3. WHEN validation of the new key succeeds and either both keys yield the same Account_Fingerprint, or no Account_Fingerprint can be computed and every account-held Narration_Voice of the user is found with the new key, THE ElevenLabs_Connector SHALL replace the stored ciphertext in one transaction, update the Masked_Key and last-rotated time, and keep every Narration_Voice of the connection usable.
4. IF the new key yields a different Account_Fingerprint, or the Account_Fingerprint cannot be computed and at least one of the user's account-held Narration_Voices is not found with the new key, THEN THE ElevenLabs_Connector SHALL show the user the number and names of the Narration_Voices that will become unavailable and SHALL replace the key only after the user confirms.
5. WHEN a rotation to a different ElevenLabs_Account is confirmed, THE Platform SHALL mark each Narration_Voice held in the previous account as `unavailable` with the reason "held in a different ElevenLabs account", and SHALL keep the Voice_Source_Records.
6. WHEN a key is rotated, THE Platform SHALL keep no copy of the previous User_Key ciphertext outside the database backups governed by the Retention_Policy.

### Requirement 8: Disconnect

**User Story:** As a user, I want to disconnect my ElevenLabs account, so that LUIM can no longer use my key or bill my plan.

#### Acceptance Criteria

1. WHEN a user confirms "Disconnect ElevenLabs", THE ElevenLabs_Connector SHALL delete the User_Key ciphertext and set the connection's state so that no later request can decrypt the key, within the same request.
2. WHEN a user disconnects, THE Platform SHALL keep the Connection_Metadata without the Masked_Key as a disconnected record for the Audit_Log Retention_Policy period, and SHALL keep the user's Voice_Source_Records marked `unavailable` with the reason "ElevenLabs disconnected".
3. WHEN a user disconnects, THE Platform SHALL delete no voice in the user's ElevenLabs_Account.
4. THE Frontend SHALL state in the disconnect confirmation that voices stay in the user's ElevenLabs account, that queued and running runs that narrate with the user's ElevenLabs voices will stop before the next narration request of each such run, and that later runs narrate with the platform voice and Credits unless the user connects again.
5. WHEN the same user connects a key for the same ElevenLabs_Account again, THE Platform SHALL re-check each `unavailable` Narration_Voice of that account under Requirement 14.4 and mark each voice found as available again.
6. IF the deletion of the key ciphertext fails, THEN THE ElevenLabs_Connector SHALL report the failure to the user, keep the connection unusable for narration, record the failure in the Audit_Log and alert Admins.

### Requirement 9: Revoked, expired or changed keys

**User Story:** As a user, I want to know when my key stops working, so that my runs do not fail without explanation.

#### Acceptance Criteria

1. IF an ElevenLabs request made with a User_Key returns a response that Requirement 22.1 classifies as `invalid_key`, THEN THE ElevenLabs_Connector SHALL set Connection_Status to `invalid` and record the time and error code.
2. IF an ElevenLabs request made with a User_Key returns HTTP 403, THEN THE ElevenLabs_Connector SHALL record the missing permission when ElevenLabs names one, set Connection_Status to `restricted`, and keep the stored key.
3. WHILE a user's Connection_Status is `invalid` or `restricted`, THE Platform SHALL show a banner on the user's settings, Voice_Picker and run pages naming the status, the cause and the action ("replace the key" or "add the missing permission"), until the status returns to `active`.
4. WHEN the narration phase of a run owned by a connected user starts, THE ElevenLabs_Connector SHALL re-validate the User_Key with a request that consumes no ElevenLabs characters.
5. WHEN a signed-in user opens the ElevenLabs settings section, THE ElevenLabs_Connector SHALL re-validate the User_Key with a request that consumes no ElevenLabs characters if the last validation is older than 5 minutes.
6. THE Platform SHALL treat ElevenLabs key expiry the same as revocation, because ElevenLabs keys can be set to expire ([ElevenLabs security best practices](https://elevenlabs.io/docs/eleven-api/guides/how-to/best-practices/security)).

### Requirement 10: ElevenLabs quota, usage and payment links

**User Story:** As a user, I want to see how much of my ElevenLabs quota is left and where to buy more, so that I can plan narration without leaving LUIM blind.

#### Acceptance Criteria

1. WHERE the User_Key has User read, THE Platform SHALL show the user's ElevenLabs_Quota as characters used, character limit, characters remaining and the reset date in the user's locale and in UTC.
2. THE Platform SHALL show the ElevenLabs_Quota as data reported by ElevenLabs, with the UTC time of the read, and SHALL compute no price, plan name or cost from the ElevenLabs_Quota.
3. THE Platform SHALL show links that open ElevenLabs pages for plans, subscription management and API keys in a new browser tab, taken from configuration `voice.elevenlabs.links`, and SHALL mark each link as leading to an external site.
4. THE Platform SHALL process no ElevenLabs payment, SHALL collect no payment details for ElevenLabs, and SHALL state on the ElevenLabs section that plans, credits and premium voices are bought on ElevenLabs.
5. IF the ElevenLabs_Quota request fails, THEN THE Platform SHALL show "quota not available right now" with the time of the last successful read, and SHALL keep the connection's Connection_Status unchanged unless the failure is one of Requirement 9.1 or 9.2.

### Part C: Choosing a voice

### Requirement 11: Voice_Picker and voice selection

**User Story:** As a user, I want one place to choose my narration voice, so that every course I make uses the voice I picked.

#### Acceptance Criteria

1. WHILE a user is signed in, THE Voice_Picker SHALL list the Narration_Voices the user may use, grouped by Voice_Source, each with its name, Voice_Source, holding account ("Your ElevenLabs account" or "LUIM platform voice"), availability and a preview control.
2. WHILE a user has no `active` ElevenLabs_Connection, THE Voice_Picker SHALL list the Premade_Voices available to the Platform_Account, the platform voices an Admin has published to all users, and the user's own Clone_Source voices held in the Platform_Account.
3. WHILE a user has an `active` ElevenLabs_Connection, THE Voice_Picker SHALL list the Premade_Voices and My_Voices of the user's ElevenLabs_Account and the user's Clone_Source voices held in the Platform_Account.
4. WHEN a user selects a Narration_Voice as default, THE Platform SHALL store the selection on the user's account and use the selection for the user's new runs that name no voice.
5. THE Platform SHALL accept a Narration_Voice chosen with the Voice_Picker in the new-course form, the Program_Builder form and the course voice change (`POST /api/courses/{slug}/voice`).
6. WHEN a user names no Narration_Voice and has no default, THE Narration_Router SHALL use the Platform default Premade_Voice (`voice.stock_voice.voice_id`).
7. IF a Narration_Voice shown in the Voice_Picker is `unavailable`, THEN THE Voice_Picker SHALL show the reason and SHALL not allow the voice to be selected.

### Requirement 12: Browse, search and preview the Voice_Library

**User Story:** As a user, I want to browse and listen to ElevenLabs shared voices, so that I can find a voice that suits my course.

#### Acceptance Criteria

1. WHEN a user opens the Voice_Library view, THE Platform SHALL list Shared_Voices from the ElevenLabs shared-voices endpoint with name, language, accent, gender, age, use case, category and description as returned by ElevenLabs, 20 per page by default and at most 100 per page.
2. WHEN a user enters a search text or chooses filters (language, accent, gender, age, use case, category), THE Platform SHALL pass the search and filters to ElevenLabs and show the matching Shared_Voices.
3. THE Platform SHALL request the Voice_Library with the User_Key when the user has an `active` ElevenLabs_Connection and with the Platform_Key otherwise.
4. WHEN a user selects the preview control of a voice, THE Preview_Proxy SHALL fetch the voice's `preview_url` and stream the audio to the browser from the Platform origin.
5. THE Preview_Proxy SHALL fetch only HTTPS URLs whose host is in the configured allowlist `voice.elevenlabs.preview_hosts`, SHALL refuse redirects to hosts outside that allowlist, SHALL accept only audio content types, and SHALL stop at a configured maximum size (default 5 MB).
6. IF a preview URL is missing, refused under criterion 5, or fails to load, THEN THE Platform SHALL show "preview not available" for that voice and keep the rest of the list usable.
7. THE Voice_Picker SHALL start no preview playback without a user action and SHALL synthesise no audio for a preview.
8. IF ElevenLabs does not answer a library request within 10 s or returns HTTP 5xx, THEN THE Platform SHALL show a message stating that the Voice_Library is unavailable right now and offer to retry.

### Requirement 13: Add a Shared_Voice to the user's own account

**User Story:** As a user, I want to add a library voice to my ElevenLabs account from LUIM, so that I can narrate with it without leaving LUIM.

#### Acceptance Criteria

1. WHILE a user has an `active` ElevenLabs_Connection, THE Voice_Picker SHALL offer "Add to my ElevenLabs voices" for each Shared_Voice.
2. WHILE a user has no `active` ElevenLabs_Connection, THE Voice_Picker SHALL replace "Add to my ElevenLabs voices" with a link to connect an ElevenLabs account, and SHALL add no Shared_Voice to the Platform_Account on behalf of a user who is not an Admin.
3. WHEN a connected user adds a Shared_Voice, THE ElevenLabs_Connector SHALL call the ElevenLabs add-shared-voice endpoint ([Add shared voice](https://elevenlabs.io/docs/api-reference/voices/voice-library/share)) with the voice's public owner id, voice id and a name of at most 100 characters, using the User_Key.
4. WHEN ElevenLabs returns the new voice id, THE Platform SHALL create a Narration_Voice with Voice_Source `library` held in the user's ElevenLabs_Account and a Voice_Source_Record under Requirement 18.
5. IF ElevenLabs refuses the add because the user's plan does not allow the voice, the account has no free voice slot, the voice is no longer shared, or Voices write is missing, THEN THE Platform SHALL show a message naming that cause and the action (upgrade or free a slot on ElevenLabs, choose another voice, add the permission), create no Narration_Voice, and record the Voices write result when the cause is a missing permission.
6. WHEN a user adds a Shared_Voice that the user's account already holds as a Narration_Voice, THE Platform SHALL return the existing Narration_Voice and call no ElevenLabs endpoint.
7. THE Platform SHALL require no Consent_Record and no Self_Attestation for a `library` Narration_Voice.

### Requirement 14: Premade_Voices and My_Voices

**User Story:** As a connected user, I want to use the premade voices and the voices already in my ElevenLabs account, so that I can reuse voices I set up on ElevenLabs.

#### Acceptance Criteria

1. WHEN a connected user opens the Voice_Picker, THE ElevenLabs_Connector SHALL list the voices of the user's ElevenLabs_Account and classify each voice by the voice's ElevenLabs `category`, `is_owner` and `sharing` fields into the Voice_Sources `premade`, `library`, `generated` or "cloned voice not yet linked".
2. WHEN a user selects a `premade`, `library` or `generated` voice from the user's ElevenLabs_Account, THE Platform SHALL create a Narration_Voice with that Voice_Source and a Voice_Source_Record, with no Consent_Record.
3. WHEN a user selects a voice classified as "cloned voice not yet linked", THE Platform SHALL send the user to the linking flow of Requirement 15 and SHALL create no Narration_Voice until linking succeeds.
4. WHEN the Narration_Router or the Voice_Picker checks a Narration_Voice held in a user's account, THE ElevenLabs_Connector SHALL look the voice up with the User_Key and mark the voice `unavailable` with the reason "no longer in your ElevenLabs account" if ElevenLabs answers `voice_not_found` or HTTP 404.
5. THE Platform SHALL refresh the user's account voice list at most once per 60 s per user, and on an explicit "Refresh" action.

### Requirement 15: Link a voice cloned on ElevenLabs, and Library voices as Library voices

**User Story:** As a user who cloned my voice on ElevenLabs, I want to link that voice, and as a user who pastes a library voice id, I want it saved as a library voice, so that each voice is recorded for what it is.

#### Acceptance Criteria

1. WHEN a user submits a voice id to the link flow (`POST /api/voice/profiles/{profile_id}/link-provider-voice` or its successor), THE Platform SHALL look the voice up with the User_Key when the user has an `active` ElevenLabs_Connection and with the Platform_Key otherwise.
2. WHEN the looked-up voice is a `cloned` or `professional` voice owned by the looked-up account and not copied from the Voice_Library, THE Platform SHALL keep today's link rules: owner = consent speaker, signed in-force Consent_Record covering narration, Self_Attestation ticked, attestation mode, voice not linked to another profile, and the clone-description check of rebrand Requirement 5.
3. WHEN the looked-up voice has `is_owner` false or a `sharing.original_voice_id` different from its voice id, THE Platform SHALL refuse to link the voice as the user's own clone, and SHALL offer to save the voice as a Narration_Voice with Voice_Source `library` instead.
4. WHEN the user accepts the offer of criterion 3, THE Platform SHALL create the `library` Narration_Voice and Voice_Source_Record of Requirement 13.4 without a Consent_Record or Self_Attestation and without changing the voice profile named in the request.
5. WHEN the looked-up voice is `premade` or `generated`, THE Platform SHALL offer to save the voice under the matching Voice_Source and SHALL refuse to record it as a clone.
6. WHEN a linked clone is held in the user's ElevenLabs_Account, THE Platform SHALL store the Narration_Voice as held in the user's account and narrate with the voice only under Billing_Mode `user_elevenlabs`.
7. IF the user indicates that a cloned voice is not the user's own voice, THEN THE Platform SHALL refuse to link the voice and SHALL state that someone else's voice needs Live_Verification through a LUIM enrollment.
8. THE CLI SHALL apply the rules of criteria 2 to 5 in `ddi voice link` (`luim voice link` after the rebrand), with the Platform_Key.

### Requirement 16: Record or upload one's own voice and clone it in the right account

**User Story:** As a user, I want to record a short sample in LUIM and have it cloned in my own ElevenLabs account, so that my courses use my voice and my plan.

#### Acceptance Criteria

1. WHEN a user with an `active` ElevenLabs_Connection activates an enrollment by Self_Attestation or Live_Verification, THE Voice_Engine SHALL create the Instant Voice Clone in the user's ElevenLabs_Account with the User_Key.
2. WHEN an Author or Admin without an `active` ElevenLabs_Connection activates an enrollment, THE Voice_Engine SHALL create the Instant Voice Clone in the Platform_Account with the Platform_Key.
3. THE Voice_Engine SHALL set the clone description to the LUIM prefix and the voice profile id as required by rebrand Requirement 5.1, in both accounts.
4. WHEN a clone succeeds, THE Platform SHALL store a Narration_Voice with Voice_Source `luim_clone`, the holding account and a Voice_Source_Record.
5. IF the clone request fails because Voices write is missing, the plan does not allow Instant Voice Cloning, the account has no free voice slot or the quota is exceeded, THEN THE Platform SHALL keep the profile `pending_verification`, keep the enrollment samples, record nothing as attested or verified, and show a message naming the cause and the action on ElevenLabs.
6. IF a clone request with the User_Key fails, THEN THE Voice_Engine SHALL not retry the clone with the Platform_Key.
7. WHEN a user revokes or deletes a `luim_clone` profile held in the user's account, THE Platform SHALL disable the profile at once, purge the samples as today, and delete the ElevenLabs voice with the User_Key.
8. IF the User_Key is missing or rejected when the deletion of criterion 7 runs, THEN THE Platform SHALL keep the profile disabled, tell the user that the voice remains in their ElevenLabs account and must be deleted there, and record the outcome in the Audit_Log.
9. IF a Learner without an `active` ElevenLabs_Connection starts or activates an enrollment, THEN THE Access_Gate SHALL refuse the request with HTTP 403 stating that an ElevenLabs account must be connected, and SHALL store no sample and create no clone.

### Requirement 17: Shorter recording for an Instant Voice Clone

**User Story:** As a speaker, I want to record about one minute instead of three, so that enrolling my voice is quick.

#### Acceptance Criteria

1. THE Voice_Engine SHALL use 60 s as the default of `voice.enrollment.min_total_seconds` and SHALL accept configured values from 30 s to 600 s.
2. THE Enrollment_UI SHALL use a Prompt_Set of 8 prompts by default, taken from the existing prompts in `frontend/src/audio/prompts.ts` so that the set keeps at least one prompt for each style `calm`, `phonetic`, `question`, `numbers`, `emphasis`, `energetic` and `technical`.
3. THE Enrollment_UI SHALL show the running total of recorded speech against the Enrollment_Target in the form "m:ss of 1:00", with the Enrollment_Target taken from the server configuration.
4. THE Enrollment_UI SHALL keep the silent pre-roll noise check (`PRE_ROLL_MS`, 3 s) and its guidance, the capture settings of bugfix 2.6, the 30 s per-prompt auto-stop and the per-prompt quality estimate.
5. WHEN the backend receives a microphone enrollment and the preprocessing dependencies are installed, THE Voice_Engine SHALL measure the enrollment length as the duration of Clean_Speech after silence trim.
6. WHEN the backend receives a microphone enrollment and the preprocessing dependencies are not installed, THE Voice_Engine SHALL measure the enrollment length as the raw duration and add a warning that the length was not measured after cleanup.
7. IF the measured enrollment length is below the Enrollment_Target, THEN THE Voice_Engine SHALL reject the enrollment with HTTP 422 stating the measured seconds and the seconds missing, and SHALL store no sample and create no profile.
8. WHEN the Voice_Engine rejects a microphone enrollment as too short, THE Enrollment_UI SHALL keep the recordings made so far and offer up to 4 extra prompts from the prompts not yet used.
9. WHEN upload enrollment clips are approved, THE Voice_Engine SHALL accept the approval when the approved clips total at least the Enrollment_Target, using the same setting as the microphone path.
10. THE Voice_Engine SHALL keep the cleanup chain of bugfix 2.8, the no-fabrication rule of bugfix 2.9 and the per-clip and overall quality score, with the duration part of the score saturating at the Enrollment_Target.
11. FOR ALL enrollments, adding more Clean_Speech to an accepted enrollment SHALL keep the enrollment accepted (monotonic minimum).

### Requirement 18: Voice_Source_Records

**User Story:** As a compliance officer, I want to know where every narration voice came from, so that library and premade voices are traceable even without a clone consent.

#### Acceptance Criteria

1. WHEN a Narration_Voice is created, THE Platform SHALL store a Voice_Source_Record with the ElevenLabs voice id, the Voice_Source, the holding account (`platform` or `user`), the owner user id, the user who created the record, the UTC creation time and the ElevenLabs category.
2. WHEN a `library` Narration_Voice is created, THE Platform SHALL also store the Shared_Voice's public owner id, original voice id and the sharing and licence fields that ElevenLabs returns for the voice, limited to the allowlist of fields defined in the design, stored as received and never edited by LUIM.
3. THE Platform SHALL store no ElevenLabs personal data about the Shared_Voice owner beyond the fields of criterion 2.
4. WHEN a lesson is narrated, THE Voice_Producer SHALL write the Narration_Voice's Voice_Source, ElevenLabs voice id, holding account kind and Voice_Source_Record id into `narrator.json` and the lesson timing file.
5. THE Voice_Producer SHALL include the ElevenLabs voice id and the holding account kind in the narration fingerprint, so that a change of either re-synthesises the lesson.
6. THE Platform SHALL keep a Voice_Source_Record for as long as any course narration references it, and SHALL delete the record within the Retention_Policy period after the last reference is gone or the owner's account is deleted.

### Part D: Narration routing and billing

### Requirement 19: Select the key and voice by Run_Owner

**User Story:** As a user, I want my runs to narrate with my own ElevenLabs account when I connected one, so that the cost goes where I expect.

#### Acceptance Criteria

1. WHEN the narration phase of a run starts, THE Narration_Router SHALL resolve the Run_Owner, the Narration_Voice and the Billing_Mode once, record them in the run state, and keep them for the whole narration phase.
2. WHEN the Run_Owner has an `active` ElevenLabs_Connection, THE Narration_Router SHALL use Billing_Mode `user_elevenlabs` for every Narration_Voice held in the Run_Owner's account and for Premade_Voices.
3. WHEN the Run_Owner has no `active` ElevenLabs_Connection and the Narration_Voice is held in the Platform_Account or is a Premade_Voice, THE Narration_Router SHALL use Billing_Mode `platform_credits` for metered Program_Builder runs and `platform_unmetered` for every other run.
4. WHEN the Run_Owner has an `active` ElevenLabs_Connection and the Narration_Voice is a Clone_Source held in the Platform_Account, THE Narration_Router SHALL narrate with the Platform_Key under criterion 3, because the voice exists only there.
5. IF the Narration_Voice is held in a user's ElevenLabs_Account and the Run_Owner's Connection_Status is not `active`, THEN THE Narration_Router SHALL stop the run before narration under Requirement 3 and SHALL not use the Platform_Key.
6. THE Narration_Router SHALL never use a User_Key for a run whose Run_Owner is a different user, and SHALL never use a Narration_Voice held in another user's ElevenLabs_Account.
7. IF a run is started by an Admin on behalf of another user and names a Narration_Voice held in that user's ElevenLabs_Account, THEN THE Platform SHALL refuse the request with HTTP 422 stating that a voice in a user's own ElevenLabs account can narrate only that user's own runs.
8. WHILE the active profile is the Test_Profile, THE Narration_Router SHALL route every ElevenLabs request to the Fake_Provider or to a mock transport and SHALL send no request to ElevenLabs.
9. WHEN the Run_Owner has an `active` ElevenLabs_Connection and the Narration_Voice is held in the Platform_Account and is not a Premade_Voice, THE Narration_Router SHALL narrate with the Platform_Key under Billing_Mode `platform_credits` for metered Program_Builder runs and `platform_unmetered` for every other run.

### Requirement 20: Credits and cost rules

**User Story:** As a learner, I want to pay LUIM Credits for narration only when LUIM's own ElevenLabs account narrates, so that I am never charged twice.

#### Acceptance Criteria

1. WHILE a run's Billing_Mode is `user_elevenlabs`, THE Narration_Router SHALL call no RunMeter `before_step` or `record` for narration.
2. WHILE a run's Billing_Mode is `user_elevenlabs`, THE Billing_Service SHALL reserve, debit and add to the monthly per-user and platform caps no amount for narration.
3. WHILE a run's Billing_Mode is `user_elevenlabs`, THE Platform SHALL keep metering LLM calls and every other billable step of the run exactly as before this feature.
4. WHILE a run's Billing_Mode is `platform_credits`, THE Narration_Router SHALL meter narration before and after each lesson through the existing RunMeter flow at the price per 1,000 characters set in `voice.elevenlabs.usd_per_1k_chars`.
5. WHEN a Learner submits Program_Builder with an `active` ElevenLabs_Connection and a Narration_Voice routed to `user_elevenlabs`, THE Billing_Service SHALL exclude narration from the Credit estimate and reservation, and SHALL show that narration is billed to the Learner's ElevenLabs plan.
6. IF a metered run would use Billing_Mode `platform_credits` and `voice.elevenlabs.usd_per_1k_chars` is not configured, THEN THE Billing_Service SHALL refuse to start the run and name the missing setting, in line with paid-access Req 11.6.
7. WHILE a run's Billing_Mode is `user_elevenlabs`, THE Narration_Router SHALL record the characters sent to ElevenLabs on the run and SHALL record the narration cost in USD as 0 with the note "billed to the user's ElevenLabs plan".
8. THE Narration_Router SHALL apply the `voice.elevenlabs.credit_cap` check of bugfix 2.19 under Billing_Modes `platform_credits` and `platform_unmetered` only.
9. FOR ALL runs, the Credits debited for narration SHALL equal 0 under Billing_Mode `user_elevenlabs` and SHALL equal the existing metered amount under Billing_Mode `platform_credits` (charging rule invariant).

### Requirement 21: Pre-narration checks and estimates

**User Story:** As a user, I want to know before narration starts whether my ElevenLabs quota is enough, so that a long course does not stop halfway.

#### Acceptance Criteria

1. WHEN a course voice change or re-narration estimate is requested, THE Platform SHALL show the characters to synthesise, the Billing_Mode, and either the remaining ElevenLabs_Quota (Billing_Mode `user_elevenlabs` with User read) or the Credits or USD estimate of the existing flow.
2. WHEN the narration phase starts under Billing_Mode `user_elevenlabs` and the ElevenLabs_Quota is readable, THE Narration_Router SHALL compare the characters to synthesise with the characters remaining.
3. IF the characters to synthesise exceed the characters remaining, THEN THE Narration_Router SHALL stop the run before the first synthesis request, state both numbers and the quota reset date, and link to the ElevenLabs plans page.
4. IF the ElevenLabs_Quota is not readable, THEN THE Narration_Router SHALL start narration and SHALL log that the quota could not be checked in advance.
5. WHEN the narration phase starts, THE Narration_Router SHALL look up the Narration_Voice at ElevenLabs once with the routed key and SHALL stop the run under Requirement 3 if the voice is not found.

### Requirement 22: ElevenLabs errors during narration

**User Story:** As a user, I want narration failures to name the real cause, so that I can fix my plan, my key or my voice choice.

#### Acceptance Criteria

1. THE ElevenLabs_Connector SHALL classify every failed ElevenLabs response by HTTP status and ElevenLabs_Error_Status into exactly one of: `invalid_key`, `missing_permission`, `quota_exceeded`, `voice_not_found`, `rate_limited`, `request_rejected`, `unavailable`.
2. IF a synthesis request returns `quota_exceeded`, THEN THE Narration_Router SHALL stop synthesis before the next lesson, keep the completed lessons, and report "ElevenLabs quota exceeded" with the account kind, the quota reset date when known and the link to ElevenLabs plans, without changing Connection_Status to `invalid`.
3. IF a synthesis request returns `voice_not_found`, THEN THE Narration_Router SHALL stop synthesis before the next lesson, mark the Narration_Voice `unavailable` with the reason "no longer available at ElevenLabs" (this includes a Shared_Voice that the voice owner stopped sharing), and ask the user to choose another voice.
4. IF a synthesis request returns `invalid_key` or `missing_permission`, THEN THE Narration_Router SHALL stop synthesis before the next lesson and update the connection under Requirement 9.
5. WHEN a synthesis request returns `rate_limited` or `unavailable`, THE ElevenLabs_Connector SHALL retry with the existing backoff and `Retry-After` handling (`voice.elevenlabs.max_retries`).
6. IF the retries of criterion 5 run out, THEN THE Narration_Router SHALL record the lesson as failed with the classified cause and stop the run in a resumable state.
7. WHEN the Narration_Router stops synthesis under criteria 2 to 6, THE Narration_Router SHALL switch to no other voice, no other key and no In_App_Voice_Provider, and SHALL render no video for a lesson without completed narration.
8. THE Platform SHALL report a Platform_Key failure to the user as "the LUIM voice service is unavailable" and to Admins with the classified cause, and SHALL show users who are not Admins no message that names `ELEVENLABS_API_KEY`.

### Requirement 23: Disconnect or rotation while a run is queued or running

**User Story:** As a user, I want disconnecting to take effect at once, so that LUIM stops using my key even for runs already in progress.

#### Acceptance Criteria

1. WHEN a user disconnects while a run owned by that user is queued, THE Narration_Router SHALL resolve the Billing_Mode at narration start under Requirement 19 with the connection state at that moment.
2. WHEN a user disconnects while a run owned by that user is narrating under Billing_Mode `user_elevenlabs`, THE Narration_Router SHALL send no further request with the deleted key, finish no further lesson, keep the lessons already narrated, and stop the run in a resumable state with the reason "ElevenLabs disconnected during narration".
3. WHEN a stopped run of criterion 2 is resumed, THE Narration_Router SHALL resolve the Billing_Mode again under Requirement 19 and SHALL show the user the new Billing_Mode and estimate before narration continues.
4. WHEN a user rotates the key to the same ElevenLabs_Account while a run is narrating, THE Narration_Router SHALL use the new key for every request sent after the rotation commits.
5. WHEN a user rotates the key to a different ElevenLabs_Account while a run is narrating with a voice held in the previous account, THE Narration_Router SHALL stop the run before the next request under criterion 2 with the reason "ElevenLabs account changed during narration".
6. WHEN a disconnect commits, THE ElevenLabs_Connector SHALL start no new request with the deleted key, so that only a request already in flight at commit time completes with that key.
7. IF the Billing_Mode resolved at narration start differs from the Billing_Mode used for the run's Credit estimate, THEN THE Narration_Router SHALL send no synthesis request, show the Run_Owner the new Billing_Mode and estimate, and continue narration only after the Run_Owner confirms.

### Part E: Consent, safety and isolation

### Requirement 24: Consent and attestation stay in force

**User Story:** As a speaker, I want my voice cloned only with my signed consent, so that connecting ElevenLabs does not weaken the consent rules.

#### Acceptance Criteria

1. THE Voice_Engine SHALL require a signed, in-force Consent_Record covering narration and either a Self_Attestation (attestation mode, caller = owner = speaker) or a passed Live_Verification before creating or linking any Clone_Source voice, in either account.
2. IF a user enrols or links a voice that is not the enrolling user's own voice, THEN THE Voice_Engine SHALL require a passed Live_Verification and SHALL refuse Self_Attestation, as today.
3. WHEN the narration phase starts with a Clone_Source Narration_Voice, THE Narration_Router SHALL check the voice's Consent_Record and SHALL stop the run under Requirement 3 if the Consent_Record is revoked, expired or does not cover the course.
4. THE Voice_Engine SHALL require no Consent_Record for `premade`, `library` and `generated` Narration_Voices and SHALL record their Voice_Source_Records instead.
5. THE Platform SHALL keep the public-figure block, private-by-default voice profiles, synthesis audit logging and the clone and synthesis rate limits of author-voice bugfix 3.5 for Clone_Source voices in both accounts.
6. WHEN a Consent_Record is revoked, THE Platform SHALL disable every Narration_Voice cloned under that consent at once, in either account.
7. IF the Consent_Record of a run's Clone_Source Narration_Voice is revoked while the run is narrating, THEN THE Narration_Router SHALL send no further synthesis request with that voice and SHALL stop the run in a resumable state with the reason "voice consent revoked".

### Requirement 25: Access and isolation

**User Story:** As a security engineer, I want each user's ElevenLabs connection and voices to be reachable by that user only, so that no one can use or see another user's account.

#### Acceptance Criteria

1. THE Access_Gate SHALL let every signed-in Learner, Author and Admin manage the user's own ElevenLabs_Connection and the user's own Narration_Voices.
2. THE Access_Gate SHALL let a Learner select Narration_Voices for the Learner's own Custom_Courses, amending paid-access Req 11.8.
3. THE Access_Gate SHALL let a Learner record and clone the Learner's own voice only into the Learner's own connected ElevenLabs_Account, with the consent rules of Requirement 24, and SHALL keep Platform_Account cloning limited to the Voice_Studio roles (Authors and Admins).
4. IF a user requests another user's ElevenLabs_Connection, Connection_Metadata, Narration_Voice or Voice_Source_Record, THEN THE Access_Gate SHALL answer HTTP 404 with the same body as for an object that does not exist, under paid-access Req 12.2.
5. THE Access_Gate SHALL let no role, Admins included, read, export or decrypt another user's User_Key.
6. WHERE an Admin views a user in the Admin_Console, THE Admin_Console SHALL show only whether the user has an ElevenLabs_Connection and the Connection_Status of that connection, without the Masked_Key.
7. WHEN an Admin publishes a Platform_Account voice to all users, THE Platform SHALL accept only `premade`, `library` and `generated` voices held in the Platform_Account, and SHALL record the publication in the Audit_Log.

### Requirement 26: Audit_Log

**User Story:** As a compliance officer, I want connection and voice-source changes recorded, so that I can reconstruct who connected, rotated, disconnected or added what.

#### Acceptance Criteria

1. WHEN an ElevenLabs_Connection is created, rotated, re-validated with a change of Connection_Status, or disconnected, THE Platform SHALL write one Audit_Log entry with the action (`elevenlabs.connected`, `elevenlabs.key_rotated`, `elevenlabs.status_changed`, `elevenlabs.disconnected`), the actor id, the target user id, the outcome and the UTC time.
2. WHEN a key validation fails, THE Platform SHALL write an Audit_Log entry `elevenlabs.validation_failed` with the classified cause.
3. WHEN a Narration_Voice is created, published, marked `unavailable` or deleted, THE Platform SHALL write an Audit_Log entry with the Voice_Source, the ElevenLabs voice id and the holding account kind.
4. THE Platform SHALL write no User_Key, no Masked_Key and no part of a key into the Audit_Log entries of this requirement.
5. IF writing the Audit_Log entry for a connect or rotate fails, THEN THE Platform SHALL reject the action, leave the stored connection unchanged, and alert Admins, under paid-access Req 20.8.
6. IF writing the Audit_Log entry for a disconnect fails, THEN THE Platform SHALL complete the key deletion of Requirement 8.1, retry the Audit_Log write, and alert Admins.

### Requirement 27: Rate limits

**User Story:** As a security engineer, I want key validation and ElevenLabs calls rate-limited, so that LUIM cannot be used to test stolen keys or to flood ElevenLabs.

#### Acceptance Criteria

1. THE Platform SHALL limit key validation requests (connect, rotate, "Check again") to a configured maximum per user (default 5 per 15 minutes) and per IP address (default 20 per hour), with state shared across all API workers.
2. THE Platform SHALL limit Voice_Library searches to a configured maximum per user (default 60 per minute), Preview_Proxy requests to a configured maximum per user (default 60 per minute) and shared-voice adds to a configured maximum per user (default 10 per hour).
3. IF a limit of criteria 1 or 2 is exceeded, THEN THE Platform SHALL reject the request with HTTP 429, the number of seconds until a retry is allowed, and no call to ElevenLabs.
4. THE ElevenLabs_Connector SHALL answer a validation request that stores no key only with a response of Requirement 4.3, 4.6, 4.7, 4.8 or 4.9, and SHALL include no ElevenLabs response text, account data, quota or voice data in that response.

### Part F: Data, privacy and security

### Requirement 28: Data model and migration

**User Story:** As an operator, I want the new data stored in versioned tables with a safe migration, so that upgrades keep every existing course and voice.

#### Acceptance Criteria

1. THE Platform SHALL store ElevenLabs_Connections in a new table with one row per user, holding the User_Key ciphertext under the Credential_Vault (AAD bound to the table, column and user id), the Connection_Metadata, and created and updated times.
2. THE Platform SHALL create the Credential_Vault data key category `provider_credentials` separate from the `voice`, `email` and `mfa` categories.
3. THE Platform SHALL store Narration_Voices and Voice_Source_Records so that each record has an owner user id, a holding account kind (`platform` or `user`), a Voice_Source, an availability state with reason, and a nullable Consent_Record reference that is required for Clone_Source voices.
4. WHEN the migration runs, THE Platform SHALL classify every existing voice profile: provider `elevenlabs` with a real voice id becomes a `luim_clone` or `linked_clone` held in the Platform_Account, and every other profile becomes a Legacy_Voice_Profile.
5. WHEN the migration runs, THE Platform SHALL keep every existing row, consent file, enrollment sample and narration file, SHALL change nothing on a second run (idempotence), and SHALL provide a downgrade that drops only the new tables and columns.
6. THE Platform SHALL keep the existing `VOICE_PROVIDERS` values readable for existing rows and SHALL write only `elevenlabs` (or `fake` in the Test_Profile) for new rows.
7. THE Platform SHALL add the new tables, columns and constraints in one Alembic migration that follows `migrations/versions/20261201_0011_drop_plain_email.py`, and SHALL mark each new PII column with `info={"pii": ...}`.

### Requirement 29: Privacy

**User Story:** As a user, I want my ElevenLabs connection covered by export and deletion, so that my privacy rights include it.

#### Acceptance Criteria

1. WHEN a user's data export is produced, THE Privacy_Service SHALL include the Connection_Metadata (without the Masked_Key, the User_Key or the User_Key ciphertext) and the user's Narration_Voices and Voice_Source_Records.
2. WHEN an account deletion is confirmed, THE Privacy_Service SHALL first delete, with the User_Key, the `luim_clone` voices LUIM created in the user's ElevenLabs_Account, then delete the User_Key ciphertext and the Connection_Metadata.
3. IF the User_Key is missing or rejected when the deletion step of criterion 2 runs, THEN THE Privacy_Service SHALL mark that step "not deletable by LUIM", complete the rest of the deletion, and state in the deletion confirmation that the user's voices remain in the user's ElevenLabs account and must be deleted there.
4. THE Privacy_Service SHALL delete no `library`, `premade`, `generated` or `linked_clone` voice from the user's ElevenLabs_Account during account deletion.
5. THE PII_Inventory SHALL list the ElevenLabs_Connection table and the Narration_Voice and Voice_Source_Record storage, the data each holds, ElevenLabs as recipient under the user's own account, the encryption, the roles with access and the retention.
6. THE PII_Inventory SHALL record that voice recordings of a user with an `active` ElevenLabs_Connection are sent to the user's own ElevenLabs_Account when cloned.
7. THE Platform SHALL store from ElevenLabs account responses only the fields named in the Connection_Metadata and ElevenLabs_Quota, and SHALL store no ElevenLabs first name, email address or billing data.

### Requirement 30: Security controls

**User Story:** As a security engineer, I want the new routes to follow the platform's web defences, so that the ElevenLabs feature adds no new attack path.

#### Acceptance Criteria

1. THE Platform SHALL apply the CSRF check of paid-access Req 19.3 to every state-changing route of this feature (connect, rotate, check again, disconnect, add shared voice, select voice, link, publish).
2. THE Platform SHALL validate every request of this feature against a schema with maximum lengths, numeric bounds and array limits, under paid-access Req 19.4 and 19.7.
3. THE Platform SHALL send ElevenLabs requests only to the configured ElevenLabs base URL over HTTPS, and SHALL URL-encode every voice id and public owner id placed in a request path.
4. THE Platform SHALL keep the production CSP free of ElevenLabs origins by serving previews through the Preview_Proxy.
5. THE Platform SHALL render every voice name, description and label received from ElevenLabs as escaped text, under paid-access Req 19.9.
6. THE Platform SHALL send `Cache-Control: no-store` on every response of the connection routes.
7. THE CI_Pipeline SHALL include patterns for ElevenLabs API keys in the secret scan of paid-access Req 16.8.

### Part G: Accessibility, configuration, documentation and tests

### Requirement 31: Accessibility of the new UI

**User Story:** As a user with a disability, I want the ElevenLabs settings, the Voice_Picker and the Voice_Library to be fully usable with a keyboard and a screen reader, so that I can choose a voice like anyone else.

#### Acceptance Criteria

1. THE Frontend SHALL make the ElevenLabs settings section, the Voice_Picker (including the Voice_Library view) and the Enrollment_UI meet WCAG 2.1 Level A and AA, with zero violations in the end-to-end accessibility suite.
2. THE Frontend SHALL give the key field a visible label, link each validation error to the field with `aria-describedby`, and announce each validation error through a polite live region.
3. THE Frontend SHALL announce connection results, permission results, quota reads and voice adds in a live region, and SHALL move focus to the result heading after connect, rotate and disconnect.
4. THE Frontend SHALL render each preview control as a button whose accessible name includes the voice name and whose playing or stopped state is exposed to assistive technology.
5. THE Frontend SHALL make the Voice_Library list and filters operable with the keyboard alone, in a logical focus order, with a visible focus indicator of at least 3:1 contrast.
6. THE Frontend SHALL show the disconnect confirmation as a modal dialog that traps focus, closes with Escape and returns focus to the "Disconnect ElevenLabs" button.
7. THE Frontend SHALL state in the accessible name of each external ElevenLabs link that the link opens a new tab.

### Requirement 32: Configuration and documentation

**User Story:** As an operator, I want the settings and docs to describe the ElevenLabs-only setup, so that I can deploy the feature without reading the code.

#### Acceptance Criteria

1. THE Platform SHALL read the new settings `voice.elevenlabs.links`, `voice.elevenlabs.preview_hosts`, `voice.elevenlabs.validation_timeout_seconds`, `voice.elevenlabs.usd_per_1k_chars` and the rate limits of Requirement 27 from configuration, with defaults stated in `config/base.yaml`.
2. IF a new setting is outside its permitted range, THEN THE Platform SHALL refuse to start and name the setting and its range.
3. THE Platform SHALL ship a `docs/VOICE_ENROLLMENT.md` that describes connecting an ElevenLabs account, the Key_Permissions, the Billing_Modes, the 1-minute enrollment, the Voice_Sources and the removal of the In_App_Voice_Providers.
4. THE Platform SHALL state no ElevenLabs price, plan name or plan limit in configuration comments, documentation or UI text.

### Requirement 33: Tests

**User Story:** As a developer, I want automated tests for the key handling, routing and billing rules, so that regressions are caught before release.

#### Acceptance Criteria

1. THE Test_Suite SHALL include a property test showing that FOR ALL generated key strings, the Masked_Key equals `••••` followed by the last 4 characters and contains no other substring of the key longer than 4 characters.
2. THE Test_Suite SHALL include a property test showing that FOR ALL log records, error messages and ElevenLabs error bodies that contain a User_Key, the Log_Redactor output contains no substring of the key longer than 4 characters, and applying the Log_Redactor twice gives the same output as applying it once.
3. THE Test_Suite SHALL include a property test showing that FOR ALL User_Keys and user ids, Credential_Vault decryption of the encryption returns the original key (round trip), and decryption with another user's row id fails.
4. THE Test_Suite SHALL include a property test showing that FOR ALL combinations of Run_Owner, Connection_Status, Narration_Voice holding account and owner, Voice_Source, run kind (metered or not) and profile (test or not), the Narration_Router's choice equals a reference decision table of Requirement 19, and selects no User_Key and no account-held voice of a user other than the Run_Owner.
5. THE Test_Suite SHALL include a property test showing that FOR ALL runs with any sequence of LLM and narration steps, Credits charged for narration equal 0 under Billing_Mode `user_elevenlabs` and equal the existing metered amount under `platform_credits`, while LLM charges are identical in both modes.
6. THE Test_Suite SHALL include a property test showing that FOR ALL ElevenLabs error responses (status code, `detail.status`, body shape), the error classifier of Requirement 22.1 returns exactly one class, and that every response with `detail.status` = `quota_exceeded` is classified as `quota_exceeded`.
7. THE Test_Suite SHALL include a property test showing that FOR ALL enrollments, adding Clean_Speech to an accepted enrollment keeps the enrollment accepted.
8. THE Test_Suite SHALL include integration tests with a mocked ElevenLabs transport for connect, rotate (same and different account), disconnect, missing permissions, invalid and expired keys, IP-allowlist 403, quota exceeded, voice not found, a Shared_Voice no longer shared, ElevenLabs 5xx and timeouts, and disconnect while a run is queued and while a run is narrating.
9. THE Test_Suite SHALL include tests showing that no API response, run state, log record, Audit_Log entry or export of a test run contains a test User_Key, and that the Frontend writes the key to no browser storage.
10. THE Test_Suite SHALL include access-control tests showing HTTP 404 for another user's connection, voices and Voice_Source_Records, HTTP 403 for Learner Platform_Account cloning, and CSRF rejection for every state-changing route of this feature.
11. THE Test_Suite SHALL include tests showing that a run outside the Test_Profile builds no Piper, XTTS or Fake_Provider, that a run without a usable Narration_Voice stops before narration, and that Legacy_Narration files stay byte-identical after deployment.
12. THE Test_Suite SHALL send no request to the live ElevenLabs API.

## Assumptions to verify in design

These points come from the ElevenLabs documentation or are inferred from it. The design must confirm each one against the current API reference before relying on it.

1. The shared-voices list endpoint (`GET /v1/shared-voices`) supports search, the filters of Requirement 12.2 and paging, and returns `public_owner_id`, `voice_id`, `preview_url`, `free_users_allowed` and the other fields seen in the documentation example ([Voices API reference](https://elevenlabs.io/docs/api-reference/voices)).
2. The add-shared-voice request takes `public_user_id` and `voice_id` path parameters and a `new_name` body field and returns the new `voice_id` ([Add shared voice](https://elevenlabs.io/docs/api-reference/voices/voice-library/share)). The exact path must be taken from the reference.
3. `GET /v1/user/subscription` returns `character_count`, `character_limit`, `next_character_count_reset_unix` and `can_use_instant_voice_cloning`, and needs the User read permission.
4. `GET /v1/user` returns a stable `user_id` usable for the Account_Fingerprint. It also returns personal fields such as `first_name`, which LUIM must not store.
5. A missing key permission is reported with HTTP 401 or 403 and a recognisable `detail.status` value. The exact value is not documented in the sources read.
6. No ElevenLabs endpoint reports a key's permissions directly, so Text to Speech can only be confirmed with a short synthesis (Requirement 5.3).
7. A Shared_Voice whose owner stops sharing may stay in adopters' accounts for a notice period. LUIM relies on `voice_not_found` for unavailability rather than on sharing flags.
8. The ElevenLabs key format is not documented. Requirement 4.2 uses a permissive format check, and the CI secret pattern of Requirement 30.7 must be derived from keys issued in a test account.
9. Premade voice ids are the same in every ElevenLabs_Account, so a Premade_Voice can be narrated with any key.

## Open Questions

Each question has a working default that the requirements above already use. Change the default and the matching criteria if you decide otherwise.

1. **Should Learners get voice choice and own-voice cloning?** Paid-access Req 11.8 and 12.1 give Learners only the stock voice and no voice studio. Working default: Learners can connect ElevenLabs, choose voices for their own Custom_Courses, and clone their own voice only into their own connected account (Requirement 25.2, 25.3).
2. **Text to Speech permission check.** Working default: a synthesis of at most 20 characters at connect time, announced in the form (Requirement 5.3). Alternative: no probe, and confirm the permission on first narration.
3. **Which key narrates premade voices for a connected user?** Working default: the User_Key, so that one connected user's narration always lands on their own plan (Requirement 19.2). Alternative: the Platform_Key and Credits for premade voices.
4. **Enrollment minimum.** Working default: 60 s of Clean_Speech with 8 prompts and up to 4 extra prompts (Requirement 17). Alternative: accept 45 s with a lower quality score.
5. **Account deletion and voices in the user's own ElevenLabs account.** Working default: delete only the `luim_clone` voices LUIM created there, and leave library, premade, generated and linked clones in place (Requirement 29.2 to 29.4).
6. **Public-figure block for library voices.** Working default: the block applies to Clone_Source voices only, and library voices rely on ElevenLabs moderation (Requirement 24.5). Alternative: apply the block's name list to library voice names too.
7. **Admin-published platform voices.** Working default: Admins can add Shared_Voices to the Platform_Account and publish premade, library and generated platform voices to all users (Requirement 25.7). Alternative: only the configured default Premade_Voice for users who are not connected.
8. **Generated voices.** Working default: allowed as Voice_Source `generated` without consent (Requirement 14.2). Alternative: refuse generated voices.
9. **Dev profile without ElevenLabs.** Working default: dev narrates through ElevenLabs and stops before narration when no key is available (Requirement 1.8). Alternative: allow the Fake_Provider in dev with a visible "test tone" marker and no publishing.
10. **ElevenLabs link targets.** Working default: `voice.elevenlabs.links` points to the ElevenLabs pricing, subscription and API-key pages; the exact URLs are set in the design and confirmed by the operator.
