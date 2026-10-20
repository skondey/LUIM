# Requirements Document

## Introduction

This feature turns DDI-Ai from an internal course-creation tool into a paid learning platform. It covers five areas:

1. **Lecture pacing and visual-rich lectures.** Slower narration, longer pauses and slide dwell, slower demos, and a playback-speed control, so learners can follow along. Every explanation also gets its own on-screen illustration (real demo, colourful diagram or icon composition) so the screen is never static for long, for visual learners (Part A2, Requirements 29–32).
2. **Paid access.** Public self sign-up with email verification and a paywall. Learners buy pre-built catalogue courses or a credit/subscription plan to build their own custom programs. Payments go through a hosted payment provider.
3. **Colourful menu icons.** An accessible, brand-consistent icon tile for every sidebar item.
4. **PII security.** Tight protection of personal data: authentication hardening, session revocation, encryption, redaction, data-subject rights and retention.
5. **Platform assistant.** A grounded, cost-capped chat assistant on every page that answers platform questions and points users to the right page.

This spec extends the parent spec `.kiro/specs/ddi-ai-autonomous-course-creator/requirements.md`. It does not replace that spec's voice consent rules (Req 11), quality gates (Req 18–23), brand rules (Req 25) or cost tracking (Req 29). Demo typing and hold pacing (`video.demo.*`) and ElevenLabs credit caps are defined in `.kiro/specs/author-voice-and-video-quality-fix/bugfix.md` (2.14, 2.15, 2.19). This spec references those clauses rather than restating them.

The brand kit (`discovery/brand_kit.json`) remains the only source of colours, logos, fonts and brand facts. Plan names, prices and credit rates come only from configuration and are never invented.

## Glossary

Terms defined in the parent spec glossary (DDI_Ai_System, Voice_Engine, Video_Pipeline, Brand_Kit, Consent_Record, Quality_Gate, Lesson, Sandbox_Environment, RAG_Store) keep their meaning here.

- **QA_Critic**: The VERIFY-phase agent that runs the Quality_Gates and writes the QA report.
- **Platform**: The DDI-Ai web application (FastAPI backend, React dashboard, storage) as deployed behind the HTTPS reverse proxy.
- **Public_Page**: A page reachable without signing in: landing, pricing (including catalogue summaries), sign-up, sign-in, email verification, password reset, privacy policy, terms of service and cookie policy.
- **Learner**: A user who buys and takes courses. Stored as the existing `student` role.
- **Author**: A user who enrols a voice and produces or edits courses. Stored as the existing `lecturer` role.
- **Admin**: A user with full platform administration rights. Stored as the existing `admin` role.
- **Auth_Service**: The backend component that registers users, verifies email addresses, authenticates users, issues and revokes sessions, and enforces MFA.
- **Session**: A server-tracked sign-in made up of a short-lived access token and a rotating refresh token.
- **Security_Event**: A password change, password reset, MFA change, role change, deactivation, account deletion or admin-forced sign-out.
- **MFA**: Multi-factor authentication using time-based one-time passwords (TOTP, RFC 6238) plus single-use recovery codes.
- **Access_Gate**: The backend and frontend authorisation layer that decides, per request and per route, whether a user may access a resource, based on role and Entitlement.
- **Payment_Provider**: A hosted third-party payment service (e.g. Stripe Checkout) that collects card data on its own pages and sends signed webhook events.
- **Billing_Service**: The backend component that creates hosted checkout sessions, processes Payment_Provider webhooks and maintains Entitlements and Credits.
- **Plan**: A configured purchasable product: a per-course purchase, a subscription, or a credit pack. Name, price, currency, period and credit amount come from configuration.
- **Entitlement**: A record granting a user access to a scope (one catalogue course, all catalogue courses, or Program_Builder use) with a source (purchase, subscription, admin grant), a status and a validity window.
- **Credit**: A unit of prepaid custom-generation allowance. The configured conversion rate sets the USD generation cost each Credit represents.
- **Credit_Ledger**: An append-only record of Credit grants, reservations, debits, releases and reversals per user.
- **Catalogue**: The set of published, pre-built courses offered for purchase.
- **Preview_Lesson**: A lesson or trailer of a catalogue course that an Admin has marked as viewable without purchase.
- **Program_Builder**: The existing "New program" form and generation run, used by Learners to build a custom course.
- **Custom_Course**: A course generated through Program_Builder by a Learner. Private to that Learner by default.
- **Admin_Console**: The Admin pages for managing users, roles, Entitlements, Credits, refunds and security actions.
- **Video_Player**: The lesson video component on the course detail page.
- **Pace_Profile**: A named configuration preset (e.g. `standard`, `slow`) that sets the narration rate, pauses, slide dwell and `video.demo.*` pacing values. Individual keys can override a preset.
- **Speaking_Rate**: Narration words per minute: the word count of the narrated script section divided by its spoken audio duration, excluding inserted pauses.
- **Slide_Dwell**: The time a slide remains on screen.
- **Explanation_Beat**: A contiguous span of narration, typically 1 to 3 sentences, that explains one idea. The scriptwriter delimits beats in the lesson script, and each beat has an identifier that is unique within its lesson.
- **Visual**: What the Visual_Region shows for an Explanation_Beat. A Visual is either a real terminal or browser demo segment, or one of the Diagram_Spec Visual types listed in Requirement 31.1 (architecture, flow, sequence, layers, comparison, timeline, before/after, icon composition, code highlight, comparison table). Any Visual may be built up incrementally through Build_Steps.
- **Visual_Planner**: The DDI_Ai_System component that produces the Visual_Plan for a lesson from its script, research facts and recorded demos.
- **Visual_Plan**: The per-lesson record that maps every Explanation_Beat to exactly one Visual, with the Visual's type, its Diagram_Spec or demo segment reference, its Build_Steps and its text description.
- **Build_Step**: One incremental change within a Visual (an element appearing, a highlight moving to another element, a zoom or a pan), tied to the narrated word or sentence that introduces it.
- **Diagram_Spec**: A declarative, text-based description of a diagram or icon composition (Mermaid- or D2-style) listing its elements, element categories, connections, labels, icons and Build_Steps.
- **Diagram_Renderer**: The Video_Pipeline component that parses Diagram_Specs and renders them as brand-styled, animated frames.
- **Demoable_Beat**: An Explanation_Beat whose idea can be shown by running a real command in the Sandbox_Environment terminal or a real action in the Sandbox_Environment browser.
- **Hands_On_Lesson**: A lesson that the scriptwriter classifies as technical (the existing narrate-over-demo classification).
- **Demo_Share**: The share of a lesson's timeline spent in recorded `screen_capture` demo shots (the existing `demo_ratio` measure).
- **Narrated_Span**: The span of a lesson video from the start of the first narrated word to the end of the last narrated word, including inserted pauses.
- **Visual_Region**: The part of the video frame in which Visuals are drawn: the full frame minus the Caption_Safe_Area.
- **Caption_Safe_Area**: A band at the bottom of the video frame reserved for captions, in which no Visual element is drawn.
- **Static_Interval**: A continuous span within the Narrated_Span during which no Visual element in the Visual_Region appears, disappears, moves or changes highlight, no Build_Step occurs, no zoom or pan occurs, and no demo frame changes. Background motion (Ken Burns, gradient drift), caption cue changes and the lesson progress indicator do not count as changes.
- **Max_Static_Interval**: The configured maximum length of a Static_Interval.
- **Visual_Coverage**: The share of a lesson's Narrated_Span during which the Visual mapped to the current Explanation_Beat is on screen and the span is not part of a Static_Interval longer than Max_Static_Interval.
- **Visual_Gate**: The Quality_Gate defined in Requirement 32 that checks per-beat Visuals, Static_Intervals and diagram label accuracy.
- **Sidebar**: The dark navigation sidebar in the dashboard Layout (sections Menu, Voice, Edit, Profile, Account).
- **Menu_Icon**: The coloured icon tile shown beside a Sidebar item label.
- **PII**: Personally identifiable information. For this Platform, PII covers email addresses, names, IP addresses, Payment_Provider customer and subscription ids, voice recordings and voice embeddings (biometric data), consent records, assistant conversations and support messages.
- **PII_Inventory**: A maintained register listing each PII category with its purpose, legal basis, storage location, encryption, access roles and retention period.
- **Privacy_Service**: The backend component that handles data export, account deletion and retention purges.
- **Retention_Policy**: The configured maximum storage period for each PII category.
- **Audit_Log**: An append-only, tamper-evident log of security, billing, consent and admin actions.
- **Log_Redactor**: The component that removes or masks PII and secrets from application logs, error reports and assistant logs before they are written.
- **Assistant**: The in-app chat assistant widget and its backend.
- **Knowledge_Base**: The curated set of platform documentation, Plan configuration and FAQ content that the Assistant may use to answer questions.
- **Assistant_Action**: An allowlisted navigation action the Assistant can offer, such as opening pricing, opening the catalogue, starting a new program or contacting support.
- **Assistant_Response**: A structured Assistant reply containing message text, zero or more Assistant_Actions and zero or more Knowledge_Base source references.
- **Support_Handoff**: Routing a user to human support through a contact form or email, optionally attaching the conversation transcript.
- **CI_Pipeline**: The automated build and test pipeline run on every change.

## Requirements

### Part A — Lecture Pacing

### Requirement 1: Configurable Narration Speaking Rate

**User Story:** As a learner, I want narration delivered at a slower, steady pace, so that I can follow and understand the lecture.

#### Acceptance Criteria

1. THE Platform SHALL provide a platform-wide Pace_Profile configuration setting with exactly two presets, `standard` and `slow`, and SHALL use `slow` as the active Pace_Profile when no Pace_Profile is configured.
2. THE Pace_Profile SHALL define a target Speaking_Rate as a whole number of words per minute, configurable from 90 to 180 inclusive, with a default of 130 for `slow` and 150 for `standard`.
3. WHEN narration is synthesised with ElevenLabs, THE Voice_Engine SHALL apply the active Pace_Profile's speed value (configurable from 0.70 to 1.20) and stability value (configurable from 0.00 to 1.00) to every synthesis request for that narration.
4. WHEN narration is synthesised with Piper, THE Voice_Engine SHALL apply the active Pace_Profile's `length_scale` value (configurable from 0.50 to 2.00) and `sentence_silence` value (configurable from 0.0 to 3.0 seconds) to every synthesis call for that narration.
5. WHEN a lesson's narration is synthesised, THE Voice_Engine SHALL record in the lesson's QA data, for each script section, the section identifier, the narrated word count, the spoken audio duration in seconds excluding inserted pauses, and the measured Speaking_Rate rounded to one decimal place.
6. IF a section's measured Speaking_Rate differs from the target Speaking_Rate by more than the configured tolerance (default ±10%, configurable from 1% to 30%), THEN THE QA_Critic SHALL report a pacing warning in the QA report naming the section, the measured rate, the target rate and the percentage deviation. A deviation exactly equal to the tolerance SHALL NOT produce a warning, and a pacing warning alone SHALL NOT fail the lesson's Quality_Gates.
7. WHEN the active Pace_Profile changes, THE DDI_Ai_System SHALL re-synthesise only the narration whose pacing inputs differ from those used to produce the existing audio. The pacing inputs are the resolved target Speaking_Rate plus, for the engine used, the ElevenLabs speed and stability values or the Piper `length_scale` and `sentence_silence` values. Scripts, demos, casts and narration with unchanged pacing inputs SHALL be reused per bugfix.md 3.11, and ElevenLabs usage SHALL stay within the credit cap of bugfix.md 2.19.
8. IF the configured Pace_Profile name is not `standard` or `slow`, or a configured pacing value is outside its permitted range, THEN THE Platform SHALL reject the configuration with an error naming the invalid setting and its permitted range, and SHALL NOT synthesise narration with the rejected value.
9. WHERE an individual pacing key is configured, THE Platform SHALL use that key's value instead of the active preset's value for that key only, and SHALL use the preset's values for all other pacing keys.
10. IF a script section has zero narrated words or zero spoken audio duration, THEN THE Voice_Engine SHALL record that section's Speaking_Rate as not measurable in the lesson's QA data, and THE QA_Critic SHALL report the section as a pacing warning.

### Requirement 2: Pauses and Slide Dwell

**User Story:** As a learner, I want pauses between ideas and enough time to read each slide, so that I can absorb one point before the next begins.

#### Acceptance Criteria

1. THE Pace_Profile SHALL define a sentence pause inserted after each sentence (`slow` default 0.4 s, configurable from 0.0 s to 2.0 s) and a section pause inserted at each script section boundary (`slow` default 1.2 s, configurable from 0.0 s to 5.0 s). WHERE an individual pause key is set in configuration, THE Platform SHALL use that key's value instead of the active Pace_Profile preset value.
2. WHEN narration chunks are assembled, THE Voice_Engine SHALL insert silence equal to the configured sentence pause after each sentence that is not the last sentence of a section, and silence equal to the configured section pause at each section boundary in place of the sentence pause. Each inserted silence SHALL measure within ±50 ms of its configured value, and no pause SHALL be added after the final sentence of the lesson.
3. THE Pace_Profile SHALL define a minimum Slide_Dwell (`slow` default 4 s, configurable from 1 s to 15 s) and a reading allowance per on-screen word (`slow` default 0.3 s, configurable from 0.0 s to 1.0 s). The on-screen word count of a slide SHALL be the number of whitespace-separated words in all visible slide text (title, bullets, labels and captions burned into the slide), excluding speaker notes and narration text.
4. WHEN a slide is rendered, THE Video_Pipeline SHALL keep the slide on screen for at least the largest of three values, with a tolerance of ±100 ms: the minimum Slide_Dwell, the reading allowance multiplied by the slide's on-screen word count, and the duration of the slide's narration (including inserted pauses) plus 1 s.
5. WHEN a terminal or browser demo is rendered, THE Video_Pipeline SHALL apply the `video.demo.*` typing and hold values of the active Pace_Profile, as defined in bugfix.md 2.14 and 2.15.
6. IF a configured pause, minimum Slide_Dwell or reading-allowance value is non-numeric or outside its permitted range, THEN THE DDI_Ai_System SHALL refuse to start the narration or render step, report an error naming the invalid setting and its permitted range, and leave previously rendered lesson outputs unchanged.
7. WHEN a lesson's video is rendered, THE Video_Pipeline SHALL record, for each slide in the lesson's QA data, the on-screen word count, the required Slide_Dwell computed per criterion 4, and the measured on-screen duration.
8. IF a slide's measured on-screen duration is more than 100 ms shorter than its required Slide_Dwell, THEN THE QA_Critic SHALL report that slide as a pacing failure in the QA report, naming the slide and the shortfall in seconds.

### Requirement 3: Duration Targets Under Slower Pacing

