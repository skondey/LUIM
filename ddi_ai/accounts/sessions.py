"""Server-side Sessions with rotating refresh tokens (Req 6.10, 15.7, 18.1-18.5, 18.7, 18.8, 18.10, 18.11).

Model (design: Sessions)
    ``auth_sessions`` holds one row per Session: user, refresh-token family,
    kind (``full`` or ``mfa_enrolment``), creation, last-used and absolute expiry
    times, revocation, device family and approximate location. It never holds
    an IP address (Req 15.7). ``refresh_tokens`` holds SHA-256 hashes of opaque
    refresh tokens (``secrets.token_urlsafe(32)``, 256 bits); the plaintext only
    exists in :class:`TokenPair` (hidden from ``repr``) and the cookie.

Lifetimes (Req 18.10)
    Absolute lifetime at most 7 days from sign-in, idle timeout at most 24 hours
    since the last successful refresh (longer configured values are clamped with
    a warning). A refresh token expires at ``min(issued + idle, absolute expiry)``,
    so rotation never extends the absolute expiry (Req 18.2). A Session is live
    while ``now < absolute_expires_at`` and ``now < last_used_at + idle``.

Rotation (Req 18.2, 18.3, 18.11)
    One conditional ``UPDATE refresh_tokens SET used_at = now WHERE token_hash
    = :h AND used_at IS NULL AND expires_at > now AND <Session live> RETURNING
    session_id``. Only one of any number of concurrent callers wins. A known hash
    that was already used is *reuse*: every Session of the family is revoked,
    their ``sid_revoked`` keys are set, an Audit_Log entry is written and the
    anomaly hook (Req 23.1, every occurrence) is called. Every rejection raises
    the same :class:`RefreshRejected` (code ``signin_required``); its ``reason``
    is for logs and tests only. Callers clear the cookie on it.

Revocation propagation (Req 18.4, 18.5, 18.8)
    After the database commit, a :class:`RevocationPublisher` sets
    ``sid_revoked:{sid}`` (TTL = access-token TTL) for each revoked Session and,
    for :meth:`SessionManager.revoke_all`, raises ``user_epoch:{uid}`` to the new
    ``users.security_epoch`` (never lowering it). The Access_Gate
    (:mod:`ddi_ai.access.gate`) reads both keys on every request. A publish
    failure is retried once, logged and reported as ``propagated=False``; the
    database revocation stands either way.

Audit and anomaly hooks
    ``audit`` receives :class:`ddi_ai.security.audit.AuditEntry` values (pass
    ``AuditLog``/``InMemoryAuditStore`` ``append`` through a small adapter);
    ``on_reuse`` receives :class:`RefreshReuseDetected`. Hook failures are logged
    and never undo a revocation (failing safe: a Session stays revoked).

Stores: :class:`SqlSessionStore` (Postgres, one transaction per call) and
:class:`InMemorySessionStore` (tests, single process). SQLAlchemy is imported
lazily.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import re
import threading
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from ddi_ai.access.gate import (
    DEFAULT_EPOCH_TTL_SECONDS,
    RevocationCacheError,
    sid_revoked_key,
    user_epoch_key,
)
from ddi_ai.accounts.device import GeoLocator, describe_device
from ddi_ai.accounts.tokens import hash_token, new_token

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.access.gate import InMemoryRevocationCache
    from ddi_ai.config.schema import AppConfig

__all__ = [
    "MAX_ABSOLUTE_TTL",
    "MAX_IDLE_TTL",
    "REASON_REFRESH_REUSE",
    "REASON_SECURITY_EVENT",
    "REASON_SIGN_OUT",
    "REASON_USER_REVOKED",
    "SESSION_KINDS",
    "SIGNIN_REQUIRED",
    "AccessIssuer",
    "CacheRevocationPublisher",
    "InMemorySessionStore",
    "RedisRevocationPublisher",
    "RefreshRejected",
    "RefreshReuseDetected",
    "RevocationPublisher",
    "RevocationResult",
    "RotateOutcome",
    "SessionAccessDenied",
    "SessionManager",
    "SessionRecord",
    "SessionStore",
    "SessionView",
    "SqlSessionStore",
    "TokenPair",
]

logger = logging.getLogger(__name__)

# Must match ``ddi_ai.db.tables.AUTH_SESSION_KINDS``.
SESSION_KINDS: tuple[str, ...] = ("full", "mfa_enrolment")
MAX_ABSOLUTE_TTL = timedelta(days=7)
MAX_IDLE_TTL = timedelta(hours=24)
MAX_REFRESH_TOKEN_LENGTH = 256  # token_urlsafe(32) is 43 chars

SIGNIN_REQUIRED = "signin_required"
SIGNIN_REQUIRED_MESSAGE = "Your session has ended. Sign in again."
SESSION_FORBIDDEN = "forbidden"

REASON_SIGN_OUT = "sign_out"
REASON_USER_REVOKED = "user_revoked"
REASON_REFRESH_REUSE = "refresh_reuse"
REASON_SECURITY_EVENT = "security_event"
REASON_EMERGENCY_REVOKE_ALL = "emergency_revoke_all"
_REASON_RE = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")  # auth_sessions.revoke_reason is VARCHAR(64)

ACTION_REFRESH_REUSE = "session.refresh_reuse"
ACTION_SIGNED_OUT = "session.signed_out"
ACTION_REVOKED = "session.revoked"
ACTION_REVOKED_ALL = "session.revoked_all"

RotateStatus = Literal["rotated", "reused", "invalid", "unknown"]
RejectReason = Literal["malformed", "unknown", "reused", "invalid"]


def _utc_now() -> datetime:
    return datetime.now(UTC)


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _as_uuid(value: object, name: str = "id") -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise ValueError(f"{name} is not a valid UUID") from None


def _try_uuid(value: object) -> uuid.UUID | None:
    try:
        return _as_uuid(value)
    except ValueError:
        return None


# ================================================================== errors


class RefreshRejected(Exception):
    """The one error for every refused refresh (Req 18.3, 18.11): the user must sign in again.

    ``reason`` (``malformed``, ``unknown``, ``reused``, ``invalid``) is for logs
    and tests; responses must use only :attr:`code` and the generic message.
    """

    code = SIGNIN_REQUIRED

    def __init__(self, reason: RejectReason) -> None:
        super().__init__(SIGNIN_REQUIRED_MESSAGE)
        self.reason = reason


class SessionAccessDenied(Exception):
    """The Session does not exist or belongs to another user (Req 18.9). Identical for both."""

    code = SESSION_FORBIDDEN

    def __init__(self) -> None:
        super().__init__("You can only manage your own sessions.")


# ================================================================== values


@dataclass(frozen=True)
class SessionRecord:
    """One ``auth_sessions`` row. There is no IP field on purpose (Req 15.7)."""

    id: uuid.UUID
    user_id: uuid.UUID
    family_id: uuid.UUID
    kind: str
    created_at: datetime
    last_used_at: datetime
    absolute_expires_at: datetime
    revoked_at: datetime | None = None
    revoke_reason: str | None = None
    device: str | None = None
    approx_location: str | None = None

    def is_live(self, now: datetime, idle: timedelta) -> bool:
        return self.revoked_at is None and now < self.absolute_expires_at and now < self.last_used_at + idle


@dataclass(frozen=True)
class SessionView:
    """One entry of the user's session list (Req 18.7)."""

    id: str
    device: str | None
    approx_location: str | None
    created_at: datetime
    last_used_at: datetime
    current: bool


