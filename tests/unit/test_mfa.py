"""TOTP MFA and recovery codes (task 7.9; Req 17.3, 17.4, 17.5, 17.9, 17.10). In-memory stores."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

pyotp = pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required for MFA")
pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required for MFA")

from ddi_ai.accounts.mfa import (  # noqa: E402
    CHALLENGE_TTL_SECONDS,
    MFA_CATEGORY,
    RECOVERY_CODE_COUNT,
    SECURITY_EVENT_MFA_DISABLED,
    Argon2Hasher,
    InMemoryMfaChallengeStore,
    InMemoryMfaStore,
    MfaAlreadyEnrolled,
    MfaChallengeStore,
    MfaCodeInvalid,
    MfaCredentialsInvalid,
    MfaNotEnrolled,
    MfaService,
    MfaStore,
    MfaUnavailable,
    RedisMfaChallengeStore,
    SqlMfaStore,
    match_totp,
    mfa_required,
    needs_enrolment,
    normalise_recovery_code,
    time_step,
    totp_code,
)
from ddi_ai.security.crypto import Envelope, aad  # noqa: E402

KEK = "k" * 40
PASSWORD = "correct horse battery staple"
USER = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # base32("12345678901234567890"), RFC 6238 App. B
T0 = 1_700_000_015.0  # mid-step


class Clock:
    def __init__(self, now: float = T0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def code_at(secret: str, t: float) -> str:
    """Independent oracle: pyotp's own TOTP for unix time ``t``."""
    return pyotp.TOTP(secret).at(datetime.fromtimestamp(t, UTC))


def wrong_code(secret: str, t: float) -> str:
    """A 6-digit code that matches none of the steps in the window around ``t``."""
    window = {code_at(secret, t + d) for d in (-30, 0, 30)}
    return next(c for c in ("000000", "111111", "222222", "333333") if c not in window)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def hasher() -> Argon2Hasher:
    return Argon2Hasher(time_cost=1, memory_cost=8, parallelism=1)  # cheap for tests


@pytest.fixture
def store(hasher) -> InMemoryMfaStore:
    s = InMemoryMfaStore()
    s.add_user(USER, hasher.hash(PASSWORD))
    return s


@pytest.fixture
def events() -> list[tuple[uuid.UUID, str]]:
    return []


@pytest.fixture
def service(store, hasher, clock, events) -> MfaService:
    env = Envelope(KEK)
    env.create_data_key(MFA_CATEGORY)

    async def on_event(user_id: uuid.UUID, name: str) -> None:
        events.append((user_id, name))

    return MfaService(
        store,
        env,
        on_security_event=on_event,
        hasher=hasher,
        challenges=InMemoryMfaChallengeStore(clock),
        clock=clock,
    )


async def enrol(service: MfaService, clock: Clock) -> tuple[str, tuple[str, ...]]:
    enrolment = await service.begin_enrolment(USER, "user@example.com")
    codes = await service.confirm_enrolment(USER, code_at(enrolment.secret, clock.now))
    clock.now += 30  # next step, so a fresh code is acceptable
    return enrolment.secret, codes.codes


# ---------------------------------------------------------------- pure TOTP


def test_rfc6238_vector():
    # RFC 6238 SHA-1 vector at T=59 is 94287082; the 6-digit code is its last 6 digits.
    assert totp_code(RFC_SECRET, time_step(59)) == "287082"


def test_match_totp_window_and_replay():
    t = time_step(T0)
    for offset in (-1, 0, 1):
        code = totp_code(RFC_SECRET, t + offset)
        assert match_totp(RFC_SECRET, code, T0, None) == t + offset
        assert match_totp(RFC_SECRET, code, T0, t + offset) is None  # already accepted step
        assert match_totp(RFC_SECRET, code, T0, t + offset - 1) == t + offset
    for offset in (-2, 2):
        assert match_totp(RFC_SECRET, totp_code(RFC_SECRET, t + offset), T0, None) is None
    assert match_totp(RFC_SECRET, " " + totp_code(RFC_SECRET, t)[:3] + " " + totp_code(RFC_SECRET, t)[3:], T0, None) == t
    for bad in ("", "12345", "1234567", "abcdef", None, 123456, "１２３４５６"):
        assert match_totp(RFC_SECRET, bad, T0, None) is None


