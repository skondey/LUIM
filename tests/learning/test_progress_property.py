"""Task 5.3: Property 21, Learning_Streak and weekly count (design Part E, Correctness Properties).

Generated inputs: Learning_Event times clustered in the three weeks around a generated current
time (a few slightly in the future, as with clock skew), given as UTC, naive (read as UTC) or
fixed-offset datetimes; a time zone that is a real IANA key (DST, half-hour, quarter-hour and
date-line zones, sometimes padded with spaces) or an invalid one (treated as UTC); and a
Weekly_Goal from 1 to 7.

The oracles are written here from the requirement text: local dates via ``astimezone``, the
current ISO week via ``date.isocalendar()``, the streak by walking the sorted days, and the bar via
``Fraction``. They do not call the helpers they check.

**Validates: Requirements 10.2, 10.4, 10.9**
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from fractions import Fraction
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.learning.progress import (
    learning_days,
    learning_streak,
    local_date,
    milestone_bar,
    week_days,
)

VALID_ZONES = (
    "UTC",
    "Europe/London",
    "Europe/Berlin",
    "America/New_York",
    "America/St_Johns",  # UTC-3:30 / -2:30
    "America/Sao_Paulo",
    "Asia/Kolkata",  # UTC+5:30
    "Asia/Kathmandu",  # UTC+5:45
    "Australia/Lord_Howe",  # 30-minute DST shift
    "Pacific/Chatham",  # UTC+12:45 / +13:45
    "Pacific/Kiritimati",  # UTC+14
    "Etc/GMT+12",  # UTC-12
)
INVALID_ZONES: tuple[object, ...] = (
    None,
    "",
    "   ",
    "Not/AZone",
    "Mars/Olympus_Mons",
    "../../etc/passwd",
    "Europe/",
    "x" * 300,
    42,
)
EVENT_OFFSETS = (
    UTC,
    timezone(timedelta(hours=-11)),
    timezone(timedelta(hours=9, minutes=30)),
)


def _zone(key: str) -> ZoneInfo:
    try:
        return ZoneInfo(key)
    except Exception as exc:  # pragma: no cover - environment problem, not a code path
        pytest.fail(f"zone {key!r} is unavailable ({exc}); install tzdata from requirements.txt")


# (argument passed to the code, IANA key the oracle uses or None for UTC)
valid_zone_args = st.tuples(st.sampled_from(VALID_ZONES), st.sampled_from(("", " ", "  "))).map(
    lambda kp: (f"{kp[1]}{kp[0]}{kp[1]}", kp[0])
)
invalid_zone_args = st.sampled_from(INVALID_ZONES).map(lambda z: (z, None))
zone_args = st.one_of(valid_zone_args, invalid_zone_args)

nows = st.datetimes(
    min_value=datetime(2001, 1, 1), max_value=datetime(2090, 12, 31), timezones=st.just(UTC)
)


@st.composite
def event_times(draw: st.DrawFn, now: datetime) -> list[datetime]:
    """Events from 20 days back to 2 days ahead of ``now``, in mixed representations."""
    specs = draw(
        st.lists(
            st.tuples(st.integers(-2, 20), st.integers(0, 86_399), st.integers(0, 3)),
            max_size=30,
        )
    )
    events: list[datetime] = []
    for days_back, seconds_back, form in specs:
        moment = now - timedelta(days=days_back, seconds=seconds_back)
        if form == 3:
            events.append(moment.replace(tzinfo=None))  # naive: read as UTC
        else:
            events.append(moment.astimezone(EVENT_OFFSETS[form]))
    return events


def _oracle_zone(key: str | None) -> tzinfo:
    return _zone(key) if key is not None else timezone.utc


def _oracle_days(events: list[datetime], zone: tzinfo) -> set[date]:
    out: set[date] = set()
    for moment in events:
        aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)
        out.add(aware.astimezone(zone).date())
    return out


def _oracle_streak(days: set[date], today: date) -> int:
    start = today if today in days else today - timedelta(days=1)
    streak = 0
    for day in sorted((d for d in days if d <= start), reverse=True):
        if day != start - timedelta(days=streak):
            break
        streak += 1
    return streak


def _oracle_week(days: set[date], today: date) -> int:
    year, week, _ = today.isocalendar()
    return sum(1 for d in days if d <= today and tuple(d.isocalendar())[:2] == (year, week))


def _oracle_bar(n: int, goal: int) -> int:
    return min(100, math.floor(Fraction(100 * n, goal)))


# Feature: luim-rebrand-and-custom-branding, Property 21: Learning_Streak and weekly count
@settings(max_examples=100, deadline=None)
@given(data=st.data(), now=nows, zone=zone_args, goal=st.integers(1, 7))
def test_streak_weekly_count_and_bar(
    data: st.DataObject, now: datetime, zone: tuple[object, str | None], goal: int
) -> None:
    tz_arg, key = zone
    events = data.draw(event_times(now), label="events")
    oracle_zone = _oracle_zone(key)

    today = local_date(now, tz_arg)  # type: ignore[arg-type]
    assert today == now.astimezone(oracle_zone).date()

    days = learning_days(events, tz_arg)  # type: ignore[arg-type]
    assert set(days) == _oracle_days(events, oracle_zone)

    streak = learning_streak(days, today)
    assert streak == _oracle_streak(set(days), today)
    assert 0 <= streak <= len(days)

    n = week_days(days, today)
    assert n == _oracle_week(set(days), today)
    assert 0 <= n <= 7

    bar = milestone_bar(n, goal)
    assert bar == _oracle_bar(n, goal)
    assert 0 <= bar <= 100

    # Metamorphic (Req 10.9): adding a Learning_Event dated today never decreases streak or n.
    more = learning_days([*events, now], tz_arg)  # type: ignore[arg-type]
    assert today in more
    streak_after = learning_streak(more, today)
    n_after = week_days(more, today)
    assert streak_after >= streak
    assert streak_after >= 1
    assert n_after >= n
    assert milestone_bar(n_after, goal) >= bar
