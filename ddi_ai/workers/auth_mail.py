"""Auth mail jobs and their Celery tasks (task 7.13; Req 5.5, 6.1, 6.4, 6.10, 17.6).

The Auth_Service enqueues one job per mail with a payload of user ids and flags
only (no addresses, no tokens), so nothing personal sits in the broker:

=========================  ===========================================================
task                       mail
=========================  ===========================================================
``auth.registration_mail`` ``new_account`` and unverified: verification link;
                           otherwise the "attempted registration" notice (Req 5.5)
``auth.verification_mail`` new verification link (resend, Req 6.1)
``auth.reset_mail``        password reset link (Req 6.4)
``auth.password_changed_mail``  "your password was changed" notice (Req 6.10)
``auth.lockout_mail``      lockout notice, at most one per lock (Req 17.6)
=========================  ===========================================================

Verification and reset tokens are issued here (:class:`ddi_ai.accounts.tokens.AuthTokens`),
which supersedes earlier unused links of the same kind. Links are built from
``app.public_base_url`` (``/verify?token=``, ``/reset?token=``); outside prod a
missing base URL falls back to the Vite dev server. The recipient address is
decrypted from ``users.email_ct`` only inside the job.

:class:`AuthMailJobs` holds the logic and is used directly by tests and by
:class:`InlineMailQueue` (no worker). :class:`CeleryMailQueue` is the API side of
the Celery path. :func:`register_auth_mail_tasks` defines the tasks on a Celery app
(called by :func:`ddi_ai.workers.celery_app.register_tasks`). Delivery failures
(:class:`~ddi_ai.accounts.mailer.MailerUnavailable`) are retried with a delay.
Logs never contain addresses, tokens or links.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Mapping
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from ddi_ai.accounts.mailer import Mailer, MailerUnavailable, render_message
from ddi_ai.accounts.service import EMAIL_CATEGORY, MAIL_KINDS, AccountStore, account_email
from ddi_ai.accounts.tokens import AuthTokens
from ddi_ai.config.schema import DEFAULT_APP_NAME

if TYPE_CHECKING:  # pragma: no cover
    from celery import Celery

    from ddi_ai.branding.names import ProductNameSource
    from ddi_ai.config.schema import AppConfig
    from ddi_ai.security.crypto import Envelope

__all__ = [
    "DEFAULT_DEV_BASE_URL",
    "AuthMailJobs",
    "CeleryMailQueue",
    "InlineMailQueue",
    "base_url_from_config",
    "load_envelope",
    "register_auth_mail_tasks",
    "run_job_sync",
    "set_auth_mail_jobs",
    "task_name",
]

logger = logging.getLogger(__name__)

DEFAULT_DEV_BASE_URL = "http://localhost:5173"  # Vite dev server (frontend/vite.config.ts)
MAX_RETRIES = 5
RETRY_DELAY_SECONDS = 30
LOCK_MINUTES_DEFAULT = 15

VERIFY_PATH = "/verify"
RESET_PATH = "/reset"
SIGN_IN_PATH = "/sign-in"


def task_name(kind: str) -> str:
    if kind not in MAIL_KINDS:
        raise ValueError(f"unknown auth mail kind {kind!r}")
    return f"auth.{kind}_mail"


def _ttl_text(ttl: timedelta) -> str:
    minutes = int(ttl.total_seconds() // 60)
    if minutes >= 60 and minutes % 60 == 0:
        hours = minutes // 60
        return f"{hours} hour" if hours == 1 else f"{hours} hours"
    return f"{minutes} minute" if minutes == 1 else f"{minutes} minutes"


def base_url_from_config(config: AppConfig) -> str:
    """``app.public_base_url`` (required in prod by the config checks), else the dev default."""
    return (config.app.public_base_url or DEFAULT_DEV_BASE_URL).rstrip("/")


class AuthMailJobs:
    """Builds and sends the auth mails for one job at a time."""

    def __init__(
        self,
        accounts: AccountStore,
        tokens: AuthTokens,
        mailer: Mailer,
        envelope: Envelope,
        *,
        base_url: str,
        app_name: str = DEFAULT_APP_NAME,
        product_name: ProductNameSource | None = None,
    ) -> None:
        """``product_name`` gives the Org-resolved Product_Name for each mail (Req 1.7).

        Without it the mails use ``app_name``; the production wiring always passes ``product_name``.
        """
        self.accounts = accounts
        self.tokens = tokens
        self.mailer = mailer
        self.envelope = envelope
        self.base_url = base_url.rstrip("/")
        self.app_name = app_name
        self.product_name = product_name

    def _url(self, path: str, token: str | None = None) -> str:
        url = f"{self.base_url}{path}"
        return f"{url}?token={quote(token, safe='')}" if token is not None else url

    async def _context(self, **extra: object) -> dict[str, object]:
        name = self.app_name if self.product_name is None else await self.product_name()
        return {
            "app_name": name,
            "sign_in_url": self._url(SIGN_IN_PATH),
            "reset_url": self._url(RESET_PATH),
            **extra,
        }

    async def handle(self, kind: str, payload: Mapping[str, Any]) -> str:
        """Send the mail for one job; returns ``sent:<template>`` or ``skipped:<reason>``."""
        task_name(kind)  # validates the kind
        try:
            user_id = uuid.UUID(str(payload.get("user_id")))
        except ValueError:
            return "skipped:bad_payload"
        account = await self.accounts.get(user_id)
        if account is None:
            return "skipped:no_account"
        address = account_email(account, self.envelope)
        if not address:
            return "skipped:no_address"

        if kind == "registration":
            if bool(payload.get("new_account")) and account.email_verified_at is None:
                kind = "verification"
            else:
                return await self._send("registration_attempt", address, await self._context())
        if kind in ("verification", "reset") and not account.can_sign_in:
            return "skipped:inactive"
        if kind == "verification":
            if account.email_verified_at is not None:
                return "skipped:already_verified"
            issued = await self.tokens.issue(user_id, "verify")
            context = await self._context(
                link=self._url(VERIFY_PATH, issued.token), ttl=_ttl_text(self.tokens.ttl("verify"))
            )
            return await self._send("verification", address, context)
        if kind == "reset":
            issued = await self.tokens.issue(user_id, "reset")
            context = await self._context(link=self._url(RESET_PATH, issued.token), ttl=_ttl_text(self.tokens.ttl("reset")))
            return await self._send("password_reset", address, context)
        if kind == "password_changed":
            return await self._send("password_changed", address, await self._context())
        minutes = payload.get("lock_minutes", LOCK_MINUTES_DEFAULT)
        return await self._send("lockout", address, await self._context(lock_minutes=int(minutes)))

    async def _send(self, template: str, address: str, context: Mapping[str, object]) -> str:
        await self.mailer.send(render_message(template, address, context))
        logger.info("auth mail %s sent", template)
        return f"sent:{template}"


# ------------------------------------------------------------------ queues


class InlineMailQueue:
    """:class:`ddi_ai.accounts.service.MailQueue` that runs the job in-process (tests, single-process dev)."""

    def __init__(self, jobs: AuthMailJobs) -> None:
        self.jobs = jobs
        self.results: list[str] = []

    async def enqueue(self, kind: str, payload: Mapping[str, Any]) -> None:
        self.results.append(await self.jobs.handle(kind, dict(payload)))


class CeleryMailQueue:
    """:class:`ddi_ai.accounts.service.MailQueue` that sends the job to the Celery worker by task name."""

    def __init__(self, app: Celery | None = None) -> None:
        self._app = app

    def _celery(self) -> Celery:
        if self._app is None:
            from ddi_ai.workers.celery_app import app

            self._app = app
        return self._app

    async def enqueue(self, kind: str, payload: Mapping[str, Any]) -> None:
        name = task_name(kind)
        await asyncio.to_thread(self._celery().send_task, name, args=[dict(payload)])


# ------------------------------------------------------------------ worker side

_jobs_override: AuthMailJobs | None = None


def set_auth_mail_jobs(jobs: AuthMailJobs | None) -> None:
    """Use ``jobs`` for tasks in this process (eager tests); ``None`` restores the config-built jobs."""
    global _jobs_override
    _jobs_override = jobs


async def load_envelope(
    sessionmaker: Any, categories: tuple[str, ...] = (EMAIL_CATEGORY,), *, kek: object | None = None
) -> Envelope:
    """Envelope with the KEK and the stored wrapped data keys of ``categories``.

    ``kek`` (str or ``SecretStr``, e.g. ``config.secrets.ddi_data_kek``, which
    includes ``.env``) wins; without it ``DDI_DATA_KEK`` is read from
    ``os.environ`` (:meth:`Envelope.from_env`).
    """
    from sqlalchemy import select

    from ddi_ai.db.tables import EncryptionKey
    from ddi_ai.security.crypto import Envelope

    keys = EncryptionKey.__table__
    async with sessionmaker() as session:
        rows = (
            await session.execute(select(keys.c.category, keys.c.wrapped_dek).where(keys.c.category.in_(categories)))
        ).all()
    wrapped = {row[0]: bytes(row[1]) for row in rows}
    if kek is None:
        return Envelope.from_env(wrapped)
    return Envelope(kek, wrapped)


async def _run_with_config(kind: str, payload: Mapping[str, Any]) -> str:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from ddi_ai.accounts.mailer import build_mailer
    from ddi_ai.accounts.service import SqlAccountStore
    from ddi_ai.accounts.tokens import SqlAuthTokenStore
    from ddi_ai.branding.names import worker_product_name
    from ddi_ai.config.loader import load_config
    from ddi_ai.config.settings import get_settings
    from ddi_ai.db.session import to_sqlalchemy_url

    config = load_config()
    # One engine per job: each Celery task runs its own event loop (asyncio.run).
    engine = create_async_engine(to_sqlalchemy_url(get_settings().database_url, async_=True), poolclass=NullPool)
    try:
        maker = async_sessionmaker(bind=engine, expire_on_commit=False)
        jobs = AuthMailJobs(
            SqlAccountStore(maker),
            AuthTokens.from_config(SqlAuthTokenStore(maker), config),
            build_mailer(config),
            await load_envelope(maker, kek=config.secrets.ddi_data_kek),
            base_url=base_url_from_config(config),
            app_name=config.app.name,
            product_name=worker_product_name(config, maker),
        )
        return await jobs.handle(kind, payload)
    finally:
        await engine.dispose()


def run_job_sync(kind: str, payload: Mapping[str, Any]) -> str:
    """Run one job from a synchronous caller (Celery task body)."""
    if _jobs_override is not None:
        return asyncio.run(_jobs_override.handle(kind, payload))
    return asyncio.run(_run_with_config(kind, payload))


def _define_task(app: Celery, kind: str) -> Any:
    @app.task(name=task_name(kind), bind=True, max_retries=MAX_RETRIES)
    def auth_mail(self: Any, payload: dict[str, Any]) -> str:
        try:
            outcome = run_job_sync(kind, payload)
        except MailerUnavailable as exc:
            logger.warning("auth mail %s not delivered (%s); retrying", kind, exc)
            raise self.retry(exc=exc, countdown=RETRY_DELAY_SECONDS) from exc
        logger.info("auth mail task %s: %s", kind, outcome)
        return outcome

    return auth_mail


def register_auth_mail_tasks(app: Celery) -> dict[str, Any]:
    """Define the five ``auth.*_mail`` tasks on ``app``; returns them by mail kind."""
    return {kind: _define_task(app, kind) for kind in MAIL_KINDS}
