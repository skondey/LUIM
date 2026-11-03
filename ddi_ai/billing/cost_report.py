"""Monthly cost report (paid-access task 10.8; Req 27.4, 28.8).

For each UTC calendar month the report splits LLM, voice synthesis and Assistant
spend in USD by source, and reconciles every Program_Builder run's recorded cost
against its Credit_Ledger debits.

Sources (one cost line each)
    ``program_builder``  generation runs with a ``program_runs_billing`` row (Learner
                         Custom_Course runs). Cost is the metered ``actual_usd``.
    ``catalogue``        generation runs without one (Admin catalogue production).
                         Cost is ``generation_runs.cost_usd``.
    ``assistant``        the ``asst_platform`` row of ``cost_usage`` for the month
                         (Assistant LLM spend recorded to 6 dp, Req 27.4). This row
                         is kept after the 30-day conversation purge; the message
                         rows are not. Assistant spend is all LLM, no voice.

    A run belongs to the month in which it ended (``finished_at``, else
    ``updated_at``), and only runs in a terminal state (completed, failed,
    cancelled) are counted. A run still going at month end is reported in the
    month it ends. The voice part of a run is the narration cost checkpointed by
    the VOICE phase (``checkpoint.state.execute.narration.cost_usd``), clamped to
    the run's total; the rest is LLM (research, scripts, visuals, QA).

    ``metered_generation_usd`` is the ``gen_platform`` row of ``cost_usage`` for the
    month: Program_Builder spend by the time it was recorded, for cross-checking.

Reconciliation (Property 75)
    For each Program_Builder run: ``expected_credits = ceil(cost / usd_per_credit)``
    (exact, :func:`~ddi_ai.billing.metering.estimate_credits`) and
    ``debited_credits`` = the sum of the run's ``debit`` rows in ``credit_ledger``.
    A run is flagged exactly when the two differ (for example a settlement capped
    at the reservation, or a run not settled yet). ``usd_per_credit`` is the
    operator setting ``billing.usd_per_credit``; the report stores the rate it used.

Storage and reading
    :class:`CostReportService` builds a report from a :class:`CostDataSource`
    (:class:`SqlCostData` on PostgreSQL, :class:`InMemoryCostData` in tests) and
    saves it in a :class:`CostReportStore` (:class:`FileCostReportStore`:
    ``private/cost_reports/YYYY-MM.json`` in the FileStorage, never served
    publicly). Generation is idempotent: a stored month is not rebuilt unless
    ``replace=True``. The ``billing.monthly_cost_report`` beat job
    (:mod:`ddi_ai.workers.billing`) runs hourly on days 1-3 of each month and
    produces the previous month's report (Req 28.8: within 3 days of month end).

    :class:`StoredCostReports` is the Admin routes' ``CostReportSource``
    (``app.state.cost_reports``): ``months()``, ``report(month)`` (JSON-ready dict)
    and ``report_csv(month)`` (:func:`report_to_csv`, columns :data:`CSV_COLUMNS`).
    Reports hold run ids and amounts only, no user ids or other PII.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import re
import threading
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol

from ddi_ai.billing.caps import PLATFORM_SCOPE_ID, parse_usd, to_usd
from ddi_ai.billing.metering import MeteringConfigError, estimate_credits

__all__ = [
    "CSV_COLUMNS",
    "REPORT_KEY_PREFIX",
    "REPORT_VERSION",
    "RUN_SOURCES",
    "SOURCES",
    "CostDataSource",
    "CostReportError",
    "CostReportService",
    "CostReportStore",
    "FileCostReportStore",
    "InMemoryCostData",
    "InMemoryCostReportStore",
    "RunCost",
    "RunReconciliation",
    "SqlCostData",
    "StoredCostReports",
    "build_report",
    "month_bounds",
    "month_of",
    "narration_cost",
    "parse_month",
    "previous_month",
    "reconcile",
    "report_to_csv",
    "split_run_cost",
]

logger = logging.getLogger(__name__)

Source = Literal["program_builder", "catalogue", "assistant"]
RunSource = Literal["program_builder", "catalogue"]
SOURCES: tuple[str, ...] = ("program_builder", "catalogue", "assistant")
RUN_SOURCES: tuple[str, ...] = ("program_builder", "catalogue")
TERMINAL_RUN_STATUSES: tuple[str, ...] = ("completed", "failed", "cancelled")
ASSISTANT_SCOPE = "asst_platform"
GENERATION_SCOPE = "gen_platform"
REPORT_VERSION = 1
REPORT_KEY_PREFIX = "private/cost_reports/"
REPORT_SUFFIX = ".json"
MISMATCH_FLAG = "mismatch"

CSV_COLUMNS: tuple[str, ...] = (
    "month",
    "section",  # cost | total | metered | reconciliation
    "source",
    "run_id",
    "runs",
    "llm_usd",
    "voice_usd",
    "total_usd",
    "usd_per_credit",
    "expected_credits",
    "debited_credits",
    "difference",  # debited - expected
    "flag",  # "mismatch" or empty
)

_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_ZERO = Decimal(0)


class CostReportError(ValueError):
    """Invalid month or report data."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


