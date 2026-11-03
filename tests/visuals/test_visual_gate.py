"""Visual_Gate evaluation and QA_Critic registration (task 18.11; Req 32.1-32.4, 32.7, 32.13)."""

from __future__ import annotations

import asyncio
import copy
import json

import pytest

from ddi_ai.agents.qa_critic import QACritic, render_markdown
from ddi_ai.pacing.profile import resolve_pace
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.visuals.framecheck import CHECKED_KINDS, FrameCheck, framecheck_key
from ddi_ai.visuals.gate import (
    CARD_SPAN,
    DESCRIPTION,
    FRAME_DIFF,
    LABEL_MISMATCH,
    MISSING_FRAME_CHECKS,
    MISSING_PLAN,
    MISSING_TIMELINE,
    SPEC_INVALID,
    STATIC_INTERVAL,
    VISUAL_GATE,
    VISUAL_ON_SCREEN,
    check_visuals,
    evaluate,
    plan_key,
    timeline_key,
)
from ddi_ai.visuals.planner import PlanBeat, PlanVisual, VisualPlan
from ddi_ai.visuals.spec.model import BuildStep, Category, DiagramModel, Element
from ddi_ai.visuals.timeline import PlannedBeat, PlannedVisual, TimelinePlan, schedule
from ddi_ai.voice_engine.narration import NarrationTimeline, SentenceTiming, WordStart

SLUG = "docker"


def _ev(t: float, kind: str, vid: str, beat: str) -> dict:
    return {"t": t, "kind": kind, "visual_id": vid, "beat_id": beat, "area": None, "target": None,
            "action": None, "presentation_only": False}  # fmt: skip


def _timeline() -> dict:
    """b1 0-4.8 s on diagram v1, b2 5-10 s on demo v2; longest Static_Interval 2.5 s."""
    return {
        "timing_source": "word",
        "max_static_interval_s": 6.0,
        "narrated_span": [0.0, 10.0],
        "duration_s": 10.0,
        "beats": [
            {"beat_id": "b1", "narration_start_s": 0.0, "narration_end_s": 4.8, "visual_id": "v1",
             "visual_type": "architecture", "appear_s": 0.0, "leave_s": 5.0, "build_steps_s": [0.0, 2.0],
             "timing_source": "word"},
            {"beat_id": "b2", "narration_start_s": 5.0, "narration_end_s": 10.0, "visual_id": "v2",
             "visual_type": "demo", "appear_s": 5.0, "leave_s": 10.0, "build_steps_s": [],
             "timing_source": "word"},
        ],  # fmt: skip
        "events": [
            _ev(0.0, "visual_appear", "v1", "b1"),
            _ev(2.0, "build_step", "v1", "b1"),
            _ev(4.0, "highlight_move", "v1", "b1"),
            _ev(5.0, "visual_appear", "v2", "b2"),
            _ev(7.5, "zoom", "v2", "b2"),
            _ev(10.0, "visual_leave", "v2", "b2"),
        ],
        "spans": [
            {"kind": "visual", "start": 0.0, "end": 5.0, "visual_id": "v1"},
            {"kind": "demo", "start": 5.0, "end": 10.0, "visual_id": "v2"},
        ],
        "holds": [],
        "slides": [],
        "issues": [],
        "longest_static_interval_s": 2.5,
    }


def _plan() -> dict:
    return {
        "lesson_id": "s01e01",
        "beats": [
            {"beat_id": "b1", "sentences": [0], "demoable": False, "reason": "Explains parts.",
             "visual": {"visual_id": "v1", "type": "architecture", "spec": "...", "demo_ref": None},
             "description": "A Service diagram."},
            {"beat_id": "b2", "sentences": [1], "demoable": True, "reason": "Runs a command.",
             "visual": {"visual_id": "v2", "type": "demo", "spec": None,
                        "demo_ref": {"segment_id": "d1", "start_s": 0.0, "end_s": 5.0}},
             "description": None},
        ],  # fmt: skip
        "failures": [],
        "demo_fallbacks": [],
        "label_mismatches": [],
    }


