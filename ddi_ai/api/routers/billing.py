"""Billing routes: pricing, hosted checkout, purchase status, portal, webhook (paid-access task 9.14).

Routes (prefix ``/api/billing``)
    ==================================  =========  ==============================================
    ``GET /plans``                      public     valid Plans only, public fields (Req 7.1, 8.2)
    ``POST /checkout``                  signed in  hosted Checkout URL, JSON or 303 (Req 8.3, 8.8)
    ``GET /purchases/{purchase_id}``    owner      status for the return page (Req 8.6, 8.7)
    ``POST /portal``                    signed in  hosted Customer Portal URL, JSON or 303 (Req 9.8)
    ``POST /webhook``                   public     signed Payment_Provider events (Req 9.1)
    ==================================  =========  ==============================================

Checkout
    :meth:`~ddi_ai.billing.checkout.CheckoutService.start_checkout` decides. Its
    :class:`~ddi_ai.billing.checkout.CheckoutError` subclasses map to their
    ``http_status`` and ``body()``: 404 ``plan_not_found``, 403
    ``email_unverified`` (the UI goes to the verification-pending page), 409
    ``already_owned``, 502 ``checkout_unavailable``. The route lets unverified
    users through the Access_Gate so that the service's ``email_unverified``
    answer reaches them; anonymous callers get the Gate's 401 (the UI goes to
    sign-in). On success a client whose ``Accept`` prefers ``application/json``
    (the SPA's ``fetch``, which cannot read a 303 body) gets ``200`` with
    ``{"purchase_id", "url"}``; any other client gets ``303 See Other`` with
    ``Location`` set to the hosted page and the same JSON body. Both are no-store.
    The portal route answers the same way with ``{"url"}``.

Purchase status
    Only the purchasing user sees a purchase. A missing purchase, a malformed id
    and another user's purchase (Admins included) all get the identical 404
    ``{"error": "not_found"}``. ``confirmed`` turns true only once a verified
    webhook marked the purchase ``paid``; the return URL itself grants nothing.

Portal
    Opens a portal session for the caller's own customer id (from
    ``app.state.billing_customers``). Without one the answer is 409
    ``no_billing_account`` with a message and the pricing page link (Req 9.8).

Webhook
    The raw body and the ``Stripe-Signature`` header go to
    :meth:`~ddi_ai.billing.webhooks.WebhookService.receive`; its :class:`Ack`
    becomes the response (400 bad signature or payload, 200 stored, 500 not
    stored). The path is in :data:`ddi_ai.security.csrf.DEFAULT_EXEMPT_PATHS`
    (authenticated by its signature, not a Session cookie) and is capped at
    :data:`WEBHOOK_MAX_BODY_BYTES` by the body-size middleware and here.

Dependencies read ``app.state`` (overridable in tests): ``checkout_service``,
``webhook_service``, ``billing_gateway`` (defaults to the checkout service's
gateway) and ``billing_customers``. A missing service is a 503
``billing_unavailable``; :func:`ddi_ai.api.wiring.startup` builds them outside
the test profile.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response, status
from fastapi.responses import JSONResponse
from starlette.requests import HTTPConnection

from ddi_ai.access.decide import NOT_FOUND
from ddi_ai.access.gate import AccessDenied, require
from ddi_ai.access.model import Deny, Policy, Subject
from ddi_ai.access.registry import PUBLIC, policy
from ddi_ai.api.policies import SIGNED_IN
from ddi_ai.billing.checkout import DEV_PUBLIC_BASE_URL, CheckoutError, CheckoutService, PurchaseRecord
from ddi_ai.billing.plans import Plan, load_plans
from ddi_ai.billing.portal import CustomerLookup
from ddi_ai.billing.stripe_client import REQUEST_TIMEOUT_S, PaymentProviderError, StripeGateway
from ddi_ai.billing.webhooks import SIGNATURE_HEADER, WebhookService
from ddi_ai.security.errors import error_response
from ddi_ai.security.validation import StrictModel, bounded_str

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/billing", tags=["billing"])

WEBHOOK_PATH = "/api/billing/webhook"
WEBHOOK_MAX_BODY_BYTES = 1024 * 1024  # Stripe event payloads are far smaller
MAX_PURCHASE_ID_LENGTH = 64
PRICING_PATH = "/pricing"
PORTAL_RETURN_PATH = "/account"
NO_STORE = {"Cache-Control": "no-store"}

NO_PLANS_MESSAGE = "No plans are currently available."
UNAVAILABLE_MESSAGE = "Billing is temporarily unavailable. Try again shortly."
NO_BILLING_ACCOUNT_MESSAGE = "There is no billing history for this account yet."
PORTAL_UNAVAILABLE_MESSAGE = "The billing portal could not be opened. Please try again."


# =================================================================== dependencies


def _unavailable() -> HTTPException:
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, UNAVAILABLE_MESSAGE)


def checkout_service_from_state(state: Any) -> CheckoutService | None:
    service = getattr(state, "checkout_service", None)
    return service if isinstance(service, CheckoutService) else None


def get_checkout_service(request: Request) -> CheckoutService:
    """``app.state.checkout_service``; 503 when billing is not wired."""
    service = checkout_service_from_state(request.app.state)
    if service is None:
        logger.error("no checkout service configured; refusing %s", request.url.path)
        raise _unavailable()
    return service


def get_webhook_service(request: Request) -> WebhookService:
    """``app.state.webhook_service``; 503 (the provider retries) when not wired."""
    service = getattr(request.app.state, "webhook_service", None)
    if not isinstance(service, WebhookService):
        logger.error("no webhook service configured; refusing %s", request.url.path)
        raise _unavailable()
    return service


def get_billing_gateway(request: Request) -> StripeGateway:
    """``app.state.billing_gateway``, else the checkout service's gateway."""
    gateway = getattr(request.app.state, "billing_gateway", None)
    if gateway is None:
        service = checkout_service_from_state(request.app.state)
        gateway = service.gateway if service is not None else None
    if gateway is None:
        logger.error("no billing gateway configured; refusing %s", request.url.path)
        raise _unavailable()
    return gateway  # type: ignore[no-any-return]


