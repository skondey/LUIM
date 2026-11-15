# Design Document: Luim Advisor and Course Creation

## Overview

This design covers the seven areas of `requirements.md`: the Luim_Advisor flow, course creation in any Discipline, the lab switch, the practice exam (draw, attempts and grading), quiz grading with answer stripping, the course outline additions, and the voice and loudness configuration. It also covers the Answer_Bank access rule and the Brand_Kit output rule. Most of the work extends code that already exists. The feature adds three backend modules (`ddi_ai/advisor/`, `ddi_ai/assessment/exam.py`, `ddi_ai/assessment/learner_view.py`), two route modules, one table with migration `0013`, and additive changes to the course routes, the assistant chat route and the frontend.

This revision applies the owner decisions on the children animation (Requirement 11.10), the two lab sub-options (Requirements 11 and 16), the Sandbox_Lab_Note rule (Requirement 8), quiz answers kept on disk (Requirement 13), the repeat-attempt draw (Requirement 15), answers and short-answer reference answers released after a submission (Requirements 12.11 and 13.1), and the measured loudness check (Requirement 9.7). The practice exam has no time limit, so the design has no deadline, countdown or late-submission rule.

The design follows these rules:

- Every stage decision and every grading decision is a pure function that takes its inputs explicitly. Routes, storage and the LLM sit around those functions. This keeps the correctness properties testable without a database or a model call.
- Learner-facing data passes through one projection, `strip_quiz_answers` or `learner_question`. No route builds a learner response from a raw stored quiz.
- Config is the only source of Exam_Settings and Voice_Settings at run time (Requirement 10.4).
- No step of this spec deletes a file (Requirement 10.9).

## Architecture

```mermaid
flowchart LR
    subgraph Browser
        AC[AssistantContext + Panel] -->|advisor brief per turn| CH
        NC[NewCoursePage via /courses/new?builder=1] -->|router state prefill| NC
        QV[QuizView] -->|responses| QS
        CO[CourseOutlineView + PracticeExamCard] -->|start, submit| PE
    end
    subgraph Backend
        CH[routers/assistant.py chat route] --> ADV[ddi_ai/advisor/service.py]
        ADV --> GUARD[ddi_ai/assistant/guard.py]
        ADV --> LLM[ddi_ai/assistant/service.py reply + llm/client.py]
        ADV --> REC[ddi_ai/advisor/recommend.py]
        REC --> CAT[ddi_ai/learning/catalog.py + billing/catalogue.py]
        PE[routers/practice_exam.py] --> EX[ddi_ai/assessment/exam.py]
        QS[routers/quiz_grading.py] --> SQ[quiz_generator.score_questions / score_quiz]
        EX --> SQ
        EX --> STORE[(practice_exam_runs)]
        EX --> BANKS[(question-bank-sNN.json)]
        FILES[routers/courses.py file and detail routes] --> LV[ddi_ai/assessment/learner_view.py]
    end
```

### Advisor state

The Advisor_Session moves through the slots in the order of Requirement 1. The server computes the next slot from the Course_Brief the browser sends with each turn. The server stores nothing beyond the existing assistant conversation record.

```mermaid
stateDiagram-v2
    [*] --> AskTopic
    AskTopic --> AskTopic : topic empty, undecided, ask again
    AskTopic --> AskReason : Learning_Topic set
    AskReason --> AskGoal : Learning_Reason set
    AskGoal --> Recommend : Professional_Goal set
    Recommend --> Recommend : Learner asks for other options
    Recommend --> PrefillOffer : no listed course matches
    Recommend --> CreateForm : Learner chooses a Recommendation
    PrefillOffer --> CreateForm : Learner accepts
    CreateForm --> [*]
```

### Practice exam sequence

```mermaid
sequenceDiagram
    participant L as Learner browser
    participant R as routers/practice_exam.py
    participant X as assessment/exam.py
    participant D as Answer_Banks (server only)
    participant T as practice_exam_runs
    L->>R: POST /api/courses/{slug}/practice-exam/runs
    R->>D: load Season_Banks (server side)
    R->>X: exam_pool(); draw_first_attempt or draw_repeat (seed = exam_seed(slug, run_id))
    R->>T: insert run (question_ids, kept and new ids, previous_run_id)
    R-->>L: question text and options only
    L->>R: POST .../runs/{run_id}/submission (answers)
    R->>T: lock run, check status is open
    R->>D: load the same question ids
    R->>X: score_questions(), pass_result()
    R->>T: status submitted, score
    R-->>L: totals, pass result, per-question correct flag, correct answers, explanations and short-answer reference answers for this run's questions
```

### Decisions

| Decision | Choice | Alternatives considered | Reason |
|---|---|---|---|
| Advisor reply path | Existing `POST` route in `ddi_ai/api/routers/assistant.py`, with an optional `advisor` object | A new advisor endpoint | Requirement 2.1 forbids a second chat endpoint. An optional field is additive, so existing clients keep working. |
| Advisor brief storage | Brief in `AssistantContext` in the browser, sent each turn, validated by the server | A new server table | No new table, and the brief follows the assistant isolation rules already in place. |
| Prefill transport | Router state `prefill`, as `PromptPanel` already does | Query string payload | Requirement 3.1 keeps learner text out of the URL, which avoids logs and history leaks. |
| Recommendation text | Templates with catalogue facts. The LLM writes only the questions. | LLM-written recommendation sentences | Requirement 4.3 needs course facts from the catalogue. Templates cannot invent a fact. |
| `include_labs` | Accepted input alias. It sets `labs` only when `labs` is absent. `labs` wins when both are sent. | Remove the field (rejects saved requests with 422). Alias that always overrides `labs` (breaks requests that send both). | Keeps every request valid. The owner chose this mapping. A request that omits `labs` and sends `include_labs: false` now turns labs off. Before this change `include_labs` was not read, so labs stayed on. |
| Exam draw | First Exam_Run: order the pool by SHA-256 of Exam_Seed and question id, take `question_count`. Repeat Exam_Run: keep `question_count` divided by two earlier questions by the same digest, then add the rest from unseen questions first (Requirement 15). | `random.Random(seed).sample`, or a fresh draw on every attempt | Digest ordering does not depend on the Python version, and the order is easy to test. Repeat draws keep half the questions, so Learners review earlier material. |
| Exam Seed scope | One Exam_Run (one attempt), as the glossary defines | One generation run | Each attempt has its own seed. A repeat attempt also keeps half of the earlier questions, so its questions are not a fresh draw. |
| Exam run storage | Table `practice_exam_runs` with ordered question ids, kept and new ids, and `previous_run_id` | Stateless signed token | One submission per run and the repeat rule need stored state. Stored ids keep the questions fixed on reload (Requirement 12.5). |
| Lab options | `labs` is the master switch. `lab_options` holds `sandboxes` and `demos`, each defaulting to true. Each option applies only while `labs` is on. | Single switch only (the earlier decision) | The owner asked for sub-options. The defaults keep existing runs unchanged. |
| Children animation gate | The effective animation is `children_animation` alone. It does not depend on `labs` or on `lab_options`. | Gate it on labs and on a `lab_options` key (the earlier decision) | `children_animation` is a video style, not a Lab_Stage. The owner confirmed it is independent of labs, so a labs-off children's course keeps its animation (Requirement 11.10). |
| Answers after submission | Correct answers, explanations and, for short-answer questions, reference answers are returned for the questions of a submitted run or quiz only. Quiz answers stay in the stored files on disk (Requirement 13.4), and rubrics stay out of every response. Project rubrics, practice rubrics and their explanations stay visible in the learner course document (Requirement 13.3). | Answers only in Answer_Banks (earlier decision) | The owner chose to show answers after submission. Repeat attempts can therefore reveal answers across attempts (see the known consequence in Component 3). |
| Quiz grading | `score_quiz`, already in `ddi_ai/assessment/quiz_generator.py`, behind a new route | New scoring code | Reuses tested scoring. Only the route is new. |

