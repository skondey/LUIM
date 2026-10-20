"""Property test for the pace-adjusted duration gate (task 16.6; Req 3.2, 3.3, 3.4, 3.6).

The pace is passed as a stored ``ResolvedPace`` snapshot dict (Req 3.1). Expected
values are computed independently of ``ddi_ai.pacing.formulas``:

* target = narration + pauses + Σ max(0, dwell − narration) + demos (Req 3.2)
* the gate passes iff |measured − target| ≤ 0.15 × target, both bounds inclusive (Req 3.3)
* the overrun flag is set iff target > max length, and never changes the gate (Req 3.4)
* removing or invalidating any required input fails the gate and names it (Req 3.6)
"""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.config.schema import PACE_PROFILES
from ddi_ai.pacing.formulas import (
    DemoTiming,
    LessonInputs,
    SlideTiming,
    duration_gate,
    overrun_minutes,
    pace_adjusted_target,
)


def _float(lo: float, hi: float) -> st.SearchStrategy[float]:
    return st.floats(min_value=lo, max_value=hi, allow_nan=False, allow_infinity=False)


# Pace values read by the target formula, with their permitted ranges.
PACE_FIELDS: dict[str, st.SearchStrategy[Any]] = {
    "speaking_rate_wpm": st.integers(min_value=90, max_value=180),
    "sentence_pause_s": _float(0.0, 2.0),
    "section_pause_s": _float(0.0, 5.0),
    "min_slide_dwell_s": _float(1.0, 15.0),
    "reading_s_per_word": _float(0.0, 1.0),
}

paces = st.fixed_dictionaries({"name": st.sampled_from(PACE_PROFILES), **PACE_FIELDS})

_ids = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-", min_size=1, max_size=8)

slides = st.builds(
    SlideTiming,
    words=st.integers(min_value=0, max_value=200),
    narration_s=_float(0.0, 600.0),
    slide_id=_ids,
)

demos = st.builds(DemoTiming, demo_id=_ids, paced_s=_float(0.0, 900.0))

lessons = st.builds(
    LessonInputs,
    narrated_words=st.integers(min_value=0, max_value=5000),
    sentences=st.integers(min_value=0, max_value=500),
    section_boundaries=st.integers(min_value=0, max_value=50),
    slides=st.lists(slides, max_size=15).map(tuple),
    demos=st.lists(demos, max_size=5).map(tuple),
)

# Measured durations with at most two decimals, so the exact decimal value is known
# and boundary cases (exactly ±15 %) are reachable.
measured_durations = st.decimals(
    min_value=0, max_value=20_000, places=2, allow_nan=False, allow_infinity=False
)


def _expected_target(lesson: LessonInputs, pace: dict[str, Any]) -> dict[str, float]:
    narration = lesson.narrated_words * 60 / pace["speaking_rate_wpm"]
    pauses = pace["sentence_pause_s"] * lesson.sentences + pace["section_pause_s"] * lesson.section_boundaries
    extra = 0.0
    for s in lesson.slides:
        dwell = max(pace["min_slide_dwell_s"], pace["reading_s_per_word"] * s.words, s.narration_s + 1.0)
        extra += max(0.0, dwell - s.narration_s)
    demo = sum(d.paced_s for d in lesson.demos)
    return {
        "narration_s": narration,
        "pause_s": pauses,
        "extra_slide_s": extra,
        "demo_s": demo,
        "total": narration + pauses + extra + demo,
    }


def _close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-6)


def _gate_expected(measured: Decimal, target: int) -> bool:
    # |m - t| <= 0.15 t  <=>  100 |m - t| <= 15 t, evaluated exactly on decimals.
    return abs(measured - target) * 100 <= 15 * target


# Feature: paid-access-security-and-assistant, Property 8: Pace-adjusted duration gate
@settings(max_examples=200, deadline=None)
@given(lesson=lessons, pace=paces, measured=measured_durations, max_len=st.integers(min_value=5, max_value=60))
def test_target_gate_and_overrun(lesson, pace, measured, max_len):
    """**Validates: Requirements 3.2, 3.3, 3.4**

    The target is the sum of the four components, the gate passes iff the
    measured duration is within ±15 % of the target (inclusive), and the overrun
    flag is set iff target > max length without affecting the gate.
    """
    result = pace_adjusted_target(lesson, pace)
    assert result.ok, result.errors
    assert result.profile == pace["name"]

    expected = _expected_target(lesson, pace)
    assert _close(result.narration_s, expected["narration_s"])
    assert _close(result.pause_s, expected["pause_s"])
    assert _close(result.extra_slide_s, expected["extra_slide_s"])
    assert _close(result.demo_s, expected["demo_s"])
    assert _close(result.exact_target_s, expected["total"])
    assert isinstance(result.target_s, int)
    assert abs(result.target_s - result.exact_target_s) <= 0.5 + 1e-9

    target = result.target_s
    gate = duration_gate(float(measured), target)
    assert gate is _gate_expected(measured, target)

    overrun = overrun_minutes(target, max_len)
    if target > max_len * 60:
        assert overrun is not None
        assert overrun == round((target - max_len * 60) / 60, 1)
        assert overrun >= 0
    else:
        assert overrun is None
    # The overrun flag is reported alongside, never instead of, the gate result.
    assert duration_gate(float(measured), target) is gate


