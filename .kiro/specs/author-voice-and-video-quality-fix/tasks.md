# Implementation Plan

- [x] 1. Write bug condition exploration tests
  - **Property 1: Bug Condition** - Voice, demos, Assistant controls and course editing behave as specified
  - **CRITICAL**: These tests MUST FAIL on unfixed code. Failure confirms the bugs exist.
  - **DO NOT attempt to fix the tests or the code when they fail**
  - **NOTE**: These tests encode the expected behaviour. They will validate the fix when they pass after implementation.
  - **GOAL**: Surface counterexamples that demonstrate each defect C5–C8 (and any remaining part of C1–C4)
  - **Scoped PBT Approach**: The bugs are deterministic, so scope each property to the concrete failing cases below, plus generated variations
  - Bug conditions under test: `isBugCondition(X) = C1(X) OR … OR C8(X)` from design "Bug Condition"
  - C5 (`tests/unit/test_voice_fail_fast_exploration.py`):
    - A fixture run naming an inactive profile must stop before the videos stage. Unfixed: `narration.skipped: true`, then a silent EDL with `"narration": false`, as in `storage/courses/devops/videos/s01e01.edl.json`.
    - Narration with a `fake`-provider profile under the `dev` profile must be refused.
    - `match_voice_profile(..., "kondeysvoice", version=1)` must resolve name plus version.
  - C6 (`tests/visuals/test_demo_presence_exploration.py`, Hypothesis):
    - For Hands_On_Lesson EDLs with zero real `screen_capture` entries (fixture copied from `docker/scripts/s01e03.json` and `videos/s01e03.edl.json`), QA must fail a demo-presence gate with a named reason.
    - `demos_stage(docker_check=lambda: False)` must mark hands-on lessons blocking, not `StageSkipped` only.
    - `DemoEngineer._derive_setup` with an LLM raising `LLMConfigError` must propagate the error.
    - The Curriculum_Architect on an install lesson must plan `screen_capture` with an install sandbox.
    - `visual_rerender_hooks(demo_recorder="auto")` must pass an LLM to `DemoEngineer`.
  - C7:
    - `frontend/e2e/assistant.spec.ts` (Playwright, mocked `/api`): the panel must not be visible on load, after close, after minimise or after Escape, and the launcher must be focused after close and minimise. Assert with `toBeHidden()` / computed `display`.
    - `tests/assistant/test_lexical_kb_exploration.py`: with no embedding key, a KB question must produce a `done` event, not `503 assistant_unavailable`.
  - C8 (`tests/api/test_course_edit_exploration.py`):
    - As owner, a voice change request on `docker` must be accepted (estimate returned).
    - `POST /api/courses/docker/lessons` must be accepted (202, run limited to the new lesson id).
    - A non-owner STUDIO user must get 403.
    - Every edit must write an Audit_Log entry.
  - C1–C4 status checks (`tests/unit/test_c1_c4_status_exploration.py`, `frontend/src/audio/useMicrophone.test.ts`):
    - attestation activates the profile
    - mic constraints are `true`
    - preprocessing includes high-pass and de-click
    - demo pacing, chrome, zoom and icons meet 2.13–2.16
  - Run all tests on UNFIXED code
  - **EXPECTED OUTCOME**: C5–C8 tests FAIL (this is correct: it proves the bugs exist). C1–C4 tests that already pass are recorded as "already fixed" (unexpected pass), and their 3.x sub-tasks shrink to the failing parts only.
  - Document the counterexamples found. Expected:
    - `devops` silent EDL
    - `s01e03` all-slide EDL passing QA
    - panel computed `display: flex` while `aria-expanded=false`
    - Assistant 503 with `LLMConfigError`
    - 422 for `voice_profile_id` on PATCH
  - If a counterexample contradicts a hypothesis (e.g. the panel hides but an overlay blocks clicks, or DevOps narration failed per lesson instead of being skipped), update "Hypothesized Root Cause" in design.md before implementing
  - Mark the task complete when the tests are written and run, and the failures are documented
  - _Requirements: 1.1–1.25 (Current Behavior); asserts 2.1–2.34_

