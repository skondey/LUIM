"""Privacy Celery tasks and beat schedule (paid-access task 13.8; Req 21.5, 21.7, 22.2).

==================================  =========================================================
task                                job
==================================  =========================================================
``privacy.build_export``            queued by the export request: build, encrypt and store
``privacy.export_notice``           the archive, then mail the notice (both defined by
                                    :func:`ddi_ai.privacy.export.register_privacy_export_task`)
``privacy.run_deletions``           beat, every 5 min: run the due steps of every open
                                    deletion request (:func:`ddi_ai.privacy.deletion.run_due_blocking`);
                                    failed steps back off from 15 min up to 24 h (Req 21.5)
``privacy.purge_exports``           beat, daily: delete archives whose 7-day download window
                                    ended (``ExportService.purge_expired``, Req 21.7)
``privacy.retention_purge``         beat, daily: :func:`ddi_ai.privacy.retention.run_retention`
                                    over :func:`~ddi_ai.privacy.retention.sql_purgers`, audited
                                    with :func:`~ddi_ai.privacy.retention.sql_audit_append`
                                    (Req 22.2); a failed run is retried after
                                    ``report.retry_after`` (1 h), at most
                                    :data:`RETENTION_MAX_RETRIES` times (Req 22.9)
==================================  =========================================================

The retention run also purges expired exports (category ``exports``) and processed
webhook ids; both purges are idempotent, so the dedicated daily tasks
(``privacy.purge_exports``, ``billing.purge_webhook_events``) running as well is harmless.

Tests: :func:`set_deletion_service`, :func:`set_retention_setup` and
:func:`ddi_ai.privacy.export.set_export_service` make the tasks in this process use
given services. Otherwise each run builds the PostgreSQL / Redis backed services on
its own engine with ``NullPool`` (every task body runs its own event loops via
``asyncio.run``). :func:`register_privacy_tasks` defines the tasks (called by
:func:`ddi_ai.workers.celery_app.register_tasks`); :func:`beat_schedule` lists the
periodic entries. Results and logs carry ids and counts only.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ddi_ai.privacy.deletion import (
    EMAIL_KEY_CATEGORY,
    PAYMENT_KEY_CATEGORY,
    DeletionService,
    run_due_blocking,
)
from ddi_ai.privacy.export import register_privacy_export_task, run_export_job_sync
from ddi_ai.privacy.retention import (
    AlertSink,
    AuditAppend,
    Purger,
    RetentionReport,
    run_retention,
    sql_audit_append,
    sql_purgers,
)

if TYPE_CHECKING:  # pragma: no cover
    from celery import Celery

    from ddi_ai.config.schema import AppConfig
    from ddi_ai.privacy.export import ExportService

__all__ = [
    "DAILY_INTERVAL_S",
    "DELETION_INTERVAL_S",
    "DELETION_LIMIT",
    "DELETION_TASK_NAME",
    "EXPORT_PURGE_TASK_NAME",
    "RETENTION_MAX_RETRIES",
    "RETENTION_TASK_NAME",
    "RetentionSetup",
    "beat_schedule",
    "register_privacy_tasks",
    "retention_summary",
    "run_deletions_sync",
    "run_retention_sync",
    "set_deletion_service",
    "set_retention_setup",
]

logger = logging.getLogger(__name__)

DELETION_TASK_NAME = "privacy.run_deletions"
EXPORT_PURGE_TASK_NAME = "privacy.purge_exports"
RETENTION_TASK_NAME = "privacy.retention_purge"

DELETION_INTERVAL_S = 5 * 60  # well under the 15 min first retry delay of a failed step
DAILY_INTERVAL_S = 24 * 3600
DAILY_EXPIRES_S = 3600  # a daily run not started within an hour is dropped; the next day's covers it
DELETION_LIMIT = 100  # open requests per tick
RETENTION_MAX_RETRIES = 3  # 1 h apart: all retries fall within 24 h (Req 22.9)


def beat_schedule() -> dict[str, dict[str, Any]]:
    """Periodic privacy entries for Celery ``beat_schedule`` (seconds)."""
    return {
        "privacy-run-deletions": {
            "task": DELETION_TASK_NAME,
            "schedule": float(DELETION_INTERVAL_S),
            # Steps are claimed with a compare-and-set, so an overlap is safe; a missed tick is not queued up.
            "options": {"expires": float(DELETION_INTERVAL_S)},
        },
        "privacy-purge-exports": {
            "task": EXPORT_PURGE_TASK_NAME,
            "schedule": float(DAILY_INTERVAL_S),
            "options": {"expires": float(DAILY_EXPIRES_S)},
        },
        "privacy-retention-purge": {
            "task": RETENTION_TASK_NAME,
            "schedule": float(DAILY_INTERVAL_S),
            "options": {"expires": float(DAILY_EXPIRES_S)},
        },
    }


@dataclass(frozen=True)
class RetentionSetup:
    """What one retention run uses: the purgers, the audit append and the Admin alert sink."""

    purgers: Sequence[Purger]
    audit: AuditAppend
    alerts: AlertSink | None = None


# ------------------------------------------------------------------ overrides (tests)

_deletion_override: DeletionService | None = None
_retention_override: RetentionSetup | None = None


def set_deletion_service(service: DeletionService | None) -> None:
    """Use ``service`` for the deletion runner in this process; ``None`` restores the database-backed one."""
    global _deletion_override
    _deletion_override = service


def set_retention_setup(setup: RetentionSetup | None) -> None:
    """Use ``setup`` for retention runs in this process; ``None`` restores the database-backed purgers."""
    global _retention_override
    _retention_override = setup


# ------------------------------------------------------------------ shared worker helpers


def _secret_text(value: object) -> str | None:
    if value is not None and hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value) if value else None


class _UnavailableMailer:
    """Stands in when outgoing mail is not configured: every attempt fails (and is retried / audited)."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    async def send(self, message: Any) -> None:
        from ddi_ai.accounts.mailer import MailerUnavailable

        raise MailerUnavailable(self.reason)