# Feature: paid-access-security-and-assistant, Property 8: Pace-adjusted duration gate
@settings(max_examples=200, deadline=None)
@given(target=st.integers(min_value=1, max_value=20_000), data=st.data())
def test_gate_bounds_inclusive(target, data):
    """**Validates: Requirements 3.3**

    Exactly ±15 % of the target passes; one hundredth of a second beyond fails.
    """
    lo = Decimal(target) * Decimal("0.85")
    hi = Decimal(target) * Decimal("1.15")
    # Bounds with at most two decimals are exactly representable as decimal strings.
    assert duration_gate(float(lo), target) is True
    assert duration_gate(float(hi), target) is True
    assert duration_gate(float(hi + Decimal("0.01")), target) is False
    if lo >= Decimal("0.01"):
        assert duration_gate(float(lo - Decimal("0.01")), target) is False
    inside = data.draw(st.decimals(min_value=lo, max_value=hi, places=2))
    assert duration_gate(float(inside), target) is True


def _remove_pace_key(key: str):
    def mutate(lesson: LessonInputs, pace: dict[str, Any]):
        return lesson, {k: v for k, v in pace.items() if k != key}, key

    return mutate


def _no_pace(lesson: LessonInputs, pace: dict[str, Any]):
    return lesson, None, "pace_profile"


@st.composite
def invalid_inputs(draw: st.DrawFn) -> tuple[LessonInputs, Any, str]:
    """Valid inputs with one required input removed or invalidated, plus the expected name."""
    lesson = draw(lessons)
    pace = draw(paces)
    kind = draw(st.sampled_from(["no_pace", "no_name", "missing_key", "bad_rate", "demo_unpaced"]))
    if kind == "no_pace":
        return _no_pace(lesson, pace)
    if kind == "no_name":
        return _remove_pace_key("name")(lesson, pace)[:2] + ("pace_profile",)
    if kind == "missing_key":
        key = draw(st.sampled_from(sorted(PACE_FIELDS)))
        return _remove_pace_key(key)(lesson, pace)
    if kind == "bad_rate":
        rate = draw(st.one_of(st.integers(min_value=0, max_value=89), st.integers(min_value=181, max_value=1000)))
        return lesson, {**pace, "speaking_rate_wpm": rate}, "speaking_rate_wpm"
    # A demo with no paced duration, inserted at a random position.
    demo_id = draw(_ids)
    demos_list = list(lesson.demos)
    demos_list.insert(draw(st.integers(min_value=0, max_value=len(demos_list))), DemoTiming(demo_id, None))
    bad = LessonInputs(
        narrated_words=lesson.narrated_words,
        sentences=lesson.sentences,
        section_boundaries=lesson.section_boundaries,
        slides=lesson.slides,
        demos=tuple(demos_list),
    )
    return bad, pace, f"demo {demo_id}: no paced duration"


# Feature: paid-access-security-and-assistant, Property 8: Pace-adjusted duration gate
@settings(max_examples=200, deadline=None)
@given(case=invalid_inputs(), measured=measured_durations)
def test_missing_or_invalid_input_fails_gate_and_is_named(case, measured):
    """**Validates: Requirements 3.6**

    Removing or invalidating any required input gives no target, fails the gate
    and names the input in the errors.
    """
    lesson, pace, name = case
    result = pace_adjusted_target(lesson, pace)
    assert not result.ok
    assert result.target_s is None
    assert result.exact_target_s is None
    assert any(name in err for err in result.errors), (name, result.errors)
    assert duration_gate(float(measured), result.target_s) is False


@pytest.mark.parametrize(
    ("measured", "target", "expected"),
    [(85.0, 100, True), (115.0, 100, True), (84.99, 100, False), (115.01, 100, False), (100.0, 100, True)],
)
def test_gate_examples(measured, target, expected):
    assert duration_gate(measured, target) is expected


def test_overrun_examples():
    assert overrun_minutes(900, 15) is None  # exactly the maximum: no flag
    assert overrun_minutes(901, 15) == 0.0  # strictly greater: flagged, 1/60 min rounds to 0.0
    assert overrun_minutes(1080, 15) == 3.0
