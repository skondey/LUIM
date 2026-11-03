"""Session revocation reaches a second API worker process within 1 s (Req 18.5; task 27.1).

Worker A is this test process: a :class:`~ddi_ai.accounts.sessions.SessionManager`
over the SQL Session store and the Redis revocation publisher, signing with a
``JWT_SECRET`` keyring, i.e. the objects :func:`ddi_ai.api.wiring.startup` builds.
Worker B is a separate process (``_revocation_worker.py`` under uvicorn) running
the real app factory against the same throwaway Postgres database and Redis.
A Session created on A is accepted by B; after A signs it out (or raises a
Security_Event with ``revoke_all``), B must answer 401 for the old access token
within 1 s of the revocation call starting.

Skips when Postgres (``migrated_db_url``) or Redis is unreachable.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
import redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from ddi_ai.access.gate import sid_revoked_key, user_epoch_key
from ddi_ai.accounts.jwt_keys import JwtKeyring
from ddi_ai.accounts.sessions import RedisRevocationPublisher, SessionManager, SqlSessionStore
from ddi_ai.config.settings import get_settings
from ddi_ai.db.session import CONNECT_ARGS, to_sqlalchemy_url
from ddi_ai.utils.urls import mask_url

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKER_SCRIPT = Path(__file__).with_name("_revocation_worker.py")
PROBE_PATH = "/api/test-probe/subject"  # _revocation_worker.PROBE_PATH
JWT_SECRET = secrets.token_urlsafe(48)  # shared by both workers, like JWT_SECRET in production
REVOCATION_DEADLINE_S = 1.0
STARTUP_TIMEOUT_S = 60.0
POLL_INTERVAL_S = 0.02


# ------------------------------------------------------------------ infrastructure


@pytest.fixture(scope="module")
def redis_url() -> str:
    return get_settings().redis_url


@pytest.fixture(scope="module")
def redis_client(redis_url: str) -> Iterator[redis.Redis]:
    client = redis.Redis.from_url(redis_url, socket_connect_timeout=2, socket_timeout=2)
    try:
        client.ping()
    except (redis.exceptions.RedisError, OSError) as exc:
        client.close()
        pytest.skip(f"Redis not reachable at {mask_url(redis_url)} ({type(exc).__name__})")
    yield client
    client.close()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _tail(path: Path, lines: int = 40) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return "<no worker log>"


@pytest.fixture(scope="module")
def worker_b(
    migrated_db_url: str, redis_url: str, redis_client: redis.Redis, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[str]:
    """Base URL of the second API worker process; terminated after the module."""
    port = _free_port()
    log_path = tmp_path_factory.mktemp("worker_b") / "worker_b.log"
    env = {
        **os.environ,
        "DDI_PROFILE": "test",
        "DATABASE_URL": migrated_db_url,
        "REDIS_URL": redis_url,
        # Nested overrides beat the flat variables (and any .env value), so pin both.
        "DDI__DATABASE__URL": migrated_db_url,
        "DDI__REDIS__URL": redis_url,
        "JWT_SECRET": JWT_SECRET,
        "PYTHONPATH": os.pathsep.join(p for p in (str(REPO_ROOT), os.environ.get("PYTHONPATH")) if p),
    }
    env.pop("DDI__API__AUTH__DISABLED", None)
    base_url = f"http://127.0.0.1:{port}"
    with log_path.open("wb") as log:
        proc = subprocess.Popen(
            [sys.executable, str(WORKER_SCRIPT), "--port", str(port)],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + STARTUP_TIMEOUT_S
            while True:
                if proc.poll() is not None:
                    pytest.fail(f"worker B exited with {proc.returncode} before serving:\n{_tail(log_path)}")
                try:
                    if httpx.get(f"{base_url}/api/health", timeout=1.0).status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                if time.monotonic() > deadline:
                    pytest.fail(f"worker B not ready within {STARTUP_TIMEOUT_S:.0f} s:\n{_tail(log_path)}")
                time.sleep(0.2)
            yield base_url
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)


@pytest_asyncio.fixture
async def maker(migrated_db_url: str) -> AsyncIterator[async_sessionmaker]:
    engine = create_async_engine(
        to_sqlalchemy_url(migrated_db_url, async_=True), poolclass=NullPool, connect_args=dict(CONNECT_ARGS)
    )
    try:
        yield async_sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
def worker_a(maker: async_sessionmaker, redis_client: redis.Redis) -> SessionManager:
    """Worker A's Session manager (same store, publisher and key as the wired app)."""
    return SessionManager(
        SqlSessionStore(maker), JwtKeyring.from_secret(JWT_SECRET), publisher=RedisRevocationPublisher(redis_client)
    )


