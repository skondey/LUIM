# Bugfix Requirements Document

## Introduction

This spec covers eight defects found while testing the app locally. Together they stop the platform from delivering what it is for: video courses narrated in the author's own voice, where learners can watch the work being done.

- **Voice enrolment (C1, C2).** An author enrolling their own voice from their own MP4 cannot get a usable cloned voice. The upload flow stops at a mandatory live random-phrase verification, and the "Get phrase" step fails with a generic `Not Found`. Microphone enrolment captures audible background noise.
- **Video presentation (C3, C4).** Rendered videos look generic. Terminal and browser demos don't look like a polished (Udemy-style) course: typing is fast, there are no tool icons, and text is small at 1080p.
- **Author voice on existing courses (C5).** The author has recorded and enrolled the voice profile `kondeysvoice` (version 1) for the `docker` and `devops` programs. Docker is still narrated in the stock Piper voice. "DevOps: Complete Course" has no narration at all: its videos were rendered silent, with no captions.
- **Talk-only hands-on lessons (C6).** Hands-on lessons are rendered as narration over slides with no recorded screen demonstration. In the Docker lesson "Installing Docker" (`s01e03`), the demo section is a slide. The narration even says it is "not a recording of a live installation". Visual learners can't follow the steps.
- **Assistant widget (C7).** The help Assistant panel is on screen from page load and cannot be closed or minimised. Its buttons appear to do nothing, and in local development every message fails.
- **No editing after creation (C8).** Once a course exists, its owner or an Admin cannot change its narration voice or add lessons, sections or content from the app. Only title, subtitle, description, level and language can be edited.

The fix must not weaken consent enforcement (parent spec Req 11.x). Demos must keep showing only real recorded output, and an install demo must show the real steps in a sandbox or VM screen recording, never fabricated output. Colours and brand facts must come only from the brand kit, and no prices or contact details may be invented. Accessibility gates must hold, and cached outputs must still be reused so a resume or an edit never pays for the same work twice. Assistant context isolation and authentication, and course entitlement and role-based access, must stay as they are.

Bug conditions (C) per defect:

- **C1 (enrolment):** `enrollment.source = upload AND enrolling_user = speaker AND consent is signed, in force and owned by enrolling_user AND clips approved`. Today the profile ends as `pending_verification` and is not cloned.
- **C2 (capture noise):** `enrollment.source ∈ {microphone, upload}`. Capture and cleanup don't hold a measurable noise-floor or SNR target.
- **C3 (visual identity):** any lesson video render.
- **C4 (demo presentation):** any terminal cast or browser demo rendered into a lesson video.
- **C5 (author voice on existing courses):** `profile.name = "kondeysvoice" AND profile.version = 1 AND profile.status = active AND course ∈ {docker, devops} AND (course narrator ≠ profile OR course has no narration audio)`. Docker is narrated by the stock voice. DevOps has no narration, so it needs full narration, not only re-narration.
- **C6 (talk-only hands-on lessons):** `lesson is a Hands_On_Lesson AND (lesson has ≥ 1 Demoable_Beat OR planned demo steps OR terminal/browser samples in a concept or demo section) AND the rendered video contains no screen_capture segment from a real recording`. This includes install and setup lessons such as Docker `s01e03`.
- **C7 (Assistant widget unresponsive):** `Assistant widget is rendered AND (panel state ∈ {closed, minimised} OR the user activates a control: launcher, close, minimise, send, reply action, source link, support form control, or Escape)`.
- **C8 (no editing after creation):** `course exists AND actor ∈ {course owner, Admin} AND requested change ∈ {change narration voice, add lesson, add section, add content to a lesson}`.

Preservation (¬C) applies to everything outside these conditions. In particular, it covers:

- the consent, revoke, RBAC and audit paths
- enrolment on behalf of a different speaker
- the recorded command output
- the Demo_Share warning for lessons that have real demos
- Assistant context isolation and authentication
- the existing course metadata edit
- learner entitlements
- the existing test suite

