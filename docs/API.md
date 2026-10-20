# DDI-Ai Web API

Base URL in development: `http://127.0.0.1:8000` (`uvicorn ddi_ai.api.app:app --port 8000`). Interactive docs at `/docs`. Summarised from the docstrings in `ddi_ai/api/routers/*.py` and `ddi_ai/api/app.py`; those are the source of truth.

Auth: `Authorization: Bearer <access token>` unless noted. Roles: `admin`, `lecturer`, `student`.

## Meta (`ddi_ai/api/app.py`)

| Method | Path | Notes |
|---|---|---|
| GET | `/health` | Liveness |
| GET | `/ready` | Postgres, Redis, storage checks; 503 if any fail |
| GET | `/metrics` | Prometheus, only with `prometheus-client`; unauthenticated, block at the proxy |

Every response carries `X-Request-ID` and security headers. Global rate limit per IP (`DDI_RATE_LIMIT_PER_MINUTE`, default 100). Optional `X-API-Key` (`DDI_API_KEYS` holds sha256 digests; `DDI_API_KEY_REQUIRED=true` requires a key or Bearer token on `/api/*`).

## Auth (`routers/auth.py`)

| Method | Path | Notes |
|---|---|---|
| POST | `/api/auth/register` | Public self sign-up; every account is a `student` (Learner), a `role` key is ignored. The first Admin comes from `ddi-ai admin bootstrap` |
| POST | `/api/auth/login` | Email + password -> access (15 min) + refresh (7 days) tokens. Rate limited per IP, 429 with `Retry-After` |
| POST | `/api/auth/refresh` | Refresh token -> new token pair |
| GET | `/api/auth/me` | The caller |

## Courses (`routers/courses.py`)

| Method | Path | Notes |
|---|---|---|
| POST | `/api/courses/generate` | admin/lecturer. Body: `program`, `level`, `language`, `hours`, `mode` (`plan` = `plan-only`, `auto`, `review`), `voice_profile_id`, `cost_cap` (may only lower the per-run ceiling). Records a `queued` run, hands it to the launcher, returns 202 with `run_id` and `events_url` |
| GET | `/api/courses` | Courses planned so far (`courses/<slug>/spec/course.json`) |
| GET | `/api/courses/{slug}` | `course.json` plus an index of stored assets |
| GET | `/api/courses/{slug}/status` | Whether the course exists and the caller's newest run for it |
| GET | `/api/courses/{slug}/files/{path}` | One stored asset. Strict path validation; answer keys and QA artefacts are admin-only; Range requests on local storage |

Slugs are lower-case letters, digits and single hyphens.

## Runs (`routers/runs.py`)

Users see their own runs; admins see all.

| Method | Path | Notes |
|---|---|---|
| GET | `/api/runs` | Caller's runs, newest first (`limit` <= 200) |
| GET | `/api/runs/{run_id}` | One run with completed phases and the log tail |
| POST | `/api/runs/{run_id}/approve` | Review gate: resumes a run paused after SPEC; 409 if not awaiting approval |
| WS | `/api/runs/{run_id}/events` | Progress stream. Auth via `?token=` or a first `{"token": "..."}` message within 10 s. Messages `status`, `log`, then `end`; errors close with 4401 (auth), 4404 (unknown run) or 1011 (store unavailable) |

## Voice (`routers/voice.py`, `routers/voice_upload.py`)

Consent and enrollment need admin or lecturer; listing needs any valid token. Scoped to the owner; admins may act on any owner.

| Method | Path | Notes |
|---|---|---|
| POST | `/api/voice/consent` | JSON consent record plus signature PNG (stored at `voice/consents/<id>/signature.png`) |
| GET | `/api/voice/consents` | Caller's consents, newest first (admin: all, or `?speaker_id=`): `consent_id`, `speaker_name`, `signed_at`, `expires_at`, `status` (`in_force`/`expired`/`revoked`), `linked_profile_id` |
| POST | `/api/voice/enroll/microphone` | Multipart: `profile_name`, `consent_id`, repeated `files` / `prompt_ids` / `durations`. 16-bit PCM WAV only. Returns `profile_id`, `status`, `quality_score`, `warnings` |
| POST | `/api/voice/enroll/upload` | Multipart: `file`, `consent_id`, `profile_name`. WAV/MP3/M4A/FLAC/OGG/MP4, size-capped; cut into scored 5-15 s clips. Original not stored |
| GET | `/api/voice/uploads/{id}/clips` | Clip list with scores and flags |
| GET | `/api/voice/uploads/{id}/clips/{clip_id}/audio` | One clip (WAV) |
| POST | `/api/voice/uploads/{id}/approve` | `{clip_ids, include_flagged}` -> voice profile; clips deleted afterwards |
| GET | `/api/voices` | Caller's profiles (`?owner_id=` for admins) |
| GET | `/api/voices/{profile_id}` | One profile |

A profile becomes `active` (and is cloned) only when its consent has passed live verification; otherwise it is `pending_verification`. See [VOICE_ENROLLMENT.md](VOICE_ENROLLMENT.md).
