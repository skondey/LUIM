"""Celery app, the per-lesson script task (task 9.3; Req 2.8, 5.14) and the auth mail tasks.

The ``auth.*_mail`` tasks (:mod:`ddi_ai.workers.auth_mail`, paid-access task 7.13)
and the ``billing.*`` tasks (:mod:`ddi_ai.workers.billing`, task 9.13) are
registered on every app built here, next to the script task, as are
``security.alerts_tick`` (:mod:`ddi_ai.workers.security`, task 11.5) and
``branding.gc_assets`` (:mod:`ddi_ai.workers.branding`). Every app also
gets :func:`beat_schedule` (Entitlement expiry every 30 s, processed webhook-id purge
daily, security alerts tick every minute, Brand_Asset GC hourly); run the scheduler with
``celery -A ddi_ai.workers.celery_app beat``. At worker start the Default_Branding and
Allowed_Font_List checks of ``create_app()`` run; a failure stops the worker.

Broker and result backend are ``redis.url`` from the config (default
``redis://127.0.0.1:6380/0``). The module-level :data:`app` loads the config
lazily, the first time Celery needs its settings, so importing this module
reads no config and opens no connection.

Worker::

    celery -A ddi_ai.workers.celery_app worker --loglevel=info [--concurrency=4] [--pool=solo on Windows]

Tests use ``make_celery_app(eager=True)``: ``task_always_eager`` with an
in-memory broker / backend, so tasks run inline without Redis.

The task returns the job result dict of
:func:`ddi_ai.workers.scripts.run_lesson_job`; expected failures are results
with ``ok: false`` (the dispatcher decides about retries), not exceptions.
"""

from __future__ import annotations

import logging
from typing import Any

from celery import Celery
from celery.signals import after_setup_logger, after_setup_task_logger, worker_init, worker_process_init

from ddi_ai.compat.legacy_names import GENERATE_LESSON_SCRIPT_TASK
from ddi_ai.config.schema import AppConfig
from ddi_ai.utils.proactor import use_selector_event_loop_on_windows

logger = logging.getLogger(__name__)

APP_NAME = "ddi_ai"
TASK_NAME = GENERATE_LESSON_SCRIPT_TASK
DEFAULT_REDIS_URL = "redis://127.0.0.1:6380/0"
RESULT_EXPIRES_SECONDS = 24 * 3600

# Optional LLM factory for in-process (eager) runs; real workers build clients from config.
_llm_factory: Any = None


def set_llm_factory(factory: Any) -> None:
    """Use ``factory(budget) -> LLMClient`` for tasks in this process (``None`` resets)."""
    global _llm_factory
    _llm_factory = factory


def beat_schedule() -> dict[str, dict[str, Any]]:
    """Periodic tasks for ``celery beat``.

    Billing expiry every 30 s, webhook-id purge daily, security alerts tick every minute.
    """
    from ddi_ai.workers.billing import beat_schedule as billing_beat_schedule
    from ddi_ai.workers.branding import beat_schedule as branding_beat_schedule
    from ddi_ai.workers.privacy import beat_schedule as privacy_beat_schedule
    from ddi_ai.workers.security import beat_schedule as security_beat_schedule

    # Privacy (task 13.8): deletion step runner every 5 min, export file purge and retention purge daily.
    # Branding (luim task 3.2): Brand_Asset garbage collection hourly.
    return {
        **billing_beat_schedule(),
        **security_beat_schedule(),
        **privacy_beat_schedule(),
        **branding_beat_schedule(),
    }


def celery_settings(redis_url: str) -> dict[str, Any]:
    return {
        "beat_schedule": beat_schedule(),
        "broker_url": redis_url,
        "result_backend": redis_url,
        "task_serializer": "json",
        "result_serializer": "json",
        "accept_content": ["json"],
        "task_acks_late": True,  # a crashed worker's task is redelivered
        "task_reject_on_worker_lost": True,
        "worker_prefetch_multiplier": 1,  # long LLM tasks: no hoarding
        "task_track_started": True,
        "result_expires": RESULT_EXPIRES_SECONDS,
        "broker_connection_retry_on_startup": True,
        "timezone": "UTC",
        "enable_utc": True,
    }


def _settings_from_config() -> dict[str, Any]:
    from ddi_ai.config.loader import ConfigError, load_config

    try:
        url = load_config().redis.url
    except ConfigError as exc:
        logger.warning("config not loadable (%s); Celery uses %s", exc, DEFAULT_REDIS_URL)
        url = DEFAULT_REDIS_URL
    return celery_settings(url)