### Research and findings

No external research was needed. The facts below come from the repository, and the requirements cite them.

- `GenerateRequest` uses `extra="forbid"` (`ddi_ai/api/routers/courses.py`).
- `labs_enabled` and `LAB_STAGES` (`ddi_ai/orchestrator/stages.py`) implement the lab gate. `include_labs` has no reader in `ddi_ai/`.
- `frontend/src/pages/newCourseForm.ts` sends `include_labs` from `includeLabs` and `labs` from `sandboxLabs`.
- `score_quiz` (`ddi_ai/assessment/quiz_generator.py`) has no caller in the routers.
- `children_animation` is a video style run flag. The videos stage reads it from `execute["animation"]` (`ddi_ai/orchestrator/stages.py`, `ddi_ai/video_pipeline/animation.py`). It is not a Lab_Stage. `GenerateRequest` defaults it to false.
- `is_restricted_asset` (`ddi_ai/api/routers/courses.py`) restricts both Answer_Bank names to Admins, and the file route returns 404 to others.
- `frontend/src/courses/QuizView.tsx` scores locally with `scoreQuiz`. `frontend/src/courses/quiz.ts` reads `correct_option_ids`.
- `execute.practice_exam` in `config/base.yaml` and `PracticeExamSection` in `ddi_ai/config/schema.py` hold the Exam_Settings, which have three values and no time limit.
- `voice.elevenlabs` holds stability 0.5 and similarity boost 0.75. `ElevenLabsProvider.__init__` in `ddi_ai/voice_engine/providers/elevenlabs.py` repeats them, and `_tts_payload` sends `style` only when an option sets it.
- `voice.quality.target_lufs` and `video.audio.target_lufs` are both -16. `TARGET_LUFS` in `ddi_ai/voice_engine/preprocessing.py` and the `target_lufs` default in `ddi_ai/video_pipeline/ffmpeg.py` repeat the value.
- `apply_pace` in `ddi_ai/voice_engine/providers/elevenlabs.py` sets stability from the Pace_Profile on every run.
- `build_kit` in `ddi_ai/branding/build_kit.py` writes under `--out` and removes unlisted files under `assets/brand/` below that root.
- Migration `20270115_0012_branding_and_learning.py` is the current head.

## Components and Interfaces

### 1. Luim_Advisor (Requirements 1 to 4)

**Brief and slots, `ddi_ai/advisor/brief.py`.** `CourseBrief` is a pydantic model with `extra="forbid"`.

- `learning_topic: str` (1 to 120 code points after trimming and NFC). Empty means not yet answered.
- `learning_reason: str | None` (up to 500), `professional_goal: str | None` (up to 500), `audience: str | None` (up to 200), `goals: list[str]` (up to 10 items of up to 200 code points each).
- `stated_options`: a model with optional keys `children_animation: bool`, `voice`, `certification`, `labs: bool`. Only keys the Learner stated are present (Requirement 3.4).
- `offered_slugs: list[str]` (up to 50), the Recommendations already offered in the session (Requirement 1.4).

`next_slot(brief) -> Slot | None` is pure. It returns `TOPIC`, `REASON`, `GOAL`, or `None` when all three are set.

**Recommendation, `ddi_ai/advisor/recommend.py`.** `recommend(brief, listed, limit=3) -> RecommendationSet` is pure.

- `listed` is the list of catalogue entries that are listed (`is_listed` in `ddi_ai/billing/catalogue.py`). Each entry has its slug, title, `program_name` and course JSON.
- Tokens come from `fold()` in `ddi_ai/learning/search.py`. Words shorter than three characters and a short stop-word list are dropped.
- A course scores one point for each brief token found in its title or `program_name`. Learning_Topic tokens count first, then Learning_Reason and Professional_Goal tokens. When the Learning_Topic is empty, only the goal and reason tokens score (Requirement 1.3).
- Candidates have a score above zero, are not in `offered_slugs`, and are sorted by score (descending), title (case-folded) and slug. The first `limit` are returned.
- Each candidate has a reason text built from a fixed template. It names the matched brief term, and it adds the lesson count and minutes from `course_lesson_count` and `course_duration_minutes` in `ddi_ai/billing/catalogue.py`. A fact the catalogue does not hold is left out (Requirement 4.3).
- An empty result means the no-match path (Requirement 1.5).

**Service, `ddi_ai/advisor/service.py`.** `AdvisorService.turn(subject, brief, message, config)`:

1. `ddi_ai/assistant/guard.py` `check_message` checks the Learner message against `assistant.max_message_chars`, and `scan_sensitive` checks it for secrets and personal data.
2. The next slot comes from `next_slot`. For a slot the service asks the LLM for the question text through the reply function in `ddi_ai/assistant/service.py`, using the advisor prompt in `ddi_ai/advisor/prompt.py`.
3. When all slots are set, `recommend` runs and the service returns the candidates with their template reasons.
4. Each LLM reply passes through `filter_response` and `leaks_system_prompt` in `ddi_ai/assistant/guard.py`. Plan facts in a reply go through `check_plan_facts` (Requirement 4.1).
5. When the provider is unavailable, the service returns `UNAVAILABLE_MESSAGE`. When it is not configured, the service returns `PROVIDER_CONFIG_MESSAGE` and no recommendation (Requirements 2.3 and 2.4).

**Route, `ddi_ai/api/routers/assistant.py`.** The existing chat route accepts one new optional field, `advisor: {brief: CourseBrief} | null`. When it is absent, the route behaves as before. When it is present, the route calls `AdvisorService.turn` and adds an optional `advisor` object to the response, with `next_slot`, `question`, and `recommendations`. Existing clients ignore the new key.

