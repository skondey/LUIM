"""Suite-wide fixtures."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator

import pytest
from hypothesis import settings

# CI (.github/workflows/ci.yml) sets HYPOTHESIS_PROFILE=ci. Tests that pass their own
# @settings(max_examples=...) keep that value; the profile changes the defaults only.
settings.register_profile("ci", max_examples=200, deadline=None)
if os.environ.get("HYPOTHESIS_PROFILE"):
    settings.load_profile(os.environ["HYPOTHESIS_PROFILE"])


@pytest.fixture(autouse=True)
def _restore_event_loop_policy() -> Iterator[None]:
    """Entry points (``ddi`` CLI, orchestrator ``main``) set a selector policy on Windows; undo it per test."""
    policy = asyncio.get_event_loop_policy()
    yield
    if asyncio.get_event_loop_policy() is not policy:
        asyncio.set_event_loop_policy(policy)
