# Requirements Document

## Introduction

This feature adds three capabilities to LUIM and extends the existing course pipeline:

1. **Luim_Advisor**: a conversational agent that asks a Learner what they want to learn, why, and what their professional goals are. It then recommends a listed catalogue course, or pre-fills the Create_Course_Form. It helps Learners who cannot decide what to study.
2. **Course creation in any Discipline**: any subject or profession can become a course, including non-technical ones such as sourdough baking. Lab stages skip cleanly when labs are off.
3. **Course outline additions**: a Practice_Exam_Card when certification is on, and a Sandbox_Lab_Note when the course has no sandbox labs. The Practice_Exam is graded on the server and has no time limit.

The document also records the owner's decisions on the practice-exam settings and repeat-attempt draw, server-side grading with answers released after submission, the voice polish settings, and the lab switch with lab sub-options. Requirements 9 through 16 record those decisions. Requirement 17 is an open placeholder for further options.

The feature builds on two existing specs. `.kiro/specs/paid-access-security-and-assistant` provides the Admin, Author and Learner roles, Entitlements, the Access_Gate, Assistant isolation and WCAG 2.1 AA. `.kiro/specs/luim-rebrand-and-custom-branding` provides Effective_Branding and the Brand_Kit colours. Terms defined in those glossaries keep their meaning here. Voice provider changes are out of scope, because `.kiro/specs/elevenlabs-voice-connect` covers them.

Code paths in this document use the current `ddi_ai/` names. If the rename to `luim/` in the rebrand spec lands first, the same modules keep their roles under the new path.

### Findings from reading the repository

These facts shaped the requirements below:

- The Assistant_Framework exists. `ddi_ai/assistant/service.py` defines UNAVAILABLE_MESSAGE and PROVIDER_CONFIG_MESSAGE, and `ddi_ai/assistant/guard.py` holds the message and reply checks. `frontend/src/assistant/Panel.tsx` renders the panel, and `frontend/src/assistant/AssistantContext.tsx` holds the conversation state.
- `GenerateRequest` in `ddi_ai/api/routers/courses.py` uses `extra="forbid"`. Removing a field from it would reject every saved request that still sends that field with a 422 error. That is why `include_labs` stays as an input (Requirement 11).
- `labs` is a boolean field of `GenerateRequest` that defaults to true. `labs_enabled` in `ddi_ai/orchestrator/stages.py` reads it, and `LAB_STAGES` names the `sandboxes` and `demos` stages that it skips.
- `include_labs` is a program option copied into `run.params`. No code in `ddi_ai/` reads it to make a decision. The frontend sends both fields: `frontend/src/pages/newCourseForm.ts` maps the "Include labs" toggle to `include_labs` and the "Include hands-on sandbox labs" toggle to `labs`.
- The Exam_Settings are in `config/base.yaml` under `execute.practice_exam`, and `PracticeExamSection` in `ddi_ai/config/schema.py` holds the same defaults. The practice exam has three Exam_Settings with no time limit, so `time_limit_minutes` is removed from both files. `score_quiz` in `ddi_ai/assessment/quiz_generator.py` already scores a quiz on the server, but no route calls it.
- Answer_Banks (`assessments/practice_exam.json` and `assessments/question-bank-<season>.json`) are already restricted to Admins by `is_restricted_asset` in `ddi_ai/api/routers/courses.py`. Non-Admins receive a 404.
- Learner quiz files under `courses/<slug>/quizzes/` hold `correct_option_ids`, and `frontend/src/courses/QuizView.tsx` grades them in the browser. The answers therefore reach the browser today. The `Quiz` model in `ddi_ai/models/course.py` can also hold questions inside the course document.
- Loudness is set in `voice.quality.target_lufs` and `video.audio.target_lufs`, both -16 in `config/base.yaml`. `PreprocessConfig.from_config` and the FFmpeg audio settings read these keys. The constant `TARGET_LUFS` in `ddi_ai/voice_engine/preprocessing.py` and the default in `ddi_ai/video_pipeline/ffmpeg.py` are fallbacks only.
- ElevenLabs stability (0.5) and similarity boost (0.75) are in `voice.elevenlabs`. The `ElevenLabsProvider` constructor repeats both values as defaults. No `style` value is configured. Pace profiles in `ddi_ai/pacing/profile.py` set their own ElevenLabs stability, which `apply_pace` applies per run.
- The ElevenLabs cloned-voice check in `ddi_ai/api/routers/courses.py` (`_owned_provider_profile`) returns HTTP 403 for a voice that the caller has not linked to one of their profiles.
- `ddi_ai/branding/build_kit.py` writes under the `--out` directory, which defaults to the repository root. It also removes unlisted files in `assets/brand/` under that directory.
- Migration `0012` (`20270115_0012_branding_and_learning.py`) is the current head.

