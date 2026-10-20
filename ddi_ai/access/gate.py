"""Access_Gate FastAPI layer (design: Access_Gate, Sessions / revocation propagation).

``Depends(require(policy))`` both declares the route's policy (via
:func:`~ddi_ai.access.registry.attach_policy`, so the registry and the
default-deny middleware recognise it) and enforces it. On every request it:

1. Builds the :class:`~ddi_ai.access.model.Subject` from the Bearer access
   token. A :class:`TokenVerifier` (the JWT keyring, task 7.5) checks the
   signature by ``kid``, the expiry and the type, and returns the ``sid``
   (Session id) and ``ep`` (security epoch) claims.
2. Reads the account row from the database (Req 12.1): role, active flag,
   email verification, MFA and deletion state come from the server, never from
   the token or the request.
3. Checks revocation (Req 18.4, 18.5, 18.8, 18.12): one Redis ``MGET`` of
   ``user_epoch:{uid}`` and ``sid_revoked:{sid}``. A revoked ``sid`` or
   ``ep`` below the current epoch (the larger of Redis and
   ``users.security_epoch``) is rejected. When Redis is unavailable, or the
   epoch key is missing (cold cache), the Session row is read from the
   database instead. When that fails too, the request is refused (fail closed).
4. Runs :func:`~ddi_ai.access.decide.decide`. Owner and Entitlement resolvers
   are only called once the caller has passed the role and account-state
   checks, so anonymous or wrong-role callers never trigger object lookups.
   A missing object and another user's object get the identical 404 body
   (Req 10.7, 12.2, 18.9).

Refusals raise :class:`AccessDenied`, an ``HTTPException`` carrying the
:class:`~ddi_ai.access.model.Deny` body. Register :func:`access_denied_handler`
(task 7.17) so the body is exactly ``{"error": ...}``; without it FastAPI wraps
it as ``{"detail": {...}}``. Role refusals are queued for the Audit_Log via
:func:`~ddi_ai.access.middleware.record_refusal`. Infrastructure failures give
503 ``{"error": "service_unavailable"}``, never protected data.

An invalid, expired or revoked token makes the caller anonymous: public routes
still answer, every other route gets 401 (Req 18.12).

The :class:`Gate` lives on ``app.state.access_gate`` (built by ``create_app``
in task 7.17). Without one, public routes answer anonymously and every other
route is refused with 503. ``Gate.dev_subject`` replaces authentication when
``api.auth.disabled`` is set (development only).

Writers (sign-out, Session revocation, Security_Events; tasks 7.x) must set
``sid_revoked:{sid}`` (TTL = access-token TTL) and ``user_epoch:{uid}`` after
committing ``auth_sessions.revoked_at`` / ``users.security_epoch``. The Gate
only warms a missing epoch key with ``SET NX`` so it never lowers a newer value.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse
from starlette.requests import HTTPConnection

from ddi_ai.access.decide import decide
from ddi_ai.access.middleware import record_refusal
from ddi_ai.access.model import (
    ADMIN,
    ALL_ROLES,
    ANONYMOUS,
    AUTHOR,
    Deny,
    Entitlement,
    Policy,
    ResourceFacts,
    Role,
    Scope,
    Subject,
)
from ddi_ai.access.registry import attach_policy

logger = logging.getLogger(__name__)

SERVICE_UNAVAILABLE = "service_unavailable"
GATE_STATE_ATTR = "access_gate"
SUBJECT_STATE_ATTR = "subject"
MFA_REQUIRED_ROLES: frozenset[Role] = frozenset({ADMIN, AUTHOR})  # Req 17.3
DEFAULT_EPOCH_TTL_SECONDS = 24 * 3600


def user_epoch_key(user_id: str) -> str:
    return f"user_epoch:{user_id}"


def sid_revoked_key(session_id: str) -> str:
    return f"sid_revoked:{session_id}"


def _utc_now() -> datetime:
    return datetime.now(UTC)


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _same_id(a: str, b: str) -> bool:
    """Compare ids as UUIDs when both parse (case/format-insensitive), else as strings."""
    try:
        return uuid.UUID(str(a)) == uuid.UUID(str(b))
    except ValueError:
        return str(a) == str(b)


# ================================================================== errors


class TokenInvalid(Exception):
    """Access token expired, revoked, malformed, wrongly signed or for an unusable account."""


class GateUnavailable(Exception):
    """A dependency of the Gate failed; the request is refused (fail closed)."""


class RevocationCacheError(Exception):
    """Redis could not answer; the Gate falls back to the database."""


class AccessDenied(HTTPException):
    """A refusal. ``body`` is the exact JSON body; it never holds protected content."""

    def __init__(self, status_code: int, body: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        super().__init__(status_code=status_code, detail=body, headers=headers)
        self.body = body

    @classmethod
    def from_deny(cls, deny: Deny) -> AccessDenied:
        headers = {"WWW-Authenticate": "Bearer"} if deny.status == 401 else None
        return cls(deny.status, deny.body(), headers)

    @classmethod
    def unavailable(cls) -> AccessDenied:
        return cls(503, {"error": SERVICE_UNAVAILABLE})


async def access_denied_handler(_request: Any, exc: Exception) -> JSONResponse:
    """Exception handler rendering :class:`AccessDenied` as its bare body (wired in 7.17)."""
    if not isinstance(exc, AccessDenied):
        raise exc
    return JSONResponse(exc.body, status_code=exc.status_code, headers=exc.headers)


# ================================================================== tokens


@dataclass(frozen=True)
class AccessClaims:
    """Verified access-token claims: ``sub``, ``sid``, ``ep`` and the ``kid`` header."""

    user_id: str
    session_id: str
    epoch: int
    kid: str | None = None
    expires_at: datetime | None = None


@runtime_checkable
class TokenVerifier(Protocol):
    """Verifies access tokens (implemented by the JWT keyring, task 7.5).

    Must check the signature with the key named by ``kid`` (unknown or retired
    keys are rejected), the expiry, issuer and token type, and raise
    :class:`TokenInvalid` for every failure. May be sync or async.
    """

    def verify_access(self, token: str) -> AccessClaims | Awaitable[AccessClaims]: ...


# ================================================================== accounts and sessions


@dataclass(frozen=True)
class AccountState:
    """The server-side account fields the Gate needs (one ``users`` row)."""

    user_id: str
    role: Role | None
    security_epoch: int = 0
    is_active: bool = True
    email_verified: bool = False
    mfa_enabled: bool = False
    deletion_state: str | None = None  # None | "pending" | "completed"


@dataclass(frozen=True)
class SessionState:
    """One ``auth_sessions`` row."""

    session_id: str
    user_id: str
    revoked: bool = False
    absolute_expires_at: datetime | None = None
    kind: str = "full"


class AccountStore(Protocol):
    """Database reads of the Gate. Errors propagate; the Gate fails closed on them."""

    async def account(self, user_id: str) -> AccountState | None: ...

    async def session(self, session_id: str) -> SessionState | None: ...


class SqlAccountStore:
    """:class:`AccountStore` over ``users`` and ``auth_sessions`` (migration 0005)."""

    def __init__(self, sessionmaker: Callable[[], Any] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    async def account(self, user_id: str) -> AccountState | None:
        from sqlalchemy import select

        from ddi_ai.db.tables import User

        try:
            uid = uuid.UUID(str(user_id))
        except ValueError:
            return None
        stmt = select(
            User.id, User.role, User.security_epoch, User.is_active, User.deactivated_at,
            User.email_verified_at, User.mfa_enabled, User.deletion_state,
        ).where(User.id == uid)
        async with self._maker()() as session:
            row = (await session.execute(stmt)).one_or_none()
        if row is None:
            return None
        role = row.role if row.role in ALL_ROLES else None  # unknown values: no role (Req 12.7)
        return AccountState(
            user_id=str(row.id),
            role=role,
            security_epoch=int(row.security_epoch or 0),
            is_active=bool(row.is_active) and row.deactivated_at is None,
            email_verified=row.email_verified_at is not None,
            mfa_enabled=bool(row.mfa_enabled),
            deletion_state=row.deletion_state,
        )

    async def session(self, session_id: str) -> SessionState | None:
        from sqlalchemy import select

        from ddi_ai.db.tables import AuthSession

        try:
            sid = uuid.UUID(str(session_id))
        except ValueError:
            return None
        stmt = select(
            AuthSession.id, AuthSession.user_id, AuthSession.revoked_at,
            AuthSession.absolute_expires_at, AuthSession.kind,
        ).where(AuthSession.id == sid)
        async with self._maker()() as session:
            row = (await session.execute(stmt)).one_or_none()
        if row is None:
            return None
        return SessionState(
            session_id=str(row.id),
            user_id=str(row.user_id),
            revoked=row.revoked_at is not None,
            absolute_expires_at=row.absolute_expires_at,
            kind=row.kind,
        )


class EntitlementSource(Protocol):
    """Active Entitlements of a user (Billing_Service). Errors make the Gate fail closed."""

    async def active(self, user_id: str, now: datetime) -> Iterable[Entitlement]: ...


class TermsSource(Protocol):
    """Whether the user must re-accept the current legal documents (Req 22.7)."""

    async def needs_terms(self, user_id: str) -> bool: ...


# ================================================================== revocation cache


@dataclass(frozen=True)
class CachedRevocation:
    """Redis view: ``epoch`` is ``None`` when ``user_epoch:{uid}`` is absent (cold cache)."""

    epoch: int | None
    sid_revoked: bool


class RevocationCache(Protocol):
    async def lookup(self, user_id: str, session_id: str) -> CachedRevocation:
        """One round trip; raises :class:`RevocationCacheError` when it cannot answer."""
        ...

    async def remember_epoch(self, user_id: str, epoch: int) -> None:
        """Best effort: set the epoch key only if absent (never lowers a newer value)."""
        ...


def _parse_epoch(raw: Any) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("ascii", "strict")
    return int(raw)


class RedisRevocationCache:
    """:class:`RevocationCache` over Redis (shared by all API workers, Req 18.5).

    Uses the synchronous ``redis`` client like the rest of the code base, run in
    a worker thread so the event loop is not blocked. Pass ``client`` or ``url``.
    """

    def __init__(
        self,
        client: Any = None,
        *,
        url: str | None = None,
        socket_timeout: float = 0.25,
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
        self.epoch_ttl_seconds = epoch_ttl_seconds

    async def lookup(self, user_id: str, session_id: str) -> CachedRevocation:
        keys = [user_epoch_key(user_id), sid_revoked_key(session_id)]
        try:
            epoch_raw, revoked_raw = await asyncio.to_thread(self._client.mget, keys)
            epoch = _parse_epoch(epoch_raw)
        except Exception as exc:  # noqa: BLE001 - any Redis/parse failure means "ask the database"
            raise RevocationCacheError(type(exc).__name__) from exc
        return CachedRevocation(epoch=epoch, sid_revoked=revoked_raw is not None)

    async def remember_epoch(self, user_id: str, epoch: int) -> None:
        try:
            await asyncio.to_thread(
                self._client.set, user_epoch_key(user_id), int(epoch), nx=True, ex=self.epoch_ttl_seconds
            )
        except Exception as exc:  # noqa: BLE001 - warming the cache is optional
            logger.debug("could not warm user epoch cache (%s)", type(exc).__name__)


class InMemoryRevocationCache:
    """Per-process :class:`RevocationCache` (tests, single-process dev).

    ``available = False`` simulates a Redis outage.
    """

    def __init__(self) -> None:
        self.epochs: dict[str, int] = {}
        self.revoked_sessions: set[str] = set()
        self.available = True

    def _check(self) -> None:
        if not self.available:
            raise RevocationCacheError("cache unavailable")

    async def lookup(self, user_id: str, session_id: str) -> CachedRevocation:
        self._check()
        return CachedRevocation(self.epochs.get(user_id), session_id in self.revoked_sessions)

    async def remember_epoch(self, user_id: str, epoch: int) -> None:
        if self.available:
            self.epochs.setdefault(user_id, int(epoch))

    # Writer side (what sign-out / Security_Events do in Redis).
    def bump_epoch(self, user_id: str, epoch: int) -> None:
        self.epochs[user_id] = int(epoch)

    def revoke_session(self, session_id: str) -> None:
        self.revoked_sessions.add(session_id)


# ================================================================== resolvers


@dataclass(frozen=True)
class RequiredScope:
    """Richer Entitlement resolver result: scope plus Preview_Lesson flag and Plan ref."""

    scope: Scope | None
    plan_ref: str | None = None
    is_preview: bool = False


# Resolvers take the connection and return (or await) their value. Owner resolvers
# return the owner id or None for "not found"; Entitlement resolvers return a
# Scope, a RequiredScope or None.
OwnerResolver = Callable[[HTTPConnection], Any]
NOT_FOUND_ERRORS: tuple[type[BaseException], ...] = (LookupError, ValueError)


def owner_by_path_param(param: str, lookup: Callable[[str], Any]) -> OwnerResolver:
    """Owner resolver reading path parameter ``param`` and calling ``lookup(id)``.

    ``lookup`` returns (or awaits to) the owner id, or ``None`` when the object
    does not exist. A missing or empty parameter, and a lookup raising
    ``LookupError``/``ValueError`` (unknown id, malformed UUID), also mean "not
    found", so every miss gets the same 404 as another user's object.
    """

    async def resolve_owner(conn: HTTPConnection) -> str | None:
        raw = conn.path_params.get(param)
        if raw is None or str(raw) == "":
            return None
        try:
            owner = await _maybe_await(lookup(str(raw)))
        except NOT_FOUND_ERRORS:
            return None
        return None if owner is None else str(owner)

    return resolve_owner


def _without_resolvers(spec: Policy) -> Policy:
    return replace(spec, owner=None, entitlement=None)


# ================================================================== gate


def bearer_token(conn: HTTPConnection) -> str | None:
    """The Bearer access token from ``Authorization``, or ``None``."""
    header = conn.headers.get("authorization")
    if not header:
        return None
    scheme, _, value = header.partition(" ")
    value = value.strip()
    if scheme.lower() != "bearer" or not value:
        return None
    return value


@dataclass
class Gate:
    """Builds Subjects and enforces Policies. One per app (``app.state.access_gate``)."""

    verifier: TokenVerifier
    accounts: AccountStore
    cache: RevocationCache | None = None
    entitlements: EntitlementSource | None = None
    terms: TermsSource | None = None
    clock: Callable[[], datetime] = field(default=_utc_now)
    dev_subject: Subject | None = None  # api.auth.disabled (development only)

    # ---------------------------------------------------------------- subject

    async def authenticate(self, token: str) -> Subject:
        """Subject for ``token``. Raises :class:`TokenInvalid` or :class:`GateUnavailable`."""
        try:
            claims = await _maybe_await(self.verifier.verify_access(token))
        except TokenInvalid:
            raise
        except Exception as exc:  # noqa: BLE001 - e.g. keyring unreadable
            raise GateUnavailable("token verifier failed") from exc
        if not isinstance(claims, AccessClaims) or not claims.user_id or not claims.session_id:
            raise TokenInvalid("incomplete claims")

        account = await self._db(self.accounts.account(claims.user_id))
        if account is None or not account.is_active or account.deletion_state == "completed":
            raise TokenInvalid("account unavailable")

        session_kind = await self._check_revocation(claims, account)
        role = account.role if account.role in ALL_ROLES else None
        mfa_pending = (role in MFA_REQUIRED_ROLES and not account.mfa_enabled) or session_kind == "mfa_enrolment"

        entitlements: frozenset[Entitlement] = frozenset()
        if self.entitlements is not None:
            entitlements = frozenset(await self._db(self.entitlements.active(account.user_id, self.clock())))
        needs_terms = bool(await self._db(self.terms.needs_terms(account.user_id))) if self.terms else False

        return Subject(
            user_id=account.user_id,  # canonical id from the row
            role=role,
            email_verified=account.email_verified,
            needs_terms=needs_terms,
            mfa_pending=mfa_pending,
            entitlements=entitlements,
            deletion_pending=account.deletion_state == "pending",
        )

    async def _db(self, awaitable: Awaitable[Any]) -> Any:
        try:
            return await awaitable
        except Exception as exc:  # noqa: BLE001 - fail closed on any store failure
            logger.error("access gate store failed (%s); refusing request", type(exc).__name__)
            raise GateUnavailable("store failed") from exc

    async def _check_revocation(self, claims: AccessClaims, account: AccountState) -> str | None:
        """Raise :class:`TokenInvalid` if the Session or epoch is revoked; returns the Session kind if read."""
        cached: CachedRevocation | None = None
        if self.cache is not None:
            try:
                cached = await self.cache.lookup(claims.user_id, claims.session_id)
            except RevocationCacheError as exc:
                logger.warning("revocation cache unavailable (%s); using the database", exc)
            except Exception as exc:  # noqa: BLE001 - treat like an outage
                logger.warning("revocation cache failed (%s); using the database", type(exc).__name__)

        if cached is not None and cached.sid_revoked:
            raise TokenInvalid("session revoked")
        epoch = account.security_epoch
        if cached is not None and cached.epoch is not None:
            epoch = max(epoch, cached.epoch)
        if claims.epoch < epoch:
            raise TokenInvalid("token predates a security event")

        if cached is not None and cached.epoch is not None:
            return None  # warm cache: Redis is authoritative for sid revocation

        # Redis down or cold: the Session row decides (fail closed if it cannot be read).
        session = await self._db(self.accounts.session(claims.session_id))
        if session is None or session.revoked or not _same_id(session.user_id, claims.user_id):
            raise TokenInvalid("session revoked or unknown")
        if session.absolute_expires_at is not None and self.clock() >= session.absolute_expires_at:
            raise TokenInvalid("session expired")
        if cached is not None and self.cache is not None:
            await self.cache.remember_epoch(claims.user_id, account.security_epoch)
        return session.kind

    async def subject_for(self, conn: HTTPConnection) -> Subject:
        """Subject of the caller (``ANONYMOUS`` without a token). May raise like :meth:`authenticate`."""
        if self.dev_subject is not None:
            return self.dev_subject
        token = bearer_token(conn)
        if token is None:
            return ANONYMOUS
        return await self.authenticate(token)

    # ---------------------------------------------------------------- enforcement

    async def enforce(self, conn: HTTPConnection, spec: Policy) -> Subject:
        """Allow (returning the Subject) or raise :class:`AccessDenied`."""
        try:
            subject = await self.subject_for(conn)
        except TokenInvalid:
            subject = ANONYMOUS  # decide() turns this into 401 on non-public routes
        except GateUnavailable:
            if spec.public:
                subject = ANONYMOUS
            else:
                raise AccessDenied.unavailable() from None

        now = self.clock()
        # Steps 1-7 first, without touching the requested object.
        pre = decide(subject, _without_resolvers(spec), ResourceFacts(now=now))
        if isinstance(pre, Deny):
            self._refuse(conn, pre, subject)
        if not spec.public and (spec.owner is not None or spec.entitlement is not None):
            facts = await self._facts(conn, spec, now)
            decision = decide(subject, spec, facts)
            if isinstance(decision, Deny):
                self._refuse(conn, decision, subject)

        setattr(conn.state, SUBJECT_STATE_ATTR, subject)
        return subject

    @staticmethod
    def _refuse(conn: HTTPConnection, deny: Deny, subject: Subject) -> None:
        record_refusal(conn, deny, user_id=subject.user_id)  # audited (role) refusals only
        raise AccessDenied.from_deny(deny)

    async def _resolve(self, resolver: Callable[..., Any], conn: HTTPConnection) -> Any:
        try:
            return await _maybe_await(resolver(conn))
        except NOT_FOUND_ERRORS:
            return None
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - fail closed without revealing anything
            logger.error("access resolver failed (%s); refusing request", type(exc).__name__)
            raise AccessDenied.unavailable() from None

    async def _facts(self, conn: HTTPConnection, spec: Policy, now: datetime) -> ResourceFacts:
        exists, owner_id = True, None
        if spec.owner is not None:
            owner = await self._resolve(spec.owner, conn)
            owner_id = None if owner is None else str(owner)
            exists = owner_id is not None
            if not exists:
                return ResourceFacts(now=now, exists=False)  # 404; skip the Entitlement lookup

        scope: Scope | None = None
        plan_ref: str | None = None
        is_preview = False
        if spec.entitlement is not None:
            required = await self._resolve(spec.entitlement, conn)
            if isinstance(required, RequiredScope):
                scope, plan_ref, is_preview = required.scope, required.plan_ref, required.is_preview
            elif isinstance(required, Scope):
                scope = required
            elif required is not None:
                logger.error("entitlement resolver returned %s; refusing", type(required).__name__)
            # scope None with an Entitlement policy: decide() refuses (fail closed).
        return ResourceFacts(
            now=now, scope=scope, exists=exists, owner_id=owner_id, is_preview=is_preview, plan_ref=plan_ref
        )


# ================================================================== FastAPI glue


def get_gate(conn: HTTPConnection) -> Gate | None:
    """The app's :class:`Gate` (``app.state.access_gate``); tests override this dependency."""
    gate = getattr(conn.app.state, GATE_STATE_ATTR, None)
    return gate if isinstance(gate, Gate) else None


