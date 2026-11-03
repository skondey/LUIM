"""Retention purge (paid-access task 13.5; Req 9.2, 15.4, 22.1, 22.2, 22.3, 22.9, 27.6).

One run (:func:`run_retention`) deletes, per category, every record whose
retention period has ended at the run's start time ``now``:

=============================  =====================================  ====================================
category                       period (config)                        deleted when
=============================  =====================================  ====================================
``unverified_accounts``        ``retention.unverified_accounts``      ``users`` row still unverified and
                                                                      ``created_at < now - period``
``assistant_conversations``    ``retention.assistant_conversations``  ``last_message_at < now - period``
                                                                      (messages go with it, FK CASCADE)
``ratelimit_ip``               ``retention.ratelimit_ip``             rate-limit hits recorded before
                                                                      ``now - period``; daily counters of
                                                                      UTC days that ended by then
``audit_log``                  ``retention.audit_log``                ``audit_purge(now - period)``; the
                                                                      anchor moves to the last purged
                                                                      entry, so verification still passes
``webhook_ids``                30 days (fixed, Req 9.2)               :meth:`BillingJobs.purge_webhook_events`
``exports``                    7-day download window (Req 21.7)       :class:`ExportFilePurge`
                                                                      (``ExportService.purge_expired``)
``financial_records``          ``retention.financial_records``        ``pseudonym_financial.status_changed_at
                                                                      < now - period``; nothing is deleted
                                                                      while the period is not configured
=============================  =====================================  ====================================

Unverified accounts are skipped while they have a purchase (``purchases.user_id``
is RESTRICT; payment records follow the deletion flow, Req 21.3), a pending
deletion (the step runner owns them) or the Admin role.

Audit (Req 22.2)
    The run appends ``privacy.retention_started`` before deleting anything and,
    at the end, ``privacy.retention_completed`` (all categories succeeded) or
    ``privacy.retention_failed``. The end entry carries ``started_at``,
    ``finished_at`` (UTC) and ``counts`` with one entry per category, 0
    included; a failed run adds ``failed`` (category -> exception class name).
    The webhook and export purges also write their own entries.

Failure (Req 22.9)
    Each category is purged on its own: the SQL purgers delete in one
    transaction (a failure rolls the category back) and the in-memory ones check
    for failure before deleting. A failing category is counted with what it had
    deleted before failing (only the Redis sweep can delete part-way, see
    :class:`PartialPurgeError`); the remaining categories still run. A failed run
    alerts Admins (``retention_purge_failed``, through the
    :class:`AlertSink`) and its report has ``retry_after`` =
    :data:`RETRY_DELAY` (1 h), which the Celery task (task 13.8) uses as the
    retry countdown; the daily beat run is a second retry within 24 h. If the
    start entry cannot be written nothing is deleted. Purges are idempotent, so
    a retry simply continues.

Every category is a :class:`Purger` (``category`` + ``async purge(now) -> int``).
:func:`sql_purgers` builds the PostgreSQL / Redis set from ``retention.*``;
:func:`sql_audit_append` writes the run's entries in their own transactions.
The in-memory purgers (:class:`InMemoryAgePurger` and its subclasses,
:class:`InMemoryAuditPurger`) have the same rules for tests. Logs and alerts
carry categories and counts only.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, MutableMapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Generic, Protocol, TypeVar, runtime_checkable

from ddi_ai.security.audit import AuditEntry, AuditLog, InMemoryAuditStore

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.config.schema import RetentionSection

__all__ = [
    "ACTION_RETENTION_COMPLETED",
    "ACTION_RETENTION_FAILED",
    "ACTION_RETENTION_STARTED",
    "ALERT_KIND_RETENTION_FAILED",
    "CATEGORIES",
    "CATEGORY_ASSISTANT_CONVERSATIONS",
    "CATEGORY_AUDIT_LOG",
    "CATEGORY_EXPORTS",
    "CATEGORY_FINANCIAL_RECORDS",
    "CATEGORY_RATELIMIT_IP",
    "CATEGORY_UNVERIFIED_ACCOUNTS",
    "CATEGORY_WEBHOOK_IDS",
    "RETENTION_ACTOR",
    "RETRY_DELAY",
    "AlertSink",
    "AuditAppend",
    "ConversationRecord",
    "ExportFilePurge",
    "ExportPurger",
    "FinancialRecordRow",
    "InMemoryAgePurger",
    "InMemoryAuditPurger",
    "InMemoryConversationPurger",
    "InMemoryFinancialRecordPurger",
    "InMemoryUnverifiedAccountPurger",
    "PartialPurgeError",
    "Purger",
    "PurgeStoreUnavailable",
    "RateLimitPurger",
    "RetentionReport",
    "SqlAuditPurger",
    "SqlConversationPurger",
    "SqlFinancialRecordPurger",
    "SqlUnverifiedAccountPurger",
    "SupportsPurgeBefore",
    "UnverifiedAccountRecord",
    "WebhookIdJobs",
    "WebhookIdPurger",
    "hours",
    "run_retention",
    "sql_audit_append",
    "sql_purgers",
]

logger = logging.getLogger(__name__)

RETENTION_ACTOR = "system"  # same actor id as ddi_ai.billing.ledger.SYSTEM_ACTOR

ACTION_RETENTION_STARTED = "privacy.retention_started"
ACTION_RETENTION_COMPLETED = "privacy.retention_completed"
ACTION_RETENTION_FAILED = "privacy.retention_failed"
ALERT_KIND_RETENTION_FAILED = "retention_purge_failed"

CATEGORY_UNVERIFIED_ACCOUNTS = "unverified_accounts"
CATEGORY_ASSISTANT_CONVERSATIONS = "assistant_conversations"
CATEGORY_RATELIMIT_IP = "ratelimit_ip"
CATEGORY_AUDIT_LOG = "audit_log"
CATEGORY_WEBHOOK_IDS = "webhook_ids"
CATEGORY_EXPORTS = "exports"
CATEGORY_FINANCIAL_RECORDS = "financial_records"
CATEGORIES: tuple[str, ...] = (
    CATEGORY_UNVERIFIED_ACCOUNTS,
    CATEGORY_ASSISTANT_CONVERSATIONS,
    CATEGORY_RATELIMIT_IP,
    CATEGORY_AUDIT_LOG,
    CATEGORY_WEBHOOK_IDS,
    CATEGORY_EXPORTS,
    CATEGORY_FINANCIAL_RECORDS,
)

RETRY_DELAY = timedelta(hours=1)  # Req 22.9: retried within 24 h (the daily beat run is the backstop)

R = TypeVar("R")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _utc(value: datetime, name: str = "now") -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def _iso(value: datetime) -> str:
    return _utc(value).isoformat(timespec="milliseconds")


def hours(value: int | None) -> timedelta | None:
    """A ``retention.*`` value (whole hours) as a period; ``None`` stays ``None``."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("retention periods are whole hours >= 1")
    return timedelta(hours=value)


