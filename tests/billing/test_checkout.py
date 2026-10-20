"""Unit tests for ddi_ai.billing.checkout (Req 8.3, 8.4, 8.5, 8.8, 8.9, 8.10)."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from ddi_ai.access.model import Entitlement, Scope, Subject
from ddi_ai.billing.checkout import (
    AlreadyOwned,
    CheckoutService,
    CheckoutUnavailable,
    EmailUnverified,
    InMemoryCatalogue,
    InMemoryPurchaseStore,
    InMemorySubscriptions,
    PlanNotFound,
    SignInRequired,
)
from ddi_ai.billing.entitlements import InMemoryEntitlementStore
from ddi_ai.billing.plans import Plan, load_plans
from ddi_ai.billing.stripe_client import CheckoutSession, FakeStripe, PaymentProviderError

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
BASE = "https://learn.example.com"

RAW_PLANS: list[dict[str, Any]] = [
    {"id": "docker-course", "type": "course", "name": "Docker", "price": "49.00", "currency": "USD",
     "course_slug": "docker"},
    {"id": "monthly", "type": "subscription", "name": "Monthly", "price": "19.99", "currency": "EUR",
     "period_months": 1, "credits": 100},
    {"id": "credits-500", "type": "credit_pack", "name": "500 Credits", "price": 500, "currency": "JPY",
     "credits": 500},
    {"id": "broken", "type": "course", "name": "No slug", "price": "10", "currency": "USD"},
]


def valid_plans() -> list[Plan]:
    valid, rejected = load_plans(RAW_PLANS)
    assert [r.plan_id for r in rejected] == ["broken"]
    return valid


class Env:
    def __init__(self, *, catalogue: InMemoryCatalogue | None = None) -> None:
        self.stripe = FakeStripe()
        self.purchases = InMemoryPurchaseStore()
        self.subscriptions = InMemorySubscriptions()
        self.entitlements = InMemoryEntitlementStore(clock=lambda: T0)
        self.service = CheckoutService(
            plans=valid_plans(),
            gateway=self.stripe,
            purchases=self.purchases,
            subscriptions=self.subscriptions,
            entitlements=self.entitlements,
            catalogue=catalogue,
            public_base_url=BASE + "/",
            clock=lambda: T0,
        )


@pytest.fixture
def env() -> Env:
    return Env()


def learner(*, verified: bool = True, entitlements: frozenset[Entitlement] = frozenset()) -> Subject:
    return Subject(user_id=str(uuid.uuid4()), role="student", email_verified=verified, entitlements=entitlements)


def checkout_calls(stripe: FakeStripe) -> list[dict[str, Any]]:
    return [kwargs for op, kwargs in stripe.calls if op == "checkout"]


# --- success ---------------------------------------------------------------------------------


async def test_course_checkout_creates_pending_purchase_and_session(env: Env) -> None:
    subject = learner()
    started = await env.service.start_checkout(subject, "docker-course")

    purchase = await env.purchases.get(started.purchase_id)
    assert purchase is not None
    assert purchase.status == "pending"  # only a verified webhook marks it paid (Req 8.6)
    assert purchase.user_id == uuid.UUID(subject.user_id)
    assert (purchase.plan_id, purchase.plan_type) == ("docker-course", "course")
    assert (purchase.amount, purchase.currency) == (Decimal("49.00"), "USD")
    assert purchase.checkout_session_id == started.checkout_session_id
    assert started.url.startswith("https://stripe.fake/checkout/")

    [call] = checkout_calls(env.stripe)
    params = call["params"]
    assert params["mode"] == "payment"
    assert params["client_reference_id"] == str(purchase.id)
    assert params["metadata"] == {"purchase_id": str(purchase.id), "plan_id": "docker-course", "user_id": subject.user_id}
    assert params["line_items"][0]["price_data"]["unit_amount"] == 4900
    assert params["line_items"][0]["price_data"]["currency"] == "usd"
    assert params["success_url"] == f"{BASE}/billing/return?purchase={purchase.id}"
    assert params["cancel_url"] == f"{BASE}/billing/return?purchase={purchase.id}&cancelled=1"
    # No card fields ever pass through the Platform (Req 8.4).
    assert not any(k in str(params).lower() for k in ("card", "cvc", "exp_month"))


async def test_subscription_and_credit_pack_amounts_match_config(env: Env) -> None:
    subject = learner()
    await env.service.start_checkout(subject, "monthly")
    await env.service.start_checkout(subject, "credits-500")

    sub_params, pack_params = (c["params"] for c in checkout_calls(env.stripe))
    assert sub_params["mode"] == "subscription"
    assert sub_params["line_items"][0]["price_data"]["unit_amount"] == 1999
    assert sub_params["line_items"][0]["price_data"]["recurring"] == {"interval": "month", "interval_count": 1}
    assert pack_params["mode"] == "payment"
    assert pack_params["line_items"][0]["price_data"]["unit_amount"] == 500  # zero-decimal JPY


async def test_credit_packs_can_be_bought_repeatedly(env: Env) -> None:
    subject = learner()
    first = await env.service.start_checkout(subject, "credits-500")
    second = await env.service.start_checkout(subject, "credits-500")
    assert first.purchase_id != second.purchase_id
    assert first.checkout_session_id != second.checkout_session_id


# --- refusals: no purchase, no session -----------------------------------------------------------


def assert_nothing_created(env: Env) -> None:
    assert env.purchases.all() == []
    assert env.stripe.calls == []


async def test_anonymous_visitor_is_refused(env: Env) -> None:
    with pytest.raises(SignInRequired) as info:
        await env.service.start_checkout(Subject(), "docker-course")
    assert info.value.http_status == 401
    assert_nothing_created(env)


@pytest.mark.parametrize("plan_id", ["nope", "broken", "", None])
async def test_unknown_or_invalid_plan_is_refused(env: Env, plan_id: Any) -> None:
    with pytest.raises(PlanNotFound) as info:
        await env.service.start_checkout(learner(), plan_id)
    assert info.value.body()["error"] == "plan_not_found"
    assert_nothing_created(env)


async def test_course_not_for_sale_in_catalogue_is_refused() -> None:
    env = Env(catalogue=InMemoryCatalogue({"kubernetes"}))
    with pytest.raises(PlanNotFound):
        await env.service.start_checkout(learner(), "docker-course")
    assert_nothing_created(env)

    env.service.catalogue = InMemoryCatalogue({"docker"})
    await env.service.start_checkout(learner(), "docker-course")


async def test_unverified_email_is_refused(env: Env) -> None:
    with pytest.raises(EmailUnverified) as info:
        await env.service.start_checkout(learner(verified=False), "docker-course")
    assert (info.value.code, info.value.http_status) == ("email_unverified", 403)
    assert_nothing_created(env)


async def test_active_course_entitlement_is_already_owned(env: Env) -> None:
    subject = learner()
    env.entitlements.grant(subject.user_id, Scope.course("docker"), source="purchase", source_ref=uuid.uuid4())
    with pytest.raises(AlreadyOwned) as info:
        await env.service.start_checkout(subject, "docker-course")
    assert (info.value.code, info.value.http_status) == ("already_owned", 409)
    assert_nothing_created(env)


async def test_all_catalogue_entitlement_on_subject_covers_course(env: Env) -> None:
    subject = learner(entitlements=frozenset({Entitlement(Scope.all_catalogue(), valid_from=T0)}))
    with pytest.raises(AlreadyOwned):
        await env.service.start_checkout(subject, "docker-course")
    assert_nothing_created(env)


async def test_expired_or_revoked_entitlement_allows_buying_again(env: Env) -> None:
    subject = learner()
    env.entitlements.grant(
        subject.user_id, Scope.course("docker"), source="purchase", source_ref=uuid.uuid4(),
        valid_from=T0 - timedelta(days=60), valid_until=T0,  # window ended exactly now
    )
    change = env.entitlements.grant(
        subject.user_id, Scope.course("docker"), source="purchase", source_ref=uuid.uuid4()
    )
    env.entitlements.revoke(subject.user_id, change.after.id)
    other_course = learner(entitlements=frozenset({Entitlement(Scope.course("kubernetes"))}))

    await env.service.start_checkout(subject, "docker-course")
    await env.service.start_checkout(other_course, "docker-course")
    assert len(env.purchases.all()) == 2


async def test_active_subscription_is_already_owned(env: Env) -> None:
    subject = learner()
    env.subscriptions.add(subject.user_id, "monthly", status="active", current_period_end=T0 + timedelta(days=3))
    with pytest.raises(AlreadyOwned):
        await env.service.start_checkout(subject, "monthly")
    assert_nothing_created(env)


@pytest.mark.parametrize(
    ("status", "period_end"),
    [("canceled", T0 + timedelta(days=3)), ("active", T0), ("incomplete_expired", None)],
)
async def test_ended_subscription_allows_subscribing_again(env: Env, status: str, period_end: datetime | None) -> None:
    subject = learner()
    env.subscriptions.add(subject.user_id, "monthly", status=status, current_period_end=period_end)
    env.subscriptions.add(str(uuid.uuid4()), "monthly")  # someone else's subscription
    await env.service.start_checkout(subject, "monthly")
    assert len(env.purchases.all()) == 1


# --- provider failures (Req 8.9) -----------------------------------------------------------------


@pytest.mark.parametrize("kind", ["unavailable", "rejected"])
async def test_provider_error_marks_purchase_failed(env: Env, kind: str) -> None:
    env.stripe.fail_next(PaymentProviderError("checkout", kind, error_type="APIError", http_status=500))  # type: ignore[arg-type]
    with pytest.raises(CheckoutUnavailable) as info:
        await env.service.start_checkout(learner(), "docker-course")

    assert (info.value.code, info.value.http_status) == ("checkout_unavailable", 502)
    [purchase] = env.purchases.all()
    assert info.value.purchase_id == purchase.id
    assert purchase.status == "failed"
    assert purchase.checkout_session_id is None


async def test_user_can_retry_after_failure(env: Env) -> None:
    subject = learner()
    env.stripe.fail_next()
    with pytest.raises(CheckoutUnavailable):
        await env.service.start_checkout(subject, "monthly")
    started = await env.service.start_checkout(subject, "monthly")

    statuses = {p.id: p.status for p in env.purchases.all()}
    assert statuses[started.purchase_id] == "pending"
    assert sorted(statuses.values()) == ["failed", "pending"]


class SlowStripe(FakeStripe):
    def create_checkout(self, plan: Plan, **kwargs: Any) -> CheckoutSession:
        import time

        time.sleep(0.5)
        return super().create_checkout(plan, **kwargs)


async def test_provider_timeout_marks_purchase_failed() -> None:
    env = Env()
    env.service.gateway = SlowStripe()
    env.service.timeout_s = 0.05
    with pytest.raises(CheckoutUnavailable):
        await env.service.start_checkout(learner(), "docker-course")
    [purchase] = env.purchases.all()
    assert purchase.status == "failed"
    await asyncio.sleep(0.6)  # let the abandoned worker thread finish
    assert (await env.purchases.get(purchase.id)).status == "failed"  # type: ignore[union-attr]


# --- purchase store rules --------------------------------------------------------------------------


async def test_store_only_moves_pending_purchases() -> None:
    plan = valid_plans()[0]
    store = InMemoryPurchaseStore()
    purchase = await store.create_pending(uuid.uuid4(), plan)
    attached = await store.attach_checkout_session(purchase.id, "cs_1")
    assert attached is not None and attached.checkout_session_id == "cs_1"
    again = await store.attach_checkout_session(purchase.id, "cs_2")
    assert again is not None and again.checkout_session_id == "cs_1"  # set once

    store._rows[purchase.id] = replace(again, status="paid")  # as the webhook would
    paid = await store.mark_failed(purchase.id)
    assert paid is not None and paid.status == "paid"  # a webhook's "paid" is never undone here
    assert await store.mark_failed(uuid.uuid4()) is None