def require(spec: Policy) -> Callable[..., Awaitable[Subject]]:
    """FastAPI dependency declaring and enforcing ``spec``; resolves to the caller's Subject.

    Use as ``subject: Subject = Depends(require(P))`` or in ``dependencies=[...]``.
    """
    if not isinstance(spec, Policy):
        raise TypeError(f"expected a Policy, got {type(spec).__name__}")

    async def access_gate(conn: HTTPConnection, gate: Gate | None = Depends(get_gate)) -> Subject:
        if gate is None:
            if spec.public:
                return ANONYMOUS
            logger.error("no access gate configured; refusing request")
            raise AccessDenied.unavailable()
        return await gate.enforce(conn, spec)

    return attach_policy(access_gate, spec)


def current_subject(conn: HTTPConnection) -> Subject:
    """The Subject stored by :func:`require` for this request (``ANONYMOUS`` if none)."""
    subject = getattr(conn.state, SUBJECT_STATE_ATTR, None)
    return subject if isinstance(subject, Subject) else ANONYMOUS


__all__ = [
    "SERVICE_UNAVAILABLE",
    "AccessClaims",
    "AccessDenied",
    "AccountState",
    "AccountStore",
    "CachedRevocation",
    "EntitlementSource",
    "Gate",
    "GateUnavailable",
    "InMemoryRevocationCache",
    "OwnerResolver",
    "RedisRevocationCache",
    "RequiredScope",
    "RevocationCache",
    "RevocationCacheError",
    "SessionState",
    "SqlAccountStore",
    "TermsSource",
    "TokenInvalid",
    "TokenVerifier",
    "access_denied_handler",
    "bearer_token",
    "current_subject",
    "get_gate",
    "owner_by_path_param",
    "require",
    "sid_revoked_key",
    "user_epoch_key",
]
