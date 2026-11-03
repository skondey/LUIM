"""Account deletion step runner (task 13.4; Req 21.2-21.5, 21.8).

Real collaborators: the Auth_Service with its in-memory stores, SessionManager,
the hash-chained InMemoryAuditStore, FakeStripe, the AlertDispatcher over
InMemoryAlertStore, FakeMailer and a LocalFileStorage under ``tmp_path``. The
voice provider is a small stand-in that can be told to fail. An injected clock
drives retries and alerts.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from ddi_ai.accounts.jwt_keys import JwtKeyring  # noqa: E402
from ddi_ai.accounts.lockout import InMemoryLockout  # noqa: E402
from ddi_ai.accounts.mailer import FakeMailer  # noqa: E402
from ddi_ai.accounts.mfa import Argon2Hasher, InMemoryMfaChallengeStore, InMemoryMfaStore, MfaService  # noqa: E402
from ddi_ai.accounts.service import (  # noqa: E402
    ACTION_SECURITY_EVENT,
    ACTION_SIGN_IN,
    Account,
    AuthService,
    InMemoryAccountStore,
    InMemoryMailQueue,
    SignInFailed,
)
from ddi_ai.accounts.sessions import InMemorySessionStore, SessionManager  # noqa: E402
from ddi_ai.accounts.tokens import AuthTokens, InMemoryAuthTokenStore  # noqa: E402
from ddi_ai.billing.stripe_client import FakeStripe  # noqa: E402
from ddi_ai.privacy.deletion import (  # noqa: E402
    ACTION_DELETION_COMPLETED,
    ACTION_DELETION_REQUESTED,
    ACTION_DELETION_STEP,
    ALERT_KIND_STEP_FAILED,
    CONFIRM_EMAIL_MAX_ATTEMPTS,
    DELETION_STEPS,
    RETRY_MAX,
    SECURITY_EVENT_ACCOUNT_DELETION,
    DeletionRejected,
    DeletionService,
    FinancialRecord,
    InMemoryAccountData,
    InMemoryDeletionStore,
    MediaRefs,
    ProviderVoice,
    StepState,
    retry_delay,
)
from ddi_ai.security.alerts import AlertDispatcher, InMemoryAlertStore  # noqa: E402
from ddi_ai.security.audit import InMemoryAuditStore  # noqa: E402
from ddi_ai.security.crypto import Envelope, aad, blind_index  # noqa: E402
from ddi_ai.storage.files import LocalFileStorage  # noqa: E402
from ddi_ai.voice_engine.encryption import VoiceVault  # noqa: E402

KEK = "k" * 32
INDEX_KEY = "i" * 32
JWT_SECRET = "s" * 48
EMAIL = "leaver@example.com"
PASSWORD = "correct horse battery"
IP = "203.0.113.7"
T0 = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
SUB_ID = "sub_fake_123"
VOICE_ID = "voice_abc"


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def ts(self) -> float:
        return self.now.timestamp()


class StubVoiceProvider:
    """Voice provider stand-in: ``failures`` calls fail, then deletions succeed."""

    def __init__(self) -> None:
        self.failures = 0
        self.calls: list[str] = []
        self.deleted: set[str] = set()

    async def delete_voice(self, voice_id: str) -> None:
        self.calls.append(voice_id)
        if self.failures > 0:
            self.failures -= 1
            raise ConnectionError("voice provider unavailable")
        self.deleted.add(voice_id)


@dataclass
class World:
    service: DeletionService
    auth: AuthService
    accounts: InMemoryAccountStore
    audit: InMemoryAuditStore
    sessions: SessionManager
    session_store: InMemorySessionStore
    store: InMemoryDeletionStore
    data: InMemoryAccountData
    stripe: FakeStripe
    voice: StubVoiceProvider
    mailer: FakeMailer
    alert_store: InMemoryAlertStore
    storage: LocalFileStorage
    clock: Clock
    user_id: uuid.UUID
    purchase_id: uuid.UUID
    voice_profile_id: uuid.UUID

    def actions(self, action: str) -> list:
        return [r for r in self.audit.records if r.action == action]

    def step_entries(self, step: str | None = None) -> list:
        return [r for r in self.actions(ACTION_DELETION_STEP) if step is None or r.details["step"] == step]

    def alerts(self) -> list:
        return sorted(
            (a for a in self.alert_store.alerts.values() if a.kind == ALERT_KIND_STEP_FAILED),
            key=lambda a: a.created_at,
        )

    async def step(self, request_id: uuid.UUID, name: str) -> StepState:
        return next(s for s in await self.store.list_steps(request_id) if s.step == name)


@pytest.fixture
def world(tmp_path: Path) -> World:
    clock = Clock()
    audit = InMemoryAuditStore(clock=clock)
    envelope = Envelope(KEK)
    for category in ("email", "profile", "mfa"):
        envelope.create_data_key(category)
    hasher = Argon2Hasher(time_cost=1, memory_cost=8, parallelism=1)
    accounts = InMemoryAccountStore(audit=audit.append)
    session_store = InMemorySessionStore()
    sessions = SessionManager(session_store, JwtKeyring.from_secret(JWT_SECRET, clock=clock), clock=clock)

    async def no_mfa_event(user_id: uuid.UUID, kind: str) -> None:
        return None

    mfa = MfaService(
        InMemoryMfaStore(), envelope, on_security_event=no_mfa_event, hasher=hasher,
        challenges=InMemoryMfaChallengeStore(clock=clock.ts), clock=clock.ts,
    )
    auth = AuthService(
        accounts,
        hasher=hasher,
        tokens=AuthTokens(InMemoryAuthTokenStore(), clock=clock),
        sessions=sessions,
        mfa=mfa,
        lockout=InMemoryLockout(threshold=5, clock=clock.ts),
        envelope=envelope,
        audit=audit.append,
        mail=InMemoryMailQueue(),
        index_key=INDEX_KEY,
        clock=clock,
    )

    uid = uuid.uuid4()
    accounts.add(
        Account(
            id=uid, email_hmac=blind_index(EMAIL, INDEX_KEY), password_hash=hasher.hash(PASSWORD), role="student",
            email_verified_at=T0, email_ct=envelope.encrypt("email", EMAIL, aad("users", "email_ct", uid)),
        )
    )

    storage = LocalFileStorage(tmp_path / "storage")
    profile_id = uuid.uuid4()
    storage.save(f"voice/profiles/{profile_id}/enrollment/01-p00.wav.enc", b"ciphertext")
    storage.save(f"voice/profiles/{profile_id}/enrollment/02-legacy.wav", b"plaintext")
    storage.save("courses/my-custom-course/videos/s01e01.mp4", b"video")
    storage.save("private/exports/old-export.zip.enc", b"archive")
    storage.save("courses/catalogue-course/videos/s01e01.mp4", b"someone else's course")

    purchase_id = uuid.uuid4()
    data = InMemoryAccountData(accounts=accounts, envelope=envelope)
    data.subscriptions[uid] = {str(purchase_id): SUB_ID}
    data.voices[uid] = [ProviderVoice(profile_id, "elevenlabs", VOICE_ID)]
    data.media_refs[uid] = MediaRefs(
        voice_prefixes=(f"voice/profiles/{profile_id}",),
        file_prefixes=("courses/my-custom-course",),
        file_keys=("private/exports/old-export.zip.enc",),
    )
    data.rows[uid] = {"assistant_conversations": 2, "auth_sessions": 2, "entitlements": 1}
    data.purchases[uid] = [
        FinancialRecord(purchase_id, "pro-monthly", "subscription", Decimal("9.99"), "EUR", "paid", T0, T0)
    ]

    store = InMemoryDeletionStore(accounts=accounts, audit=audit.append)
    stripe = FakeStripe()
    voice = StubVoiceProvider()
    mailer = FakeMailer()
    alert_store = InMemoryAlertStore(audit_log=audit)
    service = DeletionService(
        store,
        data,
        security_event=auth.security_event,
        gateway=stripe,
        voice_providers={"elevenlabs": voice},
        storage=storage,
        vault=VoiceVault(storage, None),
        mailer=mailer,
        alerts=AlertDispatcher(alert_store, clock=clock),
        app_name="DDI-Ai",
        clock=clock,
    )
    return World(
        service, auth, accounts, audit, sessions, session_store, store, data, stripe, voice, mailer,
        alert_store, storage, clock, uid, purchase_id, profile_id,
    )


def test_step_names_match_the_table_check() -> None:
    from ddi_ai.db.tables import DELETION_STEPS as TABLE_STEPS

    assert DELETION_STEPS == TABLE_STEPS


async def test_request_marks_pending_and_revokes_all_sessions(world: World) -> None:
    pairs = [await world.sessions.create(world.user_id, kind="full") for _ in range(2)]

    request = await world.service.request_deletion(world.user_id, ip=IP)

    assert (await world.accounts.get(world.user_id)).deletion_state == "pending"
    assert all(world.session_store.sessions[p.session.id].revoked_at is not None for p in pairs)
    (event,) = world.actions(ACTION_SECURITY_EVENT)
    assert event.target_id == str(world.user_id) and event.details["kind"] == SECURITY_EVENT_ACCOUNT_DELETION
    (requested,) = world.actions(ACTION_DELETION_REQUESTED)
    assert requested.target_id == str(world.user_id) and requested.details["request_id"] == str(request.id)
    steps = await world.store.list_steps(request.id)
    assert [s.step for s in steps] == list(DELETION_STEPS)
    assert {s.status for s in steps} == {"pending"}

    # A repeated request returns the open one; nothing new is created.
    again = await world.service.request_deletion(world.user_id)
    assert again.id == request.id
    assert len(world.actions(ACTION_DELETION_REQUESTED)) == 1 and len(world.store.requests) == 1

    # While pending, sign-in is refused (Req 21.8).
    with pytest.raises(SignInFailed):
        await world.auth.sign_in(EMAIL, PASSWORD, IP)


async def test_steps_run_in_order_and_rerun_is_idempotent(world: World) -> None:
    request = await world.service.request_deletion(world.user_id)

    result = await world.service.run(request.id)

    assert result.completed and result.attempted == DELETION_STEPS
    assert [(e.details["step"], e.outcome) for e in world.step_entries()] == [(s, "success") for s in DELETION_STEPS]
    assert world.stripe.cancelled == {SUB_ID: False}  # cancelled now, not at period end
    assert world.voice.deleted == {VOICE_ID}
    assert world.storage.list("voice/profiles") == []
    assert world.storage.list("courses/my-custom-course") == []
    assert not world.storage.exists("private/exports/old-export.zip.enc")
    assert world.storage.exists("courses/catalogue-course/videos/s01e01.mp4")
    assert world.data.rows == {}
    assert world.step_entries("delete_rows")[0].details["rows"] == {
        "assistant_conversations": 2, "auth_sessions": 2, "entitlements": 1,
    }
    assert [m.subject for m in world.mailer.to(EMAIL)] == ["Your DDI-Ai account has been deleted"]
    account = await world.accounts.get(world.user_id)
    assert account.deletion_state == "completed" and account.email_ct is None
    assert len(world.actions(ACTION_DELETION_COMPLETED)) == 1
    assert world.store.requests[request.id].status == "completed"

    # Rerunning the request, or any data step on its own, changes nothing and calls no provider.
    stripe_calls, voice_calls, audited = len(world.stripe.calls), list(world.voice.calls), len(world.audit.records)
    again = await world.service.run(request.id)
    assert again.completed and again.attempted == ()
    assert len(world.audit.records) == audited
    assert await world.service.run_due() == []
    for step in DELETION_STEPS:
        if step != "confirm_email":
            await world.service.execute(step, request)
    assert len(world.stripe.calls) == stripe_calls and world.voice.calls == voice_calls
    assert len(world.data.pseudonymous) == 1
    assert len(world.mailer.outbox) == 1


async def test_provider_failure_is_retried_with_backoff_and_alerted_daily(world: World) -> None:
    world.voice.failures = 10**6
    request = await world.service.request_deletion(world.user_id)

    first = await world.service.run(request.id)
    assert not first.completed and first.blocked_on == "delete_voice_provider"
    assert first.attempted == ("cancel_subscriptions", "delete_voice_provider")
    state = await world.step(request.id, "delete_voice_provider")
    assert state.status == "failed" and state.attempts == 1 and state.next_attempt_at == T0 + retry_delay(1)

    # Hourly beat for four days.
    delays: list[timedelta] = [state.next_attempt_at - T0]
    attempts_seen = 1
    for hour in range(1, 97):
        world.clock.now = T0 + timedelta(hours=hour)
        await world.service.run_due()
        state = await world.step(request.id, "delete_voice_provider")
        if state.attempts > attempts_seen:
            attempts_seen = state.attempts
            delays.append(state.next_attempt_at - world.clock.now)

    # Backoff doubles from 15 minutes and is capped at 24 hours: retried at least daily.
    assert delays == [retry_delay(n) for n in range(1, attempts_seen + 1)]
    assert max(delays) == RETRY_MAX
    failures = world.step_entries("delete_voice_provider")
    assert [e.details["attempt"] for e in failures] == list(range(1, attempts_seen + 1))
    assert {e.outcome for e in failures} == {"failure"}

    # An alert after the first failure, then one per day while the step stays incomplete.
    alerts = world.alerts()
    assert [a.created_at for a in alerts] == [T0 + timedelta(hours=h) for h in (0, 24, 48, 72, 96)]
    assert {a.payload["step"] for a in alerts} == {"delete_voice_provider"}

    # Later steps waited and the account stayed pending.
    assert (await world.step(request.id, "delete_media")).status == "pending"
    assert world.storage.exists("courses/my-custom-course/videos/s01e01.mp4")
    assert (await world.accounts.get(world.user_id)).deletion_state == "pending"

    # The provider recovers: the next retry finishes the deletion.
    world.voice.failures = 0
    world.clock.now = state.next_attempt_at
    done = await world.service.run(request.id)
    assert done.completed and world.voice.deleted == {VOICE_ID}
    assert (await world.accounts.get(world.user_id)).deletion_state == "completed"


async def test_financial_records_are_pseudonymised_not_deleted(world: World) -> None:
    request = await world.service.request_deletion(world.user_id)
    assert (await world.service.run(request.id)).completed

    assert world.data.purchases == {}
    (record,) = world.data.pseudonymous
    assert (record.plan_id, record.plan_type, record.amount, record.currency, record.status) == (
        "pro-monthly", "subscription", Decimal("9.99"), "EUR", "paid",
    )
    assert record.occurred_at == T0 and record.status_changed_at == T0
    assert {f.name for f in fields(record)}.isdisjoint({"user_id", "purchase_id", "customer_id", "email"})
    assert record.pseudonym_id not in (world.user_id, world.purchase_id) and record.id != world.purchase_id
    # The pseudonym is not linked to the user anywhere in the Audit_Log.
    audit_text = json.dumps([dict(r.details) for r in world.audit.records], default=str)
    assert str(record.pseudonym_id) not in audit_text
    assert world.step_entries("pseudonymise_financial")[0].details["moved"] == 1


async def test_confirmation_email_is_tried_three_times_then_the_address_is_erased(world: World) -> None:
    world.mailer.fail = True
    request = await world.service.request_deletion(world.user_id)

    first = await world.service.run(request.id)
    assert first.blocked_on == "confirm_email"
    assert (await world.accounts.get(world.user_id)).email_ct is not None  # kept for the retries
    times = [world.clock.now]
    result = first
    while not result.completed:
        state = await world.step(request.id, "confirm_email")
        assert state.next_attempt_at is not None
        world.clock.now = state.next_attempt_at
        times.append(world.clock.now)
        result = await world.service.run(request.id)

    entries = world.step_entries("confirm_email")
    assert [(e.details["attempt"], e.outcome, e.details["final"]) for e in entries] == [
        (1, "failure", False), (2, "failure", False), (3, "failure", True),
    ]
    assert len(times) == CONFIRM_EMAIL_MAX_ATTEMPTS and times[-1] - times[0] <= timedelta(hours=24)
    assert world.step_entries("erase_email")[0].outcome == "success"
    account = await world.accounts.get(world.user_id)
    assert account.email_ct is None and account.email_hmac == ""
    assert account.deletion_state == "completed"
    assert world.mailer.outbox == [] and world.alerts() == []


async def test_deleted_account_cannot_sign_in(world: World) -> None:
    request = await world.service.request_deletion(world.user_id)
    assert (await world.service.run(request.id)).completed

    with pytest.raises(SignInFailed):
        await world.auth.sign_in(EMAIL, PASSWORD, IP)
    assert world.actions(ACTION_SIGN_IN)[-1].outcome == "failure"
    with pytest.raises(DeletionRejected):
        await world.service.request_deletion(world.user_id)
