"""Pacing QA (task 16.14; Req 1.6, 1.10, 2.8, 3.1-3.7)."""

from __future__ import annotations

import asyncio
import copy
import json

import pytest

from ddi_ai.agents.qa_critic import QACritic, render_markdown, report_keys
from ddi_ai.config.schema import PacingSection
from ddi_ai.pacing.formulas import pace_adjusted_target
from ddi_ai.pacing.profile import resolve_pace
from ddi_ai.qa.pacing import (
    DURATION_GATE,
    PACING_GATE,
    PacingQA,
    check_pacing,
    evaluate_lesson,
    lesson_inputs_from_qa,
    pacing_qa_key,
    refresh_report,
    validate_max_lesson_minutes,
)
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.voice_engine.narration import NarrationTimeline, PauseTiming, SectionTiming, SentenceTiming

SLUG = "docker"
SLOW = resolve_pace().to_dict()
STANDARD = resolve_pace(PacingSection(profile="standard")).to_dict()
SR = 1000  # samples per second: sample counts read as milliseconds


def _timeline(pace: dict) -> dict:
    """Two sections, one sentence each: intro 130 words in 60 s, body 65 words in 30 s (130 wpm)."""
    return NarrationTimeline(
        sample_rate=SR,
        total_samples=91_200,
        sections=(
            SectionTiming("intro", 130, 60_000, 0, 60_000, SR),
            SectionTiming("body", 65, 30_000, 61_200, 91_200, SR),
        ),
        sentences=(
            SentenceTiming(0, "intro", "intro text", 130, 0, 60_000, SR),
            SentenceTiming(1, "body", "body text", 65, 61_200, 91_200, SR),
        ),
        words=(),
        pauses=(PauseTiming("section", 0, 60_000, 1_200, SR),),
        timing_source="sentence",
        pace=pace,
    ).to_dict()


def _lesson(pace: dict | None = SLOW, *, measured: float | None = 95.0) -> dict:
    """Slow target: narration 195/130*60 = 90 s + pauses 0.4*2 + 1.2 = 2 s + extra slide 1 + 1 s = 94 s."""
    data: dict = {
        "narration": _timeline(SLOW),
        "slides": [
            {"slide_id": "intro", "words": 10, "required_dwell_s": 61.0, "measured_s": 61.05},
            {"slide_id": "body", "words": 8, "required_dwell_s": 31.0, "measured_s": 31.0},
        ],
        "demos": [],
        "measured_duration_s": measured,
    }
    if pace is not None:
        data["pace"] = pace
    return data