## Glossary

- **Platform**: The LUIM web application: the Python backend (Luim_Package), the React dashboard (`frontend/`) and storage. It is the same system called Platform in the paid-access spec.
- **Luim_Package**: The Python backend package. Today it is `ddi_ai/`. The rebrand spec renames it to `luim/`.
- **Learner**, **Author**, **Admin**: The roles defined in the paid-access spec. Every role that is not Admin is a non-Admin.
- **Config_Loader**: The existing configuration loader, defined in `ddi_ai/config/schema.py` and read from `config/base.yaml`.
- **Assistant_Framework**: The existing assistant code: `ddi_ai/assistant/service.py`, `ddi_ai/assistant/guard.py`, the LLM client in `ddi_ai/llm/client.py`, and the frontend files `frontend/src/assistant/Panel.tsx` and `frontend/src/assistant/AssistantContext.tsx`.
- **Luim_Advisor**: The conversational agent that interviews a Learner and recommends courses. It is presented under the Assistant_Name and runs inside the Assistant_Framework.
- **Advisor_Session**: One conversation between the Luim_Advisor and one signed-in Learner.
- **Course_Brief**: The answers a Learner gives in an Advisor_Session. It holds the Learning_Topic, the Learning_Reason and the Professional_Goal, plus any audience or goals the Learner states.
- **Learning_Topic**: The subject or profession the Learner wants to learn.
- **Learning_Reason**: Why the Learner wants to learn the Learning_Topic.
- **Professional_Goal**: What the Learner wants to do with the learning in work or career.
- **Recommendation**: A listed catalogue course that the Luim_Advisor offers, with a reason that refers to at least one answer in the Course_Brief. "Program" in this document means a listed catalogue course. The Platform has no separate program catalogue.
- **Create_Course_Form**: The course creation form made of `frontend/src/pages/NewCoursePage.tsx`, `frontend/src/pages/newCourseForm.ts` and `frontend/src/pages/newCourse/CourseOptionsFields.tsx`.
- **Discipline**: Any subject, craft or profession that a course can teach, for example software engineering, sourdough baking or electrical installation.
- **Non_Technical_Course**: A course whose Discipline involves no software, code or computing environment, for example sourdough baking.
- **Course_Generator**: The existing course generation pipeline that a `GenerateRequest` in `ddi_ai/api/routers/courses.py` starts.
- **Spec_Stage**, **Narration_Stage**, **Video_Stage**: The existing pipeline stages that write the course specification, the narration and the video.
- **Lab_Stage**: Either of the two existing stages `sandboxes` and `demos` named in `LAB_STAGES` in `ddi_ai/orchestrator/stages.py`. They build sandbox labs and demo recordings.
- **Labs_Flag**: The `labs` field of `GenerateRequest`. It is the master switch for the Lab_Stages and the Sandbox_Lab_Note. Each Lab_Option applies only while the Labs_Flag is on.
- **Lab_Options**: The optional `lab_options` object of `GenerateRequest`, with the boolean keys `sandboxes` and `demos`, each defaulting to true (Requirement 11). The children animation is not a Lab_Option. It depends only on the `children_animation` run flag.
- **Labs_Off**: The state of a generation run whose Labs_Flag is false.
- **Deprecated_Lab_Field**: The `include_labs` field of `GenerateRequest`. It is accepted for existing clients. It sets the Labs_Flag only when `labs` is absent, and it never decides a stage directly (Requirement 11).
- **Current_Run**: The latest generation run that produced the course content of a course. A Current_Run has sandbox labs only when its Labs_Flag and its `lab_options.sandboxes` are both true. The Sandbox_Lab_Note follows whether the Current_Run has sandbox labs.
- **Practice_Exam**: The assessment that the existing `practice_exam_stage` in `ddi_ai/orchestrator/stages.py` builds for a course with the certification option enabled. A Learner takes it in an Exam_Run.
- **Season_Bank**: The set of exam questions for one season of a course, stored as `courses/<slug>/assessments/question-bank-<season>.json`.
- **Answer_Bank**: The files `courses/<slug>/assessments/practice_exam.json` and every `courses/<slug>/assessments/question-bank-<season>.json`.
- **Answer_Key**: For any question, the correct option ids, correct order, rubric, reference answer and explanation.
- **Exam_Settings**: The three values in the configuration section `execute.practice_exam`: `bank_questions_per_season` (12), `question_count` (20) and `pass_mark` (0.75). A practice exam has no time limit.
- **Exam_Pool**: Every question of every Season_Bank of one course. A question id that appears in more than one Season_Bank counts once.
- **Exam_Run**: One Learner's attempt at a Practice_Exam. It has its own id, a start time and an owner. It stays open until the Learner submits it or it becomes void.
- **Exam_Seed**: The SHA-256 digest of the course slug, a separator and the Exam_Run id. It orders the Exam_Pool for that Exam_Run.
- **Repeat_Attempt**: An Exam_Run that a Learner starts on a course after an earlier Exam_Run of that course, in any status.
- **Kept_Questions**: The questions a Repeat_Attempt carries over from the previous Exam_Run of the same Learner and course. Their count is `question_count` divided by two, which is 10 with the default.
- **New_Questions**: The questions a Repeat_Attempt adds from the Exam_Pool, excluding its Kept_Questions.
- **Seen_Question**: A question id that appeared in any earlier Exam_Run of the same Learner on the same course.
- **Practice_Exam_Card**: The card on the Course_Outline that shows the Exam_Settings a Learner sees before starting a Practice_Exam.
- **Course_Outline**: The course page that lists the sections and lessons of a course.
- **Sandbox_Lab_Note**: The plain text the Course_Outline shows in place of sandbox lab items when the Current_Run has no sandbox labs (Requirement 8).
- **Learner_Quiz_File**: A quiz file under `courses/<slug>/quizzes/`, including the language subfolders.
- **Learner_Served_Document**: Any course JSON that a non-Admin can read through the course file route or the course detail route. This includes every Learner_Quiz_File and the course document `spec/course.json`.
- **Quiz_Answer_Fields**: The keys `correct_option_ids`, `correct_option_id`, `correct_ids`, `correct_order`, `rubric`, `reference_answer`, `explanation` and `accepted_answers`, wherever they appear in a quiz question (a question of a Learner_Quiz_File or of a quiz in `spec/course.json`). Project rubrics, practice rubrics and their explanations belong to items that are not quiz questions, and Requirement 13.3 keeps them visible.
- **Server_Grading**: Scoring a learner's answers on the server against the Answer_Key, and returning only the score fields.
- **Voice_Settings**: The ElevenLabs `stability`, `similarity_boost` and `style` values in the configuration section `voice.elevenlabs`.
- **Loudness_Target**: The integrated loudness, in LUFS, that voice enrolment recordings and rendered video audio aim for. It is read from `voice.quality.target_lufs` for enrolment recordings and from `video.audio.target_lufs` for video. Both are -16 LUFS.
- **Voice_Polish**: The work in Requirement 9: Voice_Settings and Loudness_Target are held in the configuration, and the stages read them from there.
- **Library_Voice**: An ElevenLabs shared-library voice that has no linked Voice_Profile.
- **Voice_Profile**: A voice profile the Platform holds for a Learner or Author, cloned or linked.
- **Brand_Colours**: The colours in the Brand_Kit (`discovery/brand_kit.json`) or the Theme_Tokens of Effective_Branding from the rebrand spec.
- **Brand_Kit_Regeneration**: Running the Brand_Kit generator `python -m ddi_ai.branding.build_kit`.
- **Assistant_Name**: The name under which the Assistant is presented, as defined in the rebrand spec.

