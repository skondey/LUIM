"""Thin Payment_Provider client: Checkout, Customer Portal, cancellation (Req 8.3, 8.9, 9.8, 21.2).

:class:`StripeGateway` is the interface the Billing_Service uses. Two implementations:

* :class:`StripeClient` talks to Stripe. ``stripe`` is imported lazily, the secret
  key is held in memory only (never logged or put in messages), every request has
  a 10 s timeout (Req 8.9) and no automatic network retries, so a slow provider
  surfaces as one :class:`PaymentProviderError` instead of a hung request.
* :class:`FakeStripe` is an in-memory stand-in for ``billing.provider: fake``
  (development and tests; refused in prod). Ids are deterministic, calls are
  recorded, and it can be told to fail.

Checkout metadata carries purchase, plan and user ids only; email and name are
entered by the user on the hosted page (egress register entry ``stripe``).
:class:`PaymentProviderError` messages hold the error class, HTTP status and
Stripe error code, never the provider's message text (which can echo ids or
emails) or the key.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from ddi_ai.billing.plans import Plan

__all__ = [
    "REQUEST_TIMEOUT_S",
    "CancelResult",
    "CheckoutSession",
    "FakeStripe",
    "PaymentProviderError",
    "PortalSession",
    "StripeClient",
    "StripeGateway",
    "build_gateway",
    "checkout_params",
]

REQUEST_TIMEOUT_S = 10.0

ErrorKind = Literal["unavailable", "rejected"]


class PaymentProviderError(Exception):
    """A Payment_Provider call failed.

    ``kind`` is ``unavailable`` for timeouts, connection and 5xx/429 errors (the
    user is told to try again, Req 8.9) and ``rejected`` for everything else.
    """

    def __init__(
        self,
        operation: str,
        kind: ErrorKind,
        *,
        error_type: str = "",
        http_status: int | None = None,
        code: str | None = None,
    ) -> None:
        self.operation = operation
        self.kind = kind
        self.error_type = error_type
        self.http_status = http_status
        self.code = code
        parts = [f"payment provider {operation} failed ({kind})"]
        if error_type:
            parts.append(f"type={error_type}")
        if http_status is not None:
            parts.append(f"status={http_status}")
        if code:
            parts.append(f"code={code}")
        super().__init__(" ".join(parts))

    @property
    def retryable(self) -> bool:
        return self.kind == "unavailable"


@dataclass(frozen=True, slots=True)
class CheckoutSession:
    id: str
    url: str


@dataclass(frozen=True, slots=True)
class PortalSession:
    url: str


@dataclass(frozen=True, slots=True)
class CancelResult:
    subscription_id: str
    status: str
    at_period_end: bool


class StripeGateway(Protocol):
    def create_checkout(
        self,
        plan: Plan,
        *,
        purchase_id: str,
        user_id: str,
        success_url: str,
        cancel_url: str,
        customer_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> CheckoutSession: ...

    def create_portal(self, customer_id: str, return_url: str) -> PortalSession: ...

    def cancel_subscription(self, subscription_id: str, at_period_end: bool = True) -> CancelResult: ...


def checkout_params(
    plan: Plan,
    *,
    purchase_id: str,
    user_id: str,
    success_url: str,
    cancel_url: str,
    customer_id: str | None = None,
) -> dict[str, Any]:
    """Checkout Session parameters charging exactly the configured price (Req 8.3)."""
    price_data: dict[str, Any] = {
        "currency": plan.currency.lower(),
        "unit_amount": plan.unit_amount,
        "product_data": {"name": plan.name},
    }
    if plan.type == "subscription":
        price_data["recurring"] = {"interval": "month", "interval_count": plan.period_months or 1}
    metadata = {"purchase_id": purchase_id, "plan_id": plan.id, "user_id": user_id}
    params: dict[str, Any] = {
        "mode": "subscription" if plan.type == "subscription" else "payment",
        "line_items": [{"price_data": price_data, "quantity": 1}],
        "client_reference_id": purchase_id,
        "metadata": metadata,
        "success_url": success_url,
        "cancel_url": cancel_url,
    }
    if plan.type == "subscription":
        params["subscription_data"] = {"metadata": dict(metadata)}
    else:
        params["payment_intent_data"] = {"metadata": dict(metadata)}
    if customer_id:
        params["customer"] = customer_id
    return params


def _field(obj: Any, name: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(name)
    try:
        return obj[name]
    except (KeyError, TypeError, IndexError):
        return getattr(obj, name, None)


class StripeClient:
    """:class:`StripeGateway` backed by the ``stripe`` package (``StripeClient`` API)."""

    def __init__(self, secret_key: str, *, timeout_s: float = REQUEST_TIMEOUT_S) -> None:
        if not secret_key:
            raise ValueError("STRIPE_SECRET_KEY is not set")
        self._secret_key = secret_key
        self._timeout_s = timeout_s
        self._client: Any = None
        self._stripe: Any = None

    def __repr__(self) -> str:  # never show the key
        return f"StripeClient(timeout_s={self._timeout_s})"

    def _api(self) -> Any:
        if self._client is None:
            import stripe  # lazy: only production paths need the package

            http_client = stripe.RequestsClient(timeout=self._timeout_s)
            self._client = stripe.StripeClient(
                self._secret_key, http_client=http_client, max_network_retries=0
            )
            self._stripe = stripe
        # stripe-python 12+ namespaces services under ``v1``.
        return getattr(self._client, "v1", self._client)

    def _wrap(self, operation: str, exc: Exception) -> PaymentProviderError:
        stripe = self._stripe
        status = getattr(exc, "http_status", None)
        code = getattr(exc, "code", None)
        connection_error = getattr(stripe, "APIConnectionError", None)
        unavailable = (
            (isinstance(connection_error, type) and isinstance(exc, connection_error))
            or (isinstance(status, int) and (status >= 500 or status == 429))
        )
        return PaymentProviderError(
            operation,
            "unavailable" if unavailable else "rejected",
            error_type=type(exc).__name__,
            http_status=status if isinstance(status, int) else None,
            code=code if isinstance(code, str) else None,
        )

    def _call(self, operation: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
        api_error = getattr(self._stripe, "StripeError", None)
        caught = api_error if isinstance(api_error, type) else Exception
        try:
            return fn(*args, **kwargs)
        except caught as exc:
            # ``from None``: the provider's own message may echo customer data.
            raise self._wrap(operation, exc) from None

    def create_checkout(
        self,
        plan: Plan,
        *,
        purchase_id: str,
        user_id: str,
        success_url: str,
        cancel_url: str,
        customer_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> CheckoutSession:
        api = self._api()
        params = checkout_params(
            plan,
            purchase_id=purchase_id,
            user_id=user_id,
            success_url=success_url,
            cancel_url=cancel_url,
            customer_id=customer_id,
        )
        options = {"idempotency_key": idempotency_key or f"checkout:{purchase_id}"}
        session = self._call("checkout", api.checkout.sessions.create, params=params, options=options)
        return CheckoutSession(id=str(_field(session, "id")), url=str(_field(session, "url")))

    def create_portal(self, customer_id: str, return_url: str) -> PortalSession:
        api = self._api()
        session = self._call(
            "portal",
            api.billing_portal.sessions.create,
            params={"customer": customer_id, "return_url": return_url},
        )
        return PortalSession(url=str(_field(session, "url")))

    def cancel_subscription(self, subscription_id: str, at_period_end: bool = True) -> CancelResult:
        api = self._api()
        if at_period_end:
            sub = self._call(
                "cancel_subscription",
                api.subscriptions.update,
                subscription_id,
                params={"cancel_at_period_end": True},
            )
        else:
            sub = self._call("cancel_subscription", api.subscriptions.cancel, subscription_id)
        return CancelResult(
            subscription_id=subscription_id,
            status=str(_field(sub, "status") or ""),
            at_period_end=at_period_end,
        )


@dataclass
class FakeStripe:
    """In-memory :class:`StripeGateway` for development and tests.

    ``calls`` records ``(operation, kwargs)``. Set ``fail_with`` to make every
    call raise that error, or use :meth:`fail_next` for a single failure. A
    repeated checkout idempotency key returns the first session, as Stripe does.
    """

    base_url: str = "https://stripe.fake"
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    fail_with: PaymentProviderError | None = None
    _fail_once: list[PaymentProviderError] = field(default_factory=list)
    _seq: int = 0
    _by_key: dict[str, CheckoutSession] = field(default_factory=dict)
    sessions: dict[str, dict[str, Any]] = field(default_factory=dict)
    cancelled: dict[str, bool] = field(default_factory=dict)

    def fail_next(self, error: PaymentProviderError | None = None, *, operation: str = "checkout") -> None:
        self._fail_once.append(error or PaymentProviderError(operation, "unavailable", error_type="Timeout"))

    def _record(self, operation: str, **kwargs: Any) -> None:
        self.calls.append((operation, kwargs))
        if self._fail_once:
            raise self._fail_once.pop(0)
        if self.fail_with is not None:
            raise self.fail_with

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}_fake_{self._seq:06d}"

    def create_checkout(
        self,
        plan: Plan,
        *,
        purchase_id: str,
        user_id: str,
        success_url: str,
        cancel_url: str,
        customer_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> CheckoutSession:
        key = idempotency_key or f"checkout:{purchase_id}"
        params = checkout_params(
            plan,
            purchase_id=purchase_id,
            user_id=user_id,
            success_url=success_url,
            cancel_url=cancel_url,
            customer_id=customer_id,
        )
        self._record("checkout", params=params, idempotency_key=key)
        if key in self._by_key:
            return self._by_key[key]
        session_id = self._next_id("cs")
        session = CheckoutSession(id=session_id, url=f"{self.base_url}/checkout/{session_id}")
        self._by_key[key] = session
        self.sessions[session_id] = params
        return session

    def create_portal(self, customer_id: str, return_url: str) -> PortalSession:
        self._record("portal", customer_id=customer_id, return_url=return_url)
        return PortalSession(url=f"{self.base_url}/portal/{self._next_id('bps')}")

    def cancel_subscription(self, subscription_id: str, at_period_end: bool = True) -> CancelResult:
        self._record("cancel_subscription", subscription_id=subscription_id, at_period_end=at_period_end)
        self.cancelled[subscription_id] = at_period_end
        return CancelResult(
            subscription_id=subscription_id,
            status="active" if at_period_end else "canceled",
            at_period_end=at_period_end,
        )


def build_gateway(provider: str, secret_key: str | None) -> StripeGateway:
    """Gateway for ``billing.provider`` (``stripe`` needs STRIPE_SECRET_KEY)."""
    if provider == "fake":
        return FakeStripe()
    if provider == "stripe":
        return StripeClient(secret_key or "")
    raise ValueError(f"unknown billing.provider {provider!r}")