**Create form handoff.** The Advisor card in `frontend/src/advisor/RecommendationCards.tsx` calls `navigate('/courses/new?builder=1', { state: { prefill } })`. `prefill` comes from `buildAdvisorPrefill(brief, recommendation)` in `frontend/src/advisor/prefill.ts`. The Create view reads it with `prefillFromState` in `frontend/src/views/create/options.ts`. That function already accepts `program`, `level`, `hours` and `demoEmphasis`. The change adds `audience` and `goals`, with the same validation style. Stated options are added only when the brief has them.

### 2. Course creation and the lab switch (Requirements 5, 6, 11)

**Lab switch and alias, `ddi_ai/api/routers/courses.py`.** `GenerateRequest` keeps `labs: bool = True` and `include_labs: bool = True`, and adds `lab_options: LabOptions` (defined in Data Models). A new `model_validator(mode="after")` uses `model_fields_set` to find which fields the request sent:

```python
@model_validator(mode="after")
def _labs_from_alias(self) -> GenerateRequest:
    if "labs" not in self.model_fields_set and "include_labs" in self.model_fields_set:
        self.labs = self.include_labs  # deprecated alias, only when labs is absent
    return self
```

`program_options()` keeps storing `include_labs` as the request sent it (Requirement 11.6) and stores the resolved `lab_options` object (Requirement 11.11). `labs_enabled` in `ddi_ai/orchestrator/stages.py` stays as it is. It reads `labs` only. `include_labs` reaches a stage only through the `labs` value that the validator sets.

Behaviour change to flag: a request that omits `labs` and sends `include_labs: false` now turns labs off. Before this change `include_labs` was not read, so the run kept labs on. The owner asked for the mapping to stay as documented, so an old client that sends only `include_labs` gets the new result. The shipped frontend sends `labs` and `include_labs` with the same value (Requirement 16.5). Because `labs` wins, its result is the same as before.

**Lab stages and lab options, `ddi_ai/orchestrator/stages.py`.** `run_stage_names` already drops `LAB_STAGES` when `labs_enabled` is false, and `LABS_OFF_REASON` is the stage log text. The change adds the option gates:

- `sandboxes` runs only when `labs` is on and `lab_options.sandboxes` is true. `demos` runs only when `labs` is on and `lab_options.demos` is true. A stage skipped by a false option gets a stage-log reason that names that option.
- The children animation has no gate on labs or on `lab_options`. The videos stage reads `children_animation` from `execute["animation"]` as it does today. A labs-off children's course keeps its animation (Requirements 6.6 and 11.10).
- `LabOptions` defaults both keys to true, so a request without `lab_options` selects the same stages as before. The `children_animation` field keeps its existing false default.

Tests confirm the existing behaviour (Requirements 6.1 to 6.6) and the new gates (Requirements 6.5, 11.8 to 11.10).

**Lab sub-options in the create form, `frontend/src/pages/newCourse/CourseOptionsFields.tsx`.** Two toggles share one lab state (Requirement 16.1): "Include labs", whose value is sent as `include_labs`, and "Include hands-on sandbox labs", whose value is sent as `labs`. Changing either toggle changes the other, and both show the same state. Directly under the "Include hands-on sandbox labs" toggle the form shows "Sandbox labs" (`lab_options.sandboxes`) and "Demo recordings" (`lab_options.demos`). The "Animated lessons" control is the existing `children_animation` field. It sits outside the lab toggle group, stays enabled when the toggle is off, and is not sent as a lab option (Requirement 16.6). On submit the form sends `labs` and `include_labs` with the same value, so the server gets the same answer from both fields (Requirement 16.5).

**Non-technical courses, `ddi_ai/curriculum/engine.py` and `ddi_ai/agents/curriculum_architect.py`.** A constant `CODE_DOMAINS = {"software", "cloud", "data", "security"}` marks the domains that use code and terminal practice. The engine and the Architect both filter `terminal_sandbox` and `code_sandbox` out of a topic's modalities when the domain is outside `CODE_DOMAINS` (Requirement 5.4). This matches the existing `SCREEN_DOMAINS` set. The Assessment Designer (`ddi_ai/agents/assessment_designer.py`) builds questions from each lesson's script, so Practice_Exam questions already follow the Discipline (Requirement 5.3).

**Course detail additions, `ddi_ai/api/routers/courses.py` `get_course`.** The response gets three additive fields, read from the Current_Run params and the config:

- `current_run_sandbox_labs: bool | null`. It is true only when the Current_Run's Labs_Flag and `lab_options.sandboxes` are both true, and false otherwise. It is null when the course has no run, and the route returns HTTP 200 in that case (Requirement 8.5). A run whose params lack `lab_options` counts `sandboxes` as true.
- `current_run_certification: bool | null`
- `exam_settings: {question_count, pass_mark} | null`, present only when certification is on for the Current_Run. The values come from `config.execute.practice_exam`.

### 3. Practice exam (Requirement 7 and Requirement 12)

**Pure logic, `ddi_ai/assessment/exam.py`.**

- `exam_seed(course_slug, run_id) -> str`: the hex SHA-256 of `f"{course_slug}|{run_id}"`.
- `exam_pool(banks) -> list[Question]`: all questions of the Season_Banks, in season order and then bank order. A question id that already appeared is skipped.
- `draw_first_attempt(pool, seed, count) -> list[Question]`: raises `ExamPoolTooSmall` when `len(pool) < count`. Otherwise it sorts the pool by `sha256(f"{seed}|{question.id}")` and returns the first `count`. Used for a Learner's first Exam_Run on a course.
- `draw_repeat(pool, previous_ids, seen_ids, seed, count) -> RepeatDraw`: returns `kept_ids` and `new_ids`. It raises `ExamPoolTooSmall` when `len(pool) < count`. It keeps the previous ids that are still in the pool, ordered by digest, up to `count // 2` (10 by default). Candidates are the pool minus the kept ids. Candidates that are not in `seen_ids` come first, in digest order, and the rest of `new_ids` is filled from the seen candidates in digest order. The ids that the run presents are `kept_ids + new_ids`, in that order (Requirement 15).
- `RepeatDraw` holds `kept_ids`, `new_ids` and the presented `question_ids`.
- `score_exam(questions, answers) -> ExamScore` uses `score_questions` from `ddi_ai/assessment/quiz_generator.py`. The new function `score_questions` is a public wrapper over the existing `_score_question`. `score_quiz` is unchanged. `ExamScore` holds `earned`, `total`, `score`, `passed` and the per-question results.
- `pass_result(earned, total, pass_mark) -> bool`: true when `earned / total >= pass_mark`. A total of zero is refused earlier by validation.
- `is_open(run) -> bool`: true while the run status is `open`. It reads no clock, because a run has no time limit.

**Learner projection, `ddi_ai/assessment/learner_view.py`.**

