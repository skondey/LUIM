"""``resume(force_scripts=True)`` / ``--resume ... --force-scripts``: set run param force_scripts.

In-memory store, placeholder phases: no Redis, database or LLM.
"""

from __future__ import annotations

from ddi_ai.config.loader import load_config
from ddi_ai.orchestrator.agent import OrchestratorAgent, main
from ddi_ai.orchestrator.state_manager import InMemoryStateManager

MESSAGE = "scripts will be regenerated (force_scripts)"


def test_resume_force_scripts_sets_run_param_and_logs():
    store = InMemoryStateManager()
    agent = OrchestratorAgent(load_config("test"), state_manager=store)
    first = agent.generate_course("Docker", mode="auto")
    assert not (first.run.params or {}).get("force_scripts")

    plain = agent.resume(first.run.id, resume_from="execute")
    assert not (plain.run.params or {}).get("force_scripts")
    assert not any(e.message == MESSAGE for e in plain.run.logs)

    forced = agent.resume(first.run.id, resume_from="execute", force_scripts=True)
    assert forced.run.params["force_scripts"] is True
    assert store.load(first.run.id)[0].params["force_scripts"] is True
    assert any(e.message == MESSAGE for e in forced.run.logs)


def test_cli_resume_force_scripts_flag_reaches_the_run():
    store = InMemoryStateManager()
    config = load_config("test")
    run = OrchestratorAgent(config, state_manager=store).generate_course("Docker", mode="auto").run
    argv = ["--resume", str(run.id), "--resume-from", "execute", "--force-scripts"]
    assert main(argv, config=config, state_manager=store) == 0
    assert store.load(run.id)[0].params["force_scripts"] is True