## Requirements

### Requirement 1: Luim advisor asks what the learner wants

**User Story:** As a learner who does not know what to study, I want Luim to ask what I want to learn, why, and what my professional goals are, so that the course it suggests fits me.

#### Acceptance Criteria

1. WHEN a Learner opens a new Advisor_Session, THE Luim_Advisor SHALL ask for the Learning_Topic, then the Learning_Reason, then the Professional_Goal.
2. WHILE the Learning_Topic is empty, THE Luim_Advisor SHALL ask a follow-up question about the Learning_Topic and SHALL make no Recommendation.
3. WHEN a Learner says they are undecided or names no Learning_Topic, THE Luim_Advisor SHALL offer up to three candidate directions, each taken from a listed course in the Platform catalogue, and SHALL give one sentence per direction that links it to an answer in the Course_Brief.
4. WHEN a Learner asks for other options, THE Luim_Advisor SHALL offer up to three directions that were not offered earlier in the same Advisor_Session.
5. IF the Platform catalogue has no listed course that matches the Course_Brief, THEN THE Luim_Advisor SHALL say so and SHALL offer to pre-fill the Create_Course_Form for a new course on the Learning_Topic.

### Requirement 2: Luim advisor reuses the Assistant framework

**User Story:** As a platform engineer, I want the Luim_Advisor built on the existing Assistant_Framework, so that guard rules, provider handling and isolation stay in one place.

#### Acceptance Criteria

