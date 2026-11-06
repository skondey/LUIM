# Author Voice, Video Quality, Hands-On Demos, Assistant and Course Editing Bugfix Design

## Overview

This design fixes eight defects (C1–C8 in `bugfix.md`). It focuses on the four found in the latest local test: C5, C6, C7 and C8.

- **C5 (author voice on existing courses).** `kondeysvoice` v1 must narrate both programs. Docker is re-narrated. DevOps is narrated for the first time, because it has no audio today. A run whose profile is unusable stops before rendering instead of producing silent videos.
- **C6 (talk-only hands-on lessons).** Hands-on lessons must contain real recorded demos, and install lessons must show the real install in a clean sandbox or VM. A hands-on lesson that cannot get a real demo fails a new demo-presence gate instead of being published talk-only. The re-render path can (re)record demos for existing courses.
- **C7 (Assistant widget).** The panel must really hide when closed or minimised, and every control must work. The Assistant must answer from the Knowledge_Base even without an embedding key.
- **C8 (no editing after creation).** The owner or an Admin can change a course's voice, and add lessons, sections or content. Only the changed parts are regenerated, under the same consent, credit-cap, QA, RBAC and audit rules as generation.

C1–C4 were specified earlier. Code already in the repo addresses parts of them: the attestation route, `video.demo.*` pacing, `demo_render.py`, background modes and tool icons. Their exploration tests confirm what is still broken (C2's capture constraints and missing high-pass/de-click are), and implementation covers only the remaining gaps.

Fix strategy: make every silent downgrade explicit and blocking, so there is no silent narration skip, slide fallback or demos-stage skip for hands-on lessons. Reuse the existing pipelines (`voice-apply`, `visuals rerender`, `force_scripts`, run resume with a lesson filter) behind owner/Admin API endpoints rather than building new generation paths.

## Glossary

- **Bug_Condition (C)**: the union C1 ∪ … ∪ C8 of the bug conditions in `bugfix.md`. An input in C triggers one of the defects.
- **Property (P)**: the expected behaviour for inputs in C (`bugfix.md` 2.x).
- **Preservation**: the behaviour for inputs outside C that must not change (`bugfix.md` 3.x).
- **F / F'**: the code before / after the fix.
- **Hands_On_Lesson**: a lesson with `type = hands-on` (`spec/course.json`), or a script with `technical: true` and `physical_skill: false`.
- **Demoable_Beat**: an Explanation_Beat the Visual_Planner classifies as showable in a real terminal or browser (parent Req 30.3).
- **Demo-presence gate**: a new Quality_Gate. A Hands_On_Lesson with Demoable_Beats passes only if its rendered EDL has at least one `screen_capture` entry from a real recording, and not every Demoable_Beat fell back.
- **Install sandbox**: a sandbox image in which the tool the lesson installs is not preinstalled, with network egress limited to an allow-list of official package hosts.
- **`voice-apply`**: the CLI command `ddi voice-apply --voice NAME --course SLUG` (`ddi_ai/cli/main.py`). It resumes a course's latest run from EXECUTE with a new voice profile.
- **`visuals rerender`**: `ddi_ai/visuals/rerender.py`. It re-renders existing courses from stored scripts and narration (parent Req 32.9/32.10).
- **`StageSkipped`**: the exception `ddi_ai/orchestrator/stages.py` raises to skip a stage with a warning (missing Docker or ffmpeg).
- **Panel**: `frontend/src/assistant/Panel.tsx`, the Assistant panel element.
- **Course edit**: any change to an existing course made through `PATCH /api/courses/{slug}` or the new endpoints of this design.

## Bug Details

### Bug Condition

The bug manifests whenever any of the eight per-defect predicates holds. C5–C8 are the newly reported defects.

- **C5.** The voice the author chose is not on the course: Docker uses the stock Piper voice, and DevOps has no audio, because its run skipped narration and still rendered silent videos.
- **C6.** A Hands_On_Lesson renders with no real `screen_capture` segment. Either its script planned the demo as a slide, or the demo recording was skipped, failed or never planned.
- **C7.** The Assistant panel is displayed whatever its state, and KB search fails without an embedding key.
- **C8.** No endpoint or page accepts a voice change or a content addition.

**Formal Specification:**

```
FUNCTION isBugCondition(X)
  INPUT: X, a tagged input: Enrolment | AudioCapture | LessonRender | DemoRender
         | CourseVoiceState | HandsOnRender | AssistantInteraction | CourseEditRequest
  OUTPUT: boolean
  RETURN C1(X) OR C2(X) OR C3(X) OR C4(X) OR C5(X) OR C6(X) OR C7(X) OR C8(X)
END FUNCTION

FUNCTION C1(X)  // enrolment
  RETURN X is Enrolment AND X.source = upload AND X.enrolling_user = X.speaker
         AND consentSignedInForceOwnedBy(X.consent, X.enrolling_user) AND X.clips_approved
END FUNCTION

FUNCTION C2(X)  // capture noise
  RETURN X is AudioCapture AND X.source IN {microphone, upload}
END FUNCTION

FUNCTION C3(X)  RETURN X is LessonRender END FUNCTION
FUNCTION C4(X)  RETURN X is DemoRender AND X.kind IN {terminal, browser} END FUNCTION

FUNCTION C5(X)  // author voice on existing courses
  RETURN X is CourseVoiceState
         AND X.profile.name = "kondeysvoice" AND X.profile.version = 1
         AND X.profile.status = active
         AND X.course IN {docker, devops}
         AND (X.course.narrator != X.profile OR NOT hasNarrationAudio(X.course))
END FUNCTION

FUNCTION C6(X)  // talk-only hands-on lesson
  RETURN X is HandsOnRender
         AND isHandsOnLesson(X.lesson)
         AND (count(X.plan.demoable_beats) >= 1
              OR X.lesson.demo.steps != []
              OR hasTerminalOrBrowserSamples(X.script, sections = {concept, demo}))
         AND count(e IN X.edl.entries WHERE e.render = screen_capture
                   AND e.clips[*].source IS a real recording) = 0
END FUNCTION

FUNCTION C7(X)  // Assistant widget
  RETURN X is AssistantInteraction
         AND X.widget_rendered
         AND (X.panel_state IN {closed, minimised}
              OR X.control IN {launcher, close, minimise, send, reply_action,
                               source_link, support_form_control, escape_key})
END FUNCTION

FUNCTION C8(X)  // course editing
  RETURN X is CourseEditRequest
         AND courseExists(X.slug)
         AND X.actor IN {owner(X.slug), Admin}
         AND X.change IN {change_voice, add_lesson, add_section, add_lesson_content}
END FUNCTION
```

### Examples

- **C5, Docker.** `storage/courses/docker/narration/narrator.json` records `{"kind": "stock", "provider": "piper", "voice_id": "en_US-lessac-medium"}`. Expected after the fix: `kondeysvoice` v1, with the synthetic-voice disclosure and watermark.
- **C5, DevOps.** `storage/courses/devops/` has no `narration/` folder. `videos/s01e01.edl.json` has `"narration": false` and the warnings "narration missing; rendering a silent video on the script timeline" and "no narration audio, so no captions were generated". Expected: every lesson narrated in `kondeysvoice`, with captions and transcript, passing QA.
- **C6, "Installing Docker".** In `docker/spec/course.json`, `s01e03` is `type: hands-on` with demo `{"kind": "worked_example", "rationale": "installers vary by OS and cannot be run in a sandbox", "requires_sandbox_execution": false}`. `scripts/s01e03.json` has every section `shot: slide`; `shot_03` (`section: demo`) says "this shot is a set of slides and a terminal illustration, not a recording of a live installation". The script has no `demo_policy` stamp. `videos/s01e03.edl.json` has only `render: slide` entries, and `demos/` has no `s01e03` folder. Expected: a recorded install of Docker Engine in a clean Linux sandbox (repository setup, package install, then `docker --version` and `docker info`), narrated step by step.
- **C6, edge case.** Seven Docker lessons have `demos/` folders (`s02e01`, `s02e03`, `s03e02`, `s04e02`, `s04e03`, `s04e04`, `s06e03`). The other hands-on lessons have none. No `qa/<id>.visual_plan.json` exists for any Docker lesson, because `visuals.enabled` is `false` in `config/base.yaml`.
- **C7.** On page load the Panel is visible though `open = false`. Clicking "Close panel" sets `open = false`, but the panel stays. Clicking Send returns `503 assistant_unavailable` in dev when no embedding key is set, so every message shows "temporarily unavailable".
- **C8.** `PATCH /api/courses/docker {"voice_profile_id": "<uuid>"}` returns 422, because `CourseUpdateRequest` has `extra="forbid"`. No endpoint adds a lesson or section.

## Expected Behavior

### Preservation Requirements

**Unchanged Behaviors:**
- Consent, revoke, live verification, enrolment for another speaker, RBAC, synthesis audit and rate limits (3.1–3.6)
- Demos show only commands that ran and their real output, and real Playwright frames. Overlays are presentation only (3.7, 3.8, 3.18).
- Brand-kit-only colours, fonts, logos and brand facts. No invented prices, contacts or brand details (3.9).
- Existing quality gates and accessibility gates (3.10); Visual_Gate rules (parent Req 32)
- Cache reuse on resume, re-narration and edit (3.11); watermark and disclosure (3.12)
- The stock voice where no profile is named (3.15), and the narration fallback chain with a warning where it applies today (3.13)
- The Demo_Share warning for lessons that have real demos (3.16); no Demo_Share target for concept and physical-skill lessons (3.17)
- Sandbox security defaults (3.19); `demo_emphasis` resolution (3.20)
- Assistant context isolation, authentication, rate limits, cost caps, redaction, SafeText and safe routes (3.21); non-modal panel behaviour (3.22)
- The existing metadata PATCH (3.23); learner entitlements and published lessons during edits (3.24); Custom_Course metering (3.25)

**Scope:**
Every input for which `isBugCondition` is false must behave exactly as before. This includes:
- Concept, project and physical-skill lessons, and their renders
- Hands-on lessons that already have at least one real recorded demo segment (except for the rendering polish C3/C4 cover)
- Runs that use the stock voice, or an active profile whose consent covers the course
- The Assistant's server-side guard, context building and reply parsing when the embedding provider is configured
- Metadata-only course edits
- All learner-facing access checks and payments

## Hypothesized Root Cause

### C1–C4 (status check first)

1. **C1 is largely implemented.** `voice.verification.mode: attestation` is the default (`config/base.yaml`). `POST /api/voice/profiles/{id}/attest` and the `attest_own_voice` flag on upload approval and microphone enrolment exist (`ddi_ai/api/routers/voice_verification.py`, `voice_upload.py`, `frontend/src/api/voice.ts`). The `voice_verification` router is included in `ddi_ai/api/routers/__init__.py`. Remaining risk: the Verify page still calls the challenge route in attestation mode, or misreports its 409/503 as `Not Found`.
2. **C2 is open.** `frontend/src/audio/useMicrophone.ts` requests `echoCancellation: false, noiseSuppression: false, autoGainControl: false` ("raw signal is preferred"). Noise-floor estimation exists (`frontend/src/audio/levels.ts`), but it runs during recording rather than as a pre-roll check. `ddi_ai/voice_engine/preprocessing.py` has no high-pass or de-click step.
3. **C3 and C4 are partly implemented.** `video.backgrounds`, `video.demo.*` pacing (`typing_cps: 14`), `ddi_ai/video_pipeline/demo_render.py` (window chrome, prompt, tool icons) and `min_font_px` exist. What remains is confirmed by the exploration tests.

### C5: author voice on existing courses

1. **No API path; the CLI only.** `ddi voice-apply` exists and resolves names through `match_voice_profile` (single active profile by name). Nothing in the app exposes it, so the user can't apply `kondeysvoice` from the UI. Version matching (`v1`) is not part of the name lookup.
2. **Silent narration skip.** In `ddi_ai/orchestrator/phases.py` (around line 810–856), an unusable profile logs `narration skipped` and sets `execute["narration"] = {"skipped": True}` unless `voice.required` is true. The videos stage then renders silent videos (`VideoProducer` warning "narration missing; rendering a silent video"). This is the most likely reason DevOps has no voice: its run named a profile that wasn't active or covered by consent at the time.
3. **Re-render cannot narrate.** `ddi_ai/visuals/rerender.py::load_inputs` requires `narration/<id>.wav`, so `visuals rerender --course devops` skips every DevOps lesson (Req 32.15). DevOps must go through narration (`voice-apply`, resume from EXECUTE) first.
4. **The dev provider is `fake`.** `config/profiles/dev.yaml` sets `voice.engine_provider: fake`. A profile cloned in dev synthesises a sine tone (`ddi_ai/voice_engine/providers/fake.py`). If `kondeysvoice` was enrolled under the dev profile, it has no real clone. Nothing refuses to narrate a course with a `fake` provider voice outside tests.

### C6: talk-only hands-on lessons

1. **Scripts predate the demo policy and are reused.** `Scriptwriter._prepare` (`ddi_ai/agents/scriptwriter.py`) upgrades `worked_example`/`slides`/`none` to `screen_capture` for technical lessons. The stored Docker scripts have no `demo_policy` stamp, though, so they were written before that rule, and they are reused unless `force_scripts` is set (`phases.py::_demo_policy_stale`). The `voice-apply` and `visuals rerender` paths reuse scripts by design (2.17, parent 32.9), which keeps `s01e03` talk-only.
2. **Install lessons are excluded on purpose.** The Curriculum_Architect wrote `rationale: installers … cannot be run in a sandbox` and `requires_sandbox_execution: false`. The sandbox spec `sandboxes/s01e03.json` says "In this sandbox Docker is already installed". Even an upgraded script would only demo `docker --version`, never the install. No install sandbox type exists, and `sandbox.network_enabled: false` blocks package downloads.
3. **Silent skips and fallbacks.** Several layers degrade without blocking:
   - `demos_stage` raises `StageSkipped("Docker is unavailable; demos not recorded")`, and `execute.fail_on_stage_error: false` turns that into a warning.
   - `VideoProducer` renders a `screen_capture` section with no recording as a slide with `fallback = "no recorded screen capture …"` (`ddi_ai/agents/video_producer.py` around line 456).
   - `DemoEngineer._derive_setup` catches `LLMError`, including `LLMConfigError` (a subclass), and returns `None` with a warning (`ddi_ai/agents/demo_engineer.py` around line 893). So a missing LLM key quietly removes the off-camera setup, and dependent commands then fail or get skipped.
   - `VisualLessonHooks.record_demos` and `rerender_lesson` catch every recording exception and fall back to diagrams (`ddi_ai/visuals/pipeline.py`, `rerender.py`).
4. **The visual pipeline is off.** `visuals.enabled: false` (`config/base.yaml`), so no Visual_Plan, Demoable_Beat classification or Demo_Share QA runs for these courses. The slide pipeline produced the EDLs.
5. **No gate for 0% demo.** `DemoShareWarning` (`ddi_ai/visuals/demo_share.py`) is "reported in the QA report only; it never fails the lesson's Quality_Gates" (parent Req 30.10). Nothing distinguishes "below target" from "no demo at all".
6. **The re-render recorder has no setup planner.** `visual_rerender_hooks(demo_recorder="auto")` builds `DemoEngineer(storage, sandbox_config=config.sandbox)` without `llm`, so off-camera setup is never derived on re-render. It also falls back to read-only when `docker_available()` is false, without blocking.

### C7: Assistant widget unresponsive

1. **The `hidden` attribute is overridden by Tailwind `flex`. This is the primary cause.** The Panel root is `<div hidden={!visible} className="fixed … flex … flex-col …">`. In Tailwind 3.4.15, preflight's `[hidden]` rule and the `.flex` utility have equal specificity, and utilities come later. So `display: flex` wins, the panel is always on screen, and close and minimise change only state. jsdom loads no CSS, which is why `Assistant.test.tsx` passes (Testing Library treats `hidden` as hidden).
2. **KB search needs an embedding key.** `_wire_assistant` (`ddi_ai/api/wiring.py`) always builds a `PgVectorRAGStore` with `build_embedder(config)`, which is LiteLLM/OpenAI unless `rag.embedder: hashing`. Indexing fails at startup ("Knowledge_Base indexing failed (LLMConfigError)"). Every `build_context` → `store.search` then fails, so `prepare` returns `503 assistant_unavailable`. The scripts' retriever falls back to lexical search; the Assistant has no such fallback.
3. **Secondary dev failure modes are possible.** A Redis outage makes the rate limiter refuse (503). The Vite proxy streams SSE without buffering, and no GZip middleware is installed, so this is unlikely to be the cause.
4. **CSP is ruled out for dev.** `ddi_ai/security/headers.py` sets `script-src 'self'; style-src 'self'` on API responses only. In dev, Vite serves the HTML, and React sets styles through the CSSOM, so the CSP does not block clicks.

### C8: no editing after creation

1. **PATCH is metadata-only.** `CourseUpdateRequest` (`ddi_ai/api/routers/courses.py`) allows `title`, `subtitle`, `description`, `level`, `language` with `extra="forbid"`. `frontend/src/pages/EditCoursePage.tsx` edits only those fields.
2. **No content endpoints.** Lesson and section additions have no route. Generation is whole-program (`POST /api/courses/generate`, `POST /api/programs/...`). The orchestrator already supports `--lessons` filters and resume from a phase.
3. **Edits are not audited.** `update_course` only calls `logger.info`. The Audit_Log (`ddi_ai/security/audit.py`) is not written.
4. **Ownership is not checked on PATCH.** The route requires `STUDIO` but compares no owner. New edit routes must check the owner or Admin (2.34). Whether to tighten the existing PATCH is an open question.

## Correctness Properties

Property 1: Bug Condition - Voice, demos, Assistant controls and course editing behave as specified

_For any_ input X where isBugCondition(X) holds, the fixed system F' SHALL produce the expected behaviour of `bugfix.md` 2.1–2.34:
- C1: a self-enrolled, consented, approved upload is cloned and active after attestation.
- C2: capture and cleanup apply the specified constraints and filter chain.
- C3 and C4: renders apply the visual identity, demo styling, pacing and legibility rules.
- C5: `docker` and `devops` are narrated in `kondeysvoice` v1, DevOps fully for the first time, and unusable profiles stop the run before any silent render.
- C6: every Hands_On_Lesson either contains a real recorded `screen_capture` segment (install lessons show the real install in a clean sandbox or VM) or fails the demo-presence gate with a named reason and stays unpublished.
- C7: a closed or minimised panel is not displayed, every control performs its action by mouse and keyboard, Escape closes, focus returns to the launcher, and messages get an answer without an embedding key.
- C8: the owner or an Admin can change the voice (with consent and credit-cap checks and no stock fallback) and add content (only new parts generated, QA re-run). Every edit is audited, and non-owners are refused.

**Validates: Requirements 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8, 2.9, 2.10, 2.11, 2.12, 2.13, 2.14, 2.15, 2.16, 2.17, 2.18, 2.19, 2.20, 2.21, 2.22, 2.23, 2.24, 2.25, 2.26, 2.27, 2.28, 2.29, 2.30, 2.31, 2.32, 2.33, 2.34**

Property 2: Preservation - Behaviour outside the bug conditions is unchanged

_For any_ input X where isBugCondition(X) does NOT hold, the fixed system SHALL produce the same result as the original system. This preserves:
- consent, verification, revoke and RBAC outcomes
- real-output-only demos and the per-beat demo fallback in lessons that have other real demos
- the Demo_Share warning without a gate failure when a real demo exists
- no Demo_Share target for concept and physical-skill lessons
- brand-kit-only styling, existing quality and accessibility gates, and cache reuse
- the stock-voice path and sandbox security defaults
- Assistant context isolation, authentication, limits and SafeText rendering
- metadata-only course edits, learner entitlements and Custom_Course metering

**Validates: Requirements 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7, 3.8, 3.9, 3.10, 3.11, 3.12, 3.13, 3.14, 3.15, 3.16, 3.17, 3.18, 3.19, 3.20, 3.21, 3.22, 3.23, 3.24, 3.25**

## Fix Implementation

### Changes Required

Assuming the root cause analysis is correct. C1–C4 changes are limited to whatever their exploration tests still show as failing.

**C1: `frontend/src/pages/*Verify*`, `ddi_ai/api/routers/voice_verification.py`**
1. In attestation mode, the Verify page shows the attestation checkbox instead of "Get phrase". In live mode, error mapping shows the route's specific 409/503 messages.

**C2: `frontend/src/audio/useMicrophone.ts`, `frontend/src/components/VoiceEnrollmentMicrophone.tsx`, `ddi_ai/voice_engine/preprocessing.py`**
1. Request `noiseSuppression`, `echoCancellation` and `autoGainControl` set to true, `channelCount: 1` and `sampleRate: 48000`. Report `track.getSettings()`.
2. Add a 2–3 s silent pre-roll noise-floor measurement, with guidance above `NOISE_FLOOR_WARN_DBFS`, before recording starts.
3. Add `HighPassStep` (e.g. 80 Hz) and `DeClickStep`. Order: mono → resample → high-pass → denoise → de-click → trim → VAD → normalise. Show the per-clip and overall quality score.

**C3/C4: `ddi_ai/video_pipeline/slides.py`, `ddi_ai/video_pipeline/demo_render.py`, `ddi_ai/agents/video_producer.py`**
1. Close any gaps the exploration tests report (layout variety, progress indicator, lower-thirds, cursor and command highlight, zoom to `min_font_px`, icon licence records). All colours come from the brand kit.

**C5: `ddi_ai/orchestrator/phases.py`, `ddi_ai/cli/main.py`, `ddi_ai/api/routers/courses.py`, `ddi_ai/voice_engine/providers/registry.py`**
1. **Fail fast on an unusable voice.** When a run names a profile that is unusable, the narration phase raises `VoicePhaseError` (as with `voice.required: true`) before the videos stage. The stock-voice path (3.15) is unchanged.
2. **Refuse the fake provider outside tests.** Narration with a profile whose provider is `fake` fails unless `config.profile == "test"`, with the message "re-enrol with ElevenLabs/XTTS".
3. **Name and version lookup.** `match_voice_profile(profiles, name, version=None)` accepts `kondeysvoice@1` or `--voice-version 1`. The same resolver backs the new API endpoint (C8.1).
4. **Full narration for DevOps.** `voice-apply` (and the API equivalent) resumes from EXECUTE. Lessons with no audio are narrated like the rest (the narration fingerprint changes with the voice). Captions and transcripts are generated from the new audio, and `narrator.json` is written.
5. Wire the existing `credit_check` hook (`ddi_ai/voice_engine/narration.py`) to the ElevenLabs credit cap for these runs (2.19).

**C6: `ddi_ai/agents/curriculum_architect.py`, `ddi_ai/agents/scriptwriter.py`, `ddi_ai/agents/sandbox_builder.py`, `ddi_ai/agents/demo_engineer.py`, `ddi_ai/orchestrator/stages.py`, `ddi_ai/agents/video_producer.py`, `ddi_ai/agents/qa_critic.py`, `ddi_ai/visuals/demo_share.py`, `ddi_ai/visuals/rerender.py`, `config/base.yaml`**
1. **Install lessons become recordable.** For lessons whose outcome or steps are install or setup steps on a sandbox-capable OS (Linux), the Curriculum_Architect keeps `screen_capture` with `requires_sandbox_execution: true` and `sandbox_kind: install`. The Sandbox_Builder emits an install sandbox spec:
   - a clean base image (e.g. `ubuntu:24.04`) without the tool
   - egress limited to an allow-list (`download.docker.com`, the distro mirrors)
   - setup commands taken from the official instructions, cited in research
   - verification commands
   For Docker, `docker info` needs a daemon. Run the installed CLI against the existing DinD sidecar via `DOCKER_HOST`, or record in a VM (open question). Windows and macOS Docker Desktop steps that cannot be recorded are listed in QA and shown on slides labelled "not recorded".
2. **Stale hands-on scripts are rewritten.** `voice-apply` and `visuals rerender` call `stale_script_ids` for Hands_On_Lessons with no `screen_capture` section, or an old `demo_policy`. They show `estimate_force_scripts` and require the typed confirmation phrase. Declining keeps those lessons unpublished with the reason "talk-only hands-on lesson; script rewrite declined" (2.24).
3. **No silent demo skip for hands-on lessons.** `demos_stage` still raises `StageSkipped` when Docker is missing, but the stage result marks every Hands_On_Lesson in the run as `demo_missing: <reason>`, and the QA_Critic fails them. `DemoEngineer._derive_setup` re-raises `LLMConfigError` and `LLMAccountError` like the Visual_Planner does (`_FATAL`). In `VideoProducer`, a `screen_capture` section with no recording in a Hands_On_Lesson records a blocking `fallback_kind: demo_missing` instead of only a warning.
4. **Demo-presence gate.** Add `demo_presence_gate(edl, plan, lesson)` next to `demo_share_warning`. It fails a Hands_On_Lesson with Demoable_Beats (or planned demo steps) when `measured_demo_share(edl) == 0` or every Demoable_Beat fell back. Register it in `ddi_ai/agents/qa_critic.py` with the existing gates. Below-target lessons with at least one real demo keep the warning only (3.16).
5. **Re-render records demos.** `visual_rerender_hooks` passes the stage LLM to `DemoEngineer(..., llm=...)`. When Docker is unavailable it raises a clear error for Hands_On_Lessons instead of silently reading the old shot list. `rerender_lesson` reports the counts of recorded, reused and fallback demos (2.27).
6. **Config.** Set `visuals.enabled: true` for runs that apply this fix (or per-run), so Demoable_Beats are classified and Demo_Share is measured. Add `sandbox.install_egress_allowlist: []` (empty = install lessons are blocked with a named reason).

**C7: `frontend/src/assistant/Panel.tsx`, `ddi_ai/api/wiring.py`, `ddi_ai/assistant/context.py`**
1. Replace the static `flex` with `${visible ? 'flex' : 'hidden'}` (keep the `hidden` attribute and `aria` wiring), so a closed or minimised panel is `display: none` and cannot receive clicks or focus.
2. Add the Escape handler on the document while the panel is open (so Escape works with focus on any panel control), and return focus to the launcher (already done in `Assistant.tsx`).
3. **Lexical KB fallback.** When `build_embedder` would need a missing key (or `rag.enabled` is false), `_wire_assistant` uses an in-memory lexical KB store over `load_knowledge_base(config)` passages that implements `search(query, k, filters)`. The degraded mode is logged once. Context isolation and guard checks are unchanged.

**C8: `ddi_ai/api/routers/courses.py`, `ddi_ai/orchestrator/agent.py`, `ddi_ai/security/audit.py`, `frontend/src/pages/EditCoursePage.tsx`, `frontend/src/api/courses.ts`**
1. **`POST /api/courses/{slug}/voice` `{voice_profile_id | voice_name, voice_version?}`.**
   - The caller must be the owner or an Admin.
   - The profile must be active and usable by the caller, its consent must cover the course and narration, and its provider must not be `fake` outside tests.
   - The route returns an estimate (characters, ElevenLabs credits, USD), then requires confirmation (`confirm: true` plus the estimate id).
   - It queues a resume from EXECUTE with `voice_profile_id` (voice-apply semantics) and the C6 stale-script check.
   - It never falls back to the stock voice.
2. **`POST /api/courses/{slug}/lessons` `{section_id | new_section {title}, title, summary, type, learning_outcome_ids?}`.**
   - Validates the request and appends the lesson to `spec/course.json`.
   - Estimates the cost, then starts a run limited to the new lesson ids (`--lessons`).
   - Builds script → narration in the course's narrator voice → sandbox/demos → video → quiz/widgets → QA for those lessons, plus course-level checks.
   - Publishes the new lessons only when they pass.
3. **`POST /api/courses/{slug}/lessons/{lesson_id}/content` `{instructions}`.** Uses the Scriptwriter revise path (`revise_markdown`), then re-narrates and re-renders that lesson only. The previous version is kept in `script_revisions/`.
4. **Audit.** Every course edit (including the existing PATCH) writes `course.edited` / `course.voice_changed` / `course.content_added` to the Audit_Log with actor, slug, fields or lesson ids, old and new voice ids, and a UTC timestamp.
5. **Edit page.** `EditCoursePage.tsx` gets a "Narration voice" section (active profiles of the caller, current narrator, estimate, confirm) and an "Add content" section (add lesson, add section, extend lesson). Errors are shown inline. All controls are keyboard reachable with WCAG 2.1 AA contrast from brand tokens.
6. Custom_Course owners go through the Program_Builder meter (`MeterGate`, Req 11.x).

## Testing Strategy

### Validation Approach

Two phases: first surface counterexamples on the UNFIXED code to confirm or refute each root cause, then verify the fix (Property 1) and preservation (Property 2). Backend tests use pytest with Hypothesis (`tests/`). Frontend tests use Vitest with fast-check (`frontend/src`). Real-browser checks use Playwright (`frontend/e2e`, mocked `/api`). No test calls a paid provider. The `fake` provider, `HashingEmbedder` and fixture storage keep them offline.

### Exploratory Bug Condition Checking

**Goal**: Surface counterexamples that demonstrate each bug BEFORE implementing the fix. Confirm or refute the root cause analysis. If a hypothesis is refuted, re-hypothesise.

**Test Plan**: For each defect, build inputs satisfying its predicate from fixtures that mirror the stored Docker and DevOps artefacts. Run on UNFIXED code.

**Test Cases**:
1. **C5 silent DevOps**: a fixture run names an inactive profile, and narration runs → assert the run stops before videos. Fails on unfixed code: narration is skipped, then a silent EDL with `"narration": false` is produced.
2. **C5 fake provider**: narrate with a profile whose provider is `fake` under the `dev` profile → assert refusal. Fails on unfixed code: a tone is synthesised.
3. **C6 talk-only s01e03**: render the stored `s01e03` script → assert ≥ 1 `screen_capture` entry from a real recording, or a failed demo-presence gate. Fails on unfixed code: all-slide EDL and passing gates.
4. **C6 Docker unavailable**: `demos_stage(docker_check=lambda: False)` on a Hands_On_Lesson → assert a blocking QA failure. Fails on unfixed code: `StageSkipped` warning only.
5. **C6 setup planner without key**: `DemoEngineer` with an LLM raising `LLMConfigError` → assert the error propagates. Fails on unfixed code: a warning, and `None` is returned.
6. **C6 install lesson**: the Curriculum_Architect on an install lesson → assert a `screen_capture` plan with an install sandbox. Fails on unfixed code: `worked_example`.
7. **C7 panel visibility (Playwright)**: load the app, assert the panel is not visible; open, click close, assert not visible; open, click minimise, assert not visible; press Escape, assert not visible and the launcher is focused. Fails on unfixed code: the panel is visible throughout.
8. **C7 lexical KB**: `_wire_assistant` with no embedding key → send a KB question → assert a `done` event. Fails on unfixed code: 503.
9. **C8 voice change**: `PATCH`/`POST` voice change as owner → assert accepted. Fails on unfixed code: 422 / 404.
10. **C8 add lesson**: `POST /api/courses/docker/lessons` → assert 202 and a run limited to the new lesson. Fails on unfixed code: 404/405.
11. **C1–C4 status checks**: attestation activation, mic constraints, preprocessing steps, demo pacing/chrome/zoom/icons. These may pass on unfixed code (already implemented). Record them as "already fixed" and drop the related implementation sub-tasks.

**Expected Counterexamples**:
- `devops/s01e01`: EDL `narration: false`, run state `narration.skipped: true`
- `docker/s01e03`: EDL entries `render ∈ {slide, outro}` only; no gate failure
- Panel `getComputedStyle(panel).display === 'flex'` while `aria-expanded = false`
- Assistant `503 assistant_unavailable` with `LLMConfigError` in the log
- Possible alternative causes, to check if a hypothesis is refuted: a CSS overlay above the panel; a CSRF failure on `/api/assistant/messages`; demos recorded but not matched to shots; DevOps narration failing per lesson rather than being skipped

### Fix Checking

**Goal**: Verify that for all inputs where the bug condition holds, the fixed system produces the expected behaviour.

**Pseudocode:**
```
FOR ALL X WHERE isBugCondition(X) DO
  result := F'(X)
  ASSERT expectedBehavior(X, result)
END FOR

FUNCTION expectedBehavior(X, result)
  CASE X OF
    C5: RETURN (narrator(X.course) = kondeysvoice@1 AND allLessonsHaveAudioAndCaptions(X.course))
               OR (result.refused AND result.reason IS specific AND noLessonOutputsChanged)
    C6: RETURN countRealScreenCapture(result.edl) >= 1
               OR (result.gates.demo_presence = failed AND result.reason != "" AND NOT published(result))
    C7: RETURN (X.panel_state IN {closed, minimised} => NOT displayed(panel))
               AND controlActionPerformed(X.control, result)
               AND (X.control IN {close, minimise, escape_key} => focused(launcher))
               AND (X.control = send => result.event IN {done, fallback} OR result.error IS specific)
    C8: RETURN (X.actor authorised AND consent/credit checks pass => change applied
                  AND onlyChangedPartsRegenerated AND qaRerun AND audited)
               OR (refused AND nothingChanged AND audited_refusal_if_applicable)
    C1..C4: RETURN bugfix.md 2.1–2.16 assertions for X
  END CASE
END FUNCTION
```

### Preservation Checking

**Goal**: Verify that for all inputs where the bug condition does NOT hold, the fixed system produces the same result as the original.

**Pseudocode:**
```
FOR ALL X WHERE NOT isBugCondition(X) DO
  ASSERT F(X) = F'(X)
END FOR
```

**Testing Approach**: Property-based testing is recommended for preservation checking because:
- it generates many test cases automatically across the input domain
- it catches edge cases that manual unit tests might miss
- it gives strong guarantees that behaviour is unchanged for all non-buggy inputs

**Test Plan**: Observe the outputs of the UNFIXED code for non-bug inputs, then write property-based tests that assert those outputs.

**Test Cases**:
1. **Demo fallback and warning**: generate EDLs and plans for Hands_On_Lessons with ≥ 1 real demo and a Demo_Share in [0.01, target). Assert a warning, no gate failure, and an identical QA verdict to F.
2. **Non-hands-on lessons**: generate concept and physical-skill scripts. Assert no Demo_Share target, no demo-presence gate, and an identical EDL.
3. **Real-output-only**: for generated casts, `unrecorded_lines(clip, cast) == []` before and after.
4. **Consent and RBAC**: generate profiles and consents (revoked, expired, other owner, not in force) × modes. Assert identical refusals for clone, narration and voice change.
5. **Stock voice**: runs without a profile narrate with the stock voice as before.
6. **Assistant isolation**: reuse `tests/assistant/test_context_isolation_property.py`. With the configured embedder, contexts are identical to F.
7. **Metadata PATCH**: generate valid `CourseUpdateRequest` bodies. Assert the stored JSON is identical to F (except the new audit entry, which is a side table).
8. **Cache reuse**: re-running with unchanged inputs makes zero LLM and TTS calls, as with F.
9. **Sandbox defaults**: config validation of `allow_dind`, `network_enabled` and the prod strict checks is unchanged.

### Unit Tests

- `match_voice_profile` with name plus version (unique, ambiguous, inactive, missing)
- The narration phase fails fast on an unusable profile; the stock path is unaffected
- `demo_presence_gate` on 0%, partial and full demo EDLs; non-hands-on lessons are exempt
- `DemoEngineer._derive_setup` propagates `LLMConfigError`
- Panel class toggling and the Escape handler (Vitest)
- Lexical KB store `search` ranking and the filters honoured
- Voice-change endpoint: owner, Admin, non-owner, inactive profile, fake provider, consent scope, cap exceeded
- Add-lesson endpoint: validation, `course.json` remains valid, run limited to new ids, audit entry

### Property-Based Tests

- Hypothesis: random Hands_On_Lesson EDLs and plans. The demo-presence gate fails iff there are zero real `screen_capture` frames or every Demoable_Beat fell back (Property 1, C6).
- Hypothesis: random profile, consent and provider states. A voice change is applied iff usable; it never ends with the stock voice (Property 1, C5/C8).
- fast-check: random sequences of open, close, minimise, Escape and launcher clicks. The panel is displayed iff `open && !minimised`, and focus is on the launcher after close or minimise (Property 1, C7).
- Hypothesis: random non-bug inputs from the preservation list. F and F' agree (Property 2).

### Integration Tests

- Fixture course mirroring `docker` (3 lessons including `s01e03`) and `devops` (no narration): run `voice-apply kondeysvoice@1` end to end with the `fake` provider in the `test` profile. Docker is re-narrated, DevOps is narrated with captions, QA passes, and `narrator.json` is updated.
- Install sandbox dry run: the spec built for `s01e03` has a clean image, the allow-list, setup steps from cited sources and verification commands. With Docker unavailable, the lesson is unpublished with a named reason.
- Playwright: Assistant open, send (mocked SSE done), close, minimise and Escape on desktop and mobile widths, with an axe scan.
- Edit page: change voice (estimate → confirm → run queued) and add a lesson (estimate → run → new lesson appears only after QA pass); a non-owner gets 403.
