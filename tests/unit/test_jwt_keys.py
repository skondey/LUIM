"""JWT keyring and access tokens (paid-access task 7.5; Req 16.6, 18.10, 18.12, 23.7)."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta

import pytest

jwt = pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")
pytest.importorskip("cryptography", reason="cryptography (requirements.txt) is required for the keyring")

from ddi_ai.access.gate import TokenInvalid, TokenVerifier  # noqa: E402
from ddi_ai.accounts.jwt_keys import (  # noqa: E402
    ENV_KID,
    JWT_KEY_CATEGORY,
    MAX_ACCESS_TTL,
    VERIFY_GRACE,
    InMemoryJwtKeyStore,
    JwtKeyring,
    JwtKeyringError,
    UnknownKeyId,
    key_aad,
)
from ddi_ai.api.auth import AuthError, TokenService  # noqa: E402
from ddi_ai.security.crypto import Envelope, KeyUnavailableError  # noqa: E402

SECRET = "test-jwt-secret-0123456789-abcdefghijklmnop"
KEK = "test-kek-0123456789-abcdefghijklmnopqrstuv"
T0 = datetime(2025, 1, 1, 12, 0, tzinfo=UTC)
USER, SID = "8d4f2c1e-0000-4000-8000-000000000001", "5a1b2c3d-0000-4000-8000-000000000002"


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def envelope() -> Envelope:
    env = Envelope(KEK)
    env.create_data_key(JWT_KEY_CATEGORY)
    return env


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


# ------------------------------------------------------------------ access tokens


def test_access_token_round_trip_has_kid_sid_ep_and_short_lifetime(clock):
    ring = JwtKeyring.from_secret(SECRET, clock=clock)
    token = ring.issue_access(USER, SID, 3)

    assert jwt.get_unverified_header(token)["kid"] == ENV_KID
    claims = ring.verify_access_sync(token)
    assert (claims.user_id, claims.session_id, claims.epoch, claims.kid) == (USER, SID, 3, ENV_KID)
    assert claims.expires_at == T0 + MAX_ACCESS_TTL
    assert isinstance(ring, TokenVerifier)


def test_access_ttl_is_capped_at_15_minutes(clock):
    ring = JwtKeyring.from_secret(SECRET, clock=clock, access_ttl=timedelta(hours=2))
    assert ring.access_ttl == timedelta(minutes=15)


def test_expiry_boundary(clock):
    ring = JwtKeyring.from_secret(SECRET, clock=clock)
    token = ring.issue_access(USER, SID, 0)
    clock.advance(minutes=14, seconds=59)
    ring.verify_access_sync(token)
    clock.advance(seconds=1)
    with pytest.raises(TokenInvalid, match="expired"):
        ring.verify_access_sync(token)


def test_rejects_tokens_without_sid_ep_wrong_type_or_key(clock):
    ring = JwtKeyring.from_secret(SECRET, clock=clock)
    legacy = TokenService(keyring=ring)
    with pytest.raises(TokenInvalid):  # legacy access token: no sid / ep
        ring.verify_access_sync(legacy.issue(USER, "lecturer", "access"))
    with pytest.raises(TokenInvalid):  # refresh JWTs are never access tokens
        ring.verify_access_sync(legacy.issue(USER, "lecturer", "refresh"))

    other = JwtKeyring.from_secret("another-secret-0123456789-abcdefghijklmnop", clock=clock)
    with pytest.raises(TokenInvalid):  # same kid, different key
        ring.verify_access_sync(other.issue_access(USER, SID, 0))

    good = ring.issue_access(USER, SID, 0)
    header, payload, sig = good.split(".")
    flipped = "A" if sig[10] != "A" else "B"
    with pytest.raises(TokenInvalid):
        ring.verify_access_sync(f"{header}.{payload}.{sig[:10]}{flipped}{sig[11:]}")

    no_kid = jwt.encode(jwt.decode(good, options={"verify_signature": False}), SECRET.encode(), algorithm="HS256")
    with pytest.raises(TokenInvalid):
        ring.verify_access_sync(no_kid)
    alg_none = f"{_b64({'alg': 'none', 'kid': ENV_KID})}.{payload}."
    with pytest.raises(TokenInvalid):
        ring.verify_access_sync(alg_none)
    for bad in ["", "not-a-jwt", None, 123, "x" * 10_000]:
        with pytest.raises(TokenInvalid):
            ring.verify_access_sync(bad)  # type: ignore[arg-type]


def test_issue_access_validates_arguments(clock):
    ring = JwtKeyring.from_secret(SECRET, clock=clock)
    for args in [("", SID, 0), (USER, "", 0), (USER, SID, -1), (USER, SID, True)]:
        with pytest.raises(ValueError):
            ring.issue_access(*args)  # type: ignore[arg-type]


# ------------------------------------------------------------------ rotation


async def test_rotation_signs_with_new_key_and_keeps_old_tokens_valid(clock):
    ring = JwtKeyring.from_secret(SECRET, clock=clock)
    old_token = ring.issue_access(USER, SID, 0)
    clock.advance(minutes=1)
    new_kid = await ring.rotate()

    new_token = ring.issue_access(USER, SID, 0)
    assert jwt.get_unverified_header(new_token)["kid"] == new_kid != ENV_KID
    assert ring.verify_access_sync(old_token).kid == ENV_KID  # no session signed out
    assert ring.verify_access_sync(new_token).kid == new_kid
    assert set(ring.verifying_kids()) == {ENV_KID, new_kid}


async def test_previous_key_verifies_for_7_days_then_is_rejected(clock):
    ring = JwtKeyring.from_secret(SECRET, clock=clock)
    # Long-lived token (exp well past the grace) so only the key's grace decides.
    long_lived = ring.sign({
        "sub": USER, "type": "refresh", "iss": ring.issuer,
        "iat": int(T0.timestamp()), "exp": int((T0 + timedelta(days=30)).timestamp()),
    })
    rotated_at = clock.now
    await ring.rotate()

    service = TokenService(keyring=ring)
    clock.now = rotated_at + VERIFY_GRACE - timedelta(seconds=1)
    assert service.decode(long_lived, "refresh").subject == USER
    clock.now = rotated_at + VERIFY_GRACE
    with pytest.raises(AuthError):
        service.decode(long_lived, "refresh")
    assert ENV_KID not in ring.verifying_kids()


# ------------------------------------------------------------------ store-backed keyring


async def test_load_seeds_env_key_encrypted_and_only_once(clock, envelope):
    store = InMemoryJwtKeyStore()
    ring = await JwtKeyring.load(store, envelope, seed_secret=SECRET, clock=clock)
    assert ring.current_kid == ENV_KID

    row = store.rows[ENV_KID]
    assert SECRET.encode() not in row.key_ct
    assert envelope.decrypt(JWT_KEY_CATEGORY, row.key_ct, key_aad(ENV_KID)) == SECRET.encode()
    assert SECRET not in repr(ring) and SECRET not in repr(row)

    # A second worker (or restart) with a different JWT_SECRET does not reseed.
    again = await JwtKeyring.load(store, envelope, seed_secret="x" * 40, clock=clock)
    assert list(store.rows) == [ENV_KID]
    assert again.verify_access_sync(ring.issue_access(USER, SID, 1)).epoch == 1


async def test_load_requires_jwt_data_key_and_an_active_key(clock):
    with pytest.raises(KeyUnavailableError):
        await JwtKeyring.load(InMemoryJwtKeyStore(), Envelope(KEK), seed_secret=SECRET, clock=clock)
    env = Envelope(KEK)
    env.create_data_key(JWT_KEY_CATEGORY)
    with pytest.raises(JwtKeyringError):
        await JwtKeyring.load(InMemoryJwtKeyStore(), env, clock=clock)  # empty store, no seed


async def test_rotation_on_one_worker_verifies_on_another(clock, envelope):
    store = InMemoryJwtKeyStore()
    worker_a = await JwtKeyring.load(store, envelope, seed_secret=SECRET, clock=clock)
    worker_b = await JwtKeyring.load(store, envelope, seed_secret=SECRET, clock=clock)
    worker_c = await JwtKeyring.load(store, envelope, seed_secret=SECRET, clock=clock)
    before = worker_b.issue_access(USER, SID, 0)

    new_kid = await worker_a.rotate()
    assert store.rows[ENV_KID].retired_at == clock.now
    token = worker_a.issue_access(USER, SID, 0)
    with pytest.raises(UnknownKeyId):
        worker_b.verify_access_sync(token)  # stale cache
    assert (await worker_b.verify_access(token)).kid == new_kid  # reloads on unknown kid
    assert (await worker_b.verify_access(before)).kid == ENV_KID

    # ensure_fresh switches worker C to the new signing key once the refresh interval passed.
    clock.advance(seconds=10)
    await worker_c.ensure_fresh()
    assert worker_c.current_kid == ENV_KID
    clock.advance(minutes=1)
    await worker_c.ensure_fresh()
    assert worker_c.current_kid == new_kid


async def test_unknown_kid_reload_is_rate_limited(clock, envelope):
    store = InMemoryJwtKeyStore()
    ring = await JwtKeyring.load(store, envelope, seed_secret=SECRET, clock=clock)
    calls = 0
    original = store.list_keys

    async def counting():
        nonlocal calls
        calls += 1
        return await original()

    store.list_keys = counting  # type: ignore[method-assign]
    forged = jwt.encode({"sub": USER}, b"k" * 32, algorithm="HS256", headers={"kid": "nope"})
    for _ in range(5):
        with pytest.raises(TokenInvalid):
            await ring.verify_access(forged)
    assert calls == 1


# ------------------------------------------------------------------ TokenService compatibility


async def test_token_service_new_and_legacy_api(clock):
    service = TokenService(SECRET, clock=clock, access_ttl=timedelta(hours=1))
    assert service.access_ttl == MAX_ACCESS_TTL
    claims = await service.verify_access(service.issue_access(USER, SID, 2))
    assert (claims.user_id, claims.session_id, claims.epoch) == (USER, SID, 2)
    assert isinstance(service, TokenVerifier)

    legacy = service.issue(USER, "lecturer", "access")
    assert service.decode(legacy, "access").role == "lecturer"
    with pytest.raises(AuthError):
        service.decode(legacy, "refresh")
    assert SECRET not in repr(service)
