"""Real Docker / Playwright demo capture (tasks 17.1-17.3).

Skipped when Docker Engine is not reachable or Playwright / Chromium is not
installed. The browser test needs internet access (opens https://example.com).

    pytest tests/integration/test_demo_capture.py -m integration -v
"""

from __future__ import annotations

import pytest

from ddi_ai.config.schema import SandboxSection
from ddi_ai.demo.executor import parse_cast

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def manager():
    docker = pytest.importorskip("docker")
    try:
        client = docker.from_env(timeout=180)
        client.ping()
    except Exception as exc:  # DockerException, connection refused, ...
        pytest.skip(f"Docker Engine not reachable ({type(exc).__name__})")
    from ddi_ai.sandbox.backend import DockerBackend
    from ddi_ai.sandbox.manager import SandboxManager

    yield SandboxManager(DockerBackend(client), SandboxSection(ttl_seconds=600, max_concurrent=4))
    client.close()


def test_real_commands_recorded_in_alpine_sandbox(manager):
    from ddi_ai.agents.demo_engineer import minimal_spec
    from ddi_ai.demo.executor import DemoExecutor

    commands = ["mkdir -p app", "cd app", "pwd", "echo hello > a.txt && cat a.txt", "cat missing.txt"]
    handle = manager.create_sandbox(minimal_spec("s01e01", "demo", commands))
    try:
        rec = DemoExecutor(manager, command_timeout=30).record(handle, commands)
    finally:
        manager.teardown_sandbox(handle)
    _, events = parse_cast(rec.cast)
    text = "".join(e[2] for e in events)
    assert "/workspace/app" in text and "hello" in text  # cwd carried over between commands
    assert [c.status for c in rec.commands] == ["ok", "ok", "ok", "ok", "failed"]
    assert rec.commands[-1].exit_code != 0 and rec.failed


async def test_real_browser_demo_records_video(tmp_path):
    pytest.importorskip("playwright")
    from ddi_ai.demo.browser import BrowserDemo, BrowserUnavailableError, PlaywrightBrowserRunner

    demo = BrowserDemo(
        steps=[
            {"action": "goto", "url": "https://example.com/", "screenshot": True},
            {"action": "scroll", "dy": 400},
            {"action": "screenshot", "name": "end"},
        ],
        allow_domains=["example.com"],
    )
    try:
        rec = await PlaywrightBrowserRunner().run(demo, tmp_path)
    except BrowserUnavailableError as exc:
        pytest.skip(str(exc))
    if rec.failed:
        net_reasons = [r for r in rec.review_reasons if "TimeoutError" in r or "net::ERR" in r]
        if net_reasons:
            pytest.skip("example.com not reachable: " + net_reasons[0][:200])
    assert not rec.failed, rec.review_reasons
    assert rec.video is not None and rec.video.stat().st_size > 0
    assert len(rec.screenshots) == 2 and all(p.stat().st_size > 0 for p in rec.screenshots)
    starts = [s.start_seconds for s in rec.steps]
    assert starts == sorted(starts)