1. THE Luim_Advisor SHALL produce each reply through the Assistant_Framework service in `ddi_ai/assistant/service.py` and the existing LLM client, and SHALL NOT add a second LLM client or a second chat endpoint.
2. THE Luim_Advisor SHALL pass each Learner message and each generated reply through the existing guard in `ddi_ai/assistant/guard.py`, with no rule removed or weakened.
3. WHEN the LLM provider is unavailable, THE Luim_Advisor SHALL return the UNAVAILABLE_MESSAGE of the Assistant_Framework service.
4. IF the LLM provider is not configured, THEN THE Luim_Advisor SHALL return the PROVIDER_CONFIG_MESSAGE of the Assistant_Framework service and SHALL make no Recommendation.
5. THE Luim_Advisor SHALL show its conversation in the existing assistant panel (`frontend/src/assistant/Panel.tsx`) and SHALL keep its conversation state in AssistantContext.
6. THE Luim_Advisor SHALL keep each Advisor_Session and Course_Brief visible only to the Learner who owns it, under the Assistant isolation rules of the paid-access spec.

### Requirement 3: Luim advisor recommends and pre-fills the create form

**User Story:** As a learner, I want Luim to recommend a course and fill in the create form for me, so that I can start quickly without retyping my answers.

#### Acceptance Criteria

1. WHEN a Learner chooses a Recommendation, THE Luim_Advisor SHALL open the Create_Course_Form at `/courses/new?builder=1` with the topic, audience and goals of that Recommendation and of the Course_Brief passed in the router state as `prefill`, and SHALL NOT place any of those values in the URL.
2. WHEN the Create_Course_Form is pre-filled, THE Create_Course_Form SHALL keep every pre-filled field editable.
3. THE Create_Course_Form SHALL start a generation run only after the Learner presses its create button.
4. THE Luim_Advisor SHALL set a course option (`children_animation`, `voice`, `certification` or `labs`) only when the Learner states a preference for it in the Advisor_Session. Otherwise the Create_Course_Form SHALL use its existing default for that option.

### Requirement 4: Luim advisor states only facts the platform holds

**User Story:** As an Admin, I want Luim to state only real prices, plans, contact details, legal text and owner names, so that learners never receive invented information.

#### Acceptance Criteria

1. THE Luim_Advisor SHALL state a price, plan, fee, discount, contact detail, legal text or owner name only when the Platform holds that value in the Org_Branding or in configuration.
2. IF a Learner asks for a price, plan, fee, discount, contact detail, legal text or owner name that the Platform does not hold, THEN THE Luim_Advisor SHALL say that the Platform does not hold that detail and SHALL NOT suggest a value.
3. THE Luim_Advisor SHALL state course facts, such as length, number of lessons, certification availability and labs availability, only when those facts come from the Platform catalogue.

### Requirement 5: Create a course in any discipline

**User Story:** As a learner or author, I want to create a course in any discipline or profession, so that non-technical subjects such as sourdough baking get the same pipeline as technical ones.

#### Acceptance Criteria

1. THE Course_Generator SHALL accept any Discipline with a non-empty Learning_Topic as the course topic, and SHALL NOT restrict topics to a fixed list of technical categories.
2. WHEN a course is generated for any Discipline, including a Non_Technical_Course, THE Course_Generator SHALL run the Spec_Stage, the Narration_Stage and the Video_Stage.
3. WHEN a course is generated for a Non_Technical_Course, THE Course_Generator SHALL build examples, lesson scripts and Practice_Exam questions from the Discipline of that course.
4. WHEN a course is generated for a Non_Technical_Course with the Labs_Flag on, THE Course_Generator SHALL assign only hands-on practice modalities that need no code sandbox, and SHALL NOT assign the `terminal_sandbox` or `code_sandbox` modality.

### Requirement 6: Labs and sandbox stages skip cleanly when labs are off

**User Story:** As an Author, I want a course with labs off to finish without sandbox stages, so that non-technical courses do not fail for lack of lab infrastructure.

#### Acceptance Criteria

1. WHEN a generation run has Labs_Off, THE Course_Generator SHALL skip every Lab_Stage of that run.
2. WHEN a generation run has Labs_Off, THE Course_Generator SHALL call no sandbox provider during that run.
3. WHEN a Lab_Stage is skipped, THE Course_Generator SHALL record in the stage log of the run the reason for the skip: labs turned off when the Labs_Flag is false, or the Lab_Options key that is false when the Labs_Flag is true.
4. WHEN a generation run has Labs_Off, THE Course_Generator SHALL complete the run with no failed stage.
5. WHILE a generation run has the Labs_Flag on, THE Course_Generator SHALL run each Lab_Stage whose Lab_Options key is true, in the order used before this feature.
6. WHEN a generation run has Labs_Off, THE Spec_Stage, the Narration_Stage and the Video_Stage SHALL run and produce their existing outputs, and the Video_Stage SHALL apply the children animation when the `children_animation` run flag is true, as Requirement 11.10 states.

