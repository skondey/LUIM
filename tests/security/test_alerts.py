"""Unit tests for ddi_ai.security.alerts and the security beat job (Req 20.8, 23.1, 23.9, 28.6)."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from ddi_ai.accounts.mailer import FakeMailer
from ddi_ai.billing.caps import CapLimits, CapService, InMemoryCostUsageStore
from ddi_ai.security.alerts import (
    ACTION_ALERT_EMAIL_FAILED,
    ACTION_ALERT_RAISED,
    EMAIL_ATTEMPT_OFFSETS,
    KIND_AUDIT_WRITE_FAILED,
    KIND_WEBHOOK_PROCESSING_FAILED,
    MAX_EMAIL_ATTEMPTS,
    AlertDispatcher,
    InMemoryAlertStore,
    InMemoryOutOfBandQueue,
    StaticAdminRecipients,
    sanitize_payload,
)
from ddi_ai.security.anomaly import FAILED_SIGNINS_PLATFORM, AnomalyDetector, InMemoryAnomalyStore
from ddi_ai.workers.security import TICK_TASK_NAME, AlertJobs, set_security_jobs

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
ADMINS = ["root@example.com", "ops@example.org"]


class Clock:
    def __init__(self, at: datetime = T0) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at

    def advance(self, **kwargs: float) -> None:
        self.at += timedelta(**kwargs)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store() -> InMemoryAlertStore:
    return InMemoryAlertStore()


@pytest.fixture
def mailer() -> FakeMailer:
    return FakeMailer()


@pytest.fixture
def oob() -> InMemoryOutOfBandQueue:
    return InMemoryOutOfBandQueue()


def make_dispatcher(store, mailer, clock, oob=None, *, inline=True, recipients=None) -> AlertDispatcher:
    return AlertDispatcher(
        store,
        mailer,
        recipients if recipients is not None else StaticAdminRecipients(list(ADMINS)),
        out_of_band=oob,
        app_name="DDI-AI",
        deliver_inline=inline,
        clock=clock,
    )


def audit_actions(store: InMemoryAlertStore) -> list[str]:
    return [r.action for r in store.audit_log.records]


# --- payloads -----------------------------------------------------------------------------------


def test_sanitize_payload_keeps_ids_and_removes_pii_and_secrets() -> None:
    user = str(uuid.uuid4())
    clean = sanitize_payload(
        {
            "user_id": user,
            "email": "alice@example.com",
            "note": "from alice@example.com at 203.0.113.9",
            "source_ip": "203.0.113.9",
            "api_key": "sk_live_abcdefgh12345678",
            "spend_usd": 8.5,
            "nested": {"user_ids": [user], "password": "hunter2"},
        }
    )
    text = json.dumps(clean)
    assert clean["user_id"] == user and clean["nested"]["user_ids"] == [user]
    assert "@" not in text and "203.0.113.9" not in text
    assert "hunter2" not in text and "sk_live" not in text
    assert clean["spend_usd"] == "8.5"  # the Audit_Log refuses floats


# --- raising and delivery -----------------------------------------------------------------------


async def test_send_alert_records_row_and_audit_and_emails_every_admin(store, mailer, clock) -> None:
    dispatcher = make_dispatcher(store, mailer, clock)
    user = str(uuid.uuid4())
    record = await dispatcher.send_alert("failed_signins_account", {"user_ids": [user], "observed_count": 11})

    assert record is not None
    row = store.alerts[record.id]
    assert row.kind == "failed_signins_account"
    assert row.email_attempts == 1 and row.email_sent_at == T0
    assert audit_actions(store) == [ACTION_ALERT_RAISED]
    assert store.audit_log.records[0].details["payload"]["user_ids"] == [user]
    assert sorted(m.to for m in mailer.outbox) == sorted(ADMINS)
    body = mailer.outbox[0].body
    assert "failed_signins_account" in body and user in body and "2026-03-01T12:00:00Z" in body


async def test_dispatcher_is_a_cap_alert_sink(store, mailer, clock) -> None:
    dispatcher = make_dispatcher(store, mailer, clock, inline=False)
    caps = CapService(
        InMemoryCostUsageStore(),
        CapLimits(gen_user=Decimal("10"), gen_platform=Decimal("1000")),
        alerts=dispatcher,
        clock=clock,
    )
    user = str(uuid.uuid4())
    await caps.record_generation(user, "8")
    [row] = store.alerts.values()
    assert row.kind == "cap_80" and row.payload["scope_id"] == user
    assert row.email_attempts == 0 and mailer.outbox == []  # mailed by the next beat tick

    assert await dispatcher.retry_due() == 1
    assert len(mailer.outbox) == len(ADMINS)


async def test_failed_emails_are_retried_three_times_within_15_minutes(store, mailer, clock) -> None:
    mailer.fail = True
    dispatcher = make_dispatcher(store, mailer, clock)
    record = await dispatcher.send_alert(FAILED_SIGNINS_PLATFORM, {"observed_count": 51})
    assert record is not None and store.alerts[record.id].email_attempts == 1

    attempts_at = []
    for _ in range(16):
        clock.advance(minutes=1)
        before = store.alerts[record.id].email_attempts
        await dispatcher.retry_due()
        if store.alerts[record.id].email_attempts > before:
            attempts_at.append(clock() - T0)

    assert store.alerts[record.id].email_attempts == MAX_EMAIL_ATTEMPTS == 4
    assert attempts_at == list(EMAIL_ATTEMPT_OFFSETS[1:])
    assert all(offset < timedelta(minutes=15) for offset in attempts_at)
    failures = [r for r in store.audit_log.records if r.action == ACTION_ALERT_EMAIL_FAILED]
    assert [r.details["attempt"] for r in failures] == [1, 2, 3, 4]
    assert failures[-1].details["final"] is True
    assert store.alerts[record.id].email_sent_at is None  # stays visible until acknowledged


async def test_retry_succeeds_after_transient_failure_and_ack_stops_mail(store, mailer, clock) -> None:
    mailer.fail = True
    dispatcher = make_dispatcher(store, mailer, clock)
    first = await dispatcher.send_alert("webhook_signature_failures", {"observed_count": 11})
    second = await dispatcher.send_alert("data_exports_platform", {"observed_count": 6})
    await store.acknowledge(second.id, str(uuid.uuid4()), clock())

    mailer.fail = False
    clock.advance(minutes=2)
    assert await dispatcher.retry_due() == 1
    assert store.alerts[first.id].email_sent_at == clock()
    assert {m.subject for m in mailer.outbox} == {"[DDI-AI] Admin alert: webhook_signature_failures"}


async def test_no_active_admin_counts_as_failed_attempt(store, mailer, clock) -> None:
    dispatcher = make_dispatcher(store, mailer, clock, recipients=StaticAdminRecipients([]))
    record = await dispatcher.send_alert("cap_100", {"cap": "billing.monthly_caps_usd.platform"})
    assert store.alerts[record.id].email_attempts == 1
    assert audit_actions(store) == [ACTION_ALERT_RAISED, ACTION_ALERT_EMAIL_FAILED]


# --- out-of-band path ---------------------------------------------------------------------------


async def test_store_failure_goes_out_of_band_then_is_written_later(store, mailer, clock, oob, caplog) -> None:
    dispatcher = make_dispatcher(store, mailer, clock, oob)
    store.unavailable = True
    with caplog.at_level(logging.CRITICAL, logger="ddi_ai.security.alerts"):
        assert await dispatcher.send_alert(FAILED_SIGNINS_PLATFORM, {"observed_count": 51}) is None
    assert any(r.levelno == logging.CRITICAL and FAILED_SIGNINS_PLATFORM in r.getMessage() for r in caplog.records)
    assert len(mailer.outbox) == len(ADMINS)  # emailed without the database
    assert len(oob.items) == 1 and store.alerts == {}

    assert await dispatcher.flush_out_of_band() == 0  # still down: kept for the next tick
    assert len(oob.items) == 1

    store.unavailable = False
    assert await dispatcher.flush_out_of_band() == 1
    [row] = store.alerts.values()
    assert row.kind == FAILED_SIGNINS_PLATFORM and row.created_at == T0 and row.email_sent_at == T0
    assert store.audit_log.records[-1].details["out_of_band"] is True
    assert await dispatcher.retry_due() == 0 and len(mailer.outbox) == len(ADMINS)  # not mailed twice


async def test_audit_write_failure_alert_needs_no_database(store, mailer, clock, oob, caplog) -> None:
    recipients = StaticAdminRecipients(list(ADMINS))
    dispatcher = make_dispatcher(store, mailer, clock, oob, recipients=recipients)
    await dispatcher.send_alert("cap_80", {"cap": "x"})  # caches the Admin addresses
    mailer.outbox.clear()

    store.unavailable = True
    recipients.fail = True  # the database is down entirely
    actor = str(uuid.uuid4())
    with caplog.at_level(logging.CRITICAL, logger="ddi_ai.security.alerts"):
        await dispatcher.audit_write_failed("admin.role_changed", actor_id=actor, error="AuditWriteError")

    assert any(KIND_AUDIT_WRITE_FAILED in r.getMessage() for r in caplog.records if r.levelno == logging.CRITICAL)
    assert sorted(m.to for m in mailer.outbox) == sorted(ADMINS)
    [item] = oob.items
    assert item["kind"] == KIND_AUDIT_WRITE_FAILED and item["payload"]["actor_id"] == actor


async def test_webhook_failure_callback(store, mailer, clock) -> None:
    dispatcher = make_dispatcher(store, mailer, clock, inline=False)
    await dispatcher.webhook_failure_alert(retries=5)("evt_123", "OperationalError")
    [row] = store.alerts.values()
    assert row.kind == KIND_WEBHOOK_PROCESSING_FAILED
    assert row.payload == {"event_id": "evt_123", "error": "OperationalError", "retries": 5}


# --- beat job -----------------------------------------------------------------------------------


async def test_tick_raises_anomaly_alerts_once_per_window(store, mailer, clock) -> None:
    detector = AnomalyDetector(InMemoryAnomalyStore(), clock=clock)
    jobs = AlertJobs(detector, make_dispatcher(store, mailer, clock), clock=clock)
    for _ in range(51):
        detector.record_failed_signin()

    counts = await jobs.tick()
    assert counts["raised"] == 1 and counts["emails_delivered"] == 0  # delivered inline by send_alert
    [row] = store.alerts.values()
    assert row.kind == FAILED_SIGNINS_PLATFORM and row.payload["observed_count"] == 51
    assert row.email_sent_at is not None

    clock.advance(minutes=1)
    assert (await jobs.tick())["raised"] == 0


def test_celery_registers_security_tick_every_minute(store, mailer, clock) -> None:
    from ddi_ai.workers.celery_app import celery_settings, make_celery_app

    schedule = celery_settings("redis://localhost:6380/0")["beat_schedule"]
    [entry] = [e for e in schedule.values() if e["task"] == TICK_TASK_NAME]
    assert entry["schedule"] == 60

    app = make_celery_app(eager=True)
    assert TICK_TASK_NAME in app.tasks
    detector = AnomalyDetector(InMemoryAnomalyStore(), clock=clock)
    set_security_jobs(AlertJobs(detector, make_dispatcher(store, mailer, clock), clock=clock))
    try:
        result = app.tasks[TICK_TASK_NAME].delay().get()
    finally:
        set_security_jobs(None)
    assert result == {"anomalies": 0, "raised": 0, "out_of_band_written": 0, "emails_delivered": 0}
