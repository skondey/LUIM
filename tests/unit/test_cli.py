"""Tests for the ``ddi`` CLI (tasks 27.1 / 27.2). No database, Redis or LLM: the
orchestrator entry point is replaced by a recording fake."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

typer = pytest.importorskip("typer")
from typer.testing import CliRunner  # noqa: E402

from ddi_ai.cli import main as cli  # noqa: E402
from ddi_ai.config.loader import load_config  # noqa: E402
from ddi_ai.models.run import GenerationRun  # noqa: E402
from ddi_ai.orchestrator.agent import OrchestratorAgent  # noqa: E402
from ddi_ai.storage.files import LocalFileStorage  # noqa: E402

RUN_ID = UUID("12345678-1234-5678-1234-567812345678")
VOICE_ID = "0b6f3c1e-8a5d-4c2e-9f1a-2d3c4b5a6e7f"  # a UUID: passed through without a DB lookup
SPEC_STATE = {
    "spec": {
        "outline": {"seasons": [{"number": 1, "title": "Basics", "lessons": ["s01e01", "s01e02"]}]},
        "lesson_count": 2,
        "total_minutes": 30,
        "documents": ["courses/docker/spec/requirements.md"],
    }
}

runner = CliRunner()


class FakeOrchestrator:
    """Mimics agent.main: reports progress and, in review mode, asks for approval."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], *, approval: Any = None, progress: Any = None) -> int:
        self.calls.append(list(argv))
        mode = argv[argv.index("--mode") + 1] if "--mode" in argv else "review"
        run = GenerationRun(id=RUN_ID, program_name="Docker", mode=mode, phase="spec")
        progress(run, "understand", "started")
        progress(run, "understand", "completed")
        if mode == "review" and not approval(run, SPEC_STATE):
            return 3  # agent.main: paused awaiting approval
        return 0


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeOrchestrator:
    orchestrator = FakeOrchestrator()
    monkeypatch.setattr(cli, "_orchestrator_main", orchestrator)
    return orchestrator


def _opt(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1]


def test_make_plan_mode_calls_orchestrator_with_plan_only(fake: FakeOrchestrator) -> None:
    result = runner.invoke(cli.app, ["make", "Docker", "--mode", "plan", "--hours", "2", "--cost-cap", "5"])
    assert result.exit_code == 0, result.output
    argv = fake.calls[0]
    assert _opt(argv, "--program") == "Docker"
    assert _opt(argv, "--mode") == "plan-only"
    assert _opt(argv, "--hours") == "2.0"
    assert _opt(argv, "--cost-cap") == "5.0"


def test_make_defaults_to_auto_and_generate_alias(fake: FakeOrchestrator) -> None:
    assert runner.invoke(cli.app, ["make", "Docker"]).exit_code == 0
    assert runner.invoke(cli.app, ["generate", "--program", "Git", "--voice-profile", VOICE_ID]).exit_code == 0
    assert _opt(fake.calls[0], "--mode") == "auto"
    assert _opt(fake.calls[1], "--program") == "Git"
    assert _opt(fake.calls[1], "--voice-profile") == VOICE_ID


def test_review_mode_abort_on_n_exits_3(fake: FakeOrchestrator) -> None:
    result = runner.invoke(cli.app, ["make", "Docker", "--mode", "review"], input="n\n")
    assert result.exit_code == cli.EXIT_ABORTED, result.output
    assert "Basics" in result.output
    assert "courses/docker/spec/requirements.md" in result.output
    assert f"ddi resume {RUN_ID}" in result.output


def test_review_mode_yes_approves_without_prompt(fake: FakeOrchestrator) -> None:
    result = runner.invoke(cli.app, ["make", "Docker", "--mode", "review", "--yes"])
    assert result.exit_code == 0, result.output
    assert "approved (--yes)" in result.output


def test_review_mode_approve_on_y(fake: FakeOrchestrator) -> None:
    assert runner.invoke(cli.app, ["make", "Docker", "--mode", "review"], input="y\n").exit_code == 0


def test_invalid_mode_is_usage_error(fake: FakeOrchestrator) -> None:
    assert runner.invoke(cli.app, ["make", "Docker", "--mode", "fast"]).exit_code == 2
    assert fake.calls == []


