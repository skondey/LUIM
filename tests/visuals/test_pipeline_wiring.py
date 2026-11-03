"""Visual pipeline wiring (paid-access task 18.17; Req 29.2, 29.9, 31.17, 32.5, 32.7, 32.12).

Offline: a scripted fake LLM behind the real client, a fake ffmpeg runner that only
writes stub files, and an injected frame-diff checker. The Diagram_Renderer, timeline,
Visual_Gate, revision loop and render cache are the real ones.
"""

from __future__ import annotations

import io
import json
import wave
from array import array
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

import ddi_ai.llm.client as llm_client
from ddi_ai.agents.scriptwriter import LessonScriptDocument
from ddi_ai.agents.video_producer import VideoProducer, video_keys
from ddi_ai.agents.voice_producer import VoiceProducer
from ddi_ai.billing.run_meter import BillingPaused, BillingStopped, MeteredUsageTracker
from ddi_ai.brand.kit import load_brand_kit
from ddi_ai.cache.reuse import narrated_sections
from ddi_ai.config.loader import load_config
from ddi_ai.llm.usage import UsageTracker
from ddi_ai.models.run import GenerationRun
from ddi_ai.orchestrator import stages
from ddi_ai.orchestrator.agent import PhaseContext
from ddi_ai.orchestrator.stages import StageContext, videos_stage, visual_rerender_hooks
from ddi_ai.pacing.profile import resolve_pace
from ddi_ai.publisher.packager import mark_lesson_quality_failed, read_lesson_status
from ddi_ai.qa.pacing import evaluate_lesson, pacing_qa_key
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.video_pipeline.compositor import held_time, insert_holds
from ddi_ai.video_pipeline.ffmpeg import FFmpegRunner
from ddi_ai.visuals.beats import narrated_sentences
from ddi_ai.visuals.framecheck import CHECKED_KINDS, FrameCheck
from ddi_ai.visuals.gate import plan_key, timeline_key
from ddi_ai.visuals.pipeline import (
    VisualLessonHooks,
    alt_text_key,
    lesson_narration,
    notes_key,
    transcript_key,
    visual_cost_gate,
    visuals_enabled,
)
from ddi_ai.visuals.planner import DemoRef, PlanVisual, VisualPlan
from ddi_ai.visuals.rerender import (
    RERENDERED,
    DefaultLessonPipeline,
    LessonHooks,
    build_default_pipeline,
    load_inputs,
    rerender_lesson,
    stored_gate,
)
from ddi_ai.visuals.revise import RESERVATION_LIMIT, RUN_BUDGET_LIMIT
from ddi_ai.voice_engine.providers.base import StockVoice
from ddi_ai.voice_engine.providers.fake import FAKE_STOCK_VOICE_ID, FakeVoiceProvider

SLUG, LESSON = "docker", "s01e01"
API_KEY = "sk-ant-test-0123456789abcdef"
NARRATION = {
    "s1": "The Docker client sends commands to the daemon. The daemon runs every container.",
    "s2": "Images are templates for containers.",
}

SPEC_V1 = """\
visual architecture v1 "Docker client"
category tool "client"
category service "daemon"
node cli : tool "Docker client"
node daemon : service "daemon"
edge cli -> daemon "sends commands"
step show cli at s1.b1:1
step show daemon at s1.b1:7
"""
SPEC_V2 = """\
visual flow v2
category img "images"
node image : img "Images"
node box : img "containers"
edge image -> box "templates"
step show image at s2.b1:0
step show box at s2.b1:4
"""
SPEC_V3 = SPEC_V2.replace("visual flow v2", "visual flow v3")
DESC_V1 = "The client category sends commands to the daemon category."
DESC_V2 = "The images category shows images as templates for containers."


# ------------------------------------------------------------------ fixtures


@pytest.fixture(scope="module")
def kit():
    return load_brand_kit()


def make_script() -> LessonScriptDocument:
    sections = []
    for sid, kind, (a, b) in (("s1", "concept", (0.0, 5.0)), ("s2", "summary", (5.0, 8.0))):
        sections.append({
            "id": sid, "section": kind, "shot": "slide", "attrs": {}, "start_seconds": a, "end_seconds": b,
            "narration": NARRATION[sid], "word_count": len(NARRATION[sid].split()), "samples": [],
        })  # fmt: skip
    return LessonScriptDocument.model_validate({
        "course_slug": SLUG, "course_title": "Docker Fundamentals", "lesson_id": LESSON,
        "lesson_title": "How Docker works", "lesson_type": "concept", "template": "concept",
        "domain": "software", "technical": True, "physical_skill": False, "words_per_minute": 150,
        "planned_seconds": 8, "estimated_seconds": 8.0, "sections": sections,
    })  # fmt: skip