def _checks(timeline: dict) -> list[dict]:
    return [
        FrameCheck(e["t"], e["kind"], True, e["visual_id"], e["beat_id"], diff=30.0).to_dict()
        for e in timeline["events"] if e["kind"] in CHECKED_KINDS
    ]  # fmt: skip


def _run(timeline: dict | None = None, plan: dict | None = None, checks: list | None = None):
    tl = _timeline() if timeline is None else timeline
    return evaluate("s01e01", tl, _plan() if plan is None else plan, _checks(tl) if checks is None else checks)


# ---------------------------------------------------------------- passing lesson


def test_complete_lesson_passes_with_coverage_numbers() -> None:
    r = _run()
    assert r.passed and r.result == "pass"
    assert (r.beats, r.beats_on_screen, r.coverage_pct, r.longest_static_s, r.label_mismatches) == (
        2, 2, 100.0, 2.5, 0
    )
    assert r.failures == () and r.missing == ()
    assert [f.severity for f in r.findings()] == ["minor"]
    assert "2 of 2 beats" in r.findings()[0].message and "100.0%" in r.findings()[0].message


def test_accepts_model_objects() -> None:
    plan = VisualPlan.model_validate(_plan())
    tl = _timeline()
    checks = [FrameCheck(c["t"], c["kind"], True) for c in _checks(tl)]
    assert evaluate("s01e01", tl, plan, checks).passed


# ---------------------------------------------------------------- the six conditions


def test_late_visual_fails_on_screen_and_lowers_coverage() -> None:
    tl = _timeline()
    tl["beats"][0]["leave_s"] = 5.4
    tl["beats"][1]["appear_s"] = 5.4
    tl["events"][3]["t"] = 5.4
    tl["spans"] = [
        {"kind": "visual", "start": 0.0, "end": 5.4, "visual_id": "v1"},
        {"kind": "demo", "start": 5.4, "end": 10.0, "visual_id": "v2"},
    ]
    r = _run(tl)
    assert not r.passed and r.beats_on_screen == 1
    assert [(f.beat_id, f.condition, f.start, f.end) for f in r.failures] == [
        ("b2", VISUAL_ON_SCREEN, "00:05.0", "00:10.0")
    ]
    assert "0.40 s after the beat's first word" in r.failures[0].reason
    assert r.coverage_pct == 96.0


def test_gap_in_the_visual_fails_on_screen() -> None:
    tl = _timeline()
    tl["spans"] = [
        {"kind": "visual", "start": 0.0, "end": 2.0, "visual_id": "v1"},
        {"kind": "blank", "start": 2.0, "end": 3.0, "visual_id": None},
        {"kind": "visual", "start": 3.0, "end": 5.0, "visual_id": "v1"},
        {"kind": "demo", "start": 5.0, "end": 10.0, "visual_id": "v2"},
    ]
    r = _run(tl)
    assert [(f.beat_id, f.condition) for f in r.failures] == [("b1", VISUAL_ON_SCREEN)]
    assert "from 00:02.0 to 00:03.0" in r.failures[0].reason
    assert r.coverage_pct == 90.0


def test_long_static_interval_fails_the_beats_it_spans() -> None:
    tl = _timeline()
    tl["max_static_interval_s"] = 2.0
    r = _run(tl)
    assert [(f.beat_id, f.condition, f.start, f.end) for f in r.failures] == [
        ("b2", STATIC_INTERVAL, "00:05.0", "00:07.5"),
        ("b2", STATIC_INTERVAL, "00:07.5", "00:10.0"),
    ]
    assert r.longest_static_s == 2.5
    assert r.coverage_pct == 50.0  # time inside a too-long Static_Interval is not covered


