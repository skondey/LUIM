"""``python -m ddi_ai.api.main`` event loop choice: SelectorEventLoop on Windows (psycopg async)."""

from __future__ import annotations

import asyncio
import types

import pytest

uvicorn = pytest.importorskip("uvicorn")

from ddi_ai.api import main as api_main  # noqa: E402
from ddi_ai.config import loader  # noqa: E402

APP = object()
SECURED = object()  # what secure_asgi(APP) returns: the app main() must serve (security headers)


@pytest.fixture
def calls(monkeypatch):
    """Stub config/app building and every uvicorn/asyncio entry point; record what main() calls."""
    calls: dict[str, object] = {}
    monkeypatch.setattr(loader, "load_config", lambda profile: profile)
    monkeypatch.setattr(api_main, "create_app", lambda config: APP)

    def fake_secure_asgi(app):
        calls["secured"] = app
        return SECURED

    monkeypatch.setattr(api_main, "secure_asgi", fake_secure_asgi)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: calls.update(run=(app, kw)))

    class FakeConfig:
        def __init__(self, app, **kw):
            calls["config"] = (app, kw)

    class FakeServer:
        def __init__(self, config):
            self.config = config

        def serve(self):
            return "serve-coro"

    class FakePolicy:
        pass

    monkeypatch.setattr(uvicorn, "Config", FakeConfig)
    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    monkeypatch.setattr(asyncio, "WindowsSelectorEventLoopPolicy", FakePolicy, raising=False)
    monkeypatch.setattr(asyncio, "set_event_loop_policy", lambda policy: calls.update(policy=policy))
    monkeypatch.setattr(asyncio, "run", lambda coro, **kw: calls.update(asyncio_run=(coro, kw)))
    calls["policy_cls"] = FakePolicy
    return calls


def _set_platform(monkeypatch, platform: str) -> None:
    monkeypatch.setattr(api_main, "sys", types.SimpleNamespace(platform=platform))


def test_windows_serves_on_selector_loop(monkeypatch, calls):
    _set_platform(monkeypatch, "win32")

    assert api_main.main(["--profile", "dev", "--port", "8123"]) == 0

    assert "run" not in calls  # uvicorn.run would install a ProactorEventLoop
    assert calls["secured"] is APP
    assert calls["config"] == (SECURED, {"host": "127.0.0.1", "port": 8123, "loop": "none"})
    coro, kw = calls["asyncio_run"]
    assert coro == "serve-coro"
    assert kw == {"loop_factory": asyncio.SelectorEventLoop}
    assert isinstance(calls["policy"], calls["policy_cls"])  # background threads get selector loops too


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_other_platforms_use_uvicorn_run(monkeypatch, calls, platform):
    _set_platform(monkeypatch, platform)

    assert api_main.main(["--profile", "dev"]) == 0

    assert calls["secured"] is APP
    assert calls["run"] == (SECURED, {"host": "127.0.0.1", "port": 8000})
    assert "asyncio_run" not in calls
    assert "policy" not in calls
