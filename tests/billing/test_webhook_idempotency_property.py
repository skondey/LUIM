"""Property test: webhook idempotency and ordering (Req 9.2, 9.7).

One subscription purchase (Plan ``monthly``, 100 Credits per paid invoice). The
Payment_Provider's timeline is a checkout plus 1-6 state events
(``invoice.paid``, ``customer.subscription.updated`` with any status,
``customer.subscription.deleted``) with strictly increasing ``created`` and
non-decreasing period ends, as Stripe produces them. The deliveries are every
event at least once plus random duplicates, in any order; each delivery is
received and processed. Afterwards:

* every event was processed exactly once: its first delivery is applied (one
  Audit_Log entry), every later delivery is acknowledged as a duplicate,
  returns ``already_processed`` and changes nothing at all;
* Credits were granted exactly once per distinct paid invoice;
* the ``subscriptions`` row holds the state of the event with the greatest
  ``created`` (status, period end, last applied timestamp, and
  ``cancel_at_period_end`` when that event is a subscription event);
* when that event grants access (a paid invoice, or ``active``/``trialing``),
  both subscription Entitlements are active until its period end; access never
  extends past the latest period end.
"""

# Feature: paid-access-security-and-assistant, Property 45: Webhook idempotency and ordering

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.access.model import Scope
from ddi_ai.billing.checkout import PurchaseRecord
from tests.billing.test_webhooks import T0, Env, checkout, meta, ts

SUB_ID = "sub_prop_1"
CREDITS_PER_INVOICE = 100  # Plan "monthly" in tests.billing.test_webhooks.RAW_PLANS
PERIOD = timedelta(days=30)
STATUSES = ("active", "trialing", "past_due", "canceled", "unpaid", "incomplete_expired")
GRANTING = ("active", "trialing")


@dataclass(frozen=True)
class StateEvent:
    kind: str  # "invoice" | "updated" | "deleted"
    status: str | None
    cancel: bool
    created: datetime
    period_end: datetime


def _event(event_id: str, type_: str, obj: dict[str, Any], created: datetime) -> dict[str, Any]:
    return {"id": event_id, "object": "event", "type": type_, "created": ts(created), "data": {"object": obj}}


def _payload(p: PurchaseRecord, i: int, e: StateEvent) -> dict[str, Any]:
    if e.kind == "invoice":
        obj = {
            "id": f"in_prop_{i}", "object": "invoice", "subscription": SUB_ID,
            "subscription_details": {"metadata": meta(p)},
            "lines": {"data": [{"period": {"start": ts(e.period_end - PERIOD), "end": ts(e.period_end)}}]},
        }
        return _event(f"evt_state_{i}", "invoice.paid", obj, e.created)
    obj = {
        "id": SUB_ID, "object": "subscription", "status": e.status if e.kind == "updated" else "canceled",
        "current_period_end": ts(e.period_end), "cancel_at_period_end": e.cancel, "metadata": meta(p),
    }
    type_ = "customer.subscription.updated" if e.kind == "updated" else "customer.subscription.deleted"
    return _event(f"evt_state_{i}", type_, obj, e.created)


state_specs = st.one_of(
    st.tuples(st.just("invoice"), st.none(), st.just(False)),
    st.tuples(st.just("updated"), st.sampled_from(STATUSES), st.booleans()),
    st.tuples(st.just("deleted"), st.none(), st.booleans()),
)


@st.composite
def timelines(draw: st.DrawFn) -> list[StateEvent]:
    specs = draw(st.lists(state_specs, min_size=1, max_size=6))
    created, end, events = T0, T0 + PERIOD, []
    for kind, status, cancel in specs:
        created += timedelta(seconds=draw(st.integers(1, 3600)))
        end += PERIOD * draw(st.integers(0, 1))  # period ends never go backwards
        events.append(StateEvent(kind, status, cancel, created, end))
    return events


