# Luim Voice Studio (frontend)

Vite + React 18 + TypeScript + TailwindCSS + react-router. Covers spec tasks 10.1–10.4 (microphone enrollment and consent) and is the base for the course UI in tasks 29.x.

## Commands

```bash
cd frontend
npm install
npm run dev     # http://localhost:5173, /api is proxied to http://127.0.0.1:8000
npm test        # vitest run
```

Also available: `npm run build`, `npm run typecheck`, `npm run test:watch`.

All dependency versions in `package.json` are pinned exactly. They were chosen from known releases but have not been installed here yet, so confirm them on the first `npm install` (bump any that fail to resolve, keeping them pinned).

## Routes

| Route | Purpose |
| --- | --- |
| `/login` | Sign in (public). Redirects back to the requested page afterwards |
| `/courses/new` | Course creation form: program, level, language, hours, mode, voice, cost cap (29.1) |
| `/runs/:id` | Live run progress: phase stepper, status, cost, log stream, Approve button (29.1) |
| `src/routes/extra.tsx` | Register later routes (viewer, profile pages) here; `protected: true` requires sign-in |
| `/consent` | Consent form with terms, expiry, revocation, signature (10.4) |
| `/enroll` | Redirects to `/enroll/upload` (the default enrollment path) |
| `/enroll/upload` | Enroll from a recording (MP4/M4A/MP3/WAV/FLAC/OGG, 31.2). Consent: `?consent_id=`, else the session's consent, else the newest unused one from `GET /api/voice/consents` (select, with manual-ID fallback) |
| `/enroll/microphone` | Microphone enrollment (10.2, 10.3). Blocked until consent exists |
| `/profiles` | Voice profiles from `GET /api/voices` with status, quality and date; links to details (29.3) |
| `/profiles/:id` | Profile detail (`GET /api/voices/{id}`), consent history (shown when the API returns `consent`/`consent_history`), Revoke/Delete disabled until backend endpoints exist (29.3) |
| `/courses` | Course list from `GET /api/courses` (29.2) |
| `/courses/:slug` | Curriculum (seasons/lessons, capstone), lesson video + captions, season practice quiz, interactive exercises (29.2) |

Course files come from `GET /api/courses/{slug}/files/{path}` (bearer auth, Range support). Videos (`videos/<lesson>.mp4`) and captions (`videos/<lesson>.vtt`, or any asset ending in `<lesson>.vtt`) are fetched as blobs and played via object URLs, since tokens never go in URLs. That downloads the full video first; the endpoint already supports Range requests, so a fetch + MediaSource streaming player can replace it later. Quizzes: `quizzes/sNN-quiz.json`; exercises: `widgets/<id>.json` (fill-in-blank, drag-drop with button alternative, case brief, document editor, numeric problem, terminal placeholder). Scoring is practice-only and stays in the browser.

## Backend contracts expected (tasks 11.x)

- `POST /api/voice/consent` (JSON): `full_name`, `uses[]`, `course_scope` (`all_my_courses` or `specific_courses`), `course_ids[]`, `expires_on` (YYYY-MM-DD), `revocation_acknowledged`, `agreed`, `signature_png` (PNG data URL), `signature_method` (`drawn` or `typed`), `signed_at` (ISO timestamp), `consent_text_version`. Response: `{ "consent_id": "...", "expires_on"?: "..." }`.
- `POST /api/voice/enroll/microphone` (multipart): `profile_name`, `consent_id`, then per prompt in the same order: `files` (16-bit PCM mono WAV), `prompt_ids`, `durations` (seconds). In FastAPI these map to `files: list[UploadFile]`, `prompt_ids: list[str] = Form()`, `durations: list[float] = Form()`.
- `GET /api/voices`: array of `{ id, name, status?, created_at? }` (or `{ items: [...] }`).
- `GET /api/voice/consents` (admin/lecturer; admins may pass `?speaker_id=`): array of `{ consent_id, speaker_name, signed_at, expires_at, status: in_force|expired|revoked, linked_profile_id }`, newest first.

## Notes

- Auth uses JWTs from `/api/auth/login`. The access token lives in memory only; the refresh token is kept in `sessionStorage` so a reload in the same tab restores the session. `apiFetch` sends `Authorization: Bearer`, and on a 401 it refreshes once and retries. All routes except `/login` require sign-in.
- Run events stream over `WS /api/runs/{id}/events?token=<access>`. On disconnect the page re-fetches `GET /api/runs/{id}` and reconnects with exponential backoff (1s doubling to 30s), stopping once the run ends.
- The consent ID is kept in `sessionStorage` after signing; enrollment checks it is present and not expired. Server-side checks are still required (Req 11.1).
- Brand logos are imported through the `@brand` alias (see `vite.config.ts`), so no copy step is needed. The dev server only serves `frontend/` and the brand asset folder that the alias points to.
- Fonts (Fraunces, Inter) load from Google Fonts in `index.html`. Self-host them if the app must run offline.
- Microphone access needs HTTPS or `localhost`. Safari records `audio/mp4` instead of WebM/Opus; both are decoded with Web Audio and re-encoded to WAV (`src/audio/wav.ts`) before upload.
- Browser processing (echo cancellation, noise suppression, auto gain) is turned off to keep the raw voice for cloning.

## Security notes

- `npm audit` still reports `braces` and `postcss-selector-parser` (<7.1.6). Both come in through Tailwind CSS 3 (`postcss-selector-parser` via `postcss-nested` ^6), and there is no fixed version that Tailwind 3 accepts. We do not force `overrides`, since that risks breaking the Tailwind 3 build.
- Both are build-time tooling only and are not shipped in the browser bundle. The risk is a denial of service (excessive CPU/memory) when processing attacker-controlled glob patterns or CSS at build time. Our patterns and CSS are repository-controlled, so exposure is low.
- Plan: migrate to Tailwind CSS 4 (a breaking upgrade) in a separate change, which drops these dependencies.
- `react-router-dom` is on 7.x (fixes GHSA-wrjc-x8rr-h8h6 and GHSA-337j-9hxr-rhxg), which needs Node 20+ (the Dockerfile uses `node:20-alpine`). Redirect targets taken from input (e.g. the post-login `from`) go through `src/routes/safePath.ts`, which only allows same-app paths.

## Layout

```
src/
  api/          fetch client + voice endpoints
  audio/        wav encoder, level/clipping/quality math, recorder, useMicrophone hook, prompts
  auth/         AuthProvider placeholder
  consent/      consent validation/payload + ConsentProvider
  components/   Layout, LevelMeter, ProgressBar, SignatureField, ConsentForm, VoiceEnrollmentMicrophone
  pages/        route pages
```