def test_role_policy():
    assert mfa_required("admin") and mfa_required("lecturer")
    assert not mfa_required("student") and not mfa_required(None)
    assert needs_enrolment("admin", False) and not needs_enrolment("admin", True)
    assert not needs_enrolment("student", False)


def test_recovery_code_normalisation():
    assert normalise_recovery_code("ABCDE-FGHJK") == "abcdefghjk"
    assert normalise_recovery_code(" abcde fghjk ") == "abcdefghjk"
    assert normalise_recovery_code("abcde-fghj0") is None  # 0 not in alphabet
    assert normalise_recovery_code("abc") is None


def test_stores_satisfy_protocols():
    assert isinstance(InMemoryMfaStore(), MfaStore)
    assert isinstance(SqlMfaStore(sessionmaker=lambda: None), MfaStore)
    assert isinstance(InMemoryMfaChallengeStore(), MfaChallengeStore)

    class FakeRedis:
        pass

    assert isinstance(RedisMfaChallengeStore(FakeRedis()), MfaChallengeStore)
    assert RedisMfaChallengeStore(FakeRedis()).key("abc") == "mfa_chal:abc"


# ---------------------------------------------------------------- enrolment


async def test_enrolment_stores_encrypted_secret_and_hashed_codes(service, store, clock):
    enrolment = await service.begin_enrolment(USER, "user@example.com")
    assert enrolment.secret not in repr(enrolment)
    assert enrolment.uri.startswith("otpauth://totp/") and "issuer=DDI-Ai" in enrolment.uri
    row = store.users[USER]
    assert row.enabled is False and row.secret_ct is not None
    assert enrolment.secret.encode() not in row.secret_ct
    assert service.envelope.decrypt_text(MFA_CATEGORY, row.secret_ct, aad("users", "mfa_secret_ct", USER)) == (
        enrolment.secret
    )

    with pytest.raises(MfaCodeInvalid):
        await service.confirm_enrolment(USER, wrong_code(enrolment.secret, clock.now))
    assert store.users[USER].enabled is False

    result = await service.confirm_enrolment(USER, code_at(enrolment.secret, clock.now))
    assert len(result.codes) == RECOVERY_CODE_COUNT == len(set(result.codes))
    assert result.codes[0] not in repr(result)
    assert store.users[USER].enabled is True
    assert store.users[USER].last_step == time_step(clock.now)
    stored = [r.code_hash for r in store.codes.values()]
    assert len(stored) == RECOVERY_CODE_COUNT
    assert all(h.startswith("$argon2id$") for h in stored)
    assert not set(stored) & {normalise_recovery_code(c) for c in result.codes}

    with pytest.raises(MfaAlreadyEnrolled):
        await service.begin_enrolment(USER, "user@example.com")


async def test_confirm_without_begin(service):
    with pytest.raises(MfaNotEnrolled):
        await service.confirm_enrolment(USER, "123456")


async def test_enrolment_code_cannot_be_replayed(service, clock):
    enrolment = await service.begin_enrolment(USER, "user@example.com")
    code = code_at(enrolment.secret, clock.now)
    await service.confirm_enrolment(USER, code)
    with pytest.raises(MfaCodeInvalid):
        await service.verify(USER, code)


# ------------------------------------------------------------- verification


async def test_totp_accepted_once_per_step(service, clock):
    secret, _ = await enrol(service, clock)
    code = code_at(secret, clock.now)
    assert await service.verify(USER, code) == "totp"
    with pytest.raises(MfaCodeInvalid) as exc:
        await service.verify(USER, code)
    assert exc.value.user_id == USER
    # An earlier step's code is refused once a later step was accepted.
    clock.now += 30
    later = code_at(secret, clock.now + 30)
    assert await service.verify(USER, later) == "totp"
    with pytest.raises(MfaCodeInvalid):
        await service.verify(USER, code_at(secret, clock.now))


