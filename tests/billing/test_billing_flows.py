"""Billing flows end to end with FakeStripe and recorded webhook events (paid-access task 9.15).

Each test drives the real billing routes (``/api/billing/*``) over the auth stack
in ``tests/api/auth_stack.py``: users sign in, start a hosted checkout
(:class:`FakeStripe`), the "provider" posts a signed event from
``tests/billing/fixtures/`` to the webhook route, and the queued event is
processed by the real :class:`WebhookService` over :class:`InMemoryWebhookStore`
(shared purchase, Entitlement, Credit_Ledger and audit stores). The return page
is the purchase status route.

The fixtures are shaped like real Stripe events with fake ids. String values
``"{{name}}"`` are placeholders filled per test (purchase / user / plan ids,
amounts, timestamps), keeping their JSON type.

Requirements: 8.6, 8.7, 8.9, 8.10, 9.5, 9.6, 9.8, 9.10.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.access.model import Scope  # noqa: E402
from ddi_ai.api.routers import billing as billing_routes  # noqa: E402
from ddi_ai.api.routers import programs as programs_routes  # noqa: E402
from ddi_ai.billing.caps import CapLimits, CapService, InMemoryCostUsageStore  # noqa: E402
from ddi_ai.billing.checkout import (  # noqa: E402
    CheckoutService,
    InMemoryCatalogue,
    InMemoryPurchaseStore,
    InMemorySubscriptions,
    PurchaseRecord,
)
from ddi_ai.billing.entitlements import InMemoryEntitlementStore  # noqa: E402
from ddi_ai.billing.ledger import InMemoryCreditLedger, InsufficientCredits  # noqa: E402
from ddi_ai.billing.metering import BillingMeter, InMemoryRunBillingStore  # noqa: E402
from ddi_ai.billing.plans import Plan, load_plans  # noqa: E402
from ddi_ai.billing.program_runs import InMemoryEstimateStore, ProgramRunService  # noqa: E402
from ddi_ai.billing.stripe_client import FakeStripe  # noqa: E402
from ddi_ai.billing.webhooks import (  # noqa: E402
    ACTION_NO_CHANGE,
    ACTION_PAYMENT,
    ACTION_REJECTED,
    ACTION_REVERSED,
    ACTION_UNMATCHED,
    PROVIDER_ID_KEY_CATEGORY,
    InMemoryWebhookStore,
    ProcessResult,
    WebhookService,
    signature_header,
)
from ddi_ai.security.audit import AuditRecord, InMemoryAuditStore  # noqa: E402
from ddi_ai.security.crypto import Envelope, aad  # noqa: E402
from tests.api.auth_stack import KEK, PASSWORD, AuthStack, build_auth_app, build_auth_stack  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
BASE_URL = "https://testserver"
RETURN_BASE = "https://learn.example.test"
WEBHOOK_SECRET = "whsec_" + "f" * 32
ALICE = "alice@example.com"
BOB = "bob@example.com"
FIXTURE_CUSTOMER = "cus_fake_N8sQ2xLmBuyer"  # data.object.customer in the checkout fixtures

PLAN_ENTRIES: list[dict[str, Any]] = [
    {"id": "course-docker", "type": "course", "name": "Docker in depth", "price": "49.00", "currency": "USD",
     "course_slug": "docker"},
    {"id": "credits-500", "type": "credit_pack", "name": "500 credits", "price": "25.00", "currency": "EUR",
     "credits": 500},
]

_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


# ------------------------------------------------------------------ recorded events


def load_event(name: str, *, event_id: str | None = None, **values: Any) -> dict[str, Any]:
    """``fixtures/<name>.json`` with its ``{{placeholders}}`` filled (a missing value is a KeyError)."""

    def fill(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: fill(v) for k, v in node.items()}
        if isinstance(node, list):
            return [fill(v) for v in node]
        if isinstance(node, str):
            whole = _PLACEHOLDER.fullmatch(node)
            if whole:
                return values[whole.group(1)]  # keeps the value's JSON type (ints stay ints)
            return _PLACEHOLDER.sub(lambda m: str(values[m.group(1)]), node)
        return node

    event = fill(json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8")))
    if event_id is not None:
        event["id"] = event_id
    return event


# ------------------------------------------------------------------ world


class StoredCustomerIds:
    """Portal ``CustomerLookup`` over the webhook store: what ``SqlCustomerLookup`` does on ``purchases``.

    Reads the customer id the verified checkout event stored encrypted on the
    user's own purchase and decrypts it with the same key category and AAD.
    """

    def __init__(self, store: InMemoryWebhookStore, envelope: Envelope) -> None:
        self.store = store
        self.envelope = envelope

    async def customer_id(self, user_id: str) -> str | None:
        uid = uuid.UUID(str(user_id))
        for purchase in self.store.purchases.all():
            details = self.store.purchase_details.get(purchase.id)
            if purchase.user_id != uid or details is None or details.customer_ct is None:
                continue
            plain = self.envelope.decrypt(
                PROVIDER_ID_KEY_CATEGORY, details.customer_ct, aad("purchases", "customer_ct", purchase.id)
            )
            return plain.decode("utf-8") or None
        return None


@dataclass
class StalledStripe(FakeStripe):
    """FakeStripe whose checkout call hangs (like an unresponsive provider) until ``resume`` is set."""

    stalled: bool = True
    resume: threading.Event = field(default_factory=threading.Event)

    def create_checkout(self, plan: Plan, **kwargs: Any) -> Any:  # type: ignore[override]
        if self.stalled:
            self.resume.wait(timeout=5)
        return super().create_checkout(plan, **kwargs)


@dataclass
class World:
    stack: AuthStack
    gateway: FakeStripe
    plans: dict[str, Plan]
    purchases: InMemoryPurchaseStore
    entitlements: InMemoryEntitlementStore
    ledger: InMemoryCreditLedger
    audit: InMemoryAuditStore
    store: InMemoryWebhookStore
    checkout: CheckoutService
    webhooks: WebhookService
    queued: list[str]
    app: FastAPI


def build_world(gateway: FakeStripe | None = None) -> World:
    stack = build_auth_stack()
    clock = stack.clock
    valid, rejected = load_plans(PLAN_ENTRIES)
    assert not rejected
    gateway = gateway if gateway is not None else FakeStripe()
    purchases = InMemoryPurchaseStore()
    entitlements = InMemoryEntitlementStore(clock=clock)
    ledger = InMemoryCreditLedger(clock=clock)
    audit = InMemoryAuditStore(clock=clock)
    store = InMemoryWebhookStore(
        purchases=purchases, entitlements=entitlements, ledger=ledger, audit=audit, clock=clock
    )
    envelope = Envelope(KEK)
    for category in ("billing", "payment"):
        envelope.create_data_key(category)
    queued: list[str] = []
    webhooks = WebhookService(
        store=store, envelope=envelope, webhook_secret=WEBHOOK_SECRET, plans=valid, enqueue=queued.append,
        clock=clock,
    )
    checkout = CheckoutService(
        plans=valid, gateway=gateway, purchases=purchases, subscriptions=InMemorySubscriptions(),
        entitlements=entitlements, catalogue=InMemoryCatalogue({"docker"}), public_base_url=RETURN_BASE,
        clock=clock,
    )

    def configure(app: FastAPI) -> None:
        app.include_router(billing_routes.router)
        app.state.checkout_service = checkout
        app.state.webhook_service = webhooks
        app.state.billing_customers = StoredCustomerIds(store, envelope)

    app = build_auth_app(stack, configure=configure)
    return World(
        stack, gateway, {p.id: p for p in valid}, purchases, entitlements, ledger, audit, store, checkout,
        webhooks, queued, app,
    )


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.fixture
def client(world: World) -> Iterator[TestClient]:
    with TestClient(world.app, base_url=BASE_URL) as c:
        yield c


# ------------------------------------------------------------------ helpers


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def sign_in(client: TestClient, world: World, email: str) -> tuple[uuid.UUID, str]:
    uid = world.stack.add_account(email, "student", verified=True)
    r = client.post("/api/auth/sign-in", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    client.cookies.clear()  # Bearer only from here on
    return uid, r.json()["access_token"]


def checkout(client: TestClient, token: str, plan_id: str) -> Any:
    return client.post(
        "/api/billing/checkout", json={"plan_id": plan_id}, headers=bearer(token), follow_redirects=False
    )


def purchase(world: World, purchase_id: object) -> PurchaseRecord:
    pid = uuid.UUID(str(purchase_id))
    return next(p for p in world.purchases.all() if p.id == pid)


def purchase_status(client: TestClient, token: str, purchase_id: object) -> dict[str, Any]:
    r = client.get(f"/api/billing/purchases/{purchase_id}", headers=bearer(token))
    assert r.status_code == 200, r.text
    return r.json()


def event(world: World, name: str, p: PurchaseRecord, *, event_id: str | None = None, **overrides: Any) -> dict[str, Any]:
    """A recorded event about purchase ``p`` (the values Stripe would echo back from checkout)."""
    plan = world.plans[p.plan_id]
    values: dict[str, Any] = {
        "purchase_id": str(p.id),
        "user_id": str(p.user_id),
        "plan_id": p.plan_id,
        "session_id": p.checkout_session_id or "cs_fake_unknown",
        "amount": plan.unit_amount,
        "currency": plan.currency.lower(),
        "created": int(world.stack.clock.ts()),
    }
    return load_event(name, event_id=event_id, **(values | overrides))


def deliver(client: TestClient, world: World, evt: dict[str, Any], *, secret: str = WEBHOOK_SECRET) -> Any:
    raw = json.dumps(evt).encode()
    sig = signature_header(secret, raw, int(world.stack.clock.ts()))
    return client.post(
        billing_routes.WEBHOOK_PATH, content=raw, headers={"Stripe-Signature": sig, "Content-Type": "application/json"}
    )


def drain(world: World) -> list[str]:
    """Run the queued ``billing.process_event`` jobs (the Celery worker's part); their outcomes."""
    ids, world.queued[:] = list(world.queued), []
    results: list[ProcessResult] = [asyncio.run(world.webhooks.process(eid)) for eid in ids]
    return [r.outcome for r in results]


def buy(client: TestClient, world: World, token: str, plan_id: str, *, event_id: str | None = None) -> PurchaseRecord:
    """Checkout, then the provider's signed ``checkout.session.completed``, processed."""
    r = checkout(client, token, plan_id)
    assert r.status_code == 303, r.text
    p = purchase(world, r.json()["purchase_id"])
    ack = deliver(client, world, event(world, "checkout_session_completed", p, event_id=event_id))
    assert ack.status_code == 200, ack.text
    assert drain(world) == ["applied"]
    return purchase(world, p.id)


def scopes(world: World, user_id: object) -> set[Scope]:
    return {e.scope for e in world.entitlements.active_scopes(user_id)}


def actions(world: World, action: str) -> list[AuditRecord]:
    return [r for r in world.audit.records if r.action == action]


# ------------------------------------------------------------------ checkout success / pending / cancel


def test_checkout_success_grants_access_only_after_the_signed_event(client: TestClient, world: World) -> None:
    uid, token = sign_in(client, world, ALICE)
    r = checkout(client, token, "course-docker")
    assert r.status_code == 303 and r.headers["location"].startswith(f"{world.gateway.base_url}/checkout/")
    p = purchase(world, r.json()["purchase_id"])

    # Back on the success URL: pending, nothing granted (Req 8.6).
    assert purchase_status(client, token, p.id)["confirmed"] is False
    assert scopes(world, uid) == set()

    evt = event(world, "checkout_session_completed", p)
    forged = deliver(client, world, evt, secret="whsec_attacker_" + "x" * 32)
    assert forged.status_code == 400 and world.queued == []
    assert actions(world, ACTION_REJECTED)[0].details["event_id"] == evt["id"]

    ack = deliver(client, world, evt)
    assert (ack.status_code, ack.json()) == (200, {"received": True})
    assert drain(world) == ["applied"]

    assert purchase_status(client, token, p.id) == {
        "id": str(p.id), "plan_id": "course-docker", "plan_type": "course", "status": "paid", "confirmed": True,
    }
    assert scopes(world, uid) == {Scope.course("docker")}
    [paid] = actions(world, ACTION_PAYMENT)
    assert (paid.target_id, paid.details["event_id"]) == (str(uid), evt["id"])


def test_pending_page_stays_pending_until_an_async_payment_settles(client: TestClient, world: World) -> None:
    uid, token = sign_in(client, world, ALICE)
    r = checkout(client, token, "credits-500")
    p = purchase(world, r.json()["purchase_id"])

    # SEPA debit: the session completes before the money arrives.
    assert deliver(client, world, event(world, "checkout_session_completed_async_pending", p)).status_code == 200
    assert drain(world) == ["no_change"]
    assert actions(world, ACTION_NO_CHANGE)[-1].details["reason"] == "payment_not_completed"
    status = purchase_status(client, token, p.id)
    assert (status["status"], status["confirmed"]) == ("pending", False)
    assert world.ledger.balance(uid) == 0 and scopes(world, uid) == set()

    assert deliver(client, world, event(world, "checkout_session_async_payment_succeeded", p)).status_code == 200
    assert drain(world) == ["applied"]
    status = purchase_status(client, token, p.id)
    assert (status["status"], status["confirmed"]) == ("paid", True)
    assert world.ledger.balance(uid) == 500
    assert scopes(world, uid) == {Scope.program_builder()}


def test_cancelled_checkout_takes_no_payment_and_grants_nothing(client: TestClient, world: World) -> None:
    uid, token = sign_in(client, world, ALICE)
    r = checkout(client, token, "course-docker")
    p = purchase(world, r.json()["purchase_id"])
    assert world.gateway.sessions[p.checkout_session_id]["cancel_url"] == (
        f"{RETURN_BASE}/billing/return?purchase={p.id}&cancelled=1"
    )

    # The user left the hosted page; Stripe later expires the session.
    assert deliver(client, world, event(world, "checkout_session_expired", p)).status_code == 200
    assert drain(world) == ["ignored"]

    status = purchase_status(client, token, p.id)
    assert status["status"] != "paid" and status["confirmed"] is False  # Req 8.7
    assert scopes(world, uid) == set() and world.ledger.balance(uid) == 0
    assert actions(world, ACTION_PAYMENT) == []
    assert checkout(client, token, "course-docker").status_code == 303  # can select the Plan again


# ------------------------------------------------------------------ provider timeout


def test_provider_timeout_keeps_user_on_pricing_and_allows_retry() -> None:
    gateway = StalledStripe()
    world = build_world(gateway)
    world.checkout.timeout_s = 0.05  # stands in for the 10 s limit (Req 8.9)
    with TestClient(world.app, base_url=BASE_URL) as client:
        uid, token = sign_in(client, world, ALICE)

        r = checkout(client, token, "course-docker")
        assert r.status_code == 502, r.text
        assert r.json()["error"] == "checkout_unavailable" and "location" not in r.headers
        [failed] = world.purchases.all()
        assert purchase_status(client, token, failed.id)["status"] == "failed"

        # The provider answers late: the abandoned call finishes but changes nothing.
        gateway.stalled = False
        gateway.resume.set()
        deadline = time.monotonic() + 5
        while not gateway.calls and time.monotonic() < deadline:
            time.sleep(0.01)
        assert purchase(world, failed.id).status == "failed"

        retry = checkout(client, token, "course-docker")
        assert retry.status_code == 303, retry.text
        assert purchase(world, retry.json()["purchase_id"]).status == "pending"
        assert scopes(world, uid) == set() and actions(world, ACTION_PAYMENT) == []


# ------------------------------------------------------------------ duplicate access


def test_owned_course_cannot_be_bought_twice_and_redelivery_changes_nothing(client: TestClient, world: World) -> None:
    uid, token = sign_in(client, world, ALICE)
    p = buy(client, world, token, "course-docker")

    redelivered = deliver(client, world, event(world, "checkout_session_completed", p))
    assert redelivered.status_code == 200 and drain(world) == ["already_processed"]

    r = checkout(client, token, "course-docker")
    assert r.status_code == 409 and r.json()["error"] == "already_owned"  # Req 8.10
    assert len(world.purchases.all()) == 1
    assert [op for op, _ in world.gateway.calls] == ["checkout"]
    assert len(world.entitlements.entitlements(uid)) == 1 and len(actions(world, ACTION_PAYMENT)) == 1


# ------------------------------------------------------------------ portal


def test_portal_opens_for_the_customer_id_from_the_verified_event(client: TestClient, world: World) -> None:
    uid, token = sign_in(client, world, ALICE)
    before = client.post("/api/billing/portal", headers=bearer(token), follow_redirects=False)
    assert before.status_code == 409 and before.json()["error"] == "no_billing_account"

    buy(client, world, token, "course-docker")
    r = client.post("/api/billing/portal", headers=bearer(token), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"{world.gateway.base_url}/portal/")
    portal_calls = [kwargs for op, kwargs in world.gateway.calls if op == "portal"]
    assert portal_calls == [{"customer_id": FIXTURE_CUSTOMER, "return_url": f"{RETURN_BASE}/account"}]
    assert scopes(world, uid) == {Scope.course("docker")}  # opening the portal changes no access

    # Another user never reaches Alice's customer (Req 9.8).
    _, bob = sign_in(client, world, BOB)
    other = client.post("/api/billing/portal", headers=bearer(bob), follow_redirects=False)
    assert other.status_code == 409
    assert [op for op, _ in world.gateway.calls].count("portal") == 1


# ------------------------------------------------------------------ refund / dispute


def test_full_refund_revokes_course_access_and_allows_buying_again(client: TestClient, world: World) -> None:
    uid, token = sign_in(client, world, ALICE)
    p = buy(client, world, token, "course-docker")

    refund = event(world, "charge_refunded", p)
    assert deliver(client, world, refund).status_code == 200
    assert drain(world) == ["applied"]

    status = purchase_status(client, token, p.id)
    assert (status["status"], status["confirmed"]) == ("refunded", False)
    assert scopes(world, uid) == set()
    assert [e.status for e in world.entitlements.entitlements(uid)] == ["revoked"]
    [reversed_] = actions(world, ACTION_REVERSED)
    assert reversed_.details["event_id"] == refund["id"] and reversed_.details["reversal"] == "refunded"
    assert len(reversed_.details["revoked_entitlements"]) == 1
    assert checkout(client, token, "course-docker").status_code == 303


def test_dispute_revokes_credit_pack_and_reverses_only_unspent_credits(client: TestClient, world: World) -> None:
    uid, token = sign_in(client, world, ALICE)
    p = buy(client, world, token, "credits-500")
    reservation = world.ledger.reserve(uid, 200)
    world.ledger.settle(uid, reservation.entry.id, 200)  # a run already spent 200 of the 500

    dispute = event(world, "charge_dispute_created", p)
    assert deliver(client, world, dispute).status_code == 200
    assert drain(world) == ["applied"]

    assert purchase_status(client, token, p.id)["status"] == "disputed"
    assert scopes(world, uid) == set()
    last = world.ledger.entries(uid)[-1]
    assert (last.kind, last.amount) == ("reversal", 300)
    assert world.ledger.balance(uid) == 0
    [reversed_] = actions(world, ACTION_REVERSED)
    assert (reversed_.details["reversal"], reversed_.details["credits_reversed"]) == ("disputed", 300)


# ------------------------------------------------------------------ unmatched events


def test_unmatched_events_change_nothing_and_are_listed_for_review(client: TestClient, world: World) -> None:
    alice, token = sign_in(client, world, ALICE)
    bob = world.stack.add_account(BOB, "student")
    r = checkout(client, token, "course-docker")
    p = purchase(world, r.json()["purchase_id"])

    # Alice's purchase, but the metadata names another user.
    wrong_user = event(world, "checkout_session_completed", p, user_id=str(bob))
    # A refund for a payment taken outside the Platform (no checkout metadata).
    unknown = load_event("charge_refunded_unknown_payment", created=int(world.stack.clock.ts()))
    for evt in (wrong_user, unknown):
        assert deliver(client, world, evt).status_code == 200
    assert drain(world) == ["unmatched", "unmatched"]

    assert {k: v.unmatched_ref for k, v in world.store.reviews.items()} == {
        wrong_user["id"]: f"user:{bob}",
        unknown["id"]: "purchase:missing",
    }
    assert [r.details["event_id"] for r in actions(world, ACTION_UNMATCHED)] == [wrong_user["id"], unknown["id"]]
    assert all(world.store.events[e["id"]].processed_at is not None for e in (wrong_user, unknown))
    assert purchase_status(client, token, p.id)["status"] == "pending"
    for user in (alice, bob):
        assert world.entitlements.entitlements(user) == [] and world.ledger.entries(user) == []


# ------------------------------------------------------------------ negative balance


def test_negative_balance_refuses_new_runs_until_a_credit_pack_is_bought(client: TestClient, world: World) -> None:
    uid, token = sign_in(client, world, ALICE)
    first = buy(client, world, token, "credits-500")
    world.ledger.adjust(uid, -100, actor_id=str(uuid.uuid4()), reason="Support correction for a duplicate grant")
    assert world.ledger.balance(uid) == 400

    # Full refund of the pack: all 500 are reversed (none were debited), so the balance goes negative.
    assert deliver(client, world, event(world, "charge_refunded", first)).status_code == 200
    assert drain(world) == ["applied"]
    assert world.ledger.balance(uid) == -100
    assert actions(world, ACTION_REVERSED)[0].details["credits_reversed"] == 500

    clock = world.stack.clock
    caps = CapService(InMemoryCostUsageStore(), CapLimits(gen_user=Decimal("100"), gen_platform=Decimal("1000")), clock=clock)
    meter = BillingMeter(InMemoryRunBillingStore(world.ledger), caps, Decimal("0.10"), clock=clock)
    runs = ProgramRunService(
        meter, estimates=InMemoryEstimateStore(), estimator=lambda cfg, req: Decimal("0.50"), clock=clock
    )
    estimate, balance = asyncio.run(runs.estimate(uid, {"program": "Docker"}))
    assert (estimate.credits, balance) == (5, -100)

    entries = len(world.ledger.entries(uid))
    with pytest.raises(InsufficientCredits) as refused:
        asyncio.run(runs.start(uuid.uuid4(), uid, estimate))
    assert refused.value.negative_balance is True and refused.value.available == -100
    assert len(world.ledger.entries(uid)) == entries  # nothing reserved (Req 9.6)
    body = json.loads(programs_routes._insufficient(refused.value, PLAN_ENTRIES).body)  # type: ignore[arg-type]
    assert body["error"] == "insufficient_credits" and body["balance"] == -100
    assert "(-100)" in body["message"]
    assert [pack["id"] for pack in body["credit_packs"]] == ["credits-500"]

    # A new Credit pack brings the balance back above zero; the same estimate now starts.
    buy(client, world, token, "credits-500", event_id="evt_fake_1QxCheckoutCompleted02")
    assert world.ledger.balance(uid) == 400
    asyncio.run(runs.start(uuid.uuid4(), uid, estimate))
    assert world.ledger.balance(uid) == 395
