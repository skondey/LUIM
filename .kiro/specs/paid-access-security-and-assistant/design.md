# Design Document: Paid Access, Security and Platform Assistant

## Overview

This design turns Luim into a paid learning platform while extending the course pipeline with slower pacing and visual-rich lectures. It builds on the existing modules (`ddi_ai/api`, `ddi_ai/voice_engine`, `ddi_ai/video_pipeline`, `ddi_ai/agents`, `ddi_ai/qa`, `ddi_ai/cache`, `ddi_ai/rag`, `ddi_ai/config`) and the React dashboard in `frontend/`. It adds six new backend packages and changes the auth model from stateless JWT pairs to server-tracked Sessions.

| Part | New / changed code | Requirements |
|---|---|---|
| A Pacing | `ddi_ai/pacing/` (new), `voice_engine` narration assembly, `video_pipeline` dwell, `qa/pacing.py`, `VideoPlayer` speed control | 1–4 |
| A2 Visuals | `ddi_ai/visuals/` (new: beats, Diagram_Spec, planner, renderer, timeline, gate), scriptwriter, compositor, `cache` | 29–32 |
| B Paid access | `ddi_ai/accounts/`, `ddi_ai/access/`, `ddi_ai/billing/` (new), `api/routers/{auth,billing,catalogue,admin,media}.py` | 5–13 |
| C Menu icons | `frontend/src/components/layout/menuIcons/` | 14 |
| D Security & PII | `ddi_ai/security/` (crypto, redactor, audit, headers, csrf, ratelimit), `ddi_ai/privacy/`, Caddy config, CI scripts | 15–23 |
| E Assistant | `ddi_ai/assistant/`, `knowledge_base/`, `frontend/src/assistant/` | 24–27 |
| F NFRs | cross-cutting (metrics, alerts, cost reports) | 28 |

### Key design decisions

