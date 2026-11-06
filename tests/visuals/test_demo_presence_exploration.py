"""Bug-condition exploration tests, spec ``author-voice-and-video-quality-fix``, defect C6.

Property 1 (Bug Condition): a Hands_On_Lesson with demoable content but no real recorded
``screen_capture`` segment never passes as a talk-only lesson. It fails a demo-presence
gate with a named reason, missing demo recording blocks the lesson, install lessons plan a
real recorded install, and the re-render recorder gets the setup planner LLM
(bugfix.md 1.17-1.21, 2.22, 2.23, 2.25-2.27).

These tests encode the EXPECTED behaviour. On the unfixed code they FAIL; the failure is
the counterexample that confirms the defect. Do not weaken them to make them pass.
Symbols that do not exist yet (``demo_presence_gate``) are imported inside the tests so
that one missing symbol does not stop the others from being collected.

Fixtures: minimal copies of ``storage/courses/docker/{spec/course.json (s01e03),
scripts/s01e03.json, videos/s01e03.edl.json}`` in ``tests/fixtures/author_voice_fix``.
Offline: tmp_path storage, fake LLM transport, no Docker, no network.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.config.loader import load_config
from ddi_ai.llm.errors import LLMAccountError, LLMConfigError
from ddi_ai.models.course import Lesson
from ddi_ai.models.run import GenerationRun
from ddi_ai.orchestrator.agent import PhaseContext
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.visuals.demo_share import measured_demo_share
from tests.unit.author_fix_helpers import (
    INSTALL_LESSON_ID,
    SLUG,
    fixture_bytes,
    fixture_json,
    install_lesson,
    make_course,
)

API_KEY = "sk-ant-test-0123456789abcdef"
KEYS_ENV = {"ANTHROPIC_API_KEY": API_KEY, "OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}
TOPIC_MAP = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"
NON_DEMO_RENDERS = ("slide", "animation", "outro")


def gate_verdict(result: Any) -> tuple[Any, str]:
    """``(passed, text)`` of a gate result: a GateResult, an object with ``passed``/``reason``, or a mapping."""
    if isinstance(result, Mapping):
        passed = result.get("passed")
        parts = [str(result.get(k) or "") for k in ("lesson_id", "reason", "message")]
        parts += [json.dumps(f, default=str) for f in result.get("findings") or []]
        return passed, " ".join(p for p in parts if p)
    passed = getattr(result, "passed", None)
    parts = [str(getattr(result, k, "") or "") for k in ("lesson_id", "reason", "message")]
    for f in getattr(result, "findings", None) or []:
        parts.append(f"{getattr(f, 'item', '')} {getattr(f, 'message', '')}")
    return passed, " ".join(p for p in parts if p.strip())


def stored_storage(tmp_path) -> LocalFileStorage:
    """Course with the stored ``s01e03`` lesson, script and all-slide EDL."""
    storage = LocalFileStorage(tmp_path / "storage")
    course = make_course(lessons={INSTALL_LESSON_ID: install_lesson()})
    storage.save(f"courses/{SLUG}/spec/course.json", course.to_json().encode())
    storage.save(f"courses/{SLUG}/scripts/{INSTALL_LESSON_ID}.json", fixture_bytes("docker_s01e03.script.json"))
    storage.save(f"courses/{SLUG}/videos/{INSTALL_LESSON_ID}.edl.json", fixture_bytes("docker_s01e03.edl.json"))
    return storage


# ------------------------------------------------------------------ 2.26 demo-presence gate


def test_stored_s01e03_edl_is_talk_only():
    """Sanity check of the counterexample itself (passes on unfixed code): 0% real demo."""
    edl = fixture_json("docker_s01e03.edl.json")
    assert {e["render"] for e in edl["entries"]} <= {"slide", "outro"}
    assert measured_demo_share(edl) == 0.0
    lesson = install_lesson()
    assert lesson.type == "hands-on" and lesson.demo.steps


def test_demo_presence_gate_fails_the_stored_s01e03_edl():
    from ddi_ai.visuals.demo_share import demo_presence_gate

    edl = fixture_json("docker_s01e03.edl.json")
    passed, text = gate_verdict(demo_presence_gate(edl, None, install_lesson()))
    assert passed is False, f"demo-presence gate passed a 0% demo hands-on lesson: {text!r}"
    assert INSTALL_LESSON_ID in text and text.strip()


@st.composite
def talk_only_hands_on(draw) -> tuple[dict[str, Any], Lesson]:
    """A Hands_On_Lesson with planned demo steps and an EDL with zero ``screen_capture`` entries."""
    steps = draw(st.lists(st.text(alphabet="abcdefghijklmnopqrstuvwxyz -", min_size=1, max_size=40)
                          .map(str.strip).filter(bool), min_size=1, max_size=12))  # fmt: skip
    kind = draw(st.sampled_from(["worked_example", "slides", "none"]))
    lesson = install_lesson(demo={"kind": kind, "rationale": "", "steps": steps, "requires_sandbox_execution": False})
    frames = draw(st.lists(st.integers(min_value=1, max_value=3000), min_size=1, max_size=8))
    renders = draw(st.lists(st.sampled_from(NON_DEMO_RENDERS), min_size=len(frames), max_size=len(frames)))
    entries, start = [], 0
    for i, (n, render) in enumerate(zip(frames, renders), start=1):
        entries.append({
            "id": f"shot_{i:02d}", "section": "demo" if i == 1 else "concept", "shot": "slide", "render": render,
            "fallback": None, "start_seconds": start / 30, "end_seconds": (start + n) / 30, "start_frame": start,
            "frames": n, "heading": "", "bullets": [], "clips": [], "warnings": [],
        })  # fmt: skip
        start += n
    edl = {
        "schema_version": 1, "course_slug": SLUG, "lesson_id": INSTALL_LESSON_ID, "lesson_title": lesson.title,
        "fps": 30, "width": 1920, "height": 1080, "timing_source": "narration", "narration": True,
        "total_frames": start, "duration_seconds": start / 30, "entries": entries, "warnings": [],
    }  # fmt: skip
    return edl, lesson


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(talk_only_hands_on())
def test_demo_presence_gate_fails_every_talk_only_hands_on_lesson(case):
    """**Validates: Requirements 2.26** (Property 1, C6): zero real screen_capture -> gate fails with a reason."""
    from ddi_ai.visuals.demo_share import demo_presence_gate

    edl, lesson = case
    assert measured_demo_share(edl) == 0.0
    passed, text = gate_verdict(demo_presence_gate(edl, None, lesson))
    assert passed is False
    assert lesson.id in text


async def test_qa_critic_reports_a_failed_demo_presence_gate_for_s01e03(tmp_path):
    """QA of the stored talk-only ``s01e03`` must fail a demo-presence gate naming the lesson (2.26)."""
    from ddi_ai.agents.qa_critic import QACritic

    storage = stored_storage(tmp_path)
    report = await QACritic(storage, lesson_ids=[INSTALL_LESSON_ID]).run(SLUG, write=False)

    gate = next((g for g in report.gates if "demo" in g.gate and "presence" in g.gate), None)
    assert gate is not None, (
        "no demo-presence gate in the QA report for an all-slide hands-on lesson; gates: "
        f"{[(g.gate, g.passed) for g in report.gates]}"
    )
    assert gate.passed is False
    text = " ".join(f"{f.item} {f.message}" for f in gate.findings)
    assert INSTALL_LESSON_ID in text
    assert report.publish_allowed is False


# ------------------------------------------------------------------ 2.25 demos stage without Docker


def test_demos_stage_without_docker_blocks_hands_on_lessons(tmp_path):
    from ddi_ai.orchestrator.stages import LessonStageRunner, demos_stage

    storage = stored_storage(tmp_path)
    for lid in ("s01e01",):  # a theory lesson next to the hands-on one
        storage.save(f"courses/{SLUG}/scripts/{lid}.json", json.dumps({"lesson_id": lid, "sections": []}).encode())
    scripts = {lid: {"json": f"courses/{SLUG}/scripts/{lid}.json"} for lid in ("s01e01", INSTALL_LESSON_ID)}
    config = load_config("test", env={})
    run = GenerationRun(program_name="Docker", phase="execute")
    ctx = PhaseContext(run=run, state={"execute": {"placeholder": False, "course_slug": SLUG, "scripts": scripts}},
                       config=config)  # fmt: skip

    LessonStageRunner({"demos": demos_stage(config, docker_check=lambda: False)},
                      storage_factory=lambda: storage, stages=["demos"])(ctx)  # fmt: skip

    demos = ctx.state["execute"]["stages"]["demos"]
    missing = {**(demos.get("failed") or {}), **(demos.get("demo_missing") or {})}
    assert INSTALL_LESSON_ID in missing, f"hands-on lesson not blocked when Docker is unavailable: {demos}"
    assert "docker" in str(missing[INSTALL_LESSON_ID]).lower()  # the reason names the cause


# ------------------------------------------------------------------ 2.25 setup planner without LLM key


class _RaisingPlanner:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc
        self.calls = 0

    async def derive(self, **kwargs: Any) -> Any:
        self.calls += 1
        raise self.exc


@pytest.mark.parametrize(
    "exc",
    [LLMConfigError("ANTHROPIC_API_KEY is not set"), LLMAccountError("credit balance too low", kind="billing")],
    ids=["LLMConfigError", "LLMAccountError"],
)
async def test_demo_setup_planner_config_errors_propagate(tmp_path, exc):
    """``DemoEngineer`` must not turn a missing or unusable LLM into a silent "no setup" (2.25)."""
    from ddi_ai.agents.demo_engineer import DemoEngineer

    engineer = DemoEngineer(LocalFileStorage(tmp_path / "storage"))
    planner = _RaisingPlanner(exc)
    engineer.planner = planner  # the planner the engineer builds from its llm, minus the transport
    derive = getattr(engineer, "_derive_setup", None) or engineer._derive
    warnings: list[str] = []

    with pytest.raises(type(exc)):
        await derive(
            slug=SLUG, lesson_id=INSTALL_LESSON_ID, title="Installing Docker",
            commands=["docker --version", "docker info"], spec=None, reasons=["docker: command not found"],
            network=False, warnings=warnings, failure=None,
        )  # fmt: skip
    assert planner.calls == 1


# ------------------------------------------------------------------ 2.23 install lesson plan


class _FakeTransport:
    """Async stand-in for litellm.acompletion returning queued replies."""

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "choices": [{"message": {"role": "assistant", "content": self.replies.pop(0)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }


async def _no_sleep(_delay: float) -> None:
    return None


async def test_curriculum_architect_plans_a_recorded_install_for_an_install_lesson():
    from ddi_ai.agents.curriculum_architect import (
        ArchitectDraft,
        CurriculumArchitect,
        DemoDraft,
        LessonEdit,
        PracticeDraft,
    )
    from ddi_ai.agents.research_models import TopicMap
    from ddi_ai.curriculum.engine import CurriculumEngine
    from ddi_ai.llm import LLMClient

    topic_map = TopicMap.from_json(TOPIC_MAP.read_bytes())
    baseline = CurriculumEngine().generate_curriculum(topic_map)
    install_id = baseline.concept_to_lessons["docker-engine-install"][0]
    stored = install_lesson()
    # The draft the model produced for the stored Docker course.
    reply = ArchitectDraft(lessons=[
        LessonEdit(
            id=install_id, title=stored.title, type="hands-on",
            demo=DemoDraft(kind=stored.demo.kind, rationale=stored.demo.rationale, steps=list(stored.demo.steps)),
            practice=PracticeDraft(modality="terminal_sandbox", task=stored.practice.task, auto_validatable=True,
                                   validator_hint=stored.practice.validator_hint),
        )
    ]).model_dump_json()  # fmt: skip
    transport = _FakeTransport(reply)
    architect = CurriculumArchitect(LLMClient(load_config("test", env=KEYS_ENV), transport, sleep=_no_sleep))

    result = await architect.design(topic_map)

    demo = result.plan.course.lesson(install_id).demo
    assert demo.kind == "screen_capture", f"install lesson planned as {demo.kind!r}: {demo.rationale!r}"
    assert demo.requires_sandbox_execution is True
    assert getattr(demo, "sandbox_kind", None) == "install"


# ------------------------------------------------------------------ 2.27 re-render records with the planner


def test_visual_rerender_hooks_auto_recorder_gets_the_setup_planner_llm(tmp_path, monkeypatch):
    import inspect

    from ddi_ai.brand.kit import load_brand_kit
    from ddi_ai.orchestrator import stages

    monkeypatch.setattr(stages, "docker_available", lambda: True)
    config = load_config("test", env={"ANTHROPIC_API_KEY": API_KEY}, overrides={"visuals": {"enabled": True}})
    storage = LocalFileStorage(tmp_path / "storage")
    kwargs: dict[str, Any] = {"kit": load_brand_kit()}
    llm = None
    if "llm" in inspect.signature(stages.visual_rerender_hooks).parameters:
        from ddi_ai.llm import LLMClient

        llm = kwargs["llm"] = LLMClient(config, _FakeTransport(), sleep=_no_sleep)

    hooks = stages.visual_rerender_hooks(config, storage, demo_recorder="auto", **kwargs)

    recorder = hooks.record_demos.__self__.demo_recorder
    assert callable(recorder)
    engineer = getattr(recorder, "__self__", None)
    assert engineer is not None and type(engineer).__name__ == "DemoEngineer"
    assert engineer.llm is not None, "re-render DemoEngineer built without an LLM: no off-camera setup planner"
    assert engineer.planner is not None
    if llm is not None:
        assert engineer.llm is llm
