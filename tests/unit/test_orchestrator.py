"""Unit tests for the orchestrator skeleton (task 4.1, Req 2.1 / 2.2 / 2.6).

In-memory only: no network, database, Redis or LLM.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest

from ddi_ai.config.loader import load_config
from ddi_ai.models.run import GenerationRun
from ddi_ai.orchestrator.agent import (
    PHASE_ORDER,
    OrchestratorAgent,
    OrchestratorError,
    PhaseContext,
    main,
    normalize_program_name,
)


@pytest.fixture(scope="module")
def config():
    return load_config("test", env={})


class FakeClock:
    """Deterministic, strictly increasing clock."""

    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


def _transitions(run: GenerationRun) -> list[str]:
    return [e.data["to_phase"] for e in run.logs if "to_phase" in e.data]


def _skipped(run: GenerationRun) -> list[str]:
    return [e.phase for e in run.logs if e.data.get("skipped")]


def test_auto_run_completes_with_phases_in_order(config, caplog):
    agent = OrchestratorAgent(config, clock=FakeClock())
    with caplog.at_level(logging.INFO, logger="ddi_ai.orchestrator"):
        result = agent.generate_course("  Hello   World ", mode="auto")
    run = result.run

    assert run.status == "completed" and result.succeeded
    assert run.program_name == "Hello World"
    assert run.phase == "deliver"
    assert _transitions(run) == ["understand", "spec", "execute", "deliver"]
    assert run.started_at is not None and run.finished_at is not None
    assert run.started_at <= run.finished_at
    GenerationRun.model_validate(run.model_dump())  # invariants hold

    # one console line per transition
    lines = [r.getMessage() for r in caplog.records]
    assert any(l.endswith("phase start -> understand") for l in lines)
    assert any(l.endswith("phase execute -> deliver") for l in lines)

    # outputs are placeholders only, and JSON-serializable
    for phase in ("understand", "spec", "execute", "deliver"):
        assert result.state[phase]["placeholder"] is True
    assert result.state["understand"]["topic_map"] == {}
    assert result.state["understand"]["program_slug"] == "hello-world"
    json.dumps(result.to_dict())


def test_unimplemented_phases_are_logged_as_skipped(config):
    run = OrchestratorAgent(config).generate_course("Docker", mode="auto").run
    assert _skipped(run) == ["scope_check", "voice_check", "verify"]
    assert all("not implemented yet" in e.message for e in run.logs if e.data.get("skipped"))


def test_plan_only_stops_after_spec(config):
    result = OrchestratorAgent(config).generate_course("Docker", mode="plan-only")
    run = result.run
    assert run.status == "completed"
    assert run.phase == "spec"
    assert _transitions(run) == ["understand", "spec"]
    assert "execute" not in result.state and "deliver" not in result.state
    assert _skipped(run) == ["scope_check", "voice_check", "execute", "verify", "deliver"]


def test_review_default_auto_approves(config):
    run = OrchestratorAgent(config).generate_course("Docker", mode="review").run
    assert run.status == "completed"
    assert any("auto-approved" in e.message for e in run.logs)


def test_review_rejected_pauses_at_spec(config):
    seen = {}

    def reject(run, state):
        seen["outline"] = state["spec"]["outline"]
        return False

    run = OrchestratorAgent(config, approval=reject).generate_course("Docker", mode="review").run
    assert run.status == "paused"
    assert run.phase == "spec"
    assert run.finished_at is None
    assert seen["outline"] == {"seasons": []}
    assert _transitions(run) == ["understand", "spec"]


def test_failing_handler_marks_run_failed(config):
    def boom(ctx: PhaseContext) -> None:
        raise RuntimeError("spec exploded")

    result = OrchestratorAgent(config, handlers={"spec": boom}).generate_course("Docker", mode="auto")
    run = result.run
    assert run.status == "failed"
    assert run.phase == "spec"
    assert run.error == "RuntimeError: spec exploded"
    assert run.finished_at is not None
    assert isinstance(result.exception, RuntimeError)
    assert "execute" not in result.state


def test_mode_defaults_to_config(config):
    run = OrchestratorAgent(config).generate_course("Docker").run
    assert run.mode == config.modes.default


@pytest.mark.parametrize("bad", ["", "   ", "x" * 201, "bad\x00name"])
def test_invalid_program_rejected(config, bad):
    with pytest.raises(OrchestratorError):
        OrchestratorAgent(config).generate_course(bad)


def test_normalize_program_name():
    assert normalize_program_name("\tKubernetes \n Basics ") == "Kubernetes Basics"


def test_enabled_phase_without_handler_rejected(config):
    with pytest.raises(OrchestratorError):
        OrchestratorAgent(config, enabled_phases=PHASE_ORDER)


def test_cli_hello_world_returns_zero(config, capsys):
    assert main(["--program", "Hello World", "--mode", "auto"], config=config) == 0
    assert "Hello World" in capsys.readouterr().out


def test_cli_json_output(config, capsys):
    assert main(["--program", "Hello World", "--json"], config=config) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["run"]["status"] == "completed"
    assert payload["run"]["program_name"] == "Hello World"


def test_cli_rejects_empty_program(config):
    assert main(["--program", "   "], config=config) == 2
