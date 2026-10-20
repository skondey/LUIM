"""Stripe client wrapper and FakeStripe (task 9.7; Req 8.3, 8.9, 9.8, 21.2)."""

from __future__ import annotations

import sys
import types
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from ddi_ai.billing.plans import Plan
from ddi_ai.billing.stripe_client import (
    FakeStripe,
    PaymentProviderError,
    StripeClient,
    build_gateway,
)

SECRET = "sk_test_DO_NOT_LEAK_123"

COURSE = Plan(
    id="docker-course", type="course", name="Docker", price=Decimal("49.50"),
    price_text="49.50", currency="USD", course_slug="docker",
)
MONTHLY = Plan(
    id="pro-monthly", type="subscription", name="Pro", price=Decimal("19"),
    price_text="19", currency="EUR", period_months=1, credits=100,
)


def _checkout(gw: Any, plan: Plan = COURSE, **kw: Any):
    return gw.create_checkout(
        plan, purchase_id="pur_1", user_id="usr_1",
        success_url="https://app.test/ok", cancel_url="https://app.test/cancel", **kw,
    )


# ------------------------------------------------------------------ FakeStripe


def test_fake_checkout_is_deterministic_and_idempotent() -> None:
    fake = FakeStripe()
    first = _checkout(fake)
    again = _checkout(fake)  # same purchase -> same default idempotency key
    other = _checkout(fake, idempotency_key="k2")
    assert first == again
    assert first.id == "cs_fake_000001" and first.url.endswith("/checkout/cs_fake_000001")
    assert other.id == "cs_fake_000002"
    params = fake.sessions[first.id]
    assert params["mode"] == "payment"
    assert params["line_items"][0]["price_data"]["unit_amount"] == 4950  # Req 8.3
    assert params["metadata"] == {"purchase_id": "pur_1", "plan_id": "docker-course", "user_id": "usr_1"}
    assert [c[0] for c in fake.calls] == ["checkout", "checkout", "checkout"]


def test_fake_subscription_portal_and_cancel() -> None:
    fake = FakeStripe()
    _checkout(fake, MONTHLY, customer_id="cus_1")
    params = next(iter(fake.sessions.values()))
    assert params["mode"] == "subscription" and params["customer"] == "cus_1"
    assert params["line_items"][0]["price_data"]["recurring"] == {"interval": "month", "interval_count": 1}
    assert params["line_items"][0]["price_data"]["currency"] == "eur"

    assert fake.create_portal("cus_1", "https://app.test/account").url.startswith("https://stripe.fake/portal/")
    result = fake.cancel_subscription("sub_1")
    assert result.at_period_end and fake.cancelled == {"sub_1": True}
    assert fake.cancel_subscription("sub_2", at_period_end=False).status == "canceled"


def test_fake_can_fail_once_or_always() -> None:
    fake = FakeStripe()
    fake.fail_next()
    with pytest.raises(PaymentProviderError) as info:
        _checkout(fake)
    assert info.value.retryable
    assert _checkout(fake).id == "cs_fake_000001"

    fake.fail_with = PaymentProviderError("portal", "rejected")
    with pytest.raises(PaymentProviderError):
        fake.create_portal("cus_1", "https://app.test")


def test_build_gateway() -> None:
    assert isinstance(build_gateway("fake", None), FakeStripe)
    assert isinstance(build_gateway("stripe", SECRET), StripeClient)
    with pytest.raises(ValueError):
        build_gateway("stripe", None).create_portal("cus_1", "https://x")  # no key
    with pytest.raises(ValueError):
        build_gateway("paypal", None)


# ------------------------------------------- StripeClient over a fake ``stripe``


class _StripeError(Exception):
    def __init__(self, message: str = "", http_status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.http_status = http_status
        self.code = code


class _APIConnectionError(_StripeError):
    pass


@pytest.fixture()
def fake_stripe(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    rec = SimpleNamespace(calls=[], client_args=None, raise_exc=None)

    def method(name: str, result: dict[str, Any]):
        def call(*args: Any, **kwargs: Any) -> dict[str, Any]:
            rec.calls.append((name, args, kwargs))
            if rec.raise_exc is not None:
                raise rec.raise_exc
            return result
        return call

    class RequestsClient:
        def __init__(self, timeout: float) -> None:
            self.timeout = timeout

    class FakeClient:
        def __init__(self, api_key: str, **kwargs: Any) -> None:
            rec.client_args = (api_key, kwargs)
            self.v1 = SimpleNamespace(
                checkout=SimpleNamespace(sessions=SimpleNamespace(
                    create=method("checkout", {"id": "cs_123", "url": "https://checkout.stripe.com/c/cs_123"}))),
                billing_portal=SimpleNamespace(sessions=SimpleNamespace(
                    create=method("portal", {"url": "https://billing.stripe.com/p/x"}))),
                subscriptions=SimpleNamespace(
                    update=method("update", {"status": "active"}),
                    cancel=method("cancel", {"status": "canceled"})),
            )

    module = types.ModuleType("stripe")
    module.StripeError = _StripeError  # type: ignore[attr-defined]
    module.APIConnectionError = _APIConnectionError  # type: ignore[attr-defined]
    module.RequestsClient = RequestsClient  # type: ignore[attr-defined]
    module.StripeClient = FakeClient  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "stripe", module)
    return rec


def test_client_uses_timeout_and_idempotency_key(fake_stripe: SimpleNamespace) -> None:
    client = StripeClient(SECRET)
    session = _checkout(client, idempotency_key="idem-1")
    assert (session.id, session.url) == ("cs_123", "https://checkout.stripe.com/c/cs_123")

    api_key, kwargs = fake_stripe.client_args
    assert api_key == SECRET
    assert kwargs["http_client"].timeout == 10.0  # Req 8.9
    assert kwargs["max_network_retries"] == 0
    name, _, call_kwargs = fake_stripe.calls[0]
    assert name == "checkout"
    assert call_kwargs["options"] == {"idempotency_key": "idem-1"}
    assert call_kwargs["params"]["line_items"][0]["price_data"]["unit_amount"] == 4950
    assert SECRET not in repr(client)


def test_client_portal_and_cancel(fake_stripe: SimpleNamespace) -> None:
    client = StripeClient(SECRET)
    assert client.create_portal("cus_1", "https://app.test").url == "https://billing.stripe.com/p/x"
    assert client.cancel_subscription("sub_1").status == "active"
    assert client.cancel_subscription("sub_1", at_period_end=False).status == "canceled"
    names = [(c[0], c[1], c[2].get("params")) for c in fake_stripe.calls]
    assert names == [
        ("portal", (), {"customer": "cus_1", "return_url": "https://app.test"}),
        ("update", ("sub_1",), {"cancel_at_period_end": True}),
        ("cancel", ("sub_1",), None),
    ]


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (_APIConnectionError("timed out for jane@example.com"), "unavailable"),
        (_StripeError("server error", http_status=503), "unavailable"),
        (_StripeError("No such customer: cus_1 jane@example.com", http_status=400, code="resource_missing"), "rejected"),
    ],
)
def test_client_wraps_errors_without_leaking(fake_stripe: SimpleNamespace, exc: Exception, kind: str) -> None:
    fake_stripe.raise_exc = exc
    with pytest.raises(PaymentProviderError) as info:
        _checkout(StripeClient(SECRET))
    err = info.value
    assert err.kind == kind and err.operation == "checkout"
    text = str(err)
    assert "jane@example.com" not in text and "cus_1" not in text and SECRET not in text
    assert err.__cause__ is None and err.__suppress_context__