def _period(value: timedelta) -> timedelta:
    if not isinstance(value, timedelta) or value <= timedelta(0):
        raise ValueError("max_age must be a positive timedelta")
    return value


# ------------------------------------------------------------------ errors and ports


class PartialPurgeError(Exception):
    """A purge failed after deleting ``deleted`` records (they are counted; the rest are kept)."""

    def __init__(self, message: str, deleted: int) -> None:
        super().__init__(message)
        self.deleted = max(int(deleted), 0)


class PurgeStoreUnavailable(RuntimeError):
    """In-memory purger set ``unavailable``: fails before deleting anything."""


@runtime_checkable
class Purger(Protocol):
    """One retention category. ``purge`` deletes what expired at ``now`` and returns the count.

    It must delete all-or-nothing, or raise :class:`PartialPurgeError` with the
    number deleted before the failure.
    """

    category: str

    async def purge(self, now: datetime) -> int: ...


class AlertSink(Protocol):
    """``ddi_ai.security.alerts.AlertDispatcher`` (and ``billing.caps.InMemoryAlertSink`` in tests)."""

    async def send_alert(self, kind: str, payload: Any) -> Any: ...


AuditAppend = Callable[[AuditEntry], Awaitable[object]]


class ExportFilePurge(Protocol):
    """Expired export archive purge (``ddi_ai.privacy.export.ExportService.purge_expired``)."""

    async def purge_expired(self) -> int: ...


