"""Unit tests for ddi_ai.billing.webhooks (Req 9.1-9.5, 9.7, 9.10, 28.4)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ddi_ai.access.model import Scope
from ddi_ai.billing.checkout import InMemoryPurchaseStore, PurchaseRecord
from ddi_ai.billing.entitlements import InMemoryEntitlementStore
from ddi_ai.billing.ledger import InMemoryCreditLedger
from ddi_ai.billing.plans import Plan, load_plans
from ddi_ai.billing.webhooks import (
    ACTION_NO_CHANGE,
    ACTION_PAYMENT,
    ACTION_REJECTED,
    ACTION_REVERSED,
    ACTION_UNMATCHED,
    Ack,
    InMemoryWebhookStore,
    ProcessResult,
    SignatureError,
    WebhookService,
    signature_header,
    verify_signature,
)
from ddi_ai.security.audit import AuditRecord, InMemoryAuditStore
from ddi_ai.security.crypto import Envelope

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SECRET = "whsec_test_" + "s" * 32
KEK = "k" * 40
INDEX_KEY = "i" * 40

RAW_PLANS: list[dict[str, Any]] = [
    {"id": "docker-course", "type": "course", "name": "Docker", "price": "49.00", "currency": "USD",
     "course_slug": "docker"},
    {"id": "monthly", "type": "subscription", "name": "Monthly", "price": "19.99", "currency": "EUR",
     "period_months": 1, "credits": 100},
    {"id": "credits-500", "type": "credit_pack", "name": "500 Credits", "price": 500, "currency": "JPY",
     "credits": 500},
]


def plans() -> dict[str, Plan]:
    valid, rejected = load_plans(RAW_PLANS)
    assert not rejected
    return {p.id: p for p in valid}


def make_envelope() -> Envelope:
    envelope = Envelope(KEK)
    envelope.create_data_key("billing")
    envelope.create_data_key("payment")
    return envelope


class Env:
    def __init__(self) -> None:
        self.now = T0
        clock = lambda: self.now  # noqa: E731
        self.plans = plans()
        self.purchases = InMemoryPurchaseStore()
        self.entitlements = InMemoryEntitlementStore(clock=clock)
        self.ledger = InMemoryCreditLedger(clock=clock)
        self.audit = InMemoryAuditStore(clock=clock)
        self.store = InMemoryWebhookStore(
            purchases=self.purchases, entitlements=self.entitlements, ledger=self.ledger, audit=self.audit,
            clock=clock,
        )
        self.queued: list[str] = []
        self.service = WebhookService(
            store=self.store,
            envelope=make_envelope(),
            webhook_secret=SECRET,
            plans=self.plans.values(),
            index_key=INDEX_KEY,
            enqueue=self.queued.append,
            clock=clock,
        )

    async def purchase(self, plan_id: str) -> PurchaseRecord:
        return await self.purchases.create_pending(uuid.uuid4(), self.plans[plan_id])

    async def deliver(self, event: dict[str, Any], *, ts: int | None = None, secret: str = SECRET) -> Ack:
        raw = json.dumps(event).encode()
        stamp = int(self.now.timestamp()) if ts is None else ts
        return await self.service.receive(raw, signature_header(secret, raw, stamp))

    async def handle(self, event: dict[str, Any]) -> ProcessResult:
        ack = await self.deliver(event)
        assert ack.status_code == 200, ack
        return await self.service.process(event["id"])

    def actions(self, action: str) -> list[AuditRecord]:
        return [r for r in self.audit.records if r.action == action]


@pytest.fixture
def env() -> Env:
    return Env()


def event(type_: str, obj: dict[str, Any], *, created: datetime = T0) -> dict[str, Any]:
    return {
        "id": f"evt_{uuid.uuid4().hex}",
        "object": "event",
        "type": type_,
        "created": int(created.timestamp()),
        "data": {"object": obj},
    }


def meta(p: PurchaseRecord) -> dict[str, str]:
    return {"purchase_id": str(p.id), "plan_id": p.plan_id, "user_id": str(p.user_id)}


def checkout(p: PurchaseRecord, *, subscription: str | None = None) -> dict[str, Any]:
    return {
        "id": "cs_test_1",
        "object": "checkout.session",
        "client_reference_id": str(p.id),
        "metadata": meta(p),
        "payment_status": "paid",
        "customer": "cus_test_123",
        "subscription": subscription,
    }


def charge(p: PurchaseRecord, *, amount: int = 4900, refunded: int = 4900) -> dict[str, Any]:
    return {
        "id": "ch_test_1",
        "object": "charge",
        "amount": amount,
        "amount_refunded": refunded,
        "refunded": refunded >= amount,
        "metadata": meta(p),
    }


def ts(value: datetime) -> int:
    return int(value.timestamp())


# --- receipt -------------------------------------------------------------------------


async def test_bad_signature_is_rejected_with_400_and_audited(env: Env) -> None:
    p = await env.purchase("docker-course")
    evt = event("checkout.session.completed", checkout(p))

    ack = await env.deliver(evt, secret="whsec_wrong_" + "x" * 32)
    missing = await env.service.receive(json.dumps(evt).encode(), None)

    assert (ack.status_code, ack.body()) == (400, {"error": "invalid_signature"})
    assert missing.status_code == 400
    assert env.store.events == {} and env.queued == []
    rejected = env.actions(ACTION_REJECTED)
    assert [r.details["reason"] for r in rejected] == ["signature_mismatch", "missing_signature"]
    assert rejected[0].details["event_id"] == evt["id"]
    assert rejected[0].outcome == "failure" and rejected[0].ts == T0
    assert env.entitlements.entitlements(p.user_id) == []


async def test_timestamp_outside_tolerance_is_rejected(env: Env) -> None:
    p = await env.purchase("docker-course")
    stale = event("checkout.session.completed", checkout(p))
    fresh = event("checkout.session.completed", checkout(p))

    ack = await env.deliver(stale, ts=ts(T0) - 301)
    ok = await env.deliver(fresh, ts=ts(T0) - 299)

    assert ack.status_code == 400
    assert env.actions(ACTION_REJECTED)[-1].details["reason"] == "timestamp_outside_tolerance"
    assert stale["id"] not in env.store.events
    assert ok.status_code == 200 and fresh["id"] in env.store.events


def test_verify_signature_accepts_any_matching_v1() -> None:
    raw = b'{"id":"evt_1"}'
    good = signature_header(SECRET, raw, ts(T0)).split(",")[1]
    header = f"t={ts(T0)},v1={'0' * 64},{good}"
    assert verify_signature(raw, header, SECRET, tolerance_s=300, now=T0.timestamp()) == ts(T0)
    with pytest.raises(SignatureError) as err:
        verify_signature(raw + b" ", header, SECRET, tolerance_s=300, now=T0.timestamp())
    assert err.value.reason == "signature_mismatch"


async def test_storage_failure_returns_500(env: Env) -> None:
    p = await env.purchase("docker-course")
    env.store.unavailable = True

    ack = await env.deliver(event("checkout.session.completed", checkout(p)))

    assert (ack.status_code, ack.body()) == (500, {"error": "storage_unavailable"})
    assert env.queued == []


async def test_payload_is_stored_encrypted_and_enqueued(env: Env) -> None:
    p = await env.purchase("docker-course")
    evt = event("checkout.session.completed", checkout(p))

    ack = await env.deliver(evt)

    assert (ack.status_code, ack.body(), ack.duplicate) == (200, {"received": True}, False)
    assert env.queued == [evt["id"]]
    stored = env.store.events[evt["id"]]
    assert stored.processed_at is None and stored.created == T0
    assert b"cus_test_123" not in stored.payload_ct and str(p.id).encode() not in stored.payload_ct


# --- processing ----------------------------------------------------------------------------


async def test_duplicate_delivery_is_processed_once(env: Env) -> None:
    p = await env.purchase("credits-500")
    evt = event("checkout.session.completed", checkout(p))

    first, second = await env.deliver(evt), await env.deliver(evt)
    results = [await env.service.process(evt["id"]), await env.service.process(evt["id"])]

    assert first.status_code == second.status_code == 200 and second.duplicate
    assert [r.outcome for r in results] == ["applied", "already_processed"]
    assert env.ledger.balance(p.user_id) == 500
    assert [e.kind for e in env.ledger.entries(p.user_id)] == ["grant"]
    assert len(env.actions(ACTION_PAYMENT)) == 1


async def test_checkout_completed_grants_course_entitlement_and_marks_paid(env: Env) -> None:
    p = await env.purchase("docker-course")
    evt = event("checkout.session.completed", checkout(p))

    result = await env.handle(evt)

    assert (result.outcome, result.user_id) == ("applied", str(p.user_id))
    assert (await env.purchases.get(p.id)).status == "paid"
    scopes = {e.scope for e in env.entitlements.active_scopes(p.user_id)}
    assert scopes == {Scope.course("docker")}
    assert env.store.purchase_details[p.id].customer_ct is not None
    assert env.store.events[evt["id"]].processed_at == T0
    [entry] = env.actions(ACTION_PAYMENT)
    assert entry.target_id == str(p.user_id) and entry.details["event_id"] == evt["id"]


async def test_checkout_completed_credit_pack_grants_credits(env: Env) -> None:
    p = await env.purchase("credits-500")

    await env.handle(event("checkout.session.completed", checkout(p)))

    assert env.ledger.balance(p.user_id) == 500
    assert env.store.purchase_details[p.id].credits_granted == 500
    assert {e.scope for e in env.entitlements.active_scopes(p.user_id)} == {Scope.program_builder()}
    assert env.actions(ACTION_PAYMENT)[0].details["credits_granted"] == 500


async def test_subscription_out_of_order_event_is_ignored(env: Env) -> None:
    p = await env.purchase("monthly")
    period1, period2 = T0 + timedelta(days=30), T0 + timedelta(days=60)

    def sub(status: str, end: datetime) -> dict[str, Any]:
        return {"id": "sub_test_1", "object": "subscription", "status": status,
                "current_period_end": ts(end), "cancel_at_period_end": False, "metadata": meta(p)}

    invoice = {"id": "in_test_1", "object": "invoice", "subscription": "sub_test_1",
               "subscription_details": {"metadata": meta(p)},
               "lines": {"data": [{"period": {"start": ts(T0), "end": ts(period1)}}]}}

    await env.handle(event("checkout.session.completed", checkout(p, subscription="sub_test_1")))
    await env.handle(event("invoice.paid", invoice, created=T0 + timedelta(seconds=1)))
    assert env.ledger.balance(p.user_id) == 100
    newer = await env.handle(event("customer.subscription.updated", sub("active", period2),
                                   created=T0 + timedelta(seconds=20)))
    older = await env.handle(event("customer.subscription.updated", sub("canceled", period1),
                                   created=T0 + timedelta(seconds=10)))

    assert (newer.outcome, older.outcome) == ("applied", "no_change")
    records = env.entitlements.entitlements(p.user_id)
    assert {r.scope for r in records} == {Scope.all_catalogue(), Scope.program_builder()}
    assert all(r.status == "active" and r.valid_until == period2 for r in records)
    [state] = env.store.subscriptions.values()
    assert (state.id, state.status, state.current_period_end) == (p.id, "active", period2)
    assert env.actions(ACTION_NO_CHANGE)[-1].details["reason"] == "stale_subscription_event"


async def test_full_refund_revokes_and_reverses_undebited_credits(env: Env) -> None:
    p = await env.purchase("credits-500")
    await env.handle(event("checkout.session.completed", checkout(p)))
    reservation = env.ledger.reserve(p.user_id, 200)
    env.ledger.settle(p.user_id, reservation.entry.id, 200)  # 200 of the 500 already spent

    result = await env.handle(event("charge.refunded", charge(p, amount=500, refunded=500)))

    assert result.outcome == "applied"
    assert (await env.purchases.get(p.id)).status == "refunded"
    assert [r.status for r in env.entitlements.entitlements(p.user_id)] == ["revoked"]
    assert env.ledger.entries(p.user_id)[-1].kind == "reversal"
    assert env.ledger.balance(p.user_id) == 0
    [entry] = env.actions(ACTION_REVERSED)
    assert entry.details["credits_reversed"] == 300 and len(entry.details["revoked_entitlements"]) == 1


async def test_partial_refund_is_ignored(env: Env) -> None:
    p = await env.purchase("docker-course")
    await env.handle(event("checkout.session.completed", checkout(p)))

    result = await env.handle(event("charge.refunded", charge(p, amount=4900, refunded=1000)))

    assert result.outcome == "no_change"
    assert (await env.purchases.get(p.id)).status == "paid"
    assert {e.scope for e in env.entitlements.active_scopes(p.user_id)} == {Scope.course("docker")}
    assert env.actions(ACTION_NO_CHANGE)[-1].details["reason"] == "partial_refund"


async def test_dispute_revokes_purchase(env: Env) -> None:
    p = await env.purchase("docker-course")
    await env.handle(event("checkout.session.completed", checkout(p)))
    dispute = {"id": "dp_test_1", "object": "dispute", "metadata": {},
               "charge": {"id": "ch_test_1", "metadata": meta(p)}}

    result = await env.handle(event("charge.dispute.created", dispute))

    assert result.outcome == "applied"
    assert (await env.purchases.get(p.id)).status == "disputed"
    assert env.entitlements.active_scopes(p.user_id) == frozenset()
    assert env.actions(ACTION_REVERSED)[0].details["reversal"] == "disputed"


async def test_unmatched_event_goes_to_billing_review(env: Env) -> None:
    p = await env.purchase("docker-course")
    unknown = uuid.uuid4()
    obj = checkout(p) | {"client_reference_id": str(unknown),
                         "metadata": {"purchase_id": str(unknown), "plan_id": p.plan_id}}
    evt = event("checkout.session.completed", obj)

    result = await env.handle(evt)

    assert result.outcome == "unmatched"
    assert env.store.reviews[evt["id"]].unmatched_ref == f"purchase:{unknown}"
    assert env.store.events[evt["id"]].processed_at == T0
    assert env.entitlements.entitlements(p.user_id) == [] and env.ledger.balance(p.user_id) == 0
    assert (await env.purchases.get(p.id)).status == "pending"
    [entry] = env.actions(ACTION_UNMATCHED)
    assert entry.details["unmatched_ref"] == f"purchase:{unknown}"
