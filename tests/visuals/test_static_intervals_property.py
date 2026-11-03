"""Property 15: Static-interval computation matches a reference model (task 18.10; Req 29.5, 32.1).

Generates render events of every kind on a 10 ms grid (several at the same
instant, some exactly at the span ends, some outside the span) and narrated
spans (including empty and reversed ones), then compares
:func:`static_intervals` with a brute-force reference that walks the timeline
in 10 ms samples and starts a new interval at each sample where a counted
event happens. Event kinds excluded by the glossary (background motion,
caption cues, the progress indicator) are listed here independently.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import get_args

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.visuals.timeline import EventKind, RenderEvent, static_intervals

EXCLUDED = frozenset({"background_motion", "caption_cue", "progress"})  # glossary: Static_Interval
KINDS = get_args(EventKind)
TICK_S = 0.01  # reference sampling step


# --- strategies ---------------------------------------------------------------------------


@st.composite
def _cases(draw: st.DrawFn) -> tuple[list[tuple[int, str]], int, int]:
    """``([(tick, kind), ...], start_tick, end_tick)``; one tick is 10 ms."""
    start = draw(st.integers(min_value=-500, max_value=2000))
    end = start + draw(st.integers(min_value=-100, max_value=3000))
    tick = st.integers(min_value=min(start, end) - 200, max_value=max(start, end) + 200) | st.sampled_from([start, end])
    events = draw(st.lists(st.tuples(tick, st.sampled_from(KINDS)), max_size=30))
    return events, start, end


def _events(rows: list[tuple[int, str]]) -> list[RenderEvent]:
    return [RenderEvent(tick * TICK_S, kind) for tick, kind in rows]  # type: ignore[arg-type]


# --- reference model ----------------------------------------------------------------------


def _reference(rows: list[tuple[int, str]], start: int, end: int) -> list[tuple[int, int]]:
    """Brute force: sample every 10 ms; a counted event strictly inside the span starts a new interval."""
    if end <= start:
        return []
    counted = {tick for tick, kind in rows if kind not in EXCLUDED}
    out: list[tuple[int, int]] = []
    a = start
    for k in range(start + 1, end):
        if k in counted:
            out.append((a, k))
            a = k
    out.append((a, end))
    return out


def _tenths(ticks: int) -> float:
    return float((Decimal(ticks) / 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _assert_matches(rows: list[tuple[int, str]], start: int, end: int) -> None:
    got = static_intervals(_events(rows), (start * TICK_S, end * TICK_S))
    want = _reference(rows, start, end)
    assert len(got) == len(want), ([i.to_dict() for i in got], want)
    for interval, (a, b) in zip(got, want, strict=True):
        assert abs(interval.start - a * TICK_S) < TICK_S / 2
        assert abs(interval.end - b * TICK_S) < TICK_S / 2
        assert abs(interval.length_s - _tenths(b - a)) <= 0.1 + 1e-9  # same length to 0.1 s


# --- properties ---------------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 15: Static-interval computation matches reference model
@settings(max_examples=200, deadline=None)
@given(case=_cases())
def test_static_intervals_match_brute_force_reference(case: tuple[list[tuple[int, str]], int, int]) -> None:
    """**Validates: Requirements 29.5, 32.1**"""
    rows, start, end = case
    _assert_matches(rows, start, end)


# Feature: paid-access-security-and-assistant, Property 15: Static-interval computation matches reference model
@settings(max_examples=100, deadline=None)
@given(case=_cases(), extra=st.lists(st.tuples(st.integers(-700, 5200), st.sampled_from(sorted(EXCLUDED))), max_size=30))
def test_excluded_kinds_never_split_an_interval(
    case: tuple[list[tuple[int, str]], int, int], extra: list[tuple[int, str]]
) -> None:
    """**Validates: Requirements 29.5, 32.1**"""
    rows, start, end = case
    span = (start * TICK_S, end * TICK_S)
    base = static_intervals(_events(rows), span)
    assert static_intervals(_events(rows + extra), span) == base
    counted = [(t, k) for t, k in rows if k not in EXCLUDED]
    assert static_intervals(_events(counted), span) == base
