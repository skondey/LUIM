"""Persistence for practice-exam runs.

The store holds the fixed composition of an exam run and its submission summary. It never stores
question text, answers, answer keys, rubrics, or explanations. A run has no time limit. An open run
accepts one submission at any time, and a second submission is refused with
``exam_already_submitted``. A run can also be marked ``void`` when its question bank no longer
contains one of its stored ids.

Both implementations expose the same ownership and state-transition rules. The SQL implementation
locks a run row before a submission or void transition, so concurrent submissions cannot both win.
"""

from __future__ import annotations

import asyncio
import math
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable

from ddi_ai.learning.catalog import is_course_slug

__all__ = [
    "ExamAlreadySubmitted",
    "ExamRunConflict",
    "ExamRunRecord",
    "ExamRunVoid",
    "ExamStore",
    "ExamStoreError",
    "InMemoryExamStore",
    "NewExamRun",
    "SqlExamStore",
]

ExamRunStatus = Literal["open", "submitted", "void"]
OPEN: ExamRunStatus = "open"
_PREVIOUS_RUN_ERROR = "previous_run_id must name a run of the same learner and course"
_DUPLICATE_RUN_ERROR = "exam run id already exists"
RESULT_KEYS: tuple[str, ...] = ("question_id", "answered", "correct", "earned", "points")


@dataclass(frozen=True, slots=True)
class NewExamRun:
    """The values needed to create an open run.

    ``question_ids`` is deliberately derived from ``kept_question_ids`` followed by
    ``new_question_ids``.  The caller supplies the UUID before drawing questions because the UUID
    participates in the exam seed.
    """

    id: object
    user_id: object
    course_slug: str
    kept_question_ids: Sequence[str]
    new_question_ids: Sequence[str]
    previous_run_id: object | None
    count: int
    pass_mark: float
    started_at: datetime


@dataclass(frozen=True, slots=True)
class ExamRunRecord:
    """An immutable view of a stored run.

    Lists are tuples and submission results are copied on the way in and out.  The question
    composition therefore cannot be changed by a caller holding a returned record.
    """

    id: str
    user_id: str
    course_slug: str
    question_ids: tuple[str, ...]
    kept_question_ids: tuple[str, ...]
    new_question_ids: tuple[str, ...]
    previous_run_id: str | None
    count: int
    pass_mark: float
    started_at: datetime
    status: ExamRunStatus
    submitted_at: datetime | None = None
    earned: float | None = None
    total: float | None = None
    passed: bool | None = None
    results: tuple[dict[str, Any], ...] = ()


class ExamStoreError(Exception):
    """Base class for exam-store errors."""


class ExamRunConflict(ExamStoreError):
    """The run cannot accept the requested state transition."""

    code = "exam_conflict"


class ExamAlreadySubmitted(ExamRunConflict):
    """A second submission was attempted for a run."""

    code = "exam_already_submitted"


class ExamRunVoid(ExamRunConflict):
    """A void run cannot be submitted."""

    code = "exam_run_void"


@runtime_checkable
class ExamStore(Protocol):
    """Owned, atomic persistence of practice-exam runs."""

    async def create(self, run: NewExamRun) -> ExamRunRecord: ...

    async def get(self, user_id: object, run_id: object) -> ExamRunRecord | None: ...

    async def submit(
        self,
        user_id: object,
        run_id: object,
        *,
        earned: float,
        total: float,
        passed: bool,
        results: Sequence[Mapping[str, Any]] = (),
    ) -> ExamRunRecord | None: ...

    async def void(self, user_id: object, run_id: object) -> ExamRunRecord | None: ...

    async def previous_run(self, user_id: object, course_slug: str) -> ExamRunRecord | None: ...

    async def seen_question_ids(self, user_id: object, course_slug: str) -> set[str]: ...

    # Kept as an additive compatibility helper for callers written against the first task-5 API.
    async def runs_for_course(self, user_id: object, course_slug: str) -> list[ExamRunRecord]: ...


# ---------------------------------------------------------------------------
# Validation and shared transition rules