- [x] 2. Write preservation property tests (BEFORE implementing fix)
  - **Property 2: Preservation** - Behaviour outside the bug conditions is unchanged
  - **IMPORTANT**: Follow observation-first methodology: run UNFIXED code on non-bug inputs, record the outputs, then assert them
  - Observe on unfixed code, then write the property tests below (files under `tests/visuals/`, `tests/unit/`, `tests/assistant/`, `tests/api/`, `frontend/src/assistant/`):
    - **Demo warning only** (`test_demo_share_preservation.py`, Hypothesis): Hands_On_Lessons with ≥ 1 real demo and Demo_Share in [0.01, target) give a `DemoShareWarning` and no gate failure (3.16)
    - **Non-hands-on exemption**: concept and physical-skill scripts get no Demo_Share target, no demo-presence check and an identical EDL; physical-skill lessons never get `screen_capture` (3.17)
    - **Per-beat fallback**: one failed or timed-out step in a lesson with other real demos maps to a diagram with a `demo_fallback` record (3.18)
    - **Real output only**: for generated casts, `unrecorded_lines(clip, cast) == []` (3.7, 3.8)
    - **Consent and RBAC** (`test_voice_consent_preservation.py`): revoked, expired, not in force or other-owner consents × attestation/live mode give the same refusals for clone and narration (3.1–3.5)
    - **Stock voice**: a run with no profile, or `--voice-profile stock`, narrates with the stock voice and needs no consent (3.15)
    - **Cache reuse**: re-running with unchanged inputs makes zero LLM and TTS calls (3.11)
    - **Sandbox defaults**: `allow_dind`, `network_enabled`, the resource limits and the prod strict checks validate as before (3.19); `demo_emphasis` and `video.demo_ratio_target` resolve as before (3.20)
    - **Assistant**: `tests/assistant/test_context_isolation_property.py` still passes. With the configured embedder, the context is identical. Panel open-state behaviour (non-modal, launcher position, conversation kept across routes, cleared on sign-out, one announcement per reply) is unchanged (fast-check in `frontend/src/assistant/Assistant.preservation.test.tsx`) (3.21, 3.22)
    - **Metadata PATCH** (`test_course_meta_preservation.py`, Hypothesis): valid `CourseUpdateRequest` bodies produce byte-identical `course.json` and `course_meta.json` (3.23)
    - **Learner access and metering**: learner entitlements and published lessons are unchanged during an edit; Custom_Course cost metering is unchanged (3.24, 3.25)
  - Run the tests on UNFIXED code
  - **EXPECTED OUTCOME**: Tests PASS (this confirms the baseline behaviour to preserve)
  - Mark the task complete when the tests are written and run, and pass on unfixed code
  - _Requirements: 3.1–3.25_

