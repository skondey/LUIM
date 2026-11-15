"""Pure learning arithmetic: Course_Progress, Learning_Days, streak and weekly count (design Part E).

- ``course_progress(completed, current_lessons)``: ``floor(100 * done / lessons)``, where ``done``
  counts only completions of lessons that currently belong to the course, and 0 for a course
  with no lessons (Req 15.6, 15.7).
- ``resolve_zone(tz)``: the IANA zone the browser reported, or UTC when it is empty, not a
  string, too long or unknown (Req 10.2). ``tzdata`` is pinned so this works on Windows and
  slim images that ship no system zone database.
- ``learning_days(events, tz)``: the set of local dates of the Learning_Events in ``tz``. A naive
  event time is read as UTC.
- ``learning_streak(days, today)``: start at ``today`` when it is a Learning_Day, else at the day
  before; count consecutive Learning_Days going back from the start (0 when the start is not one).
- ``week_days(days, today)``: distinct Learning_Days from Monday of ``today``'s ISO week up to and
  including ``today`` (0 to 7, Req 10.4).
- ``milestone_bar(n, goal)``: ``min(100, floor(100 * n / goal))`` (Req 10.4).

Everything here is pure: the caller supplies the current time.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_WEEKLY_GOAL = 7  # Req 10.8: used while the user has saved no Weekly_Goal
MIN_WEEKLY_GOAL = 1
MAX_WEEKLY_GOAL = 7
MAX_ZONE_CHARS = 255  # longer than any IANA key; anything longer is treated as unknown

ZoneArg = str | tzinfo | None


def course_progress(completed: Iterable[str], current_lessons: Iterable[str]) -> int:
    """Whole percentage (rounded down) of the current lessons that have a Lesson_Completion."""
    lessons = set(current_lessons)
    if not lessons:
        return 0
    done = len(lessons.intersection(completed))
    return (100 * done) // len(lessons)


def resolve_zone(tz: ZoneArg) -> tzinfo:
    """The zone for ``tz``; UTC when ``tz`` is empty, not a string or not a known IANA key."""
    if isinstance(tz, tzinfo):
        return tz
    if not isinstance(tz, str):
        return UTC
    key = tz.strip()
    if not key or len(key) > MAX_ZONE_CHARS:
        return UTC
    try:
        return ZoneInfo(key)
    except (ZoneInfoNotFoundError, ValueError, OSError, TypeError):
        # ValueError: malformed keys (absolute paths, "..", NUL); OSError: directories and
        # names the file system refuses (seen on Windows).
        return UTC


def local_date(moment: datetime, tz: ZoneArg) -> date:
    """The calendar date of ``moment`` in ``tz``; a naive ``moment`` is read as UTC."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(resolve_zone(tz)).date()


def learning_days(events: Iterable[datetime], tz: ZoneArg) -> frozenset[date]:
    """The distinct local dates, in ``tz``, on which at least one Learning_Event happened."""
    zone = resolve_zone(tz)
    return frozenset(local_date(moment, zone) for moment in events)


def learning_streak(days: Iterable[date], today: date) -> int:
    """Consecutive Learning_Days ending today, or ending yesterday when today has none yet."""
    have = set(days)
    day = today if today in have else today - timedelta(days=1)
    streak = 0
    while day in have:
        streak += 1
        day -= timedelta(days=1)
    return streak


def week_start(today: date) -> date:
    """Monday of ``today``'s ISO week."""
    return today - timedelta(days=today.weekday())


def week_days(days: Iterable[date], today: date) -> int:
    """Distinct Learning_Days from Monday of the current ISO week up to and including today."""
    monday = week_start(today)
    return len({d for d in days if monday <= d <= today})


def milestone_bar(n: int, goal: int) -> int:
    """Bar fill: ``n / goal`` as a whole percentage rounded down and capped at 100."""
    if goal < MIN_WEEKLY_GOAL:
        raise ValueError(f"weekly goal must be at least {MIN_WEEKLY_GOAL}, got {goal}")
    if n <= 0:
        return 0
    return min(100, (100 * n) // goal)
