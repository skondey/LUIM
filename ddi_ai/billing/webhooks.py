"""Payment_Provider webhooks: receipt and processing (Req 9.1-9.5, 9.7, 9.9, 9.10, 28.4, 28.10).

Receipt (:meth:`WebhookService.receive`)
    1. Verify the ``Stripe-Signature`` header: ``t=<unix seconds>,v1=<hex>`` where
       ``v1 = HMAC-SHA256(STRIPE_WEBHOOK_SECRET, "<t>.<raw body>")``. Any ``v1``
       value may match (Stripe sends several while a secret is being rolled);
       comparison is constant-time. The timestamp must be within
       ``billing.webhook_tolerance_s`` (default 300 s) of the receipt time, in
       either direction (Req 9.1). The ``stripe`` package is not needed.
    2. On failure: 400, nothing stored, and an Audit_Log entry
       (``billing.webhook_rejected``) with the claimed event id (if the body has a
       well-formed one), the reason and the UTC time (Req 9.1).
    3. ``INSERT INTO webhook_events ... ON CONFLICT (event_id) DO NOTHING`` with the
       raw event encrypted under the ``billing`` data key (``payload_ct``).
    4. 200 once the row is committed, then enqueue ``billing.process_event``
       (also for a duplicate delivery: processing skips processed events, and a
       redelivery re-queues an event whose earlier processing never ran).
       500 only when the event could not be durably recorded (Req 28.4; accepted
       design decision: acknowledge after durable store, process asynchronously).

Processing (:meth:`WebhookService.process`)
    One transaction: lock the event row ``FOR UPDATE``, return if it is already
    processed (Req 9.2), apply the changes, write the Audit_Log entries and set
    ``processed_at``. Any exception rolls everything back, leaves the event
    unprocessed, counts the failed attempt and audits it in a separate
    transaction (Req 9.9, 28.10). The Celery task retries
    (:data:`MAX_RETRIES` times, :data:`RETRY_COUNTDOWNS_S`, inside 60 s) and passes
    ``final_attempt=True`` on the last try so the injected ``alert`` callback can
    notify Admins.

Handled event types
    ``checkout.session.completed`` / ``checkout.session.async_payment_succeeded``
        The purchase is found by ``metadata.purchase_id`` (or
        ``client_reference_id``). Unpaid sessions change nothing. On the first
        transition to ``paid``: a course Plan grants its course Entitlement; a
        Credit pack grants its Credits plus Program_Builder access; a subscription
        Plan creates the ``subscriptions`` row (access starts with ``invoice.paid``
        or an active ``customer.subscription.updated``). Provider customer and
        subscription ids are stored encrypted on the purchase (``payment`` key).
    ``invoice.paid``
        Grants the subscription Plan's Credits (if any) for every paid invoice and,
        unless the event is older than the subscription's last applied event,
        sets the subscription active and extends the Entitlements to the current
        period end (Req 9.3).
    ``customer.subscription.updated`` / ``customer.subscription.deleted``
        Applies status, ``cancel_at_period_end`` and the current period end. An
        event older than ``subscriptions.last_event_created`` is marked processed
        without change (Req 9.7). ``active``/``trialing`` grant or extend access to
        the period end; ``past_due`` keeps the existing window; ``deleted`` keeps
        access until the period end (Req 9.4, the 30 s expiry job then expires it);
        other statuses end access now.
    ``charge.refunded`` (full refunds only) / ``charge.dispute.created``
        Revoke the Entitlements created by the purchase (and by its subscription)
        and reverse its Credits minus those already debited (Req 9.5). Partial
        refunds change nothing. The purchase comes from the charge's metadata
        (Stripe copies the PaymentIntent metadata set at checkout); a dispute uses
        its own, the expanded charge's or the expanded PaymentIntent's metadata.
    Other types are marked processed without change.

Matching
    Entitlement scopes: course Plan -> ``course:<slug>`` (source ``purchase``);
    Credit pack -> ``program_builder`` (source ``purchase``); subscription ->
    ``all_catalogue`` plus ``program_builder`` when the Plan includes Credits
    (source ``subscription``). A ``subscriptions`` row's id is the id of the
    purchase that started it, so a refund of that purchase can find the
    subscription Entitlements and the invoice Credits (granted with that
    ``purchase_id``). Subscriptions are looked up by ``blind_index`` of the provider
    id. An event whose purchase, Plan or user cannot be matched changes no
    Entitlement or Credit, goes to ``billing_review`` and is audited with the
    unmatched Platform-side reference (Req 9.10).

Stores
    :class:`WebhookStore` / :class:`BillingTransaction` are the persistence
    protocols. :class:`SqlWebhookStore` runs on PostgreSQL (migration 0007 tables,
    :class:`~ddi_ai.billing.entitlements.EntitlementStore`,
    :class:`~ddi_ai.billing.ledger.CreditLedger`, :class:`~ddi_ai.security.audit.AuditLog`
    in one session). :class:`InMemoryWebhookStore` wraps the in-memory purchase,
    Entitlement, ledger and audit stores for tests: one lock serialises
    transactions, purchase/subscription/event/review writes and audit entries are
    applied at commit, and Entitlement and ledger state is restored on rollback.
    It assumes nothing else writes to those stores during a transaction.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import inspect
import json
import logging
import re
import threading
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol

from ddi_ai.access.model import Scope
from ddi_ai.billing.checkout import InMemoryPurchaseStore, PurchaseRecord
from ddi_ai.billing.entitlements import (
    EntitlementChange,
    EntitlementRecord,
    EntitlementSourceKind,
    EntitlementStore,
    InMemoryEntitlementStore,
)
from ddi_ai.billing.ledger import SYSTEM_ACTOR, CreditLedger, InMemoryCreditLedger, LedgerChange
from ddi_ai.billing.plans import Plan, load_plans
from ddi_ai.security.audit import AuditEntry, AuditLog, InMemoryAuditStore
from ddi_ai.security.crypto import Envelope, aad, blind_index

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.security.anomaly import AnomalyDetector

__all__ = [
    "ACTION_EVENT_FAILED",
    "ACTION_NO_CHANGE",
    "ACTION_PAYMENT",
    "ACTION_REJECTED",
    "ACTION_REVERSED",
    "ACTION_SUBSCRIPTION",
    "ACTION_UNMATCHED",
    "DEFAULT_TOLERANCE_S",
    "HANDLED_EVENT_TYPES",
    "MAX_RETRIES",
    "PAYLOAD_KEY_CATEGORY",
    "PROCESS_TASK_NAME",
    "PROVIDER_ID_KEY_CATEGORY",
    "RETRY_COUNTDOWNS_S",
    "SIGNATURE_HEADER",
    "Ack",
    "BillingTransaction",
    "InMemoryWebhookStore",
    "IncomingEvent",
    "ProcessResult",
    "PurchaseDetails",
    "ReviewItem",
    "SignatureError",
    "SqlWebhookStore",
    "StoreUnavailable",
    "StoredEvent",
    "SubscriptionState",
    "WebhookService",
    "WebhookStore",
    "celery_enqueue",
    "compute_signature",
    "event_aad",
    "parse_event",
    "signature_header",
    "verify_signature",
]

log = logging.getLogger(__name__)

SIGNATURE_HEADER = "Stripe-Signature"
SIGNATURE_SCHEME = "v1"
DEFAULT_TOLERANCE_S = 300
MAX_HEADER_LENGTH = 8192
MAX_SIGNATURES = 16

PAYLOAD_KEY_CATEGORY = "billing"  # webhook_events.payload_ct
PROVIDER_ID_KEY_CATEGORY = "payment"  # purchases.customer_ct / subscription_ct (see ddi_ai.db.tables.Purchase)

PROCESS_TASK_NAME = "billing.process_event"
MAX_RETRIES = 5
# Countdown before each retry; 54 s in total, so all retries run within 60 s of receipt (Req 28.10).
RETRY_COUNTDOWNS_S: tuple[int, ...] = (2, 4, 8, 16, 24)

CHECKOUT_COMPLETED = "checkout.session.completed"
CHECKOUT_ASYNC_SUCCEEDED = "checkout.session.async_payment_succeeded"
INVOICE_PAID = "invoice.paid"
SUBSCRIPTION_UPDATED = "customer.subscription.updated"
SUBSCRIPTION_DELETED = "customer.subscription.deleted"
CHARGE_REFUNDED = "charge.refunded"
DISPUTE_CREATED = "charge.dispute.created"
HANDLED_EVENT_TYPES: frozenset[str] = frozenset(
    {
        CHECKOUT_COMPLETED,
        CHECKOUT_ASYNC_SUCCEEDED,
        INVOICE_PAID,
        SUBSCRIPTION_UPDATED,
        SUBSCRIPTION_DELETED,
        CHARGE_REFUNDED,
        DISPUTE_CREATED,
    }
)

ACTION_REJECTED = "billing.webhook_rejected"
ACTION_EVENT_FAILED = "billing.webhook_failed"
ACTION_PAYMENT = "billing.payment_succeeded"
ACTION_SUBSCRIPTION = "billing.subscription_changed"
ACTION_REVERSED = "billing.payment_reversed"
ACTION_UNMATCHED = "billing.event_unmatched"
ACTION_NO_CHANGE = "billing.event_no_change"

PAID_SESSION_STATUSES = ("paid", "no_payment_required")
REVERSED_PURCHASE_STATUSES = ("refunded", "disputed")
# Subscription statuses that may start access / keep the existing window.
GRANTING_SUBSCRIPTION_STATUSES = ("active", "trialing")
KEEPING_SUBSCRIPTION_STATUSES = ("past_due",)

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)  # last_event_created of a row no state event has touched yet

_EVENT_ID_RE = re.compile(r"[A-Za-z0-9_]{1,255}")
_EVENT_TYPE_RE = re.compile(r"[a-z0-9_.]{1,128}")
_TOKEN_RE = re.compile(r"[A-Za-z0-9._-]{1,128}")
_STATUS_RE = re.compile(r"[a-z_]{1,32}")

Outcome = Literal["applied", "no_change", "unmatched", "ignored", "already_processed", "not_found"]


def _utc_now() -> datetime:
    return datetime.now(UTC)


# --- signature verification ------------------------------------------------------------


class SignatureError(Exception):
    """The event was rejected before storage. ``reason`` goes into the Audit_Log."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _secret_text(value: object) -> str:
    if value is not None and hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    if isinstance(value, bytes):
        return value.decode("utf-8")
    if isinstance(value, str):
        return value
    return ""