- [ ] 3. Fix the voice, demo, Assistant and course editing defects

  - [x] 3.1 Fix the Assistant widget (C7)
    - `frontend/src/assistant/Panel.tsx`: replace the static `flex` with `${visible ? 'flex' : 'hidden'}` and keep the `hidden` attribute and ARIA wiring. Add a document-level Escape listener while open. Focus returns to the launcher (`Assistant.tsx`).
    - `ddi_ai/api/wiring.py` and `ddi_ai/assistant/context.py`: an in-memory lexical KB store over `load_knowledge_base(config)` when the embedding key is missing or `rag.enabled` is false, implementing `search(query, k, filters)`; log the degraded mode once
    - Keep the guard, context isolation, rate limits, caps, SafeText and safe routes unchanged
    - _Bug_Condition: C7(X): widget rendered AND (panel closed/minimised OR any control activated)_
    - _Expected_Behavior: expectedBehavior C7: not displayed when closed or minimised; every control acts; Escape closes; focus on the launcher; send ends in done/fallback/specific error_
    - _Preservation: 3.21, 3.22_
    - _Requirements: 1.22, 1.23, 2.28, 2.29, 2.30, 3.21, 3.22_

  - [x] 3.2 Make an unusable voice stop the run, and resolve `kondeysvoice` v1 (C5)
    - `ddi_ai/orchestrator/phases.py`: when a run names an unusable profile, raise `VoicePhaseError` before the videos stage, with `voice_fix_hint`; no silent render (2.21)
    - Refuse a `fake`-provider profile for narration unless `config.profile == "test"`, with the message "re-enrol with ElevenLabs/XTTS"
    - `ddi_ai/cli/main.py::match_voice_profile` and the shared resolver: support name plus version (`kondeysvoice@1`, `--voice-version`)
    - `voice-apply` narrates lessons with no audio (DevOps) and re-narrates the others (Docker). Generate captions and transcripts, write `narrator.json`, and wire `credit_check` to the ElevenLabs credit cap (2.19)
    - _Bug_Condition: C5(X): kondeysvoice v1 active AND course ∈ {docker, devops} AND (narrator ≠ profile OR no audio)_
    - _Expected_Behavior: expectedBehavior C5: narrated in kondeysvoice v1 with captions, or refused with a specific reason and no outputs changed_
    - _Preservation: 3.1–3.5, 3.11–3.13, 3.15_
    - _Requirements: 1.12, 1.15, 1.16, 2.17, 2.19, 2.20, 2.21, 3.13, 3.15_

  - [x] 3.3 Record real demos for hands-on lessons, including installs (C6)
    - `ddi_ai/agents/curriculum_architect.py`: install and setup lessons on Linux keep `screen_capture` with `requires_sandbox_execution: true` and `sandbox_kind: install`
    - `ddi_ai/agents/sandbox_builder.py`: install sandbox spec with a clean base image without the tool, egress limited to `sandbox.install_egress_allowlist`, setup steps from cited official instructions, and verification commands. Steps that cannot be recorded (e.g. Docker Desktop on Windows/macOS) are listed in QA and shown on slides labelled "not recorded"
    - `ddi_ai/agents/demo_engineer.py`: `_derive_setup` re-raises `LLMConfigError` and `LLMAccountError`
    - `ddi_ai/orchestrator/stages.py`: when Docker is missing, `demos_stage` marks every Hands_On_Lesson `demo_missing: <reason>`. `visual_rerender_hooks` passes the stage LLM to `DemoEngineer` and raises a clear error for hands-on lessons when Docker is unavailable
    - `ddi_ai/agents/video_producer.py`: a `screen_capture` section with no recording in a Hands_On_Lesson gets a blocking `fallback_kind: demo_missing`
    - `ddi_ai/visuals/demo_share.py` and `ddi_ai/agents/qa_critic.py`: add and register `demo_presence_gate` (fails on 0% real demo, or when every Demoable_Beat fell back). Below-target lessons with ≥ 1 real demo keep the warning only
    - `ddi_ai/visuals/rerender.py` and the `voice-apply` path: run `stale_script_ids` for hands-on lessons with no `screen_capture` or an old `demo_policy`; show `estimate_force_scripts` and require the typed confirmation; when declined, keep those lessons unpublished with the reason named. Report recorded, reused and fallback demo counts per lesson
    - `config/base.yaml`: add `sandbox.install_egress_allowlist: []`; document enabling `visuals.enabled` for these runs
    - _Bug_Condition: C6(X): Hands_On_Lesson with demoable content AND zero real screen_capture segments_
    - _Expected_Behavior: expectedBehavior C6: ≥ 1 real recorded screen_capture, or demo-presence gate failed with a reason and the lesson unpublished_
    - _Preservation: 3.7, 3.8, 3.16–3.20_
    - _Requirements: 1.17, 1.18, 1.19, 1.20, 1.21, 2.22, 2.23, 2.24, 2.25, 2.26, 2.27, 3.7, 3.8, 3.16, 3.17, 3.18, 3.19, 3.20_

  - [x] 3.4 Add course voice change and content addition (C8)
    - `ddi_ai/api/routers/courses.py`:
      - `POST /api/courses/{slug}/voice`: owner or Admin; profile active, usable, consent covering course and narration, provider not `fake` outside tests; estimate, then confirm; queue a resume from EXECUTE with the new voice and the C6 stale-script check; never a stock fallback
      - `POST /api/courses/{slug}/lessons`: add a lesson to an existing or new section; keep `course.json` valid; estimate; run limited to the new lesson ids; publish only on QA pass
      - `POST /api/courses/{slug}/lessons/{lesson_id}/content`: revise the script via `revise_markdown`, keep the previous version in `script_revisions/`, re-narrate and re-render that lesson only
    - `ddi_ai/security/audit.py` usage: `course.edited`, `course.voice_changed`, `course.content_added` entries (including the existing PATCH) with actor, slug, fields or lesson ids, old and new voice ids, and a UTC timestamp
    - Non-owner and non-Admin requests are refused (403) with no change and no cost. Custom_Course edits go through `MeterGate`
    - `frontend/src/api/courses.ts` and `frontend/src/pages/EditCoursePage.tsx`: "Narration voice" section (current narrator, the caller's active profiles, estimate, confirm) and "Add content" section (add lesson, add section, extend lesson). Keyboard reachable, WCAG 2.1 AA, brand tokens only
    - _Bug_Condition: C8(X): course exists AND actor ∈ {owner, Admin} AND change ∈ {voice, add lesson/section/content}_
    - _Expected_Behavior: expectedBehavior C8: applied with only the changed parts regenerated, QA re-run and audited; or refused with nothing changed_
    - _Preservation: 3.1, 3.11, 3.23, 3.24, 3.25_
    - _Requirements: 1.24, 1.25, 2.31, 2.32, 2.33, 2.34, 3.23, 3.24, 3.25_

  - [x] 3.5 Close the remaining C1 and C2 gaps found by task 1
    - Verify page in attestation mode shows the attestation checkbox, not "Get phrase"; specific 409/503 messages in live mode
    - `frontend/src/audio/useMicrophone.ts`: `noiseSuppression`, `echoCancellation` and `autoGainControl` true, mono, 48 kHz; report `getSettings()`; silent pre-roll noise-floor check with guidance
    - `ddi_ai/voice_engine/preprocessing.py`: `HighPassStep` and `DeClickStep` in the order mono → resample → high-pass → denoise → de-click → trim → VAD → normalise; per-clip and overall score shown; nothing synthesised
    - Update tests that encode the old behaviour (disabled mic processing) to the expected behaviour (3.14)
    - _Bug_Condition: C1(X), C2(X)_
    - _Expected_Behavior: bugfix.md 2.1–2.9_
    - _Preservation: 3.1–3.6, 3.14_
    - _Requirements: 1.1–1.6, 2.1–2.9, 3.1–3.6, 3.14_

  - [x] 3.6 Close the remaining C3 and C4 gaps found by task 1
    - `ddi_ai/video_pipeline/slides.py`, `demo_render.py`, `video_producer.py`: only the items task 1 shows failing (layout variety, progress indicator, lower-thirds, cursor and command highlight, zoom to `min_font_px`, icon licence records); brand-kit colours only; contrast ≥ 4.5:1
    - _Bug_Condition: C3(X), C4(X)_
    - _Expected_Behavior: bugfix.md 2.10–2.16_
    - _Preservation: 3.7–3.10_
    - _Requirements: 1.7–1.11, 2.10–2.16, 3.7, 3.8, 3.9, 3.10_

  - [ ] 3.7 Verify bug condition exploration tests now pass
    - **Property 1: Expected Behavior** - Voice, demos, Assistant controls and course editing behave as specified
    - **IMPORTANT**: Re-run the SAME tests from task 1. Do NOT write new tests.
    - The tests from task 1 encode the expected behaviour. When they pass, the expected behaviour is satisfied.
    - Run the bug condition exploration tests from task 1 (pytest, Vitest, Playwright `npm run test:e2e`)
    - **EXPECTED OUTCOME**: Tests PASS (confirms the bugs are fixed)
    - _Requirements: 2.1–2.34_

  - [ ] 3.8 Verify preservation tests still pass
    - **Property 2: Preservation** - Behaviour outside the bug conditions is unchanged
    - **IMPORTANT**: Re-run the SAME tests from task 2. Do NOT write new tests.
    - Run the preservation property tests from task 2
    - **EXPECTED OUTCOME**: Tests PASS (confirms no regressions)
    - Confirm all tests still pass after the fix (no regressions)
    - _Requirements: 3.1–3.25_

- [ ] 4. Checkpoint - Ensure all tests pass
  - Run the full backend suite (`pytest`), the frontend unit suite (`npm test` in `frontend`) and the Playwright suite (`npm run test:e2e`); all must pass
  - Then the operator (not the task) runs, in order:
    - `ddi voice-apply --voice kondeysvoice@1 --course docker --course devops` (review the credit estimate and the stale hands-on script list before confirming)
    - `ddi visuals rerender --course docker --course devops`
  - Check the QA reports: DevOps narrated with captions; `s01e03` shows a recorded install or fails the demo-presence gate with a named reason
  - Ensure all tests pass; ask the user if questions arise



Task
Add animation on the classes that needs it: add to the options under content to check if the user need.