- `learner_question(question) -> dict` returns the id, type, select mode, prompt, optional code, and the option ids and texts (or ordering items). It never returns `correct_option_ids`, `correct_order`, `rubric`, `reference_answer`, `explanation`, `accepted_answers` or `learning_outcome_id`.
- `strip_quiz_answers(value) -> value` removes every `Quiz_Answer_Fields` key from each quiz question of a parsed JSON value. A quiz question is a question in the `questions` list of a Learner_Quiz_File, or in the `questions` list of a `quiz` object in `spec/course.json`. Keys outside quiz questions, such as project rubrics, practice rubrics and their explanations, are kept. It is idempotent.
- `review_question(question) -> dict` returns the correct option ids (or the correct order) and the explanation. Routes call it only after a submission (Requirements 12.11 and 13.1). For a short-answer question it also returns the reference answer. It never returns the rubric.

**Storage, `ddi_ai/assessment/exam_store.py`.** `SqlExamStore` and `InMemoryExamStore` implement the same protocol: `create`, `get`, `submit` and `void`. `submit` locks the row with `SELECT ... FOR UPDATE` in SQL, so a second submission sees status `submitted` and gets 409.

**Routes, `ddi_ai/api/routers/practice_exam.py`.** All three routes declare `COURSE_VIEW` from `ddi_ai/api/routers/access.py` and a per-user write limit built with `user_write_limit` from `ddi_ai/api/routers/learning.py`.

| Route | Result |
|---|---|
| `POST /api/courses/{slug}/practice-exam/runs` | 201 with `run_id`, `question_count`, `pass_mark`, and `questions` (learner projection). 404 when certification is off for the Current_Run. 409 `exam_pool_too_small`. |
| `GET /api/courses/{slug}/practice-exam/runs/{run_id}` | The same questions while open, with no answer data. The stored result with the review answers after a submission. No answer data for a void run. 404 for another user's run. 409 `exam_bank_changed` when a stored id is missing from the banks. |
| `POST /api/courses/{slug}/practice-exam/runs/{run_id}/submission` | 200 with totals, `passed`, and per-question `correct`, `earned`, `correct_answer` (correct option ids or correct order), `explanation` and, for a short-answer question, `reference_answer`, for this run's questions only. 409 `exam_already_submitted` for a second submission. |

Requests bodies are `StrictModel` types. The answers map is capped at 200 questions, with each answer up to 1000 characters.

**Known consequence (accepted by the owner).** A Learner who repeats exams can see the correct answers and explanations of every question across attempts. Each submission releases the answers of its own run, and repeat draws reach the whole Exam_Pool over time. The owner accepted this consequence.

**Migration `0013`, `migrations/versions/20270201_0013_practice_exam_runs.py`.** It creates `practice_exam_runs` with `id uuid pk`, `user_id uuid fk users.id on delete cascade`, `course_slug varchar(255)`, `question_ids jsonb` (ordered), `count int`, `pass_mark float`, `started_at timestamptz`, `status varchar(16)` (`open`, `submitted`, `void`), `submitted_at timestamptz null`, `earned float null`, `total float null`, `passed bool null`, `kept_question_ids jsonb` (ordered, empty for a first run), `new_question_ids jsonb` (ordered), and `previous_run_id uuid null` as a foreign key to `practice_exam_runs.id` with `on delete set null`. `question_ids` holds `kept_question_ids` followed by `new_question_ids`. An index on `(user_id, course_slug, started_at)` finds the previous run and the seen question ids. The downgrade drops the table only. The table holds no answer keys and no answers. Its rows are included in the data export and the account deletion (`ddi_ai/privacy/export.py` and `ddi_ai/privacy/deletion.py`).

### 4. Quiz grading and answer stripping (Requirement 13)

**Grading route, `ddi_ai/api/routers/quiz_grading.py`.** `POST /api/courses/{slug}/quizzes/{quiz_id}/submissions` declares `COURSE_VIEW` and the write limit. The body is `{answers: {question_id: str | list[str]}}`. The route loads `courses/<slug>/quizzes/<quiz_id>.json` on the server, calls `score_quiz`, and returns the `QuizScore` JSON. `QuestionResult` is unchanged. The route then adds to each question's result the correct option ids (or correct order), the explanation and, for a short-answer question, the reference answer, read from the stored quiz with `review_question` after the score is computed (Requirements 13.1 and 13.2). Rubrics are not added. Nothing is stored.

**Stripping, `ddi_ai/api/routers/courses.py`.** Quiz files keep their answers on disk (Requirement 13.4). Non-Admin reads of those files never return them through the course file route or the course detail route, and frontend bundles carry none. Only quiz questions are stripped, so project rubrics, practice rubrics and their explanations stay visible (Requirement 13.3). A Learner receives correct answers and explanations only in the submission response (Requirements 13.1 and 13.6).

- `get_course_file` (`GET /api/courses/{slug}/files/{path}`): when the caller is not an Admin and the path is a `quizzes/` JSON file or `spec/course.json`, the route parses the bytes, calls `strip_quiz_answers`, and serialises the result. Admin responses are unchanged.
- `get_course` (`GET /api/courses/{slug}`): for non-Admins, the embedded course document goes through `strip_quiz_answers` before it is returned, because `Season.quiz.questions` can hold questions inline (`ddi_ai/models/course.py`).

**Frontend.**

- `frontend/src/courses/QuizView.tsx` sends responses with `submitQuizResponses` (new, in `frontend/src/api/courses.ts`). It renders the server `QuizScore` and the per-question `correct` flag. It no longer calls `scoreQuiz`.
- `frontend/src/courses/quiz.ts` keeps its parsing. It treats missing answer fields as normal, and `scoreQuiz` stays exported for the existing tests in `frontend/src/courses/quiz.test.ts`.

### 5. Answer_Bank access (Requirement 14)

One behaviour change is the 422 rule for non-Admins (Requirement 14.4): an Answer_Bank path with trailing spaces or doubled dots gets HTTP 422 before the restricted-asset lookup. Letter case and trailing dots keep the 404 that `is_restricted_asset` and `get_course_file` already return, and `list_course_assets` still hides these files from non-Admins. The other change is test coverage: the path spellings in `tests/api/test_course_files_answer_keys.py` plus a property test, and the server-side read in `practice_exam.py` and `quiz_grading.py`.

### 6. Course outline additions (Requirements 7 and 8)

- `frontend/src/views/course-outline/CourseOutlineView.tsx` (existing, changed) renders `PracticeExamCard` when `exam_settings` is present, and `SandboxLabNote` when `current_run_sandbox_labs` is `false`. A `null` value hides the note.
- `frontend/src/views/course-outline/PracticeExamCard.tsx` (new) shows the question count and the pass mark in a description list, with no time limit, and a start control. It shows no question text and no option.
- `frontend/src/views/course-outline/PracticeExamRunner.tsx` (new) shows the questions and a submit control. It has no countdown, no timer and no time-remaining text. It makes one announcement, "Exam started", when the run starts (Requirement 12.15). It shows the server result with the correct answers, explanations and, for short-answer questions, reference answers, for the run's questions only.
- `frontend/src/views/course-outline/SandboxLabNote.tsx` (new) is a plain paragraph in the outline. It states that the course has no sandbox labs.
- Colours use the classes the outline already uses. No colour literal is added (Requirement 10.1).

