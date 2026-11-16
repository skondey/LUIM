"""AuthService orchestration (task 7.13): example tests over the in-memory stores.

Real collaborators throughout: argon2 with cheap parameters, a real Envelope and
blind index, AuthTokens, SessionManager with a JwtKeyring, MfaService with TOTP,
InMemoryLockout, the hash-chained InMemoryAuditStore and the auth mail jobs run
inline into a FakeMailer. An injected clock drives tokens, TOTP and the lockout.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from luim.accounts.jwt_keys import JwtKeyring  # noqa: E402
from luim.accounts.lockout import InMemoryLockout  # noqa: E402
from luim.accounts.mailer import FakeMailer  # noqa: E402
from luim.accounts.mfa import (  # noqa: E402
    Argon2Hasher,
    InMemoryMfaChallengeStore,
    InMemoryMfaStore,
    MfaCodeInvalid,
    MfaService,
    time_step,
    totp_code,
)
from luim.accounts.service import (  # noqa: E402
    ACTION_DEACTIVATE,
    ACTION_EMAIL_VERIFIED,
    ACTION_MFA_CHALLENGE,
    ACTION_PASSWORD_RESET,
    ACTION_RECOVERY_CODE_USED,
    ACTION_REGISTER,
    ACTION_ROLE_CHANGE,
    ACTION_SECURITY_EVENT,
    ACTION_SIGN_IN,
    REGISTER_ACCEPTED,
    Account,
    AdminActionRejected,
    AuthService,
    InMemoryAccountStore,
    LegalVersions,
    LinkInvalid,
    MfaChallengeRequired,
    MfaEnrolRequired,
    PasswordRejected,
    RegistrationInvalid,
    SignedIn,
    SignInFailed,
)
from luim.accounts.sessions import InMemorySessionStore, SessionManager  # noqa: E402
from luim.accounts.tokens import AuthTokens, InMemoryAuthTokenStore  # noqa: E402
from luim.security.audit import ANONYMOUS_ACTOR, InMemoryAuditStore  # noqa: E402
from luim.security.crypto import Envelope, aad, blind_index, normalise_email  # noqa: E402
from luim.workers.auth_mail import AuthMailJobs, InlineMailQueue  # noqa: E402

KEK = "k" * 32
INDEX_KEY = "i" * 32
JWT_SECRET = "s" * 48
LEGAL = LegalVersions(terms="2026-01", privacy="2026-01")
PASSWORD = "correct horse battery"
OTHER_PASSWORD = "another long passphrase"
EMAIL = "learner@example.com"
BASE_URL = "https://learn.example.test"
IP = "203.0.113.7"


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def ts(self) -> float:
        return self.now.timestamp()

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class CountingHasher(Argon2Hasher):
    """argon2id with minimal cost that counts hash / verify calls."""

    def __init__(self) -> None:
        super().__init__(time_cost=1, memory_cost=8, parallelism=1)
        self.hashes = 0
        self.verifies = 0

    def hash(self, password: str) -> str:
        self.hashes += 1
        return super().hash(password)

    def verify(self, password_hash: str, password: str) -> bool:
        self.verifies += 1
        return super().verify(password_hash, password)


@dataclass
class Env:
    service: AuthService
    accounts: InMemoryAccountStore
    audit: InMemoryAuditStore
    mailer: FakeMailer
    hasher: CountingHasher
    sessions: SessionManager
    session_store: InMemorySessionStore
    mfa: MfaService
    mfa_store: InMemoryMfaStore
    tokens: AuthTokens
    clock: Clock

    def actions(self, action: str) -> list:
        return [r for r in self.audit.records if r.action == action]

    def link_token(self, path: str, address: str = EMAIL) -> str:
        bodies = [m.body for m in self.mailer.to(address)]
        found = re.search(rf"{re.escape(path)}\?token=(\S+)", bodies[-1])
        assert found, "no link in the last mail"
        return unquote(found.group(1))


@pytest.fixture
def env() -> Env:
    clock = Clock()
    audit = InMemoryAuditStore(clock=clock)
    envelope = Envelope(KEK)
    for category in ("email", "profile", "mfa"):
        envelope.create_data_key(category)
    hasher = CountingHasher()
    accounts = InMemoryAccountStore(audit=audit.append)
    tokens = AuthTokens(InMemoryAuthTokenStore(), clock=clock)
    session_store = InMemorySessionStore()
    sessions = SessionManager(session_store, JwtKeyring.from_secret(JWT_SECRET, clock=clock), clock=clock)
    mfa_store = InMemoryMfaStore()
    holder: dict[str, AuthService] = {}

    async def on_security_event(user_id: uuid.UUID, kind: str) -> None:
        await holder["service"].on_mfa_security_event(user_id, kind)

    mfa = MfaService(
        mfa_store,
        envelope,
        on_security_event=on_security_event,
        hasher=Argon2Hasher(time_cost=1, memory_cost=8, parallelism=1),
        challenges=InMemoryMfaChallengeStore(clock=clock.ts),
        clock=clock.ts,
    )
    mailer = FakeMailer()
    jobs = AuthMailJobs(accounts, tokens, mailer, envelope, base_url=BASE_URL, app_name="Acme Learning")
    service = AuthService(
        accounts,
        hasher=hasher,
        tokens=tokens,
        sessions=sessions,
        mfa=mfa,
        lockout=InMemoryLockout(threshold=3, clock=clock.ts),
        envelope=envelope,
        audit=audit.append,
        mail=InlineMailQueue(jobs),
        index_key=INDEX_KEY,
        legal_versions=LEGAL,
        clock=clock,
    )
    holder["service"] = service
    return Env(service, accounts, audit, mailer, hasher, sessions, session_store, mfa, mfa_store, tokens, clock)


async def register(env: Env, email: str = EMAIL, password: str = PASSWORD) -> uuid.UUID:
    assert await env.service.register(email, password, None, LEGAL, IP) == REGISTER_ACCEPTED
    account = await env.accounts.get_by_email_hmac(blind_index(email, INDEX_KEY))
    assert account is not None
    return account.id


def add_account(env: Env, email: str, role: str, password: str = PASSWORD) -> uuid.UUID:
    uid = uuid.uuid4()
    env.accounts.add(
        Account(
            id=uid, email_hmac=blind_index(email, INDEX_KEY), password_hash=env.hasher.hash(password), role=role,
            email_verified_at=env.clock(),
            email_ct=env.service.envelope.encrypt("email", normalise_email(email), aad("users", "email_ct", uid)),
        )
    )
    return uid


# ------------------------------------------------------------------ registration


async def test_register_is_identical_for_new_and_existing_addresses(env: Env) -> None:
    before = env.hasher.hashes
    first = await env.service.register(" Learner@Example.com ", PASSWORD, "Ada", LEGAL, IP)
    assert env.hasher.hashes == before + 1
    second = await env.service.register("learner@example.com", OTHER_PASSWORD, None, LEGAL, IP)
    assert env.hasher.hashes == before + 2  # one argon2 hash on the existing-address path too
    assert first == second == REGISTER_ACCEPTED

    # One account, Learner role, original password and legal acceptance kept.
    assert len(env.accounts.accounts) == 1
    (account,) = env.accounts.accounts.values()
    assert account.role == "student"
    assert env.hasher.verify(account.password_hash, PASSWORD)
    assert not env.hasher.verify(account.password_hash, OTHER_PASSWORD)
    assert [(doc, version) for _, doc, version, _ in env.accounts.legal] == [("terms", "2026-01"), ("privacy", "2026-01")]

    # The worker sent a verification link to the new address and a notice for the repeat.
    subjects = [m.subject for m in env.mailer.to(EMAIL)]
    assert subjects == ["Confirm your email address for Acme Learning", "Sign-up attempt with your email address on Acme Learning"]
    assert "/verify?token=" in env.mailer.to(EMAIL)[0].body
    assert "token=" not in env.mailer.to(EMAIL)[1].body

    entries = env.actions(ACTION_REGISTER)
    assert [e.details["new_account"] for e in entries] == [True, False]
    assert entries[1].actor_id == ANONYMOUS_ACTOR and entries[1].target_id == str(account.id)


async def test_register_rejects_bad_input_and_creates_nothing(env: Env) -> None:
    with pytest.raises(RegistrationInvalid) as caught:
        await env.service.register("not-an-email", "short", "x" * 101, None, IP)
    assert {p.field for p in caught.value.problems} == {"email", "password", "display_name", "legal"}
    with pytest.raises(RegistrationInvalid) as caught:
        await env.service.register(EMAIL, PASSWORD, None, LegalVersions("old", "2026-01"), IP)
    assert [p.field for p in caught.value.problems] == ["legal"]
    assert env.accounts.accounts == {} and env.mailer.outbox == [] and env.hasher.hashes == 0


async def test_verify_email_link_is_single_use(env: Env) -> None:
    uid = await register(env)
    token = env.link_token("/verify")
    await env.service.verify_email(token, IP)
    assert (await env.accounts.get(uid)).email_verified_at == env.clock()
    with pytest.raises(LinkInvalid):
        await env.service.verify_email(token, IP)
    assert [e.target_id for e in env.actions(ACTION_EMAIL_VERIFIED)] == [str(uid)]

    # Resend for a verified account (or an unknown one) sends nothing and looks the same.
    sent = len(env.mailer.outbox)
    await env.service.resend_verification(EMAIL, IP)
    await env.service.resend_verification("nobody@example.com", IP)
    assert len(env.mailer.outbox) == sent


# ------------------------------------------------------------------ sign-in and lockout


async def test_sign_in_failures_are_generic_and_lock_the_account(env: Env) -> None:
    uid = await register(env)
    failures: list[SignInFailed] = []
    for email, password in [("nobody@example.com", PASSWORD), (EMAIL, "wrong password one"),
                            (EMAIL, "wrong password two"), (EMAIL, "wrong password three")]:
        with pytest.raises(SignInFailed) as caught:
            await env.service.sign_in(email, password, IP, "Mozilla/5.0")
        failures.append(caught.value)

    # The account is now locked: the correct password fails the same way.
    with pytest.raises(SignInFailed) as caught:
        await env.service.sign_in(EMAIL, PASSWORD, IP)
    failures.append(caught.value)
    assert len({(str(f), f.code, f.status) for f in failures}) == 1

    lock_mails = [m for m in env.mailer.to(EMAIL) if "locked" in m.subject]
    assert len(lock_mails) == 1
    with pytest.raises(SignInFailed):
        await env.service.sign_in(EMAIL, "wrong password four", IP)
    assert len([m for m in env.mailer.to(EMAIL) if "locked" in m.subject]) == 1  # one notice per lock

    reasons = [(e.target_id, e.details["reason"]) for e in env.actions(ACTION_SIGN_IN) if e.outcome == "failure"]
    assert reasons[0] == (None, "unknown_account")
    assert ("locked" in {r for _, r in reasons}) and all(t == str(uid) for t, _ in reasons[1:])
    assert all(e.actor_id == ANONYMOUS_ACTOR for e in env.actions(ACTION_SIGN_IN) if e.outcome == "failure")

    env.clock.advance(15 * 60)
    result = await env.service.sign_in(EMAIL, PASSWORD, IP, "Mozilla/5.0")
    assert isinstance(result, SignedIn) and result.tokens.session.kind == "full"
    assert env.actions(ACTION_SIGN_IN)[-1].outcome == "success"


async def test_every_sign_in_failure_costs_one_argon2_verification(env: Env) -> None:
    await register(env)
    for email, password in [("nobody@example.com", PASSWORD), (EMAIL, "wrong password one")]:
        before = env.hasher.verifies
        with pytest.raises(SignInFailed):
            await env.service.sign_in(email, password, IP)
        assert env.hasher.verifies == before + 1


async def test_admin_without_mfa_gets_only_an_enrolment_session(env: Env) -> None:
    add_account(env, "admin@example.com", "admin")
    result = await env.service.sign_in("admin@example.com", PASSWORD, IP)
    assert isinstance(result, MfaEnrolRequired)
    assert result.tokens.session.kind == "mfa_enrolment"


# ------------------------------------------------------------------ MFA


async def enrol_mfa(env: Env, uid: uuid.UUID) -> tuple[str, tuple[str, ...]]:
    env.mfa_store.add_user(uid, (await env.accounts.get(uid)).password_hash)
    enrolment = await env.mfa.begin_enrolment(uid, EMAIL)
    codes = await env.mfa.confirm_enrolment(uid, totp_code(enrolment.secret, time_step(env.clock.ts())))
    env.clock.advance(60)  # later codes are for a newer step
    return enrolment.secret, codes.codes


def wrong_code(secret: str, now: float) -> str:
    valid = {totp_code(secret, time_step(now) + d) for d in (-1, 0, 1)}
    return next(c for c in ("000000", "111111", "222222") if c not in valid)


async def test_mfa_challenge_then_totp_or_recovery_code(env: Env) -> None:
    uid = await register(env)
    secret, recovery = await enrol_mfa(env, uid)

    challenge = await env.service.sign_in(EMAIL, PASSWORD, IP, "Mozilla/5.0")
    assert isinstance(challenge, MfaChallengeRequired)
    assert env.session_store.sessions == {}  # no Session before the second factor
    with pytest.raises(MfaCodeInvalid):
        await env.service.complete_mfa(challenge.challenge_id, wrong_code(secret, env.clock.ts()), IP)
    pair = await env.service.complete_mfa(challenge.challenge_id, totp_code(secret, time_step(env.clock.ts())), IP)
    assert pair.session.user_id == uid and pair.session.kind == "full"
    assert [e.outcome for e in env.actions(ACTION_MFA_CHALLENGE)] == ["failure", "success"]

    second = await env.service.sign_in(EMAIL, PASSWORD, IP)
    assert isinstance(second, MfaChallengeRequired)
    await env.service.complete_mfa(second.challenge_id, recovery[0], IP)
    assert [e.target_id for e in env.actions(ACTION_RECOVERY_CODE_USED)] == [str(uid)]


async def test_invalid_mfa_codes_count_toward_the_lockout(env: Env) -> None:
    uid = await register(env)
    secret, _ = await enrol_mfa(env, uid)
    challenge = await env.service.sign_in(EMAIL, PASSWORD, IP)
    assert isinstance(challenge, MfaChallengeRequired)
    for _ in range(3):  # threshold 3
        with pytest.raises(MfaCodeInvalid):
            await env.service.complete_mfa(challenge.challenge_id, wrong_code(secret, env.clock.ts()), IP)
    assert len([m for m in env.mailer.to(EMAIL) if "locked" in m.subject]) == 1
    with pytest.raises(MfaCodeInvalid):  # even a valid code is refused while locked
        await env.service.complete_mfa(challenge.challenge_id, totp_code(secret, time_step(env.clock.ts())), IP)
    assert env.session_store.sessions == {}


# ------------------------------------------------------------------ password reset


async def test_password_reset_flow(env: Env) -> None:
    uid = await register(env)
    signed_in = await env.service.sign_in(EMAIL, PASSWORD, IP)
    assert isinstance(signed_in, SignedIn)

    sent = len(env.mailer.outbox)
    await env.service.request_password_reset("nobody@example.com", IP)
    assert len(env.mailer.outbox) == sent  # same call result, no mail
    await env.service.request_password_reset(EMAIL, IP)
    token = env.link_token("/reset")

    with pytest.raises(PasswordRejected) as caught:
        await env.service.reset_password(token, "short", IP)
    assert caught.value.code == "password_policy"
    assert await env.tokens.check("reset", token) == uid  # the token stays usable

    await env.service.reset_password(token, OTHER_PASSWORD, IP)
    with pytest.raises(LinkInvalid):
        await env.service.reset_password(token, OTHER_PASSWORD, IP)
    assert env.session_store.sessions[signed_in.tokens.session.id].revoked_at is not None  # Security_Event
    assert env.mailer.to(EMAIL)[-1].subject == "Your Acme Learning password was changed"
    with pytest.raises(SignInFailed):
        await env.service.sign_in(EMAIL, PASSWORD, IP)
    assert isinstance(await env.service.sign_in(EMAIL, OTHER_PASSWORD, IP), SignedIn)

    assert [e.details["kind"] for e in env.actions(ACTION_SECURITY_EVENT)] == ["password_reset"]
    assert [e.target_id for e in env.actions(ACTION_PASSWORD_RESET)] == [str(uid)]


# ------------------------------------------------------------------ admin actions


async def test_role_change_and_deactivation_are_audited_security_events(env: Env) -> None:
    admin = add_account(env, "admin@example.com", "admin")
    learner = await register(env)
    signed_in = await env.service.sign_in(EMAIL, PASSWORD, IP)
    assert isinstance(signed_in, SignedIn)

    with pytest.raises(AdminActionRejected) as caught:
        await env.service.change_role(learner, learner, "author", "self promotion attempt", IP)
    assert caught.value.code == "forbidden"
    with pytest.raises(AdminActionRejected) as caught:
        await env.service.change_role(admin, learner, "superuser", "not a real role here", IP)
    assert caught.value.code == "invalid_role"
    with pytest.raises(AdminActionRejected) as caught:
        await env.service.change_role(admin, admin, "learner", "demote the only admin", IP)
    assert caught.value.code == "last_admin"
    assert (await env.accounts.get(admin)).role == "admin"

    result = await env.service.change_role(admin, learner, "author", "now records courses", IP)
    assert result.status == "changed" and (await env.accounts.get(learner)).role == "lecturer"
    assert env.session_store.sessions[signed_in.tokens.session.id].revoked_at is not None
    changes = env.actions(ACTION_ROLE_CHANGE)
    assert [e.outcome for e in changes] == ["failure", "failure", "failure", "success"]
    assert changes[-1].details == {"previous_role": "student", "new_role": "lecturer", "reason": "now records courses"}
    assert changes[-1].actor_id == str(admin)

    await env.service.deactivate(admin, learner, "account closed on request", IP)
    with pytest.raises(SignInFailed):
        await env.service.sign_in(EMAIL, PASSWORD, IP)
    assert [e.outcome for e in env.actions(ACTION_DEACTIVATE)] == ["success"]
    assert [e.details["kind"] for e in env.actions(ACTION_SECURITY_EVENT)] == ["role_changed", "deactivated"]

    assert (await env.audit.verify()).ok
