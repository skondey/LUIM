Lesson: {{lesson_id}} "{{lesson_title}}"

On-camera commands (run in this order, recorded):
{{commands}}

Why they may fail in a fresh sandbox:
{{reasons}}

Placeholder tokens detected: {{placeholders}}

Sandbox:
- environment: {{environment}}
- image: {{image}}
- Docker-in-Docker daemon: {{dind}}
- local registry `registry:5000`: {{registry}}
- outbound network: {{network}}
- recommended images: {{recommended_images}}
- files already in /workspace: {{starter_files}}
- learner shell: uid 1000, read-only root filesystem (no `apk` / `apt`, no writes outside /workspace and /tmp); `/workspace/.local/bin` is first on PATH, so provide a missing tool as a starter file `.local/bin/<tool>` plus `chmod +x /workspace/.local/bin/<tool>`; `curl` on busybox images is already shimmed there
- published ports (`docker run -p 8080:80 ...`) are reachable from the shell as `localhost:<port>`

Previous attempt: {{failure}}

Return JSON:
{"setup_commands": ["..."], "teardown_commands": [], "starter_files": {"path": "content"}, "substitutions": {"PLACEHOLDER": "concrete"}, "notes": "..."}
