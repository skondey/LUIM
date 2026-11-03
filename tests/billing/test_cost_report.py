"""Monthly cost report (paid-access task 10.8; Req 27.4, 28.8).

Runs, ledger debits and cost usage come from in-memory fakes; the Program_Builder
debits are produced by the real :class:`BillingMeter` over the in-memory ledger.
"""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal as D

import pytest

from ddi_ai.billing.caps import CapLimits, CapService, InMemoryCostUsageStore
from ddi_ai.billing.cost_report import (
    CSV_COLUMNS,
    CostReportService,
    FileCostReportStore,
    InMemoryCostData,
    InMemoryCostReportStore,
    RunCost,
    StoredCostReports,
    month_bounds,
    narration_cost,
    previous_month,
    report_to_csv,
)
from ddi_ai.billing.ledger import InMemoryCreditLedger
from ddi_ai.billing.metering import BillingMeter, InMemoryRunBillingStore, MeteringConfigError
from ddi_ai.storage.files import LocalFileStorage

RATE = D("0.05")
MONTH = "2026-11"
IN_MONTH = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
REPORT_DAY = datetime(2026, 12, 2, 3, 15, tzinfo=UTC)


def _line(report: dict, source: str) -> dict:
    [line] = [x for x in report["lines"] if x["source"] == source]
    return line


def _service(data: InMemoryCostData, store=None, rate: object = RATE) -> CostReportService:
    return CostReportService(data, store or InMemoryCostReportStore(), rate, clock=lambda: REPORT_DAY)


# --- months -----------------------------------------------------------------------------


def test_month_helpers() -> None:
    assert previous_month(datetime(2027, 1, 1, 0, 15, tzinfo=UTC)) == "2026-12"
    assert previous_month(REPORT_DAY) == MONTH
    assert month_bounds("2026-12") == (datetime(2026, 12, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC))


def test_narration_cost_reads_the_voice_phase_checkpoint() -> None:
    assert narration_cost({"state": {"execute": {"narration": {"cost_usd": "0.40"}}}}) == D("0.40")
    assert narration_cost({"state": {"execute": {"placeholder": True}}}) == 0
    assert narration_cost(None) == 0
    assert narration_cost({"state": {"execute": {"narration": {"cost_usd": "nan"}}}}) == 0


# --- split by source ------------------------------------------------------------------------


async def test_costs_split_by_source_and_month() -> None:
    usage = InMemoryCostUsageStore()
    await usage.add("asst_platform", "platform", MONTH, D("1.234567"))
    await usage.add("asst_platform", "platform", "2026-10", D("9"))  # other month
    data = InMemoryCostData(usage=usage)
    data.add_run(RunCost(uuid.uuid4(), "program_builder", D("1.00"), D("0.40"), "settled"), IN_MONTH)
    data.add_run(RunCost(uuid.uuid4(), "catalogue", D("2.50"), D("1.00")), IN_MONTH)
    data.add_run(RunCost(uuid.uuid4(), "catalogue", D("0.50")), datetime(2026, 11, 30, 23, 59, tzinfo=UTC))
    data.add_run(RunCost(uuid.uuid4(), "catalogue", D("7")), datetime(2026, 12, 1, tzinfo=UTC))  # next month
    data.add_run(RunCost(uuid.uuid4(), "catalogue", D("7")), datetime(2026, 10, 31, 23, 59, tzinfo=UTC))
    # Voice above the run total is clamped: the run is all voice.
    data.add_run(RunCost(uuid.uuid4(), "program_builder", D("0.10"), D("0.30"), "settled"), IN_MONTH)

    report = await _service(data).build(MONTH)

    assert _line(report, "program_builder") == {
        "source": "program_builder", "runs": 2, "llm_usd": "0.600000", "voice_usd": "0.500000", "total_usd": "1.100000",
    }
    assert _line(report, "catalogue") == {
        "source": "catalogue", "runs": 2, "llm_usd": "2.000000", "voice_usd": "1.000000", "total_usd": "3.000000",
    }
    assert _line(report, "assistant") == {
        "source": "assistant", "runs": None, "llm_usd": "1.234567", "voice_usd": "0.000000", "total_usd": "1.234567",
    }
    assert report["totals"] == {"llm_usd": "3.834567", "voice_usd": "1.500000", "total_usd": "5.334567"}
    assert report["usd_per_credit"] == "0.05"
    assert report["month"] == MONTH


