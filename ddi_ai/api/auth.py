"""Authentication building blocks for the web API (task 28.2, Req 11.4).

* Accounts live in the ``users`` table (migration 0003): :class:`SqlUserStore`;
  :class:`InMemoryUserStore` is for tests and DB-less development.
* Passwords: argon2id via ``argon2-cffi`` (:class:`PasswordHasher`).
* Tokens: HS256 JWTs signed by the keyring :class:`ddi_ai.accounts.jwt_keys.JwtKeyring`
  (``kid`` header, rotation with a 7-day verify-only grace), wrapped by
  :class:`TokenService`. New access tokens (:meth:`TokenService.issue_access`) carry
  ``sid`` and ``ep`` and live ``api.auth.access_token_minutes`` capped at 15;
  :meth:`TokenService.verify_access` implements the Gate's ``TokenVerifier``.
  ``JWT_SECRET`` (secrets only) seeds kid ``env-1``: :func:`resolve_jwt_secret`
  refuses to start the prod profile without it and generates an ephemeral key with
  a warning elsewhere (tokens then die with the process).
* Roles: ``admin`` | ``lecturer`` | ``student``; :func:`require_role` builds a
  FastAPI dependency. Self sign-up always creates a ``student`` (Learner); the
  first Admin comes from the bootstrap command, never from sign-up (Req 5.3).
* :class:`SlidingWindowRateLimiter`: in-memory per-key (client IP) limiter for
  login. Per process only; put a shared limiter in front for multi-worker deploys.

Legacy (until tasks 7.16/7.17): :meth:`TokenService.issue` / :meth:`TokenService.decode`
still serve the current ``/api/auth`` routes, including stateless refresh JWTs
(``api.auth.refresh_token_days``). They are replaced by opaque server-side
refresh tokens (``ddi_ai.accounts.sessions``); legacy access tokens have no
``sid``/``ep`` and are rejected by the Access_Gate.

``argon2`` and ``jwt`` are imported lazily so the rest of the API (and its
tests) work without them; using auth without them raises
:class:`AuthUnavailableError`.

This module must not import :mod:`ddi_ai.api.deps` at import time (deps imports it).
"""

from __future__ import annotations

import logging
import re
import secrets
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol, get_args, runtime_checkable

from ddi_ai.access.gate import AccessClaims, TokenInvalid
from ddi_ai.accounts.jwt_keys import JwtKeyring, JwtUnavailableError
from ddi_ai.config.schema import AppConfig
from ddi_ai.storage.errors import ConflictError

logger = logging.getLogger(__name__)

Role = Literal["admin", "lecturer", "student"]
ROLES: tuple[str, ...] = get_args(Role)
TokenKind = Literal["access", "refresh"]

MIN_JWT_SECRET_LENGTH = 32
MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 256
MAX_EMAIL_LENGTH = 320
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")


class AuthError(Exception):
    """Invalid credentials or token (maps to 401)."""


class AuthUnavailableError(RuntimeError):
    """An auth dependency (argon2-cffi / PyJWT) is not installed."""


class AuthConfigError(RuntimeError):
    """The API must not start with this auth configuration."""


def normalize_email(email: str) -> str:
    value = email.strip().lower()
    if len(value) > MAX_EMAIL_LENGTH or not _EMAIL.match(value):
        raise ValueError("invalid email address")
    return value


# ===================================================================== users


@dataclass(frozen=True)
class AuthUser:
    """The authenticated caller. ``id`` is the owner id used for voice profiles and runs."""

    id: str
    email: str
    role: Role

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


@dataclass(frozen=True)
class UserRecord:
    id: str
    email: str
    password_hash: str
    role: Role
    is_active: bool = True
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def to_auth_user(self) -> AuthUser:
        return AuthUser(id=self.id, email=self.email, role=self.role)


@runtime_checkable
class UserStore(Protocol):
    async def count(self) -> int: ...

    async def get(self, user_id: str) -> UserRecord | None: ...

    async def get_by_email(self, email: str) -> UserRecord | None: ...

    async def create(self, email: str, password_hash: str, role: Role) -> UserRecord: ...

    async def update_password(self, user_id: str, password_hash: str) -> bool:
        """Replace the stored hash; False when the user does not exist."""
        ...


