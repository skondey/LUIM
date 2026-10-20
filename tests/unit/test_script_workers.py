"""Parallel script generation (task 9.3; Req 2.8, 5.14).

Fake LLM; Celery runs in eager mode (no Redis, no worker).
"""

from __future__ import annotations

import asyncio
import json
import time
from decimal import Decimal
from pathlib import Path

import pytest

from ddi_ai.agents.research_models import TopicMap
from ddi_ai.agents.scriptwriter import LessonScriptDocument, ScriptDraft, NarrationDraft, ConceptPointDraft, SampleDraft
from ddi_ai.config.loader import load_config
from ddi_ai.curriculum.engine import CurriculumEngine
from ddi_ai.llm import LLMClient
from ddi_ai.llm.usage import UsageTracker
from ddi_ai.orchestrator.agent import OrchestratorAgent, PhaseContext
from ddi_ai.orchestrator.phases import CurriculumSpecHandler, ScriptHandler, script_task_id
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.workers.celery_app import TASK_NAME, make_celery_app, set_llm_factory
from ddi_ai.workers.scripts import (
    CeleryScriptExecutor,
    LocalScriptExecutor,
    ScriptDispatcher,
    build_payloads,
    failure_result,
    select_executor,
)

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"
KEYS_ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef", "OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}
SECTIONS = ("title_card", "concept", "demo", "exercise", "summary")

REPLY = ScriptDraft(
    hook="Why this lesson matters.",
    concepts=[ConceptPointDraft(heading="Key idea", explanation="Grounded explanation.", citations=["S1"])],
    demo_samples=[SampleDraft(code="docker ps", language="bash")],
    takeaways=["Remember the key idea"],
    narration=[NarrationDraft(section=s, narration=f"Spoken {s}. " + "word " * 30, citations=["S1"]) for s in SECTIONS],
).model_dump_json()