## Bug Analysis

### Current Behavior (Defect)

1.1 WHEN an author uploads their own recording, approves the cleaned clips and holds a signed, in-force consent THEN the system leaves the profile in `pending_verification` without cloning it, so the author cannot use the voice.

1.2 WHEN the author clicks "Get phrase" on the Verify Voice page THEN the system responds with a generic `Not Found` error and no phrase is issued, so the author cannot finish enrolment.

1.3 WHEN an author enrols their own voice THEN the system requires a live random-phrase reading in every case, with no policy option for self-enrolment by attestation.

1.4 WHEN a lecturer records enrolment prompts with the microphone THEN the system captures with browser noise suppression, echo cancellation and auto gain disabled, and audible background noise ends up in the samples.

1.5 WHEN recording starts THEN the system does not measure the room noise floor beforehand or tell the lecturer how to fix a noisy environment.

1.6 WHEN mic or upload audio is cleaned server-side THEN the system applies spectral denoise, trim, VAD and loudness normalisation but no high-pass filter or de-click, and residual hum, rumble and clicks remain.

1.7 WHEN a lesson video is rendered THEN the system produces visually generic slides: the same layout throughout, static titles and bullets, no concept icons, section cards, lower-thirds or progress indicator, and little colour variety. Every course looks alike.

1.8 WHEN a terminal demo is rendered THEN the system shows a plain terminal without window chrome, coloured prompt, visible cursor or highlighted current command.

1.9 WHEN a terminal demo is rendered THEN the system types each command at about 35 ms per character (and faster for long commands) with short pauses. Learners can't follow the typing or read the output before the next command starts.

1.10 WHEN a terminal or browser demo is rendered at 1080p THEN the system shows the full frame without zooming, cropping or panning to the active area, so text can be smaller than a legible on-screen size.

1.11 WHEN a demo or slide refers to a tool (e.g. Docker, Kubernetes, Git) THEN the system shows no recognisable tool icon.

1.12 WHEN the author's voice profile becomes active THEN the system keeps the existing Docker and DevOps courses narrated in the previous voice, with no way to re-narrate, re-render and re-QA them in the author's voice.

1.13 WHEN a new course is generated after the author's profile is active THEN the system doesn't default to the author's voice.

1.14 WHEN narration is (re)synthesised with ElevenLabs THEN the system shows no credit usage and enforces no credit cap.

1.15 WHEN the author's profile `kondeysvoice` (version 1) is active and the `docker` and `devops` courses are played THEN the system plays Docker in the stock Piper voice (`en_US-lessac-medium`) and plays DevOps as silent videos with no narration and no captions.

1.16 WHEN a run names a voice profile that cannot be used (not active, consent not covering the course) THEN the system skips narration with only a run-log warning and still renders every lesson as a silent video on the script timeline. This is how DevOps ended up with no voice.

1.17 WHEN a Hands_On_Lesson's curriculum demo is `worked_example`, `slides` or `none` (e.g. Docker `s01e03` "Installing Docker") THEN the system writes the demo section as a slide and renders narration over slides with no recorded screen demonstration. The narration says the shot is "not a recording of a live installation".

1.18 WHEN an existing course is re-narrated or re-rendered THEN the system reuses technical scripts written before the current narrate-over-demo policy unchanged, so talk-only hands-on lessons stay talk-only.

1.19 WHEN Docker is unavailable, the demo sandbox cannot start, the demo setup planner has no configured LLM, or a recording fails THEN the system skips the demos stage or falls back with only a warning. It then renders the hands-on lesson as narration over slides and leaves it publishable.

1.20 WHEN a lesson teaches installing or setting up a tool THEN the system never plans a recorded installation ("installers … cannot be run in a sandbox"), and the lesson's sandbox already has the tool installed, so the real install steps are never shown.

1.21 WHEN a Hands_On_Lesson's rendered video has no screen_capture segment at all (measured Demo_Share 0%) THEN the system reports at most a demo-share warning and the lesson passes its Quality_Gates.

