"""Suite-wide fixtures."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _restore_event_loop_policy() -> Iterator[None]:
    """Entry points (``ddi`` CLI, orchestrator ``main``) set a selector policy on Windows; undo it per test."""
    policy = asyncio.get_event_loop_policy()
    yield
    if asyncio.get_event_loop_policy() is not policy:
        asyncio.set_event_loop_policy(policy)
