"""Example tests for server-side Sessions and device description (task 7.7).

Covers Req 6.10, 15.7, 18.1-18.5, 18.7, 18.8, 18.10, 18.11 with the in-memory
store, the real JWT keyring and the real Access_Gate over an in-memory
revocation cache.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from ddi_ai.access.gate import AccountState, Gate, InMemoryRevocationCache, SessionState, TokenInvalid
from ddi_ai.accounts.device import GeoLocator, describe_device, device_family
from ddi_ai.accounts.jwt_keys import JwtKeyring
from ddi_ai.accounts.sessions import (
    SIGNIN_REQUIRED,
    CacheRevocationPublisher,
    InMemorySessionStore,
    RefreshRejected,
    SessionAccessDenied,
    SessionManager,
)
from ddi_ai.accounts.tokens import hash_token

SECRET = "unit-test-jwt-secret-" + "k" * 32
T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
USER = uuid.UUID("11111111-1111-4111-8111-111111111111")
OTHER = uuid.UUID("22222222-2222-4222-8222-222222222222")
PUBLIC_IP = "81.2.69.142"  # globally routable (documentation ranges are not "global")

CHROME_WINDOWS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
EDGE_WINDOWS = CHROME_WINDOWS + " Edg/120.0.0.0"
SAFARI_IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
FIREFOX_LINUX = "Mozilla/5.0 (X11; Linux x86_64; rv:121.0) Gecko/20100101 Firefox/121.0"
CHROME_ANDROID = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Mobile Safari/537.36"
)


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


class StoreAccounts:
    """Gate AccountStore reading the same in-memory Session store."""

    def __init__(self, store: InMemorySessionStore) -> None:
        self.store = store

    async def account(self, user_id: str) -> AccountState | None:
        uid = uuid.UUID(user_id)
        return AccountState(user_id=str(uid), role="student", security_epoch=self.store.epochs.get(uid, 0),
                            email_verified=True)

    async def session(self, session_id: str) -> SessionState | None:
        rec = await self.store.get(uuid.UUID(session_id))
        if rec is None:
            return None
        return SessionState(str(rec.id), str(rec.user_id), rec.revoked_at is not None, rec.absolute_expires_at,
                            rec.kind)


@pytest.fixture
def env() -> SimpleNamespace:
    clock = Clock()
    store = InMemorySessionStore()
    cache = InMemoryRevocationCache()
    keyring = JwtKeyring.from_secret(SECRET, clock=clock)
    audit: list = []
    reuse: list = []
    manager = SessionManager(
        store,
        keyring,
        publisher=CacheRevocationPublisher(cache),
        audit=audit.append,
        on_reuse=reuse.append,
        clock=clock,
    )
    gate = Gate(verifier=keyring, accounts=StoreAccounts(store), cache=cache, clock=clock)
    return SimpleNamespace(clock=clock, store=store, cache=cache, keyring=keyring, audit=audit, reuse=reuse,
                           manager=manager, gate=gate)


# ------------------------------------------------------------------ create / refresh


async def test_create_stores_only_hash_and_no_ip(env: SimpleNamespace) -> None:
    pair = await env.manager.create(USER, user_agent=CHROME_WINDOWS, ip=PUBLIC_IP)

    assert pair.refresh_token not in env.store.tokens
    assert hash_token(pair.refresh_token) in env.store.tokens
    assert pair.refresh_token not in repr(pair) and pair.access_token not in repr(pair)
    assert pair.session.device == "Chrome on Windows"
    assert PUBLIC_IP not in repr(env.store.sessions)
    assert pair.session.absolute_expires_at == T0 + timedelta(days=7)
    assert pair.refresh_expires_at == T0 + timedelta(hours=24)
    assert pair.access_expires_at - T0 <= timedelta(minutes=15)

    claims = env.keyring.verify_access_sync(pair.access_token)
    assert (claims.user_id, claims.session_id, claims.epoch) == (str(USER), pair.session_id, 0)


async def test_refresh_rotates_in_family_without_extending_absolute_expiry(env: SimpleNamespace) -> None:
    first = await env.manager.create(USER)
    env.clock.advance(hours=1)

    second = await env.manager.refresh(first.refresh_token)

    assert second.refresh_token != first.refresh_token
    assert second.session.id == first.session.id
    assert second.session.family_id == first.session.family_id
    assert second.session.last_used_at == T0 + timedelta(hours=1)
    assert second.session.absolute_expires_at == first.session.absolute_expires_at
    assert env.store.tokens[hash_token(first.refresh_token)].used_at == T0 + timedelta(hours=1)
    assert env.keyring.verify_access_sync(second.access_token).session_id == first.session_id


async def test_reuse_revokes_family_audits_and_alerts(env: SimpleNamespace) -> None:
    first = await env.manager.create(USER)
    other = await env.manager.create(USER)  # separate family
    second = await env.manager.refresh(first.refresh_token)

    with pytest.raises(RefreshRejected) as exc:
        await env.manager.refresh(first.refresh_token)
    assert exc.value.reason == "reused" and exc.value.code == SIGNIN_REQUIRED

    # The token issued by the legitimate rotation is dead too.
    with pytest.raises(RefreshRejected):
        await env.manager.refresh(second.refresh_token)

    record = env.store.sessions[first.session.id]
    assert record.revoked_at is not None and record.revoke_reason == "refresh_reuse"
    assert first.session_id in env.cache.revoked_sessions
    assert env.store.sessions[other.session.id].revoked_at is None

    entries = [e for e in env.audit if e.action == "session.refresh_reuse"]
    assert len(entries) == 1
    assert entries[0].target_id == str(USER) and entries[0].details["session_id"] == first.session_id
    assert len(env.reuse) == 1 and env.reuse[0].session_id == first.session_id


async def test_idle_timeout_rejects_refresh(env: SimpleNamespace) -> None:
    pair = await env.manager.create(USER)
    env.clock.advance(hours=24)

    with pytest.raises(RefreshRejected) as exc:
        await env.manager.refresh(pair.refresh_token)
    assert exc.value.reason == "invalid"


async def test_absolute_lifetime_is_not_extended_by_refreshing(env: SimpleNamespace) -> None:
    pair = await env.manager.create(USER)
    for _ in range(7):  # refresh every 23 h: within idle timeout, up to 161 h
        env.clock.advance(hours=23)
        pair = await env.manager.refresh(pair.refresh_token)
    assert pair.refresh_expires_at == T0 + timedelta(days=7)

    env.clock.advance(hours=7)  # exactly 168 h after sign-in
    with pytest.raises(RefreshRejected):
        await env.manager.refresh(pair.refresh_token)


@pytest.mark.parametrize("token", [None, "", 123, "x" * 300])
async def test_malformed_refresh_tokens_rejected(env: SimpleNamespace, token: object) -> None:
    with pytest.raises(RefreshRejected) as exc:
        await env.manager.refresh(token)
    assert exc.value.reason == "malformed"


async def test_unknown_refresh_token_rejected(env: SimpleNamespace) -> None:
    with pytest.raises(RefreshRejected) as exc:
        await env.manager.refresh("not-a-token-we-issued")
    assert exc.value.reason == "unknown"


# ------------------------------------------------------------------ revocation


async def test_sign_out_revokes_only_that_session(env: SimpleNamespace) -> None:
    a = await env.manager.create(USER)
    b = await env.manager.create(USER)
    await env.gate.authenticate(a.access_token)

    result = await env.manager.sign_out(a.session_id, user_id=USER)

    assert result.session_ids == (a.session_id,) and result.propagated
    with pytest.raises(TokenInvalid):
        await env.gate.authenticate(a.access_token)
    assert (await env.gate.authenticate(b.access_token)).user_id == str(USER)
    with pytest.raises(RefreshRejected):
        await env.manager.refresh(a.refresh_token)
    assert [v.id for v in await env.manager.list_sessions(USER)] == [b.session_id]


async def test_revoke_all_bumps_epoch_and_rejects_earlier_tokens(env: SimpleNamespace) -> None:
    a = await env.manager.create(USER)
    b = await env.manager.create(USER)
    await env.gate.authenticate(a.access_token)

    result = await env.manager.revoke_all(USER, reason="password_reset")

    assert result.epoch == 1 and set(result.session_ids) == {a.session_id, b.session_id}
    assert env.cache.epochs[str(USER)] == 1
    for pair in (a, b):
        with pytest.raises(TokenInvalid):
            await env.gate.authenticate(pair.access_token)
    assert await env.manager.list_sessions(USER) == []
    assert any(e.action == "session.revoked_all" and e.details["reason"] == "password_reset" for e in env.audit)

    fresh = await env.manager.create(USER)
    assert env.keyring.verify_access_sync(fresh.access_token).epoch == 1
    await env.gate.authenticate(fresh.access_token)


async def test_revoking_another_users_session_is_refused(env: SimpleNamespace) -> None:
    theirs = await env.manager.create(OTHER)

    for target in (theirs.session_id, "not-a-uuid", str(uuid.uuid4())):
        with pytest.raises(SessionAccessDenied):
            await env.manager.revoke(USER, target)
    assert env.store.sessions[theirs.session.id].revoked_at is None

    mine = await env.manager.create(USER)
    await env.manager.revoke(USER, mine.session_id)
    assert await env.manager.list_sessions(USER) == []
    assert any(e.action == "session.revoked" and e.details["session_id"] == mine.session_id for e in env.audit)


async def test_publish_failure_is_reported_and_db_revocation_stands(env: SimpleNamespace) -> None:
    pair = await env.manager.create(USER)
    env.cache.available = False

    result = await env.manager.sign_out(pair.session_id)

    assert result.propagated is False
    assert env.store.sessions[pair.session.id].revoked_at is not None


# ------------------------------------------------------------------ listing and lifetimes


async def test_list_marks_current_session_and_shows_device(env: SimpleNamespace) -> None:
    a = await env.manager.create(USER, user_agent=FIREFOX_LINUX)
    env.clock.advance(minutes=5)
    b = await env.manager.create(USER, user_agent=SAFARI_IPHONE)

    views = await env.manager.list_sessions(USER, current_session_id=a.session_id)

    assert [v.id for v in views] == [b.session_id, a.session_id]  # most recently used first
    assert [v.current for v in views] == [False, True]
    assert [v.device for v in views] == ["Safari on iOS", "Firefox on Linux"]


def test_lifetimes_are_clamped_to_requirement_maximums(env: SimpleNamespace) -> None:
    manager = SessionManager(env.store, env.keyring, absolute_ttl=timedelta(days=30), idle_ttl=timedelta(hours=48))
    assert manager.absolute_ttl == timedelta(days=7)
    assert manager.idle_ttl == timedelta(hours=24)
    with pytest.raises(ValueError):
        SessionManager(env.store, env.keyring, idle_ttl=timedelta(0))


# ------------------------------------------------------------------ device


@pytest.mark.parametrize(
    ("user_agent", "expected"),
    [
        (CHROME_WINDOWS, "Chrome on Windows"),
        (EDGE_WINDOWS, "Edge on Windows"),
        (SAFARI_IPHONE, "Safari on iOS"),
        (FIREFOX_LINUX, "Firefox on Linux"),
        (CHROME_ANDROID, "Chrome on Android"),
        ("curl/8.4.0", None),
        ("", None),
        (None, None),
    ],
)
def test_device_family(user_agent: object, expected: str | None) -> None:
    assert device_family(user_agent) == expected


def test_geolocator_without_database_returns_none() -> None:
    assert GeoLocator(None).lookup(PUBLIC_IP) is None
    missing = GeoLocator("does/not/exist/GeoLite2-City.mmdb")
    assert missing.lookup(PUBLIC_IP) is None
    assert missing.enabled is False


def test_geolocator_formats_city_and_country_and_skips_private_addresses() -> None:
    class Reader:  # stands in for the operator-supplied GeoLite2 file
        def __init__(self) -> None:
            self.queried: list[str] = []

        def city(self, ip: str) -> SimpleNamespace:
            self.queried.append(ip)
            return SimpleNamespace(city=SimpleNamespace(name="Berlin"), country=SimpleNamespace(name="Germany"))

    locator = GeoLocator("GeoLite2-City.mmdb")
    reader = Reader()
    locator._reader = reader

    info = describe_device(CHROME_WINDOWS, PUBLIC_IP, locator)
    assert info.approx_location == "Berlin, Germany"
    assert PUBLIC_IP not in repr(info)
    assert locator.lookup("10.0.0.1") is None and locator.lookup("127.0.0.1") is None
    assert locator.lookup("not an ip") is None
    assert reader.queried == [PUBLIC_IP]