class WebhookIdJobs(Protocol):
    """``ddi_ai.workers.billing.BillingJobs`` (processed ids kept 30 days, Req 9.2)."""

    async def purge_webhook_events(self) -> int: ...


class SupportsPurgeBefore(Protocol):
    """``RedisRateLimiter`` / ``InMemoryRateLimiter`` (``ddi_ai.security.ratelimit``)."""

    def purge_before(self, cutoff: float) -> int: ...


# ------------------------------------------------------------------ run


@dataclass(frozen=True)
class RetentionReport:
    """Outcome of one :func:`run_retention` call."""

    run_id: str
    started_at: datetime
    finished_at: datetime
    counts: dict[str, int]
    failed: dict[str, str] = field(default_factory=dict)
    audited: bool = True  # start and end entries were both written

    @property
    def ok(self) -> bool:
        return self.audited and not self.failed

    @property
    def retry_after(self) -> timedelta | None:
        """Delay before the retry (Req 22.9); ``None`` when the run succeeded."""
        return None if self.ok else RETRY_DELAY


def _start_entry(run_id: str, started: datetime, categories: Sequence[str]) -> AuditEntry:
    return AuditEntry(
        action=ACTION_RETENTION_STARTED,
        outcome="success",
        actor_id=RETENTION_ACTOR,
        details={"run_id": run_id, "started_at": _iso(started), "categories": list(categories)},
        ts=started,
    )


def _end_entry(report: RetentionReport) -> AuditEntry:
    details: dict[str, Any] = {
        "run_id": report.run_id,
        "started_at": _iso(report.started_at),
        "finished_at": _iso(report.finished_at),
        "counts": dict(report.counts),
    }
    if report.failed:
        details["failed"] = dict(report.failed)
    return AuditEntry(
        action=ACTION_RETENTION_FAILED if report.failed else ACTION_RETENTION_COMPLETED,
        outcome="failure" if report.failed else "success",
        actor_id=RETENTION_ACTOR,
        details=details,
        ts=report.finished_at,
    )


def _alert_payload(report: RetentionReport, reason: str) -> dict[str, Any]:
    # A list, not a dict keyed by category: the alert sanitiser redacts values under
    # keys that look like PII (``ratelimit_ip``).
    return {
        "run_id": report.run_id,
        "reason": reason,
        "started_at": _iso(report.started_at),
        "categories": [
            {"category": c, "deleted": report.counts.get(c, 0), "error": report.failed.get(c)}
            for c in report.counts
        ],
        "retry_in_s": int(RETRY_DELAY.total_seconds()),
    }


async def _alert(alerts: AlertSink | None, report: RetentionReport, reason: str) -> None:
    if alerts is None:
        logger.error("retention run %s failed (%s); no alert sink configured", report.run_id, reason)
        return
    try:
        await alerts.send_alert(ALERT_KIND_RETENTION_FAILED, _alert_payload(report, reason))
    except Exception as exc:  # noqa: BLE001 - the report still says the run failed
        logger.critical("ALERT retention run %s failed (%s); alert not sent (%s)", report.run_id, reason,
                        type(exc).__name__)


