"""Example tests for ``ddi_ai.pacing.formulas`` (Req 1.5, 1.6, 1.10, 2.3, 2.4, 3.2-3.6)."""

from __future__ import annotations

import math

import pytest

from ddi_ai.pacing import resolve_pace
from ddi_ai.pacing.formulas import (
    DemoTiming,
    LessonInputs,
    SlideText,
    SlideTiming,
    deviation_pct,
    duration_gate,
    dwell_shortfall,
    format_mmss,
    onscreen_words,
    overrun_minutes,
    pace_adjusted_target,
    parse_mmss,
    rate_warning,
    required_dwell,
    speaking_rate,
)

SLOW = resolve_pace()  # Req 1.1: default profile is slow (130 wpm, 0.4/1.2 s pauses, 4 s dwell, 0.3 s/word)


# ------------------------------------------------------------ speaking rate


def test_speaking_rate_rounds_to_one_decimal():
    assert speaking_rate(130, 60.0) == 130.0
    assert speaking_rate(100, 45.0) == 133.3  # 100 / 0.75 min


@pytest.mark.parametrize("words, spoken", [(0, 10.0), (10, 0.0), (0, 0), (10, math.inf)])
def test_speaking_rate_not_measurable(words, spoken):
    assert speaking_rate(words, spoken) is None


def test_speaking_rate_rejects_negative_inputs():
    with pytest.raises(ValueError):
        speaking_rate(-1, 10.0)
    with pytest.raises(ValueError):
        speaking_rate(10, -1.0)


def test_rate_warning_exact_tolerance_is_not_a_warning():
    assert rate_warning(143.0, 130, 10) is None
    assert rate_warning(117.0, 130, 10) is None


def test_rate_warning_above_tolerance_names_section_rates_and_deviation():
    fast = rate_warning(143.1, 130, 10, section_id="s2")
    assert fast is not None and fast.kind == "rate_deviation"
    assert (fast.section_id, fast.measured_wpm, fast.target_wpm, fast.deviation_pct) == ("s2", 143.1, 130, 10.1)
    for part in ("s2", "143.1", "130", "+10.1%"):
        assert part in fast.message

    slow = rate_warning(116.9, 130, 10)
    assert slow is not None and slow.deviation_pct == -10.1


def test_rate_warning_not_measurable():
    warning = rate_warning(None, 130, 10, section_id="intro")
    assert warning is not None and warning.kind == "not_measurable"
    assert warning.measured_wpm is None and "intro" in warning.message


def test_deviation_pct():
    assert deviation_pct(115, 100) == 15.0
    assert deviation_pct(85, 100) == -15.0


# -------------------------------------------------------------- slide dwell


def test_onscreen_words_counts_visible_text_only():
    slide = SlideText(
        title="Docker  images",
        bullets=["Layers are cached", ""],
        labels=["build"],
        captions=["docker build ."],
        notes="speaker notes are not on screen",
        narration="neither is the narration",
    )
    assert onscreen_words(slide) == 2 + 3 + 1 + 3
    assert onscreen_words(SlideText()) == 0


@pytest.mark.parametrize(
    "words, narration_s, expected",
    [
        (5, 2.0, 4.0),  # minimum dwell wins
        (20, 2.0, 6.0),  # reading allowance wins (20 * 0.3)
        (5, 10.0, 11.0),  # narration + 1 s wins
    ],
)
def test_required_dwell_takes_the_largest_term(words, narration_s, expected):
    assert required_dwell(SLOW, words, narration_s) == pytest.approx(expected)


def test_required_dwell_accepts_a_pace_snapshot():
    assert required_dwell(SLOW.to_dict(), 20, 2.0) == pytest.approx(6.0)


def test_dwell_shortfall_uses_100ms_tolerance():
    assert dwell_shortfall(4.0, 3.95) is None
    assert dwell_shortfall(4.0, 4.5) is None
    assert dwell_shortfall(4.0, 3.5) == pytest.approx(0.5)


