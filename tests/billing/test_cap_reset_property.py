"""Property test: Cap reset time (paid-access task 10.6; Req 11.6, 27.3, 28.7).

For any timezone-aware ``now`` (any fixed UTC offset) and any cap kind:

* ``reset_time`` is the next 00:00 UTC for daily caps and 00:00 UTC on the 1st
  of the next month for monthly caps, computed here by an independent oracle;
* the reset is strictly after ``now`` and is itself a period boundary;
* ``period_key(now) != period_key(reset)``;
* ``period_key`` and ``reset_time`` are constant over ``[period start, reset)``
  and change just before the period start;
* both ignore the offset ``now`` is expressed in (only the instant matters).
"""

# Feature: paid-access-security-and-assistant, Property 51: Cap reset time

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.billing.caps import CAP_KINDS, CAP_PERIODS, period_key, reset_time

US = timedelta(microseconds=1)
MAX_OFFSET_MIN = 24 * 60 - 1  # timezone offsets must be strictly within ±24 h

offsets = st.integers(-MAX_OFFSET_MIN, MAX_OFFSET_MIN).map(lambda m: timezone(timedelta(minutes=m)))
tz_any = st.one_of(st.just(UTC), offsets)
aware_now = st.datetimes(min_value=datetime(2000, 1, 2), max_value=datetime(2999, 12, 30), timezones=tz_any)
kinds = st.sampled_from([*CAP_KINDS, "day", "month"])


def is_daily(kind: str) -> bool:
    return kind == "day" or CAP_PERIODS.get(kind) == "day"


def oracle(kind: str, now: datetime) -> tuple[datetime, datetime, str]:
    """``(period start, reset, period key)`` for ``now`` in UTC."""
    u = now.astimezone(UTC)
    if is_daily(kind):
        start = datetime(u.year, u.month, u.day, tzinfo=UTC)
        return start, start + timedelta(days=1), f"{u.year:04d}-{u.month:02d}-{u.day:02d}"
    start = datetime(u.year, u.month, 1, tzinfo=UTC)
    nxt = u.year * 12 + (u.month - 1) + 1
    return start, datetime(nxt // 12, nxt % 12 + 1, 1, tzinfo=UTC), f"{u.year:04d}-{u.month:02d}"


@settings(max_examples=200, deadline=None)
@given(kind=kinds, now=aware_now, frac=st.integers(0, 10**6), other_tz=tz_any)
def test_reset_time_and_period_key(kind: str, now: datetime, frac: int, other_tz: timezone) -> None:
    """**Validates: Requirements 11.6, 27.3, 28.7**"""
    start, expected_reset, expected_key = oracle(kind, now)
    reset = reset_time(kind, now)
    key = period_key(kind, now)

    # Next 00:00 UTC, or 00:00 UTC on the 1st of next month
    assert reset == expected_reset
    assert reset.utcoffset() == timedelta(0)
    assert (reset.hour, reset.minute, reset.second, reset.microsecond) == (0, 0, 0, 0)
    if not is_daily(kind):
        assert reset.day == 1
    assert reset > now
    assert reset - now <= (timedelta(days=1) if is_daily(kind) else timedelta(days=31))

    # Period keys
    assert key == expected_key
    assert period_key(kind, reset) != key
    assert period_key(kind, start - US) != key
    assert reset_time(kind, reset) > reset  # the reset starts a new period with a later reset

    # Constant over [start, reset)
    span_us = (reset - start) // US
    point = start + US * (span_us * frac // (10**6 + 1))
    for t in (start, point, reset - US, now):
        assert start <= t < reset
        assert period_key(kind, t) == key
        assert reset_time(kind, t) == reset

    # Only the instant matters, not the offset it is written in
    shifted = now.astimezone(other_tz)
    assert period_key(kind, shifted) == key
    assert reset_time(kind, shifted) == reset
