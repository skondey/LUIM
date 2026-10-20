"""Email verification and password reset tokens (Req 6.1, 6.2, 6.4, 6.7, 6.8, 6.9).

* A token is ``secrets.token_urlsafe(32)`` (256 bits of randomness). Only its
  SHA-256 hex digest is stored (``auth_tokens.token_hash``); the plaintext exists
  only in the returned :class:`IssuedToken` (hidden from ``repr``) and in the
  emailed link. Nothing in this module logs a token or its hash.
* :meth:`AuthTokens.issue` supersedes every earlier unused token of the same
  kind for that user (Req 6.1, 6.4).
* :meth:`AuthTokens.check` validates without changing state (a reset form can be
  rejected by the password policy and keep its token unused, Req 6.9).
  :meth:`AuthTokens.consume` marks the token used and supersedes the user's other
  unused tokens of that kind (Req 6.8, 6.9).
* Expired, used, superseded, wrong-kind, malformed and unknown tokens all raise
  the same :class:`LinkInvalid` (code ``link_invalid``) and change nothing (Req 6.7).
* TTLs come from ``auth.verification_ttl_hours`` (default 24) and
  ``auth.reset_ttl_minutes`` (default 60). A token is valid while ``now < expires_at``.

Stores: :class:`SqlAuthTokenStore` (Postgres ``auth_tokens``, one transaction per
call) and :class:`InMemoryAuthTokenStore` (tests, single process). SQLAlchemy is
imported lazily so this package stays import-light (see ``__init__``).
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.config.schema import AppConfig

__all__ = [
    "LINK_INVALID",
    "TOKEN_KINDS",
    "AuthTokenStore",
    "AuthTokens",
    "InMemoryAuthTokenStore",
    "IssuedToken",
    "LinkInvalid",
    "SqlAuthTokenStore",
    "TokenKind",
    "hash_token",
    "new_token",
]

TokenKind = Literal["verify", "reset"]
# Must match ``ddi_ai.db.tables.AUTH_TOKEN_KINDS``.
TOKEN_KINDS: tuple[str, ...] = ("verify", "reset")
TOKEN_BYTES = 32  # 256 bits (Req 6.1/6.4 require at least 128)
# token_urlsafe(32) is 43 chars; anything far longer is not ours and is not hashed.
MAX_TOKEN_LENGTH = 256

LINK_INVALID = "link_invalid"
LINK_INVALID_MESSAGE = "This link is no longer valid. Request a new one."


class LinkInvalid(Exception):
    """The one error for every invalid link cause (Req 6.7). Carries no detail on purpose."""

    code = LINK_INVALID

    def __init__(self) -> None:
        super().__init__(LINK_INVALID_MESSAGE)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def new_token() -> str:
    """A fresh URL-safe token with 256 bits of randomness."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(token: str) -> str:
    """SHA-256 hex digest (64 chars) stored in ``auth_tokens.token_hash``."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class IssuedToken:
    user_id: uuid.UUID
    kind: str
    expires_at: datetime
    token: str = field(repr=False)  # plaintext: goes into the email link only


# ------------------------------------------------------------------ stores


@runtime_checkable
class AuthTokenStore(Protocol):
    """Persistence for hashed tokens. Every method is atomic."""

    async def insert_superseding(
        self, *, user_id: uuid.UUID, kind: str, token_hash: str, expires_at: datetime, now: datetime
    ) -> None:
        """Supersede the user's unused, unsuperseded tokens of ``kind`` and insert the new one."""
        ...

    async def find_valid(self, *, kind: str, token_hash: str, now: datetime) -> uuid.UUID | None:
        """User id of a matching unused, unsuperseded, unexpired token; no state change."""
        ...

    async def consume(self, *, kind: str, token_hash: str, now: datetime) -> uuid.UUID | None:
        """Mark a valid token used and supersede the user's other unused tokens of ``kind``.

        Returns the user id, or None (and changes nothing) when no valid token matches.
        Single use: of concurrent callers only one gets the user id.
        """
        ...