# --- months -------------------------------------------------------------------------------


def parse_month(month: object) -> tuple[int, int]:
    """``(year, month)`` of a ``YYYY-MM`` string; :class:`CostReportError` otherwise."""
    match = _MONTH_RE.match(month) if isinstance(month, str) else None
    if match is None:
        raise CostReportError("month must be YYYY-MM")
    return int(match.group(1)), int(match.group(2))


def month_bounds(month: str) -> tuple[datetime, datetime]:
    """``[start, end)`` of the UTC calendar month."""
    year, mon = parse_month(month)
    start = datetime(year, mon, 1, tzinfo=UTC)
    end = datetime(year + 1, 1, 1, tzinfo=UTC) if mon == 12 else datetime(year, mon + 1, 1, tzinfo=UTC)
    return start, end


def _aware(at: datetime) -> datetime:
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise CostReportError("timestamps must be timezone-aware datetimes")
    return at.astimezone(UTC)


def month_of(at: datetime) -> str:
    """``YYYY-MM`` (UTC) containing ``at``."""
    return _aware(at).strftime("%Y-%m")


def previous_month(now: datetime) -> str:
    """The calendar month (UTC) before the one containing ``now``."""
    at = _aware(now)
    year, mon = (at.year - 1, 12) if at.month == 1 else (at.year, at.month - 1)
    return f"{year:04d}-{mon:02d}"


# --- money --------------------------------------------------------------------------------


def _usd_text(value: Decimal) -> str:
    return format(to_usd(value), "f")


def _rate(usd_per_credit: object) -> Decimal:
    """The configured rate, refused with :class:`MeteringConfigError` when unset or not positive."""
    estimate_credits(0, usd_per_credit)  # validates: None / <= 0 / not a number raise
    return parse_usd(usd_per_credit, "billing.usd_per_credit")


def narration_cost(checkpoint: object) -> Decimal:
    """Voice synthesis cost checkpointed by the VOICE phase; 0 when absent or unreadable."""
    try:
        value = checkpoint["state"]["execute"]["narration"]["cost_usd"]  # type: ignore[index]
    except (KeyError, TypeError, IndexError):
        return _ZERO
    if value is None or isinstance(value, bool):
        return _ZERO
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return _ZERO
    return amount if amount.is_finite() and amount > 0 else _ZERO


def split_run_cost(total_usd: Decimal, voice_usd: Decimal) -> tuple[Decimal, Decimal]:
    """``(llm, voice)`` of a run: voice clamped to ``[0, total]``, the rest LLM."""
    total = max(total_usd, _ZERO)
    voice = min(max(voice_usd, _ZERO), total)
    return total - voice, voice


# --- model --------------------------------------------------------------------------------


