"""Property test: cost report reconciliation (paid-access task 10.9; Req 28.8).

Random sets of ended generation runs (Program_Builder and catalogue) with USD
costs at the stored 6 dp precision, random ledger debits per run (exact, off by
some Credits, or missing) and a random ``usd_per_credit``:

* :func:`reconcile` and :func:`build_report` flag a run exactly when its debited
  Credits differ from ``ceil(cost / usd_per_credit)``, computed here by an
  independent ``Fraction`` oracle and cross-checked with :func:`estimate_credits`;
* catalogue runs are never reconciled, even when debits exist for their ids;
* the report totals equal the sums of its cost lines, and the run-backed lines
  equal the sums of their runs' LLM / voice split.
"""

# Feature: paid-access-security-and-assistant, Property 75: Cost report reconciliation

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.billing.cost_report import RUN_SOURCES, SOURCES, RunCost, build_report, reconcile
from ddi_ai.billing.metering import estimate_credits

T0 = datetime(2026, 6, 1, 3, 0, tzinfo=UTC)
MONTH = "2026-05"
USD_Q = Decimal("0.000001")

usd6 = st.integers(0, 50_000_000).map(lambda n: Decimal(n) * USD_Q)  # 0 .. 50 USD
rates6 = st.integers(1, 2_000_000).map(lambda n: Decimal(n) * USD_Q)  # 0.000001 .. 2 USD per Credit


def ceil_oracle(usd: Decimal, rate: Decimal) -> int:
    ratio = Fraction(usd) / Fraction(rate)
    return -((-ratio.numerator) // ratio.denominator)


@st.composite
def scenarios(draw):
    rate = draw(rates6)
    ids = draw(st.lists(st.uuids(), unique=True, max_size=12))
    runs: list[RunCost] = []
    debits = {}
    for run_id in ids:
        source = draw(st.sampled_from(RUN_SOURCES))
        total = draw(usd6)
        voice = draw(st.one_of(st.just(Decimal(0)), usd6))  # may exceed total: clamped by the split
        state = draw(st.sampled_from((None, "settled", "running"))) if source == "program_builder" else None
        runs.append(RunCost(run_id, source, total, voice, state))
        expected = ceil_oracle(total, rate)
        debit = draw(
            st.one_of(
                st.just(expected),  # reconciled
                st.integers(-5, 5).filter(lambda d: d != 0).map(lambda d: max(expected + d, 0)),
                st.none(),  # no debit rows
            )
        )
        if debit is not None:
            debits[run_id] = debit
    assistant = draw(usd6)
    metered = draw(usd6)
    return rate, runs, debits, assistant, metered


def _d(text: str) -> Decimal:
    return Decimal(text)


@settings(max_examples=200, deadline=None)
@given(scenarios())
def test_reconcile_flags_exactly_mismatched_program_builder_runs(scenario) -> None:
    """**Validates: Requirements 28.8**"""
    rate, runs, debits, _, _ = scenario
    billed = [r for r in runs if r.source == "program_builder"]
    checked = reconcile(runs, debits, rate)

    assert [r.run_id for r in checked] == sorted((r.run_id for r in billed), key=str)
    by_id = {r.run_id: r for r in billed}
    for entry in checked:
        run = by_id[entry.run_id]
        expected = ceil_oracle(run.total_usd, rate)
        assert entry.expected_credits == expected == estimate_credits(run.total_usd, rate)
        assert entry.debited_credits == debits.get(run.run_id, 0)
        assert entry.mismatch == (entry.debited_credits != expected)
        assert entry.difference == entry.debited_credits - expected
        assert entry.billing_state == run.billing_state


@settings(max_examples=200, deadline=None)
@given(scenarios())
def test_report_flags_and_totals(scenario) -> None:
    """**Validates: Requirements 28.8**"""
    rate, runs, debits, assistant, metered = scenario
    report = build_report(
        MONTH,
        runs,
        debits,
        assistant_usd=assistant,
        metered_generation_usd=metered,
        usd_per_credit=rate,
        generated_at=T0,
    )

    # Reconciliation: exactly the Program_Builder runs, flagged iff debited != ceil(cost / rate).
    billed = {r.run_id: r for r in runs if r.source == "program_builder"}
    catalogue_ids = {str(r.run_id) for r in runs if r.source == "catalogue"}
    expected_flagged = {
        str(rid) for rid, r in billed.items() if debits.get(rid, 0) != ceil_oracle(r.total_usd, rate)
    }
    recon = report["reconciliation"]
    listed = {entry["run_id"] for entry in recon["runs"]}
    assert listed == {str(rid) for rid in billed}
    assert not listed & catalogue_ids
    assert {entry["run_id"] for entry in recon["runs"] if entry["mismatch"]} == expected_flagged
    assert recon["checked"] == len(billed)
    assert recon["mismatches"] == len(expected_flagged)
    assert _d(report["usd_per_credit"]) == rate

    # Lines: run-backed sources sum their runs' split; assistant is LLM only.
    lines = {line["source"]: line for line in report["lines"]}
    assert list(lines) == list(SOURCES)
    for source in RUN_SOURCES:
        mine = [r for r in runs if r.source == source]
        voice = sum((min(r.voice_usd, r.total_usd) for r in mine), Decimal(0))
        total = sum((r.total_usd for r in mine), Decimal(0))
        assert lines[source]["runs"] == len(mine)
        assert _d(lines[source]["voice_usd"]) == voice
        assert _d(lines[source]["llm_usd"]) == total - voice
        assert _d(lines[source]["total_usd"]) == total
    assert lines["assistant"]["runs"] is None
    assert _d(lines["assistant"]["llm_usd"]) == assistant
    assert _d(lines["assistant"]["voice_usd"]) == 0

    # Totals equal the sum of the lines; each line's total is its LLM + voice.
    for line in lines.values():
        assert _d(line["total_usd"]) == _d(line["llm_usd"]) + _d(line["voice_usd"])
    totals = report["totals"]
    for column in ("llm_usd", "voice_usd", "total_usd"):
        assert _d(totals[column]) == sum((_d(line[column]) for line in lines.values()), Decimal(0))
    assert _d(report["metered_generation_usd"]) == metered
