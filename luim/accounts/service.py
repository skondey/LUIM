"""Auth_Service orchestration (task 7.13; design "luim/accounts/ (Auth_Service)").

:class:`AuthService` ties the account building blocks together:
password rule (:mod:`.password_policy`), breach check (:mod:`.breach`),
verification / reset tokens (:mod:`.tokens`), Sessions (:mod:`.sessions`),
MFA (:mod:`.mfa`), lockout (:mod:`.lockout`), field encryption and the email
blind index (:mod:`luim.security.crypto`) and the Audit_Log
(:mod:`luim.security.audit`).

Registration (Req 5.1-5.5, 5.8, 17.8)
    No role input: self sign-up always stores ``student`` (Learner), including
    when no users exist yet; the first Admin comes from the bootstrap command
    (task 7.15). The account row is written with ``INSERT ... ON CONFLICT
    (email_hmac) DO NOTHING``, so concurrent sign-ups for one address create at
    most one account. New and existing addresses run the same work (one argon2
    hash, one insert attempt, one mail job) and get the same
    :data:`REGISTER_ACCEPTED` outcome; the mail worker sends either the
    verification link or the "attempted registration" notice. The accepted
    terms and privacy versions are stored with the new account in the same
    transaction. An existing account is never changed.

Sign-in (Req 17.6, 17.8-17.10, 13.4)
    Unknown addresses verify against a dummy argon2 hash, and locked or
    deactivated accounts verify their real hash before refusing, so every
    failure costs one argon2 verification and raises the same
    :class:`SignInFailed`. Wrong passwords and invalid MFA codes count toward
    the lockout; the attempt that creates a lock enqueues the one lockout
    notice. A correct password for an account with MFA returns an
    :class:`MfaChallengeRequired` (no Session yet); an Admin or Author without
    MFA gets a restricted ``mfa_enrolment`` Session (:class:`MfaEnrolRequired`).

Tokens and Security_Events (Req 6.1, 6.4, 6.8-6.10, 12.4, 13.4, 18.5)
    Verification / reset tokens are issued by the mail worker
    (:mod:`luim.workers.auth_mail`), never by request handlers, so request
    timing does not depend on account existence. A reset runs
    ``AuthTokens.check`` -> password rule -> breach check -> ``consume``, so a
    rejected password keeps the token usable. A completed reset, a role change
    and a deactivation are Security_Events: ``security_epoch`` is bumped and
    every Session revoked (:meth:`SessionManager.revoke_all`).

Audit (Req 20.1, 12.4, 12.5, 13.2)
    Every action writes an ``auth.*`` entry before returning (failed sign-ins
    by unknown addresses use the anonymous actor and never the address).
    Session entries (``session.*``) come from :class:`SessionManager`; the
    service installs its audit sink there when the manager has none. Role
    changes and deactivations write their entry in the same transaction as
    the change (:meth:`AccountStore.change_role` / :meth:`AccountStore.deactivate`),
    so a change whose entry cannot be written is not applied.

Stores: :class:`SqlAccountStore` (``users`` + ``legal_acceptances``) and
:class:`InMemoryAccountStore` (tests). Mail goes through a :class:`MailQueue`
(:class:`InMemoryMailQueue` here; Celery and inline queues in
:mod:`luim.workers.auth_mail`). Payloads carry user ids only.

Not here (later tasks): HTTP routes, cookies and per-IP / per-address rate
limits (7.16), app wiring (7.17), bootstrap admin (7.15).
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import secrets
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from luim.accounts import password_policy
from luim.accounts.display_name import MAX_DISPLAY_NAME_CODE_POINTS, display_name_problem, normalise_display_name
from luim.accounts.display_name import RULE_CONTROL_CHARS as DISPLAY_NAME_RULE_CONTROL_CHARS
from luim.accounts.lockout import LOCK_SECONDS, Lockout
from luim.accounts.mfa import SECURITY_EVENT_MFA_DISABLED, Hasher, MfaCodeInvalid, MfaService, needs_enrolment
from luim.accounts.sessions import RefreshRejected, RevocationResult, SessionManager, TokenPair
from luim.accounts.tokens import AuthTokens, LinkInvalid
from luim.security.audit import AuditEntry, AuditEntryError
from luim.security.crypto import Envelope, aad, blind_index, normalise_email

if TYPE_CHECKING:  # pragma: no cover
    from luim.accounts.breach import BreachChecker
    from luim.config.schema import AppConfig
    from luim.security.anomaly import AnomalyDetector

__all__ = [
    "ACTIVE_ADMIN_ROLE",
    "MAIL_KINDS",
    "REGISTER_ACCEPTED",
    "ROLE_ALIASES",
    "Account",
    "AccountStore",
    "AdminActionRejected",
    "AdminChangeResult",
    "AuthService",
    "AuthServiceError",
    "FieldProblem",
    "InMemoryAccountStore",
    "InMemoryMailQueue",
    "LegalVersions",
    "LinkInvalid",
    "MailQueue",
    "MfaChallengeRequired",
    "MfaCodeInvalid",
    "MfaEnrolRequired",
    "NewAccount",
    "PasswordRejected",
    "RefreshRejected",
    "RegisterOutcome",
    "RegistrationInvalid",
    "SignInFailed",
    "SignInResult",
    "SignedIn",
    "SqlAccountStore",
    "account_email",
    "current_legal_versions",
]

logger = logging.getLogger(__name__)

# Stored role names (Glossary: Learner, Author, Admin); see luim.db.tables.USER_ROLES.
ROLE_LEARNER = "student"
ROLE_AUTHOR = "lecturer"
ROLE_ADMIN = "admin"
ACTIVE_ADMIN_ROLE = ROLE_ADMIN
# Accepted inputs for an Admin role change: Glossary names and stored names (exact, lower case).
ROLE_ALIASES: Mapping[str, str] = {
    "learner": ROLE_LEARNER,
    "student": ROLE_LEARNER,
    "author": ROLE_AUTHOR,
    "lecturer": ROLE_AUTHOR,
    "admin": ROLE_ADMIN,
}

EMAIL_CATEGORY = "email"  # Envelope DEK for users.email_ct
PROFILE_CATEGORY = "profile"  # Envelope DEK for users.display_name_ct
MAX_EMAIL_LENGTH = 254  # Req 5.6
MAX_DISPLAY_NAME_LENGTH = MAX_DISPLAY_NAME_CODE_POINTS  # 80 code points after trim and NFC (luim Req 20.8)
MAX_LEGAL_VERSION_LENGTH = 64
MAX_PASSWORD_INPUT = 1024  # longer sign-in input is verified as "" (same argon2 cost)
MAX_USER_AGENT = 512
REASON_MIN_LENGTH = 10  # Req 13.1, 13.4
REASON_MAX_LENGTH = 500
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]+$")
_EMAIL_IN_TEXT = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

SECURITY_EVENT_PASSWORD_RESET = "password_reset"
SECURITY_EVENT_ROLE_CHANGED = "role_changed"
SECURITY_EVENT_DEACTIVATED = "deactivated"

ACTION_REGISTER = "auth.register"
ACTION_EMAIL_VERIFIED = "auth.email_verified"
ACTION_VERIFICATION_RESEND = "auth.verification_resend"
ACTION_RESET_REQUESTED = "auth.password_reset_requested"
ACTION_PASSWORD_RESET = "auth.password_reset"
ACTION_SIGN_IN = "auth.sign_in"
ACTION_LOCKOUT = "auth.lockout"
ACTION_MFA_CHALLENGE = "auth.mfa_challenge"
ACTION_RECOVERY_CODE_USED = "auth.recovery_code_used"
ACTION_SECURITY_EVENT = "auth.security_event"
ACTION_ROLE_CHANGE = "auth.role_change"
ACTION_DEACTIVATE = "auth.deactivate"
ACTION_ADMIN_USER_CREATE = "admin.user_create"

MailKind = Literal["registration", "verification", "reset", "password_changed", "lockout"]
MAIL_KINDS: tuple[str, ...] = ("registration", "verification", "reset", "password_changed", "lockout")

AuditSink = Callable[[AuditEntry], Awaitable[Any]]
Clock = Callable[[], datetime]

SIGN_IN_FAILED_MESSAGE = "The email address or password is incorrect."
EMAIL_INVALID_MESSAGE = f"Enter a valid email address of at most {MAX_EMAIL_LENGTH} characters."
DISPLAY_NAME_MESSAGE = f"The display name must be 1 to {MAX_DISPLAY_NAME_LENGTH} characters."
DISPLAY_NAME_CONTROL_MESSAGE = "The display name must not contain control characters."
LEGAL_REQUIRED_MESSAGE = "Accept the current terms of service and privacy policy to continue."


def _utc_now() -> datetime:
    return datetime.now(UTC)


# =================================================================== errors


class AuthServiceError(Exception):
    """Base class. ``code`` and ``status`` are what the API returns; ``str()`` is the message."""

    code = "auth_error"
    status = 400

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status


@dataclass(frozen=True)
class FieldProblem:
    """One failing sign-up field (Req 5.7): field name, rule code and message."""

    field: str
    code: str
    message: str


class RegistrationInvalid(AuthServiceError):
    """Sign-up refused before any account work; one problem per failing field."""

    code = "validation_failed"
    status = 422

    def __init__(self, problems: Sequence[FieldProblem]) -> None:
        super().__init__("The sign-up form has errors.")
        self.problems = tuple(problems)


class PasswordRejected(AuthServiceError):
    """New password fails the policy or the breach check; nothing changed (Req 6.9, 17.1, 17.2)."""

    status = 422


class SignInFailed(AuthServiceError):
    """The one sign-in failure for unknown address, wrong password, lock and deactivation (Req 17.8)."""

    code = "invalid_credentials"
    status = 401

    def __init__(self) -> None:
        super().__init__(SIGN_IN_FAILED_MESSAGE)


class AdminActionRejected(AuthServiceError):
    """Role change or deactivation refused (Req 12.5); the target is unchanged."""


# =================================================================== values


@dataclass(frozen=True)
class LegalVersions:
    """Accepted (or current) versions of the terms of service and privacy policy (Req 5.4)."""

    terms: str
    privacy: str

    def rows(self) -> tuple[tuple[str, str], ...]:
        return (("terms", self.terms), ("privacy", self.privacy))


@dataclass(frozen=True)
class RegisterOutcome:
    """Response of every accepted sign-up, new or existing address (Req 5.1, 5.5)."""

    status_code: int = 202
    code: str = "check_email"
    message: str = "Thanks. Check your email for the next step."


REGISTER_ACCEPTED = RegisterOutcome()


@dataclass(frozen=True)
class SignedIn:
    """Full Session issued."""

    tokens: TokenPair


@dataclass(frozen=True)
class MfaChallengeRequired:
    """Correct password, MFA enrolled: submit a code for ``challenge_id`` within 5 minutes."""

    challenge_id: str = field(repr=False)
    expires_at: datetime


@dataclass(frozen=True)
class MfaEnrolRequired:
    """Admin / Author without MFA: a restricted ``mfa_enrolment`` Session (Req 17.9)."""

    tokens: TokenPair


SignInResult = SignedIn | MfaChallengeRequired | MfaEnrolRequired


@dataclass(frozen=True)
class Account:
    """The ``users`` columns the Auth_Service reads. Secrets stay out of ``repr``."""

    id: uuid.UUID
    email_hmac: str = field(repr=False)
    password_hash: str = field(repr=False)
    role: str | None
    email_verified_at: datetime | None = None
    is_active: bool = True
    deletion_state: str | None = None
    # The address: AES-256-GCM under the "email" DEK (there is no plaintext column, migration 0011).
    email_ct: bytes | None = field(default=None, repr=False)

    @property
    def can_sign_in(self) -> bool:
        # Pending deletion refuses sign-in too (Req 21.8), not only a completed one.
        return self.is_active and self.deletion_state is None


@dataclass(frozen=True)
class NewAccount:
    """A self sign-up row. ``role`` is always Learner (Req 5.2, 5.3)."""

    id: uuid.UUID
    email_hmac: str = field(repr=False)
    email_ct: bytes = field(repr=False)
    password_hash: str = field(repr=False)
    display_name_ct: bytes | None = field(default=None, repr=False)
    role: str = ROLE_LEARNER


AdminStatus = Literal["changed", "unchanged", "not_found", "last_admin"]


@dataclass(frozen=True)
class AdminChangeResult:
    status: AdminStatus
    previous: str | None = None  # previous role (role change) or "active"/"inactive" (deactivation)


def account_email(account: Account, envelope: Envelope) -> str | None:
    """The account's address (``email_ct`` decrypted); None when it has none (e.g. erased)."""
    if account.email_ct is None:
        return None
    return envelope.decrypt_text(EMAIL_CATEGORY, account.email_ct, aad("users", "email_ct", account.id))


