"""Property test for JWT key rotation grace (Req 16.6).

An in-memory keyring (``JwtKeyring.from_secret``, no store, no Envelope) with an
injected clock is rotated one to three times. Before every rotation a token is
signed with the then-current key; its ``exp`` is drawn independently so that the
grace rule and the expiry rule can be told apart. At a drawn presentation time,
often placed exactly on (or one second around) a retired key's grace deadline,
every token must verify iff its key is active or ``now < retired_at + 7 days``,
and it is not expired. Tokens issued after a rotation carry the new ``kid``;
tokens with an unknown ``kid``, without a ``kid``, or with a ``kid`` that does
not match the signing key are rejected. All times are whole seconds, so the
integer ``exp``/``iat`` claims are exact.
"""

from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.access.gate import TokenInvalid
from ddi_ai.accounts.jwt_keys import (
    ACCESS_TOKEN_TYPE,
    ENV_KID,
    JWT_ALGORITHM,
    JWT_ISSUER,
    VERIFY_GRACE,
    JwtKeyring,
)
from ddi_ai.api.auth import TokenService

GRACE_S = int(VERIFY_GRACE.total_seconds())
DAY_S = 24 * 3600
BASE = datetime(2026, 1, 1, tzinfo=UTC)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _claims(n: int, issued: datetime, exp: datetime) -> dict:
    return {
        "sub": f"user-{n}",
        "sid": f"session-{n}",
        "ep": n,
        "type": ACCESS_TOKEN_TYPE,
        "iss": JWT_ISSUER,
        "iat": int(issued.timestamp()),
        "exp": int(exp.timestamp()),
        "jti": secrets.token_hex(8),
    }


# Gaps between rotations (seconds), biased towards the grace boundary.
gaps = st.one_of(
    st.sampled_from([0, 1, GRACE_S - 1, GRACE_S, GRACE_S + 1]),
    st.integers(min_value=0, max_value=10 * DAY_S),
)
# Token lifetimes (seconds) measured from the signing time.
lifetimes = st.one_of(
    st.sampled_from([1, GRACE_S, GRACE_S + 1, 20 * DAY_S]),
    st.integers(min_value=1, max_value=20 * DAY_S),
)


@st.composite
def scenarios(draw):
    secret = draw(st.binary(min_size=32, max_size=64))
    start = draw(st.integers(min_value=0, max_value=365 * DAY_S))
    rotation_gaps = draw(st.lists(gaps, min_size=1, max_size=3))
    # Rotation i happens at start + sum(gaps[:i+1]).
    rotations, t = [], start
    for gap in rotation_gaps:
        t += gap
        rotations.append(t)
    token_lifetimes = draw(st.lists(lifetimes, min_size=len(rotations), max_size=len(rotations)))
    # Presentation time: on/around a retired key's deadline, or anywhere after the last rotation.
    if draw(st.booleans()):
        deadline = rotations[draw(st.integers(0, len(rotations) - 1))] + GRACE_S
        present = max(rotations[-1], deadline + draw(st.sampled_from([-1, 0, 1])))
    else:
        present = rotations[-1] + draw(st.integers(min_value=0, max_value=15 * DAY_S))
    return secret, start, rotations, token_lifetimes, present


def _accepts(keyring: JwtKeyring, token: str) -> bool:
    try:
        keyring.verify_access_sync(token)
    except TokenInvalid:
        return False
    return True


# Feature: paid-access-security-and-assistant, Property 38: JWT key rotation grace
@settings(max_examples=150, deadline=None)
@given(scenarios())
def test_jwt_key_rotation_grace_property(scenario):
    """**Validates: Requirements 16.6**"""
    secret, start, rotations, token_lifetimes, present = scenario
    clock = Clock(BASE + timedelta(seconds=start))
    keyring = JwtKeyring.from_secret(secret, clock=clock)
    service = TokenService(keyring=keyring)
    assert keyring.current_kid == ENV_KID

    # (token, signing kid, exp, retired_at, n) for each pre-rotation token.
    old_tokens = []
    seen_kids = {ENV_KID}
    for n, (at, lifetime) in enumerate(zip(rotations, token_lifetimes, strict=True)):
        clock.now = BASE + timedelta(seconds=at)
        previous_kid = keyring.current_kid
        exp = clock.now + timedelta(seconds=lifetime)
        token = keyring.sign(_claims(n, clock.now, exp))
        assert jwt.get_unverified_header(token)["kid"] == previous_kid

        new_kid = asyncio.run(keyring.rotate())
        # The rotation retires the previous key now and signs with the new one.
        assert new_kid not in seen_kids
        seen_kids.add(new_kid)
        assert keyring.current_kid == new_kid
        fresh = keyring.issue_access(f"user-{n}", f"session-{n}", n)
        assert jwt.get_unverified_header(fresh)["kid"] == new_kid
        assert keyring.verify_access_sync(fresh).kid == new_kid
        old_tokens.append((token, previous_kid, exp, clock.now, n))

    clock.now = BASE + timedelta(seconds=present)
    current_kid = keyring.current_kid

    expected_kids = {current_kid}
    for token, kid, exp, retired_at, n in old_tokens:
        within_grace = clock.now < retired_at + VERIFY_GRACE
        not_expired = clock.now.timestamp() < exp.timestamp()
        if within_grace:
            expected_kids.add(kid)
        if within_grace and not_expired:
            claims = keyring.verify_access_sync(token)
            assert claims.kid == kid
            assert claims.user_id == f"user-{n}" and claims.session_id == f"session-{n}"
            # The TokenService wrapper agrees with the keyring.
            assert asyncio.run(service.verify_access(token)).kid == kid
        else:
            with pytest.raises(TokenInvalid):
                keyring.verify_access_sync(token)
            with pytest.raises(TokenInvalid):
                asyncio.run(service.verify_access(token))

    assert set(keyring.verifying_kids()) == expected_kids

    # A token issued now is signed with the current key and verifies.
    now_token = service.issue_access("user-now", "session-now", 0)
    assert jwt.get_unverified_header(now_token)["kid"] == current_kid
    assert asyncio.run(service.verify_access(now_token)).kid == current_kid

    payload = _claims(99, clock.now, clock.now + timedelta(minutes=10))
    # Unknown kid (no reload without a store): rejected.
    unknown_kid = "k-unknown-" + secrets.token_hex(4)
    unknown = jwt.encode(payload, secret, algorithm=JWT_ALGORITHM, headers={"kid": unknown_kid})
    assert not _accepts(keyring, unknown)
    with pytest.raises(TokenInvalid):
        asyncio.run(service.verify_access(unknown))
    # No kid header: rejected even with a valid signature by a known key.
    no_kid = jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)
    assert "kid" not in jwt.get_unverified_header(no_kid)
    assert not _accepts(keyring, no_kid)
    # The current kid with the (retired) env-1 secret: signature mismatch, rejected.
    spoofed = jwt.encode(payload, secret, algorithm=JWT_ALGORITHM, headers={"kid": current_kid})
    assert not _accepts(keyring, spoofed)
    # The retired env-1 kid with its own secret: accepted only within env-1's grace window.
    env_token = jwt.encode(payload, secret, algorithm=JWT_ALGORITHM, headers={"kid": ENV_KID})
    assert _accepts(keyring, env_token) == (clock.now < BASE + timedelta(seconds=rotations[0]) + VERIFY_GRACE)