def test_long_section_card_fails_even_with_changes_inside() -> None:
    tl = _timeline()
    tl["narrated_span"] = [0.0, 14.0]
    tl["beats"][1].update(narration_start_s=12.0, narration_end_s=14.0, appear_s=12.0, leave_s=14.0)
    tl["events"] = [
        _ev(0.0, "visual_appear", "v1", "b1"), _ev(2.0, "build_step", "v1", "b1"),
        _ev(4.0, "highlight_move", "v1", "b1"), _ev(5.0, "zoom", "v1", "b1"), _ev(7.0, "zoom", "v1", "b1"),
        _ev(9.5, "zoom", "v1", "b1"), _ev(12.0, "visual_appear", "v2", "b2"), _ev(14.0, "visual_leave", "v2", "b2"),
    ]  # fmt: skip
    tl["spans"] = [
        {"kind": "visual", "start": 0.0, "end": 5.0, "visual_id": "v1"},
        {"kind": "section_card", "start": 5.0, "end": 12.0, "visual_id": None},
        {"kind": "demo", "start": 12.0, "end": 14.0, "visual_id": "v2"},
    ]
    r = _run(tl)
    assert [(f.beat_id, f.condition, f.start, f.end) for f in r.failures] == [
        ("b1", CARD_SPAN, "00:05.0", "00:12.0")
    ]


def test_label_mismatch_fails_the_beat_showing_the_visual() -> None:
    plan = _plan()
    plan["label_mismatches"] = [{"label": "Gamma", "visual_id": "v1", "beat_id": None, "timestamp": "00:02.0"}]
    r = _run(plan=plan)
    assert r.label_mismatches == 1
    assert [(f.beat_id, f.condition, f.start, f.end) for f in r.failures] == [
        ("b1", LABEL_MISMATCH, "00:00.0", "00:04.8")
    ]
    assert "'Gamma'" in r.failures[0].reason and "00:02.0" in r.failures[0].reason


def test_planner_failures_fail_their_beats() -> None:
    plan = _plan()
    plan["beats"][1]["visual"] = None
    plan["failures"] = [
        {"beat_id": "b2", "reason": "spec_invalid_after_regeneration", "detail": "line 3: unknown element x"},
        {"beat_id": "b1", "reason": "not_different_from_previous", "detail": "same Visual"},
    ]
    r = _run(plan=plan)
    assert [(f.beat_id, f.condition) for f in r.failures] == [("b1", VISUAL_ON_SCREEN), ("b2", SPEC_INVALID)]
    assert r.failing_beats == ["b1", "b2"]
    assert r.beats == 2 and r.beats_on_screen == 1
    assert "unknown element x" in r.failures[1].reason


def test_unmapped_beat_without_failure_record_fails() -> None:
    plan = _plan()
    plan["beats"][1]["visual"] = None
    r = _run(plan=plan)
    assert [(f.beat_id, f.condition) for f in r.failures] == [("b2", VISUAL_ON_SCREEN)]


def test_missing_description_fails_diagram_beats_only() -> None:
    plan = _plan()
    plan["beats"][0]["description"] = "  "
    r = _run(plan=plan)
    assert [(f.beat_id, f.condition) for f in r.failures] == [("b1", DESCRIPTION)]


def test_invisible_change_fails_frame_diff() -> None:
    tl = _timeline()
    checks = _checks(tl)
    checks[1].update(passed=False, diff=0.1, reason="no frame within ±100 ms differs")
    r = _run(tl, checks=checks)
    assert [(f.beat_id, f.condition, f.start, f.end) for f in r.failures] == [
        ("b1", FRAME_DIFF, "00:01.9", "00:02.1")
    ]
    assert r.frame_checks == 3


def test_failure_findings_are_major_with_timestamps() -> None:
    tl = _timeline()
    tl["max_static_interval_s"] = 2.0
    r = _run(tl)
    majors = [f for f in r.findings() if f.severity == "major"]
    assert len(majors) == 2 and all(f.gate == VISUAL_GATE and f.item == "s01e01" for f in majors)
    assert "beat b2 00:05.0-00:07.5 [static_interval]" in majors[0].message
    row = r.to_dict()
    assert row["result"] == "fail" and row["failing_beats"][0]["start"] == "00:05.0"


# ---------------------------------------------------------------- missing QA data (Req 32.13)


def _drop(path: tuple, data: dict) -> dict:
    data = copy.deepcopy(data)
    target = data
    for key in path[:-1]:
        target = target[key]
    del target[path[-1]]
    return data