def current_legal_versions(config: AppConfig, today: date | None = None) -> LegalVersions | None:
    """Newest effective ``terms`` and ``privacy`` versions from ``legal.documents`` (None if either is missing)."""
    docs = config.legal.documents or []
    day = today or datetime.now(UTC).date()
    latest: dict[str, Any] = {}
    for doc in docs:
        if doc.type in ("terms", "privacy") and doc.effective_date <= day:
            if doc.type not in latest or doc.effective_date > latest[doc.type].effective_date:
                latest[doc.type] = doc
    if "terms" not in latest or "privacy" not in latest:
        return None
    return LegalVersions(terms=latest["terms"].version, privacy=latest["privacy"].version)


# =================================================================== mail queue


@runtime_checkable
class MailQueue(Protocol):
    """Hands one auth mail job to the worker. ``payload`` holds ``user_id`` (str) and flags only."""

    async def enqueue(self, kind: str, payload: Mapping[str, Any]) -> None: ...


class InMemoryMailQueue:
    """Records jobs (tests). Set ``fail = True`` to simulate a broker outage."""

    def __init__(self) -> None:
        self.jobs: list[tuple[str, dict[str, Any]]] = []
        self.fail = False

    async def enqueue(self, kind: str, payload: Mapping[str, Any]) -> None:
        if self.fail:
            raise ConnectionError("mail queue unavailable")
        self.jobs.append((kind, dict(payload)))

    def kinds(self) -> list[str]:
        return [kind for kind, _ in self.jobs]


