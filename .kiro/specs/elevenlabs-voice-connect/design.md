# Design Document: ElevenLabs Voice Connect

## Overview

This design makes ElevenLabs the only narration provider, lets each user connect their own ElevenLabs account with an API key, and routes every run's narration to either the user's account (billed to the user's ElevenLabs plan, no Credits) or the Platform_Account (Credits for metered Program_Builder runs, recorded cost otherwise). It adds a Voice_Picker with Voice_Library search and previews, Voice_Source_Records for every narration voice, and a 1-minute enrollment.

Paths use the current package `ddi_ai/`. The rebrand spec moves every `ddi_ai/…` path to `luim/…` with the operator-run rename script at the end of that spec; nothing here depends on which name is live. The migration is `migrations/versions/20270201_0013_elevenlabs_connections.py` (revision `0013`, down_revision `0012`, the rebrand migration created by the rebrand tasks).

| Area | Main files | Requirements |
|---|---|---|
| ElevenLabs package | `ddi_ai/elevenlabs/` (adapter, errors, connector, client_factory, router, library, preview, voices) | 4–16, 18–23, 27, 30 |
| Provider removal | `ddi_ai/voice_engine/providers/registry.py`, `ddi_ai/config/schema.py`, `config/*.yaml` | 1, 2, 32 |
| Narration phase | `ddi_ai/orchestrator/phases.py` (`VoiceHandler`), `ddi_ai/agents/voice_producer.py` | 3, 18.4, 18.5, 19–24 |
| Voice routes | `ddi_ai/api/routers/voice_verification.py`, `programs.py`, `courses.py`, new `elevenlabs.py`, `narration_voices.py` | 11–16, 25, 30 |
| Enrollment | `ddi_ai/api/routers/voice.py`, `voice_upload.py`, `frontend/src/audio/prompts.ts`, `VoiceEnrollmentMicrophone.tsx` | 17 |
| Data | migration 0013, `ddi_ai/db/tables.py`, `docs/privacy/pii_inventory.yaml`, Privacy_Service | 28, 29 |
| Frontend | ElevenLabs settings section, Voice_Picker, Voice_Library, `frontend/src/api/elevenlabs.ts` | 4, 6, 9–13, 31 |

### Key design decisions

1. **One adapter module owns the ElevenLabs API shape.** `ddi_ai/elevenlabs/adapter.py` is the only module that builds ElevenLabs URLs, sends HTTP requests or parses ElevenLabs JSON. It returns typed, frozen dataclasses. `ElevenLabsProvider` keeps its `VoiceProvider` interface and its pure helpers (`sanitize_ssml`, `apply_pace`, `words_from_alignment`, `parse_retry_after`) but delegates every request to the adapter. Every uncertain field or path (Assumptions 1–9) is read in exactly one parser function, and each parser has a contract test against a recorded fixture in `tests/fixtures/elevenlabs/`. If ElevenLabs changes a shape, one parser and one fixture change.
2. **Keys are supplied per request, never held by a client.** The adapter takes a `KeySupplier` that it calls for every request. The user supplier reads the connection row, checks it is still connected and on the expected account epoch, decrypts the key, and returns it for that one request. Disconnect and rotation therefore take effect at the next request without any cache invalidation (Req 6.4, 23.2, 23.4 to 23.6).
3. **Routing is a pure function.** `router.decide(...)` maps (Run_Owner, connection status, voice holding account and owner, Voice_Source, metered or not, Platform_Key present, test profile) to either `Route(key_kind, billing_mode)` or `Stop(cause)`. `VoiceHandler` calls it once at narration start and stores the result in run state (Req 19.1). The property test compares it with a separately written reference table (Req 33.4).
4. **Billing is decided by Billing_Mode, not by provider name.** `_tts_price` is replaced by `narration_price(billing_mode, config)`. Under `user_elevenlabs` the handler never calls `_meter_step`, `_meter_record` or `elevenlabs_credit_check`, and records characters with cost 0 and the note of Req 20.7.
5. **No fallback, ever.** `VoiceHandler._skip` is removed for every case except `plan-only` and "no lesson scripts" (Req 3.5). Every unusable-voice case raises `VoicePhaseError` through `_refuse` with a cause code and one fix (Req 3.2). The Fake_Provider is registered only when the active profile is `test`.
6. **Previews use signed tokens, not client URLs.** The listing endpoints replace each ElevenLabs `preview_url` with `/api/voices/preview/<token>`, where the token is an HMAC over (URL, user id, expiry). The Preview_Proxy only fetches URLs it signed itself, and re-checks the host allowlist, scheme, redirects, size, time and content type on every fetch. The browser never sees an ElevenLabs URL, so the CSP stays `'self'` (Req 12.4, 12.5, 30.4).
7. **Narration voices are rows, not live lookups.** `narration_voices` holds each voice a user selected, added, cloned or linked, with its Voice_Source_Record columns. Account voices that are listed but not selected are not stored.
8. **The User_Key is redacted by n-gram hash, not by plaintext memory.** Req 6.3 needs exact-value redaction of decrypted keys, and Req 6.4 forbids keeping keys beyond the request. The Log_Redactor keeps, per decrypted key, a set of keyed BLAKE2b hashes of its 5-character substrings (random per-process salt, LRU of 256 keys, 15 minutes after last use). Any 5-character window of text whose hash is in the set is replaced. Every substring longer than 4 characters contains such a window, so the output contains none (Req 6.2, 33.2).

### Research findings that inform the design

- **No OAuth; keys only.** ElevenLabs authenticates API calls with the `xi-api-key` header. Keys can be scoped by permission, limited by an IP allowlist (403 outside it) and set to expire. [API Authentication](https://elevenlabs.io/docs/api-reference/authentication); [Security best practices](https://elevenlabs.io/docs/eleven-api/guides/how-to/best-practices/security)
- **Add shared voice.** `POST /v1/voices/add/{public_user_id}/{voice_id}` with JSON body `new_name` (required) and optional `bookmarked`; the response holds the new `voice_id`. [Add shared voice](https://elevenlabs.io/docs/api-reference/voices/voice-library/share)
- **List shared voices.** `GET /v1/shared-voices` accepts `page_size` (default 30, at most 100), `page`, `search`, `category` (`professional`, `famous`, `high_quality`), `gender`, `age`, `accent`, `language`, `locale`, `use_cases` and more, and returns `voices`, `has_more` and `total_count`. Each voice has `public_owner_id`, `voice_id`, `name`, `accent`, `gender`, `age`, `descriptive`, `use_case`, `category`, `language`, `description`, `preview_url`, `free_users_allowed`, `live_moderation_enabled`, `notice_period`, rate fields and social user names. [List shared voices](https://elevenlabs.io/docs/api-reference/voices/voice-library/get-shared)
- **Regional base URLs.** ElevenLabs lists production servers for the US, EU, India and Singapore besides `api.elevenlabs.io`. The base URL stays one configured value (`voice.elevenlabs.base_url`), and the key is sent only there (Req 30.3).
- **Error status.** ElevenLabs reports API errors as HTTP 400/401 with a `detail.status` such as `invalid_api_key`, `voice_not_found` or `quota_exceeded`. [API error code 400 or 401](https://elevenlabs.io/docs/help-center/technical/api-error-code-400-or-401)

Content from these sources was rephrased for compliance with licensing restrictions.

### Decisions on open points

The requirements stay unchanged unless the last column says otherwise.

| # | Open point | Decision in this design | Requirements edit? |
|---|---|---|---|
| OQ1 | Learner voice choice and own-voice cloning | Working default kept. Learners use all user-scoped voice routes; Platform_Account cloning stays `STUDIO`. The enrollment routes check role and connection in the handler and answer 403 for a Learner without an `active` connection (Req 16.9, 25.2, 25.3). | No. |
| OQ2 | Text to Speech probe | Working default kept. The connect body must carry `tts_probe_ack: true`, which the form sets only after showing the 20-character notice. Probe text: `"LUIM key check."` (15 characters) with the configured default Premade_Voice; audio is discarded unread. | No. |
| OQ3 | Key for premade voices of a connected user | Working default kept: User_Key, `user_elevenlabs`. | No. |
| OQ4 | Enrollment minimum | Working default kept: 60 s Clean_Speech, 8 required prompts, up to 4 optional extra prompts. | No. |
| OQ5 | Account deletion and voices in the user's account | Working default kept: delete only `luim_clone` voices in the user's account. | No. |
| OQ6 | Public-figure block for library voices | Working default kept: Clone_Source only. The design does not apply the block to library names. | No. |
| OQ7 | Admin-published platform voices | Working default kept. `narration_voices.published_at` marks a platform voice offered to all users; publishing is `ADMIN_ONLY` and audited. | No. |
| OQ8 | Generated voices | Working default kept: allowed as `generated`, no consent. | No. |
| OQ9 | Dev profile without ElevenLabs | Working default kept: dev narrates through ElevenLabs and stops before narration with cause `no_platform_key` when no key is available. | No. |
| OQ10 | Link targets | `voice.elevenlabs.links` defaults: `plans: https://elevenlabs.io/pricing`, `subscription: https://elevenlabs.io/app/subscription`, `api_keys: https://elevenlabs.io/app/settings/api-keys`. The operator must confirm these URLs before release; a startup check only requires `https://` and an `elevenlabs.io` host. | No; **operator confirmation needed.** |
| A1 | Shared-voices endpoint shape | Confirmed from the reference (see research). `page_size` default is 30 at ElevenLabs; LUIM always sends `page_size` (default 20, max 100) so Req 12.1 holds. The UI filter "use case" maps to `use_cases`; "category" uses the three documented values. | No. |
| A2 | Add-shared-voice path and body | Confirmed: `POST /v1/voices/add/{public_user_id}/{voice_id}`, body `{"new_name": …}`, response `voice_id`. Both path parts are URL-encoded. | No. |
| A3 | Subscription fields | Assumed: `character_count`, `character_limit`, `next_character_count_reset_unix`, `can_use_instant_voice_cloning` from `GET /v1/user/subscription`. Parsed only in `adapter.parse_subscription`; a missing field yields `quota = None` ("quota not available right now"), never a guess. Contract fixture `subscription_ok.json` is recorded from a test account. | No. |
| A4 | `GET /v1/user` user id | Assumed: `user_id` string. Parsed only in `adapter.parse_user_id`; every other field of the body is dropped in the parser before the value leaves the adapter (Req 29.7). | No. |
| A5 | Missing-permission error status | Not documented. The classifier treats HTTP 403 as `missing_permission` whatever `detail.status` says, and also treats 401 with a `detail.status` in the configurable set `missing_permissions` (default `["missing_permissions"]`) as `missing_permission`. The permission name is taken from `detail.message` only when it matches one of the four known ElevenLabs permission names. | No. |
| A6 | No permission introspection endpoint | Accepted: Voices read via `GET /v1/voices`, User read via subscription, Text to Speech via the probe, Voices write on first write. | No. |
| A7 | Shared voice withdrawn | Accepted: unavailability comes from `voice_not_found`/404 only. | No. |
| A8 | Key format | Accepted: Req 4.2 check only. The CI secret pattern is a placeholder `elevenlabs-api-key` rule in the secret-scan config that the operator fills from a test-account key prefix; the design ships the rule disabled with a failing CI check that reminds until it is set. | No; **operator input needed.** |
| A9 | Premade ids are global | Assumed. A Premade_Voice row stores `holding = platform` and is narrated with whichever key the router picks. If a premade id is not found with the User_Key at narration start, Req 21.5 stops the run with `voice_not_found`; there is no silent switch to the Platform_Key. | No. |
| D1 | Preview size limit | The design follows Req 12.5: default 5 MB and 10 s. It sets `voice.elevenlabs.preview.max_bytes: 5242880` and `timeout_seconds: 10` in `config/base.yaml`. | No. |
| D2 | Exact-value redaction vs request-scoped decryption (Req 6.3, 6.4) | Decision 8: keyed 5-gram hashes, bounded and expiring; no plaintext key outlives the request. | No. |
| D3 | Price setting | `voice.elevenlabs.usd_per_1k_chars` (no default, `null`). The old `voice.stock_voice.usd_per_1k_chars` is read as a fallback with a deprecation warning for one release. No price is stated anywhere (Req 32.4). | No. |
| D4 | Public-figure block location (Finding 16) | The implementation task first searches for the existing check (name list, prompt filter or moderation call). If none exists, it adds `ddi_ai/voice_engine/public_figure.py` with a configured name list applied at clone and link time for Clone_Source voices only. | No. |
| D5 | Linked vs LUIM clone in the migration | The migration marks a profile `linked_clone` when its `consent` snapshot records a provider link written by `link_provider_voice`, else `luim_clone`. The implementation task confirms the marker key; if none exists, every migrated ElevenLabs profile becomes `luim_clone` and the difference is logged. | No. |

## Architecture

### Connect, validate, rotate

```mermaid
sequenceDiagram
    participant B as Browser (ElevenLabs section)
    participant R as routers/elevenlabs.py
    participant L as RedisRateLimiter
    participant C as connector.py
    participant A as adapter.py
    participant E as ElevenLabs API
    participant V as Credential_Vault (Envelope)
    participant D as Postgres
    participant AU as Audit_Log
    B->>R: PUT /api/elevenlabs/connection {api_key, tts_probe_ack}
    R->>R: CSRF, schema, Req 4.2 format check (422, no call)
    R->>L: per-user 5/15 min, per-IP 20/h
    L-->>R: allowed (else 429 + Retry-After)
    R->>C: connect_or_rotate(user, key)
    C->>A: list_voices(key)
    A->>E: GET /v1/voices (xi-api-key)
    C->>A: get_subscription(key), get_user_id(key)
    A->>E: GET /v1/user/subscription, GET /v1/user
    C->>A: tts_probe(key, premade id, 15 chars)
    A->>E: POST /v1/text-to-speech/{id}
    A-->>C: typed results / ElevenLabsError(class)
    alt invalid_key, all 403, timeout/5xx
        C->>AU: elevenlabs.validation_failed
        C-->>R: 422 / 503, nothing stored
    else accepted
        C->>C: rotation? compare Account_Fingerprint
        alt different account and not confirmed
            C-->>R: 409 account_change_confirmation_required + voice names
        else
            C->>V: encrypt("provider_credentials", key, AAD elevenlabs_connections.key_ct.<user_id>)
            C->>AU: elevenlabs.connected / key_rotated (must succeed)
            C->>D: upsert connection (one transaction)
            C-->>R: Connection_Metadata (Masked_Key)
        end
    end
    R-->>B: JSON, Cache-Control: no-store
```

The audit write and the row upsert share one transaction; an audit failure rolls back the upsert (Req 26.5).

### Voice selection

```mermaid
flowchart TD
    P[Voice_Picker] -->|GET /api/voices/narration| NV[voices.py: list for user]
    NV --> Q{active connection?}
    Q -- yes --> AV[adapter.list_voices with User_Key, cached 60 s per user]
    Q -- no --> PV[adapter.list_voices with Platform_Key, premade only + published platform voices]
    AV --> CL[voices.classify: premade / library / generated / unlinked clone]
    PV --> CL
    CL --> OUT[stored narration_voices + candidates, preview tokens]
    P -->|GET /api/voices/library| LIB[library.py search] --> SV[adapter.search_shared_voices<br/>User_Key or Platform_Key]
    P -->|preview click| PP[preview.py: verify token, allowlist, stream]
    P -->|Add to my voices| ADD[library.add_shared_voice: User_Key only] --> NVR[(narration_voices: library)]
    P -->|select candidate| SEL[voices.select] --> NVR
    P -->|unlinked clone| LINK[link_provider_voice] --> NVR
    ENR[Enrollment activate] --> CLONE{active connection?}
    CLONE -- yes --> UC[clone with User_Key, holding=user]
    CLONE -- "no, Author/Admin" --> PC[clone with Platform_Key, holding=platform]
    CLONE -- "no, Learner" --> F403[403]
    UC --> NVR
    PC --> NVR
```

### Narration routing and billing

```mermaid
flowchart TD
    S[VoiceHandler: narration start] --> PO{plan-only or no scripts?}
    PO -- yes --> SKIP[narration skipped]
    PO -- no --> RV[voices.resolve_for_run: run voice, else user default, else platform default premade]
    RV --> LG{Legacy_Voice_Profile / unavailable / consent not in force?}
    LG -- yes --> STOP[_refuse: cause + fix, run stops resumable]
    LG -- no --> DEC[router.decide]
    DEC -- Stop --> STOP
    DEC -- Route --> CMP{billing mode differs from estimate?}
    CMP -- yes --> WAIT[run paused: awaiting narration confirmation]
    CMP -- no --> REV["connector.revalidate, 0 chars, if user key, then describe voice once"]
    REV -- fails --> STOP
    REV --> QC{user_elevenlabs and quota readable?}
    QC -- "chars > remaining" --> STOP
    QC -- ok / unreadable --> LOOP[per lesson]
    LOOP --> MODE{billing mode}
    MODE -- platform_credits --> M1[_meter_step at elevenlabs price] --> SYN
    MODE -- platform_unmetered --> CC[elevenlabs_credit_check] --> SYN
    MODE -- user_elevenlabs --> SYN
    SYN[guard.check: connection epoch + consent, then synthesize chunk] --> ERR{classified error?}
    ERR -- none --> REC[platform_credits: _meter_record; user: chars, $0 note]
    REC --> LOOP
    ERR -- "quota / voice / key / perm / guard" --> STOP
    ERR -- "rate_limited / unavailable" --> RETRY[backoff, Retry-After, max_retries] --> SYN
```

Every stop leaves completed lessons, existing narration files, videos and published versions as they are, and the run resumes from narration (Req 3.3, 3.4, 22.6).

## Components and Interfaces

### Module layout (`ddi_ai/elevenlabs/`)

| Module | Responsibility | Pure? |
|---|---|---|
| `adapter.py` | Every ElevenLabs HTTP call, URL, header and JSON parser. Typed results. Retries and `Retry-After`. Key scrubbing of response text. | Parsers pure; client async |
| `errors.py` | `classify()` of failed responses into the seven classes of Req 22.1; `ElevenLabsError`. | Yes |
| `connector.py` | Validate, store, rotate, check again, re-validate, disconnect; permission and status bookkeeping; Masked_Key; Account_Fingerprint. | No (DB, vault) |
| `client_factory.py` | Builds adapters and `ElevenLabsProvider`s for the platform or one user; `UserKeySupplier` decrypts per request. | No |
| `router.py` | `decide()` (Narration_Router decision table), `narration_charge()` (credit charging rule), `NarrationGuard`. | `decide`, `narration_charge` pure |
| `library.py` | Voice_Library search proxy, add Shared_Voice, idempotent re-add. | No |
| `preview.py` | Preview token signing and the Preview_Proxy fetch. | `sign`/`verify`/`host_allowed` pure |
| `voices.py` | `NarrationVoiceRecord` and Voice_Source_Record handling, classification of account voices, resolution of a run's voice, availability changes, Legacy_Voice_Profile test. | `classify_account_voice`, `is_legacy_profile` pure |

`NarrationVoiceRecord` is named so to avoid a clash with the existing `NarrationVoice = VoiceProfile | StockVoice` alias in `ddi_ai/agents/voice_producer.py`.

### `adapter.py`

```python
class KeyLease(NamedTuple):
    key: SecretStr
    kind: Literal["platform", "user"]

class KeySupplier(Protocol):
    async def __call__(self) -> KeyLease: ...      # called once per HTTP request

@dataclass(frozen=True)
class AccountVoice:            # from GET /v1/voices, GET /v1/voices/{id}
    voice_id: str; name: str; category: str | None
    is_owner: bool | None; original_voice_id: str | None
    description: str | None; preview_url: str | None
    labels: Mapping[str, str]  # language, accent, gender, age, use_case when present

@dataclass(frozen=True)
class SharedVoice:             # from GET /v1/shared-voices
    public_owner_id: str; voice_id: str; name: str
    language: str | None; accent: str | None; gender: str | None; age: str | None
    use_case: str | None; category: str | None; description: str | None
    preview_url: str | None
    source_fields: Mapping[str, Any]   # SOURCE_FIELD_ALLOWLIST only (see Data Models)

@dataclass(frozen=True)
class Quota:
    character_count: int; character_limit: int
    resets_at: datetime | None; can_use_instant_voice_cloning: bool | None; read_at: datetime

class ElevenLabsAdapter:
    def __init__(self, *, base_url: str, keys: KeySupplier, timeout_s: float, max_retries: int,
                 transport: httpx.AsyncBaseTransport | None = None) -> None: ...
    async def list_voices(self) -> list[AccountVoice]            # Voices read check, 0 chars
    async def get_voice(self, voice_id: str) -> AccountVoice
    async def get_subscription(self) -> Quota | None             # None when fields are missing
    async def get_user_id(self) -> str                           # all other fields dropped
    async def tts_probe(self, voice_id: str, text: str) -> None  # audio read and discarded
    async def synthesize(self, voice_id: str, payload: dict, *, timestamps: bool) -> SynthesisBody
    async def clone_voice(self, samples: list[AudioSample], name: str, description: str) -> str
    async def delete_voice(self, voice_id: str) -> None
    async def search_shared_voices(self, query: LibraryQuery) -> SharedVoicePage
    async def add_shared_voice(self, public_owner_id: str, voice_id: str, new_name: str) -> str
    async def aclose(self) -> None

def parse_voice(data: object) -> AccountVoice
def parse_shared_page(data: object) -> SharedVoicePage
def parse_subscription(data: object, now: datetime) -> Quota | None
def parse_user_id(data: object) -> str
def scrub(text: str, *secrets: str) -> str    # replaces every 5-char window of any secret
```

Rules:
- The adapter refuses a `base_url` that is not `https://` (except a `MockTransport` in the Test_Profile), puts the key only in `xi-api-key`, and builds paths with `urllib.parse.quote(value, safe="")` for every voice id and public owner id (Req 6.4, 30.3).
- Validation calls use `voice.elevenlabs.validation_timeout_seconds` and no retries (Req 4.8). Synthesis, clone and delete keep the existing backoff and `Retry-After` handling of `ElevenLabsProvider` (`voice.elevenlabs.max_retries`, Req 22.5).
- On any failed response the adapter reads at most 4 KB of body, runs `scrub(text, lease.key, platform_key)` and then `errors.classify`, and raises `ElevenLabsError`. No unscrubbed body leaves the adapter (Req 6.7).
- Parsers accept unknown extra fields and reject bodies missing required fields with `ElevenLabsError("request_rejected")`, so a shape change fails loudly in one place.
- `ElevenLabsProvider` (`ddi_ai/voice_engine/providers/elevenlabs.py`) becomes a `VoiceProvider` that wraps an adapter: `_clone_voice`, `_synthesize*`, `describe_voice`, `_delete_voice` call the adapter; `_raise_for`, `_request`, `_headers` move into the adapter. `from_config` builds a platform adapter. The text "check ELEVENLABS_API_KEY" is shown only to Admins (Req 22.8).

### `errors.py`

```python
ErrorClass = Literal["invalid_key", "missing_permission", "quota_exceeded", "voice_not_found",
                     "rate_limited", "request_rejected", "unavailable"]

@dataclass(frozen=True)
class Classified:
    error_class: ErrorClass
    detail_status: str | None      # ElevenLabs_Error_Status, at most 64 chars, [a-z0-9_]
    permission: str | None         # one of the four Key_Permission names, else None
    retry_after_s: float | None

def classify(status: int | None, body: str | bytes | None, *, headers: Mapping[str, str] = {},
             transport_error: bool = False) -> Classified

class ElevenLabsError(VoiceEngineError):
    classified: Classified; account_kind: Literal["platform", "user"]; safe_message: str
```

`classify` is total: any input returns exactly one class (Req 22.1, 33.6). The table is in Error Handling. `ElevenLabsError` subclasses the existing `VoiceEngineError` so current `except` clauses keep working; `invalid_key` and `missing_permission` also subclass `VoiceProviderAuthError`.

### `connector.py`

```python
CATEGORY = "provider_credentials"
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{16,256}$")

def is_well_formed(raw: str) -> bool                 # trims, then KEY_RE (Req 4.2)
def mask_key(key: str) -> str                        # "••••" + key[-4:] (Req 6.1)
def key_aad(user_id: UUID) -> bytes                  # aad("elevenlabs_connections", "key_ct", user_id)
def account_fingerprint(el_user_id: str) -> str      # HMAC-SHA256(index key, "elevenlabs:" + id), hex
def status_from(perms: Permissions) -> Literal["active", "restricted"]

class ElevenLabsConnector:
    async def connect_or_rotate(self, user: AuthUser, raw_key: str, *, tts_probe_ack: bool,
                                confirm_account_change: bool) -> ConnectionView | AccountChangePrompt
    async def check_again(self, user: AuthUser) -> ConnectionView
    async def revalidate(self, user_id: UUID, *, max_age: timedelta | None) -> ConnectionView
    async def disconnect(self, user: AuthUser) -> ConnectionView
    async def record_failure(self, user_id: UUID, c: Classified) -> None      # Req 9.1, 9.2
    async def record_permission(self, user_id: UUID, name: str, result: str) -> None  # Voices write
    async def get_view(self, user_id: UUID) -> ConnectionView | None
```

**Validation** (`_validate(adapter) -> ValidationResult`), in order, each a separate request so one 403 does not hide the others:
1. `list_voices()` → Voices read `granted`, or `missing` on `missing_permission`.
2. `get_subscription()` → User read and Quota; then `get_user_id()` for the Account_Fingerprint (only if User read is granted).
3. `tts_probe()` with `voice.stock_voice.voice_id` and the fixed 15-character text → Text to Speech.
4. Voices write = `not_checked`.

Outcome: any `invalid_key` → 422 "ElevenLabs did not accept this API key"; all three requests `missing_permission` → 422 permission/IP-allowlist message; any `unavailable` or `rate_limited` → 503 "ElevenLabs could not be reached; the key was not saved"; otherwise accepted with `status_from(perms)` (Req 4.6–4.8, 5.5, 5.6). The 422/503 bodies carry only the fixed message and code (Req 27.4).

**Store or rotate.** In one transaction with `SELECT … FOR UPDATE` on the user's row:
- First connect: encrypt, insert or reuse the user's disconnected row, `state = connected`, `key_version += 1`, write `elevenlabs.connected`.
- Rotation: compare fingerprints. Same account, or no fingerprint and every user-held `narration_voices` row is found by `get_voice` with the new key → replace `key_ct`, `key_last4`, `last_rotated_at`, `key_version += 1`; write `elevenlabs.key_rotated` (Req 7.3). Otherwise without `confirm_account_change` → return `AccountChangePrompt(count, names)` and store nothing (HTTP 409). With confirmation → as above plus `account_epoch += 1`, new fingerprint, and every user-held voice of the old epoch marked `unavailable` "held in a different ElevenLabs account" (Req 7.4, 7.5).
- Reconnecting to the same account after a disconnect re-checks every `unavailable` user-held voice of that fingerprint with `get_voice` and marks found ones `available` (Req 8.5).
- The old ciphertext is overwritten in place; no copy is written anywhere else (Req 7.6).
- The vault raises `KeyUnavailableError` → 503 `credential_storage_unavailable`, audit entry, nothing stored (Req 4.9).

**Disconnect.** One transaction: `key_ct = NULL`, `key_last4 = NULL`, `state = disconnected`, `status = NULL`, `key_version += 1`, `disconnected_at`, `purge_after = now + audit retention`; user-held voices `unavailable` "ElevenLabs disconnected"; audit `elevenlabs.disconnected`. No ElevenLabs voice is deleted (Req 8.1–8.3). If the audit insert fails, the key deletion still commits in its own transaction, the audit entry goes to the existing audit retry path and Admins are alerted (Req 26.6). If the row update itself fails, the connector sets the Redis flag `elevenlabs:blocked:<user_id>` (checked by every `UserKeySupplier` call), reports the failure, writes the audit entry and alerts Admins (Req 8.6).

**Re-validation** uses only `list_voices()` (0 characters). It runs at narration start (Req 9.4) and when the settings section opens if `last_validated_at` is older than 5 minutes (Req 9.5). A change of status writes `elevenlabs.status_changed`. Expired keys arrive as `invalid_key` and are handled the same as revoked keys (Req 9.6).

### `client_factory.py`

```python
class ElevenLabsClientFactory:
    def __init__(self, config: AppConfig, sessions: SessionFactory, vault: Envelope,
                 transport: httpx.AsyncBaseTransport | None = None) -> None: ...
    def platform(self) -> ElevenLabsAdapter                  # VoiceProviderConfigError if no Platform_Key
    def for_user(self, user_id: UUID, *, expect_epoch: int | None = None,
                 allow_restricted: bool = False) -> ElevenLabsAdapter
    def provider(self, route: Route, run_owner_id: UUID, epoch: int | None) -> VoiceProvider

class UserKeySupplier:
    async def __call__(self) -> KeyLease:
        # 1. Redis block flag set -> ConnectionGone
        # 2. load row; state != connected or key_ct is NULL -> ConnectionGone("ElevenLabs disconnected")
        # 3. expect_epoch given and row.account_epoch != expect_epoch -> ConnectionGone("account changed")
        # 4. status not active (unless allow_restricted) -> ConnectionGone(status)
        # 5. key = vault.decrypt_text(CATEGORY, row.key_ct, key_aad(user_id)); redactor.remember_secret(key)
        # 6. return KeyLease(SecretStr(key), "user")
```

Because the supplier runs before each request, a rotation to the same account is picked up by the next request (Req 23.4), a disconnect or account change stops the next request (Req 23.2, 23.5, 23.6), and only a request already in flight finishes with the old key. In the Test_Profile `provider()` returns the `FakeVoiceProvider` or an adapter over the injected `httpx.MockTransport`; outside the Test_Profile a non-`None` transport is refused at construction (Req 19.8, 33.12).

### `router.py`

```python
class BillingMode(StrEnum):
    USER_ELEVENLABS = "user_elevenlabs"; PLATFORM_CREDITS = "platform_credits"
    PLATFORM_UNMETERED = "platform_unmetered"

@dataclass(frozen=True)
class RouteInput:
    run_owner_id: UUID
    connection_status: Literal["active", "restricted", "invalid", "none"]
    voice_holding: Literal["platform", "user"]
    voice_owner_id: UUID
    voice_source: VoiceSource          # premade | library | generated | luim_clone | linked_clone
    metered: bool
    platform_key_present: bool
    test_profile: bool

@dataclass(frozen=True)
class Route:
    key_kind: Literal["user", "platform"]; billing_mode: BillingMode
    transport: Literal["elevenlabs", "fake"]

@dataclass(frozen=True)
class Stop:
    cause: Literal["foreign_voice", "connection_not_active", "no_platform_key"]; fix: str

def decide(i: RouteInput) -> Route | Stop
def narration_charge(mode: BillingMode, chars: int, usd_per_1k: Decimal | None) -> Charge
```

**Decision table** (first matching row wins; `platform_mode` = `platform_credits` if `metered` else `platform_unmetered`; `transport` = `fake` if `test_profile` else `elevenlabs`):

| # | Condition | Result | Req |
|---|---|---|---|
| 1 | `voice_holding = user` and `voice_owner_id ≠ run_owner_id` | `Stop(foreign_voice)` | 19.6 |
| 2 | `voice_source = premade` and `connection_status = active` | `Route(user, user_elevenlabs)` | 19.2, OQ3 |
| 3 | `voice_holding = user` and `connection_status = active` | `Route(user, user_elevenlabs)` | 19.2 |
| 4 | `voice_holding = user` (status not `active`) | `Stop(connection_not_active)`; fix names the status action | 19.5, 5.7 |
| 5 | `voice_holding = platform` and `platform_key_present` | `Route(platform, platform_mode)` | 19.3, 19.4, 19.9 |
| 6 | `voice_holding = platform` and no Platform_Key | `Stop(no_platform_key)` | 3.2 |

Voice-level stops (Legacy_Voice_Profile, `unavailable`, consent not in force, empty `voice.stock_voice.voice_id`, voice not found at ElevenLabs) are checked by `voices.resolve_for_run` and `VoiceHandler` before and after `decide`, so `decide` stays a function of the eight inputs.

**Charging rule.** `narration_charge` returns `Charge(meter: bool, usd: Decimal, note: str)`:
- `user_elevenlabs` → `Charge(False, 0, "billed to the user's ElevenLabs plan")`
- `platform_credits` → `Charge(True, chars × price / 1000, …)`; `price is None` never reaches here because the start check of Req 20.6 refuses the run
- `platform_unmetered` → `Charge(False, chars × price / 1000 or 0, …)`, cost recorded on the run, `credit_cap` check applies

**`NarrationGuard`** is called by the producer before every synthesis request. It re-reads, in one query, the connection row (state, `account_epoch`) when `key_kind = user`, and the voice profile status and consent when the voice is a Clone_Source. It raises `NarrationStopped(cause)` with `elevenlabs_disconnected`, `elevenlabs_account_changed` or `voice_consent_revoked` (Req 23.2, 23.5, 24.7). The `UserKeySupplier` repeats the connection check, so a disconnect between the guard and the request is still caught.

### `library.py`

```python
@dataclass(frozen=True)
class LibraryQuery:            # validated by the route schema
    search: str | None = None  # ≤ 100 chars
    language: str | None = None; accent: str | None = None; gender: str | None = None
    age: str | None = None; use_case: str | None = None
    category: Literal["professional", "famous", "high_quality"] | None = None
    page: int = 0              # 0..500
    page_size: int = 20        # 1..100

async def search(user: AuthUser, q: LibraryQuery) -> LibraryPage          # preview tokens, no raw URLs
async def add_shared_voice(user: AuthUser, public_owner_id: str, voice_id: str,
                           name: str) -> NarrationVoiceRecord               # ≤ 100-char name
```

`search` uses `for_user` when the user has an `active` connection, else `platform()` (Req 12.3). Timeout 10 s; 5xx or timeout → 503 `voice_library_unavailable` with retry (Req 12.8). `add_shared_voice` requires an `active` connection (else 409 `elevenlabs_not_connected`, Req 13.2). It first looks for an existing `library` row with the same (`owner_id`, `library_public_owner_id`, `library_original_voice_id`) and returns it without any ElevenLabs call (Req 13.6). Otherwise it fetches the Shared_Voice once (`search_shared_voices` with `owner_id` and the voice id as search) to capture the allowlisted source fields, calls `add_shared_voice`, and stores a `library` row held in the user's account (Req 13.3, 13.4, 18.2). Failure causes for Req 13.5: `missing_permission` → Voices write `missing` recorded; `voice_not_found` → "no longer shared"; other `request_rejected` → the cause table `ADD_VOICE_CAUSES` (keyed by `detail.status` values captured in recorded fixtures: plan does not allow the voice, no free voice slot), and unknown values get "ElevenLabs refused to add this voice; check your plan and voice slots on ElevenLabs".

Admins use the same function with `holding = platform` through the admin route (OQ7).

### `preview.py`

```python
def sign(url: str, user_id: UUID, now: datetime) -> str      # base64url(url) + "." + exp + "." + HMAC
def verify(token: str, user_id: UUID, now: datetime) -> str  # url, or PreviewRefused
def host_allowed(url: str, allowlist: Sequence[str]) -> bool
async def fetch(url: str, cfg: PreviewConfig) -> AsyncIterator[bytes]
```

- **Token.** HMAC-SHA256 with a key derived by HKDF from the data KEK (`info = b"luim:preview-token"`), bound to the user id, expiry 1 hour. A token from another user, an expired token or a modified URL is refused with 404 (same body as unknown).
- **Allowlist.** `voice.elevenlabs.preview_hosts` entries are `host` or `host/path-prefix`, compared case-insensitively on the parsed host (no userinfo, no port other than 443, no IP literal) and on the path prefix. Default: `["storage.googleapis.com/eleven-public-prod/"]`. This default is an assumption taken from preview URLs seen in ElevenLabs responses; the contract fixtures record real `preview_url` values and a test fails if a fixture URL is not allowed.
- **Fetch.** `https` only; `follow_redirects=False`; up to 3 redirects followed by hand, each target re-checked with `host_allowed`; no `xi-api-key` or cookie sent; total timeout `preview.timeout_seconds` (10 s); `Content-Length` above `preview.max_bytes` (5242880 bytes = 5 MB, see D1) refused before reading; the stream is cut at `max_bytes`; `Content-Type` must be one of `audio/mpeg`, `audio/mp3`, `audio/wav`, `audio/x-wav`, `audio/ogg`, `audio/webm`, `audio/aac`, `audio/mp4`.
- **Response.** `Content-Type` from the allowlist, `Cache-Control: private, max-age=3600`, `X-Content-Type-Options: nosniff`, `Content-Disposition: inline`. Any refusal → 404 `preview_not_available`, which the UI shows as "preview not available" (Req 12.6).
- No synthesis is ever used for a preview (Req 12.7).

### `voices.py`

```python
VoiceSource = Literal["premade", "library", "generated", "luim_clone", "linked_clone"]
CLONE_SOURCES = frozenset({"luim_clone", "linked_clone"})

@dataclass(frozen=True)
class NarrationVoiceRecord:
    id: UUID; owner_id: UUID; elevenlabs_voice_id: str; name: str
    holding: Literal["platform", "user"]; voice_source: VoiceSource
    account_epoch: int | None; account_fingerprint: str | None
    availability: Literal["available", "unavailable", "disabled"]; unavailable_reason: str | None
    voice_profile_id: UUID | None; category: str | None
    source_fields: Mapping[str, Any]; created_by: UUID; created_at: datetime
    published_at: datetime | None

def classify_account_voice(v: AccountVoice) -> VoiceSource | Literal["unlinked_clone"]
def is_legacy_profile(profile: VoiceProfile) -> bool
async def list_for_user(user: AuthUser) -> PickerView
async def select(user: AuthUser, elevenlabs_voice_id: str, holding: str) -> NarrationVoiceRecord
async def set_default(user: AuthUser, voice_id: UUID | None) -> None
async def resolve_for_run(run: GenerationRun) -> NarrationVoiceRecord | VoiceStop
async def mark_unavailable(voice_id: UUID, reason: str) -> None      # audit entry (Req 26.3)
async def disable_for_profile(profile_id: UUID) -> list[NarrationVoiceRecord]
```

`classify_account_voice` (Req 14.1): `category = premade` → `premade`; `category = generated` → `generated`; `is_owner is False` or `original_voice_id` not in (`None`, `voice_id`) → `library`; `category` in (`cloned`, `professional`) → `unlinked_clone` (or the linked row if one exists); any other category → `library`.

`is_legacy_profile(p)`: `p.provider != "elevenlabs"` or `p.provider_voice_id` is empty or starts with `fake-` (Req 2.4).

`resolve_for_run` order: `run.params["narration_voice_id"]`, then a legacy `voice_profile_id` (mapped to its `luim_clone`/`linked_clone` row; a Legacy_Voice_Profile → `VoiceStop(legacy_voice_profile)`), then the owner's `users.default_narration_voice_id`, then the platform default Premade_Voice from `voice.stock_voice.voice_id` (`VoiceStop(no_default_voice)` when empty) (Req 11.4, 11.6). An `unavailable` or `disabled` row → `VoiceStop(voice_unavailable)`.

The account voice list is cached in Redis per user for 60 s; "Refresh" bypasses the cache and is itself limited to once per 60 s (Req 14.5).

### Changes to existing code

**Provider removal and configuration (Req 1).**
- `registry.py`: remove `_xtts_factory`, `_piper_factory`, `piper_available`, `PIPER_MISSING_WARNING`; `default_registry` registers `elevenlabs` only; `registry_for(config)` adds `fake` only when `config.profile == "test"`. `stock_provider_from_config` and `narration_provider_from_config` return ElevenLabs (Fake in the Test_Profile) and never build Piper, XTTS or Fake elsewhere (Req 1.6). `providers/piper.py`, `providers/xtts.py` and `docker-compose.xtts.yml` are deleted.
- `config/schema.py`: a `VoiceSection` validator, when `profile != "test"`, collects every one of `voice.engine_provider`, `voice.default_provider`, `voice.stock_voice.provider` whose value is not `elevenlabs` and raises one error listing each setting and "permitted value: elevenlabs" (Req 1.3). `voice.alternate_provider`, `voice.fallback_chain`, `voice.xtts`, `voice.piper` become `Any | None` fields that are ignored; a startup hook logs one deprecation warning per present setting, and the same for `CARTESIA_API_KEY` (`loader.py`, `secrets_check.py`) (Req 1.4, 1.5). New settings: `voice.elevenlabs.base_url`, `links`, `preview_hosts`, `preview.max_bytes` (65 536–20 971 520), `preview.timeout_seconds` (1–30), `validation_timeout_seconds` (1–60), `usd_per_1k_chars` (≥ 0 or null), `rate_limits.*` (each ≥ 1), and `voice.enrollment.min_total_seconds` (30–600, default 60). Out-of-range values refuse startup naming the setting and range (Req 32.1, 32.2).
- `config/profiles/dev.yaml`: `engine_provider: elevenlabs`, `stock_voice.provider: elevenlabs` (OQ9). `config/base.yaml`: drop `alternate_provider: cartesia` and the fallback chain.
- `VOICE_PROVIDERS` and `VoiceProviderName` keep their old values for reading; writers (enrollment, link) set only `elevenlabs` (or `fake` in the Test_Profile) (Req 28.6).

**`VoiceHandler` (`ddi_ai/orchestrator/phases.py`).**
- `__call__`: plan-only or no scripts → `narration skipped` (Req 3.5). Otherwise `resolve_for_run`, then `decide`, then the checks below; every failure goes through `_refuse(ctx, cause, fix)`, which now also writes `state["execute"]["narration"] = {"stopped": True, "cause": …, "fix": …}` for the run view (Req 3.1, 3.2). `_skip`'s `voice.required` branch is deleted; `voice.required` is ignored with a deprecation warning.
- Narration state records once: `{"voice": {...record, voice_source_record_id}, "billing_mode": …, "key_kind": …, "account_epoch": …}` (Req 19.1). A resumed run keeps a stored route unless it stopped for a connection or billing cause, in which case it resolves again (Req 23.3).
- Start checks in order: Run_Owner match for user-held voices; `connector.revalidate(max_age=None)` when `key_kind = user` (Req 9.4); `get_voice` once with the routed key (Req 21.5); consent for Clone_Source via existing `check_voice_ready` (Req 24.3); `voice.elevenlabs.usd_per_1k_chars` present for `platform_credits` (Req 20.6); quota comparison for `user_elevenlabs` (Req 21.2–21.4); billing mode equals `run.params["narration_billing_estimate"]` when present, else the run pauses with phase status `awaiting_narration_confirmation` (Req 23.7).
- `_tts_price` is replaced by `narration_charge`. `_meter_step`/`_meter_record` are called per lesson only when `charge.meter` is true; `elevenlabs_credit_check` is attached only for platform modes (Req 20.1, 20.4, 20.8). `user_elevenlabs` records `characters`, `cost_usd = "0"` and the note (Req 20.7).
- Errors per lesson: `quota_exceeded`, `voice_not_found` (and `mark_unavailable`), `invalid_key`/`missing_permission` (and `record_failure`), `NarrationStopped` → stop before the next lesson, completed lessons kept, resumable. `rate_limited`/`unavailable` after retries → lesson failed, run resumable. No other voice, key or provider is tried (Req 22.2–22.7).
- `is_fake_voice` stays as a second guard outside the Test_Profile.

**`VoiceProducer` (`ddi_ai/agents/voice_producer.py`).** `voice_descriptor` and `write_narrator` add `voice_source`, `elevenlabs_voice_id`, `holding` and `voice_source_record_id` for new narration; the Piper licence note is written only when a legacy descriptor is rewritten unchanged. `narration_fingerprint` adds `elevenlabs_voice_id` and `holding` (Req 18.4, 18.5). The producer calls `NarrationGuard.check()` before each chunk and appends the course slug to the voice row's `course_refs` when `narrator.json` is written. Legacy narration whose fingerprint inputs are unchanged is never touched, and a re-narrated lesson replaces its files only after the new lesson audio is complete (existing temp-then-rename write) (Req 2.1, 2.3).

**`link_provider_voice` (`ddi_ai/api/routers/voice_verification.py`).** The function looks the voice up with `for_user` when the caller has an `active` connection, else `platform()` (Req 15.1). A new pure `link_decision(info, caller, profile, body) -> Link | Offer(source) | Refuse(reason)`:
- `body.is_own_voice` is false → `Refuse("someone else's voice needs Live_Verification through a LUIM enrollment")` (Req 15.7).
- `is_owner is False` or `original_voice_id` differs → `Offer("library")` (Req 15.3).
- `premade` or `generated` → `Offer(category)` (Req 15.5).
- `cloned`/`professional` owned → today's rules unchanged, plus the public-figure check (Req 15.2, 24.5).

`LinkProviderVoiceRequest` gains `is_own_voice: bool` and `save_as: Literal["library", "premade", "generated"] | None`. With `save_as` matching the offer, the route creates the Narration_Voice through `voices.select` and leaves the profile unchanged (Req 15.4). A `Link` held in the user's account is stored with `holding = user` and therefore narrates only under `user_elevenlabs` (Req 15.6). `ddi voice link` calls the same function with the Platform_Key (Req 15.8).

**Program_Builder (`ddi_ai/api/routers/programs.py`).** `ProgramRequest.voice_profile_id` stays `None`; a new `narration_voice_id: UUID | None` replaces the forced `STOCK_VOICE` and the "stock voice" log line. `estimate_program` resolves the route with `decide(metered=True)`; under `user_elevenlabs` the estimate and reservation exclude narration and the response states "narration is billed to your ElevenLabs plan" (Req 20.5). The chosen mode is stored in `run.params["narration_billing_estimate"]`. `POST /api/programs/{run_id}/confirm-narration` resumes a run paused under Req 23.7 or 23.3.

**Course voice change (`ddi_ai/api/routers/courses.py`).** `POST /api/courses/{slug}/voice` accepts `narration_voice_id`. An Admin naming a user-held voice of another user gets 422 (Req 19.7). A Legacy_Voice_Profile gets 422 with the fix (Req 2.5). The estimate returns characters, Billing_Mode and quota or Credits/USD (Req 21.1).

**Enrollment (Req 17).** `voice.py` microphone endpoint measures Clean_Speech after silence trim when preprocessing is installed, else raw duration plus warning `length_not_measured_after_cleanup` (Req 17.5, 17.6). The pure `enrollment_accepted(seconds, target) -> bool` is `seconds >= target`; a rejection is 422 `{"measured_seconds", "missing_seconds"}` and stores nothing (Req 17.7). `voice_upload.py` uses the same function (Req 17.9). `GET /api/voice/enrollment/config` returns `{target_seconds, prompt_ids, extra_prompt_ids}`. The preprocessing duration score saturates at the configured target instead of the constant (Req 17.10). Clone activation picks the account: `for_user` with an `active` connection (holding `user`, no Platform_Key retry on failure), else Platform_Key for `STUDIO` roles, else 403 for Learners (Req 16.1, 16.2, 16.6, 16.9). Clone failures for Req 16.5 keep the profile `pending_verification` and the samples.

**Legacy_Voice_Profiles.** Profile list responses add `narration_usable: false` and `legacy_reason` for `is_legacy_profile`; runs, course voice changes and default-voice settings naming one are refused (Req 2.4, 2.5). Consent revocation and deletion paths stay unchanged.

**Consent revocation.** The existing revoke and delete paths call `voices.disable_for_profile` (all rows cloned under that consent, both accounts) before purging samples, then delete the ElevenLabs voice with the holding account's key. For a user-held voice without a usable key the profile stays disabled, the user is told the voice remains in their ElevenLabs account, and the outcome is audited (Req 16.7, 16.8, 24.6). Running narration stops at the next `NarrationGuard.check()` (Req 24.7).

**Log_Redactor (`ddi_ai/security/redactor.py`).** Adds `remember_secret(value)` and the 5-gram hash set of Decision 8, applied inside `_redact_once` before the existing patterns; `xi-api-key` joins the sensitive header and key names (Req 6.3). The step is idempotent because the marker `[REDACTED]` has no window in the set.

**Admin_Console.** The user detail adds `elevenlabs: {"connected": bool, "status": … | null}` and nothing else (Req 25.6).

### API endpoints

All bodies are `StrictModel` (`extra="forbid"`) with bounded fields (Req 30.2). Every state-changing route goes through the existing CSRF middleware (Req 30.1). Rate limits use `app.state.auth_rate_limiter` (`RedisRateLimiter`, shared across workers) and answer 429 with `Retry-After` and no ElevenLabs call (Req 27.3). Objects of another user answer 404 with the unknown-object body (Req 25.4). Connection routes send `Cache-Control: no-store` (Req 30.6).

| Method and path | Policy | Body / query | Response | Errors | Rate limit |
|---|---|---|---|---|---|
| `GET /api/elevenlabs/connection` | `SIGNED_IN` | – | `ConnectionView` or `{"connected": false}`; re-validates if older than 5 min | 503 vault | – |
| `PUT /api/elevenlabs/connection` | `SIGNED_IN` | `{api_key: str ≤ 300, tts_probe_ack: true, confirm_account_change: bool = false}` | 200 `ConnectionView` | 422 format / rejected / permission; 409 `account_change_confirmation_required {count, names}`; 503 unreachable / `credential_storage_unavailable` | 5 per 15 min per user, 20 per h per IP |
| `POST /api/elevenlabs/connection/check` | `SIGNED_IN` | – | `ConnectionView` | 404 not connected; 503 | same as PUT |
| `DELETE /api/elevenlabs/connection` | `SIGNED_IN` | – | `ConnectionView` (disconnected) | 404; 500 `disconnect_failed` (connection blocked) | – |
| `GET /api/voices/narration` | `SIGNED_IN` | – | `PickerView`: stored voices, account candidates, platform premade and published voices, default id, banners | 503 library down (stored voices still returned) | – |
| `POST /api/voices/narration/refresh` | `SIGNED_IN` | – | `PickerView` | 429 | 1 per 60 s per user |
| `POST /api/voices/narration` | `SIGNED_IN` | `{elevenlabs_voice_id ≤ 64, holding}` | `NarrationVoiceRecord` view | 409 `link_required` (unlinked clone); 422 | – |
| `PUT /api/voices/narration/default` | `SIGNED_IN` | `{narration_voice_id: UUID \| null}` | 204 | 404; 422 unavailable / legacy | – |
| `DELETE /api/voices/narration/{id}` | `SIGNED_IN` | – | 204 (row soft-deleted; source record kept per Req 18.6) | 404 | – |
| `GET /api/voices/library` | `SIGNED_IN` | `LibraryQuery` | `LibraryPage` with preview tokens | 503 `voice_library_unavailable` | 60 per min per user |
| `POST /api/voices/library/add` | `SIGNED_IN` | `{public_owner_id ≤ 128, voice_id ≤ 64, name ≤ 100}` | `NarrationVoiceRecord` view | 409 `elevenlabs_not_connected`; 422 cause | 10 per h per user |
| `GET /api/voices/preview/{token}` | `SIGNED_IN` | – | audio stream | 404 `preview_not_available` | 60 per min per user |
| `POST /api/voice/profiles/{profile_id}/link-provider-voice` | `SIGNED_IN` (owner check in handler) | `+ is_own_voice, save_as` | link result or `{"offer": source}` | 404; 422 refuse | existing |
| `GET /api/voice/enrollment/config` | `SIGNED_IN` | – | `{target_seconds, prompt_ids, extra_prompt_ids}` | – | – |
| Enrollment start/activate routes | `SIGNED_IN` + handler check | unchanged | unchanged | 403 Learner without `active` connection | existing |
| `POST /api/programs/{run_id}/confirm-narration` | `PROGRAM_BUILDER` | `{billing_mode}` (must equal the resolved mode) | 202 | 404; 409 mode changed again | – |
| `POST /api/admin/voices/library/add` | `ADMIN_ONLY` | as user add | platform-held view | as above | 10 per h per user |
| `POST /api/admin/voices/{id}/publish`, `DELETE …/publish` | `ADMIN_ONLY` | – | view | 422 not `premade`/`library`/`generated` or not platform-held | – |

The voice-profile routes that are `STUDIO` today move to `SIGNED_IN` with an owner check, except Platform_Account cloning, which stays limited to Authors and Admins in the handler (Req 25.1–25.3). `tests/access/route_policies.snapshot.json` is regenerated and reviewed; the diff must contain exactly these rows.

### Frontend

- **API client** `frontend/src/api/elevenlabs.ts`: typed calls for the routes above; the key is a function argument only, never stored; no request URL carries it. `frontend/src/api/voice.ts` gains the link fields and enrollment config.
- **ElevenLabs settings section** `frontend/src/pages/settings/ElevenLabsSection.tsx`: explanation (API key only), key field (`type="password"`, `autocomplete="off"`, `spellcheck={false}`, `autoCapitalize="off"`, visible label, `aria-describedby` errors), the 20-character notice and its checkbox that sets `tts_probe_ack`, Connect / Replace key / Check again / Disconnect, permission list with ElevenLabs permission names, quota with local and UTC dates and read time, status banner, external links from config with "(opens in a new tab)" in the accessible name, and the statement that plans, credits and premium voices are bought on ElevenLabs. The field state is cleared in a `finally` after each submit (Req 4.1, 6.5, 6.6, 10.1–10.4, 31.2, 31.3, 31.7). The account-change prompt and the disconnect confirmation are modal dialogs that trap focus, close on Escape and return focus to the trigger (Req 7.4, 8.4, 31.6).
- **Voice_Picker** `frontend/src/components/voice/VoicePicker.tsx`: groups by Voice_Source, shows holding account, availability reason (unavailable rows are not selectable), default selection, and is used by the new-course form, `newCourseForm.ts`, the Program_Builder form and the course voice change (Req 11).
- **Voice_Library view** `frontend/src/components/voice/VoiceLibrary.tsx`: search box and filter selects, paged list (20 per page), "Add to my ElevenLabs voices" or a "Connect ElevenLabs" link, live-region announcements, keyboard operable (Req 12, 13, 31.5).
- **Preview button** `frontend/src/components/voice/PreviewButton.tsx`: `<button aria-pressed>` named "Play preview of {name}", plays only on click from the proxy URL, shows "preview not available" on error (Req 12.6, 12.7, 31.4). All ElevenLabs strings render as React text (Req 30.5).
- **Status banner** `frontend/src/components/voice/ElevenLabsStatusBanner.tsx` on settings, Voice_Picker and run pages (Req 9.3).
- **Enrollment changes**: `prompts.ts` exports `DEFAULT_PROMPT_IDS` (8 ids covering `calm`, `phonetic`, `question`, `numbers`, `emphasis`, `energetic`, `technical`) and `EXTRA_PROMPT_IDS` (4 unused ids). `VoiceEnrollmentMicrophone.tsx` drops `INSTANT_CLONE_TARGET_SECONDS`, reads `target_seconds` from the config endpoint, shows "m:ss of 1:00", keeps `PRE_ROLL_MS`, capture settings, 30 s auto-stop and per-prompt estimate, and after a 422 "too short" keeps the takes and offers the extra prompts (Req 17.2–17.4, 17.8).

## Data Models

PII columns use `info=_pii(CATEGORY)` with categories from `ddi_ai/security/egress.py`. Two categories are added there: `PROVIDER_CREDENTIALS` and `VOICE_SOURCE_RECORDS`.

### Table `elevenlabs_connections`

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `user_id` | UUID FK `users.id` ON DELETE CASCADE, **unique** | one row per user (Req 4.10) |
| `state` | String(16) CHECK in (`connected`, `disconnected`) | |
| `status` | String(16) NULL CHECK in (`active`, `restricted`, `invalid`) | NULL when disconnected |
| `key_ct` | LargeBinary NULL, `_pii(PROVIDER_CREDENTIALS)` | Envelope category `provider_credentials`, AAD `elevenlabs_connections.key_ct.<user_id>` |
| `key_last4` | String(4) NULL, `_pii(PROVIDER_CREDENTIALS)` | source of the Masked_Key; NULL when disconnected |
| `key_version` | Integer, default 0 | +1 on connect, rotate, disconnect |
| `account_epoch` | Integer, default 0 | +1 on a confirmed account change |
| `account_fingerprint` | String(64) NULL | HMAC hex; NULL without User read |
| `permissions` | JSONB | `{"voices_read","voices_write","text_to_speech","user_read"}` each `granted`/`missing`/`not_checked` |
| `quota_character_count`, `quota_character_limit` | BigInteger NULL | |
| `quota_resets_at`, `quota_read_at` | timestamptz NULL | |
| `last_error_code` | String(32) NULL | an `ErrorClass` |
| `connected_at`, `last_validated_at`, `last_rotated_at`, `disconnected_at`, `purge_after` | timestamptz NULL | |
| `created_at`, `updated_at` | timestamptz, not null | |

Constraints: `CHECK (state = 'connected') = (key_ct IS NOT NULL)`, `CHECK (state = 'connected') = (status IS NOT NULL)`, `CHECK (key_ct IS NULL) = (key_last4 IS NULL)`. Index: `ix_elevenlabs_connections_purge_after` (partial, `state = 'disconnected'`). No first name, email or billing field exists (Req 29.7).

### Table `narration_voices` (Narration_Voice and Voice_Source_Record)

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | also the Voice_Source_Record id |
| `owner_id` | UUID FK `users.id` ON DELETE CASCADE | |
| `created_by` | UUID FK `users.id` ON DELETE SET NULL | |
| `elevenlabs_voice_id` | String(64) | |
| `name` | String(100), `_pii(VOICE_SOURCE_RECORDS)` | |
| `holding` | String(8) CHECK in (`platform`, `user`) | |
| `account_epoch` | Integer NULL | required when `holding = user` |
| `account_fingerprint` | String(64) NULL | |
| `voice_source` | String(16) CHECK in (`premade`, `library`, `generated`, `luim_clone`, `linked_clone`) | |
| `category` | String(32) NULL | ElevenLabs `category` as returned |
| `voice_profile_id` | UUID FK `voice_profiles.id` ON DELETE SET NULL, NULL | the Consent_Record reference (consent lives on the profile) |
| `library_public_owner_id`, `library_original_voice_id` | String(128) / String(64) NULL | required when `voice_source = library` |
| `source_fields` | JSONB, default `{}` | allowlisted fields only, stored as received |
| `availability` | String(12) CHECK in (`available`, `unavailable`, `disabled`) | |
| `unavailable_reason` | String(120) NULL | |
| `published_at` | timestamptz NULL | Admin-published platform voice |
| `course_refs` | ARRAY(String(120)), default `{}` | course slugs whose narration references this record |
| `created_at`, `updated_at`, `deleted_at` | timestamptz | `deleted_at` soft delete |

Constraints:
- `CHECK (voice_source NOT IN ('luim_clone','linked_clone') OR voice_profile_id IS NOT NULL OR availability = 'disabled')`: a usable Clone_Source always has its consent reference; the profile deletion path disables the row before the FK sets NULL (Req 28.3).
- `CHECK (holding = 'platform') OR account_epoch IS NOT NULL`.
- `CHECK (voice_source <> 'library') OR (library_public_owner_id IS NOT NULL AND library_original_voice_id IS NOT NULL)`.
- `CHECK (published_at IS NULL) OR (holding = 'platform' AND voice_source IN ('premade','library','generated'))` (Req 25.7).

Indexes:
- `uq_narration_voices_owner_voice` unique (`owner_id`, `holding`, `elevenlabs_voice_id`) WHERE `deleted_at IS NULL` (no duplicate selection).
- `uq_narration_voices_library` unique (`owner_id`, `holding`, `library_public_owner_id`, `library_original_voice_id`) WHERE `voice_source = 'library' AND deleted_at IS NULL` (Req 13.6).
- `ix_narration_voices_profile` (`voice_profile_id`) for revocation.
- `ix_narration_voices_published` (`published_at`) WHERE `published_at IS NOT NULL`.

`SOURCE_FIELD_ALLOWLIST` for `library` rows (Req 18.2, 18.3): `public_owner_id`, `voice_id` (original), `category`, `free_users_allowed`, `live_moderation_enabled`, `notice_period`, `featured`, `date_unix`. Rate and price fields (`rate`, `fiat_rate`) and social user names (`instagram_username`, `twitter_username`, `youtube_username`, `tiktok_username`) are dropped by the parser and never stored or shown, so no price and no owner personal data reach LUIM (Req 18.3, 32.4).

### Column `users.default_narration_voice_id`

UUID NULL, FK `narration_voices.id` ON DELETE SET NULL (Req 11.4).

### Migration `20270201_0013_elevenlabs_connections.py`

`revision = "0013"`, `down_revision = "0012"`.

Upgrade:
1. Create both tables, constraints and indexes; add `users.default_narration_voice_id`.
2. Classify existing profiles with one `INSERT … SELECT … WHERE NOT EXISTS (same owner, holding, voice id)`: every `voice_profiles` row with `provider = 'elevenlabs'`, a non-empty `provider_voice_id` not starting with `fake-`, becomes a `narration_voices` row with `holding = 'platform'`, `voice_source` per decision D5, `availability` = `available` for `active` profiles and `disabled` for `revoked`, `voice_profile_id` set, `created_by = owner_id`. Every other profile stays as it is and is a Legacy_Voice_Profile by `is_legacy_profile` (Req 28.4).
3. No `voice_profiles` row, consent JSON, enrollment sample or narration file is updated or deleted. A second run inserts nothing (Req 28.5).

The `provider_credentials` data key is created by the existing data-key bootstrap on first use (`Envelope.create_data_key`, stored in `encryption_keys`), the same way as other categories (Req 28.2).

Downgrade: drop `users.default_narration_voice_id`, `narration_voices`, `elevenlabs_connections`, and the `encryption_keys` row of category `provider_credentials`. Nothing else is touched (Req 28.5).

### PII_Inventory entries (`docs/privacy/pii_inventory.yaml`)

| Entry | Data | Recipient | Encryption | Access | Retention |
|---|---|---|---|---|---|
| `elevenlabs_connections.key_ct` | User_Key | ElevenLabs (user's own account, `xi-api-key` header) | Envelope `provider_credentials` | backend process only; no role can read | until disconnect, rotation or account deletion |
| `elevenlabs_connections.key_last4` | last 4 key characters | none | database encryption at rest | owner (as Masked_Key) | until disconnect |
| `elevenlabs_connections` metadata | status, permissions, quota, fingerprint, times | none | at rest | owner; Admin sees connected + status only | Audit_Log retention after disconnect (`purge_after`) |
| `narration_voices` | voice name, ElevenLabs ids, source fields, provenance | ElevenLabs (voice ids in requests) | at rest | owner; Admins for published platform voices | while referenced by narration, then Retention_Policy (Req 18.6) |
| voice recordings (existing entry, amended) | enrollment audio | ElevenLabs: the user's own account when an `active` connection exists, else the Platform_Account | existing `voice` category | existing | existing |

`scripts/check_pii_inventory.py` fails until both new tables are listed (Req 29.5, 29.6).

### Privacy export and deletion

- **Export** adds `elevenlabs.json`: Connection_Metadata without `key_last4`, `key_ct` or the Masked_Key, plus every `narration_voices` row of the user including `source_fields` (Req 29.1).
- **Deletion** adds a step before `delete_rows`: for each `luim_clone` row with `holding = user`, call `delete_voice` with the User_Key; a missing or rejected key marks the step "not deletable by LUIM" and the confirmation says the voices remain in the user's ElevenLabs account. Then the connection row and the user's `narration_voices` rows are deleted. `library`, `premade`, `generated` and `linked_clone` voices are never deleted at ElevenLabs (Req 29.2–29.4).
- **Retention job** (existing Retention_Policy runner): deletes `elevenlabs_connections` rows with `purge_after < now()`, and soft-deleted `narration_voices` rows with an empty `course_refs` older than the retention period (Req 8.2, 18.6).

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system-essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

Redundant candidates from the prework were merged: masking (6.1, 33.1); redaction (6.2, 6.3, 33.2); routing (1.7, 5.7, 15.6, 19.2–19.6, 19.8, 19.9, 33.4); charging (20.1–20.4, 20.7–20.9, 33.5); enrollment minimum (17.7, 17.9, 17.11, 33.7); per-request guard (22.7, 23.2, 23.4–23.6, 24.7).

### Property 1: Masked_Key reveals only the last four characters

For any well-formed key string `k`, `mask_key(k)` equals `"••••" + k[-4:]`, and `mask_key(k)` contains no substring of `k` longer than 4 characters.

**Validates: Requirements 6.1, 33.1**

### Property 2: Log_Redactor removes every key fragment and is idempotent

For any well-formed User_Key that `remember_secret` has seen, and any log record, error message, header map or ElevenLabs error body that contains the key (whole, embedded in a longer token, under an `xi-api-key` header, or under a key-named field), the output of the Log_Redactor contains no substring of the key longer than 4 characters, and redacting the output again returns the same output.

**Validates: Requirements 6.2, 6.3, 26.4, 33.2**

### Property 3: Adapter scrubbing of ElevenLabs response text

For any response body and any pair of keys (User_Key, Platform_Key), `scrub(body, user_key, platform_key)` contains no substring longer than 4 characters of either key.

**Validates: Requirements 6.7**

### Property 4: Credential_Vault round trip and row binding

For any User_Key and any two distinct user ids `u` and `v`, decrypting the encryption of the key under category `provider_credentials` with AAD `key_aad(u)` returns the original key, and decrypting the same ciphertext with `key_aad(v)` or under another category raises `DecryptionError`.

**Validates: Requirements 28.1, 28.2, 33.3**

### Property 5: Key format check gates every ElevenLabs call

For any submitted string, `is_well_formed` returns true exactly when the trimmed string has 16 to 256 characters from `[A-Za-z0-9_-]`; and for any string where it returns false, the connect route answers 422, the mock transport records zero requests and no connection row changes.

**Validates: Requirements 4.2, 4.3**

### Property 6: Connection store state machine

For any sequence of connect, rotate (same or different account, confirmed or not), check-again and disconnect operations by any set of users, with validation outcomes drawn from accepted, `invalid_key`, all-403 and unreachable, each user has at most one `elevenlabs_connections` row, and every operation whose validation fails leaves the stored row (ciphertext, Masked_Key, status, permissions, epoch) exactly as before.

**Validates: Requirements 4.6, 4.7, 4.8, 4.10, 7.1, 7.2**

### Property 7: Permission results determine Connection_Status

For any outcome of the three validation requests (each granted, `missing_permission`), the stored permissions equal the reference mapping with Voices write `not_checked`, and the status is `restricted` exactly when Voices read or Text to Speech is `missing`; a missing User read alone leaves the status `active`.

**Validates: Requirements 5.4, 5.5, 5.6, 5.8**

### Property 8: Narration_Router matches the reference decision table

For any combination of Run_Owner, Connection_Status (`active`, `restricted`, `invalid`, none), voice holding account and voice owner, Voice_Source, metered flag, Platform_Key presence and test-profile flag, `decide` returns the same result as an independently written reference table; it never returns `key_kind = user` with a user-held voice whose owner differs from the Run_Owner, never returns `key_kind = user` unless the status is `active`, and returns `transport = fake` whenever the test-profile flag is set.

**Validates: Requirements 1.7, 5.7, 15.6, 19.2, 19.3, 19.4, 19.5, 19.6, 19.8, 19.9, 33.4**

### Property 9: Credit charging rule

For any run with any sequence of LLM steps and narrated lessons (character counts, price per 1,000 characters), the Credits debited for narration and the amount added to the monthly caps for narration equal 0 under `user_elevenlabs` and equal the existing metered amount (`chars × price / 1000` per lesson through `before_step`/`record`) under `platform_credits`, the `credit_cap` check runs only under the two platform modes, and the LLM charges are identical across all three modes.

**Validates: Requirements 20.1, 20.2, 20.3, 20.4, 20.7, 20.8, 20.9, 33.5**

### Property 10: Error classifier is total and honours `quota_exceeded`

For any HTTP status (including none for a transport error), any `detail.status` value and any body shape (JSON object, JSON list, string `detail`, non-JSON, empty, truncated), `classify` returns exactly one of the seven classes, and every response whose `detail.status` is `quota_exceeded` is classified `quota_exceeded`.

**Validates: Requirements 22.1, 33.6**

### Property 11: Preview_Proxy fetches only allowlisted HTTPS hosts

For any URL and redirect chain of up to 5 hops (varying scheme, host case, port, userinfo, IP literals, punycode, path prefix and `Location` values), the Preview_Proxy sends a request to a hop only if that hop and every earlier hop pass `host_allowed` with scheme `https`, and it returns audio only when the final response has an allowed content type and at most `max_bytes` bytes; for any token not signed for the requesting user or expired, no outbound request is made.

**Validates: Requirements 12.5, 12.6, 30.4**

### Property 12: Enrollment minimum is a monotonic threshold

For any measured Clean_Speech duration `s ≥ 0` and target `t` in 30–600 s, `enrollment_accepted(s, t)` is true exactly when `s ≥ t`, a rejection reports `missing_seconds = t − s`, the microphone and upload paths give the same answer, and for any `d ≥ 0`, `enrollment_accepted(s, t)` implies `enrollment_accepted(s + d, t)`.

**Validates: Requirements 17.7, 17.9, 17.11, 33.7**

### Property 13: Enrollment progress format

For any number of recorded seconds from 0 to 3,600 and any target from 30 to 600, the Enrollment_UI progress text has the form `m:ss of m:ss`, and parsing both parts returns the floored recorded seconds and the target.

**Validates: Requirements 17.3**

### Property 14: Narration voice uniqueness and idempotent library add

For any sequence of library adds, selections and deletions by one user, at most one non-deleted `narration_voices` row exists per (`owner_id`, `holding`, `elevenlabs_voice_id`) and per (`owner_id`, `holding`, `library_public_owner_id`, `library_original_voice_id`), and adding a Shared_Voice already held returns the existing row with zero ElevenLabs requests.

**Validates: Requirements 13.6**

### Property 15: Account voice classification

For any account voice (`category` in the documented values or unknown, `is_owner` true/false/missing, `original_voice_id` missing/equal/different), `classify_account_voice` equals the reference table of the design, and a voice with `is_owner` false or a different `original_voice_id` is never classified as a clone.

**Validates: Requirements 14.1**

### Property 16: Link decision

For any looked-up voice and request flags (`is_own_voice`, `save_as`), `link_decision` returns `Refuse` when `is_own_voice` is false, `Offer("library")` for a voice with `is_owner` false or a different `original_voice_id`, `Offer(category)` for `premade` or `generated`, and `Link` only for an owned, non-copied `cloned` or `professional` voice.

**Validates: Requirements 15.3, 15.5, 15.7**

### Property 17: Legacy_Voice_Profile classification and migration

For any voice profile row (provider value, voice id empty, `fake-` prefixed or real, status), the migration creates a `narration_voices` row exactly when `is_legacy_profile` is false, and running the migration's classification a second time inserts nothing.

**Validates: Requirements 2.4, 28.4, 28.5**

### Property 18: Source-field allowlist

For any shared-voice, voice, user or subscription response body with arbitrary extra fields, the parsed and stored data contain only the allowlisted keys of the design, with values equal to the received ones, and contain no `first_name`, email, social user name, rate or billing field.

**Validates: Requirements 18.2, 18.3, 29.7**

### Property 19: Narration fingerprint tracks voice and account

For any lesson document and narration settings, changing only the ElevenLabs voice id or only the holding account kind changes `narration_fingerprint`, and keeping both unchanged keeps it unchanged.

**Validates: Requirements 18.5**

### Property 20: Per-request guard stops at once and never switches

For any narration of `n` lessons with `m` chunks each, and any point at which a disconnect, a same-account rotation, a different-account rotation or a consent revocation commits, every synthesis request after the commit carries the current key (same-account rotation) or no request is sent (the other three), apart from one request already in flight; and every request of the run uses the routed key kind and Narration_Voice, with no other voice, key or provider.

**Validates: Requirements 22.7, 23.2, 23.4, 23.5, 23.6, 24.7**

### Property 21: Quota pre-check

For any characters to synthesise and any ElevenLabs_Quota (readable or not), narration under `user_elevenlabs` stops before the first synthesis request exactly when the quota is readable and the characters exceed `character_limit − character_count`, and starts otherwise.

**Validates: Requirements 21.2, 21.3, 21.4**

### Property 22: Isolation of another user's objects

For any two users and any connection, Narration_Voice or Voice_Source_Record of the first, every route of this feature called by the second with that object's id answers 404 with a body identical to the answer for a random unknown id.

**Validates: Requirements 25.4**

### Property 23: Failed validation responses carry no ElevenLabs data

For any ElevenLabs validation response body (including account data, quota, voice lists and key echoes) that leads to a refusal, the API response body equals one of the fixed bodies of Requirements 4.3, 4.6, 4.7, 4.8 or 4.9.

**Validates: Requirements 27.4**

### Property 24: Path parameters are encoded

For any voice id or public owner id (including `/`, `?`, `#`, `%`, `..` and non-ASCII), the adapter's request URL has the configured base URL host and scheme `https`, and each path segment decodes to the original value without introducing extra segments.

**Validates: Requirements 13.3, 30.3**

### Property 25: Account deletion deletes only LUIM clones in the user's account

For any set of a user's Narration_Voices (all Voice_Sources and holding kinds), the deletion step sends a delete request for exactly the `luim_clone` voices with `holding = user`.

**Validates: Requirements 29.2, 29.4**

### Property 26: Provider configuration validation

For any values of `voice.engine_provider`, `voice.default_provider` and `voice.stock_voice.provider` outside the Test_Profile, configuration loading fails exactly when at least one is not `elevenlabs`, the error names exactly the failing settings and the permitted value, and the error text contains none of the generated secret values.

**Validates: Requirements 1.3, 32.2**

## Error Handling

### ElevenLabs error classifier

`errors.classify` checks rows top to bottom; the first match wins. `detail.status` is read from `detail.status` when `detail` is an object, else none.

| HTTP status | `detail.status` | Class | User message | Connection_Status effect (User_Key) |
|---|---|---|---|---|
| none (timeout, DNS, TLS, connection reset) | – | `unavailable` | "ElevenLabs could not be reached" | none |
| any | `quota_exceeded` | `quota_exceeded` | "ElevenLabs quota exceeded" + account kind, reset date, plans link | none |
| any | `invalid_api_key` | `invalid_key` | "ElevenLabs did not accept this API key" | `invalid`, `last_error_code` set |
| any | `voice_not_found` | `voice_not_found` | "This voice is no longer available at ElevenLabs; choose another voice" | none; Narration_Voice `unavailable` |
| 401 | in `missing_permissions` set (A5) | `missing_permission` | "The key lacks the ElevenLabs permission {name}; add it in ElevenLabs" | `restricted`, permission `missing` |
| 401 | other or none | `invalid_key` | as `invalid_key` | `invalid` |
| 403 | any | `missing_permission` | "The key lacks permission or its IP allowlist excludes LUIM" | `restricted` |
| 404 | any | `voice_not_found` | as `voice_not_found` | none |
| 429 | any | `rate_limited` | "ElevenLabs is busy; retrying" (retried) | none |
| 500–599 | any | `unavailable` | "ElevenLabs could not be reached" (retried) | none |
| 400, 409, 413, 422, other 4xx | any | `request_rejected` | "ElevenLabs refused the request: {scrubbed detail.message ≤ 200 chars}" | none |
| anything else | – | `request_rejected` | as above | none |

Platform_Key failures show users who are not Admins "the LUIM voice service is unavailable"; Admins see the class and `detail.status`, and an Admin alert is raised for `invalid_key` and `missing_permission` on the Platform_Key (Req 22.8). Validation requests map classes to the connect responses of Req 4.6–4.8 as described in `connector.py`.

### Narration stop causes

| Cause code | When | Fix shown |
|---|---|---|
| `no_platform_key` | platform route without `ELEVENLABS_API_KEY` (Admins) / "the LUIM voice service is unavailable" (others) | "Set ELEVENLABS_API_KEY and resume" (Admins); "Connect your ElevenLabs account" (others) |
| `no_default_voice` | no voice named, no user default, empty `voice.stock_voice.voice_id` | "Choose a voice in the Voice_Picker" |
| `connection_not_active` | user-held voice, status `restricted`/`invalid`/none | "Replace the key" / "Add the missing permission" / "Connect ElevenLabs" |
| `foreign_voice` | user-held voice of another user | "Choose one of your own voices" |
| `legacy_voice_profile` | profile made with an In_App_Voice_Provider | "Record again or link an ElevenLabs voice" |
| `voice_unavailable` / `voice_not_found` | row unavailable or lookup 404 | "Choose another voice" |
| `consent_not_in_force` / `voice_consent_revoked` | consent revoked, expired, not covering the course | "Renew consent or choose another voice" |
| `quota_insufficient` / `quota_exceeded` | Req 21.3 / 22.2 | "Wait for the reset on {date} or upgrade on ElevenLabs" + plans link |
| `elevenlabs_disconnected` / `elevenlabs_account_changed` | Req 23.2 / 23.5 | "Reconnect, or resume to narrate with the platform voice and Credits" |
| `billing_mode_changed` | Req 23.7 | "Review the new estimate and confirm" |
| `price_not_configured` | Req 20.6, refused at start | "Set voice.elevenlabs.usd_per_1k_chars" (Admins) |

Every stop is logged with the cause code only (no key, no ElevenLabs body), sets the run to a resumable state and leaves files untouched.

### Other failures

- **Vault key missing:** 503 `credential_storage_unavailable`; narration with a user-held voice stops with `connection_not_active` and the Admin alert of the vault.
- **Audit write failure:** connect and rotate are rolled back (Req 26.5); disconnect commits and retries the audit write (Req 26.6).
- **Redis unavailable for rate limits:** the existing limiter fails closed for validation routes (503) so that key testing cannot bypass the limit; library and preview routes fall back to the per-process limiter.
- **Preview failures:** all map to 404 `preview_not_available`; the outbound error is logged with the host only.
- **Library failures:** 503 `voice_library_unavailable` with `retry: true`; stored voices in the Voice_Picker still render.

## Testing Strategy

### Libraries and configuration

- Backend: pytest with **Hypothesis**, each property test `@settings(max_examples=100)` or more. Frontend: Vitest with **fast-check**, `numRuns: 100` or more. Property-based testing is not implemented from scratch.
- Each correctness property is implemented by a single property-based test, tagged with a comment in the form `# Feature: elevenlabs-voice-connect, Property N: <property title>` (TypeScript: `// Feature: …`).
- ElevenLabs is reached only through `httpx.MockTransport` in tests. `tests/conftest.py` installs a transport guard that fails any test making a real request to an ElevenLabs host (Req 33.12).

### Property tests

| Property | Test file | Generators |
|---|---|---|
| 1, 5 | `tests/elevenlabs/test_key_format_property.py` | text over the key alphabet and arbitrary Unicode, lengths 0–300 |
| 2 | `tests/security/test_redactor_elevenlabs_property.py` | keys, surrounding text, header maps, JSON bodies with key-named fields |
| 3, 24 | `tests/elevenlabs/test_adapter_scrub_property.py` | bodies with key fragments; ids with reserved characters |
| 4 | `tests/elevenlabs/test_vault_property.py` | keys, UUID pairs |
| 6, 14 | `tests/elevenlabs/test_connection_state_property.py` | Hypothesis `RuleBasedStateMachine` over connect/rotate/disconnect/add/select with SQLite and a scripted mock transport |
| 7 | `tests/elevenlabs/test_permissions_property.py` | outcome triples |
| 8 | `tests/elevenlabs/test_router_property.py` | all `RouteInput` fields; reference table written separately in the test |
| 9 | `tests/elevenlabs/test_charging_property.py` | step sequences, character counts, prices; fake `BillingMeter` records calls |
| 10 | `tests/elevenlabs/test_classifier_property.py` | statuses 100–599 and none, `detail.status` from known values and random text, body shapes |
| 11 | `tests/elevenlabs/test_preview_property.py` | URLs, redirect chains, content types, sizes, tokens |
| 12 | `tests/voice/test_enrollment_minimum_property.py` | durations, targets |
| 13 | `frontend/src/components/enrollmentProgress.test.ts` | fast-check seconds and targets |
| 15, 16 | `tests/elevenlabs/test_voice_classification_property.py` | voice info fields, link flags |
| 17 | `tests/migrations/test_0013_classification_property.py` | profile rows (pure classification function shared with the migration SQL test) |
| 18 | `tests/elevenlabs/test_parser_allowlist_property.py` | recorded fixtures plus generated extra fields |
| 19 | `tests/agents/test_fingerprint_voice_property.py` | lesson documents, voice ids, holding kinds |
| 20 | `tests/elevenlabs/test_guard_property.py` | lesson/chunk counts, commit positions, event kinds; mock transport records keys |
| 21 | `tests/elevenlabs/test_quota_precheck_property.py` | characters, quotas, unreadable quota |
| 22 | `tests/access/test_elevenlabs_isolation_property.py` | user pairs, object kinds, ids |
| 23 | `tests/elevenlabs/test_validation_response_property.py` | ElevenLabs bodies with account data |
| 25 | `tests/privacy/test_elevenlabs_deletion_property.py` | voice sets |
| 26 | `tests/config/test_provider_validation_property.py` | provider values, secrets |

### Contract tests with recorded fixtures

`tests/fixtures/elevenlabs/` holds JSON bodies recorded from an ElevenLabs test account, with ids replaced by stable fake ids and every personal field replaced by a placeholder before commit: `voices_list.json`, `voice_premade.json`, `voice_cloned.json`, `voice_library_copy.json`, `voice_generated.json`, `shared_voices_page.json`, `add_shared_voice.json`, `subscription_ok.json`, `user.json`, and error bodies `invalid_api_key.json`, `quota_exceeded.json`, `voice_not_found.json`, `missing_permission_403.json`, `ip_allowlist_403.json`, `add_voice_*.json`. `tests/elevenlabs/test_adapter_contract.py` parses each fixture with the adapter parsers and asserts the typed results, the allowlist, and that each recorded `preview_url` passes `host_allowed`. `fixtures/README.md` records the date, the API reference page and the recording method. Assumptions A3, A4, A5 and A9 are confirmed when these fixtures are recorded; until then the fixtures are marked `synthetic: true` and a CI warning lists them.

### Integration tests (mock transport)

`tests/integration/test_elevenlabs_flows.py` covers Req 33.8: connect; rotate to the same account and to a different account (prompt, confirm); disconnect; missing permissions; invalid and expired keys; IP-allowlist 403; quota exceeded; voice not found; a Shared_Voice no longer shared; ElevenLabs 5xx and timeouts; disconnect while a run is queued and while a run is narrating; consent revocation while narrating; billing-mode change requiring confirmation. Each test also asserts the Audit_Log entries of Req 26.

### Example and unit tests

- Provider removal: registry names, config refusal, deprecation warnings, no Piper/XTTS/Fake outside the Test_Profile, dev profile stop (Req 1, 33.11).
- `VoiceHandler`: every stop cause of the table above, resume from narration, plan-only skip (Req 3).
- Legacy: Legacy_Narration files byte-identical after the migration and a non-narrating QA run; legacy profile refusals (Req 2, 33.11).
- Enrollment endpoints: clean-speech measurement, raw fallback warning, 422 body, upload path, config endpoint (Req 17).
- Access: Learner 403 for Platform_Account cloning, CSRF rejection for every state-changing route, `Cache-Control: no-store`, Admin_Console fields (Req 25, 30, 33.10).
- Leak check: a test run with a sentinel User_Key scans API responses, run state, captured logs, Audit_Log rows and the export for any 5-character window of the key (Req 33.9).
- Migration: upgrade on a copy of the 0012 schema with fixture rows, second upgrade no-op, downgrade drops only the new objects (Req 28.5).
- PII inventory: `scripts/check_pii_inventory.py` passes with the new columns (Req 28.7, 29.5).
- Text scan: no price or plan name in `docs/VOICE_ENROLLMENT.md`, `config/base.yaml` comments and UI strings (Req 32.4).

### Frontend tests

- Vitest + Testing Library: key field attributes and clearing on success and failure; the API client never writes to `localStorage`, `sessionStorage`, IndexedDB or cookies (spies on all four); Voice_Picker grouping and unavailable rows; preview button name and `aria-pressed`; extra prompts after a 422 (Req 6.5, 6.6, 11, 12.7, 17.8, 31.4).
- Playwright + **axe-core** on the ElevenLabs settings section (connected, restricted, invalid, disconnected), Voice_Picker, Voice_Library with filters and Enrollment_UI: zero WCAG 2.1 A/AA violations, keyboard-only walkthroughs, focus return after the modal dialogs, live-region announcements, external link names (Req 31). The suite runs against the mock backend, so no ElevenLabs request is made.

### Route policy snapshot and CI

- `tests/access/route_policies.snapshot.json` is regenerated and reviewed; the test fails if a route of this feature is missing or has a different policy, CSRF flag or rate limit than the API table.
- The CI secret scan gains the ElevenLabs key rule (decision A8) and the transport guard runs in every backend job (Req 30.7, 33.12).
