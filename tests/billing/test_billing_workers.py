"""Billing Celery tasks and beat schedule (paid-access task 9.13; Req 9.2, 9.4, 28.10).

Tasks run on an eager app (no Redis) with the jobs overridden by
``set_billing_jobs``. The tests are synchronous because the task bodies call
``asyncio.run`` themselves.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest

from ddi_ai.access.model import Scope
from ddi_ai.billing.entitlements import InMemoryEntitlementStore
from ddi_ai.billing.webhooks import (
    MAX_RETRIES,
    PROCESS_TASK_NAME,
    RETRY_COUNTDOWNS_S,
    InMemoryWebhookStore,
    ProcessResult,
    ReviewItem,
    StoredEvent,
)
from ddi_ai.security.audit import InMemoryAuditStore
from ddi_ai.workers.billing import (
    ACTION_ENTITLEMENT_EXPIRED,
    ACTION_WEBHOOK_IDS_PURGED,
    EXPIRE_TASK_NAME,
    PURGE_TASK_NAME,
    InMemoryBillingJobs,
    retry_countdown,
    set_billing_jobs,
)
from ddi_ai.workers.celery_app import celery_settings, make_celery_app

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def app():
    return make_celery_app(eager=True)


@pytest.fixture(autouse=True)
def _reset_jobs() -> Iterator[None]:
    yield
    set_billing_jobs(None)


# --- beat schedule -----------------------------------------------------------------------


def _entries_by_task(schedule: dict) -> dict[str, dict]:
    return {entry["task"]: entry for entry in schedule.values()}


def test_beat_schedule_runs_expiry_every_30s_and_purge_daily(app) -> None:
    for schedule in (app.conf.beat_schedule, celery_settings("redis://localhost:6380/0")["beat_schedule"]):
        entries = _entries_by_task(schedule)
        assert entries[EXPIRE_TASK_NAME]["schedule"] == 30
        assert entries[PURGE_TASK_NAME]["schedule"] == 24 * 3600
    for name in (PROCESS_TASK_NAME, EXPIRE_TASK_NAME, PURGE_TASK_NAME):
        assert name in app.tasks


def test_retry_countdowns_fit_in_60_seconds() -> None:
    assert len(RETRY_COUNTDOWNS_S) == MAX_RETRIES
    assert sum(retry_countdown(i) for i in range(MAX_RETRIES)) <= 60


# --- Entitlement expiry --------------------------------------------------------------------


def test_expiry_task_expires_only_due_entitlements_and_audits_each(app) -> None:
    store = InMemoryEntitlementStore(clock=lambda: T0)
    audit = InMemoryAuditStore()
    user = uuid.uuid4()
    due = store.grant(user, Scope.all_catalogue(), source="admin_grant", valid_until=T0 + timedelta(hours=1)).after
    later = store.grant(user, Scope.program_builder(), source="admin_grant", valid_until=T0 + timedelta(hours=3)).after
    open_ended = store.grant(user, Scope.course("docker"), source="admin_grant").after
    now = T0 + timedelta(hours=2)
    set_billing_jobs(InMemoryBillingJobs(entitlements=store, audit=audit, clock=lambda: now))

    assert app.tasks[EXPIRE_TASK_NAME].apply().get() == {"expired": 1}

    status = {r.id: r.status for r in store.entitlements(user)}
    assert status == {due.id: "expired", later.id: "active", open_ended.id: "active"}
    entries = [r for r in audit.records if r.action == ACTION_ENTITLEMENT_EXPIRED]
    assert len(entries) == 1
    assert entries[0].target_id == str(user)
    assert entries[0].details["entitlement_id"] == str(due.id)
    assert (entries[0].details["previous_status"], entries[0].details["status"]) == ("active", "expired")

    # A second run finds nothing more to expire.
    assert app.tasks[EXPIRE_TASK_NAME].apply().get() == {"expired": 0}
    assert len([r for r in audit.records if r.action == ACTION_ENTITLEMENT_EXPIRED]) == 1


# --- webhook processing retries ---------------------------------------------------------------


class FlakyJobs:
    """Fails ``failures`` times, then processes; records each ``final_attempt`` flag."""

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls: list[tuple[str, bool]] = []

    async def process_event(self, event_id: str, *, final_attempt: bool) -> ProcessResult:
        self.calls.append((event_id, final_attempt))
        if len(self.calls) <= self.failures:
            raise RuntimeError("database unavailable")
        return ProcessResult(event_id, "applied", str(uuid.uuid4()))

    async def expire_entitlements(self) -> int:  # pragma: no cover - not used here
        return 0

    async def purge_webhook_events(self) -> int:  # pragma: no cover - not used here
        return 0


def test_process_task_retries_until_success(app) -> None:
    jobs = FlakyJobs(failures=2)
    set_billing_jobs(jobs)

    result = app.tasks[PROCESS_TASK_NAME].apply(args=["evt_ok"])

    assert result.successful()
    assert result.get() == {"event_id": "evt_ok", "outcome": "applied"}  # no user id in the result
    assert jobs.calls == [("evt_ok", False)] * 3


def test_process_task_passes_final_attempt_on_last_retry_then_fails(app) -> None:
    jobs = FlakyJobs(failures=100)
    set_billing_jobs(jobs)

    result = app.tasks[PROCESS_TASK_NAME].apply(args=["evt_bad"])

    assert result.failed()
    assert len(jobs.calls) == MAX_RETRIES + 1
    assert [final for _, final in jobs.calls] == [False] * MAX_RETRIES + [True]


# --- processed webhook-id retention -------------------------------------------------------------


def _event(event_id: str, processed_at: datetime | None) -> StoredEvent:
    return StoredEvent(
        event_id=event_id, type="invoice.paid", created=T0, payload_ct=b"x", processed_at=processed_at
    )


def test_purge_removes_only_processed_events_older_than_30_days(app) -> None:
    now = T0 + timedelta(days=60)
    store = InMemoryWebhookStore(clock=lambda: now)
    for event in (
        _event("evt_old", now - timedelta(days=31)),
        _event("evt_recent", now - timedelta(days=29)),
        _event("evt_unprocessed", None),
        _event("evt_old_review", now - timedelta(days=40)),
    ):
        store.events[event.event_id] = event
    store.reviews["evt_old_review"] = ReviewItem("evt_old_review", "purchase:missing", now)  # FK keeps it
    set_billing_jobs(InMemoryBillingJobs(webhooks=store, clock=lambda: now))

    assert app.tasks[PURGE_TASK_NAME].apply().get() == {"purged": 1}

    assert set(store.events) == {"evt_recent", "evt_unprocessed", "evt_old_review"}
    entries = [r for r in store.audit_log.records if r.action == ACTION_WEBHOOK_IDS_PURGED]
    assert [e.details["count"] for e in entries] == [1]