1.22 WHEN a page loads, or the user closes or minimises the Assistant panel, THEN the system keeps showing the panel. Close and minimise change only internal state, so the panel appears stuck on screen and its buttons appear to do nothing.

1.23 WHEN the user sends an Assistant message in an environment where the Knowledge_Base embedding provider is not configured THEN the system fails every message with the generic "temporarily unavailable" error (the API log shows "Knowledge_Base indexing failed (LLMConfigError)").

1.24 WHEN the owner or an Admin wants to change an existing course's narration voice THEN the system offers no UI or API path. `PATCH /api/courses/{slug}` accepts only title, subtitle, description, level and language and rejects any other field, so a voice change needs the operator CLI.

1.25 WHEN the owner or an Admin wants to add a lesson, a section or more content to an existing course THEN the system offers no UI or API path to do it.

### Expected Behavior (Correct)

2.1 WHEN an author uploads their own recording, approves the cleaned clips, holds a signed, in-force consent owned by the same account, and `voice.verification.mode = attestation` THEN the system SHALL clone the voice immediately after approval and set the profile to `active`.

2.2 WHEN `voice.verification.mode` is not configured THEN the system SHALL treat self-enrolment (enrolling user = speaker) as `attestation` mode.

2.3 WHEN an author approves clips in `attestation` mode THEN the system SHALL require an explicit, unticked-by-default checkbox reading "This is my own voice and I have the right to clone it". The system SHALL refuse approval (no clone) unless the box is ticked.

2.4 WHEN an attestation is accepted THEN the system SHALL record it in the consent audit trail with the user id, profile id, consent id, attestation text and a UTC timestamp.

2.5 WHEN `voice.verification.mode = live`, or an admin enrols on behalf of a different speaker, THEN the system SHALL make the live verification flow fully reachable: "Get phrase" returns a phrase, verification can be submitted, and a pass leads to cloning. Otherwise, it SHALL refuse with a specific, actionable error rather than a generic `Not Found`.

2.6 WHEN a lecturer opens microphone enrolment THEN the system SHALL request capture with noiseSuppression, echoCancellation and autoGainControl enabled, mono, at 48 kHz where the device supports it, and report the settings it actually got.

2.7 WHEN microphone recording is about to start THEN the system SHALL measure the room noise floor for a short silent interval. If the floor exceeds a configured threshold, it SHALL show concrete guidance (move closer, reduce background noise, change device) before recording starts.

2.8 WHEN mic or upload enrolment audio is cleaned server-side THEN the system SHALL apply, in a defined order, a high-pass filter, spectral noise reduction, de-click, silence trim and loudness normalisation to the configured target LUFS within the peak ceiling. It SHALL then show the resulting per-clip and overall quality score to the lecturer.

2.9 WHEN audio is cleaned THEN the system SHALL only filter or remove content from the lecturer's real recording and SHALL NOT synthesise, splice in or fabricate any audio.

2.10 WHEN a lesson video is rendered THEN the system SHALL apply a per-course visual identity, deterministically derived from the course and drawn only from brand-kit colours and fonts. It SHALL vary slide layouts across a lesson and include:
- slide-in or fade motion for titles and bullets
- Ken Burns motion on photo backgrounds
- concept icons, section cards and lower-thirds
- a lesson progress indicator
- colourful backgrounds built from `assets/backgrounds` photos and brand gradients

2.11 WHEN slide text is rendered over any background, gradient or photo THEN the system SHALL keep a text contrast ratio of at least 4.5:1, adding a scrim where needed.

2.12 WHEN the renderer uses a photo, icon or other asset THEN the system SHALL use only licensed or generated assets and record each asset's source and licence.

2.13 WHEN a terminal demo is rendered THEN the system SHALL show a realistic terminal window with window chrome, a coloured prompt and a visible cursor, and SHALL highlight the command currently being typed or run.