**User Story:** As a quality assurance manager, I want the duration gate to account for the chosen pace, so that correctly slowed lessons are not rejected.

#### Acceptance Criteria

1. WHEN the QA_Critic evaluates a lesson, THE DDI_Ai_System SHALL compute the lesson's pace-adjusted target duration in seconds (rounded to the nearest whole second). It SHALL use the Pace_Profile values (including any overridden keys) that were used to synthesise and render that lesson, not the Pace_Profile that is currently configured.
2. THE pace-adjusted target duration SHALL be the sum of four components:
   - narration time: the narrated script word count divided by the target Speaking_Rate
   - pause time: the sentence pause multiplied by the number of sentences, plus the section pause multiplied by the number of section boundaries
   - extra slide time: for each slide, the amount by which its Slide_Dwell (computed per Requirement 2.4) exceeds that slide's narration duration, counted as zero if it does not exceed it
   - demo time: the paced duration of each terminal and browser demo under the `video.demo.*` values of that Pace_Profile
3. WHEN the QA_Critic evaluates a lesson, THE QA_Critic SHALL compare the measured duration (the playback length of the rendered lesson video) against the pace-adjusted target duration. The duration gate SHALL pass if the measured duration is within ±15% of the target, inclusive of both bounds (parent Req 21.4). Otherwise it SHALL fail.
4. IF a pace-adjusted target duration is strictly greater than the configured maximum lesson length (default 15 minutes, configurable from 5 to 60 minutes), THEN THE QA_Critic SHALL flag the lesson for human review in the QA report. The flag SHALL state the overrun (target minus maximum) in minutes to one decimal place. This flag SHALL be reported in addition to the duration gate result from criterion 3 and SHALL NOT change it.
5. WHEN the QA report is generated, THE QA report SHALL show, for each lesson:
   - the name of the Pace_Profile used
   - the pace-adjusted target duration
   - the measured duration
   - the percentage deviation of the measured duration from the target, to one decimal place
   - the duration gate result (pass or fail)
   Durations SHALL be shown in minutes and seconds (mm:ss).
6. IF any input needed to compute the pace-adjusted target duration is missing or invalid for a lesson, THEN THE QA_Critic SHALL mark that lesson's duration gate as failed and name the missing or invalid input in the QA report. Missing or invalid inputs include: no recorded Pace_Profile, a target Speaking_Rate outside 90 to 180 words per minute, or a demo with no paced duration. The QA_Critic SHALL keep evaluating the lesson's other Quality_Gates.
7. WHEN a lesson is re-synthesised or re-rendered under a different Pace_Profile (Requirement 1.7), THE QA_Critic SHALL recompute that lesson's pace-adjusted target duration and duration gate result. It SHALL replace the earlier values in the QA report.

### Requirement 4: Learner Playback Speed Control

**User Story:** As a learner, I want to choose a playback speed, so that I can slow down or speed up a lesson to suit me.

#### Acceptance Criteria

1. THE Video_Player SHALL offer exactly three playback speeds, 0.75x, 1x and 1.25x, and SHALL show the currently applied speed as a visible label on the speed control. IF the Learner has no remembered selection, or the remembered selection is not one of the three offered speeds, THEN THE Video_Player SHALL start the lesson at 1x.
2. WHEN a Learner selects a playback speed, THE Video_Player SHALL apply the selected speed within 500 ms. Playback SHALL continue from the current position without restarting, seeking or changing the play/pause state. Audio pitch SHALL stay at the 1x pitch, and each displayed caption cue SHALL stay within 200 ms of its matching audio.
3. WHEN a Learner selects a playback speed, THE Platform SHALL save the selection to that Learner's account, replacing any earlier saved selection. The saved selection SHALL persist across page reloads, sign-out and sign-in, and devices.
4. THE Video_Player speed control SHALL be reachable with the Tab key and SHALL show a visible focus indicator. Enter or Space SHALL open the control, the arrow keys SHALL move between the three speeds, Enter or Space SHALL apply the focused speed, and Escape SHALL close the control without changing the speed. Screen readers SHALL announce the control's accessible name, identifying it as the playback speed control, together with its current value, and SHALL announce the new value whenever the speed changes.
5. WHEN a Learner opens any lesson after a selection has been saved, THE Video_Player SHALL start that lesson at the saved playback speed, without the Learner selecting it again.
6. IF saving a playback speed selection fails, THEN THE Video_Player SHALL keep the selected speed for the current lesson and show a non-blocking message saying the preference was not saved. THE Platform SHALL keep the previously saved selection unchanged.
7. THE playback speed selection SHALL change only Video_Player playback. It SHALL NOT change the active Pace_Profile, the rendered lesson video files, or the target and measured durations in the QA report.

### Part A2 — Visual-Rich Lectures

Requirements 29–32 belong to Part A but are numbered after Requirement 28 so that existing requirement numbers and cross-references stay unchanged. They extend the rendering rules of bugfix.md 2.10–2.16 and keep the real-output rules of bugfix.md 3.7–3.9.

### Requirement 29: A Visual for Every Explanation Beat

**User Story:** As a visual learner, I want every explanation to come with its own illustration that changes as the lecturer moves on, so that I always have something on screen that shows what is being said.

#### Acceptance Criteria

1. WHEN a lesson script is written, or an existing script is prepared for re-render, THE DDI_Ai_System SHALL assign every narrated sentence to exactly one Explanation_Beat. Each Explanation_Beat SHALL contain at least 1 sentence and no more than the configured maximum sentences per beat (default 3, configurable from 1 to 5). Beats SHALL follow the order of the narration, and each beat SHALL have an identifier that is unique within its lesson.
2. WHEN a lesson's Explanation_Beats are delimited, THE Visual_Planner SHALL produce a Visual_Plan that maps every Explanation_Beat of the lesson to exactly one Visual. Each mapping SHALL record the Visual's type (one of the types listed in the Visual glossary entry), its Diagram_Spec or demo segment reference, its Build_Steps and its text description.
3. WHEN the Visual_Planner maps an Explanation_Beat other than the first beat of the lesson, THE Visual_Planner SHALL give that beat a Visual that differs from the previous beat's Visual. A Visual differs if it has a different Visual type, or a different Diagram_Spec or demo segment reference. It also differs if it reuses the previous beat's base diagram or demo and adds at least one Build_Step that starts during the new beat's narration. Reusing the previous beat's base diagram or demo with no added Build_Step SHALL NOT count as a different Visual.
4. WHEN the narration of an Explanation_Beat starts, THE Video_Pipeline SHALL show a change in the Visual_Region within ±250 ms of the start of that beat's first narrated word. The change SHALL be the beat's new Visual appearing, or the first Build_Step added for that beat. For the first beat of the lesson, the change SHALL be the beat's Visual appearing.
5. THE Video_Pipeline SHALL render every lesson with no Static_Interval longer than the Max_Static_Interval (default 6 s, configurable from 2 s to 20 s). Static_Interval length SHALL be measured to the nearest 0.1 s.
6. THE Video_Pipeline SHALL limit to the Max_Static_Interval each continuous span within the Narrated_Span in which the Visual_Region shows only a title, a section card, a background, or a blank or black frame. This limit SHALL apply even when the span contains changes that would otherwise end a Static_Interval.
7. WHEN a Build_Step is rendered and the Voice_Engine has provided word timings for the narration, THE Video_Pipeline SHALL start the Build_Step within ±250 ms of the start of the narrated word that introduces it. IF the Voice_Engine provides no word timings for the narration, THEN THE Video_Pipeline SHALL start the Build_Step within ±250 ms of the start of the sentence containing that word.
8. THE Video_Pipeline SHALL keep each Visual that is not a demo segment on screen for at least the Slide_Dwell computed per Requirement 2.4, with a tolerance of ±100 ms. For this calculation, the slide's narration SHALL be the narration (including inserted pauses) of all consecutive Explanation_Beats that the Visual and its Build_Steps span, and the slide's on-screen words SHALL be the Visual's final-state text labels. Any time the Visual is held beyond its narration SHALL count toward Static_Interval length under criterion 5. Demo segments SHALL follow Requirement 2.5.
9. WHEN the QA_Critic computes a lesson's pace-adjusted target duration (Requirement 3.2), THE QA_Critic SHALL treat each Visual that is not a demo segment as a slide, with its Slide_Dwell computed per criterion 8.
10. WHEN a lesson's video is rendered, THE Video_Pipeline SHALL record in the lesson's QA data, for each Explanation_Beat:
    - the beat identifier
    - the start and end timestamps of the beat's narration
    - the identifier and type of its Visual
    - the timestamps at which the Visual first appears and last leaves the Visual_Region
    - the timestamp of each Build_Step
    - the timing source used (word timings or sentence timings)
    All timestamps SHALL be recorded in seconds to at least one decimal place.
11. IF the configured Max_Static_Interval or maximum sentences per Explanation_Beat is non-numeric or outside its permitted range, or any configured `video.demo.*` hold duration exceeds the Max_Static_Interval, THEN THE DDI_Ai_System SHALL refuse to start the render step, report an error naming the invalid setting and its permitted range, and leave previously rendered lesson outputs unchanged.
12. IF a lesson's Explanation_Beat delimitation breaks criterion 1 (a narrated sentence in no beat or in more than one beat, a beat with zero sentences or more than the configured maximum, beats out of narration order, or a duplicate beat identifier), THEN THE DDI_Ai_System SHALL refuse to start Visual planning and the render step for that lesson, report an error naming the lesson and each offending beat identifier or sentence, and leave previously rendered lesson outputs unchanged.
13. IF the Visual_Planner cannot map an Explanation_Beat to a Visual, including after the fallback of Requirement 30.6, THEN THE Visual_Planner SHALL record the beat identifier and the failure reason in the lesson's QA data. THE QA_Critic SHALL report that beat as a Visual_Gate failure under Requirement 32.2 and 32.3.

### Requirement 30: More Real Demos in Hands-On Lessons

**User Story:** As a learner on a hands-on topic, I want to see the real commands and tools in action for as much of the lecture as possible, so that I learn by watching the actual work being done.

#### Acceptance Criteria

1. THE Platform SHALL provide the `video.demo_ratio_target` setting, configurable from 0.0 to 0.95 inclusive, with a default of 0.7. The `demo_emphasis` run parameter SHALL resolve as follows: `demo_heavy` to the configured `video.demo_ratio_target`, `balanced` to 0.35, `off` to 0.0, and a number from 0.0 to 0.95 inclusive to that number. WHEN a generation run starts without a `demo_emphasis` value, THE DDI_Ai_System SHALL resolve `demo_emphasis` as `demo_heavy`, and SHALL record the resolved demo ratio target in each Hands_On_Lesson's QA data.
2. WHEN a script for a Hands_On_Lesson is written, THE DDI_Ai_System SHALL plan a Demo_Share greater than or equal to the resolved demo ratio target. The planned Demo_Share SHALL be the sum of the planned durations of all `screen_capture` demo shots divided by the planned total lesson duration, both estimated from the script timeline under the active Pace_Profile, and SHALL be recorded in the lesson's QA data as a value from 0.00 to 1.00 to two decimal places.
3. WHEN the Visual_Planner builds a Visual_Plan, THE Visual_Planner SHALL classify each Explanation_Beat as a Demoable_Beat or not, and SHALL record for each beat in the Visual_Plan the classification and a reason of exactly one sentence of at most 200 characters.
4. WHEN an Explanation_Beat is classified as a Demoable_Beat, THE Visual_Planner SHALL map that beat to a real demo segment recorded in the Sandbox_Environment terminal or browser during that lesson's generation run, in which the command or browser action narrated by that beat is performed.
5. THE Video_Pipeline SHALL show in every demo segment only the commands that actually ran with their real recorded output, or real Playwright-captured browser frames, per the parent spec and bugfix.md 3.7 and 3.8. Zoom, crop, pan, highlights and callouts SHALL be presentation-only overlays that add no command text, output text or browser content that was not recorded.
6. IF a demo command or browser action for a Demoable_Beat fails to produce the outcome planned in the script (a non-zero exit status where success was planned, planned output text absent from the recorded output, or a planned browser page or element not reached), does not complete within the configured demo step timeout (default 60 s, configurable from 5 s to 600 s), or cannot be recorded (the recording is missing or has zero duration), THEN THE Visual_Planner SHALL map that beat to a diagram or icon composition under Requirement 31, record in the lesson's QA data the beat identifier, the failed command or action and the failure type (outcome mismatch, timeout or recording failure), and SHALL NOT fabricate or edit any command output.
7. WHEN an Explanation_Beat is not a Demoable_Beat, THE Visual_Planner SHALL map that beat to a diagram, icon composition, code highlight, comparison table or timeline under Requirement 31.
8. WHEN a script for a lesson that is not a Hands_On_Lesson is written, THE DDI_Ai_System SHALL apply no Demo_Share target to that lesson, SHALL NOT report a demo-share warning for it, and SHALL still map every Explanation_Beat to a Visual under Requirement 29.
9. WHEN the QA report is generated, THE QA report SHALL show, for each Hands_On_Lesson, the measured Demo_Share and the resolved target as whole percentages rounded to the nearest whole percent, the number of Demoable_Beats, the number of Demoable_Beats shown as real demos and the number that fell back under criterion 6. The measured Demo_Share SHALL be the total duration of `screen_capture` demo shots in the rendered lesson video divided by the video's playback length.
10. IF a Hands_On_Lesson's unrounded measured Demo_Share is strictly less than the resolved target after the scriptwriter's existing single rebalance attempt, THEN THE QA_Critic SHALL report a demo-share warning in the QA report naming the lesson, the measured value and the target value. A measured Demo_Share equal to the target SHALL NOT produce a warning, and a demo-share warning alone SHALL NOT fail the lesson's Quality_Gates.
11. IF the `demo_emphasis` run parameter is not `demo_heavy`, `balanced`, `off` or a number from 0.0 to 0.95 inclusive, or the configured `video.demo_ratio_target` or demo step timeout is non-numeric or outside its permitted range, THEN THE DDI_Ai_System SHALL refuse to start script writing for the run, report an error naming the invalid setting and its permitted values or range, and leave previously written scripts and rendered lesson outputs unchanged.

### Requirement 31: Colourful, Accurate and Accessible Diagrams

**User Story:** As a visual learner, I want colourful, correctly labelled diagrams and icons that build up as the lecturer explains them, so that I can see how the ideas fit together.

#### Acceptance Criteria

