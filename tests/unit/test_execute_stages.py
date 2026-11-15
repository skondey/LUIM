"""EXECUTE stages, VERIFY and DELIVER wiring (task 24.4 integration)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from ddi_ai.agents.qa_critic import QACritic, report_keys
from ddi_ai.config.loader import load_config
from ddi_ai.config.schema import EXECUTE_STAGES
from ddi_ai.models.course import Capstone, Course, LearningOutcome, Lesson, Project, Quiz, Season
from ddi_ai.llm.errors import LLMAccountError
from ddi_ai.models.run import GenerationRun
from ddi_ai.orchestrator.agent import DEFAULT_ENABLED_PHASES, OrchestratorAgent, PhaseContext, enabled_phases_for
from ddi_ai.orchestrator.state_manager import InMemoryStateManager
from ddi_ai.orchestrator.phases import DeliverHandler, VerifyHandler
from ddi_ai.orchestrator.stages import (
    LABS_OFF_REASON,
    LessonStageRunner,
    StagePhaseError,
    demos_stage,
    practice_exam_stage,
    run_items,
    run_stage_names,
    videos_stage,
)
from ddi_ai.storage.files import LocalFileStorage
from tests.unit.test_assessment_designer import FakeLLM

KEYS_ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef", "OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}


async def _no_sleep_async(_delay: float) -> None:
    return None


SLUG = "docker-fundamentals"
T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
LESSONS = ("s01e01", "s01e02")


def make_course(content_seasons: int = 7) -> Course:
    def season(n: int) -> Season:
        return Season(
            number=n,
            title=f"Season {n}",
            lessons=[
                Lesson(id=Lesson.make_id(n, i), title=f"Lesson {n}.{i}", duration_minutes=10,
                       learning_outcome_ids=["lo-01"])
                for i in range(1, 5)
            ],
            quiz=Quiz(title=f"Quiz {n}"),
            project=Project(title=f"Project {n}", brief="Build something."),
        )

    return Course(
        slug=SLUG,
        title="Docker Fundamentals",
        program_name="Docker",
        learning_outcomes=[LearningOutcome(id="lo-01", description="Run a container")],
        seasons=[season(n) for n in range(1, content_seasons + 1)],
        capstone=Capstone(season_number=content_seasons + 1, title="Capstone", brief="Ship an app."),
        created_at=T0,
        updated_at=T0,
    )


@pytest.fixture
def storage(tmp_path) -> LocalFileStorage:
    s = LocalFileStorage(tmp_path / "storage")
    s.save(f"courses/{SLUG}/spec/course.json", make_course().model_dump_json().encode())
    for lid in LESSONS:
        s.save(f"courses/{SLUG}/scripts/{lid}.json", json.dumps({"lesson_id": lid, "sections": []}).encode())
    return s


def make_ctx(**overrides) -> PhaseContext:
    config = load_config("test", env={}, overrides=overrides or None)
    run = GenerationRun(program_name="Docker", phase="execute")
    scripts = {lid: {"json": f"courses/{SLUG}/scripts/{lid}.json"} for lid in LESSONS}
    state = {
        "spec": {"placeholder": False, "course_slug": SLUG},
        "execute": {"placeholder": False, "course_slug": SLUG, "scripts": scripts},
    }
    return PhaseContext(run=run, state=state, config=config)


def recorder(calls: list[str], name: str):
    def factory(ctx):
        def stage(s):
            calls.append(name)
            return {"items": {lid: {"ok": True} for lid in s.lesson_ids}, "failed": {}}

        return stage

    return factory


# ------------------------------------------------------------------ stages


def test_stages_run_in_fixed_order(storage):
    calls: list[str] = []
    factories = {n: recorder(calls, n) for n in EXECUTE_STAGES}
    ctx = make_ctx()
    ctx.run.params["certification"] = {"enabled": True}  # practice_exam runs only for certification runs
    LessonStageRunner(factories, storage_factory=lambda: storage, stages=list(reversed(EXECUTE_STAGES)))(ctx)
    assert calls == list(EXECUTE_STAGES)
    stages = ctx.state["execute"]["stages"]
    assert all(stages[n]["status"] == "ok" for n in EXECUTE_STAGES)
    assert set(stages["videos"]["items"]) == set(LESSONS)


def test_config_selects_stages(storage):
    calls: list[str] = []
    ctx = make_ctx(execute={"stages": ["widgets", "thumbnails"]})
    LessonStageRunner({n: recorder(calls, n) for n in EXECUTE_STAGES}, storage_factory=lambda: storage)(ctx)
    assert calls == ["thumbnails", "widgets"]


def test_missing_docker_and_ffmpeg_skip_with_reason(storage):
    ctx = make_ctx()
    factories = {
        "demos": demos_stage(ctx.config, docker_check=lambda: False),
        "videos": videos_stage(ctx.config, ffmpeg_check=lambda c: "ffmpeg not found"),
    }
    LessonStageRunner(factories, storage_factory=lambda: storage, stages=["demos", "videos"])(ctx)
    stages = ctx.state["execute"]["stages"]
    assert stages["demos"]["status"] == "skipped" and "Docker" in stages["demos"]["reason"]
    assert stages["videos"]["status"] == "skipped" and "ffmpeg" in stages["videos"]["reason"]


def test_demos_stage_passes_llm_and_records_setup_cost(storage, monkeypatch):
    from decimal import Decimal

    import ddi_ai.agents.demo_engineer as demo_engineer
    import ddi_ai.orchestrator.stages as stages_mod

    llm = object()
    purposes: list[str] = []
    built: list[str] = []

    def fake_llm(config, ctx, purpose):
        purposes.append(purpose)
        return llm

    class FakeEngineer:
        def __init__(self, storage, *, sandbox_config=None, llm=None, product_name=None):
            self.llm = llm

        async def build(self, slug, lesson_id):
            assert self.llm is llm  # the setup planner gets the stage's LLM client
            built.append(lesson_id)
            return SimpleNamespace(review_required=False, llm_cost_usd=Decimal("0.25"))

    monkeypatch.setattr(stages_mod, "_llm", fake_llm)
    monkeypatch.setattr(demo_engineer, "DemoEngineer", FakeEngineer)
    ctx = make_ctx()
    LessonStageRunner(
        {"demos": demos_stage(ctx.config, docker_check=lambda: True)},
        storage_factory=lambda: storage, stages=["demos"],
    )(ctx)
    result = ctx.state["execute"]["stages"]["demos"]
    assert result["status"] == "ok" and set(result["items"]) == set(LESSONS) == set(built)
    assert purposes == ["demo setup"]
    assert ctx.run.cost_usd == Decimal("0.25") * len(LESSONS)


def _flaky(ctx):
    def stage(s):
        def one(lid):
            if lid == "s01e02":
                raise ValueError("render broke")
            return {"rendered": True}

        return run_items(s.lesson_ids, one)

    return stage


def _crash(ctx):
    def stage(s):
        raise RuntimeError("boom")

    return stage


def test_per_lesson_failure_recorded_not_fatal(storage):
    calls: list[str] = []
    ctx = make_ctx()
    runner = LessonStageRunner(
        {"sandboxes": _crash, "videos": _flaky, "widgets": recorder(calls, "widgets")},
        storage_factory=lambda: storage,
    )
    runner(ctx)
    stages = ctx.state["execute"]["stages"]
    assert stages["sandboxes"]["status"] == "error" and "boom" in stages["sandboxes"]["error"]
    assert stages["videos"]["status"] == "failed"
    assert set(stages["videos"]["failed"]) == {"s01e02"}
    assert set(stages["videos"]["items"]) == {"s01e01"}
    assert calls == ["widgets"]  # later stages still ran
    json.dumps(ctx.state)  # state stays checkpointable


def test_fail_on_stage_error_raises(storage):
    ctx = make_ctx(execute={"fail_on_stage_error": True})
    with pytest.raises(StagePhaseError, match="videos"):
        LessonStageRunner({"videos": _flaky}, storage_factory=lambda: storage, stages=["videos"])(ctx)
    assert ctx.state["execute"]["stages"]["videos"]["status"] == "failed"


NO_CREDIT = "Anthropic API credit balance is too low; add credits at https://console.anthropic.com/settings/billing"


def _no_credit_item(ctx):
    """A stage whose per-lesson LLM call hits an exhausted account (inside run_items)."""

    def stage(s):
        def one(lid):
            raise LLMAccountError(NO_CREDIT, kind="billing", provider="anthropic")

        return run_items(s.lesson_ids, one)

    return stage


def _no_credit_stage(ctx):
    def stage(s):
        raise LLMAccountError(NO_CREDIT, kind="billing", provider="anthropic")

    return stage


@pytest.mark.parametrize("factory", [_no_credit_item, _no_credit_stage])
def test_account_error_fails_phase_even_without_fail_on_stage_error(storage, factory):
    calls: list[str] = []
    ctx = make_ctx()
    assert ctx.config.execute.fail_on_stage_error is False
    runner = LessonStageRunner(
        {"videos": factory, "widgets": recorder(calls, "widgets")}, storage_factory=lambda: storage
    )
    with pytest.raises(LLMAccountError, match="credit balance is too low"):
        runner(ctx)
    assert "videos" not in ctx.state["execute"].get("stages", {})  # not recorded as a stage error
    assert calls == []  # later stages did not run


def test_account_error_fails_run_with_message_and_is_resumable(storage):
    store = InMemoryStateManager()

    def execute(ctx):
        ctx.state["execute"] = {
            "placeholder": False, "course_slug": SLUG,
            "scripts": {lid: {"json": f"courses/{SLUG}/scripts/{lid}.json"} for lid in LESSONS},
        }
        LessonStageRunner({"assessments": _no_credit_item}, storage_factory=lambda: storage)(ctx)

    config = load_config("test", env={})
    failed = OrchestratorAgent(config, handlers={"execute": execute}, state_manager=store).generate_course(
        "Docker", mode="auto"
    )
    run = failed.run
    assert run.status == "failed" and run.phase == "execute"
    assert run.error == f"LLMAccountError: {NO_CREDIT}"
    assert isinstance(failed.exception, LLMAccountError)

    # After topping up, `ddi resume` continues from the failed phase.
    resumed = OrchestratorAgent(config, state_manager=store).resume(run.id)
    assert resumed.run.status == "completed" and resumed.run.error is None


def test_wrapped_account_error_is_surfaced_on_the_run():
    def spec(ctx):
        try:
            raise LLMAccountError("OpenAI API key was rejected", kind="auth", provider="openai")
        except LLMAccountError as exc:
            raise RuntimeError("curriculum design failed") from exc

    run = OrchestratorAgent(load_config("test", env={}), handlers={"spec": spec}).generate_course(
        "Docker", mode="auto"
    ).run
    assert run.status == "failed" and run.error == "LLMAccountError: OpenAI API key was rejected"


def test_placeholder_execute_skips_stages(storage):
    calls: list[str] = []
    ctx = make_ctx()
    ctx.state["execute"] = {"placeholder": True}
    LessonStageRunner({"videos": recorder(calls, "videos")}, storage_factory=lambda: storage)(ctx)
    assert calls == [] and "stages" not in ctx.state["execute"]


# ------------------------------------------------------------ VERIFY / DELIVER


def test_verify_writes_report(storage):
    ctx = make_ctx()
    VerifyHandler(lambda c, st: QACritic(st), storage_factory=lambda: storage)(ctx)
    verify = ctx.state["verify"]
    assert storage.exists(report_keys(SLUG)[0]) and storage.exists(report_keys(SLUG)[1])
    assert verify["publish_allowed"] is False  # no narration / videos / assessments yet
    assert verify["gates"]["coverage"] is False
    saved = json.loads(storage.read_bytes(report_keys(SLUG)[0]))
    assert saved["publish_allowed"] is False


class FakePublisher:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []

    async def publish(self, slug, *, force_draft=False):
        self.calls.append((slug, force_draft))
        return SimpleNamespace(draft=force_draft, version="v1", upload=SimpleNamespace(landing_url="/l"),
                               summary_key="k", notified=True, warnings=[])


def _report(storage, allowed: bool) -> None:
    storage.save(report_keys(SLUG)[0], json.dumps({"publish_allowed": allowed}).encode())


def test_deliver_refuses_when_not_allowed(storage):
    _report(storage, False)
    pub = FakePublisher()
    ctx = make_ctx()
    DeliverHandler(lambda c, st: pub, storage_factory=lambda: storage)(ctx)
    assert pub.calls == []
    assert ctx.state["deliver"]["refused"] is True and ctx.state["deliver"]["published"] is False


def test_deliver_refuses_without_report(storage):
    pub = FakePublisher()
    ctx = make_ctx()
    DeliverHandler(lambda c, st: pub, storage_factory=lambda: storage)(ctx)
    assert pub.calls == [] and ctx.state["deliver"]["refused"] is True


def test_deliver_auto_draft_and_publish(storage):
    _report(storage, False)
    pub = FakePublisher()
    ctx = make_ctx(publish={"auto_draft": True})
    DeliverHandler(lambda c, st: pub, storage_factory=lambda: storage)(ctx)
    assert pub.calls == [(SLUG, True)] and ctx.state["deliver"]["draft"] is True

    _report(storage, True)
    pub2 = FakePublisher()
    ctx2 = make_ctx()
    DeliverHandler(lambda c, st: pub2, storage_factory=lambda: storage)(ctx2)
    assert pub2.calls == [(SLUG, False)] and ctx2.state["deliver"]["published"] is True


def test_verify_enabled_only_with_a_handler():
    assert "verify" not in enabled_phases_for({p: None for p in DEFAULT_ENABLED_PHASES})
    phases = enabled_phases_for({"verify": None})
    assert phases.index("execute") < phases.index("verify") < phases.index("deliver")


# ------------------------------------------------------- partial runs (--lessons)


def test_run_lesson_filter_limits_stages(storage):
    calls: list[str] = []
    ctx = make_ctx()
    ctx.run.params["lesson_ids"] = ["s01e02"]
    LessonStageRunner({"videos": recorder(calls, "videos")}, storage_factory=lambda: storage, stages=["videos"])(ctx)
    assert set(ctx.state["execute"]["stages"]["videos"]["items"]) == {"s01e02"}


def test_partial_qa_checks_selected_lessons_and_never_publishes(storage):
    ctx = make_ctx()
    ctx.run.params["lesson_ids"] = ["s01e01"]
    VerifyHandler(lambda c, st: QACritic(st), storage_factory=lambda: storage)(ctx)
    verify = ctx.state["verify"]
    total = len(make_course().lessons)
    assert verify["publish_allowed"] is False
    assert verify["partial_run"] == f"partial run: 1 of {total} lessons"
    saved = json.loads(storage.read_bytes(report_keys(SLUG)[0]))
    assert saved["publish_allowed"] is False and saved["partial_run"] == verify["partial_run"]
    assert any("partial run: 1 of" in r for r in saved["blocking_reasons"])
    assert "partial run: 1 of" in storage.read_bytes(report_keys(SLUG)[1]).decode()
    coverage = next(g for g in saved["gates"] if g["gate"] == "coverage")
    lesson_items = {f["item"] for f in coverage["findings"] if f["item"].startswith("s0") and "e" in f["item"]}
    assert lesson_items == {"s01e01"}  # other lessons' missing media are not reported


def test_partial_run_blocks_publish_even_if_critic_allows(storage):
    from ddi_ai.agents.qa_critic import QAReport

    class AllowingCritic:
        async def run(self, slug):
            return QAReport(slug=slug, publish_allowed=True)

    ctx = make_ctx()
    ctx.run.params["lesson_ids"] = ["s01e01", "s01e02"]
    VerifyHandler(lambda c, st: AllowingCritic(), storage_factory=lambda: storage)(ctx)
    assert ctx.state["verify"]["publish_allowed"] is False
    assert ctx.state["verify"]["partial_run"].startswith("partial run: 2 of")
    pub = FakePublisher()
    DeliverHandler(lambda c, st: pub, storage_factory=lambda: storage)(ctx)
    assert pub.calls == [] and ctx.state["deliver"]["refused"] is True


# ------------------------------------------------------------ run options


def test_run_stage_names_follow_the_run_params():
    base = [n for n in EXECUTE_STAGES if n != "practice_exam"]
    assert run_stage_names(EXECUTE_STAGES, {}) == base  # no certification: practice_exam is not run
    assert run_stage_names(EXECUTE_STAGES, {"certification": {"enabled": True}}) == list(EXECUTE_STAGES)
    assert run_stage_names(EXECUTE_STAGES, {"certification": {"enabled": True}, "labs": False}) == [
        "videos", "thumbnails", "assessments", "practice_exam", "widgets",
    ]
    # practice_exam is added after assessments even when the configured list leaves it out.
    assert run_stage_names(["widgets"], {"certification": {"enabled": True}}) == ["practice_exam", "widgets"]


def test_labs_off_skips_lab_stages_for_this_run_only(storage):
    calls: list[str] = []
    ctx = make_ctx()
    ctx.run.params["labs"] = False
    LessonStageRunner({n: recorder(calls, n) for n in EXECUTE_STAGES}, storage_factory=lambda: storage)(ctx)
    assert calls == ["videos", "thumbnails", "assessments", "widgets"]
    stages = ctx.state["execute"]["stages"]
    assert stages["sandboxes"] == {"status": "skipped", "reason": LABS_OFF_REASON}
    assert stages["demos"] == {"status": "skipped", "reason": LABS_OFF_REASON}
    assert "sandboxes" in ctx.config.execute.stages  # the global config is untouched

    calls.clear()
    other = make_ctx()  # another run with labs left on
    LessonStageRunner({n: recorder(calls, n) for n in EXECUTE_STAGES}, storage_factory=lambda: storage)(other)
    assert calls[:2] == ["sandboxes", "demos"]


def test_children_animation_is_recorded_and_reaches_the_videos_stage(storage, monkeypatch):
    import ddi_ai.agents.video_producer as video_producer

    produced: list[str] = []
    animations: list[str | None] = []

    class FakeProducer:
        def __init__(self, storage, video_config, *, kit=None, branding=None):
            pass

        def produce(self, slug, lesson_id, *, force=False, animation=None):
            produced.append(lesson_id)
            animations.append(animation)
            return SimpleNamespace(reused=False, warnings=[])

    monkeypatch.setattr(video_producer, "VideoProducer", FakeProducer)
    ctx = make_ctx()
    ctx.run.params["children_animation"] = True
    LessonStageRunner({"videos": videos_stage(ctx.config, ffmpeg_check=lambda c: None)},
                      storage_factory=lambda: storage, stages=["videos"])(ctx)
    assert ctx.state["execute"]["animation"] == "children"
    result = ctx.state["execute"]["stages"]["videos"]
    assert result["status"] == "ok" and result["animation"] == "children"
    assert animations == ["children"] * len(LESSONS)  # the animation reaches each lesson's produce call
    assert produced == list(LESSONS)


def test_no_animation_style_without_children_animation(storage, monkeypatch):
    import ddi_ai.agents.video_producer as video_producer

    class FakeProducer:
        def __init__(self, storage, video_config, *, kit=None):
            pass

        def produce(self, slug, lesson_id, *, force=False):
            return SimpleNamespace(reused=True, warnings=[])

    monkeypatch.setattr(video_producer, "VideoProducer", FakeProducer)
    ctx = make_ctx()
    LessonStageRunner({"videos": videos_stage(ctx.config, ffmpeg_check=lambda c: None)},
                      storage_factory=lambda: storage, stages=["videos"])(ctx)
    assert "animation" not in ctx.state["execute"]
    assert "animation" not in ctx.state["execute"]["stages"]["videos"]


# ------------------------------------------------------- practice exam stage


def bank_reply(kwargs) -> str:
    """Twelve single-choice questions, all on the course's only learning outcome (lo-01)."""
    questions = [
        {
            "type": "multiple_choice", "stem": f"Which statement about containers is correct (item {n})?",
            "options": ["Containers share the host kernel", "They are full virtual machines", "They need a GPU"],
            "correct": ["Containers share the host kernel"], "explanation": "Containers share the kernel.",
            "learning_outcome_id": "lo-01",
        }
        for n in range(12)
    ]
    return json.dumps({"questions": questions})


