"""Auth, MFA and Session routes (paid-access task 7.16; Req 5, 6, 17, 18).

All flows run through :class:`luim.accounts.service.AuthService`; this module
only adds HTTP concerns: request validation, per-IP / per-address rate limits,
the refresh-token cookie and the CSRF cookie.

Routes (prefix ``/api/auth``)
    ==========================  ======  ===================================================
    ``POST /register``          public  202 for new *and* existing addresses (Req 5.1, 5.5)
    ``POST /verify``            public  204; every bad link is 400 ``link_invalid`` (Req 6.7)
    ``POST /verify/resend``     public  202 (Req 6.1, 6.5, 6.6)
    ``POST /password-reset``    public  202 (Req 6.4, 6.5, 6.6)
    ``POST /password-reset/complete``  public  204 / 400 ``link_invalid`` / 422 password rule
    ``POST /sign-in``           public  200 Session, MFA challenge or restricted enrolment Session
    ``POST /mfa/challenge``     public  200 Session after a TOTP or recovery code (Req 17.10)
    ``POST /mfa/enrol``         signed in (also restricted Sessions): new TOTP secret
    ``POST /mfa/enrol/confirm`` signed in: enables MFA, returns 10 recovery codes once; a
                                restricted ``mfa_enrolment`` Session is swapped for a full one
    ``POST /mfa/disable``       signed in: password + TOTP; Security_Event (Req 17.4)
    ``POST /mfa/recovery-codes`` signed in: password + TOTP; regenerates the codes (Req 17.5)
    ``POST /refresh``           public  rotates the cookie (Req 18.2); any failure is 401
                                ``signin_required`` and clears the cookies (Req 18.3, 18.11)
    ``POST /sign-out``          signed in: revokes this Session, clears the cookies (Req 18.4)
    ``GET /me``, ``POST /change-password``  legacy (task 28.2) until 7.17 moves them to the Gate
    ==========================  ======  ===================================================

Cookies (Req 18.6)
    The refresh token only ever travels in ``__Host-ddi_rt`` (HttpOnly, Secure,
    SameSite=Strict, Path=/, no Domain). Response bodies carry the access token
    only. When ``app.state.csrf_key`` is set, the Session-bound CSRF token is
    set with :func:`luim.security.csrf.csrf_cookie_header` next to it and
    cleared with it.

Rate limits (Req 5.9, 6.5, 6.6, 17.7)
    Checked before any credential check, token lookup or mail job:
    per IP and endpoint per 60 s (``endpoint_per_minute``, 429 + ``Retry-After``
    in seconds) for sign-up, sign-in, MFA codes and the reset / resend routes;
    per IP per rolling hour for resend and reset mails (``mail_per_hour``, 429
    stating the minutes); per address per hour, which answers the normal 202 and
    sends nothing so account existence is not disclosed. A limiter outage is a
    503 (fail closed).

Dependencies (wired by task 7.17, overridable in tests) read ``app.state``:
``auth_service`` (:class:`AuthService`), ``session_manager`` (defaults to
``auth_service.sessions``), ``auth_rate_limiter`` (``RedisRateLimiter``; a
per-process ``InMemoryRateLimiter`` is created with a warning when missing),
``auth_limits`` (:class:`AuthRateLimits`) and ``csrf_key``. Signed-in routes use
the Access_Gate (``app.state.access_gate``) through ``require(Policy)``.

Every route declares exactly one Policy: public routes ``@policy(PUBLIC)``,
signed-in routes ``Depends(require(...))``. Request models are
:class:`~luim.security.validation.StrictModel` (unknown fields are a 422); a
``role`` key is stripped before validation and ignored (Req 5.2).
"""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import logging
import math
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.concurrency import run_in_threadpool

from luim.access.gate import AccessClaims, Gate, TokenInvalid, bearer_token, get_gate, require
from luim.access.model import Policy, Subject
from luim.access.registry import PUBLIC, policy, policy_dependency
from luim.accounts.mfa import (
    MfaAlreadyEnrolled,
    MfaCodeInvalid,
    MfaCredentialsInvalid,
    MfaNotEnrolled,
    MfaUnavailable,
    mfa_required,
)
from luim.accounts.service import (
    AuthService,
    LegalVersions,
    LinkInvalid,
    MfaChallengeRequired,
    PasswordRejected,
    RegistrationInvalid,
    SignInFailed,
    account_email,
)
from luim.accounts.sessions import RefreshRejected, SessionAccessDenied, SessionManager, TokenPair
from luim.api.auth import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    AuthUser,
    PasswordHasher,
    Role,
    SlidingWindowRateLimiter,
    UserStore,
)
from luim.api.deps import get_current_user, get_login_limiter, get_user_store
from luim.security.audit import AuditEntry
from luim.security.crypto import blind_index, normalise_email
from luim.security.csrf import (
    HOST_COOKIE_PATH,
    HOST_COOKIE_SAMESITE,
    HOST_COOKIE_SECURE,
    SESSION_COOKIE,
    clear_csrf_cookie_header,
    csrf_cookie_header,
    csrf_token_for,
)
from luim.security.errors import FieldError, error_response
from luim.security.ratelimit import InMemoryRateLimiter, RateLimiter, RateLimiterUnavailable
from luim.security.validation import StrictModel, bounded_str

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

