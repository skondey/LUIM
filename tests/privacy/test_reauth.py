"""Privacy re-authentication claim (task 13.1; Req 21.1, 21.2, 21.9, 23.2).

Real collaborators: argon2 with cheap parameters, MfaService with TOTP over a
real Envelope, InMemoryLockout, the hash-chained InMemoryAuditStore and the
in-memory claim store. One injected clock drives TOTP, lockout and claims.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

import httpx  # noqa: E402
from fastapi import Depends, FastAPI  # noqa: E402

from ddi_ai.access.gate import AccessClaims  # noqa: E402
from ddi_ai.accounts.lockout import InMemoryLockout  # noqa: E402
from ddi_ai.accounts.mfa import (  # noqa: E402
    Argon2Hasher,
    InMemoryMfaStore,
    MfaService,
    time_step,
    totp_code,
)
from ddi_ai.accounts.service import Account, InMemoryAccountStore  # noqa: E402
from ddi_ai.privacy.reauth import (  # noqa: E402
    ACTION_REAUTH,
    REAUTH_TTL_SECONDS,
    InMemoryReauthStore,
    ReauthClaim,
    ReauthFailed,
    ReauthLocked,
    ReauthMfaRequired,
    ReauthService,
    require_recent_reauth,
    session_claims,
)
from ddi_ai.security.audit import InMemoryAuditStore  # noqa: E402
from ddi_ai.security.crypto import Envelope  # noqa: E402
from ddi_ai.security.errors import install_error_handlers  # noqa: E402

KEK = "k" * 32
PASSWORD = "correct horse battery"
WRONG = "not the password at all"
THRESHOLD = 3


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)

    def ts(self) -> float:
        return self.now.timestamp()

    def dt(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@dataclass
class Env:
    service: ReauthService
    store: InMemoryReauthStore
    lockout: InMemoryLockout
    audit: InMemoryAuditStore
    mfa: MfaService
    clock: Clock
    user_id: uuid.UUID
    session_id: str
    notices: list[uuid.UUID]

    def entries(self) -> list:
        return [r for r in self.audit.records if r.action == ACTION_REAUTH]

    async def enrol_mfa(self) -> str:
        enrolment = await self.mfa.begin_enrolment(self.user_id, "learner")
        await self.mfa.confirm_enrolment(self.user_id, totp_code(enrolment.secret, time_step(self.clock.ts())))
        self.clock.advance(30)  # the next code must be for a later step
        return enrolment.secret

    def code(self, secret: str) -> str:
        return totp_code(secret, time_step(self.clock.ts()))


@pytest.fixture
def env() -> Env:
    clock = Clock()
    hasher = Argon2Hasher(time_cost=1, memory_cost=8, parallelism=1)
    audit = InMemoryAuditStore(clock=clock.dt)
    accounts = InMemoryAccountStore(audit=audit.append)
    user_id = uuid.uuid4()
    password_hash = hasher.hash(PASSWORD)
    accounts.add(Account(id=user_id, email_hmac="h" * 64, password_hash=password_hash, role="student"))
    envelope = Envelope(KEK)
    envelope.create_data_key("mfa")
    mfa_store = InMemoryMfaStore()
    mfa_store.add_user(user_id, password_hash)

    async def on_security_event(uid: uuid.UUID, kind: str) -> None:  # not used here
        return None

    mfa = MfaService(mfa_store, envelope, on_security_event=on_security_event, hasher=hasher, clock=clock.ts)
    lockout = InMemoryLockout(threshold=THRESHOLD, clock=clock.ts)
    store = InMemoryReauthStore()
    notices: list[uuid.UUID] = []

    async def on_lockout(uid: uuid.UUID, ip: str | None) -> None:
        notices.append(uid)

    service = ReauthService(
        accounts, hasher=hasher, mfa=mfa, lockout=lockout, audit=audit.append, store=store,
        on_lockout=on_lockout, clock=clock.ts,
    )
    return Env(service, store, lockout, audit, mfa, clock, user_id, str(uuid.uuid4()), notices)


# ------------------------------------------------------------------ claim lifetime and binding


async def test_correct_password_gives_claim_for_five_minutes_bound_to_session(env: Env) -> None:
    claim = await env.service.reauthenticate(env.user_id, env.session_id, PASSWORD, ip="203.0.113.7")
    checker = env.service.checker()

    assert claim.session_id == env.session_id and claim.user_id == str(env.user_id)
    assert claim.expires_at - claim.issued_at == REAUTH_TTL_SECONDS
    assert await checker.is_fresh(env.session_id)
    assert await checker.is_fresh(AccessClaims(str(env.user_id), env.session_id, 0))
    # Just before and exactly at the 5-minute boundary.
    assert await checker.is_fresh(env.session_id, claim.issued_at + REAUTH_TTL_SECONDS - 0.001)
    assert not await checker.is_fresh(env.session_id, claim.issued_at + REAUTH_TTL_SECONDS)
    # Bound to this Session only.
    other_session = str(uuid.uuid4())
    assert not await checker.is_fresh(other_session)
    assert not await checker.is_fresh(AccessClaims(str(env.user_id), other_session, 0))
    # Another user presenting this Session id does not get the claim.
    assert not await checker.is_fresh(AccessClaims(str(uuid.uuid4()), env.session_id, 0))

    [entry] = env.entries()
    assert entry.outcome == "success"
    assert entry.details["session_id"] == env.session_id and entry.details["method"] == "password"
    assert PASSWORD not in str(entry.details)


async def test_expired_claim_is_not_fresh(env: Env) -> None:
    await env.service.reauthenticate(env.user_id, env.session_id, PASSWORD)
    checker = env.service.checker()
    env.clock.advance(REAUTH_TTL_SECONDS - 1)
    assert await checker.is_fresh(env.session_id)
    env.clock.advance(1)
    assert not await checker.is_fresh(env.session_id)
    assert not await checker.is_fresh(env.session_id, env.clock.now)  # aware datetime as ``now``
    assert await checker.is_fresh(env.session_id, env.clock.now - timedelta(seconds=1))


async def test_claim_round_trips_through_json() -> None:
    claim = ReauthClaim(str(uuid.uuid4()), str(uuid.uuid4()), 100.0, 400.0, "totp")
    assert ReauthClaim.from_json(claim.session_id, claim.to_json().encode()) == claim
    assert ReauthClaim.from_json(claim.session_id, b"not json") is None


# ------------------------------------------------------------------ MFA


async def test_mfa_code_required_when_enrolled(env: Env) -> None:
    secret = await env.enrol_mfa()
    checker = env.service.checker()

    with pytest.raises(ReauthMfaRequired):
        await env.service.reauthenticate(env.user_id, env.session_id, PASSWORD)
    assert not await checker.is_fresh(env.session_id)

    with pytest.raises(ReauthFailed):
        await env.service.reauthenticate(env.user_id, env.session_id, PASSWORD, "000000")
    assert not await checker.is_fresh(env.session_id)

    claim = await env.service.reauthenticate(env.user_id, env.session_id, PASSWORD, env.code(secret))
    assert claim.method == "totp"
    assert await checker.is_fresh(env.session_id)
    assert [e.details["reason"] for e in env.entries() if e.outcome == "failure"] == [
        "mfa_code_missing",
        "invalid_code",
    ]


# ------------------------------------------------------------------ lockout


async def test_wrong_password_counts_toward_lockout(env: Env) -> None:
    for _ in range(THRESHOLD - 1):
        with pytest.raises(ReauthFailed):
            await env.service.reauthenticate(env.user_id, env.session_id, WRONG)
    assert not env.lockout.is_locked(env.user_id)
    with pytest.raises(ReauthLocked):
        await env.service.reauthenticate(env.user_id, env.session_id, WRONG)
    assert env.lockout.is_locked(env.user_id)
    assert env.notices == [env.user_id]  # one lockout notice
    assert not await env.service.checker().is_fresh(env.session_id)
    assert all(e.outcome == "failure" for e in env.entries())


async def test_invalid_mfa_code_counts_toward_lockout(env: Env) -> None:
    await env.enrol_mfa()
    for _ in range(THRESHOLD - 1):
        with pytest.raises(ReauthFailed):
            await env.service.reauthenticate(env.user_id, env.session_id, PASSWORD, "000000")
    with pytest.raises(ReauthLocked):
        await env.service.reauthenticate(env.user_id, env.session_id, PASSWORD, "000000")
    assert env.lockout.is_locked(env.user_id)


async def test_refused_while_locked_even_with_correct_password(env: Env) -> None:
    for _ in range(THRESHOLD):
        env.lockout.record_failure(env.user_id)
    assert env.lockout.is_locked(env.user_id)

    with pytest.raises(ReauthLocked) as info:
        await env.service.reauthenticate(env.user_id, env.session_id, PASSWORD)
    assert info.value.retry_after_s is not None and info.value.retry_after_s > 0
    assert not await env.service.checker().is_fresh(env.session_id)
    assert env.entries()[-1].details["reason"] == "locked"

    env.clock.advance(15 * 60)  # the lock ends
    await env.service.reauthenticate(env.user_id, env.session_id, PASSWORD)
    assert await env.service.checker().is_fresh(env.session_id)


async def test_success_clears_failure_count(env: Env) -> None:
    for _ in range(THRESHOLD - 1):
        with pytest.raises(ReauthFailed):
            await env.service.reauthenticate(env.user_id, env.session_id, WRONG)
    await env.service.reauthenticate(env.user_id, env.session_id, PASSWORD)
    with pytest.raises(ReauthFailed):  # counting starts again: not locked by this one
        await env.service.reauthenticate(env.user_id, env.session_id, WRONG)
    assert not env.lockout.is_locked(env.user_id)


# ------------------------------------------------------------------ FastAPI dependency


async def test_require_recent_reauth_dependency(env: Env) -> None:
    app = FastAPI()
    install_error_handlers(app)
    app.state.reauth_checker = env.service.checker()
    current = {"sid": env.session_id}

    async def fake_claims() -> AccessClaims:
        return AccessClaims(str(env.user_id), current["sid"], 0)

    app.dependency_overrides[session_claims] = fake_claims

    @app.post("/sensitive")
    async def sensitive(claim: ReauthClaim = Depends(require_recent_reauth)) -> dict:
        return {"session_id": claim.session_id}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        refused = await client.post("/sensitive")
        assert refused.status_code == 403 and refused.json()["error"] == "reauth_required"

        await env.service.reauthenticate(env.user_id, env.session_id, PASSWORD)
        allowed = await client.post("/sensitive")
        assert allowed.status_code == 200 and allowed.json() == {"session_id": env.session_id}

        current["sid"] = str(uuid.uuid4())  # another Session of the same user
        assert (await client.post("/sensitive")).status_code == 403
