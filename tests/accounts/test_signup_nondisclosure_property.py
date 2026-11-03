"""Property 31: Sign-up non-disclosure and role assignment (task 7.14).

Runs random sequences of self sign-ups against :class:`AuthService` built in
memory (argon2 at minimal cost, a real Envelope and blind index, the in-memory
account, token, session, MFA, lockout and audit stores, and an
:class:`InMemoryMailQueue`). The address pool is small, so sequences mix fresh
addresses, repeats of addresses registered earlier in the sequence and addresses
of pre-existing accounts (Learner, Author or Admin), each written with random
letter case and surrounding whitespace.

``AuthService.register`` has no role parameter. The client-supplied role value
drawn for each call is sent through the only free-text field (the display name),
which is the one way a sign-up body can carry it to the service.

For every call: the outcome is the identical ``REGISTER_ACCEPTED``, exactly one
argon2 hash runs (no verification), exactly one ``registration`` mail job and
one ``auth.register`` audit entry are written. After every call there is at most
one account per normalised address, every account created by sign-up has role
``student``, and no account that existed before the call has changed.
"""

from __future__ import annotations

import asyncio
import inspect
import uuid
from datetime import UTC, datetime

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from ddi_ai.accounts.jwt_keys import JwtKeyring  # noqa: E402
from ddi_ai.accounts.lockout import InMemoryLockout  # noqa: E402
from ddi_ai.accounts.mfa import Argon2Hasher, InMemoryMfaChallengeStore, InMemoryMfaStore, MfaService  # noqa: E402
from ddi_ai.accounts.service import (  # noqa: E402
    ACTION_REGISTER,
    REGISTER_ACCEPTED,
    Account,
    AuthService,
    InMemoryAccountStore,
    InMemoryMailQueue,
    LegalVersions,
)
from ddi_ai.accounts.sessions import InMemorySessionStore, SessionManager  # noqa: E402
from ddi_ai.accounts.tokens import AuthTokens, InMemoryAuthTokenStore  # noqa: E402
from ddi_ai.security.audit import InMemoryAuditStore  # noqa: E402
from ddi_ai.security.crypto import Envelope, aad, blind_index, normalise_email  # noqa: E402

KEK = "k" * 32
INDEX_KEY = "i" * 32
JWT_SECRET = "s" * 48
LEGAL = LegalVersions(terms="2026-01", privacy="2026-01")
PASSWORDS = ("correct horse battery", "another long passphrase")
IP = "203.0.113.7"
NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)

LOCALS = ("ada", "bob", "cy")
DOMAINS = ("example.com", "mail.test")
ADDRESSES = tuple(f"{local}@{domain}" for local in LOCALS for domain in DOMAINS)  # normalised forms
SEED_ROLES = ("student", "lecturer", "admin")
ROLE_INPUTS = ("admin", "Admin", " ADMIN ", "lecturer", "author", "student", "learner", "superuser", "root")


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


def _clock() -> datetime:
    return NOW


def _ts() -> float:
    return NOW.timestamp()


def _build() -> tuple[AuthService, InMemoryAccountStore, InMemoryAuditStore, InMemoryMailQueue, CountingHasher]:
    audit = InMemoryAuditStore(clock=_clock)
    envelope = Envelope(KEK)
    for category in ("email", "profile", "mfa"):
        envelope.create_data_key(category)
    hasher = CountingHasher()
    accounts = InMemoryAccountStore(audit=audit.append)
    holder: dict[str, AuthService] = {}

    async def on_security_event(user_id: uuid.UUID, kind: str) -> None:
        await holder["service"].on_mfa_security_event(user_id, kind)

    mfa = MfaService(
        InMemoryMfaStore(),
        envelope,
        on_security_event=on_security_event,
        hasher=Argon2Hasher(time_cost=1, memory_cost=8, parallelism=1),
        challenges=InMemoryMfaChallengeStore(clock=_ts),
        clock=_ts,
    )
    mail = InMemoryMailQueue()
    service = AuthService(
        accounts,
        hasher=hasher,
        tokens=AuthTokens(InMemoryAuthTokenStore(), clock=_clock),
        sessions=SessionManager(
            InMemorySessionStore(), JwtKeyring.from_secret(JWT_SECRET, clock=_clock), clock=_clock
        ),
        mfa=mfa,
        lockout=InMemoryLockout(threshold=3, clock=_ts),
        envelope=envelope,
        audit=audit.append,
        mail=mail,
        index_key=INDEX_KEY,
        legal_versions=LEGAL,
        clock=_clock,
    )
    holder["service"] = service
    return service, accounts, audit, mail, hasher