# --- reconciliation -------------------------------------------------------------------------


async def test_reconciliation_flags_runs_whose_debits_differ() -> None:
    ledger = InMemoryCreditLedger()
    usage = InMemoryCostUsageStore()
    uid = uuid.uuid4()
    ledger.grant(uid, 100)
    caps = CapService(usage, CapLimits(gen_user=D("100"), gen_platform=D("1000")), clock=lambda: IN_MONTH)
    meter = BillingMeter(InMemoryRunBillingStore(ledger), caps, RATE, clock=lambda: IN_MONTH)

    exact, capped, unsettled = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await meter.start_run(exact, uid, "0.20")  # reserves 4
    await meter.record_cost(exact, "0.13")  # ceil(0.13 / 0.05) = 3
    await meter.settle(exact, "completed")  # debits 3
    await meter.start_run(capped, uid, "0.10")  # reserves 2
    await meter.record_cost(capped, "0.30")  # 6 Credits of cost
    await meter.settle(capped, "completed")  # debit capped at the 2 reserved
    await meter.start_run(unsettled, uid, "0.05")
    await meter.record_cost(unsettled, "0.05")  # 1 Credit, nothing debited yet

    data = InMemoryCostData(usage=usage)
    for rid in (exact, capped, unsettled):
        run = await meter.store.get(rid)
        data.add_run(RunCost(rid, "program_builder", run.actual_usd, billing_state=run.state), IN_MONTH)
    data.add_run(RunCost(uuid.uuid4(), "catalogue", D("3")), IN_MONTH)  # not billed: not reconciled
    data.add_ledger_entries(ledger.entries(uid))

    report = await _service(data).build(MONTH)
    recon = report["reconciliation"]
    by_run = {r["run_id"]: r for r in recon["runs"]}

    assert recon["checked"] == 3
    assert recon["mismatches"] == 2
    assert by_run[str(exact)] == {
        "run_id": str(exact), "billing_state": "settled", "cost_usd": "0.130000",
        "expected_credits": 3, "debited_credits": 3, "difference": 0, "mismatch": False,
    }
    assert (by_run[str(capped)]["expected_credits"], by_run[str(capped)]["debited_credits"]) == (6, 2)
    assert by_run[str(capped)]["difference"] == -4 and by_run[str(capped)]["mismatch"] is True
    assert by_run[str(unsettled)]["billing_state"] == "reserved"
    assert by_run[str(unsettled)]["debited_credits"] == 0 and by_run[str(unsettled)]["mismatch"] is True
    assert report["metered_generation_usd"] == "0.480000"  # gen_platform row written by the meter


async def test_unset_rate_refuses_to_build() -> None:
    with pytest.raises(MeteringConfigError):
        await _service(InMemoryCostData(), rate=None).build(MONTH)


# --- CSV ------------------------------------------------------------------------------------


async def test_csv_columns_and_rows() -> None:
    data = InMemoryCostData()
    flagged, matched = uuid.uuid4(), uuid.uuid4()
    data.add_run(RunCost(flagged, "program_builder", D("0.30"), D("0.10"), "settled"), IN_MONTH)
    data.add_run(RunCost(matched, "program_builder", D("0.05"), billing_state="settled"), IN_MONTH)
    data.add_debit(flagged, 2)
    data.add_debit(matched, 1)
    data.set_usage("asst_platform", MONTH, "0.25")

    text = report_to_csv(await _service(data).build(MONTH))
    reader = csv.DictReader(io.StringIO(text))
    rows = list(reader)

    assert tuple(reader.fieldnames or ()) == CSV_COLUMNS
    assert [(r["section"], r["source"]) for r in rows[:5]] == [
        ("cost", "program_builder"), ("cost", "catalogue"), ("cost", "assistant"),
        ("total", "all"), ("metered", "program_builder"),
    ]
    assert rows[0]["llm_usd"] == "0.250000" and rows[0]["voice_usd"] == "0.100000" and rows[0]["runs"] == "2"
    assert rows[2]["total_usd"] == "0.250000" and rows[2]["runs"] == ""
    recon = {r["run_id"]: r for r in rows if r["section"] == "reconciliation"}
    assert recon[str(flagged)]["expected_credits"] == "6" and recon[str(flagged)]["debited_credits"] == "2"
    assert recon[str(flagged)]["difference"] == "-4" and recon[str(flagged)]["flag"] == "mismatch"
    assert recon[str(matched)]["flag"] == "" and recon[str(matched)]["usd_per_credit"] == "0.05"
    assert all(r["month"] == MONTH for r in rows)


