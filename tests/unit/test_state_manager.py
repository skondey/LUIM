"""Checkpointing and resume for the orchestrator (task 4.2, Req 1.4 / 2.9).

In-memory store only: no Redis, network, database or LLM.
"""

from __future__ import annotations

import re
from uuid import uuid4

import pytest

from ddi_ai.config.loader import load_config
from ddi_ai.models.run import GenerationRun
from ddi_ai.orchestrator.agent import (
    DEFAULT_ENABLED_PHASES,
    DEFAULT_HANDLERS,
    OrchestratorAgent,
    OrchestratorError,
    PhaseContext,
    SimulatedCrash,
    crash_handler,
    main,
)
from ddi_ai.orchestrator.state_manager import InMemoryStateManager, StateStoreError

ALL_DONE = ["understand", "spec", "execute", "deliver"]


@pytest.fixture(scope="module")
def config():
    return load_config("test", env={})


@pytest.fixture
def store():
    return InMemoryStateManager()


def _transitions(run: GenerationRun) -> list[str]:
    return [e.data["to_phase"] for e in run.logs if "to_phase" in e.data]


def _skipped(run: GenerationRun) -> list[str]:
    return [e.phase for e in run.logs if e.data.get("skipped")]


class Counting:
    """Wraps the default handler for a phase and counts calls."""

    def __init__(self, phase: str) -> None:
        self.inner = DEFAULT_HANDLERS[phase]
        self.calls = 0

    def __call__(self, ctx: PhaseContext) -> None:
        self.calls += 1
        self.inner(ctx)


# ------------------------------------------------------------ store basics


def test_save_load_round_trip(config, store):
    result = OrchestratorAgent(config, state_manager=store).generate_course("Docker", mode="auto")
    loaded = store.load(result.run.id)
    assert loaded is not None
    run, state = loaded

    assert run.to_dict() == result.run.to_dict()
    assert state == result.state
    assert run.status == "completed"
    assert run.checkpoint is not None
    assert run.checkpoint.run_id == run.id
    assert run.checkpoint.phase == "deliver"
    assert run.checkpoint.completed_task_ids == ALL_DONE
    assert store.list_run_ids() == [run.id]

    # loaded objects are copies, not aliases of the live run/state
    state["understand"]["program_slug"] = "changed"
    assert store.load(run.id)[1]["understand"]["program_slug"] == "docker"

    assert store.delete(run.id) is True
    assert store.load(run.id) is None
    assert store.delete(run.id) is False


def test_unknown_or_invalid_run_id(config, store):
    assert store.load(uuid4()) is None
    with pytest.raises(StateStoreError):
        store.load("not-a-uuid")
    agent = OrchestratorAgent(config, state_manager=store)
    with pytest.raises(OrchestratorError):
        agent.resume(uuid4())
    with pytest.raises(OrchestratorError):
        agent.resume("not-a-uuid")


def test_non_json_state_is_rejected(config, store):
    def bad(ctx: PhaseContext) -> None:
        ctx.state["spec"] = {"oops": object()}

    result = OrchestratorAgent(config, handlers={"spec": bad}, state_manager=store).generate_course(
        "Docker", mode="auto"
    )
    assert result.run.status == "failed"
    assert isinstance(result.exception, StateStoreError)
    # the last good checkpoint (after understand) is still loadable
    run, state = store.load(result.run.id)
    assert run.checkpoint.completed_task_ids == ["understand"]
    assert "spec" not in state


# --------------------------------------------------------- crash recovery


@pytest.mark.parametrize("crash_phase", DEFAULT_ENABLED_PHASES)
def test_resume_after_simulated_crash_completes(config, store, crash_phase):
    run_id = uuid4()
    crashing = OrchestratorAgent(config, handlers={crash_phase: crash_handler()}, state_manager=store)
    with pytest.raises(SimulatedCrash):
        crashing.generate_course("Docker", mode="auto", run_id=run_id)

    # what a killed process leaves: the checkpoint of the last completed phase
    saved, state = store.load(run_id)
    done_before = ALL_DONE[: ALL_DONE.index(crash_phase)]
    assert saved.status == "running"
    assert saved.checkpoint.completed_task_ids == done_before
    assert crash_phase not in state

    # a fresh agent (new process) with the same store picks it up
    result = OrchestratorAgent(config, state_manager=store).resume(run_id)
    run = result.run
    assert run.status == "completed" and run.error is None
    assert _transitions(run) == ALL_DONE
    assert any(e.message == f"run resumed from {crash_phase}" for e in run.logs)
    assert _skipped(run) == ["scope_check", "voice_check", "verify"]
    assert set(result.state) == set(ALL_DONE)
    GenerationRun.model_validate(run.model_dump())

    final, _ = store.load(run_id)
    assert final.status == "completed"
    assert final.checkpoint.completed_task_ids == ALL_DONE


def test_resume_from_earlier_phase_reruns_it(config, store):
    understand, spec = Counting("understand"), Counting("spec")
    agent = OrchestratorAgent(
        config, handlers={"understand": understand, "spec": spec}, state_manager=store
    )
    first = agent.generate_course("Docker", mode="auto")
    assert first.run.status == "completed"

    result = agent.resume(first.run.id, resume_from="spec")
    assert result.run.status == "completed"
    assert (understand.calls, spec.calls) == (1, 2)
    assert _transitions(result.run) == ALL_DONE + ["spec", "execute", "deliver"]
    assert any(e.message == "run resumed from spec" for e in result.run.logs)
    assert result.run.checkpoint.completed_task_ids == ALL_DONE
    assert set(result.state) == set(ALL_DONE)