async def run_retention(
    purgers: Sequence[Purger],
    *,
    audit: AuditAppend,
    alerts: AlertSink | None = None,
    clock: Callable[[], datetime] = _utc_now,
    run_id: str | None = None,
) -> RetentionReport:
    """Run every purger once and audit the run (see the module docstring). Never raises for a purge failure."""
    categories = [p.category for p in purgers]
    if len(set(categories)) != len(categories):
        raise ValueError("each retention category may appear only once")
    rid = run_id or str(uuid.uuid4())
    started = _utc(clock())
    counts = {c: 0 for c in categories}

    try:
        await audit(_start_entry(rid, started, categories))
    except Exception as exc:  # noqa: BLE001 - no audit, no purge (Req 20.8)
        report = RetentionReport(
            run_id=rid,
            started_at=started,
            finished_at=_utc(clock()),
            counts=counts,
            failed={c: "not_started" for c in categories},
            audited=False,
        )
        logger.error("retention run %s not started: start entry not written (%s)", rid, type(exc).__name__)
        await _alert(alerts, report, f"start_audit_failed:{type(exc).__name__}")
        return report

    failed: dict[str, str] = {}
    for purger in purgers:
        try:
            counts[purger.category] = max(int(await purger.purge(started)), 0)
        except PartialPurgeError as exc:
            counts[purger.category] = exc.deleted
            cause = exc.__cause__ or exc
            failed[purger.category] = type(cause).__name__
        except Exception as exc:  # noqa: BLE001 - the other categories still run
            failed[purger.category] = type(exc).__name__
        if purger.category in failed:
            logger.error("retention %s failed (%s) after %d deleted", purger.category, failed[purger.category],
                         counts[purger.category])

    report = RetentionReport(
        run_id=rid, started_at=started, finished_at=_utc(clock()), counts=counts, failed=failed
    )
    try:
        await audit(_end_entry(report))
    except Exception as exc:  # noqa: BLE001
        report = RetentionReport(
            run_id=rid, started_at=started, finished_at=report.finished_at, counts=counts, failed=failed,
            audited=False,
        )
        logger.error("retention run %s: end entry not written (%s)", rid, type(exc).__name__)
        await _alert(alerts, report, f"end_audit_failed:{type(exc).__name__}")
        return report

    if failed:
        await _alert(alerts, report, "category_failed")
    logger.info("retention run %s %s: %s", rid, "failed" if failed else "completed",
                ", ".join(f"{c}={n}" for c, n in counts.items()))
    return report


# ------------------------------------------------------------------ shared purgers


class RateLimitPurger:
    """``ratelimit_ip``: sweep of the shared rate limiter (Redis keys also carry a TTL)."""

    category = CATEGORY_RATELIMIT_IP

    def __init__(self, limiter: SupportsPurgeBefore, max_age: timedelta) -> None:
        self.limiter = limiter
        self.max_age = _period(max_age)

    async def purge(self, now: datetime) -> int:
        cutoff = (_utc(now) - self.max_age).timestamp()
        try:
            return int(await asyncio.to_thread(self.limiter.purge_before, cutoff))
        except Exception as exc:
            removed = getattr(exc, "removed", 0)
            raise PartialPurgeError(f"rate-limit sweep failed ({type(exc).__name__})", removed) from exc


class WebhookIdPurger:
    """``webhook_ids``: reuses the billing job (its own 30-day cutoff and audit entry)."""

    category = CATEGORY_WEBHOOK_IDS

    def __init__(self, jobs: WebhookIdJobs) -> None:
        self.jobs = jobs

    async def purge(self, now: datetime) -> int:
        return int(await self.jobs.purge_webhook_events())


class ExportPurger:
    """``exports``: archives whose download window has ended (the export service audits its own entry)."""

    category = CATEGORY_EXPORTS

    def __init__(self, exports: ExportFilePurge) -> None:
        self.exports = exports

    async def purge(self, now: datetime) -> int:
        return int(await self.exports.purge_expired())


# ------------------------------------------------------------------ in-memory purgers


