"""FastAPI dependencies. Tests replace them with ``app.dependency_overrides``.

* :func:`get_config` - the process config (``ddi_ai.config.loader.get_config``).
* :func:`get_storage` - file storage from the config's ``storage`` section.
* :func:`get_repos` - consent store (file storage) + voice profile store and
  live-verification challenges (Postgres). The profile store encrypts
  embeddings with the ``voice`` key from :func:`voice_envelope` (Req 16.3).
* :func:`get_voice_vault` - voice recordings encrypted as ``*.enc`` in file
  storage (:class:`~ddi_ai.voice_engine.encryption.VoiceVault`).
* :func:`get_provider` - the voice provider named by ``voice.engine_provider`` /
  ``voice.default_provider``; closed after the request.
* :func:`get_user_store` - accounts (``users`` table); :func:`get_token_service`
  and :func:`get_login_limiter` come from ``app.state`` (built by ``create_app``).
* :func:`get_current_user` - the caller from ``Authorization: Bearer <access token>``
  (401 otherwise). With ``api.auth.disabled`` (dev only) every caller is
  :data:`DEV_ADMIN`. :func:`get_owner_id` is the caller's id.
* :func:`get_state_manager` - run checkpoints (Redis at ``redis.url``);
  :func:`get_run_launcher` - background orchestrator runs (task 28.1).
* :func:`require` - Access_Gate dependency (``ddi_ai.access.gate``): declares
  and enforces a route :class:`Policy` and resolves to the caller's
  :class:`Subject` (role read from the DB row, Session revocation checked).
  :func:`get_gate` returns ``app.state.access_gate``; :func:`current_subject`
  the Subject stored by ``require`` for this request.
* :func:`require_user` - ``require(policy)`` resolved to an :class:`AuthUser`
  (id and role from the Gate's Subject, so from the DB row), for routers that
  work with ``user.id`` / ``user.is_admin``. Tests act as a user by overriding
  :func:`get_gate` with a ``Gate(dev_subject=...)``.
  :func:`get_current_user` (legacy Bearer path) only serves ``/api/auth/me``
  and ``/api/auth/change-password``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from functools import lru_cache

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.requests import HTTPConnection

from ddi_ai.access.gate import AccessDenied, Gate, current_subject, get_gate, require
from ddi_ai.access.model import ANONYMOUS, Policy, Subject
from ddi_ai.access.registry import attach_policy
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
from ddi_ai.security.crypto import Envelope
from ddi_ai.storage.files import FileStorage
from ddi_ai.storage.voice_stores import (
    FileConsentStore,
    InMemoryVerificationChallengeStore,
    SqlVerificationChallengeStore,
    SqlVoiceProfileStore,
    VerificationChallengeStore,
    VoiceProfileStore,
)
from ddi_ai.voice_engine.encryption import VoiceVault
from ddi_ai.voice_engine.errors import ProviderNotFoundError, VoiceProviderConfigError
from ddi_ai.voice_engine.providers.base import VoiceProvider

logger = logging.getLogger(__name__)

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


# ================================================================ voice key

VOICE_ENVELOPE_STATE_ATTR = "voice_envelope"


async def voice_envelope(conn: HTTPConnection, config: AppConfig = Depends(get_config)) -> Envelope | None:
    """The Envelope holding the ``voice`` data key (Req 16.3), or None when it cannot be had.

    ``app.state.voice_envelope`` wins when set (tests set it, ``None`` simulates a
    missing key). Otherwise it is loaded once from ``secrets.ddi_data_kek`` and
    ``encryption_keys`` (the ``voice`` DEK is created on first use) and cached.
    No KEK configured -> None (cached). A database or unwrap failure -> None
    for this request only, logged without details. None makes every voice-data
    operation fail closed with ``voice_data_unavailable`` (Req 16.9).
    """
    state = conn.app.state
    if hasattr(state, VOICE_ENVELOPE_STATE_ATTR):
        return getattr(state, VOICE_ENVELOPE_STATE_ATTR)  # type: ignore[no-any-return]
    from ddi_ai.voice_engine.encryption import kek_configured, load_voice_envelope

    kek = getattr(getattr(config, "secrets", None), "ddi_data_kek", None)
    if not kek_configured(kek):
        setattr(state, VOICE_ENVELOPE_STATE_ATTR, None)
        return None
    from ddi_ai.db.session import get_async_sessionmaker

    # Concurrent first requests may both load: harmless (the DEK insert is ON CONFLICT DO NOTHING).
    try:
        envelope = await load_voice_envelope(get_async_sessionmaker(), kek)
    except Exception as exc:  # noqa: BLE001 - fail closed; never log key material
        logger.warning("voice data key unavailable (%s); voice data operations are refused", type(exc).__name__)
        return None
    setattr(state, VOICE_ENVELOPE_STATE_ATTR, envelope)
    return envelope


async def get_voice_vault(
    conn: HTTPConnection,
    storage: FileStorage = Depends(get_storage),
    envelope: Envelope | None = Depends(voice_envelope),
) -> VoiceVault:
    """Encrypted voice recordings (``*.enc``) in file storage.

    Stored on ``request.state.voice_vault`` so the ``voice_data_unavailable``
    handler can name the caller bound with :meth:`VoiceVault.bind`.
    """
    vault = VoiceVault(storage, envelope)
    conn.state.voice_vault = vault
    return vault


async def get_repos(
    storage: FileStorage = Depends(get_storage),
    envelope: Envelope | None = Depends(voice_envelope),
) -> VoiceRepos:
    from ddi_ai.voice_engine.encryption import VoiceCipher

    return VoiceRepos(
        consents=FileConsentStore(storage),
        profiles=_sql_profiles().with_cipher(VoiceCipher(envelope)),
        challenges=_sql_challenges(),
    )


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


ProviderBuilder = Callable[[AppConfig], VoiceProvider]


def build_elevenlabs_provider(config: AppConfig) -> VoiceProvider:
    """The ElevenLabs client from ``ELEVENLABS_API_KEY``, whatever ``voice.engine_provider`` says.

    Raises :class:`VoiceProviderConfigError` when the key is not set.
    """
    from ddi_ai.voice_engine.providers.registry import default_registry

    return default_registry.get("elevenlabs", config=config)


def get_elevenlabs_builder() -> ProviderBuilder:
    """Builds the ElevenLabs client lazily, after the caller's checks (tests override this)."""
    return build_elevenlabs_provider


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


