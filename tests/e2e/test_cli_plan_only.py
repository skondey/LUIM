"""E2E: orchestrator CLI plan-only run with no network, no Redis (task 32.3).

Runs the real ``python -m ddi_ai.orchestrator.agent`` process with the free
placeholder research and the in-memory checkpoint store.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

CMD = [
    sys.executable, "-m", "ddi_ai.orchestrator.agent",
    "--program", "Git",
    "--mode", "plan-only",
    "--research", "placeholder",
    "--state", "memory",
]


def test_cli_plan_only_exits_zero(repo_root: Path) -> None:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        CMD, cwd=repo_root, env=env, capture_output=True, text=True, encoding="utf-8", timeout=300,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