@dataclass(frozen=True)
class TokenPair:
    """Result of sign-in and refresh. The tokens never appear in ``repr``."""

    session: SessionRecord
    access_expires_at: datetime
    refresh_expires_at: datetime  # cookie expiry
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)

    @property
    def session_id(self) -> str:
        return str(self.session.id)


@dataclass(frozen=True)
class RotateOutcome:
    """Store result of :meth:`SessionStore.rotate`.

    ``rotated``: the presented token is now used, the Session's ``last_used_at``
    is ``now`` and a new token (expiring at ``refresh_expires_at``) was stored;
    ``epoch`` is the user's ``security_epoch``. ``reused``: the token had been
    used before. ``invalid``: unused but expired, or its Session is revoked,
    idle or past its absolute expiry. ``unknown``: no such hash. ``session`` is
    set for every status except ``unknown``.
    """

    status: RotateStatus
    session: SessionRecord | None = None
    epoch: int | None = None
    refresh_expires_at: datetime | None = None


@dataclass(frozen=True)
class RevocationResult:
    """Newly revoked Session ids, the new epoch (``revoke_all`` only) and whether Redis was updated."""

    session_ids: tuple[str, ...]
    epoch: int | None = None
    propagated: bool = False


@dataclass(frozen=True)
class RefreshReuseDetected:
    """Anomaly hook payload (Req 18.3, 23.1)."""

    user_id: str
    session_id: str
    family_id: str
    revoked_session_ids: tuple[str, ...]
    detected_at: datetime


# ================================================================== collaborators


@runtime_checkable
class AccessIssuer(Protocol):
    """What the manager needs from :class:`ddi_ai.accounts.jwt_keys.JwtKeyring`."""

    access_ttl: timedelta

    def issue_access(self, user_id: str, session_id: str, epoch: int) -> str: ...

    async def ensure_fresh(self) -> None: ...


class RevocationPublisher(Protocol):
    """Writes the Redis keys the Access_Gate reads. Called after the database commit."""

    async def publish(
        self,
        *,
        session_ids: Sequence[str],
        sid_ttl_seconds: int,
        user_id: str | None = None,
        epoch: int | None = None,
    ) -> None:
        """Set ``sid_revoked:{sid}`` for each id; raise ``user_epoch:{user_id}`` to ``epoch`` if given."""
        ...