def wav_bytes(seconds: float, rate: int = 16_000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(seconds * rate))
    return buf.getvalue()


#: Narration made before paced assembly: per-section audio spans only (Req 32.9).
LEGACY_TIMING = {
    "lesson_id": LESSON,
    "provider": "fake",
    "sample_rate": 16_000,
    "duration_seconds": 8.0,
    "sections": [
        {"id": "s1", "start_seconds": 0.0, "end_seconds": 5.0},
        {"id": "s2", "start_seconds": 5.4, "end_seconds": 8.0},
    ],
}


@pytest.fixture
def storage(tmp_path) -> LocalFileStorage:
    s = LocalFileStorage(tmp_path / "storage")
    s.save(f"courses/{SLUG}/scripts/{LESSON}.json", make_script().to_json().encode())
    s.save(f"courses/{SLUG}/narration/{LESSON}.wav", wav_bytes(8.0))
    s.save(f"courses/{SLUG}/narration/{LESSON}.timing.json", json.dumps(LEGACY_TIMING).encode())
    return s


def cfg(enabled: bool = True):
    overrides = {"visuals": {"enabled": True}} if enabled else None
    return load_config("test", env={"ANTHROPIC_API_KEY": API_KEY}, overrides=overrides)


class ScriptedLLM:
    """Async stand-in for litellm.acompletion returning queued replies."""

    def __init__(self, *replies: str):
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "choices": [{"message": {"role": "assistant", "content": self.replies.pop(0)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 30},
        }


async def _no_sleep(_d: float) -> None:
    return None


def reply(*beats: dict) -> str:
    return json.dumps({"beats": list(beats)})


def plan_reply() -> str:
    return reply(
        {"beat_id": "s1.b1", "reason": "Explains the client.", "visual_id": "v1", "spec": SPEC_V1,
         "description": DESC_V1},
        {"beat_id": "s2.b1", "reason": "Explains images.", "visual_id": "v2", "spec": SPEC_V2,
         "description": DESC_V2},
    )  # fmt: skip


def replan_reply() -> str:
    return reply({"beat_id": "s2.b1", "reason": "Explains images.", "visual_id": "v3", "spec": SPEC_V3,
                  "description": DESC_V2})  # fmt: skip


class _FakeFFmpeg(FFmpegRunner):
    """Records argv like a dry run and writes a stub file at each command's output path."""

    def run(self, argv):
        super().run(argv)
        out = Path(str(argv[-1]))
        if out.is_absolute() and out.suffix and out.parent.is_dir():
            out.write_bytes(b"fake-media")


class Checker:
    """Frame-diff stand-in: every recorded change passes, except ``fail`` beats on the first ``fail_calls`` calls."""

    def __init__(self, fail: tuple[str, ...] = (), fail_calls: int = 0):
        self.fail, self.fail_calls, self.calls = set(fail), fail_calls, 0

    def __call__(self, slug, lesson_id, events):
        self.calls += 1
        failing = self.calls <= self.fail_calls
        out = []
        for e in events:
            if e["kind"] not in CHECKED_KINDS:
                continue
            ok = not (failing and e.get("beat_id") in self.fail)
            out.append(FrameCheck(t=float(e["t"]), kind=e["kind"], passed=ok, visual_id=e.get("visual_id"),
                                  beat_id=e.get("beat_id"), target=e.get("target"),
                                  reason="" if ok else "no visible change"))  # fmt: skip
        return out


def make_hooks(storage, config, kit, checker) -> LessonHooks:
    producer = VideoProducer(storage, config.video, kit=kit, runner=_FakeFFmpeg(ffmpeg="ffmpeg", dry_run=True))
    return VisualLessonHooks(config, storage, kit=kit, producer=producer, frame_check=checker).hooks()


def make_pipeline(storage, config, hooks, *replies):
    fake = ScriptedLLM(*replies)
    llm = llm_client.LLMClient(config, fake, sleep=_no_sleep)
    return build_default_pipeline(config, storage, hooks, llm=llm), fake, llm


def read_json(storage, key):
    return json.loads(storage.read_bytes(key).decode("utf-8"))


def stored_plan(storage) -> VisualPlan:
    return VisualPlan.model_validate_json(storage.read_bytes(plan_key(SLUG, LESSON)))


def stage_context(ctx, storage) -> StageContext:
    course = SimpleNamespace(lessons=[SimpleNamespace(id=LESSON)])
    return StageContext(ctx, storage, SLUG, course, None, {LESSON: {"json": f"courses/{SLUG}/scripts/{LESSON}.json"}})


# ------------------------------------------------------------------ the lesson pipeline


async def test_lesson_render_writes_qa_data_video_and_descriptions(storage, kit):
    config = cfg()
    hooks = make_hooks(storage, config, kit, Checker())
    pipeline, fake, _ = make_pipeline(storage, config, hooks, plan_reply())

    outcome = await rerender_lesson(storage, SLUG, LESSON, pipeline, max_per_beat=3)

    assert outcome.status == RERENDERED, outcome.error
    assert outcome.render is not None and outcome.render.passed and outcome.render.outcome == "passed"
    assert len(fake.calls) == 1  # one planner call, no revision
    qa = f"courses/{SLUG}/qa/{LESSON}"
    for suffix in (".timeline.json", ".framecheck.json", ".visual_plan.json", ".pacing.json", ".visual_cache.json"):
        assert storage.exists(qa + suffix), suffix
    assert all(storage.exists(k) for k in video_keys(SLUG, LESSON))
    timeline = read_json(storage, timeline_key(SLUG, LESSON))
    assert [b["beat_id"] for b in timeline["beats"]] == ["s1.b1", "s2.b1"]
    checks = read_json(storage, f"{qa}.framecheck.json")
    assert checks and all(c["passed"] for c in checks)
    assert stored_gate(storage, SLUG, LESSON).passed

    # Non-demo Visuals are the slides of the pace-adjusted target duration (Req 29.9).
    plan = stored_plan(storage)
    vids = [pb.visual.visual_id for pb in plan.beats]
    pacing = read_json(storage, pacing_qa_key(SLUG, LESSON))
    assert [s["slide_id"] for s in pacing["slides"]] == vids
    assert pacing["demos"] == [] and pacing["timing_estimated"] is True
    assert pacing["measured_duration_s"] == pytest.approx(timeline["duration_s"], abs=0.05)
    lesson = evaluate_lesson(LESSON, pacing)
    assert not lesson.errors and lesson.target_s is not None

    # Descriptions at their beat in the transcript and notes, and as alt text (Req 31.17).
    d1, d2 = (pb.description for pb in plan.beats)
    assert d1 and d2
    transcript = storage.read_bytes(transcript_key(SLUG, LESSON)).decode("utf-8")
    order = [f"[Visual: {d1}]", NARRATION["s1"], f"[Visual: {d2}]", NARRATION["s2"]]
    positions = [transcript.index(text) for text in order]
    assert positions == sorted(positions)
    notes = storage.read_bytes(notes_key(SLUG, LESSON)).decode("utf-8")
    assert d1 in notes and d2 in notes
    alt = read_json(storage, alt_text_key(SLUG, LESSON))
    assert {r["visual_id"]: r["alt_text"] for r in alt["visuals"]} == dict(zip(vids, (d1, d2), strict=True))


async def test_visual_gate_failure_revises_only_the_failing_beat(storage, kit):
    config = cfg()
    checker = Checker(fail=("s2.b1",), fail_calls=1)
    hooks = make_hooks(storage, config, kit, checker)
    pipeline, fake, llm = make_pipeline(storage, config, hooks, plan_reply(), replan_reply())
    pipeline.cost_gate = visual_cost_gate(llm)  # run ceiling of the planner's tracker

    outcome = await rerender_lesson(storage, SLUG, LESSON, pipeline, max_per_beat=3)

    assert outcome.status == RERENDERED, outcome.error
    assert outcome.render.passed and outcome.render.outcome == "passed"
    assert len(fake.calls) == 2 and checker.calls == 2  # plan + one re-plan, gate re-run
    plan = stored_plan(storage)
    by_beat = {pb.beat_id: pb.visual.visual_id for pb in plan.beats}
    assert by_beat["s1.b1"] == "v1"  # passing beat pinned
    assert by_beat["s2.b1"] != "v2" and by_beat["s2.b1"] in outcome.render.rendered
    assert all(c["passed"] for c in read_json(storage, f"courses/{SLUG}/qa/{LESSON}.framecheck.json"))


# ------------------------------------------------------------------ the videos stage


class FakeRunMeter:
    def __init__(self):
        self.steps: list = []
        self.records: list = []

    def before_step(self, run_id, estimate_usd):
        self.steps.append((run_id, estimate_usd))

    def record(self, run_id, usd):
        self.records.append((run_id, usd))


def test_videos_stage_runs_the_visual_pipeline_with_metered_planner_calls(storage, kit, monkeypatch):
    config = cfg()
    fake = ScriptedLLM(plan_reply())
    created: list = []
    real = llm_client.LLMClient

    def client(config_, tracker=None, **_kw):
        c = real(config_, fake, tracker=tracker, sleep=_no_sleep)
        created.append(c)
        return c

    monkeypatch.setattr(llm_client, "LLMClient", client)
    meter = FakeRunMeter()
    # A metered Program_Builder run is a stored run with an id; the tracker meters only runs with one.
    run = GenerationRun(id=uuid4(), program_name="Docker", phase="execute")
    ctx = PhaseContext(run=run, state={}, config=config, meter=meter)
    mark_lesson_quality_failed(storage, SLUG, LESSON, outcome="attempts_exhausted")  # an earlier failed render
    hooks = make_hooks(storage, config, kit, Checker())
    s = stage_context(ctx, storage)

    out = videos_stage(config, ffmpeg_check=lambda c: None, visual_hooks=lambda c, st: hooks)(ctx)(s)

    assert out["visuals"] is True and out["failed"] == {}
    item = out["items"][LESSON]
    assert item["rendered"] and item["human_review"] is False and item["visual_gate"] == "pass"
    (llm,) = created  # the stage LLM client (phases._remaining_budget_tracker)
    assert isinstance(llm.usage, MeteredUsageTracker)
    assert meter.steps and meter.records  # every planner call asked and recorded on the meter
    assert sum(s.costs, Decimal(0)) == llm.usage.cost_usd
    assert read_lesson_status(storage, SLUG) == {}  # Custom_Course lesson passes: quality_failed cleared


def test_disabled_visuals_keep_the_slide_video_producer(storage, monkeypatch):
    config = cfg(enabled=False)
    assert not visuals_enabled(config)
    produced: list[str] = []

    class FakeProducer:
        def __init__(self, *_a, **_kw):
            pass

        def produce(self, slug, lesson_id, *, force=False):
            produced.append(lesson_id)
            return SimpleNamespace(reused=False, warnings=[])

    def no_hooks(*_a):
        raise AssertionError("the visual pipeline must not run when visuals.enabled is false")

    monkeypatch.setattr("ddi_ai.agents.video_producer.VideoProducer", FakeProducer)
    ctx = PhaseContext(run=GenerationRun(program_name="Docker", phase="execute"), state={}, config=config)
    out = videos_stage(config, ffmpeg_check=lambda c: None, visual_hooks=no_hooks)(ctx)(stage_context(ctx, storage))

    assert produced == [LESSON] and "visuals" not in out
    assert out["items"][LESSON]["rendered"] is True
    assert not storage.exists(timeline_key(SLUG, LESSON))
    assert VoiceProducer.from_config(config, FakeVoiceProvider(), storage).paced_assembly is False
    assert VoiceProducer.from_config(cfg(), FakeVoiceProvider(), storage).paced_assembly is True


# ------------------------------------------------------------------ visual_rerender_hooks


async def test_visual_rerender_hooks_returns_usable_lesson_hooks(storage, kit, monkeypatch):
    monkeypatch.setattr(stages, "docker_available", lambda: False)
    config = cfg()
    hooks = visual_rerender_hooks(config, storage, kit=kit)

    assert isinstance(hooks, LessonHooks)
    for name in ("render_visual", "compose", "record_demos", "frame_checker", "render_key"):
        assert callable(getattr(hooks, name))
    assert hooks.record_demos.__self__.demo_recorder is None  # no Docker: recorded shot list only
    inputs, missing = load_inputs(storage, SLUG, LESSON)
    assert inputs is not None and not missing
    assert await hooks.record_demos(inputs, []) == []

    key = hooks.render_key(inputs, [])
    v1 = PlanVisual(visual_id="v1", type="architecture", spec=SPEC_V1)
    assert isinstance(key(v1), str) and key(v1) == key(v1.model_copy())
    assert key(v1) != key(PlanVisual(visual_id="v2", type="flow", spec=SPEC_V2))
    demo = PlanVisual(visual_id="d1", type="demo", demo_ref=DemoRef(segment_id="x", start_s=0, end_s=1))
    assert key(demo) is None  # no recorded cast: never a cache hit

    pipeline = build_default_pipeline(config, storage, hooks, llm=llm_client.LLMClient(config, ScriptedLLM()))
    assert isinstance(pipeline, DefaultLessonPipeline) and pipeline.hooks is hooks

    monkeypatch.setattr(stages, "docker_available", lambda: True)
    recorder = visual_rerender_hooks(config, storage, kit=kit).record_demos.__self__.demo_recorder
    assert callable(recorder)  # re-render of existing courses re-records demos (Req 32.9)


# ------------------------------------------------------------------ narration and audio helpers


async def test_paced_assembly_stores_a_narration_timeline(tmp_path):
    storage = LocalFileStorage(tmp_path)
    doc = make_script()
    producer = VoiceProducer(FakeVoiceProvider(tone=True), storage, crossfade=False, pace=resolve_pace(),
                             paced_assembly=True)  # fmt: skip
    result = await producer.produce(doc, StockVoice(provider="fake", voice_id=FAKE_STOCK_VOICE_ID))

    timing = result.timing
    assert [s["id"] for s in timing["sections"]] == ["s1", "s2"] and "narration_timeline" in timing
    assert [s.section_id for s in narrated_sections(timing)] == ["s1", "s2"]
    narration = lesson_narration(timing, doc)
    assert [s.text for s in narration.sentences] == [s.text for s in narrated_sentences(doc)]
    assert [p.kind for p in narration.pauses] == ["sentence", "section"]


def test_legacy_timing_is_estimated_per_sentence():
    narration = lesson_narration(LEGACY_TIMING, make_script())
    s0, s1, s2 = narration.sentences
    assert narration.timing_source == "sentence" and narration.words == ()
    assert s0.start == 0.0 and s0.end == pytest.approx(s1.start) and s1.end == pytest.approx(5.0)
    assert s2.start == pytest.approx(5.4) and s2.end == pytest.approx(8.0)
    assert [p.kind for p in narration.pauses] == ["sentence", "section"]
    assert narration.pauses[1].seconds == pytest.approx(0.4)


def test_holds_insert_silence_and_shift_captions():
    holds = [SimpleNamespace(narration_at_s=0.5, seconds=0.2)]
    out = insert_holds(array("h", [1] * 10), 10, holds)
    assert list(out) == [1] * 5 + [0, 0] + [1] * 5
    assert held_time(0.5, holds) == pytest.approx(0.7)  # a start at the hold comes after it
    assert held_time(0.5, holds, end=True) == pytest.approx(0.5)  # an end at the hold does not move
    assert held_time(0.6, holds, end=True) == pytest.approx(0.8)


# ------------------------------------------------------------------ cost gate


class _StoppingMeter:
    def before_step(self, run_id, estimate_usd):
        raise BillingStopped("monthly cap reached", cap_name="billing.monthly_caps_usd.per_user")


class _PausingMeter:
    def before_step(self, run_id, estimate_usd):
        raise BillingPaused("reserved Credits used up", 3)


async def test_cost_gate_reports_the_limit_that_stops_a_revision():
    no_tracker = SimpleNamespace(usage=None)
    assert await visual_cost_gate(no_tracker, meter=_StoppingMeter(), run_id="r1").check(Decimal("0.01")) == (
        "billing.monthly_caps_usd.per_user"
    )
    assert await visual_cost_gate(no_tracker, meter=_PausingMeter(), run_id="r1").check(Decimal("0.01")) == (
        RESERVATION_LIMIT
    )
    tight = SimpleNamespace(usage=UsageTracker(ceiling_usd=Decimal("0.001")))
    assert await visual_cost_gate(tight).check(Decimal("1")) == RUN_BUDGET_LIMIT
    assert await visual_cost_gate(SimpleNamespace(usage=UsageTracker())).check(Decimal("1")) is None