@pytest.mark.parametrize(
    ("timeline", "plan", "checks", "named"),
    [
        (None, _plan(), [], MISSING_TIMELINE),
        (_timeline(), None, _checks(_timeline()), MISSING_PLAN),
        (_timeline(), _plan(), None, MISSING_FRAME_CHECKS),
        (_drop(("beats",), _timeline()), _plan(), [], "timeline.beats"),
        (_drop(("spans",), _timeline()), _plan(), _checks(_timeline()), "timeline.spans"),
        (_drop(("events",), _timeline()), _plan(), _checks(_timeline()), "timeline.events"),
        (_drop(("narrated_span",), _timeline()), _plan(), _checks(_timeline()), "timeline.narrated_span"),
        (_drop(("max_static_interval_s",), _timeline()), _plan(), _checks(_timeline()),
         "timeline.max_static_interval_s"),
        (_drop(("beats", 0, "appear_s"), _timeline()), _plan(), _checks(_timeline()),
         "render record #1 (beat b1): appear_s"),
        (_timeline(), _drop(("label_mismatches",), _plan()), _checks(_timeline()), "Visual_Plan.label_mismatches"),
        (_timeline(), _drop(("failures",), _plan()), _checks(_timeline()), "Visual_Plan.failures"),
        (_timeline(), _drop(("beats",), _plan()), _checks(_timeline()), "Visual_Plan.beats"),
        (_timeline(), _plan(), _checks(_timeline())[:1], "frame-diff result for build_step at 00:02.0"),
        (_timeline(), _plan(), "not json", MISSING_FRAME_CHECKS),
    ],
)  # fmt: skip
def test_missing_qa_data_fails_and_is_named(timeline, plan, checks, named) -> None:
    r = evaluate("s01e01", timeline, plan, checks)
    assert not r.passed
    assert any(named in m for m in r.missing), r.missing
    assert any(named in f.message for f in r.findings() if f.severity == "major")


# ---------------------------------------------------------------- real schedule


SR = 1000


def _sentence(index: int, words: int, start_ms: int, end_ms: int) -> SentenceTiming:
    return SentenceTiming(index, "intro", " ".join(f"w{k}" for k in range(words)), words, start_ms, end_ms, SR)


def test_schedule_qa_data_and_visual_plan_pass_the_gate() -> None:
    sentences = [_sentence(0, 6, 0, 3000), _sentence(1, 6, 3400, 6400), _sentence(2, 6, 6800, 9800)]
    words = [WordStart(s.index, k, f"w{k}", s.start_sample + k * 500, SR) for s in sentences for k in range(s.words)]
    narration = NarrationTimeline(sample_rate=SR, total_samples=9800, sections=(), sentences=tuple(sentences),
                                  words=tuple(words), pauses=(), timing_source="word")  # fmt: skip
    model = DiagramModel(
        visual_type="architecture", visual_id="v1", categories=(Category("svc", "Service"),),
        elements=(Element("a", "svc", "Alpha"), Element("b", "svc", "Beta")),
        steps=(BuildStep("show", "a", "b1", 0), BuildStep("show", "b", "b1", 8)),
    )  # fmt: skip
    plan_tl = TimelinePlan(
        beats=(PlannedBeat("b1", (0, 1), "v1"), PlannedBeat("b2", (2,), "v2")),
        visuals=(PlannedVisual.from_model(model), PlannedVisual.demo("v2")),
    )
    sched = schedule(plan_tl, narration, resolve_pace())
    plan = VisualPlan(lesson_id="s01e01", beats=[
        PlanBeat(beat_id="b1", sentences=[0, 1], demoable=False, reason="Explains.",
                 visual=PlanVisual(visual_id="v1", type="architecture", spec="..."), description="A Service diagram."),
        PlanBeat(beat_id="b2", sentences=[2], demoable=True, reason="Runs it.",
                 visual=PlanVisual(visual_id="v2", type="demo")),
    ])  # fmt: skip
    data = json.loads(json.dumps(sched.qa_data()))
    checks = [FrameCheck(e["t"], e["kind"], True) for e in data["events"] if e["kind"] in CHECKED_KINDS]
    r = evaluate("s01e01", sched, plan, checks)
    assert r.passed, [f.message for f in r.failures] + list(r.missing)
    assert (r.beats, r.beats_on_screen, r.coverage_pct) == (2, 2, 100.0)
    assert evaluate("s01e01", data, plan.model_dump(), [c.to_dict() for c in checks]).passed


