"""Task 5.2: example tests for ``ddi_ai.learning.notifications`` (design Part E, Req 20.5).

Property 25 (selection over generated runs) is task 5.3's
``tests/learning/test_notifications_property.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from ddi_ai.learning.notifications import (
    MAX_NOTIFICATIONS,
    NOTIFICATION_WINDOW,
    notification_status,
    run_awaiting_approval,
    select_notifications,
)
from ddi_ai.models.run import Checkpoint, GenerationRun

NOW = datetime(2027, 1, 15, 12, 0, tzinfo=UTC)
OWNER = "user-1"


def _run(
    status: str = "completed",
    *,
    changed: datetime = NOW - timedelta(hours=1),
    owner: object = OWNER,
    mode: str = "auto",
    phases: tuple[str, ...] = (),
    run_id: UUID | None = None,
    with_id: bool = True,
) -> GenerationRun:
    rid = (run_id or uuid4()) if with_id else None
    created = changed - timedelta(days=30)
    started = None if status in ("queued", "cancelled") else created
    finished = changed if status in ("completed", "failed", "cancelled") else None
    checkpoint = (
        Checkpoint(run_id=rid, phase="spec", completed_task_ids=list(phases), created_at=created)
        if phases and rid is not None
        else None
    )
    params = {} if owner is None else {"owner_id": owner}
    return GenerationRun(
        id=rid,
        program_name="Docker",
        mode=mode,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        params=params,  # type: ignore[arg-type]
        checkpoint=checkpoint,
        started_at=started,
        finished_at=finished,
        created_at=created,
        updated_at=changed,
    )


def _awaiting(**kw: object) -> GenerationRun:
    return _run("paused", mode="review", phases=("understand", "spec"), **kw)  # type: ignore[arg-type]


def test_window_and_limit_constants() -> None:
    assert NOTIFICATION_WINDOW == timedelta(hours=168)
    assert MAX_NOTIFICATIONS == 20


@pytest.mark.parametrize(
    ("run", "expected"),
    [
        (_run("completed"), "completed"),
        (_run("failed"), "failed"),
        (_awaiting(), "awaiting_approval"),
        (_run("paused", mode="review", phases=("understand",)), None),  # spec not done yet
        (_run("paused", mode="auto", phases=("understand", "spec")), None),  # e.g. a billing pause
        (_run("running"), None),
        (_run("queued"), None),
        (_run("cancelled"), None),
    ],
)
def test_notification_status(run: GenerationRun, expected: str | None) -> None:
    assert notification_status(run) == expected


def test_awaiting_rule_matches_the_runs_router() -> None:
    runs_router = pytest.importorskip("ddi_ai.api.routers.runs")
    samples = [
        _awaiting(),
        _run("paused", mode="review", phases=("understand",)),
        _run("paused", mode="auto", phases=("understand", "spec")),
        _run("paused", mode="review"),
        _run("completed", mode="review", phases=("understand", "spec")),
    ]
    for run in samples:
        assert run_awaiting_approval(run) == runs_router.awaiting_approval(run)


def test_only_the_callers_notifiable_runs_in_the_window_newest_first() -> None:
    newest = _run("failed", changed=NOW - timedelta(minutes=5))
    middle = _awaiting(changed=NOW - timedelta(hours=10))
    oldest_in = _run("completed", changed=NOW - NOTIFICATION_WINDOW)  # boundary is included
    runs = [
        oldest_in,
        _run("completed", changed=NOW - NOTIFICATION_WINDOW - timedelta(seconds=1)),  # too old
        _run("completed", changed=NOW + timedelta(seconds=1)),  # after the panel opened
        _run("completed", owner="someone-else"),
        _run("completed", owner=None),
        _run("completed", owner=123),  # non-string owner ids never match
        _run("running"),
        _run("completed", with_id=False),  # cannot be linked to /runs/:id
        newest,
        middle,
    ]
    picked = select_notifications(runs, OWNER, NOW)
    assert [n.run_id for n in picked] == [str(newest.id), str(middle.id), str(oldest_in.id)]
    assert [n.status for n in picked] == ["failed", "awaiting_approval", "completed"]
    assert [n.changed_at for n in picked] == [newest.updated_at, middle.updated_at, oldest_in.updated_at]


def test_at_most_twenty_newest_kept() -> None:
    runs = [_run("completed", changed=NOW - timedelta(minutes=i)) for i in range(30)]
    picked = select_notifications(runs, OWNER, NOW)
    assert len(picked) == 20
    assert [n.run_id for n in picked] == [str(r.id) for r in runs[:20]]
    assert select_notifications(runs, OWNER, NOW, limit=3) == picked[:3]


def test_equal_change_times_are_ordered_by_run_id() -> None:
    at = NOW - timedelta(hours=2)
    ids = [UUID(int=3), UUID(int=1), UUID(int=2)]
    runs = [_run("completed", changed=at, run_id=i) for i in ids]
    picked = select_notifications(runs, OWNER, NOW)
    assert [n.run_id for n in picked] == sorted(str(i) for i in ids)


def test_a_run_seen_twice_is_listed_once_with_its_latest_state() -> None:
    rid = uuid4()
    earlier = _awaiting(changed=NOW - timedelta(hours=5), run_id=rid)
    later = _run("completed", changed=NOW - timedelta(hours=1), run_id=rid)
    picked = select_notifications([earlier, later], OWNER, NOW)
    assert len(picked) == 1
    assert (picked[0].status, picked[0].changed_at) == ("completed", later.updated_at)


def test_no_matching_runs_gives_an_empty_list() -> None:
    assert select_notifications([], OWNER, NOW) == []
    assert select_notifications([_run("running")], OWNER, NOW) == []


def test_now_must_be_aware() -> None:
    with pytest.raises(ValueError):
        select_notifications([], OWNER, datetime(2027, 1, 15, 12, 0))