def register_tasks(app: Celery) -> Any:
    """Define ``generate_lesson_script`` and the ``auth.*_mail``, ``billing.*``, ``security.*`` tasks; return the script task."""
    from ddi_ai.workers.auth_mail import register_auth_mail_tasks
    from ddi_ai.workers.billing import register_billing_tasks
    from ddi_ai.workers.branding import register_branding_tasks
    from ddi_ai.workers.privacy import register_privacy_tasks
    from ddi_ai.workers.security import register_security_tasks

    register_auth_mail_tasks(app)  # Auth_Service mail jobs (paid-access task 7.13)
    register_billing_tasks(app)  # webhook processing, Entitlement expiry, webhook-id purge (task 9.13)
    register_security_tasks(app)  # anomaly evaluation and alert email retries (task 11.5)
    register_privacy_tasks(app)  # export build/notice, deletion runner, export and retention purges (task 13.8)
    register_branding_tasks(app)  # Brand_Asset garbage collection (luim task 3.2)

    @app.task(name=TASK_NAME, bind=True)
    def generate_lesson_script(self: Any, payload: dict[str, Any]) -> dict[str, Any]:
        from ddi_ai.workers.scripts import run_lesson_job_sync

        logger.info(
            "script task %s: lesson %s attempt %s", self.request.id, payload.get("lesson_id"), payload.get("attempt")
        )
        return run_lesson_job_sync(payload, llm_factory=_llm_factory)

    return generate_lesson_script


def make_celery_app(config: AppConfig | None = None, *, eager: bool = False, main: str = APP_NAME) -> Celery:
    """A Celery app with the script task.

    ``eager=True``: tasks run inline (no Redis); failures are returned as
    results instead of raised. ``config``: settings now; otherwise lazily.
    """
    app = Celery(main, set_as_current=False)
    _configure(app, config, eager=eager)
    register_tasks(app)
    return app


def _configure(app: Celery, config: AppConfig | None, *, eager: bool) -> None:
    if eager:
        app.conf.update(
            broker_url="memory://",
            result_backend="cache+memory://",
            task_always_eager=True,
            task_eager_propagates=False,
            task_serializer="json",
            result_serializer="json",
            accept_content=["json"],
            beat_schedule=beat_schedule(),
        )
    elif config is not None:
        app.conf.update(celery_settings(config.redis.url))
    else:
        app.add_defaults(_settings_from_config)  # evaluated when the settings are first read


@worker_init.connect  # main worker process (also the only process with --pool=solo)
@worker_process_init.connect  # prefork children
def _use_selector_loop(**_: Any) -> None:
    """Windows dev workers: tasks asyncio.run() psycopg async code, which rejects Proactor loops."""
    use_selector_event_loop_on_windows()


@worker_init.connect  # main worker process only: the check is file-only, children inherit the result
def _check_branding(**_: Any) -> None:
    """Default_Branding and Allowed_Font_List checks of ``create_app()`` (Req 3.5, 31.9).

    Celery logs and swallows ordinary exceptions from signal handlers, so a failure raises
    ``SystemExit(1)`` (:func:`ddi_ai.workers.branding.check_branding_at_worker_start`) and the
    worker does not start.
    """
    from ddi_ai.workers.branding import check_branding_at_worker_start

    check_branding_at_worker_start()


@after_setup_logger.connect
@after_setup_task_logger.connect
def _install_log_redaction(logger: logging.Logger | None = None, **_: Any) -> None:
    """Redact PII and secrets in worker logs (Req 20.3): Celery's loggers, their handlers and root."""
    from ddi_ai.security.redactor import DEFAULT_REDACTED_LOGGERS, install_redacting_filter

    targets: list[str | logging.Logger] = list(DEFAULT_REDACTED_LOGGERS)
    if logger is not None:
        targets.append(logger)
    install_redacting_filter(targets)


# The worker app (`celery -A ddi_ai.workers.celery_app worker`). Settings load lazily;
# the task is a lazy proxy until the app is finalized, so this import stays side-effect free.
app = Celery(APP_NAME, set_as_current=False)
_configure(app, None, eager=False)
generate_lesson_script = register_tasks(app)


__all__ = [
    "APP_NAME",
    "DEFAULT_REDIS_URL",
    "TASK_NAME",
    "app",
    "beat_schedule",
    "celery_settings",
    "generate_lesson_script",
    "make_celery_app",
    "register_tasks",
    "set_llm_factory",
]
