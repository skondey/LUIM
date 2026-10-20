"""Account endpoints (task 28.2, Req 11.4).

* ``POST /api/auth/register`` - the very first account becomes ``admin`` (no
  token needed); afterwards only an admin (Bearer token) can create accounts
  and choose their role.
* ``POST /api/auth/login`` - email + password -> access (15 min) + refresh
  (7 days) tokens. Rate limited per client IP (``api.auth.login_rate_limit``
  attempts per ``api.auth.login_rate_window_seconds``), 429 with Retry-After.
* ``POST /api/auth/refresh`` - refresh token -> new token pair.
* ``GET /api/auth/me`` - the caller.
* ``POST /api/auth/change-password`` - current + new password (min
  ``MIN_PASSWORD_LENGTH``) -> 204; wrong current password is a 400.
"""

from __future__ import annotations

import asyncio
import logging
import math

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from ddi_ai.api.auth import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    AuthError,
    AuthUser,
    PasswordHasher,
    Role,
    SlidingWindowRateLimiter,
    TokenService,
    UserRecord,
    UserStore,
    normalize_email,
)
from ddi_ai.api.deps import (
    _bearer,
    authenticate_access_token,
    get_current_user,
    get_login_limiter,
    get_token_service,
    get_user_store,
)
from ddi_ai.storage.errors import ConflictError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

HTTP_422 = 422
_hasher = PasswordHasher()
_register_lock = asyncio.Lock()  # serializes the "first user becomes admin" check in this process


def get_password_hasher() -> PasswordHasher:
    return _hasher


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)
    role: Role = "student"


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str = Field(min_length=1, max_length=4096)


class UserResponse(BaseModel):
    id: str
    email: str
    role: Role


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserResponse


def _user(u: AuthUser | UserRecord) -> UserResponse:
    return UserResponse(id=u.id, email=u.email, role=u.role)


def _tokens(tokens: TokenService, record: UserRecord) -> TokenResponse:
    return TokenResponse(
        access_token=tokens.issue(record.id, record.role, "access"),
        refresh_token=tokens.issue(record.id, record.role, "refresh"),
        expires_in=int(tokens.access_ttl.total_seconds()),
        user=_user(record),
    )


def _email(raw: str) -> str:
    try:
        return normalize_email(raw)
    except ValueError as exc:
        raise HTTPException(HTTP_422, "invalid email address") from exc


@router.post("/register", status_code=status.HTTP_201_CREATED, response_model=UserResponse)
async def register(
    body: RegisterRequest,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    tokens: TokenService = Depends(get_token_service),
    users: UserStore = Depends(get_user_store),
    hasher: PasswordHasher = Depends(get_password_hasher),
) -> UserResponse:
    email = _email(body.email)
    async with _register_lock:
        if await users.count() == 0:
            role: Role = "admin"
            logger.warning("bootstrapping the first account %s as admin", email)
        else:
            if credentials is None:
                raise HTTPException(
                    status.HTTP_401_UNAUTHORIZED, "registration requires an admin token",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            try:
                caller = await authenticate_access_token(credentials.credentials, tokens, users)
            except AuthError as exc:
                raise HTTPException(
                    status.HTTP_401_UNAUTHORIZED, str(exc), headers={"WWW-Authenticate": "Bearer"}
                ) from exc
            if not caller.is_admin:
                raise HTTPException(status.HTTP_403_FORBIDDEN, "only admins can register users")
            role = body.role
        password_hash = await run_in_threadpool(hasher.hash, body.password)
        try:
            record = await users.create(email, password_hash, role)
        except ConflictError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, "a user with this email already exists") from exc
    logger.info("user %s registered with role %s", record.id, record.role)
    return _user(record)


def _client_ip(request: Request) -> str:
    # Direct peer only: X-Forwarded-For is client-controlled unless a trusted proxy rewrites it.
    return request.client.host if request.client else "unknown"


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest,
    request: Request,
    tokens: TokenService = Depends(get_token_service),
    users: UserStore = Depends(get_user_store),
    limiter: SlidingWindowRateLimiter = Depends(get_login_limiter),
    hasher: PasswordHasher = Depends(get_password_hasher),
) -> TokenResponse:
    retry_after = limiter.hit(_client_ip(request))
    if retry_after is not None:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "too many login attempts; try again later",
            headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
        )
    try:
        email = normalize_email(body.email)
    except ValueError:
        email = None
    record = await users.get_by_email(email) if email else None
    if record is None or not record.is_active:
        await run_in_threadpool(hasher.burn, body.password)  # same cost as a wrong password
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid email or password")
    if not await run_in_threadpool(hasher.verify, record.password_hash, body.password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid email or password")
    return _tokens(tokens, record)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    body: RefreshRequest,
    tokens: TokenService = Depends(get_token_service),
    users: UserStore = Depends(get_user_store),
) -> TokenResponse:
    try:
        claims = tokens.decode(body.refresh_token, "refresh")
    except AuthError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
    record = await users.get(claims.subject)
    if record is None or not record.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "user not found or inactive")
    return _tokens(tokens, record)


@router.get("/me", response_model=UserResponse)
async def me(user: AuthUser = Depends(get_current_user)) -> UserResponse:
    return _user(user)


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)
    new_password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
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
    Issued tokens stay valid until they expire (tokens are stateless).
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