def get_customer_lookup(request: Request) -> CustomerLookup:
    """``app.state.billing_customers`` (:class:`~ddi_ai.billing.portal.CustomerLookup`)."""
    lookup = getattr(request.app.state, "billing_customers", None)
    if lookup is None or not callable(getattr(lookup, "customer_id", None)):
        logger.error("no billing customer lookup configured; refusing %s", request.url.path)
        raise _unavailable()
    return lookup  # type: ignore[no-any-return]


def _plans(request: Request) -> list[Plan]:
    """Valid Plans: the checkout service's, else straight from the app config (Req 8.1)."""
    service = checkout_service_from_state(request.app.state)
    if service is not None:
        return list(service.plans)
    config = getattr(request.app.state, "config", None)
    if config is None:
        return []
    valid, _rejected = load_plans(config)
    return valid


def _public_base_url(request: Request) -> str:
    service = checkout_service_from_state(request.app.state)
    if service is not None:
        return service.public_base_url
    app_cfg = getattr(getattr(request.app.state, "config", None), "app", None)
    return (getattr(app_cfg, "public_base_url", None) or DEV_PUBLIC_BASE_URL).rstrip("/")


# =================================================================== policies


def _purchase_id(raw: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        return None


async def purchase_owner(conn: HTTPConnection) -> str | None:
    """Owner resolver for ``{purchase_id}``: the purchasing user's id, or ``None`` (404)."""
    service = checkout_service_from_state(conn.app.state)
    if service is None:
        raise RuntimeError("no checkout service configured")  # the Gate fails closed (503)
    pid = _purchase_id(conn.path_params.get("purchase_id"))
    if pid is None:
        return None
    record = await service.purchases.get(pid)
    return None if record is None else str(record.user_id)


# Unverified users pass the Gate so the checkout service answers ``email_unverified`` (Req 8.8).
CHECKOUT = Policy(allow_unverified=True)
PURCHASE_STATUS = Policy(owner=purchase_owner)
PORTAL = SIGNED_IN


# =================================================================== request models

PlanId = bounded_str(64, min_length=1)


class CheckoutRequest(StrictModel):
    plan_id: PlanId


# =================================================================== helpers


def plan_view(plan: Plan) -> dict[str, Any]:
    """Public fields of a Plan; the price text exactly as configured (Req 8.2)."""
    return {
        "id": plan.id,
        "type": plan.type,
        "name": plan.name,
        "price": plan.price_text,
        "currency": plan.currency,
        "period_months": plan.period_months,
        "credits": plan.credits,
        "course_slug": plan.course_slug,
    }


def purchase_view(record: PurchaseRecord) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "plan_id": record.plan_id,
        "plan_type": record.plan_type,
        "status": record.status,
        "confirmed": record.status == "paid",
    }


def _same_user(a: object, b: object) -> bool:
    ua, ub = _purchase_id(a), _purchase_id(b)
    return ua is not None and ua == ub


def _accept_quality(params: list[str]) -> float:
    for param in params:
        name, _, value = param.partition("=")
        if name.strip().lower() == "q":
            try:
                return max(0.0, min(1.0, float(value.strip())))
            except ValueError:
                return 0.0
    return 1.0


def prefers_json(accept: str | None) -> bool:
    """True when ``Accept`` names ``application/json`` with the highest quality of any listed type.

    ``*/*`` alone (browsers' form posts, httpx/TestClient defaults) or ``text/html`` first
    keeps the 303; the SPA's ``apiFetch`` sends ``Accept: application/json``.
    """
    if not accept:
        return False
    json_q = 0.0
    best_other = 0.0
    for item in accept.split(","):
        media, *params = item.split(";")
        media = media.strip().lower()
        if not media:
            continue
        q = _accept_quality(params)
        if media == "application/json":
            json_q = max(json_q, q)
        else:
            best_other = max(best_other, q)
    return json_q > 0 and json_q >= best_other


