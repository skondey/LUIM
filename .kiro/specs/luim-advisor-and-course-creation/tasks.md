# Implementation Plan: Luim Advisor and Course Creation

## Overview

Python 3.12 (FastAPI, pydantic v2, SQLAlchemy, Alembic, pytest with Hypothesis) and TypeScript (React, Vite, vitest with fast-check), as in the design.

Code goes under the current `ddi_ai/` and `frontend/src/` paths. Each task edits or creates text files only. Tasks do not run commands, download anything, or delete files. Every test run belongs to the user, at the checkpoints and in the commands listed in Notes.

The design has 21 correctness properties. Each property is one property-based test in its own sub-task. Test sub-tasks are required, not optional. Each property test begins with the tag comment `Feature: luim-advisor-and-course-creation, Property N: <title>` and runs at least 100 examples.

## Tasks

- [x] 1. Voice settings and loudness from configuration (Requirements 9, 10.4)
  - [x] 1.1 Add the ElevenLabs `style` setting to the configuration
    - Spec change (decision 1): also remove `time_limit_minutes` from `PracticeExamSection` in `ddi_ai/config/schema.py` and from `execute.practice_exam` in `config/base.yaml`. Keep `bank_questions_per_season`, `question_count` and `pass_mark`.
    - In `ddi_ai/config/schema.py`, add `style: float = Field(default=0.0, ge=0.0, le=1.0)` to `ElevenLabsSection`.
    - In `config/base.yaml`, add `style: 0.0` under `voice.elevenlabs`. Keep `stability: 0.5`, `similarity_boost: 0.75`, `voice.quality.target_lufs: -16` and `video.audio.target_lufs: -16` as they are.
    - _Requirements: 9.1, 9.3, 10.4_

  - [x] 1.2 Take the loudness defaults from the configuration schema
    - In `ddi_ai/voice_engine/preprocessing.py`, set `TARGET_LUFS` from `VoiceQuality.model_fields["target_lufs"].default`. Keep `PreprocessConfig.from_config` reading `voice.quality.target_lufs`.
    - In `ddi_ai/video_pipeline/ffmpeg.py`, set the `target_lufs` default from `VideoAudio.model_fields["target_lufs"].default`. Keep the `from_config` path reading `video.audio.target_lufs`.
    - _Requirements: 9.2, 9.4_

  - [x] 1.3 Read ElevenLabs voice settings from the configuration and send `style`
    - In `ddi_ai/voice_engine/providers/elevenlabs.py`, make the defaults of `stability`, `similarity_boost` and `style` come from the field defaults of `ElevenLabsSection()`, so the module holds no numeric literal.
    - Add the `style` constructor argument and pass it from `from_config`.
    - In `_tts_payload`, always send `voice_settings.style`, unless the options set their own value.
    - Keep `apply_pace` unchanged, so a Pace_Profile stability still applies per run.
    - Update any existing test that compares the whole `voice_settings` object so that its expected value includes `style`. Do not remove an assertion.
    - _Requirements: 9.1, 9.4, 10.3_

  - [x] 1.4 Write property test for configured voice settings in `tests/voice/test_elevenlabs_settings_property.py`
    - **Property 17: Configured voice settings reach the ElevenLabs request**
    - For any stability, similarity_boost and style in [0, 1] set in the configuration, with no Pace_Profile, the request body's `voice_settings` equals those values.
    - **Validates: Requirements 9.1**
    - _Requirements: 9.1_

  - [x] 1.5 Write property test for configured loudness in `tests/video/test_loudness_config_property.py`
    - **Property 18: Configured loudness reaches the audio stages**
    - For any Loudness_Target in [-70, 0] set in `video.audio.target_lufs` and in `voice.quality.target_lufs`, the loudnorm filter contains `I` equal to that target, and the enrolment preprocessing config holds the same target.
    - **Validates: Requirements 9.2**
    - _Requirements: 9.2_

  - [x] 1.6 Write property test for the credit estimate in `tests/voice/test_credit_estimate_property.py`
    - **Property 19: Credit estimate depends only on characters**
    - For any Voice_Settings values and any narration text, the credit estimate equals the character count, and it does not change when the Voice_Settings change.
    - **Validates: Requirements 9.5**
    - _Requirements: 9.5_

  - [x] 1.7 Write configuration example tests in `tests/config/test_voice_config_literals.py`
    - Load `config/base.yaml` and check that `voice.elevenlabs.style` is 0.0, `voice.elevenlabs.stability` is 0.5, `voice.elevenlabs.similarity_boost` is 0.75, and `voice.quality.target_lufs` and `video.audio.target_lufs` are -16.
    - Check that a `style` value above 1 or below 0 is rejected by the Config_Loader.
    - Scan the Narration_Stage, video, ElevenLabs provider, preprocessing and FFmpeg modules for numeric literals of the Voice_Settings and Loudness_Target values, outside the schema defaults. Fail on any match.
    - _Requirements: 9.3, 9.4, 10.4_

  - [x] 1.8 Write the measured loudness acceptance test in `tests/video/test_loudness_measured.py`
    - Mark the test `integration` and `ffmpeg`. Skip with a clear reason only when ffmpeg is not on the PATH. Register the `ffmpeg` marker in the existing pytest configuration if it is not already registered.
    - Render a 30-second test signal from ffmpeg's `anoisesrc` source with a fixed seed through the loudnorm audio step in `ddi_ai/video_pipeline/ffmpeg.py`, with `I` set to `video.audio.target_lufs` read from the Config_Loader. Write the output to a WAV file in a temporary directory.
    - Measure the integrated loudness with `ffmpeg -hide_banner -nostats -i <sample.wav> -af ebur128=peak=none -f null -` and read the `I:` value from the `Integrated loudness` block on stderr.
    - Assert that the absolute difference between the measured value and the Loudness_Target is at most 1.0 LU.
    - _Requirements: 9.7_

