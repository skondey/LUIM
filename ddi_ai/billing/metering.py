"""Program_Builder metering: Credit estimates, per-step checks and settlement (Req 11.1, 11.4, 11.5, 11.11).

Conversion
    ``estimate_credits(usd, usd_per_credit) = ceil(usd / usd_per_credit)`` in exact
    rational arithmetic (Decimal -> Fraction), so no precision limit or float
    rounding can move the result by a Credit (Req 11.1). The rate is
    ``billing.usd_per_credit`` (OPERATOR, no default).

Run lifecycle (``program_runs_billing.state``)
    ``reserved`` --pause--> ``paused`` --approve--> ``reserved``; any -> ``settled``.

    * :meth:`BillingMeter.start_run` checks the monthly caps (refused with
      :class:`~ddi_ai.billing.caps.CapRefused` when a cap is unset, 0 or reached,
      Req 11.6), then reserves ``estimate_credits(estimate_usd)`` atomically
      (:class:`~ddi_ai.billing.ledger.InsufficientCredits` carries the shortfall).
    * :meth:`BillingMeter.before_billable_step` runs before each LLM or TTS call:

      - ``stop``    the run is settled, or a generation cap refuses (Req 11.11, 28.7).
        The caller ends the run and calls :meth:`BillingMeter.settle`.
      - ``pause``   the run is already paused, or ``actual + step > reserved``
        (in Credits: ``estimate_credits(actual + step) > reserved_credits``,
        equivalent because ``ceil(x) > n`` iff ``x > n`` for whole ``n``). The run
        is marked ``paused``; ``additional_credits`` is the minimum extra
        reservation that lets this step run (Req 11.5).
      - ``proceed`` otherwise.

    * :meth:`BillingMeter.record_cost` adds a call's actual USD to the run and to
      the ``gen_user`` / ``gen_platform`` caps (which send the 80% / 100% alerts).
    * :meth:`BillingMeter.approve` reserves additional Credits and resumes.
    * :meth:`BillingMeter.settle` (complete, fail or cancel) debits
      ``min(estimate_credits(actual_usd), reserved_credits)`` across the run's
      reservations in order and releases the rest, via the Credit_Ledger
      ``settle`` operation (Req 11.4). Settling twice is a no-op.

Backends
    :class:`InMemoryRunBillingStore` (over :class:`InMemoryCreditLedger`) and
    :class:`SqlRunBillingStore` (``program_runs_billing`` + :class:`CreditLedger`)
    implement :class:`RunBillingStore`. The SQL store does each change in one
    transaction with the run row locked ``FOR UPDATE``, so a reservation and the
    run's ``reservation_ids``, or a settlement's ledger rows and ``state='settled'``,
    commit together.
"""

from __future__ import annotations

import math
import threading
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from typing import Any, Literal, Protocol

from ddi_ai.billing.caps import CapService, CapStatus, parse_usd, to_usd
from ddi_ai.billing.ledger import (
    CreditLedger,
    InMemoryCreditLedger,
    LedgerChange,
    ReservationClosed,
)

__all__ = [
    "BillingMeter",
    "InMemoryRunBillingStore",
    "MeteringConfigError",
    "MeteringError",
    "Outcome",
    "Reservation",
    "RunBilling",
    "RunBillingStore",
    "RunNotFound",
    "RunSettled",
    "Settlement",
    "SqlRunBillingStore",
    "StepDecision",
    "estimate_credits",
    "settlement_debit",
    "split_debit",
    "usd_per_credit_from_config",
]

RunState = Literal["reserved", "paused", "settled"]
Outcome = Literal["completed", "failed", "cancelled"]
StepAction = Literal["proceed", "pause", "stop"]
OUTCOMES: tuple[str, ...] = ("completed", "failed", "cancelled")


# --- errors ---------------------------------------------------------------------------


class MeteringError(Exception):
    """Base class for metering errors."""


class MeteringConfigError(MeteringError):
    """``billing.usd_per_credit`` is not configured or not positive."""


class RunNotFound(MeteringError):
    """No billing record exists for the run."""


class RunSettled(MeteringError):
    """The run is already settled; no more Credits can be reserved for it."""


# --- conversion ---------------------------------------------------------------------------


def _rate(usd_per_credit: object) -> Decimal:
    if usd_per_credit is None:
        raise MeteringConfigError("billing.usd_per_credit is not configured")
    try:
        rate = parse_usd(usd_per_credit, "billing.usd_per_credit")
    except ValueError as exc:
        raise MeteringConfigError(str(exc)) from exc
    if rate <= 0:
        raise MeteringConfigError("billing.usd_per_credit must be greater than 0")
    return rate