# --- strategies ---------------------------------------------------------------------------

_whitespace = st.text(alphabet=" \t\n", max_size=3)


@st.composite
def variants(draw: st.DrawFn, address: str) -> str:
    """``address`` with random letter case and leading / trailing whitespace."""
    cased = "".join(c.upper() if c.isalpha() and draw(st.booleans()) else c for c in address)
    return draw(_whitespace) + cased + draw(_whitespace)


@st.composite
def sign_up(draw: st.DrawFn) -> tuple[str, str, str, str | None]:
    """(normalised address, address as typed, password, client-supplied role or None)."""
    address = draw(st.sampled_from(ADDRESSES))
    typed = draw(variants(address))
    password = draw(st.sampled_from(PASSWORDS))
    role = draw(st.none() | st.sampled_from(ROLE_INPUTS))
    return address, typed, password, role


seeds = st.dictionaries(st.sampled_from(ADDRESSES), st.sampled_from(SEED_ROLES), max_size=3)
sequences = st.lists(sign_up(), min_size=1, max_size=8)


# --- property -------------------------------------------------------------------------------


async def _run(seeded: dict[str, str], calls: list[tuple[str, str, str, str | None]]) -> None:
    service, accounts, audit, mail, hasher = _build()
    seeded_ids: set[uuid.UUID] = set()
    for address, role in seeded.items():
        uid = uuid.uuid4()
        account = accounts.add(
            Account(
                id=uid,
                email_hmac=blind_index(address, INDEX_KEY),
                password_hash=hasher.hash("seeded account password"),
                role=role,
                email_verified_at=NOW,
                email_ct=service.envelope.encrypt("email", normalise_email(address), aad("users", "email_ct", uid)),
            )
        )
        seeded_ids.add(account.id)
    seeded_snapshot = dict(accounts.accounts)
    registered = set(seeded)

    for address, typed, password, role in calls:
        before = dict(accounts.accounts)
        names_before = dict(accounts.display_names)
        legal_before = len(accounts.legal)
        hashes, verifies = hasher.hashes, hasher.verifies
        jobs = len(mail.jobs)
        entries = sum(1 for r in audit.records if r.action == ACTION_REGISTER)

        outcome = await service.register(typed, password, role, LEGAL, IP)

        # Identical outcome for new and existing addresses (Req 5.5).
        assert outcome == REGISTER_ACCEPTED
        assert (outcome.status_code, outcome.code, outcome.message) == (
            REGISTER_ACCEPTED.status_code, REGISTER_ACCEPTED.code, REGISTER_ACCEPTED.message,
        )
        # Same work on both paths: one argon2 hash, one mail job, one audit entry (Req 5.5, 5.8).
        assert hasher.hashes == hashes + 1
        assert hasher.verifies == verifies
        assert len(mail.jobs) == jobs + 1
        assert mail.jobs[-1][0] == "registration"
        assert sum(1 for r in audit.records if r.action == ACTION_REGISTER) == entries + 1

        created = address not in registered
        registered.add(address)

        # At most one account per normalised address (Req 5.8).
        hmacs = [a.email_hmac for a in accounts.accounts.values()]
        assert len(hmacs) == len(set(hmacs)) == len(registered)
        assert set(hmacs) == {blind_index(a, INDEX_KEY) for a in registered}
        assert len(accounts.accounts) == len(before) + (1 if created else 0)
        assert len(accounts.legal) == legal_before + (2 if created else 0)

        # No account that existed before the call changed (password, role, data).
        for user_id, account in before.items():
            assert accounts.accounts[user_id] == account
            if user_id in names_before:
                assert accounts.display_names[user_id] == names_before[user_id]

        # Every sign-up account is a Learner whatever role value the client sent (Req 5.2).
        for user_id, account in accounts.accounts.items():
            if user_id not in seeded_ids:
                assert account.role == "student"

    # Pre-existing accounts keep their roles and data through the whole sequence.
    for user_id, account in seeded_snapshot.items():
        assert accounts.accounts[user_id] == account


def test_register_has_no_role_parameter():
    """The service offers no way to pass a role at sign-up (Req 5.2)."""
    params = inspect.signature(AuthService.register).parameters
    assert not any("role" in name for name in params)


# Feature: paid-access-security-and-assistant, Property 31: Sign-up non-disclosure and role assignment
@settings(max_examples=50, deadline=None)
@given(seeded=seeds, calls=sequences)
def test_signup_nondisclosure_and_role_assignment(seeded, calls):
    """Property 31: Sign-up non-disclosure and role assignment.

    **Validates: Requirements 5.2, 5.5, 5.8**
    """
    asyncio.run(_run(seeded, calls))
