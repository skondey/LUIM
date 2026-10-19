"""Shared builders for the web API tests (not collected: no test_ prefix).

Offline: in-memory user store, in-memory checkpoint store, local file storage,
in-memory voice profiles and a fake run launcher that runs the placeholder
orchestrator inline (no LLM, no network).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from fastapi.testclient import TestClient

from ddi_ai.api.auth import InMemoryUserStore, PasswordHasher, Role, TokenService
from ddi_ai.api.deps import (
    VoiceRepos,
    get_repos,
    get_run_launcher,
    get_state_manager,
    get_storage,
    get_user_store,
)
from ddi_ai.api.launcher import RunRequest
from ddi_ai.api.main import create_app
from ddi_ai.api.routers.auth import get_password_hasher
from ddi_ai.config.loader import load_config
from ddi_ai.config.schema import AppConfig
from ddi_ai.orchestrator.agent import OrchestratorAgent
from ddi_ai.orchestrator.state_manager import InMemoryStateManager
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.storage.voice_stores import FileConsentStore, InMemoryVoiceProfileStore

SECRET = "test-jwt-secret-0123456789-abcdefghijklmnop"
PASSWORD = "correct horse battery"


def fast_hasher() -> PasswordHasher:
    # Minimal argon2 cost: tests check behaviour, not hash strength.
    return PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


def make_config(**api: Any) -> AppConfig:
    overrides: dict[str, Any] = {"api": {"ws_poll_interval_seconds": 0.01, **api}}
    return load_config("test", env={"JWT_SECRET": SECRET}, overrides=overrides)


class FakeLauncher:
    """Runs the placeholder orchestrator synchronously; review runs pause at the spec gate."""

    def __init__(self, config: AppConfig, state_manager: InMemoryStateManager, *, inline: bool = True) -> None:
        self.config = config
        self.state_manager = state_manager
        self.inline = inline
        self.launched: list[RunRequest] = []
        self.approved: list[UUID] = []

    def launch(self, request: RunRequest) -> None:
        self.launched.append(request)
        if self.inline:
            OrchestratorAgent(
                self.config, state_manager=self.state_manager, approval=lambda run, state: False
            ).generate_course(
                request.program, level=request.level, language=request.language,  # type: ignore[arg-type]
                voice_profile_id=request.voice_profile_id, mode=request.mode,
                run_id=request.run_id, extra_params=request.extra_params(),
            )

    def approve(self, run_id: UUID) -> None:
        self.approved.append(run_id)
        if self.inline:
            OrchestratorAgent(
                self.config, state_manager=self.state_manager, approval=lambda run, state: True
            ).resume(run_id)


@dataclass
class ApiEnv:
    client: TestClient
    config: AppConfig
    users: InMemoryUserStore
    hasher: PasswordHasher
    tokens: TokenService
    state: InMemoryStateManager
    launcher: FakeLauncher
    storage: LocalFileStorage
    repos: VoiceRepos
    accounts: dict[str, Any] = field(default_factory=dict)

    def add_user(self, email: str, role: Role, password: str = PASSWORD) -> str:
        """Create an account directly in the store; returns its user id."""
        import asyncio

        record = asyncio.run(self.users.create(email, self.hasher.hash(password), role))
        return record.id

    def token(self, user_id: str, role: str = "lecturer") -> str:
        return self.tokens.issue(user_id, role, "access")

    def auth(self, user_id: str, role: str = "lecturer") -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token(user_id, role)}"}


def build_env(tmp_path, config: AppConfig | None = None, *, inline: bool = True) -> ApiEnv:
    config = config or make_config()
    users = InMemoryUserStore()
    hasher = fast_hasher()
    state = InMemoryStateManager()
    launcher = FakeLauncher(config, state, inline=inline)
    storage = LocalFileStorage(tmp_path / "storage")
    repos = VoiceRepos(consents=FileConsentStore(storage), profiles=InMemoryVoiceProfileStore())
    app = create_app(config)
    app.dependency_overrides[get_user_store] = lambda: users
    app.dependency_overrides[get_password_hasher] = lambda: hasher
    app.dependency_overrides[get_state_manager] = lambda: state
    app.dependency_overrides[get_run_launcher] = lambda: launcher
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_repos] = lambda: repos
    return ApiEnv(
        client=TestClient(app), config=config, users=users, hasher=hasher, tokens=app.state.tokens,
        state=state, launcher=launcher, storage=storage, repos=repos,
    )