### 7. Voice settings and loudness (Requirement 9)

- `ddi_ai/config/schema.py`: `ElevenLabsSection` gains `style: float = Field(default=0.0, ge=0.0, le=1.0)`.
- `config/base.yaml`: `voice.elevenlabs` gains `style: 0.0`. `stability: 0.5`, `similarity_boost: 0.75`, `voice.quality.target_lufs: -16`, and `video.audio.target_lufs: -16` stay as they are.
- `ddi_ai/voice_engine/providers/elevenlabs.py`: the constructor takes `style`. Its defaults for `stability`, `similarity_boost` and `style` come from the field defaults of `ElevenLabsSection()`, so the provider holds no literal. `_tts_payload` always sends `voice_settings.style`, unless an option sets its own value. The existing `from_config` already passes the three values. `apply_pace` is unchanged, so a Pace_Profile stability still wins per run (Requirement 9.1).
- `ddi_ai/voice_engine/preprocessing.py`: `TARGET_LUFS` is set from `VoiceQuality.model_fields["target_lufs"].default`, not from a literal. `PreprocessConfig.from_config` already reads `voice.quality.target_lufs`.
- `ddi_ai/video_pipeline/ffmpeg.py`: the `target_lufs` default comes from `VideoAudio.model_fields["target_lufs"].default`. `from_config` already reads `video.audio.target_lufs`.
- `ddi_ai/api/routers/courses.py`: the credit estimate counts characters only, so no change is needed (Requirement 9.5).
- Library_Voice refusal: `_owned_provider_profile` already returns 403 (Requirement 9.6). No change.
- Existing tests that compare a whole `voice_settings` dict must add `style`. The expected value is the new default. No assertion is removed.
- **Loudness acceptance check (Requirement 9.7).** This is an integration test that needs ffmpeg on the PATH.
  - What is rendered: a 30-second test signal from ffmpeg's `anoisesrc` source with a fixed seed. It is passed through the loudnorm audio step of `ddi_ai/video_pipeline/ffmpeg.py`, with `I` set to `video.audio.target_lufs` read from the Config_Loader. The output is written as a WAV file in a temporary directory.
  - What is measured: the integrated loudness in LUFS. ffmpeg's `ebur128` filter reports it in its summary as `I`. The test runs `ffmpeg -hide_banner -nostats -i <sample.wav> -af ebur128=peak=none -f null -` and reads the `I:` value from the `Integrated loudness` block on stderr.
  - Pass rule: the absolute difference between the measured `I` and the Loudness_Target is at most 1.0 LU.
  - Markers: `integration` and `ffmpeg`. When ffmpeg is not on the PATH the test is skipped with that reason. The integration run must show it as executed before the check counts as passed.

### 8. Brand_Kit output root (Requirement 10.9)

`ddi_ai/branding/build_kit.py` stays as it is. Its output is limited to the `--out` root and it removes unlisted files only under `<out>/assets/brand/`. The change is a test that runs `main(["--out", tmp_path])` and checks that no file appears or changes outside `tmp_path`. The spec adds no step that deletes a file.

### File change list

| File | Action | Purpose |
|---|---|---|
| `ddi_ai/advisor/__init__.py`, `brief.py`, `recommend.py`, `prompt.py`, `service.py` | Create | Advisor brief, slots, recommendation and turn logic (Req 1 to 4) |
| `ddi_ai/api/routers/assistant.py` | Change | Optional `advisor` request and response fields (Req 2, 3) |
| `ddi_ai/assistant/service.py`, `ddi_ai/assistant/guard.py` | Reuse only | Reply function, guard checks (Req 2) |
| `frontend/src/advisor/RecommendationCards.tsx`, `frontend/src/advisor/prefill.ts` | Create | Recommendation cards and prefill builder (Req 3) |
| `frontend/src/assistant/AssistantContext.tsx`, `frontend/src/assistant/Panel.tsx` | Change | Hold the brief and render cards (Req 2.5) |
| `frontend/src/views/create/options.ts` | Change | `prefillFromState` accepts `audience` and `goals` (Req 3.1) |
| `ddi_ai/api/routers/courses.py` | Change | `GenerateRequest` alias validator, `LabOptions`, course detail fields, file and detail stripping (Req 5, 6, 9, 11, 13) |
| `ddi_ai/orchestrator/stages.py` | Change | Lab option gates and the children animation gate (Req 6, 11.8 to 11.10) |
| `frontend/src/pages/newCourseForm.ts`, `frontend/src/pages/newCourse/CourseOptionsFields.tsx` | Change | Send `labs`, `include_labs` (same value) and `lab_options`; two lab toggles bound to one state, and lab sub-option controls (Req 11.7, 16) |
| `frontend/src/pages/newCourseForm.test.ts` | Change | Replace `include_labs` request expectations with equality assertions for `labs` and `include_labs`, and with `lab_options` expectations; no assertion removed (Req 16.5) |
| `tests/video/test_loudness_measured.py` | Create | Measured loudness acceptance check (Req 9.7) |
| `ddi_ai/curriculum/engine.py`, `ddi_ai/agents/curriculum_architect.py` | Change | Filter code modalities for non-technical domains (Req 5.4) |
| `ddi_ai/assessment/exam.py` | Create | Exam seed, pool, draw, score and pass rule (Req 12) |
| `ddi_ai/assessment/exam_store.py` | Create | SQL and in-memory run stores (Req 12.10) |
| `ddi_ai/assessment/learner_view.py` | Create | Learner projection and `strip_quiz_answers` (Req 12.6, 12.11, 13.2, 13.3) |
| `ddi_ai/assessment/quiz_generator.py` | Change (additive) | Public `score_questions` wrapper; `score_quiz` unchanged (Req 12.7, 13.1) |
| `ddi_ai/api/routers/practice_exam.py` | Create | Start, reload and submit routes (Req 12) |
| `ddi_ai/api/routers/quiz_grading.py` | Create | Server-side quiz submission (Req 13.1) |
| `ddi_ai/api/main.py` | Change | Add the two new routers to the `ROUTERS` list |
| `ddi_ai/api/routers/access.py` | No change expected | The new routes reuse `COURSE_VIEW` and the existing write limit (Req 10.2) |
| `tests/access/route_policies.snapshot.json` | Change | Add the new route rows only |
| `ddi_ai/db/tables.py` | Change | `PracticeExamRun` table definition |
| `migrations/versions/20270201_0013_practice_exam_runs.py` | Create | Table `practice_exam_runs` (Req 12) |
| `ddi_ai/privacy/export.py`, `ddi_ai/privacy/deletion.py` | Change | Include and delete the run rows |
| `docs/privacy/pii_inventory.yaml` | Change | Add a row for `practice_exam_runs` |
| `frontend/src/courses/QuizView.tsx`, `frontend/src/courses/quiz.ts` | Change | Server grading and display (Req 13.5) |
| `frontend/src/api/courses.ts` | Change | `submitQuizResponses`, practice exam client calls |
| `frontend/src/views/course-outline/CourseOutlineView.tsx` | Change | Mount the card and note (Req 7, 8) |
| `frontend/src/views/course-outline/PracticeExamCard.tsx`, `PracticeExamRunner.tsx`, `SandboxLabNote.tsx` | Create | Outline additions (Req 7, 8) |
| `ddi_ai/config/schema.py`, `config/base.yaml` | Change | `voice.elevenlabs.style`, loudness value check, removal of `execute.practice_exam.time_limit_minutes` (Req 9, 12) |
| `ddi_ai/voice_engine/providers/elevenlabs.py` | Change | Defaults from the schema, `style` in payload (Req 9.1, 9.4) |
| `ddi_ai/voice_engine/preprocessing.py`, `ddi_ai/video_pipeline/ffmpeg.py` | Change | Loudness defaults from the schema (Req 9.2, 9.4) |
| `ddi_ai/branding/build_kit.py` | No change | Output-root test only (Req 10.9) |

