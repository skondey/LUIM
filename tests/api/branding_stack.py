"""Branding and Dashboard_Shell API test app over the in-memory auth stack (not collected).

:func:`build_branding_world` builds the app of ``tests/api/auth_stack.py`` (auth and ``me``
routers, error handlers, the real Access_Gate) plus:

* the branding router, with ``app.state.branding_service`` preset to a real
  :class:`~ddi_ai.branding.service.BrandingService` over an
  :class:`~ddi_ai.branding.store.InMemoryBrandingStore` (audited into the stack's hash-chained
  Audit_Log), the test Default_Branding tree and a
  :class:`~ddi_ai.storage.files.LocalFileStorage` in a temporary directory;
* ``app.state.display_name_store`` preset to an
  :class:`~ddi_ai.accounts.display_name.InMemoryDisplayNameStore` over the stack's accounts;
* ``deps.get_config`` and ``deps.get_state_manager`` overridden with the test config (with a
  chosen ``app.environment``) and an :class:`InMemoryStateManager`;
* the platform middleware in the order of ``ddi_ai.api.main``: body limits
  (:func:`~ddi_ai.api.main.body_limits`, including the Brand_Asset override), CSRF
  (Session-cookie requests; ``rt-<name>`` cookies resolve to that user's Session) and
  default deny, whose refusal sink is :attr:`BrandingWorld.refusals`.

Accounts: ``admin`` (Admin, MFA on), ``author`` (Author, MFA on), ``ada``, ``bob`` and
``cy`` (Learners). Each has one live Session and a Bearer token.
"""

from __future__ import annotations

import asyncio
import functools
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from ddi_ai.access.middleware import AccessRefusal, DefaultDenyMiddleware
from ddi_ai.access.model import ADMIN, AUTHOR, LEARNER
from ddi_ai.accounts.display_name import InMemoryDisplayNameStore
from ddi_ai.api import deps
from ddi_ai.api.main import PlatformBodyLimits, body_limits
from ddi_ai.api.routers import auth as auth_routes
from ddi_ai.api.routers import branding as branding_routes
from ddi_ai.branding.defaults import load_default_branding
from ddi_ai.branding.service import BrandingService
from ddi_ai.branding.store import InMemoryBrandingStore, OrgBrandingRecord, OverrideRecord
from ddi_ai.config.loader import load_config
from ddi_ai.config.schema import AppConfig
from ddi_ai.orchestrator.state_manager import InMemoryStateManager
from ddi_ai.security.audit import AuditRecord
from ddi_ai.security.csrf import CSRF_COOKIE, CSRF_HEADER, SESSION_COOKIE, CSRFMiddleware, csrf_token_for
from ddi_ai.storage.files import LocalFileStorage
from tests.api.auth_stack import CSRF_KEY, AuthStack, build_auth_app, build_auth_stack

BASE_URL = "https://testserver"
EMAIL_DOMAIN = "example.com"

# name -> role. Admins and Authors have MFA enabled, as the Access_Gate requires.
USERS: tuple[tuple[str, str], ...] = (
    ("admin", ADMIN),
    ("author", AUTHOR),
    ("ada", LEARNER),
    ("bob", LEARNER),
    ("cy", LEARNER),
)
MFA_ROLES = frozenset({ADMIN, AUTHOR})

# Generous enough that no test except the rate-limit test reaches the per-IP limit.
DEFAULT_LIMITS = auth_routes.AuthRateLimits(endpoint_per_minute=100_000, mail_per_hour=20)


def email_for(name: str) -> str:
    return f"{name}@{EMAIL_DOMAIN}"


@functools.lru_cache(maxsize=1)
def base_config() -> AppConfig:
    return load_config("test", env={})


def config_with_environment(environment: str | None) -> AppConfig:
    """The test config, with ``app.environment`` replaced when ``environment`` is given."""
    config = base_config()
    if environment is None:
        return config
    return config.model_copy(update={"app": config.app.model_copy(update={"environment": environment})})


@dataclass(frozen=True)
class Snapshot:
    """Everything a refused branding request must leave unchanged."""

    org: OrgBrandingRecord
    overrides: tuple[OverrideRecord, ...]
    asset_rows: tuple[Any, ...]
    files: tuple[str, ...]
    audit: tuple[tuple[int, str], ...]


