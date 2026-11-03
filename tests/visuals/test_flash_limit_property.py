"""Property 25: Flash limit (task 17.15).

Exercises ``check_flash_limit``, ``peak_flashes`` and ``plan_transitions`` from
:mod:`ddi_ai.visuals.renderer` on synthetic schedules and synthetic
:class:`RenderedVisual` objects whose keyframes carry controlled luminance
figures, so each keyframe is a flash or not by construction.

Oracle: a window is ``[t, t + 1000)`` ms. The number of flashes in it only
changes when ``t`` crosses ``s - 999`` (flash ``s`` enters) or ``s + 1``
(flash ``s`` leaves), so counting every flash directly for each
``t in {s - 999, s, s + 1}`` finds the true maximum over all integer ``t``.

Checked guarantees (Req 31.16):

* ``check_flash_limit`` raises :class:`FlashLimitError` iff some 1 s window
  holds more than ``limit`` flashes; ``peak_flashes`` reports that maximum
  and a window start that really holds it;
* ``plan_transitions`` raises exactly when the Build_Step schedule would put
  more than 3 flashes in a 1 s window, and otherwise returns a schedule that
  passes the limiter;
* every transition starts at its step time and never runs past the next step;
* with reduced motion every transition is a cut or a cross-fade of at most
  300 ms that ends within 250 ms of its step.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.visuals.renderer import (
    FLASH_LUMINANCE_DELTA,
    FLASH_MIN_AREA,
    MAX_FLASHES_PER_SECOND,
    REDUCED_MOTION_MAX_MS,
    STEP_TOLERANCE_MS,
    FlashLimitError,
    Keyframe,
    RenderedVisual,
    StepState,
    Transition,
    check_flash_limit,
    peak_flashes,
    plan_transitions,
)
from ddi_ai.visuals.spec.model import BuildStep

WINDOW_MS = 1000
ACTIONS = ("show", "highlight", "zoom", "pan")
KINDS = ("cut", "cross_fade", "slide_in", "zoom", "pan")


# ---------------------------------------------------------------- oracle


def _in_window(starts: list[int], t: int) -> int:
    return sum(1 for s in starts if t <= s < t + WINDOW_MS)


def oracle_peak(starts: list[int]) -> int:
    """Most flash starts in any window ``[t, t + 1000)`` (see module docstring)."""
    if not starts:
        return 0
    candidates = {c for s in starts for c in (s - WINDOW_MS + 1, s, s + 1)}
    return max(_in_window(starts, t) for t in candidates)


# ---------------------------------------------------------------- strategies


transitions_st = st.lists(
    st.builds(
        Transition,
        keyframe=st.integers(1, 50),
        action=st.sampled_from(ACTIONS),
        kind=st.sampled_from(KINDS),
        start_ms=st.integers(0, 3000),
        duration_ms=st.integers(0, 600),
        flash=st.booleans(),
    ),
    max_size=14,
)

_flash_figures = st.tuples(st.floats(FLASH_LUMINANCE_DELTA, 1.0), st.floats(FLASH_MIN_AREA, 1.0))
_calm_figures = st.one_of(
    st.tuples(st.floats(0.0, FLASH_LUMINANCE_DELTA, exclude_max=True), st.floats(0.0, 1.0)),
    st.tuples(st.floats(0.0, 1.0), st.floats(0.0, FLASH_MIN_AREA, exclude_max=True)),
)


@st.composite
def visual_and_times(draw: st.DrawFn) -> tuple[RenderedVisual, list[float], list[int], list[bool]]:
    """A synthetic Visual with ``n`` Build_Steps, its step times (s), the times in ms and the flash flags."""
    n = draw(st.integers(1, 12))
    flags = draw(st.lists(st.booleans(), min_size=n, max_size=n))
    first = draw(st.integers(0, 2000))
    gaps = draw(st.lists(st.integers(0, 700), min_size=n - 1, max_size=n - 1))
    times_ms = [first]
    for g in gaps:
        times_ms.append(times_ms[-1] + g)

    keyframes = [Keyframe(0, StepState(0, None, ()), b"")]
    for i, flash in enumerate(flags, start=1):
        delta, area = draw(_flash_figures if flash else _calm_figures)
        step = BuildStep(draw(st.sampled_from(ACTIONS)), f"e{i}", "s1.b1", i)
        keyframes.append(Keyframe(i, StepState(i, step, (f"e{i}",)), b"", delta, area))

    rendered = RenderedVisual(
        visual_id="v1",
        width=1920,
        height=1080,
        keyframes=tuple(keyframes),
        icons=(),
        qa_notes=(),
        warnings=(),
        contrast_failures=(),
        layout=None,  # type: ignore[arg-type]  # plan_transitions only reads keyframes
    )
    return rendered, [ms / 1000 for ms in times_ms], times_ms, flags


# ---------------------------------------------------------------- properties


# Feature: paid-access-security-and-assistant, Property 25: Flash limit
@settings(max_examples=200, deadline=None)
@given(transitions=transitions_st, limit=st.integers(1, 5))
def test_check_flash_limit_matches_brute_force(transitions: list[Transition], limit: int) -> None:
    """**Validates: Requirements 31.16**"""
    starts = [t.start_ms for t in transitions if t.flash]
    expected = oracle_peak(starts)

    count, window = peak_flashes(transitions)
    assert count == expected
    if expected:
        assert _in_window(starts, window) == expected

    if expected > limit:
        with pytest.raises(FlashLimitError) as exc:
            check_flash_limit(transitions, limit)
        assert exc.value.count == expected
        assert exc.value.limit == limit
        assert _in_window(starts, exc.value.window_start_ms) == expected
    else:
        check_flash_limit(transitions, limit)


# Feature: paid-access-security-and-assistant, Property 25: Flash limit
@settings(max_examples=200, deadline=None)
@given(case=visual_and_times(), reduced_motion=st.booleans())
def test_plan_transitions_respects_flash_limit_and_step_times(
    case: tuple[RenderedVisual, list[float], list[int], list[bool]], reduced_motion: bool
) -> None:
    """**Validates: Requirements 31.16**"""
    rendered, times_s, times_ms, flags = case
    expected_peak = oracle_peak([ms for ms, f in zip(times_ms, flags, strict=True) if f])

    if expected_peak > MAX_FLASHES_PER_SECOND:
        with pytest.raises(FlashLimitError) as exc:
            plan_transitions(rendered, times_s, reduced_motion=reduced_motion)
        assert exc.value.count == expected_peak
        return

    plan = plan_transitions(rendered, times_s, reduced_motion=reduced_motion)
    assert len(plan) == len(times_ms)
    assert [t.flash for t in plan] == flags
    assert oracle_peak([t.start_ms for t in plan if t.flash]) <= MAX_FLASHES_PER_SECOND
    check_flash_limit(plan)

    for i, (tr, step_ms) in enumerate(zip(plan, times_ms, strict=True)):
        assert tr.keyframe == i + 1
        assert tr.start_ms == step_ms
        assert tr.duration_ms >= 0
        if tr.kind == "cut":
            assert tr.duration_ms == 0
        if i + 1 < len(times_ms):
            assert tr.end_ms <= times_ms[i + 1]  # never runs past the next step
        if reduced_motion:
            assert tr.kind in ("cut", "cross_fade")
            assert tr.duration_ms <= REDUCED_MOTION_MAX_MS
            assert tr.end_ms - step_ms <= STEP_TOLERANCE_MS