# KEYS[1] user_epoch key; ARGV: epoch, ttl seconds. Never lowers a newer value.
_EPOCH_MAX_SCRIPT = """
local cur = redis.call('GET', KEYS[1])
if (not cur) or tonumber(cur) < tonumber(ARGV[1]) then
  redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
  return 1
end
return 0
"""


class RedisRevocationPublisher:
    """:class:`RevocationPublisher` over the synchronous ``redis`` client (run in a thread)."""

    def __init__(
        self,
        client: Any = None,
        *,
        url: str | None = None,
        socket_timeout: float = 0.5,
        epoch_ttl_seconds: int = DEFAULT_EPOCH_TTL_SECONDS,
    ) -> None:
        if (client is None) == (url is None):
            raise ValueError("pass exactly one of client or url")
        if client is None:
            import redis as redis_lib

            client = redis_lib.Redis.from_url(
                url, socket_timeout=socket_timeout, socket_connect_timeout=socket_timeout
            )
        self._client = client
        self.epoch_ttl_seconds = int(epoch_ttl_seconds)
        self._epoch_script: Any = client.register_script(_EPOCH_MAX_SCRIPT)

    def _publish_sync(
        self, session_ids: Sequence[str], sid_ttl_seconds: int, user_id: str | None, epoch: int | None
    ) -> None:
        if user_id is not None and epoch is not None:
            self._epoch_script(keys=[user_epoch_key(user_id)], args=[int(epoch), self.epoch_ttl_seconds])
        if session_ids:
            pipe = self._client.pipeline(transaction=False)
            for sid in session_ids:
                pipe.set(sid_revoked_key(sid), "1", ex=int(sid_ttl_seconds))
            pipe.execute()

    async def publish(
        self,
        *,
        session_ids: Sequence[str],
        sid_ttl_seconds: int,
        user_id: str | None = None,
        epoch: int | None = None,
    ) -> None:
        await asyncio.to_thread(self._publish_sync, list(session_ids), sid_ttl_seconds, user_id, epoch)


class CacheRevocationPublisher:
    """:class:`RevocationPublisher` writing an :class:`~ddi_ai.access.gate.InMemoryRevocationCache` (tests, dev)."""

    def __init__(self, cache: InMemoryRevocationCache) -> None:
        self.cache = cache

    async def publish(
        self,
        *,
        session_ids: Sequence[str],
        sid_ttl_seconds: int,
        user_id: str | None = None,
        epoch: int | None = None,
    ) -> None:
        if not self.cache.available:
            raise RevocationCacheError("cache unavailable")
        if user_id is not None and epoch is not None:
            self.cache.bump_epoch(user_id, max(int(epoch), self.cache.epochs.get(user_id, int(epoch))))
        for sid in session_ids:
            self.cache.revoke_session(sid)


# ================================================================== stores


@runtime_checkable
class SessionStore(Protocol):
    """Persistence for Sessions and hashed refresh tokens. Every method is atomic."""

    async def create(self, record: SessionRecord, *, token_hash: str, token_expires_at: datetime) -> int | None:
        """Insert the Session and its first refresh token; return the user's epoch (None: unknown user)."""
        ...

    async def get(self, session_id: uuid.UUID) -> SessionRecord | None: ...

    async def list_active(self, user_id: uuid.UUID, *, now: datetime, idle: timedelta) -> list[SessionRecord]:
        """The user's live Sessions, most recently used first."""
        ...

    async def rotate(
        self, *, token_hash: str, new_token_hash: str, now: datetime, idle: timedelta
    ) -> RotateOutcome: ...

    async def revoke(self, session_ids: Iterable[uuid.UUID], *, now: datetime, reason: str) -> list[uuid.UUID]:
        """Revoke the not-yet-revoked Sessions among ``session_ids``; return those revoked now."""
        ...

    async def revoke_family(self, family_id: uuid.UUID, *, now: datetime, reason: str) -> list[uuid.UUID]: ...

    async def revoke_all(
        self, user_id: uuid.UUID, *, now: datetime, reason: str
    ) -> tuple[int, list[uuid.UUID]] | None:
        """Bump ``security_epoch`` and revoke every Session of the user; (new epoch, revoked ids) or None."""
        ...

    async def revoke_everything(self, *, now: datetime, reason: str) -> tuple[int, list[uuid.UUID]]:
        """Emergency revoke-all (Req 23.2): bump every user's epoch and revoke every Session.

        Returns (users whose epoch was bumped, Session ids revoked now), in one transaction.
        """
        ...


@dataclass
class _TokenRow:
    session_id: uuid.UUID
    expires_at: datetime
    created_at: datetime
    used_at: datetime | None = None