- [x] 2. Lab switch, lab options and course creation for any Discipline (Requirements 5.1, 6, 11)
  - [x] 2.1 Add `lab_options` and the `include_labs` alias to `GenerateRequest`
    - In `ddi_ai/api/routers/courses.py`, keep `labs: bool = True` and `include_labs: bool = True`.
    - Add a `LabOptions` model with `extra="forbid"` and the keys `sandboxes: bool = True` and `demos: bool = True`. Add `lab_options: LabOptions = Field(default_factory=LabOptions)` to `GenerateRequest`.
    - Add a `model_validator(mode="after")` that sets `labs` to the value of `include_labs` only when `labs` is absent from `model_fields_set` and `include_labs` is present. When both are sent, `labs` wins.
    - Keep `program_options()` storing the `include_labs` value that the request sent, and store the resolved `lab_options` object in `run.params`.
    - Keep every new field optional with its current default.
    - _Requirements: 11.2, 11.3, 11.4, 11.6, 11.7, 11.11, 10.6_

  - [x] 2.2 Write property test for lab switch and lab options resolution in `tests/api/test_course_labs_alias_property.py`
    - **Property 1: Lab switch resolution**
    - For any request body where `labs`, `include_labs` and `lab_options` are each absent or valid, the body validates, the effective Labs_Flag follows the rule in the design, absent lab options default to true, `program_options()["include_labs"]` equals the sent value, and the stage selection depends only on the effective flag and options.
    - **Validates: Requirements 11.1, 11.2, 11.3, 11.4, 11.6, 11.7, 11.11**
    - _Requirements: 11.1, 11.2, 11.3, 11.4, 11.6, 11.7, 11.11_

  - [x] 2.3 Write property test for any Discipline in `tests/api/test_any_discipline_property.py`
    - **Property 4: Any non-blank Discipline is accepted**
    - For any non-blank string of up to 200 code points as `program`, a `GenerateRequest` with the other fields at their defaults validates and keeps the text unchanged.
    - **Validates: Requirements 5.1**
    - _Requirements: 5.1_

  - [x] 2.4 Gate the lab stages and the children animation, and record each skip in the stage log
    - In `ddi_ai/orchestrator/stages.py`, make `run_stage_names` drop `sandboxes` when labs are off or `lab_options.sandboxes` is false, and drop `demos` when labs are off or `lab_options.demos` is false.
    - When a Lab_Stage is skipped, write a stage log entry. Use `LABS_OFF_REASON` when labs are off. Otherwise name the false Lab_Options key in the reason.
    - Pass the `children_animation` run flag to the Video_Stage unchanged. Do not gate it on `labs` or on `lab_options`.
    - Keep `labs_enabled` reading only the `labs` param.
    - _Requirements: 6.3, 6.5, 11.5, 11.8, 11.9, 11.10_

  - [x] 2.5 Write property test for the lab stage gate and order in `tests/orchestrator/test_lab_stage_gate_property.py`
    - **Property 2: Lab stage gate and order**
    - For any configured stage list, any Labs_Flag and any Lab_Options, the selected stages contain no `LAB_STAGES` name when the flag is false. When the flag is true, `sandboxes` is selected only when `lab_options.sandboxes` is true, `demos` only when `lab_options.demos` is true, and every other configured stage is selected in `EXECUTE_STAGES` order. Run params that include `include_labs` do not change the selection.
    - **Validates: Requirements 6.1, 6.5, 11.5, 11.8, 11.9**
    - _Requirements: 6.1, 6.5, 11.5, 11.8, 11.9_

  - [x] 2.6 Write example tests for labs-off and option-off runs in `tests/orchestrator/test_labs_off_run.py`
    - With fake providers, check that a labs-off run calls no sandbox provider, completes with no failed stage, and still produces the spec, narration and video outputs.
    - Check that the stage log holds the labs-off reason for each skipped lab stage.
    - Check that with labs on and `lab_options.demos` false, only the `demos` stage is skipped, and its stage log reason names that option.
    - _Requirements: 6.2, 6.3, 6.4, 6.6, 11.9_

  - [x] 2.7 Write example test that a labs-off children's course keeps its animation in `tests/orchestrator/test_labs_off_animation.py`
    - Check that a children's course with Labs_Off and `children_animation` true reaches the Video_Stage with animation on, and completes with no failed stage.
    - Check that the run log gives no labs reason for the animation, and that `children_animation` false leaves the animation off.
    - _Requirements: 6.6, 11.10_

- [x] 3. Non-technical courses use no code sandbox (Requirement 5)
  - [x] 3.1 Filter code and terminal modalities for non-code domains in the curriculum engine
    - In `ddi_ai/curriculum/engine.py`, add `CODE_DOMAINS = {"software", "cloud", "data", "security"}`.
    - In `_hands_on_modality` and `default_practice`, never return `terminal_sandbox` or `code_sandbox` when the topic's domain is outside `CODE_DOMAINS`.
    - _Requirements: 5.4_

  - [x] 3.2 Apply the same modality filter to the Curriculum Architect's refinement
    - In `ddi_ai/agents/curriculum_architect.py`, remove `terminal_sandbox` and `code_sandbox` from a refined modality list when the domain is outside `CODE_DOMAINS`. Use the constant from `ddi_ai/curriculum/engine.py`.
    - _Requirements: 5.4_

  - [x] 3.3 Write property test for non-code modalities in `tests/curriculum/test_non_technical_modality_property.py`
    - **Property 3: Non-code modalities for non-technical topics**
    - For any domain outside `CODE_DOMAINS` and any list of proposed modalities, the assigned modalities contain neither `terminal_sandbox` nor `code_sandbox`.
    - **Validates: Requirements 5.4**
    - _Requirements: 5.4_

  - [x] 3.4 Write example tests for non-technical generation in `tests/curriculum/test_non_technical_course.py`
    - Check that a non-technical course with labs on and labs off runs the spec, narration and video stages.
    - Check that the example and lesson script text and the Practice_Exam question text come from the course's Discipline (a fixture with sourdough baking).
    - _Requirements: 5.2, 5.3_