class InMemoryUserStore:
    """Dict-backed :class:`UserStore` (tests, DB-less development)."""

    def __init__(self) -> None:
        self.users: dict[str, UserRecord] = {}
        self._lock = threading.Lock()

    async def count(self) -> int:
        return len(self.users)

    async def get(self, user_id: str) -> UserRecord | None:
        return self.users.get(user_id)

    async def get_by_email(self, email: str) -> UserRecord | None:
        return next((u for u in self.users.values() if u.email == email), None)

    async def create(self, email: str, password_hash: str, role: Role) -> UserRecord:
        with self._lock:
            if any(u.email == email for u in self.users.values()):
                raise ConflictError(f"a user with email {email!r} already exists")
            record = UserRecord(id=str(uuid.uuid4()), email=email, password_hash=password_hash, role=role)
            self.users[record.id] = record
            return record

    async def update_password(self, user_id: str, password_hash: str) -> bool:
        with self._lock:
            record = self.users.get(user_id)
            if record is None:
                return False
            self.users[user_id] = replace(record, password_hash=password_hash)
            return True


class SqlUserStore:
    """``users`` table (migrations 0003, 0005, 0011); one session and commit per call.

    The address is only stored encrypted: lookups use ``email_hmac``
    (:func:`~ddi_ai.security.crypto.blind_index`, ``DDI_INDEX_KEY`` unless
    ``index_key`` is given) and ``email`` is decrypted from ``email_ct`` (``email``
    DEK, AAD ``users.email_ct.<id>``). Without ``envelope`` the ``DDI_DATA_KEK``
    envelope with the stored ``email`` DEK is loaded on first use.
    """

    def __init__(
        self,
        sessionmaker: Callable[[], Any] | None = None,
        *,
        envelope: Any = None,
        index_key: object | None = None,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._envelope = envelope
        self._index_key = index_key

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    async def _get_envelope(self) -> Any:
        if self._envelope is None:
            from sqlalchemy import select

            from ddi_ai.accounts.service import EMAIL_CATEGORY
            from ddi_ai.db.tables import EncryptionKey
            from ddi_ai.security.crypto import Envelope

            keys = EncryptionKey.__table__
            async with self._maker()() as session:
                rows = (
                    await session.execute(
                        select(keys.c.category, keys.c.wrapped_dek).where(keys.c.category == EMAIL_CATEGORY)
                    )
                ).all()
            self._envelope = Envelope.from_env({row[0]: bytes(row[1]) for row in rows})
        return self._envelope

    async def _record(self, row: Any) -> UserRecord:
        from ddi_ai.accounts.service import EMAIL_CATEGORY
        from ddi_ai.security.crypto import aad

        email = ""
        if row.email_ct is not None:
            try:
                envelope = await self._get_envelope()
                email = envelope.decrypt_text(EMAIL_CATEGORY, bytes(row.email_ct), aad("users", "email_ct", row.id))
            except Exception as exc:  # noqa: BLE001 - the account still authenticates; never log the address
                logger.warning("users.email_ct of %s not decrypted (%s)", row.id, type(exc).__name__)
        return UserRecord(
            id=str(row.id), email=email, password_hash=row.password_hash,
            role=row.role, is_active=bool(row.is_active), created_at=row.created_at,
        )

    async def count(self) -> int:
        from sqlalchemy import func, select

        from ddi_ai.db.tables import User

        async with self._maker()() as session:
            return int((await session.execute(select(func.count()).select_from(User))).scalar_one())

    async def get(self, user_id: str) -> UserRecord | None:
        from ddi_ai.db.tables import User

        try:
            uid = uuid.UUID(str(user_id))
        except ValueError:
            return None
        async with self._maker()() as session:
            row = await session.get(User, uid)
        return await self._record(row) if row is not None else None

    async def get_by_email(self, email: str) -> UserRecord | None:
        from sqlalchemy import select

        from ddi_ai.db.tables import User
        from ddi_ai.security.crypto import blind_index

        email_hmac = blind_index(email, self._index_key)
        async with self._maker()() as session:
            row = (await session.execute(select(User).where(User.email_hmac == email_hmac))).scalar_one_or_none()
        return await self._record(row) if row is not None else None

    async def create(self, email: str, password_hash: str, role: Role) -> UserRecord:
        from sqlalchemy.exc import IntegrityError

        from ddi_ai.accounts.service import EMAIL_CATEGORY
        from ddi_ai.db.tables import User
        from ddi_ai.security.crypto import aad, blind_index, normalise_email

        normalised = normalise_email(email)
        envelope = await self._get_envelope()
        uid = uuid.uuid4()
        row = User(
            id=uid,
            email_ct=envelope.encrypt(EMAIL_CATEGORY, normalised, aad("users", "email_ct", uid)),
            email_hmac=blind_index(normalised, self._index_key),
            password_hash=password_hash,
            role=role,
        )
        async with self._maker()() as session:
            session.add(row)
            try:
                await session.flush()
                await session.refresh(row)
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                raise ConflictError("a user with this email already exists") from exc
        return await self._record(row)

    async def update_password(self, user_id: str, password_hash: str) -> bool:
        from ddi_ai.db.tables import User

        try:
            uid = uuid.UUID(str(user_id))
        except ValueError:
            return False
        async with self._maker()() as session:
            row = await session.get(User, uid)
            if row is None:
                return False
            row.password_hash = password_hash
            await session.commit()
            return True


# ================================================================= passwords


class PasswordHasher:
    """argon2id hashing (argon2-cffi defaults unless ``params`` are given)."""

    def __init__(self, **params: Any) -> None:
        self._params = params
        self._impl: Any = None
        self._dummy: str | None = None

    def _hasher(self) -> Any:
        if self._impl is None:
            try:
                from argon2 import PasswordHasher as Argon2Hasher
            except ImportError as exc:  # pragma: no cover - depends on the environment
                raise AuthUnavailableError("argon2-cffi is not installed (see requirements.txt)") from exc
            self._impl = Argon2Hasher(**self._params)
        return self._impl

    def hash(self, password: str) -> str:
        return str(self._hasher().hash(password))

    def verify(self, password_hash: str, password: str) -> bool:
        hasher = self._hasher()
        from argon2 import exceptions

        errors = tuple(
            e for e in (
                getattr(exceptions, "VerificationError", None),
                getattr(exceptions, "InvalidHashError", None),
                getattr(exceptions, "InvalidHash", None),
            ) if e is not None
        )
        try:
            return bool(hasher.verify(password_hash, password))
        except errors:
            return False

    def burn(self, password: str) -> None:
        """Verify against a dummy hash so unknown emails cost as much time as wrong passwords."""
        if self._dummy is None:
            self._dummy = self.hash(secrets.token_urlsafe(16))
        self.verify(self._dummy, password)


# ==================================================================== tokens


@dataclass(frozen=True)
class TokenClaims:
    subject: str
    role: str
    kind: TokenKind
    expires_at: datetime


class TokenService:
    """Access tokens over the JWT keyring (:class:`ddi_ai.accounts.jwt_keys.JwtKeyring`).

    New API (paid-access task 7.5): :meth:`issue_access` (``sub``, ``sid``, ``ep``,
    ``kid`` header, lifetime <= 15 min) and :meth:`verify_access`, which implements
    :class:`ddi_ai.access.gate.TokenVerifier`.

    ``TokenService(secret)`` keeps working: it builds an in-memory keyring whose
    only key is ``env-1`` = ``secret``. Pass ``keyring=`` for the store-backed,
    rotating keyring (``JwtKeyring.load``).

    Legacy API (task 28.2, used by the current ``/api/auth`` routes and
    ``get_current_user`` until tasks 7.16/7.17 replace them): :meth:`issue` and
    :meth:`decode`. Legacy access tokens carry no ``sid``/``ep`` and are rejected
    by :meth:`verify_access`; legacy refresh tokens are stateless JWTs and go
    away with the server-side Sessions of task 7.7/7.16.
    """

    def __init__(
        self,
        secret: str | None = None,
        *,
        keyring: JwtKeyring | None = None,
        access_ttl: timedelta = timedelta(minutes=15),
        refresh_ttl: timedelta = timedelta(days=7),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if keyring is None:
            if secret is None or len(secret) < MIN_JWT_SECRET_LENGTH:
                raise AuthConfigError(f"JWT secret must be at least {MIN_JWT_SECRET_LENGTH} characters")
            keyring = JwtKeyring.from_secret(secret, access_ttl=access_ttl, clock=clock)
        self.keyring = keyring
        self.refresh_ttl = refresh_ttl

    def __repr__(self) -> str:  # never show the key
        return f"TokenService(access_ttl={self.access_ttl}, refresh_ttl={self.refresh_ttl})"

    @property
    def access_ttl(self) -> timedelta:
        """Access-token lifetime (clamped to at most 15 minutes by the keyring)."""
        return self.keyring.access_ttl

    @property
    def clock(self) -> Callable[[], datetime]:
        return self.keyring.clock

    # ---------------------------------------------------------------- new API

    def issue_access(self, user_id: str, session_id: str, epoch: int) -> str:
        """Access token for a server-side Session (``sid``) at security epoch ``ep``."""
        try:
            return self.keyring.issue_access(user_id, session_id, epoch)
        except JwtUnavailableError as exc:
            raise AuthUnavailableError(str(exc)) from exc

    async def verify_access(self, token: str) -> AccessClaims:
        """:class:`~ddi_ai.access.gate.TokenVerifier`: claims or :class:`~ddi_ai.access.gate.TokenInvalid`."""
        return await self.keyring.verify_access(token)

    # ---------------------------------------------------------------- legacy API

    def issue(self, user_id: str, role: str, kind: TokenKind) -> str:
        """Legacy token without ``sid``/``ep`` (signed by the keyring, with ``kid``)."""
        now = self.keyring._now()
        ttl = self.access_ttl if kind == "access" else self.refresh_ttl
        payload = {
            "sub": user_id,
            "role": role,
            "type": kind,
            "iss": self.keyring.issuer,
            "iat": int(now.timestamp()),
            "exp": int((now + ttl).timestamp()),
            "jti": uuid.uuid4().hex,
        }
        try:
            return self.keyring.sign(payload)
        except JwtUnavailableError as exc:
            raise AuthUnavailableError(str(exc)) from exc

    def decode(self, token: str, kind: TokenKind) -> TokenClaims:
        """Legacy validation (signature by ``kid``, issuer, expiry, type). Raises :class:`AuthError`."""
        try:
            data = self.keyring.decode(token, kind)
        except TokenInvalid as exc:
            raise AuthError(str(exc) or "invalid token") from exc
        except JwtUnavailableError as exc:
            raise AuthUnavailableError(str(exc)) from exc
        return TokenClaims(
            subject=data["sub"],
            role=str(data.get("role", "")),
            kind=kind,
            expires_at=datetime.fromtimestamp(int(data["exp"]), UTC),
        )


def resolve_jwt_secret(config: AppConfig) -> str:
    """``JWT_SECRET`` from config secrets; prod refuses to start without a strong one.

    Outside prod a missing secret yields an ephemeral random key (logged as a warning).
    """
    secret = config.secrets.jwt_secret
    raw = secret.get_secret_value() if secret is not None else ""
    if raw:
        if len(raw) < MIN_JWT_SECRET_LENGTH:
            if config.profile == "prod":
                raise AuthConfigError(f"JWT_SECRET is shorter than {MIN_JWT_SECRET_LENGTH} characters")
            logger.warning("JWT_SECRET is shorter than %d characters; using an ephemeral key", MIN_JWT_SECRET_LENGTH)
        else:
            return raw
    elif config.profile == "prod":
        raise AuthConfigError("JWT_SECRET is not set; the prod API refuses to start without it")
    else:
        logger.warning(
            "JWT_SECRET is not set: generated an ephemeral signing key (profile %s); "
            "tokens become invalid when the process restarts",
            config.profile,
        )
    return secrets.token_urlsafe(48)


def check_auth_config(config: AppConfig) -> None:
    """Refuse ``api.auth.disabled`` in prod; log it loudly elsewhere."""
    if not config.api.auth.disabled:
        return
    if config.profile == "prod":
        raise AuthConfigError("api.auth.disabled is not allowed in the prod profile")
    logger.warning(
        "!!! API AUTHENTICATION IS DISABLED (api.auth.disabled=true): every request acts as a "
        "local ADMIN. Development only; never expose this server. !!!"
    )


# ============================================================== rate limiter


class SlidingWindowRateLimiter:
    """At most ``limit`` hits per ``window_seconds`` per key (in-memory, thread-safe)."""

    def __init__(
        self,
        limit: int,
        window_seconds: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = 10_000,
    ) -> None:
        self.limit = limit
        self.window = window_seconds
        self.clock = clock
        self.max_keys = max_keys
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> float | None:
        """Record a hit. Returns ``None`` if allowed, else seconds until the next allowed hit."""
        now = self.clock()
        with self._lock:
            if len(self._hits) >= self.max_keys:
                self._prune(now)
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return max(0.0, self.window - (now - hits[0]))
            hits.append(now)
            return None

    def _prune(self, now: float) -> None:
        for key in [k for k, v in self._hits.items() if not v or now - v[-1] >= self.window]:
            del self._hits[key]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


# ============================================================ dependencies


def require_role(*roles: Role) -> Callable[..., Any]:
    """FastAPI dependency: the authenticated user, 403 unless their role is in ``roles``."""
    from fastapi import Depends, HTTPException, status

    from ddi_ai.api.deps import get_current_user  # lazy: deps imports this module

    unknown = set(roles) - set(ROLES)
    if unknown or not roles:
        raise ValueError(f"unknown roles: {sorted(unknown)}")
    allowed = frozenset(roles)

    def dependency(user: AuthUser = Depends(get_current_user)) -> AuthUser:
        if user.role not in allowed:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"requires role: {' or '.join(sorted(allowed))}")
        return user

    return dependency


__all__: Sequence[str] = [
    "ROLES",
    "AuthConfigError",
    "AuthError",
    "AuthUnavailableError",
    "AuthUser",
    "InMemoryUserStore",
    "PasswordHasher",
    "Role",
    "SlidingWindowRateLimiter",
    "SqlUserStore",
    "TokenClaims",
    "TokenService",
    "UserRecord",
    "UserStore",
    "check_auth_config",
    "normalize_email",
    "require_role",
    "resolve_jwt_secret",
]