def _redirect(request: Request, url: str, body: dict[str, Any]) -> JSONResponse:
    """``200`` JSON for clients that prefer JSON (the SPA's ``fetch``), else ``303`` to ``url``."""
    if prefers_json(request.headers.get("accept")):
        return JSONResponse(body, status_code=status.HTTP_200_OK, headers=NO_STORE)
    return JSONResponse(body, status_code=status.HTTP_303_SEE_OTHER, headers={"Location": url, **NO_STORE})


# =================================================================== routes


@router.get("/plans")
@policy(PUBLIC)
async def list_plans(request: Request) -> Response:
    """The pricing page's Plans: valid entries only, public fields only (Req 7.1, 8.1, 8.2)."""
    plans = [plan_view(p) for p in _plans(request)]
    return JSONResponse({"plans": plans, "message": None if plans else NO_PLANS_MESSAGE})


@router.post("/checkout")
async def start_checkout(
    request: Request,
    body: CheckoutRequest,
    subject: Subject = Depends(require(CHECKOUT)),
    service: CheckoutService = Depends(get_checkout_service),
) -> Response:
    """Create a pending purchase and its hosted Checkout Session; JSON or 303 to it (Req 8.3-8.5, 8.8-8.10)."""
    try:
        started = await service.start_checkout(subject, body.plan_id)
    except CheckoutError as exc:
        return JSONResponse(exc.body(), status_code=exc.http_status, headers=NO_STORE)
    return _redirect(request, started.url, {"purchase_id": str(started.purchase_id), "url": started.url})


@router.get("/purchases/{purchase_id}")
async def purchase_status(
    purchase_id: str = Path(min_length=1, max_length=MAX_PURCHASE_ID_LENGTH),
    subject: Subject = Depends(require(PURCHASE_STATUS)),
    service: CheckoutService = Depends(get_checkout_service),
) -> Response:
    """Status for the return page; it polls until a verified webhook confirms (Req 8.6, 8.7)."""
    pid = _purchase_id(purchase_id)
    record = await service.purchases.get(pid) if pid is not None else None
    # The Gate's owner check lets Admins through; purchases stay private to their buyer.
    if record is None or not _same_user(record.user_id, subject.user_id):
        raise AccessDenied.from_deny(Deny(404, NOT_FOUND))
    return JSONResponse(purchase_view(record), headers=NO_STORE)


@router.post("/portal")
async def open_portal(
    request: Request,
    subject: Subject = Depends(require(PORTAL)),
    customers: CustomerLookup = Depends(get_customer_lookup),
    gateway: StripeGateway = Depends(get_billing_gateway),
) -> Response:
    """Hosted Customer Portal for the caller's own customer id (Req 9.8)."""
    try:
        customer_id = await customers.customer_id(str(subject.user_id))
    except Exception as exc:  # noqa: BLE001 - store or key failure: fail closed, reveal nothing
        logger.error("billing customer lookup failed (%s)", type(exc).__name__)
        return error_response(503, "billing_unavailable", UNAVAILABLE_MESSAGE)
    if not customer_id:
        return JSONResponse(
            {"error": "no_billing_account", "message": NO_BILLING_ACCOUNT_MESSAGE, "pricing_url": PRICING_PATH},
            status_code=status.HTTP_409_CONFLICT,
            headers=NO_STORE,
        )
    return_url = f"{_public_base_url(request)}{PORTAL_RETURN_PATH}"
    try:
        portal = await asyncio.wait_for(
            asyncio.to_thread(gateway.create_portal, customer_id, return_url), timeout=REQUEST_TIMEOUT_S
        )
    except (PaymentProviderError, TimeoutError, OSError) as exc:
        # PaymentProviderError text holds no provider message or customer data.
        reason = exc if isinstance(exc, PaymentProviderError) else type(exc).__name__
        logger.warning("billing portal unavailable: %s", reason)
        return error_response(502, "portal_unavailable", PORTAL_UNAVAILABLE_MESSAGE)
    if not portal.url:
        return error_response(502, "portal_unavailable", PORTAL_UNAVAILABLE_MESSAGE)
    return _redirect(request, portal.url, {"url": portal.url})


@router.post("/webhook")
@policy(PUBLIC)
async def receive_webhook(request: Request, service: WebhookService = Depends(get_webhook_service)) -> Response:
    """Verify, durably store and enqueue a Payment_Provider event (Req 9.1, 28.4). CSRF-exempt."""
    raw = await request.body()
    if len(raw) > WEBHOOK_MAX_BODY_BYTES:
        return error_response(413, "payload_too_large")
    ack = await service.receive(raw, request.headers.get(SIGNATURE_HEADER))
    return JSONResponse(ack.body(), status_code=ack.status_code, headers=NO_STORE)


__all__ = [
    "CHECKOUT",
    "NO_BILLING_ACCOUNT_MESSAGE",
    "NO_PLANS_MESSAGE",
    "PORTAL",
    "PURCHASE_STATUS",
    "WEBHOOK_MAX_BODY_BYTES",
    "WEBHOOK_PATH",
    "CheckoutRequest",
    "get_billing_gateway",
    "get_checkout_service",
    "get_customer_lookup",
    "get_webhook_service",
    "plan_view",
    "prefers_json",
    "purchase_owner",
    "purchase_view",
    "router",
]
