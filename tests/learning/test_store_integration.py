"""``SqlLearningStore`` and the learning privacy coverage on PostgreSQL (luim task 5.8).

Runs on a throwaway database migrated to head (``migrated_store_db_url``, tests/conftest.py) and
skips when Postgres is unreachable.

The learning records have no version column and write no Audit_Log entry. The concurrency test
therefore races completions of the same lessons, which the course advisory lock serialises, and
the rollback test forces a failure in the middle of the completion transaction.

* Concurrent completions of the same lessons record each Lesson_Completion and its Learning_Event
  once. Each lesson reports ``created`` for exactly one caller, every caller sees the first time,
  and the course is dated once (Req 15.4, 17.3). Concurrent Saved_List and goal writes leave one
  row each.
* A failure after the Lesson_Completion insert and before the transaction commits leaves no
  Lesson_Completion, Learning_Event or completion date, and the next completion succeeds.
* The export's ``learning.json`` holds the user's records. Account deletion removes the rows of
  all five learning tables, and another user's records stay (Req 15.9, 17.8).
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC
from typing import Any

import pytest
from sqlalchemy import func, select

from ddi_ai.db.tables import CourseCompletion, LearnerGoal, LearningEvent, LessonCompletion, SavedCourse
from ddi_ai.learning.service import milestone_aad
from ddi_ai.learning.store import SqlLearningStore
from ddi_ai.privacy.deletion import SqlAccountData
from tests.integration.luim_sql import export_files, json_file, make_envelope, new_user, run, store_sessionmaker
from tests.integration.sql_auth import delete_users

pytestmark = pytest.mark.integration

CALLERS = 16
GATHER_TIMEOUT_S = 60
DOCKER = "docker-basics"
KUBE = "kube-basics"
LESSONS = ("s01e01", "s01e02")
LEARNING_TABLES = {
    "lesson_completions": LessonCompletion.__table__,
    "learning_events": LearningEvent.__table__,
    "saved_courses": SavedCourse.__table__,
    "learner_goals": LearnerGoal.__table__,
    "course_completions": CourseCompletion.__table__,
}


class LearningEventInsertFails:
    """Session wrapper: the Learning_Event insert of a completion raises after the lesson row was written."""

    def __init__(self, session: Any) -> None:
        self._session = session

    async def __aenter__(self) -> LearningEventInsertFails:
        await self._session.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> Any:
        return await self._session.__aexit__(*exc)

    def begin(self) -> Any:
        return self._session.begin()

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        if "INSERT INTO learning_events" in str(statement):
            raise RuntimeError("forced learning event failure")
        return await self._session.execute(statement, *args, **kwargs)


async def row_counts(sessionmaker: Any, user_id: uuid.UUID) -> dict[str, int]:
    out: dict[str, int] = {}
    async with sessionmaker() as session:
        for name, table in LEARNING_TABLES.items():
            count = await session.execute(
                select(func.count()).select_from(table).where(table.c.user_id == user_id)
            )
            out[name] = int(count.scalar_one())
    return out


async def gather(*calls: Any) -> list[Any]:
    async with asyncio.timeout(GATHER_TIMEOUT_S):
        return await asyncio.gather(*calls)


# --------------------------------------------------------------------------- #
# Concurrency
# --------------------------------------------------------------------------- #


def test_concurrent_completions_record_each_lesson_once(migrated_store_db_url: str) -> None:
    """**Validates: Requirements 15.4, 17.3**"""
    run(_concurrent_completions(migrated_store_db_url))


async def _concurrent_completions(db_url: str) -> None:
    async with store_sessionmaker(db_url) as sm:
        store = SqlLearningStore(sm)
        uid = await new_user(sm, make_envelope())
        try:
            asked = [LESSONS[i % len(LESSONS)] for i in range(CALLERS)]
            outcomes = await gather(
                *(store.complete_lesson(uid, DOCKER, lid, current_lessons=LESSONS, zone=UTC) for lid in asked)
            )
            for lesson in LESSONS:
                mine = [o for o, lid in zip(outcomes, asked, strict=True) if lid == lesson]
                assert sum(o.created for o in mine) == 1, lesson
                assert len({o.completed_at for o in mine}) == 1, lesson  # everyone sees the first time

            # Completions of one course are serialised: the first created one finds 50 %, the second 100 %.
            created = sorted((o for o in outcomes if o.created), key=lambda o: o.progress)
            assert [o.progress for o in created] == [50, 100]
            last = created[-1]
            assert last.completed_on == last.completed_at.astimezone(UTC).date()

            counts = await row_counts(sm, uid)
            assert (counts["lesson_completions"], counts["learning_events"], counts["course_completions"]) == (2, 2, 1)
            assert set((await store.completions(uid))[DOCKER]) == set(LESSONS)
            assert await store.course_completions(uid) == {DOCKER: last.completed_on}

            # Saved_List and goal writes from many callers leave one row each.
            await gather(*(store.save(uid, DOCKER) for _ in range(CALLERS)))
            await gather(*(store.set_goals(uid, weekly_goal=1 + i % 7) for i in range(CALLERS)))
            assert await store.saved(uid) == frozenset({DOCKER})
            assert 1 <= (await store.goals(uid)).weekly_goal <= 7
            counts = await row_counts(sm, uid)
            assert (counts["saved_courses"], counts["learner_goals"]) == (1, 1)
        finally:
            await delete_users(sm, [uid])


# --------------------------------------------------------------------------- #
# Transaction: a failure part way through saves nothing
# --------------------------------------------------------------------------- #


def test_a_failed_completion_leaves_no_lesson_event_or_completion_date(migrated_store_db_url: str) -> None:
    """**Validates: Requirements 15.4**"""
    run(_completion_rollback(migrated_store_db_url))


async def _completion_rollback(db_url: str) -> None:
    async with store_sessionmaker(db_url) as sm:
        uid = await new_user(sm, make_envelope())
        failing = SqlLearningStore(lambda: LearningEventInsertFails(sm()))
        try:
            with pytest.raises(RuntimeError, match="forced learning event failure"):
                await failing.complete_lesson(uid, KUBE, "s01e01", current_lessons=("s01e01",), zone=UTC)
            assert await row_counts(sm, uid) == dict.fromkeys(LEARNING_TABLES, 0)

            # The advisory lock was released with the rollback, so the next completion goes through.
            done = await SqlLearningStore(sm).complete_lesson(
                uid, KUBE, "s01e01", current_lessons=("s01e01",), zone=UTC
            )
            assert (done.created, done.progress) == (True, 100)
            assert await row_counts(sm, uid) == {
                "lesson_completions": 1,
                "learning_events": 1,
                "saved_courses": 0,
                "learner_goals": 0,
                "course_completions": 1,
            }
        finally:
            await delete_users(sm, [uid])


# --------------------------------------------------------------------------- #
# Export and deletion
# --------------------------------------------------------------------------- #


def test_export_and_deletion_cover_every_learning_table(migrated_store_db_url: str) -> None:
    """**Validates: Requirements 15.9, 17.8**"""
    run(_export_and_deletion(migrated_store_db_url))


async def _export_and_deletion(db_url: str) -> None:
    async with store_sessionmaker(db_url) as sm:
        envelope = make_envelope()
        store = SqlLearningStore(sm)
        uid = await new_user(sm, envelope)
        other = await new_user(sm, envelope)
        try:
            for user in (uid, other):
                done = await store.complete_lesson(user, KUBE, "s01e01", current_lessons=("s01e01",), zone=UTC)
                assert done.progress == 100 and done.completed_on is not None
                await store.save(user, DOCKER)
            await store.record_event(uid, DOCKER, "lab_passed", lesson_id="s01e02", season=1)
            ciphertext = envelope.encrypt("profile", "Ship the capstone", milestone_aad(uid))
            await store.set_goals(uid, weekly_goal=3, milestone_text_ct=ciphertext)

            files = await export_files(sm, envelope, uid)
            learning = json_file(files, "learning.json")
            assert [(r["course_slug"], r["lesson_id"]) for r in learning["lesson_completions"]] == [(KUBE, "s01e01")]
            assert sorted((e["kind"], e["course_slug"]) for e in learning["learning_events"]) == [
                ("lab_passed", DOCKER),
                ("lesson_completed", KUBE),
            ]
            assert [r["course_slug"] for r in learning["course_completions"]] == [KUBE]
            assert [r["course_slug"] for r in learning["saved_courses"]] == [DOCKER]
            assert learning["goals"]["weekly_goal"] == 3
            assert learning["goals"]["milestone_text"] == "Ship the capstone"  # decrypted for the owner
            assert "learning.json" in json_file(files, "manifest.json")["files"]

            counts = await SqlAccountData(envelope, sm).delete_rows(uid, keep_request_id=uuid.uuid4())
            assert {name: counts[name] for name in LEARNING_TABLES} == {
                "lesson_completions": 1,
                "learning_events": 2,
                "saved_courses": 1,
                "learner_goals": 1,
                "course_completions": 1,
            }
            assert await row_counts(sm, uid) == dict.fromkeys(LEARNING_TABLES, 0)
            assert await store.completions(uid) == {}
            assert (await store.goals(uid)).weekly_goal is None
            # The other user's records stay.
            assert await row_counts(sm, other) == {
                "lesson_completions": 1,
                "learning_events": 1,
                "saved_courses": 1,
                "learner_goals": 0,
                "course_completions": 1,
            }
        finally:
            await delete_users(sm, [uid, other])