REFRESH_COOKIE = SESSION_COOKIE  # "__Host-ddi_rt"
ENDPOINT_WINDOW_S = 60.0  # Req 17.7
MAIL_WINDOW_S = 3600.0  # Req 6.5
NO_STORE = {"Cache-Control": "no-store"}

ACCEPTED_BODY = {"status": "check_email", "message": "If the address can receive mail, a message is on its way."}
SERVICE_UNAVAILABLE_MESSAGE = "The sign-in service is temporarily unavailable. Try again shortly."

ACTION_MFA_ENROLLED = "auth.mfa_enrolled"
ACTION_RECOVERY_CODES_REGENERATED = "auth.recovery_codes_regenerated"

# Signed-in routes. Sign-out and MFA enrolment stay reachable for unverified users,
# users with pending terms and restricted ``mfa_enrolment`` Sessions (Req 17.9).
SIGNED_IN_ANY_STATE = Policy(allow_unverified=True, allow_terms_pending=True, allow_mfa_pending=True)
# Managing an enrolled second factor needs a full Session.
MFA_MANAGE = Policy(allow_unverified=True, allow_terms_pending=True)

# Legacy routes (task 28.2) declare a policy; ``get_current_user`` still enforces them until 7.17.
LEGACY_SIGNED_IN = Policy(allow_unverified=True, allow_terms_pending=True, allow_mfa_pending=True)


# =================================================================== settings and dependencies


@dataclass(frozen=True)
class AuthRateLimits:
    """Per-IP endpoint limit per 60 s (Req 17.7) and per-IP / per-address mail limit per hour (Req 6.5)."""

    endpoint_per_minute: int = 10
    mail_per_hour: int = 5

    @classmethod
    def from_config(cls, config: Any) -> AuthRateLimits:
        auth = getattr(config, "auth", None)
        return cls(
            endpoint_per_minute=int(getattr(auth, "endpoint_rate_limit_per_minute", cls.endpoint_per_minute)),
            mail_per_hour=int(getattr(auth, "mail_rate_limit_per_hour", cls.mail_per_hour)),
        )


def _unavailable() -> HTTPException:
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, SERVICE_UNAVAILABLE_MESSAGE)


def get_auth_service(request: Request) -> AuthService:
    """``app.state.auth_service`` (built by ``create_app`` in task 7.17)."""
    service = getattr(request.app.state, "auth_service", None)
    if not isinstance(service, AuthService):
        logger.error("no auth service configured; refusing %s", request.url.path)
        raise _unavailable()
    return service


def session_manager_from_state(state: Any) -> SessionManager | None:
    """``state.session_manager``, else the auth service's manager."""
    manager = getattr(state, "session_manager", None)
    if manager is None:
        manager = getattr(getattr(state, "auth_service", None), "sessions", None)
    return manager if isinstance(manager, SessionManager) else None


def get_session_manager(request: Request) -> SessionManager:
    manager = session_manager_from_state(request.app.state)
    if manager is None:
        logger.error("no session manager configured; refusing %s", request.url.path)
        raise _unavailable()
    return manager


def get_auth_rate_limiter(request: Request) -> RateLimiter:
    """``app.state.auth_rate_limiter`` (a ``RedisRateLimiter`` in deployments)."""
    limiter = getattr(request.app.state, "auth_rate_limiter", None)
    if limiter is None:
        logger.warning("no shared auth rate limiter configured; using a per-process in-memory limiter")
        limiter = InMemoryRateLimiter()
        request.app.state.auth_rate_limiter = limiter
    return limiter  # type: ignore[no-any-return]


def get_auth_limits(request: Request) -> AuthRateLimits:
    limits = getattr(request.app.state, "auth_limits", None)
    return limits if isinstance(limits, AuthRateLimits) else AuthRateLimits()


def get_csrf_key(request: Request) -> object | None:
    """``app.state.csrf_key``; ``None`` (no CSRF cookie) when unset or unusable."""
    key = getattr(request.app.state, "csrf_key", None)
    if key is None:
        return None
    try:
        csrf_token_for("probe", key)
    except ValueError:
        logger.error("app.state.csrf_key is too short; the CSRF cookie is not set")
        return None
    return key


