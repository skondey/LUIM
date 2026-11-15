"""Branding worker side: the Brand_Asset GC beat job and the worker start check (luim task 3.2).

==================================  =========================================================
task                                job
==================================  =========================================================
``branding.gc_assets``              beat, hourly: delete Brand_Assets older than
                                    ``branding.asset_gc_min_age_minutes`` (default 60) that no
                                    Org_Branding or User_Branding_Override references, the file
                                    first and then the row, each only after the store re-checked
                                    the asset under its row lock
                                    (:func:`ddi_ai.branding.assets.gc_unreferenced`, Req 23.7).
==================================  =========================================================

A run that is missed or fails is caught up by the next one, so an unreferenced file is gone
within about two hours, inside the 24-hour bound of Req 23.7. Render_Branding_Snapshots hold
their own copies, so the job never needs to look at them.

:class:`AssetGcJobs` runs the job over any :class:`~ddi_ai.branding.assets.AssetGcSource` and
file storage. :func:`set_branding_jobs` makes the task in this process use given jobs (eager
tests); otherwise each run builds the PostgreSQL-backed store on its own engine with
``NullPool`` (every task runs its own event loop via ``asyncio.run``).

:func:`check_branding_at_worker_start` runs the startup checks of ``create_app()``
(:func:`ddi_ai.branding.startup.check_branding_startup`) when a Celery worker starts; a failure
logs the file, field and reason and stops the worker with exit status 1 (Req 3.5, 31.9).
Results and logs carry counts and asset ids only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from ddi_ai.branding.assets import DEFAULT_GC_MIN_AGE, AssetGcSource, gc_unreferenced

if TYPE_CHECKING:  # pragma: no cover
    from celery import Celery

    from ddi_ai.storage.files import FileStorage

__all__ = [
    "GC_INTERVAL_S",
    "GC_TASK_NAME",
    "AssetGcJobs",
    "BrandingJobs",
    "beat_schedule",
    "check_branding_at_worker_start",
    "register_branding_tasks",
    "run_job_sync",
    "set_branding_jobs",
]

logger = logging.getLogger(__name__)

T = TypeVar("T")

GC_TASK_NAME = "branding.gc_assets"
GC_INTERVAL_S = 3600


def _utc_now() -> datetime:
    return datetime.now(UTC)


def beat_schedule() -> dict[str, dict[str, Any]]:
    """Periodic branding entries for Celery ``beat_schedule`` (seconds)."""
    return {
        "branding-gc-assets": {
            "task": GC_TASK_NAME,
            "schedule": float(GC_INTERVAL_S),
            # A run not started within the hour is dropped; the next one covers it.
            "options": {"expires": float(GC_INTERVAL_S)},
        },
    }


class BrandingJobs(Protocol):
    async def gc_assets(self) -> dict[str, int]:
        """Delete unreferenced, old-enough Brand_Assets; return counts."""
        ...


class AssetGcJobs:
    """:class:`BrandingJobs` over an asset GC source (the branding store) and file storage."""

    def __init__(
        self,
        source: AssetGcSource,
        storage: FileStorage,
        *,
        min_age: timedelta = DEFAULT_GC_MIN_AGE,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.source = source
        self.storage = storage
        self.min_age = min_age
        self.clock = clock

    async def gc_assets(self) -> dict[str, int]:
        report = await gc_unreferenced(self.source, self.storage, now=self.clock(), min_age=self.min_age)
        return {
            "selected": report.selected,
            "deleted_files": report.deleted_files,
            "deleted_rows": report.deleted_rows,
            "failed": len(report.failed),
        }


# ------------------------------------------------------------------ worker side

_jobs_override: BrandingJobs | None = None


def set_branding_jobs(jobs: BrandingJobs | None) -> None:
    """Use ``jobs`` for tasks in this process (eager tests); ``None`` restores the database-backed jobs."""
    global _jobs_override
    _jobs_override = jobs


async def _run_with_db(job: Callable[[BrandingJobs], Awaitable[T]]) -> T:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from ddi_ai.branding.store import SqlBrandingStore
    from ddi_ai.config.loader import load_config
    from ddi_ai.config.settings import get_settings
    from ddi_ai.db.session import to_sqlalchemy_url
    from ddi_ai.storage.files import get_storage

    config = load_config()
    # One engine per job: each Celery task runs its own event loop (asyncio.run).
    engine = create_async_engine(to_sqlalchemy_url(get_settings().database_url, async_=True), poolclass=NullPool)
    try:
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        jobs = AssetGcJobs(
            SqlBrandingStore(maker),
            get_storage(),
            min_age=timedelta(minutes=config.branding.asset_gc_min_age_minutes),
        )
        return await job(jobs)
    finally:
        await engine.dispose()


def run_job_sync(job: Callable[[BrandingJobs], Awaitable[T]]) -> T:
    """Run ``job(jobs)`` from a synchronous caller (Celery task body)."""
    if _jobs_override is not None:
        return asyncio.run(job(_jobs_override))
    return asyncio.run(_run_with_db(job))


def register_branding_tasks(app: Celery) -> dict[str, Any]:
    """Define the ``branding.*`` tasks on ``app``; returns them by task name."""

    @app.task(name=GC_TASK_NAME)
    def gc_assets() -> dict[str, int]:
        counts = run_job_sync(lambda jobs: jobs.gc_assets())
        if counts.get("deleted_files") or counts.get("deleted_rows") or counts.get("failed"):
            logger.info("brand asset gc: %s", counts)
        return counts

    return {GC_TASK_NAME: gc_assets}


# ------------------------------------------------------------------ worker start


def check_branding_at_worker_start(config: Any = None) -> None:
    """The ``create_app()`` branding checks at Celery worker start; exit 1 on failure.

    ``config`` defaults to the loaded configuration; when it cannot be loaded, the schema
    defaults of the ``branding`` section are checked (the worker's other settings fall back
    the same way in :mod:`ddi_ai.workers.celery_app`).
    """
    from ddi_ai.branding.startup import STARTUP_ERRORS, check_branding_startup

    if config is None:
        from ddi_ai.config.loader import ConfigError, load_config

        try:
            config = load_config()
        except ConfigError as exc:
            from ddi_ai.config.schema import BrandingSection

            logger.warning("config not loadable (%s); checking the default branding settings", exc)
            config = BrandingSection()
    try:
        check_branding_startup(config)
    except STARTUP_ERRORS as exc:  # already logged with path, field and reason
        logger.critical("Celery worker refuses to start: %s", type(exc).__name__)
        raise SystemExit(1) from None