- [x] 4. Practice exam logic, repeat draw and quiz scoring core (Requirements 12, 13, 15)
  - [x] 4.1 Create the exam logic in `ddi_ai/assessment/exam.py`
    - Spec change (decision 1): `is_open(run)` reads only the run status, with no clock argument. Remove `deadline()`. The draw, scoring and pass functions are unchanged.
    - Add `exam_seed(course_slug, run_id)` (SHA-256 hex of `f"{course_slug}|{run_id}"`).
    - Add `exam_pool(banks)` (season order, each question id once).
    - Add `draw_first_attempt(pool, seed, count)`. Raise `ExamPoolTooSmall` when the pool is smaller than `count`. Otherwise sort by `sha256(f"{seed}|{question.id}")` and return the first `count`.
    - Add `draw_repeat(pool, previous_ids, seen_ids, seed, count)` that returns `kept_ids`, `new_ids` and the presented ids, as the design defines. Keep the previous ids still in the pool, in digest order, up to `count // 2`. Fill `new_ids` from the unseen candidates first, then from the seen candidates, each group in digest order. Raise `ExamPoolTooSmall` when the pool is smaller than `count`.
    - Add `score_exam(questions, answers)`, `pass_result(earned, total, pass_mark)` (true when `earned / total >= pass_mark`), `deadline(started_at, minutes)` and `is_open(run, now)`.
    - Keep all functions pure. Take the clock as an argument.
    - _Requirements: 12.1, 12.2, 12.3, 12.4, 12.7, 12.8, 15.1, 15.2, 15.3, 15.6_

  - [x] 4.2 Add a public `score_questions` wrapper in `ddi_ai/assessment/quiz_generator.py`
    - Add `score_questions(questions, answers)` that calls the existing `_score_question` for each question and returns the list of `QuestionResult`.
    - Leave `score_quiz` unchanged.
    - _Requirements: 12.7, 13.1_

  - [x] 4.3 Create the learner projection in `ddi_ai/assessment/learner_view.py`
    - Spec change (decisions 1 to 3): `review_question` also returns the reference answer for a short-answer question, and it is called after any submission. `strip_answer_fields` is renamed `strip_quiz_answers` and strips quiz questions only.
    - Add `learner_question(question)`, which returns the id, type, select mode, prompt, optional code, and the option ids and texts (or the ordering items). It never returns `correct_option_ids`, `correct_order`, `rubric`, `reference_answer`, `explanation`, `accepted_answers` or `learning_outcome_id`.
    - Add `review_question(question)`, which returns the correct option ids (or the correct order) and the explanation. Routes call it only after a timely submission. It never returns the rubric or the reference answer.
    - Add `strip_answer_fields(value)`, which removes every Quiz_Answer_Fields key at any depth of parsed JSON. Use the key set from the design.
    - _Requirements: 12.6, 12.11, 13.2, 13.3_

  - [x] 4.4 Write property test for the first-attempt draw in `tests/assessment/test_exam_draw_property.py`
    - **Property 10: Exam draw and pool**
    - For any banks, the pool holds each id once in first-occurrence order. For any pool and seed, a pool of at least `question_count` gives exactly `question_count` unique questions from the pool, in digest order. A smaller pool raises `ExamPoolTooSmall`. The same seed gives the same draw.
    - **Validates: Requirements 12.1, 12.2, 12.3, 12.4**
    - _Requirements: 12.1, 12.2, 12.3, 12.4_

  - [x] 4.5 Write property test for exam scoring in `tests/assessment/test_exam_scoring_property.py`
    - **Property 13: Exam scoring and pass rule**
    - For any drawn questions and any answers, the score equals the sum of the points of the questions answered correctly. For any pass_mark in [0, 1], `passed` is true exactly when `earned / total >= pass_mark`.
    - **Validates: Requirements 12.7, 12.8**
    - _Requirements: 12.7, 12.8_

  - [x] 4.6 Write property test for the strip rule in `tests/assessment/test_learner_view_strip_property.py`
    - Spec change (decision 3): the test checks `strip_quiz_answers`, which strips Quiz_Answer_Fields only from quiz questions. Project rubrics, practice rubrics and their explanations must survive. Property 15 text is updated to match.
    - **Property 15: Learner projection strips answer fields**
    - For any JSON document, `strip_answer_fields` removes every Quiz_Answer_Fields key at every depth, keeps every other key and value, is idempotent, and leaves the stored document unchanged for an Admin view.
    - **Validates: Requirements 13.3, 13.4**
    - _Requirements: 13.3, 13.4_

  - [x] 4.7 Write property test for the repeat draw composition in `tests/assessment/test_exam_repeat_property.py`
    - **Property 21: Repeat draw composition**
    - For any pool of at least `question_count` questions, any previous run ids, any Seen_Questions and any seed, the repeat draw presents exactly `question_count` unique questions. The kept ids are the previous ids in the pool, ranked first by digest, up to `count // 2`. No new id is a kept id. When enough unseen candidates exist, every new id is unseen.
    - **Validates: Requirements 15.1, 15.2, 15.3, 15.4, 15.6**
    - _Requirements: 15.1, 15.2, 15.3, 15.4, 15.6_

  - [x] 4.8 Write the acceptance example for the 10-kept, 10-new composition in `tests/assessment/test_exam_repeat_example.py`
    - Case 1: use a fixed pool of 30 questions and a fixed seed. The previous run holds 20 of them, all of which are Seen_Questions. The other 10 are unseen. Check that the repeat draw keeps exactly 10 of the previous run's questions, adds exactly 10 new questions, and that all 10 new questions are the unseen ones.
    - Case 2: use a fixed pool of 25 questions. The previous run holds 20, so 5 are unseen. Check that the new questions are the 5 unseen ones followed by 5 seen ones in digest order.
    - In both cases, check that the presented list is the kept ids followed by the new ids, with 20 unique ids.
    - _Requirements: 15.1, 15.2, 15.3, 15.4_