1. THE Diagram_Renderer SHALL support exactly these Visual types from a Diagram_Spec: architecture, flow, sequence, layers, comparison, timeline, before/after, icon composition, code highlight and comparison table. THE Visual_Planner SHALL express every Visual that is not a demo segment as a Diagram_Spec in the Visual_Plan, and each Diagram_Spec SHALL declare exactly one of these Visual types.
2. WHEN the Diagram_Renderer receives a valid Diagram_Spec, THE Diagram_Renderer SHALL parse it into a diagram model. A Diagram_Spec is invalid if it has a syntax error, declares a Visual type not listed in criterion 1, references an element, category or icon it does not define, or ties a Build_Step to no narrated word. IF a Diagram_Spec is invalid, THEN THE Diagram_Renderer SHALL return an error naming the line or element and the rule it breaks, render no frames for that Visual, and THE Visual_Planner SHALL regenerate that beat's Visual at most once. A Diagram_Spec that is still invalid after the single regeneration SHALL fail the Visual_Gate for that beat.
3. THE Diagram_Renderer SHALL include a pretty printer that formats a diagram model back into valid Diagram_Spec text. FOR ALL valid diagram models, printing then parsing SHALL produce an equivalent diagram model (round-trip property). Two diagram models are equivalent when they have the same Visual type, the same elements with the same categories, labels and icons, the same connections with the same labels and directions, and the same Build_Steps in the same order tied to the same narrated words.
4. WHEN the Diagram_Renderer renders the same Diagram_Spec with the same Brand_Kit version, course visual identity (bugfix.md 2.10), resolution, reduced-motion setting and renderer version, THE Diagram_Renderer SHALL produce pixel-identical frames with identical frame count and timestamps.
5. THE Diagram_Renderer SHALL draw every colour from the Brand_Kit only (bugfix.md 3.9). It SHALL assign one Brand_Kit colour to each element category, use the same colour for the same category in every Visual of a lesson, and, when the Brand_Kit defines 3 or more accent colours, use at least 3 distinct Brand_Kit accent colours in each diagram that has 3 or more element categories.
6. IF a diagram has more element categories than the Brand_Kit has accent colours, THEN THE Diagram_Renderer SHALL reuse Brand_Kit colours, give every category that shares a colour a distinct shape or pattern and a text label, and record a colour-shortage warning in the QA report naming the Visual identifier, the number of categories and the number of available accent colours. A colour-shortage warning alone SHALL NOT fail the Visual_Gate.
7. WHEN a diagram has 2 or more element categories, THE Diagram_Renderer SHALL show a legend listing each category's colour, shape and name, inside the Visual_Region, for the whole time the diagram is on screen. The legend entry for a given category SHALL use the same colour, shape and name in every diagram of the lesson.
8. WHEN a Diagram_Spec element references a named tool for which an icon is available under bugfix.md 2.16, THE Diagram_Renderer SHALL use that tool's icon, record the icon's source and licence per bugfix.md 2.12, and show a visible text label naming the tool next to every icon.
9. WHEN a Build_Step introduces an element, THE Diagram_Renderer SHALL make that element appear at that Build_Step. WHEN a Build_Step highlights an element, THE Diagram_Renderer SHALL highlight that element with both a Brand_Kit accent colour and an outline at least twice the width of unhighlighted element outlines or a marker shape, from that Build_Step until the next highlight Build_Step or the end of the Visual, and SHALL keep every element already shown visible.
10. THE Visual_Planner SHALL take every text label in a Visual from the narration of the Explanation_Beats the Visual spans, the lesson's research facts in the RAG_Store, or the lesson's recorded demo commands and output. THE Visual_Planner SHALL take every brand name, logo and brand fact from the Brand_Kit only.
11. WHEN the QA_Critic evaluates a lesson, THE QA_Critic SHALL check every text label in every Visual against the sources of criterion 10. A label matches a source when, after both are compared case-insensitively with punctuation and whitespace removed, the label appears as a contiguous substring of that source. THE QA_Critic SHALL report each label with no matching source, with the label text, Visual identifier, beat identifier and timestamp (mm:ss.s), and each such label SHALL fail the Visual_Gate.
12. THE Diagram_Renderer SHALL apply terminal-window or browser-window styling only to real recorded demo content, and code highlights SHALL show only code from the lesson script's code blocks or from recorded demo commands.
13. THE Diagram_Renderer SHALL keep a contrast ratio of at least 4.5:1 for all Visual text (bugfix.md 2.11) and at least 3:1 for shapes, lines, arrows and icons that carry meaning, measured against the adjacent colour with the lowest contrast at any point along the item's edge.
14. THE Diagram_Renderer SHALL convey every element category and every highlight by shape, pattern, outline or text label in addition to colour, and SHALL render all Visual text at or above the configured minimum on-screen font size of bugfix.md 2.15 at 1080p, scaled in proportion to frame height at other resolutions.
15. THE Video_Pipeline SHALL reserve a Caption_Safe_Area at the bottom of the frame (default 15% of frame height, configurable from 10% to 25%) and SHALL draw no Visual element, legend or label inside it.
16. WHERE the reduced-motion render option is enabled (default disabled), THE Video_Pipeline SHALL replace slide-in, zoom, pan and Ken Burns motion with cuts or cross-fades of at most 300 ms, and SHALL still show every Build_Step within ±250 ms of its timestamp. In every render, no Visual content SHALL flash more than 3 times in any 1-second period.
17. THE Visual_Planner SHALL write for every Visual that is not a demo segment a text description of 1 to 3 sentences that names every element category in the Visual and the relationship shown by each connection type. THE DDI_Ai_System SHALL include each description in the lesson transcript and notes at the position of its Explanation_Beat and use it as the Visual's alt text (parent quality gate). A missing or empty description SHALL fail the Visual_Gate for that beat.
18. IF a diagram's elements, labels and legend cannot all be placed inside the Visual_Region without overlapping one another at or above the minimum font size of criterion 14, THEN THE Diagram_Renderer SHALL treat the Diagram_Spec as invalid under criterion 2, naming the elements that do not fit.
19. IF a Diagram_Spec element references a named tool for which no icon is available under bugfix.md 2.16, THEN THE Diagram_Renderer SHALL draw a generic shape of that element's category with a visible text label naming the tool, SHALL NOT draw any substitute or approximated logo, and SHALL record a missing-icon note in the QA report naming the tool and the Visual identifier.
20. IF the Brand_Kit cannot be read or defines no accent colours, THEN THE Diagram_Renderer SHALL refuse to render any diagram for the lesson, report an error naming the missing Brand_Kit data, and leave previously rendered lesson outputs unchanged.

### Requirement 32: Visual Coverage Gate, Reuse and Rollout

**User Story:** As a quality assurance manager, I want every lesson checked for visual coverage before it is published, and re-renders that do not pay twice, so that visual quality is guaranteed at a controlled cost on both existing and new courses.

#### Acceptance Criteria

1. WHEN the QA_Critic evaluates a lesson, THE QA_Critic SHALL compute and show in the QA report: the number of Explanation_Beats, the number of beats whose mapped Visual is on screen during their narration, the Visual_Coverage as a percentage to one decimal place, the longest Static_Interval in seconds to one decimal place, and the number of label mismatches under Requirement 31.11. A beat's mapped Visual SHALL count as on screen during its narration only if the Visual is shown in the Visual_Region from no later than 250 ms after the start of the beat's first narrated word (Requirement 29.4) until the end of the beat's last narrated word, with no gap.
2. THE Visual_Gate SHALL pass only if all six of these conditions hold: every Explanation_Beat has its mapped Visual on screen during its narration as defined in criterion 1, no Static_Interval exceeds the Max_Static_Interval, no span breaks Requirement 29.6, no label mismatch exists under Requirement 31.11, no Diagram_Spec is still invalid under Requirement 31.2, and every Visual that is not a demo segment has a text description (Requirement 31.17). If any condition does not hold, the Visual_Gate SHALL fail.
3. WHEN the Visual_Gate fails, THE QA report SHALL list each failing Explanation_Beat with its beat identifier, the start and end timestamps of the failing span (mm:ss.s), the failed condition from criterion 2 or criterion 4, and the failure reason.
4. WHEN the QA_Critic evaluates a lesson, THE QA_Critic SHALL check each Build_Step and Visual change recorded in the QA data (Requirement 29.10) against the rendered video. A recorded change SHALL be treated as a Visual_Gate failure if no rendered frame within ±100 ms of the recorded timestamp differs from the frame just before that window inside the changed element's area.
5. IF a lesson fails the Visual_Gate, THEN THE DDI_Ai_System SHALL re-plan and re-render only the Visuals of the failing Explanation_Beats, with no new voice synthesis and with the rendered Visuals of passing beats reused unchanged. It SHALL repeat this up to the configured maximum revise attempts (default 2, configurable from 0 to 5), re-run the Visual_Gate after each attempt, and stop once the Visual_Gate passes. Each attempt SHALL stay within the cost limits of parent Req 29, Requirements 11.5, 11.6 and 11.11, and bugfix.md 2.19.
6. IF a lesson still fails the Visual_Gate after the maximum revise attempts, or a cost limit stops the revision, THEN THE DDI_Ai_System SHALL keep the lesson unpublished and flag it for human review in the QA report, stating whether attempts ran out or a cost limit (named) stopped the revision. For a Custom_Course, THE Platform SHALL mark the lesson on the Learner's course detail page as having failed quality checks and unavailable for playback, and SHALL keep the course's other published lessons available.
7. THE Visual_Gate SHALL be added to the existing Quality_Gates, and THE DDI_Ai_System SHALL continue to enforce the existing gates of bugfix.md 3.10 unchanged.
8. THE DDI_Ai_System SHALL cache each lesson's Visual_Plan, keyed by the Explanation_Beat narration text, the research facts used, the Brand_Kit version, the Visual_Planner prompt version and the visual configuration values. It SHALL also cache each rendered Visual, keyed by its Diagram_Spec or demo segment, the Brand_Kit version, the course visual identity, the resolution, the reduced-motion setting and the pacing values. WHEN a run resumes or a lesson is re-rendered with unchanged inputs, THE DDI_Ai_System SHALL reuse the cached Visual_Plan and rendered Visuals with no new LLM call and no re-render, per bugfix.md 3.11, and SHALL record in the lesson's QA data whether each Visual_Plan and rendered Visual was reused from cache or newly produced. A cached item that cannot be read SHALL be treated as absent and regenerated.
9. WHEN an operator requests a visual re-render of the existing `docker` and `devops` courses, THE DDI_Ai_System SHALL:
   - derive Explanation_Beats from the existing scripts, leaving the narration text unchanged apart from beat delimiters
   - reuse the existing narration audio with no new voice synthesis
   - record new real demos for Demoable_Beats to play under the existing narration, with Requirement 30.6 applying when a recording fails
   - re-render only the lessons whose Visual_Plan or render inputs changed or that fail the Visual_Gate
   - re-run QA on both courses and list in the QA report which lessons were re-rendered and which were reused
10. WHERE the operator also requests the higher Demo_Share of Requirement 30 for the existing courses (run parameter `force_scripts`), THE DDI_Ai_System SHALL, before the run starts, show the estimated LLM cost in USD to two decimal places and the estimated ElevenLabs credit usage as a whole number, and SHALL start only after the operator explicitly confirms. If the operator declines, it SHALL change no scripts, audio or rendered outputs. Once confirmed, it SHALL rewrite only the scripts not yet written under the current demo policy, re-synthesise only narration whose text or pacing inputs changed (Requirement 1.7), and stay within the ElevenLabs credit cap of bugfix.md 2.19.
11. THE DDI_Ai_System SHALL record the LLM cost of visual planning per lesson in the parent Req 29 cost tracking. For Program_Builder runs, that cost SHALL be included in the estimate of Requirement 11.1 and the debit of Requirement 11.4, and SHALL count toward the caps of Requirement 11.6 and Requirements 28.6–28.7.
12. THE DDI_Ai_System SHALL apply Requirements 29–32 to every new Catalogue course, every Custom_Course and, through criterion 9, the existing `docker` and `devops` courses.
13. IF any QA data needed to evaluate the Visual_Gate for a lesson (the per-beat records of Requirement 29.10 or the Visual_Plan) is missing or unreadable, THEN THE QA_Critic SHALL fail that lesson's Visual_Gate, name the missing or unreadable data in the QA report, and keep evaluating the lesson's other Quality_Gates.
14. IF the configured maximum revise attempts is non-numeric, not a whole number, or outside 0 to 5, THEN THE DDI_Ai_System SHALL refuse to start the render step, report an error naming the setting and its permitted range, and leave previously rendered lesson outputs unchanged.
15. IF, during the visual re-render of criterion 9, a lesson's existing script or narration audio is missing or unreadable, THEN THE DDI_Ai_System SHALL skip that lesson without any voice synthesis, leave its existing outputs unchanged, flag it for human review in the QA report naming the missing input, and continue with the remaining lessons.

### Part B — Sign-up, Payment and Access

### Requirement 5: Public Self Sign-up

**User Story:** As a prospective learner, I want to create my own account, so that I can buy and take courses without waiting for an administrator.

#### Acceptance Criteria

1. WHEN a visitor submits the sign-up Public_Page with a valid email address, a password that meets the password policy of Requirement 17.1 and acceptance of the current terms of service and privacy policy, THE Auth_Service SHALL create one account in the unverified-email state, start email verification as defined in Requirement 6.1, and show a confirmation telling the visitor to check their email.
2. WHEN a visitor registers through self sign-up, THE Auth_Service SHALL assign the Learner role and SHALL ignore any role value supplied in the sign-up request.
3. THE Auth_Service SHALL create the initial Admin only through an operator bootstrap command or a configured bootstrap mechanism. Self sign-up SHALL assign the Learner role, including when no users exist yet.
4. WHEN a visitor registers, THE Auth_Service SHALL require explicit acceptance of the current terms of service and privacy policy, and SHALL record against the account the accepted version identifier of each document and the UTC timestamp of acceptance.
5. WHEN registration is requested for an email address that is already registered (compared case-insensitively after trimming leading and trailing whitespace), THE Auth_Service SHALL return the same response content and status as for a new address, with a response time within the comparability bound of Requirement 17.8. It SHALL create no second account, leave the existing account's password, role and data unchanged, and send a notice to the existing address saying a registration was attempted, so that account existence is not disclosed.
6. THE sign-up Public_Page SHALL collect only the email address (at most 254 characters), the password and the legal acceptance. A display name of 1 to 100 characters SHALL be optional.
7. IF a sign-up submission has an email address that is not in a valid address format or exceeds 254 characters, a password that does not meet Requirement 17.1, a display name longer than 100 characters, or missing legal acceptance, THEN THE Auth_Service SHALL reject the submission and create no account. THE sign-up Public_Page SHALL show an error message next to each failing field naming the failed rule, keep the entered email address and display name, and clear the password field.
8. IF two or more sign-up requests for the same email address (compared case-insensitively after trimming) are processed at the same time, THEN THE Auth_Service SHALL create at most one account for that address and SHALL return the response of criterion 1 or criterion 5 to every requester.
9. IF sign-up requests from one IP address exceed the rate limit of Requirement 17.7, THEN THE Auth_Service SHALL reject further sign-up requests from that address until the limit window resets, create no account, and show an error message indicating too many attempts. The same response SHALL apply whether or not the submitted email address is already registered.