@dataclass(frozen=True)
class RunCost:
    """One ended generation run. ``billing_state`` is the ``program_runs_billing`` state."""

    run_id: uuid.UUID
    source: RunSource
    total_usd: Decimal
    voice_usd: Decimal = _ZERO
    billing_state: str | None = None

    def __post_init__(self) -> None:
        if self.source not in RUN_SOURCES:
            raise CostReportError(f"run source must be one of {', '.join(RUN_SOURCES)}")
        object.__setattr__(self, "total_usd", parse_usd(self.total_usd, "total_usd"))
        object.__setattr__(self, "voice_usd", parse_usd(self.voice_usd, "voice_usd"))

    @property
    def split(self) -> tuple[Decimal, Decimal]:
        return split_run_cost(self.total_usd, self.voice_usd)


@dataclass(frozen=True)
class RunReconciliation:
    """Recorded cost in Credits against the run's ledger debits (Req 28.8)."""

    run_id: uuid.UUID
    billing_state: str | None
    cost_usd: Decimal
    expected_credits: int
    debited_credits: int

    @property
    def difference(self) -> int:
        return self.debited_credits - self.expected_credits

    @property
    def mismatch(self) -> bool:
        return self.expected_credits != self.debited_credits

    def to_json(self) -> dict[str, Any]:
        return {
            "run_id": str(self.run_id),
            "billing_state": self.billing_state,
            "cost_usd": _usd_text(self.cost_usd),
            "expected_credits": self.expected_credits,
            "debited_credits": self.debited_credits,
            "difference": self.difference,
            "mismatch": self.mismatch,
        }


def reconcile(
    runs: Iterable[RunCost], debits: Mapping[uuid.UUID, int], usd_per_credit: object
) -> list[RunReconciliation]:
    """One entry per Program_Builder run, ordered by run id; catalogue runs are not billed."""
    rate = _rate(usd_per_credit)
    out = [
        RunReconciliation(
            run_id=run.run_id,
            billing_state=run.billing_state,
            cost_usd=run.total_usd,
            expected_credits=estimate_credits(run.total_usd, rate),
            debited_credits=int(debits.get(run.run_id, 0)),
        )
        for run in runs
        if run.source == "program_builder"
    ]
    return sorted(out, key=lambda r: str(r.run_id))


def build_report(
    month: str,
    runs: Iterable[RunCost],
    debits: Mapping[uuid.UUID, int],
    *,
    assistant_usd: object,
    metered_generation_usd: object,
    usd_per_credit: object,
    generated_at: datetime,
) -> dict[str, Any]:
    """The JSON-ready report for ``month`` (see module docstring); pure."""
    parse_month(month)
    rate = _rate(usd_per_credit)
    run_list = list(runs)
    llm: dict[str, Decimal] = {s: _ZERO for s in SOURCES}
    voice: dict[str, Decimal] = {s: _ZERO for s in SOURCES}
    counts: dict[str, int] = {s: 0 for s in RUN_SOURCES}
    for run in run_list:
        run_llm, run_voice = run.split
        llm[run.source] += run_llm
        voice[run.source] += run_voice
        counts[run.source] += 1
    llm["assistant"] = parse_usd(assistant_usd, "assistant_usd")

    lines = [
        {
            "source": s,
            "runs": counts.get(s),
            "llm_usd": _usd_text(llm[s]),
            "voice_usd": _usd_text(voice[s]),
            "total_usd": _usd_text(llm[s] + voice[s]),
        }
        for s in SOURCES
    ]
    total_llm, total_voice = sum(llm.values(), _ZERO), sum(voice.values(), _ZERO)
    checked = reconcile(run_list, debits, rate)
    return {
        "version": REPORT_VERSION,
        "month": month,
        "generated_at": _aware(generated_at).isoformat(),
        "currency": "USD",
        "usd_per_credit": format(rate, "f"),
        "lines": lines,
        "totals": {
            "llm_usd": _usd_text(total_llm),
            "voice_usd": _usd_text(total_voice),
            "total_usd": _usd_text(total_llm + total_voice),
        },
        "metered_generation_usd": _usd_text(parse_usd(metered_generation_usd, "metered_generation_usd")),
        "reconciliation": {
            "checked": len(checked),
            "mismatches": sum(1 for r in checked if r.mismatch),
            "runs": [r.to_json() for r in checked],
        },
    }


