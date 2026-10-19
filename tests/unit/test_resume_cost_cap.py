"""``resume(cost_cap_usd=...)`` / ``--resume ... --cost-cap``: raise a run's stored cost cap.

In-memory store, placeholder phases: no Redis, database or LLM.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from ddi_ai.config.loader import load_config
from ddi_ai.orchestrator.agent import OrchestratorAgent, OrchestratorError, main
from ddi_ai.orchestrator.state_manager import InMemoryStateManager


def test_resume_with_cost_cap_replaces_and_persists_it():
    store = InMemoryStateManager()
    agent = OrchestratorAgent(load_config("test"), state_manager=store)
    first = agent.generate_course("Docker", mode="auto")
    old = first.run.cost_cap_usd

    result = agent.resume(first.run.id, resume_from="execute", cost_cap_usd=25.123456)
    assert result.run.cost_cap_usd == Decimal("25.1235")
    assert store.load(first.run.id)[0].cost_cap_usd == Decimal("25.1235")
    was = f"${old}" if old is not None else "none"
    assert any(e.message == f"cost cap set to $25.1235 (was {was})" for e in result.run.logs)

    # None keeps the cap.
    kept = agent.resume(first.run.id, resume_from="execute")
    assert kept.run.cost_cap_usd == Decimal("25.1235")

    with pytest.raises(OrchestratorError):
        agent.resume(first.run.id, resume_from="execute", cost_cap_usd=0)


def test_cli_resume_cost_cap_flag_reaches_the_run():
    store = InMemoryStateManager()
    config = load_config("test")
    run = OrchestratorAgent(config, state_manager=store).generate_course("Docker", mode="auto").run
    argv = ["--resume", str(run.id), "--resume-from", "execute", "--cost-cap", "42"]
    assert main(argv, config=config, state_manager=store) == 0
    assert store.load(run.id)[0].cost_cap_usd == Decimal("42.0000")
