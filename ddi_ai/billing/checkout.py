"""Checkout service: start a hosted Payment_Provider checkout for a Plan (Req 8.3-8.5, 8.8-8.10).

:meth:`CheckoutService.start_checkout` runs these steps in order and stops at the
first refusal, so a refused request creates no purchase and no Checkout Session:

1. ``sign_in_required`` (401): the Subject is anonymous (Req 8.8).
2. ``plan_not_found`` (404): ``plan_id`` is not one of the valid Plans from
   :func:`~ddi_ai.billing.plans.load_plans` (Req 8.1), or a per-course Plan names
   a course the Catalogue does not sell.
3. ``email_unverified`` (403): the email address is not verified (Req 8.8).
4. ``already_owned`` (409): a per-course Plan whose course the user can already
   open (an active course or all-catalogue Entitlement), or a subscription Plan
   the user already has an active subscription to (Req 8.10).
5. A ``pending`` purchase is created and committed (Req 8.5). Its id is the
   Session's ``client_reference_id`` and ``metadata.purchase_id``, so the webhook
   can match the payment even if step 6 never stores the Session id.
6. The Checkout Session is created through the :class:`StripeGateway` with
   ``price_data`` from the Plan (:func:`~ddi_ai.billing.stripe_client.checkout_params`,
   Req 8.3). An error from the provider, or no answer within
   ``billing.checkout_timeout_s`` (10 s), marks the purchase ``failed`` and
   raises ``checkout_unavailable`` (502, Req 8.9). The user can select the Plan
   again: every attempt is a new purchase.
7. The Session id is stored on the purchase and :class:`CheckoutStarted` (with
   the hosted page URL the API redirects to) is returned.

The service never sees card data (Req 8.4): the user enters it on the hosted
page. Nothing here grants Entitlements or Credits; only verified webhooks do.

Stores
    :class:`PurchaseStore` is the ``purchases`` table (migration 0007).
    :class:`SqlPurchaseStore` runs each call in its own short transaction, so the
    ``pending`` row is committed before the provider call and its outcome is
    saved even when the provider fails. :class:`InMemoryPurchaseStore` has the
    same rules for tests and DB-less development. Status changes only leave
    ``pending``: a purchase the webhook already marked ``paid`` is never set to
    ``failed`` here.

    :class:`SubscriptionSource` answers "does the user already subscribe to this
    Plan" from the ``subscriptions`` table (:class:`SqlSubscriptionSource`) or
    memory (:class:`InMemorySubscriptions`). Active Entitlements come from any
    ``active(user_id, now)`` source (``InMemoryEntitlementStore``,
    ``SqlEntitlementSource``) plus those already on the Subject.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, ClassVar, Literal, Protocol
from urllib.parse import quote

from ddi_ai.access.model import Entitlement, Scope, Subject
from ddi_ai.billing.plans import Plan, load_plans
from ddi_ai.billing.stripe_client import (
    REQUEST_TIMEOUT_S,
    CheckoutSession,
    PaymentProviderError,
    StripeGateway,
)

__all__ = [
    "ACTIVE_SUBSCRIPTION_STATUSES",
    "DEV_PUBLIC_BASE_URL",
    "PURCHASE_STATUSES",
    "AlreadyOwned",
    "CatalogueSource",
    "CheckoutError",
    "CheckoutService",
    "CheckoutStarted",
    "CheckoutUnavailable",
    "EmailUnverified",
    "EntitlementLookup",
    "InMemoryCatalogue",
    "InMemoryPurchaseStore",
    "InMemorySubscriptions",
    "PlanNotFound",
    "PurchaseRecord",
    "PurchaseStore",
    "SignInRequired",
    "SqlCatalogue",
    "SqlPurchaseStore",
    "SqlSubscriptionSource",
    "SubscriptionSource",
    "cancel_url",
    "success_url",
]

log = logging.getLogger(__name__)

PurchaseStatus = Literal["pending", "paid", "failed", "expired", "cancelled", "refunded", "disputed"]
# Same values as ddi_ai.db.tables.PURCHASE_STATUSES (not imported to keep SQLAlchemy optional).
PURCHASE_STATUSES: tuple[str, ...] = ("pending", "paid", "failed", "expired", "cancelled", "refunded", "disputed")
# Provider subscription statuses that still give access, so buying again would double-bill.
ACTIVE_SUBSCRIPTION_STATUSES: tuple[str, ...] = ("active", "trialing", "past_due")
# Vite dev server; used when app.public_base_url is not set (refused in prod by strict checks).
DEV_PUBLIC_BASE_URL = "http://localhost:5173"


# --- errors -------------------------------------------------------------------------------


class CheckoutError(Exception):
    """Checkout was not started. ``code``/``http_status``/``message`` form the API response."""

    code: ClassVar[str] = "checkout_error"
    http_status: ClassVar[int] = 400
    default_message: ClassVar[str] = "Checkout could not be started."

    def __init__(self, message: str | None = None, *, plan_id: str | None = None) -> None:
        self.message = message or self.default_message
        self.plan_id = plan_id
        super().__init__(self.message)

    def body(self) -> dict[str, Any]:
        return {"error": self.code, "message": self.message}


class SignInRequired(CheckoutError):
    """Visitor is not signed in; the UI sends them to the sign-in page (Req 8.8)."""

    code = "sign_in_required"
    http_status = 401
    default_message = "Sign in to buy a plan."


class PlanNotFound(CheckoutError):
    """Unknown or invalid Plan (Req 8.1)."""

    code = "plan_not_found"
    http_status = 404
    default_message = "That plan is not available."


class EmailUnverified(CheckoutError):
    """Email not verified; the UI sends the user to the verification-pending page (Req 8.8)."""

    code = "email_unverified"
    http_status = 403
    default_message = "Verify your email address before buying a plan."


class AlreadyOwned(CheckoutError):
    """The user already has the access this Plan sells (Req 8.10)."""

    code = "already_owned"
    http_status = 409
    default_message = "You already have this access."


class CheckoutUnavailable(CheckoutError):
    """The Payment_Provider failed or timed out; the purchase is ``failed`` (Req 8.9)."""

    code = "checkout_unavailable"
    http_status = 502
    default_message = "Checkout could not be started. Please try again."

    def __init__(
        self, message: str | None = None, *, plan_id: str | None = None, purchase_id: uuid.UUID | None = None
    ) -> None:
        super().__init__(message, plan_id=plan_id)
        self.purchase_id = purchase_id


# --- values --------------------------------------------------------------------------------


@dataclass(frozen=True)
class PurchaseRecord:
    """One ``purchases`` row (provider customer/subscription ids are not read here)."""

    id: uuid.UUID
    user_id: uuid.UUID
    plan_id: str
    plan_type: str
    amount: Decimal
    currency: str
    status: str = "pending"
    checkout_session_id: str | None = None


@dataclass(frozen=True)
class CheckoutStarted:
    """A created Checkout Session: redirect the user to ``url``."""

    purchase_id: uuid.UUID
    checkout_session_id: str
    url: str


def _uuid(value: object, name: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError(f"{name} must be a UUID") from exc


def _utc_now() -> datetime:
    return datetime.now(UTC)


def success_url(base_url: str, purchase_id: uuid.UUID) -> str:
    """Return page that shows the pending state until the webhook confirms (Req 8.6)."""
    return f"{base_url.rstrip('/')}/billing/return?purchase={quote(str(purchase_id))}"


def cancel_url(base_url: str, purchase_id: uuid.UUID) -> str:
    """Return page that shows "no payment was taken" (Req 8.7)."""
    return f"{success_url(base_url, purchase_id)}&cancelled=1"


# --- protocols ------------------------------------------------------------------------------


class PurchaseStore(Protocol):
    async def create_pending(self, user_id: uuid.UUID, plan: Plan) -> PurchaseRecord: ...

    async def attach_checkout_session(
        self, purchase_id: uuid.UUID, checkout_session_id: str
    ) -> PurchaseRecord | None: ...

    async def mark_failed(self, purchase_id: uuid.UUID) -> PurchaseRecord | None: ...

    async def get(self, purchase_id: uuid.UUID) -> PurchaseRecord | None: ...


class SubscriptionSource(Protocol):
    async def has_active(self, user_id: str, plan_id: str, now: datetime) -> bool: ...


class EntitlementLookup(Protocol):
    """Same shape as the Access_Gate ``EntitlementSource``."""

    async def active(self, user_id: str, now: datetime) -> Iterable[Entitlement]: ...


class CatalogueSource(Protocol):
    async def for_sale(self, course_slug: str) -> bool: ...


# --- in-memory backends ------------------------------------------------------------------------


class InMemoryPurchaseStore:
    """Thread-safe in-memory ``purchases`` with the same rules as :class:`SqlPurchaseStore`."""

    def __init__(self) -> None:
        self._rows: dict[uuid.UUID, PurchaseRecord] = {}
        self._lock = threading.Lock()

    def all(self) -> list[PurchaseRecord]:
        with self._lock:
            return list(self._rows.values())

    async def create_pending(self, user_id: uuid.UUID, plan: Plan) -> PurchaseRecord:
        record = PurchaseRecord(
            id=uuid.uuid4(),
            user_id=_uuid(user_id, "user_id"),
            plan_id=plan.id,
            plan_type=plan.type,
            amount=plan.price,
            currency=plan.currency,
        )
        with self._lock:
            self._rows[record.id] = record
        return record

    async def attach_checkout_session(
        self, purchase_id: uuid.UUID, checkout_session_id: str
    ) -> PurchaseRecord | None:
        with self._lock:
            row = self._rows.get(purchase_id)
            if row is None:
                return None
            if row.checkout_session_id is None:
                row = replace(row, checkout_session_id=checkout_session_id)
                self._rows[row.id] = row
            return row

    async def mark_failed(self, purchase_id: uuid.UUID) -> PurchaseRecord | None:
        with self._lock:
            row = self._rows.get(purchase_id)
            if row is None:
                return None
            if row.status == "pending":
                row = replace(row, status="failed")
                self._rows[row.id] = row
            return row

    async def get(self, purchase_id: uuid.UUID) -> PurchaseRecord | None:
        with self._lock:
            return self._rows.get(purchase_id)


@dataclass(frozen=True)
class _Sub:
    user_id: str
    plan_id: str
    status: str
    current_period_end: datetime | None


def _subscription_active(status: str, current_period_end: datetime | None, now: datetime) -> bool:
    return status in ACTIVE_SUBSCRIPTION_STATUSES and (current_period_end is None or now < current_period_end)


class InMemorySubscriptions:
    """In-memory :class:`SubscriptionSource`."""

    def __init__(self) -> None:
        self._subs: list[_Sub] = []
        self._lock = threading.Lock()

    def add(
        self, user_id: object, plan_id: str, *, status: str = "active", current_period_end: datetime | None = None
    ) -> None:
        with self._lock:
            self._subs.append(_Sub(str(user_id), plan_id, status, current_period_end))

    async def has_active(self, user_id: str, plan_id: str, now: datetime) -> bool:
        with self._lock:
            return any(
                s.user_id == str(user_id)
                and s.plan_id == plan_id
                and _subscription_active(s.status, s.current_period_end, now)
                for s in self._subs
            )


class InMemoryCatalogue:
    """In-memory :class:`CatalogueSource`: the slugs that are for sale."""

    def __init__(self, slugs: Iterable[str] = ()) -> None:
        self.slugs = set(slugs)

    async def for_sale(self, course_slug: str) -> bool:
        return course_slug in self.slugs


# --- PostgreSQL backends ------------------------------------------------------------------------


def _default_sessionmaker() -> Callable[[], Any]:
    from ddi_ai.db.session import get_async_sessionmaker

    return get_async_sessionmaker()


def _record_from_row(row: Any) -> PurchaseRecord:
    return PurchaseRecord(
        id=row["id"],
        user_id=row["user_id"],
        plan_id=row["plan_id"],
        plan_type=row["plan_type"],
        amount=row["amount"],
        currency=row["currency"],
        status=row["status"],
        checkout_session_id=row["checkout_session_id"],
    )


class _SqlBase:
    def __init__(self, sessionmaker: Callable[[], Any] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            self._sessionmaker = _default_sessionmaker()
        return self._sessionmaker


class SqlPurchaseStore(_SqlBase):
    """``purchases`` on PostgreSQL; every call commits its own short transaction."""

    @staticmethod
    def _table() -> Any:
        from ddi_ai.db.tables import Purchase

        return Purchase.__table__

    def _columns(self) -> tuple[Any, ...]:
        t = self._table()
        return (
            t.c.id, t.c.user_id, t.c.plan_id, t.c.plan_type,
            t.c.amount, t.c.currency, t.c.status, t.c.checkout_session_id,
        )

    async def create_pending(self, user_id: uuid.UUID, plan: Plan) -> PurchaseRecord:
        from sqlalchemy import insert

        t = self._table()
        async with self._maker()() as session, session.begin():
            row = (
                await session.execute(
                    insert(t)
                    .values(
                        user_id=_uuid(user_id, "user_id"),
                        plan_id=plan.id,
                        plan_type=plan.type,
                        amount=plan.price,
                        currency=plan.currency,
                        status="pending",
                    )
                    .returning(*self._columns())
                )
            ).one()
        return _record_from_row(row._mapping)

    async def _update_pending(self, purchase_id: uuid.UUID, condition: Any, **values: Any) -> PurchaseRecord | None:
        from sqlalchemy import func, select, update

        t = self._table()
        async with self._maker()() as session, session.begin():
            row = (
                await session.execute(
                    update(t)
                    .where(t.c.id == purchase_id, condition)
                    .values(updated_at=func.now(), **values)
                    .returning(*self._columns())
                )
            ).one_or_none()
            if row is None:  # unknown id, or the condition no longer holds: report the row as is
                row = (await session.execute(select(*self._columns()).where(t.c.id == purchase_id))).one_or_none()
        return None if row is None else _record_from_row(row._mapping)

    async def attach_checkout_session(
        self, purchase_id: uuid.UUID, checkout_session_id: str
    ) -> PurchaseRecord | None:
        t = self._table()
        return await self._update_pending(
            purchase_id, t.c.checkout_session_id.is_(None), checkout_session_id=checkout_session_id
        )

    async def mark_failed(self, purchase_id: uuid.UUID) -> PurchaseRecord | None:
        t = self._table()
        return await self._update_pending(purchase_id, t.c.status == "pending", status="failed")

    async def get(self, purchase_id: uuid.UUID) -> PurchaseRecord | None:
        from sqlalchemy import select

        t = self._table()
        async with self._maker()() as session:
            row = (await session.execute(select(*self._columns()).where(t.c.id == purchase_id))).one_or_none()
        return None if row is None else _record_from_row(row._mapping)


class SqlSubscriptionSource(_SqlBase):
    """:class:`SubscriptionSource` over the ``subscriptions`` table."""

    async def has_active(self, user_id: str, plan_id: str, now: datetime) -> bool:
        from sqlalchemy import or_, select

        from ddi_ai.db.tables import Subscription

        t = Subscription.__table__
        async with self._maker()() as session:
            found = (
                await session.execute(
                    select(t.c.id)
                    .where(
                        t.c.user_id == _uuid(user_id, "user_id"),
                        t.c.plan_id == plan_id,
                        t.c.status.in_(ACTIVE_SUBSCRIPTION_STATUSES),
                        or_(t.c.current_period_end.is_(None), t.c.current_period_end > now),
                    )
                    .limit(1)
                )
            ).first()
        return found is not None


class SqlCatalogue(_SqlBase):
    """:class:`CatalogueSource`: a published Catalogue course whose listing is ``for_sale``."""

    async def for_sale(self, course_slug: str) -> bool:
        from sqlalchemy import select

        from ddi_ai.db.tables import Course, CourseListing

        listing, course = CourseListing.__table__, Course.__table__
        async with self._maker()() as session:
            found = (
                await session.execute(
                    select(listing.c.slug)
                    .join(course, course.c.slug == listing.c.slug)
                    .where(
                        listing.c.slug == course_slug,
                        listing.c.kind == "catalogue",
                        listing.c.for_sale.is_(True),
                        course.c.status == "published",
                    )
                    .limit(1)
                )
            ).first()
        return found is not None


# --- service -----------------------------------------------------------------------------------


class CheckoutService:
    """Starts hosted checkouts (steps in the module docstring)."""

    def __init__(
        self,
        *,
        plans: Iterable[Plan],
        gateway: StripeGateway,
        purchases: PurchaseStore,
        subscriptions: SubscriptionSource,
        entitlements: EntitlementLookup | None = None,
        catalogue: CatalogueSource | None = None,
        public_base_url: str = DEV_PUBLIC_BASE_URL,
        timeout_s: float = REQUEST_TIMEOUT_S,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._plans = {p.id: p for p in plans}
        self.gateway = gateway
        self.purchases = purchases
        self.subscriptions = subscriptions
        self.entitlements = entitlements
        self.catalogue = catalogue
        self.public_base_url = public_base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.clock = clock

    @classmethod
    def from_config(
        cls,
        cfg: Any,
        *,
        gateway: StripeGateway,
        purchases: PurchaseStore,
        subscriptions: SubscriptionSource,
        entitlements: EntitlementLookup | None = None,
        catalogue: CatalogueSource | None = None,
    ) -> CheckoutService:
        """Service over the valid Plans of an AppConfig; rejected entries are logged (Req 8.1)."""
        valid, rejected = load_plans(cfg)
        for error in rejected:
            log.warning("billing plan rejected: %s", error.message)
        return cls(
            plans=valid,
            gateway=gateway,
            purchases=purchases,
            subscriptions=subscriptions,
            entitlements=entitlements,
            catalogue=catalogue,
            public_base_url=cfg.app.public_base_url or DEV_PUBLIC_BASE_URL,
            timeout_s=cfg.billing.checkout_timeout_s,
        )

    @property
    def plans(self) -> Sequence[Plan]:
        return tuple(self._plans.values())

    async def _plan(self, plan_id: object) -> Plan:
        plan = self._plans.get(plan_id) if isinstance(plan_id, str) else None
        if plan is None:
            raise PlanNotFound(plan_id=plan_id if isinstance(plan_id, str) else None)
        if plan.type == "course" and self.catalogue is not None:
            assert plan.course_slug is not None  # load_plans requires it for course Plans
            if not await self.catalogue.for_sale(plan.course_slug):
                raise PlanNotFound(plan_id=plan.id)
        return plan

    async def _check_not_owned(self, subject: Subject, plan: Plan, now: datetime) -> None:
        assert subject.user_id is not None
        if plan.type == "course":
            assert plan.course_slug is not None
            held: set[Entitlement] = set(subject.entitlements)
            if self.entitlements is not None:
                held.update(await self.entitlements.active(subject.user_id, now))
            required = Scope.course(plan.course_slug)
            if any(e.grants(required, now) for e in held):
                raise AlreadyOwned(plan_id=plan.id)
        elif plan.type == "subscription":
            if await self.subscriptions.has_active(subject.user_id, plan.id, now):
                raise AlreadyOwned(plan_id=plan.id)
        # Credit packs can be bought any number of times.

    async def _create_session(self, plan: Plan, purchase: PurchaseRecord) -> CheckoutSession:
        call = asyncio.to_thread(
            self.gateway.create_checkout,
            plan,
            purchase_id=str(purchase.id),
            user_id=str(purchase.user_id),
            success_url=success_url(self.public_base_url, purchase.id),
            cancel_url=cancel_url(self.public_base_url, purchase.id),
        )
        # The gateway has its own 10 s HTTP timeout; this bounds the whole call as well.
        return await asyncio.wait_for(call, timeout=self.timeout_s)

    async def start_checkout(self, subject: Subject, plan_id: str) -> CheckoutStarted:
        """Create a ``pending`` purchase and its hosted Checkout Session, or raise :class:`CheckoutError`."""
        if not subject.authenticated or subject.user_id is None:
            raise SignInRequired(plan_id=plan_id if isinstance(plan_id, str) else None)
        plan = await self._plan(plan_id)
        if not subject.email_verified:
            raise EmailUnverified(plan_id=plan.id)
        now = self.clock()
        await self._check_not_owned(subject, plan, now)

        purchase = await self.purchases.create_pending(_uuid(subject.user_id, "user_id"), plan)
        try:
            session = await self._create_session(plan, purchase)
            if not session.id or not session.url:
                raise PaymentProviderError("checkout", "rejected", error_type="EmptySession")
        except (PaymentProviderError, TimeoutError, OSError) as exc:
            await self.purchases.mark_failed(purchase.id)
            # Class name only: provider messages can echo customer data.
            log.warning(
                "checkout unavailable for purchase %s (plan %s): %s",
                purchase.id, plan.id, exc if isinstance(exc, PaymentProviderError) else type(exc).__name__,
            )
            raise CheckoutUnavailable(plan_id=plan.id, purchase_id=purchase.id) from None
        except BaseException:
            # Unexpected failure (or cancellation): never leave the attempt pending.
            await asyncio.shield(self.purchases.mark_failed(purchase.id))
            raise

        await self.purchases.attach_checkout_session(purchase.id, session.id)
        return CheckoutStarted(purchase_id=purchase.id, checkout_session_id=session.id, url=session.url)