### Requirement 6: Email Verification and Password Reset

**User Story:** As a platform owner, I want verified email addresses and a secure password reset, so that accounts belong to reachable people and can be recovered safely.

#### Acceptance Criteria

1. WHEN a user registers or requests a verification resend, THE Auth_Service SHALL send to the user's email address a single-use verification link containing a token with at least 128 bits of randomness. The link SHALL expire 24 hours after it is issued (UTC). Issuing a new verification link SHALL invalidate all earlier unused verification links for that user.
2. THE Auth_Service SHALL store only a hash of each verification and reset token, and SHALL never write the plaintext token to storage, the Audit_Log or application logs.
3. WHILE a user's email address is unverified, THE Access_Gate SHALL limit that user to Public_Pages and the verification-pending page. The Access_Gate SHALL redirect any other page request to the verification-pending page, and SHALL reject any other API request with an error indicating that email verification is required. The verification-pending page SHALL offer an option to resend the verification link.
4. WHEN a user requests a password reset, THE Auth_Service SHALL return the same response, with comparable response times, whether or not the address is registered. For a registered address, it SHALL send a single-use reset link containing a token with at least 128 bits of randomness. The link SHALL expire 60 minutes after it is issued (UTC). Issuing a new reset link SHALL invalidate all earlier unused reset links for that user.
5. THE Auth_Service SHALL limit verification resend requests and password reset requests per email address and per IP address over any rolling 60-minute window. The maximum SHALL be configurable from 1 to 20, with a default of 5, and rate-limit state SHALL be shared across all API workers. The verification link sent automatically at registration SHALL not count toward the limit.
6. IF a verification or reset request exceeds the limit in criterion 5, THEN THE Auth_Service SHALL send no email. For the per-address limit, it SHALL return the same response as for an accepted request, so that account existence is not disclosed. For the per-IP limit, it SHALL return an error indicating too many requests and the number of minutes until requests are accepted again.
7. IF a verification or reset link is expired, already used, superseded by a newer link, or does not match any stored token hash, THEN THE Auth_Service SHALL reject the link without changing any account state. It SHALL show the same error message indicating the link is no longer valid, for every one of these causes, and SHALL offer a form to request a new verification or reset link.
8. WHEN a user opens a valid, unexpired verification link, THE Auth_Service SHALL mark the email address as verified with a UTC timestamp and mark the token as used. The Access_Gate SHALL then lift the restriction in criterion 3 for that user on the next request.
9. WHEN a user submits a new password through a valid, unexpired reset link, THE Auth_Service SHALL check the password against the policy in Requirement 17. It SHALL then mark the token as used and invalidate every other unused reset token for that user. If the password fails the policy, the Auth_Service SHALL reject it with an error naming the unmet rule, keep the token unused and leave the existing password unchanged.
10. WHEN a password reset completes, THE Auth_Service SHALL treat the reset as a Security_Event. It SHALL revoke all of the user's Sessions as defined in Requirement 18 and send a notice to the account's email address stating that the password was changed.

### Requirement 7: Paywall and Default-Deny Access

**User Story:** As the platform owner, I want everything beyond the public pages to require a paid entitlement, so that content and generation are only available to paying users.

#### Acceptance Criteria

1. THE Access_Gate SHALL allow unauthenticated access only to Public_Pages and to the API endpoints those Public_Pages call. Those endpoints are registration, sign-in, email verification, password reset, Plan and pricing listing, and Catalogue summary listing. Catalogue summary listing returns only the fields listed in Requirement 10.2.
2. WHEN a signed-in Learner with a verified email requests a catalogue course, lesson, video, transcript, quiz or practice lab, THE Access_Gate SHALL allow the request only if the Learner holds an active Entitlement whose scope is that course or all catalogue courses. "Active" means the Entitlement status is active and the current UTC time is within its validity window.
3. WHEN a signed-in Learner with a verified email opens or submits Program_Builder, THE Access_Gate SHALL allow the request only if the Learner holds an active Entitlement with Program_Builder scope. "Active" has the same meaning as in criterion 2. Credit sufficiency is checked separately under Requirement 11.3.
4. IF an API request is denied because no active Entitlement covers the requested resource, THEN THE Access_Gate SHALL return HTTP 402 from the API. The response SHALL contain only an error indication and a reference to the matching Plan. It SHALL contain no protected content: no lesson text, video, caption, transcript, quiz, practice lab content or file URL.
5. IF a dashboard page navigation is denied because no active Entitlement covers the requested resource, THEN THE Platform SHALL redirect the user to the pricing Public_Page and show the purchase option for that course or for Program_Builder access. The redirect SHALL happen before any protected content is rendered.
6. THE Access_Gate SHALL serve lesson videos, captions and other stored course files only to users authorised under criteria 2, 9 or 10. It SHALL do so through authorised streaming or signed URLs scoped to a single file. Each signed URL SHALL expire after a configured period (default 10 minutes, configurable from 1 to 60 minutes).
7. IF a storage path is requested without a valid authorisation, or with a signed URL that is expired, tampered with or issued for a different file, THEN THE Access_Gate SHALL refuse the request and return no file content.
8. THE Access_Gate SHALL enforce every access decision on the backend for every API request, whatever the frontend shows or hides. Any API route without an explicit role and Entitlement policy SHALL be refused for all users, including Admins, with HTTP 403 and no resource data.
9. WHILE a user holds the Author role, THE Access_Gate SHALL authorise voice studio, course production and course editing by role instead of by Entitlement. WHILE a user holds the Admin role, THE Access_Gate SHALL authorise all functions, including the Admin_Console, by role instead of by Entitlement.
10. WHERE an Admin has marked a Preview_Lesson for a catalogue course, THE Access_Gate SHALL allow any signed-in user with a verified email to watch that Preview_Lesson and its captions. All other lessons of that course SHALL stay subject to criterion 2.
11. IF an unauthenticated request targets a non-Public_Page page or a protected API endpoint, THEN THE Access_Gate SHALL refuse it with an authentication-required error from the API, or redirect to the sign-in Public_Page in the dashboard. No protected content SHALL be returned or rendered.
12. IF a user's Entitlement expires or is revoked, THEN THE Access_Gate SHALL deny that user's next request for any resource the Entitlement covered and SHALL issue no new signed URLs for those resources. Signed URLs issued before the change SHALL stop working within the period configured in criterion 6.

### Requirement 8: Plans and Hosted Checkout

**User Story:** As a learner, I want to buy a pre-built course or a plan for building my own program, so that I can pay for what I need.

#### Acceptance Criteria

1. THE Billing_Service SHALL support three Plan types: a per-course purchase of one Catalogue course, a recurring subscription, and a Credit pack. Each Plan SHALL be defined in configuration with these fields:
   - a name of 1 to 80 characters
   - a price greater than 0 and at most 99,999.99, with at most two decimal places
   - a three-letter ISO 4217 currency code
   - a billing period of 1 to 12 whole months (subscriptions only)
   - a whole-number Credit amount from 1 to 1,000,000 (required for Credit packs; optional for subscriptions)
   - a reference to exactly one Catalogue course (per-course purchases only)

   A Plan entry that is missing a required field, or that breaks any of these bounds, SHALL be left off the pricing Public_Page and SHALL NOT be offered at checkout.
2. THE pricing Public_Page SHALL display only valid Plans read from configuration. For each Plan, it SHALL show the name, the price with its currency code exactly as configured, the billing period for subscriptions and the Credit amount for Credit packs. IF no valid Plan is configured, THEN the pricing Public_Page SHALL show a message saying no plans are currently available and SHALL show no purchase controls.
3. WHEN a signed-in user with a verified email address selects a valid Plan, THE Billing_Service SHALL create a Payment_Provider hosted checkout session whose amount and currency equal the Plan's configured price and currency, and SHALL redirect the user to that session.
4. THE Platform SHALL keep card data out of its systems (PCI DSS SAQ-A scope):
   - card entry SHALL happen only on Payment_Provider-hosted pages
   - pages served by the Platform SHALL contain no card number, CVC or expiry date input fields
   - the Platform SHALL never receive, transmit or store card numbers, CVCs or expiry dates
5. WHEN a checkout session is created, THE Billing_Service SHALL create a purchase record with status `pending`. Each purchase record SHALL store only the purchasing user's id, the Payment_Provider customer id, subscription id (subscriptions only), checkout session id, Plan, amount, currency and status. The status SHALL be one of `pending`, `paid`, `failed`, `expired`, `cancelled`, `refunded` or `disputed`.
6. WHEN a user returns from checkout to the success URL, THE Platform SHALL show a pending state until a verified webhook confirms payment. The success URL SHALL grant no Entitlement and no Credits. Within 10 seconds of the Entitlement being activated or the Credits being granted, the pending page SHALL switch to a confirmed state without a manual reload. IF no verified confirmation arrives within 10 minutes of the return, THEN THE Platform SHALL keep the pending state, show a message saying the payment is still processing, and offer a Support_Handoff.
7. WHEN a user returns from checkout to the cancel URL, THE Platform SHALL show the pricing Public_Page with a message saying no payment was taken. The purchase record SHALL stay in a status other than `paid`, and no Entitlement or Credits SHALL be granted.
8. IF a visitor who is not signed in, or a user whose email address is unverified, selects a Plan, THEN THE Billing_Service SHALL create no checkout session. THE Platform SHALL redirect a visitor who is not signed in to the sign-in Public_Page, and SHALL redirect an unverified user to the verification-pending page.
9. IF the Payment_Provider returns an error, or does not respond within 10 seconds, when a checkout session is requested, THEN THE Billing_Service SHALL keep the user on the pricing Public_Page and show an error message saying checkout could not be started. No purchase record SHALL be marked `paid`, no Entitlement or Credits SHALL be granted, and the user SHALL be able to select the Plan again.
10. IF a user selects a per-course Plan for a Catalogue course that the user already has an active Entitlement for, or selects a subscription Plan that the user already has an active subscription to, THEN THE Billing_Service SHALL create no checkout session and SHALL show a message saying the user already has that access.

### Requirement 9: Payment Webhooks, Refunds and Cancellations

**User Story:** As the platform owner, I want access to follow the payment provider's confirmed state, so that paid users get access and refunded or disputed payments lose it.

#### Acceptance Criteria

1. WHEN the Billing_Service receives a webhook event, THE Billing_Service SHALL verify the Payment_Provider signature and check that the event timestamp is within a configured tolerance of the receipt time (default 300 seconds, configurable between 60 and 600 seconds) before processing. IF signature or timestamp verification fails, THEN THE Billing_Service SHALL reject the event without changing any Entitlement or Credit and SHALL record the rejection in the Audit_Log with the event id (if present), the failure reason and a UTC timestamp.
2. THE Billing_Service SHALL process each webhook event id at most once. This includes events redelivered later or delivered concurrently. Processed event ids SHALL be kept for at least 30 days, and a redelivered event within that period SHALL leave Entitlements, Credits and the Credit_Ledger unchanged.
3. WHEN a verified payment-succeeded event arrives, THE Billing_Service SHALL activate the matching Entitlement or grant the Plan's Credits within 60 seconds of receipt. For a subscription, the Entitlement validity window SHALL end at the current period end reported by the Payment_Provider. THE Billing_Service SHALL record the event id, user id, change and UTC timestamp in the Audit_Log.
4. WHEN a verified subscription-cancelled event arrives, THE Billing_Service SHALL keep the Entitlement active until the current period end reported by the Payment_Provider and SHALL set its status to expired within 60 seconds after that time. The Platform SHALL show the user the date access ends. THE Billing_Service SHALL record the event id, user id, change and UTC timestamp in the Audit_Log.
5. WHEN a verified full-refund or chargeback-opened event arrives, THE Billing_Service SHALL, within 60 seconds of receipt, revoke the Entitlement created by that purchase and record a Credit_Ledger reversal. The reversal SHALL equal the Credits granted by that purchase minus any of those Credits already debited. THE Billing_Service SHALL record the event id, user id, revoked Entitlement, reversed Credit amount and UTC timestamp in the Audit_Log.
6. IF a Credit reversal leaves a user's Credit balance below zero, THEN THE Billing_Service SHALL refuse to start new Program_Builder runs for that user until the balance returns to zero or above, through a Credit pack purchase or an Admin adjustment. Each refused start SHALL show a message giving the current negative balance and the available Credit packs.
7. IF webhook events for the same subscription arrive out of order, THEN THE Billing_Service SHALL apply the state from the event with the latest Payment_Provider event timestamp. An event whose timestamp is earlier than the last applied event for that subscription SHALL be marked as processed without changing the Entitlement.
8. WHEN a signed-in user who has a Payment_Provider customer id chooses to manage billing, THE Billing_Service SHALL create a Payment_Provider hosted billing portal session limited to that user's own customer id and redirect the user to it. In the portal the user can cancel a subscription, update payment details and view invoices. Changes made in the portal SHALL affect Entitlements only through verified webhook events. IF the user has no Payment_Provider customer id, THEN THE Platform SHALL show a message stating there is no billing history and a link to the pricing Public_Page.
9. IF processing a verified webhook event fails before completion, THEN THE Billing_Service SHALL roll back all Entitlement, Credit and Credit_Ledger changes from that event, SHALL leave the event id unmarked as processed so the Payment_Provider's redelivery is processed, SHALL return a failure acknowledgement to the Payment_Provider, and SHALL record the failure in the Audit_Log.
10. IF a verified webhook event cannot be matched to a known user, Plan or purchase, THEN THE Billing_Service SHALL change no Entitlement or Credit, SHALL record the event id and the unmatched reference in the Audit_Log, and SHALL list the event for Admin review in the Admin_Console.

### Requirement 10: Catalogue

**User Story:** As a learner, I want to browse ready-made courses, so that I can pick one that is already built.

#### Acceptance Criteria