## Data Models

**`GenerateRequest` (existing, changed).** `labs: bool = True` is the Labs_Flag. `include_labs: bool = True` is the Deprecated_Lab_Field. The after-validator in Component 2 sets `labs` from `include_labs` only when `labs` was absent. No other existing field changes.

**`LabOptions` (new, optional field `lab_options` of `GenerateRequest`).** `extra="forbid"`, with `sandboxes: bool = True` and `demos: bool = True`. Each default keeps the current stages. A missing key takes its default. Any other key, including `children_animation`, is rejected with HTTP 422, as Requirement 11.12 states. The children animation is not a lab option and reads only the `children_animation` run flag.

**`CourseBrief` (new, `ddi_ai/advisor/brief.py`).** Fields as listed in Component 1. `extra="forbid"`. Trimmed and NFC-normalised text. `offered_slugs` holds slugs only.

**`Recommendation` (new).** `slug: str`, `title: str`, `reason: str` (template text), `lessons: int | None`, `minutes: int | None`. `lessons` and `minutes` are `None` when the catalogue does not hold them.

**`ExamRun` (new, table `practice_exam_runs`).** Columns as listed in Component 3. `question_ids` is the ordered list of the presented question ids, `kept_question_ids` followed by `new_question_ids`. `kept_question_ids` and `new_question_ids` record the composition, and `previous_run_id` links a Repeat_Attempt to its previous Exam_Run. The run holds no question text and no answer. `status` moves `open` to `submitted` (on a submission), or `open` to `void` (when a stored id is missing from the banks).

**`ExamSettings` (existing config, `PracticeExamSection`).** `bank_questions_per_season: 12`, `question_count: 20`, `pass_mark: 0.75`. Only `question_count` and `pass_mark` are used at run time. `time_limit_minutes` is removed from the schema and from `config/base.yaml`. `bank_questions_per_season` is used by the banks stage.

**`ExamScore` (new, `ddi_ai/assessment/exam.py`).** `earned: float`, `total: float`, `score: float` (earned divided by total), `passed: bool`, `pass_mark: float`, `results: list[QuestionResult]`. `QuestionResult` is the existing model.

**`QuizScore` (existing, unchanged).** The response of the quiz grading route.

**`ElevenLabsSection` (existing, changed).** `stability: float = 0.5`, `similarity_boost: float = 0.75`, `style: float = 0.0`. Each field is in `[0, 1]`.

**`VoiceQuality.target_lufs` and `VideoAudio.target_lufs` (existing, unchanged).** Each defaults to -16 and is set to -16 in `config/base.yaml`.

**Course detail additions (existing response, additive).** `current_run_sandbox_labs: bool | null`, `current_run_certification: bool | null`, `exam_settings: {question_count: int, pass_mark: float} | null`.

**Advisor response (existing chat response, additive).** `advisor: {next_slot: "topic" | "reason" | "goal" | "done", question: str | null, recommendations: list[Recommendation]} | null`.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system-essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: Lab switch resolution

For any GenerateRequest body in which `labs`, `include_labs` and `lab_options` are each either absent or valid, the body validates. The effective Labs_Flag equals `labs` when `labs` is sent, else `include_labs` when that is sent, else true. Each `lab_options` key that is absent takes its default, true. `program_options()` stores the `include_labs` value the request sent and the resolved `lab_options`. The stage selection depends only on the effective Labs_Flag and the effective Lab_Options.

**Validates: Requirements 11.1, 11.2, 11.3, 11.4, 11.6, 11.7, 11.11**

### Property 2: Lab stage gate and order

For any configured stage list, any Labs_Flag and any Lab_Options, the selected stages contain no name from `LAB_STAGES` when the flag is false. When the flag is true, `sandboxes` is selected only when `lab_options.sandboxes` is true, `demos` only when `lab_options.demos` is true, and every other configured stage is selected. The selected stages are in `EXECUTE_STAGES` order. Run params that include `include_labs` do not change the selection.

**Validates: Requirements 6.1, 6.5, 11.5, 11.8, 11.9**

### Property 3: Non-code modalities for non-technical topics

For any topic whose domain is outside `CODE_DOMAINS` and any list of proposed hands-on modalities, the modalities assigned to its lessons contain neither `terminal_sandbox` nor `code_sandbox`.

**Validates: Requirements 5.4**

### Property 4: Any non-blank Discipline is accepted

For any non-blank string of up to 200 code points as the `program` field, a GenerateRequest with every other field at its default validates and keeps the program text unchanged.

**Validates: Requirements 5.1**

### Property 5: Advisor slot order

For any Course_Brief, `next_slot` returns the first unset slot of the order Learning_Topic, Learning_Reason, Professional_Goal, and returns done when all three are set. For any brief whose Learning_Topic is empty, the recommendation set is empty.

**Validates: Requirements 1.1, 1.2**

### Property 6: Recommendation rules

For any catalogue of listed courses and any Course_Brief with its `offered_slugs`, the candidate list has at most three entries with no repeated slug. Every slug is a listed course, and none is in `offered_slugs`. Every reason text contains at least one token from a brief answer. The list is empty exactly when no listed course outside `offered_slugs` scores above zero, and only then does the result carry the no-match outcome with the prefill offer.

**Validates: Requirements 1.3, 1.4, 1.5**

### Property 7: Recommendation facts come from the catalogue

For any listed course, the lesson count and minutes stated in its recommendation reason equal the values computed from its course JSON. A fact that the course JSON does not hold is absent from the reason.

**Validates: Requirements 4.3**

### Property 8: Prefill round trip and stated options only

For any valid Course_Brief and Recommendation, `prefillFromState` applied to the state built by `buildAdvisorPrefill` returns the same program, audience and goals. The prefill contains an option key only for each option the Learner stated. The navigation URL contains none of the brief text.

**Validates: Requirements 3.1, 3.4**

