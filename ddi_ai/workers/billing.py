"""Billing jobs and their Celery tasks (paid-access tasks 9.9, 9.13; Req 9.2, 9.4, 9.9, 28.10).

=================================  ==========================================================
task                               job
=================================  ==========================================================
``billing.process_event``          apply one stored webhook event
                                   (:meth:`ddi_ai.billing.webhooks.WebhookService.process`);
                                   queued by the webhook receiver with the event id only
``billing.expire_entitlements``    beat, every 30 s: set ``expired`` on active Entitlements
                                   whose window has ended, one Audit_Log entry each (Req 9.4)
``billing.purge_webhook_events``   beat, daily: delete processed ``webhook_events`` rows
                                   processed more than 30 days ago (Req 9.2)
``billing.monthly_cost_report``    beat, hourly on days 1-3 of each month (UTC): produce and
                                   store the previous month's cost report once
                                   (:mod:`ddi_ai.billing.cost_report`, Req 28.8); idempotent,
                                   later runs see the stored report and do nothing
=================================  ==========================================================

``billing.cancel_expired_approvals`` (beat, every 60 s; task 10.7, Req 11.10) cancels and
settles Program_Builder runs paused for Credits longer than
``billing.run_approval_window_hours`` and marks them cancelled on the run checkpoint
(:meth:`ddi_ai.billing.program_runs.ProgramRunService.cancel_expired`).

Processing retries
    A failed attempt is rolled back, counted and audited by the service. The task
    retries :data:`~ddi_ai.billing.webhooks.MAX_RETRIES` times with the
    :data:`~ddi_ai.billing.webhooks.RETRY_COUNTDOWNS_S` delays (54 s in total, so
    every attempt runs within 60 s of receipt, Req 28.10). The last attempt runs
    with ``final_attempt=True``; if it fails too, the service calls its ``alert``
    callback (an ERROR log line with the event id and exception type, plus a
    ``webhook_processing_failed`` Admin alert through
    :class:`ddi_ai.security.alerts.AlertDispatcher`) and the task fails.

Expiry
    The Access_Gate checks the validity window itself, so access ends on time
    regardless; the job makes the stored status match within 30 s (Req 9.4
    allows 60 s). Expiry and its audit entries commit in one transaction.

Retention of processed event ids
    Processed ids are kept at least :data:`WEBHOOK_ID_RETENTION` (30 days, Req 9.2;
    the config has no ``retention`` setting for them). The cutoff is on
    ``processed_at``, which is never earlier than receipt. Unprocessed events and
    events with a ``billing_review`` item (FK RESTRICT, Req 9.10) are kept. Each run
    audits its count, including 0.

:class:`BillingJobs` is the job protocol. :class:`SqlBillingJobs` runs on
PostgreSQL; :class:`InMemoryBillingJobs` runs on the in-memory stores (tests).
:func:`set_billing_jobs` makes the tasks in this process use given jobs (eager
tests); otherwise each task builds :class:`SqlBillingJobs` on its own engine with
``NullPool`` (every task runs its own event loop via ``asyncio.run``).
:func:`register_billing_tasks` defines the tasks (called by
:func:`ddi_ai.workers.celery_app.register_tasks`); :func:`beat_schedule` lists the
periodic entries for ``beat_schedule``. Logs and task results carry event ids and
counts only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from ddi_ai.billing.entitlements import EntitlementChange, EntitlementStore, InMemoryEntitlementStore
from ddi_ai.billing.ledger import SYSTEM_ACTOR
from ddi_ai.billing.webhooks import (
    MAX_RETRIES,
    PAYLOAD_KEY_CATEGORY,
    PROCESS_TASK_NAME,
    PROVIDER_ID_KEY_CATEGORY,
    RETRY_COUNTDOWNS_S,
    InMemoryWebhookStore,
    ProcessResult,
    StoredEvent,
    WebhookService,
)
from ddi_ai.security.audit import AuditEntry, AuditLog, InMemoryAuditStore

if TYPE_CHECKING:  # pragma: no cover
    from celery import Celery

    from ddi_ai.billing.cost_report import CostReportService
    from ddi_ai.billing.program_runs import ProgramRunService
    from ddi_ai.config.schema import AppConfig
    from ddi_ai.security.crypto import Envelope

__all__ = [
    "ACTION_ENTITLEMENT_EXPIRED",
    "ACTION_WEBHOOK_IDS_PURGED",
    "CANCEL_APPROVALS_INTERVAL_S",
    "CANCEL_APPROVALS_TASK_NAME",
    "COST_REPORT_TASK_NAME",
    "EXPIRE_INTERVAL_S",
    "EXPIRE_TASK_NAME",
    "PROCESS_TASK_NAME",
    "PURGE_INTERVAL_S",
    "PURGE_TASK_NAME",
    "WEBHOOK_ID_RETENTION",
    "BillingJobs",
    "InMemoryBillingJobs",
    "SqlBillingJobs",
    "beat_schedule",
    "expiry_entry",
    "is_purgeable",
    "load_billing_envelope",
    "purge_cutoff",
    "register_billing_tasks",
    "retry_countdown",
    "run_job_sync",
    "set_billing_jobs",
]

logger = logging.getLogger(__name__)

T = TypeVar("T")

EXPIRE_TASK_NAME = "billing.expire_entitlements"
PURGE_TASK_NAME = "billing.purge_webhook_events"
EXPIRE_INTERVAL_S = 30  # Req 9.4: expired within 60 s of the period end
PURGE_INTERVAL_S = 24 * 3600
PURGE_EXPIRES_S = 3600  # a purge not started within an hour is dropped; the next day's run covers it
COST_REPORT_TASK_NAME = "billing.monthly_cost_report"
COST_REPORT_DAYS = "1-3"  # Req 28.8: report within 3 days of month end
COST_REPORT_EXPIRES_S = 3000  # dropped before the next hourly run
WEBHOOK_ID_RETENTION = timedelta(days=30)  # Req 9.2: processed ids kept at least 30 days
CANCEL_APPROVALS_TASK_NAME = "billing.cancel_expired_approvals"
CANCEL_APPROVALS_INTERVAL_S = 60  # Req 11.10: approval window in hours; checked every minute

ACTION_ENTITLEMENT_EXPIRED = "billing.entitlement_expired"
ACTION_WEBHOOK_IDS_PURGED = "billing.webhook_ids_purged"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def cost_report_schedule() -> Any:
    """Hourly at :15 on days 1-3 of each month (the beat runs in UTC)."""
    from celery.schedules import crontab

    return crontab(minute=15, day_of_month=COST_REPORT_DAYS)


def beat_schedule() -> dict[str, dict[str, Any]]:
    """Periodic billing entries for Celery ``beat_schedule`` (seconds, or a crontab for the cost report)."""
    return {
        "billing-monthly-cost-report": {
            "task": COST_REPORT_TASK_NAME,
            "schedule": cost_report_schedule(),
            "options": {"expires": float(COST_REPORT_EXPIRES_S)},
        },
        "billing-expire-entitlements": {
            "task": EXPIRE_TASK_NAME,
            "schedule": float(EXPIRE_INTERVAL_S),
            # Do not pile up runs while no worker consumes; the next run covers the gap.
            "options": {"expires": float(EXPIRE_INTERVAL_S)},
        },
        "billing-purge-webhook-events": {
            "task": PURGE_TASK_NAME,
            "schedule": float(PURGE_INTERVAL_S),
            "options": {"expires": float(PURGE_EXPIRES_S)},
        },
        "billing-cancel-expired-approvals": {
            "task": CANCEL_APPROVALS_TASK_NAME,
            "schedule": float(CANCEL_APPROVALS_INTERVAL_S),
            "options": {"expires": float(CANCEL_APPROVALS_INTERVAL_S)},
        },
    }


def retry_countdown(retries: int) -> int:
    """Delay before the retry that follows attempt number ``retries`` (0-based)."""
    return RETRY_COUNTDOWNS_S[min(max(retries, 0), len(RETRY_COUNTDOWNS_S) - 1)]


def purge_cutoff(now: datetime) -> datetime:
    return now - WEBHOOK_ID_RETENTION


def is_purgeable(event: StoredEvent, cutoff: datetime, *, has_review: bool) -> bool:
    """Processed before ``cutoff`` and not referenced by a ``billing_review`` item."""
    return event.processed_at is not None and event.processed_at < cutoff and not has_review


def expiry_entry(change: EntitlementChange, now: datetime) -> AuditEntry:
    """Audit_Log entry for one expired Entitlement (Req 9.4)."""
    after = change.after
    return AuditEntry(
        action=ACTION_ENTITLEMENT_EXPIRED,
        outcome="success",
        actor_id=SYSTEM_ACTOR,
        target_id=str(after.user_id),
        details={
            "entitlement_id": str(after.id),
            "previous_status": None if change.before is None else change.before.status,
            "status": after.status,
            "valid_until": None if after.valid_until is None else after.valid_until.isoformat(),
            "entitlement": after.snapshot(),
        },
        ts=now,
    )


def _purge_entry(count: int, cutoff: datetime, now: datetime) -> AuditEntry:
    return AuditEntry(
        action=ACTION_WEBHOOK_IDS_PURGED,
        outcome="success",
        actor_id=SYSTEM_ACTOR,
        details={"count": count, "processed_before": cutoff.isoformat()},
        ts=now,
    )


def _log_alert(event_id: str, error: str) -> None:
    """ERROR log line for an event that failed its last attempt (kept next to the Admin alert)."""
    logger.error("ALERT webhook event %s failed after %d retries: %s", event_id, MAX_RETRIES, error)


def _admin_alert(sessionmaker: Callable[[], Any], redis_url: str | None) -> Callable[[str, str], Awaitable[None]]:
    """``WebhookService(alert=...)``: log, then record an Admin alert (``admin_alerts`` row + audit).

    The row is written here; the ``security.alerts_tick`` beat job emails the Admins
    (task 11.5). If the row cannot be written, the dispatcher's out-of-band path logs
    at CRITICAL and queues the alert in Redis.
    """
    from ddi_ai.security.alerts import AlertDispatcher, RedisOutOfBandQueue, SqlAlertStore

    dispatcher = AlertDispatcher(
        SqlAlertStore(sessionmaker),
        out_of_band=RedisOutOfBandQueue(url=redis_url) if redis_url else None,
    )
    send = dispatcher.webhook_failure_alert(retries=MAX_RETRIES)

    async def alert(event_id: str, error: str) -> None:
        _log_alert(event_id, error)
        await send(event_id, error)

    return alert


# ------------------------------------------------------------------ jobs


class BillingJobs(Protocol):
    async def process_event(self, event_id: str, *, final_attempt: bool) -> ProcessResult: ...

    async def expire_entitlements(self) -> int:
        """Expire due Entitlements and audit each; return the count."""
        ...

    async def purge_webhook_events(self) -> int:
        """Delete processed events older than the retention period; return the count."""
        ...

    async def generate_cost_report(self) -> dict[str, Any]:
        """Produce the previous month's cost report unless stored; ``{month, created, mismatches}``."""
        ...

    async def cancel_expired_approvals(self) -> int:
        """Cancel and settle paused Program_Builder runs past the approval window; return the count."""
        ...