# ---------------------------------------------------------------- course / QA_Critic


@pytest.fixture
def storage(tmp_path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


def _store(storage: LocalFileStorage, lesson_id: str, *, checks: bool = True) -> None:
    tl = _timeline()
    storage.save(timeline_key(SLUG, lesson_id), json.dumps(tl).encode())
    storage.save(plan_key(SLUG, lesson_id), json.dumps(_plan()).encode())
    if checks:
        storage.save(framecheck_key(SLUG, lesson_id), json.dumps({"checks": _checks(tl)}).encode())


def test_no_visual_qa_data_reports_no_gate(storage) -> None:
    storage.save(f"courses/{SLUG}/videos/s01e01.mp4", b"x")
    assert not check_visuals(storage, SLUG).present
    report = asyncio.run(QACritic(storage, brand_kit=None).run(SLUG, write=False))
    assert VISUAL_GATE not in [g.gate for g in report.gates] and report.visuals == []


def test_rendered_lesson_without_visual_data_fails(storage) -> None:
    _store(storage, "s01e01")
    storage.save(f"courses/{SLUG}/videos/s01e02.mp4", b"x")
    result = check_visuals(storage, SLUG)
    assert [r.lesson_id for r in result.lessons] == ["s01e01", "s01e02"]
    assert result.lessons[0].passed
    assert {MISSING_TIMELINE, MISSING_PLAN, MISSING_FRAME_CHECKS} <= set(result.lessons[1].missing)
    assert not result.gate().passed
    assert [r.lesson_id for r in check_visuals(storage, SLUG, lesson_ids=["s01e01"]).lessons] == ["s01e01"]


def test_frame_checker_runs_when_no_results_are_stored(storage) -> None:
    _store(storage, "s01e01", checks=False)
    seen = []

    def checker(slug, lesson_id, events):
        seen.append((slug, lesson_id, len(events)))
        return [FrameCheck(e["t"], e["kind"], True) for e in events if e["kind"] in CHECKED_KINDS]

    assert not check_visuals(storage, SLUG).lessons[0].passed  # no results and no checker
    assert check_visuals(storage, SLUG, frame_checker=checker).lessons[0].passed
    assert seen == [(SLUG, "s01e01", 6)]


def test_qa_critic_registers_the_visual_gate(storage) -> None:
    _store(storage, "s01e01")
    report = asyncio.run(QACritic(storage, brand_kit=None).run(SLUG, write=False))
    names = [g.gate for g in report.gates]
    assert names == ["coverage", "accuracy", "accessibility", "voice_fidelity", VISUAL_GATE, "review"]
    assert report.gate(VISUAL_GATE).passed
    assert report.visuals[0]["visual_coverage_pct"] == 100.0
    assert "## Lesson visuals" in render_markdown(report)


def test_failing_visual_gate_blocks_publishing(storage) -> None:
    tl = _timeline()
    tl["max_static_interval_s"] = 2.0
    storage.save(timeline_key(SLUG, "s01e01"), json.dumps(tl).encode())
    storage.save(plan_key(SLUG, "s01e01"), json.dumps(_plan()).encode())
    storage.save(framecheck_key(SLUG, "s01e01"), json.dumps(_checks(tl)).encode())
    report = asyncio.run(QACritic(storage, brand_kit=None).run(SLUG, write=False))
    assert not report.gate(VISUAL_GATE).passed and not report.publish_allowed
    assert f"{VISUAL_GATE}: gate failed" in report.blocking_reasons
    assert "00:05.0-00:07.5" in render_markdown(report)
