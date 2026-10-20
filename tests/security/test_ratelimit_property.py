"""Property test for the shared rate limiter (design Property 34).

Random request sequences run against :class:`InMemoryRateLimiter` with an
injected clock. The expected outcome of every request is computed here from the
property, independently of the limiter: a reference list of allowed hits for the
rolling window, and per-UTC-day counts (``t // 86400``) for the daily limit.

Timestamps and windows are multiples of 0.25 s around 1e6 s, so all float
arithmetic is exact and window boundaries (a hit exactly ``W`` old) are hit
deliberately rather than by rounding luck.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.security.ratelimit import InMemoryRateLimiter

START = 1_000_000.0
DAY = 86_400


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@st.composite
def window_scenarios(draw):
    limit = draw(st.integers(min_value=1, max_value=8))
    window = draw(st.integers(min_value=1, max_value=400)) / 4  # 0.25 s .. 100 s
    # Gaps from 0 (same instant) up to 1.5 windows, so requests cluster and also
    # land exactly on window boundaries.
    max_gap = int(window * 4 * 1.5)
    gaps = draw(st.lists(st.integers(min_value=0, max_value=max_gap), min_size=1, max_size=60))
    return limit, window, [g / 4 for g in gaps]


# Feature: paid-access-security-and-assistant, Property 34: Rate limiter bound
@settings(max_examples=200, deadline=None)
@given(window_scenarios())
def test_rolling_window_bound(scenario):
    """At most N allowed hits in any rolling window W; allowed when fewer than N
    were allowed in the preceding W; retry-after is the time until the oldest
    counted hit leaves the window.

    **Validates: Requirements 5.9, 6.5, 17.7, 27.1**
    """
    limit, window, gaps = scenario
    clock = Clock(START)
    limiter = InMemoryRateLimiter(clock=clock)
    allowed: list[float] = []  # reference model: allowed hits only

    for gap in gaps:
        clock.now += gap
        now = clock.now
        counted = [a for a in allowed if a > now - window]
        result = limiter.hit("k", limit, window)

        if len(counted) < limit:
            assert result is None, (now, counted)
            allowed.append(now)
        else:
            # Constant limit: exactly N counted hits; the oldest one frees a slot.
            assert len(counted) == limit
            assert result is not None, (now, counted)
            assert result == min(counted) + window - now
            assert 0 < result <= window

    # Bound: the busiest window of length W ends at some allowed hit.
    for end in allowed:
        in_window = [a for a in allowed if end - window < a <= end]
        assert len(in_window) <= limit


@st.composite
def daily_scenarios(draw):
    limit = draw(st.integers(min_value=1, max_value=6))
    # Start somewhere in a day, then gaps of up to 8 h so sequences cross midnights.
    start_day = 20_000  # 2024-10-04
    start = start_day * DAY + draw(st.integers(min_value=0, max_value=DAY * 4 - 1)) / 4
    gaps = draw(st.lists(st.integers(min_value=0, max_value=8 * 3600 * 4), min_size=1, max_size=40))
    return limit, start, [g / 4 for g in gaps]


# Feature: paid-access-security-and-assistant, Property 34: Rate limiter bound
@settings(max_examples=100, deadline=None)
@given(daily_scenarios())
def test_daily_bound(scenario):
    """At most N allowed hits per UTC calendar day; allowed when fewer than N were
    allowed that day; retry-after is the time until the next UTC midnight.

    **Validates: Requirements 5.9, 6.5, 17.7, 27.1**
    """
    limit, start, gaps = scenario
    clock = Clock(start)
    limiter = InMemoryRateLimiter(clock=clock)
    per_day: dict[int, int] = {}

    for gap in gaps:
        clock.now += gap
        now = clock.now
        day = int(now // DAY)
        result = limiter.hit_daily("user:1", limit)

        if per_day.get(day, 0) < limit:
            assert result is None, (now, per_day)
            per_day[day] = per_day.get(day, 0) + 1
        else:
            assert result is not None, (now, per_day)
            assert result == (day + 1) * DAY - now
            assert 0 < result <= DAY

    assert all(count <= limit for count in per_day.values())
