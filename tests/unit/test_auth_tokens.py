"""Verification and reset tokens (task 7.3; Req 6.1, 6.2, 6.4, 6.7, 6.8, 6.9). In-memory store."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from ddi_ai.accounts.tokens import (
    LINK_INVALID,
    AuthTokens,
    AuthTokenStore,
    InMemoryAuthTokenStore,
    LinkInvalid,
    SqlAuthTokenStore,
    hash_token,
)
from ddi_ai.config.schema import AuthSection

T0 = datetime(2025, 1, 1, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw: float) -> None:
        self.now += timedelta(**kw)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store() -> InMemoryAuthTokenStore:
    return InMemoryAuthTokenStore()


@pytest.fixture
def tokens(store, clock) -> AuthTokens:
    return AuthTokens(store, clock=clock)


USER = uuid.UUID("00000000-0000-0000-0000-000000000001")
OTHER = uuid.UUID("00000000-0000-0000-0000-000000000002")


def test_stores_satisfy_protocol():
    assert isinstance(InMemoryAuthTokenStore(), AuthTokenStore)
    assert isinstance(SqlAuthTokenStore(sessionmaker=lambda: None), AuthTokenStore)


async def test_issue_stores_only_hash_and_uses_256_bits(tokens, store):
    issued = await tokens.issue(USER, "verify")
    assert len(issued.token) >= 43  # token_urlsafe(32): 256 bits
    assert issued.token not in repr(issued)
    assert list(store.rows) == [hash_token(issued.token)]
    row = store.rows[hash_token(issued.token)]
    assert issued.token not in {row.token_hash, str(row)}
    assert len(row.token_hash) == 64


async def test_default_ttls(tokens):
    v = await tokens.issue(USER, "verify")
    r = await tokens.issue(USER, "reset")
    assert v.expires_at == T0 + timedelta(hours=24)
    assert r.expires_at == T0 + timedelta(minutes=60)


def test_ttls_from_config(store):
    # from_config only reads ``config.auth``; a full AppConfig needs every required section.
    config = SimpleNamespace(auth=AuthSection(verification_ttl_hours=48, reset_ttl_minutes=30))
    svc = AuthTokens.from_config(store, config)  # type: ignore[arg-type]
    assert svc.ttl("verify") == timedelta(hours=48)
    assert svc.ttl("reset") == timedelta(minutes=30)


async def test_verify_token_single_use(tokens):
    issued = await tokens.issue(USER, "verify")
    assert await tokens.check("verify", issued.token) == USER
    assert await tokens.consume("verify", issued.token) == USER
    with pytest.raises(LinkInvalid):
        await tokens.consume("verify", issued.token)
    with pytest.raises(LinkInvalid):
        await tokens.check("verify", issued.token)


async def test_expiry_boundary(tokens, clock):
    issued = await tokens.issue(USER, "reset")
    clock.advance(minutes=59, seconds=59)
    assert await tokens.check("reset", issued.token) == USER
    clock.advance(seconds=1)  # exactly 60 minutes: expired
    with pytest.raises(LinkInvalid):
        await tokens.consume("reset", issued.token)


async def test_issue_supersedes_earlier_unused_of_same_kind_only(tokens):
    old_verify = await tokens.issue(USER, "verify")
    reset = await tokens.issue(USER, "reset")
    other_user = await tokens.issue(OTHER, "verify")
    new_verify = await tokens.issue(USER, "verify")

    with pytest.raises(LinkInvalid):
        await tokens.check("verify", old_verify.token)
    assert await tokens.check("verify", new_verify.token) == USER
    assert await tokens.check("reset", reset.token) == USER
    assert await tokens.check("verify", other_user.token) == OTHER


async def test_check_does_not_use_token(tokens):
    """A reset rejected by the password policy keeps its token usable (Req 6.9)."""
    issued = await tokens.issue(USER, "reset")
    for _ in range(3):
        assert await tokens.check("reset", issued.token) == USER
    assert await tokens.consume("reset", issued.token) == USER


async def test_consume_invalidates_other_unused_tokens_of_kind(tokens, store):
    a = await tokens.issue(USER, "reset")
    # Simulate a second active reset token (e.g. issued by a racing worker).
    second = "second-token-value"
    await store.insert_superseding(
        user_id=USER, kind="reset", token_hash=hash_token(second), expires_at=T0 + timedelta(hours=1), now=T0
    )
    store.rows[hash_token(a.token)].superseded_at = None  # both active
    verify = await tokens.issue(USER, "verify")

    assert await tokens.consume("reset", a.token) == USER
    with pytest.raises(LinkInvalid):
        await tokens.consume("reset", second)
    assert await tokens.check("verify", verify.token) == USER


@pytest.mark.parametrize("bad", ["", "not-a-real-token", "x" * 10_000, None, 123])
async def test_unknown_or_malformed_tokens_are_link_invalid(tokens, store, bad):
    await tokens.issue(USER, "verify")
    before = {h: (r.used_at, r.superseded_at) for h, r in store.rows.items()}
    with pytest.raises(LinkInvalid):
        await tokens.consume("verify", bad)
    assert {h: (r.used_at, r.superseded_at) for h, r in store.rows.items()} == before


async def test_wrong_kind_is_link_invalid_and_leaves_token_usable(tokens):
    issued = await tokens.issue(USER, "reset")
    with pytest.raises(LinkInvalid):
        await tokens.consume("verify", issued.token)
    assert await tokens.consume("reset", issued.token) == USER


async def test_every_invalid_cause_gives_same_error(tokens, clock):
    used = await tokens.issue(USER, "verify")
    await tokens.consume("verify", used.token)
    superseded = await tokens.issue(OTHER, "verify")
    await tokens.issue(OTHER, "verify")
    expired = await tokens.issue(uuid.uuid4(), "verify")
    clock.advance(hours=24)

    messages = set()
    for token in (used.token, superseded.token, expired.token, "unknown"):
        with pytest.raises(LinkInvalid) as exc:
            await tokens.consume("verify", token)
        assert exc.value.code == LINK_INVALID
        messages.add(str(exc.value))
    assert len(messages) == 1


async def test_unknown_kind_and_naive_clock_rejected(store):
    svc = AuthTokens(store, clock=lambda: datetime(2025, 1, 1))
    with pytest.raises(ValueError):
        await svc.issue(USER, "verify")
    with pytest.raises(ValueError):
        await AuthTokens(store).issue(USER, "login")  # type: ignore[arg-type]