### Requirement 7: Practice-exam card on the course outline

**User Story:** As a learner, I want to see a practice-exam card on the course outline when certification is on, so that I know what the exam covers before I start.

#### Acceptance Criteria

1. WHERE the certification option is enabled for a course, THE Course_Outline SHALL show a Practice_Exam_Card.
2. WHILE the certification option is disabled, THE Course_Outline SHALL hide the Practice_Exam_Card.
3. THE Practice_Exam_Card SHALL show the exam question count and the pass mark from the Exam_Settings, and SHALL show no time limit.
4. THE Practice_Exam_Card SHALL show no question text, no answer option, no Answer_Key and no hint about a correct option.
5. WHERE the certification option is enabled and the Learner may view the course, THE Practice_Exam_Card SHALL offer a control that starts an Exam_Run as Requirement 12 defines.

### Requirement 8: Sandbox-lab note where labs are off

**User Story:** As a learner, I want the course outline to say when a course has no sandbox labs, so that I do not wait for labs that will not appear.

#### Acceptance Criteria

1. WHILE the Current_Run of a course has no sandbox labs, THE Course_Outline SHALL show the Sandbox_Lab_Note in place of the sandbox lab items. The Current_Run has no sandbox labs when its Labs_Flag is false or its `lab_options.sandboxes` is false.
2. WHILE the Current_Run of a course has sandbox labs, THE Course_Outline SHALL hide the Sandbox_Lab_Note. The Current_Run has sandbox labs when its Labs_Flag and its `lab_options.sandboxes` are both true.
3. THE Sandbox_Lab_Note SHALL state that the course has no sandbox labs, and SHALL NOT state or imply that labs will be added later.
4. THE Sandbox_Lab_Note SHALL be plain text in the Course_Outline, so that screen readers announce it.
5. IF a course has no Current_Run, THEN THE Platform SHALL return the course detail with HTTP 200 and null values for the Current_Run fields, and THE Course_Outline SHALL hide the Sandbox_Lab_Note.

### Requirement 9: Voice polish

**User Story:** As a learner, I want narration that sounds even and clear, so that I can listen for long periods without adjusting the volume.

#### Acceptance Criteria

1. THE Narration_Stage SHALL send the Voice_Settings `stability`, `similarity_boost` and `style` from the configuration section `voice.elevenlabs` in every ElevenLabs synthesis request, as `voice_settings` fields, except that a Pace_Profile stability applies to a run as the pacing feature defines.
2. THE Video_Stage SHALL normalise the rendered audio of each video to the Loudness_Target read from `video.audio.target_lufs`, and the voice enrolment preprocessing SHALL normalise each enrolment recording to the Loudness_Target read from `voice.quality.target_lufs`.
3. THE Platform SHALL set `voice.elevenlabs.style` to 0.0, `voice.elevenlabs.stability` to 0.5, `voice.elevenlabs.similarity_boost` to 0.75, and `voice.quality.target_lufs` and `video.audio.target_lufs` to -16 in `config/base.yaml`, and THE Config_Loader SHALL reject a `style` value outside 0 to 1.
4. THE Platform SHALL read each Voice_Setting and each Loudness_Target from the Config_Loader when a stage runs, and SHALL NOT use a literal copy of those values in the Narration_Stage, the Video_Stage, the ElevenLabs provider, the preprocessing module or the FFmpeg module. The only permitted literal is the default of the matching field in `ddi_ai/config/schema.py`.
5. THE Platform SHALL keep the ElevenLabs credit estimate and the `voice.elevenlabs.credit_cap` check unchanged by a change to the Voice_Settings, because ElevenLabs bills per character.
6. IF a Library_Voice has no linked Voice_Profile, THEN THE Platform SHALL refuse that Library_Voice for narration with HTTP 403, as the Platform does today.
7. WHEN the loudness check renders a sample audio file through the Video_Stage audio path, THE Video_Stage SHALL produce audio whose measured integrated loudness is within 1 LU of the Loudness_Target read from `video.audio.target_lufs`, measured by the method in the design.

### Requirement 10: Constraints

**User Story:** As the product owner, I want this feature to keep the existing security, consent, testing and branding rules, so that it adds capability without weakening anything.

#### Acceptance Criteria

