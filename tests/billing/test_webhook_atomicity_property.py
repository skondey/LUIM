"""Property test: webhook atomicity (Req 9.9).

A scenario sets up a purchase and its earlier events, then delivers one target
event. :class:`FaultyStore` wraps every :class:`BillingTransaction` call
(locking the event, reading and updating the purchase, creating and saving the
subscription, granting Entitlements and Credits, revoking, reversing, adding a
review, Audit_Log appends, marking processed) and the commit, and raises
:class:`InjectedFault` at one randomly chosen call, either before or after the
call has written. Afterwards:

* ``process`` raised, and no partial change is visible: Entitlements, ledger
  rows and balance, purchase status and details, subscription, review list and
  the Audit_Log are exactly as before (plus one ``billing.webhook_failed``
  entry);
* the event is still unprocessed and its attempt count went up by one;
* processing it again succeeds and gives the same state as a reference run in
  which the fault never happened, so everything is applied exactly once.
"""

# Feature: paid-access-security-and-assistant, Property 46: Webhook atomicity

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.billing.checkout import PurchaseRecord
from ddi_ai.billing.webhooks import (
    ACTION_EVENT_FAILED,
    BillingTransaction,
    InMemoryWebhookStore,
    WebhookService,
)
from tests.billing.test_webhooks import INDEX_KEY, SECRET, T0, Env, charge, checkout, make_envelope, meta, ts

SUB_ID = "sub_atomic_1"
TX_METHODS = frozenset(
    {
        "lock_event", "mark_processed", "get_purchase", "update_purchase", "get_subscription",
        "create_subscription", "save_subscription", "source_entitlements", "grant_entitlement",
        "revoke_source", "grant_credits", "reverse_credits", "add_review", "audit",
    }
)


class InjectedFault(Exception):
    """The simulated crash."""


class _FaultyTx:
    """Counts calls to the wrapped transaction and fails the armed one."""

    def __init__(self, inner: BillingTransaction, store: FaultyStore) -> None:
        self._inner = inner
        self._store = store

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if name not in TX_METHODS:
            return attr

        async def call(*args: Any, **kwargs: Any) -> Any:
            index = self._store.tick(name)
            if self._store.fail_at == index and not self._store.fail_after:
                raise InjectedFault(f"before {name}")
            result = await attr(*args, **kwargs)
            if self._store.fail_at == index and self._store.fail_after:
                raise InjectedFault(f"after {name}")
            return result

        return call


