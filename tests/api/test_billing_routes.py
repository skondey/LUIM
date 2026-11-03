"""Billing API routes (paid-access task 9.14): example tests over in-memory billing and auth stacks.

The app is built in the test: the auth and billing routers, the real Access_Gate
over ``tests/api/auth_stack.py``, a real CheckoutService and WebhookService with
:class:`FakeStripe` and in-memory stores. Users sign in through the auth routes.

Requirements: 7.1, 8.2, 8.3, 8.6, 8.7, 8.8, 9.1, 9.8.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.api.routers import billing as billing_routes  # noqa: E402
from ddi_ai.billing.checkout import (  # noqa: E402
    CheckoutService,
    InMemoryCatalogue,
    InMemoryPurchaseStore,
    InMemorySubscriptions,
)
from ddi_ai.billing.plans import load_plans  # noqa: E402
from ddi_ai.billing.portal import InMemoryCustomerIds  # noqa: E402
from ddi_ai.billing.stripe_client import FakeStripe  # noqa: E402
from ddi_ai.billing.webhooks import InMemoryWebhookStore, WebhookService, signature_header  # noqa: E402
from ddi_ai.security.crypto import Envelope  # noqa: E402
from ddi_ai.security.csrf import CSRF_ERROR_CODE, SESSION_COOKIE, CSRFMiddleware  # noqa: E402
from tests.api.auth_stack import CSRF_KEY, KEK, PASSWORD, AuthStack, build_auth_app, build_auth_stack  # noqa: E402

BASE_URL = "https://testserver"
RETURN_BASE = "https://learn.example.test"
WEBHOOK_SECRET = "whsec_" + "w" * 32
ALICE = "alice@example.com"
BOB = "bob@example.com"

PLAN_ENTRIES = [
    {"id": "course-docker", "type": "course", "name": "Docker in depth", "price": "49.00", "currency": "USD",
     "course_slug": "docker"},
    {"id": "pro-monthly", "type": "subscription", "name": "Pro", "price": "19.99", "currency": "USD",
     "period_months": 1, "credits": 100},
    {"id": "credits-100", "type": "credit_pack", "name": "100 credits", "price": "9.50", "currency": "EUR",
     "credits": 100},
    {"id": "broken", "type": "course", "name": "No course slug", "price": "10.00", "currency": "USD"},
]


@dataclass
class World:
    stack: AuthStack
    gateway: FakeStripe
    purchases: InMemoryPurchaseStore
    subscriptions: InMemorySubscriptions
    customers: InMemoryCustomerIds
    webhook_store: InMemoryWebhookStore
    app: FastAPI


def build_world(*, wired: bool = True, csrf: bool = False) -> World:
    stack = build_auth_stack()
    plans, rejected = load_plans(PLAN_ENTRIES)
    assert [e.plan_id for e in rejected] == ["broken"]
    gateway = FakeStripe()
    purchases = InMemoryPurchaseStore()
    subscriptions = InMemorySubscriptions()
    checkout = CheckoutService(
        plans=plans, gateway=gateway, purchases=purchases, subscriptions=subscriptions,
        catalogue=InMemoryCatalogue({"docker"}), public_base_url=RETURN_BASE, clock=stack.clock,
    )
    envelope = Envelope(KEK)
    for category in ("billing", "payment"):
        envelope.create_data_key(category)
    webhook_store = InMemoryWebhookStore(purchases=purchases, clock=stack.clock)
    webhooks = WebhookService(
        store=webhook_store, envelope=envelope, webhook_secret=WEBHOOK_SECRET, plans=plans, clock=stack.clock
    )
    customers = InMemoryCustomerIds()

    def configure(app: FastAPI) -> None:
        app.include_router(billing_routes.router)
        if wired:
            app.state.checkout_service = checkout
            app.state.webhook_service = webhooks
            app.state.billing_customers = customers
        if csrf:
            app.add_middleware(CSRFMiddleware, key=CSRF_KEY, allowlist=[], resolve_session_id=lambda _value: None)

    app = build_auth_app(stack, configure=configure)
    return World(stack, gateway, purchases, subscriptions, customers, webhook_store, app)


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.fixture
def client(world: World) -> Iterator[TestClient]:
    with TestClient(world.app, base_url=BASE_URL) as c:
        yield c


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def signed_in(client: TestClient, world: World, email: str, *, verified: bool = True) -> tuple[uuid.UUID, str]:
    uid = world.stack.add_account(email, "student", verified=verified)
    r = client.post("/api/auth/sign-in", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    client.cookies.clear()  # Bearer only from here on
    return uid, r.json()["access_token"]


def checkout(client: TestClient, token: str | None, plan_id: str):
    headers = bearer(token) if token else {}
    return client.post("/api/billing/checkout", json={"plan_id": plan_id}, headers=headers, follow_redirects=False)


def signed_event(world: World, event_id: str = "evt_test_1") -> bytes:
    created = int(world.stack.clock.ts())
    return json.dumps({"id": event_id, "type": "customer.created", "created": created, "data": {"object": {}}}).encode()


# ------------------------------------------------------------------ plans


def test_plans_are_public_and_list_only_valid_plans_with_public_fields(client: TestClient) -> None:
    r = client.get("/api/billing/plans")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["message"] is None
    assert [p["id"] for p in body["plans"]] == ["course-docker", "pro-monthly", "credits-100"]
    keys = {"id", "type", "name", "price", "currency", "period_months", "credits", "course_slug"}
    assert all(set(p) == keys for p in body["plans"])
    pro = body["plans"][1]
    assert (pro["price"], pro["currency"], pro["period_months"], pro["credits"]) == ("19.99", "USD", 1, 100)
    assert body["plans"][2]["price"] == "9.50"  # exactly as configured


def test_no_plans_and_no_services_give_the_message_and_503s() -> None:
    world = build_world(wired=False)
    with TestClient(world.app, base_url=BASE_URL) as client:
        body = client.get("/api/billing/plans").json()
        assert body == {"plans": [], "message": billing_routes.NO_PLANS_MESSAGE}
        _, token = signed_in(client, world, ALICE)
        assert checkout(client, token, "course-docker").status_code == 503
        assert client.post("/api/billing/webhook", content=b"{}").status_code == 503


# ------------------------------------------------------------------ checkout


def test_checkout_redirects_303_to_the_hosted_page(client: TestClient, world: World) -> None:
    _, token = signed_in(client, world, ALICE)
    r = checkout(client, token, "course-docker")
    assert r.status_code == 303, r.text
    location = r.headers["location"]
    assert location.startswith(f"{world.gateway.base_url}/checkout/cs_fake_")
    assert r.json()["url"] == location

    [purchase] = world.purchases.all()
    assert purchase.status == "pending" and purchase.checkout_session_id is not None
    assert r.json()["purchase_id"] == str(purchase.id)
    [(operation, call)] = world.gateway.calls
    price = call["params"]["line_items"][0]["price_data"]
    assert operation == "checkout" and (price["unit_amount"], price["currency"]) == (4900, "usd")
    assert call["params"]["success_url"] == f"{RETURN_BASE}/billing/return?purchase={purchase.id}"


JSON_ACCEPT = {"Accept": "application/json"}


def test_checkout_answers_200_json_when_the_client_prefers_json(client: TestClient, world: World) -> None:
    _, token = signed_in(client, world, ALICE)
    r = client.post(
        "/api/billing/checkout", json={"plan_id": "course-docker"},
        headers={**bearer(token), **JSON_ACCEPT}, follow_redirects=False,
    )
    assert r.status_code == 200, r.text
    assert "location" not in r.headers and r.headers["cache-control"] == "no-store"
    [purchase] = world.purchases.all()
    body = r.json()
    assert set(body) == {"purchase_id", "url"} and body["purchase_id"] == str(purchase.id)
    assert body["url"].startswith(f"{world.gateway.base_url}/checkout/cs_fake_")

    # Errors are unchanged by the Accept header.
    r = client.post(
        "/api/billing/checkout", json={"plan_id": "broken"}, headers={**bearer(token), **JSON_ACCEPT},
    )
    assert r.status_code == 404 and r.json()["error"] == "plan_not_found"


@pytest.mark.parametrize(
    ("accept", "expected"),
    [
        ("application/json", True),
        ("application/json, text/plain, */*", True),
        ("text/html;q=0.5, application/json", True),
        ("*/*", False),
        ("", False),
        (None, False),
        ("text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8", False),
        ("text/html, application/json;q=0.9", False),
        ("application/json;q=0", False),
    ],
)
def test_prefers_json(accept: str | None, expected: bool) -> None:
    assert billing_routes.prefers_json(accept) is expected


def test_checkout_refusals_create_no_session(client: TestClient, world: World) -> None:
    # Anonymous: the Gate's 401 (the UI sends the visitor to sign-in).
    assert checkout(client, None, "course-docker").status_code == 401

    # Unverified email: 403 email_unverified (verification-pending page, Req 8.8).
    _, unverified = signed_in(client, world, BOB, verified=False)
    r = checkout(client, unverified, "course-docker")
    assert r.status_code == 403 and r.json()["error"] == "email_unverified"

    uid, token = signed_in(client, world, ALICE)
    # Unknown plan and unknown fields.
    assert checkout(client, token, "broken").json()["error"] == "plan_not_found"
    r = client.post("/api/billing/checkout", json={"plan_id": "pro-monthly", "price": 1}, headers=bearer(token))
    assert r.status_code == 422

    # Already subscribed: 409 already_owned (Req 8.10).
    world.subscriptions.add(uid, "pro-monthly")
    r = checkout(client, token, "pro-monthly")
    assert r.status_code == 409 and r.json()["error"] == "already_owned"

    assert world.purchases.all() == [] and world.gateway.calls == []


def test_provider_failure_is_502_and_the_purchase_failed(client: TestClient, world: World) -> None:
    _, token = signed_in(client, world, ALICE)
    world.gateway.fail_next()
    r = checkout(client, token, "credits-100")
    assert r.status_code == 502 and r.json()["error"] == "checkout_unavailable"
    assert [p.status for p in world.purchases.all()] == ["failed"]
    assert checkout(client, token, "credits-100").status_code == 303  # can select the Plan again


# ------------------------------------------------------------------ purchase status


def test_purchase_status_is_owner_only_and_foreign_ids_look_missing(client: TestClient, world: World) -> None:
    _, alice = signed_in(client, world, ALICE)
    _, bob = signed_in(client, world, BOB)
    purchase_id = checkout(client, alice, "course-docker").json()["purchase_id"]

    r = client.get(f"/api/billing/purchases/{purchase_id}", headers=bearer(alice))
    assert r.status_code == 200, r.text
    assert r.json() == {
        "id": purchase_id, "plan_id": "course-docker", "plan_type": "course", "status": "pending", "confirmed": False,
    }

    foreign = client.get(f"/api/billing/purchases/{purchase_id}", headers=bearer(bob))
    missing = client.get(f"/api/billing/purchases/{uuid.uuid4()}", headers=bearer(bob))
    malformed = client.get("/api/billing/purchases/not-a-uuid", headers=bearer(bob))
    assert foreign.status_code == missing.status_code == malformed.status_code == 404
    assert foreign.content == missing.content == malformed.content
    assert foreign.json() == {"error": "not_found"}
    assert client.get(f"/api/billing/purchases/{purchase_id}").status_code == 401


# ------------------------------------------------------------------ portal


def test_portal_without_customer_id_says_no_billing_history(client: TestClient, world: World) -> None:
    uid, token = signed_in(client, world, ALICE)
    r = client.post("/api/billing/portal", headers=bearer(token), follow_redirects=False)
    assert r.status_code == 409
    assert r.json() == {
        "error": "no_billing_account", "message": billing_routes.NO_BILLING_ACCOUNT_MESSAGE, "pricing_url": "/pricing",
    }
    assert world.gateway.calls == []

    world.customers.set(uid, "cus_alice")
    r = client.post("/api/billing/portal", headers=bearer(token), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"{world.gateway.base_url}/portal/")
    assert world.gateway.calls == [("portal", {"customer_id": "cus_alice", "return_url": f"{RETURN_BASE}/account"})]


def test_portal_answers_200_json_when_the_client_prefers_json(client: TestClient, world: World) -> None:
    uid, token = signed_in(client, world, ALICE)
    headers = {**bearer(token), **JSON_ACCEPT}
    r = client.post("/api/billing/portal", headers=headers, follow_redirects=False)
    assert r.status_code == 409 and r.json()["error"] == "no_billing_account"  # errors unchanged

    world.customers.set(uid, "cus_alice")
    r = client.post("/api/billing/portal", headers=headers, follow_redirects=False)
    assert r.status_code == 200, r.text
    assert "location" not in r.headers and r.headers["cache-control"] == "no-store"
    assert list(r.json()) == ["url"] and r.json()["url"].startswith(f"{world.gateway.base_url}/portal/")


# ------------------------------------------------------------------ webhook


def test_webhook_rejects_a_bad_signature_and_stores_a_good_event(client: TestClient, world: World) -> None:
    payload = signed_event(world)
    ts = int(world.stack.clock.ts())
    bad = client.post("/api/billing/webhook", content=payload, headers={"Stripe-Signature": f"t={ts},v1={'0' * 64}"})
    assert bad.status_code == 400 and bad.json() == {"error": "invalid_signature"}
    assert world.webhook_store.events == {}

    good = client.post(
        "/api/billing/webhook",
        content=payload,
        headers={"Stripe-Signature": signature_header(WEBHOOK_SECRET, payload, ts), "Content-Type": "application/json"},
    )
    assert good.status_code == 200 and good.json() == {"received": True}
    assert set(world.webhook_store.events) == {"evt_test_1"}


def test_webhook_needs_no_csrf_token_while_other_billing_posts_do() -> None:
    world = build_world(csrf=True)
    payload = signed_event(world, "evt_csrf_1")
    sig = signature_header(WEBHOOK_SECRET, payload, int(world.stack.clock.ts()))
    cookie = {"Cookie": f"{SESSION_COOKIE}=ambient-session-cookie"}
    with TestClient(world.app, base_url=BASE_URL) as client:
        r = client.post("/api/billing/webhook", content=payload, headers={**cookie, "Stripe-Signature": sig})
        assert r.status_code == 200, r.text
        refused = client.post("/api/billing/portal", headers=cookie)
        assert refused.status_code == 403 and refused.json()["error"] == CSRF_ERROR_CODE
    assert "evt_csrf_1" in world.webhook_store.events