class FakeLLM:
    def __init__(self, reply: str = REPLY, delay: float = 0.0):
        self.reply = reply
        self.delay = delay
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if self.delay:
            await asyncio.sleep(self.delay)
        return {
            "choices": [{"message": {"role": "assistant", "content": self.reply}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }


async def _no_sleep(_delay: float) -> None:
    return None


def make_config(**overrides):
    # These tests count LLM calls per lesson: keep the demo-heavy rebalance call out
    # (covered in test_scriptwriter_demo.py) unless a test asks for it.
    return load_config("test", env=KEYS_ENV, overrides={"video": {"demo_ratio_target": 0.0}, **overrides})


def llm_factory(config, fake: FakeLLM):
    def make(budget):
        return LLMClient(config, fake, sleep=_no_sleep, tracker=UsageTracker(ceiling_usd=budget))

    return make


def ok_result(lesson_id: str, attempt: int = 1, cost: str = "0.0010") -> dict:
    return {"lesson_id": lesson_id, "ok": True, "markdown": "# x\n", "script": {}, "cost_usd": cost,
            "tokens": 10, "warnings": [], "attempt": attempt}


@pytest.fixture(scope="module")
def docker_map() -> TopicMap:
    return TopicMap.from_json(FIXTURE.read_bytes())


@pytest.fixture(scope="module")
def course(docker_map):
    return CurriculumEngine().generate_curriculum(docker_map).course


# ----------------------------------------------------------------- local


async def test_local_executor_runs_lessons_concurrently() -> None:
    active = peak = 0

    async def runner(payload, *, llm_factory=None):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.05)
        active -= 1
        return ok_result(payload["lesson_id"])

    ids = [f"s01e{i:02d}" for i in range(1, 11)]
    executor = LocalScriptExecutor(concurrency=4, job_runner=runner)
    started = time.monotonic()
    results = await executor.aexecute([{"lesson_id": i} for i in ids])
    elapsed = time.monotonic() - started
    assert [r["lesson_id"] for r in results] == ids  # order kept
    assert peak == 4  # bounded concurrency
    assert elapsed < 10 * 0.05 * 0.8  # ran in parallel, not one after another


async def test_local_executor_turns_crashes_and_timeouts_into_results() -> None:
    async def runner(payload, *, llm_factory=None):
        if payload["lesson_id"] == "s01e01":
            raise RuntimeError("boom")
        await asyncio.sleep(1)
        return ok_result(payload["lesson_id"])

    executor = LocalScriptExecutor(concurrency=2, timeout_seconds=0.05, job_runner=runner)
    crashed, slow = await executor.aexecute([{"lesson_id": "s01e01"}, {"lesson_id": "s01e02"}])
    assert not crashed["ok"] and crashed["retryable"] and "boom" in crashed["error"]
    assert not slow["ok"] and slow["retryable"] and "timed out" in slow["error"]


def test_ten_lessons_generated_with_fake_llm(course, docker_map) -> None:
    config = make_config()
    fake = FakeLLM(delay=0.02)
    payloads = build_payloads(course, docker_map, lesson_ids=[x.id for x in course.lessons[:10]],
                              settings=config.scripts)
    assert len(payloads) == 10 and json.dumps(payloads)  # plain JSON (Celery-safe)
    saved: list[str] = []
    dispatcher = ScriptDispatcher(
        LocalScriptExecutor(llm_factory(config, fake), concurrency=5),
        batch_size=5, budget_usd=Decimal("5"), on_result=lambda r: saved.append(r["lesson_id"]),
    )
    started = time.monotonic()
    report = dispatcher.dispatch(payloads)
    assert report.ok, report.failed
    assert time.monotonic() - started < 30
    assert sorted(saved) == sorted(p["lesson_id"] for p in payloads)
    assert len(fake.calls) == 10
    assert report.cost_usd > 0 and report.tokens == 10 * 150
    for result in report.results.values():
        doc = LessonScriptDocument.from_dict(result["script"])
        assert doc.sections[0].start_seconds == 0.0
        assert result["markdown"].startswith("<!-- section: title_card")


# ------------------------------------------------------------ dispatcher


def test_dispatcher_retries_retryable_failures_only() -> None:
    seen: list[tuple[str, int]] = []

    async def runner(payload, *, llm_factory=None):
        lesson_id, attempt = payload["lesson_id"], payload["attempt"]
        seen.append((lesson_id, attempt))
        if lesson_id == "s01e01" and attempt == 1:
            return failure_result(lesson_id, "LLMError: flaky", retryable=True, attempt=attempt)
        if lesson_id == "s01e02":
            return failure_result(lesson_id, "ScriptwriterError: bad lesson", retryable=False, attempt=attempt)
        if lesson_id == "s01e03":
            return failure_result(lesson_id, "LLMError: always", retryable=True, attempt=attempt)
        return ok_result(lesson_id, attempt)

    dispatcher = ScriptDispatcher(LocalScriptExecutor(concurrency=2, job_runner=runner), batch_size=2, max_retries=2)
    report = dispatcher.dispatch([{"lesson_id": f"s01e0{i}"} for i in range(1, 5)])
    assert set(report.results) == {"s01e01", "s01e04"}
    assert report.attempts == {"s01e01": 2, "s01e02": 1, "s01e03": 3, "s01e04": 1}
    assert report.failed == {"s01e02": "ScriptwriterError: bad lesson", "s01e03": "LLMError: always"}
    assert not report.ok and report.skipped == []


def test_dispatcher_splits_remaining_budget_over_each_batch() -> None:
    budgets: list[str | None] = []

    async def runner(payload, *, llm_factory=None):
        budgets.append(payload["budget_usd"])
        return ok_result(payload["lesson_id"], cost="0.1000")

    dispatcher = ScriptDispatcher(LocalScriptExecutor(concurrency=4, job_runner=runner), batch_size=4,
                                  budget_usd=Decimal("1"))
    report = dispatcher.dispatch([{"lesson_id": f"s01e0{i}"} for i in range(1, 7)])
    assert report.ok and report.cost_usd == Decimal("0.6")
    assert budgets[:4] == ["0.2500"] * 4
    assert budgets[4:] == ["0.3000"] * 2  # (1 - 0.4) / 2


def test_dispatcher_stops_at_cost_cap(course, docker_map) -> None:
    config = make_config()
    fake = FakeLLM()
    payloads = build_payloads(course, docker_map, lesson_ids=[x.id for x in course.lessons[:4]])
    dispatcher = ScriptDispatcher(
        LocalScriptExecutor(llm_factory(config, fake), concurrency=2), batch_size=2, budget_usd=Decimal("0.01")
    )
    report = dispatcher.dispatch(payloads)
    assert fake.calls == []  # the budget gate blocks before any call
    assert report.budget_exhausted
    assert len(report.failed) == 2 and all("BudgetExceededError" in e for e in report.failed.values())
    assert report.skipped == [p["lesson_id"] for p in payloads[2:]]
    assert report.cost_usd == 0


# ---------------------------------------------------------------- celery


def test_celery_task_runs_eagerly_without_redis(course, docker_map) -> None:
    config = make_config()
    fake = FakeLLM()
    app = make_celery_app(eager=True)
    set_llm_factory(llm_factory(config, fake))
    try:
        payloads = build_payloads(course, docker_map, lesson_ids=[x.id for x in course.lessons[:3]])
        result = app.tasks[TASK_NAME].delay(payloads[0]).get(timeout=30)
        assert result["ok"] and result["lesson_id"] == payloads[0]["lesson_id"]
        assert "<!-- section: summary" in result["markdown"]

        executor, notes = select_executor(make_config(scripts={"executor": "celery"}), celery_app=app)
        assert isinstance(executor, CeleryScriptExecutor) and notes == []
        report = ScriptDispatcher(executor, batch_size=3).dispatch(payloads)
        assert report.ok and report.executor == "celery"
        assert set(report.results) == {p["lesson_id"] for p in payloads}
        assert len(fake.calls) == 4
    finally:
        set_llm_factory(None)


def test_celery_task_failure_becomes_result(course, docker_map) -> None:
    app = make_celery_app(eager=True)
    bad = build_payloads(course, docker_map, lesson_ids=[course.lessons[0].id])[0]
    bad["lesson_id"] = "s99e99"
    set_llm_factory(llm_factory(make_config(), FakeLLM()))
    try:
        (result,) = CeleryScriptExecutor(app, timeout_seconds=30).execute([bad])
    finally:
        set_llm_factory(None)
    assert not result["ok"] and not result["retryable"] and "no lesson" in result["error"]


def test_select_executor_falls_back_to_local_when_redis_is_down() -> None:
    config = make_config(scripts={"executor": "celery"}, redis={"url": "redis://127.0.0.1:1/0"})
    app = make_celery_app(config)
    executor, notes = select_executor(config, celery_app=app)
    assert isinstance(executor, LocalScriptExecutor)
    assert notes and "Redis broker unreachable" in notes[0]

    strict = make_config(scripts={"executor": "celery", "fallback_to_local": False}, redis={"url": "redis://127.0.0.1:1/0"})
    from ddi_ai.workers.scripts import ExecutorUnavailableError

    with pytest.raises(ExecutorUnavailableError):
        select_executor(strict, celery_app=app)
    local, notes = select_executor(make_config())  # test profile: executor local
    assert isinstance(local, LocalScriptExecutor) and notes == []


# ----------------------------------------------------------- orchestrator


def fake_research(topic_map: TopicMap):
    def handler(ctx: PhaseContext) -> None:
        ctx.state["understand"] = {
            "placeholder": False,
            "program_name": ctx.run.program_name,
            "topic_map": topic_map.to_dict(),
        }

    return handler


def make_agent(config, docker_map, storage, executor, lesson_ids):
    handlers = {
        "understand": fake_research(docker_map),
        "spec": CurriculumSpecHandler(storage_factory=lambda: storage),
        "execute": ScriptHandler(lambda ctx: (executor, []), storage_factory=lambda: storage, lesson_ids=lesson_ids),
    }
    return OrchestratorAgent(config, handlers=handlers)


def test_execute_phase_writes_scripts_and_plan_only_stops_before(tmp_path, docker_map, course) -> None:
    config = make_config(budget={"per_run_ceiling_usd": 50}, scripts={"concurrency": 3})
    storage = LocalFileStorage(tmp_path)
    fake = FakeLLM()
    executor = LocalScriptExecutor(llm_factory(config, fake), concurrency=3)
    lesson_ids = [x.id for x in course.lessons[:5]]

    plan_only = make_agent(config, docker_map, storage, executor, lesson_ids).generate_course("Docker", mode="plan-only")
    assert plan_only.run.status == "completed", plan_only.run.error
    assert "execute" not in plan_only.state and fake.calls == []
    assert not storage.list("courses/docker/scripts")

    result = make_agent(config, docker_map, storage, executor, lesson_ids).generate_course("Docker", mode="auto")
    assert result.run.status == "completed", result.run.error
    execute = result.state["execute"]
    assert execute["placeholder"] is False and execute["executor"] == "local"
    assert execute["tasks"] == execute["completed_task_ids"] == [script_task_id(i) for i in lesson_ids]
    assert execute["tasks"][0] == "S01.L01.script"
    for lesson_id in lesson_ids:
        keys = execute["scripts"][lesson_id]
        assert keys == {"markdown": f"courses/docker/scripts/{lesson_id}.md",
                        "json": f"courses/docker/scripts/{lesson_id}.json"}
        assert storage.exists(keys["markdown"]) and storage.exists(keys["json"])
    assert len(fake.calls) == 5
    assert result.run.cost_usd == Decimal(execute["cost_usd"]) > 0
    json.dumps(result.to_dict())

    # a second run reuses the unchanged scripts (resume-friendly)
    again = make_agent(config, docker_map, storage, executor, lesson_ids).generate_course("Docker", mode="auto")
    assert again.run.status == "completed", again.run.error
    assert again.state["execute"]["reused"] == lesson_ids and len(fake.calls) == 5


def test_execute_phase_fails_when_scripts_are_missing(tmp_path, docker_map, course) -> None:
    config = make_config(budget={"per_run_ceiling_usd": 50})

    async def runner(payload, *, llm_factory=None):
        return failure_result(payload["lesson_id"], "LLMError: down", retryable=False)

    executor = LocalScriptExecutor(concurrency=2, job_runner=runner)
    storage = LocalFileStorage(tmp_path)
    lesson_ids = [x.id for x in course.lessons[:2]]
    result = make_agent(config, docker_map, storage, executor, lesson_ids).generate_course("Docker", mode="auto")
    assert result.run.status == "failed" and result.run.phase == "execute"
    assert "ScriptPhaseError" in result.run.error
    assert set(result.state["execute"]["failed"]) == set(lesson_ids)
    assert result.state["execute"]["completed_task_ids"] == []


def test_run_param_lesson_filter_flows_to_script_handler(tmp_path, docker_map, course) -> None:
    """``ddi make --lessons`` stores run.params["lesson_ids"]; ScriptHandler writes only those."""
    config = make_config(budget={"per_run_ceiling_usd": 50})
    storage = LocalFileStorage(tmp_path)
    fake = FakeLLM()
    executor = LocalScriptExecutor(llm_factory(config, fake), concurrency=2)
    wanted = [course.lessons[1].id, course.lessons[0].id]
    agent = make_agent(config, docker_map, storage, executor, lesson_ids=None)
    result = agent.generate_course("Docker", mode="auto", extra_params={"lesson_ids": wanted})
    assert result.run.status == "completed", result.run.error
    assert result.run.params["lesson_ids"] == wanted
    assert set(result.state["execute"]["scripts"]) == set(wanted) and len(fake.calls) == 2