# --- empty month ----------------------------------------------------------------------------


async def test_empty_month_still_produces_a_zero_report() -> None:
    report = await _service(InMemoryCostData()).build(MONTH)

    assert [line["total_usd"] for line in report["lines"]] == ["0.000000"] * 3
    assert [line["runs"] for line in report["lines"]] == [0, 0, None]
    assert report["totals"]["total_usd"] == "0.000000"
    assert report["reconciliation"] == {"checked": 0, "mismatches": 0, "runs": []}
    rows = list(csv.DictReader(io.StringIO(report_to_csv(report))))
    assert [r["section"] for r in rows] == ["cost", "cost", "cost", "total", "metered"]


# --- storage and the Admin source -----------------------------------------------------------


async def test_generation_is_idempotent_and_readable_by_admin_source(tmp_path) -> None:
    store = FileCostReportStore(LocalFileStorage(tmp_path))
    data = InMemoryCostData()
    data.add_run(RunCost(uuid.uuid4(), "catalogue", D("1")), IN_MONTH)
    service = _service(data, store)

    first, created = await service.generate_previous_month()
    data.add_run(RunCost(uuid.uuid4(), "catalogue", D("5")), IN_MONTH)  # late data is not merged in
    again, created_again = await service.generate_previous_month()

    assert (first["month"], created, created_again) == (MONTH, True, False)
    assert again == first
    assert (tmp_path / "private" / "cost_reports" / f"{MONTH}.json").is_file()

    await service.generate("2026-10")
    source = StoredCostReports(store)
    assert await source.months() == [MONTH, "2026-10"]
    assert (await source.report(MONTH))["totals"]["total_usd"] == "1.000000"
    assert (await source.report_csv(MONTH)).splitlines()[0] == ",".join(CSV_COLUMNS)
    assert await source.report("2026-09") is None
    assert await source.report_csv("2026-09") is None
    assert await source.report("../../etc") is None


# --- beat job -------------------------------------------------------------------------------


@pytest.fixture
def _reset_jobs() -> Iterator[None]:
    from ddi_ai.workers.billing import set_billing_jobs

    yield
    set_billing_jobs(None)


def test_beat_runs_the_report_job_on_days_1_to_3(_reset_jobs) -> None:
    from ddi_ai.workers.billing import COST_REPORT_TASK_NAME, InMemoryBillingJobs, set_billing_jobs
    from ddi_ai.workers.celery_app import celery_settings, make_celery_app

    schedule = celery_settings("redis://localhost:6380/0")["beat_schedule"]
    [entry] = [e for e in schedule.values() if e["task"] == COST_REPORT_TASK_NAME]
    assert entry["schedule"].day_of_month == {1, 2, 3}

    store = InMemoryCostReportStore()
    set_billing_jobs(InMemoryBillingJobs(cost_reports=_service(InMemoryCostData(), store), clock=lambda: REPORT_DAY))
    app = make_celery_app(eager=True)
    task = app.tasks[COST_REPORT_TASK_NAME]

    assert task.apply().get() == {"month": MONTH, "created": True, "mismatches": 0}
    assert task.apply().get() == {"month": MONTH, "created": False, "mismatches": 0}
    assert list(store.reports) == [MONTH]
