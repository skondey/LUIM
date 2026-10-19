"""Database connection manager (sync + async) with connection pooling.

Both engines use psycopg 3. SQLAlchemy maps a bare ``postgresql://`` URL to
psycopg2, which is not installed, so every URL goes through
:func:`to_sqlalchemy_url` first.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, sessionmaker

from ddi_ai.config.settings import get_settings

POOL_SIZE = 5
MAX_OVERFLOW = 10
POOL_RECYCLE_SECONDS = 1800  # recycle before typical server/proxy idle timeouts
POOL_TIMEOUT_SECONDS = 30
# Per-address libpq connect timeout. Without it, "localhost" can hang forever
# on Windows when ::1 is tried first and the server only listens on 127.0.0.1.
CONNECT_TIMEOUT_SECONDS = 5
CONNECT_ARGS = {"connect_timeout": CONNECT_TIMEOUT_SECONDS}

_PLAIN_SCHEMES = {"postgresql", "postgres"}


def to_sqlalchemy_url(url: str, async_: bool = False) -> str:
    """Convert a plain Postgres URL to a psycopg 3 SQLAlchemy URL.

    ``postgresql://`` / ``postgres://`` become ``postgresql+psycopg://``.
    The ``async_`` flag selects ``postgresql+psycopg_async://`` instead (psycopg 3
    also works async under ``+psycopg``, but the explicit name is clearer).
    URLs that already name a driver are returned unchanged.
    """
    scheme, sep, rest = url.partition("://")
    if not sep:
        raise ValueError("database URL must contain '://'")
    if scheme.lower() not in _PLAIN_SCHEMES:
        return url  # already driver-qualified (or a non-Postgres URL)
    driver = "psycopg_async" if async_ else "psycopg"
    return f"postgresql+{driver}://{rest}"


def _pool_kwargs() -> dict[str, object]:
    return {
        "pool_size": POOL_SIZE,
        "max_overflow": MAX_OVERFLOW,
        "pool_pre_ping": True,
        "pool_recycle": POOL_RECYCLE_SECONDS,
        "pool_timeout": POOL_TIMEOUT_SECONDS,
        "connect_args": dict(CONNECT_ARGS),
    }


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Return the process-wide sync engine."""
    return create_engine(to_sqlalchemy_url(get_settings().database_url), **_pool_kwargs())


@lru_cache(maxsize=1)
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional scope: commit on success, roll back on error, always close."""
    session = get_sessionmaker()()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


@lru_cache(maxsize=1)
def get_async_engine() -> AsyncEngine:
    """Return the process-wide async engine (psycopg 3 async)."""
    return create_async_engine(
        to_sqlalchemy_url(get_settings().database_url, async_=True), **_pool_kwargs()
    )


@lru_cache(maxsize=1)
def get_async_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(bind=get_async_engine(), expire_on_commit=False)