@dataclass
class _Row:
    id: uuid.UUID
    user_id: uuid.UUID
    kind: str
    token_hash: str
    expires_at: datetime
    created_at: datetime
    used_at: datetime | None = None
    superseded_at: datetime | None = None

    def active(self) -> bool:
        return self.used_at is None and self.superseded_at is None

    def valid(self, kind: str, now: datetime) -> bool:
        return self.kind == kind and self.active() and now < self.expires_at


class InMemoryAuthTokenStore:
    """Dict-backed store for tests and running without Postgres (single process only)."""

    def __init__(self) -> None:
        self.rows: dict[str, _Row] = {}  # keyed by token_hash (unique, like the table)
        self._lock = threading.Lock()

    def _supersede(self, user_id: uuid.UUID, kind: str, now: datetime, *, keep: str | None = None) -> None:
        for row in self.rows.values():
            if row.user_id == user_id and row.kind == kind and row.active() and row.token_hash != keep:
                row.superseded_at = now

    async def insert_superseding(
        self, *, user_id: uuid.UUID, kind: str, token_hash: str, expires_at: datetime, now: datetime
    ) -> None:
        with self._lock:
            if token_hash in self.rows:
                raise ValueError("duplicate token hash")
            self._supersede(user_id, kind, now)
            self.rows[token_hash] = _Row(uuid.uuid4(), user_id, kind, token_hash, expires_at, now)

    async def find_valid(self, *, kind: str, token_hash: str, now: datetime) -> uuid.UUID | None:
        with self._lock:
            row = self.rows.get(token_hash)
            return row.user_id if row is not None and row.valid(kind, now) else None

    async def consume(self, *, kind: str, token_hash: str, now: datetime) -> uuid.UUID | None:
        with self._lock:
            row = self.rows.get(token_hash)
            if row is None or not row.valid(kind, now):
                return None
            row.used_at = now
            self._supersede(row.user_id, kind, now, keep=token_hash)
            return row.user_id