class FaultyStore(InMemoryWebhookStore):
    """:class:`InMemoryWebhookStore` with one armed fault point.

    Points ``0 .. n-1`` are transaction calls in order; point ``n`` (``commit``)
    fails the commit after its first Audit_Log append has been written.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.calls: list[str] = []
        self.fail_at: int | None = None
        self.fail_after = False
        self.fail_commit = False

    def tick(self, name: str) -> int:
        self.calls.append(name)
        return len(self.calls) - 1

    def arm(self, point: int | None, *, after: bool, commit: bool) -> None:
        self.calls, self.fail_at, self.fail_after, self.fail_commit = [], point, after, commit

    async def _commit(self, tx: Any) -> None:
        if self.fail_commit:
            self.fail_commit = False
            if tx.entries:  # a partial write that the rollback has to undo
                await self.audit_log.append(tx.entries[0])
            raise InjectedFault("commit")
        await super()._commit(tx)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[BillingTransaction]:
        async with super().transaction() as tx:
            yield _FaultyTx(tx, self)  # type: ignore[misc]


class FaultyEnv(Env):
    def __init__(self) -> None:
        super().__init__()
        clock = lambda: self.now  # noqa: E731
        self.store = FaultyStore(
            purchases=self.purchases, entitlements=self.entitlements, ledger=self.ledger, audit=self.audit,
            clock=clock,
        )
        self.service = WebhookService(
            store=self.store, envelope=make_envelope(), webhook_secret=SECRET, plans=self.plans.values(),
            index_key=INDEX_KEY, enqueue=self.queued.append, clock=clock,
        )

    def adopt(self, record: PurchaseRecord) -> PurchaseRecord:
        """Use the same purchase (same ids) as another environment."""
        with self.purchases._lock:
            self.purchases._rows[record.id] = record
        return record


# --- scenarios -------------------------------------------------------------------------------


def _event(event_id: str, type_: str, obj: dict[str, Any], *, seconds: int = 0) -> dict[str, Any]:
    created = ts(T0 + timedelta(seconds=seconds))
    return {"id": event_id, "object": "event", "type": type_, "created": created, "data": {"object": obj}}


def _invoice(p: PurchaseRecord, n: int) -> dict[str, Any]:
    end = T0 + timedelta(days=30 * n)
    return {
        "id": f"in_atomic_{n}", "object": "invoice", "subscription": SUB_ID,
        "subscription_details": {"metadata": meta(p)},
        "lines": {"data": [{"period": {"start": ts(end - timedelta(days=30)), "end": ts(end)}}]},
    }


def _subscription(p: PurchaseRecord, status: str, days: int) -> dict[str, Any]:
    return {
        "id": SUB_ID, "object": "subscription", "status": status, "cancel_at_period_end": status != "active",
        "current_period_end": ts(T0 + timedelta(days=days)), "metadata": meta(p),
    }


def scenario(name: str, p: PurchaseRecord) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """(earlier events, target event) for ``name``; the same for the same purchase."""
    sub_checkout = _event("evt_setup_checkout", "checkout.session.completed", checkout(p, subscription=SUB_ID))
    first_invoice = _event("evt_setup_invoice", "invoice.paid", _invoice(p, 1), seconds=1)
    target = "evt_target"
    if name == "course_checkout":
        return [], _event(target, "checkout.session.completed", checkout(p))
    if name == "pack_checkout":
        return [], _event(target, "checkout.session.completed", checkout(p))
    if name == "pack_refund":
        setup = [_event("evt_setup_checkout", "checkout.session.completed", checkout(p))]
        return setup, _event(target, "charge.refunded", charge(p, amount=500, refunded=500), seconds=5)
    if name == "sub_checkout":
        return [], _event(target, "checkout.session.completed", checkout(p, subscription=SUB_ID))
    if name == "sub_invoice_first":  # the invoice creates the subscription row
        return [], _event(target, "invoice.paid", _invoice(p, 1), seconds=1)
    if name == "sub_renewal":
        return [sub_checkout, first_invoice], _event(target, "invoice.paid", _invoice(p, 2), seconds=2)
    if name == "sub_updated":
        return [sub_checkout, first_invoice], _event(
            target, "customer.subscription.updated", _subscription(p, "active", 90), seconds=3
        )
    if name == "sub_deleted":
        return [sub_checkout, first_invoice], _event(
            target, "customer.subscription.deleted", _subscription(p, "canceled", 30), seconds=3
        )
    if name == "sub_refund":
        return [sub_checkout, first_invoice], _event(
            target, "charge.refunded", charge(p, amount=1999, refunded=1999), seconds=4
        )
    assert name == "unmatched"
    unknown = uuid.uuid5(uuid.NAMESPACE_URL, f"unknown-purchase:{p.id}")  # same in both environments
    obj = checkout(p) | {"client_reference_id": str(unknown), "metadata": {"purchase_id": str(unknown)}}
    return [], _event(target, "checkout.session.completed", obj)


PLAN_FOR = {
    "course_checkout": "docker-course", "pack_checkout": "credits-500", "pack_refund": "credits-500",
    "sub_checkout": "monthly", "sub_invoice_first": "monthly", "sub_renewal": "monthly",
    "sub_updated": "monthly", "sub_deleted": "monthly", "sub_refund": "monthly", "unmatched": "docker-course",
}


async def _prepare(env: FaultyEnv, p: PurchaseRecord, name: str) -> dict[str, Any]:
    """Apply the earlier events, deliver the target event; return it (not yet processed)."""
    setup, target = scenario(name, p)
    for evt in setup:
        await env.handle(evt)
    if name == "pack_refund":  # 200 of the 500 Credits already spent
        reservation = env.ledger.reserve(p.user_id, 200)
        env.ledger.settle(p.user_id, reservation.entry.id, 200)
    ack = await env.deliver(target)
    assert ack.status_code == 200
    return target


def _raw_state(env: FaultyEnv, p: PurchaseRecord) -> tuple[Any, ...]:
    """Everything processing may change, except the event row and the Audit_Log."""
    return (
        tuple(env.entitlements.entitlements(p.user_id)),
        tuple(env.ledger.entries(p.user_id)),
        env.ledger.balance(p.user_id),
        tuple(env.purchases.all()),
        dict(env.store.purchase_details),
        dict(env.store.subscriptions),
        dict(env.store.reviews),
    )


def _comparable(env: FaultyEnv, p: PurchaseRecord) -> tuple[Any, ...]:
    """State that must match across two environments (random ids and ciphertexts left out)."""
    ents = sorted(
        (r.scope.kind, r.scope.ref or "", r.source, r.source_ref, r.status, r.valid_from, r.valid_until)
        for r in env.entitlements.entitlements(p.user_id)
    )
    details = {
        k: (d.customer_ct is None, d.subscription_ct is None, d.credits_granted)
        for k, d in env.store.purchase_details.items()
    }
    audit = [
        (r.action, r.outcome, r.actor_id, r.target_id, r.details.get("event_id"))
        for r in env.audit.records
        if r.action != ACTION_EVENT_FAILED
    ]
    events = {k: e.processed_at for k, e in env.store.events.items()}
    return (
        ents, tuple(env.ledger.entries(p.user_id)), env.ledger.balance(p.user_id), tuple(env.purchases.all()),
        details, dict(env.store.subscriptions), dict(env.store.reviews), audit, events,
    )


# Feature: paid-access-security-and-assistant, Property 46: Webhook atomicity
@settings(max_examples=75, deadline=None)
@given(name=st.sampled_from(sorted(PLAN_FOR)), after=st.booleans(), data=st.data())
def test_failure_at_any_point_rolls_back_and_retry_applies_once(name: str, after: bool, data) -> None:
    """**Validates: Requirements 9.9**"""

    async def run() -> None:
        # Reference run: no fault; also counts the target's transaction calls.
        reference = FaultyEnv()
        p = await reference.purchase(PLAN_FOR[name])
        target = await _prepare(reference, p, name)
        reference.store.arm(None, after=False, commit=False)
        expected = await reference.service.process(target["id"])
        points = len(reference.store.calls)  # 0..points-1 = calls, points = commit
        assert points > 0

        point = data.draw(st.integers(0, points), label="fault point")
        env = FaultyEnv()
        env.adopt(p)
        await _prepare(env, p, name)
        before = _raw_state(env, p)
        audit_before = list(env.audit.records)
        commit = point == points
        env.store.arm(None if commit else point, after=after, commit=commit)

        with pytest.raises(InjectedFault):
            await env.service.process(target["id"])

        # No partial change; the event stays unprocessed with one more attempt.
        if not commit:
            assert len(env.store.calls) == point + 1  # nothing ran after the fault
        assert _raw_state(env, p) == before
        stored = env.store.events[target["id"]]
        assert (stored.processed_at, stored.attempts, stored.last_error) == (None, 1, "InjectedFault")
        records = env.audit.records
        assert records[: len(audit_before)] == audit_before and len(records) == len(audit_before) + 1
        failure = records[-1]
        assert (failure.action, failure.outcome) == (ACTION_EVENT_FAILED, "failure")
        assert failure.details["event_id"] == target["id"] and failure.details["error"] == "InjectedFault"

        # A later successful run applies everything exactly once, like a run without the fault.
        env.store.arm(None, after=False, commit=False)
        retried = await env.service.process(target["id"])
        assert retried == expected
        assert _comparable(env, p) == _comparable(reference, p)
        assert env.store.events[target["id"]].attempts == 1
        again = await env.service.process(target["id"])
        assert again.outcome == "already_processed"
        assert _comparable(env, p) == _comparable(reference, p)

    asyncio.run(run())
