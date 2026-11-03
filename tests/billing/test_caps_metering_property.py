"""Property test: Spend caps and metering (paid-access task 10.5).

Requirements: 11.5, 11.6, 11.11, 27.2, 28.6, 28.7.

Two users with random Credit grants own up to three Program_Builder runs, each
opened with a random initial reservation (``store.open``, so set-up does not
depend on the caps). The per-user and platform monthly generation caps are each
unset, 0 or a positive USD value. A random sequence of operations then runs
against :class:`BillingMeter` + :class:`CapService` (in-memory stores) and a
plain model:

* ``cost``    ``record_cost`` adds USD to the run and to the current period's
  ``gen_user`` / ``gen_platform`` spend, sending the 80% / 100% alerts;
* ``step``    ``before_billable_step`` must ``stop`` iff the run is settled or a
  cap is unset, 0 or reached (user cap checked before platform), else ``pause``
  iff the run is paused or ``actual + step > reserved`` in USD, else ``proceed``;
* ``approve`` reserves more Credits (refused with :class:`InsufficientCredits`
  and no change when the balance is short, :class:`RunSettled` once settled);
* ``settle``  debits ``min(ceil(actual / rate), reserved)`` and releases the
  rest; settling again changes nothing;
* ``next_period`` moves the clock into the next UTC month, so spend and alert
  flags start again.

After every operation the ledger balance equals the model, equals the balance
recomputed from the ledger rows, and ``granted = available + held + debited``
for each user. Every alert matches the model and each (cap, scope, period,
level) is alerted at most once.
"""

# Feature: paid-access-security-and-assistant, Property 50: Spend caps and metering

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.billing.caps import (
    CapLimits,
    CapService,
    InMemoryAlertSink,
    InMemoryCostUsageStore,
    reset_time,
)
from ddi_ai.billing.ledger import InMemoryCreditLedger, InsufficientCredits
from ddi_ai.billing.metering import OUTCOMES, BillingMeter, InMemoryRunBillingStore, RunSettled

USD_Q = Decimal("0.000001")
ALERT_80 = Decimal("0.8")
USERS = [uuid.UUID(int=101), uuid.UUID(int=202)]
PLATFORM = "platform"