def report_to_csv(report: Mapping[str, Any]) -> str:
    """CSV text of a report (header :data:`CSV_COLUMNS`); values only from the stored report."""
    month = str(report.get("month", ""))
    rate = str(report.get("usd_per_credit", ""))
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, restval="", extrasaction="ignore")
    writer.writeheader()
    for line in report.get("lines", ()):
        runs = line.get("runs")
        writer.writerow({
            "month": month,
            "section": "cost",
            "source": line.get("source", ""),
            "runs": "" if runs is None else runs,
            "llm_usd": line.get("llm_usd", ""),
            "voice_usd": line.get("voice_usd", ""),
            "total_usd": line.get("total_usd", ""),
        })
    totals = report.get("totals") or {}
    writer.writerow({
        "month": month,
        "section": "total",
        "source": "all",
        "llm_usd": totals.get("llm_usd", ""),
        "voice_usd": totals.get("voice_usd", ""),
        "total_usd": totals.get("total_usd", ""),
    })
    writer.writerow({
        "month": month,
        "section": "metered",
        "source": "program_builder",
        "total_usd": report.get("metered_generation_usd", ""),
    })
    for run in (report.get("reconciliation") or {}).get("runs", ()):
        writer.writerow({
            "month": month,
            "section": "reconciliation",
            "source": "program_builder",
            "run_id": run.get("run_id", ""),
            "total_usd": run.get("cost_usd", ""),
            "usd_per_credit": rate,
            "expected_credits": run.get("expected_credits", ""),
            "debited_credits": run.get("debited_credits", ""),
            "difference": run.get("difference", ""),
            "flag": MISMATCH_FLAG if run.get("mismatch") else "",
        })
    return buf.getvalue()


# --- data port ----------------------------------------------------------------------------


class CostDataSource(Protocol):
    async def ended_runs(self, start: datetime, end: datetime) -> list[RunCost]:
        """Generation runs in a terminal state that ended in ``[start, end)``."""
        ...

    async def run_debits(self, run_ids: Sequence[uuid.UUID]) -> Mapping[uuid.UUID, int]:
        """Total ``debit`` Credits per run id (runs without debits may be absent)."""
        ...

    async def platform_usage(self, scope: str, period: str) -> Decimal:
        """``cost_usage.usd`` of ``(scope, 'platform', period)``; 0 when there is no row."""
        ...


class InMemoryCostData:
    """:class:`CostDataSource` over in-memory runs, debits and an optional cost-usage store."""

    def __init__(self, usage: Any | None = None) -> None:
        self.usage = usage  # e.g. InMemoryCostUsageStore; async get(scope, scope_id, period)
        self._runs: list[tuple[datetime, RunCost]] = []
        self._debits: dict[uuid.UUID, int] = {}
        self._usage: dict[tuple[str, str], Decimal] = {}
        self._lock = threading.Lock()

    def add_run(self, run: RunCost, ended_at: datetime) -> None:
        with self._lock:
            self._runs.append((_aware(ended_at), run))

    def add_debit(self, run_id: uuid.UUID, credits: int) -> None:
        with self._lock:
            self._debits[run_id] = self._debits.get(run_id, 0) + int(credits)

    def add_ledger_entries(self, entries: Iterable[Any]) -> None:
        """Record the ``debit`` rows of :class:`~ddi_ai.billing.ledger.LedgerEntry` objects."""
        for entry in entries:
            if entry.kind == "debit" and entry.run_id is not None:
                self.add_debit(entry.run_id, entry.amount)

    def set_usage(self, scope: str, period: str, usd: object) -> None:
        with self._lock:
            self._usage[(scope, period)] = parse_usd(usd)

    async def ended_runs(self, start: datetime, end: datetime) -> list[RunCost]:
        with self._lock:
            return [run for ended, run in self._runs if start <= ended < end]

    async def run_debits(self, run_ids: Sequence[uuid.UUID]) -> Mapping[uuid.UUID, int]:
        wanted = set(run_ids)
        with self._lock:
            return {rid: n for rid, n in self._debits.items() if rid in wanted}

    async def platform_usage(self, scope: str, period: str) -> Decimal:
        with self._lock:
            preset = self._usage.get((scope, period))
        if preset is not None:
            return preset
        if self.usage is not None:
            return (await self.usage.get(scope, PLATFORM_SCOPE_ID, period)).usd
        return _ZERO