- [x] 5. Exam run storage, migration and privacy coverage (Requirements 10.2, 12, 15)
  - [x] 5.1 Add the `practice_exam_runs` table and migration 0013
    - Spec change (decision 1): drop the `time_limit_minutes` and `deadline_at` columns and the `expired` status value. Status is `open`, `submitted` or `void`. Keep `started_at`. Requirement 12.9 is now Removed.
    - In `ddi_ai/db/tables.py`, add `PracticeExamRun` with the columns in the design's Data Models: `id`, `user_id` (cascade delete to `users`), `course_slug`, `question_ids` (JSONB, ordered: kept ids followed by new ids), `kept_question_ids` (JSONB, ordered), `new_question_ids` (JSONB, ordered), `previous_run_id` (nullable foreign key to `practice_exam_runs.id`, on delete set null), `count`, `pass_mark`, `time_limit_minutes`, `started_at`, `deadline_at`, `status` (`open`, `submitted`, `expired`, `void`), `submitted_at`, `earned`, `total`, `passed`. Add an index on `user_id`, `course_slug` and `started_at`.
    - Create `migrations/versions/20270201_0013_practice_exam_runs.py` with revision `0013`, `down_revision = "0012"`, and a downgrade that drops only `practice_exam_runs`. Follow the style of migration `0012`.
    - _Requirements: 12.5, 12.9, 12.10, 15.5_

  - [x] 5.2 Create the run stores in `ddi_ai/assessment/exam_store.py`
    - Spec change (decision 1): remove the `expire` method and keep `void`. The stores hold no deadline.
    - Add the `ExamStore` protocol with `create` (which takes the kept ids, new ids and previous run id), `get`, `submit`, `expire`, `previous_run(user_id, course_slug)` (the most recent run in any status) and `seen_question_ids(user_id, course_slug)` (the union of the `question_ids` of all runs on that course).
    - Add `SqlExamStore` and `InMemoryExamStore` with the same behaviour.
    - `SqlExamStore.submit` locks the row with `SELECT ... FOR UPDATE`, so the second of two concurrent submissions sees `submitted` and is refused.
    - _Requirements: 12.5, 12.9, 12.10, 15.1, 15.2, 15.5_

  - [x] 5.3 Include and remove the run rows in the privacy code
    - In `ddi_ai/privacy/export.py`, export the caller's `practice_exam_runs` rows, without any answer data (the table holds none).
    - In `ddi_ai/privacy/deletion.py`, delete the caller's rows in the account deletion path.
    - In `docs/privacy/pii_inventory.yaml`, add a row for `practice_exam_runs`.
    - _Requirements: 10.2_

  - [x] 5.4 Write property test for the attempt state machine in `tests/assessment/test_exam_attempt_state_property.py`
    - Spec change (decision 1): Property 14 now says the first submission is accepted and scored while the run is open, and each later one is refused with 409 `exam_already_submitted`. Remove the clock and the late-submission cases.
    - **Property 14: Exam attempt state machine**
    - For any sequence of submissions against one run at any clock values, a submission at or before the deadline is scored once and the run becomes submitted. A submission after the deadline is refused with 409, is not scored, and makes the run expired. Any later submission is refused with 409, and no answers are scored twice. Use an injected clock and `InMemoryExamStore`.
    - **Validates: Requirements 12.9, 12.10**
    - _Requirements: 12.9, 12.10_

  - [x] 5.5 Write migration round-trip test in `tests/migrations/test_0013_roundtrip.py`
    - Spec change (decision 1): the checks no longer expect `time_limit_minutes` or `deadline_at`, and `expired` is not a valid status.
    - Mark the test `integration`. Upgrade to `0013`, downgrade to `0012`, and upgrade again. Check that the row counts of the existing tables do not change, that the new table is created and dropped, and that after upgrading the new columns and the `previous_run_id` foreign key exist.
    - _Requirements: 12.9, 12.10, 15.5_

- [x] 6. Checkpoint: assessment, orchestrator, voice, video, config and curriculum tests
  - `.\.venv\Scripts\python.exe -m pytest -m "not integration" tests\voice tests\video tests\config tests\curriculum tests\orchestrator tests\assessment -q`

- [x] 7. Practice exam and quiz grading routes (Requirements 7.5, 12, 13.1, 14.5, 15)
  - [x] 7.1 Create the practice exam routes in `ddi_ai/api/routers/practice_exam.py`
    - Spec change (decisions 1 and 2): drop `deadline_at` and `time_limit_minutes` from the 201 response, drop the 409 `exam_time_expired` case, keep `exam_already_submitted`, and return `reference_answer` for short-answer questions after submission. Requirement 12.13 covers void runs only.
    - `POST /api/courses/{slug}/practice-exam/runs` creates an Exam_Run owned by the caller. It reads the previous run and the seen ids from the store. It calls `draw_first_attempt` for a first run and `draw_repeat` for a later run, stores the run with `question_ids`, `kept_question_ids`, `new_question_ids` and `previous_run_id`, and returns 201 with `run_id`, `deadline_at`, `question_count`, `pass_mark`, `time_limit_minutes` and the learner projection of the questions. It returns 404 when certification is off for the Current_Run, and 409 `exam_pool_too_small` when the pool is too small.
    - `GET /api/courses/{slug}/practice-exam/runs/{run_id}` returns the same questions and deadline while the run is open, with no answer data. After a timely submission it returns the stored result with the review answers. It returns no answer data for an expired or void run. It returns 409 `exam_bank_changed` when a stored id is missing, and marks the run `void`.
    - `POST /api/courses/{slug}/practice-exam/runs/{run_id}/submission` scores the answers on the server. A timely submission returns the totals, the pass result, and for each question of the run the correct flag, the points earned, the correct answer(s) from `review_question` and the explanation. It returns 409 `exam_time_expired` after the deadline (and marks the run `expired`, with no answer data) and 409 `exam_already_submitted` for a second submission.
    - Use `COURSE_VIEW` from `ddi_ai/api/routers/access.py` and `user_write_limit(course_view)`, as `ddi_ai/api/routers/learning.py` does. Return 404 for another user's run. Read the banks on the server.
    - Use `StrictModel` for request bodies, with the answer map capped at 200 entries of up to 1000 characters.
    - _Requirements: 7.5, 12.1, 12.4, 12.5, 12.9, 12.10, 12.11, 12.12, 12.13, 12.14, 14.5, 15.1, 15.2, 15.4, 15.5_

  - [x] 7.2 Create the quiz grading route in `ddi_ai/api/routers/quiz_grading.py`
    - Spec change (decision 2): the quiz submission response also returns the reference answer for each short-answer question. Rubrics stay out of the response.
    - `POST /api/courses/{slug}/quizzes/{quiz_id}/submissions` takes `{answers: {question_id: str | list[str]}}`, loads `courses/<slug>/quizzes/<quiz_id>.json` on the server, calls `score_quiz`, and returns the `QuizScore` JSON. For each question it adds the correct option ids (or correct order) and the explanation from `review_question`. It adds no rubric or reference answer.
    - Return 404 for a missing quiz, 422 for a malformed answer map, and 503 `quiz_unavailable` for a file that cannot be parsed. Do not write the file content to the log.
    - Use `COURSE_VIEW` and the same write limit. Store nothing.
    - _Requirements: 13.1, 13.2_

  - [x] 7.3 Register both routers and add their snapshot rows
    - In `ddi_ai/api/main.py`, add the two new routers to the `ROUTERS` list.
    - In `tests/access/route_policies.snapshot.json`, add only the rows for the five new routes. Do not change existing rows.
    - _Requirements: 10.2, 10.5_

  - [x] 7.4 Write property test for reloaded runs in `tests/api/test_exam_reload_property.py`
    - Spec change (decision 1): the reloaded view has no Exam_Deadline. Compare the questions and the run status only.
    - **Property 11: Reloaded run shows the same questions**
    - For any open stored run whose ids still exist in the banks, the view built on reload equals the view built at start, including the deadline. Use the route with `InMemoryExamStore`.
    - **Validates: Requirements 12.5**
    - _Requirements: 12.5_

  - [x] 7.5 Write property test for answer release in `tests/api/test_answer_free_output_property.py`
    - Spec change (decisions 1 and 2): Property 12 covers open and void runs before submission, and answers plus short-answer reference answers after any submission. The expired case is removed.
    - **Property 12: Answer release before and after submission**
    - For any drawn question, the learner projection before submission has no Quiz_Answer_Fields key and no correct option id. For any open, expired or void run, every response has no answer data. For any timely submission, the response carries answers and explanations for exactly the run's question ids. For any submitted quiz, the grading response carries answers and explanations for each question of that quiz and no rubric or reference answer.
    - **Validates: Requirements 10.7, 12.6, 12.11, 12.13, 13.1, 13.2**
    - _Requirements: 10.7, 12.6, 12.11, 12.13, 13.1, 13.2_

  - [x] 7.6 Write example API tests in `tests/api/test_practice_exam_api.py` and `tests/api/test_quiz_grading_api.py`
    - Spec change (decisions 1 and 2): remove the late-submission example and any time-limit assertion. Add a case where a short-answer question returns its reference answer after submission.
    - Practice exam: start returns 404 when certification is off, 409 `exam_pool_too_small` when the pool is too small, and 201 otherwise. A second start by the same Learner returns 201 with 10 kept and 10 new questions. Another user's run returns 404. An Author who owns the course cannot read the banks. Starting an exam returns no bank content. Submission after the deadline returns 409, is not scored, and returns no answers. A timely submission returns answers for the run's questions only.
    - Quiz grading: posting answers returns 200 with the score, the per-question correct flag, and the correct answer(s) and explanation.
    - _Requirements: 7.5, 12.4, 12.9, 12.11, 12.12, 13.1, 14.5, 14.6, 15.1, 15.2_