def test_resume_from_drops_later_state(config, store):
    run_id = uuid4()
    with pytest.raises(SimulatedCrash):
        OrchestratorAgent(
            config, handlers={"deliver": crash_handler()}, state_manager=store
        ).generate_course("Docker", mode="auto", run_id=run_id)

    seen = {}

    def spy_spec(ctx: PhaseContext) -> None:
        seen["keys"] = sorted(ctx.state)
        DEFAULT_HANDLERS["spec"](ctx)

    OrchestratorAgent(config, handlers={"spec": spy_spec}, state_manager=store).resume(
        run_id, resume_from="spec"
    )
    assert seen["keys"] == ["understand"]


def test_resume_from_requires_earlier_phases(config, store):
    run_id = uuid4()
    with pytest.raises(SimulatedCrash):
        OrchestratorAgent(
            config, handlers={"spec": crash_handler()}, state_manager=store
        ).generate_course("Docker", mode="auto", run_id=run_id)
    agent = OrchestratorAgent(config, state_manager=store)
    with pytest.raises(OrchestratorError, match="spec"):
        agent.resume(run_id, resume_from="execute")
    with pytest.raises(OrchestratorError):
        agent.resume(run_id, resume_from="nope")  # type: ignore[arg-type]


def test_resume_of_completed_run_is_refused(config, store):
    agent = OrchestratorAgent(config, state_manager=store)
    run = agent.generate_course("Docker", mode="auto").run
    with pytest.raises(OrchestratorError, match="completed"):
        agent.resume(run.id)


def test_resume_failed_run(config, store):
    def boom(ctx: PhaseContext) -> None:
        raise RuntimeError("execute exploded")

    failed = OrchestratorAgent(config, handlers={"execute": boom}, state_manager=store).generate_course(
        "Docker", mode="auto"
    )
    saved, _ = store.load(failed.run.id)
    assert saved.status == "failed" and saved.finished_at is not None
    assert saved.checkpoint.completed_task_ids == ["understand", "spec"]

    result = OrchestratorAgent(config, state_manager=store).resume(failed.run.id)
    run = result.run
    assert run.status == "completed"
    assert run.error is None
    assert _transitions(run) == ["understand", "spec", "execute", "execute", "deliver"]
    resumed = [e for e in run.logs if e.message == "run resumed from execute"]
    assert resumed and resumed[0].data["previous_status"] == "failed"
    GenerationRun.model_validate(run.model_dump())


def test_paused_run_resumes_after_approval(config, store):
    paused = OrchestratorAgent(
        config, approval=lambda run, state: False, state_manager=store
    ).generate_course("Docker", mode="review")
    assert paused.run.status == "paused"
    saved, _ = store.load(paused.run.id)
    assert saved.status == "paused"
    assert saved.checkpoint.completed_task_ids == ["understand", "spec"]

    # rejected again: stays paused, nothing executed
    again = OrchestratorAgent(
        config, approval=lambda run, state: False, state_manager=store
    ).resume(paused.run.id)
    assert again.run.status == "paused"
    assert again.run.finished_at is None
    assert "execute" not in again.state

    spec = Counting("spec")
    result = OrchestratorAgent(
        config, handlers={"spec": spec}, approval=lambda run, state: True, state_manager=store
    ).resume(paused.run.id)
    assert result.run.status == "completed"
    assert spec.calls == 0  # the approved spec is not regenerated
    assert _transitions(result.run) == ALL_DONE
    assert any(e.message == "spec approved" for e in result.run.logs)


def test_plan_only_resume_does_not_execute(config, store):
    run_id = uuid4()
    agent = OrchestratorAgent(config, state_manager=store)
    first = agent.generate_course("Docker", mode="plan-only", run_id=run_id)
    assert first.run.status == "completed"
    result = agent.resume(run_id, resume_from="spec")
    assert result.run.status == "completed"
    assert "execute" not in result.state and "deliver" not in result.state


# ------------------------------------------------------------------- CLI


def test_cli_crash_then_resume(config, store, capsys):
    assert main(["--program", "Docker", "--mode", "auto", "--simulate-crash-at", "spec"],
                config=config, state_manager=store) == 4
    err = capsys.readouterr().err
    match = re.search(r"run id: ([0-9a-f-]{36})", err)
    assert match, err
    run_id = match.group(1)
    assert f"--resume {run_id}" in err

    assert main(["--resume", run_id], config=config, state_manager=store) == 0
    assert main(["--resume", run_id], config=config, state_manager=store) == 2  # completed
    assert main(["--resume", run_id, "--resume-from", "spec", "--json"],
                config=config, state_manager=store) == 0
    run, _ = store.load(run_id)
    assert run.status == "completed"


def test_cli_argument_errors(config):
    assert main([], config=config) == 2
    assert main(["--program", "Docker", "--resume", str(uuid4())], config=config) == 2
    assert main(["--program", "Docker", "--resume-from", "spec"], config=config) == 2
    assert main(["--resume", str(uuid4())], config=config) == 2  # unknown run in memory store