# =================================================================== stores


@runtime_checkable
class AccountStore(Protocol):
    """Persistence of accounts. Every method is atomic."""

    async def insert_if_absent(
        self, account: NewAccount, *, legal: Sequence[tuple[str, str]], now: datetime
    ) -> tuple[uuid.UUID, bool]:
        """Insert unless ``email_hmac`` exists; returns (id of the new or existing account, created).

        The legal acceptances are stored with a new account only; an existing one is not touched.
        """
        ...

    async def get(self, user_id: uuid.UUID) -> Account | None: ...

    async def get_by_email_hmac(self, email_hmac: str) -> Account | None: ...

    async def mark_email_verified(self, user_id: uuid.UUID, now: datetime) -> bool:
        """Set ``email_verified_at`` if unset; True when the account exists."""
        ...

    async def set_password_hash(self, user_id: uuid.UUID, password_hash: str) -> bool: ...

    async def change_role(
        self, user_id: uuid.UUID, role: str, *, audit_entry: Callable[[str | None], AuditEntry]
    ) -> AdminChangeResult:
        """Change the role unless it would leave zero active Admins.

        ``audit_entry(previous_role)`` is written in the same transaction as the
        change; if it cannot be written the change is not applied (the error propagates).
        """
        ...

    async def deactivate(
        self, user_id: uuid.UUID, *, now: datetime, audit_entry: Callable[[], AuditEntry]
    ) -> AdminChangeResult:
        """Mark the account deactivated unless it is the last active Admin (entry written atomically)."""
        ...


class InMemoryAccountStore:
    """Dict-backed store (tests, single process).

    ``audit`` is the append function used for the transactional role-change and
    deactivation entries (pass the same sink as the service). It is called
    before the change is applied, so a failing write leaves the account unchanged.
    """

    def __init__(self, *, audit: AuditSink | None = None) -> None:
        self.accounts: dict[uuid.UUID, Account] = {}
        self.display_names: dict[uuid.UUID, bytes | None] = {}
        self.legal: list[tuple[uuid.UUID, str, str, datetime]] = []
        self.deactivated_at: dict[uuid.UUID, datetime] = {}
        self.audit = audit
        self._lock = asyncio.Lock()

    def add(self, account: Account) -> Account:
        """Insert a ready-made account (tests: Admins, Authors)."""
        if any(a.email_hmac == account.email_hmac for a in self.accounts.values()):
            raise ValueError("duplicate email_hmac")
        self.accounts[account.id] = account
        return account

    def _active_admins(self) -> list[Account]:
        return [
            a for a in self.accounts.values()
            if a.role == ROLE_ADMIN and a.is_active and a.deletion_state is None
        ]

    async def _write(self, entry: AuditEntry) -> None:
        if self.audit is None:
            raise RuntimeError("InMemoryAccountStore needs an audit sink for admin changes")
        await self.audit(entry)

    async def insert_if_absent(
        self, account: NewAccount, *, legal: Sequence[tuple[str, str]], now: datetime
    ) -> tuple[uuid.UUID, bool]:
        async with self._lock:
            existing = next((a for a in self.accounts.values() if a.email_hmac == account.email_hmac), None)
            if existing is not None:
                return existing.id, False
            self.accounts[account.id] = Account(
                id=account.id,
                email_hmac=account.email_hmac,
                password_hash=account.password_hash,
                role=account.role,
                email_ct=account.email_ct,
            )
            self.display_names[account.id] = account.display_name_ct
            for doc_type, version in legal:
                self.legal.append((account.id, doc_type, version, now))
            return account.id, True

    async def get(self, user_id: uuid.UUID) -> Account | None:
        return self.accounts.get(user_id)

    async def get_by_email_hmac(self, email_hmac: str) -> Account | None:
        return next((a for a in self.accounts.values() if a.email_hmac == email_hmac), None)

    async def mark_email_verified(self, user_id: uuid.UUID, now: datetime) -> bool:
        async with self._lock:
            account = self.accounts.get(user_id)
            if account is None:
                return False
            if account.email_verified_at is None:
                self.accounts[user_id] = replace(account, email_verified_at=now)
            return True

    async def set_password_hash(self, user_id: uuid.UUID, password_hash: str) -> bool:
        async with self._lock:
            account = self.accounts.get(user_id)
            if account is None:
                return False
            self.accounts[user_id] = replace(account, password_hash=password_hash)
            return True

    async def change_role(
        self, user_id: uuid.UUID, role: str, *, audit_entry: Callable[[str | None], AuditEntry]
    ) -> AdminChangeResult:
        async with self._lock:
            account = self.accounts.get(user_id)
            if account is None:
                return AdminChangeResult("not_found")
            previous = account.role
            if previous == role:
                return AdminChangeResult("unchanged", previous)
            admins = self._active_admins()
            if account in admins and len(admins) <= 1:
                return AdminChangeResult("last_admin", previous)
            await self._write(audit_entry(previous))
            self.accounts[user_id] = replace(account, role=role)
            return AdminChangeResult("changed", previous)

    async def deactivate(
        self, user_id: uuid.UUID, *, now: datetime, audit_entry: Callable[[], AuditEntry]
    ) -> AdminChangeResult:
        async with self._lock:
            account = self.accounts.get(user_id)
            if account is None:
                return AdminChangeResult("not_found")
            if not account.is_active:
                return AdminChangeResult("unchanged", "inactive")
            admins = self._active_admins()
            if account in admins and len(admins) <= 1:
                return AdminChangeResult("last_admin", "active")
            await self._write(audit_entry())
            self.accounts[user_id] = replace(account, is_active=False)
            self.deactivated_at[user_id] = now
            return AdminChangeResult("changed", "active")