async def test_tampered_secret_fails_closed(service, store, clock):
    secret, _ = await enrol(service, clock)
    ct = bytearray(store.users[USER].secret_ct)
    ct[-1] ^= 1
    store.users[USER].secret_ct = bytes(ct)
    with pytest.raises(MfaUnavailable) as exc:
        await service.verify(USER, code_at(secret, clock.now))
    assert secret not in str(exc.value)


async def test_recovery_codes_single_use_and_regeneration(service, clock):
    _, codes = await enrol(service, clock)
    assert await service.verify(USER, codes[0].upper().replace("-", "")) == "recovery"
    with pytest.raises(MfaCodeInvalid):
        await service.verify(USER, codes[0])
    assert await service.verify(USER, codes[1]) == "recovery"

    fresh = await service.regenerate_recovery_codes(USER)
    assert len(fresh.codes) == RECOVERY_CODE_COUNT
    for old in codes[2:4]:
        with pytest.raises(MfaCodeInvalid):
            await service.verify(USER, old)
    assert await service.verify(USER, fresh.codes[0]) == "recovery"


async def test_regenerate_requires_mfa(service):
    with pytest.raises(MfaNotEnrolled):
        await service.regenerate_recovery_codes(USER)


# ---------------------------------------------------------------- challenge


async def test_challenge_completes_once(service, clock):
    secret, _ = await enrol(service, clock)
    ch = service.start_challenge(USER, {"device": "Firefox on Linux"})
    assert ch.id not in repr(ch)
    with pytest.raises(MfaCodeInvalid) as exc:
        await service.complete_challenge(ch.id, wrong_code(secret, clock.now))
    assert exc.value.user_id == USER  # counted toward lockout by the caller
    done, method = await service.complete_challenge(ch.id, code_at(secret, clock.now))
    assert (done.user_id, done.meta["device"], method) == (USER, "Firefox on Linux", "totp")
    clock.now += 30
    with pytest.raises(MfaCodeInvalid) as exc:
        await service.complete_challenge(ch.id, code_at(secret, clock.now))
    assert exc.value.user_id is None


async def test_challenge_expires_after_five_minutes(service, clock):
    secret, codes = await enrol(service, clock)
    ch = service.start_challenge(USER)
    clock.now += CHALLENGE_TTL_SECONDS - 1
    assert service.challenges.get(ch.id) is not None
    clock.now += 1
    with pytest.raises(MfaCodeInvalid) as exc:
        await service.complete_challenge(ch.id, code_at(secret, clock.now))
    assert exc.value.user_id is None
    with pytest.raises(MfaCodeInvalid):
        await service.complete_challenge("x" * 500, codes[0])


async def test_challenge_accepts_recovery_code(service, clock):
    _, codes = await enrol(service, clock)
    ch = service.start_challenge(USER)
    _, method = await service.complete_challenge(ch.id, codes[0])
    assert method == "recovery"


# ------------------------------------------------------------------ disable


async def test_disable_requires_password_and_totp(service, store, clock, events):
    secret, codes = await enrol(service, clock)
    with pytest.raises(MfaCredentialsInvalid):
        await service.disable(USER, "wrong password!!", code_at(secret, clock.now))
    with pytest.raises(MfaCodeInvalid):
        await service.disable(USER, PASSWORD, codes[0])  # recovery codes cannot turn MFA off
    assert store.users[USER].enabled is True and events == []

    await service.disable(USER, PASSWORD, code_at(secret, clock.now))
    row = store.users[USER]
    assert (row.enabled, row.secret_ct, row.last_step) == (False, None, None)
    assert store.codes == {}
    assert events == [(USER, SECURITY_EVENT_MFA_DISABLED)]
    with pytest.raises(MfaNotEnrolled):
        await service.disable(USER, PASSWORD, code_at(secret, clock.now))