2.14 WHEN a terminal demo is rendered THEN the system SHALL type at a configurable rate in characters per second (default slower than today) and SHALL pause for configurable durations after each command is entered and after its output appears.

2.15 WHEN a terminal or browser demo is rendered at 1080p THEN the system SHALL zoom, crop or pan to the active region so that on-screen text meets a configured minimum font size, and SHALL be able to add callouts to the active area.

2.16 WHEN a demo or slide refers to a recognisable tool THEN the system SHALL show that tool's icon where its licence permits. Otherwise it SHALL use an openly licensed icon set (e.g. Simple Icons, Lucide) and record the icon's licence.

2.17 WHEN the author's profile is active and a re-narration of the Docker and DevOps courses is requested THEN the system SHALL:
- re-narrate every lesson in the author's voice, reusing existing scripts, demos and cached outputs, with no new Claude script generation (Claude cost ≈ $0) except for the hands-on scripts the operator confirms for rewrite under 2.24
- re-render the videos
- re-run QA on both courses

2.18 WHEN the author's profile becomes active THEN the system SHALL set `voice.default_profile_id` to it so that future courses use the author's voice unless overridden.

2.19 WHEN narration is (re)synthesised with ElevenLabs THEN the system SHALL show estimated and actual credit usage. It SHALL stop and ask for approval before exceeding a configured credit cap, and SHALL never silently fall back to a different voice.

2.20 WHEN narration of the `docker` and `devops` courses in `kondeysvoice` version 1 is requested THEN the system SHALL:
- resolve the name and version to exactly one active profile the requester may use
- refuse with a specific error, before any synthesis, if no such profile exists, several match, it is not active, its consent does not cover narration of these courses, or its provider is the offline `fake` provider outside tests
- re-narrate every Docker lesson in that voice (2.17)
- narrate every DevOps lesson for the first time from its existing scripts and generate captions and transcripts from that narration
- re-render both courses, re-run QA on them, and record `kondeysvoice` v1 as each course's narrator

2.21 WHEN a run names a voice profile that cannot be used THEN the system SHALL stop before rendering any lesson video, report the reason and how to fix it, and leave existing lesson outputs unchanged. It SHALL NOT render or publish silent lessons.

2.22 WHEN a Hands_On_Lesson's script is written, or an existing one is prepared for re-render, THEN the system SHALL plan its demoable steps as recorded `screen_capture` segments, even when the curriculum's demo is `worked_example`, `slides` or `none`. Each command or browser action the narration teaches SHALL be performed on screen in a real recorded session while it is narrated.

2.23 WHEN a Hands_On_Lesson teaches installing or setting up a tool THEN the system SHALL record the real install steps in a clean sandbox or VM where the tool is not preinstalled, as a terminal and/or browser screen recording. The recording SHALL be followed by the lesson's verification commands, and the video SHALL show only real recorded output. Steps that cannot be performed in that environment SHALL be named in the QA report and shown as slides that say so.

2.24 WHEN a re-narration (2.17, 2.20) or visual re-render covers Hands_On_Lessons whose script has no `screen_capture` demo or was written under an older demo policy THEN the system SHALL:
- list those lessons
- show the estimated LLM cost in USD (2 dp) and the ElevenLabs credits (whole number) for rewriting them
- after explicit operator confirmation, rewrite only those scripts and record their demos
- if the operator declines, change none of their scripts and keep those lessons unpublished as hands-on lessons with the reason named, instead of republishing them talk-only

2.25 WHEN demo recording cannot run for a Hands_On_Lesson that has Demoable_Beats (Docker unavailable, sandbox start failure, demo setup planner LLM not configured, recording missing or zero length) THEN the system SHALL fail that lesson's Quality_Gates with a reason naming the cause and its fix, keep the new render unpublished, and leave any previously published version unchanged.

2.26 WHEN a Hands_On_Lesson's rendered video has no `screen_capture` segment from a real recording (measured Demo_Share 0%), or every Demoable_Beat fell back under parent Req 30.6, THEN the QA_Critic SHALL fail a demo-presence gate. The QA report SHALL name the lesson, the number of Demoable_Beats, the number shown as real demos, and each fallback's reason.

