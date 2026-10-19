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
demos/<lesson_id>/                  terminal.cast, browser.webm, screenshots/, shotlist.json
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