- [x] 8. Answer stripping, course detail fields and Answer_Bank access (Requirements 7.3, 8.1, 8.2, 13, 14)
  - [x] 8.1 Strip answer fields from learner-served documents in `ddi_ai/api/routers/courses.py`
    - Spec change (decision 3): strip only quiz questions, using `strip_quiz_answers`. Project rubrics, practice rubrics and their explanations stay in the non-Admin response.
    - In `get_course_file` (`GET /api/courses/{slug}/files/{path}`), for a non-Admin reading a `quizzes/` JSON file or `spec/course.json`, parse the bytes, call `strip_answer_fields`, and serialise the result. Admin responses are unchanged.
    - In `get_course` (`GET /api/courses/{slug}`), for a non-Admin, pass the embedded course document through `strip_answer_fields`.
    - _Requirements: 13.2, 13.3, 13.4_

  - [x] 8.2 Add the course detail fields in `ddi_ai/api/routers/courses.py`
    - Spec change (decision 1): `exam_settings` holds `question_count` and `pass_mark` only. Remove `time_limit_minutes`.
    - In `get_course`, add `current_run_sandbox_labs` (true when the Current_Run's `labs` param and its `lab_options.sandboxes` value are both true, false otherwise, or null when the course has no run; a run whose params lack `lab_options` counts `sandboxes` as true), `current_run_certification` (the Current_Run's `certification.enabled`, or null), and `exam_settings` (`question_count`, `pass_mark`, `time_limit_minutes` from `config.execute.practice_exam`, or null when certification is off for the Current_Run).
    - Keep every existing field unchanged.
    - _Requirements: 7.3, 8.1, 8.2, 8.5_

  - [x] 8.3 Write property test for Answer_Bank access in `tests/access/test_answer_bank_paths_property.py`
    - Spec change (decision 4): for a non-Admin, trailing spaces or doubled dots in an Answer_Bank path get HTTP 422. Letter case and trailing dots keep the 404. Property 16 is updated to match.
    - **Property 16: Answer_Bank access for non-Admins**
    - For any role other than Admin and any spelling of an Answer_Bank path (letter case, trailing dots, trailing spaces, folder dots), the file route returns 404 with the missing-file body. The non-Admin asset listing contains no Answer_Bank key. An Admin's request is not refused by the access rule.
    - **Validates: Requirements 14.1, 14.2, 14.3, 14.4, 14.6**
    - _Requirements: 14.1, 14.2, 14.3, 14.4, 14.6_

  - [x] 8.4 Write example tests in `tests/api/test_course_files_answer_keys.py` and `tests/api/test_course_detail_fields.py`
    - Spec change (decisions 1, 3 and 4): add the 422 case for trailing spaces and doubled dots, check that only quiz questions are stripped, and drop the `time_limit_minutes` check from the `exam_settings` cases.
    - The 404 body for a non-Admin on an Answer_Bank equals the body for a missing file.
    - The course detail response for a non-Admin has no Quiz_Answer_Fields key at any depth.
    - Four Current_Run cases for `current_run_sandbox_labs`: labs on with sandboxes on (true, note hidden), labs on with sandboxes off (false, note shown), labs off (false, note shown), and no Current_Run (null, note hidden, HTTP 200 and no 500 error).
    - The certified and uncertified cases return the right `exam_settings` values.
    - _Requirements: 7.3, 8.1, 8.2, 8.5, 13.3, 14.2_

- [x] 9. Checkpoint: API, access and config tests
  - `.\.venv\Scripts\python.exe -m pytest -m "not integration" tests\api tests\access -q`

