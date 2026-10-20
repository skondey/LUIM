"""Bootstrap Admin (task 7.15, Req 5.3).

Self sign-up always creates Learners, so the first Admin comes from here:

* ``ddi admin bootstrap --email ADDRESS`` (:mod:`ddi_ai.cli.main`) prompts for
  the password (hidden, with confirmation) and calls :func:`bootstrap_admin`.
* :func:`run_startup_bootstrap` runs the same code once at startup when
  ``auth.bootstrap_admin_email`` and the ``BOOTSTRAP_ADMIN_PASSWORD`` secret are
  both set (wired into app startup in task 7.17).

An Admin is created only when no active Admin exists (role ``admin``,
``is_active`` and no deletion state). Otherwise the request is refused with
:class:`BootstrapRefused` and nothing changes. The account is stored exactly
like a sign-up (:meth:`ddi_ai.accounts.service.AuthService.register`):
normalised address, ``email_ct`` under the ``email`` DEK with AAD
``users.email_ct.<id>``, ``email_hmac`` blind index, argon2id hash. It differs
only in the stored role ``admin`` and ``email_verified_at`` set to the creation
time (the operator owns the address). The password must meet
:mod:`ddi_ai.accounts.password_policy` and, when a breach checker is given, the
breached-password check (fails open, Req 17.11).

The "no active Admin" check, the insert and the ``auth.bootstrap_admin``
Audit_Log entry happen atomically: the SQL store serialises bootstraps with a
transaction-level advisory lock and appends the entry in the same transaction;
the in-memory store does both under its lock and writes the entry first. An
address that already has an account is refused (promote it with a role change
instead); the existing account is not touched.

The password, its hash and the address are never logged and never put in the
Audit_Log entry (it carries the new account id and the source only).
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from ddi_ai.accounts import password_policy
from ddi_ai.accounts.service import (
    EMAIL_CATEGORY,
    EMAIL_INVALID_MESSAGE,
    ROLE_ADMIN,
    Account,
    InMemoryAccountStore,
    NewAccount,
    SqlAccountStore,
    _check_email,
)
from ddi_ai.security.audit import AuditEntry
from ddi_ai.security.crypto import Envelope, aad, blind_index

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.accounts.breach import BreachChecker
    from ddi_ai.accounts.mfa import Hasher
    from ddi_ai.config.schema import AppConfig

__all__ = [
    "ACTION_BOOTSTRAP_ADMIN",
    "BOOTSTRAP_PASSWORD_ENV",
    "BootstrapRefused",
    "BootstrapResult",
    "BootstrapStore",
    "InMemoryBootstrapStore",
    "SqlBootstrapStore",
    "bootstrap_admin",
    "bootstrap_store_for",
    "load_bootstrap_envelope",
    "run_startup_bootstrap",
]

logger = logging.getLogger(__name__)

ACTION_BOOTSTRAP_ADMIN = "auth.bootstrap_admin"
BOOTSTRAP_PASSWORD_ENV = "BOOTSTRAP_ADMIN_PASSWORD"
# pg_advisory_xact_lock key serialising bootstraps across processes (arbitrary, fixed).
_ADVISORY_LOCK_KEY = 0x0DD1_B007

Source = Literal["cli", "startup"]
CreateStatus = Literal["created", "admin_exists", "email_exists"]
AuditSink = Callable[[AuditEntry], Awaitable[Any]]
Clock = Callable[[], datetime]

ADMIN_EXISTS_MESSAGE = "An active Admin already exists; no account was created."
EMAIL_EXISTS_MESSAGE = (
    "An account with this email address already exists; no account was created. "
    "Ask an Admin to change its role instead."
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class BootstrapRefused(Exception):
    """Bootstrap refused; nothing was changed. ``code`` is stable, ``str()`` is the message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class BootstrapResult:
    user_id: uuid.UUID


# =================================================================== stores


@runtime_checkable
class BootstrapStore(Protocol):
    async def active_admin_exists(self) -> bool: ...

    async def create_admin_if_none(
        self, account: NewAccount, *, now: datetime, audit_entry: AuditEntry
    ) -> CreateStatus:
        """Insert ``account`` (verified at ``now``) unless an active Admin or the address exists.

        ``audit_entry`` is written atomically with the insert; if it cannot be
        written the account is not created (the error propagates).
        """
        ...