@pytest_asyncio.fixture
async def user_id(maker: async_sessionmaker, redis_client: redis.Redis) -> AsyncIterator[uuid.UUID]:
    """A verified Learner account (committed: worker B reads it from its own connection)."""
    async with maker() as session, session.begin():
        uid = (
            await session.execute(
                text(
                    "INSERT INTO users (email_hmac, email_ct, password_hash, role, email_verified_at) "
                    "VALUES (:hmac, :ct, 'x', 'student', now()) RETURNING id"
                ),
                {"hmac": hashlib.sha256(uuid.uuid4().bytes).hexdigest(), "ct": b"ct"},
            )
        ).scalar_one()
    try:
        yield uid
    finally:
        async with maker() as session, session.begin():
            sids = (
                await session.execute(text("SELECT id FROM auth_sessions WHERE user_id = :u"), {"u": uid})
            ).scalars().all()
            await session.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})  # cascades to Sessions
        redis_client.delete(user_epoch_key(str(uid)), *(sid_revoked_key(str(s)) for s in sids))


# ------------------------------------------------------------------ helpers


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def assert_accepted(client: httpx.AsyncClient, token: str, uid: uuid.UUID) -> None:
    r = await client.get(PROBE_PATH, headers=bearer(token))
    assert r.status_code == 200, r.text
    assert r.json() == {"user_id": str(uid)}


async def seconds_until_rejected(client: httpx.AsyncClient, token: str, started: float) -> float:
    """Poll worker B until it answers 401 for ``token``; fail after the deadline."""
    statuses: list[int] = []
    while True:
        r = await client.get(PROBE_PATH, headers=bearer(token))
        elapsed = time.perf_counter() - started
        statuses.append(r.status_code)
        if r.status_code == 401:
            return elapsed
        if elapsed > REVOCATION_DEADLINE_S:
            pytest.fail(f"worker B still accepted the token {elapsed:.3f} s after revocation (statuses {statuses})")
        await asyncio.sleep(POLL_INTERVAL_S)


# ------------------------------------------------------------------ tests


async def test_sign_out_on_worker_a_is_rejected_by_worker_b_within_1s(
    worker_a: SessionManager, worker_b: str, user_id: uuid.UUID
) -> None:
    signed_out = await worker_a.create(user_id, user_agent="Mozilla/5.0 (X11; Linux x86_64) Firefox/120.0")
    other = await worker_a.create(user_id, user_agent="Mozilla/5.0 (Macintosh) Safari/605.1.15")

    async with httpx.AsyncClient(base_url=worker_b, timeout=5.0) as client:
        await assert_accepted(client, signed_out.access_token, user_id)  # also warms B's epoch cache
        await assert_accepted(client, other.access_token, user_id)

        started = time.perf_counter()
        result = await worker_a.sign_out(signed_out.session_id, user_id=user_id)
        assert result.session_ids == (signed_out.session_id,) and result.propagated
        elapsed = await seconds_until_rejected(client, signed_out.access_token, started)

        assert elapsed <= REVOCATION_DEADLINE_S
        await assert_accepted(client, other.access_token, user_id)  # Req 18.4: other Sessions stay active


async def test_security_event_on_worker_a_is_rejected_by_worker_b_within_1s(
    worker_a: SessionManager, worker_b: str, user_id: uuid.UUID
) -> None:
    pairs = [await worker_a.create(user_id) for _ in range(2)]

    async with httpx.AsyncClient(base_url=worker_b, timeout=5.0) as client:
        for pair in pairs:
            await assert_accepted(client, pair.access_token, user_id)

        started = time.perf_counter()
        result = await worker_a.revoke_all(user_id)
        assert set(result.session_ids) == {p.session_id for p in pairs}
        assert result.propagated
        for pair in pairs:  # every token issued before the event, unexpired or not
            assert await seconds_until_rejected(client, pair.access_token, started) <= REVOCATION_DEADLINE_S