# ----------------------------------------------------- pace-adjusted target

LESSON = LessonInputs(
    narrated_words=260,
    sentences=10,
    section_boundaries=2,
    slides=(SlideTiming(words=10, narration_s=2.0, slide_id="a"), SlideTiming(words=5, narration_s=30.0, slide_id="b")),
    demos=(DemoTiming("d1", 20.5),),
)


def test_pace_adjusted_target_sums_the_four_components():
    result = pace_adjusted_target(LESSON, SLOW)
    assert result.ok and result.profile == "slow"
    assert result.narration_s == pytest.approx(120.0)  # 260 words at 130 wpm
    assert result.pause_s == pytest.approx(0.4 * 10 + 1.2 * 2)
    assert result.extra_slide_s == pytest.approx(2.0 + 1.0)  # dwell 4 - 2, dwell 31 - 30
    assert result.demo_s == pytest.approx(20.5)
    assert result.exact_target_s == pytest.approx(149.9)
    assert result.target_s == 150


def test_pace_adjusted_target_from_stored_snapshot_matches():
    assert pace_adjusted_target(LESSON, SLOW.to_dict()).target_s == 150


def test_pace_adjusted_target_rounds_half_up():
    lesson = LessonInputs(narrated_words=0, sentences=0, section_boundaries=0, demos=(DemoTiming("d", 10.5),))
    assert pace_adjusted_target(lesson, SLOW).target_s == 11


def test_pace_adjusted_target_names_missing_or_invalid_inputs():
    no_pace = pace_adjusted_target(LESSON, None)
    assert not no_pace.ok and no_pace.target_s is None
    assert any(e.startswith("pace_profile") for e in no_pace.errors)

    bad_rate = pace_adjusted_target(LESSON, {**SLOW.to_dict(), "speaking_rate_wpm": 200})
    assert not bad_rate.ok and any(e.startswith("speaking_rate_wpm") for e in bad_rate.errors)

    lesson = LessonInputs(narrated_words=10, sentences=1, section_boundaries=0, demos=(DemoTiming("d1", None),))
    no_demo = pace_adjusted_target(lesson, SLOW)
    assert no_demo.errors == ("demo d1: no paced duration",)


def test_duration_gate_bounds_are_inclusive():
    assert duration_gate(115, 100) and duration_gate(85, 100) and duration_gate(100, 100)
    assert not duration_gate(115.1, 100) and not duration_gate(84.9, 100)
    assert duration_gate(8.05, 7)  # exactly +15 %, no float drift
    assert not duration_gate(8.06, 7)


@pytest.mark.parametrize("measured, target", [(math.nan, 100), (100, math.inf), (-1, 100), (None, 100)])
def test_duration_gate_fails_on_invalid_input(measured, target):
    assert duration_gate(measured, target) is False


def test_overrun_minutes():
    assert overrun_minutes(900, 15) is None
    assert overrun_minutes(960, 15) == 1.0
    assert overrun_minutes(1000, 15) == 1.7


# --------------------------------------------------------------- mm:ss


@pytest.mark.parametrize(
    "seconds, text", [(0, "00:00"), (65, "01:05"), (600, "10:00"), (359_999, "5999:59")]
)
def test_format_and_parse_mmss(seconds, text):
    assert format_mmss(seconds) == text
    assert parse_mmss(text) == seconds


def test_format_mmss_rounds_fractional_seconds():
    assert format_mmss(59.5) == "01:00"
    assert format_mmss(59.4) == "00:59"


@pytest.mark.parametrize("bad", ["1:60", "abc", "01:5", "-1:00", "", "01:05:00"])
def test_parse_mmss_rejects_malformed_text(bad):
    with pytest.raises(ValueError):
        parse_mmss(bad)


def test_format_mmss_rejects_negative():
    with pytest.raises(ValueError):
        format_mmss(-1)