@pytest.fixture
def storage(tmp_path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


def _save(storage, lesson_id: str, data: dict) -> None:
    storage.save(pacing_qa_key(SLUG, lesson_id), json.dumps(data).encode())


# ------------------------------------------------------------- per lesson


def test_report_row_has_profile_target_measured_deviation_result_mmss():
    row = evaluate_lesson("s01e01", _lesson()).to_dict()
    assert row["profile"] == "slow"
    assert (row["target_s"], row["target"]) == (94, "01:34")
    assert (row["measured_s"], row["measured"]) == (95.0, "01:35")
    assert row["deviation_pct"] == 1.1
    assert row["result"] == "pass"
    assert row["errors"] == [] and row["human_review"] is False


def test_duration_gate_fails_outside_15_percent():
    assert evaluate_lesson("l", _lesson(measured=108.1)).result == "pass"  # inclusive bound
    lesson = evaluate_lesson("l", _lesson(measured=120.0))
    assert lesson.result == "fail" and lesson.deviation_pct == 27.7
    majors = [f for f in lesson.findings() if f.gate == DURATION_GATE and f.severity == "major"]
    assert len(majors) == 1 and "01:34" in majors[0].message and "+27.7%" in majors[0].message


def test_target_uses_the_stored_snapshot_not_the_narration_or_config():
    data = _lesson(STANDARD, measured=81.0)  # narration.pace is still slow
    inputs, errors = lesson_inputs_from_qa(data)
    assert errors == []
    lesson = evaluate_lesson("l", data)
    # 195/150*60 = 78 + 0.25*2 + 0.8 = 1.3 + extra 2 = 81.3
    assert lesson.profile == "standard"
    assert lesson.target_s == pace_adjusted_target(inputs, STANDARD).target_s == 81
    assert lesson.result == "pass"


def test_pace_falls_back_to_the_narration_snapshot():
    assert evaluate_lesson("l", _lesson(pace=None)).profile == "slow"


def test_rate_warning_only_beyond_tolerance_and_never_fails():
    data = _lesson()
    data["narration"]["sections"][1]["rate"] = 150.0  # +15.4 %
    data["narration"]["sections"][0]["rate"] = 143.0  # exactly +10 %: no warning
    lesson = evaluate_lesson("l", data)
    assert [(w.kind, w.section_id, w.deviation_pct) for w in lesson.warnings] == [("rate_deviation", "body", 15.4)]
    gates = {g.gate: g for g in PacingQA((lesson,)).gates()}
    assert gates[PACING_GATE].passed
    msg = gates[PACING_GATE].findings[0].message
    assert gates[PACING_GATE].findings[0].severity == "minor"
    assert "body" in msg and "150.0" in msg and "130" in msg and "+15.4%" in msg


def test_not_measurable_section_is_a_warning():
    data = _lesson()
    data["narration"]["sections"].append(
        {"section_id": "outro", "words": 0, "spoken_s": 0.0, "rate": None, "measurable": False}
    )
    lesson = evaluate_lesson("l", data)
    assert [(w.kind, w.section_id) for w in lesson.warnings] == [("not_measurable", "outro")]
    assert PacingQA((lesson,)).gates()[0].passed


def test_dwell_failure_names_slide_and_shortfall():
    data = _lesson()
    data["slides"][1]["measured_s"] = 30.85  # 150 ms short
    data["slides"][0]["measured_s"] = 60.9  # exactly 100 ms short: within tolerance
    lesson = evaluate_lesson("l", data)
    assert [(f.slide_id, f.shortfall_s) for f in lesson.dwell_failures] == [("body", 0.15)]
    pacing = PacingQA((lesson,)).gates()[0]
    assert not pacing.passed
    assert "slide body" in pacing.findings[0].message and "0.15 s short" in pacing.findings[0].message


def test_invalid_dwell_record_fails_pacing_gate():
    data = _lesson()
    data["slides"][0]["measured_s"] = None
    pacing = PacingQA((evaluate_lesson("l", data),)).gates()[0]
    assert not pacing.passed and "measured_s None" in pacing.findings[0].message


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda d: d.pop("pace") and d["narration"].update(pace={}), "pace_profile: no recorded Pace_Profile"),
        (lambda d: d.update(pace={**SLOW, "speaking_rate_wpm": 200}), "speaking_rate_wpm: 200"),
        (lambda d: d.update(demos=[{"demo_id": "d1"}]), "demo d1: no paced duration"),
        (lambda d: d.update(measured_duration_s=None), "measured_duration_s: missing"),
        (lambda d: d["slides"].append({"slide_id": "x", "words": 1, "required_dwell_s": 4, "measured_s": 4}),
         "slide x: narration duration (narration_s) missing"),
        (lambda d: d.pop("narration"), "narration: no recorded narration timeline"),
    ],
)
def test_missing_or_invalid_input_fails_duration_gate_and_is_named(mutate, expected):
    data = copy.deepcopy(_lesson())
    mutate(data)
    lesson = evaluate_lesson("l", data)
    assert lesson.result == "fail"
    assert any(e.startswith(expected) for e in lesson.errors), lesson.errors
    duration = PacingQA((lesson,)).gates()[1]
    assert not duration.passed and expected in duration.findings[0].message


def test_explicit_slide_narration_s_is_used():
    data = _lesson()
    data["slides"] = [{"slide_id": "only", "words": 40, "required_dwell_s": 12.0, "measured_s": 12.0, "narration_s": 5.0}]
    lesson = evaluate_lesson("l", data, max_length_min=5)
    # extra slide time = max(4, 0.3*40, 5 + 1) - 5 = 7 -> 90 + 2 + 7
    assert lesson.target_s == 99


