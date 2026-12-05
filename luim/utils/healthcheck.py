"""Connectivity check for local infrastructure.

Usage:
    python -m luim.utils.healthcheck

Checks Postgres (SELECT 1 + pgvector extension), Redis (PING), and that the
storage root is writable. Exits non-zero if any check fails. Credentials in
URLs are masked in all output.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Callable

from luim.config.settings import Settings, get_settings
from luim.utils.urls import mask_url

__all__ = [
    "check_pgvector",
    "check_postgres",
    "check_postgres_connectivity",
    "check_redis",
    "check_storage",
    "mask_url",
    "run",
]

TIMEOUT_SECONDS = 5


def _psycopg_url(url: str) -> str:
    """Strip any SQLAlchemy driver suffix, e.g. postgresql+psycopg:// -> postgresql://."""
    scheme, sep, rest = url.partition("://")
    return f"{scheme.split('+', 1)[0]}{sep}{rest}"


def _connect_postgres(settings: Settings):
    import psycopg

    return psycopg.connect(_psycopg_url(settings.database_url), connect_timeout=TIMEOUT_SECONDS)


def check_postgres_connectivity(settings: Settings) -> str:
    """Check that the configured PostgreSQL endpoint accepts a trivial query."""
    with _connect_postgres(settings) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            if cur.fetchone() != (1,):
                raise RuntimeError("SELECT 1 returned an unexpected result")
    return "ok"


def check_pgvector(settings: Settings) -> str:
    """Check that the connected PostgreSQL database has the pgvector extension."""
    with _connect_postgres(settings) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            row = cur.fetchone()
            if row is None:
                raise RuntimeError("pgvector extension is not installed")
    return "ok"


def check_postgres(settings: Settings) -> str:
    """Check PostgreSQL connectivity and pgvector for the standalone CLI."""
    check_postgres_connectivity(settings)
    check_pgvector(settings)
    return f"{mask_url(settings.database_url)} (pgvector ready)"


def check_redis(settings: Settings) -> str:
    import redis

    client = redis.Redis.from_url(
        settings.redis_url,
        socket_connect_timeout=TIMEOUT_SECONDS,
        socket_timeout=TIMEOUT_SECONDS,
    )
    try:
        if not client.ping():
            raise RuntimeError("PING did not return PONG")
    finally:
        client.close()
    return mask_url(settings.redis_url)


def check_storage(settings: Settings) -> str:
    from luim.storage.files import get_storage

    storage = get_storage(settings)
    key = f".healthcheck/{uuid.uuid4().hex}.txt"
    payload = b"ok"
    storage.save(key, payload)
    try:
        if storage.read_bytes(key) != payload:
            raise RuntimeError("read-back mismatch")
    finally:
        storage.delete(key)
    root = getattr(storage, "root", settings.storage_path)
    return f"{settings.storage_backend} at {root} (writable)"


CHECKS: list[tuple[str, Callable[[Settings], str]]] = [
    ("postgres", check_postgres),
    ("redis", check_redis),
    ("storage", check_storage),
]


def run(settings: Settings | None = None) -> int:
    settings = settings or get_settings()
    failures = 0
    for name, check in CHECKS:
        try:
            detail = check(settings)
            print(f"[OK]   {name:<9} {detail}")
        except Exception as exc:  # report every failure, keep going
            failures += 1
            # Exception text could echo a DSN; mask the known URLs defensively.
            message = str(exc).replace(settings.database_url, mask_url(settings.database_url))
            message = message.replace(settings.redis_url, mask_url(settings.redis_url))
            print(f"[FAIL] {name:<9} {type(exc).__name__}: {message}")
    print("All checks passed." if failures == 0 else f"{failures} check(s) failed.")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(run())
