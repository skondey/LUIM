"""Task 5.2: example tests for ``ddi_ai.learning.progress`` (design Part E).

Property 21 (streak and weekly count over generated inputs) is task 5.3's
``tests/learning/test_progress_property.py``. These tests pin the documented examples and edges:
floor percentages, stale completions, zone fallback, DST and date-line zones, the streak start
rule, Monday-based weeks and the capped bar.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from ddi_ai.learning.progress import (
    DEFAULT_WEEKLY_GOAL,
    course_progress,
    learning_days,
    learning_streak,
    local_date,
    milestone_bar,
    resolve_zone,
    week_days,
    week_start,
)


def _zone(key: str) -> ZoneInfo:
    """A real IANA zone; fails with an install hint when no zone database is available."""
    try:
        return ZoneInfo(key)
    except Exception as exc:  # pragma: no cover - environment problem, not a code path
        pytest.fail(f"zone {key!r} is unavailable ({exc}); install tzdata from requirements.txt")


# --------------------------------------------------------------------------- course_progress


@pytest.mark.parametrize(
    ("completed", "lessons", "expected"),
    [
        ([], [], 0),
        (["a"], [], 0),  # no lessons: 0 even with stale completions
        ([], ["a", "b", "c"], 0),
        (["a"], ["a", "b", "c"], 33),  # floor(33.33)
        (["a", "b"], ["a", "b", "c"], 66),  # floor(66.67), never rounded up
        (["a", "b", "c"], ["a", "b", "c"], 100),
        (["a", "a", "a"], ["a", "b"], 50),  # duplicates count once
        (["a", "gone"], ["a", "b"], 50),  # completions of removed lessons do not count
        (["gone1", "gone2"], ["a"], 0),
    ],
)
def test_course_progress(completed: list[str], lessons: list[str], expected: int) -> None:
    assert course_progress(completed, lessons) == expected


def test_course_progress_is_100_only_when_every_current_lesson_is_done() -> None:
    lessons = [f"l{i}" for i in range(199)]
    assert course_progress(lessons[:-1], lessons) == 99
    assert course_progress(lessons, lessons) == 100
    # A lesson added later drops progress below 100 again (Req 15.8).
    assert course_progress(lessons, [*lessons, "new"]) == 99


def test_course_progress_accepts_one_shot_iterables() -> None:
    assert course_progress(iter(["a"]), iter(["a", "b"])) == 50


# --------------------------------------------------------------------------- resolve_zone


@pytest.mark.parametrize(
    "tz",
    [None, "", "   ", "Mars/Olympus_Mons", "../../etc/passwd", "/etc/localtime", "Europe/", "a\x00b",
     "x" * 300, 42, b"UTC"],
)
def test_unknown_or_empty_zones_mean_utc(tz: object) -> None:
    assert resolve_zone(tz) is UTC  # type: ignore[arg-type]


def test_known_zone_and_tzinfo_pass_through() -> None:
    assert resolve_zone("Europe/London") == _zone("Europe/London")
    assert resolve_zone(" Asia/Tokyo ") == _zone("Asia/Tokyo")
    fixed = timezone(timedelta(hours=5, minutes=30))
    assert resolve_zone(fixed) is fixed


# --------------------------------------------------------------------------- learning_days


def test_learning_days_use_the_local_date() -> None:
    _zone("Pacific/Kiritimati")
    moment = datetime(2027, 1, 14, 23, 30, tzinfo=UTC)
    assert learning_days([moment], "UTC") == {date(2027, 1, 14)}
    assert learning_days([moment], "Pacific/Kiritimati") == {date(2027, 1, 15)}  # UTC+14
    assert learning_days([moment], "Etc/GMT+12") == {date(2027, 1, 14)}  # UTC-12, 11:30 same day
    assert learning_days([datetime(2027, 1, 14, 5, tzinfo=UTC)], "Etc/GMT+12") == {date(2027, 1, 13)}


def test_learning_days_invalid_zone_is_utc_and_naive_is_utc() -> None:
    _zone("Pacific/Kiritimati")
    moment = datetime(2027, 1, 14, 23, 30, tzinfo=UTC)
    assert learning_days([moment], "Not/AZone") == {date(2027, 1, 14)}
    assert learning_days([datetime(2027, 1, 14, 23, 30)], "UTC") == {date(2027, 1, 14)}
    assert local_date(datetime(2027, 1, 14, 23, 30), "Pacific/Kiritimati") == date(2027, 1, 15)


def test_learning_days_are_distinct_and_cross_dst() -> None:
    _zone("America/New_York")
    # US DST starts 2027-03-14 at 02:00 local (07:00 UTC); both events are on the 14th locally.
    events = [
        datetime(2027, 3, 14, 6, 30, tzinfo=UTC),  # 01:30 EST
        datetime(2027, 3, 14, 7, 30, tzinfo=UTC),  # 03:30 EDT
        datetime(2027, 3, 15, 3, 59, tzinfo=UTC),  # 23:59 EDT on the 14th
    ]
    assert learning_days(events, "America/New_York") == {date(2027, 3, 14)}
    assert learning_days(events, "UTC") == {date(2027, 3, 14), date(2027, 3, 15)}
    assert learning_days([], "UTC") == frozenset()


# --------------------------------------------------------------------------- learning_streak

TODAY = date(2027, 1, 14)  # a Thursday


def _days(*offsets: int) -> set[date]:
    return {TODAY - timedelta(days=o) for o in offsets}


@pytest.mark.parametrize(
    ("offsets", "expected"),
    [
        ((), 0),
        ((0,), 1),
        ((0, 1, 2), 3),
        ((1, 2), 2),  # nothing yet today: the streak still counts from yesterday
        ((2, 3, 4), 0),  # neither today nor yesterday
        ((0, 2, 3), 1),  # a gap ends the streak
        ((1, 3), 1),
        ((-1, 0), 1),  # a future day (clock skew) is not counted
    ],
)
def test_learning_streak(offsets: tuple[int, ...], expected: int) -> None:
    assert learning_streak(_days(*offsets), TODAY) == expected


def test_adding_today_never_decreases_the_streak() -> None:
    before = learning_streak(_days(1, 2, 3), TODAY)
    after = learning_streak(_days(0, 1, 2, 3), TODAY)
    assert (before, after) == (3, 4)


# --------------------------------------------------------------------------- week_days


def test_week_start_is_monday() -> None:
    assert week_start(date(2027, 1, 14)) == date(2027, 1, 11)  # Thursday -> Monday
    assert week_start(date(2027, 1, 11)) == date(2027, 1, 11)
    assert week_start(date(2027, 1, 17)) == date(2027, 1, 11)  # Sunday stays in the same week
    assert week_start(date(2027, 1, 1)) == date(2026, 12, 28)  # across a year boundary


def test_week_days_counts_monday_to_today() -> None:
    monday = date(2027, 1, 11)
    days = {monday - timedelta(days=1), monday, monday + timedelta(days=2), monday + timedelta(days=5)}
    assert week_days(days, monday) == 1  # last Sunday belongs to the previous week
    assert week_days(days, monday + timedelta(days=3)) == 2  # Thursday: the Saturday is in the future
    assert week_days(days, monday + timedelta(days=6)) == 3
    assert week_days(set(), monday) == 0
    full = {monday + timedelta(days=i) for i in range(-3, 10)}
    assert week_days(full, monday + timedelta(days=6)) == 7


# --------------------------------------------------------------------------- milestone_bar


@pytest.mark.parametrize(
    ("n", "goal", "expected"),
    [
        (0, 7, 0),
        (1, 7, 14),  # floor(14.28)
        (2, 3, 66),  # floor(66.67)
        (3, 3, 100),
        (5, 3, 100),  # capped
        (7, 1, 100),
        (6, 7, 85),
        (-1, 7, 0),
    ],
)
def test_milestone_bar(n: int, goal: int, expected: int) -> None:
    assert milestone_bar(n, goal) == expected


@pytest.mark.parametrize("goal", [0, -3])
def test_milestone_bar_rejects_goals_below_one(goal: int) -> None:
    with pytest.raises(ValueError):
        milestone_bar(1, goal)


def test_default_weekly_goal_is_seven() -> None:
    assert DEFAULT_WEEKLY_GOAL == 7  # Req 10.8