def estimate_credits(usd: object, usd_per_credit: object) -> int:
    """``ceil(usd / usd_per_credit)`` computed exactly (Req 11.1, 11.4)."""
    amount = parse_usd(usd)
    rate = _rate(usd_per_credit)
    return math.ceil(Fraction(amount) / Fraction(rate))


def usd_per_credit_from_config(config: Any) -> Decimal:
    """``config.billing.usd_per_credit``, refused with :class:`MeteringConfigError` when unset."""
    return _rate(config.billing.usd_per_credit)


# --- pure model -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Reservation:
    """A ``reserve`` ledger entry held by the run."""

    id: int
    amount: int


@dataclass(frozen=True)
class RunBilling:
    """One ``program_runs_billing`` row with its reservation amounts."""

    run_id: uuid.UUID
    user_id: uuid.UUID
    reservations: tuple[Reservation, ...]
    estimate_usd: Decimal
    actual_usd: Decimal = Decimal(0)
    state: RunState = "reserved"
    paused_at: datetime | None = None

    @property
    def reserved_credits(self) -> int:
        return sum(r.amount for r in self.reservations)

    @property
    def reservation_ids(self) -> list[int]:
        return [r.id for r in self.reservations]


def settlement_debit(run: RunBilling, usd_per_credit: object) -> int:
    """Credits to debit: the actual cost rounded up, never above what was reserved (Req 11.4)."""
    return min(estimate_credits(run.actual_usd, usd_per_credit), run.reserved_credits)


def split_debit(reservations: Iterable[Reservation], debit: int) -> list[tuple[int, int]]:
    """``(reservation_id, debit)`` per reservation, filling the oldest first."""
    left = debit
    plan = []
    for r in reservations:
        take = min(left, r.amount)
        plan.append((r.id, take))
        left -= take
    return plan


@dataclass(frozen=True)
class StepDecision:
    """Outcome of :meth:`BillingMeter.before_billable_step`."""

    action: StepAction
    reason: str  # ok | reservation_exhausted | awaiting_approval | settled | cap_unset | cap_disabled | cap_reached
    run: RunBilling
    cap: CapStatus | None = None
    additional_credits: int = 0

    @property
    def proceed(self) -> bool:
        return self.action == "proceed"


@dataclass(frozen=True)
class Settlement:
    """Result of :meth:`BillingMeter.settle`."""

    run: RunBilling
    outcome: str
    changes: tuple[LedgerChange, ...]
    already_settled: bool = False

    @property
    def debited(self) -> int:
        return sum(c.debited for c in self.changes)

    @property
    def released(self) -> int:
        return sum(c.released for c in self.changes)


# --- store port ---------------------------------------------------------------------------


class RunBillingStore(Protocol):
    async def open(
        self, run_id: uuid.UUID, user_id: uuid.UUID, estimate_usd: Decimal, credits: int
    ) -> RunBilling:
        """Reserve ``credits`` (none when 0) and create the run record, atomically."""
        ...

    async def get(self, run_id: uuid.UUID) -> RunBilling | None: ...

    async def add_cost(self, run_id: uuid.UUID, usd: Decimal) -> RunBilling: ...

    async def pause(self, run_id: uuid.UUID, now: datetime) -> RunBilling:
        """``reserved`` -> ``paused`` (other states unchanged); returns the current record."""
        ...

    async def extend(self, run_id: uuid.UUID, credits: int) -> RunBilling:
        """Reserve more Credits and resume (``paused`` -> ``reserved``); :class:`RunSettled` if settled."""
        ...

    async def settle(
        self, run_id: uuid.UUID, debit_for: Callable[[RunBilling], int]
    ) -> tuple[RunBilling, tuple[LedgerChange, ...], bool]:
        """Debit ``debit_for(run)`` across the reservations, release the rest, mark settled.

        Returns ``(run, ledger changes, newly_settled)``; an already settled run
        returns ``(run, (), False)`` and writes nothing.
        """
        ...