1. THE Platform SHALL draw every colour of the Luim_Advisor UI, the Practice_Exam_Card, the Sandbox_Lab_Note and the Create_Course_Form changes from Brand_Colours, and SHALL add no new colour literal.
2. THE Platform SHALL keep the Assistant guard, authentication, CSRF protection, the Access_Gate, the consent checks and the rate limits in force for every requirement in this spec.
3. THE Platform SHALL keep every existing test passing, and SHALL add tests for each new behaviour. No existing test SHALL be deleted, skipped or weakened to pass a requirement in this spec.
4. THE Platform SHALL hold the Exam_Settings in `execute.practice_exam`, the Voice_Settings in `voice.elevenlabs`, and the Loudness_Targets in `voice.quality.target_lufs` and `video.audio.target_lufs`, all read by the Config_Loader. THE Platform SHALL NOT define a second copy of those values in code, apart from the field defaults in `ddi_ai/config/schema.py`.
5. THE Platform SHALL reuse the existing modules named in the Glossary, and SHALL NOT move, rename or refactor them, or change an existing route or public field, to deliver this spec. Optional request fields may be added.
6. THE Platform SHALL make every request field added to `GenerateRequest` optional with the current default, so that existing clients keep working.
7. THE Platform SHALL keep each Answer_Key out of every API response, Assistant reply, course file served to a non-Admin and frontend bundle, except the submission responses that Requirements 12.11 and 13.1 permit. Those responses SHALL carry the correct answer(s), the explanation and, for short-answer questions, the reference answer, only for the questions of the submitted Exam_Run or quiz. Requirement 13.3 keeps project rubrics, practice rubrics and their explanations visible, so they are not Answer_Keys for this criterion. Requirement 14 defines who may read Answer_Banks.
8. THE Platform SHALL build every new UI element in this spec to WCAG 2.1 AA, as the paid-access spec requires.
9. WHEN Brand_Kit_Regeneration runs, THE Platform SHALL write its output only beneath the directory given by the `--out` argument, and no step of this spec SHALL delete a file.

### Requirement 11: Lab flags

**User Story:** As an Author, I want one lab switch with sub-options for each lab part, so that I can predict what a generation run builds and choose which parts it builds.

#### Acceptance Criteria

1. THE Platform SHALL use the Labs_Flag as the master switch for the Lab_Stages and the Sandbox_Lab_Note.
2. THE Platform SHALL accept the Deprecated_Lab_Field in `GenerateRequest`, and SHALL NOT reject a request because it contains the Deprecated_Lab_Field.
3. WHEN a request omits `labs` and contains `include_labs`, THE Platform SHALL set the Labs_Flag to the value of `include_labs`.
4. WHEN a request contains both `labs` and `include_labs`, THE Platform SHALL use the value of `labs` and SHALL ignore `include_labs`.
5. THE Platform SHALL NOT let the Deprecated_Lab_Field decide any stage directly. Its only effect is the one in criterion 3.
6. THE Platform SHALL keep storing the value of `include_labs` in `run.params` as it does today, so that stored runs keep their params.
7. THE Platform SHALL accept `lab_options` in `GenerateRequest` as an optional object with the boolean keys `sandboxes` and `demos`, each defaulting to true, so that a request without `lab_options` runs the same stages as before this feature.
8. WHILE the Labs_Flag is true, THE Platform SHALL run the `sandboxes` stage only when `lab_options.sandboxes` is true, and SHALL run the `demos` stage only when `lab_options.demos` is true.
9. WHEN the Labs_Flag is false, THE Platform SHALL treat both keys of `lab_options` as false and SHALL record in the stage log of the run that each affected Lab_Stage was skipped because labs are turned off.
10. THE Platform SHALL apply the existing `children_animation` run flag to the Video_Stage with no dependency on the Labs_Flag or on `lab_options`, so that a run with Labs_Off keeps its children animation when that flag is true.
11. THE Platform SHALL store the resolved `lab_options` object in `run.params`.
12. THE Platform SHALL define no `lab_options` key other than `sandboxes` and `demos` until Requirement 17 is closed by the owner.

### Requirement 12: Practice exam draw and attempts

**User Story:** As a learner taking a certification practice exam, I want a fixed number of questions, to take the exam at my own pace and a fair result, so that the exam measures what I know.

#### Acceptance Criteria