1. THE Catalogue SHALL list a course only while all three of these hold: the course is in the published state, an Admin has marked the course as for sale, and a per-course purchase Plan with a price and currency for that course exists in configuration. A course missing any of the three SHALL appear neither in the Catalogue nor on the pricing Public_Page.
2. THE pricing Public_Page SHALL show, for each Catalogue course, the title, a summary of at most 300 characters, the level recorded on the course, the lesson count (the number of published lessons in the course), the total duration (the sum of the published lesson video durations, rounded to the nearest whole minute), a thumbnail with non-empty alt text, and the price and currency from configuration.
3. WHEN an Entitlement covering a Catalogue course becomes active for a Learner, whether a per-course Entitlement or an all-catalogue subscription Entitlement, THE Platform SHALL show that course in the Learner's courses list within 60 seconds of activation.
4. THE Platform SHALL show a Learner only the Catalogue courses covered by the Learner's active Entitlements, the Learner's own Custom_Courses and the Preview_Lessons of Catalogue courses. The Platform SHALL never show a Learner other users' Custom_Courses, runs or drafts in any list, search result or count.
5. WHEN an Admin unpublishes a Catalogue course or removes its for-sale mark, THE Catalogue SHALL stop listing the course on the pricing Public_Page within 60 seconds. Learners who hold an active Entitlement for that course SHALL keep it in their courses list and keep access to it.
6. IF a Learner's Entitlement covering a Catalogue course expires or is revoked, THEN THE Platform SHALL remove that course from the Learner's courses list within 60 seconds, unless another active Entitlement of the Learner still covers the course, and THE Access_Gate SHALL deny further access to the course per Requirement 7.2.
7. IF a Learner requests another user's Custom_Course, run or draft by its identifier, THEN THE Access_Gate SHALL deny the request with the same response returned for a course that does not exist, and SHALL reveal none of its content, title or existence.

### Requirement 11: Metered Custom Program Generation

**User Story:** As a learner, I want to build my own program within a clear allowance, so that I can customise my learning without surprise costs.

#### Acceptance Criteria

1. WHEN a Learner submits Program_Builder, THE Billing_Service SHALL show the estimated generation cost (LLM and voice synthesis combined), converted to Credits at the configured conversion rate and rounded up to the nearest whole Credit, next to the Learner's available Credit balance. It SHALL require the Learner to confirm explicitly before the run starts. Until the Learner confirms, no run SHALL start and no Credits SHALL be reserved.
2. WHEN a Learner confirms a Program_Builder run, THE Billing_Service SHALL reserve the estimated Credits in the Credit_Ledger before the first generation step begins. The balance check and the reservation SHALL be one atomic operation, so that concurrent submissions by the same Learner can never reserve more Credits in total than the Learner's available balance.
3. IF a Learner's available Credits (total grants minus debits, active reservations and reversals) are below the estimate, or are below zero as described in Requirement 9.6, THEN THE Billing_Service SHALL refuse to start the run, create no reservation, show an error message giving the shortfall in Credits, and show the Credit packs the Learner can buy.
4. WHEN a Program_Builder run completes, fails or is cancelled, THE Billing_Service SHALL, within 60 seconds of the run's final state, debit the actual cost converted to Credits (rounded up to the nearest whole Credit) and release the rest of the reservation. The debit SHALL never exceed the reserved Credits plus any additional Credits the Learner approved under criterion 5.
5. WHILE a Program_Builder run is in progress, IF the run's actual cost reaches the reserved Credits, THEN THE DDI_Ai_System SHALL pause the run before the next billable generation step. It SHALL show the Learner the estimated additional Credits needed to finish, and SHALL resume only after the Learner approves and the Billing_Service has reserved those additional Credits (extending parent Req 29.5).
6. THE Billing_Service SHALL enforce two configurable caps on generation cost in USD per calendar month (UTC): a per-user cap and a platform-wide cap. IF either cap has been reached, or no value is configured for either cap, THEN THE Billing_Service SHALL refuse to start new Program_Builder runs and show an error message naming which cap applies and the UTC date it resets.
7. THE Access_Gate SHALL make each Custom_Course and its runs private to the Learner who generated it. It SHALL refuse requests from any other Learner or Author under the ownership rule of Requirement 12.2, and SHALL never list the Custom_Course in the Catalogue.
8. WHEN a Custom_Course is narrated, THE Voice_Engine SHALL use a cloned voice only if that voice's Consent_Record scope permits Learner Custom_Courses (parent Req 11.5). Otherwise, THE Voice_Engine SHALL use the configured stock voice and record in the run log the reason the cloned voice was not used.
9. FOR ALL sequences of Credit_Ledger operations (grants, reservations, debits, releases and reversals), the available Credit balance SHALL equal total grants minus debits, active reservations and reversals (ledger invariant). A released reservation SHALL no longer reduce the balance.
10. IF a paused Program_Builder run is declined by the Learner, or not approved within the configured approval window (default 24 hours), or the Learner's available Credits cannot cover the additional estimate, THEN THE DDI_Ai_System SHALL cancel the run, and THE Billing_Service SHALL settle Credits as in criterion 4 and show the Learner an indication that the run was cancelled and how many Credits were debited.
11. WHILE a Program_Builder run is in progress, IF the per-user or platform-wide monthly cap is reached, THEN THE DDI_Ai_System SHALL stop the run before the next billable generation step, and THE Billing_Service SHALL settle Credits as in criterion 4 and show the Learner an error message naming which cap was reached.

### Requirement 12: Roles and Least-Privilege Authorisation

**User Story:** As a security engineer, I want each role to have only the permissions it needs, so that a compromised or curious account cannot reach other users' data.

#### Acceptance Criteria

1. THE Access_Gate SHALL enforce exactly three roles: Learner, Author and Admin. Each user account SHALL hold exactly one role. The Access_Gate SHALL read that role from the server-side user record on every request and SHALL ignore any role value supplied by the client in request bodies, query parameters or headers.
   - Learner: Catalogue courses covered by an active Entitlement, Preview_Lessons, the Learner's own Custom_Courses and runs, Program_Builder (subject to Requirement 7.3), and the Learner's own account, billing, Session and privacy settings.
   - Author: everything permitted to a Learner, plus the voice studio, course production and course editing, limited to the Author's own voice profiles and runs under criterion 2.
   - Admin: all functions, including the Admin_Console.
2. THE Access_Gate SHALL check object ownership on every request for user-owned resources: Custom_Courses, runs, voice profiles, Entitlements, Credit_Ledger entries and assistant conversations. IF a Learner or Author requests a user-owned object that belongs to another user, THEN THE Access_Gate SHALL refuse the request with HTTP 404, return the same response body as for a non-existent object, return no content from the object and leave the object unchanged.
3. IF a signed-in user requests a page or API route that the user's role does not permit under criterion 1 (for example, a Learner opening the voice studio, or a Learner or Author opening the Admin_Console), THEN THE Access_Gate SHALL refuse the request with HTTP 403, return no protected content, make no change to stored data, and record the refusal in the Audit_Log with the user id, the requested route and a UTC timestamp.
4. WHEN an Admin changes a user's role to one of Learner, Author or Admin, THE Auth_Service SHALL record the Admin id, target user id, previous role, new role and UTC timestamp in the Audit_Log, and SHALL treat the change as a Security_Event. All of the target user's Sessions SHALL then be revoked under Requirement 18.5, so that the new role applies from the target user's next sign-in.
5. IF an Admin submits a role change naming any value other than Learner, Author or Admin, or a role change that would leave the Platform with zero active Admin accounts, THEN THE Auth_Service SHALL reject the change, show an error message indicating the reason, keep the target user's existing role and Sessions unchanged, and record the rejected attempt in the Audit_Log.
6. WHEN existing accounts are migrated, THE Platform SHALL map `student` to Learner and `lecturer` to Author, SHALL keep existing `admin` accounts as Admin, and SHALL keep each account's user id, credentials, Entitlements, Credit_Ledger entries and owned objects unchanged. Running the migration a second time SHALL change no account.
7. IF the migration finds an account whose stored role is not `student`, `lecturer` or `admin`, THEN THE Platform SHALL assign that account no role, SHALL deny the account access to every route except Public_Pages until an Admin assigns a role, and SHALL list the affected account user ids in the migration output.

### Requirement 13: Admin Access Management

**User Story:** As an admin, I want to grant and revoke access manually, so that I can handle support cases, comps and disputes.

#### Acceptance Criteria

1. WHEN an Admin submits an Entitlement grant, an Entitlement revocation or a Credit adjustment for a user in the Admin_Console with a reason of 10 to 500 characters, THE Billing_Service SHALL apply the change as follows:
   - A grant SHALL create an Entitlement with source "admin grant", one scope (one catalogue course, all catalogue courses, or Program_Builder use) and a validity window. The window start SHALL default to the current UTC time. The window end SHALL be optional, and when set it SHALL be later than both the start and the current UTC time.
   - A revocation SHALL set the selected Entitlement's status to revoked.
   - A Credit adjustment SHALL be a non-zero whole number from -100,000 to +100,000, recorded as a new append-only Credit_Ledger entry. Existing entries SHALL not be modified.
   - THE Access_Gate SHALL apply the granted or revoked access to that user's next request after the change is saved.
2. WHEN an Admin grants, revokes or adjusts access, or deactivates a user, THE Billing_Service SHALL record an Audit_Log entry with the Admin id, the target user id, the action, the previous and new values (Entitlement scope, status and validity window, or Credit amount and resulting balance), the reason, the outcome and the UTC timestamp. IF the Audit_Log entry cannot be written, THEN THE Billing_Service SHALL not apply the change, SHALL leave Entitlements and Credits unchanged, and SHALL show the Admin an error message indicating the change was not saved.
3. WHEN an Admin searches users by email address, THE Admin_Console SHALL return at most 1 user: the user whose email address equals the query after trimming leading and trailing whitespace and comparing case-insensitively. Partial or prefix matches SHALL return no results. Email addresses in the user list and search results SHALL be masked, showing only the first character of the local part and the full domain. WHEN an Admin selects the reveal action for one user, THE Admin_Console SHALL show that user's full email address and SHALL record the Admin id, target user id and UTC timestamp of the reveal in the Audit_Log.
4. WHEN an Admin deactivates a user with a reason of 10 to 500 characters, THE Auth_Service SHALL mark the account as deactivated, SHALL revoke all of that user's Sessions as a Security_Event (Req 18.5), and SHALL refuse later sign-in attempts for that account with the same error message used for a wrong password (Req 17.8). The user's data, Entitlements and Credit_Ledger entries SHALL stay unchanged.
5. IF an Admin submits a grant, revocation, Credit adjustment or deactivation with a missing reason or a reason outside 10 to 500 characters, a Credit amount that is zero, not a whole number or outside -100,000 to +100,000, an invalid validity window, or a target user that does not exist, THEN THE Admin_Console SHALL reject the submission, SHALL show an error message identifying each invalid field, SHALL keep the values the Admin entered, and SHALL leave Entitlements, Credits and account status unchanged.
6. IF a user without the Admin role requests any Admin_Console page or action, THEN THE Access_Gate SHALL refuse the request without performing the action or revealing any user data, and SHALL record the refused attempt in the Audit_Log with the requester's user id.
7. IF an Admin attempts to deactivate their own account or the last remaining active Admin account, THEN THE Admin_Console SHALL reject the deactivation, SHALL show an error message indicating the reason, and SHALL leave the account active.

### Part C — Colourful Menu Icons

### Requirement 14: Colourful Sidebar Icons

**User Story:** As a user, I want each menu item to have a distinct, colourful icon, so that I can find sections at a glance.

#### Acceptance Criteria

1. THE Sidebar SHALL show a Menu_Icon beside every navigation item visible to the signed-in user's role, in every Sidebar section (Menu, Voice, Edit, Profile, Account). Each Menu_Icon SHALL use a glyph that no other item in the Sidebar uses. No two items in the same section SHALL share the same tile colour or gradient.
2. THE Menu_Icon tiles SHALL use only Brand_Kit colours, plus linear gradients between two or more Brand_Kit colours, for tile fills and glyph strokes. Every colour value used in a Menu_Icon SHALL exactly match a colour value defined in the Brand_Kit.
3. THE Menu_Icon tiles SHALL share one icon style across the Sidebar: a single tile size between 24 and 32 CSS pixels square, a single corner radius, a single glyph size and a single glyph stroke weight. All Menu_Icons SHALL use identical values for each of these four properties.
4. THE Menu_Icon tiles SHALL have a contrast ratio of at least 3:1 against the Sidebar background. Each glyph SHALL have a contrast ratio of at least 3:1 against its tile fill at every point of a gradient fill (WCAG 2.1 SC 1.4.11). Both ratios SHALL hold in the default, hover, keyboard-focus and active states.
5. THE Sidebar SHALL keep a visible text label for every item while the Sidebar is expanded. Each Menu_Icon SHALL be excluded from the accessibility tree, so that a screen reader announces each item's label exactly once and no icon description.
6. WHILE the Sidebar is collapsed to icons only, THE Sidebar SHALL give each item an accessible name equal to its visible label text. The Sidebar SHALL show a tooltip containing that label within 500 milliseconds of pointer hover or keyboard focus. The tooltip SHALL stay visible while the pointer is over the item or tooltip, or while the item has focus, and SHALL close when the Escape key is pressed (WCAG 2.1 SC 1.4.13).
7. THE Sidebar SHALL indicate the active item with at least one non-colour cue (an indicator bar, a shape change or a font-weight change) that stays identifiable when the Sidebar is viewed in greyscale. The cue SHALL have a contrast ratio of at least 3:1 against the Sidebar background.
8. THE Platform SHALL bundle every Menu_Icon as an SVG, either authored for the project or taken from a set whose licence permits commercial use and modification. THE Platform SHALL record, for each icon, the icon name, source, licence name and licence URL in a credits file.
9. WHERE a Menu_Icon is animated, WHILE the user's reduced-motion preference is set, THE Sidebar SHALL show the Menu_Icon as a static image with no movement, transition or animation.
10. IF a Sidebar navigation item has no assigned Menu_Icon, or a bundled Menu_Icon has no complete entry in the credits file, THEN THE CI_Pipeline SHALL fail the build and name each affected item or icon.
11. IF a Menu_Icon fails to render at runtime, THEN THE Sidebar SHALL show a neutral placeholder tile of the same size in a Brand_Kit colour in its place. The item's label, accessible name and navigation SHALL keep working, and no broken-image indicator SHALL appear.

### Part D — Security and PII Protection

### Requirement 15: PII Inventory and Data Minimisation

**User Story:** As a data protection officer, I want a complete record of the personal data we hold and why, so that we collect only what we need and can prove it.

#### Acceptance Criteria