async def get_access_claims(request: Request, gate: Gate | None = Depends(get_gate)) -> AccessClaims:
    """Claims (``sid``) of the caller's access token. Use after ``require(...)`` has allowed the request."""
    token = bearer_token(request)
    if gate is None or token is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication is required.")
    try:
        claims = gate.verifier.verify_access(token)
        if inspect.isawaitable(claims):
            claims = await claims
    except TokenInvalid:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication is required.") from None
    if not isinstance(claims, AccessClaims):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication is required.")
    return claims


# =================================================================== helpers


def client_ip(request: Request) -> str | None:
    """Direct peer address. ``X-Forwarded-For`` is only trusted via the server's proxy settings."""
    return request.client.host if request.client else None


def safe_ip(value: str | None) -> str | None:
    """Canonical IP text for Audit_Log entries, or ``None`` (e.g. the test client's ``"testclient"``)."""
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def _user_agent(request: Request) -> str | None:
    return request.headers.get("user-agent")


def _uid(subject: Subject) -> uuid.UUID:
    try:
        return uuid.UUID(str(subject.user_id))
    except ValueError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication is required.") from None


def address_limit_key(kind: str, email: str, index_key: object | None) -> str:
    """Rate-limit key for one address; the blind index keeps addresses out of Redis keys."""
    return f"auth:mail:{kind}:addr:{blind_index(normalise_email(email), index_key)}"


async def _hit(limiter: RateLimiter, key: str, limit: int, window: float) -> float | None:
    try:
        return await run_in_threadpool(limiter.hit, key, limit, window)
    except RateLimiterUnavailable:
        logger.error("auth rate limiter unavailable; refusing request")
        raise _unavailable() from None


async def _limit_ip(
    limiter: RateLimiter, request: Request, bucket: str, limit: int, window: float, *, in_minutes: bool = False
) -> None:
    """Raise 429 + ``Retry-After`` when this IP exceeded ``limit`` hits on ``bucket`` within ``window``."""
    retry = await _hit(limiter, f"auth:{bucket}:ip:{client_ip(request) or 'unknown'}", limit, window)
    if retry is None:
        return
    seconds = max(1, math.ceil(retry))
    if in_minutes:
        minutes = max(1, math.ceil(seconds / 60))
        message = f"Too many requests. Try again in {minutes} minute{'s' if minutes != 1 else ''}."
    else:
        message = f"Too many requests. Try again in {seconds} second{'s' if seconds != 1 else ''}."
    raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, message, headers={"Retry-After": str(seconds)})


async def _address_allowed(limiter: RateLimiter, kind: str, email: str, service: AuthService, limit: int) -> bool:
    return await _hit(limiter, address_limit_key(kind, email, service.index_key), limit, MAIL_WINDOW_S) is None


def _accepted() -> JSONResponse:
    return JSONResponse(dict(ACCEPTED_BODY), status_code=status.HTTP_202_ACCEPTED)


def _link_invalid() -> Response:
    return error_response(400, LinkInvalid.code, str(LinkInvalid()))


def _cookie_max_age(pair: TokenPair, sessions: SessionManager) -> int:
    issued = pair.access_expires_at - sessions.issuer.access_ttl  # the manager's clock at issue time
    return max(1, int((pair.refresh_expires_at - issued).total_seconds()))


def _cookie_samesite(request: Request | None) -> str:
    value = getattr(getattr(request, "app", None), "state", None)
    value = getattr(value, "cookie_samesite", HOST_COOKIE_SAMESITE)
    return value if value in {"strict", "none"} else HOST_COOKIE_SAMESITE


def set_session_cookies(
    response: Response,
    pair: TokenPair,
    sessions: SessionManager,
    csrf_key: object | None,
    *,
    request: Request | None = None,
) -> None:
    """Set the host-only refresh/CSRF pair using the configured SameSite policy."""
    samesite = _cookie_samesite(request)
    max_age = _cookie_max_age(pair, sessions)
    response.set_cookie(
        REFRESH_COOKIE,
        pair.refresh_token,
        max_age=max_age,
        path=HOST_COOKIE_PATH,
        domain=None,
        secure=HOST_COOKIE_SECURE,
        httponly=True,
        samesite=samesite,
    )
    if csrf_key is not None:
        response.headers.append(
            "set-cookie",
            csrf_cookie_header(csrf_token_for(pair.session_id, csrf_key), max_age_s=max_age, samesite=samesite),
        )
    response.headers["Cache-Control"] = "no-store"


def clear_session_cookies(response: Response, *, request: Request | None = None) -> None:
    """Clear both host-only cookies using the configured SameSite policy."""
    samesite = _cookie_samesite(request)
    response.delete_cookie(
        REFRESH_COOKIE,
        path=HOST_COOKIE_PATH,
        domain=None,
        secure=HOST_COOKIE_SECURE,
        httponly=True,
        samesite=samesite,
    )
    response.headers.append("set-cookie", clear_csrf_cookie_header(samesite=samesite))