class InMemoryAgePurger(Generic[R]):
    """Deletes ``records`` whose start time (``started(record)``) is before ``now - max_age``.

    ``started`` returns ``None`` for records that are not subject to this
    category (kept). ``max_age=None`` deletes nothing. Set ``unavailable = True``
    to fail like a database outage; nothing is deleted then.
    """

    def __init__(
        self,
        category: str,
        records: MutableMapping[Any, R],
        max_age: timedelta | None,
        started: Callable[[R], datetime | None],
    ) -> None:
        self.category = category
        self.records = records
        self.max_age = None if max_age is None else _period(max_age)
        self.started = started
        self.unavailable = False

    async def purge(self, now: datetime) -> int:
        if self.max_age is None:
            return 0
        cutoff = _utc(now) - self.max_age
        doomed = [key for key, rec in self.records.items() if (s := self.started(rec)) is not None and s < cutoff]
        if self.unavailable:
            raise PurgeStoreUnavailable(f"{self.category} store unavailable")
        for key in doomed:
            del self.records[key]
        return len(doomed)


@dataclass(frozen=True)
class UnverifiedAccountRecord:
    """The ``users`` columns the purge reads."""

    created_at: datetime
    email_verified_at: datetime | None = None
    deletion_state: str | None = None
    role: str | None = "student"
    has_purchases: bool = False


def _unverified_since(rec: UnverifiedAccountRecord) -> datetime | None:
    if rec.email_verified_at is not None or rec.deletion_state is not None or rec.role == "admin" or rec.has_purchases:
        return None
    return rec.created_at


class InMemoryUnverifiedAccountPurger(InMemoryAgePurger[UnverifiedAccountRecord]):
    def __init__(self, records: MutableMapping[Any, UnverifiedAccountRecord], max_age: timedelta) -> None:
        super().__init__(CATEGORY_UNVERIFIED_ACCOUNTS, records, max_age, _unverified_since)


@dataclass(frozen=True)
class ConversationRecord:
    last_message_at: datetime


class InMemoryConversationPurger(InMemoryAgePurger[ConversationRecord]):
    def __init__(self, records: MutableMapping[Any, ConversationRecord], max_age: timedelta) -> None:
        super().__init__(CATEGORY_ASSISTANT_CONVERSATIONS, records, max_age, lambda r: r.last_message_at)


@dataclass(frozen=True)
class FinancialRecordRow:
    """``pseudonym_financial`` columns the purge reads."""

    status_changed_at: datetime


class InMemoryFinancialRecordPurger(InMemoryAgePurger[FinancialRecordRow]):
    """Keeps everything while ``max_age`` (the legal period) is not configured (Req 22.3)."""

    def __init__(self, records: MutableMapping[Any, FinancialRecordRow], max_age: timedelta | None) -> None:
        super().__init__(CATEGORY_FINANCIAL_RECORDS, records, max_age, lambda r: r.status_changed_at)


class InMemoryAuditPurger:
    """``audit_log`` on :class:`InMemoryAuditStore` (same rules as ``audit_purge``)."""

    category = CATEGORY_AUDIT_LOG

    def __init__(self, store: InMemoryAuditStore, max_age: timedelta) -> None:
        self.store = store
        self.max_age = _period(max_age)

    async def purge(self, now: datetime) -> int:
        return await self.store.purge(_utc(now) - self.max_age)


# ------------------------------------------------------------------ PostgreSQL purgers


async def _delete(sessionmaker: Callable[[], Any], stmt: Any) -> int:
    async with sessionmaker() as session, session.begin():
        result = await session.execute(stmt)
    return max(int(result.rowcount or 0), 0)