def test_practice_exam_stage_writes_banks_and_one_timed_exam(storage, monkeypatch):
    import ddi_ai.orchestrator.stages as stages_mod
    from ddi_ai.assessment.models import PracticeExam
    from ddi_ai.llm import LLMClient

    fake = FakeLLM(bank_reply)
    llm = LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep_async)
    monkeypatch.setattr(stages_mod, "_llm", lambda config, ctx, purpose: llm)
    slug = SLUG

    ctx = make_ctx()
    ctx.run.params["certification"] = {"enabled": True, "exam_name": "Docker Associate"}
    LessonStageRunner({"practice_exam": practice_exam_stage(ctx.config)}, storage_factory=lambda: storage,
                      stages=["practice_exam"])(ctx)
    result = ctx.state["execute"]["stages"]["practice_exam"]
    assert result["status"] == "ok", result
    assert set(result["items"]) == {f"s{n:02d}" for n in range(1, 8)}  # one bank per season
    for n in range(1, 8):
        assert storage.exists(f"courses/{slug}/assessments/question-bank-s{n:02d}.json")
    exam = PracticeExam.from_json(storage.read_bytes(f"courses/{slug}/assessments/practice_exam.json"))
    assert exam.title == "Docker Associate"
    assert (exam.question_count, exam.pass_mark) == (20, 0.75)
    assert len(exam.questions) == 20 and len({q.id for q in exam.questions}) == 20
    assert all(q.learning_outcome_id == "lo-01" for q in exam.questions)
    calls_after_first = len(fake.calls)

    # Same inputs, no exam name: banks are reused (no LLM call), the exam takes the course title.
    again = make_ctx()
    again.run.params["certification"] = {"enabled": True}
    LessonStageRunner({"practice_exam": practice_exam_stage(again.config)}, storage_factory=lambda: storage,
                      stages=["practice_exam"])(again)
    assert again.state["execute"]["stages"]["practice_exam"]["status"] == "ok"
    assert len(fake.calls) == calls_after_first
    exam = PracticeExam.from_json(storage.read_bytes(f"courses/{slug}/assessments/practice_exam.json"))
    assert exam.title == "Docker Fundamentals"
