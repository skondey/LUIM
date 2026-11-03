"""Property test: Credit estimate rounding (paid-access task 10.4; Req 11.1, 11.4).

* ``estimate_credits(usd, rate)`` equals ``ceil(usd / rate)`` computed by an
  independent exact oracle (``Fraction`` floor division) for any non-negative
  Decimal ``usd`` and positive Decimal ``rate``, including values with more
  significant digits than Decimal's default 28-digit context.
* The settled debit is ``min(ceil(actual / rate), reserved)``: checked on
  :func:`settlement_debit` directly and end to end through
  :class:`BillingMeter` with an :class:`InMemoryCreditLedger`, where the
  difference between reserved and debited Credits is released.
"""

# Feature: paid-access-security-and-assistant, Property 49: Credit estimate rounding

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.billing.caps import CapLimits, CapService, InMemoryCostUsageStore
from ddi_ai.billing.ledger import InMemoryCreditLedger
from ddi_ai.billing.metering import (
    BillingMeter,
    InMemoryRunBillingStore,
    Reservation,
    RunBilling,
    estimate_credits,
    settlement_debit,
)

T0 = datetime(2026, 5, 10, 8, 0, tzinfo=UTC)
USD_Q = Decimal("0.000001")


def ceil_oracle(usd: Decimal, rate: Decimal) -> int:
    """``ceil(usd / rate)`` via exact rationals: ``-((-p) // q)``."""
    ratio = Fraction(usd) / Fraction(rate)
    return -((-ratio.numerator) // ratio.denominator)


def exact_decimal(max_mantissa: int, max_exp: int, *, min_mantissa: int = 0) -> st.SearchStrategy[Decimal]:
    """Decimals ``m * 10**-e`` built from strings, so no context rounding is applied."""
    return st.builds(
        lambda m, e: Decimal(f"{m}E-{e}"),
        st.integers(min_mantissa, max_mantissa),
        st.integers(0, max_exp),
    )


usd_values = st.one_of(st.just(Decimal(0)), exact_decimal(10**40, 40))
rates = exact_decimal(10**30, 30, min_mantissa=1)
usd6 = st.integers(0, 50_000_000).map(lambda n: Decimal(n) * USD_Q)  # 0 .. 50 USD, 6 dp
rates6 = st.integers(1, 2_000_000).map(lambda n: Decimal(n) * USD_Q)  # 0.000001 .. 2 USD per Credit


@settings(max_examples=200, deadline=None)
@given(usd=usd_values, rate=rates)
def test_estimate_is_exact_ceiling(usd: Decimal, rate: Decimal) -> None:
    """**Validates: Requirements 11.1, 11.4**"""
    credits = estimate_credits(usd, rate)
    assert isinstance(credits, int)
    assert credits == ceil_oracle(usd, rate)
    # Smallest whole number of Credits whose value covers the cost.
    assert Fraction(credits) * Fraction(rate) >= Fraction(usd)
    if credits > 0:
        assert Fraction(credits - 1) * Fraction(rate) < Fraction(usd)
    assert (credits == 0) == (usd == 0)


@settings(max_examples=200, deadline=None)
@given(
    actual=usd_values,
    rate=rates,
    amounts=st.lists(st.integers(1, 10**6), max_size=4),
)
def test_settlement_debit_is_capped_ceiling(actual: Decimal, rate: Decimal, amounts: list[int]) -> None:
    """**Validates: Requirements 11.4**"""
    run = RunBilling(
        run_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        reservations=tuple(Reservation(i + 1, a) for i, a in enumerate(amounts)),
        estimate_usd=Decimal(0),
        actual_usd=actual,
    )
    assert settlement_debit(run, rate) == min(ceil_oracle(actual, rate), sum(amounts))


@settings(max_examples=150, deadline=None)
@given(
    rate=rates6,
    estimate=usd6,
    costs=st.lists(usd6, max_size=5),
    extra=st.integers(0, 50),
)
def test_meter_estimate_and_settled_debit(rate: Decimal, estimate: Decimal, costs: list[Decimal], extra: int) -> None:
    """**Validates: Requirements 11.1, 11.4**"""

    async def scenario() -> None:
        ledger = InMemoryCreditLedger(clock=lambda: T0)
        caps = CapService(
            InMemoryCostUsageStore(),
            CapLimits(gen_user=Decimal(10**9), gen_platform=Decimal(10**9)),
            clock=lambda: T0,
        )
        meter = BillingMeter(InMemoryRunBillingStore(ledger), caps, rate, clock=lambda: T0)
        user, run_id = uuid.uuid4(), uuid.uuid4()

        shown = meter.estimate_credits(estimate)  # the displayed estimate (Req 11.1)
        assert shown == ceil_oracle(estimate, rate)
        granted = shown + extra
        if granted > 0:
            ledger.grant(user, granted)

        run = await meter.start_run(run_id, user, estimate)
        assert run.reserved_credits == shown
        assert ledger.balance(user) == granted - shown

        for cost in costs:
            await meter.record_cost(run_id, cost)
        actual = sum(costs, Decimal(0))

        settlement = await meter.settle(run_id, "completed")
        expected_debit = min(ceil_oracle(actual, rate), shown)
        assert settlement.debited == expected_debit
        assert settlement.released == shown - expected_debit
        assert settlement.run.state == "settled"
        assert ledger.balance(user) == granted - expected_debit
        assert ledger.recompute(user) == ledger.balance(user)

    asyncio.run(scenario())