def user_from_subject(subject: Subject) -> AuthUser:
    """:class:`AuthUser` view of an allowed Subject. The address is not loaded (``email`` is empty)."""
    if subject.user_id is None or subject.role is None:  # decide() never allows these on non-public routes
        raise AccessDenied(401, {"error": "authentication_required"}, {"WWW-Authenticate": "Bearer"})
    return AuthUser(id=str(subject.user_id), email="", role=subject.role)


def require_user(spec: Policy) -> Callable[..., Awaitable[AuthUser]]:
    """``Depends(require_user(P))``: declares and enforces ``P`` (Access_Gate), resolves to the caller.

    The returned dependency carries ``spec`` for the policy registry, so the
    route is not refused by the default-deny middleware.
    """
    gate_dependency = require(spec)

    async def access_gate_user(subject: Subject = Depends(gate_dependency)) -> AuthUser:
        return user_from_subject(subject)

    return attach_policy(access_gate_user, spec)


# ======================================================================= runs


@lru_cache(maxsize=4)
def _redis_state_manager(url: str) -> RedisStateManager:
    return RedisStateManager(url=url)


def get_state_manager(config: AppConfig = Depends(get_config)) -> StateManager:
    return _redis_state_manager(config.redis.url)


def get_run_launcher(
    conn: HTTPConnection,
    config: AppConfig = Depends(get_config),
    state_manager: StateManager = Depends(get_state_manager),
) -> RunLauncher:
    from ddi_ai.api.launcher import ThreadRunLauncher

    # The test profile never makes paid research calls. Program_Builder runs are metered
    # through app.state.program_meter (paid-access task 10.7); other runs never use it.
    meter = getattr(conn.app.state, "program_meter", None)
    return ThreadRunLauncher(config, state_manager, live=config.profile != "test", meter=meter)


# Access_Gate re-exports (task 6.5): routers import these from here.
__all__ = [
    "ANONYMOUS",
    "ANONYMOUS_OWNER",
    "DEV_ADMIN",
    "AccessDenied",
    "Gate",
    "Policy",
    "Subject",
    "VoiceRepos",
    "authenticate_access_token",
    "current_subject",
    "get_config",
    "get_current_user",
    "get_gate",
    "get_login_limiter",
    "get_optional_provider",
    "get_owner_id",
    "get_provider",
    "get_repos",
    "get_run_launcher",
    "get_state_manager",
    "get_storage",
    "get_token_service",
    "get_user_store",
    "get_voice_vault",
    "require",
    "require_user",
    "user_from_subject",
    "voice_envelope",
]
