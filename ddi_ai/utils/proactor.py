"""Run subprocess-spawning coroutines on Windows selector event loops.

On Windows only :class:`asyncio.ProactorEventLoop` supports subprocesses.
Parts of DDI-Ai (psycopg async, the integration test suite) run on a
``SelectorEventLoop``, where ``asyncio.create_subprocess_exec`` (and therefore
Playwright, which spawns ``node.exe``) raises ``NotImplementedError``.

:func:`run_with_subprocess_support` awaits the coroutine directly when the
running loop can spawn subprocesses, and otherwise runs it to completion on a
fresh ``ProactorEventLoop`` in a worker thread. The coroutine must be
self-contained: it must not share loop-bound objects (futures, locks, clients)
with the caller's loop.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

T = TypeVar("T")


def needs_proactor_thread(loop: asyncio.AbstractEventLoop | None = None) -> bool:
    """True on Windows when ``loop`` (default: the running loop) is not a ProactorEventLoop."""
    if sys.platform != "win32":
        return False
    loop = loop if loop is not None else asyncio.get_running_loop()
    proactor_cls = getattr(asyncio, "ProactorEventLoop", None)
    return proactor_cls is None or not isinstance(loop, proactor_cls)


def _new_proactor_loop() -> asyncio.AbstractEventLoop:
    return asyncio.ProactorEventLoop()  # type: ignore[attr-defined]  # Windows only


def run_in_proactor(factory: Callable[[], Coroutine[Any, Any, T]]) -> T:
    """Run ``factory()`` to completion on a new ProactorEventLoop (blocking; call from a worker thread)."""
    loop = _new_proactor_loop()
    try:
        asyncio.set_event_loop(loop)
        return loop.run_until_complete(factory())
    finally:
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        finally:
            asyncio.set_event_loop(None)
            loop.close()


async def run_with_subprocess_support(factory: Callable[[], Coroutine[Any, Any, T]]) -> T:
    """Await ``factory()`` on a loop that can spawn subprocesses.

    Direct await normally; on a Windows selector loop the coroutine runs in a
    worker thread on its own ProactorEventLoop. Exceptions propagate unchanged.
    """
    if needs_proactor_thread():
        return await asyncio.to_thread(run_in_proactor, factory)
    return await factory()


def install_selector_event_loop_policy() -> None:
    """Install ``asyncio.WindowsSelectorEventLoopPolicy`` unless it is already the policy (Windows only).

    Attributes are looked up on :mod:`asyncio` at call time so tests can patch them.
    """
    policy_cls = asyncio.WindowsSelectorEventLoopPolicy  # type: ignore[attr-defined]  # Windows only
    if isinstance(asyncio.get_event_loop_policy(), policy_cls):
        return
    asyncio.set_event_loop_policy(policy_cls())


def use_selector_event_loop_on_windows() -> bool:
    """Make ``asyncio.run`` / new loops use a SelectorEventLoop on Windows; no-op elsewhere.

    psycopg async rejects Windows' default ProactorEventLoop, so every process
    entry point that may reach Postgres (``ddi`` CLI, orchestrator, Celery
    workers, API) calls this first. Subprocess users stay working because they
    go through :func:`run_with_subprocess_support`. Idempotent. Returns True
    when the selector policy is in effect because of this call (Windows).
    """
    if sys.platform != "win32":
        return False
    install_selector_event_loop_policy()
    return True


__all__ = [
    "install_selector_event_loop_policy",
    "needs_proactor_thread",
    "run_in_proactor",
    "run_with_subprocess_support",
    "use_selector_event_loop_on_windows",
]
