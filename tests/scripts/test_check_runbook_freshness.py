"""scripts/check_runbook_freshness.py and the incident runbook (paid-access task 25.5; Req 23.3)."""

from __future__ import annotations

from datetime import date

import pytest

from tests.scripts._load import load_script

fresh = load_script("check_runbook_freshness")


def doc(front: str) -> str:
    return f"---\n{front}\n---\n\n# Runbook\n"


@pytest.mark.parametrize(
    ("today", "ok"),
    [
        (date(2026, 11, 2), True),
        (date(2027, 11, 2), True),  # exactly 12 months: still fresh
        (date(2027, 11, 3), False),
    ],
)
def test_twelve_month_limit(today: date, ok: bool) -> None:
    assert fresh.check(doc("last_reviewed: 2026-11-02"), today)[0] is ok


def test_leap_day_review_is_due_on_the_28th() -> None:
    text = doc("last_reviewed: '2024-02-29'")
    assert fresh.check(text, date(2025, 2, 28))[0] is True
    assert fresh.check(text, date(2025, 3, 1))[0] is False


@pytest.mark.parametrize(
    "text",
    [
        "# Runbook without front matter\nlast_reviewed: 2026-11-02\n",
        doc("owner: someone"),
        doc("last_reviewed: soon"),
        doc("last_reviewed: 2026-02-30"),
        doc("last_reviewed: 2026-11-02\nlast_reviewed: 2026-11-03"),
    ],
)
def test_missing_or_invalid_last_reviewed_fails(text: str) -> None:
    ok, message = fresh.check(text, date(2026, 11, 2))
    assert ok is False
    assert "last_reviewed" in message or "front matter" in message


def test_main_with_today_option(tmp_path) -> None:
    runbook = tmp_path / "runbook.md"
    runbook.write_text(doc("last_reviewed: 2026-11-02"), encoding="utf-8")
    assert fresh.main(["--path", str(runbook), "--today", "2027-11-02"]) == 0
    assert fresh.main(["--path", str(runbook), "--today", "2027-11-03"]) == 1
    assert fresh.main(["--path", str(tmp_path / "missing.md"), "--today", "2027-11-02"]) == 1


def test_committed_runbook_is_fresh_and_complete() -> None:
    text = fresh.DEFAULT_RUNBOOK.read_text(encoding="utf-8")
    assert fresh.last_reviewed(text) == date(2026, 11, 2)
    assert fresh.check(text, date(2026, 11, 2))[0] is True
    for required in (
        "Roles and contact routes",
        "Severity classes",
        "/api/admin/security/revoke-all-sessions",
        "/api/admin/security/rotate-jwt-key",
        "/api/admin/audit/verify",
        "without undue delay",
        "72 hours",
    ):
        assert required in text, required
