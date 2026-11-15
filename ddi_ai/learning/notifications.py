"""Pure run selection for the Notifications_Button panel (design Part E, Req 20.5).

The panel lists up to 20 generation runs that the caller started (``params.owner_id``), whose
status is awaiting approval, completed or failed, and whose latest status change
(``updated_at``) happened in the 168 hours before the panel opened (``now - 168 h <= changed_at
<= now``), newest status change first (ties by run id). Runs without an id cannot be linked to
``/runs/:id`` and are left out.

``run_awaiting_approval`` is the same rule as ``ddi_ai.api.routers.runs.awaiting_approval``
(review mode, paused, ``spec`` completed). It is repeated here so this module does not import the
API layer; ``tests/learning/test_notifications.py`` checks that the two agree. A run paused for
any other reason (for example a billing pause) is not listed.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from ddi_ai.models.run import GenerationRun

NotificationStatus = Literal["awaiting_approval", "completed", "failed"]

NOTIFICATION_WINDOW = timedelta(hours=168)
MAX_NOTIFICATIONS = 20


@dataclass(frozen=True)
class Notification:
    run_id: str
    status: NotificationStatus
    changed_at: datetime


def run_awaiting_approval(run: GenerationRun) -> bool:
    completed = run.checkpoint.completed_task_ids if run.checkpoint else []
    return run.mode == "review" and run.status == "paused" and "spec" in completed


def notification_status(run: GenerationRun) -> NotificationStatus | None:
    """The panel status of ``run``, or ``None`` when the run is not listed in the panel."""
    if run.status == "completed":
        return "completed"
    if run.status == "failed":
        return "failed"
    if run_awaiting_approval(run):
        return "awaiting_approval"
    return None


def run_owner(run: GenerationRun) -> str | None:
    owner = run.params.get("owner_id")
    return owner if isinstance(owner, str) else None


def select_notifications(
    runs: Iterable[GenerationRun],
    owner_id: str,
    now: datetime,
    *,
    window: timedelta = NOTIFICATION_WINDOW,
    limit: int = MAX_NOTIFICATIONS,
) -> list[Notification]:
    """The caller's notifiable runs changed in ``[now - window, now]``, newest first, ``<= limit``."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    earliest = now - window
    picked: dict[str, Notification] = {}
    for run in runs:
        if run.id is None or run_owner(run) != owner_id:
            continue
        status = notification_status(run)
        if status is None or not (earliest <= run.updated_at <= now):
            continue
        run_id = str(run.id)
        current = picked.get(run_id)
        # The same run seen twice (e.g. two store reads): keep its latest state.
        if current is None or run.updated_at > current.changed_at:
            picked[run_id] = Notification(run_id=run_id, status=status, changed_at=run.updated_at)
    # Two stable sorts: run id ascending breaks ties of the newest-first order exactly.
    ordered = sorted(picked.values(), key=lambda n: n.run_id)
    ordered.sort(key=lambda n: n.changed_at, reverse=True)
    return ordered[: max(0, limit)]
