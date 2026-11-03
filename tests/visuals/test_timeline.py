"""Unit tests for timeline scheduling and Static_Intervals (task 18.8; Req 29.4-29.8, 29.10)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from ddi_ai.config.schema import VisualsSection
from ddi_ai.pacing.profile import resolve_pace
from ddi_ai.visuals.beats import Beat
from ddi_ai.visuals.labels import check_labels, diagram_labels
from ddi_ai.visuals.spec.model import BuildStep, Category, DiagramModel, Element
from ddi_ai.visuals.timeline import (
    PlannedBeat,
    PlannedVisual,
    RenderEvent,
    Span,
    TimelineError,
    TimelinePlan,
    long_card_spans,
    round_tenth,
    schedule,
    static_intervals,
    static_violations,
)
from ddi_ai.voice_engine.narration import NarrationTimeline, SentenceTiming, WordStart

SR = 1000  # samples per second: sample counts read as milliseconds
PACE = resolve_pace()  # slow: min_slide_dwell_s 4.0, reading_s_per_word 0.3


def _sentence(index: int, words: int, start_ms: int, end_ms: int) -> SentenceTiming:
    text = " ".join(f"w{k}" for k in range(words))
    return SentenceTiming(index, "intro", text, words, start_ms, end_ms, SR)


def _words(s: SentenceTiming, step_ms: int = 500) -> list[WordStart]:
    return [WordStart(s.index, k, f"w{k}", s.start_sample + k * step_ms, SR) for k in range(s.words)]


def _narration(sentences: list[SentenceTiming], source: str = "word", drop: int = 0) -> NarrationTimeline:
    words = [w for s in sentences for w in _words(s)] if source == "word" else []
    if drop:
        words = words[:-drop]
    return NarrationTimeline(
        sample_rate=SR,
        total_samples=sentences[-1].end_sample,
        sections=(),
        sentences=tuple(sentences),
        words=tuple(words),
        pauses=(),
        timing_source=source,  # type: ignore[arg-type]
    )


# s0 0-3 s, s1 3.4-6.4 s, s2 6.8-9.8 s; six words each, one every 0.5 s.
SENTENCES = [_sentence(0, 6, 0, 3000), _sentence(1, 6, 3400, 6400), _sentence(2, 6, 6800, 9800)]

MODEL = DiagramModel(
    visual_type="architecture",
    visual_id="v1",
    categories=(Category("svc", "Service"),),
    elements=(Element("a", "svc", "Alpha"), Element("b", "svc", "Beta")),
    steps=(BuildStep("show", "a", "b1", 0), BuildStep("show", "b", "b1", 8)),  # word 8 = s1 word 2
)
V1 = PlannedVisual.from_model(MODEL)
DEMO = PlannedVisual.demo("v2")
PLAN = TimelinePlan(
    beats=(PlannedBeat("b1", (0, 1), "v1"), PlannedBeat("b2", (2,), "v2")),
    visuals=(V1, DEMO),
)


def _gaps_ok(sched) -> bool:
    return all(not i.exceeds(sched.max_static_interval_s) for i in sched.static_intervals())


# ---------------------------------------------------------------- sync and dwell


def test_visuals_and_build_steps_follow_word_timings() -> None:
    sched = schedule(PLAN, _narration(SENTENCES), PACE)
    b1, b2 = sched.records
    assert b1.appear_s == 0.0 and b1.narration_start_s == 0.0
    assert b1.build_steps_s == pytest.approx((0.0, 4.4))
    assert b1.timing_source == "word"
    assert [e.kind for e in sched.events] == ["visual_appear", "build_step", "build_step", "visual_appear",
                                              "visual_leave"]  # fmt: skip
    assert sched.issues == ()


def test_dwell_hold_delays_later_narration() -> None:
    sched = schedule(PLAN, _narration(SENTENCES), PACE)
    # v1: 3 label words, narration 6.4 s -> required dwell max(4, 0.9, 7.4) = 7.4 s -> 1.0 s hold.
    (hold,) = sched.holds
    assert (hold.visual_id, hold.beat_id) == ("v1", "b1")
    assert hold.narration_at_s == pytest.approx(6.4) and hold.seconds == pytest.approx(1.0)
    b1, b2 = sched.records
    assert b1.leave_s == pytest.approx(7.8) == b2.appear_s
    assert b2.narration_start_s == pytest.approx(7.8) and b2.narration_end_s == pytest.approx(10.8)
    (slide,) = sched.slides  # demo segments get no slide record and no hold
    assert slide.required_dwell_s == pytest.approx(7.4)
    assert slide.measured_s >= slide.required_dwell_s - 0.1
    assert sched.narrated_span == pytest.approx((0.0, 10.8))
    assert sched.duration_s == pytest.approx(10.8)


def test_sentence_timings_place_steps_at_sentence_start() -> None:
    sched = schedule(PLAN, _narration(SENTENCES, source="sentence"), PACE)
    assert sched.records[0].build_steps_s == pytest.approx((0.0, 3.4))
    assert sched.records[0].timing_source == "sentence"
    assert sched.timing_source == "sentence"


def test_missing_word_alignment_falls_back_to_sentence() -> None:
    # Drop the alignment of s1's last word: beat word 11 = s1 word 5 has no word timing.
    plan = TimelinePlan(
        beats=(PlannedBeat("b1", (0, 1), "v1"),),
        visuals=(PlannedVisual("v1", "flow", (BuildStep("show", "a", "b1", 11),), ("A",), ("a",)),),
    )
    sched = schedule(plan, _narration(SENTENCES[:2], drop=1), PACE)
    assert sched.records[0].build_steps_s == pytest.approx((3.4,))
    assert sched.records[0].timing_source == "sentence"


def test_reused_visual_without_change_at_beat_start_is_reported() -> None:
    def plan(word: int | None) -> TimelinePlan:
        steps = [BuildStep("show", "a", "b1", 0)]
        if word is not None:
            steps.append(BuildStep("show", "b", "b2", word))
        visual = PlannedVisual("v1", "flow", tuple(steps), ("A", "B"), ("a", "b"))
        return TimelinePlan((PlannedBeat("b1", (0,), "v1"), PlannedBeat("b2", (1,), "v1")), (visual,))

    narration = _narration(SENTENCES[:2])
    assert schedule(plan(0), narration, PACE).issues == ()
    (late,) = schedule(plan(3), narration, PACE).issues  # 1.5 s after b2's first word
    assert late.beat_id == "b2" and "after the beat's first word" in late.reason
    (none,) = schedule(plan(None), narration, PACE).issues
    assert none.beat_id == "b2" and "no Build_Step" in none.reason
    # One run: a single hold after the run's last word.
    assert len(schedule(plan(0), narration, PACE).holds) == 1


# ---------------------------------------------------------------- static limit


def _long_plan(visual: PlannedVisual) -> tuple[TimelinePlan, NarrationTimeline]:
    narration = _narration([_sentence(0, 4, 0, 20_000)], source="sentence")
    return TimelinePlan((PlannedBeat("b1", (0,), visual.visual_id),), (visual,)), narration


def test_motion_events_keep_gaps_within_limit() -> None:
    plan, narration = _long_plan(PlannedVisual("v1", "flow", (), ("A", "B"), ("a", "b")))
    sched = schedule(plan, narration, PACE)
    motion = [e for e in sched.events if e.presentation_only]
    assert motion and all(e.kind == "highlight_move" for e in motion)
    assert [e.target for e in motion] == ["a", "b", "a"]  # existing elements only
    assert all(e.beat_id == "b1" and e.visual_id == "v1" for e in motion)
    assert _gaps_ok(sched) and sched.static_violations() == ()


def test_configured_limit_is_used() -> None:
    plan, narration = _long_plan(PlannedVisual("v1", "flow", (), ("A",), ("a",)))
    sched = schedule(plan, narration, PACE, visuals=VisualsSection(max_static_interval_s=3.0))
    assert sched.max_static_interval_s == 3.0
    assert max(i.length_s for i in sched.static_intervals()) <= 3.0
    kinds = [e.kind for e in sched.events if e.presentation_only]
    assert kinds[0] == "highlight_move" and set(kinds[1:]) <= {"zoom", "pan"}


def test_demo_gets_zoom_and_pan_without_hold() -> None:
    plan, narration = _long_plan(PlannedVisual.demo("d1"))
    sched = schedule(plan, narration, PACE)
    motion = [e for e in sched.events if e.presentation_only]
    assert {e.kind for e in motion} == {"zoom", "pan"} and all(e.target is None for e in motion)
    assert sched.holds == () and sched.slides == ()
    assert sched.spans == (Span("demo", 0.0, 20.0, "d1"),)
    assert _gaps_ok(sched)


# ---------------------------------------------------------------- pure static intervals


def test_static_intervals_ignore_excluded_kinds_and_outside_events() -> None:
    events = [
        RenderEvent(1.0, "build_step"),
        RenderEvent(2.0, "caption_cue"),
        RenderEvent(3.0, "background_motion"),
        RenderEvent(3.5, "progress"),
        RenderEvent(4.04, "zoom"),
        RenderEvent(4.04, "highlight_move"),
        RenderEvent(-1.0, "build_step"),
        RenderEvent(20.0, "visual_appear"),
    ]
    intervals = static_intervals(events, (0.0, 10.0))
    assert [(i.start, i.end) for i in intervals] == [(0.0, 1.0), (1.0, 4.04), (4.04, 10.0)]
    assert [i.length_s for i in intervals] == [1.0, 3.0, 6.0]
    assert static_violations(events, (0.0, 10.0), 6.0) == ()
    assert [i.end for i in static_violations(events, (0.0, 10.0), 5.9)] == [10.0]
    assert static_intervals(events, (5.0, 5.0)) == ()
    assert static_intervals([], (0.0, 2.5))[0].length_s == 2.5


def test_round_tenth_rounds_half_up() -> None:
    assert (round_tenth(0.05), round_tenth(0.25), round_tenth(6.04), round_tenth(6.05)) == (0.1, 0.3, 6.0, 6.1)


def test_long_card_spans_merge_adjacent_cards() -> None:
    spans = [Span("title", 0, 3), Span("blank", 3, 5), Span("visual", 5, 9, "v1"), Span("section_card", 9, 12)]
    (long,) = long_card_spans(spans, (1.0, 11.0), 3.0)
    assert (long.start, long.end, long.length_s) == (1.0, 5.0, 4.0)


# ---------------------------------------------------------------- clock, records, rendered


def test_clock_supplies_label_timestamps() -> None:
    sched = schedule(PLAN, _narration(SENTENCES), PACE)
    (mismatch,) = check_labels("v1", diagram_labels(MODEL), ["Alpha service"], sched.clock)
    assert mismatch.label == "Beta" and mismatch.at_s == pytest.approx(4.4)
    assert sched.clock("b2", 0) == pytest.approx(7.8)  # after v1's hold


def test_qa_data_is_json_with_beat_records() -> None:
    data = json.loads(json.dumps(schedule(PLAN, _narration(SENTENCES), PACE).qa_data()))
    assert data["beats"][0] == {
        "beat_id": "b1", "narration_start_s": 0.0, "narration_end_s": 6.4, "visual_id": "v1",
        "visual_type": "architecture", "appear_s": 0.0, "leave_s": 7.8, "build_steps_s": [0.0, 4.4],
        "timing_source": "word",
    }  # fmt: skip
    assert data["slides"][0]["slide_id"] == "v1"


def test_planned_beat_from_beat() -> None:
    beat = Beat("intro.b1", "intro", (0, 1), "w0 w1")
    assert PlannedBeat.from_beat(beat, "v1") == PlannedBeat("intro.b1", (0, 1), "v1")


@pytest.mark.parametrize(
    ("plan", "match"),
    [
        (TimelinePlan((PlannedBeat("b1", (0,), "nope"),), (V1,)), "unknown Visual"),
        (TimelinePlan((PlannedBeat("b1", (0,), "v1"),), (PlannedVisual("v1", "flow", (BuildStep("show", "a", "b1", 99),)),)),
         "past the beat"),  # fmt: skip
        (TimelinePlan((PlannedBeat("b1", (0,), "v2"), PlannedBeat("b2", (1,), "v1")),
                      (PlannedVisual("v1", "flow", (BuildStep("show", "a", "b1", 0),)), DEMO)), "which shows Visual"),  # fmt: skip
        (TimelinePlan((PlannedBeat("b1", (7,), "v2"),), (DEMO,)), "sentence 7"),
        (TimelinePlan((), (DEMO,)), "no beats"),
    ],
)
def test_invalid_plans_raise(plan: TimelinePlan, match: str) -> None:
    with pytest.raises(TimelineError, match=match):
        schedule(plan, _narration(SENTENCES), PACE)


def test_out_of_range_static_limit_is_rejected() -> None:
    with pytest.raises(TimelineError, match="visuals.max_static_interval_s"):
        schedule(PLAN, _narration(SENTENCES), PACE, visuals=SimpleNamespace(max_static_interval_s=1.0))


def test_rendered_visuals_give_areas_and_transitions(tmp_path: Path) -> None:
    from ddi_ai.brand.kit import load_brand_kit
    from ddi_ai.video_pipeline.slides import SlideStyle
    from ddi_ai.visuals.layout import LayoutSettings, TextMeasurer
    from ddi_ai.visuals.palette import lesson_palette
    from ddi_ai.visuals.renderer import render_visual

    kit = load_brand_kit()
    style = SlideStyle.from_kit(kit)
    palette = lesson_palette(kit, None, {MODEL.visual_id: MODEL.categories})
    rendered = render_visual(MODEL, palette, kit, style=style, settings=LayoutSettings(width=1280, height=720),
                             measurer=TextMeasurer(style.fonts), icons_dir=tmp_path)  # fmt: skip
    sched = schedule(PLAN, _narration(SENTENCES), PACE, rendered={"v1": rendered})
    appear, _, step_b = sched.events[:3]
    assert appear.area == rendered.layout.region
    assert step_b.area == rendered.layout.element("b").rect
    assert [t.start_ms for t in sched.transitions["v1"]] == [0, 4400]
    assert sched.events[3].area is None  # demo Visuals are not rendered diagrams