class InMemoryBootstrapStore:
    """Bootstrap over an :class:`InMemoryAccountStore` (tests).

    The entry goes to ``audit`` (default: the store's own audit sink) before
    the account is added, so a failing write leaves the store unchanged.
    """

    def __init__(self, accounts: InMemoryAccountStore, *, audit: AuditSink | None = None) -> None:
        self.accounts = accounts
        self.audit = audit if audit is not None else accounts.audit

    async def active_admin_exists(self) -> bool:
        return bool(self.accounts._active_admins())

    async def create_admin_if_none(
        self, account: NewAccount, *, now: datetime, audit_entry: AuditEntry
    ) -> CreateStatus:
        store = self.accounts
        async with store._lock:
            if store._active_admins():
                return "admin_exists"
            if any(a.email_hmac == account.email_hmac for a in store.accounts.values()):
                return "email_exists"
            if self.audit is None:
                raise RuntimeError("InMemoryBootstrapStore needs an audit sink")
            await self.audit(audit_entry)
            store.accounts[account.id] = Account(
                id=account.id,
                email_hmac=account.email_hmac,
                password_hash=account.password_hash,
                role=ROLE_ADMIN,
                email_verified_at=now,
                email_ct=account.email_ct,
                legacy_email=account.legacy_email,
            )
            store.display_names[account.id] = None
            return "created"


class SqlBootstrapStore:
    """Postgres ``users``; check, insert and Audit_Log entry in one transaction."""

    def __init__(self, sessionmaker: Callable[[], Any] | None = None, *, audit_log: Any = None) -> None:
        self._sessionmaker = sessionmaker
        self._audit_log = audit_log

    def sessionmaker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    def _log(self) -> Any:
        if self._audit_log is None:
            from ddi_ai.security.audit import AuditLog

            self._audit_log = AuditLog()
        return self._audit_log

    @staticmethod
    def _users() -> Any:
        from ddi_ai.db.tables import User

        return User.__table__

    @staticmethod
    def _admin_condition(users: Any) -> Any:
        return (users.c.role == ROLE_ADMIN) & users.c.is_active.is_(True) & users.c.deletion_state.is_(None)

    async def active_admin_exists(self) -> bool:
        from sqlalchemy import select

        users = self._users()
        async with self.sessionmaker()() as session:
            row = (await session.execute(select(users.c.id).where(self._admin_condition(users)).limit(1))).first()
        return row is not None

    async def create_admin_if_none(
        self, account: NewAccount, *, now: datetime, audit_entry: AuditEntry
    ) -> CreateStatus:
        from sqlalchemy import func, insert, or_, select

        users = self._users()
        has_legacy_email = "email" in users.c  # dropped by migration 0011
        async with self.sessionmaker()() as session:
            # Serialise concurrent bootstraps (CLI and several app workers at startup).
            await session.execute(select(func.pg_advisory_xact_lock(_ADVISORY_LOCK_KEY)))
            admin = (await session.execute(select(users.c.id).where(self._admin_condition(users)).limit(1))).first()
            if admin is not None:
                await session.rollback()
                return "admin_exists"
            same = users.c.email_hmac == account.email_hmac
            if has_legacy_email:
                same = or_(same, users.c.email == account.legacy_email)
            if (await session.execute(select(users.c.id).where(same).limit(1))).first() is not None:
                await session.rollback()
                return "email_exists"
            values: dict[str, Any] = {
                "id": account.id,
                "email_ct": account.email_ct,
                "email_hmac": account.email_hmac,
                "password_hash": account.password_hash,
                "role": ROLE_ADMIN,
                "email_verified_at": now,
            }
            if has_legacy_email:
                values["email"] = account.legacy_email
            await session.execute(insert(users).values(**values))
            await self._log().append(session, audit_entry)  # raises -> rolled back on exit
            await session.commit()
        return "created"


def bootstrap_store_for(accounts: object) -> BootstrapStore:
    """The bootstrap store matching an account store (or ``accounts`` itself if it is one)."""
    if isinstance(accounts, InMemoryAccountStore):
        return InMemoryBootstrapStore(accounts)
    if isinstance(accounts, SqlAccountStore):
        return SqlBootstrapStore(accounts._sessionmaker, audit_log=accounts._audit_log)
    if isinstance(accounts, BootstrapStore):
        return accounts
    raise TypeError(f"no bootstrap store for {type(accounts).__name__}")


# =================================================================== bootstrap


