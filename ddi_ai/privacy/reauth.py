"""Privacy re-authentication claim (paid-access task 13.1; Req 21.1, 21.2, 21.9, 23.2).

``POST /api/privacy/reauth`` (:mod:`ddi_ai.api.routers.privacy`) calls
:meth:`ReauthService.reauthenticate`. Data export, account deletion and the
Admin security actions (revoke all Sessions, rotate the JWT key) then require a
fresh claim through :func:`require_recent_reauth` or
``app.state.reauth_checker`` (:class:`ReauthChecker`).

Checks, in order
    1. The caller's account exists, can sign in and has no pending deletion.
    2. The password is verified with the Auth_Service's argon2 hasher (always,
       so a locked account costs the same work).
    3. A locked account (:mod:`ddi_ai.accounts.lockout`) is refused, even with
       the correct password. The attempt is not counted (the lock cannot grow).
    4. A wrong password counts toward the lockout (Req 21.9, 17.6).
    5. With MFA enrolled a code is required. A missing code is answered with
       ``mfa_code_required`` and is not counted; an invalid code
       (:meth:`MfaService.verify`, TOTP or unused recovery code) counts.
    6. On success the failure count is cleared and a :class:`ReauthClaim` is
       stored for :data:`REAUTH_TTL_SECONDS` (5 minutes).

Every outcome writes a ``privacy.reauth`` Audit_Log entry (user id, session id,
reason or method; never the password or code). If the success entry cannot be
written the claim is deleted and the error propagates.

Claim storage
    The claim is bound to the Session id from the access token. Redis keys
    (:class:`RedisReauthStore`): ``{prefix}sid:{session_id}`` holds the claim
    (JSON: user id, issue and expiry time, method) and ``{prefix}user:{user_id}``
    the user's latest re-authenticated Session id, both with a 5-minute TTL.
    :class:`InMemoryReauthStore` has the same behaviour for tests.

Freshness (:meth:`ReauthChecker.is_fresh`)
    A claim is fresh while ``issued_at <= now < expires_at``. The reference can be:

    * :class:`~ddi_ai.access.gate.AccessClaims` (or anything with ``session_id``):
      the claim of that Session, which must belong to the same user. This is the
      strict, Session-bound check used by :func:`require_recent_reauth`.
    * a Session id (``str`` or ``UUID``): the claim of that Session. If no claim
      has that id, the value is tried as a user id (below).
    * a :class:`~ddi_ai.access.model.Subject` (anything with ``user_id`` and no
      ``session_id``): the user's latest claim. This is weaker than the Session
      check because it accepts a claim made in another of the user's Sessions;
      prefer passing the access claims.

    Store errors make :meth:`ReauthChecker.is_fresh` return False (fail closed).
"""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import json
import logging
import math
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from fastapi import Depends, Request

from ddi_ai.access.gate import AccessClaims, Gate, TokenInvalid, bearer_token, get_gate
from ddi_ai.accounts.mfa import Hasher, MfaCodeInvalid
from ddi_ai.security.audit import AuditEntry
from ddi_ai.security.errors import ApiError

if TYPE_CHECKING:  # pragma: no cover
    import redis

    from ddi_ai.accounts.lockout import Lockout
    from ddi_ai.accounts.mfa import MfaService
    from ddi_ai.accounts.service import AccountStore, AuthService

__all__ = [
    "ACTION_REAUTH",
    "DEFAULT_KEY_PREFIX",
    "REAUTH_CHECKER_STATE_ATTR",
    "REAUTH_SERVICE_STATE_ATTR",
    "REAUTH_TTL_SECONDS",
    "InMemoryReauthStore",
    "ReauthChecker",
    "ReauthClaim",
    "ReauthError",
    "ReauthFailed",
    "ReauthLocked",
    "ReauthMfaRequired",
    "ReauthService",
    "ReauthStore",
    "ReauthUnavailable",
    "RedisReauthStore",
    "get_reauth_checker",
    "get_reauth_service",
    "require_recent_reauth",
]

logger = logging.getLogger(__name__)

REAUTH_TTL_SECONDS = 300  # 5 minutes (Req 21.1, 21.2, 23.2)
ACTION_REAUTH = "privacy.reauth"
DEFAULT_KEY_PREFIX = "ddi:reauth:"
DEFAULT_SOCKET_TIMEOUT_SECONDS = 2.0
MAX_PASSWORD_INPUT = 1024  # longer input is verified as "" (same argon2 cost), as at sign-in
REAUTH_SERVICE_STATE_ATTR = "reauth_service"
REAUTH_CHECKER_STATE_ATTR = "reauth_checker"