def _mailer(config: AppConfig) -> Any:
    from ddi_ai.accounts.mailer import MailerUnavailable, build_mailer

    try:
        return build_mailer(config)
    except MailerUnavailable as exc:
        logger.error("privacy mail not configured (%s); attempts will fail and be retried", exc)
        return _UnavailableMailer(str(exc))


def _engine() -> Any:
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    from ddi_ai.config.settings import get_settings
    from ddi_ai.db.session import to_sqlalchemy_url

    # NullPool: no connection outlives the event loop that opened it.
    return create_async_engine(to_sqlalchemy_url(get_settings().database_url, async_=True), poolclass=NullPool)


async def _alert_dispatcher(maker: Callable[[], Any], config: AppConfig, mailer: Any) -> Any:
    from ddi_ai.security.alerts import AlertDispatcher, RedisOutOfBandQueue, SqlAdminRecipients, SqlAlertStore
    from ddi_ai.workers.auth_mail import load_envelope

    return AlertDispatcher(
        SqlAlertStore(maker),
        mailer,
        SqlAdminRecipients(maker, await load_envelope(maker, kek=config.secrets.ddi_data_kek)),
        out_of_band=RedisOutOfBandQueue(url=config.redis.url),
        app_name=config.app.name,
        deliver_inline=True,
    )


# ------------------------------------------------------------------ deletion runner


async def _refuse_security_event(user_id: uuid.UUID, kind: str) -> Any:
    raise RuntimeError("deletion requests are started by the API, not by the worker")


class _ProviderVoiceDeleter:
    """Builds the voice provider client on use, inside the runner's event loop, and closes it after."""

    def __init__(self, name: str, config: AppConfig) -> None:
        self.name = name
        self.config = config

    async def delete_voice(self, voice_id: str) -> None:
        from ddi_ai.voice_engine.providers.registry import get_provider

        provider = get_provider("fake") if self.name == "fake" else get_provider(self.name, config=self.config)
        async with provider:
            await provider.delete_voice(voice_id)


def _voice_deleters(config: AppConfig) -> dict[str, _ProviderVoiceDeleter]:
    names = {"elevenlabs", "xtts", str(config.voice.engine).strip().lower()}
    return {name: _ProviderVoiceDeleter(name, config) for name in sorted(n for n in names if n)}


def _gateway(config: AppConfig) -> Any:
    from ddi_ai.billing.stripe_client import build_gateway

    try:
        return build_gateway(config.billing.provider, _secret_text(config.secrets.stripe_secret_key))
    except ValueError as exc:  # e.g. provider stripe without STRIPE_SECRET_KEY
        logger.error("payment provider client not configured (%s); subscription cancellation will be retried", exc)
        return None


def _run_deletions_with_db(limit: int) -> dict[str, Any]:
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from ddi_ai.branding.names import worker_product_name
    from ddi_ai.config.loader import load_config
    from ddi_ai.privacy.deletion import SqlAccountData, SqlDeletionStore
    from ddi_ai.storage.files import get_storage
    from ddi_ai.voice_engine.encryption import VOICE_CATEGORY, VoiceVault
    from ddi_ai.workers.billing import load_billing_envelope

    config = load_config()
    mailer = _mailer(config)
    engine = _engine()
    try:
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)

        async def prepare() -> tuple[Any, Any]:
            envelope = await load_billing_envelope(
                maker, (PAYMENT_KEY_CATEGORY, EMAIL_KEY_CATEGORY, VOICE_CATEGORY), kek=config.secrets.ddi_data_kek
            )
            return envelope, await _alert_dispatcher(maker, config, mailer)

        envelope, alerts = asyncio.run(prepare())
        storage = get_storage()
        service = DeletionService(
            SqlDeletionStore(maker),
            SqlAccountData(envelope, maker),
            security_event=_refuse_security_event,
            gateway=_gateway(config),
            voice_providers=_voice_deleters(config),
            storage=storage,
            vault=VoiceVault(storage, envelope),
            mailer=mailer,
            alerts=alerts,
            app_name=config.app.name,
            product_name=worker_product_name(config, maker),
        )
        # run_due_blocking opens its own event loop; NullPool connections are made inside it.
        return run_due_blocking(service, limit=limit)
    finally:
        asyncio.run(engine.dispose())


