# Course workflow

A run moves through phases in this order (`ddi_ai/orchestrator/agent.py`, `PHASE_ORDER`). Each phase checkpoints to Redis (or memory with `--state memory`), so a crashed run resumes with `--resume <RUN_ID>` (optionally `--resume-from <PHASE>`).

| Phase | What happens | Enabled |
|---|---|---|
| UNDERSTAND | Web research (or free placeholder) -> topic map, sources, cost | Always |
| SCOPE CHECK | Resolves ambiguous names ("Java" -> Java language vs. island); auto-picks the top reading and logs it unless the caller preset `resolved_program` | When the handler is registered (live runs) |
| VOICE CHECK | Voice profile readiness | Not implemented yet (logged as skipped) |
| SPEC | Curriculum architect -> seasons, lessons, outcomes, projects, quizzes in `spec/course.json` | Always |
| EXECUTE | Stages: scripts, demos, narration, videos, assessments, thumbnails, captions/translation. A stage whose tool is missing (Docker, ffmpeg) is skipped with a reason | Not in plan-only |
| VERIFY | QA Critic gates: accuracy, demo commands, accessibility, voice fidelity -> `qa/` | When the QA handler is registered |
| DELIVER | Package the learner bundle, optional upload | Not in plan-only |

Modes:

- `plan-only` (`plan` in the API / `ddi make`): stops after SPEC.
- `review`: pauses for approval after SPEC and after VERIFY (`POST /api/runs/{id}/approve` or the CLI prompt).
- `auto`: runs straight through.

## Artifacts: `storage/courses/<slug>/`

```
spec/course.json                    curriculum (SPEC)
scripts/<lesson_id>.json            lesson scripts; scripts/<lang>/... for translations
demos/<lesson_id>/                  terminal.cast (whole session), <section_id>.cast per demo shot, browser.webm, screenshots/, shotlist.json
narration/<lesson_id>.wav           narration audio
narration/<lesson_id>.timing.json   word timings
narration/quality_report.json       voice quality per lesson
videos/                             rendered lesson MP4s
captions/<lang>/<lesson_id>.vtt     captions
quizzes/<quiz_id>.json              quizzes; quizzes/<lang>/... for translations
widgets/*.json                      interactive widgets
thumbnails/manifest.json            thumbnails and contrast data
glossary.json                       translation glossary
qa/                                 QA Critic reports and review items (admin-only via API)
versions.json, changelog.md         course versioning
versioning/source_hashes.json       source change detection
```

Exact sub-paths for videos and the learner package are defined in `ddi_ai/agents/video_producer.py` and the publisher module; the API exposes everything under this prefix via `GET /api/courses/{slug}/files/{path}`.

## Demo-heavy lessons (narrate-over-demo)

Technical lessons (domains software / cloud / data / security, or a terminal / code sandbox lesson; never physical skills) are taught by showing. Non-technical subjects keep slides and illustrations.

- **Scripts.** At least `video.demo_ratio_target` (default 0.6) of the lesson's duration is `screen_capture` demo. A planned slides / worked-example / no demo becomes a recorded demo. Every command, tool or feature gets its own demo shot (`demo_01`, `demo_02`, ...; marker attrs `demo_id`, `concept`, `keyword`) with its own commands, narrated while they are typed and their output appears. If a draft is below the target, or a concept command is never typed on camera, the scriptwriter sends one rebalance request (budget-checked, never more than one per lesson). Run param `demo_emphasis`: `demo_heavy` (0.6), `balanced` (0.35) or `off` (0). The script JSON records `demo_ratio`, `demo_ratio_target` and `demo_policy`.
- **Recording.** All demo shots of a lesson are recorded in one sandbox session: setup once, then each shot's commands in order. The session is stored whole as `terminal.cast` and cut into `<section_id>.cast` per shot. Output is always the real recorded output. Setup plans, placeholders, egress checks, the retry and the resume cache work as before. A lesson with one demo shot keeps its earlier recording and fingerprint.
- **Presentation (render time only, `video.demo`).** Terminal window with title bar, tool icon and `bash — <lesson>`, brand-kit dark theme, coloured prompt (`prompt`), blinking cursor and the current command highlighted. Typing runs at `typing_cps` (14 chars/s), then `pause_after_command_s` (0.8 s) after Enter and `pause_after_output_s` (1.5 s, plus `pause_per_output_line_s` per line, up to `max_pause_after_output_s`) after the output. Pacing is scaled between `min_pace_scale` and `max_pace_stretch` so the demo covers the narration; any remaining time holds the last frame. Narration is never cut. Text is at least `min_font_px` (30 px at 1080p): the view crops to the lines around the cursor, pans when output grows, and re-wraps lines that are too wide. `layout: split` puts the terminal at 70% next to a side panel with the icon, the concept keyword and the sentence being narrated. Browser demos zoom to the element of each step, with a callout (`zoom`). Tool icons come from `assets/icons/` (see its README for licences and trademarks). Changing these settings re-renders videos but never re-records demos.

### Re-generating existing courses as demo-heavy

Saved scripts match their fingerprints, so a plain resume keeps the old talk-heavy scripts. Force them with `--force-scripts` (sets the run param `force_scripts`; the config equivalent is `scripts.force_scripts`). It rewrites only technical scripts that weren't written under the current demo policy. Scripts already rewritten, and non-technical lessons, are kept, so repeating the resume doesn't pay twice.

Per course run:

```
ddi resume <RUN_ID> --from execute --force-scripts --yes
```

`ddi voice-apply --voice NAME --course SLUG --force-scripts --yes` does the same while switching voices. The param stays on the run afterwards, which is harmless: later resumes skip scripts already written under the policy.

Cost and effects:

- **Claude:** roughly $2-3 per 30-lesson course (one script call per lesson, plus at most one rebalance call for lessons that come back talk-heavy).
- **Downstream:** rewritten lessons are re-recorded (their commands changed), re-narrated (voice provider credits for those lessons) and re-rendered.
- **Videos:** every video re-renders once because `RENDER_VERSION` changed. Lessons whose scripts were not rewritten keep their recordings and narration.