### Property 9: Unheld details are not stated

For any advisor reply and any set of held values, a monetary amount, contact detail or legal text that is not among the held values is removed or flagged by the guard before the reply is shown.

**Validates: Requirements 4.1**

### Property 10: Exam draw and pool

For any banks, the Exam_Pool holds each question id once, at the position of its first occurrence in season order. For any Exam_Pool and any Exam_Seed, when the pool holds at least `question_count` questions, the first-attempt draw returns exactly `question_count` questions, all from the pool, with no id repeated, in digest order. When the pool holds fewer, the draw raises `ExamPoolTooSmall`. The same Exam_Seed always gives the same draw.

**Validates: Requirements 12.1, 12.2, 12.3, 12.4**

### Property 11: Reloaded run shows the same questions

For any open Exam_Run whose question ids all still exist in the Season_Banks, the learner view built on reload equals the view built when the run started.

**Validates: Requirements 12.5**

### Property 12: No answer data in learner-facing exam and quiz output

Answer release is tested in two stages.

- Before submission: for any drawn question, the learner projection contains no Quiz_Answer_Fields key and no correct option id. For any open or void Exam_Run, every response contains no Answer_Key, correct option id, correct order, rubric, reference answer or explanation.
- After a submission: for any Exam_Run, the response contains the correct answer(s), the explanation and, for each short-answer question, the reference answer, for exactly the question ids of that run, and nothing for any other question. For any submitted quiz, the grading response contains the correct answer(s), the explanation and, for each short-answer question, the reference answer, for each question of that quiz, and no rubric.

**Validates: Requirements 10.7, 12.6, 12.11, 12.13, 13.1, 13.2**

### Property 13: Exam scoring and pass rule

For any drawn questions and any answers, the score equals the sum of points of the questions answered correctly. For any pass_mark in [0, 1], `passed` is true exactly when earned divided by total is at least `pass_mark`.

**Validates: Requirements 12.7, 12.8**

### Property 14: Exam attempt state machine

For any sequence of submissions against one Exam_Run, the first submission is accepted and scored while the run is open, and the run becomes submitted. Every later submission is refused with HTTP 409 and error code `exam_already_submitted`, and is not scored. No answer is scored more than once.

**Validates: Requirements 12.7, 12.10**

### Property 15: Learner projection strips answer fields

For any JSON course document, `strip_quiz_answers` removes every Quiz_Answer_Fields key from each quiz question and keeps every other key and value, including project rubrics, practice rubrics and their explanations. Applying it twice gives the same result as applying it once. For an Admin, the stored document is returned unchanged.

**Validates: Requirements 13.3, 13.4**

### Property 16: Answer_Bank access for non-Admins

For any role other than Admin and any spelling of an Answer_Bank path, the file route responds HTTP 404 with the missing-file body when the spelling differs only by letter case or trailing dots, and HTTP 422 when the path has trailing spaces or doubled dots. The course asset listing for a non-Admin contains no Answer_Bank key. An Admin's request for the same path is not refused by the access rule.

**Validates: Requirements 14.1, 14.2, 14.3, 14.4, 14.6**

### Property 17: Configured voice settings reach the ElevenLabs request

For any stability, similarity_boost and style in [0, 1] set in `voice.elevenlabs`, and with no Pace_Profile applied, every request body the ElevenLabs provider builds has `voice_settings` equal to those values.

**Validates: Requirements 9.1**

### Property 18: Configured loudness reaches the audio stages

For any Loudness_Target in [-70, 0] set in `video.audio.target_lufs` and in `voice.quality.target_lufs`, the loudnorm filter built for the video contains `I` equal to that target, and the enrolment preprocessing config holds the same target.

**Validates: Requirements 9.2**

### Property 19: Credit estimate depends only on characters

For any Voice_Settings values and any narration text, the credit estimate equals the character count of the text, and the estimate is the same after any change to the Voice_Settings.

**Validates: Requirements 9.5**

### Property 20: Outline visibility and card content

For any certification flag of the Current_Run, the Practice_Exam_Card is visible exactly when the flag is true. The Sandbox_Lab_Note is visible exactly when the Current_Run has no sandbox labs, that is when its Labs_Flag or its `lab_options.sandboxes` is false. It is hidden when the course has no Current_Run. The card shows the question count and pass mark from the Exam_Settings, and it shows no time limit, no question prompt and no option text.

**Validates: Requirements 7.1, 7.2, 7.3, 7.4, 8.1, 8.2**

### Property 21: Repeat draw composition

For any Exam_Pool holding at least `question_count` questions, any ids of a previous Exam_Run, any set of Seen_Questions and any Exam_Seed, a Repeat_Attempt presents exactly `question_count` unique questions. Its Kept_Questions are the previous ids that are in the pool, ranked first by the digest of the new Exam_Seed, up to `question_count` divided by two. Its New_Questions contain no kept id. When the pool holds at least as many questions that are not Seen_Questions as New_Questions are needed, every New_Question is not a Seen_Question. When every previous id is in the pool, the draw has exactly `question_count` divided by two Kept_Questions.

**Validates: Requirements 15.1, 15.2, 15.3, 15.4, 15.6**

## Error Handling

| Condition | Response or behaviour | Requirement |
|---|---|---|
| LLM provider unavailable | Advisor returns `UNAVAILABLE_MESSAGE`. No recommendation is made. | 2.3 |
| LLM provider not configured | Advisor returns `PROVIDER_CONFIG_MESSAGE`. No recommendation is made. | 2.4 |
| Learner message fails `check_message` or `scan_sensitive` | The existing guard refusal is returned. The message is not sent to the LLM. | 2.2 |
| Advisor `brief` fails validation (length, type, unknown key, more than 50 `offered_slugs`) | HTTP 422 naming the field. | 1.1 |
| `include_labs` is not a boolean | HTTP 422 from Pydantic, as today. | 11.2 |
| `labs` and `include_labs` both sent and different | No error. `labs` is used and `include_labs` is ignored. | 11.4 |
| Exam pool smaller than `question_count`, or no banks | HTTP 409 `exam_pool_too_small`. No run is created. | 12.4 |
| Repeat attempt where some previous question ids are no longer in the Exam_Pool | Kept questions are the ids that still exist. The rest of the run is drawn from New_Questions, so the run still presents `question_count` unique questions. | 15.6 |
| `lab_options` with an unknown key (for example `children_animation`) or a non-boolean value | HTTP 422 from Pydantic (`extra="forbid"`). | 11.7, 11.12 |
| Void Exam_Run read again | The response carries the run status and no answer data. | 12.13 |
| Answer_Bank path with trailing spaces or doubled dots, from a non-Admin | HTTP 422. The file is not read. | 14.4 |
| Certification off for the Current_Run | HTTP 404 on the start route. The card is hidden. | 7.2 |
| Course has no Current_Run | Course detail returns HTTP 200 with the Current_Run fields null. The Sandbox_Lab_Note is hidden and no error is raised. | 8.5 |
| Run belongs to another user | HTTP 404. The run is not revealed. | 12.12 |
| Stored question id missing from the banks on reload or submit | HTTP 409 `exam_bank_changed`. The run becomes `void`. No score is given. | 12.5 |
| Second submission | HTTP 409 `exam_already_submitted`. | 12.10 |
| Quiz file missing for a quiz submission | HTTP 404 `file not found`, the same body as other missing files. | 13.1 |
| Quiz file cannot be parsed | Quiz submission returns HTTP 503 `quiz_unavailable`. The error log does not contain the file content. For a non-Admin read, the file route returns HTTP 404. | 13.2 |
| Answer map malformed or over the size limits | HTTP 422. | 13.1 |
| Config value outside its bound (for example `style` > 1, or a loudness target below -70) | The Config_Loader rejects the file at startup and names the field path. | 9.4 |
| `build_kit` cannot write under `--out` | Non-zero exit with the path in the message. Nothing is written outside `--out`. | 10.9 |