class SqlAccountStore:
    """Postgres ``users`` and ``legal_acceptances``; one transaction per call.

    Admin changes lock every active Admin row (ordered by id) before the
    target row, so two concurrent demotions cannot both pass the
    "at least one active Admin" check and cannot deadlock each other. Their
    Audit_Log entry is appended with :class:`~luim.security.audit.AuditLog`
    in the same transaction.
    """

    def __init__(self, sessionmaker: Callable[[], Any] | None = None, *, audit_log: Any = None) -> None:
        self._sessionmaker = sessionmaker
        self._audit_log = audit_log

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from luim.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    def _log(self) -> Any:
        if self._audit_log is None:
            from luim.security.audit import AuditLog

            self._audit_log = AuditLog()
        return self._audit_log

    @staticmethod
    def _tables() -> tuple[Any, Any]:
        from luim.db.tables import LegalAcceptance, User

        return User.__table__, LegalAcceptance.__table__

    @staticmethod
    def _columns(users: Any) -> list[Any]:
        return [
            users.c.id, users.c.email_hmac, users.c.password_hash, users.c.role, users.c.email_verified_at,
            users.c.is_active, users.c.deletion_state, users.c.email_ct,
        ]

    @staticmethod
    def _account(row: Any) -> Account:
        m = row._mapping
        return Account(
            id=m["id"],
            email_hmac=m["email_hmac"] or "",
            password_hash=m["password_hash"],
            role=m["role"],
            email_verified_at=m["email_verified_at"],
            is_active=bool(m["is_active"]),
            deletion_state=m["deletion_state"],
            email_ct=bytes(m["email_ct"]) if m["email_ct"] is not None else None,
        )

    async def insert_if_absent(
        self, account: NewAccount, *, legal: Sequence[tuple[str, str]], now: datetime
    ) -> tuple[uuid.UUID, bool]:
        from sqlalchemy import insert, select
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        users, acceptances = self._tables()
        stmt = (
            pg_insert(users)
            .values(
                id=account.id,
                email_ct=account.email_ct,
                email_hmac=account.email_hmac,
                display_name_ct=account.display_name_ct,
                password_hash=account.password_hash,
                role=account.role,
            )
            .on_conflict_do_nothing(index_elements=[users.c.email_hmac])
            .returning(users.c.id)
        )
        async with self._maker()() as session:
            row = (await session.execute(stmt)).first()
            if row is not None:
                for doc_type, version in legal:
                    await session.execute(
                        insert(acceptances).values(
                            id=uuid.uuid4(), user_id=row[0], doc_type=doc_type, version=version, accepted_at=now
                        )
                    )
                await session.commit()
                return row[0], True
            await session.rollback()
        async with self._maker()() as session:
            existing = (
                await session.execute(select(users.c.id).where(users.c.email_hmac == account.email_hmac))
            ).first()
        if existing is None:  # pragma: no cover - conflict without a matching row
            raise RuntimeError("account insert conflicted but no matching account was found")
        return existing[0], False

    async def _one(self, condition: Any) -> Account | None:
        from sqlalchemy import select

        users, _ = self._tables()
        async with self._maker()() as session:
            row = (await session.execute(select(*self._columns(users)).where(condition))).first()
        return None if row is None else self._account(row)

    async def get(self, user_id: uuid.UUID) -> Account | None:
        users, _ = self._tables()
        return await self._one(users.c.id == user_id)

    async def get_by_email_hmac(self, email_hmac: str) -> Account | None:
        users, _ = self._tables()
        return await self._one(users.c.email_hmac == email_hmac)

    async def mark_email_verified(self, user_id: uuid.UUID, now: datetime) -> bool:
        from sqlalchemy import select, update

        users, _ = self._tables()
        async with self._maker()() as session:
            await session.execute(
                update(users)
                .where(users.c.id == user_id, users.c.email_verified_at.is_(None))
                .values(email_verified_at=now)
            )
            exists = (await session.execute(select(users.c.id).where(users.c.id == user_id))).first()
            await session.commit()
        return exists is not None

    async def set_password_hash(self, user_id: uuid.UUID, password_hash: str) -> bool:
        from sqlalchemy import update

        users, _ = self._tables()
        async with self._maker()() as session:
            result = await session.execute(
                update(users).where(users.c.id == user_id).values(password_hash=password_hash)
            )
            await session.commit()
        return bool(result.rowcount)

    @staticmethod
    async def _lock_admins_then(session: Any, users: Any, user_id: uuid.UUID) -> tuple[Any, int]:
        """Lock active Admin rows (by id), then the target; return (target row, active Admin count)."""
        from sqlalchemy import select

        admins = (
            await session.execute(
                select(users.c.id)
                .where(users.c.role == ROLE_ADMIN, users.c.is_active.is_(True), users.c.deletion_state.is_(None))
                .order_by(users.c.id)
                .with_for_update()
            )
        ).all()
        target = (
            await session.execute(
                select(users.c.id, users.c.role, users.c.is_active, users.c.deletion_state)
                .where(users.c.id == user_id)
                .with_for_update()
            )
        ).first()
        return target, len(admins)

    @staticmethod
    def _is_active_admin(row: Any) -> bool:
        return row.role == ROLE_ADMIN and bool(row.is_active) and row.deletion_state is None

    async def change_role(
        self, user_id: uuid.UUID, role: str, *, audit_entry: Callable[[str | None], AuditEntry]
    ) -> AdminChangeResult:
        from sqlalchemy import update

        users, _ = self._tables()
        async with self._maker()() as session:
            target, admin_count = await self._lock_admins_then(session, users, user_id)
            if target is None:
                await session.rollback()
                return AdminChangeResult("not_found")
            previous = target.role
            if previous == role:
                await session.rollback()
                return AdminChangeResult("unchanged", previous)
            if self._is_active_admin(target) and admin_count <= 1:
                await session.rollback()
                return AdminChangeResult("last_admin", previous)
            await session.execute(update(users).where(users.c.id == user_id).values(role=role))
            await self._log().append(session, audit_entry(previous))  # raises -> rolled back on exit
            await session.commit()
        return AdminChangeResult("changed", previous)

    async def deactivate(
        self, user_id: uuid.UUID, *, now: datetime, audit_entry: Callable[[], AuditEntry]
    ) -> AdminChangeResult:
        from sqlalchemy import update

        users, _ = self._tables()
        async with self._maker()() as session:
            target, admin_count = await self._lock_admins_then(session, users, user_id)
            if target is None:
                await session.rollback()
                return AdminChangeResult("not_found")
            if not target.is_active:
                await session.rollback()
                return AdminChangeResult("unchanged", "inactive")
            if self._is_active_admin(target) and admin_count <= 1:
                await session.rollback()
                return AdminChangeResult("last_admin", "active")
            await session.execute(
                update(users).where(users.c.id == user_id).values(is_active=False, deactivated_at=now)
            )
            await self._log().append(session, audit_entry())
            await session.commit()
        return AdminChangeResult("changed", "active")