def run_deletions_sync(limit: int = DELETION_LIMIT) -> dict[str, Any]:
    """Run the due steps of every open deletion request (Celery task body); returns the runner summary."""
    if _deletion_override is not None:
        return run_due_blocking(_deletion_override, limit=limit)
    return _run_deletions_with_db(limit)


# ------------------------------------------------------------------ export purge


def _purge_expired(service: ExportService) -> Awaitable[int]:
    return service.purge_expired()


class _WorkerExportPurge:
    """``ExportFilePurge`` for the retention run: the export service on its own engine and event loop."""

    async def purge_expired(self) -> int:
        return int(await asyncio.to_thread(run_export_job_sync, _purge_expired))


# ------------------------------------------------------------------ retention


async def _retention_with_db() -> RetentionReport:
    import redis as redis_lib
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from ddi_ai.config.loader import load_config
    from ddi_ai.security.audit import AuditLog
    from ddi_ai.security.ratelimit import RedisRateLimiter
    from ddi_ai.workers.billing import SqlBillingJobs

    config = load_config()
    engine = _engine()
    try:
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        log = AuditLog()
        client = redis_lib.Redis.from_url(config.redis.url, socket_timeout=2.0, socket_connect_timeout=2.0)
        purgers = sql_purgers(
            config.retention,
            sessionmaker=maker,
            rate_limiter=RedisRateLimiter(client),
            billing_jobs=SqlBillingJobs(maker),
            exports=_WorkerExportPurge(),
            audit_log=log,
        )
        try:
            alerts: Any = await _alert_dispatcher(maker, config, _mailer(config))
        except Exception as exc:  # noqa: BLE001 - the purge still runs; failures are logged and audited
            logger.error("retention alerts unavailable (%s)", type(exc).__name__)
            alerts = None
        return await run_retention(purgers, audit=sql_audit_append(maker, log), alerts=alerts)
    finally:
        await engine.dispose()


def run_retention_sync() -> RetentionReport:
    """One retention run (Celery task body)."""
    setup = _retention_override
    if setup is not None:
        return asyncio.run(run_retention(setup.purgers, audit=setup.audit, alerts=setup.alerts))
    return asyncio.run(_retention_with_db())


def retention_summary(report: RetentionReport) -> dict[str, Any]:
    """JSON task result: run id, outcome and per-category counts (no record data)."""
    retry = report.retry_after
    return {
        "run_id": report.run_id,
        "ok": report.ok,
        "audited": report.audited,
        "counts": dict(report.counts),
        "failed": dict(report.failed),
        "retry_after_s": None if retry is None else int(retry.total_seconds()),
    }


# ------------------------------------------------------------------ tasks


def register_privacy_tasks(app: Celery) -> dict[str, Any]:
    """Define the ``privacy.*`` tasks on ``app`` (export build / notice included); returns them by task name."""
    tasks: dict[str, Any] = dict(register_privacy_export_task(app))

    @app.task(name=DELETION_TASK_NAME)
    def run_deletions() -> dict[str, Any]:
        summary = run_deletions_sync()
        if summary.get("requests"):
            logger.info("deletion runner: %d request(s), %d completed", summary["requests"], summary["completed"])
        return summary

    @app.task(name=EXPORT_PURGE_TASK_NAME)
    def purge_exports() -> dict[str, int]:
        purged = int(run_export_job_sync(_purge_expired))
        logger.info("purged %d expired export archive(s)", purged)
        return {"purged": purged}

    @app.task(name=RETENTION_TASK_NAME, bind=True, max_retries=RETENTION_MAX_RETRIES)
    def retention_purge(self: Any) -> dict[str, Any]:
        summary = retention_summary(run_retention_sync())
        if not summary["ok"] and summary["retry_after_s"] and self.request.retries < RETENTION_MAX_RETRIES:
            logger.warning("retention run %s failed; retrying in %d s", summary["run_id"], summary["retry_after_s"])
            raise self.retry(countdown=summary["retry_after_s"])
        return summary

    tasks.update(
        {
            DELETION_TASK_NAME: run_deletions,
            EXPORT_PURGE_TASK_NAME: purge_exports,
            RETENTION_TASK_NAME: retention_purge,
        }
    )
    return tasks