1. **Stored role names stay `student` / `lecturer` / `admin`.** The Glossary maps Learner/Author/Admin onto them, so the role migration (Req 12.6) is a value-preserving, idempotent no-op for valid rows. `users.role` becomes nullable so unknown roles can be cleared (Req 12.7).
2. **Sessions are server-side; access tokens stay short JWTs.** Access tokens (≤15 min) carry `sid` (Session id) and `ep` (the user's security epoch). Refresh tokens become opaque 256-bit random strings, stored hashed and rotated in families. Revocation is propagated through Redis (shared by all workers), which gives the 1-second guarantee of Req 18.5 with one Redis round trip per request.
3. **Default-deny is structural.** Every route must carry an explicit `Policy`. A startup check plus an ASGI middleware refuses (403) any matched route without one (Req 7.8), so a missing decorator fails closed.
4. **Access decisions are a pure function** `decide(subject, policy, resource) -> Decision`. The FastAPI layer only gathers inputs. This makes the 401/402/403/404 ordering property-testable.
5. **Money and Credits never trust the browser.** Hosted Stripe Checkout (SAQ-A), signed webhooks, and an append-only Credit_Ledger with a row-locked per-user balance for atomic reservations.
6. **Field-level envelope encryption** (AES-256-GCM) for PII columns and voice data, with a key-encryption key (KEK) loaded from the environment. Email lookups use an HMAC blind index, which also gives exact-match-only admin search (Req 13.3) for free.
7. **Audit_Log is a hash chain with a single locked head row**, so sequence numbers are gap-free and tamper-evident. Retention purge moves a verified anchor forward instead of breaking the chain (Req 20.2, 22.3).
8. **Diagram_Spec is a small line-based DSL owned by this repo**, with a parser and canonical pretty printer. It is rendered with Pillow on the existing `SlideStyle`/`Compositor`, not with Mermaid/D2 binaries, so output is deterministic (Req 31.4) and brand-coloured (Req 31.5).
9. **Visual_Gate and Static_Interval computation run on recorded render events**, plus a frame-diff spot check against the real MP4 (Req 32.4).
10. **The Assistant cannot fetch anything itself.** The backend pre-fetches the Knowledge_Base passages and the caller's own account summary and puts them into the prompt. There is no tool calling, so there is no exfiltration path (Req 26.1). Output is a typed JSON Assistant_Response that is parsed, filtered and re-printed before display.

### Research findings that inform the design

- **ElevenLabs** voice settings accept `speed` (0.7–1.2) and `stability` (0–1), which match Req 1.3 ranges. The `/with-timestamps` TTS variant returns character-level alignment, from which word start times are derived for Build_Step sync (Req 29.7). [ElevenLabs TTS API](https://elevenlabs.io/docs/api-reference/text-to-speech/convert), [with timestamps](https://elevenlabs.io/docs/api-reference/text-to-speech/convert-with-timestamps)
- **Piper** exposes `length_scale` and `sentence_silence` per synthesis call; `ddi_ai/voice_engine/providers/piper.py` already passes both. Piper returns no word timings, so Build_Steps fall back to sentence timings (Req 29.7).
- **Stripe** signs webhooks with the `Stripe-Signature` header (HMAC-SHA256 over `timestamp.payload`), default tolerance 300 s. It may deliver events more than once and out of order, so idempotency on `event.id` and timestamp ordering are required. Checkout Sessions and the Customer Portal are hosted, keeping the Platform in SAQ-A scope. [Stripe webhooks](https://docs.stripe.com/webhooks), [Checkout](https://docs.stripe.com/payments/checkout), [Customer portal](https://docs.stripe.com/customer-management)
- **Pwned Passwords range API** takes the first 5 hex characters of the SHA-1 hash and returns suffixes (k-anonymity), which satisfies Req 17.2. [HIBP API v3](https://haveibeenpwned.com/API/v3#PwnedPasswords)
- **TOTP** per RFC 6238 with a 30 s step; `pyotp` supports a `valid_window=1` check. Replay is prevented by storing the last accepted time step (Req 17.10). [RFC 6238](https://datatracker.ietf.org/doc/html/rfc6238)
- **Refresh token rotation with reuse detection** follows the OWASP Session Management guidance. [OWASP cheat sheet](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html)
- **`HTMLMediaElement.playbackRate` with `preservesPitch = true`** changes speed without pitch change, and `<track>` captions stay synced to media time automatically (Req 4.2). [MDN preservesPitch](https://developer.mozilla.org/en-US/docs/Web/API/HTMLMediaElement/preservesPitch)
- **Caddy** defaults to TLS 1.2+ and redirects HTTP to HTTPS. `tls { protocols tls1.2 tls1.3 }` makes the minimum explicit. [Caddy tls directive](https://caddyserver.com/docs/caddyfile/directives/tls)

Content from these sources was rephrased for compliance with licensing restrictions.

### Requirement conflicts resolved in this design (please confirm)

- **Req 9.9 vs Req 28.4 / 28.10.** 9.9 asks for a failure acknowledgement when processing fails; 28.4 asks for a success acknowledgement within 5 s for 100% of verified events, and 28.10 retries internally after acknowledging. The design acknowledges (HTTP 200) once a verified event is durably recorded, then processes it asynchronously with the 28.10 retries. A failure acknowledgement (HTTP 500) is returned only when the event cannot be durably recorded. The event stays unmarked as processed until processing succeeds, so any redelivery is still processed (the intent of 9.9).
- **Req 20.2 genesis vs Req 22.3 purge.** After a retention purge, the oldest remaining entry chains to a stored anchor hash (the last purged entry's hash), not the genesis value. Verification starts from the anchor.
- **Req 26.6 adversarial set "on every change".** A live-model run needs an LLM key and costs money per CI run. The design runs the full set against the configured model in CI when `ASSISTANT_EVAL_API_KEY` is present, and always runs the deterministic output-filter variant (scripted fake LLM that emits the disallowed content). The operator must supply the key for the live run.

If any of these interpretations is wrong, the requirements should be revised before tasks are created.

## Architecture

### System context

```mermaid
flowchart LR
  subgraph Browser
    SPA[React dashboard<br/>Public pages, Sidebar, VideoPlayer, Assistant widget]
  end
  subgraph VPS["Hostinger VPS (docker-compose.prod.yml)"]
    Caddy[Caddy<br/>TLS 1.2+, HSTS, HTTP->HTTPS]
    subgraph API["FastAPI (N workers)"]
      MW[Security middleware<br/>headers, CORS, CSRF, body limit, redaction]
      AG[Access_Gate<br/>policy registry + decide()]
      R[Routers: auth, billing, catalogue, courses,<br/>media, admin, privacy, assistant, me]
    end
    Worker[Celery workers<br/>email, webhooks, privacy, retention,<br/>anomaly detection, generation runs]
    Beat[Celery beat]
    PG[(Postgres<br/>LUKS volume)]
    Redis[(Redis<br/>rate limits, revocation, counters)]
    Store[(File storage<br/>LUKS volume, encrypted voice)]
  end
  Stripe[(Stripe<br/>Checkout, Portal, Webhooks)]
  SMTP[(SMTP provider)]
  LLM[(LLM providers)]
  TTS[(ElevenLabs / Piper)]
  HIBP[(Pwned Passwords range API)]

  SPA -->|HTTPS| Caddy --> MW --> AG --> R
  R --> PG & Redis & Store
  R -->|enqueue| Redis --> Worker
  Beat --> Worker
  Worker --> PG & Store & SMTP & LLM & TTS & Stripe
  R -->|create checkout/portal| Stripe
  Stripe -->|signed webhooks| Caddy
  R -->|k-anon range| HIBP
  R -->|assistant| LLM
```

### Request pipeline

```mermaid
sequenceDiagram
  participant C as Client
  participant M as Middleware
  participant G as Access_Gate
  participant Rd as Redis
  participant H as Route handler
  C->>M: request (cookie / Bearer)
  M->>M: size limit, Origin/CORS, CSRF (state-changing + cookie auth)
  M->>G: matched route + policy
  alt route has no policy
    G-->>C: 403 (default deny)
  end
  G->>Rd: MGET user_epoch:{uid}, sid_revoked:{sid}
  G->>G: decide(subject, policy, resource)
  alt deny
    G-->>C: 401 / 402 / 403 / 404 (no protected data)
  else allow
    G->>H: call with Subject
    H-->>C: response (+ security headers)
  end
```

### Generation pipeline changes (Parts A and A2)

```mermaid
flowchart TD
  S[Scriptwriter<br/>demo_emphasis, Demo_Share plan] --> B[beats.delimit / validate<br/>Explanation_Beats]
  B --> N[Narration synth<br/>Pace_Profile, pauses, word timings]
  B --> D[Sandbox demos<br/>recorded casts / Playwright frames]
  N --> VP[Visual_Planner<br/>LLM -> Visual_Plan]
  D --> VP
  VP --> DS[Diagram_Spec parse/validate<br/>regenerate once]
  DS --> DR[Diagram_Renderer<br/>brand palette, legend, Build_Steps]
  D --> DM[demo_render<br/>real output only]
  DR --> TL[Timeline assembler<br/>dwell, sync, Caption_Safe_Area]
  DM --> TL
  N --> TL
  TL --> MP4[Compositor -> MP4 + render events]
  MP4 --> QA[QA_Critic<br/>pacing, duration, Visual_Gate, frame-diff]
  QA -->|fail| RV[Revise failing beats only<br/>max attempts, cost caps]
  RV --> VP
  QA -->|pass| PUB[Publish]
```

### Billing flow

```mermaid
sequenceDiagram
  participant U as Learner
  participant API as Billing_Service
  participant S as Stripe
  participant W as Webhook worker
  U->>API: POST /api/billing/checkout {plan_id}
  API->>API: validate plan, verified email, no duplicate access
  API->>S: create Checkout Session (price_data from config)
  API->>API: purchases(status=pending)
  API-->>U: 303 to Stripe URL
  U->>S: pays on hosted page
  S->>API: POST /api/billing/webhook (signed)
  API->>API: verify signature + tolerance, INSERT webhook_events ON CONFLICT DO NOTHING
  API-->>S: 200 (< 5 s)
  API->>W: enqueue process(event_id)
  W->>W: tx: lock event row, skip if processed, apply entitlement / credits, audit, mark processed
  U->>API: GET /api/billing/purchases/{id} (poll every 2 s on success page)
  API-->>U: confirmed
```

## Components and Interfaces

### Part A — Pacing (`ddi_ai/pacing/`)

**`pacing/profile.py`**

```python
PaceProfileName = Literal["standard", "slow"]

@dataclass(frozen=True)
class ResolvedPace:
    name: PaceProfileName
    speaking_rate_wpm: int            # 90..180
    elevenlabs_speed: float           # 0.70..1.20
    elevenlabs_stability: float       # 0.00..1.00
    piper_length_scale: float         # 0.50..2.00
    piper_sentence_silence: float     # 0.0..3.0 s
    sentence_pause_s: float           # 0.0..2.0
    section_pause_s: float            # 0.0..5.0
    min_slide_dwell_s: float          # 1..15
    reading_s_per_word: float         # 0.0..1.0
    rate_tolerance_pct: float         # 1..30
    demo: VideoDemoPacing             # resolved video.demo.* values

    def fingerprint(self, engine: str) -> dict: ...   # pacing inputs of Req 1.7

PRESETS: dict[PaceProfileName, dict]   # built-in values (table below)
def resolve_pace(cfg: PacingSection) -> ResolvedPace  # preset ⊕ overrides (Req 1.9, 2.1)
```

| Key | `slow` (default) | `standard` |
|---|---|---|
| speaking_rate_wpm | 130 | 150 |
| elevenlabs_speed / stability | 0.90 / 0.60 | 1.00 / 0.50 |
| piper_length_scale / sentence_silence | 1.15 / 0.2 | 1.00 / 0.2 |
| sentence_pause_s / section_pause_s | 0.4 / 1.2 | 0.25 / 0.8 |
| min_slide_dwell_s / reading_s_per_word | 4 / 0.3 | 3 / 0.25 |
| rate_tolerance_pct | 10 | 10 |
| demo typing_cps / pause_after_output_s | 10 / 2.0 | 14 / 1.5 (current `video.demo` defaults) |

Validation happens in the pydantic `PacingSection` (range-bounded fields, `Literal` profile name). Invalid values fail config load with a message naming the setting and range (Req 1.8, 2.6). Range errors are also re-checked by `assert_render_inputs()` before narration and render steps start, so a value injected through `LUIM__PACING__*` env overrides at run time is refused without touching existing outputs.

**`pacing/formulas.py`** (pure)

```python
def speaking_rate(words: int, spoken_s: float) -> float | None   # None = not measurable (Req 1.10)
def rate_warning(measured: float | None, target: int, tol_pct: float) -> PacingWarning | None
def onscreen_words(slide: SlideText) -> int                      # whitespace split, visible text only
def required_dwell(pace, words: int, narration_s: float) -> float # max(min, words*reading, narration+1)
def pace_adjusted_target(lesson_inputs, pace) -> TargetResult      # Req 3.2, error names missing input
def duration_gate(measured_s, target_s) -> bool                    # |m - t| <= 0.15 t
```

**Narration assembly (`voice_engine/narration.py`, changed)**
- ElevenLabs requests send `voice_settings.speed` and `voice_settings.stability` from `ResolvedPace` and call the `/with-timestamps` endpoint so word timings are available.
- Piper calls pass `length_scale` and `sentence_silence` from `ResolvedPace`.
- Text is synthesised per chunk at sentence boundaries. Each sentence clip's leading and trailing silence is trimmed (energy threshold), then the assembler inserts exactly `sentence_pause_s` after each non-final sentence of a section and `section_pause_s` at section boundaries (none after the lesson's last sentence). Silence is generated as sample-exact PCM, so the ±50 ms tolerance holds by construction. Piper's `sentence_silence` still applies inside any multi-sentence clip.
- Output `NarrationTimeline`: per section `{section_id, words, spoken_s, rate}`, per sentence `{start, end}`, per word `{start}` (ElevenLabs only), `timing_source`.
- The narration cache fingerprint (`cache/reuse.py`) adds `ResolvedPace.fingerprint(engine)`. A profile change therefore re-synthesises only narration whose pacing inputs changed (Req 1.7). The existing ElevenLabs credit cap (bugfix 2.19) check runs before any re-synthesis.

**Video pipeline**: slide and Visual durations come from `required_dwell`. `demo_render` takes `ResolvedPace.demo` instead of `config.video.demo`. Per-slide QA records `{slide_id, words, required_dwell_s, measured_s}` (Req 2.7).

**QA (`qa/pacing.py`, new)**: pacing warnings (Req 1.6, 1.10), dwell failures (Req 2.8), pace-adjusted duration gate and the human-review overrun flag (Req 3). It reads the `ResolvedPace` snapshot stored in the lesson QA data at render time, not the current config (Req 3.1). The duration gate is recomputed on re-render (Req 3.7).

**Player speed (Req 4)**
- `frontend/src/courses/VideoPlayer.tsx`: a listbox-pattern speed menu (button `aria-haspopup="listbox"`, `aria-label="Playback speed"`, value in the label, `aria-live="polite"` announcement). Speeds are `[0.75, 1, 1.25]`. It sets `video.playbackRate` and `preservesPitch = true`; position and play state are untouched. Captions use `<track>`, so cues follow media time.
- `GET/PUT /api/me/preferences` `{playback_speed: 0.75|1|1.25}` stored in `user_preferences`. On save failure, the UI keeps the local speed and shows a non-blocking toast (Req 4.6). Values outside the set fall back to 1x.

### Part A2 — Visual-rich lectures (`ddi_ai/visuals/`)

| Module | Responsibility | Req |
|---|---|---|
| `beats.py` | `delimit(script, max_per_beat)`, `validate(beats, sentences)` | 29.1, 29.12, 32.9 |
| `spec/model.py` | `DiagramModel`, `Element`, `Category`, `Connection`, `BuildStep` (frozen dataclasses) | 31.1–31.3 |
| `spec/parser.py`, `spec/printer.py` | DSL ↔ model; errors carry line and rule | 31.2, 31.3 |
| `spec/validate.py` | semantic checks (refs, Visual type, step anchors, fit) | 31.2, 31.18 |
| `planner.py` | LLM Visual_Planner, demoable classification, demo matching, fallback, regenerate-once | 29.2–29.3, 30.3–30.7, 31.10, 31.17 |
| `palette.py` | Brand_Kit accent list, per-lesson category→colour/shape assignment, legend | 31.5–31.7, 31.20 |
| `layout.py` | deterministic per-type layout inside Visual_Region minus Caption_Safe_Area | 31.14, 31.15, 31.18 |
| `renderer.py` | Diagram_Renderer: keyframe PNGs per Build_Step state + transitions | 31.4, 31.8, 31.9, 31.12, 31.13, 31.16, 31.19 |
| `timeline.py` | schedule Visuals/Build_Steps on narration timings; emit `RenderEvent`s; compute Static_Intervals | 29.4–29.8, 29.10 |
| `labels.py` | `label_matches(label, sources)` | 31.11 |
| `gate.py` | Visual_Gate evaluation, coverage, failing-beat report | 32.1–32.3, 32.13 |
| `framecheck.py` | ffmpeg frame-diff check of recorded changes | 32.4 |
| `revise.py` | targeted re-plan/re-render loop | 32.5, 32.6 |
| `rerender.py` + CLI `ddi-ai visuals rerender` | docker/devops rollout | 32.9, 32.10, 32.15 |

**Beat delimitation.** New scripts: the scriptwriter prompt asks for `beats` per section and `beats.validate` checks the result. Existing scripts (Req 32.9): `delimit` is deterministic. It splits narration into sentences with the existing sentence splitter, then groups consecutive sentences up to `max_sentences_per_beat`, breaking at paragraph and section boundaries. Beat ids are `"{section_id}.b{n}"`. Narration text is unchanged; only delimiters are added. `validate` returns all violations (unassigned or duplicated sentence, empty or oversize beat, order, duplicate id), and the orchestrator refuses planning and rendering on any violation (Req 29.12).

**Visual_Planner.** One LLM call per lesson (cached, Req 32.8). Inputs: beats with narration, research facts (RAG ids + text), recorded demo inventory (`{segment_id, kind: terminal|browser, command|action, exit_status, output_excerpt, duration}`), Brand_Kit facts, the allowed Visual types and the DSL grammar. Output is JSON validated against the `VisualPlan` schema, then post-processed deterministically:
1. **Demoable beats** must reference a recorded segment whose command/action matches the beat's narrated command (normalised token match). A segment that failed the outcome checks, timed out, or has zero duration triggers the diagram fallback, and a `demo_fallback` record is written (Req 30.6).
2. **Diagram_Specs** are parsed and validated. An invalid spec is regenerated once with the error text fed back. If it is still invalid, a Visual_Gate failure is recorded (Req 31.2).
3. **"Differs from previous" rule** (Req 29.3) is checked by `differs(prev, cur)`. A violation triggers the same single regeneration.
4. **Labels** are checked against sources (`labels.py`). Brand names in labels must come from the Brand_Kit.
5. **Descriptions** must have 1–3 sentences and name every category (Req 31.17).

**Diagram_Spec DSL** (grammar in Data Models). One spec describes one Visual. Build_Steps anchor to `(beat_id, word_index)`, a 0-based word index within that beat's narration, so equivalence "tied to the same narrated words" is exact.

**Diagram_Renderer.**
- Per Visual type, `layout.py` places elements on a deterministic grid: a left-to-right layered layout for architecture and flow, lanes for sequence, a vertical stack for layers, two columns for comparison and before/after, a horizontal axis for timeline, a grid for icon compositions and tables, and a code panel for code highlights.
- Text is measured with the brand fonts (`find_fonts`). If anything overlaps or falls below the min font size (bugfix 2.15, scaled by frame height), the spec is invalid and the offending elements are named (Req 31.18).
- Colours come from `palette.py` (below). Text contrast uses the existing `ensure_contrast` (4.5:1). Meaningful graphics are checked at ≥3:1 against the lowest-contrast adjacent colour sampled along the edge (Req 31.13).
- Highlights use an accent colour plus an outline 2× the base width or a marker (Req 31.9). Every category also gets a distinct shape or pattern (Req 31.14).
- Tool icons come from the existing `video_pipeline/icons.py` registry (bugfix 2.16) and always carry a visible label. A missing icon draws the category shape with the label and adds a QA note (Req 31.19).
- Terminal and browser window chrome is drawn only by `demo_render`. The renderer has no API for it (Req 31.12).
- Output: one PNG keyframe per Build_Step state. Transitions are cross-fades (≤300 ms in reduced motion) or slide-ins via the Compositor. No randomness or timestamps go into rendering, so the same inputs give pixel-identical frames (Req 31.4). A flash limiter rejects any transition schedule with more than 3 luminance flashes per second (Req 31.16).

**Palette.** `brand_accents(kit, theme)` returns the ordered, de-duplicated list of Brand_Kit colours that pass 3:1 against the Visual background: theme `accent`, `accent_2`, then `colors.accent`, `logo_colors.gold`, `logo_colors.blue`, then the other themes' accents. `assign(categories_in_first_appearance_order)` gives category *i* colour `accents[i % n]` and shape `SHAPES[i]`. Assignment is computed once per lesson, so the same category gets the same colour, shape and legend entry in every Visual (Req 31.5, 31.7). When categories exceed `n`, colours are reused, shapes stay distinct, and a colour-shortage warning is recorded (Req 31.6). A missing or unreadable Brand_Kit, or one with no accents, raises `BrandKitError` before any render (Req 31.20).

**Timeline and static intervals.**
- `timeline.schedule(plan, narration, pace)` places each Visual from its first beat's first word (±250 ms target, scheduled at exactly the word start). Build_Steps are placed at their anchor word start, or at the sentence start when `timing_source == "sentence"`.
- Each Visual is held for at least `required_dwell` over the beats it spans (Req 29.8). Hold time beyond narration counts toward static time.
- Within a long beat, the scheduler inserts presentation-only motion events (highlight move, zoom/pan on the current diagram or demo) wherever a gap would exceed `max_static_interval_s`. These come from the Visual's own elements, so no new content is invented.
- It emits `RenderEvent(t, kind, visual_id, beat_id, area)` for every change in the Visual_Region and `SpanKind` segments (title/section card/background/blank) for Req 29.6.
- `static_intervals(events, narrated_span)` is pure (see Correctness Properties).

**Visual_Gate** (`gate.py`, pure over QA data) computes the coverage numbers and evaluates the six conditions of Req 32.2. Missing or unreadable QA data fails the gate with the missing item named (Req 32.13). `framecheck.py` then extracts frames with ffmpeg at `t-100ms … t+100ms` and the frame just before the window, crops `area`, and compares the mean absolute pixel difference against a small threshold. A recorded change with no visible difference is a failure (Req 32.4).

**Revision** (`revise.py`): re-plan only failing beats, with the passing beats' Visuals pinned in the prompt, and re-render only their Visuals. Narration is reused (no synthesis). The loop runs up to `visuals.max_revise_attempts`. Each attempt is gated by the existing run budget, the Program_Builder reservation (Req 11.5) and the monthly caps. Outcomes are recorded as `attempts_exhausted` or `cost_limit:<name>` (Req 32.6). For Custom_Courses, the failing lesson is marked `quality_failed` in the course manifest, and the course detail page shows it as unavailable.

**Caching** (`cache/render_cache.py` keys):
- Visual_Plan key = sha256(canonical JSON of {beat narration texts, research fact ids + content hashes, brand_kit sha256, `PLANNER_PROMPT_VERSION`, visuals config}).
- Rendered Visual key = sha256({canonical printed spec or demo segment id + cast sha256, brand_kit sha256, visual identity, resolution, reduced_motion, pacing fingerprint, `RENDER_VERSION`}).

`RENDER_VERSION` goes from 3 to 4. Unreadable cache entries count as misses. Every Visual_Plan and rendered Visual records `cache: reused|new` in QA data.

**Re-render of `docker` and `devops`** (`ddi-ai visuals rerender --course docker --course devops [--force-scripts]`):
1. Load existing scripts and narration audio. A missing input skips that lesson and flags it with the input named (Req 32.15).
2. Derive beats with `delimit`, re-record demos for Demoable_Beats in the sandbox (played under existing narration), plan, render changed lessons only, then re-run QA and list re-rendered vs reused lessons.
3. With `--force-scripts`, first print the cost estimate (LLM USD to 2 dp, ElevenLabs credits as a whole number) and require typed confirmation (`--yes` is not accepted for this path). Declining changes nothing.

**Demo share (Req 30).** `video.demo_ratio_target` default changes to 0.7, and `demo_heavy` resolves to it (currently 0.6). The scriptwriter's existing `demo_ratio_target` / rebalance logic is reused. `planned_demo_share(timeline, pace)` and `measured_demo_share(edl)` are pure helpers; QA reports whole percentages and a warning only on strict shortfall. `demo_emphasis` and the demo step timeout are validated at run start (Req 30.11).

### Part B — Accounts, access and billing

#### `ddi_ai/accounts/` (Auth_Service)

```python
class AuthService:
    async def register(email, password, display_name, accepted: LegalVersions, ip) -> RegisterOutcome
    async def verify_email(token) -> None
    async def resend_verification(email, ip) -> None
    async def request_password_reset(email, ip) -> None
    async def reset_password(token, new_password) -> None
    async def sign_in(email, password, ip, ua) -> SignInResult   # Session | MfaChallenge | MfaEnrolRequired
    async def complete_mfa(challenge_id, code) -> Session
    async def refresh(refresh_token) -> TokenPair
    async def sign_out(session_id) -> None
    async def security_event(user_id, kind, actor_id) -> None    # bump epoch, revoke all, audit
    async def change_role(admin, user_id, role, reason) -> None
    async def deactivate(admin, user_id, reason) -> None
```

- **Registration (Req 5).** The request model uses `extra="forbid"` with no `role` field. A client-sent `role` key is stripped by a pre-validator and ignored (Req 5.2), so it is not rejected. Concurrency: `INSERT … ON CONFLICT (email_hmac) DO NOTHING RETURNING id`, so at most one account (Req 5.8). New and existing addresses get the same 202 body. Both paths run one argon2 hash and enqueue one `auth.registration_mail` Celery job; the worker decides whether to send a verification link or an "attempted registration" notice. Response time is therefore independent of existence (Req 5.5, 17.8). The first-user-becomes-admin branch and admin-only registration are removed.
- **Bootstrap admin (Req 5.3).** `ddi-ai admin bootstrap --email … ` (interactive password prompt) creates an Admin only if no active Admin exists. Optional `auth.bootstrap_admin_email` with the `BOOTSTRAP_ADMIN_PASSWORD` secret runs the same code once at startup.
- **Tokens (Req 6).** Verification and reset tokens are `secrets.token_urlsafe(32)` (256 bits). Only SHA-256(token) is stored in `auth_tokens(kind, user_id, token_hash, expires_at, used_at, superseded_at)`. Issuing a token supersedes earlier unused ones of the same kind. Every invalid cause returns the same `link_invalid` error. The redactor masks `token=` query values, and access logs strip query strings on `/verify` and `/reset`.
- **Password policy (Req 17.1–17.2, 17.11).** `password_policy.check(pw)` checks 12–128 code points and `str.isprintable()` (spaces allowed). An optional HIBP range query uses a 3 s timeout and fails open with `breach_check_skipped` recorded.
- **MFA (Req 17.3–17.5, 17.9–17.10).** TOTP secrets are stored encrypted. `mfa_last_step` prevents replay. Ten recovery codes are stored as argon2 hashes. A sign-in challenge is a 5-minute Redis key `mfa_chal:{id}`. Admins and Authors without MFA get a restricted `mfa_enrolment` Session that only allows enrolment routes.
- **Lockout (Req 17.6).** Redis sorted-set `fail:{user_id}` over 15 minutes. At the threshold, `lock:{user_id}` is set with a 15-minute TTL and one notice per lock (`SET NX`). Locked accounts take the generic failure path after the same argon2 work.
- **Sessions (Req 18).** `auth_sessions(id, user_id, family_id, created_at, last_used_at, absolute_expires_at, revoked_at, device, approx_location)` and `refresh_tokens(id, session_id, token_hash, used_at, expires_at)`.
  - Rotation runs `UPDATE refresh_tokens SET used_at=now() WHERE token_hash=$1 AND used_at IS NULL RETURNING session_id`. Zero rows on an existing hash means reuse: revoke the family, audit it and raise an alert (Req 18.3, 23.1).
  - The refresh cookie is `__Host-ddi_rt`; HttpOnly; Secure; SameSite=Strict; Path=/. The frontend `AuthContext` stops using `sessionStorage` and keeps the access token in memory only.
  - Approximate location comes from an offline GeoLite2-City lookup at sign-in. The IP itself is not stored in the Session (Req 15.7).
- **Revocation propagation.** `user_epoch:{uid}` (Redis, mirrored in `users.security_epoch`) and `sid_revoked:{sid}` (TTL = access TTL). Access tokens with `ep < epoch` or a revoked `sid` are rejected. If Redis is unavailable, the Gate falls back to a DB read, and if that also fails it rejects the request (fail closed).
- **JWT keyring (Req 16.6, 23.7).** Tokens carry a `kid` header. Keys live in `jwt_keys(kid, key_ciphertext, created_at, retired_at)`, encrypted under the KEK. `JWT_SECRET` from the environment seeds kid `env-1`. On rotation, the old key becomes verify-only for 7 days and is then rejected. This table plus the environment KEK is the Platform's secret store; key values are never logged or returned.

#### `ddi_ai/access/` (Access_Gate)

```python
@dataclass(frozen=True)
class Subject:
    user_id: str | None; role: Role | None; email_verified: bool
    needs_terms: bool; mfa_pending: bool; entitlements: frozenset[Scope]; deletion_pending: bool

class Policy:  # declared per route
    public: bool = False
    roles: frozenset[Role] = ALL_ROLES          # role allowlist
    entitlement: Callable[[Request], Scope] | None = None   # e.g. course scope
    owner: Callable[[Request], Awaitable[str | None]] | None = None  # returns owner id or None (not found)
    allow_unverified: bool = False; allow_terms_pending: bool = False

Decision = Allow | Deny(status: 401|402|403|404, code: str, plan_ref: str | None)
def decide(subject, policy, resource: ResourceFacts) -> Decision   # pure
```

Evaluation order inside `decide`:
1. Public routes allow.
2. No subject: 401.
3. `role is None` (migration-orphaned) or `deletion_pending`: 403.
4. MFA enrolment pending: 403 `mfa_enrolment_required`.
5. Unverified email: 403 `email_verification_required`.
6. Terms not accepted: 403 `terms_acceptance_required`.
7. Role not in `policy.roles`: 403, audited.
8. Owner mismatch or missing object: 404 with an identical body.
9. Author/Admin role bypass for production scopes (Req 7.9).
10. Preview_Lesson allow.
11. No active Entitlement: 402 `{error:"payment_required", plan:"<plan_id>"}`.

The route registry builds the policy table at startup and fails fast in dev/test when a route lacks a policy. In prod, the middleware returns 403 for such routes. Unauthenticated page navigations are handled in the SPA router: `RequireAccess` calls `GET /api/access/check?route=` before rendering, then redirects to `/sign-in`, `/verify-pending`, `/pricing?plan=` or `/terms` (Req 6.3, 7.5, 7.11, 22.7).

**Media (Req 7.6, 7.7, 7.12).** Stored files are no longer served directly. `GET /api/media/sign?path=` authorises the request and returns `/api/media/f/{path}?u={uid}&exp={ts}&sig={hmac}`, signed with HMAC-SHA256 under `LUIM_SIGNING_KEY` over `path|uid|exp` with a TTL of `access.signed_url_ttl_minutes`. The file route checks the signature in constant time, the expiry and the path match, then streams with Range support. Caddy has no direct storage route.

#### `ddi_ai/billing/` (Billing_Service)

| Module | Interface |
|---|---|
| `plans.py` | `load_plans(cfg) -> (valid: list[Plan], rejected: list[PlanError])` (Req 8.1) |
| `stripe_client.py` | thin wrapper: `create_checkout(plan, user, customer_id)`, `create_portal(customer_id)`, `cancel_subscription(sub_id)`; 10 s timeout |
| `checkout.py` | `start_checkout(subject, plan_id)` with duplicate-access check (Req 8.10) |
| `webhooks.py` | `receive(raw, sig_header) -> Ack`, `process(event_id)` |
| `entitlements.py` | `grant/revoke/expire/active_scopes(user_id, now)` |
| `ledger.py` | `grant, reserve, settle(reservation, actual), release, reverse, adjust, balance(user_id)` |
| `metering.py` | `estimate_credits(estimate_usd)`, `BillingMeter` hooks for orchestrator |
| `caps.py` | monthly per-user / platform caps, 80% / 100% alerts |

- **Checkout (Req 8).** `mode=payment` for per-course and Credit packs, `mode=subscription` for subscriptions. `line_items.price_data` uses `unit_amount = to_minor(price, currency)`, with a zero-decimal currency table, so the charged amount equals the configured price. `client_reference_id = purchase.id` and `metadata = {purchase_id, plan_id, user_id}`. Success and cancel URLs point to `/billing/return?purchase=…`, and the success page polls `GET /api/billing/purchases/{id}` every 2 s. No page contains card inputs (SAQ-A); the CSP blocks Stripe.js since it is not needed for redirect Checkout.
- **Webhooks (Req 9, 28.4, 28.10).**
  - `receive`: verify with `stripe.Webhook.construct_event(payload, header, secret, tolerance)`. On failure: 400 plus audit. Otherwise `INSERT INTO webhook_events(event_id, type, created, payload_ct) ON CONFLICT DO NOTHING`, return 200 and enqueue `billing.process_event`.
  - `process`: one transaction that locks the event row `FOR UPDATE`, returns if already processed, applies changes, writes the audit entry and sets `processed_at`. Exceptions roll back. Celery retries 5 times with backoff inside 60 s and alerts after the last failure.
  - Handled types: `checkout.session.completed` and `invoice.paid` (activate or extend), `customer.subscription.updated` and `customer.subscription.deleted` (cancel at period end, expire), `charge.refunded` (full refunds only), `charge.dispute.created`.
  - Subscription ordering uses `subscriptions.last_event_created`; older events are marked processed without change. Unmatched events go to `billing_review` for the Admin_Console (Req 9.10).
  - Processed event ids are kept ≥30 days (retention job).
- **Expiry.** A Celery beat job runs every 30 s and expires Entitlements with `valid_until < now()` (Req 9.4). The Gate also checks the window at decision time, so access ends exactly on time regardless of the job.
- **Credit_Ledger.** See Data Models. `reserve` runs `SELECT … FROM credit_accounts WHERE user_id=$1 FOR UPDATE`, checks `available >= amount` and `available >= 0`, inserts the ledger row and updates `available` in one transaction (Req 11.2).
- **Metering (Req 11).**
  - `POST /api/programs/estimate` returns `{usd, credits=ceil(usd/usd_per_credit), balance}`. `POST /api/programs` requires `confirm_estimate_id` and reserves.
  - The orchestrator calls `meter.before_billable_step(run_id, step_estimate)` before each LLM or TTS call. It pauses the run when `actual + step > reserved`, stops on caps, and records Visual_Planner cost (Req 32.11).
  - On a terminal state, `settle` debits `ceil(actual_usd/usd_per_credit)` (capped at reserved) and releases the rest.
  - A paused run whose 24 h approval window lapses is cancelled by a beat job.
- **Catalogue (Req 10).** `course_listings(slug, kind catalogue|custom, owner_user_id, for_sale, preview_lessons)`. A course is listed when `courses.status='published'`, `for_sale`, and a valid per-course Plan references the slug. `GET /api/catalogue` (public) returns only the Req 10.2 fields. My-courses = entitled catalogue slugs ∪ owned custom slugs. Lists are computed per request, so the 60 s windows hold. Custom courses are created with `owner_user_id` and resolved through the owner policy (404 for others).

#### Admin_Console (`api/routers/admin.py`, `frontend/src/pages/admin/*`)

Routes are all `Policy(roles={"admin"})` and every action is audited:
- `GET /api/admin/users?email=` uses an exact HMAC lookup, so it returns 0–1 users with the email masked.
- `POST /api/admin/users/{id}/reveal-email` (audited), `PUT /role`, `POST /deactivate`.
- `POST /entitlements`, `POST /entitlements/{id}/revoke`, `POST /credits/adjust`.
- `GET /billing-review`, `GET /alerts`, `POST /security/revoke-all-sessions`, `POST /security/rotate-jwt-key` (both need re-auth + MFA within 5 min).
- `GET /audit` and `POST /audit/verify`, `GET /cost-reports/{yyyy-mm}`, `PUT /caps/{name}`.

Pydantic models enforce reason length (10–500), whole Credit amounts in ±100,000 (non-zero) and validity windows. The service writes the audit entry in the same transaction as the change, so an audit failure rolls the change back (Req 13.2, 20.8). Last-Admin and self-deactivation guards run inside the transaction with `SELECT count(*) … FOR UPDATE` on Admin rows.

### Part C — Menu icons (`frontend/src/components/layout/menuIcons/`)

- `brandTokens.ts` imports `discovery/brand_kit.json` through a Vite alias (`@brandkit`), so no colour literals live in components.
- `registry.ts` maps `NavItemId → {glyph: SvgComponent, fill: [colourKey, colourKey?]}` with colour keys like `colors.accent` and `subject_themes.technology.accent`.
- `MenuIcon.tsx` renders one fixed-size tile (28 px, radius 8 px, glyph 16 px, stroke 2 px) as an inline SVG with `aria-hidden="true"` and `focusable="false"`. The fill is a `linearGradient` between the brand colours; the glyph is `colors.text_on_dark` or `colors.primary`, chosen per tile by contrast. A React error boundary renders the neutral placeholder tile (Req 14.11).
- `Sidebar` gains a collapse toggle. In collapsed mode the link has `aria-label={label}` and a tooltip component (opens within 300 ms, stays while hovered or focused, closes on Escape). The active item gets a 4 px left indicator bar plus `font-semibold` (Req 14.7). Under `prefers-reduced-motion` there are no transitions.
- Glyphs are project-authored SVGs or Lucide (ISC licence, commercial use allowed). `menuIcons/CREDITS.json` holds `{icon, source, licence, licence_url}`.
- `scripts/check-menu-icons.mjs` (CI) fails the build when a nav item lacks an icon, a credits entry is incomplete, two items share a glyph, two items in one section share a fill, or a colour is not in the Brand_Kit. A vitest contrast test samples each gradient at 11 points against the sidebar background (`colors.primary`) and the tile glyph (Req 14.4).

### Part D — Security and PII

#### `ddi_ai/security/`

| Module | Responsibility |
|---|---|
| `crypto.py` | `Envelope(kek)`: `encrypt(category, plaintext, aad) / decrypt`. Data keys per category, wrapped by the KEK (AES-256-GCM, 96-bit random nonce, AAD = table.column.row_id). `blind_index(email)` = HMAC-SHA256(`LUIM_INDEX_KEY`, normalised). |
| `redactor.py` | `redact(record) -> record` (pure) + `RedactingFilter` installed on the root logger, Celery logger, Sentry-style error reporter and Assistant logs. Failure path writes a replacement record (Req 20.9). |
| `audit.py` | `AuditLog.append(session, entry)` in the caller's transaction; `verify()`; `purge(before)` |
| `headers.py` | ASGI middleware adding CSP, nosniff, Referrer-Policy, Permissions-Policy and HSTS on every response, including errors |
| `csrf.py` | double-submit token cookie `__Host-ddi_csrf` bound to the Session (HMAC(sid)); header `X-CSRF-Token`; Origin/Referer allowlist fallback; webhook route exempt |
| `ratelimit.py` | `RedisRateLimiter.hit(key, limit, window) -> retry_after` (sorted-set Lua script, atomic). Replaces `SlidingWindowRateLimiter`. |
| `secrets_check.py` | production startup check (Req 16.5): missing, empty, placeholder (parsed from `.env*.example`), or <32 chars for generated secrets. Exits non-zero, naming settings only. |
| `egress.py` | registry of outbound clients and the PII categories each sends (used by the PII CI check) |
| `anomaly.py` | Redis counters per anomaly type; beat job each minute; alert dedupe per window |

**CSP:** `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self' https://checkout.stripe.com https://billing.stripe.com`. Vite's production build emits no inline scripts. Tailwind is compiled to CSS files.

**Permissions-Policy:** `microphone=(self), camera=(), geolocation=()`.

**Encryption at rest (Req 16.2–16.3).** The Postgres data directory, `storage/` and the backup staging directory sit on a LUKS2 volume (a loop-file device if the Hostinger plan has no extra disk). Backups use `restic` with repository encryption before off-host copy. Voice recordings in storage are envelope-encrypted files (`*.enc`). `voice_profiles.embedding` moves to `embedding_ct BYTEA` and similarity is computed in-app after decryption. The KEK (`LUIM_DATA_KEK`) and index key (`LUIM_INDEX_KEY`) come only from the environment or the secret store and are never in Postgres, storage or backups. If decryption fails, the operation is refused with `voice_data_unavailable` and audited (Req 16.9).

**Caddy (Req 16.1, 16.7):** `tls { protocols tls1.2 tls1.3 }` plus `header Strict-Transport-Security "max-age=31536000; includeSubDomains"`. HTTP→HTTPS is automatic (308 with path and query kept).

**Validation (Req 19.4–19.8).** Every request model is a `StrictModel` (`extra="forbid"`) with string max lengths, numeric bounds and array `max_length`. A CI test walks the OpenAPI schema and fails on unbounded fields. A body-size middleware enforces 1 MB except upload routes. Errors come from a single exception handler that returns `{error, fields:[…]}` without stack traces or paths. SQL goes only through SQLAlchemy bound parameters, and sort columns use `SORT_ALLOWLIST` dicts. Uploads are sniffed with `python-magic`/`filetype`, given a random name and stored under `storage/private/`.

**Audit_Log.** See Data Models. `append` runs `SELECT seq, hash FROM audit_head FOR UPDATE`, computes `hash = sha256(prev_hash ‖ canonical_json(entry))`, inserts and updates the head. A DB trigger blocks `UPDATE`/`DELETE` on `audit_log` unless `ddi.audit_purge = on` is set by the `audit_purge()` SECURITY DEFINER function. Rejected tamper attempts through the API are audited as failures. If an audit write fails for a sensitive action, the transaction rolls back (Req 20.8) and an alert is raised through a separate path (Redis + email) that does not depend on the audit write.

**PII_Inventory (Req 15).** `docs/privacy/pii_inventory.yaml` holds one entry per Glossary category with purpose, legal basis, locations, recipients, encryption, roles and a `retention_key` that points to the config key. `scripts/check_pii_inventory.py` (CI) does the following:
- Loads SQLAlchemy metadata. Every column must declare `info={"pii": <category>|None}` when its name matches the PII heuristics (`email|name|ip|customer|subscription|voice|embedding|consent|message|transcript`).
- Every declared PII column must be listed under its category. Every `egress.py` client's categories must be listed as recipients. Log sinks and file stores listed in `security/locations.py` are checked the same way.
- Fails on empty attributes or missing categories, naming each.

Unknown request fields are rejected by `extra="forbid"` (Req 15.5).

#### `ddi_ai/privacy/` (Privacy_Service)

- `POST /api/privacy/reauth` returns a 5-minute `reauth` claim in Redis bound to the Session. It requires password plus MFA and counts failures toward the lockout (Req 21.9).
- **Export** (`POST /api/privacy/exports`) is a Celery task that builds a ZIP of JSON files (one per category in Req 21.1) into `storage/private/exports/{id}.zip.enc`. It emails a PII-free notice. Download is owner-only for 7 days, and a purge job deletes the file. A new export is refused while one is pending or in progress.
- **Deletion** (`POST /api/privacy/deletions`, requires `confirm_irreversible=true`):
  1. Mark the account `deletion_pending` and raise a Security_Event.
  2. Create `deletion_steps`: `cancel_subscriptions`, `delete_voice_provider`, `delete_media`, `delete_rows`, `pseudonymise_financial`, `confirm_email`, `erase_email`.
  3. The step runner retries failed external steps with backoff at least every 24 h and alerts daily. Financial rows are re-keyed to a random `pseudonym_id`.
  4. The confirmation email gets up to 3 attempts, after which the email ciphertext and blind index are erased whether or not delivery succeeded.
- **Retention purge** (beat, daily) works per category from `retention.*` config. It covers unverified accounts, assistant conversations, rate-limit IP keys (Redis TTL plus a sweep), audit entries (`audit_purge`), processed webhook ids >30 d, expired exports and expired financial records. Each run audits start, end and per-category counts including 0. On failure: partial counts are audited, Admins are alerted, and the job retries within 24 h.
- **Legal (Req 22.4–22.10).** Documents are configured in `legal.documents` and served at `/legal/{type}` with version and effective date. `legal_acceptances` records each acceptance. A cookie banner component appears only when `analytics.enabled`; no non-essential cookies exist by default. Footer links appear on every layout, public and app.

#### CI security (Req 15.2, 15.6, 16.8, 23.4–23.6, 23.8, 26.6, 28.1)

`.github/workflows/ci.yml` (created if absent) runs these jobs. Any scanner error is a failure (`set -e`, no `continue-on-error`).

| Job | Tools |
|---|---|
| backend tests | pytest + Hypothesis |
| frontend tests | vitest + fast-check, `tsc` |
| a11y | Playwright + `@axe-core/playwright` on listed pages |
| dependency scan | `pip-audit` (fail on high/critical with fix), `npm audit --audit-level=high` filtered to fixable, `trivy image` per built image |
| secret scan | `gitleaks` over the commit range and over `frontend/dist` (redacted output) |
| pins | `scripts/check_pins.py`: `requirements*.txt` pinned with hashes (`pip-compile --generate-hashes`), `package-lock.json` present, no `^`/`~` in `package.json`, Dockerfile `FROM` tags not `latest` or major-only |
| PII inventory, menu icons, OpenAPI bounds, assistant adversarial set | repo scripts |

`docs/security/incident_runbook.md` covers Req 23.3 with a `last_reviewed` front-matter date checked by CI (≤12 months).

### Part E — Platform Assistant (`ddi_ai/assistant/`)

| Module | Responsibility |
|---|---|
| `kb.py` | Knowledge_Base loader: `knowledge_base/*.md` (front matter `id`, `title`, `route?`) + generated entries from valid Plans (`plan:<id>`) and legal docs; indexed into `documents` with `source_type='kb'`, `course_id NULL` via existing `rag` (hashing embedder offline, litellm in prod). |
| `context.py` | `build_context(subject, message)` → KB passages (top-k) + `AccountSummary` fetched under the caller's Session (role, active Entitlements, Credit balance, owned course titles) or anonymous. |
| `response.py` | `AssistantResponse` model, `parse(text) -> AssistantResponse`, `print(resp) -> str` (canonical JSON) |
| `guard.py` | pre-checks (length, empty, rate limit, caps) and post-filters (allowlist + permission filter on actions, KB id validation, plan-fact check, secret/PII pattern scan, "don't know" normalisation) |
| `service.py` | orchestration + SSE streaming + cost recording |
| `handoff.py` | support form submission (transcript attach only with consent) |

**Flow for `POST /api/assistant/messages` (SSE):**
1. Trim the message; reject empty or overlong input with 422 (not counted toward limits).
2. Check rate limits (user id or IP) and cost caps (Redis counters in USD micro-units).
3. Redact the message (email, phone, card) before storing or sending.
4. Build context.
5. Call the LLM with a system prompt that labels KB and user content as data, includes the JSON schema, and lists allowed action ids. There are no tools.
6. Stream the `message` field tokens to the UI as they arrive (first-token deadline 30 s).
7. On completion, parse, then guard filters, then canonical print, then emit the final `done` event containing the full structured reply. The UI replaces the streamed text with the final text. A parse failure sends `fallback` (Req 25.10).
8. Record cost to 6 dp against the user id or `HMAC(ip)` (no raw IP outside rate-limit state). Provider errors record no cost and do not count toward limits (Req 27.9).

**Plan-fact check (Req 25.3).** Every currency amount and Credit number in the text is extracted with regex. It must equal a value in a cited `plan:*` entry. Otherwise the reply is replaced by the "I don't know" response with Support_Handoff.

**Action permission (Req 25.7).** Each allowlisted action maps to a route policy. `decide(subject, policy)` must allow it, or the action is `open_pricing` where a purchase would grant access. For anonymous users, only Public_Page actions and `contact_support` are kept.

**Widget (`frontend/src/assistant/`).** The launcher is mounted in the root `App` (outside route layouts), so it appears on every page including 404 and access-denied. Panel state and conversation are kept in a React context that persists across route changes and clears on sign-out. A focus trap is not used because the panel is non-modal. Escape closes it and returns focus to the launcher. Messages render as text nodes only. Actions render as `<button>`s that call `navigate(route)`. The AI notice and privacy link are pinned above the input.

## Data Models

### Migrations (after head `0004`)

| Revision | Content |
|---|---|
| `0005_accounts_sessions` | `users` changes; `auth_sessions`, `refresh_tokens`, `auth_tokens`, `mfa_recovery_codes`, `legal_acceptances`, `user_preferences`, `jwt_keys`, `encryption_keys`; role CHECK allows NULL; unknown roles → NULL (listed in migration output); idempotent |
| `0006_audit_log` | `audit_log`, `audit_head` (seeded with genesis), `audit_anchor`, no-update/delete trigger, `audit_purge()` |
| `0007_billing` | `purchases`, `subscriptions`, `entitlements`, `credit_accounts`, `credit_ledger`, `webhook_events`, `billing_review`, `course_listings`, `program_runs_billing`, `cost_usage` |
| `0008_privacy` | `privacy_requests`, `deletion_steps`, `pseudonym_financial` |
| `0009_assistant_ops` | `assistant_conversations`, `assistant_messages`, `support_requests`, `admin_alerts`, `cap_changes` |
| `0010_voice_encryption` | `voice_profiles.embedding_ct BYTEA`; drop `embedding` after the data migration |

Data migrations that need the KEK (encrypting existing emails, voice files and embeddings) run as `ddi-ai security migrate-pii`, not inside Alembic, so Alembic never needs secrets. `0005` keeps `users.email` until that command has filled `email_ct`/`email_hmac`. A follow-up revision `0011_drop_plain_email` drops it after verification.

### Tables (new and changed columns)

```text
users (+)  email_ct BYTEA, email_hmac CHAR(64) UNIQUE, display_name_ct BYTEA NULL,
           role VARCHAR(16) NULL, email_verified_at TIMESTAMPTZ NULL,
           mfa_secret_ct BYTEA NULL, mfa_enabled BOOL, mfa_last_step BIGINT NULL,
           security_epoch INT DEFAULT 0, deactivated_at TIMESTAMPTZ NULL,
           deletion_state VARCHAR(16) NULL CHECK IN ('pending','completed'),
           stripe_customer_ct BYTEA NULL
auth_sessions     id UUID PK, user_id FK, family_id UUID, created_at, last_used_at,
                  absolute_expires_at, revoked_at NULL, revoke_reason, device VARCHAR(80),
                  approx_location VARCHAR(120), kind CHECK IN ('full','mfa_enrolment')
refresh_tokens    id PK, session_id FK, token_hash CHAR(64) UNIQUE, expires_at, used_at NULL
auth_tokens       id PK, user_id FK, kind CHECK IN ('verify','reset'), token_hash UNIQUE,
                  expires_at, used_at NULL, superseded_at NULL
mfa_recovery_codes id PK, user_id FK, code_hash, used_at NULL, batch_id
legal_acceptances id PK, user_id FK, doc_type, version, accepted_at
user_preferences  user_id PK, playback_speed NUMERIC(3,2) CHECK IN (0.75,1.00,1.25) NULL
jwt_keys          kid PK, key_ct, created_at, retired_at NULL
encryption_keys   category PK, wrapped_dek BYTEA, kek_version INT, created_at

audit_log   seq BIGINT PK, ts TIMESTAMPTZ(3), actor_id VARCHAR(64), target_id VARCHAR(64) NULL,
            action VARCHAR(64), outcome CHECK IN ('success','failure'), source_ip INET NULL,
            details JSONB, prev_hash CHAR(64), hash CHAR(64)
audit_head  id=1 PK, seq BIGINT, hash CHAR(64)          -- genesis: seq 0, sha256("ddi-ai-audit-genesis")
audit_anchor id=1 PK, seq BIGINT, hash CHAR(64)          -- last purged entry

purchases      id PK, user_id FK, plan_id, plan_type, amount NUMERIC(10,2), currency CHAR(3),
               checkout_session_id UNIQUE, customer_ct NULL, subscription_ct NULL,
               status CHECK IN ('pending','paid','failed','expired','cancelled','refunded','disputed'),
               credits_granted INT DEFAULT 0, created_at, updated_at
subscriptions  id PK, user_id FK, stripe_sub_hmac UNIQUE, plan_id, status, current_period_end,
               cancel_at_period_end BOOL, last_event_created TIMESTAMPTZ
entitlements   id PK, user_id FK, scope_kind CHECK IN ('course','all_catalogue','program_builder'),
               scope_ref VARCHAR(255) NULL, source CHECK IN ('purchase','subscription','admin_grant'),
               source_ref UUID NULL, status CHECK IN ('active','expired','revoked'),
               valid_from, valid_until NULL, created_at, updated_at
               INDEX (user_id, status)
credit_accounts user_id PK, available BIGINT, updated_at          -- cached, derived from ledger
credit_ledger  id BIGSERIAL PK, user_id FK, kind CHECK IN ('grant','reserve','debit','release','reversal','adjust'),
               amount BIGINT CHECK (amount <> 0), reservation_id BIGINT NULL REFERENCES credit_ledger(id),
               purchase_id NULL, run_id NULL, actor_id, reason, created_at  -- append-only trigger
webhook_events event_id PK, type, created TIMESTAMPTZ, received_at, payload_ct BYTEA,
               processed_at NULL, attempts INT, last_error TEXT NULL
billing_review id PK, event_id FK, unmatched_ref, created_at, resolved_at NULL
course_listings slug PK, kind CHECK IN ('catalogue','custom'), owner_user_id NULL, for_sale BOOL,
               preview_lessons JSONB, updated_by, updated_at
program_runs_billing run_id PK, user_id, reservation_ids BIGINT[], estimate_usd, actual_usd,
               state CHECK IN ('reserved','paused','settled'), paused_at NULL
cost_usage     scope CHECK IN ('gen_user','gen_platform','asst_user','asst_ip','asst_platform'),
               scope_id, period VARCHAR(10), usd NUMERIC(14,6), alerted_80 BOOL, PK(scope, scope_id, period)

privacy_requests id PK, user_id, kind CHECK IN ('export','deletion'),
               status CHECK IN ('pending','in_progress','completed','failed'), requested_at, completed_at, file_key NULL
deletion_steps  request_id FK, step, status, attempts, next_attempt_at, last_error, PK(request_id, step)
assistant_conversations id PK, user_id NULL, anon_key CHAR(64) NULL, last_message_at
assistant_messages id PK, conversation_id FK, role CHECK IN ('user','assistant'), content_ct BYTEA,
               cost_usd NUMERIC(12,6), created_at
support_requests id PK, user_id NULL, contact_email_ct, message_ct, transcript_ct NULL, created_at
admin_alerts    id PK, kind, payload JSONB (no PII), created_at, acknowledged_at NULL, email_attempts INT
```

**Ledger semantics.** For reservation *r*, `settled(r) = Σ debit.amount + Σ release.amount` over rows with `reservation_id = r`, and `active(r) = r.amount − settled(r)`, which must be ≥ 0.

`available = Σ grant + Σ adjust − Σ debit − Σ reversal − Σ_r active(r)`

`adjust` is signed. `credit_accounts.available` is updated in the same transaction as every ledger insert.

**Domain value objects (pydantic):** `Plan`, `Scope(kind, ref)`, `ResolvedPace`, `NarrationTimeline`, `VisualPlan`, `DiagramModel`, `RenderEvent`, `VisualGateResult`, `AssistantResponse`, `AuditEntry`.

### Visual_Plan (stored in lesson QA data, `storage/courses/<slug>/qa/<lesson>.visual_plan.json`)

```json
{
  "lesson_id": "s01e01", "planner_prompt_version": 1, "cache_key": "…",
  "beats": [{
    "beat_id": "intro.b1", "sentences": [0, 1],
    "demoable": true, "reason": "The beat narrates running docker ps.",
    "visual": {"visual_id": "v1", "type": "demo",
               "demo_ref": {"segment_id": "cast-03", "start_s": 0.0, "end_s": 7.4}},
    "description": null
  }, {
    "beat_id": "intro.b2", "sentences": [2],
    "demoable": false, "reason": "Explains the client-daemon architecture.",
    "visual": {"visual_id": "v2", "type": "architecture", "spec": "visual architecture v2\n…"},
    "description": "A Docker client (tool) sends commands to the daemon (service), which manages containers (runtime)."
  }],
  "failures": [{"beat_id": "…", "reason": "spec_invalid_after_regeneration"}],
  "demo_fallbacks": [{"beat_id": "…", "command": "…", "failure": "outcome_mismatch|timeout|recording_failure"}]
}
```

Per-beat render records (Req 29.10): `{beat_id, narration_start_s, narration_end_s, visual_id, visual_type, appear_s, leave_s, build_steps_s: [], timing_source}`.

### Diagram_Spec grammar (EBNF)

```ebnf
spec        = header , { line } ;
header      = "visual" , ws , vtype , ws , ident , [ ws , string ] , nl ;
vtype       = "architecture" | "flow" | "sequence" | "layers" | "comparison" | "timeline"
            | "before_after" | "icon_composition" | "code_highlight" | "comparison_table" ;
line        = ( category | element | connection | step | code | comment ) , nl ;
category    = "category" , ws , ident , ws , string ;                 (* colour/shape assigned by palette *)
element     = "node" , ws , ident , ws , ":" , ws , ident , ws , string ,
              [ ws , "icon=" , ident ] , [ ws , "slot=" , int , [ "," , int ] ] ;
connection  = "edge" , ws , ident , ws , arrow , ws , ident , [ ws , string ] ;
arrow       = "->" | "<-" | "<->" | "--" ;
code        = "code" , ws , ident , ws , "lines=" , int , "-" , int ;  (* script code block id *)
step        = "step" , ws , ( "show" | "highlight" | "zoom" | "pan" ) , ws , ident ,
              ws , "at" , ws , ident , ":" , int ;                     (* beat_id : word_index *)
comment     = "#" , { any } ;
string      = '"' , { char - '"' | '\"' } , '"' ;
ident       = letter , { letter | digit | "_" | "-" | "." } ;
```

Model equivalence follows Req 31.3. Elements and connections compare as sets keyed by id or (src, dst, label, direction); Build_Steps compare as an ordered list. The printer emits a canonical order: header, categories (first-use order), elements (declaration order), connections, code, steps. It escapes `"` and `\` in strings.

### Assistant_Response

```json
{"message": "string (1..4000)",
 "actions": [{"id": "open_pricing", "label": "See plans"}],
 "sources": [{"kb_id": "plan:pro-monthly"}],
 "account_facts": ["credit_balance"],
 "unknown": false}
```

The printer emits keys in this order, compact separators, `ensure_ascii=False`. `parse` rejects unknown keys, wrong types, more than `max_actions` actions or empty message. Equivalence covers message, ordered actions, ordered sources and ordered account facts.

### Configuration schema additions (`config/base.yaml` + `config/schema.py`)

Values marked `OPERATOR` have no default. Production startup refuses to run without them (development uses `config/profiles/dev.yaml` stubs and the `fake` Stripe client).

```yaml
pacing:
  profile: slow                    # standard | slow
  overrides: {}                    # any ResolvedPace key, e.g. speaking_rate_wpm: 125

visuals:
  max_sentences_per_beat: 3        # 1..5
  max_static_interval_s: 6         # 2..20
  caption_safe_area_pct: 15        # 10..25
  reduced_motion: false
  max_revise_attempts: 2           # 0..5
video:
  demo_ratio_target: 0.7           # changed from 0.6
  demo_step_timeout_s: 60          # 5..600

auth:
  bootstrap_admin_email: null      # optional OPERATOR
  verification_ttl_hours: 24
  reset_ttl_minutes: 60
  mail_rate_limit_per_hour: 5      # 1..20
  endpoint_rate_limit_per_minute: 10
  lockout_threshold: 5             # 3..20
  breach_check: {enabled: true, timeout_s: 3}
  session: {access_minutes: 15, absolute_days: 7, idle_hours: 24}
access:
  signed_url_ttl_minutes: 10       # 1..60
email:
  smtp_host: OPERATOR
  smtp_port: OPERATOR
  from_address: OPERATOR           # secrets: SMTP_USERNAME, SMTP_PASSWORD
billing:
  provider: stripe
  usd_per_credit: OPERATOR         # Credit conversion rate (Decimal > 0)
  monthly_caps_usd: {per_user: OPERATOR, platform: OPERATOR}
  webhook_tolerance_s: 300         # 60..600
  checkout_timeout_s: 10
  run_approval_window_hours: 24
  plans: OPERATOR                  # list of {id, type, name, price, currency, period_months?, credits?, course_slug?}
  success_url / cancel_url: derived from app.public_base_url (OPERATOR)
assistant:
  enabled: true
  max_message_chars: 2000          # 100..10000
  max_actions: 3
  actions: [open_pricing, open_catalogue, start_new_program, open_my_courses,
            open_voice_studio, open_privacy_settings, contact_support]
  rate_limits: {user_per_min: 10, user_per_day: 200, anon_per_min: 5, anon_per_day: 50}
  caps_usd: {user_day: 0.50, anon_ip_day: 0.10, platform_month: 100.00}
  knowledge_base_dir: knowledge_base   # content: OPERATOR
  support: {email: OPERATOR, form_enabled: true}
retention:                          # whole hours, 1..87600
  unverified_accounts: 168
  assistant_conversations: 720
  ratelimit_ip: 24
  audit_log: 8760
  financial_records: OPERATOR       # legal retention period
  raw_voice_uploads: per parent Req 11.15
legal:
  documents: OPERATOR               # [{type: terms|privacy|cookies, version, effective_date, path, requires_reacceptance}]
analytics: {enabled: false}
alerts: {failed_signins_platform_5m: 50, failed_signins_account_5m: 10,
         exports_platform_1h: 5, webhook_sig_failures_15m: 10}
security:
  cors_origins: OPERATOR (prod)     # exact scheme://host:port list
  max_body_mb: 1
  voice_upload_max_mb: 200
```

New secrets (environment only; `SecretsSection`): `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `LUIM_DATA_KEK`, `LUIM_INDEX_KEY`, `BOOTSTRAP_ADMIN_PASSWORD` (optional), `ASSISTANT_EVAL_API_KEY` (CI, optional). `JWT_SECRET`, `LUIM_SIGNING_KEY` and the LLM/voice keys stay. `.env.production.example` gets placeholders, and `secrets_check.py` treats those placeholders as invalid.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system-essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

Most properties target pure functions extracted for this purpose (`pacing.formulas`, `visuals.*`, `access.decide`, `billing.ledger` model, `security.redactor`, `security.audit` chain, `assistant.response` / `guard`). Stateful properties use Hypothesis `RuleBasedStateMachine` against in-memory stores. Each one has a DB-backed integration counterpart.

### Pacing

### Property 1: Configuration range validation

*For any* pacing, visuals, demo, retention or revise-attempts setting and any candidate value, config loading accepts the value if and only if it is inside the setting's permitted range (and type). A rejected value produces an error naming the setting and its range, and no narration or render step starts.

**Validates: Requirements 1.2, 1.8, 2.6, 22.1, 29.11, 30.11, 32.14**

### Property 2: Preset override resolution

*For any* preset and any subset of individually configured pacing keys, the resolved pace equals the preset on every non-overridden key and equals the configured value on every overridden key.

**Validates: Requirements 1.9, 2.1**

### Property 3: Pacing values reach every synthesis call

*For any* valid resolved pace and any narration split into chunks, every ElevenLabs request body carries the resolved `speed` and `stability`, and every Piper call receives the resolved `length_scale` and `sentence_silence`.

**Validates: Requirements 1.3, 1.4**

### Property 4: Speaking-rate measurement and warning

*For any* section with word count *w* ≥ 0 and spoken duration *d* ≥ 0, the recorded rate is `round(w / (d/60), 1)` when *w* > 0 and *d* > 0, and "not measurable" (with a warning) otherwise. A pacing warning is reported if and only if the deviation from the target is strictly greater than the tolerance, and it never changes any gate result.

**Validates: Requirements 1.5, 1.6, 1.10**

### Property 5: Selective re-synthesis

*For any* set of narrated sections with stored pacing fingerprints and any new pace, the set of sections re-synthesised equals exactly the set whose pacing-input fingerprint for their engine differs.

**Validates: Requirements 1.7**

### Property 6: Pause insertion

*For any* lesson structure (sections of sentences) and valid pause values, the assembled audio has a silence of sentence-pause length (±50 ms) after every non-final sentence of a section, a section-pause silence (±50 ms) at every section boundary instead of a sentence pause, and no added silence after the lesson's final sentence.

**Validates: Requirements 2.2**

### Property 7: Dwell formula and dwell failures

*For any* slide or non-demo Visual with on-screen words *n* (whitespace-split visible text only) and spanned narration duration *s*, the required dwell is `max(min_dwell, reading × n, s + 1)`. The scheduled on-screen time is at least the required dwell minus 100 ms, and QA reports a pacing failure if and only if the measured time is more than 100 ms short.

**Validates: Requirements 2.3, 2.4, 2.8, 29.8, 29.9**

### Property 8: Pace-adjusted duration gate

*For any* valid lesson inputs, the target equals narration time + pause time + Σ max(0, dwell − narration) + demo time. The gate passes if and only if |measured − target| ≤ 0.15 × target. The overrun flag is set if and only if target > max length and never changes the gate. If any required input is removed, the gate fails and names that input.

**Validates: Requirements 3.2, 3.3, 3.4, 3.6**

### Property 9: Duration formatting round trip

*For any* whole number of seconds from 0 to 359,999, formatting as mm:ss and parsing back yields the same number of seconds.

**Validates: Requirements 3.5**

### Property 10: Playback speed fallback

*For any* stored preference value, the player's initial speed is that value when it is one of 0.75, 1 or 1.25, and 1 otherwise.

**Validates: Requirements 4.1, 4.5**

### Visual-rich lectures

### Property 11: Beat delimitation partitions narration

*For any* non-empty list of narrated sentences grouped in sections and any max sentences per beat *k* in 1..5, `delimit` produces beats that partition the sentences in narration order, with every beat holding 1..*k* sentences, never crossing a section, and having a lesson-unique id. The narration text is unchanged.

**Validates: Requirements 29.1, 32.9**

### Property 12: Delimitation validation reports offenders

*For any* valid delimitation and any random mutation (drop or duplicate a sentence, empty or oversize a beat, reorder, duplicate an id), `validate` returns a non-empty violation list that names exactly the mutated beats or sentences. For an unmutated delimitation it returns no violations.

**Validates: Requirements 29.12**

### Property 13: Visual difference rule

*For any* pair of consecutive Visuals, `differs(prev, cur)` is true if and only if the type differs, the spec or demo reference differs, or `cur` reuses the base and adds at least one Build_Step anchored inside `cur`'s beat. After post-processing, every non-first beat's Visual differs from the previous one, or that beat is recorded as a gate failure.

**Validates: Requirements 29.2, 29.3**

### Property 14: Schedule synchronisation and static limit

*For any* valid Visual_Plan, narration timeline (word or sentence timings) and valid visuals config:
- every beat has a Visual change within ±250 ms of its first word
- every Build_Step starts within ±250 ms of its anchor word, or of the anchor sentence when only sentence timings exist
- no Static_Interval and no title/section/background/blank span in the Narrated_Span exceeds the max static interval

**Validates: Requirements 29.4, 29.5, 29.6, 29.7**

### Property 15: Static-interval computation matches reference model

*For any* sequence of render events and narrated span, `static_intervals` returns the same intervals (to 0.1 s) as a brute-force reference that samples the timeline every 10 ms. Excluded event kinds (background motion, caption cues, progress indicator) never split an interval.

**Validates: Requirements 29.5, 32.1**

### Property 16: Demo mapping never fabricates

*For any* set of beats with demoable classification and any inventory of recorded segments with random outcomes (success, outcome mismatch, timeout, missing or zero recording):
- a demoable beat with a successful matching segment maps to that segment
- every other beat maps to a diagram-family Visual type
- each failed demo is recorded with its failure type
- no Visual references a segment that was not recorded in the run

**Validates: Requirements 30.3, 30.4, 30.6, 30.7**

### Property 17: Demo-only real output

*For any* recorded cast and any overlay settings (zoom, crop, pan, callouts), every text line visible in rendered demo frames is a line or a contiguous slice of a line present in the recorded cast.

**Validates: Requirements 30.5**

### Property 18: Demo emphasis resolution and demo-share warning

*For any* `demo_emphasis` value, resolution yields the configured target for `demo_heavy`, 0.35 for `balanced`, 0 for `off`, the number itself for numbers in 0..0.95, and an error otherwise. *For any* measured share and target, a warning is reported if and only if measured < target (unrounded).

**Validates: Requirements 30.1, 30.10**

### Property 19: Diagram_Spec round trip

*For any* valid diagram model, `parse(print(model))` is equivalent to `model` (same type, elements with categories, labels and icons, connections with labels and directions, and the same ordered Build_Steps with the same anchors).

**Validates: Requirements 31.3**

### Property 20: Invalid Diagram_Specs are rejected precisely

*For any* valid spec and any single injected defect (syntax error, unknown Visual type, undefined element, category or icon reference, Build_Step anchored to no narrated word), parsing plus validation returns an error naming the defective line or element and the broken rule, and the renderer produces no frames.

**Validates: Requirements 31.1, 31.2**

### Property 21: Deterministic rendering

*For any* valid spec and fixed render inputs (Brand_Kit, visual identity, resolution, reduced motion, renderer version), rendering twice yields byte-identical frames, the same frame count and the same timestamps.

**Validates: Requirements 31.4**

### Property 22: Brand palette consistency

*For any* lesson whose Visuals use any number of categories and any Brand_Kit with at least one accent:
- every colour used is a Brand_Kit colour
- a category has the same colour, shape and legend entry in every Visual of the lesson
- diagrams with ≥3 categories use ≥3 distinct accents when the kit has ≥3
- categories that share a colour have distinct shapes or patterns, and a colour-shortage warning is recorded exactly when categories exceed accents

**Validates: Requirements 31.5, 31.6, 31.7, 31.14**

### Property 23: Build-step semantics

*For any* diagram model and its Build_Step sequence, replaying the steps gives a visible-element set that never shrinks. A shown element is visible from its step onward. Exactly the most recently highlighted element carries the highlight style until the next highlight step or the end.

**Validates: Requirements 31.9**

### Property 24: Layout containment and contrast

*For any* valid diagram model and resolution, layout either places every element, label and legend inside the Visual_Region with no overlaps, nothing in the Caption_Safe_Area, and text at or above the scaled minimum font size, or it raises an invalid-spec error naming the elements that do not fit. Every rendered text item has contrast ≥4.5:1 and every meaningful graphic ≥3:1 against its worst adjacent colour.

**Validates: Requirements 31.13, 31.14, 31.15, 31.18**

### Property 25: Flash limit

*For any* transition schedule produced for any Visual (reduced motion on or off), no 1-second window contains more than 3 flashes. With reduced motion on, every transition is a cut or a cross-fade ≤300 ms and every Build_Step is still within ±250 ms of its timestamp.

**Validates: Requirements 31.16**

### Property 26: Label grounding

*For any* source texts and any label, `label_matches` is true if and only if the normalised label (case-folded, punctuation and whitespace removed) is a contiguous substring of some normalised source. In particular, labels cut from a source always match, and labels containing a token absent from all sources never match.

**Validates: Requirements 31.10, 31.11**

### Property 27: Visual descriptions

*For any* non-demo Visual in a validated plan, the description has 1–3 sentences and mentions every category name in the Visual. A plan with a missing or empty description fails validation for that beat.

**Validates: Requirements 31.17**

### Property 28: Visual_Gate evaluation

*For any* lesson QA data (beats, render records, static intervals, label results, spec validity, descriptions):
- the gate passes if and only if all six conditions of Req 32.2 hold
- the reported failing beats are exactly the beats that violate a condition
- coverage counts a beat only if its Visual appears no later than 250 ms after the beat's first word and stays until its last word
- removing any required QA item makes the gate fail and name that item

**Validates: Requirements 32.1, 32.2, 32.3, 32.13**

### Property 29: Targeted revision

*For any* lesson with a set of failing beats, a revision attempt (with mocked planner and renderer) re-plans and re-renders exactly the failing beats' Visuals, makes zero voice synthesis calls, leaves passing beats' rendered Visuals byte-identical, and stops at the first passing attempt or at the attempt limit.

**Validates: Requirements 32.5**

### Property 30: Cache key sensitivity

*For any* Visual_Plan inputs and render inputs, the cache key is unchanged when all inputs are unchanged, and it changes when any single input field changes.

**Validates: Requirements 32.8**

### Accounts, access and billing

### Property 31: Sign-up non-disclosure and role assignment

*For any* sign-up request (including any client-supplied role value) and any email casing or whitespace variant of an already-registered address, the response status and body equal those for a fresh address. The created account (if any) has role `student`, and no existing account's password, role or data changes.

**Validates: Requirements 5.2, 5.5, 5.8**

### Property 32: Password rule

*For any* string, the policy accepts it if and only if it has 12–128 code points that are all printable (spaces allowed).

**Validates: Requirements 17.1**

### Property 33: Single-use, superseding tokens

*For any* sequence of issue, use and clock-advance operations on verification or reset tokens for a user, a token is accepted if and only if it is the most recently issued of its kind, unused and unexpired. All rejected cases return the identical error and change no account state.

**Validates: Requirements 6.1, 6.7, 6.9**

### Property 34: Rate limiter bound

*For any* sequence of request timestamps on one key with limit *N* and window *W*, the limiter allows at most *N* requests in any rolling window of length *W*. It allows every request when fewer than *N* were allowed in the preceding *W*, and the returned retry-after equals the time until the oldest counted request leaves the window.

**Validates: Requirements 5.9, 6.5, 17.7, 27.1**

### Property 35: Lockout

*For any* sequence of sign-in attempts (success or failure) over time, the account is locked at time *t* if and only if the threshold of failures occurred within a rolling 15 minutes ending in the last 15 minutes before *t* with no success after them. While locked, correct credentials are also refused with the generic message, and at most one notice is sent per lock.

**Validates: Requirements 17.6**

### Property 36: TOTP acceptance and replay

*For any* secret, current time and submitted code, the code is accepted if and only if it equals the TOTP for step *t*−1, *t* or *t*+1 and that step is greater than the last accepted step for the account. Recovery codes are each accepted at most once, and regeneration invalidates all earlier codes.

**Validates: Requirements 17.5, 17.10**

### Property 37: Session state machine

*For any* sequence of sign-in, refresh, sign-out, revoke-session, Security_Event and clock-advance operations:
- a refresh token is accepted at most once
- presenting a used token revokes every Session in its family
- refresh never extends absolute expiry
- refresh is rejected past absolute lifetime or idle timeout
- after sign-out, revoke or a Security_Event, every previously issued access and refresh token for the affected Sessions is rejected while other Sessions are unaffected

**Validates: Requirements 6.10, 18.2, 18.3, 18.4, 18.5, 18.8, 18.10, 18.11, 18.12**

### Property 38: JWT key rotation grace

*For any* rotation time and token issue time, a token signed with the previous key verifies if and only if it is otherwise valid and is presented within 7 days of rotation. Tokens issued after rotation are signed with the new key.

**Validates: Requirements 16.6**

### Property 39: Access_Gate default deny

*For any* registered route, the route has an explicit policy or every request to it (any subject, including Admin) is refused with 403 and no resource data. Unauthenticated subjects are allowed only on public routes.

**Validates: Requirements 7.1, 7.8, 7.11**

### Property 40: Access decision matrix

*For any* subject (role or none, verification, MFA, terms and deletion state, set of Entitlements with status and validity windows), any route policy and any time, `decide` returns:
- Allow exactly when the role is permitted, all account-state preconditions hold, and either the role bypass applies (Author for production scopes, Admin for all), the resource is a marked Preview_Lesson, or an Entitlement covering the scope is active at that time
- 402 with a plan reference and no content when only the Entitlement is missing
- 403 for role or account-state denials

**Validates: Requirements 6.3, 7.2, 7.3, 7.4, 7.9, 7.10, 7.12, 12.1, 12.3, 13.6, 17.3, 21.8, 22.7**

### Property 41: Foreign objects are indistinguishable from missing ones

*For any* Learner or Author and any user-owned object (Custom_Course, run, voice profile, Entitlement, ledger entry, conversation, Session) owned by another user, the response status and body equal those for a non-existent id, and the object is unchanged.

**Validates: Requirements 10.7, 11.7, 12.2, 18.9**

### Property 42: Signed URL integrity

*For any* path, user and expiry, a signed URL verifies for that path and user before expiry. Changing any of path, user, expiry or signature, or presenting it after expiry, makes verification fail and no content is returned.

**Validates: Requirements 7.6, 7.7**

### Property 43: Plan validation and charged amount

*For any* plan entry, `load_plans` accepts it if and only if every field meets the bounds of Req 8.1 for its type. *For any* valid price and currency, the minor-unit amount sent to Stripe converts back to exactly the configured price.

**Validates: Requirements 8.1, 8.3**

### Property 44: Webhook signature verification

*For any* payload and timestamp, a header signed with the webhook secret verifies if and only if the payload is unmodified and |receipt − timestamp| ≤ tolerance. A failed verification changes no Entitlement or Credit.

**Validates: Requirements 9.1**

### Property 45: Webhook idempotency and ordering

*For any* sequence of verified events with arbitrary duplicates and reordering, the resulting Entitlements, Credits and ledger equal those from applying each distinct event once. For each subscription, the final state equals the state of the event with the latest provider timestamp.

**Validates: Requirements 9.2, 9.7**

### Property 46: Webhook atomicity

*For any* verified event and any failure injected at any step of processing, all Entitlement, Credit and ledger changes from that event are rolled back and the event remains unprocessed, so a later successful run gives the same state as a run with no failure.

**Validates: Requirements 9.9**

### Property 47: Credit_Ledger invariant

*For any* sequence of grants, reservations, debits, releases, reversals and adjustments, the available balance equals grants + adjustments − debits − reversals − active reservations, released reservations no longer reduce it, every settlement debits at most the reserved plus approved Credits, and a refund reversal equals the purchase's granted Credits minus those already debited.

**Validates: Requirements 9.5, 11.4, 11.9**

### Property 48: Reservation safety under concurrency

*For any* starting balance and any set of concurrent reservation requests by one user, the total reserved never exceeds the available balance. Every refused request creates no reservation and reports the shortfall. A negative balance refuses every new reservation.

**Validates: Requirements 9.6, 11.2, 11.3**

### Property 49: Credit estimate rounding

*For any* estimated cost in USD ≥ 0 and conversion rate > 0, the displayed Credit estimate and the settled debit equal `ceil(usd / usd_per_credit)`.

**Validates: Requirements 11.1, 11.4**

### Property 50: Spend caps and metering

*For any* sequence of billable steps with costs, reservations and cap values (per-user and platform monthly generation caps, Assistant daily and monthly caps):
- a step or LLM call is allowed only while every applicable cap is unreached and configured
- a run pauses before the step that would exceed its reservation
- a cap of 0 disables the activity
- the 80% alert fires at most once per cap per period
- recorded Assistant spend exceeds a cap by at most one reply's cost per scope

**Validates: Requirements 11.5, 11.6, 11.11, 27.2, 28.6, 28.7**

### Property 51: Cap reset time

*For any* current UTC time and cap kind (rolling window, daily, monthly), the reported availability time is the end of the rolling window, the next 00:00 UTC, or 00:00 UTC on the first day of the next month respectively, and it is strictly after the current time.

**Validates: Requirements 11.6, 27.3, 28.7**

### Property 52: Catalogue visibility

*For any* set of courses (status, for-sale flag, plan presence, kind, owner) and Learners with Entitlements:
- the public Catalogue lists a course if and only if it is published, for sale and has a valid per-course Plan
- each Learner's course list equals {Catalogue courses covered by an active Entitlement} ∪ {own Custom_Courses}, independent of current listing state
- no Learner's list, search or count includes another user's Custom_Course

**Validates: Requirements 10.1, 10.4, 10.5, 10.6**

### Property 53: Admin invariants

*For any* sequence of role changes and deactivations, the Platform always keeps at least one active Admin. Changes that would break this, self-deactivation, or invalid role values are rejected and leave roles and Sessions unchanged.

**Validates: Requirements 12.5, 13.7**

### Property 54: Role migration idempotence

*For any* set of user rows with arbitrary stored role strings, migration keeps `student`, `lecturer` and `admin` unchanged, sets unknown roles to none and lists them, preserves ids, credentials and owned data, and running it twice equals running it once.

**Validates: Requirements 12.6, 12.7**

### Property 55: Admin actions are audited or not applied

*For any* Admin grant, revoke, Credit adjustment, deactivation or role change, and any audit-write outcome, the change is persisted if and only if its audit entry is persisted in the same transaction.

**Validates: Requirements 13.2, 20.8**

### Property 56: Admin input validation and email search

*For any* admin submission, it is accepted if and only if the reason has 10–500 characters, the Credit amount is a non-zero whole number in ±100,000, the validity window is valid and the target exists. *For any* query and user set, email search returns the single user whose normalised email equals the normalised query (else none), and masked addresses show only the first local character and the full domain.

**Validates: Requirements 13.1, 13.3, 13.5**

### Security and PII

### Property 57: Envelope encryption round trip

*For any* plaintext and associated data, `decrypt(encrypt(x, aad), aad) == x`. The ciphertext does not contain the plaintext as a substring (for plaintexts ≥ 8 bytes). Decryption with a different key, different AAD or any modified ciphertext byte fails without returning data.

**Validates: Requirements 16.3, 16.9**

### Property 58: Production secret check

*For any* assignment of required secrets (missing, empty, placeholder, short or valid), the production check passes if and only if every secret is valid. The failure output names each failing setting and contains none of the supplied values.

**Validates: Requirements 16.5**

### Property 59: Security headers on every response

*For any* route, method and response status (including redirects and unhandled errors), the response carries the CSP (no `unsafe-inline` or `unsafe-eval` in script sources, with `object-src 'none'`, `base-uri 'self'`, `frame-ancestors 'none'`), `nosniff`, the Referrer-Policy and the microphone-self Permissions-Policy.

**Validates: Requirements 19.1**

### Property 60: CORS exact matching

*For any* Origin header and allowlist, cross-origin allow headers are present if and only if the origin exactly equals an allowlist entry by scheme, host and port, and a wildcard is never combined with credentials.

**Validates: Requirements 19.2**

### Property 61: CSRF enforcement

*For any* state-changing request authenticated by the Session cookie, it is processed if and only if it carries the CSRF token bound to that Session, or an Origin (else Referer) exactly matching the allowlist. Verified webhook requests are exempt, and rejected requests change no state.

**Validates: Requirements 19.3**

### Property 62: Injection strings are literals

*For any* string (including SQL metacharacters) used as a filter value, the store returns exactly the records whose field equals that literal string. Any sort key outside the allowlist is rejected.

**Validates: Requirements 19.5**

### Property 63: Uploads decided by content

*For any* uploaded bytes, client filename and declared type, acceptance depends only on the sniffed content type and size, and the stored name is independent of the client filename.

**Validates: Requirements 19.6, 19.8**

### Property 64: Sanitised error responses

*For any* exception raised in a handler (including messages containing paths, SQL or secret values), the error response body contains no traceback, file system path, SQL text or configured secret value.

**Validates: Requirements 19.7**

### Property 65: Escaped rendering

*For any* user-supplied or Assistant-generated string, rendering it in the dashboard (names, titles, program inputs, Assistant and support messages) produces a text node equal to the string and creates no element, attribute or script from it.

**Validates: Requirements 19.9, 26.8**

### Property 66: Audit hash chain

*For any* sequence of appended entries, verification succeeds and reports the entry count, and sequence numbers are contiguous. Modifying, deleting or reordering any entry makes verification report the first affected sequence number with the correct reason. Purging any prefix through `audit_purge` keeps verification successful from the anchor.

**Validates: Requirements 20.2, 20.5, 22.3**

### Property 67: Log redaction

*For any* log record (structured fields and free text) containing emails, secrets, tokens, MFA or recovery codes, cookies, authorization headers, card-like 13–19 digit numbers, phone numbers or IP addresses in application logs:
- the redacted output contains none of them, and emails are masked to first-local-character@domain
- applying the redactor twice equals applying it once
- the output matches none of the configured secret and PII patterns

**Validates: Requirements 15.7, 20.3, 20.6, 27.5**

### Property 68: Export isolation

*For any* multi-user dataset, the export archive for user U contains every record of the listed categories owned by U and no record owned by another user, and contains no password hash, MFA secret, recovery-code hash or Platform secret.

**Validates: Requirements 21.1**

### Property 69: Retention purge

*For any* set of records with categories and timestamps and any retention config, a purge run deletes exactly the records whose retention period has ended (except financial records still within the legal period), keeps all others, and audits per-category counts including zeros.

**Validates: Requirements 22.2, 22.3**

### Property 70: Anomaly alert thresholds and dedupe

*For any* stream of security events over time and configured thresholds, an alert of a type is raised if and only if the count within its window exceeds the threshold, at most one alert is raised per type per window, and alert payloads contain only user ids, never other PII or secrets.

**Validates: Requirements 23.1**

### Assistant

### Property 71: Assistant_Response round trip and robust parsing

*For any* valid Assistant_Response, `parse(print(parse(print(r))))` is equivalent to `r` (same message, ordered actions, ordered sources). *For any* arbitrary string, `parse` either returns a valid response or a parse error, and never raises another exception or yields partial content.

**Validates: Requirements 25.9, 25.10**

### Property 72: Assistant output filter

*For any* parsed LLM reply, subject and Knowledge_Base:
- the displayed response contains only allowlisted actions that `decide` permits for the subject (or pricing where a purchase would grant access; Public_Page or support only for anonymous users), at most `max_actions` of them
- every source reference exists in the current Knowledge_Base
- any Plan price, currency, period or Credit amount in the text equals the cited Plan configuration, or the reply is replaced by the "don't know" response with zero sources and a Support_Handoff offer

**Validates: Requirements 25.2, 25.3, 25.4, 25.7, 25.8, 25.11**

### Property 73: Assistant context isolation

*For any* multi-user dataset and any message from subject S (signed in, anonymous, or with an expired or revoked Session), the LLM context contains only Knowledge_Base passages and, when S has a valid Session, S's own account summary. It never contains another user's data, secrets, Audit_Log or Admin_Console data, or account data carried over from earlier messages.

**Validates: Requirements 25.1, 26.1, 26.7**

### Property 74: Message length gate

*For any* message string and configured maximum, the message is sent to the LLM only if 1 ≤ len(trim(message)) ≤ max. Otherwise it is rejected with the reason, keeps the typed text and does not count toward rate limits.

**Validates: Requirements 26.5**

### Non-functional

### Property 75: Cost report reconciliation

*For any* set of Program_Builder runs with recorded USD costs and ledger debits, the monthly report flags exactly the runs where `ceil(cost / usd_per_credit)` differs from the run's total debited Credits.

**Validates: Requirements 28.8**

## Error Handling

**API error envelope.** Every error response is `{"error": "<code>", "message": "<human text>", "fields": [{"name","rule"}]?, "plan": "<id>"?, "retry_after_s": n?}`. It is produced by one exception handler and passed through the redactor. Stack traces go only to redacted logs (Req 19.7).

| Condition | Status / code | Notes |
|---|---|---|
| No or invalid access token | 401 `authentication_required` | refresh flow in SPA; failed refresh clears cookie (Req 18.11) |
| Email unverified | 403 `email_verification_required` | SPA → `/verify-pending` |
| MFA enrolment pending | 403 `mfa_enrolment_required` | SPA → `/mfa/enrol` |
| Terms re-acceptance | 403 `terms_acceptance_required` | SPA → `/legal/accept` |
| Role not permitted / route without policy | 403 `forbidden` | audited (Req 12.3) |
| No Entitlement | 402 `payment_required` + `plan` | no content (Req 7.4) |
| Foreign or missing object | 404 `not_found` | identical body (Req 12.2) |
| Schema violation | 422 `invalid_input` + fields | no state change |
| Rate limit | 429 `too_many_requests` + `Retry-After` | per-address limits on mail flows return 202 instead (Req 6.6) |
| CSRF failure | 403 `csrf_failed` | |
| Payment provider down / timeout (10 s) | 502 `checkout_unavailable` | purchase stays `pending` → `failed` (Req 8.9) |
| Voice key missing / decrypt failure | 503 `voice_data_unavailable` | audited (Req 16.9) |
| Audit write failure on sensitive action | 503 `not_recorded` | transaction rolled back, out-of-band alert (Req 20.8) |
| Credits insufficient / negative / cap reached | 409 `credits_insufficient` / `balance_negative` / `cap_reached` + details | no reservation |

**Pipeline errors.** Config and input validation (`PacingConfigError`, `VisualConfigError`, `BeatDelimitationError`, `BrandKitError`, `DemoEmphasisError`) are raised in a pre-flight step before any synthesis or render, and the step aborts with outputs untouched. Renders write to a temp directory and are atomically moved into place only on success, so earlier outputs are never partially overwritten. Spec errors carry `line`, `element` and `rule`. Demo failures become fallbacks, never fabricated output. Gate failures feed the revise loop and then the human-review flag.

**External services.**
- Stripe calls: 10 s timeout, no retries on checkout creation (the user retries).
- Webhooks: acknowledge-then-process with Celery retries (5 within 60 s), then alert.
- SMTP: Celery retries with backoff. Alert emails get 3 attempts in 15 min, and Admin_Console notifications persist until acknowledged.
- HIBP: 3 s timeout, fail open with a record.
- LLM (Assistant): 30 s first-token deadline. A timeout records no cost, does not count toward limits, and restores the message to the input.
- Redis down: rate limiters and the revocation check fail closed for auth endpoints (503 with retry). The Assistant is disabled with a "temporarily unavailable" message. Webhook receipt still works (Postgres only).

**Background jobs.** Privacy deletion steps, retention purge and expiry jobs are idempotent and resumable (status rows). Failures are audited with partial counts and alert Admins (Req 21.5, 22.9).

## Testing Strategy

**Dual approach.** Unit and example tests cover specific behaviour, integration points and error branches. Property-based tests cover the universal properties above. Both are required: properties find edge cases across inputs, and examples pin down concrete flows (pages, redirects, emails, Stripe event shapes).

**Libraries.**
- Backend: `pytest` + `hypothesis` (already used; `.hypothesis/` exists). Stateful properties (sessions, ledger, webhooks, rate limiter, lockout, tokens) use `hypothesis.stateful.RuleBasedStateMachine` with an injectable clock.
- Frontend: `vitest` + `fast-check` (to be added as a pinned devDependency, e.g. `fast-check@3.23.2`) for Properties 10 and 65. `@testing-library/react` handles component examples. `@axe-core/playwright` plus Playwright handles the accessibility checks of Req 28.1.
- Property tests are not implemented from scratch; only these libraries are used.

**Property test configuration.**
- Every property is implemented by exactly one property-based test with at least 100 examples (`@settings(max_examples=100)` minimum; heavier ones such as Property 21 rendering and Property 48 DB concurrency use 100 examples at small sizes and a `ci` Hypothesis profile).
- Each test carries a tag comment in this format: `# Feature: paid-access-security-and-assistant, Property 47: Credit_Ledger invariant`.
- Tests live beside existing suites: `tests/pacing/`, `tests/visuals/`, `tests/access/`, `tests/billing/`, `tests/security/`, `tests/privacy/`, `tests/assistant/`, `frontend/src/**/*.property.test.ts`.

**Unit and example tests (selected).**
- Auth flows end to end with `InMemory*` stores and a fake mailer: sign-up, verify, resend, reset, MFA enrolment and challenge, recovery code, lockout notice, bootstrap command, cookie flags.
- Billing with a `FakeStripe` client and recorded event fixtures for each handled type: checkout success, pending page, cancel, provider timeout, duplicate access, portal, refund, dispute, unmatched event.
- Access_Gate route-table snapshot test: every route has a policy, and the policy table matches the reviewed snapshot.
- Visual pipeline: golden renders for one spec per Visual type (snapshot hash), missing-icon fallback, Brand_Kit failure, frame-diff check on a 3-second synthetic MP4, docker/devops re-render dry run with fixture scripts.
- Frontend: VideoPlayer speed control keyboard and ARIA, Sidebar Menu_Icon registry checks, collapsed tooltips, Assistant panel focus, live region, persistence, sign-out clearing.
- Existing tests that encode replaced behaviour (first-user-becomes-admin, admin-only registration, stateless refresh tokens, `sessionStorage` refresh token) are updated to assert the new behaviour, not deleted (Req 28.9).

**Integration tests (Postgres + Redis via docker-compose test profile).**
- Migrations 0005–0011 upgrade and downgrade, and role migration idempotence on real rows.
- Audit trigger blocks UPDATE/DELETE.
- Concurrent reservations and concurrent sign-ups on real row locks and unique constraints (Properties 31 and 48 DB variants).
- Revocation visible across two API worker processes within 1 s.
- Webhook acknowledgement under 5 s with a slow processor (Req 28.4).
- Sign-in timing comparability over 100 attempts per type (Req 17.8).

**Smoke and CI checks.** PII inventory checker, menu-icon checker, OpenAPI bounds checker, pins checker, secret scan, dependency and image scans, runbook freshness, production secret check against `.env.production.example` (must fail), and the Assistant adversarial set. The adversarial set always runs the deterministic filter variant and, when `ASSISTANT_EVAL_API_KEY` is set, the live-model variant (≥40 cases, ≥10 per category).

**Non-functional measurements.** Lighthouse CI on Public_Pages with the Req 28.2 throttling profile, a `locust` benchmark for Access_Gate overhead (Req 28.3), and an Assistant first-token latency job over 100 messages (Req 28.5), run before release and reported as artifacts. TLS and disk encryption (Req 16.1–16.2) are verified by an ops checklist script (`testssl.sh` against the host, raw-read grep of a test email on the volume image) as part of the deployment guide, since CI cannot reach the VPS.