def _session_body(pair: TokenPair, sessions: SessionManager, status_value: str) -> dict[str, Any]:
    """Access token only: the refresh token never appears in a body (Req 18.6)."""
    return {
        "status": status_value,
        "access_token": pair.access_token,
        "token_type": "bearer",
        "expires_in": max(1, int(sessions.issuer.access_ttl.total_seconds())),
        "access_expires_at": pair.access_expires_at.isoformat(),
    }


def session_response(
    pair: TokenPair,
    sessions: SessionManager,
    csrf_key: object | None,
    *,
    request: Request | None = None,
    extra: dict[str, Any] | None = None,
) -> JSONResponse:
    status_value = "mfa_enrolment_required" if pair.session.kind == "mfa_enrolment" else "signed_in"
    response = JSONResponse({**_session_body(pair, sessions, status_value), **(extra or {})})
    set_session_cookies(response, pair, sessions, csrf_key, request=request)
    return response


def native_session_response(
    pair: TokenPair,
    sessions: SessionManager,
    *,
    extra: dict[str, Any] | None = None,
) -> JSONResponse:
    """Return the explicit native-client token contract without browser cookies."""
    status_value = "mfa_enrolment_required" if pair.session.kind == "mfa_enrolment" else "signed_in"
    body = {
        **_session_body(pair, sessions, status_value),
        "refresh_token": pair.refresh_token,
        "refresh_expires_at": pair.refresh_expires_at.isoformat(),
        **(extra or {}),
    }
    return JSONResponse(body, headers=NO_STORE)


