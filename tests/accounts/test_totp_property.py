"""Property 36: TOTP acceptance and replay (task 7.10).

Expected codes are computed independently of :mod:`ddi_ai.accounts.mfa` with a
small RFC 4226 / RFC 6238 implementation (HMAC-SHA1, dynamic truncation, 6
digits, 30 s step) built on ``hmac``/``hashlib``.

* :func:`match_totp` is checked directly: for any secret, time, last accepted
  step and submitted code, it returns a step iff the code equals the TOTP of
  step *t*-1, *t* or *t*+1 (non-negative) and that step is greater than the last
  accepted step; the returned step is the highest such step.
* :class:`MfaService` (``InMemoryMfaStore``, a real ``Envelope`` and argon2 with
  cheap parameters, an injected clock, no database) runs random sequences of
  clock advances, TOTP submissions (in and outside the window, random codes and
  replays) and recovery-code use / regeneration, compared with a model: a TOTP
  code is accepted iff the rule above holds against the stored ``mfa_last_step``
  (which then advances, so a code or step is never accepted twice), and a
  recovery code is accepted iff it belongs to the current batch and is unused
  (regeneration invalidates every earlier code).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import struct
import uuid

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.accounts.mfa import (
    CODE_INVALID_MESSAGE,
    Argon2Hasher,
    InMemoryMfaStore,
    MfaCodeInvalid,
    MfaService,
    match_totp,
    normalise_recovery_code,
)
from ddi_ai.security.crypto import Envelope

STEP = 30
DIGITS = 6
WINDOW = 1
USER = uuid.UUID(int=36)
KEK = "k" * 32

# --- independent reference (RFC 4226 HOTP / RFC 6238 TOTP) ---------------------------------


def ref_hotp(secret_b32: str, counter: int) -> str:
    key = base64.b32decode(secret_b32, casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**DIGITS).zfill(DIGITS)


def ref_step(now: float) -> int:
    return int(now // STEP)


def expected_step(secret: str, code: str, now: float, last_step: int | None) -> int | None:
    """Highest step in t-1..t+1 (>= 0, > last_step) whose TOTP equals ``code``, else None."""
    t = ref_step(now)
    hits = [
        s
        for s in range(t - WINDOW, t + WINDOW + 1)
        if s >= 0 and (last_step is None or s > last_step) and ref_hotp(secret, s) == code
    ]
    return max(hits) if hits else None


def test_reference_matches_rfc6238_vectors():
    """RFC 6238 Appendix B (SHA-1), truncated to 6 digits, sanity-checks the reference."""
    secret = base64.b32encode(b"12345678901234567890").decode()
    for now, code8 in ((59, "94287082"), (1111111109, "07081804"), (2000000000, "69279037")):
        assert ref_hotp(secret, ref_step(now)) == code8[-DIGITS:]


# --- strategies ----------------------------------------------------------------------------

# Base32 secrets without padding (byte lengths that are multiples of 5), as production uses.
secrets_b32 = st.integers(2, 8).flatmap(
    lambda n: st.binary(min_size=5 * n, max_size=5 * n).map(lambda b: base64.b32encode(b).decode())
)
# Times include the first steps (t-1 < 0) and step boundaries.
times = st.one_of(
    st.floats(min_value=0, max_value=4 * STEP, allow_nan=False, allow_infinity=False),
    st.integers(0, 2**33).map(float),
    st.integers(1, 2**28).flatmap(lambda k: st.sampled_from([k * STEP - 1e-3, float(k * STEP), k * STEP + 1e-3])),
)
six_digits = st.integers(0, 10**DIGITS - 1).map(lambda n: str(n).zfill(DIGITS))


# --- property: match_totp ------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 36: TOTP acceptance and replay
@settings(max_examples=300, deadline=None)
@given(
    secret=secrets_b32,
    now=times,
    offset=st.one_of(st.integers(-3, 3), st.none()),
    random_code=six_digits,
    last_delta=st.one_of(st.none(), st.integers(-3, 2)),
)
def test_match_totp_window_and_last_step(secret, now, offset, random_code, last_delta):
    """Accepted iff the code is the TOTP of a step in t-1..t+1 greater than the last step.

    **Validates: Requirements 17.5, 17.10**
    """
    t = ref_step(now)
    last_step = None if last_delta is None else t + last_delta
    if offset is not None and t + offset >= 0:
        code = ref_hotp(secret, t + offset)
    else:
        code = random_code

    got = match_totp(secret, code, now, last_step)
    assert got == expected_step(secret, code, now, last_step)

    # Codes from inside the window are accepted unless their step is already used.
    if offset is not None and abs(offset) <= WINDOW and t + offset >= 0:
        if last_step is None or t + offset > last_step:
            assert got is not None and got >= t + offset
        else:
            # Replaying an accepted step is refused (unless another fresh step collides).
            assert got is None or got > last_step
    # Once a step is recorded, the same code at the same time is never accepted again.
    if got is not None:
        assert match_totp(secret, code, now, got) is None


# --- property: MfaService sequences --------------------------------------------------------

advances = st.one_of(
    st.integers(0, 3 * STEP),
    st.sampled_from([1, STEP - 1, STEP, STEP + 1, 2 * STEP]),
    st.integers(0, 10**6),
)

operations = st.lists(
    st.one_of(
        st.tuples(st.just("advance"), advances),
        st.tuples(st.just("totp"), st.integers(-3, 3)),
        st.tuples(st.just("random_totp"), six_digits),
        st.tuples(st.just("replay")),
        # Recovery code by index into every code ever issued, in display / upper-case form.
        st.tuples(st.just("recovery"), st.integers(0, 63), st.booleans()),
        st.tuples(st.just("regenerate")),
    ),
    max_size=30,
)


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


async def _no_event(user_id: uuid.UUID, event: str) -> None:  # pragma: no cover - not reached
    raise AssertionError("no Security_Event expected")


async def _verify(service: MfaService, code: str) -> str | MfaCodeInvalid:
    try:
        return await service.verify(USER, code)
    except MfaCodeInvalid as exc:
        return exc


def _assert_rejected(outcome: object) -> None:
    assert isinstance(outcome, MfaCodeInvalid)
    assert outcome.user_id == USER
    assert str(outcome) == CODE_INVALID_MESSAGE


async def _run(start: float, ops: list[tuple]) -> None:
    clock = Clock(start)
    store = InMemoryMfaStore()
    store.add_user(USER, "unused-password-hash")
    envelope = Envelope(KEK)
    envelope.create_data_key("mfa")
    service = MfaService(
        store,
        envelope,
        on_security_event=_no_event,
        hasher=Argon2Hasher(time_cost=1, memory_cost=8, parallelism=1),
        clock=clock,
    )

    enrolment = await service.begin_enrolment(USER, "user@example.com")
    secret = enrolment.secret
    first = ref_hotp(secret, ref_step(clock.now))
    last_step = expected_step(secret, first, clock.now, None)
    batch = await service.confirm_enrolment(USER, first)
    assert store.users[USER].last_step == last_step
    last_code = first

    issued: list[str] = list(batch.codes)  # every recovery code ever shown
    valid: set[str] = {normalise_recovery_code(c) for c in batch.codes}  # current batch, unused
    assert len(valid) == 10

    for op in ops:
        kind = op[0]
        if kind == "advance":
            clock.now += op[1]
            continue

        if kind == "regenerate":
            batch = await service.regenerate_recovery_codes(USER)
            issued.extend(batch.codes)
            valid = {normalise_recovery_code(c) for c in batch.codes}
            continue

        if kind == "recovery":
            _, idx, upper = op
            code = issued[idx % len(issued)]
            norm = normalise_recovery_code(code)
            outcome = await _verify(service, code.upper() if upper else code)
            if norm in valid:
                assert outcome == "recovery"
                valid.discard(norm)
            else:
                _assert_rejected(outcome)
            assert store.users[USER].last_step == last_step  # recovery never touches the step
            continue

        t = ref_step(clock.now)
        if kind == "totp":
            code = ref_hotp(secret, max(0, t + op[1]))
        elif kind == "random_totp":
            code = op[1]
        else:  # "replay": resubmit the last accepted TOTP code at the current time
            code = last_code

        want = expected_step(secret, code, clock.now, last_step)
        outcome = await _verify(service, code)
        if want is None:
            _assert_rejected(outcome)
            assert store.users[USER].last_step == last_step
        else:
            assert outcome == "totp"
            assert want > (last_step if last_step is not None else -1)
            last_step, last_code = want, code
            assert store.users[USER].last_step == last_step
            # Immediate replay of the same code is always refused.
            _assert_rejected(await _verify(service, code))
            assert store.users[USER].last_step == last_step

    # Unused codes in the current batch still work; every earlier/used code does not.
    for code in issued:
        norm = normalise_recovery_code(code)
        outcome = await _verify(service, code)
        if norm in valid:
            assert outcome == "recovery"
            valid.discard(norm)
        else:
            _assert_rejected(outcome)
    assert not valid


# Feature: paid-access-security-and-assistant, Property 36: TOTP acceptance and replay
@settings(max_examples=60, deadline=None)
@given(start=st.integers(0, 2**33).map(float), ops=operations)
def test_mfa_service_totp_replay_and_recovery_codes(start, ops):
    """TOTP accepted iff in window and newer than mfa_last_step; recovery codes single use.

    **Validates: Requirements 17.5, 17.10**
    """
    asyncio.run(_run(start, ops))
