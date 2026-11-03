"""Unit tests for the Admin_Console service (task 11.1; Req 12.4, 12.5, 13.1-13.5, 13.7, 20.8, 28.12)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from ddi_ai.access.model import Scope  # noqa: E402
from ddi_ai.accounts.jwt_keys import JwtKeyring  # noqa: E402
from ddi_ai.accounts.lockout import InMemoryLockout  # noqa: E402
from ddi_ai.accounts.mfa import Argon2Hasher, InMemoryMfaChallengeStore, InMemoryMfaStore, MfaService  # noqa: E402
from ddi_ai.accounts.service import (  # noqa: E402
    ACTION_DEACTIVATE,
    ACTION_ROLE_CHANGE,
    ACTION_SECURITY_EVENT,
    Account,
    AdminActionRejected,
    AuthService,
    InMemoryAccountStore,
    InMemoryMailQueue,
)
from ddi_ai.accounts.sessions import InMemorySessionStore, SessionManager  # noqa: E402
from ddi_ai.accounts.tokens import AuthTokens, InMemoryAuthTokenStore  # noqa: E402
from ddi_ai.admin import (  # noqa: E402
    ACTION_BILLING_REVIEW,
    ACTION_CAP_CHANGE,
    ACTION_CREDIT_ADJUST,
    ACTION_EMAIL_REVEAL,
    ACTION_ENTITLEMENT_GRANT,
    ACTION_ENTITLEMENT_REVOKE,
    ACTION_USER_SEARCH,
    AdminService,
    AdminValidationError,
    CapLimitsCache,
    InMemoryAdminStore,
    mask_address,
)
from ddi_ai.billing.caps import CapLimits, InMemoryAlertSink  # noqa: E402
from ddi_ai.billing.entitlements import InMemoryEntitlementStore  # noqa: E402
from ddi_ai.billing.ledger import InMemoryCreditLedger  # noqa: E402
from ddi_ai.billing.webhooks import InMemoryWebhookStore, ReviewItem, StoredEvent  # noqa: E402
from ddi_ai.security.audit import InMemoryAuditStore  # noqa: E402
from ddi_ai.security.crypto import Envelope, aad, blind_index  # noqa: E402

KEK = "k" * 32
INDEX_KEY = "i" * 32
JWT_SECRET = "s" * 48
IP = "203.0.113.7"
REASON = "support case 1234 resolved"
LEARNER_EMAIL = "learner@example.com"


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def ts(self) -> float:
        return self.now.timestamp()


@dataclass
class Env:
    admin: AdminService
    store: InMemoryAdminStore
    accounts: InMemoryAccountStore
    audit: InMemoryAuditStore
    entitlements: InMemoryEntitlementStore
    ledger: InMemoryCreditLedger
    webhooks: InMemoryWebhookStore
    caps: CapLimitsCache
    alerts: InMemoryAlertSink
    envelope: Envelope
    clock: Clock

    def actions(self, action: str) -> list:
        return [r for r in self.audit.records if r.action == action]

    def add(self, email: str, role: str | None) -> uuid.UUID:
        uid = uuid.uuid4()
        self.accounts.add(
            Account(
                id=uid,
                email_hmac=blind_index(email, INDEX_KEY),
                password_hash="unused",
                role=role,
                email_verified_at=self.clock(),
                email_ct=self.envelope.encrypt("email", email, aad("users", "email_ct", uid)),
            )
        )
        return uid


@pytest.fixture
def env() -> Env:
    clock = Clock()
    audit = InMemoryAuditStore(clock=clock)
    envelope = Envelope(KEK)
    for category in ("email", "profile", "mfa"):
        envelope.create_data_key(category)
    accounts = InMemoryAccountStore(audit=audit.append)
    sessions = SessionManager(InMemorySessionStore(), JwtKeyring.from_secret(JWT_SECRET, clock=clock), clock=clock)
    hasher = Argon2Hasher(time_cost=1, memory_cost=8, parallelism=1)

    async def on_security_event(user_id: uuid.UUID, kind: str) -> None:  # pragma: no cover - MFA unused here
        return None

    auth = AuthService(
        accounts,
        hasher=hasher,
        tokens=AuthTokens(InMemoryAuthTokenStore(), clock=clock),
        sessions=sessions,
        mfa=MfaService(
            InMemoryMfaStore(), envelope, on_security_event=on_security_event, hasher=hasher,
            challenges=InMemoryMfaChallengeStore(clock=clock.ts), clock=clock.ts,
        ),
        lockout=InMemoryLockout(threshold=3, clock=clock.ts),
        envelope=envelope,
        audit=audit.append,
        mail=InMemoryMailQueue(),
        index_key=INDEX_KEY,
        clock=clock,
    )
    entitlements = InMemoryEntitlementStore(clock=clock)
    ledger = InMemoryCreditLedger(clock=clock)
    webhooks = InMemoryWebhookStore(entitlements=entitlements, ledger=ledger, audit=audit, clock=clock)
    store = InMemoryAdminStore(
        accounts=accounts, entitlements=entitlements, ledger=ledger, audit=audit, webhooks=webhooks, clock=clock
    )
    caps = CapLimitsCache(CapLimits(gen_user=Decimal("10"), gen_platform=Decimal("500")))
    alerts = InMemoryAlertSink()
    service = AdminService(
        store, auth=auth, accounts=accounts, envelope=envelope, caps=caps,
        index_key=INDEX_KEY, alerts=alerts, clock=clock,
    )
    return Env(service, store, accounts, audit, entitlements, ledger, webhooks, caps, alerts, envelope, clock)


# ------------------------------------------------------------------ roles and deactivation


async def test_role_change_is_delegated_and_is_a_security_event(env: Env) -> None:
    admin = env.add("admin@example.com", "admin")
    learner = env.add(LEARNER_EMAIL, "student")

    result = await env.admin.change_role(admin, learner, "author", REASON, IP)

    assert result.status == "changed" and (await env.accounts.get(learner)).role == "lecturer"
    entry = env.actions(ACTION_ROLE_CHANGE)[-1]
    assert (entry.outcome, entry.actor_id, entry.target_id) == ("success", str(admin), str(learner))
    assert entry.details["previous_role"] == "student" and entry.details["new_role"] == "lecturer"
    assert [e.details["kind"] for e in env.actions(ACTION_SECURITY_EVENT)] == ["role_changed"]


async def test_self_deactivation_is_refused_and_another_admin_can_be_deactivated(env: Env) -> None:
    admin = env.add("admin@example.com", "admin")
    other = env.add("second@example.com", "admin")

    with pytest.raises(AdminActionRejected) as caught:
        await env.admin.deactivate(admin, admin, REASON, IP)
    assert caught.value.code == "self_deactivation"
    assert (await env.accounts.get(admin)).is_active

    await env.admin.deactivate(admin, other, REASON, IP)
    assert not (await env.accounts.get(other)).is_active
    assert [e.outcome for e in env.actions(ACTION_DEACTIVATE)] == ["failure", "success"]


# ------------------------------------------------------------------ Entitlements and Credits


async def test_grant_and_revoke_entitlement_are_audited_with_before_and_after(env: Env) -> None:
    admin = env.add("admin@example.com", "admin")
    learner = env.add(LEARNER_EMAIL, "student")
    end = env.clock() + timedelta(days=30)

    granted = await env.admin.grant_entitlement(
        admin, learner, Scope.program_builder(), reason=REASON, valid_until=end, ip=IP
    )

    assert granted.source == "admin_grant" and granted.valid_from == env.clock() and granted.valid_until == end
    assert {e.scope for e in env.entitlements.active_scopes(learner)} == {Scope.program_builder()}
    entry = env.actions(ACTION_ENTITLEMENT_GRANT)[-1]
    assert entry.details["before"] is None and entry.details["after"]["status"] == "active"
    assert entry.details["reason"] == REASON

    revoked = await env.admin.revoke_entitlement(admin, learner, granted.id, reason=REASON, ip=IP)

    assert revoked.status == "revoked" and env.entitlements.active_scopes(learner) == frozenset()
    entry = env.actions(ACTION_ENTITLEMENT_REVOKE)[-1]
    assert (entry.details["before"]["status"], entry.details["after"]["status"]) == ("active", "revoked")
    assert (await env.audit.verify()).ok


async def test_credit_adjustment_appends_a_ledger_entry_and_audits_the_balance(env: Env) -> None:
    admin = env.add("admin@example.com", "admin")
    learner = env.add(LEARNER_EMAIL, "student")

    await env.admin.adjust_credits(admin, learner, 500, reason=REASON, ip=IP)
    change = await env.admin.adjust_credits(admin, learner, -200, reason=REASON, ip=IP)

    assert change.balance_before == 500 and change.balance == 300
    assert [(e.kind, e.amount) for e in env.ledger.entries(learner)] == [("adjust", 500), ("adjust", -200)]
    details = env.actions(ACTION_CREDIT_ADJUST)[-1].details
    assert (details["amount"], details["balance_before"], details["balance"]) == (-200, 500, 300)


async def test_invalid_submissions_name_every_invalid_field_and_change_nothing(env: Env) -> None:
    admin = env.add("admin@example.com", "admin")
    learner = env.add(LEARNER_EMAIL, "student")

    with pytest.raises(AdminValidationError) as caught:
        await env.admin.adjust_credits(admin, uuid.uuid4(), 0, reason="too short", ip=IP)
    assert caught.value.fields == ("user_id", "amount", "reason")

    for amount in (1.5, True, 100_001, -100_001):
        with pytest.raises(AdminValidationError) as caught:
            await env.admin.adjust_credits(admin, learner, amount, reason=REASON, ip=IP)
        assert caught.value.fields == ("amount",)

    with pytest.raises(AdminValidationError) as caught:
        await env.admin.grant_entitlement(
            admin, learner, "everything", reason=None, valid_until=env.clock() - timedelta(seconds=1), ip=IP
        )
    assert caught.value.fields == ("scope", "valid_until", "reason")

    with pytest.raises(AdminValidationError) as caught:
        await env.admin.adjust_credits(admin, learner, 5, reason="ask admin@example.com first", ip=IP)
    assert caught.value.problems[0].code == "reason_contains_email"

    assert env.ledger.entries(learner) == [] and env.entitlements.entitlements(learner) == []
    failures = env.actions(ACTION_CREDIT_ADJUST)
    assert failures and all(e.outcome == "failure" for e in failures)
    assert failures[0].details["fields"] == [
        {"field": "user_id", "code": "not_found"},
        {"field": "amount", "code": "amount_invalid"},
        {"field": "reason", "code": "reason_invalid"},
    ]


async def test_non_admin_is_refused_and_the_attempt_is_audited(env: Env) -> None:
    learner = env.add(LEARNER_EMAIL, "student")

    with pytest.raises(AdminActionRejected) as caught:
        await env.admin.adjust_credits(learner, learner, 100, reason=REASON, ip=IP)

    assert caught.value.code == "forbidden" and caught.value.status == 403
    assert env.ledger.balance(learner) == 0
    entry = env.actions(ACTION_CREDIT_ADJUST)[-1]
    assert (entry.outcome, entry.actor_id, entry.details["reason"]) == ("failure", str(learner), "forbidden")


async def test_audit_failure_rolls_back_the_change_and_alerts_admins(env: Env) -> None:
    admin = env.add("admin@example.com", "admin")
    learner = env.add(LEARNER_EMAIL, "student")
    before = env.audit.head
    env.audit.unavailable = True

    with pytest.raises(AdminActionRejected) as caught:
        await env.admin.adjust_credits(admin, learner, 100, reason=REASON, ip=IP)
    assert caught.value.code == "not_recorded"
    with pytest.raises(AdminActionRejected):
        await env.admin.grant_entitlement(admin, learner, Scope.all_catalogue(), reason=REASON, ip=IP)
    with pytest.raises(AdminActionRejected):
        await env.admin.change_cap(admin, "gen_user", "20", reason=REASON, ip=IP)

    assert env.ledger.entries(learner) == [] and env.ledger.balance(learner) == 0
    assert env.entitlements.entitlements(learner) == []
    assert env.store.cap_changes == [] and env.caps().gen_user == Decimal("10")
    assert env.audit.head == before
    assert [kind for kind, _ in env.alerts.sent] == ["audit_write_failed"] * 3


# ------------------------------------------------------------------ users


async def test_email_search_is_exact_and_masked_and_reveal_is_audited(env: Env) -> None:
    admin = env.add("admin@example.com", "admin")
    learner = env.add(LEARNER_EMAIL, "student")

    found = await env.admin.search_users_by_email(admin, "  Learner@Example.COM ", IP)
    assert [(u.id, u.masked_email, u.role) for u in found] == [(learner, "l***@example.com", "student")]
    for partial in ("learner", "learner@example", "earner@example.com"):
        assert await env.admin.search_users_by_email(admin, partial, IP) == []

    assert await env.admin.reveal_email(admin, learner, IP) == LEARNER_EMAIL
    reveal = env.actions(ACTION_EMAIL_REVEAL)[-1]
    assert (reveal.outcome, reveal.actor_id, reveal.target_id) == ("success", str(admin), str(learner))
    assert [e.details["matched"] for e in env.actions(ACTION_USER_SEARCH)] == [True, False, False, False]
    assert all("@" not in str(r.details) for r in env.audit.records)


def test_mask_address_keeps_first_character_and_domain() -> None:
    assert mask_address("alice@example.com") == "a***@example.com"
    assert mask_address("not-an-address") == "***"
    assert mask_address(None) is None


# ------------------------------------------------------------------ billing review


async def test_billing_review_lists_unmatched_events(env: Env) -> None:
    admin = env.add("admin@example.com", "admin")
    env.webhooks.events["evt_1"] = StoredEvent("evt_1", "checkout.session.completed", env.clock(), b"")
    env.webhooks.reviews["evt_1"] = ReviewItem("evt_1", "purchase:unknown", env.clock())

    items = await env.admin.billing_review(admin, ip=IP)

    assert [(i.event_id, i.event_type, i.unmatched_ref) for i in items] == [
        ("evt_1", "checkout.session.completed", "purchase:unknown")
    ]
    assert env.actions(ACTION_BILLING_REVIEW)[-1].details == {"count": 1}


# ------------------------------------------------------------------ caps


async def test_cap_change_records_previous_and_new_value_and_applies(env: Env) -> None:
    admin = env.add("admin@example.com", "admin")

    first = await env.admin.change_cap(admin, "billing.monthly_caps_usd.per_user", "25.50", reason=REASON, ip=IP)
    second = await env.admin.change_cap(admin, "gen_user", 0, reason=REASON, ip=IP)

    assert (first.previous_usd, first.new_usd, first.cap_scope) == (Decimal("10"), Decimal("25.50"), "per_user")
    assert (second.previous_usd, second.new_usd) == (Decimal("25.50"), Decimal("0.00"))
    assert env.caps().gen_user == Decimal("0") and env.caps().gen_platform == Decimal("500")
    entry = env.actions(ACTION_CAP_CHANGE)[0]
    assert entry.details == {
        "cap_name": "billing.monthly_caps_usd.per_user",
        "cap_scope": "per_user",
        "previous_usd": "10",
        "new_usd": "25.50",
        "reason": REASON,
    }
    assert entry.actor_id == str(admin)

    fresh = CapLimitsCache(CapLimits(gen_user=Decimal("10")))
    assert (await fresh.refresh(env.store)).gen_user == Decimal("0")

    with pytest.raises(AdminValidationError) as caught:
        await env.admin.change_cap(admin, "no_such_cap", "1.234", reason="short", ip=IP)
    assert caught.value.fields == ("cap", "value", "reason")
    for value in ("-1", "100000.01", "abc"):
        with pytest.raises(AdminValidationError):
            await env.admin.change_cap(admin, "gen_user", value, reason=REASON, ip=IP)
    assert len(env.store.cap_changes) == 2