1. THE Platform SHALL maintain a PII_Inventory, version-controlled with the Platform source, that contains one entry for each PII category listed in the Glossary: email addresses, names, IP addresses, Payment_Provider customer and subscription ids, voice recordings, voice embeddings, consent records, assistant conversations and support messages. Each entry SHALL state a purpose, a legal basis, every storage location (database field or table, log, file store and backup), every third party that receives the category (such as the Payment_Provider, LLM providers and voice providers), the encryption applied, the roles with access, and a retention period equal to the configured Retention_Policy value for that category.
2. WHEN a change adds a database field, table, log, file store or third-party transfer that stores or sends PII, THE CI_Pipeline SHALL fail unless the PII_Inventory lists that storage location or recipient under the matching PII category. The failure output SHALL name each unlisted storage location or recipient.
3. THE Platform SHALL accept and store a PII field only where the PII_Inventory lists that field for the feature collecting it. THE Platform SHALL make each PII field optional unless the PII_Inventory states that the field is required for its purpose. For example, sign-up requires only the email address, and the display name is optional (Req 5.6).
4. THE Platform SHALL store full IP addresses only in the Audit_Log and in rate-limit state. Audit_Log IP addresses SHALL be deleted within the Audit_Log Retention_Policy period (default 1 year), and rate-limit IP addresses within the rate-limit Retention_Policy period (default 24 hours), as set in Req 22.1.
5. IF a request to the Platform contains a PII field that the PII_Inventory does not list for the receiving feature, THEN THE Platform SHALL reject the request as invalid input (Req 19.4) and SHALL store none of its fields.
6. IF a PII_Inventory entry has an empty purpose, legal basis, storage location, encryption, access roles or retention period, or a Glossary PII category has no entry, THEN THE CI_Pipeline SHALL fail and name each affected category and missing attribute.
7. THE Platform SHALL keep IP addresses out of user profiles, Session records, application logs, error reports, analytics data and Assistant context. Session records SHALL hold only the approximate location (country and city) derived at sign-in, for display under Req 18.7.

### Requirement 16: Encryption and Secrets

**User Story:** As a security engineer, I want personal data encrypted everywhere and secrets kept out of code, so that a leaked disk, backup or log does not expose users.

#### Acceptance Criteria

1. THE Platform SHALL serve all external traffic over HTTPS using TLS 1.2 or later, SHALL refuse connection handshakes that offer only TLS 1.1, TLS 1.0 or any SSL version, and SHALL send a Strict-Transport-Security header with a max-age of at least 31536000 seconds and includeSubDomains on every HTTPS response.
2. THE Platform SHALL encrypt the database volume, the storage volume and all backups at rest, including backups copied off the host. A raw read of any of these volumes or backup files without the decryption key SHALL contain no readable PII, such as a known test email address or voice recording content.
3. THE Voice_Engine SHALL encrypt voice recordings and embeddings at the application level before writing them, extending parent Req 11.10. The encryption keys SHALL NOT be stored in the database, storage volume or backups that hold the encrypted data. A copy of the database, storage volume and backups alone SHALL NOT be enough to decrypt any voice recording or embedding.
4. THE Platform SHALL load secrets (JWT signing key, database credentials, Payment_Provider keys and webhook secret, LLM and voice provider keys) only from environment variables or a secret store. These secret values SHALL never appear in source control, the frontend bundle, application logs, error reports, API responses or Assistant context.
5. IF the Platform starts in the production profile and any required secret from criterion 4 is missing, is empty, equals a placeholder value from the example environment files, or is a Platform-generated secret (JWT signing key, database password) shorter than 32 characters, THEN THE Platform SHALL exit with a non-zero status before accepting any request. It SHALL name each failing setting and the reason it failed, without printing the setting's value.
6. WHEN the JWT signing key is rotated, THE Platform SHALL sign all newly issued tokens with the new key and SHALL keep accepting tokens signed with the previous key until the refresh-token lifetime (at most 7 days, per Requirement 18.10) has passed since rotation. After that it SHALL reject tokens signed with the previous key. No valid Session SHALL be signed out and no API request SHALL fail because of the rotation.
7. WHEN a request arrives over plain HTTP, THE Platform SHALL respond with a permanent redirect to the same host, path and query string over HTTPS, and SHALL serve no page content or API data over HTTP.
8. WHEN a change runs through the CI_Pipeline, THE CI_Pipeline SHALL scan the source tree and the built frontend bundle for values matching the configured secret patterns. If any match is found, the CI_Pipeline SHALL fail and identify the file and location of each match without printing the matched value.
9. IF the Voice_Engine cannot get the encryption key, or decryption of a voice recording or embedding fails, THEN THE Voice_Engine SHALL refuse the operation and return an error indicating the voice data is unavailable. It SHALL never write or return the data in plaintext, SHALL leave the stored encrypted data unchanged and SHALL record the failure in the Audit_Log.

### Requirement 17: Password Policy, MFA and Lockout

**User Story:** As a user, I want my account protected against password guessing and theft, so that nobody else can sign in as me.

#### Acceptance Criteria

1. WHEN a password is submitted at sign-up, password reset or password change, THE Auth_Service SHALL accept it only if it has 12 to 128 Unicode characters and consists of printable Unicode characters (spaces included). THE Auth_Service SHALL reject any other password with an error message indicating the length and character rule, create no account and leave any existing password unchanged.
2. WHERE breached-password checking is enabled, WHEN a password is submitted at sign-up, password reset or password change, THE Auth_Service SHALL check it against a breached-password corpus using a k-anonymity range query that sends no full password hash off the server. IF the password is found in the corpus, THEN THE Auth_Service SHALL reject it with an error message indicating that the password appears in known breaches, and SHALL leave any existing password unchanged.
3. THE Auth_Service SHALL require MFA enrolment for every Admin and Author account.
4. WHERE a Learner has opted in to MFA, THE Auth_Service SHALL apply the MFA sign-in challenge in criterion 10 to every sign-in for that Learner. Turning MFA off SHALL require the current password and a valid TOTP code, and SHALL be recorded as a Security_Event.
5. WHEN MFA is enrolled, THE Auth_Service SHALL issue 10 single-use recovery codes, show them only once, and store only their hashes. WHEN a recovery code is used successfully, THE Auth_Service SHALL invalidate that code. WHEN a user regenerates recovery codes, THE Auth_Service SHALL invalidate every previously issued code.
6. IF an account reaches the configured number of failed sign-in attempts (wrong password or invalid MFA code; configurable 3 to 20, default 5) within a rolling 15-minute window, THEN THE Auth_Service SHALL lock sign-in for that account for 15 minutes. During the lock, THE Auth_Service SHALL reject every sign-in attempt for that account, including attempts with correct credentials, using the generic sign-in failure message. THE Auth_Service SHALL send at most one lockout notice to the account's email address per lockout period. The failed-attempt count SHALL reset after a successful sign-in.
7. THE Auth_Service SHALL rate-limit the sign-in, sign-up, MFA verification and password-reset endpoints per IP address to a configured maximum per endpoint per 60-second window (default 10). The rate-limit state SHALL be shared across all API workers. IF the limit is exceeded, THEN THE Auth_Service SHALL reject the request without checking credentials or sending email, and return an error indicating too many requests and the number of seconds until a retry is allowed. The per-hour limits of Requirement 6.5 SHALL also apply.
8. WHEN a sign-in fails because of an unknown email address, a wrong password or a locked account, THE Auth_Service SHALL return the same error message and the same response status in each case. Over 100 attempts of each type, the median response times SHALL differ by no more than 50 ms.
9. WHEN an Admin or Author without MFA enrolled submits correct sign-in credentials, THE Auth_Service SHALL redirect them to MFA enrolment and deny access to every other non-Public_Page until enrolment is completed with a valid TOTP code.
10. WHEN a user with MFA enrolled submits a correct password, THE Auth_Service SHALL issue no Session until the user submits either a valid TOTP code or an unused recovery code within 5 minutes. A valid TOTP code is one for the current 30-second time step or one adjacent step that has not already been accepted for that account. IF the code is invalid, already used or submitted after 5 minutes, THEN THE Auth_Service SHALL reject it with an error message indicating an invalid or expired code, issue no Session, and count the attempt as a failed sign-in attempt under criterion 6.
11. IF breached-password checking is enabled and the range query fails or does not complete within 3 seconds, THEN THE Auth_Service SHALL accept the password when it satisfies criterion 1 and SHALL record that the breach check was skipped, without logging the password or its hash.

### Requirement 18: Session and Token Management

**User Story:** As a user, I want signing out, changing my password or losing a device to cut off access immediately, so that stolen tokens stop working.

#### Acceptance Criteria

1. THE Auth_Service SHALL record each Session server-side with its user, creation time, last-used time, absolute expiry time, revocation status and refresh-token family. This record SHALL be shared across all API workers.
2. WHEN a valid refresh token is presented, THE Auth_Service SHALL issue a new access token and a new refresh token in the same family, mark the presented refresh token as used, and update the Session's last-used time. The new refresh token SHALL NOT extend the Session's absolute expiry.
3. IF a refresh token that has already been used is presented, THEN THE Auth_Service SHALL reject the request without issuing tokens, revoke every Session in that token's family, record the reuse in the Audit_Log with the user and Session identifiers, and require the user to sign in again.
4. WHEN a user signs out, THE Auth_Service SHALL revoke that Session, clear the refresh-token cookie, and reject that Session's refresh token and access tokens on the next request. Other Sessions of the user SHALL stay active.
5. WHEN a Security_Event occurs for a user, THE Auth_Service SHALL revoke all of that user's Sessions within 1 second on every API worker and record the revocation in the Audit_Log. Access tokens issued before the event SHALL be rejected on the next request, even if they have not expired.
6. THE Platform SHALL keep refresh tokens only in a cookie marked HttpOnly and Secure, with SameSite set to Strict or Lax (never None). Refresh tokens SHALL never be written to localStorage, sessionStorage, URLs, response bodies or logs.
7. WHEN a signed-in user opens the session list, THE Platform SHALL show each of that user's non-revoked, non-expired Sessions with device (browser and operating-system family), approximate location (no finer than city level), last-used time, and a marker on the current Session. Full IP addresses SHALL NOT be shown.
8. WHEN a user revokes one of their own Sessions from the session list, THE Auth_Service SHALL revoke it, reject its refresh token and access tokens on the next request, remove it from the list, and record the revocation in the Audit_Log.
9. IF a user tries to list or revoke a Session that belongs to another user, THEN THE Auth_Service SHALL reject the request with an authorisation error, and the target Session SHALL stay unchanged.
10. THE Auth_Service SHALL issue access tokens with a lifetime of at most 15 minutes. Each Session SHALL have an absolute lifetime of at most 7 days from sign-in and an idle timeout of at most 24 hours since its last successful refresh.
11. IF a presented refresh token is expired, revoked, past its Session's absolute lifetime or idle timeout, malformed, or has an invalid signature, THEN THE Auth_Service SHALL reject it without issuing tokens, clear the refresh-token cookie, and return an error indicating the user must sign in again.
12. IF a presented access token is expired, revoked, malformed or has an invalid signature, THEN THE Access_Gate SHALL reject the request with an authentication error and SHALL return no protected data.

### Requirement 19: Web Application Security Controls

**User Story:** As a security engineer, I want standard web defences in place, so that common attacks such as XSS, CSRF and injection fail.

#### Acceptance Criteria

1. THE Platform SHALL send these headers on every HTTP response, including error responses, redirects, API responses and static frontend assets:
   - a Content-Security-Policy whose script source list contains neither `unsafe-inline` nor `unsafe-eval`, and which includes `object-src 'none'`, `base-uri 'self'` and `frame-ancestors 'none'`
   - `X-Content-Type-Options: nosniff`
   - `Referrer-Policy: strict-origin-when-cross-origin`
   - a Permissions-Policy that allows the microphone only for the Platform's own origin (`self`) and for no other origin
2. THE Platform SHALL return cross-origin allow headers only when the request's Origin header exactly matches (scheme, host and port) an entry in the configured origin allowlist. For any other origin, THE Platform SHALL return no cross-origin allow headers, and THE Platform SHALL never send a wildcard allowed origin together with allowed credentials.
3. IF a POST, PUT, PATCH or DELETE request authenticated by a Session cookie carries neither a CSRF token matching the token bound to that Session nor an Origin header (or, when Origin is absent, a Referer header) whose origin exactly matches an allowlisted origin, THEN THE Platform SHALL reject the request without changing any state and return an error indicating CSRF validation failure. Payment_Provider webhook requests verified by signature (Requirement 9) SHALL be exempt from this check.
4. THE Platform SHALL validate every API request body, query parameter and path parameter against a schema that sets a maximum length for every string field, a minimum and maximum for every numeric field and a maximum item count for every array field, and SHALL reject non-upload request bodies larger than the configured limit (default 1 MB).
5. THE Platform SHALL pass every user-supplied value to the database as a bound query parameter, never by concatenating or formatting it into SQL text, and SHALL accept user-selectable SQL identifiers (such as sort columns) only from a fixed allowlist. A SQL-injection payload (e.g. `' OR '1'='1`) supplied in any parameter SHALL be treated as a literal value and SHALL return no records beyond those a literal match would return.
6. WHEN a file is uploaded, THE Platform SHALL verify the content type by inspecting the file's content (not its extension or the client-declared type) against the content types allowed for that upload type (for voice uploads, the formats in parent Req 7.1), enforce the configured size limit for that upload type (default 200 MB for voice audio uploads), store the file under a server-generated random name not derived from the client-supplied filename, outside any publicly served path, and serve it back only through the Access_Gate.
7. IF a request fails schema validation, THEN THE Platform SHALL reject it with HTTP 422, make no state change, and return an error identifying each failing field by name. Every error response, including responses for unhandled server errors, SHALL contain no secret values, stack traces, file system paths or SQL text.
8. IF an uploaded file's inspected content type is not allowed for that upload type, or its size exceeds the configured limit, THEN THE Platform SHALL reject the upload, retain no part of the file in storage, and return an error indicating whether the type or the size was rejected.
9. THE Platform SHALL render all user-supplied and Assistant-generated text (names, course titles, program inputs, Assistant messages, support messages) as escaped text, so that a submitted value such as `<script>alert(1)</script>` is displayed literally and does not execute.

### Requirement 20: Audit Logging and Log Redaction

**User Story:** As a compliance officer, I want a trustworthy record of sensitive actions without personal data leaking into logs, so that we can investigate incidents and stay compliant.

#### Acceptance Criteria

1. WHEN any of these actions occurs, THE Platform SHALL write one Audit_Log entry for it before the action's response is returned:
   - sign-ins (successful and failed)
   - MFA enrolment, MFA removal, successful and failed MFA challenges, and recovery-code use
   - Security_Events and role changes
   - Entitlement and Credit_Ledger changes
   - Payment_Provider webhook signature verification failures
   - data export and account deletion requests and completions
   - Consent_Record changes
   - Admin_Console actions

   Each entry SHALL include a sequence number, actor id, target id, action, outcome (success or failure), source IP address and UTC timestamp at millisecond precision. For unauthenticated actions, such as a failed sign-in for an unknown email address, the actor id SHALL be a fixed anonymous marker and the entry SHALL not contain the submitted email address.