## Testing Strategy

**Dual approach.** Unit and example tests cover fixed cases, integration points and error responses. Property tests cover the 21 properties above. Each property has one test. Criteria that test one function were combined during reflection: the lab switch criteria (11.1 to 11.4 and 11.6) form Property 1, the stage gate (6.1 and 6.5) forms Property 2, the outline visibility rules (7.1, 7.2, 8.1 and 8.2) form Property 20, the no-answer-key rule (10.7, 12.11 and 13.2) forms Property 12, the strip rule (13.3 and 13.4) forms Property 15, the attempt rules (12.7 and 12.10) form Property 14, and the access rules (14.1 to 14.4) form Property 16, and the repeat draw rules (15.1 to 15.4 and 15.6) form Property 21. The 10-kept, 10-new composition also has an example acceptance test (15.1 to 15.4). Python property tests use Hypothesis with `@settings(max_examples=100)`. Frontend property tests use fast-check with `fc.assert(..., { numRuns: 100 })`. Every property test begins with the comment `Feature: luim-advisor-and-course-creation, Property N: <title>`.

**Test layout.**

Backend (pytest):

- `tests/advisor/test_brief_property.py` (Property 5)
- `tests/advisor/test_recommend_property.py` (Property 6)
- `tests/advisor/test_recommend_facts_property.py` (Property 7)
- `tests/advisor/test_advisor_service.py` (examples for 2.2 to 2.4 and 4.2, with a fake LLM)
- `tests/advisor/test_advisor_guard_property.py` (Property 9)
- `tests/api/test_advisor_route.py` (example for 2.1 and the isolation check 2.6)
- `tests/api/test_course_labs_alias_property.py` (Property 1)
- `tests/api/test_any_discipline_property.py` (Property 4)
- `tests/orchestrator/test_lab_stage_gate_property.py` (Property 2)
- `tests/orchestrator/test_labs_off_run.py` (examples for 5.2, 5.3, 6.2, 6.3 and 6.4)
- `tests/orchestrator/test_labs_off_animation.py` (examples for 6.6 and 11.10: a labs-off children's course keeps its animation)
- `tests/api/test_course_detail_fields.py` (examples for 8.1, 8.2 and 8.5: the four Current_Run cases, and a course with no run returns HTTP 200)
- `tests/curriculum/test_non_technical_modality_property.py` (Property 3)
- `tests/assessment/test_exam_draw_property.py` (Property 10)
- `tests/assessment/test_exam_scoring_property.py` (Property 13)
- `tests/assessment/test_exam_attempt_state_property.py` (Property 14), using `InMemoryExamStore`
- `tests/assessment/test_learner_view_strip_property.py` (Property 15)
- `tests/api/test_practice_exam_api.py` (examples for 7.5, 12.12 and 14.5, and the 409 and 404 responses)
- `tests/api/test_quiz_grading_api.py` (example for 13.1)
- `tests/api/test_exam_reload_property.py` (Property 11) and `tests/api/test_answer_free_output_property.py` (Property 12)
- `tests/access/test_answer_bank_paths_property.py` (Property 16), extending `tests/api/test_course_files_answer_keys.py`
- `tests/voice/test_elevenlabs_settings_property.py` (Property 17)
- `tests/video/test_loudness_config_property.py` (Property 18)
- `tests/voice/test_credit_estimate_property.py` (Property 19)
- `tests/config/test_voice_config_literals.py` (examples for 9.3, 9.4 and 10.4, a static scan)
- `tests/branding/test_build_kit_output_root.py` (example for 10.9, run with a temporary `--out`)
- `tests/migrations/test_0013_roundtrip.py` (integration, marker `integration`)
- `tests/assessment/test_exam_repeat_property.py` (Property 21)
- `tests/assessment/test_exam_repeat_example.py` (acceptance example for 15.1 to 15.4: 10 kept and 10 new questions)
- `tests/video/test_loudness_measured.py` (example for 9.7, marked `integration` and `ffmpeg`)

Frontend (vitest, fast-check, axe through the existing setup):

- `frontend/src/advisor/prefill.property.test.ts` (Property 8)
- `frontend/src/advisor/RecommendationCards.test.tsx` (examples for 2.5, 3.2 and 3.3)
- `frontend/src/views/create/options.test.ts` (extended for `audience` and `goals`)
- `frontend/src/courses/QuizView.test.tsx` (example for 13.5, and that no answer field is rendered)
- `frontend/src/views/course-outline/PracticeExamCard.property.test.tsx` (Property 20 for the card)
- `frontend/src/views/course-outline/SandboxLabNote.test.tsx` (examples for 8.3 and 8.4, the four Current_Run cases for 8.1, 8.2 and 8.5 through the outline, and axe)
- `frontend/src/views/course-outline/PracticeExamRunner.test.tsx` (no countdown or timer, one "Exam started" announcement and nothing else, and the server result)
- `frontend/src/pages/newCourse/LabOptions.test.tsx` (examples for 16.1 to 16.6, including the shared toggle state and equal `labs` and `include_labs` values, with axe)

Existing tests stay. Where an existing assertion compares a whole `voice_settings` object, add `style` to the expected value. Do not remove the assertion.

**Commands** (the user runs these after the implementation tasks):

- Backend, fast suite: `.\.venv\Scripts\python.exe -m pytest -m "not integration" tests\advisor tests\assessment tests\api tests\orchestrator tests\curriculum tests\voice tests\video tests\config tests\branding tests\access -q`
- Backend, full non-integration suite: `.\.venv\Scripts\python.exe -m pytest -m "not integration" -q`
- Migration and store checks (needs Postgres): `.\.venv\Scripts\python.exe -m pytest -m integration tests\migrations -q`
- Loudness check (needs ffmpeg on the PATH, integration set): `.\.venv\Scripts\python.exe -m pytest -m integration tests\video\test_loudness_measured.py -q`
- Frontend, from `frontend/`: `npx vitest --run`