def _cost_report_result(report: Mapping[str, Any], created: bool) -> dict[str, Any]:
    return {
        "month": report["month"],
        "created": created,
        "mismatches": int(report["reconciliation"]["mismatches"]),
    }


class InMemoryBillingJobs:
    """:class:`BillingJobs` over the in-memory stores (tests, DB-less development)."""

    def __init__(
        self,
        *,
        entitlements: InMemoryEntitlementStore | None = None,
        audit: InMemoryAuditStore | None = None,
        webhooks: InMemoryWebhookStore | None = None,
        service: WebhookService | None = None,
        cost_reports: CostReportService | None = None,
        program_runs: ProgramRunService | None = None,
        run_states: Any = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.cost_reports = cost_reports
        self.program_runs = program_runs
        self.run_states = run_states  # StateManager holding the run checkpoints
        self.webhooks = webhooks
        if entitlements is None:
            entitlements = webhooks.entitlements if webhooks is not None else InMemoryEntitlementStore(clock=clock)
        if audit is None:
            audit = webhooks.audit_log if webhooks is not None else InMemoryAuditStore()
        self.entitlements = entitlements
        self.audit = audit
        self.service = service
        self.clock = clock

    async def process_event(self, event_id: str, *, final_attempt: bool) -> ProcessResult:
        if self.service is None:
            raise RuntimeError("no WebhookService configured")
        return await self.service.process(event_id, final_attempt=final_attempt)

    async def expire_entitlements(self) -> int:
        now = self.clock()
        changes = self.entitlements.expire(now)
        for change in changes:
            await self.audit.append(expiry_entry(change, now))
        return len(changes)

    async def purge_webhook_events(self) -> int:
        now = self.clock()
        cutoff = purge_cutoff(now)
        count = 0
        store = self.webhooks
        if store is not None:
            with store._events_lock:  # same lock the store uses for event writes
                doomed = [
                    event_id
                    for event_id, event in store.events.items()
                    if is_purgeable(event, cutoff, has_review=event_id in store.reviews)
                ]
                for event_id in doomed:
                    del store.events[event_id]
            count = len(doomed)
        await self.audit.append(_purge_entry(count, cutoff, now))
        return count

    async def generate_cost_report(self) -> dict[str, Any]:
        if self.cost_reports is None:
            raise RuntimeError("no CostReportService configured")
        report, created = await self.cost_reports.generate_previous_month(self.clock())
        return _cost_report_result(report, created)

    async def cancel_expired_approvals(self) -> int:
        if self.program_runs is None:
            raise RuntimeError("no ProgramRunService configured")
        return await self.program_runs.cancel_expired(self.run_states)


async def load_billing_envelope(
    sessionmaker: Callable[[], Any],
    categories: Iterable[str] = (PAYLOAD_KEY_CATEGORY, PROVIDER_ID_KEY_CATEGORY),
    *,
    kek: object | None = None,
) -> Envelope:
    """KEK envelope with the billing data keys; missing ones are created and stored.

    ``kek`` (e.g. ``config.secrets.ddi_data_kek``) wins over ``DDI_DATA_KEK`` in ``os.environ``.
    """
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from ddi_ai.db.tables import EncryptionKey
    from ddi_ai.workers.auth_mail import load_envelope

    wanted = tuple(categories)
    envelope = await load_envelope(sessionmaker, wanted, kek=kek)
    missing = [c for c in wanted if not envelope.has_data_key(c)]
    if not missing:
        return envelope
    keys = EncryptionKey.__table__
    async with sessionmaker() as session:
        for category in missing:
            wrapped = envelope.create_data_key(category)
            await session.execute(
                pg_insert(keys)
                .values(category=category, wrapped_dek=wrapped, kek_version=envelope.kek_version)
                .on_conflict_do_nothing(index_elements=[keys.c.category])
            )
        await session.commit()
    return await load_envelope(sessionmaker, wanted, kek=kek)  # another process may have stored its key first


class SqlBillingJobs:
    """:class:`BillingJobs` on PostgreSQL. ``config`` is needed only for :meth:`process_event`."""

    def __init__(
        self,
        sessionmaker: Callable[[], Any],
        *,
        config: AppConfig | None = None,
        config_loader: Callable[[], AppConfig] | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._maker = sessionmaker
        self._config = config
        self._config_loader = config_loader
        self.clock = clock
        self.entitlement_store = EntitlementStore(clock=clock)
        self.audit_log = AuditLog()

    def _cfg(self) -> AppConfig:
        if self._config is None:
            if self._config_loader is None:
                from ddi_ai.config.loader import load_config

                self._config_loader = load_config
            self._config = self._config_loader()
        return self._config

    async def process_event(self, event_id: str, *, final_attempt: bool) -> ProcessResult:
        from ddi_ai.billing.webhooks import SqlWebhookStore

        cfg = self._cfg()
        service = WebhookService.from_config(
            cfg,
            store=SqlWebhookStore(self._maker),
            envelope=await load_billing_envelope(self._maker, kek=cfg.secrets.ddi_data_kek),
            alert=_admin_alert(self._maker, cfg.redis.url),
        )
        return await service.process(event_id, final_attempt=final_attempt)

    async def expire_entitlements(self) -> int:
        now = self.clock()
        async with self._maker() as session, session.begin():
            changes = await self.entitlement_store.expire(session, now)
            for change in changes:
                await self.audit_log.append(session, expiry_entry(change, now))
        return len(changes)

    async def purge_webhook_events(self) -> int:
        from sqlalchemy import delete, select

        from ddi_ai.db.tables import BillingReviewItem, WebhookEvent

        events, review = WebhookEvent.__table__, BillingReviewItem.__table__
        now = self.clock()
        cutoff = purge_cutoff(now)
        has_review = select(review.c.id).where(review.c.event_id == events.c.event_id).correlate(events).exists()
        async with self._maker() as session, session.begin():
            result = await session.execute(
                delete(events).where(
                    events.c.processed_at.is_not(None),
                    events.c.processed_at < cutoff,
                    ~has_review,
                )
            )
            count = max(int(result.rowcount or 0), 0)
            await self.audit_log.append(session, _purge_entry(count, cutoff, now))
        return count

    async def generate_cost_report(self) -> dict[str, Any]:
        """Previous month's report into ``private/cost_reports/`` (rate: ``billing.usd_per_credit``)."""
        from ddi_ai.billing.cost_report import CostReportService, FileCostReportStore, SqlCostData
        from ddi_ai.storage.files import get_storage

        service = CostReportService.from_config(
            self._cfg(), SqlCostData(self._maker), FileCostReportStore(get_storage()), clock=self.clock
        )
        report, created = await service.generate_previous_month(self.clock())
        return _cost_report_result(report, created)

    async def cancel_expired_approvals(self) -> int:
        """Paused runs past ``billing.run_approval_window_hours``: settle as cancelled, mark the checkpoint."""
        from ddi_ai.billing.caps import CapLimits, CapService, SqlCostUsageStore
        from ddi_ai.billing.metering import BillingMeter, SqlRunBillingStore
        from ddi_ai.billing.program_runs import ProgramRunService
        from ddi_ai.orchestrator.state_manager import RedisStateManager

        cfg = self._cfg()
        caps = CapService(SqlCostUsageStore(self._maker), lambda: CapLimits.from_config(cfg), clock=self.clock)
        meter = BillingMeter(SqlRunBillingStore(self._maker), caps, cfg.billing.usd_per_credit, clock=self.clock)
        service = ProgramRunService.from_config(cfg, meter, clock=self.clock)
        return await service.cancel_expired(RedisStateManager(url=cfg.redis.url))


# ------------------------------------------------------------------ worker side

_jobs_override: BillingJobs | None = None


def set_billing_jobs(jobs: BillingJobs | None) -> None:
    """Use ``jobs`` for tasks in this process (eager tests); ``None`` restores the database-backed jobs."""
    global _jobs_override
    _jobs_override = jobs


async def _run_with_db(job: Callable[[BillingJobs], Awaitable[T]]) -> T:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from ddi_ai.config.settings import get_settings
    from ddi_ai.db.session import to_sqlalchemy_url

    # One engine per job: each Celery task runs its own event loop (asyncio.run).
    engine = create_async_engine(to_sqlalchemy_url(get_settings().database_url, async_=True), poolclass=NullPool)
    try:
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        return await job(SqlBillingJobs(maker))
    finally:
        await engine.dispose()


def run_job_sync(job: Callable[[BillingJobs], Awaitable[T]]) -> T:
    """Run ``job(jobs)`` from a synchronous caller (Celery task body)."""
    if _jobs_override is not None:
        return asyncio.run(job(_jobs_override))
    return asyncio.run(_run_with_db(job))


def _result_body(result: ProcessResult) -> Mapping[str, Any]:
    return {"event_id": result.event_id, "outcome": result.outcome}  # no user id in the result backend


def register_billing_tasks(app: Celery) -> dict[str, Any]:
    """Define the ``billing.*`` tasks on ``app``; returns them by task name."""

    @app.task(name=PROCESS_TASK_NAME, bind=True, max_retries=MAX_RETRIES)
    def process_event(self: Any, event_id: str) -> dict[str, Any]:
        retries = int(self.request.retries or 0)
        final_attempt = retries >= MAX_RETRIES
        try:
            result = run_job_sync(lambda jobs: jobs.process_event(event_id, final_attempt=final_attempt))
        except Exception as exc:
            if final_attempt:
                logger.error("webhook event %s: last attempt failed (%s)", event_id, type(exc).__name__)
                raise
            countdown = retry_countdown(retries)
            logger.warning(
                "webhook event %s: attempt %d failed (%s); retrying in %d s",
                event_id, retries + 1, type(exc).__name__, countdown,
            )
            raise self.retry(exc=exc, countdown=countdown) from exc
        logger.info("webhook event %s: %s", result.event_id, result.outcome)
        return dict(_result_body(result))

    @app.task(name=EXPIRE_TASK_NAME)
    def expire_entitlements() -> dict[str, int]:
        count = run_job_sync(lambda jobs: jobs.expire_entitlements())
        if count:
            logger.info("expired %d entitlement(s)", count)
        return {"expired": count}

    @app.task(name=PURGE_TASK_NAME)
    def purge_webhook_events() -> dict[str, int]:
        count = run_job_sync(lambda jobs: jobs.purge_webhook_events())
        logger.info("purged %d processed webhook event id(s)", count)
        return {"purged": count}

    @app.task(name=COST_REPORT_TASK_NAME)
    def monthly_cost_report() -> dict[str, Any]:
        result = run_job_sync(lambda jobs: jobs.generate_cost_report())
        if result["created"]:
            logger.info("cost report %s produced (%d mismatch(es))", result["month"], result["mismatches"])
        return result

    @app.task(name=CANCEL_APPROVALS_TASK_NAME)
    def cancel_expired_approvals() -> dict[str, int]:
        count = run_job_sync(lambda jobs: jobs.cancel_expired_approvals())
        if count:
            logger.info("cancelled %d Program_Builder run(s) past their approval window", count)
        return {"cancelled": count}

    return {
        PROCESS_TASK_NAME: process_event,
        EXPIRE_TASK_NAME: expire_entitlements,
        PURGE_TASK_NAME: purge_webhook_events,
        COST_REPORT_TASK_NAME: monthly_cost_report,
        CANCEL_APPROVALS_TASK_NAME: cancel_expired_approvals,
    }