def _uuid(value: object, name: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise MeteringError(f"{name} must be a UUID") from exc


def _utc_now() -> datetime:
    return datetime.now(UTC)


# --- meter --------------------------------------------------------------------------------


class BillingMeter:
    """Orchestrator hooks for metered Program_Builder runs (see module docstring)."""

    def __init__(
        self,
        store: RunBillingStore,
        caps: CapService,
        usd_per_credit: object,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.store = store
        self.caps = caps
        self._usd_per_credit = usd_per_credit
        self.clock = clock

    @property
    def usd_per_credit(self) -> Decimal:
        return _rate(self._usd_per_credit)

    def estimate_credits(self, usd: object) -> int:
        return estimate_credits(usd, self.usd_per_credit)

    async def _run(self, run_id: object) -> RunBilling:
        run = await self.store.get(_uuid(run_id, "run_id"))
        if run is None:
            raise RunNotFound(f"no billing record for run {run_id}")
        return run

    async def start_run(self, run_id: object, user_id: object, estimate_usd: object) -> RunBilling:
        """Check caps, then reserve the estimate (Req 11.2, 11.3, 11.6). Nothing is written on refusal."""
        rid, uid = _uuid(run_id, "run_id"), _uuid(user_id, "user_id")
        estimate = parse_usd(estimate_usd, "estimate_usd")
        credits = self.estimate_credits(estimate)
        (await self.caps.check_generation(uid, self.clock())).raise_if_refused()
        return await self.store.open(rid, uid, to_usd(estimate, "estimate_usd"), credits)

    async def before_billable_step(self, run_id: object, step_estimate: object) -> StepDecision:
        """Decide whether the next LLM / TTS call may run (Req 11.5, 11.11, 28.7)."""
        step = parse_usd(step_estimate, "step_estimate")
        run = await self._run(run_id)
        if run.state == "settled":
            return StepDecision("stop", "settled", run)
        decision = await self.caps.check_generation(run.user_id, self.clock())
        blocking = decision.blocking
        if blocking is not None:
            return StepDecision("stop", f"cap_{blocking.state}", run, cap=blocking)
        if run.state == "paused":
            needed = max(0, self.estimate_credits(run.actual_usd + step) - run.reserved_credits)
            return StepDecision("pause", "awaiting_approval", run, additional_credits=needed)
        needed = self.estimate_credits(run.actual_usd + step) - run.reserved_credits
        if needed > 0:
            paused = await self.store.pause(run.run_id, self.clock())
            return StepDecision("pause", "reservation_exhausted", paused, additional_credits=needed)
        return StepDecision("proceed", "ok", run)

    async def record_cost(self, run_id: object, usd: object) -> RunBilling:
        """Add an LLM / TTS / Visual_Planner call's actual cost to the run and the monthly caps (Req 32.11)."""
        amount = to_usd(usd)
        run = await self._run(run_id)
        if amount == 0:
            return run
        run = await self.store.add_cost(run.run_id, amount)
        await self.caps.record_generation(run.user_id, amount, self.clock())
        return run

    async def approve(self, run_id: object, additional_credits: int) -> RunBilling:
        """Reserve ``additional_credits`` and resume a paused run (Req 11.5).

        :class:`~ddi_ai.billing.ledger.InsufficientCredits` means the Learner
        cannot cover it; the caller cancels the run and settles (Req 11.10).
        """
        if isinstance(additional_credits, bool) or not isinstance(additional_credits, int) or additional_credits < 1:
            raise MeteringError("additional_credits must be a whole number >= 1")
        run = await self._run(run_id)
        return await self.store.extend(run.run_id, additional_credits)

    async def settle(self, run_id: object, outcome: str) -> Settlement:
        """Debit the actual cost and release the rest when the run completes, fails or is cancelled (Req 11.4)."""
        if outcome not in OUTCOMES:
            raise MeteringError(f"outcome must be one of {', '.join(OUTCOMES)}")
        rate = self.usd_per_credit
        run = await self._run(run_id)
        settled, changes, newly = await self.store.settle(run.run_id, lambda r: settlement_debit(r, rate))
        return Settlement(run=settled, outcome=outcome, changes=changes, already_settled=not newly)


# --- in-memory backend --------------------------------------------------------------------


class InMemoryRunBillingStore:
    """Thread-safe in-memory ``program_runs_billing`` over an :class:`InMemoryCreditLedger`."""

    def __init__(self, ledger: InMemoryCreditLedger | None = None) -> None:
        self.ledger = ledger if ledger is not None else InMemoryCreditLedger()
        self._runs: dict[uuid.UUID, RunBilling] = {}
        self._lock = threading.Lock()

    def _get(self, run_id: uuid.UUID) -> RunBilling:
        run = self._runs.get(run_id)
        if run is None:
            raise RunNotFound(f"no billing record for run {run_id}")
        return run

    async def open(
        self, run_id: uuid.UUID, user_id: uuid.UUID, estimate_usd: Decimal, credits: int
    ) -> RunBilling:
        with self._lock:
            if run_id in self._runs:
                raise MeteringError(f"run {run_id} already has a billing record")
            reservations: tuple[Reservation, ...] = ()
            if credits > 0:
                entry = self.ledger.reserve(user_id, credits, run_id=run_id).entry
                assert entry is not None
                reservations = (Reservation(entry.id, entry.amount),)
            run = RunBilling(run_id=run_id, user_id=user_id, reservations=reservations, estimate_usd=estimate_usd)
            self._runs[run_id] = run
            return run

    async def get(self, run_id: uuid.UUID) -> RunBilling | None:
        with self._lock:
            return self._runs.get(run_id)

    async def add_cost(self, run_id: uuid.UUID, usd: Decimal) -> RunBilling:
        with self._lock:
            run = self._get(run_id)
            run = replace(run, actual_usd=run.actual_usd + usd)
            self._runs[run_id] = run
            return run

    async def pause(self, run_id: uuid.UUID, now: datetime) -> RunBilling:
        with self._lock:
            run = self._get(run_id)
            if run.state == "reserved":
                run = replace(run, state="paused", paused_at=now)
                self._runs[run_id] = run
            return run

    async def paused_before(self, cutoff: datetime) -> list[RunBilling]:
        """Paused runs whose pause began at or before ``cutoff`` (approval-window job, task 10.7)."""
        with self._lock:
            return [
                r for r in self._runs.values()
                if r.state == "paused" and r.paused_at is not None and r.paused_at <= cutoff
            ]

    async def extend(self, run_id: uuid.UUID, credits: int) -> RunBilling:
        with self._lock:
            run = self._get(run_id)
            if run.state == "settled":
                raise RunSettled(f"run {run_id} is already settled")
            entry = self.ledger.reserve(run.user_id, credits, run_id=run_id).entry
            assert entry is not None
            run = replace(
                run,
                reservations=(*run.reservations, Reservation(entry.id, entry.amount)),
                state="reserved",
                paused_at=None,
            )
            self._runs[run_id] = run
            return run

    async def settle(
        self, run_id: uuid.UUID, debit_for: Callable[[RunBilling], int]
    ) -> tuple[RunBilling, tuple[LedgerChange, ...], bool]:
        with self._lock:
            run = self._get(run_id)
            if run.state == "settled":
                return run, (), False
            changes = []
            for reservation_id, debit in split_debit(run.reservations, debit_for(run)):
                try:
                    changes.append(self.ledger.settle(run.user_id, reservation_id, debit))
                except ReservationClosed:
                    continue  # already closed elsewhere: nothing left to debit or release
            run = replace(run, state="settled", paused_at=None)
            self._runs[run_id] = run
            return run, tuple(changes), True


# --- PostgreSQL backend -------------------------------------------------------------------


def _default_sessionmaker() -> Callable[[], Any]:
    from ddi_ai.db.session import get_async_sessionmaker

    return get_async_sessionmaker()


class SqlRunBillingStore:
    """``program_runs_billing`` + Credit_Ledger on PostgreSQL; each call is one transaction."""

    def __init__(
        self, sessionmaker: Callable[[], Any] | None = None, ledger: CreditLedger | None = None
    ) -> None:
        self._sessionmaker = sessionmaker
        self.ledger = ledger if ledger is not None else CreditLedger()

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            self._sessionmaker = _default_sessionmaker()
        return self._sessionmaker

    @staticmethod
    def _tables() -> tuple[Any, Any]:
        from ddi_ai.db.tables import CreditLedgerEntry, ProgramRunBilling

        return ProgramRunBilling.__table__, CreditLedgerEntry.__table__

    async def _record(self, session: Any, row: Mapping[str, Any]) -> RunBilling:
        from sqlalchemy import select

        _, ledger = self._tables()
        ids = [int(i) for i in (row["reservation_ids"] or [])]
        amounts: dict[int, int] = {}
        if ids:
            result = await session.execute(select(ledger.c.id, ledger.c.amount).where(ledger.c.id.in_(ids)))
            amounts = {int(r.id): int(r.amount) for r in result}
        return RunBilling(
            run_id=row["run_id"],
            user_id=row["user_id"],
            reservations=tuple(Reservation(i, amounts.get(i, 0)) for i in ids),
            estimate_usd=Decimal(row["estimate_usd"]),
            actual_usd=Decimal(row["actual_usd"]),
            state=row["state"],
            paused_at=row["paused_at"],
        )

    async def _locked(self, session: Any, run_id: uuid.UUID) -> RunBilling:
        from sqlalchemy import select

        t, _ = self._tables()
        row = (await session.execute(select(t).where(t.c.run_id == run_id).with_for_update())).one_or_none()
        if row is None:
            raise RunNotFound(f"no billing record for run {run_id}")
        return await self._record(session, row._mapping)

    async def _update(self, session: Any, run_id: uuid.UUID, **values: Any) -> RunBilling:
        from sqlalchemy import func, update

        t, _ = self._tables()
        row = (
            await session.execute(
                update(t).where(t.c.run_id == run_id).values(**values, updated_at=func.now()).returning(*t.c)
            )
        ).one_or_none()
        if row is None:
            raise RunNotFound(f"no billing record for run {run_id}")
        return await self._record(session, row._mapping)

    async def open(
        self, run_id: uuid.UUID, user_id: uuid.UUID, estimate_usd: Decimal, credits: int
    ) -> RunBilling:
        from sqlalchemy import insert

        t, _ = self._tables()
        async with self._maker()() as session, session.begin():
            ids: list[int] = []
            if credits > 0:
                entry = (await self.ledger.reserve(session, user_id, credits, run_id=run_id)).entry
                assert entry is not None
                ids = [entry.id]
            row = (
                await session.execute(
                    insert(t)
                    .values(
                        run_id=run_id,
                        user_id=user_id,
                        reservation_ids=ids,
                        estimate_usd=estimate_usd,
                        actual_usd=Decimal(0),
                        state="reserved",
                    )
                    .returning(*t.c)
                )
            ).one()
            return await self._record(session, row._mapping)

    async def get(self, run_id: uuid.UUID) -> RunBilling | None:
        from sqlalchemy import select

        t, _ = self._tables()
        async with self._maker()() as session:
            row = (await session.execute(select(t).where(t.c.run_id == run_id))).one_or_none()
            return None if row is None else await self._record(session, row._mapping)

    async def add_cost(self, run_id: uuid.UUID, usd: Decimal) -> RunBilling:
        t, _ = self._tables()
        async with self._maker()() as session, session.begin():
            return await self._update(session, run_id, actual_usd=t.c.actual_usd + usd)

    async def pause(self, run_id: uuid.UUID, now: datetime) -> RunBilling:
        async with self._maker()() as session, session.begin():
            run = await self._locked(session, run_id)
            if run.state != "reserved":
                return run
            return await self._update(session, run_id, state="paused", paused_at=now)

    async def paused_before(self, cutoff: datetime) -> list[RunBilling]:
        """Paused runs whose pause began at or before ``cutoff`` (approval-window job, task 10.7)."""
        from sqlalchemy import select

        t, _ = self._tables()
        async with self._maker()() as session:
            rows = (
                await session.execute(select(t).where(t.c.state == "paused", t.c.paused_at <= cutoff))
            ).all()
            return [await self._record(session, row._mapping) for row in rows]

    async def extend(self, run_id: uuid.UUID, credits: int) -> RunBilling:
        async with self._maker()() as session, session.begin():
            run = await self._locked(session, run_id)
            if run.state == "settled":
                raise RunSettled(f"run {run_id} is already settled")
            entry = (await self.ledger.reserve(session, run.user_id, credits, run_id=run_id)).entry
            assert entry is not None
            return await self._update(
                session,
                run_id,
                reservation_ids=[*run.reservation_ids, entry.id],
                state="reserved",
                paused_at=None,
            )

    async def settle(
        self, run_id: uuid.UUID, debit_for: Callable[[RunBilling], int]
    ) -> tuple[RunBilling, tuple[LedgerChange, ...], bool]:
        async with self._maker()() as session, session.begin():
            run = await self._locked(session, run_id)
            if run.state == "settled":
                return run, (), False
            changes = []
            for reservation_id, debit in split_debit(run.reservations, debit_for(run)):
                try:
                    changes.append(await self.ledger.settle(session, run.user_id, reservation_id, debit))
                except ReservationClosed:
                    continue
            settled = await self._update(session, run_id, state="settled", paused_at=None)
            return settled, tuple(changes), True