async def bootstrap_admin(
    email: object,
    password: object,
    *,
    store: BootstrapStore,
    hasher: Hasher,
    envelope: Envelope,
    index_key: object | None = None,
    breach: BreachChecker | None = None,
    source: Source = "cli",
    clock: Clock = _utc_now,
) -> BootstrapResult:
    """Create the first Admin. Raises :class:`BootstrapRefused` (nothing changed) when refused.

    Refusal codes: ``email_invalid``, ``password_policy``, ``password_breached``,
    ``admin_exists``, ``email_exists``.
    """
    normalised = _check_email(email)
    if normalised is None:
        raise BootstrapRefused("email_invalid", EMAIL_INVALID_MESSAGE)
    problem = password_policy.check(password)
    if problem is not None:
        raise BootstrapRefused(problem.code, problem.message)
    assert isinstance(password, str)
    # Cheap early refusal before the breach query and the argon2 hash; re-checked atomically below.
    if await store.active_admin_exists():
        raise BootstrapRefused("admin_exists", ADMIN_EXISTS_MESSAGE)
    if breach is not None:
        result = await breach.check(password)
        if result.breached:
            raise BootstrapRefused(result.code or "password_breached", result.message or "")

    password_hash = await asyncio.to_thread(hasher.hash, password)
    user_id = uuid.uuid4()
    account = NewAccount(
        id=user_id,
        email_hmac=blind_index(normalised, index_key),
        email_ct=envelope.encrypt(EMAIL_CATEGORY, normalised, aad("users", "email_ct", user_id)),
        legacy_email=normalised,
        password_hash=password_hash,
        role=ROLE_ADMIN,
    )
    now = clock()
    if now.tzinfo is None:
        raise ValueError("clock must return a timezone-aware datetime")
    now = now.astimezone(UTC)
    entry = AuditEntry(
        action=ACTION_BOOTSTRAP_ADMIN,
        outcome="success",
        actor_id=None,  # the operator (CLI or deployment config), not an account
        target_id=str(user_id),
        details={"source": source, "role": ROLE_ADMIN},
        ts=now,
    )
    status = await store.create_admin_if_none(account, now=now, audit_entry=entry)
    if status == "admin_exists":
        raise BootstrapRefused("admin_exists", ADMIN_EXISTS_MESSAGE)
    if status == "email_exists":
        raise BootstrapRefused("email_exists", EMAIL_EXISTS_MESSAGE)
    logger.info("bootstrap admin created (source=%s, user_id=%s)", source, user_id)
    return BootstrapResult(user_id=user_id)


async def load_bootstrap_envelope(store: SqlBootstrapStore) -> Envelope:
    """``DDI_DATA_KEK`` envelope with the stored ``email`` DEK, created and stored if absent."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from ddi_ai.db.tables import EncryptionKey
    from ddi_ai.workers.auth_mail import load_envelope

    maker = store.sessionmaker()
    envelope = await load_envelope(maker)
    if envelope.has_data_key(EMAIL_CATEGORY):
        return envelope
    wrapped = envelope.create_data_key(EMAIL_CATEGORY)
    keys = EncryptionKey.__table__
    async with maker() as session:
        await session.execute(
            pg_insert(keys)
            .values(category=EMAIL_CATEGORY, wrapped_dek=wrapped, kek_version=envelope.kek_version)
            .on_conflict_do_nothing(index_elements=[keys.c.category])
        )
        await session.commit()
    return await load_envelope(maker)  # another process may have stored its key first


def _secret_text(value: object) -> str | None:
    if value is not None and hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return value if isinstance(value, str) and value else None


async def run_startup_bootstrap(
    config: AppConfig,
    *,
    store: BootstrapStore | None = None,
    hasher: Hasher | None = None,
    envelope: Envelope | None = None,
    breach: BreachChecker | None = None,
    environ: Mapping[str, str] | None = None,
    clock: Clock = _utc_now,
) -> BootstrapResult | None:
    """Create the first Admin from ``auth.bootstrap_admin_email`` + ``BOOTSTRAP_ADMIN_PASSWORD``.

    No-op (returns None) when either is unset or an active Admin exists. A
    refused bootstrap (bad address or password, address taken) is logged by
    its code and returns None; startup continues. Never logs the password.
    Defaults: SQL store, argon2id, ``DDI_DATA_KEK`` envelope, breach check
    from ``auth.breach_check``, index key ``DDI_INDEX_KEY``.
    """
    email = config.auth.bootstrap_admin_email
    env = os.environ if environ is None else environ
    password = _secret_text(getattr(config.secrets, "bootstrap_admin_password", None)) or _secret_text(
        env.get(BOOTSTRAP_PASSWORD_ENV)
    )
    if not email or not password:
        if email or password:
            logger.warning(
                "bootstrap admin skipped: set both auth.bootstrap_admin_email and %s", BOOTSTRAP_PASSWORD_ENV
            )
        return None
    store = store if store is not None else SqlBootstrapStore()
    if await store.active_admin_exists():
        logger.info("bootstrap admin skipped: an active Admin exists")
        return None
    if envelope is None:
        if not isinstance(store, SqlBootstrapStore):
            raise ValueError("an envelope is required with a non-SQL bootstrap store")
        envelope = await load_bootstrap_envelope(store)
    if hasher is None:
        from ddi_ai.accounts.mfa import Argon2Hasher

        hasher = Argon2Hasher()
    if breach is None:
        from ddi_ai.accounts.breach import BreachChecker

        breach = BreachChecker.from_config(config)
    index_key = _secret_text(getattr(config.secrets, "ddi_index_key", None))
    try:
        return await bootstrap_admin(
            email, password, store=store, hasher=hasher, envelope=envelope, index_key=index_key,
            breach=breach, source="startup", clock=clock,
        )
    except BootstrapRefused as exc:
        if exc.code == "admin_exists":  # created concurrently by another process
            logger.info("bootstrap admin skipped: an active Admin exists")
        else:
            logger.error("bootstrap admin refused (%s): %s", exc.code, exc)
        return None