1. WHERE the certification option is enabled for a course and WHEN a Learner who may view that course starts a Practice_Exam, THE Platform SHALL create one Exam_Run owned by that Learner and SHALL present exactly `question_count` questions from the Exam_Pool.
2. THE Platform SHALL draw each question of an Exam_Run from the Exam_Pool and SHALL present each question at most once in that Exam_Run.
3. WHEN a Learner starts the first Exam_Run on a course, THE Platform SHALL order the Exam_Pool by the SHA-256 digest of the Exam_Seed joined with each question id, and SHALL present the first `question_count` questions in that order. WHEN a Learner starts a later Exam_Run on the same course, THE Platform SHALL draw its questions as Requirement 15 defines. Within one Exam_Run the same Exam_Seed always gives the same questions.
4. IF the Exam_Pool holds fewer unique questions than `question_count`, THEN THE Platform SHALL refuse to create the Exam_Run with HTTP 409 and error code `exam_pool_too_small`, and SHALL NOT present a shorter exam.
5. WHEN a Learner reloads an open Exam_Run, THE Platform SHALL return the same questions and the Exam_Run status, and SHALL NOT draw new questions.
6. WHILE an Exam_Run is open, THE Platform SHALL return each question of that Exam_Run without any Quiz_Answer_Fields and without any correct option.
7. WHEN a Learner submits an Exam_Run while it is open, at any time, THE Platform SHALL score the answers on the server with the Answer_Keys of the Exam_Pool and SHALL return the score, the pass mark, and whether the score meets the pass mark.
8. THE Platform SHALL treat the score as meeting the pass mark when the earned points divided by the total points is at least `pass_mark`.
9. Removed. The late-submission refusal and the expired status no longer exist. Requirement 12.7 scores a submission at any time while the Exam_Run is open.
10. THE Platform SHALL accept one submission for each Exam_Run and SHALL refuse a second submission with HTTP 409 and error code `exam_already_submitted`.
11. WHILE an Exam_Run is open, THE Platform SHALL return no Answer_Key, correct option id, correct order, rubric, reference answer or explanation in any response for that Exam_Run. WHEN a Learner submits an Exam_Run, THE Platform SHALL return the totals and, for each question of that Exam_Run, whether the answer was correct, the points earned, the correct answer(s), the explanation and, for each short-answer question, the reference answer. THE Platform SHALL return nothing for any question that the Exam_Run did not present, and SHALL NOT return rubrics.
12. THE Platform SHALL refuse any request for an Exam_Run that the requesting user did not start with HTTP 404.
13. WHILE an Exam_Run is void, THE Platform SHALL return no Answer_Key, correct answer, reference answer or explanation for that Exam_Run. The expired status is removed, so this criterion covers void runs only.
14. WHEN a Learner reloads a submitted Exam_Run, THE Platform SHALL return the same totals and per-question results as the submission response of Requirement 12.11.
15. WHEN an Exam_Run starts, THE Platform SHALL make one screen-reader announcement, "Exam started", and SHALL make that announcement the only screen-reader announcement for the Exam_Run.

### Requirement 13: Quiz grading on the server and answer stripping

**User Story:** As a Learner, I want quiz answers checked on the server, so that the correct answers are never in my browser.

#### Acceptance Criteria

1. WHEN a Learner submits responses to a Learner_Quiz_File, THE Platform SHALL score the responses on the server with the Answer_Key of that quiz and SHALL return the score, the per-question correct flag, and, for each question of that quiz, the correct answer(s), the explanation and, for each short-answer question, the reference answer. THE Platform SHALL NOT return rubrics.
2. WHILE a Learner has not submitted a Learner_Quiz_File, THE Platform SHALL NOT send any Quiz_Answer_Fields to that Learner's browser. After a submission, THE Platform SHALL send the correct answer(s) and explanations only in the submission response of Requirement 13.1.
3. WHEN a non-Admin reads a Learner_Quiz_File or a Learner_Served_Document through the course file route or the course detail route, THE Platform SHALL remove every Quiz_Answer_Fields key found in a quiz question from the response before it is sent. THE Platform SHALL keep the project rubrics, the practice rubrics and their explanations in the response, because they belong to items that are not quiz questions.
4. THE Platform SHALL keep the Quiz_Answer_Fields in each stored Learner_Quiz_File on disk and SHALL return them unchanged to an Admin only.
5. THE quiz view in `frontend/src/courses/QuizView.tsx` SHALL NOT grade responses in the browser. It SHALL send the responses to the server and SHALL show the score, and the answers and explanations, that the server returns.
6. THE Platform SHALL keep Quiz_Answer_Fields out of every frontend bundle, and SHALL send a Learner the correct answer(s) and explanations only in the submission response of Requirement 13.1.

### Requirement 14: Answer_Key access is limited to Admins

**User Story:** As an Admin, I want only Admins to read Answer_Keys, so that Authors and Learners cannot see correct answers.

#### Acceptance Criteria