async def _audit(service: AuthService, action: str, user_id: uuid.UUID, request: Request) -> None:
    """Best-effort entry for actions the AuthService does not audit itself (the change already happened)."""
    try:
        await service.audit(
            AuditEntry(
                action=action, outcome="success", actor_id=str(user_id), target_id=str(user_id),
                source_ip=safe_ip(client_ip(request)),
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("audit entry %s not recorded (%s)", action, type(exc).__name__)


def _mfa_error(exc: Exception) -> Response:
    if isinstance(exc, (MfaCodeInvalid, MfaCredentialsInvalid)):
        return error_response(400, exc.code, str(exc))
    if isinstance(exc, (MfaAlreadyEnrolled, MfaNotEnrolled)):
        return error_response(409, exc.code, str(exc))
    if isinstance(exc, LookupError):
        return error_response(404, "not_found")
    logger.error("MFA unavailable (%s)", type(exc).__name__)
    return error_response(503, "service_unavailable", SERVICE_UNAVAILABLE_MESSAGE)


_MFA_ERRORS = (MfaCodeInvalid, MfaCredentialsInvalid, MfaAlreadyEnrolled, MfaNotEnrolled, MfaUnavailable, LookupError)


# =================================================================== request models

EmailField = bounded_str(320, min_length=1)  # the 254-character rule is the service's (Req 5.6, 5.7)
PasswordField = bounded_str(1024)  # the 12-128 rule is the service's (Req 17.1)
SignInPassword = bounded_str(1024, min_length=1)
DisplayNameField = bounded_str(400)
VersionField = bounded_str(64, min_length=1)
LinkToken = bounded_str(256, min_length=1)
MfaCode = bounded_str(64, min_length=1)
ChallengeId = bounded_str(128, min_length=1)


class AuthRequest(StrictModel):
    """Unknown fields are rejected; a client-sent ``role`` is stripped and ignored (Req 5.2)."""

    @model_validator(mode="before")
    @classmethod
    def _strip_role(cls, data: Any) -> Any:
        if isinstance(data, dict) and "role" in data:
            return {k: v for k, v in data.items() if k != "role"}
        return data


class RegisterRequest(AuthRequest):
    email: EmailField
    password: PasswordField
    display_name: DisplayNameField | None = None
    # Versions of the terms of service and privacy policy the visitor accepted (Req 5.4).
    terms_version: VersionField | None = None
    privacy_version: VersionField | None = None


class EmailRequest(AuthRequest):
    email: EmailField


class TokenRequest(AuthRequest):
    token: LinkToken


class ResetCompleteRequest(AuthRequest):
    token: LinkToken
    password: PasswordField


class NativeRefreshRequest(AuthRequest):
    refresh_token: LinkToken


class SignInRequest(AuthRequest):
    email: EmailField
    password: SignInPassword


class MfaChallengeRequest(AuthRequest):
    challenge_id: ChallengeId
    code: MfaCode


class MfaCodeRequest(AuthRequest):
    code: MfaCode


class PasswordAndCodeRequest(AuthRequest):
    password: SignInPassword
    code: MfaCode


# =================================================================== registration, verification, reset


@router.post("/register", status_code=status.HTTP_202_ACCEPTED)
@policy(PUBLIC)
async def register(
    body: RegisterRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
    limiter: RateLimiter = Depends(get_auth_rate_limiter),
    limits: AuthRateLimits = Depends(get_auth_limits),
) -> Response:
    """Self sign-up: the same 202 for new and existing addresses (Req 5.1, 5.5, 5.8, 5.9)."""
    await _limit_ip(limiter, request, "register", limits.endpoint_per_minute, ENDPOINT_WINDOW_S)
    legal = (
        LegalVersions(terms=body.terms_version, privacy=body.privacy_version)
        if body.terms_version is not None and body.privacy_version is not None
        else None
    )
    try:
        outcome = await service.register(body.email, body.password, body.display_name, legal, client_ip(request))
    except RegistrationInvalid as exc:
        return error_response(
            exc.status, exc.code, str(exc), fields=[FieldError(name=p.field, rule=p.code) for p in exc.problems]
        )
    return JSONResponse({"status": outcome.code, "message": outcome.message}, status_code=outcome.status_code)


@router.post("/verify", status_code=status.HTTP_204_NO_CONTENT)
@policy(PUBLIC)
async def verify_email(
    body: TokenRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
    limiter: RateLimiter = Depends(get_auth_rate_limiter),
    limits: AuthRateLimits = Depends(get_auth_limits),
) -> Response:
    """Mark the address verified (Req 6.8); every invalid link gets the same 400 (Req 6.7)."""
    # Token guesses are throttled before token consumption while preserving the
    # same stable link-invalid response for every invalid link.
    await _limit_ip(limiter, request, "verify", limits.endpoint_per_minute, ENDPOINT_WINDOW_S)
    try:
        await service.verify_email(body.token, client_ip(request))
    except LinkInvalid:
        return _link_invalid()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/verify/resend", status_code=status.HTTP_202_ACCEPTED)
@policy(PUBLIC)
async def resend_verification(
    body: EmailRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
    limiter: RateLimiter = Depends(get_auth_rate_limiter),
    limits: AuthRateLimits = Depends(get_auth_limits),
) -> Response:
    """New verification link for an unverified account; 202 for any address (Req 6.1, 6.5, 6.6)."""
    await _limit_ip(limiter, request, "verify_resend", limits.endpoint_per_minute, ENDPOINT_WINDOW_S)
    await _limit_ip(limiter, request, "mail_verify", limits.mail_per_hour, MAIL_WINDOW_S, in_minutes=True)
    if await _address_allowed(limiter, "verify", body.email, service, limits.mail_per_hour):
        await service.resend_verification(body.email, client_ip(request))
    return _accepted()


@router.post("/password-reset", status_code=status.HTTP_202_ACCEPTED)
@policy(PUBLIC)
async def request_password_reset(
    body: EmailRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
    limiter: RateLimiter = Depends(get_auth_rate_limiter),
    limits: AuthRateLimits = Depends(get_auth_limits),
) -> Response:
    """Reset link for a registered address; the same 202 for any address (Req 6.4, 6.5, 6.6)."""
    await _limit_ip(limiter, request, "password_reset", limits.endpoint_per_minute, ENDPOINT_WINDOW_S)
    await _limit_ip(limiter, request, "mail_reset", limits.mail_per_hour, MAIL_WINDOW_S, in_minutes=True)
    if await _address_allowed(limiter, "reset", body.email, service, limits.mail_per_hour):
        await service.request_password_reset(body.email, client_ip(request))
    return _accepted()


@router.post("/password-reset/complete", status_code=status.HTTP_204_NO_CONTENT)
@policy(PUBLIC)
async def complete_password_reset(
    body: ResetCompleteRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
    limiter: RateLimiter = Depends(get_auth_rate_limiter),
    limits: AuthRateLimits = Depends(get_auth_limits),
) -> Response:
    """Set a new password through a reset link (Req 6.9, 6.10). Revokes every Session."""
    await _limit_ip(limiter, request, "password_reset_complete", limits.endpoint_per_minute, ENDPOINT_WINDOW_S)
    try:
        await service.reset_password(body.token, body.password, client_ip(request))
    except LinkInvalid:
        return _link_invalid()
    except PasswordRejected as exc:
        return error_response(exc.status, exc.code, str(exc), fields=[FieldError(name="password", rule=exc.code)])
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# =================================================================== sign-in and MFA challenge


@router.post("/sign-in")
@policy(PUBLIC)
async def sign_in(
    body: SignInRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
    limiter: RateLimiter = Depends(get_auth_rate_limiter),
    limits: AuthRateLimits = Depends(get_auth_limits),
    csrf_key: object | None = Depends(get_csrf_key),
) -> Response:
    """Password sign-in (Req 17.6-17.10). Every failure is the same 401 (Req 17.8)."""
    await _limit_ip(limiter, request, "sign_in", limits.endpoint_per_minute, ENDPOINT_WINDOW_S)
    try:
        result = await service.sign_in(body.email, body.password, client_ip(request), _user_agent(request))
    except SignInFailed as exc:
        return error_response(exc.status, exc.code, str(exc))
    if isinstance(result, MfaChallengeRequired):
        return JSONResponse(
            {"status": "mfa_required", "challenge_id": result.challenge_id, "expires_at": result.expires_at.isoformat()},
            headers=NO_STORE,
        )
    # SignedIn or MfaEnrolRequired (restricted ``mfa_enrolment`` Session, Req 17.9).
    return session_response(result.tokens, service.sessions, csrf_key, request=request)




@router.post("/native/sign-in")
@policy(PUBLIC)
async def native_sign_in(
    body: SignInRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
    limiter: RateLimiter = Depends(get_auth_rate_limiter),
    limits: AuthRateLimits = Depends(get_auth_limits),
) -> Response:
    """Native-client sign-in: return the refresh token in JSON for secure device storage."""
    await _limit_ip(limiter, request, "sign_in", limits.endpoint_per_minute, ENDPOINT_WINDOW_S)
    try:
        result = await service.sign_in(body.email, body.password, client_ip(request), _user_agent(request))
    except SignInFailed as exc:
        return error_response(exc.status, exc.code, str(exc))
    if isinstance(result, MfaChallengeRequired):
        return JSONResponse(
            {"status": "mfa_required", "challenge_id": result.challenge_id, "expires_at": result.expires_at.isoformat()},
            headers=NO_STORE,
        )
    return native_session_response(result.tokens, service.sessions)


@router.post("/native/mfa/challenge")
@policy(PUBLIC)
async def native_mfa_challenge(
    body: MfaChallengeRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
    limiter: RateLimiter = Depends(get_auth_rate_limiter),
    limits: AuthRateLimits = Depends(get_auth_limits),
) -> Response:
    """Complete a native MFA challenge and return the rotating refresh token in JSON."""
    await _limit_ip(limiter, request, "mfa_verify", limits.endpoint_per_minute, ENDPOINT_WINDOW_S)
    try:
        pair = await service.complete_mfa(body.challenge_id, body.code, client_ip(request), _user_agent(request))
    except MfaCodeInvalid as exc:
        return error_response(401, exc.code, str(exc))
    except MfaUnavailable as exc:
        return _mfa_error(exc)
    return native_session_response(pair, service.sessions)


@router.post("/mfa/challenge")
@policy(PUBLIC)
async def mfa_challenge(
    body: MfaChallengeRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
    limiter: RateLimiter = Depends(get_auth_rate_limiter),
    limits: AuthRateLimits = Depends(get_auth_limits),
    csrf_key: object | None = Depends(get_csrf_key),
) -> Response:
    """Second factor: TOTP or an unused recovery code within 5 minutes (Req 17.10)."""
    await _limit_ip(limiter, request, "mfa_verify", limits.endpoint_per_minute, ENDPOINT_WINDOW_S)
    try:
        pair = await service.complete_mfa(body.challenge_id, body.code, client_ip(request), _user_agent(request))
    except MfaCodeInvalid as exc:
        return error_response(401, exc.code, str(exc))
    except MfaUnavailable as exc:
        return _mfa_error(exc)
    return session_response(pair, service.sessions, csrf_key, request=request)


# =================================================================== MFA management (signed in)


@router.post("/mfa/enrol")
async def mfa_enrol_begin(
    request: Request,
    subject: Subject = Depends(require(SIGNED_IN_ANY_STATE)),
    service: AuthService = Depends(get_auth_service),
) -> Response:
    """Start enrolment: a new TOTP secret and ``otpauth://`` URI, shown once (Req 17.3)."""
    uid = _uid(subject)
    name = str(uid)
    try:
        account = await service.accounts.get(uid)
        if account is not None:
            name = account_email(account, service.envelope) or name
    except Exception as exc:  # noqa: BLE001 - the label is cosmetic; never block enrolment on it
        logger.warning("authenticator label unavailable (%s)", type(exc).__name__)
    try:
        enrolment = await service.mfa.begin_enrolment(uid, name)
    except _MFA_ERRORS as exc:
        return _mfa_error(exc)
    return JSONResponse({"secret": enrolment.secret, "otpauth_uri": enrolment.uri}, headers=NO_STORE)


@router.post("/mfa/enrol/confirm")
async def mfa_enrol_confirm(
    body: MfaCodeRequest,
    request: Request,
    subject: Subject = Depends(require(SIGNED_IN_ANY_STATE)),
    claims: AccessClaims = Depends(get_access_claims),
    service: AuthService = Depends(get_auth_service),
    limiter: RateLimiter = Depends(get_auth_rate_limiter),
    limits: AuthRateLimits = Depends(get_auth_limits),
    csrf_key: object | None = Depends(get_csrf_key),
) -> Response:
    """Enable MFA with a valid TOTP code; returns the 10 recovery codes once (Req 17.5).

    A restricted ``mfa_enrolment`` Session is replaced by a full Session (new
    cookies and access token) and then revoked (Req 17.9).
    """
    await _limit_ip(limiter, request, "mfa_enrol", limits.endpoint_per_minute, ENDPOINT_WINDOW_S)
    uid = _uid(subject)
    try:
        codes = await service.mfa.confirm_enrolment(uid, body.code)
    except _MFA_ERRORS as exc:
        return _mfa_error(exc)
    await _audit(service, ACTION_MFA_ENROLLED, uid, request)
    extra = {"recovery_codes": list(codes.codes)}

    sessions = service.sessions
    current = None
    try:
        current = await sessions.store.get(uuid.UUID(claims.session_id))
    except ValueError:
        current = None
    if current is not None and current.kind == "mfa_enrolment":
        ip = client_ip(request)
        pair = await sessions.create(uid, user_agent=_user_agent(request), ip=safe_ip(ip), kind="full")
        try:
            await sessions.sign_out(current.id, user_id=uid, source_ip=safe_ip(ip))
        except SessionAccessDenied:  # pragma: no cover - the token's Session is the caller's
            pass
        return session_response(pair, sessions, csrf_key, request=request, extra=extra)
    return JSONResponse({"status": "mfa_enabled", **extra}, headers=NO_STORE)


@router.post("/mfa/disable", status_code=status.HTTP_204_NO_CONTENT)
async def mfa_disable(
    body: PasswordAndCodeRequest,
    request: Request,
    subject: Subject = Depends(require(MFA_MANAGE)),
    service: AuthService = Depends(get_auth_service),
    limiter: RateLimiter = Depends(get_auth_rate_limiter),
    limits: AuthRateLimits = Depends(get_auth_limits),
) -> Response:
    """Turn MFA off with the current password and a TOTP code (Req 17.4).

    Learners only: Admins and Authors must keep MFA (Req 17.3). The
    Security_Event revokes every Session, so the cookies are cleared.
    """
    await _limit_ip(limiter, request, "mfa_disable", limits.endpoint_per_minute, ENDPOINT_WINDOW_S)
    if mfa_required(subject.role):
        return error_response(403, "mfa_required_for_role", "MFA is required for this account's role.")
    try:
        await service.mfa.disable(_uid(subject), body.password, body.code)
    except _MFA_ERRORS as exc:
        return _mfa_error(exc)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_session_cookies(response, request=request)
    return response


@router.post("/mfa/recovery-codes")
async def regenerate_recovery_codes(
    body: PasswordAndCodeRequest,
    request: Request,
    subject: Subject = Depends(require(MFA_MANAGE)),
    service: AuthService = Depends(get_auth_service),
    limiter: RateLimiter = Depends(get_auth_rate_limiter),
    limits: AuthRateLimits = Depends(get_auth_limits),
) -> Response:
    """New 10 recovery codes after password + TOTP re-authentication; earlier codes stop working (Req 17.5)."""
    await _limit_ip(limiter, request, "mfa_recovery", limits.endpoint_per_minute, ENDPOINT_WINDOW_S)
    uid = _uid(subject)
    mfa = service.mfa
    try:
        state = await mfa.store.get_state(uid)
        if state is None or not state.enabled:
            raise MfaNotEnrolled()
        if not await asyncio.to_thread(mfa.hasher.verify, state.password_hash, body.password):
            raise MfaCredentialsInvalid()
        await mfa.verify(uid, body.code, allow_recovery=False)
        codes = await mfa.regenerate_recovery_codes(uid)
    except _MFA_ERRORS as exc:
        return _mfa_error(exc)
    await _audit(service, ACTION_RECOVERY_CODES_REGENERATED, uid, request)
    return JSONResponse({"recovery_codes": list(codes.codes)}, headers=NO_STORE)


# =================================================================== refresh and sign-out


@router.post("/native/refresh")
@policy(PUBLIC)
async def native_refresh(
    body: NativeRefreshRequest,
    request: Request,
    service: AuthService = Depends(get_auth_service),
) -> Response:
    """Rotate a native refresh token supplied in the HTTPS request body."""
    try:
        pair = await service.refresh(body.refresh_token, client_ip(request))
    except RefreshRejected as exc:
        return error_response(401, exc.code, str(exc))
    return native_session_response(pair, service.sessions)


@router.post("/refresh")
@policy(PUBLIC)
async def refresh(
    request: Request,
    service: AuthService = Depends(get_auth_service),
    csrf_key: object | None = Depends(get_csrf_key),
) -> Response:
    """Rotate the refresh cookie (Req 18.2). Every failure: 401 ``signin_required``, cookies cleared."""
    token = request.cookies.get(REFRESH_COOKIE)
    try:
        pair = await service.refresh(token, client_ip(request))
    except RefreshRejected as exc:
        response = error_response(401, exc.code, str(exc))
        clear_session_cookies(response, request=request)
        return response
    return session_response(pair, service.sessions, csrf_key, request=request)


@router.post("/native/sign-out", status_code=status.HTTP_204_NO_CONTENT)
async def native_sign_out(
    request: Request,
    subject: Subject = Depends(require(SIGNED_IN_ANY_STATE)),
    claims: AccessClaims = Depends(get_access_claims),
    service: AuthService = Depends(get_auth_service),
) -> Response:
    """Revoke the current native session without reading or clearing browser cookies."""
    try:
        await service.sign_out(claims.session_id, user_id=subject.user_id, ip=client_ip(request))
    except SessionAccessDenied:  # pragma: no cover - the token's Session belongs to its user
        pass
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/sign-out", status_code=status.HTTP_204_NO_CONTENT)
async def sign_out(
    request: Request,
    subject: Subject = Depends(require(SIGNED_IN_ANY_STATE)),
    claims: AccessClaims = Depends(get_access_claims),
    service: AuthService = Depends(get_auth_service),
) -> Response:
    """Revoke this Session only and clear its cookies (Req 18.4)."""
    try:
        await service.sign_out(claims.session_id, user_id=subject.user_id, ip=client_ip(request))
    except SessionAccessDenied:  # pragma: no cover - the token's Session belongs to its user
        pass
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_session_cookies(response, request=request)
    return response


# =================================================================== legacy (task 28.2)
# ``GET /me`` and ``POST /change-password`` still authenticate with ``get_current_user``
# (the frontend uses both). Task 7.17 moves them to ``require(...)``.

_hasher = PasswordHasher()
HTTP_422 = 422


def get_password_hasher() -> PasswordHasher:
    return _hasher


class UserResponse(BaseModel):
    id: str
    email: str
    role: Role


@router.get("/me", response_model=UserResponse, dependencies=[policy_dependency(LEGACY_SIGNED_IN)])
async def me(user: AuthUser = Depends(get_current_user)) -> UserResponse:
    return UserResponse(id=user.id, email=user.email, role=user.role)


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)
    new_password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


@router.post(
    "/change-password", status_code=status.HTTP_204_NO_CONTENT, dependencies=[policy_dependency(LEGACY_SIGNED_IN)]
)
async def change_password(
    body: ChangePasswordRequest,
    user: AuthUser = Depends(get_current_user),
    users: UserStore = Depends(get_user_store),
    limiter: SlidingWindowRateLimiter = Depends(get_login_limiter),
    hasher: PasswordHasher = Depends(get_password_hasher),
) -> Response:
    """Change the caller's password (the current one is required).

    Wrong current password -> 400 (not 401, so clients do not treat it as an
    expired session). Attempts share the login rate limit, keyed per user.
    """
    retry_after = limiter.hit(f"change-password:{user.id}")
    if retry_after is not None:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "too many attempts; try again later",
            headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
        )
    record = await users.get(user.id)
    if record is None or not record.is_active:
        # e.g. the dev-only api.auth.disabled admin, which has no stored account
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "this account has no password to change")
    if not await run_in_threadpool(hasher.verify, record.password_hash, body.current_password):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "current password is incorrect")
    if body.new_password == body.current_password:
        raise HTTPException(HTTP_422, "the new password must differ from the current one")
    password_hash = await run_in_threadpool(hasher.hash, body.new_password)
    if not await users.update_password(record.id, password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "this account has no password to change")
    logger.info("user %s changed their password", record.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


__all__ = [
    "MFA_MANAGE",
    "REFRESH_COOKIE",
    "SIGNED_IN_ANY_STATE",
    "AuthRateLimits",
    "address_limit_key",
    "clear_session_cookies",
    "client_ip",
    "get_access_claims",
    "get_auth_limits",
    "get_auth_rate_limiter",
    "get_auth_service",
    "get_csrf_key",
    "get_password_hasher",
    "get_session_manager",
    "router",
    "safe_ip",
    "session_manager_from_state",
    "session_response",
    "set_session_cookies",
]