class SqlUnverifiedAccountPurger:
    """``users`` still unverified after the period; dependent rows go by FK CASCADE."""

    category = CATEGORY_UNVERIFIED_ACCOUNTS

    def __init__(self, sessionmaker: Callable[[], Any], max_age: timedelta) -> None:
        self._maker = sessionmaker
        self.max_age = _period(max_age)

    async def purge(self, now: datetime) -> int:
        from sqlalchemy import delete, or_, select

        from ddi_ai.db.tables import Purchase, User

        users, purchases = User.__table__, Purchase.__table__
        has_purchase = select(purchases.c.id).where(purchases.c.user_id == users.c.id).correlate(users).exists()
        stmt = delete(users).where(
            users.c.email_verified_at.is_(None),
            users.c.created_at < _utc(now) - self.max_age,
            users.c.deletion_state.is_(None),
            or_(users.c.role.is_(None), users.c.role != "admin"),
            ~has_purchase,
        )
        return await _delete(self._maker, stmt)


class SqlConversationPurger:
    """``assistant_conversations`` idle for the period; messages go by FK CASCADE (Req 27.6)."""

    category = CATEGORY_ASSISTANT_CONVERSATIONS

    def __init__(self, sessionmaker: Callable[[], Any], max_age: timedelta) -> None:
        self._maker = sessionmaker
        self.max_age = _period(max_age)

    async def purge(self, now: datetime) -> int:
        from sqlalchemy import delete

        from ddi_ai.db.tables import AssistantConversation

        conv = AssistantConversation.__table__
        return await _delete(self._maker, delete(conv).where(conv.c.last_message_at < _utc(now) - self.max_age))


class SqlFinancialRecordPurger:
    """``pseudonym_financial`` rows past the legal period; none while it is not configured."""

    category = CATEGORY_FINANCIAL_RECORDS

    def __init__(self, sessionmaker: Callable[[], Any], max_age: timedelta | None) -> None:
        self._maker = sessionmaker
        self.max_age = None if max_age is None else _period(max_age)

    async def purge(self, now: datetime) -> int:
        if self.max_age is None:
            return 0
        from sqlalchemy import delete

        from ddi_ai.db.tables import PseudonymFinancialRecord

        fin = PseudonymFinancialRecord.__table__
        return await _delete(self._maker, delete(fin).where(fin.c.status_changed_at < _utc(now) - self.max_age))


class SqlAuditPurger:
    """``audit_log`` through ``audit_purge()``; the anchor moves to the last purged entry (Req 22.3)."""

    category = CATEGORY_AUDIT_LOG

    def __init__(self, sessionmaker: Callable[[], Any], max_age: timedelta, log: AuditLog | None = None) -> None:
        self._maker = sessionmaker
        self.max_age = _period(max_age)
        self.log = log or AuditLog()

    async def purge(self, now: datetime) -> int:
        async with self._maker() as session, session.begin():
            return await self.log.purge(session, _utc(now) - self.max_age)


def sql_audit_append(sessionmaker: Callable[[], Any], log: AuditLog | None = None) -> AuditAppend:
    """Append each run entry in its own transaction."""
    audit_log = log or AuditLog()

    async def append(entry: AuditEntry) -> object:
        async with sessionmaker() as session, session.begin():
            return await audit_log.append(session, entry)

    return append


def sql_purgers(
    retention: RetentionSection,
    *,
    sessionmaker: Callable[[], Any],
    rate_limiter: SupportsPurgeBefore,
    billing_jobs: WebhookIdJobs,
    exports: ExportFilePurge,
    audit_log: AuditLog | None = None,
) -> list[Purger]:
    """Every category, in :data:`CATEGORIES` order, from the ``retention.*`` config."""

    def required(value: int) -> timedelta:
        period = hours(value)
        assert period is not None  # the schema requires these settings
        return period

    return [
        SqlUnverifiedAccountPurger(sessionmaker, required(retention.unverified_accounts)),
        SqlConversationPurger(sessionmaker, required(retention.assistant_conversations)),
        RateLimitPurger(rate_limiter, required(retention.ratelimit_ip)),
        SqlAuditPurger(sessionmaker, required(retention.audit_log), audit_log),
        WebhookIdPurger(billing_jobs),
        ExportPurger(exports),
        SqlFinancialRecordPurger(sessionmaker, hours(retention.financial_records)),
    ]