- [x] 10. Luim_Advisor backend (Requirements 1, 2, 3.4, 4)
  - [x] 10.1 Create the brief model and slot logic in `ddi_ai/advisor/brief.py`
    - Create `ddi_ai/advisor/__init__.py`.
    - Add `CourseBrief` (pydantic, `extra="forbid"`) with the fields in the design, the length limits, NFC normalisation, and `stated_options` with only the keys the Learner stated.
    - Add `next_slot(brief)`, which returns `TOPIC`, `REASON`, `GOAL`, or done.
    - _Requirements: 1.1, 1.2, 3.4_

  - [x] 10.2 Write property test for slot order in `tests/advisor/test_brief_property.py`
    - **Property 5: Advisor slot order**
    - For any Course_Brief, `next_slot` returns the first unset slot in the order topic, reason, goal, or done. For any brief with an empty topic, the recommendation set is empty.
    - **Validates: Requirements 1.1, 1.2**
    - _Requirements: 1.1, 1.2_

  - [x] 10.3 Create the recommendation logic in `ddi_ai/advisor/recommend.py`
    - Add `recommend(brief, listed, limit=3)`. Tokens come from `fold()` in `ddi_ai/learning/search.py`, with words shorter than three characters and a stop-word list dropped.
    - Score each listed course by the brief tokens found in its title and `program_name`. Topic tokens count first. With an empty topic, only the reason and goal tokens count.
    - Exclude `offered_slugs`, sort by score (descending), title (case-folded) and slug, and return the first `limit`.
    - Build each reason from a fixed template. Add the lesson count and minutes from `course_lesson_count` and `course_duration_minutes` in `ddi_ai/billing/catalogue.py`, and leave out any fact the course JSON does not hold.
    - An empty result is the no-match outcome.
    - _Requirements: 1.3, 1.4, 1.5, 4.3_

  - [x] 10.4 Write property test for recommendation rules in `tests/advisor/test_recommend_property.py`
    - **Property 6: Recommendation rules**
    - For any catalogue and brief, the candidates are at most three, unique, listed, and not in `offered_slugs`. Every reason contains a brief token. The list is empty exactly when no listed course outside `offered_slugs` scores above zero.
    - **Validates: Requirements 1.3, 1.4, 1.5**
    - _Requirements: 1.3, 1.4, 1.5_

  - [x] 10.5 Write property test for catalogue facts in `tests/advisor/test_recommend_facts_property.py`
    - **Property 7: Recommendation facts come from the catalogue**
    - For any listed course, the lesson count and minutes in its reason equal the values computed from its course JSON. A fact that the course JSON does not hold is absent from the reason.
    - **Validates: Requirements 4.3**
    - _Requirements: 4.3_

  - [x] 10.6 Create the advisor prompt and service in `ddi_ai/advisor/prompt.py` and `ddi_ai/advisor/service.py`
    - `prompt.py` holds the advisor system prompt text.
    - `AdvisorService.turn(subject, brief, message, config)` runs `check_message` and `scan_sensitive` from `ddi_ai/assistant/guard.py` on the message. It takes the next slot, asks the LLM for the question through the reply function in `ddi_ai/assistant/service.py`, and runs `recommend` when all slots are set.
    - It runs each LLM reply through `filter_response`, `leaks_system_prompt` and `check_plan_facts` from `ddi_ai/assistant/guard.py`.
    - It returns `UNAVAILABLE_MESSAGE` when the provider is unavailable and `PROVIDER_CONFIG_MESSAGE` when it is not configured, with no recommendation in either case.
    - _Requirements: 2.1, 2.2, 2.3, 2.4, 4.1, 4.2, 4.3_

  - [x] 10.7 Write property test for unheld details in `tests/advisor/test_advisor_guard_property.py`
    - **Property 9: Unheld details are not stated**
    - For any reply and any set of held values, a monetary amount, contact detail or legal text not among the held values is removed or flagged by the guard before the reply is shown.
    - **Validates: Requirements 4.1**
    - _Requirements: 4.1_

  - [x] 10.8 Write example tests for the advisor service in `tests/advisor/test_advisor_service.py`
    - With a fake LLM, check that the guard runs on the message and on the reply.
    - Check that the unavailable and not-configured messages are returned, with no recommendation.
    - Check that a request for an unheld price gets the refusal text with no value suggested.
    - _Requirements: 2.2, 2.3, 2.4, 4.2_

  - [x] 10.9 Add the optional `advisor` field to the chat route in `ddi_ai/api/routers/assistant.py`
    - Add an optional `advisor: {brief: CourseBrief} | null` request field. When it is absent, the route behaves as before.
    - When it is present, call `AdvisorService.turn` and add an optional `advisor` object to the response, with `next_slot`, `question` and `recommendations`.
    - _Requirements: 2.1, 2.6, 10.5, 10.6_

  - [x] 10.10 Write route tests in `tests/api/test_advisor_route.py`
    - Check that the chat route creates no second endpoint and reuses the existing service (example for 2.1).
    - Check that a second user cannot read the first user's Advisor_Session or Course_Brief (example for 2.6).
    - _Requirements: 2.1, 2.6_

- [x] 11. Frontend advisor and create-form handoff (Requirements 2.5, 3)
  - [x] 11.1 Extend `prefillFromState` in `frontend/src/views/create/options.ts`
    - Accept `audience` (up to 200 code points) and `goals` (up to 10 items of up to 200 code points each), with the validation style of the existing fields. Keep every existing field and behaviour.
    - _Requirements: 3.1_

  - [x] 11.2 Create the prefill builder in `frontend/src/advisor/prefill.ts`
    - Add `buildAdvisorPrefill(brief, recommendation)`. It returns `program`, `audience` and `goals` from the brief and the recommendation, and adds an option key only for each option the Learner stated.
    - _Requirements: 3.1, 3.4_

  - [x] 11.3 Write property test for the prefill round trip in `frontend/src/advisor/prefill.property.test.ts`
    - **Property 8: Prefill round trip and stated options only**
    - For any valid brief and recommendation, `prefillFromState` applied to the router state from `buildAdvisorPrefill` returns the same program, audience and goals. The option keys are only those the Learner stated. The navigation URL has none of the brief text.
    - **Validates: Requirements 3.1, 3.4**
    - _Requirements: 3.1, 3.4_

  - [x] 11.4 Write example tests for `prefillFromState` in `frontend/src/views/create/options.test.ts`
    - Check that `audience` and `goals` are read, that invalid values are dropped, and that the existing fields behave as before.
    - _Requirements: 3.1_

  - [x] 11.5 Build the recommendation cards and wire them into the assistant
    - Create `frontend/src/advisor/RecommendationCards.tsx`. Each card has the reason text and a button that calls `navigate('/courses/new?builder=1', { state: { prefill } })`. The button is keyboard reachable.
    - In `frontend/src/assistant/AssistantContext.tsx`, hold the Course_Brief and `offered_slugs`, and send `advisor: {brief}` with each message.
    - In `frontend/src/assistant/Panel.tsx`, render the cards when the reply has `advisor.recommendations`, and keep the conversation in the `role="log"` region.
    - _Requirements: 2.5, 3.1, 3.2, 3.3_

  - [x] 11.6 Write component tests in `frontend/src/advisor/RecommendationCards.test.tsx`
    - Check that the cards render the reason text, that the button opens `/courses/new?builder=1` with the prefill state, that the prefilled fields are editable, and that generation starts only after the create button is pressed.
    - Run an axe check on the cards.
    - _Requirements: 2.5, 3.2, 3.3, 10.8_

