"""Unit tests for ddi_ai.billing.metering (Req 11.1, 11.4, 11.5, 11.6, 11.11, 28.7)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from ddi_ai.billing.caps import CapLimits, CapRefused, CapService, InMemoryCostUsageStore
from ddi_ai.billing.ledger import InMemoryCreditLedger, InsufficientCredits
from ddi_ai.billing.metering import (
    BillingMeter,
    InMemoryRunBillingStore,
    MeteringConfigError,
    MeteringError,
    RunNotFound,
    estimate_credits,
)

T0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
D = Decimal
RATE = D("0.01")  # 1 Credit = 0.01 USD


def clock() -> datetime:
    return T0


@pytest.fixture
def ledger() -> InMemoryCreditLedger:
    return InMemoryCreditLedger(clock=clock)


@pytest.fixture
def user(ledger: InMemoryCreditLedger) -> uuid.UUID:
    uid = uuid.uuid4()
    ledger.grant(uid, 100)
    return uid


def make_meter(ledger: InMemoryCreditLedger, limits: CapLimits | None = None) -> BillingMeter:
    caps = CapService(
        InMemoryCostUsageStore(), limits or CapLimits(gen_user=D("100"), gen_platform=D("1000")), clock=clock
    )
    return BillingMeter(InMemoryRunBillingStore(ledger), caps, RATE, clock=clock)


@pytest.fixture
def meter(ledger: InMemoryCreditLedger) -> BillingMeter:
    return make_meter(ledger)


# --- estimate_credits ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("usd", "rate", "expected"),
    [
        ("0", "0.01", 0),
        ("0.01", "0.01", 1),
        ("0.010001", "0.01", 2),
        ("0.009999", "0.01", 1),
        ("0.3", "0.1", 3),  # exact: no float drift to 3.0000000000000004
        (0.3, "0.1", 3),  # floats are read via str()
        ("1", "3", 1),
        ("2", "0.666667", 3),
        ("1.0000000000000000000000000000001", "1", 2),  # beyond Decimal's 28-digit context
        ("100000", "0.000001", 100_000_000_000),
    ],
)
def test_estimate_credits_rounds_up_exactly(usd: object, rate: str, expected: int) -> None:
    assert estimate_credits(usd, D(rate)) == expected


def test_estimate_credits_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        estimate_credits("-0.01", RATE)
    with pytest.raises(MeteringConfigError):
        estimate_credits("1", None)
    with pytest.raises(MeteringConfigError):
        estimate_credits("1", D("0"))


# --- start_run ----------------------------------------------------------------------------


async def test_start_run_reserves_estimate(meter: BillingMeter, ledger: InMemoryCreditLedger, user: uuid.UUID) -> None:
    run = await meter.start_run(uuid.uuid4(), user, "0.495")
    assert run.reserved_credits == 50
    assert run.state == "reserved"
    assert ledger.balance(user) == 50


async def test_start_run_refused_by_unset_cap_reserves_nothing(
    ledger: InMemoryCreditLedger, user: uuid.UUID
) -> None:
    meter = make_meter(ledger, CapLimits(gen_user=D("100")))  # platform cap unset
    with pytest.raises(CapRefused) as info:
        await meter.start_run(uuid.uuid4(), user, "0.10")
    assert info.value.status.kind == "gen_platform"
    assert info.value.status.state == "unset"
    assert ledger.balance(user) == 100


async def test_start_run_insufficient_credits(meter: BillingMeter, ledger: InMemoryCreditLedger, user: uuid.UUID) -> None:
    run_id = uuid.uuid4()
    with pytest.raises(InsufficientCredits) as info:
        await meter.start_run(run_id, user, "1.50")
    assert info.value.shortfall == 50
    assert ledger.balance(user) == 100
    with pytest.raises(RunNotFound):
        await meter.before_billable_step(run_id, "0")


# --- before_billable_step -----------------------------------------------------------------


async def test_pause_when_actual_plus_step_exceeds_reserved(meter: BillingMeter, user: uuid.UUID) -> None:
    run_id = uuid.uuid4()
    await meter.start_run(run_id, user, "0.50")  # 50 Credits
    assert (await meter.before_billable_step(run_id, "0.20")).action == "proceed"
    await meter.record_cost(run_id, "0.40")
    # actual + step == reserved: still fits.
    assert (await meter.before_billable_step(run_id, "0.10")).action == "proceed"

    decision = await meter.before_billable_step(run_id, "0.11")
    assert (decision.action, decision.reason) == ("pause", "reservation_exhausted")
    assert decision.additional_credits == 1
    assert decision.run.state == "paused"
    assert decision.run.paused_at == T0

    again = await meter.before_billable_step(run_id, "0.01")
    assert (again.action, again.reason) == ("pause", "awaiting_approval")

    resumed = await meter.approve(run_id, 5)
    assert (resumed.state, resumed.reserved_credits) == ("reserved", 55)
    assert (await meter.before_billable_step(run_id, "0.11")).action == "proceed"


async def test_approve_beyond_balance_is_refused(meter: BillingMeter, ledger: InMemoryCreditLedger, user: uuid.UUID) -> None:
    run_id = uuid.uuid4()
    await meter.start_run(run_id, user, "0.90")
    with pytest.raises(InsufficientCredits):
        await meter.approve(run_id, 20)
    assert ledger.balance(user) == 10
    with pytest.raises(MeteringError):
        await meter.approve(run_id, 0)


async def test_stop_when_user_cap_reached(ledger: InMemoryCreditLedger, user: uuid.UUID) -> None:
    meter = make_meter(ledger, CapLimits(gen_user=D("0.30"), gen_platform=D("1000")))
    run_id = uuid.uuid4()
    await meter.start_run(run_id, user, "0.50")
    await meter.record_cost(run_id, "0.30")
    decision = await meter.before_billable_step(run_id, "0.01")
    assert (decision.action, decision.reason) == ("stop", "cap_reached")
    assert decision.cap is not None
    assert decision.cap.name == "billing.monthly_caps_usd.per_user"
    assert decision.cap.resets_at == datetime(2027, 1, 1, tzinfo=UTC)


async def test_stop_when_platform_cap_reached_by_others(ledger: InMemoryCreditLedger, user: uuid.UUID) -> None:
    meter = make_meter(ledger, CapLimits(gen_user=D("100"), gen_platform=D("1.00")))
    run_id = uuid.uuid4()
    await meter.start_run(run_id, user, "0.50")
    await meter.caps.record_generation(uuid.uuid4(), "1.00")  # another user's spend
    decision = await meter.before_billable_step(run_id, "0.01")
    assert decision.action == "stop"
    assert decision.cap is not None
    assert decision.cap.kind == "gen_platform"


# --- settle -------------------------------------------------------------------------------


async def test_settle_completed_debits_ceil_and_releases_rest(
    meter: BillingMeter, ledger: InMemoryCreditLedger, user: uuid.UUID
) -> None:
    run_id = uuid.uuid4()
    await meter.start_run(run_id, user, "0.50")
    await meter.record_cost(run_id, "0.333")
    result = await meter.settle(run_id, "completed")
    assert (result.debited, result.released) == (34, 16)
    assert result.run.state == "settled"
    assert ledger.balance(user) == 66
    assert ledger.recompute(user) == 66

    entries = len(ledger.entries(user))
    again = await meter.settle(run_id, "completed")
    assert again.already_settled
    assert (again.debited, again.released) == (0, 0)
    assert len(ledger.entries(user)) == entries
    assert (await meter.before_billable_step(run_id, "0")).reason == "settled"


async def test_settle_failed_with_no_cost_releases_everything(
    meter: BillingMeter, ledger: InMemoryCreditLedger, user: uuid.UUID
) -> None:
    run_id = uuid.uuid4()
    await meter.start_run(run_id, user, "0.50")
    result = await meter.settle(run_id, "failed")
    assert (result.debited, result.released) == (0, 50)
    assert ledger.balance(user) == 100


async def test_settle_cancelled_across_two_reservations(
    meter: BillingMeter, ledger: InMemoryCreditLedger, user: uuid.UUID
) -> None:
    run_id = uuid.uuid4()
    await meter.start_run(run_id, user, "0.50")
    await meter.record_cost(run_id, "0.50")
    assert (await meter.before_billable_step(run_id, "0.05")).action == "pause"
    await meter.approve(run_id, 5)
    await meter.record_cost(run_id, "0.02")
    result = await meter.settle(run_id, "cancelled")
    assert (result.debited, result.released) == (52, 3)
    assert ledger.balance(user) == 48


async def test_settle_never_debits_more_than_reserved(
    meter: BillingMeter, ledger: InMemoryCreditLedger, user: uuid.UUID
) -> None:
    run_id = uuid.uuid4()
    await meter.start_run(run_id, user, "0.20")
    await meter.record_cost(run_id, "0.75")  # cost overran the reservation
    result = await meter.settle(run_id, "completed")
    assert (result.debited, result.released) == (20, 0)
    assert ledger.balance(user) == 80


async def test_settle_rejects_unknown_outcome(meter: BillingMeter, user: uuid.UUID) -> None:
    run_id = uuid.uuid4()
    await meter.start_run(run_id, user, "0.10")
    with pytest.raises(MeteringError):
        await meter.settle(run_id, "paused")


async def test_record_cost_counts_towards_generation_caps(meter: BillingMeter, user: uuid.UUID) -> None:
    run_id = uuid.uuid4()
    await meter.start_run(run_id, user, "0.10")
    await meter.record_cost(run_id, "0.07")
    decision = await meter.caps.check_generation(user)
    spent = {s.kind: s.spent for s in decision.statuses}
    assert spent == {"gen_user": D("0.07"), "gen_platform": D("0.07")}
