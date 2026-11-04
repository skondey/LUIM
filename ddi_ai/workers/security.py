"""Security alert beat job (paid-access task 11.5; Req 18.3, 20.8, 23.1, 23.9, 28.6).

==================================  =========================================================
task                                job
==================================  =========================================================
``security.alerts_tick``            beat, every minute:
                                    1. evaluate the anomaly rules
                                       (:meth:`ddi_ai.security.anomaly.AnomalyDetector.evaluate`)
                                       and raise one alert per anomaly, first email inline;
                                    2. write queued out-of-band alerts to ``admin_alerts``;
                                    3. make every due email retry (3 retries within 15 min).
==================================  =========================================================

Alerts reach Admins within 5 minutes of detection (Req 23.1): detection runs each
minute and the first email attempt is made in the same tick.

:class:`SecurityJobs` is the job protocol and :class:`AlertJobs` its
implementation over any stores. :func:`set_security_jobs` makes the task in this
process use given jobs (eager tests); otherwise each run builds the PostgreSQL /
Redis backed jobs on its own engine with ``NullPool`` (every task runs its own
event loop via ``asyncio.run``). :func:`register_security_tasks` defines the task
(called by :func:`ddi_ai.workers.celery_app.register_tasks`); :func:`beat_schedule`
lists the periodic entry. Results and logs carry counts only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from ddi_ai.security.alerts import AlertDispatcher
from ddi_ai.security.anomaly import AnomalyDetector

if TYPE_CHECKING:  # pragma: no cover
    from celery import Celery

__all__ = [
    "TICK_INTERVAL_S",
    "TICK_TASK_NAME",
    "AlertJobs",
    "SecurityJobs",
    "beat_schedule",
    "register_security_tasks",
    "run_job_sync",
    "set_security_jobs",
]

logger = logging.getLogger(__name__)

T = TypeVar("T")

TICK_TASK_NAME = "security.alerts_tick"
TICK_INTERVAL_S = 60


def _utc_now() -> datetime:
    return datetime.now(UTC)


def beat_schedule() -> dict[str, dict[str, Any]]:
    """Periodic security entries for Celery ``beat_schedule`` (seconds)."""
    return {
        "security-alerts-tick": {
            "task": TICK_TASK_NAME,
            "schedule": float(TICK_INTERVAL_S),
            # A tick not started within a minute is dropped; the next one covers it.
            "options": {"expires": float(TICK_INTERVAL_S)},
        },
    }


class SecurityJobs(Protocol):
    async def tick(self) -> dict[str, int]:
        """Evaluate anomalies, flush out-of-band alerts and retry due emails; return counts."""
        ...


class AlertJobs:
    """:class:`SecurityJobs` over a detector and a dispatcher (any backends)."""

    def __init__(
        self,
        detector: AnomalyDetector,
        dispatcher: AlertDispatcher,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.detector = detector
        self.dispatcher = dispatcher
        self.clock = clock

    async def tick(self) -> dict[str, int]:
        now = self.clock()
        raised = 0
        try:
            anomalies = self.detector.evaluate(now)
        except Exception as exc:  # noqa: BLE001 - retries below must still run
            logger.error("anomaly evaluation failed (%s)", type(exc).__name__)
            anomalies = []
        for anomaly in anomalies:
            # send_alert never raises for store or mail failures (out-of-band path).
            if await self.dispatcher.send_alert(anomaly.kind, anomaly.payload()) is not None:
                raised += 1
        out_of_band = await self.dispatcher.flush_out_of_band()
        try:
            delivered = await self.dispatcher.retry_due(now)
        except Exception as exc:  # noqa: BLE001
            logger.error("alert email retries not made (%s)", type(exc).__name__)
            delivered = 0
        return {
            "anomalies": len(anomalies),
            "raised": raised,
            "out_of_band_written": out_of_band,
            "emails_delivered": delivered,
        }


# ------------------------------------------------------------------ worker side

_jobs_override: SecurityJobs | None = None


def set_security_jobs(jobs: SecurityJobs | None) -> None:
    """Use ``jobs`` for tasks in this process (eager tests); ``None`` restores the database-backed jobs."""
    global _jobs_override
    _jobs_override = jobs


class _UnavailableMailer:
    """Stands in when outgoing mail is not configured: every attempt fails and is audited."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    async def send(self, message: Any) -> None:
        from ddi_ai.accounts.mailer import MailerUnavailable

        raise MailerUnavailable(self.reason)


async def _run_with_db(job: Callable[[SecurityJobs], Awaitable[T]]) -> T:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from ddi_ai.accounts.mailer import MailerUnavailable, build_mailer
    from ddi_ai.config.loader import load_config
    from ddi_ai.config.settings import get_settings
    from ddi_ai.db.session import to_sqlalchemy_url
    from ddi_ai.security.alerts import RedisOutOfBandQueue, SqlAdminRecipients, SqlAlertStore
    from ddi_ai.security.anomaly import RedisAnomalyStore
    from ddi_ai.workers.auth_mail import load_envelope

    config = load_config()
    try:
        mailer: Any = build_mailer(config)
    except MailerUnavailable as exc:
        logger.error("alert email not configured (%s); attempts will fail and stay audited", exc)
        mailer = _UnavailableMailer(str(exc))
    # One engine per job: each Celery task runs its own event loop (asyncio.run).
    engine = create_async_engine(to_sqlalchemy_url(get_settings().database_url, async_=True), poolclass=NullPool)
    try:
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        dispatcher = AlertDispatcher(
            SqlAlertStore(maker),
            mailer,
            SqlAdminRecipients(maker, await load_envelope(maker, kek=config.secrets.ddi_data_kek)),
            out_of_band=RedisOutOfBandQueue(url=config.redis.url),
            app_name=config.app.name,
            deliver_inline=True,
        )
        detector = AnomalyDetector.from_config(config, RedisAnomalyStore(url=config.redis.url))
        return await job(AlertJobs(detector, dispatcher))
    finally:
        await engine.dispose()


def run_job_sync(job: Callable[[SecurityJobs], Awaitable[T]]) -> T:
    """Run ``job(jobs)`` from a synchronous caller (Celery task body)."""
    if _jobs_override is not None:
        return asyncio.run(job(_jobs_override))
    return asyncio.run(_run_with_db(job))


def register_security_tasks(app: Celery) -> dict[str, Any]:
    """Define the ``security.*`` tasks on ``app``; returns them by task name."""

    @app.task(name=TICK_TASK_NAME)
    def alerts_tick() -> dict[str, int]:
        counts = run_job_sync(lambda jobs: jobs.tick())
        if counts.get("raised") or counts.get("out_of_band_written") or counts.get("emails_delivered"):
            logger.info("security alerts tick: %s", counts)
        return counts

    return {TICK_TASK_NAME: alerts_tick}