Method = Literal["password", "totp", "recovery"]
Clock = Callable[[], float]  # unix seconds
AuditSink = Callable[[AuditEntry], Awaitable[Any]]
LockoutNotice = Callable[[uuid.UUID, "str | None"], Awaitable[Any]]

REAUTH_FAILED_MESSAGE = "Re-authentication failed. Check your password and code and try again."
MFA_CODE_REQUIRED_MESSAGE = "Enter the code from your authenticator app (or a recovery code)."
REAUTH_REQUIRED_MESSAGE = "Confirm your password (and MFA code) to continue."
UNAVAILABLE_MESSAGE = "Re-authentication is temporarily unavailable. Try again shortly."


# ==================================================================== errors


class ReauthError(Exception):
    """Base class; ``code`` and ``status`` are what the API returns, ``str()`` is the message."""

    code = "reauth_failed"
    status = 400
    retry_after_s: float | None = None


class ReauthFailed(ReauthError):
    """Wrong password, invalid MFA code or an account that cannot re-authenticate (one message)."""

    def __init__(self) -> None:
        super().__init__(REAUTH_FAILED_MESSAGE)


class ReauthMfaRequired(ReauthError):
    """MFA is enrolled and no code was sent. Not counted toward the lockout."""

    code = "mfa_code_required"

    def __init__(self) -> None:
        super().__init__(MFA_CODE_REQUIRED_MESSAGE)


class ReauthLocked(ReauthError):
    """The account is locked after too many failed attempts (Req 17.6)."""

    code = "account_locked"
    status = 429

    def __init__(self, retry_after_s: float | None) -> None:
        minutes = max(1, math.ceil((retry_after_s or 60) / 60))
        super().__init__(
            f"Too many failed attempts. Try again in {minutes} minute{'s' if minutes != 1 else ''}."
        )
        self.retry_after_s = retry_after_s


class ReauthUnavailable(RuntimeError):
    """The claim store could not be reached; callers fail closed."""


# ==================================================================== claim


@dataclass(frozen=True)
class ReauthClaim:
    """A successful re-authentication of ``user_id`` in Session ``session_id``."""

    session_id: str
    user_id: str
    issued_at: float  # unix seconds
    expires_at: float
    method: Method = "password"

    def is_valid(self, now: float) -> bool:
        return self.issued_at <= now < self.expires_at

    @property
    def expires_at_dt(self) -> datetime:
        return datetime.fromtimestamp(self.expires_at, UTC)

    def to_json(self) -> str:
        return json.dumps(
            {"u": self.user_id, "iat": self.issued_at, "exp": self.expires_at, "m": self.method},
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, session_id: str, raw: Any) -> ReauthClaim | None:
        """Parse a stored claim; malformed data is ``None`` (treated as no claim)."""
        try:
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            data = json.loads(raw)
            user_id = _norm_id(data["u"])
            method = data.get("m", "password")
            if user_id is None or method not in ("password", "totp", "recovery"):
                return None
            return cls(session_id, user_id, float(data["iat"]), float(data["exp"]), method)
        except (TypeError, ValueError, KeyError, UnicodeDecodeError):
            return None


def _norm_id(value: object) -> str | None:
    """Canonical UUID text of a Session or user id, else ``None``."""
    if isinstance(value, uuid.UUID):
        return str(value)
    if not isinstance(value, str) or not value or len(value) > 64:
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def _timestamp(now: object, clock: Clock) -> float:
    if now is None:
        return float(clock())
    if isinstance(now, datetime):
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        return now.timestamp()
    if isinstance(now, (int, float)) and not isinstance(now, bool):
        return float(now)
    raise TypeError("now must be a datetime, unix seconds or None")