class SqlAuthTokenStore:
    """Postgres table ``auth_tokens``; one transaction and commit per call.

    ``insert_superseding`` locks the user row (``SELECT … FOR UPDATE``) so two
    concurrent issues for one user cannot both stay active. ``consume`` is one
    conditional UPDATE, so a token can be used once only.
    """

    def __init__(self, sessionmaker: Callable[[], Any] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    @staticmethod
    def _tables() -> tuple[Any, Any]:
        from ddi_ai.db.tables import AuthToken, User

        return AuthToken.__table__, User.__table__

    async def insert_superseding(
        self, *, user_id: uuid.UUID, kind: str, token_hash: str, expires_at: datetime, now: datetime
    ) -> None:
        from sqlalchemy import insert, select, update

        t, users = self._tables()
        async with self._maker()() as session:
            await session.execute(select(users.c.id).where(users.c.id == user_id).with_for_update())
            await session.execute(
                update(t)
                .where(
                    t.c.user_id == user_id,
                    t.c.kind == kind,
                    t.c.used_at.is_(None),
                    t.c.superseded_at.is_(None),
                )
                .values(superseded_at=now)
            )
            await session.execute(
                insert(t).values(
                    id=uuid.uuid4(),
                    user_id=user_id,
                    kind=kind,
                    token_hash=token_hash,
                    expires_at=expires_at,
                    created_at=now,
                )
            )
            await session.commit()

    @staticmethod
    def _valid(t: Any, kind: str, token_hash: str, now: datetime) -> tuple[Any, ...]:
        return (
            t.c.token_hash == token_hash,
            t.c.kind == kind,
            t.c.used_at.is_(None),
            t.c.superseded_at.is_(None),
            t.c.expires_at > now,
        )

    async def find_valid(self, *, kind: str, token_hash: str, now: datetime) -> uuid.UUID | None:
        from sqlalchemy import select

        t, _ = self._tables()
        async with self._maker()() as session:
            row = (await session.execute(select(t.c.user_id).where(*self._valid(t, kind, token_hash, now)))).first()
        return None if row is None else row[0]

    async def consume(self, *, kind: str, token_hash: str, now: datetime) -> uuid.UUID | None:
        from sqlalchemy import update

        t, _ = self._tables()
        async with self._maker()() as session:
            row = (
                await session.execute(
                    update(t)
                    .where(*self._valid(t, kind, token_hash, now))
                    .values(used_at=now)
                    .returning(t.c.id, t.c.user_id)
                )
            ).first()
            if row is None:
                await session.rollback()
                return None
            token_id, user_id = row[0], row[1]
            await session.execute(
                update(t)
                .where(
                    t.c.user_id == user_id,
                    t.c.kind == kind,
                    t.c.id != token_id,
                    t.c.used_at.is_(None),
                    t.c.superseded_at.is_(None),
                )
                .values(superseded_at=now)
            )
            await session.commit()
        return user_id


# ------------------------------------------------------------------ service


class AuthTokens:
    """Issue, check and consume verification / reset tokens."""

    def __init__(
        self,
        store: AuthTokenStore,
        *,
        verification_ttl: timedelta = timedelta(hours=24),
        reset_ttl: timedelta = timedelta(minutes=60),
        clock: Callable[[], datetime] = _utc_now,
        token_factory: Callable[[], str] = new_token,
    ) -> None:
        if verification_ttl <= timedelta(0) or reset_ttl <= timedelta(0):
            raise ValueError("token TTLs must be positive")
        self.store = store
        self._ttl = {"verify": verification_ttl, "reset": reset_ttl}
        self._clock = clock
        self._token_factory = token_factory

    @classmethod
    def from_config(cls, store: AuthTokenStore, config: AppConfig | None = None, **kwargs: Any) -> AuthTokens:
        """TTLs from ``auth.verification_ttl_hours`` and ``auth.reset_ttl_minutes``."""
        if config is None:
            from ddi_ai.config.loader import get_config

            config = get_config()
        return cls(
            store,
            verification_ttl=timedelta(hours=config.auth.verification_ttl_hours),
            reset_ttl=timedelta(minutes=config.auth.reset_ttl_minutes),
            **kwargs,
        )

    def ttl(self, kind: TokenKind) -> timedelta:
        return self._ttl[_kind(kind)]

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return now.astimezone(UTC)

    async def issue(self, user_id: uuid.UUID, kind: TokenKind) -> IssuedToken:
        """New token; earlier unused tokens of ``kind`` for the user become invalid."""
        k = _kind(kind)
        now = self._now()
        token = self._token_factory()
        expires_at = now + self._ttl[k]
        await self.store.insert_superseding(
            user_id=user_id, kind=k, token_hash=hash_token(token), expires_at=expires_at, now=now
        )
        return IssuedToken(user_id=user_id, kind=k, expires_at=expires_at, token=token)

    async def check(self, kind: TokenKind, token: object) -> uuid.UUID:
        """User id of a valid token, without using it. Raises :class:`LinkInvalid`."""
        k, digest = _lookup(kind, token)
        user_id = await self.store.find_valid(kind=k, token_hash=digest, now=self._now())
        if user_id is None:
            raise LinkInvalid()
        return user_id

    async def consume(self, kind: TokenKind, token: object) -> uuid.UUID:
        """Use a valid token once and invalidate the user's other unused ones. Raises :class:`LinkInvalid`."""
        k, digest = _lookup(kind, token)
        user_id = await self.store.consume(kind=k, token_hash=digest, now=self._now())
        if user_id is None:
            raise LinkInvalid()
        return user_id


def _kind(kind: str) -> str:
    if kind not in TOKEN_KINDS:
        raise ValueError(f"unknown token kind {kind!r}")
    return kind


def _lookup(kind: str, token: object) -> tuple[str, str]:
    k = _kind(kind)  # a wrong kind is a programming error, not a bad link
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
        raise LinkInvalid()
    return k, hash_token(token)