- [x] 12. Frontend server-side quiz grading (Requirements 13.2, 13.5)
  - [x] 12.1 Add `submitQuizResponses` in `frontend/src/api/courses.ts`
    - Add a function that posts `{answers}` to `POST /api/courses/{slug}/quizzes/{quiz_id}/submissions` and returns the parsed response with the score, the per-question results and the review answers.
    - _Requirements: 13.5_

  - [x] 12.2 Make `frontend/src/courses/QuizView.tsx` grade on the server
    - Spec change (decision 2): show the reference answer for a short-answer question when the server returns one after submission.
    - On submit, call `submitQuizResponses` and render the returned score, the per-question `correct` flag, and the correct answer(s) and explanation the server returns.
    - Stop calling `scoreQuiz` from the component. Keep `scoreQuiz` exported in `frontend/src/courses/quiz.ts`, because `frontend/src/courses/quiz.test.ts` uses it.
    - _Requirements: 13.2, 13.5_

  - [x] 12.3 Write component tests in `frontend/src/courses/QuizView.test.tsx`
    - Spec change (decision 2): add a case that a short-answer reference answer is absent before submission and shown after it.
    - Check that submit sends the responses to the server, that `scoreQuiz` is not called, and that the server score is shown. Check that no answer or explanation is rendered before submission, and that the answers and explanations the server returns are rendered after submission.
    - _Requirements: 13.2, 13.5_

- [x] 13. Course outline additions (Requirements 7, 8, 12)
  - [x] 13.1 Create `frontend/src/views/course-outline/PracticeExamCard.tsx`
    - Spec change (decision 1): the card shows the question count and the pass mark only. Remove the time limit.
    - Show the question count, pass mark and time limit from `exam_settings` in a description list, and a start control. Show no question text and no option text.
    - Use the existing colour classes, with no new colour literal.
    - _Requirements: 7.3, 7.4, 10.1_

  - [x] 13.2 Create `frontend/src/views/course-outline/SandboxLabNote.tsx`
    - Render the note as a plain paragraph that states the course has no sandbox labs. Do not say labs will be added later.
    - _Requirements: 8.3, 8.4_

  - [x] 13.3 Create the practice exam client and runner
    - Spec change (decisions 1, 2 and 5): remove the countdown, the timer and the auto-submit at zero, and remove `deadline_at` from the client. Announce "Exam started" once through a live region and make no other announcement (Requirement 12.15). Show reference answers for short-answer questions after submission.
    - Create `frontend/src/api/practiceExam.ts` with start, reload and submit calls for the three routes in task 7.1.
    - Create `frontend/src/views/course-outline/PracticeExamRunner.tsx`. It shows the questions and a countdown from `deadline_at`, submits automatically at zero, and shows the server result with the correct answers and explanations for the run's questions only.
    - _Requirements: 12.5, 12.7, 12.11, 12.14_

  - [x] 13.4 Wire the card and note into `CourseOutlineView`
    - In `frontend/src/views/course-outline/CourseOutlineView.tsx`, render `PracticeExamCard` when `exam_settings` is present, and `SandboxLabNote` when `current_run_sandbox_labs` is `false`. A `null` value hides the note.
    - _Requirements: 7.1, 7.2, 8.1, 8.2_

  - [x] 13.5 Write property test for outline visibility in `frontend/src/views/course-outline/PracticeExamCard.property.test.tsx`
    - Spec change (decision 1): Property 20 checks that the card shows the question count and the pass mark, with no time limit.
    - **Property 20: Outline visibility and card content**
    - For any certification flag, the card is visible exactly when the flag is true. For any `current_run_sandbox_labs` value, the note is visible exactly when the value is false, and it is hidden when the value is null. The card shows the three settings and no question prompt or option text.
    - **Validates: Requirements 7.1, 7.2, 7.3, 7.4, 8.1, 8.2**
    - _Requirements: 7.1, 7.2, 7.3, 7.4, 8.1, 8.2_

  - [x] 13.6 Write component tests in `frontend/src/views/course-outline/SandboxLabNote.test.tsx`
    - Check that the note is a plain paragraph, that it states there are no sandbox labs, that it does not promise labs later, and that axe finds no violations.
    - Check the four Current_Run cases through CourseOutlineView: sandbox labs on (note hidden), labs on with sandboxes off (note shown), labs off (note shown), and no Current_Run (note hidden).
    - _Requirements: 8.1, 8.2, 8.3, 8.4, 8.5, 10.8_

  - [x] 13.7 Write component tests in `frontend/src/views/course-outline/PracticeExamRunner.test.tsx`
    - Spec change (decision 1): remove the fake-timer auto-submit test. Test that no countdown or timer renders, that "Exam started" is announced once and nothing else (Requirement 12.15), and that the server result shows after submission.
    - Using fake timers, check that the runner submits automatically when the countdown reaches zero, and that it shows the server result. Check that answers are neither shown nor scored in the browser before submission, and that after submission only the run's questions show answers.
    - _Requirements: 12.5, 12.7, 12.11_

- [x] 14. Brand_Kit output root and colour checks (Requirements 10.1, 10.9)
  - [x] 14.1 Write output-root test in `tests/branding/test_build_kit_output_root.py`
    - Write a synthetic Default_Branding tree under `tmp_path`, take a snapshot of the repository tree and of `tmp_path`, run `ddi_ai.branding.build_kit.main(["--out", str(tmp_path)])`, and take the snapshots again.
    - Assert that no file outside `tmp_path` was created, changed or removed.
    - _Requirements: 10.9_

  - [x] 14.2 Write colour-literal scan in `frontend/src/test/luimColourLiterals.test.ts`
    - Scan the new and changed files of this spec (`frontend/src/advisor/`, `frontend/src/views/course-outline/`, `frontend/src/views/create/options.ts`, `frontend/src/courses/QuizView.tsx`, `frontend/src/assistant/Panel.tsx`, `frontend/src/pages/newCourse/CourseOptionsFields.tsx`) for hex, `rgb(` and `hsl(` colour literals. Fail on any match.
    - _Requirements: 10.1_

