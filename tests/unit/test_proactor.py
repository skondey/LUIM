"""Dispatch tests for ddi_ai.utils.proactor and PlaywrightBrowserRunner.run. No browser is launched."""

from __future__ import annotations

import asyncio
import sys
import threading
import types

import pytest

from ddi_ai.demo import browser as browser_mod
from ddi_ai.utils import proactor

IS_WINDOWS = sys.platform == "win32"


def run_on_selector(coro_fn):
    """Run ``coro_fn()`` on a SelectorEventLoop, like the integration suite does."""
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        return runner.run(coro_fn())


@pytest.fixture
def fake_windows(monkeypatch):
    """Pretend to be on Windows; off Windows the 'proactor' loop is a plain selector loop."""
    monkeypatch.setattr(proactor, "sys", types.SimpleNamespace(platform="win32"))
    if not IS_WINDOWS:
        monkeypatch.setattr(proactor, "_new_proactor_loop", asyncio.SelectorEventLoop)


async def _where() -> tuple[int, asyncio.AbstractEventLoop]:
    return threading.get_ident(), asyncio.get_running_loop()


def test_selector_loop_on_windows_runs_in_worker_thread(fake_windows):
    async def main():
        caller = threading.get_ident(), asyncio.get_running_loop()
        assert proactor.needs_proactor_thread()
        inner = await proactor.run_with_subprocess_support(_where)
        return caller, inner

    (caller_thread, caller_loop), (inner_thread, inner_loop) = run_on_selector(main)
    assert inner_thread != caller_thread
    assert inner_loop is not caller_loop
    assert inner_loop.is_closed()  # the worker loop is cleaned up
    if IS_WINDOWS:
        assert isinstance(inner_loop, asyncio.ProactorEventLoop)


def test_non_windows_awaits_directly(monkeypatch):
    monkeypatch.setattr(proactor, "sys", types.SimpleNamespace(platform="linux"))

    async def main():
        caller = threading.get_ident(), asyncio.get_running_loop()
        assert not proactor.needs_proactor_thread()
        return caller, await proactor.run_with_subprocess_support(_where)

    caller, inner = run_on_selector(main)
    assert inner == caller


@pytest.mark.skipif(not IS_WINDOWS, reason="ProactorEventLoop exists only on Windows")
def test_proactor_loop_on_windows_awaits_directly():
    async def main():
        caller = threading.get_ident(), asyncio.get_running_loop()
        return caller, await proactor.run_with_subprocess_support(_where)

    with asyncio.Runner(loop_factory=asyncio.ProactorEventLoop) as runner:
        caller, inner = runner.run(main())
    assert inner == caller


def test_worker_exceptions_propagate(fake_windows):
    async def boom():
        raise browser_mod.BrowserUnavailableError("no chromium")

    async def main():
        await proactor.run_with_subprocess_support(boom)

    with pytest.raises(browser_mod.BrowserUnavailableError, match="no chromium"):
        run_on_selector(main)


def test_browser_runner_uses_thread_path_on_selector_loop(fake_windows, monkeypatch, tmp_path):
    sentinel_pw = object()
    calls = []

    async def fake_impl(self, async_playwright, demo, output_dir):
        calls.append((async_playwright, demo, output_dir, threading.get_ident()))
        return "recording"

    monkeypatch.setattr(browser_mod, "load_playwright", lambda: sentinel_pw)
    monkeypatch.setattr(browser_mod.PlaywrightBrowserRunner, "_run_impl", fake_impl)
    demo = browser_mod.BrowserDemo(steps=[{"action": "goto", "url": "https://example.com/"}])

    async def main():
        return threading.get_ident(), await browser_mod.PlaywrightBrowserRunner().run(demo, tmp_path)

    caller_thread, result = run_on_selector(main)
    assert result == "recording"
    [(pw, got_demo, out, worker_thread)] = calls
    assert pw is sentinel_pw and got_demo is demo and out == tmp_path
    assert worker_thread != caller_thread


def test_browser_unavailable_raised_before_dispatch(fake_windows, monkeypatch, tmp_path):
    def missing():
        raise browser_mod.BrowserUnavailableError("Playwright is not installed")

    monkeypatch.setattr(browser_mod, "load_playwright", missing)
    demo = browser_mod.BrowserDemo(steps=[{"action": "goto", "url": "https://example.com/"}])
    with pytest.raises(browser_mod.BrowserUnavailableError):
        run_on_selector(lambda: browser_mod.PlaywrightBrowserRunner().run(demo, tmp_path))