def test_resume_passes_run_id_and_phase(fake: FakeOrchestrator) -> None:
    result = runner.invoke(cli.app, ["resume", str(RUN_ID), "--from", "execute", "--state", "memory", "--yes"])
    assert result.exit_code == 0, result.output
    argv = fake.calls[0]
    assert _opt(argv, "--resume") == str(RUN_ID)
    assert _opt(argv, "--resume-from") == "execute"
    assert _opt(argv, "--state") == "memory"


def test_resume_passes_voice_profile(fake: FakeOrchestrator) -> None:
    args = ["resume", str(RUN_ID), "--from", "execute", "--yes"]
    assert runner.invoke(cli.app, [*args, "--voice-profile", VOICE_ID]).exit_code == 0
    assert runner.invoke(cli.app, [*args, "--voice-profile", "stock"]).exit_code == 0
    assert runner.invoke(cli.app, args).exit_code == 0
    assert _opt(fake.calls[0], "--voice-profile") == VOICE_ID
    assert _opt(fake.calls[1], "--voice-profile") == "stock"
    assert "--voice-profile" not in fake.calls[2]


def test_resume_passes_cost_cap(fake: FakeOrchestrator) -> None:
    args = ["resume", str(RUN_ID), "--yes"]
    assert runner.invoke(cli.app, [*args, "--cost-cap", "25"]).exit_code == 0
    assert runner.invoke(cli.app, args).exit_code == 0
    assert float(_opt(fake.calls[0], "--cost-cap")) == 25.0
    assert "--cost-cap" not in fake.calls[1]


def test_resume_passes_force_scripts(fake: FakeOrchestrator) -> None:
    args = ["resume", str(RUN_ID), "--from", "execute", "--yes"]
    assert runner.invoke(cli.app, [*args, "--force-scripts"]).exit_code == 0
    assert runner.invoke(cli.app, args).exit_code == 0
    assert "--force-scripts" in fake.calls[0]
    assert "--force-scripts" not in fake.calls[1]


def test_build_resume_argv_force_scripts() -> None:
    assert cli.build_resume_argv("r", from_phase="execute", force_scripts=True) == [
        "--resume", "r", "--resume-from", "execute", "--force-scripts",
    ]
    assert "--force-scripts" not in cli.build_resume_argv("r")


def test_list_voices_shows_id_status_and_verified_at(monkeypatch: pytest.MonkeyPatch) -> None:
    from ddi_ai.models.voice import VoiceProfile
    from tests.unit.voice_helpers import make_consent

    pid = UUID("0b6f3c1e-8a5d-4c2e-9f1a-2d3c4b5a6e7f")
    consent = make_consent(voice_profile_id=pid)
    profile = VoiceProfile(id=pid, owner_id="user-1", name="Jane", provider="other", status="active", consent=consent)

    async def voices() -> list[Any]:
        return [profile]

    monkeypatch.setattr(cli, "_fetch_voices", voices)
    result = runner.invoke(cli.app, ["list", "voices"])
    assert result.exit_code == 0, result.output
    assert str(pid) in result.output and "active" in result.output
    assert cli._verified_at(profile) == consent.verification.verified_at.isoformat(timespec="seconds")
    assert cli._verified_at(profile.model_copy(update={"consent": None})) == "-"


def test_lessons_filter_passed_by_make_and_resume(fake: FakeOrchestrator) -> None:
    assert runner.invoke(cli.app, ["make", "Docker", "--lessons", "s01e01,s01e02"]).exit_code == 0
    assert runner.invoke(cli.app, ["resume", str(RUN_ID), "--lessons", "s01e03", "--yes"]).exit_code == 0
    assert _opt(fake.calls[0], "--lessons") == "s01e01,s01e02"
    assert _opt(fake.calls[1], "--lessons") == "s01e03"
    assert runner.invoke(cli.app, ["make", "Docker"]).exit_code == 0
    assert "--lessons" not in fake.calls[2]


def test_parse_lesson_ids() -> None:
    from ddi_ai.orchestrator.agent import parse_lesson_ids

    assert parse_lesson_ids(" s01e01, s01e02,,s01e01 ") == ["s01e01", "s01e02"]
    assert parse_lesson_ids("") is None and parse_lesson_ids(None) is None