def ceil_div(usd: Decimal, rate: Decimal) -> int:
    ratio = Fraction(usd) / Fraction(rate)
    return -((-ratio.numerator) // ratio.denominator)


# --- strategies -----------------------------------------------------------------------------

usd6 = st.integers(0, 1_500_000).map(lambda n: Decimal(n) * USD_Q)  # 0 .. 1.5 USD
cap_values = st.one_of(
    st.none(),
    st.just(Decimal(0)),
    st.integers(1, 4_000_000).map(lambda n: Decimal(n) * USD_Q),
)
start_times = st.datetimes(
    min_value=datetime(2025, 1, 1), max_value=datetime(2030, 12, 28)
).map(lambda d: d.replace(tzinfo=UTC))

ops = st.lists(
    st.one_of(
        st.tuples(st.just("cost"), st.integers(0, 2), usd6),
        st.tuples(st.just("step"), st.integers(0, 2), usd6),
        st.tuples(st.just("approve"), st.integers(0, 2), st.integers(1, 80)),
        st.tuples(st.just("settle"), st.integers(0, 2), st.sampled_from(OUTCOMES)),
        st.tuples(st.just("next_period"), st.integers(0, 24 * 27), st.none()),
    ),
    max_size=40,
)

scenario = st.fixed_dictionaries(
    {
        "rate": st.sampled_from([Decimal("0.01"), Decimal("0.003"), Decimal("0.25"), Decimal("1")]),
        "gen_user": cap_values,
        "gen_platform": cap_values,
        "grants": st.tuples(st.integers(1, 300), st.integers(1, 300)),
        "runs": st.lists(st.tuples(st.integers(0, 1), st.integers(0, 150)), min_size=1, max_size=3),
        "start": start_times,
        "ops": ops,
    }
)


# --- model ----------------------------------------------------------------------------------


@dataclass
class ModelRun:
    run_id: uuid.UUID
    user: uuid.UUID
    reservations: list[int] = field(default_factory=list)
    actual: Decimal = Decimal(0)
    state: str = "reserved"
    debited: int = 0

    @property
    def reserved(self) -> int:
        return sum(self.reservations)


@dataclass
class Model:
    rate: Decimal
    limits: dict[str, Decimal | None]
    now: datetime
    granted: dict[uuid.UUID, int]
    balance: dict[uuid.UUID, int]
    runs: list[ModelRun] = field(default_factory=list)
    spend: dict[tuple[str, str, str], Decimal] = field(default_factory=dict)
    alerted: set[tuple[tuple[str, str, str], int]] = field(default_factory=set)
    alerts: list[tuple[str, str, str, str, int]] = field(default_factory=list)

    def period(self) -> str:
        return f"{self.now.year:04d}-{self.now.month:02d}"

    def scopes(self, user: uuid.UUID) -> list[tuple[str, str]]:
        return [("gen_user", str(user)), ("gen_platform", PLATFORM)]

    def blocking(self, user: uuid.UUID) -> tuple[str, str] | None:
        """First refusing cap: unset, 0 (disabled) or spend >= cap (reached)."""
        for kind, sid in self.scopes(user):
            cap = self.limits[kind]
            spent = self.spend.get((kind, sid, self.period()), Decimal(0))
            if cap is None:
                return kind, "unset"
            if cap == 0:
                return kind, "disabled"
            if spent >= cap:
                return kind, "reached"
        return None

    def record(self, run: ModelRun, usd: Decimal) -> None:
        if usd == 0:
            return
        run.actual += usd
        for kind, sid in self.scopes(run.user):
            key = (kind, sid, self.period())
            self.spend[key] = self.spend.get(key, Decimal(0)) + usd
            cap = self.limits[kind]
            if cap is None or cap == 0:
                continue
            for level, threshold in ((80, cap * ALERT_80), (100, cap)):
                if self.spend[key] >= threshold and (key, level) not in self.alerted:
                    self.alerted.add((key, level))
                    self.alerts.append((f"cap_{level}", kind, sid, key[2], level))


# --- checks ---------------------------------------------------------------------------------


async def check_consistent(model: Model, ledger: InMemoryCreditLedger, store: Any, usage: Any, sink: Any) -> None:
    for user in USERS:
        balance = ledger.balance(user)
        assert balance == model.balance[user]
        assert ledger.recompute(user) == balance
        held = sum(r.reserved for r in model.runs if r.user == user and r.state != "settled")
        debited = sum(r.debited for r in model.runs if r.user == user)
        assert model.granted[user] == balance + held + debited
        ledger_debits = sum(e.amount for e in ledger.entries(user) if e.kind == "debit")
        assert ledger_debits == debited
    for run in model.runs:
        record = await store.get(run.run_id)
        assert record is not None
        assert (record.state, record.actual_usd, record.reserved_credits) == (run.state, run.actual, run.reserved)
    rows = {(r.scope, r.scope_id, r.period): r.usd for r in usage.rows()}
    assert rows == model.spend
    sent = [(kind, p["kind"], p["scope_id"], p["period"], p["level"]) for kind, p in sink.sent]
    assert sent == model.alerts
    counts = Counter((k, sid, period, level) for _name, k, sid, period, level in sent)
    assert all(n == 1 for n in counts.values())  # each alert at most once per cap per period


@settings(max_examples=150, deadline=None)
@given(scenario)
def test_caps_and_metering_follow_model(sc: dict[str, Any]) -> None:
    """**Validates: Requirements 11.5, 11.6, 11.11, 27.2, 28.6, 28.7**"""
    rate: Decimal = sc["rate"]
    clock = [sc["start"]]
    now = lambda: clock[0]  # noqa: E731

    ledger = InMemoryCreditLedger(clock=now)
    store = InMemoryRunBillingStore(ledger)
    usage = InMemoryCostUsageStore()
    sink = InMemoryAlertSink()
    limits = CapLimits(gen_user=sc["gen_user"], gen_platform=sc["gen_platform"])
    meter = BillingMeter(store, CapService(usage, limits, alerts=sink, clock=now), rate, clock=now)

    grants = dict(zip(USERS, sc["grants"], strict=True))
    model = Model(
        rate=rate,
        limits={"gen_user": sc["gen_user"], "gen_platform": sc["gen_platform"]},
        now=sc["start"],
        granted=dict(grants),
        balance=dict(grants),
    )

    async def run_all() -> None:
        for user, amount in grants.items():
            ledger.grant(user, amount)
        for user_idx, wanted in sc["runs"]:
            user = USERS[user_idx]
            credits = min(wanted, model.balance[user])
            mrun = ModelRun(run_id=uuid.uuid4(), user=user)
            await store.open(mrun.run_id, user, Decimal(0), credits)
            if credits:
                mrun.reservations.append(credits)
                model.balance[user] -= credits
            model.runs.append(mrun)
        await check_consistent(model, ledger, store, usage, sink)

        for op, a, b in sc["ops"]:
            if op == "next_period":
                clock[0] = reset_time("month", clock[0]) + timedelta(hours=a)
                model.now = clock[0]
                await check_consistent(model, ledger, store, usage, sink)
                continue
            run = model.runs[a % len(model.runs)]

            if op == "cost":
                await meter.record_cost(run.run_id, b)
                model.record(run, b)

            elif op == "step":
                decision = await meter.before_billable_step(run.run_id, b)
                needed = ceil_div(run.actual + b, rate) - run.reserved
                block = model.blocking(run.user)
                if run.state == "settled":
                    assert (decision.action, decision.reason) == ("stop", "settled")
                elif block is not None:
                    # Unset, 0 or reached cap stops the run (Req 11.6, 11.11, 27.2, 28.7)
                    assert (decision.action, decision.reason) == ("stop", f"cap_{block[1]}")
                    assert decision.cap is not None and decision.cap.kind == block[0]
                elif run.state == "paused":
                    assert (decision.action, decision.reason) == ("pause", "awaiting_approval")
                    assert decision.additional_credits == max(0, needed)
                elif Fraction(run.actual + b) > run.reserved * Fraction(rate):
                    # Pause before the step that would exceed the reservation (Req 11.5)
                    assert (decision.action, decision.reason) == ("pause", "reservation_exhausted")
                    assert decision.additional_credits == needed > 0
                    run.state = "paused"
                else:
                    assert (decision.action, decision.reason) == ("proceed", "ok")
                    assert needed <= 0
                assert decision.proceed == (decision.action == "proceed")

            elif op == "approve":
                if run.state == "settled":
                    with pytest.raises(RunSettled):
                        await meter.approve(run.run_id, b)
                elif model.balance[run.user] < b:
                    with pytest.raises(InsufficientCredits):
                        await meter.approve(run.run_id, b)
                else:
                    record = await meter.approve(run.run_id, b)
                    run.reservations.append(b)
                    run.state = "reserved"
                    model.balance[run.user] -= b
                    assert record.state == "reserved"

            elif op == "settle":
                settlement = await meter.settle(run.run_id, b)
                if run.state == "settled":
                    # Idempotent: a second settle writes nothing
                    assert settlement.already_settled
                    assert (settlement.debited, settlement.released, settlement.changes) == (0, 0, ())
                else:
                    debit = min(ceil_div(run.actual, rate), run.reserved)
                    assert not settlement.already_settled
                    assert settlement.debited == debit
                    assert settlement.released == run.reserved - debit
                    model.balance[run.user] += run.reserved - debit
                    run.debited = debit
                    run.state = "settled"
                assert settlement.run.state == "settled"
                assert settlement.outcome == b

            await check_consistent(model, ledger, store, usage, sink)

    asyncio.run(run_all())
