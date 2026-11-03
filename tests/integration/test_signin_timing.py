"""Sign-in timing comparability on Postgres (task 27.3, Req 17.8).

Runs the real :class:`AuthService` over :class:`SqlAccountStore` on the
throwaway migrated database, with argon2 at the library defaults (as in
production). ``sign_in`` distinguishes four failure types, all raising the same
:class:`SignInFailed`:

* unknown address (dummy-hash verification),
* wrong password (counts toward the lockout),
* locked account,
* deactivated account.

After a warm-up, 100 attempts per type are interleaved round-robin so load
drift affects every type equally, and the medians must lie within 50 ms of
each other. The lockout threshold is set high so the wrong-password series
never locks its account.
"""

from __future__ import annotations

import statistics
import time
import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from sqlalchemy import update  # noqa: E402

from ddi_ai.accounts.mfa import Argon2Hasher  # noqa: E402
from ddi_ai.accounts.service import REGISTER_ACCEPTED, SignInFailed, SqlAccountStore  # noqa: E402
from ddi_ai.db.tables import User  # noqa: E402
from ddi_ai.security.crypto import blind_index  # noqa: E402
from tests.integration.sql_auth import (  # noqa: E402
    INDEX_KEY,
    LEGAL,
    build_auth_service,
    delete_users,
    make_engine,
    make_sessionmaker,
)

pytestmark = pytest.mark.integration

ATTEMPTS = 100
WARMUP = 10
MAX_MEDIAN_SPREAD_S = 0.050
# Far above the warm-up + 100 wrong-password attempts; also used to lock the "locked" account.
LOCKOUT_THRESHOLD = 1000
PASSWORD = "correct horse battery staple"
WRONG = "definitely not the password"
IP = "203.0.113.7"


@pytest_asyncio.fixture
async def sessionmaker(migrated_db_url: str) -> AsyncIterator:
    engine = make_engine(migrated_db_url, pooled=True)
    try:
        yield make_sessionmaker(engine)
    finally:
        await engine.dispose()


async def test_signin_failure_medians_within_50ms(sessionmaker):
    service, lockout, _ = build_auth_service(
        SqlAccountStore(sessionmaker), hasher=Argon2Hasher(), lockout_threshold=LOCKOUT_THRESHOLD
    )
    run = uuid.uuid4().hex[:10]
    emails = {kind: f"timing-{kind}-{run}@example.com" for kind in ("wrong", "locked", "deactivated")}
    ids: dict[str, uuid.UUID] = {}
    try:
        for kind, email in emails.items():
            assert await service.register(email, PASSWORD, None, LEGAL, IP) == REGISTER_ACCEPTED
            account = await service.accounts.get_by_email_hmac(blind_index(email, INDEX_KEY))
            assert account is not None
            ids[kind] = account.id

        async with sessionmaker() as session, session.begin():
            await session.execute(
                update(User.__table__).where(User.__table__.c.id == ids["deactivated"]).values(is_active=False)
            )
        for _ in range(LOCKOUT_THRESHOLD):
            lockout.record_failure(ids["locked"])
        assert lockout.is_locked(ids["locked"])

        # Locked and deactivated accounts are refused even with the right password.
        attempts = {
            "unknown": lambda i: (f"nobody-{run}-{i}@example.com", PASSWORD),
            "wrong_password": lambda i: (emails["wrong"], WRONG),
            "locked": lambda i: (emails["locked"], PASSWORD),
            "deactivated": lambda i: (emails["deactivated"], PASSWORD),
        }

        async def timed(email: str, password: str) -> float:
            start = time.perf_counter()
            with pytest.raises(SignInFailed):
                await service.sign_in(email, password, IP)
            return time.perf_counter() - start

        for i in range(WARMUP):  # dummy hash, connection pool, argon2 first-call costs
            for make in attempts.values():
                await timed(*make(-1 - i))

        samples: dict[str, list[float]] = {kind: [] for kind in attempts}
        for i in range(ATTEMPTS):
            for kind, make in attempts.items():
                samples[kind].append(await timed(*make(i)))

        # The wrong-password series stayed a wrong-password failure (never locked).
        assert not lockout.is_locked(ids["wrong"])
        assert lockout.is_locked(ids["locked"])

        medians = {kind: statistics.median(values) for kind, values in samples.items()}
        spread = max(medians.values()) - min(medians.values())
        report = ", ".join(f"{kind}={m * 1000:.1f}ms" for kind, m in medians.items())
        assert spread <= MAX_MEDIAN_SPREAD_S, f"median spread {spread * 1000:.1f} ms > 50 ms ({report})"
    finally:
        await delete_users(sessionmaker, ids.values())
