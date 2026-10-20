"""Property 33: Single-use, superseding tokens (task 7.4).

Runs random sequences of issue / check / consume / clock-advance operations on
verification and reset tokens for two users against :class:`AuthTokens` backed by
:class:`InMemoryAuthTokenStore` with an injected clock (no database), and compares
every outcome with a simple model: a token is accepted if and only if it is the most
recently issued of its kind for its user, unused and unexpired (``now < expires_at``).
Every rejection is the identical ``link_invalid`` error and leaves the store unchanged.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.accounts.tokens import (
    LINK_INVALID,
    MAX_TOKEN_LENGTH,
    AuthTokens,
    InMemoryAuthTokenStore,
    LinkInvalid,
    hash_token,
)

VERIFY_TTL = timedelta(hours=24)
RESET_TTL = timedelta(minutes=60)
KINDS = ("verify", "reset")
USERS = (uuid.UUID(int=1), uuid.UUID(int=2))
START = datetime(2025, 1, 1, tzinfo=UTC)
TOKEN_PREFIX = "tok-"

# --- strategies ---------------------------------------------------------------------------

_tiny = timedelta(microseconds=1)
advances = st.one_of(
    st.integers(min_value=0, max_value=3 * 86_400).map(lambda s: timedelta(seconds=s)),
    # Land on and around the expiry boundaries.
    st.sampled_from([_tiny, RESET_TTL - _tiny, RESET_TTL, VERIFY_TTL - _tiny, VERIFY_TTL]),
)

# Inputs that never match an issued token: empty, too long, unknown text, non-strings.
bad_tokens = st.one_of(
    st.just(""),
    st.just("a" * (MAX_TOKEN_LENGTH + 1)),
    st.text(min_size=1, max_size=24).filter(lambda s: not s.startswith(TOKEN_PREFIX)),
    st.none(),
    st.integers(),
    st.binary(max_size=8),
)

modes = st.sampled_from(("check", "consume"))

operations = st.lists(
    st.one_of(
        st.tuples(st.just("issue"), st.integers(0, len(USERS) - 1), st.sampled_from(KINDS)),
        # Present a previously issued token (index taken modulo the number issued):
        # as issued, under the other kind, or its stored hash as if it were the token.
        st.tuples(st.just("use"), st.integers(0, 63), modes, st.sampled_from(("as_issued", "wrong_kind", "hash"))),
        st.tuples(st.just("bad"), st.sampled_from(KINDS), modes, bad_tokens),
        st.tuples(st.just("advance"), advances),
    ),
    max_size=40,
)


# --- model and harness --------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


@dataclass
class Issued:
    user_id: uuid.UUID
    kind: str
    token: str
    expires_at: datetime
    used: bool = False


def _snapshot(store: InMemoryAuthTokenStore) -> dict[str, tuple]:
    return {
        h: (r.user_id, r.kind, r.expires_at, r.created_at, r.used_at, r.superseded_at)
        for h, r in store.rows.items()
    }


def _is_latest(issued: list[Issued], item: Issued) -> bool:
    same = [i for i in issued if i.user_id == item.user_id and i.kind == item.kind]
    return same[-1] is item


async def _attempt(tokens: AuthTokens, mode: str, kind: str, token: object) -> uuid.UUID | LinkInvalid:
    try:
        if mode == "check":
            return await tokens.check(kind, token)  # type: ignore[arg-type]
        return await tokens.consume(kind, token)  # type: ignore[arg-type]
    except LinkInvalid as exc:
        return exc


def _assert_rejected(outcome: object) -> None:
    assert isinstance(outcome, LinkInvalid)
    assert outcome.code == LINK_INVALID
    assert str(outcome) == str(LinkInvalid())  # identical error for every cause


async def _run(ops: list[tuple]) -> None:
    clock = Clock()
    store = InMemoryAuthTokenStore()
    counter = iter(range(10**9))
    tokens = AuthTokens(
        store,
        verification_ttl=VERIFY_TTL,
        reset_ttl=RESET_TTL,
        clock=clock,
        token_factory=lambda: f"{TOKEN_PREFIX}{next(counter)}",
    )
    issued: list[Issued] = []

    for op in ops:
        before = _snapshot(store)

        if op[0] == "issue":
            _, user_idx, kind = op
            result = await tokens.issue(USERS[user_idx], kind)
            assert result.expires_at == clock.now + (VERIFY_TTL if kind == "verify" else RESET_TTL)
            assert hash_token(result.token) in store.rows
            assert result.token not in repr(result)
            issued.append(Issued(USERS[user_idx], kind, result.token, result.expires_at))

        elif op[0] == "advance":
            clock.now += op[1]

        elif op[0] == "bad":
            _, kind, mode, token = op
            _assert_rejected(await _attempt(tokens, mode, kind, token))
            assert _snapshot(store) == before

        else:  # "use"
            if not issued:
                continue
            _, idx, mode, variant = op
            item = issued[idx % len(issued)]
            kind, token = item.kind, item.token
            if variant == "wrong_kind":
                kind = "reset" if item.kind == "verify" else "verify"
            elif variant == "hash":
                token = hash_token(item.token)

            expected = (
                variant == "as_issued"
                and not item.used
                and _is_latest(issued, item)
                and clock.now < item.expires_at
            )
            outcome = await _attempt(tokens, mode, kind, token)

            if not expected:
                _assert_rejected(outcome)
                assert _snapshot(store) == before
            else:
                assert outcome == item.user_id
                after = _snapshot(store)
                if mode == "check":
                    assert after == before  # check never changes state
                else:
                    item.used = True
                    h = hash_token(item.token)
                    assert after[h][4] == clock.now  # used_at set
                    assert {k: v for k, v in after.items() if k != h} == {
                        k: v for k, v in before.items() if k != h
                    }

        # At most one usable token per (user, kind) at any time.
        for user_id in USERS:
            for kind in KINDS:
                active = [
                    r
                    for r in store.rows.values()
                    if r.user_id == user_id and r.kind == kind and r.used_at is None and r.superseded_at is None
                ]
                assert len(active) <= 1


# --- property -----------------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 33: Single-use, superseding tokens
@settings(max_examples=200, deadline=None)
@given(operations)
def test_single_use_superseding_tokens(ops):
    """Accepted iff latest of its kind, unused and unexpired; every rejection identical and inert.

    **Validates: Requirements 6.1, 6.7, 6.9**
    """
    asyncio.run(_run(ops))
