"""Learning records persistence: completions, events, Saved_List, goals, completion dates (design Part E).

Tables (``ddi_ai.db.tables``, migration 0012): ``lesson_completions``, ``learning_events``,
``saved_courses``, ``learner_goals`` and ``course_completions``. Every row belongs to one user
and goes with the account (CASCADE, and the data-subject deletion's ``delete_rows`` step).

Lesson completion (one transaction, Req 15.4-15.8, 17.3)
    ``INSERT INTO lesson_completions ... ON CONFLICT DO NOTHING RETURNING completed_at``. Only
    when a row was inserted: a ``learning_events`` row (``lesson_completed``) at the same time,
    Course_Progress against the current lesson set the caller passes in, and at 100 %
    ``INSERT INTO course_completions (completed_on = completion date in the user's zone)
    ON CONFLICT DO NOTHING``. A repeated call inserts nothing and returns ``created=False``
    with the original time. A transaction-scoped advisory lock on (user, course) serialises
    concurrent completions of the same course, so the request that completes the last lesson
    always sees the others and records the date.

Milestone_Text is stored as ciphertext only; :mod:`ddi_ai.learning.service` encrypts and
decrypts it. Stores never see the plaintext.

:class:`InMemoryLearningStore` has the same rules for tests and DB-less development.
:class:`SqlLearningStore` builds every statement with SQLAlchemy Core, so all values are
bound parameters.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime, tzinfo
from typing import Any, Final, Protocol, runtime_checkable

from ddi_ai.learning.catalog import is_course_slug, is_lesson_id, season_of_lesson
from ddi_ai.learning.progress import MAX_WEEKLY_GOAL, MIN_WEEKLY_GOAL, course_progress, local_date

__all__ = [
    "EVENT_KINDS",
    "EVENT_LAB_PASSED",
    "EVENT_LESSON_COMPLETED",
    "EVENT_QUIZ_SUBMITTED",
    "UNCHANGED",
    "CompletionOutcome",
    "GoalsRecord",
    "InMemoryLearningStore",
    "LearningStore",
    "SqlLearningStore",
]

EVENT_LESSON_COMPLETED = "lesson_completed"
EVENT_LAB_PASSED = "lab_passed"
EVENT_QUIZ_SUBMITTED = "quiz_submitted"
# Same values as ddi_ai.db.tables.LEARNING_EVENT_KINDS (the CHECK of migration 0012).
EVENT_KINDS: tuple[str, ...] = (EVENT_LESSON_COMPLETED, EVENT_LAB_PASSED, EVENT_QUIZ_SUBMITTED)
MAX_SEASON = 32767  # SMALLINT

Clock = Callable[[], datetime]


class _Unchanged:
    _instance: _Unchanged | None = None

    def __new__(cls) -> _Unchanged:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "UNCHANGED"


UNCHANGED: Final = _Unchanged()  # set_goals: leave this column as stored


def _utc_now() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- #
# Records
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class CompletionOutcome:
    """Result of :meth:`LearningStore.complete_lesson`."""

    completed_at: datetime
    created: bool
    progress: int
    completed_on: date | None


@dataclass(frozen=True, slots=True)
class GoalsRecord:
    """The stored ``learner_goals`` row; ``None`` columns are unset (defaults apply)."""

    weekly_goal: int | None = None
    milestone_text_ct: bytes | None = None
    updated_at: datetime | None = None


# --------------------------------------------------------------------------- #
# Checks shared by both stores (the CHECK constraints of migration 0012)
# --------------------------------------------------------------------------- #


def _uid(user_id: object) -> uuid.UUID:
    try:
        return user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
    except (TypeError, ValueError, AttributeError):
        raise ValueError("user_id is not a platform account id") from None


def _slug(slug: object) -> str:
    if not is_course_slug(slug):
        raise ValueError("invalid course slug")
    return str(slug)


def _lesson(lesson_id: object) -> str:
    if not is_lesson_id(lesson_id):
        raise ValueError("invalid lesson id")
    return str(lesson_id)


def _event(kind: object, lesson_id: object, season: object) -> tuple[str, str | None, int | None]:
    if kind not in EVENT_KINDS:
        raise ValueError("invalid learning event kind")
    lid = None if lesson_id is None else _lesson(lesson_id)
    if season is not None and (isinstance(season, bool) or not isinstance(season, int) or not 1 <= season <= MAX_SEASON):
        raise ValueError("invalid season")
    return str(kind), lid, season


def _weekly_goal(value: object) -> int | None | _Unchanged:
    if value is UNCHANGED or value is None:
        return value  # type: ignore[return-value]
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_WEEKLY_GOAL <= value <= MAX_WEEKLY_GOAL:
        raise ValueError("weekly_goal must be a whole number from 1 to 7")
    return value


def _ciphertext(value: object) -> bytes | None | _Unchanged:
    if value is UNCHANGED or value is None:
        return value  # type: ignore[return-value]
    if not isinstance(value, bytes | bytearray | memoryview):
        raise ValueError("milestone_text_ct must be ciphertext bytes")
    return bytes(value)


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


# --------------------------------------------------------------------------- #
# Protocol
# --------------------------------------------------------------------------- #


@runtime_checkable
class LearningStore(Protocol):
    """Persistence used by :class:`ddi_ai.learning.service.LearningService`. Every method is atomic."""

    async def complete_lesson(
        self, user_id: object, course_slug: str, lesson_id: str, *, current_lessons: Collection[str], zone: tzinfo
    ) -> CompletionOutcome: ...

    async def record_event(
        self, user_id: object, course_slug: str, kind: str, *, lesson_id: str | None = None, season: int | None = None
    ) -> datetime:
        """Insert one Learning_Event at the server time; returns that time."""
        ...

    async def completions(self, user_id: object) -> dict[str, dict[str, datetime]]:
        """``course slug -> lesson id -> completed_at``."""
        ...

    async def event_times(self, user_id: object) -> list[datetime]:
        """Every Learning_Event time of the user, newest first."""
        ...

    async def last_events(self, user_id: object) -> dict[str, datetime]:
        """``course slug -> latest Learning_Event time``."""
        ...

    async def saved(self, user_id: object) -> frozenset[str]: ...

    async def save(self, user_id: object, course_slug: str) -> None:
        """Add to the Saved_List (no change when already saved)."""
        ...

    async def unsave(self, user_id: object, course_slug: str) -> None:
        """Remove from the Saved_List (no change when not saved)."""
        ...

    async def goals(self, user_id: object) -> GoalsRecord: ...

    async def set_goals(
        self, user_id: object, *, weekly_goal: Any = UNCHANGED, milestone_text_ct: Any = UNCHANGED
    ) -> GoalsRecord:
        """Upsert the given columns; ``UNCHANGED`` keeps a column as stored."""
        ...

    async def course_completions(self, user_id: object) -> dict[str, date]:
        """``course slug -> completion date``."""
        ...

    async def record_course_completion(self, user_id: object, course_slug: str, completed_on: date) -> date:
        """Store the date unless one is stored already; returns the stored date."""
        ...


# --------------------------------------------------------------------------- #
# In memory
# --------------------------------------------------------------------------- #


class InMemoryLearningStore:
    """:class:`LearningStore` in memory with the SQL rules (tests, DB-less development).

    ``clock`` stands in for the database ``now()``. One lock makes every method atomic.
    """

    def __init__(self, *, clock: Clock = _utc_now) -> None:
        self.clock = clock
        self.lesson_completions: dict[tuple[uuid.UUID, str, str], datetime] = {}
        self.learning_events: list[dict[str, Any]] = []
        self.saved_courses: dict[tuple[uuid.UUID, str], datetime] = {}
        self.learner_goals: dict[uuid.UUID, GoalsRecord] = {}
        self.course_completions_rows: dict[tuple[uuid.UUID, str], tuple[date, datetime]] = {}
        self._next_event_id = 1
        self._lock = asyncio.Lock()

    def _now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return value

    def _add_event(self, uid: uuid.UUID, slug: str, kind: str, lesson_id: str | None, season: int | None,
                   at: datetime) -> None:
        self.learning_events.append(
            {
                "id": self._next_event_id,
                "user_id": uid,
                "kind": kind,
                "course_slug": slug,
                "lesson_id": lesson_id,
                "season": season,
                "occurred_at": at,
            }
        )
        self._next_event_id += 1

    def _done(self, uid: uuid.UUID, slug: str) -> set[str]:
        return {lid for (u, s, lid) in self.lesson_completions if u == uid and s == slug}

    async def complete_lesson(
        self, user_id: object, course_slug: str, lesson_id: str, *, current_lessons: Collection[str], zone: tzinfo
    ) -> CompletionOutcome:
        uid, slug, lid = _uid(user_id), _slug(course_slug), _lesson(lesson_id)
        lessons = frozenset(current_lessons)
        async with self._lock:
            key = (uid, slug, lid)
            existing = self.lesson_completions.get(key)
            if existing is not None:
                stored = self.course_completions_rows.get((uid, slug))
                return CompletionOutcome(
                    existing, False, course_progress(self._done(uid, slug), lessons), stored[0] if stored else None
                )
            at = self._now()
            self.lesson_completions[key] = at
            self._add_event(uid, slug, EVENT_LESSON_COMPLETED, lid, season_of_lesson(lid), at)
            progress = course_progress(self._done(uid, slug), lessons)
            if progress == 100 and (uid, slug) not in self.course_completions_rows:
                self.course_completions_rows[(uid, slug)] = (local_date(at, zone), at)
            stored = self.course_completions_rows.get((uid, slug))
            return CompletionOutcome(at, True, progress, stored[0] if stored else None)

    async def record_event(
        self, user_id: object, course_slug: str, kind: str, *, lesson_id: str | None = None, season: int | None = None
    ) -> datetime:
        uid, slug = _uid(user_id), _slug(course_slug)
        checked_kind, lid, checked_season = _event(kind, lesson_id, season)
        async with self._lock:
            at = self._now()
            self._add_event(uid, slug, checked_kind, lid, checked_season, at)
            return at

    async def completions(self, user_id: object) -> dict[str, dict[str, datetime]]:
        uid = _uid(user_id)
        async with self._lock:
            out: dict[str, dict[str, datetime]] = {}
            for (u, slug, lid), at in self.lesson_completions.items():
                if u == uid:
                    out.setdefault(slug, {})[lid] = at
            return out

    async def event_times(self, user_id: object) -> list[datetime]:
        uid = _uid(user_id)
        async with self._lock:
            times = [e["occurred_at"] for e in self.learning_events if e["user_id"] == uid]
        return sorted(times, reverse=True)

    async def last_events(self, user_id: object) -> dict[str, datetime]:
        uid = _uid(user_id)
        async with self._lock:
            out: dict[str, datetime] = {}
            for e in self.learning_events:
                if e["user_id"] != uid:
                    continue
                slug, at = e["course_slug"], e["occurred_at"]
                if slug not in out or at > out[slug]:
                    out[slug] = at
            return out

    async def saved(self, user_id: object) -> frozenset[str]:
        uid = _uid(user_id)
        async with self._lock:
            return frozenset(slug for (u, slug) in self.saved_courses if u == uid)

    async def save(self, user_id: object, course_slug: str) -> None:
        uid, slug = _uid(user_id), _slug(course_slug)
        async with self._lock:
            self.saved_courses.setdefault((uid, slug), self._now())

    async def unsave(self, user_id: object, course_slug: str) -> None:
        uid, slug = _uid(user_id), _slug(course_slug)
        async with self._lock:
            self.saved_courses.pop((uid, slug), None)

    async def goals(self, user_id: object) -> GoalsRecord:
        uid = _uid(user_id)
        async with self._lock:
            return self.learner_goals.get(uid, GoalsRecord())

    async def set_goals(
        self, user_id: object, *, weekly_goal: Any = UNCHANGED, milestone_text_ct: Any = UNCHANGED
    ) -> GoalsRecord:
        uid = _uid(user_id)
        goal = _weekly_goal(weekly_goal)
        ciphertext = _ciphertext(milestone_text_ct)
        async with self._lock:
            current = self.learner_goals.get(uid, GoalsRecord())
            row = GoalsRecord(
                weekly_goal=current.weekly_goal if goal is UNCHANGED else goal,  # type: ignore[arg-type]
                milestone_text_ct=current.milestone_text_ct if ciphertext is UNCHANGED else ciphertext,  # type: ignore[arg-type]
                updated_at=self._now(),
            )
            self.learner_goals[uid] = row
            return row

    async def course_completions(self, user_id: object) -> dict[str, date]:
        uid = _uid(user_id)
        async with self._lock:
            return {slug: row[0] for (u, slug), row in self.course_completions_rows.items() if u == uid}

    async def record_course_completion(self, user_id: object, course_slug: str, completed_on: date) -> date:
        uid, slug = _uid(user_id), _slug(course_slug)
        if not isinstance(completed_on, date) or isinstance(completed_on, datetime):
            raise ValueError("completed_on must be a date")
        async with self._lock:
            row = self.course_completions_rows.setdefault((uid, slug), (completed_on, self._now()))
            return row[0]


# --------------------------------------------------------------------------- #
# PostgreSQL
# --------------------------------------------------------------------------- #


class SqlLearningStore:
    """:class:`LearningStore` on PostgreSQL (migration 0012); one transaction per call."""

    def __init__(self, sessionmaker: Callable[[], Any] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    @staticmethod
    def _tables() -> tuple[Any, Any, Any, Any, Any]:
        from ddi_ai.db.tables import CourseCompletion, LearnerGoal, LearningEvent, LessonCompletion, SavedCourse

        return (
            LessonCompletion.__table__,
            LearningEvent.__table__,
            SavedCourse.__table__,
            LearnerGoal.__table__,
            CourseCompletion.__table__,
        )

    # ------------------------------------------------------------- completions

    @staticmethod
    async def _done(session: Any, lc: Any, uid: uuid.UUID, slug: str) -> set[str]:
        from sqlalchemy import select

        rows = (
            await session.execute(select(lc.c.lesson_id).where(lc.c.user_id == uid, lc.c.course_slug == slug))
        ).all()
        return {r[0] for r in rows}

    @staticmethod
    async def _completed_on(session: Any, cc: Any, uid: uuid.UUID, slug: str) -> date | None:
        from sqlalchemy import select

        return (
            await session.execute(select(cc.c.completed_on).where(cc.c.user_id == uid, cc.c.course_slug == slug))
        ).scalar_one_or_none()

    async def complete_lesson(
        self, user_id: object, course_slug: str, lesson_id: str, *, current_lessons: Collection[str], zone: tzinfo
    ) -> CompletionOutcome:
        from sqlalchemy import func, insert, select
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        uid, slug, lid = _uid(user_id), _slug(course_slug), _lesson(lesson_id)
        lessons = frozenset(current_lessons)
        lc, le, _, _, cc = self._tables()
        async with self._maker()() as session, session.begin():
            # Serialise completions of one user's course (released at commit or rollback).
            lock_key = f"learning.complete:{uid}:{slug}"
            await session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(lock_key, 0))))
            inserted = (
                await session.execute(
                    pg_insert(lc)
                    .values(user_id=uid, course_slug=slug, lesson_id=lid)
                    .on_conflict_do_nothing(index_elements=[lc.c.user_id, lc.c.course_slug, lc.c.lesson_id])
                    .returning(lc.c.completed_at)
                )
            ).scalar_one_or_none()
            if inserted is None:
                original = (
                    await session.execute(
                        select(lc.c.completed_at).where(
                            lc.c.user_id == uid, lc.c.course_slug == slug, lc.c.lesson_id == lid
                        )
                    )
                ).scalar_one()
                progress = course_progress(await self._done(session, lc, uid, slug), lessons)
                return CompletionOutcome(original, False, progress, await self._completed_on(session, cc, uid, slug))
            await session.execute(
                insert(le).values(
                    user_id=uid,
                    kind=EVENT_LESSON_COMPLETED,
                    course_slug=slug,
                    lesson_id=lid,
                    season=season_of_lesson(lid),
                    occurred_at=inserted,
                )
            )
            progress = course_progress(await self._done(session, lc, uid, slug), lessons)
            if progress == 100:
                await session.execute(
                    pg_insert(cc)
                    .values(user_id=uid, course_slug=slug, completed_on=local_date(_aware(inserted), zone))
                    .on_conflict_do_nothing(index_elements=[cc.c.user_id, cc.c.course_slug])
                )
            return CompletionOutcome(inserted, True, progress, await self._completed_on(session, cc, uid, slug))

    async def record_event(
        self, user_id: object, course_slug: str, kind: str, *, lesson_id: str | None = None, season: int | None = None
    ) -> datetime:
        from sqlalchemy import insert

        uid, slug = _uid(user_id), _slug(course_slug)
        checked_kind, lid, checked_season = _event(kind, lesson_id, season)
        _, le, _, _, _ = self._tables()
        async with self._maker()() as session, session.begin():
            return (
                await session.execute(
                    insert(le)
                    .values(user_id=uid, kind=checked_kind, course_slug=slug, lesson_id=lid, season=checked_season)
                    .returning(le.c.occurred_at)
                )
            ).scalar_one()

    async def completions(self, user_id: object) -> dict[str, dict[str, datetime]]:
        from sqlalchemy import select

        uid = _uid(user_id)
        lc, _, _, _, _ = self._tables()
        async with self._maker()() as session:
            rows = (
                await session.execute(
                    select(lc.c.course_slug, lc.c.lesson_id, lc.c.completed_at).where(lc.c.user_id == uid)
                )
            ).all()
        out: dict[str, dict[str, datetime]] = {}
        for slug, lid, at in rows:
            out.setdefault(slug, {})[lid] = at
        return out

    async def event_times(self, user_id: object) -> list[datetime]:
        from sqlalchemy import select

        uid = _uid(user_id)
        _, le, _, _, _ = self._tables()
        async with self._maker()() as session:
            rows = (
                await session.execute(
                    select(le.c.occurred_at).where(le.c.user_id == uid).order_by(le.c.occurred_at.desc())
                )
            ).all()
        return [r[0] for r in rows]

    async def last_events(self, user_id: object) -> dict[str, datetime]:
        from sqlalchemy import func, select

        uid = _uid(user_id)
        _, le, _, _, _ = self._tables()
        async with self._maker()() as session:
            rows = (
                await session.execute(
                    select(le.c.course_slug, func.max(le.c.occurred_at))
                    .where(le.c.user_id == uid)
                    .group_by(le.c.course_slug)
                )
            ).all()
        return {slug: at for slug, at in rows}

    # ------------------------------------------------------------- Saved_List

    async def saved(self, user_id: object) -> frozenset[str]:
        from sqlalchemy import select

        uid = _uid(user_id)
        _, _, sc, _, _ = self._tables()
        async with self._maker()() as session:
            rows = (await session.execute(select(sc.c.course_slug).where(sc.c.user_id == uid))).all()
        return frozenset(r[0] for r in rows)

    async def save(self, user_id: object, course_slug: str) -> None:
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        uid, slug = _uid(user_id), _slug(course_slug)
        _, _, sc, _, _ = self._tables()
        async with self._maker()() as session, session.begin():
            await session.execute(
                pg_insert(sc)
                .values(user_id=uid, course_slug=slug)
                .on_conflict_do_nothing(index_elements=[sc.c.user_id, sc.c.course_slug])
            )

    async def unsave(self, user_id: object, course_slug: str) -> None:
        from sqlalchemy import delete

        uid, slug = _uid(user_id), _slug(course_slug)
        _, _, sc, _, _ = self._tables()
        async with self._maker()() as session, session.begin():
            await session.execute(delete(sc).where(sc.c.user_id == uid, sc.c.course_slug == slug))

    # ------------------------------------------------------------- goals

    async def goals(self, user_id: object) -> GoalsRecord:
        from sqlalchemy import select

        uid = _uid(user_id)
        _, _, _, lg, _ = self._tables()
        async with self._maker()() as session:
            row = (
                await session.execute(
                    select(lg.c.weekly_goal, lg.c.milestone_text_ct, lg.c.updated_at).where(lg.c.user_id == uid)
                )
            ).first()
        if row is None:
            return GoalsRecord()
        goal, ct, updated = row
        return GoalsRecord(goal, bytes(ct) if ct is not None else None, updated)

    async def set_goals(
        self, user_id: object, *, weekly_goal: Any = UNCHANGED, milestone_text_ct: Any = UNCHANGED
    ) -> GoalsRecord:
        from sqlalchemy import func
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        uid = _uid(user_id)
        goal = _weekly_goal(weekly_goal)
        ciphertext = _ciphertext(milestone_text_ct)
        _, _, _, lg, _ = self._tables()
        values: dict[str, Any] = {}
        if goal is not UNCHANGED:
            values["weekly_goal"] = goal
        if ciphertext is not UNCHANGED:
            values["milestone_text_ct"] = ciphertext
        stmt = pg_insert(lg).values(user_id=uid, updated_at=func.now(), **values)
        stmt = stmt.on_conflict_do_update(
            index_elements=[lg.c.user_id],
            set_={**{name: stmt.excluded[name] for name in values}, "updated_at": func.now()},
        ).returning(lg.c.weekly_goal, lg.c.milestone_text_ct, lg.c.updated_at)
        async with self._maker()() as session, session.begin():
            row = (await session.execute(stmt)).one()
        stored_goal, ct, updated = row
        return GoalsRecord(stored_goal, bytes(ct) if ct is not None else None, updated)

    # ------------------------------------------------------------- completion dates

    async def course_completions(self, user_id: object) -> dict[str, date]:
        from sqlalchemy import select

        uid = _uid(user_id)
        _, _, _, _, cc = self._tables()
        async with self._maker()() as session:
            rows = (
                await session.execute(select(cc.c.course_slug, cc.c.completed_on).where(cc.c.user_id == uid))
            ).all()
        return {slug: day for slug, day in rows}

    async def record_course_completion(self, user_id: object, course_slug: str, completed_on: date) -> date:
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        uid, slug = _uid(user_id), _slug(course_slug)
        if not isinstance(completed_on, date) or isinstance(completed_on, datetime):
            raise ValueError("completed_on must be a date")
        _, _, _, _, cc = self._tables()
        async with self._maker()() as session, session.begin():
            await session.execute(
                pg_insert(cc)
                .values(user_id=uid, course_slug=slug, completed_on=completed_on)
                .on_conflict_do_nothing(index_elements=[cc.c.user_id, cc.c.course_slug])
            )
            stored = await self._completed_on(session, cc, uid, slug)
        return stored if stored is not None else completed_on