def test_resume_rejects_invalid_run_id(fake: FakeOrchestrator) -> None:
    assert runner.invoke(cli.app, ["resume", "not-a-uuid"]).exit_code == 2
    assert fake.calls == []


@pytest.mark.parametrize(("rc", "code"), [(0, 0), (1, 1), (2, 2), (3, 3), (4, 1), (130, 3)])
def test_exit_code_mapping(rc: int, code: int) -> None:
    assert cli.exit_code_for(rc) == code


def test_list_courses_reads_storage(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = LocalFileStorage(tmp_path)
    course = {"slug": "docker", "title": "Docker", "status": "draft",
              "seasons": [{"lessons": [{}, {}]}, {"lessons": [{}]}]}
    storage.save("courses/docker/spec/course.json", json.dumps(course).encode())
    storage.save("courses/docker/spec/tasks.md", b"- [ ] x")
    monkeypatch.setattr(cli, "_get_storage", lambda: storage)
    result = runner.invoke(cli.app, ["list", "courses"])
    assert result.exit_code == 0, result.output
    assert "docker" in result.output
    assert "draft" in result.output


def test_list_courses_empty(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_get_storage", lambda: LocalFileStorage(tmp_path))
    result = runner.invoke(cli.app, ["list", "courses"])
    assert result.exit_code == 0
    assert "no courses found" in result.output


def test_list_voices_db_unreachable_is_graceful(monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom() -> list[Any]:
        raise OSError("connection refused postgresql://user:secret@host/db")

    monkeypatch.setattr(cli, "_fetch_voices", boom)
    result = runner.invoke(cli.app, ["list", "voices"])
    assert result.exit_code == 1
    assert "database unreachable (OSError)" in result.output
    assert "secret" not in result.output


# -- ddi voice-apply: run selection from the store and the resume argv it builds


class FakeRunStore:
    """The StateManager surface voice-apply uses: list_run_ids / load / close."""

    def __init__(self, entries: list[tuple[GenerationRun, dict[str, Any]]]) -> None:
        self.entries = {str(run.id): (run, state) for run, state in entries}

    def list_run_ids(self) -> list[UUID]:
        return sorted(UUID(k) for k in self.entries)

    def load(self, run_id: Any) -> Any:
        return self.entries.get(str(run_id))

    def close(self) -> None:
        pass


def _stored_run(
    n: int, program: str, *, day: int, completed: tuple[str, ...] = ("understand", "spec"),
    slug: str | None = None, placeholder: bool = False, **state: Any,
) -> tuple[GenerationRun, dict[str, Any]]:
    from ddi_ai.models.run import Checkpoint

    rid = UUID(int=n)
    at = datetime(2025, 1, day, tzinfo=timezone.utc)
    run = GenerationRun(
        id=rid, program_name=program, status="completed", phase="deliver", started_at=at,
        finished_at=at, created_at=at, updated_at=at, cost_usd=Decimal("0.25"),
        checkpoint=Checkpoint(run_id=rid, phase="deliver", completed_task_ids=list(completed)),
    )
    spec: dict[str, Any] = {"placeholder": placeholder}
    if slug:
        spec["course_slug"] = slug
    return run, {"spec": spec, **state}


DOCKER_STATE = {
    "execute": {
        "narration": {"skipped": False, "lessons": {"s01e01": {}, "s01e02": {}}, "failed": {"s01e03": "x"}},
        "stages": {"videos": {"status": "ok", "items": {"s01e01": {"rendered": True}, "s01e02": {"rendered": True},
                                                        "s01e03": {"rendered": False}}}},
    },
    "verify": {"publish_allowed": False},
}


@pytest.fixture
def stored_runs() -> dict[str, tuple[GenerationRun, dict[str, Any]]]:
    return {
        "docker_old": _stored_run(1, "Docker", day=1, slug="docker"),
        "docker_new": _stored_run(2, "Docker", day=3, slug="docker", **DOCKER_STATE),
        "docker_no_spec": _stored_run(3, "Docker", day=5, completed=("understand",)),
        "devops": _stored_run(4, "DevOps Fundamentals", day=2, slug="devops"),
        "devops_placeholder": _stored_run(5, "devops", day=6, placeholder=True),
    }


def test_select_course_run_picks_latest_with_completed_spec(stored_runs: dict[str, Any]) -> None:
    loaded = list(stored_runs.values())
    assert cli.select_course_run(loaded, "docker") is stored_runs["docker_new"][0]
    assert cli.select_course_run(loaded, "Docker") is stored_runs["docker_new"][0]
    # matched by spec.course_slug (program name slugifies to devops-fundamentals)
    assert cli.select_course_run(loaded, "devops") is stored_runs["devops"][0]
    assert cli.select_course_run(loaded, "DevOps Fundamentals") is stored_runs["devops"][0]
    assert cli.select_course_run(loaded, "kubernetes") is None


def test_course_run_summary(stored_runs: dict[str, Any]) -> None:
    summary = cli.course_run_summary(*stored_runs["docker_new"])
    assert (summary["narration_done"], summary["narration_total"], summary["videos_rendered"]) == (2, 3, 2)
    assert summary["publish_allowed"] is False and summary["cost_usd"] == Decimal("0.25")
    empty = cli.course_run_summary(*stored_runs["docker_old"])
    assert (empty["narration_done"], empty["videos_rendered"], empty["publish_allowed"]) == (0, 0, None)


def test_voice_apply_resumes_each_course_from_execute(
    fake: FakeOrchestrator, stored_runs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    store = FakeRunStore(list(stored_runs.values()))
    monkeypatch.setattr(cli, "_open_store", lambda state, profile: store)

    async def voices(include_all: bool = False) -> list[Any]:
        return [SimpleNamespace(id=UUID(VOICE_ID), name="Authos Voice01", status="active", version=1)]

    monkeypatch.setattr(cli, "_fetch_voices", voices)
    result = runner.invoke(cli.app, [
        "voice-apply", "--voice", "authos voice01", "--course", "docker", "--course", "devops",
        "--course", "Docker", "--lessons", "s01e01", "--cost-cap", "3", "--yes",
    ])
    assert result.exit_code == 0, result.output
    assert f"using voice profile 'Authos Voice01' ({VOICE_ID})" in result.output
    docker_id, devops_id = str(stored_runs["docker_new"][0].id), str(stored_runs["devops"][0].id)
    tail = ["--resume-from", "execute", "--cost-cap", "3.0", "--lessons", "s01e01", "--voice-profile", VOICE_ID]
    assert fake.calls == [["--resume", docker_id, *tail], ["--resume", devops_id, *tail]]  # deduped, in order

    fake.calls.clear()
    forced = runner.invoke(cli.app, [
        "voice-apply", "--voice", VOICE_ID, "--course", "docker", "--force-scripts", "--yes",
    ])
    assert forced.exit_code == 0, forced.output
    assert fake.calls == [["--resume", docker_id, "--resume-from", "execute", "--voice-profile", VOICE_ID,
                           "--force-scripts"]]


def test_voice_apply_without_eligible_run_runs_nothing(
    fake: FakeOrchestrator, stored_runs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FakeRunStore(list(stored_runs.values()))
    monkeypatch.setattr(cli, "_open_store", lambda state, profile: store)
    result = runner.invoke(cli.app, ["voice-apply", "--voice", VOICE_ID, "--course", "docker", "--course", "k8s"])
    assert result.exit_code == cli.EXIT_FAILURE
    assert "k8s" in result.output
    assert fake.calls == []


# -- orchestrator hooks used by the CLI (agent.py: progress callback, VERIFY gate)


@pytest.fixture(scope="module")
def config():
    return load_config("test", env={})


def test_agent_progress_callback_and_verify_gate(config: Any) -> None:
    events: list[tuple[str, str]] = []
    gates: list[str] = []

    def approval(run: GenerationRun, state: Any) -> bool:
        gates.append(run.phase)
        return run.phase == "spec"  # approve SPEC, reject VERIFY

    agent = OrchestratorAgent(
        config,
        handlers={"verify": lambda ctx: None},
        enabled_phases=("understand", "spec", "execute", "verify", "deliver"),
        approval=approval,
        progress=lambda run, phase, event: events.append((phase, event)),
    )
    result = agent.generate_course("Docker", mode="review")
    assert gates == ["spec", "verify"]
    assert result.run.status == "paused"
    assert result.run.phase == "verify"
    assert ("spec", "completed") in events and ("scope_check", "skipped") in events
    assert ("deliver", "started") not in events
