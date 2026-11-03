"""DB concurrency tests (task 27.4): Postgres variants of Properties 31 and 48.

(a) Concurrent sign-ups for one address (Req 5.8): N ``AuthService.register``
    calls over :class:`SqlAccountStore`, each using its own connection, with
    case / whitespace variants of one address. A barrier in front of the real
    ``insert_if_absent`` releases every insert at once. Exactly one ``users``
    row exists afterwards, with role ``student`` and its two legal acceptances,
    and every caller got the identical ``REGISTER_ACCEPTED``.

(b) Concurrent reservations (Req 11.2, 11.3): N :meth:`CreditLedger.reserve`
    calls for one user, each in its own transaction and connection, released
    together by a barrier. The total reserved never exceeds the granted
    balance, each refusal is :class:`InsufficientCredits` reporting a positive
    shortfall and writes nothing, and the cached balance equals the balance
    recomputed from the ledger rows.
"""

from __future__ import annotations

import asyncio
import random
import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from sqlalchemy import func, insert, select  # noqa: E402

from ddi_ai.accounts.mfa import Argon2Hasher  # noqa: E402
from ddi_ai.accounts.service import REGISTER_ACCEPTED, SqlAccountStore  # noqa: E402
from ddi_ai.billing.ledger import CreditLedger, InsufficientCredits  # noqa: E402
from ddi_ai.db.tables import CreditLedgerEntry, LegalAcceptance, User  # noqa: E402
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

SIGNUPS = 20
RESERVATIONS = 30
GATHER_TIMEOUT_S = 60  # a caller failing before the barrier would otherwise hang the rest
IP = "203.0.113.7"


@pytest_asyncio.fixture
async def sessionmaker(migrated_db_url: str) -> AsyncIterator:
    # NullPool: every concurrent call gets its own connection (no pool queueing).
    engine = make_engine(migrated_db_url, pooled=False)
    try:
        yield make_sessionmaker(engine)
    finally:
        await engine.dispose()


class BarrierStore:
    """The real :class:`SqlAccountStore`; ``insert_if_absent`` waits until every caller is ready."""

    def __init__(self, inner: SqlAccountStore, barrier: asyncio.Barrier) -> None:
        self._inner = inner
        self._barrier = barrier

    async def insert_if_absent(self, account, *, legal, now):
        await self._barrier.wait()
        return await self._inner.insert_if_absent(account, legal=legal, now=now)

    def __getattr__(self, name):
        return getattr(self._inner, name)


def _variant(address: str, rng: random.Random) -> str:
    cased = "".join(c.upper() if c.isalpha() and rng.random() < 0.5 else c for c in address)
    return rng.choice(("", " ", "\t")) + cased + rng.choice(("", " ", "\n"))


# Feature: paid-access-security-and-assistant, Property 31: Sign-up non-disclosure and role assignment (DB variant)
@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_concurrent_signups_for_one_email_create_one_account(sessionmaker, seed):
    """**Validates: Requirements 5.8**"""
    rng = random.Random(seed)
    address = f"race-{uuid.uuid4().hex[:10]}@example.com"
    email_hmac = blind_index(address, INDEX_KEY)
    store = BarrierStore(SqlAccountStore(sessionmaker), asyncio.Barrier(SIGNUPS))
    service, _, mail = build_auth_service(
        store, hasher=Argon2Hasher(time_cost=1, memory_cost=8, parallelism=1), lockout_threshold=5
    )
    users, acceptances = User.__table__, LegalAcceptance.__table__

    created: list[uuid.UUID] = []
    try:
        async with asyncio.timeout(GATHER_TIMEOUT_S):
            outcomes = await asyncio.gather(
                *(
                    service.register(_variant(address, rng), f"passphrase number {i:04d}", None, LEGAL, IP)
                    for i in range(SIGNUPS)
                ),
                return_exceptions=True,
            )
        async with sessionmaker() as session:
            created = list(
                (await session.execute(select(users.c.id).where(users.c.email_hmac == email_hmac))).scalars()
            )
            assert all(o == REGISTER_ACCEPTED for o in outcomes), outcomes
            assert len(created) == 1
            row = (await session.execute(select(users.c.role).where(users.c.id == created[0]))).one()
            assert row.role == "student"
            legal_rows = (
                await session.execute(
                    select(func.count()).select_from(acceptances).where(acceptances.c.user_id == created[0])
                )
            ).scalar_one()
            assert legal_rows == 2

        # One registration job per call, exactly one of them for a new account, all for the same user.
        assert len(mail.jobs) == SIGNUPS
        assert all(kind == "registration" for kind, _ in mail.jobs)
        assert sum(1 for _, payload in mail.jobs if payload["new_account"]) == 1
        assert {payload["user_id"] for _, payload in mail.jobs} == {str(created[0])}
    finally:
        await delete_users(sessionmaker, created)


# Feature: paid-access-security-and-assistant, Property 48: Reservation safety under concurrency (DB variant)
@pytest.mark.parametrize("seed", [1, 2, 3])
async def test_concurrent_reservations_never_exceed_balance(sessionmaker, seed):
    """**Validates: Requirements 11.2, 11.3**"""
    rng = random.Random(seed)
    ledger = CreditLedger()
    users, entries = User.__table__, CreditLedgerEntry.__table__
    user_id = uuid.uuid4()
    granted = rng.randint(50, 150)
    amounts = [rng.randint(1, 20) for _ in range(RESERVATIONS)]
    assert sum(amounts) > granted  # some requests must be refused

    async with sessionmaker() as session, session.begin():
        await session.execute(
            # users has no plaintext email column since migration 0011: blind index + ciphertext only.
            insert(users).values(
                id=user_id,
                email_hmac=blind_index(f"ledger-{user_id.hex}@example.com", INDEX_KEY),
                email_ct=b"ct",
                password_hash="x",
                role="student",
            )
        )
        await ledger.grant(session, user_id, granted)

    barrier = asyncio.Barrier(RESERVATIONS)

    async def reserve(amount: int) -> int | InsufficientCredits:
        try:
            async with sessionmaker() as session, session.begin():
                await session.connection()  # connect before the barrier so the reserves overlap
                await barrier.wait()
                await ledger.reserve(session, user_id, amount)
        except InsufficientCredits as refusal:  # the transaction was rolled back
            return refusal
        return amount

    try:
        async with asyncio.timeout(GATHER_TIMEOUT_S):
            results = await asyncio.gather(*(reserve(a) for a in amounts), return_exceptions=True)
        unexpected = [r for r in results if isinstance(r, BaseException) and not isinstance(r, InsufficientCredits)]
        assert not unexpected, unexpected
        reserved = [r for r in results if isinstance(r, int)]
        refused = [r for r in results if isinstance(r, InsufficientCredits)]

        assert sum(reserved) <= granted
        assert refused  # sum(amounts) > granted
        for refusal in refused:
            assert refusal.shortfall > 0
            assert refusal.shortfall == refusal.requested - refusal.available

        async with sessionmaker() as session:
            balance = await ledger.balance(session, user_id)
            assert balance == granted - sum(reserved)
            assert balance >= 0
            assert await ledger.recompute(session, user_id) == balance
            # Refusals wrote nothing: one reserve row per accepted request.
            reserve_rows = (
                await session.execute(
                    select(entries.c.amount).where(entries.c.user_id == user_id, entries.c.kind == "reserve")
                )
            ).scalars()
            assert sorted(reserve_rows) == sorted(reserved)
        # The balance only falls, so every refused amount is still above what is left.
        assert all(refusal.requested > balance for refusal in refused)
    finally:
        await delete_users(sessionmaker, [user_id])