# =================================================================== helpers


def _check_email(email: object) -> str | None:
    """Normalised address (trimmed, casefolded) if well formed and at most 254 chars, else None."""
    if not isinstance(email, str):
        return None
    value = normalise_email(email)
    if not value or len(value) > MAX_EMAIL_LENGTH or not value.isprintable() or not _EMAIL_RE.match(value):
        return None
    return value


def _safe_ip(ip: object) -> str | None:
    """Canonical IP text for the Audit_Log, or None (e.g. a test client's ``"testclient"``)."""
    if ip is None:
        return None
    try:
        return str(ipaddress.ip_address(str(ip).strip()))
    except ValueError:
        return None


def _as_uuid(value: object) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    candidate = getattr(value, "user_id", value)  # accepts an Access_Gate Subject
    try:
        return uuid.UUID(str(candidate))
    except (ValueError, TypeError):
        return None


def _check_reason(reason: object) -> str | None:
    if not isinstance(reason, str):
        return None
    text = reason.strip()
    return text if REASON_MIN_LENGTH <= len(text) <= REASON_MAX_LENGTH else None


# =================================================================== service


class AuthService:
    """Account flows over the stores and building blocks (see module docstring).

    ``hasher`` is the argon2 password hasher (``luim.api.auth.PasswordHasher``
    or :class:`luim.accounts.mfa.Argon2Hasher`); hashing runs in a worker
    thread. ``index_key`` defaults to ``LUIM_INDEX_KEY``. ``legal_versions`` is
    the current terms / privacy versions (a value or a callable); when None,
    any non-empty accepted versions are recorded (development without
    ``legal.documents``). ``breach`` is optional (Req 17.2 "where enabled").
    """

    def __init__(
        self,
        accounts: AccountStore,
        *,
        hasher: Hasher,
        tokens: AuthTokens,
        sessions: SessionManager,
        mfa: MfaService,
        lockout: Lockout,
        envelope: Envelope,
        audit: AuditSink,
        mail: MailQueue,
        breach: BreachChecker | None = None,
        index_key: object | None = None,
        legal_versions: LegalVersions | Callable[[], LegalVersions | None] | None = None,
        clock: Clock = _utc_now,
        detector: AnomalyDetector | None = None,
    ) -> None:
        self.accounts = accounts
        self.detector = detector  # failed sign-in counters (Req 23.1); optional
        self.hasher = hasher
        self.tokens = tokens
        self.sessions = sessions
        self.mfa = mfa
        self.lockout = lockout
        self.envelope = envelope
        self.audit = audit
        self.mail = mail
        self.breach = breach
        self.index_key = index_key
        self._legal = legal_versions
        self._clock = clock
        self._dummy_hash: str | None = None
        if sessions.audit is None:
            sessions.audit = audit  # session.* entries (sign-out, revoke-all, refresh reuse)

    # ---------------------------------------------------------------- helpers

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return now.astimezone(UTC)

    def _current_legal(self) -> LegalVersions | None:
        return self._legal() if callable(self._legal) else self._legal

    async def _hash(self, password: str) -> str:
        return await asyncio.to_thread(self.hasher.hash, password)

    async def _verify(self, password_hash: str, password: str) -> bool:
        return await asyncio.to_thread(self.hasher.verify, password_hash, password)

    async def _dummy(self) -> str:
        if self._dummy_hash is None:
            self._dummy_hash = await self._hash(secrets.token_urlsafe(24))
        return self._dummy_hash

    def _email_hmac(self, normalised: str) -> str:
        return blind_index(normalised, self.index_key)

    async def _lookup(self, email: object) -> Account | None:
        normalised = _check_email(email)
        return None if normalised is None else await self.accounts.get_by_email_hmac(self._email_hmac(normalised))

    async def _audit(
        self,
        action: str,
        outcome: Literal["success", "failure"],
        *,
        actor_id: object | None = None,
        target_id: object | None = None,
        ip: object | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        await self.audit(
            AuditEntry(
                action=action,
                outcome=outcome,
                actor_id=str(actor_id) if actor_id is not None else None,
                target_id=str(target_id) if target_id is not None else None,
                source_ip=_safe_ip(ip),
                details=dict(details or {}),
                ts=self._now(),
            )
        )

    async def _enqueue(self, kind: MailKind, user_id: uuid.UUID, **params: Any) -> None:
        """Queue one mail job. Never raises: a broker outage must not change the response."""
        try:
            await self.mail.enqueue(kind, {"user_id": str(user_id), **params})
        except Exception as exc:  # noqa: BLE001
            logger.error("auth mail job %s not queued (%s)", kind, type(exc).__name__)

    async def _issue(
        self, user_id: uuid.UUID, *, kind: str, ip: str | None, ua: str | None, details: Mapping[str, Any]
    ) -> TokenPair:
        """Create a Session and audit the sign-in; the Session is revoked if the entry cannot be written."""
        pair = await self.sessions.create(
            user_id, user_agent=ua[:MAX_USER_AGENT] if ua else None, ip=_safe_ip(ip), kind=kind
        )
        try:
            await self._audit(
                ACTION_SIGN_IN, "success", actor_id=user_id, target_id=user_id, ip=ip,
                details={"session_kind": kind, "session_id": pair.session_id, **details},
            )
        except Exception:
            await self.sessions.store.revoke([pair.session.id], now=self._now(), reason="audit_failed")
            raise
        return pair

    async def _lockout_notice(self, user_id: uuid.UUID, ip: str | None) -> None:
        await self._enqueue("lockout", user_id, lock_minutes=LOCK_SECONDS // 60)
        await self._audit(ACTION_LOCKOUT, "success", target_id=user_id, ip=ip, details={"notice": True})

    def _note_failed_signin(self, user_id: uuid.UUID | None) -> None:
        """Count one failed sign-in for anomaly detection (user id only). Never raises."""
        if self.detector is None:
            return
        try:
            self.detector.record_failed_signin(None if user_id is None else str(user_id))
        except Exception as exc:  # noqa: BLE001 - detection must not change the sign-in outcome
            logger.warning("failed sign-in not counted (%s)", type(exc).__name__)

    async def _count_failure(self, user_id: uuid.UUID, ip: str | None) -> bool:
        """Record a failed attempt toward the lockout; True when the account is now locked."""
        outcome = self.lockout.record_failure(user_id)
        if outcome.send_notice:
            await self._lockout_notice(user_id, ip)
        return outcome.locked

    # ---------------------------------------------------------------- registration

    async def register(
        self,
        email: object,
        password: object,
        display_name: object = None,
        accepted: LegalVersions | None = None,
        ip: str | None = None,
    ) -> RegisterOutcome:
        """Self sign-up (Req 5.1-5.5, 5.8). Raises :class:`RegistrationInvalid` for bad input only."""
        problems: list[FieldProblem] = []
        normalised = _check_email(email)
        if normalised is None:
            problems.append(FieldProblem("email", "email_invalid", EMAIL_INVALID_MESSAGE))
        policy = password_policy.check(password)
        if policy is not None:
            problems.append(FieldProblem("password", policy.code, policy.message))
        name: str | None = None
        if isinstance(display_name, str) and not display_name.strip():
            display_name = None  # optional field left blank
        if display_name is not None:
            # Same rules as PUT /api/me/display-name: trim, NFC, 1-80 code points, no control
            # characters (luim Req 20.2, 20.8).
            rule = display_name_problem(display_name)
            if rule == DISPLAY_NAME_RULE_CONTROL_CHARS:
                problems.append(
                    FieldProblem("display_name", "display_name_control_characters", DISPLAY_NAME_CONTROL_MESSAGE)
                )
            elif rule is not None or not isinstance(display_name, str):
                problems.append(FieldProblem("display_name", "display_name_length", DISPLAY_NAME_MESSAGE))
            else:
                name = normalise_display_name(display_name)
        if not self._legal_ok(accepted):
            problems.append(FieldProblem("legal", "terms_acceptance_required", LEGAL_REQUIRED_MESSAGE))
        if not problems and self.breach is not None:
            result = await self.breach.check(str(password))
            if result.breached:
                problems.append(FieldProblem("password", result.code or "password_breached", result.message or ""))
        if problems:
            raise RegistrationInvalid(problems)
        assert normalised is not None and isinstance(password, str) and accepted is not None

        # Same work whether or not the address exists: one hash, one insert attempt, one job.
        password_hash = await self._hash(password)
        user_id = uuid.uuid4()
        new = NewAccount(
            id=user_id,
            email_hmac=self._email_hmac(normalised),
            email_ct=self.envelope.encrypt(EMAIL_CATEGORY, normalised, aad("users", "email_ct", user_id)),
            password_hash=password_hash,
            display_name_ct=(
                self.envelope.encrypt(PROFILE_CATEGORY, name, aad("users", "display_name_ct", user_id))
                if name is not None
                else None
            ),
        )
        target, created = await self.accounts.insert_if_absent(new, legal=accepted.rows(), now=self._now())
        await self._enqueue("registration", target, new_account=created)
        # Accepted versions are in legal_acceptances; the entry only says whether an account was created.
        await self._audit(
            ACTION_REGISTER, "success",
            actor_id=target if created else None, target_id=target, ip=ip, details={"new_account": created},
        )
        return REGISTER_ACCEPTED

    def _legal_ok(self, accepted: object) -> bool:
        if not isinstance(accepted, LegalVersions):
            return False
        for version in (accepted.terms, accepted.privacy):
            if not isinstance(version, str) or not version.strip() or len(version) > MAX_LEGAL_VERSION_LENGTH:
                return False
        current = self._current_legal()
        return current is None or (accepted.terms == current.terms and accepted.privacy == current.privacy)

    # ---------------------------------------------------------------- verification / reset

    async def verify_email(self, token: object, ip: str | None = None) -> None:
        """Mark the address verified (Req 6.8). Raises :class:`LinkInvalid` for every bad link."""
        user_id = await self.tokens.consume("verify", token)
        await self.accounts.mark_email_verified(user_id, self._now())
        await self._audit(ACTION_EMAIL_VERIFIED, "success", actor_id=user_id, target_id=user_id, ip=ip)

    async def resend_verification(self, email: object, ip: str | None = None) -> None:
        """Queue a new verification link for an unverified account; same result for any address (Req 6.1, 6.6)."""
        account = await self._lookup(email)
        queued = (
            account is not None and account.can_sign_in and account.deletion_state is None
            and account.email_verified_at is None
        )
        if queued and account is not None:
            await self._enqueue("verification", account.id)
        await self._audit(
            ACTION_VERIFICATION_RESEND, "success", target_id=account.id if account else None, ip=ip,
            details={"queued": queued},
        )

    async def request_password_reset(self, email: object, ip: str | None = None) -> None:
        """Queue a reset link for an existing account; same result for any address (Req 6.4)."""
        account = await self._lookup(email)
        queued = account is not None and account.can_sign_in and account.deletion_state is None
        if queued and account is not None:
            await self._enqueue("reset", account.id)
        await self._audit(
            ACTION_RESET_REQUESTED, "success", target_id=account.id if account else None, ip=ip,
            details={"queued": queued},
        )

    async def reset_password(self, token: object, new_password: object, ip: str | None = None) -> None:
        """Complete a reset (Req 6.9, 6.10): check token, policy, breach, then use the token.

        Raises :class:`LinkInvalid` or :class:`PasswordRejected`; on either the
        token stays as it was and the password is unchanged.
        """
        user_id = await self.tokens.check("reset", token)
        problem = password_policy.check(new_password)
        if problem is not None:
            raise PasswordRejected(problem.message, code=problem.code)
        assert isinstance(new_password, str)
        if self.breach is not None:
            result = await self.breach.check(new_password)
            if result.breached:
                raise PasswordRejected(result.message or "", code=result.code or "password_breached")
        account = await self.accounts.get(user_id)
        if account is None or not account.can_sign_in:
            raise LinkInvalid()
        password_hash = await self._hash(new_password)
        user_id = await self.tokens.consume("reset", token)  # single use; supersedes the others
        await self.accounts.set_password_hash(user_id, password_hash)
        await self.security_event(user_id, SECURITY_EVENT_PASSWORD_RESET, actor_id=user_id, ip=ip)
        await self._enqueue("password_changed", user_id)
        await self._audit(ACTION_PASSWORD_RESET, "success", actor_id=user_id, target_id=user_id, ip=ip)

    # ---------------------------------------------------------------- sign-in

    async def sign_in(
        self, email: object, password: object, ip: str | None = None, ua: str | None = None
    ) -> SignInResult:
        """Password sign-in (Req 17.6, 17.8-17.10, 13.4). Every failure raises :class:`SignInFailed`."""
        submitted = password if isinstance(password, str) and len(password) <= MAX_PASSWORD_INPUT else ""
        account = await self._lookup(email)
        if account is None:
            await self._verify(await self._dummy(), submitted)  # same argon2 cost as a known address
            self._note_failed_signin(None)
            await self._audit(ACTION_SIGN_IN, "failure", ip=ip, details={"reason": "unknown_account"})
            raise SignInFailed()

        uid = account.id
        password_ok = await self._verify(account.password_hash, submitted)
        if self.lockout.is_locked(uid):
            self._note_failed_signin(uid)
            await self._audit(ACTION_SIGN_IN, "failure", target_id=uid, ip=ip, details={"reason": "locked"})
            raise SignInFailed()
        if not account.can_sign_in:
            self._note_failed_signin(uid)
            await self._audit(ACTION_SIGN_IN, "failure", target_id=uid, ip=ip, details={"reason": "deactivated"})
            raise SignInFailed()
        if not password_ok:
            self._note_failed_signin(uid)
            locked = await self._count_failure(uid, ip)
            await self._audit(
                ACTION_SIGN_IN, "failure", target_id=uid, ip=ip,
                details={"reason": "wrong_password", "locked": locked},
            )
            raise SignInFailed()

        if await self.mfa.is_enabled(uid):
            challenge = self.mfa.start_challenge(uid, meta={"ua": (ua or "")[:MAX_USER_AGENT]})
            await self._audit(
                ACTION_SIGN_IN, "success", actor_id=uid, target_id=uid, ip=ip,
                details={"stage": "password", "next": "mfa_challenge"},
            )
            return MfaChallengeRequired(challenge.id, datetime.fromtimestamp(challenge.expires_at, UTC))

        self.lockout.record_success(uid)
        if needs_enrolment(account.role, False):
            pair = await self._issue(uid, kind="mfa_enrolment", ip=ip, ua=ua, details={"next": "mfa_enrolment"})
            return MfaEnrolRequired(pair)
        return SignedIn(await self._issue(uid, kind="full", ip=ip, ua=ua, details={}))

    async def complete_mfa(
        self, challenge_id: object, code: object, ip: str | None = None, ua: str | None = None
    ) -> TokenPair:
        """Second factor (Req 17.10). Invalid codes count toward the lockout (Req 17.6).

        Raises :class:`MfaCodeInvalid` (one message for every cause).
        """
        pending = self.mfa.challenges.get(challenge_id) if self.mfa.challenges is not None else None
        if pending is not None and self.lockout.is_locked(pending.user_id):
            await self._audit(
                ACTION_MFA_CHALLENGE, "failure", target_id=pending.user_id, ip=ip, details={"reason": "locked"}
            )
            raise MfaCodeInvalid(pending.user_id)
        try:
            challenge, method = await self.mfa.complete_challenge(challenge_id, code)
        except MfaCodeInvalid as exc:
            self._note_failed_signin(exc.user_id)
            if exc.user_id is None:
                await self._audit(ACTION_MFA_CHALLENGE, "failure", ip=ip, details={"reason": "unknown_challenge"})
            else:
                locked = await self._count_failure(exc.user_id, ip)
                await self._audit(
                    ACTION_MFA_CHALLENGE, "failure", target_id=exc.user_id, ip=ip,
                    details={"reason": "invalid_code", "locked": locked},
                )
            raise

        uid = challenge.user_id
        account = await self.accounts.get(uid)
        if account is None or not account.can_sign_in:
            await self._audit(ACTION_MFA_CHALLENGE, "failure", target_id=uid, ip=ip, details={"reason": "deactivated"})
            raise MfaCodeInvalid(uid)
        self.lockout.record_success(uid)
        if method == "recovery":
            await self._audit(ACTION_RECOVERY_CODE_USED, "success", actor_id=uid, target_id=uid, ip=ip)
        await self._audit(ACTION_MFA_CHALLENGE, "success", actor_id=uid, target_id=uid, ip=ip, details={"method": method})
        return await self._issue(
            uid, kind="full", ip=ip, ua=ua or challenge.meta.get("ua") or None, details={"stage": "mfa", "method": method}
        )

    # ---------------------------------------------------------------- sessions

    async def refresh(self, refresh_token: object, ip: str | None = None) -> TokenPair:
        """Rotate a refresh token (Req 18.2, 18.3, 18.11). Raises :class:`RefreshRejected`."""
        return await self.sessions.refresh(refresh_token, source_ip=_safe_ip(ip))

    async def sign_out(
        self, session_id: object, *, user_id: object | None = None, ip: str | None = None
    ) -> RevocationResult:
        """Revoke one Session (Req 18.4); audited by the SessionManager as ``session.signed_out``."""
        return await self.sessions.sign_out(session_id, user_id=user_id, source_ip=_safe_ip(ip))

    async def security_event(
        self, user_id: object, kind: str, actor_id: object | None = None, ip: str | None = None
    ) -> RevocationResult:
        """Bump ``security_epoch``, revoke every Session and audit the event (Req 18.5)."""
        uid = _as_uuid(user_id)
        if uid is None:
            raise ValueError("user_id is not a valid UUID")
        actor = str(actor_id) if actor_id is not None else str(uid)
        result = await self.sessions.revoke_all(uid, reason=kind, actor_id=actor, source_ip=_safe_ip(ip))
        await self._audit(
            ACTION_SECURITY_EVENT, "success", actor_id=actor, target_id=uid, ip=ip,
            details={
                "kind": kind,
                "security_epoch": result.epoch,
                "revoked_sessions": len(result.session_ids),
                "propagated": result.propagated,
            },
        )
        return result

    async def on_mfa_security_event(self, user_id: uuid.UUID, kind: str) -> None:
        """``MfaService(on_security_event=...)`` hook (MFA turned off, Req 17.4)."""
        await self.security_event(user_id, kind or SECURITY_EVENT_MFA_DISABLED)

    # ---------------------------------------------------------------- admin actions

    async def _require_admin(self, admin: object, action: str, target: uuid.UUID | None, ip: str | None) -> uuid.UUID:
        admin_id = _as_uuid(admin)
        account = await self.accounts.get(admin_id) if admin_id is not None else None
        if account is None or account.role != ROLE_ADMIN or not account.can_sign_in:
            await self._audit(action, "failure", actor_id=admin_id, target_id=target, ip=ip, details={"reason": "forbidden"})
            raise AdminActionRejected("Only an Admin can do this.", code="forbidden", status=403)
        return account.id

    async def _reject(
        self, action: str, admin_id: uuid.UUID, target: uuid.UUID | None, ip: str | None,
        code: str, message: str, status: int, **details: Any,
    ) -> AdminActionRejected:
        await self._audit(action, "failure", actor_id=admin_id, target_id=target, ip=ip, details={"reason": code, **details})
        return AdminActionRejected(message, code=code, status=status)

    async def create_user_by_admin(
        self,
        admin: object,
        email: object,
        password: object,
        role: object,
        reason: object,
        ip: str | None = None,
    ) -> uuid.UUID:
        """Create a regular user or Admin at an Admin's request.

        The account remains unverified and receives the normal registration mail. The
        new Admin role is therefore still subject to the existing MFA enrolment gate.
        """
        admin_id = await self._require_admin(admin, ACTION_ADMIN_USER_CREATE, None, ip)
        normalised = _check_email(email)
        new_role = ROLE_ALIASES.get(role) if isinstance(role, str) else None
        reason_text = _check_reason(reason)
        password_problem = password_policy.check(password)
        if normalised is None or new_role not in (ROLE_LEARNER, ROLE_ADMIN) or reason_text is None or password_problem is not None:
            raise await self._reject(
                ACTION_ADMIN_USER_CREATE, admin_id, None, ip, "validation_failed", "The user details are invalid.", 422
            )
        if _EMAIL_IN_TEXT.search(reason_text):
            raise await self._reject(
                ACTION_ADMIN_USER_CREATE, admin_id, None, ip, "reason_contains_email",
                "The reason must not contain an email address.", 422,
            )
        assert isinstance(password, str)
        if self.breach is not None:
            result = await self.breach.check(password)
            if result.breached:
                raise await self._reject(
                    ACTION_ADMIN_USER_CREATE, admin_id, None, ip, "password_breached",
                    result.message or "Choose a different password.", 422,
                )
        password_hash = await self._hash(password)
        user_id = uuid.uuid4()
        new = NewAccount(
            id=user_id,
            email_hmac=self._email_hmac(normalised),
            email_ct=self.envelope.encrypt(EMAIL_CATEGORY, normalised, aad("users", "email_ct", user_id)),
            password_hash=password_hash,
            role=new_role,
        )
        legal = self._current_legal() or LegalVersions("admin-created", "admin-created")
        target, created = await self.accounts.insert_if_absent(new, legal=legal.rows(), now=self._now())
        if not created:
            raise await self._reject(
                ACTION_ADMIN_USER_CREATE, admin_id, target, ip, "email_exists",
                "An account with this email address already exists.", 409,
            )
        await self._enqueue("registration", target, new_account=True, created_by_admin=True)
        await self._audit(
            ACTION_ADMIN_USER_CREATE, "success", actor_id=admin_id, target_id=target, ip=ip,
            details={"role": new_role, "reason": reason_text},
        )
        return target

    async def change_role(
        self, admin: object, user_id: object, role: object, reason: object = None, ip: str | None = None
    ) -> AdminChangeResult:
        """Admin role change (Req 12.4, 12.5): audited atomically, then a Security_Event."""
        target = _as_uuid(user_id)
        admin_id = await self._require_admin(admin, ACTION_ROLE_CHANGE, target, ip)
        if target is None:
            raise await self._reject(ACTION_ROLE_CHANGE, admin_id, None, ip, "not_found", "User not found.", 404)
        new_role = ROLE_ALIASES.get(role) if isinstance(role, str) else None
        if new_role is None:
            raise await self._reject(
                ACTION_ROLE_CHANGE, admin_id, target, ip, "invalid_role", "The role must be Learner, Author or Admin.", 422
            )
        text = _check_reason(reason)
        if text is None:
            raise await self._reject(
                ACTION_ROLE_CHANGE, admin_id, target, ip, "reason_invalid",
                f"Give a reason of {REASON_MIN_LENGTH} to {REASON_MAX_LENGTH} characters.", 422,
            )
        now = self._now()

        def entry(previous: str | None) -> AuditEntry:
            return AuditEntry(
                action=ACTION_ROLE_CHANGE, outcome="success", actor_id=str(admin_id), target_id=str(target),
                source_ip=_safe_ip(ip), ts=now,
                details={"previous_role": previous, "new_role": new_role, "reason": text},
            )

        try:
            result = await self.accounts.change_role(target, new_role, audit_entry=entry)
        except AuditEntryError:
            raise await self._reject(
                ACTION_ROLE_CHANGE, admin_id, target, ip, "reason_invalid",
                "The reason must not contain an email address.", 422,
            ) from None
        if result.status == "not_found":
            raise await self._reject(ACTION_ROLE_CHANGE, admin_id, target, ip, "not_found", "User not found.", 404)
        if result.status == "last_admin":
            raise await self._reject(
                ACTION_ROLE_CHANGE, admin_id, target, ip, "last_admin",
                "This change would leave the platform with no active Admin.", 409,
            )
        if result.status == "unchanged":
            await self._audit(
                ACTION_ROLE_CHANGE, "success", actor_id=admin_id, target_id=target, ip=ip,
                details={"previous_role": result.previous, "new_role": new_role, "unchanged": True},
            )
            return result
        await self.security_event(target, SECURITY_EVENT_ROLE_CHANGED, actor_id=admin_id, ip=ip)
        return result

    async def deactivate(
        self, admin: object, user_id: object, reason: object, ip: str | None = None
    ) -> AdminChangeResult:
        """Deactivate an account (Req 13.4, 13.7): audited atomically, then a Security_Event. Data is kept.

        Refused for the Admin's own account and for the last active Admin.
        """
        target = _as_uuid(user_id)
        admin_id = await self._require_admin(admin, ACTION_DEACTIVATE, target, ip)
        if target is None:
            raise await self._reject(ACTION_DEACTIVATE, admin_id, None, ip, "not_found", "User not found.", 404)
        if target == admin_id:  # Req 13.7: an Admin cannot deactivate their own account
            raise await self._reject(
                ACTION_DEACTIVATE, admin_id, target, ip, "self_deactivation",
                "You cannot deactivate your own account.", 409,
            )
        text = _check_reason(reason)
        if text is None:
            raise await self._reject(
                ACTION_DEACTIVATE, admin_id, target, ip, "reason_invalid",
                f"Give a reason of {REASON_MIN_LENGTH} to {REASON_MAX_LENGTH} characters.", 422,
            )
        now = self._now()

        def entry() -> AuditEntry:
            return AuditEntry(
                action=ACTION_DEACTIVATE, outcome="success", actor_id=str(admin_id), target_id=str(target),
                source_ip=_safe_ip(ip), ts=now, details={"previous": "active", "new": "inactive", "reason": text},
            )

        try:
            result = await self.accounts.deactivate(target, now=now, audit_entry=entry)
        except AuditEntryError:
            raise await self._reject(
                ACTION_DEACTIVATE, admin_id, target, ip, "reason_invalid",
                "The reason must not contain an email address.", 422,
            ) from None
        if result.status == "not_found":
            raise await self._reject(ACTION_DEACTIVATE, admin_id, target, ip, "not_found", "User not found.", 404)
        if result.status == "last_admin":
            raise await self._reject(
                ACTION_DEACTIVATE, admin_id, target, ip, "last_admin",
                "This change would leave the platform with no active Admin.", 409,
            )
        if result.status == "unchanged":
            await self._audit(
                ACTION_DEACTIVATE, "success", actor_id=admin_id, target_id=target, ip=ip, details={"unchanged": True}
            )
            return result
        await self.security_event(target, SECURITY_EVENT_DEACTIVATED, actor_id=admin_id, ip=ip)
        return result