def _maybe_uuid(value: object) -> str | None:
    try:
        return str(value if isinstance(value, uuid.UUID) else uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        return None


def _require_uuid(value: object, label: str) -> str:
    text = _maybe_uuid(value)
    if text is None:
        raise ValueError(f"{label} must be a UUID")
    return text


def _aware(moment: object) -> datetime:
    if not isinstance(moment, datetime) or moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("started_at must be a timezone-aware datetime")
    return moment


def _is_int(value: object, minimum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= minimum


def _question_ids(values: object, label: str) -> tuple[str, ...]:
    if isinstance(values, str | bytes) or not isinstance(values, Sequence):
        raise ValueError(f"{label} must be a list of question ids")
    if not all(isinstance(item, str) and item for item in values):
        raise ValueError(f"{label} must be a list of question ids")
    return tuple(values)


def _score_values(earned: object, total: object, passed: object) -> tuple[float, float, bool]:
    for label, value in (("earned", earned), ("total", total)):
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{label} must be a finite number of at least 0")
    if not isinstance(passed, bool):
        raise ValueError("passed must be a bool")
    return float(earned), float(total), passed  # type: ignore[arg-type]


def _result_entries(results: object) -> tuple[dict[str, Any], ...]:
    """Validate the safe, answer-free result projection stored with a submission."""

    if isinstance(results, str | bytes | Mapping) or not isinstance(results, Sequence):
        raise ValueError("results must be a list of per-question results")
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in results:
        if not isinstance(item, Mapping) or set(item) != set(RESULT_KEYS):
            raise ValueError("each result holds exactly question_id, answered, correct, earned and points")
        question_id, answered, correct = item["question_id"], item["answered"], item["correct"]
        earned, points = item["earned"], item["points"]
        if not isinstance(question_id, str) or not question_id or question_id in seen:
            raise ValueError("result question_id must be a unique non-empty string")
        if not isinstance(answered, bool) or not isinstance(correct, bool):
            raise ValueError("result answered and correct must be bools")
        if isinstance(earned, bool) or not isinstance(earned, int | float) or not math.isfinite(earned) or earned < 0:
            raise ValueError("result earned must be a finite number of at least 0")
        if not _is_int(points, 1):
            raise ValueError("result points must be a whole number of at least 1")
        seen.add(question_id)
        entries.append(
            {
                "question_id": question_id,
                "answered": answered,
                "correct": correct,
                "earned": float(earned),
                "points": points,
            }
        )
    return tuple(entries)


def _new_record(run: NewExamRun) -> ExamRunRecord:
    run_id = _require_uuid(run.id, "run id")
    user_id = _require_uuid(run.user_id, "user_id")
    if not is_course_slug(run.course_slug):
        raise ValueError("invalid course slug")
    kept = _question_ids(run.kept_question_ids, "kept_question_ids")
    new = _question_ids(run.new_question_ids, "new_question_ids")
    question_ids = (*kept, *new)
    if not question_ids:
        raise ValueError("an exam run must present at least one question")
    if len(set(question_ids)) != len(question_ids):
        raise ValueError("an exam run presents each question at most once")
    if not _is_int(run.count, 1) or run.count != len(question_ids):
        raise ValueError("count must equal the number of question ids")
    if isinstance(run.pass_mark, bool) or not isinstance(run.pass_mark, int | float):
        raise ValueError("pass_mark must be a number between 0 and 1")
    if not math.isfinite(run.pass_mark) or not 0 <= run.pass_mark <= 1:
        raise ValueError("pass_mark must be a number between 0 and 1")
    started = _aware(run.started_at)
    previous = None if run.previous_run_id is None else _require_uuid(run.previous_run_id, "previous_run_id")
    return ExamRunRecord(
        id=run_id,
        user_id=user_id,
        course_slug=run.course_slug,
        question_ids=question_ids,
        kept_question_ids=kept,
        new_question_ids=new,
        previous_run_id=previous,
        count=run.count,
        pass_mark=float(run.pass_mark),
        started_at=started,
        status=OPEN,
    )


def _submit_outcome(
    run: ExamRunRecord,
    submitted_at: datetime,
    earned: float,
    total: float,
    passed: bool,
    results: tuple[dict[str, Any], ...],
) -> tuple[ExamRunRecord, ExamRunConflict | None]:
    if run.status == "submitted":
        return run, ExamAlreadySubmitted("exam run is already submitted")
    if run.status == "void":
        return run, ExamRunVoid("exam run is void")
    return (
        replace(
            run,
            status="submitted",
            submitted_at=submitted_at,
            earned=earned,
            total=total,
            passed=passed,
            results=results,
        ),
        None,
    )


def _status_values(run: ExamRunRecord, table: Any | None = None) -> dict[str, Any]:
    values: dict[str, Any] = {
        "status": run.status,
        "submitted_at": run.submitted_at,
        "earned": run.earned,
        "total": run.total,
        "passed": run.passed,
    }
    # ``results`` is part of the current table design.  The conditional keeps a SQL store usable
    # against an early 0013 table that predates the safe result projection.
    if table is None or "results" in table.c:
        values["results"] = [dict(entry) for entry in run.results]
    return values


# ---------------------------------------------------------------------------
# In-memory implementation


class InMemoryExamStore:
    """Atomic in-memory implementation used by tests and DB-less development."""

    def __init__(self) -> None:
        self._runs: dict[str, ExamRunRecord] = {}
        self._lock = asyncio.Lock()

    def _owned(self, uid: str, rid: str) -> ExamRunRecord | None:
        run = self._runs.get(rid)
        return run if run is not None and run.user_id == uid else None

    def _course_runs(self, uid: str, course_slug: str) -> list[ExamRunRecord]:
        return sorted(
            (run for run in self._runs.values() if run.user_id == uid and run.course_slug == course_slug),
            key=lambda run: (run.started_at, run.id),
            reverse=True,
        )

    async def create(self, run: NewExamRun) -> ExamRunRecord:
        record = _new_record(run)
        async with self._lock:
            if record.id in self._runs:
                raise ValueError(_DUPLICATE_RUN_ERROR)
            if record.previous_run_id is not None:
                previous = self._runs.get(record.previous_run_id)
                if (
                    previous is None
                    or previous.user_id != record.user_id
                    or previous.course_slug != record.course_slug
                ):
                    raise ValueError(_PREVIOUS_RUN_ERROR)
            self._runs[record.id] = record
            return record

    async def get(self, user_id: object, run_id: object) -> ExamRunRecord | None:
        uid, rid = _maybe_uuid(user_id), _maybe_uuid(run_id)
        if uid is None or rid is None:
            return None
        async with self._lock:
            return self._owned(uid, rid)

    async def submit(
        self,
        user_id: object,
        run_id: object,
        *,
        earned: float,
        total: float,
        passed: bool,
        results: Sequence[Mapping[str, Any]] = (),
    ) -> ExamRunRecord | None:
        submitted_at = datetime.now().astimezone()
        score_earned, score_total, score_passed = _score_values(earned, total, passed)
        entries = _result_entries(results)
        uid, rid = _maybe_uuid(user_id), _maybe_uuid(run_id)
        if uid is None or rid is None:
            return None
        async with self._lock:
            run = self._owned(uid, rid)
            if run is None:
                return None
            updated, refusal = _submit_outcome(
                run, submitted_at, score_earned, score_total, score_passed, entries
            )
            if refusal is None:
                self._runs[rid] = updated
        if refusal is not None:
            raise refusal
        return updated

    async def void(self, user_id: object, run_id: object) -> ExamRunRecord | None:
        uid, rid = _maybe_uuid(user_id), _maybe_uuid(run_id)
        if uid is None or rid is None:
            return None
        async with self._lock:
            run = self._owned(uid, rid)
            if run is None:
                return None
            if run.status == OPEN:
                run = replace(run, status="void")
                self._runs[rid] = run
            return run

    async def previous_run(self, user_id: object, course_slug: str) -> ExamRunRecord | None:
        uid = _maybe_uuid(user_id)
        if uid is None:
            return None
        async with self._lock:
            runs = self._course_runs(uid, course_slug)
            return runs[0] if runs else None

    async def seen_question_ids(self, user_id: object, course_slug: str) -> set[str]:
        uid = _maybe_uuid(user_id)
        if uid is None:
            return set()
        async with self._lock:
            return {
                question_id
                for run in self._runs.values()
                if run.user_id == uid and run.course_slug == course_slug
                for question_id in run.question_ids
            }

    async def runs_for_course(self, user_id: object, course_slug: str) -> list[ExamRunRecord]:
        uid = _maybe_uuid(user_id)
        if uid is None:
            return []
        async with self._lock:
            return self._course_runs(uid, course_slug)


# ---------------------------------------------------------------------------
# SQL implementation


def _from_row(m: Mapping[str, Any]) -> ExamRunRecord:
    previous = m["previous_run_id"]
    return ExamRunRecord(
        id=str(m["id"]),
        user_id=str(m["user_id"]),
        course_slug=m["course_slug"],
        question_ids=tuple(m["question_ids"]),
        kept_question_ids=tuple(m["kept_question_ids"]),
        new_question_ids=tuple(m["new_question_ids"]),
        previous_run_id=str(previous) if previous is not None else None,
        count=int(m["count"]),
        pass_mark=float(m["pass_mark"]),
        started_at=m["started_at"],
        status=m["status"],
        submitted_at=m["submitted_at"],
        earned=float(m["earned"]) if m["earned"] is not None else None,
        total=float(m["total"]) if m["total"] is not None else None,
        passed=m["passed"],
        results=tuple(dict(entry) for entry in (m.get("results") or ())),
    )


def _db_values(record: ExamRunRecord) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": uuid.UUID(record.id),
        "user_id": uuid.UUID(record.user_id),
        "course_slug": record.course_slug,
        "question_ids": list(record.question_ids),
        "kept_question_ids": list(record.kept_question_ids),
        "new_question_ids": list(record.new_question_ids),
        "previous_run_id": uuid.UUID(record.previous_run_id) if record.previous_run_id else None,
        "count": record.count,
        "pass_mark": record.pass_mark,
        "started_at": record.started_at,
        "status": record.status,
    }
    return values


class SqlExamStore:
    """PostgreSQL implementation backed by ``practice_exam_runs``."""

    def __init__(self, sessionmaker: Callable[[], Any] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    @staticmethod
    def _table() -> Any:
        from ddi_ai.db.tables import PracticeExamRun

        return PracticeExamRun.__table__

    @staticmethod
    async def _locked(session: Any, table: Any, uid: str, rid: str) -> ExamRunRecord | None:
        from sqlalchemy import select

        row = (
            await session.execute(
                select(table)
                .where(table.c.id == uuid.UUID(rid), table.c.user_id == uuid.UUID(uid))
                .with_for_update()
            )
        ).one_or_none()
        return _from_row(row._mapping) if row is not None else None

    async def create(self, run: NewExamRun) -> ExamRunRecord:
        from sqlalchemy import select
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        record = _new_record(run)
        table = self._table()
        async with self._maker()() as session, session.begin():
            if record.previous_run_id is not None:
                previous = (
                    await session.execute(
                        select(table.c.id).where(
                            table.c.id == uuid.UUID(record.previous_run_id),
                            table.c.user_id == uuid.UUID(record.user_id),
                            table.c.course_slug == record.course_slug,
                        )
                    )
                ).scalar_one_or_none()
                if previous is None:
                    raise ValueError(_PREVIOUS_RUN_ERROR)
            inserted = (
                await session.execute(
                    pg_insert(table)
                    .values(**_db_values(record))
                    .on_conflict_do_nothing(index_elements=[table.c.id])
                    .returning(table.c.id)
                )
            ).scalar_one_or_none()
            if inserted is None:
                raise ValueError(_DUPLICATE_RUN_ERROR)
        return record

    async def get(self, user_id: object, run_id: object) -> ExamRunRecord | None:
        from sqlalchemy import select

        uid, rid = _maybe_uuid(user_id), _maybe_uuid(run_id)
        if uid is None or rid is None:
            return None
        table = self._table()
        async with self._maker()() as session:
            row = (
                await session.execute(
                    select(table).where(table.c.id == uuid.UUID(rid), table.c.user_id == uuid.UUID(uid))
                )
            ).one_or_none()
        return _from_row(row._mapping) if row is not None else None

    async def submit(
        self,
        user_id: object,
        run_id: object,
        *,
        earned: float,
        total: float,
        passed: bool,
        results: Sequence[Mapping[str, Any]] = (),
    ) -> ExamRunRecord | None:
        from sqlalchemy import update

        submitted_at = datetime.now().astimezone()
        score_earned, score_total, score_passed = _score_values(earned, total, passed)
        entries = _result_entries(results)
        uid, rid = _maybe_uuid(user_id), _maybe_uuid(run_id)
        if uid is None or rid is None:
            return None
        table = self._table()
        async with self._maker()() as session, session.begin():
            stored = await self._locked(session, table, uid, rid)
            if stored is None:
                return None
            updated, refusal = _submit_outcome(
                stored, submitted_at, score_earned, score_total, score_passed, entries
            )
            if refusal is None:
                await session.execute(
                    update(table)
                    .where(table.c.id == uuid.UUID(rid), table.c.user_id == uuid.UUID(uid))
                    .values(**_status_values(updated, table))
                )
        if refusal is not None:
            raise refusal
        return updated

    async def void(self, user_id: object, run_id: object) -> ExamRunRecord | None:
        from sqlalchemy import update

        uid, rid = _maybe_uuid(user_id), _maybe_uuid(run_id)
        if uid is None or rid is None:
            return None
        table = self._table()
        async with self._maker()() as session, session.begin():
            stored = await self._locked(session, table, uid, rid)
            if stored is None:
                return None
            updated = replace(stored, status="void") if stored.status == OPEN else stored
            if updated.status != stored.status:
                await session.execute(
                    update(table)
                    .where(table.c.id == uuid.UUID(rid), table.c.user_id == uuid.UUID(uid))
                    .values(status="void")
                )
        return updated

    async def previous_run(self, user_id: object, course_slug: str) -> ExamRunRecord | None:
        from sqlalchemy import select

        uid = _maybe_uuid(user_id)
        if uid is None:
            return None
        table = self._table()
        async with self._maker()() as session:
            row = (
                await session.execute(
                    select(table)
                    .where(table.c.user_id == uuid.UUID(uid), table.c.course_slug == course_slug)
                    .order_by(table.c.started_at.desc(), table.c.id.desc())
                    .limit(1)
                )
            ).one_or_none()
        return _from_row(row._mapping) if row is not None else None

    async def seen_question_ids(self, user_id: object, course_slug: str) -> set[str]:
        from sqlalchemy import select

        uid = _maybe_uuid(user_id)
        if uid is None:
            return set()
        table = self._table()
        async with self._maker()() as session:
            rows = (
                await session.execute(
                    select(table.c.question_ids).where(
                        table.c.user_id == uuid.UUID(uid), table.c.course_slug == course_slug
                    )
                )
            ).all()
        return {question_id for row in rows for question_id in (row[0] or ())}

    async def runs_for_course(self, user_id: object, course_slug: str) -> list[ExamRunRecord]:
        from sqlalchemy import select

        uid = _maybe_uuid(user_id)
        if uid is None:
            return []
        table = self._table()
        async with self._maker()() as session:
            rows = (
                await session.execute(
                    select(table)
                    .where(table.c.user_id == uuid.UUID(uid), table.c.course_slug == course_slug)
                    .order_by(table.c.started_at.desc(), table.c.id.desc())
                )
            ).all()
        return [_from_row(row._mapping) for row in rows]