2.27 WHEN the visual re-render or re-narration path runs on an existing course THEN the system SHALL (re)record demos for its Hands_On_Lessons with the same recorder and off-camera setup planner used during generation. It SHALL report per lesson how many demos were recorded, reused from cache, or fell back.

2.28 WHEN the Assistant panel is not open (initial page load, after close, after minimise) THEN the system SHALL NOT display the panel and SHALL NOT let it receive pointer or keyboard input. Only the launcher SHALL be shown.

2.29 WHEN the user activates any Assistant control by mouse, touch or keyboard (launcher, close, minimise, send, reply action, source link, support form controls) THEN the system SHALL perform that control's action. Escape SHALL close the panel, and closing or minimising SHALL return focus to the launcher (parent Req 24.2–24.7).

2.30 WHEN the Knowledge_Base embedding provider is not configured or unavailable THEN the Assistant SHALL answer from the Knowledge_Base using lexical retrieval with no embedding call, and SHALL log the degraded mode once. Every sent message SHALL end in a visible reply, a fallback reply or a specific error within the first-event timeout.

2.31 WHEN the course owner or an Admin changes a course's narration voice from the course edit page or the API THEN the system SHALL:
- accept only a voice profile the actor may use, that is active, whose consent is in force and covers narration of that course, and whose provider is not the offline `fake` provider outside tests
- otherwise refuse with a specific error, change nothing, and never fall back to the stock voice
- show the estimated ElevenLabs credits and stop for approval at the credit cap (2.19)
- re-narrate only the lessons whose voice changed, reusing cached scripts, demos and Visual_Plans, then re-render them, re-run QA, and update the course's recorded narrator

