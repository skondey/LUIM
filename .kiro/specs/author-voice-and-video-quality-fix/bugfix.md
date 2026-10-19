# Bugfix Requirements Document

## Introduction

An author enrolling their own voice from their own MP4 cannot get a usable cloned voice. The upload flow stops at a mandatory live random-phrase verification, and the "Get phrase" step fails with a generic `Not Found`. Microphone enrolment captures audible background noise. Rendered videos look generic, and terminal and browser demos don't look like a polished (Udemy-style) course: typing is fast, there are no tool icons, and text is small at 1080p. Finally, the existing Docker and DevOps courses are still narrated in a stock voice because there's no path to re-narrate them in the author's voice.

The fix must not weaken consent enforcement (parent spec Req 11.x). Demos must keep showing only real recorded output. Colours and brand facts must come only from the brand kit, accessibility gates must hold, and cached outputs must still be reused so a resume never pays for the same work twice.

Bug conditions (C) per defect:

- **C1 (enrolment):** `enrollment.source = upload AND enrolling_user = speaker AND consent is signed, in force and owned by enrolling_user AND clips approved`. Today the profile ends as `pending_verification` and is not cloned.
- **C2 (capture noise):** `enrollment.source ∈ {microphone, upload}`. Capture and cleanup don't hold a measurable noise-floor or SNR target.
- **C3 (visual identity):** any lesson video render.
- **C4 (demo presentation):** any terminal cast or browser demo rendered into a lesson video.
- **C5 (author voice on existing courses):** `author profile status = active AND course ∈ {docker, devops} AND course narration voice ≠ author profile`.

Preservation (¬C) applies to everything outside these conditions. In particular, it covers the consent, revoke, RBAC and audit paths, enrolment on behalf of a different speaker, the recorded command output, and the existing test suite.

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
- re-narrate every lesson in the author's voice, reusing existing scripts, demos and cached outputs, with no new Claude script generation (Claude cost ≈ $0)
- re-render the videos
- re-run QA on both courses

2.18 WHEN the author's profile becomes active THEN the system SHALL set `voice.default_profile_id` to it so that future courses use the author's voice unless overridden.

2.19 WHEN narration is (re)synthesised with ElevenLabs THEN the system SHALL show estimated and actual credit usage. It SHALL stop and ask for approval before exceeding a configured credit cap, and SHALL never silently fall back to a different voice.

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