- [x] 15. Lab options in the create form (Requirements 11.7, 16)
  - [x] 15.1 Update the request mapping in `frontend/src/pages/newCourseForm.ts`
    - Send `labs` from the "Include hands-on sandbox labs" toggle, and send `include_labs` with the same value. Send `sandboxes` and `demos` in `lab_options` from their controls.
    - Keep the existing `children_animation` field as the control for the Animated lessons control. Do not add a `lab_options.children_animation` key.
    - _Requirements: 11.7, 16.5, 16.6_

  - [x] 15.2 Keep both lab toggles bound to one state, and show the lab sub-options, in `frontend/src/pages/newCourse/CourseOptionsFields.tsx`
    - Keep both toggles: "Include labs" (its value is sent as `include_labs`) and "Include hands-on sandbox labs" (its value is sent as `labs`). Bind both to one lab state, so both show the same state and changing either one changes the other. Keep both labels as they are today.
    - Show "Sandbox labs" and "Demo recordings" directly under the "Include hands-on sandbox labs" toggle, each with a plain description. Show the "Animated lessons" control for `children_animation` as a separate control outside the lab toggle group, and keep it enabled while the toggle is off.
    - While the lab toggle is off, show "Sandbox labs" and "Demo recordings" as off and set `aria-disabled="true"` on each. Keep both in the keyboard focus order.
    - Give each control a visible focus indicator and link its description with `aria-describedby`. Use the existing colour classes, with no colour literal.
    - Test the shared state in task 15.4: both fields are sent with equal values, and toggling either toggle updates the other.
    - _Requirements: 16.1, 16.2, 16.3, 16.4, 16.5, 16.6, 10.1, 10.8_

  - [x] 15.3 Update the form request expectations in `frontend/src/pages/newCourseForm.test.ts`
    - Replace the `include_labs` request expectations with an assertion that `labs` and `include_labs` carry equal values in every request, and with `lab_options` expectations. Keep the strength of each assertion, and remove none.
    - _Requirements: 16.5_

  - [x] 15.4 Write component tests in `frontend/src/pages/newCourse/LabOptions.test.tsx`
    - Check the labels of both toggles, that both show the same state, that toggling either one updates the other, and that the generate request carries `labs` and `include_labs` with equal values. Check that the sub-options follow the "Include hands-on sandbox labs" toggle, that they are reachable in tab order with the keyboard, that they show as off with `aria-disabled="true"` when the lab state is off, that the Animated lessons control stays enabled when the lab state is off, and that axe finds no violations.
    - _Requirements: 16.1, 16.2, 16.3, 16.4, 16.5, 16.6, 10.8_

- [x] 16. Final checkpoint: full test suites
  - `.\.venv\Scripts\python.exe -m pytest -m "not integration" -q`
  - From `frontend/`: `npx vitest --run`

## Notes

- Test commands the user runs (the implementation does not run them):
  - Backend fast suite: `.\.venv\Scripts\python.exe -m pytest -m "not integration" tests\advisor tests\assessment tests\api tests\orchestrator tests\curriculum tests\voice tests\video tests\config tests\branding tests\access -q`
  - Backend full non-integration suite: `.\.venv\Scripts\python.exe -m pytest -m "not integration" -q`
  - Integration (needs Postgres): `.\.venv\Scripts\python.exe -m pytest -m integration tests\migrations -q`
  - Loudness check (needs ffmpeg on the PATH, integration set): `.\.venv\Scripts\python.exe -m pytest -m integration tests\video\test_loudness_measured.py -q`
  - Frontend, from `frontend/`: `npx vitest --run`
- Property tests use Hypothesis with `@settings(max_examples=100)` in Python and fast-check with `fc.assert(..., { numRuns: 100 })` in TypeScript. Each begins with the tag comment `Feature: luim-advisor-and-course-creation, Property N: <title>`.
- Existing tests are not deleted, skipped or weakened. Two kinds of change to existing tests are allowed: adding `style` to a whole-`voice_settings` expectation (task 1.3), and replacing `include_labs` request expectations with assertions that `labs` and `include_labs` carry equal values, and with `lab_options` expectations (task 15.3). Each keeps the strength of the original assertion.
- Requirement 9 is confirmed by the owner. The `style` value is 0.0 (the provider default), and stability (0.5) and similarity boost (0.75) keep their current values. Pace_Profile stability still applies per run.
- The `include_labs` field sets `labs` only when `labs` is absent, and it never decides a stage directly (task 2.1). `labs` always wins when both are sent. The Create_Course_Form sends both fields with the same value (task 15.1), so the alias never changes the result of a form request.
- Checkpoints (tasks 6, 9 and 16) are command-only steps.
- Requirement 17 is an open placeholder for further options. No task depends on it, and no Requirement 17 task is created until the owner lists the options. No task is waiting on Requirement 17 at this point.
- The children animation is independent of labs (Requirement 11.10). Task 2.7 tests that a labs-off children's course keeps its animation.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1", "1.2", "2.1", "3.1", "4.1", "4.2", "4.3", "5.1", "10.1", "11.1", "12.1", "13.1", "13.2", "13.3", "14.1", "15.1"] },
    { "id": 1, "tasks": ["1.3", "1.5", "1.6", "1.8", "2.2", "2.3", "2.4", "3.2", "4.4", "4.5", "4.6", "4.7", "4.8", "5.2", "5.3", "5.5", "7.2", "8.1", "10.2", "10.3", "11.2", "11.4", "12.2", "13.7", "15.2", "15.3"] },
    { "id": 2, "tasks": ["1.4", "1.7", "2.5", "2.6", "2.7", "3.3", "3.4", "5.4", "7.1", "8.2", "8.3", "10.4", "10.5", "10.6", "11.3", "11.5", "12.3", "15.4"] },
    { "id": 3, "tasks": ["7.3", "8.4", "10.7", "10.8", "10.9", "11.6", "13.4"] },
    { "id": 4, "tasks": ["7.4", "7.5", "7.6", "10.10", "13.5", "13.6", "14.2"] }
  ]
}
```