2.32 WHEN the course owner or an Admin adds a lesson to a section, adds a section, or adds content to an existing lesson THEN the system SHALL:
- show the estimated cost before any paid work
- generate only the new or changed parts (script, narration in the course's voice, demos, video, quiz and widgets, as during generation), reusing every unchanged lesson
- re-run QA on the affected lessons and the course-level checks
- publish only the lessons that pass, keeping the currently published lessons available meanwhile

2.33 WHEN any course edit (metadata, voice change or content addition) is applied THEN the system SHALL write an Audit_Log entry with the actor, course, change type, changed fields or lesson ids, previous and new voice profile ids where relevant, and a UTC timestamp.

2.34 WHEN a user who is neither the course owner nor an Admin requests a voice change or a content addition THEN the system SHALL refuse it under the existing RBAC rules (no change, no cost).

### Unchanged Behavior (Regression Prevention)

3.1 WHEN a profile has no signed consent, or its consent is revoked, expired, not yet in force or owned by a different account THEN the system SHALL CONTINUE TO refuse to clone, in every verification mode.

3.2 WHEN an admin enrols a voice on behalf of a different speaker THEN the system SHALL CONTINUE TO require passing live verification before cloning, or refuse. Attestation SHALL NOT be accepted for another speaker's voice.

3.3 WHEN `voice.verification.mode = live` THEN the system SHALL CONTINUE TO enforce the existing live check: random phrase, challenge expiry, attempt limits, hourly challenge rate limit, and speaker-similarity and WER thresholds.

3.4 WHEN a voice is revoked or deleted THEN the system SHALL CONTINUE TO disable it immediately and purge raw samples and provider voice data.

3.5 WHEN a voice clone or synthesis is requested THEN the system SHALL CONTINUE TO enforce role-based access, private-by-default profiles, the public-figure block, synthesis audit logging and rate limits.

3.6 WHEN enrolment audio is processed THEN the system SHALL CONTINUE TO run resampling, VAD, diarization (keep enrolled speaker only), clip splitting, ASR alignment and clip approval before any clone.

3.7 WHEN a terminal demo is recorded and rendered THEN the system SHALL CONTINUE TO show exactly the commands that ran and their real recorded output. Only pacing, framing, zoom and styling may change.

3.8 WHEN a browser demo is rendered THEN the system SHALL CONTINUE TO show only real Playwright-captured frames. Zoom, crop, pan and callouts are presentation-only overlays.

3.9 WHEN any colour, logo, font or brand fact is used THEN the system SHALL CONTINUE TO take it only from the brand kit and SHALL NOT invent brand details.

3.10 WHEN a lesson is published THEN the system SHALL CONTINUE TO enforce the existing quality gates: captions and transcript present and aligned, alt text, WCAG 2.1 AA contrast, 1080p, no black frames, duration within ±15%, and loudness targets.

3.11 WHEN a run resumes or a course is re-narrated THEN the system SHALL CONTINUE TO reuse cached scripts, demos, casts, scenes and narration whose inputs are unchanged, without paying for them again.

3.12 WHEN synthesised audio is produced THEN the system SHALL CONTINUE TO embed the watermark and include the synthetic-voice disclosure in course metadata.

3.13 WHEN the cloned voice is unavailable THEN the system SHALL CONTINUE TO follow the narration fallback chain with a clear warning.

3.14 WHEN the existing backend and frontend test suites run THEN they SHALL CONTINUE TO pass, apart from tests whose assertions encode the defective behaviour (e.g. mandatory live verification for self-enrolment, disabled mic processing). Those are updated to the expected behaviour.

3.15 WHEN a run uses the stock voice (no profile named, or `--voice-profile stock`) THEN the system SHALL CONTINUE TO narrate with the configured stock voice and require no consent.

3.16 WHEN a Hands_On_Lesson has at least one real recorded demo segment but its measured Demo_Share is below the resolved target THEN the system SHALL CONTINUE TO report only a demo-share warning that does not fail the Quality_Gates (parent Req 30.10).

3.17 WHEN a lesson is not a Hands_On_Lesson, or teaches a physical skill, THEN the system SHALL CONTINUE TO apply no Demo_Share target and no demo-presence gate (parent Req 30.8), and SHALL NOT give physical-skill lessons a `screen_capture` demo.

3.18 WHEN a single demo command or browser action fails, times out or cannot be recorded in a lesson that has other real demos THEN the system SHALL CONTINUE TO map that beat to a diagram or icon composition, record the fallback in QA data, and never fabricate or edit output (parent Req 30.6).

3.19 WHEN sandboxes are configured THEN the system SHALL CONTINUE TO keep network egress off by default, refuse Docker-in-Docker in production unless the host is a dedicated sandbox host, apply the CPU, memory, disk, PID and TTL limits, and never give learner shells privileged access.

3.20 WHEN the demo-heavy policy is set to `balanced`, `off` or a number THEN the system SHALL CONTINUE TO resolve and validate `demo_emphasis` and `video.demo_ratio_target` exactly as parent Req 30.1 and 30.11 define.

3.21 WHEN the Assistant builds a reply THEN the system SHALL CONTINUE TO enforce context isolation (only the caller's own account data), authentication, rate limits, cost caps, message redaction, SafeText rendering of message text, and in-app-only action routes.

3.22 WHEN the Assistant panel is open THEN the system SHALL CONTINUE TO be non-modal, keep the launcher in the same bottom-right position, keep the conversation across route changes, announce each finished reply once, and clear the conversation on sign-out.

3.23 WHEN course metadata (title, subtitle, description, level, language) is edited THEN the system SHALL CONTINUE TO change only the fields sent, keep every other stored key, and reject edits that would make `course.json` invalid.

3.24 WHEN a course is being edited, re-narrated or extended THEN learners SHALL CONTINUE TO see only the course's published lessons, with their entitlements unchanged, until replacement lessons pass QA.

3.25 WHEN a Custom_Course owner edits their course THEN the system SHALL CONTINUE TO estimate, meter, cap and debit the cost in Credits exactly as for Program_Builder generation runs (paid-access Req 11.x, 28.6–28.7).