def test_overrun_flag_does_not_change_the_gate():
    data = _lesson(measured=994.0)
    data["demos"] = [{"demo_id": "d1", "paced_s": 900.0}]  # target 94 + 900 = 994 s > 15 min
    lesson = evaluate_lesson("l", data)
    assert lesson.result == "pass"
    assert lesson.human_review and lesson.overrun_min == 1.6
    assert "1.6 min" in lesson.review_reason
    duration = PacingQA((lesson,)).gates()[1]
    assert duration.passed and any("human review" in f.message for f in duration.findings)
    assert evaluate_lesson("l", data, max_length_min=20).overrun_min is None


def test_max_lesson_minutes_range():
    assert validate_max_lesson_minutes(5) == 5.0 and validate_max_lesson_minutes(60) == 60.0
    for bad in (4, 61, None, "15"):
        with pytest.raises(ValueError):
            validate_max_lesson_minutes(bad)


# ---------------------------------------------------------- course / critic


def test_no_pacing_data_reports_no_gates(storage):
    storage.save(f"courses/{SLUG}/videos/s01e01.mp4", b"x")
    assert not check_pacing(storage, SLUG).present


def test_rendered_lesson_without_pacing_data_fails(storage):
    _save(storage, "s01e01", _lesson())
    storage.save(f"courses/{SLUG}/videos/s01e02.mp4", b"x")
    result = check_pacing(storage, SLUG)
    assert [lp.lesson_id for lp in result.lessons] == ["s01e01", "s01e02"]
    assert result.lessons[1].errors == ("pacing QA data: missing or not a JSON object",)
    assert [lp.lesson_id for lp in check_pacing(storage, SLUG, lesson_ids=["s01e01"]).lessons] == ["s01e01"]


def test_qa_critic_registers_pacing_gates(storage):
    data = _lesson(measured=994.0)
    data["demos"] = [{"demo_id": "d1", "paced_s": 900.0}]
    _save(storage, "s01e01", data)
    report = asyncio.run(QACritic(storage, brand_kit=None).run(SLUG))
    assert [g.gate for g in report.gates] == [
        "coverage", "accuracy", "accessibility", "voice_fidelity", "pacing", "duration", "review"
    ]
    assert report.gate("duration").passed
    assert [r["lesson_id"] for r in report.pacing] == ["s01e01"]
    assert report.pacing[0]["target"] == "16:34"
    assert "pacing_overrun:s01e01" in [it.item for it in report.review_items]
    saved = json.loads(storage.read_bytes(report_keys(SLUG)[0]))
    assert saved["pacing"][0]["result"] == "pass"
    assert "## Lesson pacing" in render_markdown(report)


def test_refresh_after_rerender_replaces_earlier_values(storage):
    _save(storage, "s01e01", _lesson())
    first = asyncio.run(QACritic(storage, brand_kit=None).run(SLUG))
    assert first.pacing[0]["profile"] == "slow" and first.pacing[0]["target"] == "01:34"

    # Re-rendered under the standard profile, now also over the maximum length.
    data = _lesson(STANDARD, measured=981.0)
    data["demos"] = [{"demo_id": "d1", "paced_s": 900.0}]
    _save(storage, "s01e01", data)
    report = refresh_report(storage, SLUG)
    assert report is not None
    assert [g.gate for g in report.gates].count(DURATION_GATE) == 1
    assert report.pacing[0]["profile"] == "standard" and report.pacing[0]["target"] == "16:21"
    assert "pacing_overrun:s01e01" in [it.item for it in report.review_items]
    assert not report.gate("review").passed and not report.publish_allowed
    saved = json.loads(storage.read_bytes(report_keys(SLUG)[0]))
    assert saved["pacing"][0]["profile"] == "standard"


def test_refresh_without_report_is_a_no_op(storage):
    assert refresh_report(storage, SLUG) is None
