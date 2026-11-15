"""Async repository for courses (``courses`` table <-> :class:`ddi_ai.models.Course`).

Storage layout: the full domain model is stored in ``course_json``; the flat
columns (slug, title, status, voice_profile_id, timestamps, ...) are copies used
for querying and constraints. On read the flat columns win, so a direct SQL
status change is never shadowed by a stale JSON value.

Transactions: the repository takes an :class:`AsyncSession` and only flushes.
The caller owns the transaction and decides when to commit.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from ddi_ai.db.tables import Course as CourseRow
from ddi_ai.db.tables import VoiceProfile as VoiceProfileRow
from ddi_ai.models.base import utc_now
from ddi_ai.models.course import Course, CourseStatus
from ddi_ai.storage._db import guarded_write, revalidate
from ddi_ai.storage.errors import NotFoundError

DEFAULT_LIMIT = 100


def _to_domain(row: CourseRow) -> Course:
    data = dict(row.course_json)
    data.update(
        id=row.id,
        slug=row.slug,
        title=row.title,
        program_name=row.program_name,
        level=row.level,
        language=row.language,
        status=row.status,
        voice_profile_id=row.voice_profile_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )
    return Course.model_validate(data)


def _apply(row: CourseRow, course: Course) -> None:
    row.slug = course.slug
    row.title = course.title
    row.program_name = course.program_name
    row.level = course.level
    row.language = course.language
    row.status = course.status
    row.voice_profile_id = course.voice_profile_id
    row.course_json = course.to_dict()
    row.created_at = course.created_at
    # Always set explicitly so the ORM ``onupdate`` never leaves an expired
    # attribute (which would need a lazy load, not allowed under asyncio).
    row.updated_at = course.updated_at


def _check_page(limit: int, offset: int) -> None:
    if limit < 1:
        raise ValueError("limit must be >= 1")
    if offset < 0:
        raise ValueError("offset must be >= 0")


class CourseRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # -- internals ------------------------------------------------------------

    async def _row(self, course_id: uuid.UUID) -> CourseRow | None:
        # populate_existing: always re-read, never trust a possibly stale identity map.
        return await self._session.get(CourseRow, course_id, populate_existing=True)

    async def _require_row(self, course_id: uuid.UUID) -> CourseRow:
        row = await self._row(course_id)
        if row is None:
            raise NotFoundError(f"course {course_id} not found")
        return row

    async def _all(self, stmt: Select[tuple[CourseRow]]) -> list[Course]:
        result = await self._session.execute(stmt.execution_options(populate_existing=True))
        return [_to_domain(row) for row in result.scalars()]

    async def _write(self, row: CourseRow, course: Course, *, add: bool = False) -> Course:
        async with guarded_write(self._session, f"course slug {course.slug!r} already exists"):
            _apply(row, course)
            if add:
                self._session.add(row)
        return _to_domain(row)

    # -- commands -------------------------------------------------------------

    async def create(self, course: Course) -> Course:
        """Insert a course. Assigns an id if missing. Duplicate slug -> ConflictError."""
        course = revalidate(course, id=course.id or uuid.uuid4())
        return await self._write(CourseRow(id=course.id), course, add=True)

    async def update(self, course: Course) -> Course:
        """Replace a stored course (course_json and flat columns).

        ``created_at`` is kept from the database and ``updated_at`` is set to now.
        """
        if course.id is None:
            raise ValueError("cannot update a course without an id")
        row = await self._require_row(course.id)
        updated = revalidate(course, created_at=row.created_at, updated_at=utc_now())
        return await self._write(row, updated)

    async def update_status(self, course_id: uuid.UUID, status: CourseStatus) -> Course:
        row = await self._require_row(course_id)
        updated = revalidate(_to_domain(row), status=status, updated_at=utc_now())
        return await self._write(row, updated)

    async def delete(self, course_id: uuid.UUID) -> None:
        """Hard delete. Runs and documents of the course cascade in the database."""
        row = await self._require_row(course_id)
        await self._session.delete(row)
        await self._session.flush()

    # -- queries --------------------------------------------------------------

    async def get(self, course_id: uuid.UUID) -> Course | None:
        row = await self._row(course_id)
        return None if row is None else _to_domain(row)

    async def get_by_slug(self, slug: str) -> Course | None:
        stmt = select(CourseRow).where(CourseRow.slug == slug)
        found = await self._all(stmt)
        return found[0] if found else None

    async def list(
        self,
        status: CourseStatus | None = None,
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
    ) -> Sequence[Course]:
        """Courses newest first, optionally filtered by status."""
        _check_page(limit, offset)
        stmt = select(CourseRow)
        if status is not None:
            stmt = stmt.where(CourseRow.status == status)
        stmt = stmt.order_by(CourseRow.created_at.desc(), CourseRow.id).limit(limit).offset(offset)
        return await self._all(stmt)

    async def list_by_voice_profile(self, voice_profile_id: uuid.UUID) -> Sequence[Course]:
        stmt = (
            select(CourseRow)
            .where(CourseRow.voice_profile_id == voice_profile_id)
            .order_by(CourseRow.created_at.desc(), CourseRow.id)
        )
        return await self._all(stmt)

    async def list_by_owner(self, owner_id: str) -> Sequence[Course]:
        """Courses of a user ("find courses by user").

        There is no owner column on ``courses`` yet (auth comes later), so
        ownership is derived from the course's voice profile: a course belongs
        to ``owner_id`` when its voice profile has that ``owner_id``. Courses
        without a voice profile are not returned.
        """
        stmt = (
            select(CourseRow)
            .join(VoiceProfileRow, CourseRow.voice_profile_id == VoiceProfileRow.id)
            .where(VoiceProfileRow.owner_id == owner_id)
            .order_by(CourseRow.created_at.desc(), CourseRow.id)
        )
        return await self._all(stmt)