class InMemorySessionStore:
    """Dict-backed store with the same semantics as :class:`SqlSessionStore` (single process).

    Users are implicit: an unknown user starts at epoch 0 (``epochs`` can be pre-set).
    """

    def __init__(self) -> None:
        self.sessions: dict[uuid.UUID, SessionRecord] = {}
        self.tokens: dict[str, _TokenRow] = {}  # keyed by token_hash, unique like the table
        self.epochs: dict[uuid.UUID, int] = {}
        self._lock = threading.Lock()

    async def create(self, record: SessionRecord, *, token_hash: str, token_expires_at: datetime) -> int | None:
        with self._lock:
            if record.id in self.sessions or token_hash in self.tokens:
                raise ValueError("duplicate session id or token hash")
            self.sessions[record.id] = record
            self.tokens[token_hash] = _TokenRow(record.id, token_expires_at, record.created_at)
            return self.epochs.setdefault(record.user_id, 0)

    async def get(self, session_id: uuid.UUID) -> SessionRecord | None:
        with self._lock:
            return self.sessions.get(session_id)

    async def list_active(self, user_id: uuid.UUID, *, now: datetime, idle: timedelta) -> list[SessionRecord]:
        with self._lock:
            live = [s for s in self.sessions.values() if s.user_id == user_id and s.is_live(now, idle)]
        return sorted(live, key=lambda s: s.last_used_at, reverse=True)

    async def rotate(
        self, *, token_hash: str, new_token_hash: str, now: datetime, idle: timedelta
    ) -> RotateOutcome:
        with self._lock:
            token = self.tokens.get(token_hash)
            if token is None:
                return RotateOutcome("unknown")
            record = self.sessions[token.session_id]
            if token.used_at is not None:
                return RotateOutcome("reused", record)
            if not (now < token.expires_at and record.is_live(now, idle)):
                return RotateOutcome("invalid", record)
            if new_token_hash in self.tokens:
                raise ValueError("duplicate token hash")
            token.used_at = now
            record = replace(record, last_used_at=now)
            self.sessions[record.id] = record
            expires_at = min(now + idle, record.absolute_expires_at)
            self.tokens[new_token_hash] = _TokenRow(record.id, expires_at, now)
            return RotateOutcome("rotated", record, self.epochs.setdefault(record.user_id, 0), expires_at)

    def _revoke_locked(self, ids: Iterable[uuid.UUID], now: datetime, reason: str) -> list[uuid.UUID]:
        revoked: list[uuid.UUID] = []
        for sid in ids:
            record = self.sessions.get(sid)
            if record is not None and record.revoked_at is None:
                self.sessions[sid] = replace(record, revoked_at=now, revoke_reason=reason)
                revoked.append(sid)
        return revoked

    async def revoke(self, session_ids: Iterable[uuid.UUID], *, now: datetime, reason: str) -> list[uuid.UUID]:
        with self._lock:
            return self._revoke_locked(list(dict.fromkeys(session_ids)), now, reason)

    async def revoke_family(self, family_id: uuid.UUID, *, now: datetime, reason: str) -> list[uuid.UUID]:
        with self._lock:
            ids = [s.id for s in self.sessions.values() if s.family_id == family_id]
            return self._revoke_locked(ids, now, reason)

    async def revoke_all(
        self, user_id: uuid.UUID, *, now: datetime, reason: str
    ) -> tuple[int, list[uuid.UUID]] | None:
        with self._lock:
            epoch = self.epochs.get(user_id, 0) + 1
            self.epochs[user_id] = epoch
            ids = [s.id for s in self.sessions.values() if s.user_id == user_id]
            return epoch, self._revoke_locked(ids, now, reason)

    async def revoke_everything(self, *, now: datetime, reason: str) -> tuple[int, list[uuid.UUID]]:
        with self._lock:
            users = set(self.epochs) | {s.user_id for s in self.sessions.values()}
            for uid in users:
                self.epochs[uid] = self.epochs.get(uid, 0) + 1
            return len(users), self._revoke_locked(list(self.sessions), now, reason)


_SESSION_COLUMNS = (
    "id", "user_id", "family_id", "kind", "created_at", "last_used_at", "absolute_expires_at",
    "revoked_at", "revoke_reason", "device", "approx_location",
)


def _record(row: Any) -> SessionRecord:
    return SessionRecord(**{name: row[name] for name in _SESSION_COLUMNS})


