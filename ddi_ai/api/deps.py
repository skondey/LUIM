"""FastAPI dependencies. Tests replace them with ``app.dependency_overrides``.

* :func:`get_config` - the process config (``ddi_ai.config.loader.get_config``).
* :func:`get_storage` - file storage from the config's ``storage`` section.
* :func:`get_repos` - consent store (file storage) + voice profile store and
  live-verification challenges (Postgres).
* :func:`get_provider` - the voice provider named by ``voice.engine_provider`` /
  ``voice.default_provider``; closed after the request.
* :func:`get_user_store` - accounts (``users`` table); :func:`get_token_service`
  and :func:`get_login_limiter` come from ``app.state`` (built by ``create_app``).
* :func:`get_current_user` - the caller from ``Authorization: Bearer <access token>``
  (401 otherwise). With ``api.auth.disabled`` (dev only) every caller is
  :data:`DEV_ADMIN`. :func:`get_owner_id` is the caller's id.
* :func:`get_state_manager` - run checkpoints (Redis at ``redis.url``);
  :func:`get_run_launcher` - background orchestrator runs (task 28.1).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from functools import lru_cache

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.requests import HTTPConnection

from ddi_ai.api.auth import (
    AuthError,
    AuthUnavailableError,
    AuthUser,
    SlidingWindowRateLimiter,
    SqlUserStore,
    TokenService,
    UserStore,
)
from ddi_ai.api.launcher import RunLauncher
from ddi_ai.config.schema import AppConfig
from ddi_ai.orchestrator.state_manager import RedisStateManager, StateManager
from ddi_ai.storage.files import FileStorage
from ddi_ai.storage.voice_stores import (
    FileConsentStore,
    InMemoryVerificationChallengeStore,
    SqlVerificationChallengeStore,
    SqlVoiceProfileStore,
    VerificationChallengeStore,
    VoiceProfileStore,
)
from ddi_ai.voice_engine.errors import ProviderNotFoundError, VoiceProviderConfigError
from ddi_ai.voice_engine.providers.base import VoiceProvider

# Owner id used when api.auth.disabled is true (development only).
ANONYMOUS_OWNER = "local-user"
DEV_ADMIN = AuthUser(id=ANONYMOUS_OWNER, email="dev@localhost", role="admin")


def get_config() -> AppConfig:
    from ddi_ai.config.loader import get_config as load

    return load()


def get_storage(config: AppConfig = Depends(get_config)) -> FileStorage:
    from ddi_ai.config.settings import Settings
    from ddi_ai.storage.files import get_storage as build

    return build(Settings.from_config(config))


@dataclass(frozen=True)
class VoiceRepos:
    consents: FileConsentStore
    profiles: VoiceProfileStore
    # Live-verification challenges. The in-memory default (tests) is single-process
    # only; get_repos() always passes the Postgres store.
    challenges: VerificationChallengeStore = field(default_factory=InMemoryVerificationChallengeStore)


@lru_cache(maxsize=1)
def _sql_profiles() -> SqlVoiceProfileStore:
    return SqlVoiceProfileStore()


@lru_cache(maxsize=1)
def _sql_challenges() -> SqlVerificationChallengeStore:
    return SqlVerificationChallengeStore()


def get_repos(storage: FileStorage = Depends(get_storage)) -> VoiceRepos:
    return VoiceRepos(consents=FileConsentStore(storage), profiles=_sql_profiles(), challenges=_sql_challenges())


async def get_provider(config: AppConfig = Depends(get_config)) -> AsyncIterator[VoiceProvider]:
    from ddi_ai.voice_engine.providers.registry import provider_from_config

    try:
        provider = provider_from_config(config)
    except (VoiceProviderConfigError, ProviderNotFoundError) as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"voice provider unavailable: {exc}") from exc
    try:
        yield provider
    finally:
        await provider.aclose()


async def get_optional_provider(config: AppConfig = Depends(get_config)) -> AsyncIterator[VoiceProvider | None]:
    """Like :func:`get_provider`, but ``None`` instead of 503 when the provider is misconfigured.

    For clean-up routes (profile deletion) that must work even without an API key.
    """
    from ddi_ai.voice_engine.providers.registry import provider_from_config

    try:
        provider = provider_from_config(config)
    except (VoiceProviderConfigError, ProviderNotFoundError):
        yield None
        return
    try:
        yield provider
    finally:
        await provider.aclose()


# ======================================================================= auth


@lru_cache(maxsize=1)
def _sql_users() -> SqlUserStore:
    return SqlUserStore()


def get_user_store() -> UserStore:
    return _sql_users()


def get_token_service(conn: HTTPConnection) -> TokenService:
    return conn.app.state.tokens  # type: ignore[no-any-return]


def get_login_limiter(conn: HTTPConnection) -> SlidingWindowRateLimiter:
    return conn.app.state.login_limiter  # type: ignore[no-any-return]


_bearer = HTTPBearer(auto_error=False)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"})


async def authenticate_access_token(token: str, tokens: TokenService, users: UserStore) -> AuthUser:
    """Validate an access token and load its (active) user. Raises :class:`AuthError`."""
    try:
        claims = tokens.decode(token, "access")
    except AuthUnavailableError as exc:
        raise AuthError(str(exc)) from exc
    record = await users.get(claims.subject)
    if record is None or not record.is_active:
        raise AuthError("user not found or inactive")
    return record.to_auth_user()  # role from the store, so role changes apply immediately


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    config: AppConfig = Depends(get_config),
    tokens: TokenService = Depends(get_token_service),
    users: UserStore = Depends(get_user_store),
) -> AuthUser:
    if config.api.auth.disabled:
        return DEV_ADMIN
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise _unauthorized("not authenticated")
    try:
        return await authenticate_access_token(credentials.credentials, tokens, users)
    except AuthError as exc:
        raise _unauthorized(str(exc)) from exc


def get_owner_id(user: AuthUser = Depends(get_current_user)) -> str:
    """The authenticated caller's id (owner of voice profiles, consents and runs)."""
    return user.id


# ======================================================================= runs


@lru_cache(maxsize=4)
def _redis_state_manager(url: str) -> RedisStateManager:
    return RedisStateManager(url=url)


def get_state_manager(config: AppConfig = Depends(get_config)) -> StateManager:
    return _redis_state_manager(config.redis.url)


def get_run_launcher(
    config: AppConfig = Depends(get_config),
    state_manager: StateManager = Depends(get_state_manager),
) -> RunLauncher:
    from ddi_ai.api.launcher import ThreadRunLauncher

    # The test profile never makes paid research calls.
    return ThreadRunLauncher(config, state_manager, live=config.profile != "test")