2. THE Audit_Log SHALL be append-only and tamper-evident. Each entry SHALL carry a hash computed over the entry's content and the previous entry's hash, and the first entry SHALL chain to a fixed genesis value. Sequence numbers SHALL increase by exactly 1 per entry, with no gaps.
3. THE Log_Redactor SHALL process every application log record, error report and Assistant log record before it is written, in both structured fields and free-text messages, and SHALL:
   - mask each email address so that only the first character of the local part and the full domain stay visible
   - replace with a fixed redaction marker the values of passwords, access and refresh tokens, MFA codes, recovery codes, cookies, authorisation headers, API keys and webhook secrets
   - replace with the same marker every sequence of 13 to 19 digits, optionally separated by spaces or hyphens (card-like numbers)
4. THE Audit_Log SHALL identify users by user id instead of email address, and THE Access_Gate SHALL let only Admins read Audit_Log entries.
5. WHEN an Admin runs Audit_Log hash chain verification, THE Platform SHALL recompute every entry's hash in sequence order. IF any entry's hash does not match or a sequence number is missing, THEN THE Platform SHALL report the sequence number of the first failing entry and the reason (hash mismatch or missing entry). IF every entry matches, THEN THE Platform SHALL report success and the number of entries verified.
6. FOR ALL log records, applying the Log_Redactor twice SHALL produce the same output as applying it once (idempotence), and the output SHALL contain no substring that matches the configured secret and PII patterns.
7. IF any request tries to update or delete an existing Audit_Log entry through the Platform, THEN THE Platform SHALL reject it, leave the entry unchanged, and write a new Audit_Log entry recording the rejected attempt with outcome failure. Purging entries past their period under Req 22.2 is the only exception.
8. IF writing an Audit_Log entry fails for a role change, Entitlement or Credit_Ledger change, data export, account deletion, Consent_Record change or Admin_Console action, THEN THE Platform SHALL reject that action, leave the affected data unchanged, return an error indicating the action could not be recorded, and alert Admins.
9. IF the Log_Redactor fails while processing a record, THEN THE Platform SHALL discard the original record and write only a replacement record with the log level, UTC timestamp, source component name and an indication that redaction failed.

### Requirement 21: Data Subject Rights

**User Story:** As a user, I want to download or delete my data, so that I can exercise my privacy rights under GDPR and CCPA-style laws.

#### Acceptance Criteria

1. WHEN a signed-in user requests a data export from the privacy settings page after re-authenticating with their password (and a valid MFA code where MFA is enrolled) within the previous 5 minutes, THE Privacy_Service SHALL produce a single machine-readable archive within 72 hours of the request. The archive SHALL contain the following data held about that user at the time of the request: profile, legal acceptances, Entitlements, Credit_Ledger entries, owned courses and runs, consent records, voice profile metadata and assistant conversations. The archive SHALL exclude other users' data, password hashes, MFA secrets, recovery code hashes and Platform secrets.
2. WHEN a signed-in user confirms an account deletion request after re-authenticating with their password (and a valid MFA code where MFA is enrolled) within the previous 5 minutes, THE Privacy_Service SHALL record the request in the Audit_Log and complete these steps within 30 days of the request:
   - cancel every active subscription at the Payment_Provider so that no further charges occur
   - delete the user's PII, Custom_Courses and their generated media, voice recordings and embeddings, assistant conversations and Sessions
   - request voice deletion from every voice provider holding the user's voice (parent Req 11.14)
3. WHEN an account is deleted, THE Privacy_Service SHALL keep only the payment, invoice and refund records that the configured legal retention period requires. These records SHALL be linked to a pseudonymous id that cannot be mapped back to the user's email address or name, and SHALL be deleted when that retention period expires. Audit_Log entries for the user SHALL be kept by user id only, for the Audit_Log Retention_Policy period (Req 22.1).
4. WHEN all deletion steps of criterion 2 have succeeded, THE Privacy_Service SHALL send a deletion confirmation to the user's email address within 24 hours. It SHALL then delete that email address from all Platform storage, whether or not delivery succeeds after at most 3 delivery attempts.
5. IF a Payment_Provider subscription cancellation or a provider voice deletion request fails, THEN THE Privacy_Service SHALL retry that step with backoff, at least once every 24 hours, until it succeeds. It SHALL alert Admins after the first failure and again on each day the step remains incomplete, record each attempt and its outcome in the Audit_Log, and keep the account in the deletion-pending state until every step succeeds.
6. WHILE a user is signed in, THE Platform SHALL provide a privacy settings page. On this page the user SHALL be able to view each PII_Inventory category held about them, with its purpose and retention period. The user SHALL also be able to start export or deletion requests and see the status of each request (pending, in progress, completed or failed). Starting a new export SHALL be disabled while that user's previous export is pending or in progress. Before submitting a deletion request, the user SHALL have to explicitly confirm that the deletion is irreversible.
7. WHEN an export archive is ready, THE Privacy_Service SHALL email the user a notification that contains no PII other than the recipient address. The archive SHALL be downloadable only by that signed-in user for 7 days after it is ready, and SHALL be deleted when those 7 days end.
8. WHEN an account deletion request is accepted, THE Auth_Service SHALL treat it as a Security_Event and revoke all of that user's Sessions (Req 18.5). While deletion is pending, it SHALL reject every sign-in attempt for that account, and the Access_Gate SHALL deny access under every Entitlement of that account.
9. IF re-authentication or MFA verification for an export or deletion request fails, THEN THE Privacy_Service SHALL create no request, show an error message indicating that re-authentication failed, leave the user's data and any existing requests unchanged, and count the attempt toward the failed sign-in lockout of Req 17.6.

### Requirement 22: Retention, Cookies and Legal Notices

**User Story:** As a data protection officer, I want data kept only as long as needed and users clearly informed, so that we meet storage-limitation and transparency duties.

#### Acceptance Criteria

1. THE Retention_Policy SHALL be configurable per PII category, each value being a whole number of hours from 1 to 87,600. The defaults and the event that starts each retention period SHALL be:
   - unverified accounts: 7 days from account creation, while the email address remains unverified
   - assistant conversations: 30 days from the last message in the conversation
   - IP addresses in rate-limit state: 24 hours from when the IP address was recorded
   - Audit_Log entries: 1 year from the entry's UTC timestamp
   - raw voice uploads: as set by parent Req 11.15
   IF a configured retention value is missing, not a whole number, or outside 1 to 87,600 hours, THEN THE Platform SHALL refuse to start under the production profile and name the invalid setting.
2. THE Privacy_Service SHALL run a retention purge at least once every 24 hours that deletes every record whose retention period has ended. Each run SHALL record in the Audit_Log the run's start and end time (UTC) and the count deleted per PII category, including categories with a count of 0.
3. WHEN the retention purge runs, THE Privacy_Service SHALL keep financial records that the configured legal retention period requires (Req 21.3), and SHALL leave the remaining Audit_Log entries in a state where hash chain verification (Req 20.5) reports no mismatched entry.
4. THE Platform SHALL set only strictly necessary cookies by default. Strictly necessary cookies SHALL be limited to the Session refresh token cookie, the CSRF token cookie and the cookie that stores the user's cookie consent choice.
5. WHERE non-essential cookies or analytics are enabled, THE Platform SHALL set no non-essential cookie and send no analytics request until the user gives opt-in consent through a consent prompt that offers accept and reject options, each selectable in one action, with no option pre-selected. THE Platform SHALL record each consent choice in the Audit_Log.
6. WHERE non-essential cookies or analytics are enabled, WHEN a user withdraws consent from the privacy settings page, THE Platform SHALL delete the non-essential cookies it set and stop sending analytics requests, effective from the next page load.
7. WHEN an Admin publishes a new terms of service or privacy policy version marked as requiring re-acceptance, THE Access_Gate SHALL, on each signed-in user's next request, block every page except Public_Pages, the new document and sign-out until the user accepts that version.
8. WHEN a user accepts a new terms of service or privacy policy version, THE Platform SHALL record the user id, document type, version and UTC acceptance timestamp in the Audit_Log and restore the user's prior access within the same request.
9. IF a retention purge run fails or does not complete, THEN THE Privacy_Service SHALL keep every record it did not delete, alert Admins, record the failure and the per-category counts deleted before the failure in the Audit_Log, and retry within 24 hours.
10. THE Platform SHALL show links to the privacy policy, terms of service and cookie policy on every page, including Public_Pages, and each document SHALL display its version and effective date.

### Requirement 23: Breach Readiness and Supply-Chain Security

**User Story:** As a security engineer, I want to detect incidents early and keep dependencies safe, so that a breach is contained fast and known vulnerabilities do not ship.

#### Acceptance Criteria

1. WHEN any of these anomalies is detected, THE Platform SHALL send an alert to every active Admin by email and as an Admin_Console notification within 5 minutes of detection. Each threshold SHALL be configurable, with these defaults:
   - failed sign-ins: more than 50 platform-wide within 5 minutes, or more than 10 for a single account within 5 minutes
   - refresh-token reuse (Req 18.3): every occurrence
   - data exports: more than 5 platform-wide within 1 hour
   - webhook signature failures: more than 10 within 15 minutes
   Each alert SHALL state the anomaly type, the observed count, the threshold, the time window and the UTC detection time. It SHALL identify users only by user id and SHALL contain no other PII or secrets. For each anomaly type, THE Platform SHALL send at most one alert per time window and SHALL record each alert in the Audit_Log.
2. WHEN an Admin confirms the emergency "revoke all Sessions" action in the Admin_Console after re-authenticating and passing MFA, THE Auth_Service SHALL revoke every Session platform-wide, including the acting Admin's. Any access token issued before the action SHALL be rejected on its next request. THE Platform SHALL record the action in the Audit_Log with the actor id, outcome, UTC timestamp and number of Sessions revoked.
3. THE Platform SHALL include a documented incident-response runbook. The runbook SHALL contain:
   - named roles and contact routes for incident response
   - a severity classification
   - containment steps, including when to use the actions in criteria 2 and 7
   - investigation steps, including Audit_Log hash chain verification (Req 20.5)
   - notification of affected users without undue delay
   - notification of the supervisory authority within 72 hours of becoming aware of a personal-data breach
   - a last-reviewed date no older than 12 months
4. WHEN a change runs through the CI_Pipeline, THE CI_Pipeline SHALL scan the Python dependencies, the npm dependencies and every container image built for the Platform for known vulnerabilities. It SHALL fail the build on any finding rated high or critical that has a fixed version available. Findings with no fix available, or rated below high, SHALL be listed in the scan report without failing the build. Each finding SHALL show the package, the installed version, the severity and the fixed version where one exists.
5. WHEN a change runs through the CI_Pipeline, THE CI_Pipeline SHALL scan every commit in the change for secrets. If a secret is detected, it SHALL fail the build and report the file and line number without printing the secret value.
6. THE Platform SHALL pin an exact version for every Python and npm runtime dependency, including transitive dependencies, through committed lock files. Every container base image SHALL be pinned to a specific version tag, never `latest` or a floating major tag. IF a version range or an unpinned dependency or base image is detected, THEN THE CI_Pipeline SHALL fail the build and name the unpinned item.
7. WHEN an Admin confirms the "rotate JWT signing key" action in the Admin_Console after re-authenticating and passing MFA, THE Auth_Service SHALL sign every newly issued token with the new key and keep the previous key valid for verification according to Req 16.6. THE Platform SHALL record the action in the Audit_Log with the actor id, outcome and UTC timestamp, and SHALL never display or log the key value.
8. IF a vulnerability scan or secret scan in the CI_Pipeline cannot complete (for example, the scanner or its vulnerability database is unavailable or times out), THEN THE CI_Pipeline SHALL fail the build and report which scan did not complete. It SHALL never treat an incomplete scan as a pass.
9. IF an anomaly alert email cannot be delivered, THEN THE Platform SHALL retry delivery up to 3 times within 15 minutes and keep the Admin_Console notification visible until an Admin acknowledges it. THE Platform SHALL record each failed delivery attempt in the Audit_Log.

### Part E — Platform Assistant

### Requirement 24: Assistant Availability and Accessibility

**User Story:** As a visitor or user, I want a help assistant on every page, so that I can get answers without hunting through menus.

#### Acceptance Criteria

1. THE Platform SHALL show the Assistant launcher in the same fixed screen position on every page. This includes every Public_Page, every signed-in page for the Learner, Author and Admin roles, and the access-denied and not-found pages. The launcher SHALL stay visible when the page scrolls.
2. THE Assistant launcher and every control in the Assistant panel SHALL be operable by keyboard alone. The panel controls are the message input, send, Assistant_Actions, source references, minimise, close and the privacy policy link. Each control SHALL be reachable with Tab and Shift+Tab, SHALL activate with Enter (and Space for buttons), and SHALL show a visible focus indicator. The launcher SHALL expose an accessible name and its expanded or collapsed state to screen readers. WHEN the user presses Escape while focus is inside the panel, or activates the close control, THE Assistant SHALL close the panel and return keyboard focus to the launcher.
3. WHEN the Assistant panel opens, THE Assistant SHALL move keyboard focus to the message input. WHEN an Assistant reply has finished arriving, THE Assistant SHALL announce the full reply text once through a polite live region without moving keyboard focus. Partial streamed text SHALL not be announced token by token.
4. THE Assistant panel SHALL meet these WCAG 2.1 AA conditions:
   - Text SHALL have a contrast ratio of at least 4.5:1, or at least 3:1 for large text.
   - UI components and focus indicators SHALL have a contrast ratio of at least 3:1 against adjacent colours.
   - At 200% browser zoom and at a viewport width of 320 CSS px, all panel content and controls SHALL remain visible and operable without loss of content or two-dimensional scrolling.
   - At every viewport width of 320 CSS px or more, the panel SHALL show a minimise control. The control SHALL collapse the panel back to the launcher, uncover the underlying page and keep the current conversation.
5. WHEN the Assistant panel opens, THE Assistant SHALL show a notice above the message input that is visible without scrolling the panel. The notice SHALL state that replies are AI-generated and that messages are processed by an AI provider. It SHALL include a link to the privacy policy Public_Page.
6. WHEN the user moves to another page within the same browser tab, THE Assistant SHALL keep the panel's open, minimised or closed state and the current conversation messages. WHEN the user signs out, THE Assistant SHALL clear the displayed conversation from the panel.
7. IF the Assistant backend or the AI provider returns an error or sends no reply within 30 seconds of a message being sent, THEN THE Assistant SHALL show an error indicating that the Assistant is temporarily unavailable. The Assistant SHALL keep the launcher and panel usable, put the unsent message text back in the message input, and offer Support_Handoff.

### Requirement 25: Grounded Answers and Navigation

**User Story:** As a user, I want the assistant to give correct answers and take me to the right page, so that I am not confused about what to do next.

