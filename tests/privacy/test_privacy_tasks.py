"""Privacy Celery tasks and beat schedule (paid-access task 13.8; Req 21.5, 21.7, 22.2).

Tasks run on an eager app (no Redis, no database) with the services overridden by
``set_deletion_service``, ``set_export_service`` and ``set_retention_setup``. The
tests are synchronous because the task bodies call ``asyncio.run`` themselves.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from celery.exceptions import Retry

from ddi_ai.privacy.deletion import RunResult
from ddi_ai.privacy.export import BUILD_TASK_NAME, NOTICE_TASK_NAME, set_export_service
from ddi_ai.privacy.retention import (
    ACTION_RETENTION_COMPLETED,
    ACTION_RETENTION_STARTED,
    CATEGORY_ASSISTANT_CONVERSATIONS,
    ConversationRecord,
    InMemoryConversationPurger,
)
from ddi_ai.security.audit import AuditEntry
from ddi_ai.workers.celery_app import celery_settings, make_celery_app
from ddi_ai.workers.privacy import (
    DELETION_LIMIT,
    DELETION_TASK_NAME,
    EXPORT_PURGE_TASK_NAME,
    RETENTION_TASK_NAME,
    RetentionSetup,
    set_deletion_service,
    set_retention_setup,
)


@pytest.fixture
def app():
    return make_celery_app(eager=True)


@pytest.fixture(autouse=True)
def _reset_overrides() -> Iterator[None]:
    yield
    set_deletion_service(None)
    set_export_service(None)
    set_retention_setup(None)


class FakeDeletionService:
    """Records ``run_due`` calls (what ``run_due_blocking`` drives)."""

    def __init__(self, results: list[RunResult]) -> None:
        self.results = results
        self.limits: list[int] = []

    async def run_due(self, now: datetime | None = None, *, limit: int = 100) -> list[RunResult]:
        self.limits.append(limit)
        return self.results


class FakeExportService:
    def __init__(self, purged: int) -> None:
        self.purged = purged
        self.calls = 0

    async def purge_expired(self) -> int:
        self.calls += 1
        return self.purged


class AuditRecorder:
    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    async def __call__(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


# --- registration and beat schedule -----------------------------------------------------


def _entries_by_task(schedule: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {entry["task"]: entry for entry in schedule.values()}


def test_privacy_tasks_registered_and_scheduled(app) -> None:
    for name in (BUILD_TASK_NAME, NOTICE_TASK_NAME, DELETION_TASK_NAME, EXPORT_PURGE_TASK_NAME, RETENTION_TASK_NAME):
        assert name in app.tasks
    for schedule in (app.conf.beat_schedule, celery_settings("redis://localhost:6380/0")["beat_schedule"]):
        entries = _entries_by_task(schedule)
        assert entries[DELETION_TASK_NAME]["schedule"] == 5 * 60
        assert entries[EXPORT_PURGE_TASK_NAME]["schedule"] == 24 * 3600
        assert entries[RETENTION_TASK_NAME]["schedule"] == 24 * 3600
        # Existing entries are still there next to the privacy ones.
        assert "security.alerts_tick" in entries
        assert "billing.expire_entitlements" in entries


# --- deletion step runner -----------------------------------------------------------------


def test_deletion_task_runs_open_requests_through_run_due_blocking(app) -> None:
    done, blocked = uuid.uuid4(), uuid.uuid4()
    service = FakeDeletionService(
        [
            RunResult(done, completed=True, attempted=("erase_email",)),
            RunResult(blocked, completed=False, attempted=("cancel_subscriptions",), blocked_on="cancel_subscriptions"),
        ]
    )
    set_deletion_service(service)  # type: ignore[arg-type]

    result = app.tasks[DELETION_TASK_NAME].delay().get()

    assert service.limits == [DELETION_LIMIT]
    assert result["requests"] == 2
    assert result["completed"] == 1
    assert [r["request_id"] for r in result["results"]] == [str(done), str(blocked)]
    assert result["results"][1]["blocked_on"] == "cancel_subscriptions"


# --- export file purge ---------------------------------------------------------------------


def test_export_purge_task_calls_purge_expired(app) -> None:
    service = FakeExportService(purged=2)
    set_export_service(service)  # type: ignore[arg-type]

    assert app.tasks[EXPORT_PURGE_TASK_NAME].delay().get() == {"purged": 2}
    assert service.calls == 1


# --- retention purge -----------------------------------------------------------------------


def test_retention_task_runs_purgers_and_audits_start_and_end(app) -> None:
    now = datetime.now(UTC)
    records = {
        "old": ConversationRecord(last_message_at=now - timedelta(days=2)),
        "fresh": ConversationRecord(last_message_at=now),
    }
    audit = AuditRecorder()
    set_retention_setup(RetentionSetup([InMemoryConversationPurger(records, timedelta(hours=24))], audit=audit))

    result = app.tasks[RETENTION_TASK_NAME].delay().get()

    assert result["ok"] is True
    assert result["counts"] == {CATEGORY_ASSISTANT_CONVERSATIONS: 1}
    assert result["retry_after_s"] is None
    assert set(records) == {"fresh"}
    assert [e.action for e in audit.entries] == [ACTION_RETENTION_STARTED, ACTION_RETENTION_COMPLETED]
    assert audit.entries[1].details["counts"] == {CATEGORY_ASSISTANT_CONVERSATIONS: 1}


def test_failed_retention_run_is_retried_after_an_hour(app, monkeypatch) -> None:
    purger = InMemoryConversationPurger({}, timedelta(hours=24))
    purger.unavailable = True
    set_retention_setup(RetentionSetup([purger], audit=AuditRecorder()))
    task = app.tasks[RETENTION_TASK_NAME]
    countdowns: list[Any] = []

    def fake_retry(*args: Any, **kwargs: Any) -> Retry:
        countdowns.append(kwargs.get("countdown"))
        return Retry("retry", None)

    monkeypatch.setattr(task, "retry", fake_retry)

    with pytest.raises(Retry):
        task()

    assert countdowns == [3600]