def _safe_ip(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


# ==================================================================== stores


@runtime_checkable
class ReauthStore(Protocol):
    """Claim storage. Expiry is checked by :class:`ReauthChecker`; stores may also drop old claims."""

    async def put(self, claim: ReauthClaim) -> None: ...

    async def get(self, session_id: str) -> ReauthClaim | None: ...

    async def latest_for_user(self, user_id: str) -> ReauthClaim | None: ...

    async def delete(self, session_id: str) -> None: ...


class InMemoryReauthStore:
    """Per-process store for tests and DB-less development."""

    def __init__(self) -> None:
        self.claims: dict[str, ReauthClaim] = {}
        self.latest: dict[str, str] = {}  # user id -> Session id
        self._lock = threading.Lock()

    async def put(self, claim: ReauthClaim) -> None:
        with self._lock:
            # Drop claims that had expired when this one was issued (bounded memory).
            for sid in [s for s, c in self.claims.items() if c.expires_at <= claim.issued_at]:
                del self.claims[sid]
            self.claims[claim.session_id] = claim
            self.latest[claim.user_id] = claim.session_id

    async def get(self, session_id: str) -> ReauthClaim | None:
        with self._lock:
            return self.claims.get(session_id)

    async def latest_for_user(self, user_id: str) -> ReauthClaim | None:
        with self._lock:
            sid = self.latest.get(user_id)
            claim = self.claims.get(sid) if sid is not None else None
        return claim if claim is not None and claim.user_id == user_id else None

    async def delete(self, session_id: str) -> None:
        with self._lock:
            self.claims.pop(session_id, None)


class RedisReauthStore:
    """Claims in Redis (sync ``redis`` client run in a worker thread). Pass ``client`` or ``url``."""

    def __init__(
        self,
        client: redis.Redis | None = None,
        *,
        url: str | None = None,
        key_prefix: str = DEFAULT_KEY_PREFIX,
        socket_timeout: float = DEFAULT_SOCKET_TIMEOUT_SECONDS,
    ) -> None:
        if (client is None) == (url is None):
            raise ValueError("pass exactly one of client or url")
        if not key_prefix:
            raise ValueError("key_prefix must not be empty")
        if client is None:
            import redis as redis_lib

            client = redis_lib.Redis.from_url(
                url, socket_timeout=socket_timeout, socket_connect_timeout=socket_timeout
            )
        self.client = client
        self.key_prefix = key_prefix

    def sid_key(self, session_id: str) -> str:
        return f"{self.key_prefix}sid:{session_id}"

    def user_key(self, user_id: str) -> str:
        return f"{self.key_prefix}user:{user_id}"

    def _errors(self) -> tuple[type[BaseException], ...]:
        from redis.exceptions import RedisError

        return (RedisError, OSError)

    async def _run(self, fn: Callable[[], Any]) -> Any:
        try:
            return await asyncio.to_thread(fn)
        except self._errors() as exc:
            raise ReauthUnavailable(f"re-auth store unavailable ({type(exc).__name__})") from exc

    async def put(self, claim: ReauthClaim) -> None:
        ttl_ms = max(1, math.ceil((claim.expires_at - claim.issued_at) * 1000))

        def write() -> None:
            pipe = self.client.pipeline(transaction=True)
            pipe.set(self.sid_key(claim.session_id), claim.to_json(), px=ttl_ms)
            pipe.set(self.user_key(claim.user_id), claim.session_id, px=ttl_ms)
            pipe.execute()

        await self._run(write)

    async def get(self, session_id: str) -> ReauthClaim | None:
        raw = await self._run(lambda: self.client.get(self.sid_key(session_id)))
        return None if raw is None else ReauthClaim.from_json(session_id, raw)

    async def latest_for_user(self, user_id: str) -> ReauthClaim | None:
        raw = await self._run(lambda: self.client.get(self.user_key(user_id)))
        if raw is None:
            return None
        sid = _norm_id(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
        claim = await self.get(sid) if sid is not None else None
        return claim if claim is not None and claim.user_id == user_id else None

    async def delete(self, session_id: str) -> None:
        await self._run(lambda: self.client.delete(self.sid_key(session_id)))


# ==================================================================== checker


class ReauthChecker:
    """Answers "did this Session (or user) re-authenticate within the last 5 minutes?"."""

    def __init__(self, store: ReauthStore, *, clock: Clock = time.time) -> None:
        self.store = store
        self.clock = clock

    async def claim_for(self, ref: object, now: object = None) -> ReauthClaim | None:
        """The fresh claim for ``ref`` (see the module docstring), else ``None``.

        Raises :class:`ReauthUnavailable` when the store cannot answer.
        """
        ts = _timestamp(now, self.clock)
        claim: ReauthClaim | None = None
        if isinstance(ref, (str, uuid.UUID)):
            key = _norm_id(ref)
            if key is None:
                return None
            claim = await self.store.get(key)
            if claim is None:
                claim = await self.store.latest_for_user(key)
        elif getattr(ref, "session_id", None) is not None:
            sid = _norm_id(getattr(ref, "session_id", None))
            if sid is None:
                return None
            claim = await self.store.get(sid)
            owner = getattr(ref, "user_id", None)
            if claim is not None and owner is not None and _norm_id(owner) != claim.user_id:
                return None
        elif getattr(ref, "user_id", None) is not None:
            uid = _norm_id(getattr(ref, "user_id", None))
            if uid is None:
                return None
            claim = await self.store.latest_for_user(uid)
        return claim if claim is not None and claim.is_valid(ts) else None

    async def is_fresh(self, subject_or_session_id: object, now: object = None) -> bool:
        """True while a claim for the reference is less than 5 minutes old. Fails closed."""
        try:
            return await self.claim_for(subject_or_session_id, now) is not None
        except ReauthUnavailable as exc:
            logger.error("re-auth check failed closed (%s)", exc)
            return False


# ==================================================================== service


class ReauthService:
    """Password (+ MFA) re-authentication that records a 5-minute Session-bound claim.

    ``accounts``, ``hasher``, ``mfa``, ``lockout`` and ``audit`` are the
    Auth_Service's collaborators (:meth:`from_auth_service`). ``on_lockout`` is
    awaited once when a failure here creates a lock (the lockout notice).
    """

    def __init__(
        self,
        accounts: AccountStore,
        *,
        hasher: Hasher,
        mfa: MfaService,
        lockout: Lockout,
        audit: AuditSink,
        store: ReauthStore,
        on_lockout: LockoutNotice | None = None,
        clock: Clock = time.time,
        ttl: float = REAUTH_TTL_SECONDS,
    ) -> None:
        if not ttl > 0:
            raise ValueError("ttl must be positive")
        self.accounts = accounts
        self.hasher = hasher
        self.mfa = mfa
        self.lockout = lockout
        self.audit = audit
        self.store = store
        self.on_lockout = on_lockout
        self.clock = clock
        self.ttl = float(ttl)

    @classmethod
    def from_auth_service(cls, service: AuthService, store: ReauthStore, **kwargs: Any) -> ReauthService:
        """Reuse the Auth_Service's account store, hasher, MFA, lockout, audit sink and lockout notice."""
        kwargs.setdefault("on_lockout", service._lockout_notice)  # noqa: SLF001 - same notice as sign-in
        return cls(
            service.accounts,
            hasher=service.hasher,
            mfa=service.mfa,
            lockout=service.lockout,
            audit=service.audit,
            store=store,
            **kwargs,
        )

    def checker(self) -> ReauthChecker:
        return ReauthChecker(self.store, clock=self.clock)

    async def _audit(
        self,
        outcome: Literal["success", "failure"],
        user_id: object,
        ip: str | None,
        details: Mapping[str, Any],
    ) -> None:
        uid = str(user_id) if user_id is not None else None
        await self.audit(
            AuditEntry(
                action=ACTION_REAUTH,
                outcome=outcome,
                actor_id=uid,
                target_id=uid,
                source_ip=_safe_ip(ip),
                details=dict(details),
                ts=datetime.fromtimestamp(self.clock(), UTC),
            )
        )

    async def _count_failure(self, user_id: uuid.UUID, ip: str | None) -> bool:
        """Count one failed attempt toward the lockout (Req 21.9); True when now locked."""
        outcome = self.lockout.record_failure(user_id)
        if outcome.send_notice and self.on_lockout is not None:
            try:
                result = self.on_lockout(user_id, ip)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:  # noqa: BLE001 - the notice must not change the response
                logger.error("lockout notice failed (%s)", type(exc).__name__)
        return outcome.locked

    async def reauthenticate(
        self,
        user_id: object,
        session_id: object,
        password: object,
        code: object = None,
        *,
        ip: str | None = None,
    ) -> ReauthClaim:
        """Verify password (+ MFA where enrolled) and record the claim. See the module docstring.

        Raises :class:`ReauthFailed`, :class:`ReauthMfaRequired` or :class:`ReauthLocked`.
        """
        uid_text, sid = _norm_id(user_id), _norm_id(session_id)
        if uid_text is None or sid is None:
            await self._audit("failure", uid_text, ip, {"reason": "invalid_session"})
            raise ReauthFailed()
        uid = uuid.UUID(uid_text)
        base = {"session_id": sid}

        account = await self.accounts.get(uid)
        if account is None or not account.can_sign_in or account.deletion_state is not None:
            await self._audit("failure", uid, ip, {**base, "reason": "account_unavailable"})
            raise ReauthFailed()

        submitted = password if isinstance(password, str) and len(password) <= MAX_PASSWORD_INPUT else ""
        password_ok = await asyncio.to_thread(self.hasher.verify, account.password_hash, submitted)
        remaining = self.lockout.lock_remaining(uid)
        if remaining is not None:
            await self._audit("failure", uid, ip, {**base, "reason": "locked"})
            raise ReauthLocked(remaining)
        if not password_ok:
            locked = await self._count_failure(uid, ip)
            await self._audit("failure", uid, ip, {**base, "reason": "wrong_password", "locked": locked})
            if locked:
                raise ReauthLocked(self.lockout.lock_remaining(uid))
            raise ReauthFailed()

        method: Method = "password"
        if await self.mfa.is_enabled(uid):
            if code is None or (isinstance(code, str) and not code.strip()):
                await self._audit("failure", uid, ip, {**base, "reason": "mfa_code_missing"})
                raise ReauthMfaRequired()
            try:
                method = await self.mfa.verify(uid, code)
            except MfaCodeInvalid:
                locked = await self._count_failure(uid, ip)
                await self._audit("failure", uid, ip, {**base, "reason": "invalid_code", "locked": locked})
                if locked:
                    raise ReauthLocked(self.lockout.lock_remaining(uid)) from None
                raise ReauthFailed() from None

        self.lockout.record_success(uid)
        now = float(self.clock())
        claim = ReauthClaim(sid, uid_text, now, now + self.ttl, method)
        await self.store.put(claim)
        try:
            await self._audit("success", uid, ip, {**base, "method": method, "expires_in_s": int(self.ttl)})
        except Exception:
            try:
                await self.store.delete(sid)
            except ReauthUnavailable:
                logger.error("re-auth claim could not be removed after an audit failure")
            raise
        return claim


# ==================================================================== FastAPI dependencies


def get_reauth_service(request: Request) -> ReauthService:
    """``app.state.reauth_service`` (wired at startup); 503 when missing."""
    service = getattr(request.app.state, REAUTH_SERVICE_STATE_ATTR, None)
    if not isinstance(service, ReauthService):
        raise ApiError(503, "service_unavailable", UNAVAILABLE_MESSAGE)
    return service


def get_reauth_checker(request: Request) -> ReauthChecker:
    """``app.state.reauth_checker``, else the checker of ``app.state.reauth_service``; 503 when neither."""
    state = request.app.state
    checker = getattr(state, REAUTH_CHECKER_STATE_ATTR, None)
    if checker is None:
        service = getattr(state, REAUTH_SERVICE_STATE_ATTR, None)
        if isinstance(service, ReauthService):
            checker = service.checker()
            setattr(state, REAUTH_CHECKER_STATE_ATTR, checker)
    if checker is None:
        raise ApiError(503, "service_unavailable", UNAVAILABLE_MESSAGE)
    return checker  # type: ignore[no-any-return]


async def session_claims(request: Request, gate: Gate | None = Depends(get_gate)) -> AccessClaims:
    """Verified claims (``sub``, ``sid``) of the caller's access token; 401 without one."""
    token = bearer_token(request)
    if gate is None or token is None:
        raise ApiError(401, "unauthorized", "Authentication is required.")
    try:
        claims = gate.verifier.verify_access(token)
        if inspect.isawaitable(claims):
            claims = await claims
    except TokenInvalid:
        raise ApiError(401, "unauthorized", "Authentication is required.") from None
    if not isinstance(claims, AccessClaims) or not claims.session_id:
        raise ApiError(401, "unauthorized", "Authentication is required.")
    return claims


async def require_recent_reauth(
    request: Request, claims: AccessClaims = Depends(session_claims)
) -> ReauthClaim:
    """Dependency: a claim for *this* Session from the last 5 minutes, else 403 ``reauth_required``.

    Use next to the route's ``require(Policy)``; it does not replace it.
    """
    checker = get_reauth_checker(request)
    try:
        claim = await checker.claim_for(claims)
    except ReauthUnavailable as exc:
        logger.error("re-auth check unavailable (%s)", exc)
        raise ApiError(503, "service_unavailable", UNAVAILABLE_MESSAGE) from None
    if claim is None:
        raise ApiError(403, "reauth_required", REAUTH_REQUIRED_MESSAGE)
    return claim
