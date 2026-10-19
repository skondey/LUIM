"""Shared fixtures for integration tests that need a migrated Postgres database.

``migrated_db_url`` creates a throwaway ``ddi_ai_test_<random>`` database once
per test session, runs ``alembic upgrade head`` on it and drops it at the end.
The real ``ddi_ai`` database is never touched. Everything skips cleanly when
Postgres is unreachable.

``db_session`` yields an :class:`AsyncSession` bound to a connection whose
outer transaction is rolled back after each test, so tests are isolated.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import psycopg
import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from ddi_ai.config.settings import get_settings
from ddi_ai.db.session import CONNECT_ARGS, to_sqlalchemy_url

REPO_ROOT = Path(__file__).resolve().parents[2]


def pytest_asyncio_loop_factories(config, item):
    """Run async tests on a selector loop.

    psycopg's async mode cannot use the ProactorEventLoop that is the default
    on Windows; SelectorEventLoop works on every platform.
    """
    return {"selector": asyncio.SelectorEventLoop}


def plain_dsn(url: URL) -> str:
    """Render a SQLAlchemy URL as a libpq DSN psycopg understands."""
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


def alembic_config(url: str) -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    cfg.attributes["url"] = url
    cfg.attributes["configure_logger"] = False  # don't let fileConfig reset pytest logging
    return cfg


@pytest.fixture(scope="session")
def migrated_db_url() -> Iterator[str]:
    base = make_url(get_settings().database_url)
    try:
        admin = psycopg.connect(plain_dsn(base), autocommit=True, connect_timeout=5)
    except psycopg.OperationalError as exc:
        pytest.skip(f"Postgres not reachable at {base.host}:{base.port} ({type(exc).__name__})")

    name = f"ddi_ai_test_{uuid.uuid4().hex[:12]}"
    with admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            url = plain_dsn(base.set(database=name))
            command.upgrade(alembic_config(url), "head")
            yield url
        finally:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest_asyncio.fixture
async def db_session(migrated_db_url: str) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(
        to_sqlalchemy_url(migrated_db_url, async_=True),
        poolclass=NullPool,
        connect_args=dict(CONNECT_ARGS),
    )
    try:
        async with engine.connect() as conn:
            outer = await conn.begin()
            # create_savepoint: the session works inside a SAVEPOINT of the outer
            # transaction, so even a session.commit() is undone by the rollback.
            session = AsyncSession(
                bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
            )
            try:
                yield session
            finally:
                await session.close()
                await outer.rollback()
    finally:
        await engine.dispose()
