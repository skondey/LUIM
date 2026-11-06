# Voice enrollment

DDI-Ai narrates lessons in a cloned lecturer voice only with that speaker's consent. The rules are enforced in the API and again in the provider layer.

## 1. Consent

`POST /api/voice/consent` stores a signed consent record (server-side `signed_at`) and the signature image. A consent belongs to the speaker (the user id). Users can enroll only with their own consent; admins may use any consent, and the resulting profile belongs to the consent's speaker. A consent must be signed, in force and not already linked to another profile.

## 2. Recording the samples

Two ways, both need a valid `consent_id`:

- **Microphone** (`POST /api/voice/enroll/microphone`): the browser records the prompted phrases and uploads them as 16-bit PCM WAV. File count and size are capped. When the optional preprocessing dependencies (`requirements-voice.txt`) are installed, audio is cleaned and scored; otherwise the raw audio is stored with a warning and `quality_score` is `null`.
- **Upload** (`POST /api/voice/enroll/upload`): one existing recording (WAV/MP3/M4A/FLAC/OGG/MP4, format checked by magic bytes, capped at `voice.enrollment.max_total_mb`). It is cut into scored 5-15 s clips. Review them (`GET .../clips`, `GET .../clips/{clip_id}/audio`), then approve a selection (`POST .../approve`). Clips flagged as a possible other speaker need `include_flagged: true`. The original file is never stored and all clips are deleted after approval.

## 3. Activating the voice

Enrollment with a new consent leaves the profile `pending_verification`, with its samples stored and no voice cloned. A voice goes active, and is cloned, only after one of two checks: the speaker's own self-attestation or live verification. The provider layer refuses to clone without one of them. Consent must still be signed, in force, not revoked and not expired in every mode.

### Self-attestation (default)

`voice.verification.mode: attestation` (the default, `config/base.yaml`) lets a speaker enrolling **their own** voice activate it without the live voice match. They tick an unticked-by-default checkbox reading "This is my own voice and I have the right to clone it.":

- `POST /api/voice/profiles/{profile_id}/attest` with `{"confirm": true}` returns `{status: "active", provider_voice_id, attested_at}`. It clones from the stored enrollment samples. This is what the Verify Voice page's "Activate my voice" card calls.
- Or in one step at enrollment: `attest_own_voice: true` in the upload approve body (`POST /api/voice/uploads/{id}/approve`), or as the `attest_own_voice=true` form field on `POST /api/voice/enroll/microphone`. The profile then comes back `active`.

