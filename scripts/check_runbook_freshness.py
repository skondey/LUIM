"""Fail when the incident-response runbook is overdue for review (paid-access task 25.5; Req 23.3).

Reads the YAML front matter of ``docs/security/incident_runbook.md`` and checks
``last_reviewed`` (``YYYY-MM-DD``). The check fails when the front matter or
the field is missing, the value is not a valid date, or the date is more than
12 months before today (a review on 2026-11-02 passes up to and including
2027-11-02). Exit status: 0 fresh, 1 failed.

Usage::

    python scripts/check_runbook_freshness.py
    python scripts/check_runbook_freshness.py --today 2027-11-03       # tests / dry runs
    python scripts/check_runbook_freshness.py --path other_runbook.md
"""

from __future__ import annotations

import argparse
import calendar
import re
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUNBOOK = REPO_ROOT / "docs" / "security" / "incident_runbook.md"
MAX_AGE_MONTHS = 12

_FRONT_MATTER = re.compile(r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_LAST_REVIEWED = re.compile(r"^last_reviewed:[ \t]*(.*?)[ \t]*(?:#.*)?$", re.MULTILINE)
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class RunbookError(ValueError):
    """The runbook's ``last_reviewed`` is missing or invalid."""


def last_reviewed(text: str) -> date:
    """The ``last_reviewed`` date from the front matter; :class:`RunbookError` if missing or invalid."""
    front = _FRONT_MATTER.match(text)
    if front is None:
        raise RunbookError("no YAML front matter (the file must start with a '---' block)")
    found = _LAST_REVIEWED.findall(front.group(1))
    if not found:
        raise RunbookError("last_reviewed is missing from the front matter")
    if len(found) > 1:
        raise RunbookError("last_reviewed appears more than once in the front matter")
    value = found[0].strip().strip("'\"")
    if not _ISO_DATE.match(value):
        raise RunbookError(f"last_reviewed {value!r} is not a YYYY-MM-DD date")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise RunbookError(f"last_reviewed {value!r} is not a valid date") from None


def months_after(day: date, months: int) -> date:
    """``day`` plus ``months`` calendar months; the 29-31st clamp to the month's last day."""
    year, month0 = divmod(day.year * 12 + day.month - 1 + months, 12)
    month = month0 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def check(text: str, today: date, max_age_months: int = MAX_AGE_MONTHS) -> tuple[bool, str]:
    """``(ok, message)`` for the runbook text on ``today``."""
    try:
        reviewed = last_reviewed(text)
    except RunbookError as exc:
        return False, str(exc)
    due = months_after(reviewed, max_age_months)
    if today > due:
        return False, f"last reviewed {reviewed.isoformat()}: older than {max_age_months} months (review was due by {due.isoformat()})"
    return True, f"last reviewed {reviewed.isoformat()} (next review due by {due.isoformat()})"


def _iso_day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD date: {value!r}") from None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--path", type=Path, default=DEFAULT_RUNBOOK, help="runbook file (default docs/security/incident_runbook.md)")
    parser.add_argument("--today", type=_iso_day, default=None, help="date to check against (default: today)")
    args = parser.parse_args(argv)
    today = args.today or date.today()
    try:
        text = args.path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"check_runbook_freshness: FAIL {args.path}: cannot read ({type(exc).__name__})", file=sys.stderr)
        return 1
    ok, message = check(text, today)
    if not ok:
        print(f"check_runbook_freshness: FAIL {args.path}: {message}", file=sys.stderr)
        return 1
    print(f"check_runbook_freshness: OK {args.path}: {message}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