def compute_signature(secret: str, timestamp: int, payload: bytes) -> str:
    """Hex ``HMAC-SHA256(secret, "<timestamp>.<payload>")`` (Stripe ``v1`` scheme)."""
    signed = str(timestamp).encode("ascii") + b"." + payload
    return hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()


def signature_header(secret: str, payload: bytes, timestamp: int) -> str:
    """A ``Stripe-Signature`` header value for ``payload`` (tests and the fake provider)."""
    return f"t={timestamp},{SIGNATURE_SCHEME}={compute_signature(secret, timestamp, payload)}"


def verify_signature(payload: bytes, header: str | None, secret: str, *, tolerance_s: int, now: float) -> int:
    """Check the header against ``payload``; return its timestamp or raise :class:`SignatureError`."""
    if not header:
        raise SignatureError("missing_signature")
    if not isinstance(header, str) or len(header) > MAX_HEADER_LENGTH:
        raise SignatureError("malformed_signature")
    timestamp: int | None = None
    candidates: list[str] = []
    for part in header.split(","):
        key, sep, value = part.strip().partition("=")
        if not sep:
            continue
        value = value.strip()
        if key == "t" and timestamp is None:
            if not (value.isascii() and value.isdigit()) or len(value) > 12:
                raise SignatureError("malformed_signature")
            timestamp = int(value)
        elif key == SIGNATURE_SCHEME:
            candidates.append(value)
    if timestamp is None or not candidates or len(candidates) > MAX_SIGNATURES:
        raise SignatureError("malformed_signature")
    expected = compute_signature(secret, timestamp, payload).encode("ascii")
    matched = False
    for candidate in candidates:
        # Check every candidate so timing does not depend on which one matched.
        matched |= hmac.compare_digest(expected, candidate.encode("utf-8"))
    if not matched:
        raise SignatureError("signature_mismatch")
    if abs(now - timestamp) > tolerance_s:
        raise SignatureError("timestamp_outside_tolerance")
    return timestamp


# --- events ------------------------------------------------------------------------------


@dataclass(frozen=True)
class IncomingEvent:
    """The stored columns of a verified event."""

    event_id: str
    type: str
    created: datetime