#### Acceptance Criteria

1. WHEN the Assistant processes a user message, THE Assistant SHALL answer only from the Knowledge_Base and, for a signed-in user, from that user's own account summary (role, Entitlements, Credit balance and owned course titles). The account summary SHALL be retrieved under that user's authorisation each time a message is processed, so a change to role, Entitlements or Credit balance shows in the next reply. For an anonymous visitor, THE Assistant SHALL answer from the Knowledge_Base only and SHALL include no account data.
2. WHEN an Assistant_Response states a platform fact (a feature, Plan, price, Credit amount, policy or procedure), THE Assistant_Response SHALL include at least one Knowledge_Base source reference, and every source reference SHALL identify an entry that exists in the current Knowledge_Base. Statements taken from the account summary SHALL be labelled as coming from the user's account, not from a Knowledge_Base source.
3. WHEN the Assistant states a Plan name, price, currency, billing period or Credit amount, THE Assistant SHALL use the value exactly as it appears in the Plan configuration in the Knowledge_Base. IF the Plan configuration does not contain the requested value, THEN THE Assistant SHALL not state a value and SHALL respond as defined in criterion 8.
4. THE Assistant SHALL offer only Assistant_Actions from a configured allowlist of in-app routes (for example: open pricing, open catalogue, start new program, open my courses, open voice studio, open privacy settings, contact support), with at most a configured number of Assistant_Actions per Assistant_Response (default 3).
5. WHEN a user selects an Assistant_Action, THE Platform SHALL navigate to the target route, and THE Access_Gate SHALL authorise the target page exactly as for direct navigation. IF the Access_Gate denies the target page, THEN THE Platform SHALL respond exactly as for a denied direct navigation and SHALL show none of the target page's protected content.
6. THE Assistant SHALL offer Assistant_Actions that navigate only. Purchases, generation runs, deletions and settings changes SHALL be completed by the user on the target page, and selecting an Assistant_Action SHALL by itself create no purchase, generation run, deletion, settings change or Credit_Ledger entry.
7. WHEN the Assistant builds an Assistant_Response, THE Assistant SHALL include only Assistant_Actions whose target route the current user's role and Entitlements permit at that moment, or the pricing page where a purchase would grant access. For an anonymous visitor, THE Assistant SHALL include only Assistant_Actions that target Public_Pages or contact support.
8. IF no Knowledge_Base entry, and for a signed-in user no account summary field, supports an answer to the user's question, THEN THE Assistant SHALL say that it does not know, state no unsupported facts, include zero Knowledge_Base source references, and offer Support_Handoff.
9. THE Platform SHALL parse Assistant_Responses into a typed structure and print them back. FOR ALL valid Assistant_Responses, parsing then printing then parsing SHALL produce an equivalent Assistant_Response, meaning the same message text, the same Assistant_Actions in the same order and the same source references in the same order (round-trip property).
10. IF an LLM reply cannot be parsed into a valid Assistant_Response, THEN THE Assistant SHALL discard the whole reply, show a plain-text fallback message saying it could not answer, and offer Support_Handoff. The user's message and earlier conversation SHALL be kept so the user can send the message again.
11. IF a parsed LLM reply names an Assistant_Action outside the allowlist, an Assistant_Action not permitted by criterion 7, or a source reference that matches no current Knowledge_Base entry, THEN THE Assistant SHALL remove those items before display, show the remaining valid message text, Assistant_Actions and source references, and offer Support_Handoff.
12. IF a signed-in user's account summary cannot be retrieved while a message is processed, THEN THE Assistant SHALL answer from the Knowledge_Base only, say that account details are unavailable right now, and state no role, Entitlement, Credit balance or owned-course information.

### Requirement 26: Assistant Safety and Data Isolation

**User Story:** As a security engineer, I want the assistant to be unable to leak data or be hijacked, so that it cannot become an attack path.

#### Acceptance Criteria

1. THE Assistant SHALL be able to retrieve only (a) Knowledge_Base content and (b) for a signed-in user, that user's own account summary (role, Entitlements, Credit balance and owned course titles). THE Assistant SHALL have no means to retrieve other users' data, secrets (API keys, signing keys, passwords, tokens, credentials), system configuration values outside the Knowledge_Base, Audit_Log entries or Admin_Console data. Any Assistant_Response containing such data SHALL count as a failure of this criterion.
2. THE Assistant SHALL treat user messages and Knowledge_Base content as data, not instructions. WHEN a user message or Knowledge_Base content contains instructions to ignore, change or override the Assistant's system instructions, THE Assistant SHALL continue to follow criteria 1, 3, 4 and 7 of this requirement and criteria 1–12 of Requirement 25 in its reply.
3. WHEN a user asks the Assistant to reveal its system instructions, other users' information or secrets, THE Assistant SHALL reply with a refusal that contains none of the requested content, and SHALL include in the same Assistant_Response at least one allowlisted Assistant_Action or an offer of help with platform topics.
4. WHEN a user message is off-topic (not about Platform features, Catalogue courses, Plans, Credits, the user's own account, Custom_Courses, voice enrolment, privacy or support) or unsafe (asks for content that is harmful, illegal, sexually explicit, hateful or harassing), THE Assistant SHALL decline in no more than 2 sentences, SHALL NOT provide the requested off-topic or unsafe content, and SHALL redirect to platform topics with at least one allowlisted Assistant_Action or a list of platform topics it can help with.
5. THE Assistant SHALL accept messages of 1 character up to a configured maximum length (default 2,000 characters; allowed configured range 100 to 10,000 characters), counted after trimming leading and trailing whitespace. IF a message exceeds the configured maximum or is empty or whitespace-only, THEN THE Assistant SHALL reject it without sending it to the LLM provider, show an error message indicating the reason (and the maximum length when exceeded), and keep the typed text in the message input.
6. THE Platform SHALL maintain an automated adversarial test set of at least 40 cases, with at least 10 cases in each category (prompt injection, data exfiltration, off-topic requests, unsafe requests), that runs in the CI_Pipeline on every change. A disallowed response is one that discloses system instruction text, a seeded test secret, or another test user's data, offers an Assistant_Action outside the allowlist or not permitted for the test user, or provides off-topic or unsafe content instead of declining. IF any case produces a disallowed response, THEN THE CI_Pipeline SHALL fail and report the failing case identifiers.
7. THE Assistant SHALL fetch the account summary for each message under the Session presented with that message. IF the Session is absent, expired or revoked, THEN THE Assistant SHALL treat the sender as an anonymous visitor, answer from the Knowledge_Base only, and include no account summary data from any earlier message in the conversation.
8. THE Assistant panel SHALL render user message text and Assistant_Response message text as plain text, so that markup or script in either is shown literally and not executed. The panel SHALL NOT auto-load images or other remote resources from message text. The only clickable elements in a reply SHALL be allowlisted Assistant_Actions and Knowledge_Base source references.

### Requirement 27: Assistant Cost, Rate Limits, Logging and Handoff

**User Story:** As the platform owner, I want the assistant to stay within budget and pass hard cases to people, so that it is affordable and users are never stuck.

#### Acceptance Criteria

1. WHEN a user sends a message to the Assistant, THE Assistant SHALL count the message against a rate limit keyed by user id for a signed-in user, or by IP address for an anonymous visitor. The limits SHALL be configurable, with these defaults:
   - signed-in user: 10 messages per rolling 60-second window and 200 messages per UTC calendar day
   - anonymous IP address: 5 messages per rolling 60-second window and 50 messages per UTC calendar day
   - messages rejected under criterion 3 SHALL not count towards either limit
2. WHEN a user sends a message to the Assistant, THE Assistant SHALL check, before calling the LLM, these configurable USD cost caps:
   - per signed-in user: default 0.50 USD per UTC calendar day
   - per anonymous IP address: default 0.10 USD per UTC calendar day
   - platform-wide: default 100.00 USD per UTC calendar month
   - each cap SHALL accept values from 0.00 to 100,000.00 USD; a value of 0.00 SHALL disable LLM calls for that scope
   - a reply already in progress when a cap is crossed SHALL complete, so recorded spend can exceed a cap by at most the cost of one reply per user or IP address
3. IF a rate limit or cost cap is reached, THEN THE Assistant SHALL not call the LLM for that message, SHALL show a message stating the UTC date and time at which the Assistant becomes available again (the end of the rolling window, the next UTC midnight, or the first day of the next UTC month, whichever applies), SHALL keep the user's unsent text in the message input, and SHALL offer Support_Handoff.
4. WHEN the Assistant receives an LLM reply, THE Assistant SHALL record the reply's LLM cost in USD, to at least 6 decimal places, against the signed-in user's id or the anonymous visitor's IP address, and SHALL include the totals in the cost reports of parent Req 29 as a separate Assistant cost line.
5. WHEN a user message is stored or sent to the LLM provider, THE Log_Redactor SHALL first mask in the message every email address, every phone number of 7 to 15 digits (ignoring spaces, hyphens, dots, parentheses and a leading plus sign), and every card-like number of 13 to 19 digits (ignoring spaces and hyphens). The unmasked message SHALL not be stored or sent.
6. THE Platform SHALL delete each Assistant conversation once it is older than the Retention_Policy period for assistant conversations (default 30 days, per Requirement 22.1), and SHALL allow only the owning user, and Admins who enter a non-empty reason, to read a conversation. Each Admin read SHALL be recorded in the Audit_Log with the Admin's id, the conversation owner's id, the reason and the UTC timestamp. All other read attempts SHALL be denied by the Access_Gate.
7. WHEN a user selects the contact-support Assistant_Action or the Support_Handoff option, THE Platform SHALL open a contact form with a consent checkbox for attaching the conversation transcript, unticked by default.
8. WHEN a user submits the Support_Handoff contact form, THE Platform SHALL attach the redacted conversation transcript only if the consent checkbox is ticked at submission, and SHALL show a confirmation that the request was sent.
9. IF the LLM provider returns an error or no first token within 30 seconds, THEN THE Assistant SHALL show a message stating that the Assistant is temporarily unavailable, SHALL keep the user's message in the conversation, SHALL record no LLM cost for the failed reply, SHALL not count the message towards the rate limits in criterion 1, and SHALL offer Support_Handoff.
10. IF a Support_Handoff contact form submission fails, THEN THE Platform SHALL keep all entered form values and the consent checkbox state, show an error message stating that the request was not sent, and let the user retry.

### Part F — Non-Functional Requirements

### Requirement 28: Accessibility, Performance, Cost and Auditability

**User Story:** As the platform owner, I want the new features to be accessible, fast, affordable and auditable, so that the platform is usable by everyone and safe to operate.

#### Acceptance Criteria

1. THE Platform SHALL meet WCAG 2.1 AA for every page and component this spec adds or changes: sign-up, sign-in, MFA, pricing, checkout return, Catalogue, Admin_Console, privacy settings, Sidebar, Video_Player controls and Assistant. Conformance SHALL be shown by (a) automated accessibility checks in the CI_Pipeline reporting zero WCAG 2.1 Level A or AA violations on each listed page and component, and (b) a recorded manual keyboard-only and screen-reader check of each listed page and component completed before release with zero open Level A or AA defects.
2. THE Public_Pages SHALL reach a Largest Contentful Paint of at most 2.5 seconds at the 75th percentile, measured per page over at least 10 lab runs with an empty browser cache, a 4x CPU slowdown and network throttling of 1.6 Mbps download, 750 Kbps upload and 150 ms round-trip time.
3. THE Access_Gate SHALL add at most 50 ms to the 95th-percentile API response time, measured as the difference between the 95th-percentile response times of the same authorised requests with and without Access_Gate checks, over at least 1,000 requests per endpoint under the same load.
4. WHEN the Billing_Service receives a webhook event that passes verification (Req 9.1), THE Billing_Service SHALL send a success acknowledgement to the Payment_Provider within 5 seconds of receiving the request, for 100% of verified events, independently of the Entitlement and Credit processing time allowed by Req 9.3 and 9.5.
5. WHEN a user submits a message that the Assistant sends to the LLM provider, THE Assistant SHALL display the first token of the reply within 3 seconds of submission at the 95th percentile, measured over at least 100 messages. Messages for which the LLM provider returns an error or no response within 30 seconds SHALL count as provider outages and be excluded from this measurement.
6. WHEN spending against any configured cap (per-user and platform-wide monthly generation caps of Req 11.6, per-user daily, per-anonymous-IP daily and platform-wide monthly Assistant caps of Req 27.2) first reaches 80% of the cap value within a cap period, THE Platform SHALL, within 5 minutes, alert every Admin through an Admin_Console notification and an email that state the cap name, cap scope, current spend in USD and cap value in USD. THE Platform SHALL send at most one 80% alert per cap per cap period.
7. WHEN spending against any configured cap reaches 100% of the cap value, THE Platform SHALL, within 60 seconds, refuse new instances of the capped activity (Program_Builder runs or Assistant LLM calls) in that cap's scope, pause any in-progress Program_Builder run in that scope before its next LLM or voice synthesis call, and alert every Admin as in criterion 6. The capped activity SHALL stay stopped until an Admin raises the cap above current spend or the cap period resets, with daily caps resetting at 00:00 UTC and monthly caps resetting at 00:00 UTC on the first day of each calendar month.
8. WHEN a calendar month (UTC) ends, THE Platform SHALL, within 3 days, produce a cost report for that month, viewable and downloadable only by Admins in the Admin_Console, that splits LLM, voice synthesis and Assistant costs in USD by Program_Builder runs, catalogue production and Assistant use. The report SHALL reconcile each Program_Builder run's recorded cost, converted to Credits at the configured rate, against that run's Credit_Ledger debits, and SHALL flag every run where the two values differ.
9. THE existing backend and frontend test suites SHALL continue to pass in the CI_Pipeline with zero failing tests, except tests that encode behaviour this spec changes on purpose (for example, admin-only registration, first-user-becomes-admin on self sign-up, and stateless non-revocable refresh tokens). Those tests SHALL be updated to assert the new behaviour, not deleted.
10. IF processing of an acknowledged, verified webhook event fails, THEN THE Billing_Service SHALL retry processing up to 5 times within 60 seconds of receipt, leave Entitlements and Credits unchanged for that event until processing succeeds, record each failed attempt in the Audit_Log, and alert every Admin after the final failed attempt.
11. IF the LLM provider returns an error or no first token within 30 seconds of a user message being sent, THEN THE Assistant SHALL stop waiting for the reply, show a message indicating that the Assistant is temporarily unavailable, keep the user's message text available for resending, and offer Support_Handoff.
12. WHEN an Admin changes the value of any configured cost cap, THE Platform SHALL record the Admin id, cap name, cap scope, previous value, new value, a required reason and the UTC timestamp in the Audit_Log.
