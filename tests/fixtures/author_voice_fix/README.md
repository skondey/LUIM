# author-voice-and-video-quality-fix fixtures

Minimal copies of stored artefacts, used by the bug-condition exploration tests of
`.kiro/specs/author-voice-and-video-quality-fix` (task 1). Tests read these files and
never depend on `storage/` at runtime.

- `docker_s01e03.lesson.json`: lesson `s01e03` "Installing Docker" from
  `storage/courses/docker/spec/course.json` (demo `worked_example`,
  `requires_sandbox_execution: false`).
- `docker_s01e03.script.json`: `storage/courses/docker/scripts/s01e03.json` with the
  narration shortened. Every section is `shot: slide`; `shot_03` (`section: demo`) says
  it is "not a recording of a live installation". No `demo_policy` stamp.
- `docker_s01e03.edl.json`: `storage/courses/docker/videos/s01e03.edl.json` with the
  bullets shortened. Only `render: slide` / `outro` entries (measured Demo_Share 0).
