"""Helpers for integration tests that run the real Auth_Service / Credit_Ledger on Postgres.

Rows written through these helpers are committed to the throwaway test database
(``migrated_db_url``), so each test deletes its own users with :func:`delete_users`.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from ddi_ai.accounts.jwt_keys import JwtKeyring
from ddi_ai.accounts.lockout import InMemoryLockout
from ddi_ai.accounts.mfa import Argon2Hasher, InMemoryMfaChallengeStore, InMemoryMfaStore, MfaService
from ddi_ai.accounts.service import AuthService, InMemoryMailQueue, LegalVersions
from ddi_ai.accounts.sessions import InMemorySessionStore, SessionManager
from ddi_ai.accounts.tokens import AuthTokens, InMemoryAuthTokenStore
from ddi_ai.db.session import CONNECT_ARGS, to_sqlalchemy_url
from ddi_ai.security.audit import InMemoryAuditStore
from ddi_ai.security.crypto import Envelope

KEK = "k" * 32
INDEX_KEY = "i" * 32
JWT_SECRET = "s" * 48
LEGAL = LegalVersions(terms="2026-01", privacy="2026-01")


def make_engine(db_url: str, *, pooled: bool) -> AsyncEngine:
    """Async engine on the test database. ``pooled=False`` gives every session its own connection."""
    kwargs: dict[str, Any] = {} if pooled else {"poolclass": NullPool}
    return create_async_engine(
        to_sqlalchemy_url(db_url, async_=True), connect_args=dict(CONNECT_ARGS), **kwargs
    )


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)


def _now() -> datetime:
    return datetime.now(UTC)


def build_auth_service(
    accounts: Any, *, hasher: Argon2Hasher, lockout_threshold: int
) -> tuple[AuthService, InMemoryLockout, InMemoryMailQueue]:
    """AuthService over ``accounts`` (the SQL store); sessions, MFA, tokens, audit and mail in memory."""
    envelope = Envelope(KEK)
    for category in ("email", "profile", "mfa"):
        envelope.create_data_key(category)
    holder: dict[str, AuthService] = {}

    async def on_security_event(user_id: uuid.UUID, kind: str) -> None:
        await holder["service"].on_mfa_security_event(user_id, kind)

    mfa = MfaService(
        InMemoryMfaStore(),
        envelope,
        on_security_event=on_security_event,
        hasher=Argon2Hasher(time_cost=1, memory_cost=8, parallelism=1),
        challenges=InMemoryMfaChallengeStore(clock=time.time),
        clock=time.time,
    )
    lockout = InMemoryLockout(threshold=lockout_threshold)
    mail = InMemoryMailQueue()
    service = AuthService(
        accounts,
        hasher=hasher,
        tokens=AuthTokens(InMemoryAuthTokenStore(), clock=_now),
        sessions=SessionManager(InMemorySessionStore(), JwtKeyring.from_secret(JWT_SECRET, clock=_now), clock=_now),
        mfa=mfa,
        lockout=lockout,
        envelope=envelope,
        audit=InMemoryAuditStore(clock=_now).append,
        mail=mail,
        index_key=INDEX_KEY,
        legal_versions=LEGAL,
        clock=_now,
    )
    holder["service"] = service
    return service, lockout, mail


async def delete_users(sessionmaker: async_sessionmaker, user_ids: Iterable[uuid.UUID]) -> None:
    """Remove test users; ON DELETE CASCADE clears their ledger rows under ``ddi.ledger_erase``."""
    from ddi_ai.db.tables import LEDGER_ERASE_SETTING, User

    ids = list(user_ids)
    if not ids:
        return
    async with sessionmaker() as session, session.begin():
        await session.execute(text(f"SET LOCAL {LEDGER_ERASE_SETTING} = 'on'"))
        await session.execute(delete(User.__table__).where(User.__table__.c.id.in_(ids)))