def _ts(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _load_json(payload: bytes) -> Any:
    try:
        return json.loads(payload)
    except (ValueError, RecursionError):
        return None


def parse_event(payload: bytes) -> tuple[IncomingEvent, dict[str, Any]]:
    """Event id, type and creation time of a verified body, or :class:`SignatureError` ``invalid_payload``."""
    data = _load_json(payload)
    if not isinstance(data, dict):
        raise SignatureError("invalid_payload")
    event_id, event_type, created = data.get("id"), data.get("type"), _ts(data.get("created"))
    if not isinstance(event_id, str) or not _EVENT_ID_RE.fullmatch(event_id):
        raise SignatureError("invalid_payload")
    if not isinstance(event_type, str) or not _EVENT_TYPE_RE.fullmatch(event_type) or created is None:
        raise SignatureError("invalid_payload")
    return IncomingEvent(event_id=event_id, type=event_type, created=created), data


def _claimed_event_id(payload: bytes) -> str | None:
    """Event id of a rejected body, only if it is well formed (it is unverified)."""
    data = _load_json(payload)
    event_id = data.get("id") if isinstance(data, dict) else None
    return event_id if isinstance(event_id, str) and _EVENT_ID_RE.fullmatch(event_id) else None


def event_aad(event_id: str) -> bytes:
    return aad("webhook_events", "payload_ct", event_id)


@dataclass(frozen=True)
class Ack:
    """Response to the Payment_Provider."""

    status_code: int
    error: str | None = None
    event_id: str | None = None
    duplicate: bool = False

    def body(self) -> dict[str, Any]:
        return {"received": True} if self.status_code == 200 else {"error": self.error}


@dataclass(frozen=True)
class ProcessResult:
    event_id: str
    outcome: Outcome
    user_id: str | None = None


# --- stored values ---------------------------------------------------------------------


@dataclass(frozen=True)
class StoredEvent:
    """One ``webhook_events`` row."""

    event_id: str
    type: str
    created: datetime
    payload_ct: bytes
    processed_at: datetime | None = None
    attempts: int = 0
    last_error: str | None = None


@dataclass(frozen=True)
class SubscriptionState:
    """One ``subscriptions`` row. ``id`` is the id of the purchase that started it."""

    id: uuid.UUID
    user_id: uuid.UUID
    stripe_sub_hmac: str
    plan_id: str
    status: str
    current_period_end: datetime | None
    cancel_at_period_end: bool
    last_event_created: datetime


@dataclass(frozen=True)
class PurchaseDetails:
    """``purchases`` columns not on :class:`PurchaseRecord` (in-memory store only)."""

    customer_ct: bytes | None = None
    subscription_ct: bytes | None = None
    credits_granted: int = 0


@dataclass(frozen=True)
class ReviewItem:
    """One ``billing_review`` row (Req 9.10)."""

    event_id: str
    unmatched_ref: str
    created_at: datetime


class StoreUnavailable(Exception):
    """The store cannot be reached (in-memory outage simulation)."""


# --- store protocols ----------------------------------------------------------------------


class BillingTransaction(Protocol):
    """Everything :meth:`WebhookService.process` changes, inside one transaction."""

    async def lock_event(self, event_id: str) -> StoredEvent | None: ...

    async def mark_processed(self, event_id: str, at: datetime) -> None: ...

    async def get_purchase(self, purchase_id: uuid.UUID) -> PurchaseRecord | None: ...

    async def update_purchase(
        self,
        purchase_id: uuid.UUID,
        *,
        status: str | None = None,
        customer_ct: bytes | None = None,
        subscription_ct: bytes | None = None,
        add_credits: int = 0,
    ) -> None: ...

    async def get_subscription(self, stripe_sub_hmac: str) -> SubscriptionState | None: ...

    async def create_subscription(self, state: SubscriptionState) -> SubscriptionState | None:
        """Insert ``state`` unless a row with its id or index exists; return the row for its index."""
        ...

    async def save_subscription(self, state: SubscriptionState) -> None: ...

    async def source_entitlements(
        self, user_id: uuid.UUID, source: EntitlementSourceKind, source_ref: uuid.UUID
    ) -> list[EntitlementRecord]: ...

    async def grant_entitlement(
        self,
        user_id: uuid.UUID,
        scope: Scope,
        *,
        source: EntitlementSourceKind,
        source_ref: uuid.UUID,
        valid_from: datetime | None = None,
        valid_until: datetime | None = None,
    ) -> EntitlementChange: ...

    async def revoke_source(
        self, user_id: uuid.UUID, source: EntitlementSourceKind, source_ref: uuid.UUID
    ) -> list[EntitlementChange]: ...

    async def grant_credits(
        self, user_id: uuid.UUID, amount: int, *, purchase_id: uuid.UUID, reason: str
    ) -> LedgerChange: ...

    async def reverse_credits(self, user_id: uuid.UUID, purchase_id: uuid.UUID, *, reason: str) -> LedgerChange: ...

    async def add_review(self, event_id: str, unmatched_ref: str) -> None: ...

    async def audit(self, entry: AuditEntry) -> None: ...


class WebhookStore(Protocol):
    async def insert_event(self, event: IncomingEvent, payload_ct: bytes) -> bool:
        """Durably record the event (``ON CONFLICT DO NOTHING``); ``True`` if it was new."""
        ...

    async def audit(self, entry: AuditEntry) -> None:
        """Append an Audit_Log entry in its own transaction."""
        ...

    async def record_failure(self, event_id: str, error: str, entry: AuditEntry) -> None:
        """Count a failed processing attempt and audit it, in its own transaction."""
        ...

    def transaction(self) -> AbstractAsyncContextManager[BillingTransaction]: ...


# --- helpers for event objects ----------------------------------------------------------------


def _meta(obj: object) -> Mapping[str, Any]:
    meta = obj.get("metadata") if isinstance(obj, Mapping) else None
    return meta if isinstance(meta, Mapping) else {}


def _ref_id(value: object) -> str | None:
    """A provider id given as a string or as an expanded object."""
    if isinstance(value, Mapping):
        value = value.get("id")
    return value if isinstance(value, str) and value else None


def _parse_uuid(value: object) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _token(value: object) -> str:
    """A Platform-side reference that is safe to audit and store (no emails, bounded)."""
    return value if isinstance(value, str) and _TOKEN_RE.fullmatch(value) else "invalid"


def _uuid_ref(value: object) -> str:
    parsed = _parse_uuid(value)
    return "invalid" if parsed is None else str(parsed)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _list(value: object, key: str = "data") -> list[Mapping[str, Any]]:
    data = value.get(key) if isinstance(value, Mapping) else None
    return [item for item in data if isinstance(item, Mapping)] if isinstance(data, list) else []


def _subscription_period_end(obj: Mapping[str, Any]) -> datetime | None:
    """``current_period_end`` (top level before API 2025-03-31, on the items after)."""
    end = _ts(obj.get("current_period_end"))
    if end is not None:
        return end
    ends = [e for e in (_ts(item.get("current_period_end")) for item in _list(obj.get("items"))) if e]
    return max(ends) if ends else None


def _invoice_period_end(invoice: Mapping[str, Any]) -> datetime | None:
    """Latest line-item period end (the invoice's own ``period_end`` is the previous period)."""
    ends = []
    for line in _list(invoice.get("lines")):
        period = line.get("period")
        end = _ts(period.get("end")) if isinstance(period, Mapping) else None
        if end is not None:
            ends.append(end)
    return max(ends) if ends else None


def _first_meta(candidates: Iterable[object]) -> Mapping[str, Any]:
    metas = [_meta(c) for c in candidates]
    for meta in metas:
        if meta.get("purchase_id"):
            return meta
    return next((m for m in metas if m), {})


def _invoice_subscription(invoice: Mapping[str, Any]) -> tuple[str | None, Mapping[str, Any]]:
    """Subscription id and its metadata from an invoice (old and new API shapes)."""
    details = invoice.get("subscription_details")
    parent = invoice.get("parent")
    parent_details = parent.get("subscription_details") if isinstance(parent, Mapping) else None
    sub_id = _ref_id(invoice.get("subscription"))
    if sub_id is None and isinstance(parent_details, Mapping):
        sub_id = _ref_id(parent_details.get("subscription"))
    candidates: list[object] = [details, parent_details, invoice.get("subscription")]
    candidates.extend(_list(invoice.get("lines")))
    return sub_id, _first_meta(candidates)


def _subscription_scopes(plan: Plan) -> tuple[Scope, ...]:
    return (Scope.all_catalogue(),) + ((Scope.program_builder(),) if plan.credits else ())


# --- the service ------------------------------------------------------------------------------


@dataclass
class _EventContext:
    tx: BillingTransaction
    event: StoredEvent
    obj: Mapping[str, Any]
    now: datetime

    async def record(self, action: str, outcome: str, user_id: object | None, **details: Any) -> None:
        await self.tx.audit(
            AuditEntry(
                action=action,
                outcome=outcome,  # type: ignore[arg-type]
                actor_id=SYSTEM_ACTOR,
                target_id=None if user_id is None else str(user_id),
                details={"event_id": self.event.event_id, "event_type": self.event.type, **details},
                ts=self.now,
            )
        )

    def result(self, outcome: Outcome, user_id: object | None = None) -> ProcessResult:
        return ProcessResult(self.event.event_id, outcome, None if user_id is None else str(user_id))

    async def unmatched(self, ref: str, user_id: object | None = None) -> ProcessResult:
        """No Entitlement or Credit change; list for Admin review (Req 9.10)."""
        await self.tx.add_review(self.event.event_id, ref)
        await self.record(ACTION_UNMATCHED, "failure", user_id, unmatched_ref=ref)
        return self.result("unmatched", user_id)

    async def no_change(self, reason: str, user_id: object | None, **details: Any) -> ProcessResult:
        await self.record(ACTION_NO_CHANGE, "success", user_id, reason=reason, **details)
        return self.result("no_change", user_id)


def _snapshots(changes: Iterable[EntitlementChange]) -> list[dict[str, Any]]:
    return [c.after.snapshot() for c in changes if c.changed]


class WebhookService:
    """Receives and processes Payment_Provider events (rules in the module docstring)."""

    def __init__(
        self,
        *,
        store: WebhookStore,
        envelope: Envelope,
        webhook_secret: object,
        plans: Iterable[Plan],
        index_key: object | None = None,
        tolerance_s: int = DEFAULT_TOLERANCE_S,
        enqueue: Callable[[str], object] | None = None,
        alert: Callable[[str, str], object] | None = None,
        clock: Callable[[], datetime] = _utc_now,
        payload_category: str = PAYLOAD_KEY_CATEGORY,
        provider_id_category: str = PROVIDER_ID_KEY_CATEGORY,
        detector: AnomalyDetector | None = None,
    ) -> None:
        secret = _secret_text(webhook_secret)
        if not secret:
            raise ValueError("STRIPE_WEBHOOK_SECRET is not set")
        if isinstance(tolerance_s, bool) or not isinstance(tolerance_s, int) or tolerance_s <= 0:
            raise ValueError("tolerance_s must be a positive whole number of seconds")
        self._secret = secret
        self.store = store
        self.envelope = envelope
        self._plans = {p.id: p for p in plans}
        self._index_key = index_key
        self.tolerance_s = tolerance_s
        self.enqueue = enqueue
        self.alert = alert
        self.detector = detector  # signature-failure counter (Req 23.1); optional
        self.clock = clock
        self.payload_category = payload_category
        self.provider_id_category = provider_id_category
        self._handlers: dict[str, Callable[[_EventContext], Awaitable[ProcessResult]]] = {
            CHECKOUT_COMPLETED: self._on_checkout,
            CHECKOUT_ASYNC_SUCCEEDED: self._on_checkout,
            INVOICE_PAID: self._on_invoice_paid,
            SUBSCRIPTION_UPDATED: self._on_subscription_updated,
            SUBSCRIPTION_DELETED: self._on_subscription_deleted,
            CHARGE_REFUNDED: self._on_refund,
            DISPUTE_CREATED: self._on_dispute,
        }

    def __repr__(self) -> str:  # never show the secret
        return f"WebhookService(tolerance_s={self.tolerance_s}, plans={len(self._plans)})"

    @classmethod
    def from_config(
        cls,
        cfg: Any,
        *,
        store: WebhookStore,
        envelope: Envelope,
        enqueue: Callable[[str], object] | None = None,
        alert: Callable[[str, str], object] | None = None,
        detector: AnomalyDetector | None = None,
    ) -> WebhookService:
        valid, _rejected = load_plans(cfg)  # rejected entries are logged by the checkout service
        return cls(
            store=store,
            envelope=envelope,
            webhook_secret=cfg.secrets.stripe_webhook_secret,
            plans=valid,
            index_key=cfg.secrets.ddi_index_key,
            tolerance_s=cfg.billing.webhook_tolerance_s,
            enqueue=enqueue,
            alert=alert,
            detector=detector,
        )

    # -- receipt -----------------------------------------------------------------------

    def _note_signature_failure(self, now: datetime) -> None:
        """Count one rejected signature for anomaly detection. Never raises."""
        if self.detector is None:
            return
        try:
            self.detector.record_webhook_signature_failure(at=now)
        except Exception as exc:  # noqa: BLE001 - detection must not change the 400 answer
            log.warning("webhook signature failure not counted (%s)", type(exc).__name__)

    async def receive(self, raw: bytes | str, sig_header: str | None) -> Ack:
        """Verify, durably store and enqueue an event (Req 9.1, 28.4)."""
        payload = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
        now = self.clock()
        try:
            verify_signature(payload, sig_header, self._secret, tolerance_s=self.tolerance_s, now=now.timestamp())
            event, _ = parse_event(payload)
        except SignatureError as exc:
            if exc.reason != "invalid_payload":
                self._note_signature_failure(now)
            await self._audit_rejection(payload, exc.reason, now)
            error = "invalid_payload" if exc.reason == "invalid_payload" else "invalid_signature"
            return Ack(400, error=error)
        try:
            payload_ct = self.envelope.encrypt(self.payload_category, payload, event_aad(event.event_id))
            inserted = await self.store.insert_event(event, payload_ct)
        except Exception as exc:  # anything that prevents a durable record
            log.error("webhook event %s could not be stored: %s", event.event_id, type(exc).__name__)
            return Ack(500, error="storage_unavailable", event_id=event.event_id)
        await self._enqueue(event.event_id)
        return Ack(200, event_id=event.event_id, duplicate=not inserted)

    async def _audit_rejection(self, payload: bytes, reason: str, now: datetime) -> None:
        entry = AuditEntry(
            action=ACTION_REJECTED,
            outcome="failure",
            details={"event_id": _claimed_event_id(payload), "reason": reason},
            ts=now,
        )
        try:
            await self.store.audit(entry)
        except Exception as exc:
            log.error("webhook rejection could not be audited: %s", type(exc).__name__)

    async def _enqueue(self, event_id: str) -> None:
        if self.enqueue is None:
            return
        try:
            result = self.enqueue(event_id)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:  # the event is stored; a redelivery or sweep re-queues it
            log.warning("webhook event %s could not be queued: %s", event_id, type(exc).__name__)

    # -- processing ----------------------------------------------------------------------

    async def process(self, event_id: str, *, final_attempt: bool = False) -> ProcessResult:
        """Apply a stored event at most once (Req 9.2-9.5, 9.7, 9.9, 9.10).

        Raises on failure after rolling back and recording the attempt, so the
        caller (the Celery task) can retry.
        """
        if not isinstance(event_id, str) or not _EVENT_ID_RE.fullmatch(event_id):
            return ProcessResult(str(event_id)[:255], "not_found")
        try:
            async with self.store.transaction() as tx:
                return await self._process_in(tx, event_id)
        except Exception as exc:
            await self._record_failure(event_id, exc, final_attempt=final_attempt)
            raise

    async def _process_in(self, tx: BillingTransaction, event_id: str) -> ProcessResult:
        event = await tx.lock_event(event_id)
        if event is None:
            return ProcessResult(event_id, "not_found")
        if event.processed_at is not None:
            return ProcessResult(event_id, "already_processed")
        now = self.clock()
        handler = self._handlers.get(event.type)
        if handler is None:
            result = ProcessResult(event_id, "ignored")
        else:
            payload = json.loads(self.envelope.decrypt(self.payload_category, event.payload_ct, event_aad(event_id)))
            data = payload.get("data") if isinstance(payload, Mapping) else None
            obj = data.get("object") if isinstance(data, Mapping) else None
            ctx = _EventContext(tx=tx, event=event, obj=obj if isinstance(obj, Mapping) else {}, now=now)
            result = await handler(ctx) if isinstance(obj, Mapping) else await ctx.unmatched("object:missing")
        await tx.mark_processed(event_id, now)
        return result

    async def _record_failure(self, event_id: str, exc: Exception, *, final_attempt: bool) -> None:
        error = type(exc).__name__  # no message: it can carry provider data
        log.warning("webhook event %s processing failed: %s", event_id, error)
        entry = AuditEntry(
            action=ACTION_EVENT_FAILED,
            outcome="failure",
            actor_id=SYSTEM_ACTOR,
            details={"event_id": event_id, "error": error, "final_attempt": final_attempt},
            ts=self.clock(),
        )
        try:
            await self.store.record_failure(event_id, error, entry)
        except Exception as inner:
            log.error("webhook failure for %s could not be recorded: %s", event_id, type(inner).__name__)
        if final_attempt and self.alert is not None:
            try:
                result = self.alert(event_id, error)
                if inspect.isawaitable(result):
                    await result
            except Exception as inner:
                log.error("webhook failure alert for %s failed: %s", event_id, type(inner).__name__)

    # -- matching -----------------------------------------------------------------------

    def _plan_for(self, purchase_or_sub_plan_id: str, plan_type: str | None = None) -> Plan | None:
        plan = self._plans.get(purchase_or_sub_plan_id)
        if plan is None or (plan_type is not None and plan.type != plan_type):
            return None
        return plan

    async def _purchase_from_meta(
        self, ctx: _EventContext, meta: Mapping[str, Any], *, fallback_id: object = None
    ) -> tuple[PurchaseRecord, Plan] | str:
        """The purchase and Plan named by checkout metadata, or the unmatched reference."""
        raw = meta.get("purchase_id") or fallback_id
        if raw is None:
            return "purchase:missing"
        purchase_id = _parse_uuid(raw)
        if purchase_id is None:
            return "purchase:invalid"
        purchase = await ctx.tx.get_purchase(purchase_id)
        if purchase is None:
            return f"purchase:{purchase_id}"
        meta_user = meta.get("user_id")
        if meta_user is not None and _parse_uuid(meta_user) != purchase.user_id:
            return f"user:{_uuid_ref(meta_user)}"
        meta_plan = meta.get("plan_id")
        if meta_plan is not None and meta_plan != purchase.plan_id:
            return f"plan:{_token(meta_plan)}"
        plan = self._plan_for(purchase.plan_id, purchase.plan_type)
        if plan is None:
            return f"plan:{_token(purchase.plan_id)}"
        return purchase, plan

    def _sub_index(self, subscription_id: str) -> str:
        # blind_index casefolds; provider ids differing only by case do not occur in practice.
        return blind_index(subscription_id, self._index_key)

    async def _subscription(
        self,
        ctx: _EventContext,
        subscription_id: str,
        meta: Mapping[str, Any],
        purchase: PurchaseRecord | None = None,
    ) -> SubscriptionState | str:
        """The ``subscriptions`` row, created from the starting purchase if missing."""
        index = self._sub_index(subscription_id)
        existing = await ctx.tx.get_subscription(index)
        if existing is not None:
            return existing
        if purchase is None:
            found = await self._purchase_from_meta(ctx, meta)
            if isinstance(found, str):
                return found
            purchase, plan = found
            if plan.type != "subscription":
                return f"plan:{_token(plan.id)}"
        created = await ctx.tx.create_subscription(
            SubscriptionState(
                id=purchase.id,
                user_id=purchase.user_id,
                stripe_sub_hmac=index,
                plan_id=purchase.plan_id,
                status="incomplete",
                current_period_end=None,
                cancel_at_period_end=False,
                last_event_created=EPOCH,
            )
        )
        return created if created is not None else "subscription:conflict"

    def _encrypt_id(self, column: str, purchase_id: uuid.UUID, value: str | None) -> bytes | None:
        if value is None:
            return None
        return self.envelope.encrypt(self.provider_id_category, value, aad("purchases", column, purchase_id))

    async def _set_window(
        self, ctx: _EventContext, sub: SubscriptionState, plan: Plan, end: datetime, *, create: bool
    ) -> list[EntitlementChange]:
        """Move the subscription Entitlements' window end to ``end`` (creating them if ``create``)."""
        existing: dict[Scope, EntitlementRecord] = {}
        for record in await ctx.tx.source_entitlements(sub.user_id, "subscription", sub.id):
            existing.setdefault(record.scope, record)
        changes: list[EntitlementChange] = []
        for scope in _subscription_scopes(plan):
            record = existing.get(scope)
            if record is None:
                if create and end > ctx.now:
                    changes.append(
                        await ctx.tx.grant_entitlement(
                            sub.user_id, scope, source="subscription", source_ref=sub.id, valid_until=end
                        )
                    )
                continue
            if record.status == "revoked" or end <= record.valid_from or end == record.valid_until:
                continue
            changes.append(
                await ctx.tx.grant_entitlement(
                    sub.user_id,
                    scope,
                    source="subscription",
                    source_ref=sub.id,
                    valid_from=record.valid_from,
                    valid_until=end,
                )
            )
        return [c for c in changes if c.changed]

    # -- handlers ------------------------------------------------------------------------

    async def _on_checkout(self, ctx: _EventContext) -> ProcessResult:
        session = ctx.obj
        found = await self._purchase_from_meta(ctx, _meta(session), fallback_id=session.get("client_reference_id"))
        if isinstance(found, str):
            return await ctx.unmatched(found)
        purchase, plan = found
        user = purchase.user_id
        if session.get("payment_status") not in PAID_SESSION_STATUSES:
            return await ctx.no_change("payment_not_completed", user, purchase_id=str(purchase.id))
        if purchase.status in REVERSED_PURCHASE_STATUSES:
            return await ctx.no_change(f"purchase_{purchase.status}", user, purchase_id=str(purchase.id))
        customer_id = _ref_id(session.get("customer"))
        subscription_id = _ref_id(session.get("subscription"))
        first_payment = purchase.status != "paid"
        changes: list[EntitlementChange] = []
        ledger: LedgerChange | None = None
        credits = 0

        if plan.type == "subscription":
            if subscription_id is None:
                return await ctx.unmatched("subscription:missing", user)
            sub = await self._subscription(ctx, subscription_id, _meta(session), purchase)
            if isinstance(sub, str):
                return await ctx.unmatched(sub, user)
        elif plan.type == "course":
            assert plan.course_slug is not None  # load_plans requires it
            changes.append(
                await ctx.tx.grant_entitlement(
                    user, Scope.course(plan.course_slug), source="purchase", source_ref=purchase.id
                )
            )
        else:  # credit_pack
            changes.append(
                await ctx.tx.grant_entitlement(user, Scope.program_builder(), source="purchase", source_ref=purchase.id)
            )
            if first_payment and plan.credits:
                ledger = await ctx.tx.grant_credits(
                    user, plan.credits, purchase_id=purchase.id, reason="credit pack purchase"
                )
                credits = plan.credits

        await ctx.tx.update_purchase(
            purchase.id,
            status="paid",
            customer_ct=self._encrypt_id("customer_ct", purchase.id, customer_id),
            subscription_ct=self._encrypt_id("subscription_ct", purchase.id, subscription_id),
            add_credits=credits,
        )
        await ctx.record(
            ACTION_PAYMENT,
            "success",
            user,
            purchase_id=str(purchase.id),
            plan_id=plan.id,
            plan_type=plan.type,
            previous_status=purchase.status,
            status="paid",
            entitlements=_snapshots(changes),
            credits_granted=credits,
            balance=None if ledger is None else ledger.balance,
        )
        return ctx.result("applied", user)

    async def _on_invoice_paid(self, ctx: _EventContext) -> ProcessResult:
        invoice = ctx.obj
        subscription_id, meta = _invoice_subscription(invoice)
        if subscription_id is None:
            return await ctx.no_change("not_a_subscription_invoice", None)
        sub = await self._subscription(ctx, subscription_id, meta)
        if isinstance(sub, str):
            return await ctx.unmatched(sub)
        plan = self._plan_for(sub.plan_id, "subscription")
        if plan is None:
            return await ctx.unmatched(f"plan:{_token(sub.plan_id)}", sub.user_id)

        ledger: LedgerChange | None = None
        if plan.credits:
            # A paid invoice always earns its Credits, even when its state is stale.
            ledger = await ctx.tx.grant_credits(
                sub.user_id, plan.credits, purchase_id=sub.id, reason="subscription invoice paid"
            )
            await ctx.tx.update_purchase(sub.id, add_credits=plan.credits)

        stale = ctx.event.created < sub.last_event_created
        changes: list[EntitlementChange] = []
        if not stale:
            ends = [e for e in (sub.current_period_end, _invoice_period_end(invoice)) if e is not None]
            end = max(ends) if ends else None
            sub = replace(sub, status="active", current_period_end=end, last_event_created=ctx.event.created)
            await ctx.tx.save_subscription(sub)
            if end is not None:
                changes = await self._set_window(ctx, sub, plan, end, create=True)
        await ctx.record(
            ACTION_PAYMENT,
            "success",
            sub.user_id,
            subscription_ref=str(sub.id),
            plan_id=plan.id,
            plan_type=plan.type,
            stale_state=stale,
            current_period_end=_iso(sub.current_period_end),
            entitlements=_snapshots(changes),
            credits_granted=plan.credits or 0,
            balance=None if ledger is None else ledger.balance,
        )
        return ctx.result("applied", sub.user_id)

    async def _on_subscription_updated(self, ctx: _EventContext) -> ProcessResult:
        return await self._on_subscription(ctx, deleted=False)

    async def _on_subscription_deleted(self, ctx: _EventContext) -> ProcessResult:
        return await self._on_subscription(ctx, deleted=True)

    async def _on_subscription(self, ctx: _EventContext, *, deleted: bool) -> ProcessResult:
        obj = ctx.obj
        subscription_id = _ref_id(obj.get("id"))
        if subscription_id is None:
            return await ctx.unmatched("subscription:missing")
        sub = await self._subscription(ctx, subscription_id, _meta(obj))
        if isinstance(sub, str):
            return await ctx.unmatched(sub)
        plan = self._plan_for(sub.plan_id, "subscription")
        if plan is None:
            return await ctx.unmatched(f"plan:{_token(sub.plan_id)}", sub.user_id)
        if ctx.event.created < sub.last_event_created:  # Req 9.7
            return await ctx.no_change(
                "stale_subscription_event",
                sub.user_id,
                subscription_ref=str(sub.id),
                last_event_created=_iso(sub.last_event_created),
            )

        raw_status = obj.get("status")
        status = "canceled" if deleted else (
            raw_status if isinstance(raw_status, str) and _STATUS_RE.fullmatch(raw_status) else sub.status
        )
        period_end = _subscription_period_end(obj) or sub.current_period_end
        updated = replace(
            sub,
            status=status,
            current_period_end=period_end,
            cancel_at_period_end=obj.get("cancel_at_period_end") is True,
            last_event_created=ctx.event.created,
        )
        await ctx.tx.save_subscription(updated)

        if deleted:  # keep access until the period end (Req 9.4)
            end, create = period_end or ctx.now, False
        elif status in GRANTING_SUBSCRIPTION_STATUSES:
            end, create = period_end, True
        elif status in KEEPING_SUBSCRIPTION_STATUSES:
            end, create = period_end, False
        else:  # incomplete, incomplete_expired, unpaid, paused, canceled: access ends now
            end, create = ctx.now, False
        changes = await self._set_window(ctx, updated, plan, end, create=create) if end is not None else []
        access_ends = max((c.after.valid_until for c in changes if c.after.valid_until), default=end)
        await ctx.record(
            ACTION_SUBSCRIPTION,
            "success",
            sub.user_id,
            subscription_ref=str(sub.id),
            previous_status=sub.status,
            status=status,
            cancel_at_period_end=updated.cancel_at_period_end,
            current_period_end=_iso(period_end),
            access_ends=_iso(access_ends),
            entitlements=_snapshots(changes),
        )
        return ctx.result("applied", sub.user_id)

    async def _on_refund(self, ctx: _EventContext) -> ProcessResult:
        charge = ctx.obj
        found = await self._purchase_from_meta(ctx, _meta(charge))
        if isinstance(found, str):
            return await ctx.unmatched(found)
        purchase, _plan = found
        amount, refunded = _int(charge.get("amount")), _int(charge.get("amount_refunded"))
        full = charge.get("refunded") is True or (
            amount is not None and amount > 0 and refunded is not None and refunded >= amount
        )
        if not full:
            return await ctx.no_change(
                "partial_refund", purchase.user_id, purchase_id=str(purchase.id),
                amount=amount, amount_refunded=refunded,
            )
        return await self._reverse(ctx, purchase, "refunded")

    async def _on_dispute(self, ctx: _EventContext) -> ProcessResult:
        dispute = ctx.obj
        meta = _first_meta([dispute, dispute.get("charge"), dispute.get("payment_intent")])
        found = await self._purchase_from_meta(ctx, meta)
        if isinstance(found, str):
            return await ctx.unmatched(found)
        return await self._reverse(ctx, found[0], "disputed")

    async def _reverse(self, ctx: _EventContext, purchase: PurchaseRecord, status: str) -> ProcessResult:
        """Revoke the purchase's Entitlements and reverse its undebited Credits (Req 9.5)."""
        user = purchase.user_id
        revoked = await ctx.tx.revoke_source(user, "purchase", purchase.id)
        if purchase.plan_type == "subscription":  # subscriptions.id is the starting purchase's id
            revoked += await ctx.tx.revoke_source(user, "subscription", purchase.id)
        reason = "full refund" if status == "refunded" else "chargeback opened"
        ledger = await ctx.tx.reverse_credits(user, purchase.id, reason=reason)
        new_status = purchase.status if purchase.status in REVERSED_PURCHASE_STATUSES else status
        await ctx.tx.update_purchase(purchase.id, status=new_status)
        await ctx.record(
            ACTION_REVERSED,
            "success",
            user,
            purchase_id=str(purchase.id),
            reversal=status,
            previous_status=purchase.status,
            status=new_status,
            revoked_entitlements=_snapshots(revoked),
            credits_reversed=ledger.reversed,
            balance=ledger.balance,
        )
        return ctx.result("applied", user)


def celery_enqueue(app: Any | None = None, task_name: str = PROCESS_TASK_NAME) -> Callable[[str], Awaitable[None]]:
    """``enqueue`` callback that sends ``billing.process_event`` to the Celery worker by name."""

    async def enqueue(event_id: str) -> None:
        celery = app
        if celery is None:
            from ddi_ai.workers.celery_app import app as default_app

            celery = default_app
        await asyncio.to_thread(celery.send_task, task_name, args=[event_id])

    return enqueue


# --- in-memory backend ---------------------------------------------------------------------


class _MemoryTx:
    """:class:`BillingTransaction` over :class:`InMemoryWebhookStore` (overlay applied at commit)."""

    def __init__(self, store: InMemoryWebhookStore) -> None:
        self._s = store
        self.purchases: dict[uuid.UUID, PurchaseRecord] = {}
        self.details: dict[uuid.UUID, PurchaseDetails] = {}
        self.subscriptions: dict[str, SubscriptionState] = {}  # by stripe_sub_hmac
        self.processed: dict[str, datetime] = {}
        self.reviews: dict[str, ReviewItem] = {}
        self.entries: list[AuditEntry] = []

    async def lock_event(self, event_id: str) -> StoredEvent | None:
        event = self._s.events.get(event_id)
        if event is not None and event_id in self.processed:
            event = replace(event, processed_at=self.processed[event_id])
        return event

    async def mark_processed(self, event_id: str, at: datetime) -> None:
        if event_id in self._s.events:
            self.processed[event_id] = at

    async def get_purchase(self, purchase_id: uuid.UUID) -> PurchaseRecord | None:
        if purchase_id in self.purchases:
            return self.purchases[purchase_id]
        return await self._s.purchases.get(purchase_id)

    async def update_purchase(
        self,
        purchase_id: uuid.UUID,
        *,
        status: str | None = None,
        customer_ct: bytes | None = None,
        subscription_ct: bytes | None = None,
        add_credits: int = 0,
    ) -> None:
        record = await self.get_purchase(purchase_id)
        if record is None:
            return
        if status is not None:
            self.purchases[purchase_id] = replace(record, status=status)
        details = self.details.get(purchase_id) or self._s.purchase_details.get(purchase_id) or PurchaseDetails()
        self.details[purchase_id] = PurchaseDetails(
            customer_ct=customer_ct if customer_ct is not None else details.customer_ct,
            subscription_ct=subscription_ct if subscription_ct is not None else details.subscription_ct,
            credits_granted=details.credits_granted + add_credits,
        )

    async def get_subscription(self, stripe_sub_hmac: str) -> SubscriptionState | None:
        if stripe_sub_hmac in self.subscriptions:
            return self.subscriptions[stripe_sub_hmac]
        return self._s.subscription_by_index(stripe_sub_hmac)

    async def create_subscription(self, state: SubscriptionState) -> SubscriptionState | None:
        existing = await self.get_subscription(state.stripe_sub_hmac)
        if existing is not None:
            return existing
        taken = state.id in self._s.subscriptions or any(s.id == state.id for s in self.subscriptions.values())
        if taken:
            return None
        self.subscriptions[state.stripe_sub_hmac] = state
        return state

    async def save_subscription(self, state: SubscriptionState) -> None:
        self.subscriptions[state.stripe_sub_hmac] = state

    async def source_entitlements(
        self, user_id: uuid.UUID, source: EntitlementSourceKind, source_ref: uuid.UUID
    ) -> list[EntitlementRecord]:
        return [
            r for r in self._s.entitlements.entitlements(user_id) if r.source == source and r.source_ref == source_ref
        ]

    async def grant_entitlement(
        self,
        user_id: uuid.UUID,
        scope: Scope,
        *,
        source: EntitlementSourceKind,
        source_ref: uuid.UUID,
        valid_from: datetime | None = None,
        valid_until: datetime | None = None,
    ) -> EntitlementChange:
        return self._s.entitlements.grant(
            user_id, scope, source=source, source_ref=source_ref, valid_from=valid_from, valid_until=valid_until
        )

    async def revoke_source(
        self, user_id: uuid.UUID, source: EntitlementSourceKind, source_ref: uuid.UUID
    ) -> list[EntitlementChange]:
        return self._s.entitlements.revoke_source(user_id, source, source_ref)

    async def grant_credits(
        self, user_id: uuid.UUID, amount: int, *, purchase_id: uuid.UUID, reason: str
    ) -> LedgerChange:
        return self._s.ledger.grant(user_id, amount, actor_id=SYSTEM_ACTOR, purchase_id=purchase_id, reason=reason)

    async def reverse_credits(self, user_id: uuid.UUID, purchase_id: uuid.UUID, *, reason: str) -> LedgerChange:
        return self._s.ledger.reverse(user_id, purchase_id, actor_id=SYSTEM_ACTOR, reason=reason)

    async def add_review(self, event_id: str, unmatched_ref: str) -> None:
        self.reviews.setdefault(event_id, ReviewItem(event_id, unmatched_ref[:255], self._s.clock()))

    async def audit(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


class InMemoryWebhookStore:
    """:class:`WebhookStore` over the in-memory purchase, Entitlement, ledger and audit stores (tests).

    Transactions are serialised by one lock. Purchase, subscription, event,
    review and audit writes are buffered and applied at commit; Entitlement and
    ledger writes go to their stores directly and are restored on rollback (this
    reads those stores' private state, so nothing else may write to them during a
    transaction). Set ``unavailable = True`` to simulate a database outage.
    """

    def __init__(
        self,
        *,
        purchases: InMemoryPurchaseStore | None = None,
        entitlements: InMemoryEntitlementStore | None = None,
        ledger: InMemoryCreditLedger | None = None,
        audit: InMemoryAuditStore | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.purchases = purchases if purchases is not None else InMemoryPurchaseStore()
        self.entitlements = entitlements if entitlements is not None else InMemoryEntitlementStore(clock=clock)
        self.ledger = ledger if ledger is not None else InMemoryCreditLedger(clock=clock)
        self.audit_log = audit if audit is not None else InMemoryAuditStore()
        self.clock = clock
        self.unavailable = False
        self.events: dict[str, StoredEvent] = {}
        self.subscriptions: dict[uuid.UUID, SubscriptionState] = {}
        self.purchase_details: dict[uuid.UUID, PurchaseDetails] = {}
        self.reviews: dict[str, ReviewItem] = {}
        self._events_lock = threading.Lock()
        self._tx_lock = asyncio.Lock()

    def _check(self) -> None:
        if self.unavailable:
            raise StoreUnavailable("webhook store unavailable")

    def subscription_by_index(self, stripe_sub_hmac: str) -> SubscriptionState | None:
        return next((s for s in self.subscriptions.values() if s.stripe_sub_hmac == stripe_sub_hmac), None)

    async def insert_event(self, event: IncomingEvent, payload_ct: bytes) -> bool:
        self._check()
        with self._events_lock:
            if event.event_id in self.events:
                return False
            self.events[event.event_id] = StoredEvent(
                event_id=event.event_id, type=event.type, created=event.created, payload_ct=payload_ct
            )
            return True

    async def audit(self, entry: AuditEntry) -> None:
        self._check()
        await self.audit_log.append(entry)

    async def record_failure(self, event_id: str, error: str, entry: AuditEntry) -> None:
        self._check()
        with self._events_lock:
            event = self.events.get(event_id)
            if event is not None and event.processed_at is None:
                self.events[event_id] = replace(event, attempts=event.attempts + 1, last_error=error)
        await self.audit_log.append(entry)

    # Snapshot / restore of the stores written directly during a transaction.

    def _snapshot(self) -> tuple[Any, ...]:
        ents, led, aud = self.entitlements, self.ledger, self.audit_log
        with ents._lock:
            rows = dict(ents._rows)
        with led._lock:
            ledger = ({k: list(v) for k, v in led._entries.items()}, dict(led._available), led._next_id)
        return rows, ledger, (dict(aud._entries), aud._head)

    def _restore(self, snapshot: tuple[Any, ...]) -> None:
        rows, (entries, available, next_id), (audit_entries, audit_head) = snapshot
        ents, led, aud = self.entitlements, self.ledger, self.audit_log
        with ents._lock:
            ents._rows = rows
        with led._lock:
            led._entries, led._available, led._next_id = entries, available, next_id
        aud._entries, aud._head = audit_entries, audit_head

    async def _commit(self, tx: _MemoryTx) -> None:
        for entry in tx.entries:  # may fail; the caller restores the snapshot
            await self.audit_log.append(entry)
        with self.purchases._lock:
            self.purchases._rows.update(tx.purchases)
        self.purchase_details.update(tx.details)
        for state in tx.subscriptions.values():
            self.subscriptions[state.id] = state
        with self._events_lock:
            for event_id, at in tx.processed.items():
                self.events[event_id] = replace(self.events[event_id], processed_at=at)
        for event_id, item in tx.reviews.items():
            self.reviews.setdefault(event_id, item)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[BillingTransaction]:
        self._check()
        async with self._tx_lock:
            snapshot = self._snapshot()
            tx = _MemoryTx(self)
            try:
                yield tx
                self._check()
                await self._commit(tx)
            except BaseException:
                self._restore(snapshot)
                raise


# --- PostgreSQL backend ----------------------------------------------------------------------


def _tables() -> tuple[Any, Any, Any, Any]:
    from ddi_ai.db.tables import BillingReviewItem, Purchase, Subscription, WebhookEvent

    return WebhookEvent.__table__, Purchase.__table__, Subscription.__table__, BillingReviewItem.__table__


def _subscription_from_row(row: Mapping[str, Any]) -> SubscriptionState:
    return SubscriptionState(
        id=row["id"],
        user_id=row["user_id"],
        stripe_sub_hmac=row["stripe_sub_hmac"],
        plan_id=row["plan_id"],
        status=row["status"],
        current_period_end=row["current_period_end"],
        cancel_at_period_end=bool(row["cancel_at_period_end"]),
        last_event_created=row["last_event_created"],
    )


class _SqlTx:
    """:class:`BillingTransaction` in one ``AsyncSession`` transaction."""

    def __init__(self, session: Any, store: SqlWebhookStore) -> None:
        self._session = session
        self._ents = store.entitlement_store
        self._ledger = store.ledger
        self._audit = store.audit_log

    async def lock_event(self, event_id: str) -> StoredEvent | None:
        from sqlalchemy import select

        events, _, _, _ = _tables()
        row = (
            await self._session.execute(select(events).where(events.c.event_id == event_id).with_for_update())
        ).one_or_none()
        if row is None:
            return None
        m = row._mapping
        return StoredEvent(
            event_id=m["event_id"],
            type=m["type"],
            created=m["created"],
            payload_ct=bytes(m["payload_ct"]),
            processed_at=m["processed_at"],
            attempts=int(m["attempts"]),
            last_error=m["last_error"],
        )

    async def mark_processed(self, event_id: str, at: datetime) -> None:
        from sqlalchemy import update

        events, _, _, _ = _tables()
        await self._session.execute(update(events).where(events.c.event_id == event_id).values(processed_at=at))

    async def get_purchase(self, purchase_id: uuid.UUID) -> PurchaseRecord | None:
        from sqlalchemy import select

        _, purchases, _, _ = _tables()
        t = purchases
        row = (
            await self._session.execute(
                select(
                    t.c.id, t.c.user_id, t.c.plan_id, t.c.plan_type,
                    t.c.amount, t.c.currency, t.c.status, t.c.checkout_session_id,
                )
                .where(t.c.id == purchase_id)
                .with_for_update()
            )
        ).one_or_none()
        if row is None:
            return None
        m = row._mapping
        return PurchaseRecord(
            id=m["id"],
            user_id=m["user_id"],
            plan_id=m["plan_id"],
            plan_type=m["plan_type"],
            amount=m["amount"],
            currency=m["currency"],
            status=m["status"],
            checkout_session_id=m["checkout_session_id"],
        )

    async def update_purchase(
        self,
        purchase_id: uuid.UUID,
        *,
        status: str | None = None,
        customer_ct: bytes | None = None,
        subscription_ct: bytes | None = None,
        add_credits: int = 0,
    ) -> None:
        from sqlalchemy import func, update

        _, purchases, _, _ = _tables()
        values: dict[str, Any] = {}
        if status is not None:
            values["status"] = status
        if customer_ct is not None:
            values["customer_ct"] = customer_ct
        if subscription_ct is not None:
            values["subscription_ct"] = subscription_ct
        if add_credits:
            values["credits_granted"] = purchases.c.credits_granted + add_credits
        if not values:
            return
        await self._session.execute(
            update(purchases).where(purchases.c.id == purchase_id).values(updated_at=func.now(), **values)
        )

    async def get_subscription(self, stripe_sub_hmac: str) -> SubscriptionState | None:
        from sqlalchemy import select

        _, _, subs, _ = _tables()
        row = (
            await self._session.execute(
                select(subs).where(subs.c.stripe_sub_hmac == stripe_sub_hmac).with_for_update()
            )
        ).one_or_none()
        return None if row is None else _subscription_from_row(row._mapping)

    async def create_subscription(self, state: SubscriptionState) -> SubscriptionState | None:
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        _, _, subs, _ = _tables()
        await self._session.execute(
            pg_insert(subs)
            .values(
                id=state.id,
                user_id=state.user_id,
                stripe_sub_hmac=state.stripe_sub_hmac,
                plan_id=state.plan_id,
                status=state.status,
                current_period_end=state.current_period_end,
                cancel_at_period_end=state.cancel_at_period_end,
                last_event_created=state.last_event_created,
            )
            .on_conflict_do_nothing()  # a concurrent event created it (or the id is taken)
        )
        return await self.get_subscription(state.stripe_sub_hmac)

    async def save_subscription(self, state: SubscriptionState) -> None:
        from sqlalchemy import func, update

        _, _, subs, _ = _tables()
        await self._session.execute(
            update(subs)
            .where(subs.c.id == state.id)
            .values(
                status=state.status,
                current_period_end=state.current_period_end,
                cancel_at_period_end=state.cancel_at_period_end,
                last_event_created=state.last_event_created,
                updated_at=func.now(),
            )
        )

    async def source_entitlements(
        self, user_id: uuid.UUID, source: EntitlementSourceKind, source_ref: uuid.UUID
    ) -> list[EntitlementRecord]:
        records = await self._ents.entitlements(self._session, user_id)
        return [r for r in records if r.source == source and r.source_ref == source_ref]

    async def grant_entitlement(
        self,
        user_id: uuid.UUID,
        scope: Scope,
        *,
        source: EntitlementSourceKind,
        source_ref: uuid.UUID,
        valid_from: datetime | None = None,
        valid_until: datetime | None = None,
    ) -> EntitlementChange:
        return await self._ents.grant(
            self._session, user_id, scope, source=source, source_ref=source_ref,
            valid_from=valid_from, valid_until=valid_until,
        )

    async def revoke_source(
        self, user_id: uuid.UUID, source: EntitlementSourceKind, source_ref: uuid.UUID
    ) -> list[EntitlementChange]:
        return await self._ents.revoke_source(self._session, user_id, source, source_ref)

    async def grant_credits(
        self, user_id: uuid.UUID, amount: int, *, purchase_id: uuid.UUID, reason: str
    ) -> LedgerChange:
        return await self._ledger.grant(
            self._session, user_id, amount, actor_id=SYSTEM_ACTOR, purchase_id=purchase_id, reason=reason
        )

    async def reverse_credits(self, user_id: uuid.UUID, purchase_id: uuid.UUID, *, reason: str) -> LedgerChange:
        return await self._ledger.reverse(self._session, user_id, purchase_id, actor_id=SYSTEM_ACTOR, reason=reason)

    async def add_review(self, event_id: str, unmatched_ref: str) -> None:
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        _, _, _, review = _tables()
        await self._session.execute(
            pg_insert(review)
            .values(event_id=event_id, unmatched_ref=unmatched_ref[:255])
            .on_conflict_do_nothing(index_elements=[review.c.event_id])
        )

    async def audit(self, entry: AuditEntry) -> None:
        await self._audit.append(self._session, entry)


class SqlWebhookStore:
    """:class:`WebhookStore` on PostgreSQL (migration 0007 tables)."""

    def __init__(
        self,
        sessionmaker: Callable[[], Any] | None = None,
        *,
        entitlements: EntitlementStore | None = None,
        ledger: CreditLedger | None = None,
        audit: AuditLog | None = None,
    ) -> None:
        self._sessionmaker = sessionmaker
        self.entitlement_store = entitlements or EntitlementStore()
        self.ledger = ledger or CreditLedger()
        self.audit_log = audit or AuditLog()

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    async def insert_event(self, event: IncomingEvent, payload_ct: bytes) -> bool:
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        events, _, _, _ = _tables()
        async with self._maker()() as session, session.begin():
            row = (
                await session.execute(
                    pg_insert(events)
                    .values(event_id=event.event_id, type=event.type, created=event.created, payload_ct=payload_ct)
                    .on_conflict_do_nothing(index_elements=[events.c.event_id])
                    .returning(events.c.event_id)
                )
            ).first()
        return row is not None  # committed when the block exits

    async def audit(self, entry: AuditEntry) -> None:
        async with self._maker()() as session, session.begin():
            await self.audit_log.append(session, entry)

    async def record_failure(self, event_id: str, error: str, entry: AuditEntry) -> None:
        from sqlalchemy import update

        events, _, _, _ = _tables()
        async with self._maker()() as session, session.begin():
            await session.execute(
                update(events)
                .where(events.c.event_id == event_id, events.c.processed_at.is_(None))
                .values(attempts=events.c.attempts + 1, last_error=error[:500])
            )
            await self.audit_log.append(session, entry)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[BillingTransaction]:
        async with self._maker()() as session, session.begin():
            yield _SqlTx(session, self)