def _default_sessionmaker() -> Callable[[], Any]:
    from ddi_ai.db.session import get_async_sessionmaker

    return get_async_sessionmaker()


class SqlCostData:
    """:class:`CostDataSource` on PostgreSQL (``generation_runs``, ``program_runs_billing``,
    ``credit_ledger``, ``cost_usage``); read-only."""

    def __init__(self, sessionmaker: Callable[[], Any] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            self._sessionmaker = _default_sessionmaker()
        return self._sessionmaker

    async def ended_runs(self, start: datetime, end: datetime) -> list[RunCost]:
        from sqlalchemy import func, select

        from ddi_ai.db.tables import GenerationRun, ProgramRunBilling

        gr, prb = GenerationRun.__table__, ProgramRunBilling.__table__
        ended = func.coalesce(gr.c.finished_at, gr.c.updated_at)
        stmt = (
            select(
                gr.c.id,
                gr.c.cost_usd,
                gr.c.checkpoint,
                prb.c.run_id.label("billed_run_id"),
                prb.c.actual_usd,
                prb.c.state,
            )
            .select_from(gr.outerjoin(prb, prb.c.run_id == gr.c.id))
            .where(gr.c.status.in_(TERMINAL_RUN_STATUSES), ended >= start, ended < end)
        )
        async with self._maker()() as session:
            rows = (await session.execute(stmt)).all()
        out = []
        for row in rows:
            voice = narration_cost(row.checkpoint)
            if row.billed_run_id is not None:
                out.append(RunCost(row.id, "program_builder", Decimal(row.actual_usd), voice, row.state))
            else:
                out.append(RunCost(row.id, "catalogue", Decimal(row.cost_usd), voice))
        return out

    async def run_debits(self, run_ids: Sequence[uuid.UUID]) -> Mapping[uuid.UUID, int]:
        from sqlalchemy import func, select

        from ddi_ai.db.tables import CreditLedgerEntry

        ids = list(dict.fromkeys(run_ids))
        if not ids:
            return {}
        ledger = CreditLedgerEntry.__table__
        stmt = (
            select(ledger.c.run_id, func.sum(ledger.c.amount))
            .where(ledger.c.kind == "debit", ledger.c.run_id.in_(ids))
            .group_by(ledger.c.run_id)
        )
        async with self._maker()() as session:
            rows = (await session.execute(stmt)).all()
        return {row[0]: int(row[1] or 0) for row in rows}

    async def platform_usage(self, scope: str, period: str) -> Decimal:
        from sqlalchemy import select

        from ddi_ai.db.tables import CostUsage

        t = CostUsage.__table__
        stmt = select(t.c.usd).where(t.c.scope == scope, t.c.scope_id == PLATFORM_SCOPE_ID, t.c.period == period)
        async with self._maker()() as session:
            value = (await session.execute(stmt)).scalar_one_or_none()
        return _ZERO if value is None else Decimal(value)


# --- report store ---------------------------------------------------------------------------


class CostReportStore(Protocol):
    async def save(self, report: Mapping[str, Any]) -> None: ...

    async def load(self, month: str) -> dict[str, Any] | None: ...

    async def months(self) -> list[str]:
        """Stored months, newest first."""
        ...


class InMemoryCostReportStore:
    def __init__(self) -> None:
        self.reports: dict[str, dict[str, Any]] = {}

    async def save(self, report: Mapping[str, Any]) -> None:
        month = str(report["month"])
        parse_month(month)
        self.reports[month] = json.loads(json.dumps(report))  # stored as JSON, like the file store

    async def load(self, month: str) -> dict[str, Any] | None:
        stored = self.reports.get(month)
        return None if stored is None else json.loads(json.dumps(stored))

    async def months(self) -> list[str]:
        return sorted(self.reports, reverse=True)


class FileCostReportStore:
    """One JSON file per month at ``private/cost_reports/YYYY-MM.json`` in a FileStorage."""

    def __init__(self, storage: Any, prefix: str = REPORT_KEY_PREFIX) -> None:
        self.storage = storage
        self.prefix = prefix if prefix.endswith("/") else prefix + "/"

    def key(self, month: str) -> str:
        parse_month(month)  # also keeps the key inside the prefix
        return f"{self.prefix}{month}{REPORT_SUFFIX}"

    async def save(self, report: Mapping[str, Any]) -> None:
        data = json.dumps(report, sort_keys=True, indent=2).encode("utf-8")
        await asyncio.to_thread(self.storage.save, self.key(str(report["month"])), data)

    async def load(self, month: str) -> dict[str, Any] | None:
        key = self.key(month)

        def read() -> bytes | None:
            return self.storage.read_bytes(key) if self.storage.exists(key) else None

        data = await asyncio.to_thread(read)
        return None if data is None else json.loads(data.decode("utf-8"))

    async def months(self) -> list[str]:
        keys = await asyncio.to_thread(self.storage.list, self.prefix.rstrip("/"))
        found = []
        for key in keys:
            name = key.rsplit("/", 1)[-1]
            if name.endswith(REPORT_SUFFIX) and _MONTH_RE.match(name[: -len(REPORT_SUFFIX)]):
                found.append(name[: -len(REPORT_SUFFIX)])
        return sorted(set(found), reverse=True)


class StoredCostReports:
    """The Admin routes' ``CostReportSource`` over a :class:`CostReportStore`."""

    def __init__(self, store: CostReportStore) -> None:
        self.store = store

    async def months(self) -> list[str]:
        return list(await self.store.months())

    async def report(self, month: str) -> Mapping[str, Any] | None:
        if not isinstance(month, str) or not _MONTH_RE.match(month):
            return None
        return await self.store.load(month)

    async def report_csv(self, month: str) -> str | None:
        report = await self.report(month)
        return None if report is None else report_to_csv(report)


# --- service --------------------------------------------------------------------------------


class CostReportService:
    """Builds and stores monthly reports. ``usd_per_credit`` is ``billing.usd_per_credit``."""

    def __init__(
        self,
        data: CostDataSource,
        store: CostReportStore,
        usd_per_credit: object,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.data = data
        self.store = store
        self._usd_per_credit = usd_per_credit
        self.clock = clock

    @classmethod
    def from_config(
        cls, config: Any, data: CostDataSource, store: CostReportStore, *, clock: Callable[[], datetime] = _utc_now
    ) -> CostReportService:
        """Rate from ``config.billing.usd_per_credit`` (:class:`MeteringConfigError` when unset)."""
        rate = config.billing.usd_per_credit
        if rate is None:
            raise MeteringConfigError("billing.usd_per_credit is not configured")
        return cls(data, store, rate, clock=clock)

    async def build(self, month: str) -> dict[str, Any]:
        rate = _rate(self._usd_per_credit)
        start, end = month_bounds(month)
        runs = await self.data.ended_runs(start, end)
        billed = [r.run_id for r in runs if r.source == "program_builder"]
        debits = await self.data.run_debits(billed) if billed else {}
        return build_report(
            month,
            runs,
            debits,
            assistant_usd=await self.data.platform_usage(ASSISTANT_SCOPE, month),
            metered_generation_usd=await self.data.platform_usage(GENERATION_SCOPE, month),
            usd_per_credit=rate,
            generated_at=self.clock(),
        )

    async def generate(self, month: str, *, replace: bool = False) -> tuple[dict[str, Any], bool]:
        """``(report, created)``: the stored report when present (unless ``replace``), else a new one."""
        parse_month(month)
        if not replace:
            existing = await self.store.load(month)
            if existing is not None:
                return existing, False
        report = await self.build(month)
        await self.store.save(report)
        recon = report["reconciliation"]
        logger.info(
            "cost report %s: total %s USD, %d run(s) checked, %d mismatch(es)",
            month, report["totals"]["total_usd"], recon["checked"], recon["mismatches"],
        )
        return report, True

    async def generate_previous_month(self, now: datetime | None = None) -> tuple[dict[str, Any], bool]:
        """The report of the month before ``now`` (the beat job, Req 28.8)."""
        return await self.generate(previous_month(now if now is not None else self.clock()))