@dataclass
class BrandingWorld:
    client: TestClient
    app: FastAPI
    stack: AuthStack
    config: AppConfig
    store: InMemoryBrandingStore
    service: BrandingService
    storage: LocalFileStorage
    storage_root: Path
    display_names: InMemoryDisplayNameStore
    state_manager: InMemoryStateManager
    refusals: list[AccessRefusal]
    users: dict[str, uuid.UUID]
    tokens: dict[str, str] = field(default_factory=dict)
    session_ids: dict[str, str] = field(default_factory=dict)
    cookie_sessions: dict[str, str] = field(default_factory=dict)

    # ------------------------------------------------------------ callers

    def uid(self, name: str) -> str:
        return str(self.users[name])

    def bearer(self, name: str | None) -> dict[str, str]:
        """``Authorization`` header for ``name`` (no header for ``None``)."""
        return {} if name is None else {"Authorization": f"Bearer {self.tokens[name]}"}

    def csrf_token(self, name: str) -> str:
        return csrf_token_for(self.session_ids[name], CSRF_KEY)

    def cookie_headers(self, name: str, *, token: str | None) -> dict[str, str]:
        """Bearer plus the ambient Session cookie, with the CSRF cookie and header when ``token`` is set."""
        cookie = f"{SESSION_COOKIE}=rt-{name}"
        headers = self.bearer(name)
        if token is not None:
            cookie += f"; {CSRF_COOKIE}={token}"
            headers[CSRF_HEADER] = token
        headers["Cookie"] = cookie
        return headers

    # ------------------------------------------------------------ state

    def snapshot(self) -> Snapshot:
        org = asyncio.run(self.store.org())
        overrides = tuple(asyncio.run(self.store.override(uid)) for uid in self.users.values())
        rows = tuple(sorted(asyncio.run(self.store.asset_rows()), key=lambda row: row.id))
        return Snapshot(
            org=org,
            overrides=overrides,
            asset_rows=rows,
            files=self.stored_files(),
            audit=tuple((r.seq, r.action) for r in self.stack.audit.records),
        )

    def stored_files(self) -> tuple[str, ...]:
        return tuple(sorted(p.relative_to(self.storage_root).as_posix() for p in self.storage_root.rglob("*") if p.is_file()))

    def entries(self, action: str) -> list[AuditRecord]:
        return [r for r in self.stack.audit.records if r.action == action]


def build_branding_world(
    default_tree: Any,
    storage_root: Path,
    *,
    limits: auth_routes.AuthRateLimits | None = None,
    environment: str | None = None,
    with_branding_service: bool = True,
    with_display_name_store: bool = True,
    config: AppConfig | None = None,
    routers: Sequence[APIRouter] = (),
) -> BrandingWorld:
    """The app and its stores. Use ``with world.client:`` so every request shares one event loop.

    ``config`` replaces the test config (``environment`` is then ignored); ``routers`` are
    included next to the branding router (``tests/api/learning_stack.py`` adds the learning
    and search routers this way).
    """
    stack = build_auth_stack()
    users: dict[str, uuid.UUID] = {}
    for name, role in USERS:
        uid = stack.add_account(email_for(name), role)
        if role in MFA_ROLES:
            stack.mfa_store.users[uid].enabled = True
        users[name] = uid

    config = config if config is not None else config_with_environment(environment)
    default = load_default_branding(default_tree.default_file, default_tree.asset_root)
    store = InMemoryBrandingStore(audit=stack.audit.append, clock=stack.clock)
    storage = LocalFileStorage(storage_root)
    service = BrandingService.from_config(config, store, default=default, storage=storage, clock=stack.clock)
    display_names = InMemoryDisplayNameStore(stack.accounts, stack.service.envelope)
    state_manager = InMemoryStateManager()
    refusals: list[AccessRefusal] = []
    cookie_sessions: dict[str, str] = {}

    def configure(app: FastAPI) -> None:
        app.include_router(branding_routes.router)
        for extra in routers:
            app.include_router(extra)
        if with_branding_service:
            setattr(app.state, branding_routes.BRANDING_SERVICE_STATE_ATTR, service)
        if with_display_name_store:
            app.state.display_name_store = display_names
        app.dependency_overrides[deps.get_config] = lambda: config
        app.dependency_overrides[deps.get_state_manager] = lambda: state_manager
        # add_middleware puts the last one outermost: body size -> CSRF -> default deny.
        app.add_middleware(DefaultDenyMiddleware, audit=refusals.append)
        app.add_middleware(CSRFMiddleware, key=CSRF_KEY, allowlist=[], resolve_session_id=cookie_sessions.get)
        app.add_middleware(PlatformBodyLimits, **body_limits(config))

    app = build_auth_app(stack, limits=limits or DEFAULT_LIMITS, configure=configure)
    world = BrandingWorld(
        client=TestClient(app, base_url=BASE_URL),
        app=app,
        stack=stack,
        config=config,
        store=store,
        service=service,
        storage=storage,
        storage_root=Path(storage.root),
        display_names=display_names,
        state_manager=state_manager,
        refusals=refusals,
        users=users,
        cookie_sessions=cookie_sessions,
    )
    for name, uid in users.items():
        pair = asyncio.run(stack.sessions.create(uid))
        world.tokens[name] = pair.access_token
        world.session_ids[name] = str(pair.session.id)
        cookie_sessions[f"rt-{name}"] = str(pair.session.id)
    return world


__all__ = [
    "BASE_URL",
    "DEFAULT_LIMITS",
    "USERS",
    "BrandingWorld",
    "Snapshot",
    "base_config",
    "build_branding_world",
    "config_with_environment",
    "email_for",
]