Rules: the caller must be the profile owner and the consent's speaker. An admin acting for someone else gets 403 (`enrolling another person's voice requires live verification`). `confirm` must be true (422). In `live` mode, attestation returns 409 (`attestation disabled; use live verification`). An already active profile also returns 409. A revoked or expired consent returns 403, and nothing is cloned. Clone failures return 502/503 and the profile stays pending.

The consent records `attestation = {text, attested_by, attested_at}` (UTC), both in the profile and in the consent file. The consent file also appends an audit entry with the user id, profile id, consent id, text and timestamp, and the API logs an `AUDIT voice self-attestation accepted` line. An attestation counts only when `attested_by` is the consent's `speaker_id`. `GET /api/voices/{id}` shows `verification_mode`, `consent.attestation.attested_at`, and `consent.status: "verified"` once the speaker has attested.

Trade-off: attestation is weaker than the live check. It trusts that the logged-in account belongs to the speaker. Set `mode: live` to require the live phrase for every voice. The account holder is responsible for complying with the voice provider's voice-cloning terms (for example, ElevenLabs requires that you have the rights and consent to clone the voice).

### Linking a voice you cloned on ElevenLabs

If you already cloned your own voice in your own ElevenLabs account (Instant or Professional Voice Clone), you can attach it to your voice profile instead of cloning again. Put `ELEVENLABS_API_KEY=<key of that account>` in `.env` and restart the API.

- **Web**: on the voice profile page, use "Link an existing ElevenLabs voice". Paste the voice id (ElevenLabs > Voices > My Voices), tick the attestation checkbox and press "Link voice".
- **API**: `POST /api/voice/profiles/{profile_id}/link-provider-voice` with `{"provider": "elevenlabs", "provider_voice_id": "<id>", "attest_own_voice": true}`.
- **CLI** (same checks, no HTTP): `ddi voice link --profile NAME@VERSION --elevenlabs-voice-id <id> --i-attest-own-voice`. The command acts as the profile's owner, so it needs shell and database access.

Rules, checked before anything changes:

- Same caller rules as `/attest`: you must own the profile and be the consent's speaker. An admin linking for someone else gets 403. `live` mode returns 409.
- The profile's consent must be signed, in force, not revoked and cover narration (403).
- `attest_own_voice` must be true (422). The attestation is recorded exactly as `/attest` records it, with a consent audit entry and an `AUDIT voice provider voice linked` log line.
- DDI-Ai asks ElevenLabs about the voice with `ELEVENLABS_API_KEY`, even when `voice.engine_provider` is `fake`. Only `cloned` and `professional` voices owned by that account are accepted. Premade, generated, Voice Library and unknown voices return 422. A missing key returns 503.
- A voice already linked to another profile returns 409, as does a profile that already has a real provider voice. A `fake-` voice from an earlier dev enrolment is replaced.

The profile becomes `active` with provider `elevenlabs` and keeps its name and version. Narration in that profile always goes through ElevenLabs, even under the `dev` profile, so `voice.elevenlabs.credit_cap` and ElevenLabs billing apply. Profiles that are still fake-backed are still refused for narration outside tests. Deleting the profile also deletes the voice at ElevenLabs when the API runs with `engine_provider: elevenlabs`. Otherwise you get a warning and delete it at ElevenLabs yourself.

### Live verification

Req 11.2: the speaker reads a random phrase live. This is the only path in `live` mode and the only path for a voice enrolled on behalf of another speaker. In `attestation` mode it stays available ("Verify with a live phrase instead").

Verification needs `faster-whisper` (ASR) and `resemblyzer` (speaker similarity) from `requirements-voice.txt`. Without them both endpoints return 503 (`verification requires requirements-voice.txt (faster-whisper, resemblyzer)`). Neither check is ever skipped. Both endpoints need an `admin` or `lecturer` token and only work for the profile owner or an admin (403 otherwise).

1. **Get a phrase**: `POST /api/voice/profiles/{profile_id}/verification/challenge` returns `{challenge_id, phrase, expires_at, max_attempts}`. The phrase is 8-10 common words from a fixed list plus a 4-digit number (digits 1-9). The server generates it with a CSPRNG and keeps it in `voice_verification_challenges` (migration 0004) with its SHA-256, the attempt count and the expiry. A profile can get at most 5 phrases per hour.
2. **Read it into the microphone**: the browser records and posts `multipart/form-data` with `challenge_id` and `audio` (WebM/Opus, Ogg/Opus or WAV, detected by magic bytes, at most 30 s and 8 MB) to `POST /api/voice/profiles/{profile_id}/verification`. WebM needs ffmpeg (`video.ffmpeg_path` or `PATH`).
3. **Checks** (both must pass):
   - ASR transcript vs phrase: normalized word error rate ≤ `voice.verification.max_wer` (0.25). The number counts as read correctly whether it is said as "four thousand eight hundred twenty seven", "forty eight twenty seven", "forty eight hundred twenty seven" or digit by digit.
   - Speaker similarity between the clip and the mean embedding of the profile's enrollment samples ≥ `voice.verification.min_similarity` (0.75, resemblyzer cosine similarity on the same 0-1 scale as `voice.quality.min_speaker_similarity`).
4. **Result**:
   - Pass: `{passed: true, status: "active", similarity, wer, attempts_remaining, provider_voice_id}`. The challenge is used up. The consent records `verification = {phrase, passed, similarity, verified_at}`, both in the profile and in the consent file. The voice is cloned once with the configured provider, through the same function enrollment uses, and the profile becomes `active`. The clip is kept at `voice/profiles/<id>/verification/<challenge_id>.wav` next to the enrollment samples.
   - Fail: `{passed: false, status: "pending_verification", reasons: [...], similarity, wer, attempts_remaining}`. The attempt counts and the clip is discarded.

Limits and errors: a challenge expires after `voice.verification.challenge_ttl_seconds` (300; 410 after that). It allows `voice.verification.max_attempts` attempts (3; 429 after that) and works once (409 when reused). Attempts are counted atomically before scoring, so parallel requests cannot exceed the limit. A bad upload (wrong format 415, too long or too short 422, too large 413) does not cost an attempt. If cloning fails after a pass (502/503), the challenge is still used up and the profile stays pending; request a new phrase.

Revocation purges the biometric data: `ddi_ai.storage.voice_stores.revoke_voice_profile` clears the embedding and provider voice id, deletes the enrollment samples and verification clips under `voice/profiles/<id>/`, and removes the profile's challenges. There is no HTTP revoke endpoint yet. Deleting the cloned voice at the provider is a separate step.

`GET /api/voices/{id}` shows the result: `consent.status` (`verified`, `pending_verification`, `expired`, `revoked`, `not_yet_valid`), `consent.verification` (`passed`, `similarity`, `verified_at`) and `verification_required`.

A run that names a profile (`--voice-profile`) whose consent is unusable skips narration (or fails with `voice.required: true`). It never falls back to the stock voice, because you asked for that voice explicitly.

## 3a. Narrating without a voice profile (stock voice)

When a run has no `--voice-profile`, lessons are narrated with a **stock voice**: one of the provider's premade voices. A stock voice is not anyone's cloned likeness, so it needs no consent record. Cloned voices still go through the consent checks above, unchanged.

Setup for ElevenLabs:

1. Put `ELEVENLABS_API_KEY` in `.env` (never in YAML). Without it narration is skipped with a message naming the variable.
2. Pick a voice in the ElevenLabs app under Voices -> Default voices and copy its voice id.
3. Set it in `config/base.yaml` (or a profile, or `DDI__VOICE__STOCK_VOICE__VOICE_ID=<id>`):

   ```yaml
   voice:
     stock_voice:
       enabled: true
       provider: elevenlabs
       voice_id: "<premade voice id>"   # empty: narration is skipped with a message
       label: "Narrator"                 # optional display name
       usd_per_1k_chars: null            # your rate; null records $0 with a warning
   ```

4. Use the real provider: the `dev` and `test` profiles set `voice.engine_provider: fake`, which narrates offline with a test tone. Set `engine_provider: elevenlabs` (or use the `prod` profile) for real speech.

Before narrating, DDI-Ai asks ElevenLabs for the voice's category and refuses anything that is not `premade` (cloned, generated or shared library voices need a voice profile with consent). Set `voice.stock_voice.enabled: false` to skip narration instead when no profile is given. `voice.required: true` means narration must happen; stock narration counts.

Narration is billed per character. Set `voice.stock_voice.usd_per_1k_chars` to your ElevenLabs rate so narration counts against the run's cost cap (it applies to all narration through that provider). Courses narrated with a stock voice pass the `voice_fidelity` gate without a reference comparison, and the package manifest records `narrator: {"kind": "stock", "provider": ..., "voice_id": ..., "synthetic": true}` with an AI-voice disclosure.

## 4. Providers

| Provider | Use | Needs |
|---|---|---|
| `fake` | Tests and offline runs; deterministic, no network | Nothing |
| `elevenlabs` | Hosted cloning and TTS | `ELEVENLABS_API_KEY` (paid) |
| `xtts` | Local Coqui XTTS | `pip install -r requirements-voice.txt`, see [voice_xtts.md](voice_xtts.md) |

Choose the provider in config (`voice` section, see `config/README.md`). Narration quality (WER and similarity) is checked per lesson and written to `courses/<slug>/narration/quality_report.json`; the QA Critic turns failures into review items.