def _state(env: Env, p: PurchaseRecord) -> tuple[Any, ...]:
    """Everything an event may change."""
    return (
        tuple(env.entitlements.entitlements(p.user_id)),
        tuple(env.ledger.entries(p.user_id)),
        env.ledger.balance(p.user_id),
        tuple(env.purchases.all()),
        dict(env.store.purchase_details),
        dict(env.store.subscriptions),
        dict(env.store.reviews),
        {k: (v.processed_at, v.attempts) for k, v in env.store.events.items()},
        tuple(env.audit.records),
    )


# Feature: paid-access-security-and-assistant, Property 45: Webhook idempotency and ordering
@settings(max_examples=50, deadline=None)
@given(
    timeline=timelines(),
    checkout_offset=st.integers(min_value=-3600, max_value=7200),
    data=st.data(),
)
def test_duplicates_change_nothing_and_latest_event_wins(
    timeline: list[StateEvent], checkout_offset: int, data
) -> None:
    """**Validates: Requirements 9.2, 9.7**"""

    async def scenario() -> None:
        env = Env()
        p = await env.purchase("monthly")
        events = [_event("evt_checkout", "checkout.session.completed", checkout(p, subscription=SUB_ID),
                         T0 + timedelta(seconds=checkout_offset))]
        events += [_payload(p, i, e) for i, e in enumerate(timeline)]
        extras = data.draw(st.lists(st.integers(0, len(events) - 1), max_size=8), label="duplicates")
        order = data.draw(st.permutations(list(range(len(events))) + extras), label="delivery order")

        seen: set[str] = set()
        for index in order:
            evt = events[index]
            before = _state(env, p)
            ack = await env.deliver(evt)
            result = await env.service.process(evt["id"])
            assert ack.status_code == 200
            if evt["id"] in seen:  # duplicate: acknowledged, skipped, nothing changes
                assert ack.duplicate and result.outcome == "already_processed"
                assert _state(env, p) == before
            else:
                assert not ack.duplicate and result.outcome in ("applied", "no_change")
                seen.add(evt["id"])

        # Each distinct event processed exactly once, with exactly one Audit_Log entry.
        assert seen == {e["id"] for e in events}
        for evt in events:
            stored = env.store.events[evt["id"]]
            assert stored.processed_at is not None and stored.attempts == 0
            assert sum(1 for r in env.audit.records if r.details.get("event_id") == evt["id"]) == 1
        assert env.store.reviews == {}

        # Credits: once per distinct paid invoice.
        invoices = sum(1 for e in timeline if e.kind == "invoice")
        grants = [x for x in env.ledger.entries(p.user_id) if x.kind == "grant"]
        assert len(grants) == invoices and len(env.ledger.entries(p.user_id)) == invoices
        assert all(g.amount == CREDITS_PER_INVOICE and g.purchase_id == p.id for g in grants)
        assert env.ledger.balance(p.user_id) == CREDITS_PER_INVOICE * invoices
        assert env.store.purchase_details[p.id].credits_granted == CREDITS_PER_INVOICE * invoices
        assert (await env.purchases.get(p.id)).status == "paid"

        # The subscription holds the state of the event with the greatest created.
        latest = max(timeline, key=lambda e: e.created)
        [sub] = env.store.subscriptions.values()
        expected_status = {"invoice": "active", "deleted": "canceled"}.get(latest.kind, latest.status)
        assert (sub.id, sub.user_id, sub.plan_id) == (p.id, p.user_id, "monthly")
        assert (sub.status, sub.current_period_end, sub.last_event_created) == (
            expected_status, latest.period_end, latest.created,
        )
        if latest.kind != "invoice":  # invoices do not carry cancel_at_period_end
            assert sub.cancel_at_period_end is latest.cancel

        # Access follows the latest event.
        records = env.entitlements.entitlements(p.user_id)
        assert all(r.source == "subscription" and r.source_ref == p.id for r in records)
        assert all(r.valid_until is not None and r.valid_until <= latest.period_end for r in records)
        if latest.kind == "invoice" or (latest.kind == "updated" and latest.status in GRANTING):
            assert {r.scope for r in records} == {Scope.all_catalogue(), Scope.program_builder()}
            assert len(records) == 2
            assert all(r.status == "active" and r.valid_until == latest.period_end for r in records)

    asyncio.run(scenario())