class SqlSessionStore:
    """Postgres tables ``auth_sessions`` / ``refresh_tokens``; one transaction per call.

    Lock order is always ``users`` → ``refresh_tokens`` → ``auth_sessions``:
    ``create`` and ``rotate`` take ``FOR SHARE`` on the user row and
    ``revoke_all`` updates it first, so a Session created or rotated
    concurrently with a Security_Event is either revoked by it or carries the
    new epoch.
    """

    def __init__(self, sessionmaker: Callable[[], Any] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    @staticmethod
    def _tables() -> tuple[Any, Any, Any]:
        from ddi_ai.db.tables import AuthSession, RefreshToken, User

        return AuthSession.__table__, RefreshToken.__table__, User.__table__

    @staticmethod
    def _cols(sess: Any) -> list[Any]:
        return [sess.c[name] for name in _SESSION_COLUMNS]

    @staticmethod
    async def _epoch_for_share(session: Any, users: Any, user_id: uuid.UUID) -> int | None:
        from sqlalchemy import select

        stmt = select(users.c.security_epoch).where(users.c.id == user_id).with_for_update(read=True)
        epoch = (await session.execute(stmt)).scalar_one_or_none()
        return None if epoch is None else int(epoch)

    async def create(self, record: SessionRecord, *, token_hash: str, token_expires_at: datetime) -> int | None:
        from sqlalchemy import insert

        sess, rt, users = self._tables()
        async with self._maker()() as session:
            epoch = await self._epoch_for_share(session, users, record.user_id)
            if epoch is None:
                await session.rollback()
                return None
            await session.execute(insert(sess).values(**{n: getattr(record, n) for n in _SESSION_COLUMNS}))
            await session.execute(
                insert(rt).values(
                    id=uuid.uuid4(),
                    session_id=record.id,
                    token_hash=token_hash,
                    expires_at=token_expires_at,
                    created_at=record.created_at,
                )
            )
            await session.commit()
        return epoch

    async def get(self, session_id: uuid.UUID) -> SessionRecord | None:
        from sqlalchemy import select

        sess, _, _ = self._tables()
        async with self._maker()() as session:
            row = (await session.execute(select(*self._cols(sess)).where(sess.c.id == session_id))).first()
        return None if row is None else _record(row._mapping)

    async def list_active(self, user_id: uuid.UUID, *, now: datetime, idle: timedelta) -> list[SessionRecord]:
        from sqlalchemy import select

        sess, _, _ = self._tables()
        stmt = (
            select(*self._cols(sess))
            .where(
                sess.c.user_id == user_id,
                sess.c.revoked_at.is_(None),
                sess.c.absolute_expires_at > now,
                sess.c.last_used_at > now - idle,
            )
            .order_by(sess.c.last_used_at.desc())
        )
        async with self._maker()() as session:
            rows = (await session.execute(stmt)).all()
        return [_record(r._mapping) for r in rows]

    async def rotate(
        self, *, token_hash: str, new_token_hash: str, now: datetime, idle: timedelta
    ) -> RotateOutcome:
        from sqlalchemy import insert, select, update

        sess, rt, users = self._tables()
        cols = self._cols(sess)
        async with self._maker()() as session:
            found = (
                await session.execute(
                    select(rt.c.used_at, *cols)
                    .join(sess, sess.c.id == rt.c.session_id)
                    .where(rt.c.token_hash == token_hash)
                )
            ).first()
            if found is None:
                return RotateOutcome("unknown")
            record = _record(found._mapping)
            if found.used_at is not None:
                return RotateOutcome("reused", record)

            epoch = await self._epoch_for_share(session, users, record.user_id)
            live_session = select(sess.c.id).where(
                sess.c.id == record.id,
                sess.c.revoked_at.is_(None),
                sess.c.absolute_expires_at > now,
                sess.c.last_used_at > now - idle,
            )
            used = (
                await session.execute(
                    update(rt)
                    .where(
                        rt.c.token_hash == token_hash,
                        rt.c.used_at.is_(None),
                        rt.c.expires_at > now,
                        rt.c.session_id.in_(live_session),
                    )
                    .values(used_at=now)
                    .returning(rt.c.session_id)
                )
            ).first()
            if used is None or epoch is None:
                await session.rollback()
                again = (await session.execute(select(rt.c.used_at).where(rt.c.token_hash == token_hash))).first()
                status: RotateStatus = "reused" if again is not None and again.used_at is not None else "invalid"
                return RotateOutcome(status, record)

            updated = (
                await session.execute(
                    update(sess).where(sess.c.id == record.id).values(last_used_at=now).returning(*cols)
                )
            ).first()
            if updated is None:  # Session deleted concurrently (account deletion)
                await session.rollback()
                return RotateOutcome("invalid", record)
            record = _record(updated._mapping)
            expires_at = min(now + idle, record.absolute_expires_at)
            await session.execute(
                insert(rt).values(
                    id=uuid.uuid4(),
                    session_id=record.id,
                    token_hash=new_token_hash,
                    expires_at=expires_at,
                    created_at=now,
                )
            )
            await session.commit()
        return RotateOutcome("rotated", record, epoch, expires_at)

    async def _revoke_where(self, condition: Any, now: datetime, reason: str) -> list[uuid.UUID]:
        from sqlalchemy import update

        sess, _, _ = self._tables()
        async with self._maker()() as session:
            result = await session.execute(
                update(sess)
                .where(condition, sess.c.revoked_at.is_(None))
                .values(revoked_at=now, revoke_reason=reason)
                .returning(sess.c.id)
            )
            ids = list(result.scalars())
            await session.commit()
        return ids

    async def revoke(self, session_ids: Iterable[uuid.UUID], *, now: datetime, reason: str) -> list[uuid.UUID]:
        ids = list(dict.fromkeys(session_ids))
        if not ids:
            return []
        sess, _, _ = self._tables()
        return await self._revoke_where(sess.c.id.in_(ids), now, reason)

    async def revoke_family(self, family_id: uuid.UUID, *, now: datetime, reason: str) -> list[uuid.UUID]:
        sess, _, _ = self._tables()
        return await self._revoke_where(sess.c.family_id == family_id, now, reason)

    async def revoke_all(
        self, user_id: uuid.UUID, *, now: datetime, reason: str
    ) -> tuple[int, list[uuid.UUID]] | None:
        from sqlalchemy import update

        sess, _, users = self._tables()
        async with self._maker()() as session:
            epoch = (
                await session.execute(
                    update(users)
                    .where(users.c.id == user_id)
                    .values(security_epoch=users.c.security_epoch + 1)
                    .returning(users.c.security_epoch)
                )
            ).scalar_one_or_none()
            if epoch is None:
                await session.rollback()
                return None
            result = await session.execute(
                update(sess)
                .where(sess.c.user_id == user_id, sess.c.revoked_at.is_(None))
                .values(revoked_at=now, revoke_reason=reason)
                .returning(sess.c.id)
            )
            ids = list(result.scalars())
            await session.commit()
        return int(epoch), ids

    async def revoke_everything(self, *, now: datetime, reason: str) -> tuple[int, list[uuid.UUID]]:
        from sqlalchemy import update

        sess, _, users = self._tables()
        async with self._maker()() as session:
            # Same lock order as revoke_all: users first, then auth_sessions.
            bumped = await session.execute(update(users).values(security_epoch=users.c.security_epoch + 1))
            result = await session.execute(
                update(sess)
                .where(sess.c.revoked_at.is_(None))
                .values(revoked_at=now, revoke_reason=reason)
                .returning(sess.c.id)
            )
            ids = list(result.scalars())
            await session.commit()
        return int(bumped.rowcount or 0), ids


# ================================================================== service


# Hooks may be sync or async. AuditHook receives ddi_ai.security.audit.AuditEntry values.
AuditHook = Callable[[Any], Any]
ReuseHook = Callable[[RefreshReuseDetected], Any]


class SessionManager:
    """Create, refresh, list and revoke Sessions (the Session half of the Auth_Service)."""

    def __init__(
        self,
        store: SessionStore,
        issuer: AccessIssuer,
        *,
        publisher: RevocationPublisher | None = None,
        audit: AuditHook | None = None,
        on_reuse: ReuseHook | None = None,
        locator: GeoLocator | None = None,
        absolute_ttl: timedelta = MAX_ABSOLUTE_TTL,
        idle_ttl: timedelta = MAX_IDLE_TTL,
        clock: Callable[[], datetime] = _utc_now,
        token_factory: Callable[[], str] = new_token,
    ) -> None:
        if absolute_ttl <= timedelta(0) or idle_ttl <= timedelta(0):
            raise ValueError("session lifetimes must be positive")
        if absolute_ttl > MAX_ABSOLUTE_TTL:
            logger.warning("session absolute lifetime %s exceeds %s; clamped", absolute_ttl, MAX_ABSOLUTE_TTL)
            absolute_ttl = MAX_ABSOLUTE_TTL
        if idle_ttl > MAX_IDLE_TTL:
            logger.warning("session idle timeout %s exceeds %s; clamped", idle_ttl, MAX_IDLE_TTL)
            idle_ttl = MAX_IDLE_TTL
        self.store = store
        self.issuer = issuer
        self.publisher = publisher
        self.audit = audit
        self.on_reuse = on_reuse
        self.locator = locator
        self.absolute_ttl = absolute_ttl
        self.idle_ttl = idle_ttl
        self._clock = clock
        self._token_factory = token_factory

    @classmethod
    def from_config(
        cls, store: SessionStore, issuer: AccessIssuer, config: AppConfig | None = None, **kwargs: Any
    ) -> SessionManager:
        """Lifetimes from ``auth.session.absolute_days`` and ``auth.session.idle_hours``."""
        if config is None:
            from ddi_ai.config.loader import get_config

            config = get_config()
        return cls(
            store,
            issuer,
            absolute_ttl=timedelta(days=config.auth.session.absolute_days),
            idle_ttl=timedelta(hours=config.auth.session.idle_hours),
            **kwargs,
        )

    # ---------------------------------------------------------------- helpers

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return now.astimezone(UTC)

    @property
    def sid_ttl_seconds(self) -> int:
        """``sid_revoked`` key TTL: the access-token lifetime (no older token can still be valid)."""
        return max(1, math.ceil(self.issuer.access_ttl.total_seconds()))

    async def _pair(self, record: SessionRecord, epoch: int, refresh_token: str, refresh_expires_at: datetime,
                    now: datetime) -> TokenPair:
        access = self.issuer.issue_access(str(record.user_id), str(record.id), int(epoch))
        return TokenPair(
            session=record,
            access_expires_at=now + self.issuer.access_ttl,
            refresh_expires_at=refresh_expires_at,
            access_token=access,
            refresh_token=refresh_token,
        )

    async def _publish(self, session_ids: Sequence[str], *, user_id: str | None = None,
                       epoch: int | None = None) -> bool:
        if self.publisher is None or (not session_ids and epoch is None):
            return False
        for attempt in (1, 2):
            try:
                await self.publisher.publish(
                    session_ids=list(session_ids), sid_ttl_seconds=self.sid_ttl_seconds, user_id=user_id, epoch=epoch
                )
                return True
            except Exception as exc:  # noqa: BLE001 - the DB revocation stands; report it
                if attempt == 2:
                    logger.error("session revocation not propagated to Redis (%s)", type(exc).__name__)
        return False

    async def _audit(self, action: str, outcome: Literal["success", "failure"], *, actor_id: str | None,
                     target_id: str, source_ip: str | None, details: dict[str, Any], now: datetime) -> None:
        if self.audit is None:
            return
        from ddi_ai.security.audit import AuditEntry

        try:
            entry = AuditEntry(action=action, outcome=outcome, actor_id=actor_id, target_id=target_id,
                               source_ip=source_ip, details=details, ts=now)
            await _maybe_await(self.audit(entry))
        except Exception as exc:  # noqa: BLE001 - never undo a revocation because of the audit write
            logger.error("session audit entry %s not recorded (%s)", action, type(exc).__name__)

    # ---------------------------------------------------------------- create / refresh

    async def create(
        self,
        user_id: object,
        *,
        user_agent: str | None = None,
        ip: str | None = None,
        kind: str = "full",
        family_id: object | None = None,
    ) -> TokenPair:
        """New Session for a signed-in user. ``ip`` only feeds the location lookup; it is not stored."""
        if kind not in SESSION_KINDS:
            raise ValueError(f"unknown session kind {kind!r}")
        uid = _as_uuid(user_id, "user_id")
        family = _as_uuid(family_id, "family_id") if family_id is not None else uuid.uuid4()
        await _maybe_await(self.issuer.ensure_fresh())
        now = self._now()
        info = describe_device(user_agent, ip, self.locator)
        absolute = now + self.absolute_ttl
        record = SessionRecord(
            id=uuid.uuid4(),
            user_id=uid,
            family_id=family,
            kind=kind,
            created_at=now,
            last_used_at=now,
            absolute_expires_at=absolute,
            device=info.device,
            approx_location=info.approx_location,
        )
        token = self._token_factory()
        token_expires_at = min(now + self.idle_ttl, absolute)
        epoch = await self.store.create(record, token_hash=hash_token(token), token_expires_at=token_expires_at)
        if epoch is None:
            raise LookupError("unknown user")
        return await self._pair(record, epoch, token, token_expires_at, now)

    async def refresh(self, refresh_token: object, *, source_ip: str | None = None) -> TokenPair:
        """Rotate ``refresh_token``: new access + refresh token in the same family (Req 18.2).

        Raises :class:`RefreshRejected` for every failure (Req 18.3, 18.11).
        """
        if not isinstance(refresh_token, str) or not refresh_token or len(refresh_token) > MAX_REFRESH_TOKEN_LENGTH:
            raise RefreshRejected("malformed")
        await _maybe_await(self.issuer.ensure_fresh())  # before rotating, so issuing cannot fail afterwards
        now = self._now()
        new = self._token_factory()
        outcome = await self.store.rotate(
            token_hash=hash_token(refresh_token), new_token_hash=hash_token(new), now=now, idle=self.idle_ttl
        )
        if (
            outcome.status == "rotated"
            and outcome.session is not None
            and outcome.epoch is not None
            and outcome.refresh_expires_at is not None
        ):
            return await self._pair(outcome.session, outcome.epoch, new, outcome.refresh_expires_at, now)
        if outcome.status == "reused" and outcome.session is not None:
            await self._handle_reuse(outcome.session, now, source_ip)
            raise RefreshRejected("reused")
        raise RefreshRejected("unknown" if outcome.status == "unknown" else "invalid")

    async def _handle_reuse(self, record: SessionRecord, now: datetime, source_ip: str | None) -> None:
        revoked = await self.store.revoke_family(record.family_id, now=now, reason=REASON_REFRESH_REUSE)
        sids = tuple(sorted({str(record.id), *(str(s) for s in revoked)}))
        await self._publish(sids)
        logger.warning("refresh token reuse detected; session family revoked")
        await self._audit(
            ACTION_REFRESH_REUSE,
            "failure",
            actor_id=None,  # whoever presented the token is unknown
            target_id=str(record.user_id),
            source_ip=source_ip,
            details={"session_id": str(record.id), "family_id": str(record.family_id),
                     "revoked_session_ids": list(sids)},
            now=now,
        )
        if self.on_reuse is not None:
            event = RefreshReuseDetected(
                user_id=str(record.user_id), session_id=str(record.id), family_id=str(record.family_id),
                revoked_session_ids=sids, detected_at=now,
            )
            try:
                await _maybe_await(self.on_reuse(event))
            except Exception as exc:  # noqa: BLE001 - the alert path must not break the rejection
                logger.error("refresh reuse anomaly hook failed (%s)", type(exc).__name__)

    # ---------------------------------------------------------------- revocation

    async def sign_out(
        self, session_id: object, *, user_id: object | None = None, source_ip: str | None = None
    ) -> RevocationResult:
        """Revoke one Session (Req 18.4). Unknown ids are a no-op; another user's Session is refused."""
        sid = _try_uuid(session_id)
        record = await self.store.get(sid) if sid is not None else None
        if record is None:
            return RevocationResult(())
        if user_id is not None and _try_uuid(user_id) != record.user_id:
            raise SessionAccessDenied()
        return await self._revoke_one(record, REASON_SIGN_OUT, ACTION_SIGNED_OUT, source_ip)

    async def revoke(self, user_id: object, session_id: object, *, source_ip: str | None = None) -> RevocationResult:
        """Revoke one of the user's own Sessions from the session list (Req 18.8, 18.9)."""
        uid = _as_uuid(user_id, "user_id")
        sid = _try_uuid(session_id)
        record = await self.store.get(sid) if sid is not None else None
        if record is None or record.user_id != uid:
            raise SessionAccessDenied()
        return await self._revoke_one(record, REASON_USER_REVOKED, ACTION_REVOKED, source_ip)

    async def _revoke_one(self, record: SessionRecord, reason: str, action: str,
                          source_ip: str | None) -> RevocationResult:
        now = self._now()
        revoked = await self.store.revoke([record.id], now=now, reason=reason)
        sid = str(record.id)
        propagated = await self._publish([sid])  # also when already revoked: cheap and idempotent
        await self._audit(
            action, "success", actor_id=str(record.user_id), target_id=str(record.user_id), source_ip=source_ip,
            details={"session_id": sid, "already_revoked": not revoked}, now=now,
        )
        return RevocationResult(tuple(str(s) for s in revoked), propagated=propagated)

    async def revoke_all(
        self,
        user_id: object,
        *,
        reason: str = REASON_SECURITY_EVENT,
        actor_id: str | None = None,
        source_ip: str | None = None,
    ) -> RevocationResult:
        """Security_Event (Req 6.10, 18.5): bump ``security_epoch`` and revoke every Session.

        Raises ``LookupError`` for an unknown user. ``actor_id`` defaults to the user.
        """
        if not isinstance(reason, str) or not _REASON_RE.match(reason):
            raise ValueError("reason must match [a-z][a-z0-9_.]{0,63}")
        uid = _as_uuid(user_id, "user_id")
        now = self._now()
        result = await self.store.revoke_all(uid, now=now, reason=reason)
        if result is None:
            raise LookupError("unknown user")
        epoch, ids = result
        sids = tuple(sorted(str(s) for s in ids))
        propagated = await self._publish(sids, user_id=str(uid), epoch=epoch)
        await self._audit(
            ACTION_REVOKED_ALL, "success", actor_id=actor_id or str(uid), target_id=str(uid), source_ip=source_ip,
            details={"reason": reason, "security_epoch": epoch, "revoked_session_ids": list(sids)}, now=now,
        )
        return RevocationResult(sids, epoch=epoch, propagated=propagated)

    async def revoke_platform_wide(self) -> RevocationResult:
        """Emergency action (Req 23.2): revoke every Session, the caller's included.

        Every user's ``security_epoch`` is bumped in the same transaction, and the
        Access_Gate compares the token's ``ep`` with the database row on every
        request, so every access token issued before the action is rejected on
        its next request even when Redis is not updated. Revoked Session ids are
        also published to Redis (best effort). The caller (the Admin route)
        writes the audit entry with the count.
        """
        now = self._now()
        _users, ids = await self.store.revoke_everything(now=now, reason=REASON_EMERGENCY_REVOKE_ALL)
        sids = tuple(sorted(str(s) for s in ids))
        propagated = await self._publish(sids)
        logger.warning("emergency revoke-all: %d sessions revoked", len(sids))
        return RevocationResult(sids, propagated=propagated)

    # ---------------------------------------------------------------- listing

    async def list_sessions(self, user_id: object, *, current_session_id: object | None = None) -> list[SessionView]:
        """The user's non-revoked, non-expired Sessions, most recently used first (Req 18.7)."""
        uid = _as_uuid(user_id, "user_id")
        current = _try_uuid(current_session_id) if current_session_id is not None else None
        records = await self.store.list_active(uid, now=self._now(), idle=self.idle_ttl)
        return [
            SessionView(
                id=str(r.id),
                device=r.device,
                approx_location=r.approx_location,
                created_at=r.created_at,
                last_used_at=r.last_used_at,
                current=current is not None and r.id == current,
            )
            for r in records
            if r.user_id == uid
        ]