1. THE Platform SHALL allow only an Admin to read an Answer_Bank through any route.
2. WHEN a non-Admin requests an Answer_Bank, THE Platform SHALL respond with HTTP 404 and the same body it returns for a missing file, so that the response does not confirm that the file exists.
3. THE Platform SHALL omit Answer_Banks from the asset listing of a course for every non-Admin.
4. THE Platform SHALL refuse a non-Admin request for an Answer_Bank under any spelling of its path that resolves to the same stored file. A spelling with letter case or trailing dots SHALL receive the response of Requirement 14.2. A spelling with trailing spaces or doubled dots SHALL receive HTTP 422, and THE Platform SHALL NOT read the file for that request.
5. THE Platform SHALL read Answer_Banks on the server for Exam_Runs and for quiz grading, and SHALL NOT return an Answer_Bank to any caller except an Admin.
6. THE Platform SHALL NOT grant Authors access to Answer_Banks, and an Author's ownership of a course SHALL NOT give access to them.

### Requirement 15: Repeat practice exams keep ten questions

**User Story:** As a Learner who retakes a practice exam, I want my retake to keep half of my earlier questions and add new ones, so that I practise new material and still review questions I have seen.

#### Acceptance Criteria

1. WHEN a Learner starts a Repeat_Attempt, THE Platform SHALL select the Kept_Questions from the most recent earlier Exam_Run of that Learner on that course, in any status, by ordering those questions by the SHA-256 digest of the new Exam_Seed joined with each question id and taking the first `question_count` divided by two.
2. WHEN a Learner starts a Repeat_Attempt, THE Platform SHALL select the New_Questions from the Exam_Pool excluding the Kept_Questions, and SHALL order the questions that are not Seen_Questions by the same digest rule and take them first.
3. IF fewer questions that are not Seen_Questions remain than New_Questions are needed, THEN THE Platform SHALL fill the rest of the New_Questions from the Seen_Questions outside the Kept_Questions, in digest order.
4. THE Platform SHALL present each Repeat_Attempt with exactly `question_count` unique questions, made of its Kept_Questions followed by its New_Questions, and SHALL repeat no question id.
5. THE Platform SHALL record on each Exam_Run its Kept_Questions, its New_Questions, and the id of its previous Exam_Run, which is null for a first Exam_Run.
6. IF fewer of the previous Exam_Run's question ids exist in the Exam_Pool than the Kept_Questions count, THEN THE Platform SHALL keep only the ids that exist and SHALL fill the remaining places from New_Questions, so that the Exam_Run still presents `question_count` unique questions.

### Requirement 16: Lab options in the create form

**User Story:** As an Author, I want to choose lab sub-options under the lab toggle, so that I can keep the lab parts I need and skip the rest.

#### Acceptance Criteria

1. THE Create_Course_Form SHALL show two lab toggles, labelled "Include labs" and "Include hands-on sandbox labs", and SHALL bind both toggles to one lab state, so that both toggles show the same state and changing either one changes the other. "Include labs" carries the value sent as `include_labs`, and "Include hands-on sandbox labs" carries the value sent as `labs`. THE Create_Course_Form SHALL show two lab sub-options directly under the "Include hands-on sandbox labs" toggle: "Sandbox labs" for `lab_options.sandboxes` and "Demo recordings" for `lab_options.demos`. In criteria 2 and 6, "the lab toggle" means either of the two lab toggles.
2. WHILE the lab toggle is off, THE Create_Course_Form SHALL show each lab sub-option as off and SHALL mark each lab sub-option as disabled to assistive technology, without removing it from the keyboard focus order.
3. THE Create_Course_Form SHALL make every lab sub-option and the lab toggle reachable and operable with the keyboard alone, with a visible focus indicator.
4. THE Create_Course_Form SHALL give each lab sub-option a programmatic name and a description, and SHALL meet WCAG 2.1 AA for these controls.
5. THE Create_Course_Form SHALL send `labs` and `include_labs` in the generate request with the same value, and SHALL send the `sandboxes` and `demos` keys of `lab_options` in the generate request.
6. THE Create_Course_Form SHALL show the "Animated lessons" control for the `children_animation` field as a separate control from the lab toggle, SHALL keep that control enabled while the lab toggle is off, and SHALL send it as the `children_animation` field and not as a lab option.

### Requirement 17: OPEN: further lab and course options

**User Story:** As the product owner, I want to list more customisation options for labs and courses, so that they can be specified in this spec later.

#### Acceptance Criteria

OPEN: the owner will list more customisation options. This list is an open item. No option beyond those in Requirements 11 and 16 is defined.

1. THE Platform SHALL define no lab or course option beyond those in Requirements 11 and 16 until the owner lists the option in this requirement.
