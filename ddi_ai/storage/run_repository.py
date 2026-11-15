"""Async repository for generation runs (``generation_runs`` <-> :class:`GenerationRun`).

State persistence for resumable runs (Req 1.4, 2.9):

* :meth:`RunRepository.update` changes phase/status/timestamps, validated by
  the domain model. It does not touch ``logs``, ``checkpoint`` or ``cost_usd``.
* :meth:`save_checkpoint` / :meth:`load_checkpoint` store the resume snapshot.
* :meth:`append_log` appends to the JSONB ``logs`` array in one SQL statement.
* :meth:`add_cost` increments ``cost_usd`` in one SQL statement and refuses to
  pass ``cost_cap_usd`` (:class:`BudgetExceededError`).

Transactions: the repository only flushes / executes; the caller commits.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import Select, literal, or_, select
from sqlalchemy import update as sql_update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from ddi_ai.db.tables import GenerationRun as RunRow
from ddi_ai.models.base import utc_now
from ddi_ai.models.run import TERMINAL_STATUSES, Checkpoint, GenerationRun, LogEntry
from ddi_ai.storage._db import guarded_write, revalidate
from ddi_ai.storage.errors import BudgetExceededError, NotFoundError

RESUMABLE_STATUSES: tuple[str, ...] = ("queued", "running", "paused")

# Fields update() may change. logs / checkpoint / cost_usd have dedicated methods.
UPDATABLE_FIELDS = frozenset(
    {
        "course_id",
        "mode",
        "phase",
        "status",
        "params",
        "error",
        "cost_cap_usd",
        "started_at",
        "finished_at",
    }
)

# Statuses that require started_at (see GenerationRun._rules).
_NEEDS_STARTED = frozenset({"running", "paused", "completed", "failed"})


def _to_domain(row: RunRow) -> GenerationRun:
    return GenerationRun.model_validate(
        {
            "id": row.id,
            "course_id": row.course_id,
            "program_name": row.program_name,
            "mode": row.mode,
            "phase": row.phase,
            "status": row.status,
            "params": row.params,
            "checkpoint": row.checkpoint,
            "logs": row.logs,
            "error": row.error,
            "cost_usd": row.cost_usd,
            "cost_cap_usd": row.cost_cap_usd,
            "started_at": row.started_at,
            "finished_at": row.finished_at,
            "render_branding_snapshot": row.render_branding_snapshot,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }
    )


def _to_decimal(amount: Decimal | int | float | str) -> Decimal:
    try:
        value = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    except InvalidOperation as exc:
        raise ValueError(f"invalid cost amount {amount!r}") from exc
    if not value.is_finite():
        raise ValueError(f"cost amount must be finite, got {amount!r}")
    if value < 0:
        raise ValueError(f"cost amount must not be negative, got {amount!r}")
    return value


class RunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # -- internals ------------------------------------------------------------

    async def _row(self, run_id: uuid.UUID) -> RunRow | None:
        # populate_existing matters here: append_log/add_cost use SQL UPDATEs
        # that bypass the identity map.
        return await self._session.get(RunRow, run_id, populate_existing=True)

    async def _require_row(self, run_id: uuid.UUID) -> RunRow:
        row = await self._row(run_id)
        if row is None:
            raise NotFoundError(f"generation run {run_id} not found")
        return row

    async def _require(self, run_id: uuid.UUID) -> GenerationRun:
        return _to_domain(await self._require_row(run_id))

    async def _all(self, stmt: Select[tuple[RunRow]]) -> list[GenerationRun]:
        result = await self._session.execute(stmt.execution_options(populate_existing=True))
        return [_to_domain(row) for row in result.scalars()]

    # -- commands -------------------------------------------------------------

    async def create(self, run: GenerationRun) -> GenerationRun:
        """Insert a run (including any initial logs, checkpoint and cost)."""
        run = revalidate(run, id=run.id or uuid.uuid4())
        row = RunRow(id=run.id)
        async with guarded_write(self._session, f"generation run {run.id} already exists"):
            row.course_id = run.course_id
            row.program_name = run.program_name
            row.mode = run.mode
            row.phase = run.phase
            row.status = run.status
            row.params = run.to_dict()["params"]
            row.checkpoint = None if run.checkpoint is None else run.checkpoint.to_dict()
            row.logs = [entry.to_dict() for entry in run.logs]
            row.error = run.error
            row.cost_usd = run.cost_usd
            row.cost_cap_usd = run.cost_cap_usd
            row.started_at = run.started_at
            row.finished_at = run.finished_at
            row.render_branding_snapshot = run.render_branding_snapshot
            row.created_at = run.created_at
            row.updated_at = run.updated_at
            self._session.add(row)
        return _to_domain(row)

    async def update(self, run_id: uuid.UUID, **changes: Any) -> GenerationRun:
        """Apply ``changes`` (fields in :data:`UPDATABLE_FIELDS`) and validate.

        Timestamp convenience when ``status`` changes and the timestamp is not
        given explicitly: ``started_at`` is filled with now for statuses that
        need it, ``finished_at`` is set to now for terminal statuses and
        cleared for non-terminal ones (so a failed run can be resumed).
        Invalid combinations raise ``pydantic.ValidationError``.
        """
        unknown = set(changes) - UPDATABLE_FIELDS
        if unknown:
            raise TypeError(f"update() got unsupported fields: {sorted(unknown)}")
        row = await self._require_row(run_id)
        current = _to_domain(row)
        now = utc_now()

        if "status" in changes:
            status = changes["status"]
            if (
                "started_at" not in changes
                and status in _NEEDS_STARTED
                and current.started_at is None
            ):
                changes["started_at"] = now
            if "finished_at" not in changes:
                if status in TERMINAL_STATUSES:
                    changes["finished_at"] = current.finished_at or now
                else:
                    changes["finished_at"] = None

        updated = revalidate(current, **changes, updated_at=now)
        async with guarded_write(self._session, f"generation run {run_id} conflict"):
            row.course_id = updated.course_id
            row.mode = updated.mode
            row.phase = updated.phase
            row.status = updated.status
            row.params = updated.to_dict()["params"]
            row.error = updated.error
            row.cost_cap_usd = updated.cost_cap_usd
            row.started_at = updated.started_at
            row.finished_at = updated.finished_at
            row.updated_at = updated.updated_at
        return _to_domain(row)

    async def save_checkpoint(self, run_id: uuid.UUID, checkpoint: Checkpoint) -> GenerationRun:
        if checkpoint.run_id != run_id:
            raise ValueError("checkpoint belongs to a different run")
        row = await self._require_row(run_id)
        updated = revalidate(_to_domain(row), checkpoint=checkpoint, updated_at=utc_now())
        row.checkpoint = checkpoint.to_dict()
        row.updated_at = updated.updated_at
        await self._session.flush()
        return _to_domain(row)

    async def append_log(self, run_id: uuid.UUID, entry: LogEntry) -> LogEntry:
        """Append one log entry atomically (``logs = logs || '[entry]'``)."""
        stmt = (
            sql_update(RunRow)
            .where(RunRow.id == run_id)
            .values(
                logs=RunRow.logs.op("||")(literal([entry.to_dict()], JSONB)),
                updated_at=utc_now(),
            )
            .returning(RunRow.id)
            .execution_options(synchronize_session=False)
        )
        result = await self._session.execute(stmt)
        if result.scalar_one_or_none() is None:
            raise NotFoundError(f"generation run {run_id} not found")
        return entry

    async def add_cost(
        self, run_id: uuid.UUID, amount: Decimal | int | float | str
    ) -> Decimal:
        """Atomically add ``amount`` USD to ``cost_usd`` and return the new total.

        The cap check is part of the UPDATE's WHERE clause, so concurrent
        callers cannot jointly overshoot ``cost_cap_usd``. Reaching the cap
        exactly is allowed; exceeding it raises :class:`BudgetExceededError`
        and leaves the cost unchanged.
        """
        value = _to_decimal(amount)
        new_total = RunRow.cost_usd + value
        stmt = (
            sql_update(RunRow)
            .where(
                RunRow.id == run_id,
                or_(RunRow.cost_cap_usd.is_(None), new_total <= RunRow.cost_cap_usd),
            )
            .values(cost_usd=new_total, updated_at=utc_now())
            .returning(RunRow.cost_usd)
            .execution_options(synchronize_session=False)
        )
        total = (await self._session.execute(stmt)).scalar_one_or_none()
        if total is not None:
            return total

        state = (
            await self._session.execute(
                select(RunRow.cost_usd, RunRow.cost_cap_usd).where(RunRow.id == run_id)
            )
        ).one_or_none()
        if state is None:
            raise NotFoundError(f"generation run {run_id} not found")
        cost, cap = state
        raise BudgetExceededError(
            f"run {run_id}: adding ${value} to ${cost} would exceed the cap of ${cap}"
        )

    # -- queries --------------------------------------------------------------

    async def get(self, run_id: uuid.UUID) -> GenerationRun | None:
        row = await self._row(run_id)
        return None if row is None else _to_domain(row)

    async def load_checkpoint(self, run_id: uuid.UUID) -> Checkpoint | None:
        return (await self._require(run_id)).checkpoint

    async def list_resumable(self, limit: int | None = None) -> Sequence[GenerationRun]:
        """Queued, running or paused runs, least recently updated first."""
        stmt = (
            select(RunRow)
            .where(RunRow.status.in_(RESUMABLE_STATUSES))
            .order_by(RunRow.updated_at, RunRow.id)
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        return await self._all(stmt)
