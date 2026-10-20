"""Integration tests for the async repositories (task 3.2).

Runs against a throwaway, fully migrated database (see conftest.py); each test
works inside a transaction that is rolled back afterwards.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import text

from ddi_ai.models.base import utc_now
from ddi_ai.models.course import Capstone, Course, LearningOutcome, Lesson, Project, Quiz, Season
from ddi_ai.models.run import Checkpoint, GenerationRun, LogEntry
from ddi_ai.models.voice import ConsentRecord, ConsentScope, LiveVerification, VoiceProfile
from ddi_ai.storage.course_repository import CourseRepository
from ddi_ai.storage.errors import BudgetExceededError, ConflictError, NotFoundError
from ddi_ai.storage.run_repository import RunRepository
from ddi_ai.storage.voice_repository import VoiceRepository
from ddi_ai.voice_engine.encryption import VoiceCipher, VoiceDataUnavailable
from tests.unit.voice_helpers import voice_envelope

pytestmark = pytest.mark.integration

# Exactly representable in float32 (the legacy pgvector column); stored as embedding_ct now.
EMBEDDING = [i / 256 for i in range(256)]
# Embeddings are written only as ciphertext under the voice key (Req 16.3).
CIPHER = VoiceCipher(voice_envelope())


# ----------------------------------------------------------------- builders


def make_season(number: int) -> Season:
    return Season(
        number=number,
        title=f"Season {number}",
        lessons=[
            Lesson(
                id=Lesson.make_id(number, i),
                title=f"Lesson {number}.{i}",
                duration_minutes=10,
                learning_outcome_ids=["lo-01"],
            )
            for i in range(1, 5)
        ],
        quiz=Quiz(title=f"Quiz {number}"),
        project=Project(title=f"Project {number}", brief="Build something."),
    )


def make_course(slug: str = "docker-fundamentals", **overrides) -> Course:
    data = dict(
        slug=slug,
        title="Docker Fundamentals",
        program_name="Docker",
        level="beginner",
        learning_outcomes=[LearningOutcome(id="lo-01", description="Run a container")],
        seasons=[make_season(n) for n in range(1, 8)],
        capstone=Capstone(season_number=8, title="Capstone", brief="Ship an app."),
        tool_versions={"docker": "27.0"},
    )
    data.update(overrides)
    return Course(**data)


def make_consent() -> ConsentRecord:
    now = utc_now()
    return ConsentRecord(
        speaker_name="Jane Lecturer",
        speaker_id="user-1",
        signed_at=now - timedelta(days=1),
        expires_at=now + timedelta(days=365),
        scope=ConsentScope(all_courses=True, uses=["narration"]),
        verification=LiveVerification(
            phrase="seven purple lanterns",
            passed=True,
            similarity=0.91,
            verified_at=now - timedelta(days=1),
        ),
        signature="sig-abc",
    )


def make_voice(owner_id: str = "user-1", name: str = "Jane", **overrides) -> VoiceProfile:
    data = dict(
        owner_id=owner_id,
        name=name,
        provider="elevenlabs",
        provider_voice_id="el-123",
        style="teaching",
        quality_score=0.9,
        consent=make_consent(),
        embedding=EMBEDDING,
    )
    data.update(overrides)
    return VoiceProfile(**data)


# -------------------------------------------------------------------- courses


async def test_course_crud_round_trip(db_session):
    repo = CourseRepository(db_session)
    course = make_course()

    created = await repo.create(course)
    assert created.id is not None
    assert created == course.model_copy(update={"id": created.id})

    fetched = await repo.get(created.id)
    assert fetched == created
    assert await repo.get_by_slug("docker-fundamentals") == created
    assert await repo.get_by_slug("nope") is None
    assert await repo.get(uuid.uuid4()) is None

    edited = created.model_copy(update={"title": "Docker Deep Dive"})
    updated = await repo.update(edited)
    assert updated.title == "Docker Deep Dive"
    assert updated.updated_at >= created.updated_at
    assert (await repo.get(created.id)).title == "Docker Deep Dive"

    generating = await repo.update_status(created.id, "generating")
    assert generating.status == "generating"
    assert [c.id for c in await repo.list(status="generating")] == [created.id]
    assert await repo.list(status="published") == []

    await repo.delete(created.id)
    assert await repo.get(created.id) is None
    with pytest.raises(NotFoundError):
        await repo.delete(created.id)
    with pytest.raises(NotFoundError):
        await repo.update_status(created.id, "draft")


async def test_duplicate_slug_conflict_keeps_session_usable(db_session):
    repo = CourseRepository(db_session)
    await repo.create(make_course("k8s"))

    with pytest.raises(ConflictError):
        await repo.create(make_course("k8s"))

    # Only the savepoint was rolled back; the transaction still works.
    other = await repo.create(make_course("terraform"))
    assert {c.slug for c in await repo.list()} == {"k8s", "terraform"}

    with pytest.raises(ConflictError):
        await repo.update(other.model_copy(update={"slug": "k8s"}))
    assert (await repo.get(other.id)).slug == "terraform"


async def test_invalid_status_rejected_by_domain_model(db_session):
    repo = CourseRepository(db_session)
    created = await repo.create(make_course())
    with pytest.raises(ValidationError):
        await repo.update_status(created.id, "bogus")


async def test_courses_by_owner_and_voice_profile(db_session):
    voices = VoiceRepository(db_session, CIPHER)
    courses = CourseRepository(db_session)
    alice = await voices.create(make_voice("alice"))
    bob = await voices.create(make_voice("bob"))

    a1 = await courses.create(make_course("a-one", voice_profile_id=alice.id))
    await courses.create(make_course("b-one", voice_profile_id=bob.id))
    await courses.create(make_course("no-voice"))

    assert [c.id for c in await courses.list_by_owner("alice")] == [a1.id]
    assert [c.id for c in await courses.list_by_voice_profile(alice.id)] == [a1.id]
    assert await courses.list_by_owner("carol") == []


# --------------------------------------------------------------------- voices


async def test_voice_crud_and_activation(db_session):
    repo = VoiceRepository(db_session, CIPHER)
    created = await repo.create(make_voice())
    assert created.status == "pending_consent"
    assert await repo.get(created.id) == created
    assert (await repo.get(created.id)).embedding == EMBEDDING
    assert await repo.similarity(created.id, EMBEDDING) == pytest.approx(1.0)  # in-app, after decryption

    row = (
        await db_session.execute(
            text("SELECT embedding IS NULL, embedding_ct FROM voice_profiles WHERE id = :id"), {"id": created.id}
        )
    ).one()
    assert row[0] is True and row[1] is not None  # ciphertext only, plaintext column NULL

    active = await repo.set_status(created.id, "active")
    assert active.status == "active" and active.is_usable()

    renamed = await repo.update(active.model_copy(update={"style": "casual"}))
    assert (await repo.get(created.id)).style == renamed.style == "casual"

    with pytest.raises(ConflictError):
        await repo.create(make_voice())  # same owner, name and version

    await repo.delete(created.id)
    assert await repo.get(created.id) is None
    with pytest.raises(NotFoundError):
        await repo.set_status(created.id, "active")


async def test_voice_embedding_write_without_key_refused(db_session):
    with pytest.raises(VoiceDataUnavailable):
        await VoiceRepository(db_session).create(make_voice())  # no cipher: never stored in plaintext
    count = await db_session.scalar(text("SELECT count(*) FROM voice_profiles"))
    assert count == 0


async def test_activation_without_consent_rejected(db_session):
    repo = VoiceRepository(db_session, CIPHER)
    created = await repo.create(make_voice(consent=None))
    with pytest.raises(ValidationError):
        await repo.set_status(created.id, "active")
    assert (await repo.get(created.id)).status == "pending_consent"


async def test_list_active(db_session):
    repo = VoiceRepository(db_session, CIPHER)
    a = await repo.create(make_voice("alice", "A"))
    b = await repo.create(make_voice("bob", "B"))
    await repo.create(make_voice("alice", "Pending"))
    await repo.set_status(a.id, "active")
    await repo.set_status(b.id, "active")

    assert {v.id for v in await repo.list_active()} == {a.id, b.id}
    assert [v.id for v in await repo.list_active(owner_id="alice")] == [a.id]
    assert len(await repo.list_by_owner("alice")) == 2


async def test_revoke_purges_biometric_data(db_session):
    repo = VoiceRepository(db_session, CIPHER)
    created = await repo.create(make_voice())
    await repo.set_status(created.id, "active")

    revoked = await repo.revoke(created.id)
    assert revoked.status == "revoked"
    assert revoked.revoked_at is not None
    assert revoked.embedding is None
    assert revoked.provider_voice_id is None
    assert revoked.consent is not None and revoked.consent.revoked_at is not None
    assert not revoked.is_usable()

    row = (
        await db_session.execute(
            text(
                "SELECT status, embedding IS NULL, embedding_ct IS NULL, provider_voice_id IS NULL "
                "FROM voice_profiles WHERE id = :id"
            ),
            {"id": created.id},
        )
    ).one()
    assert tuple(row) == ("revoked", True, True, True)
    assert await repo.list_active() == []

    with pytest.raises(ValueError, match="revoked"):
        await repo.set_status(created.id, "active")


async def test_delete_voice_nulls_course_reference(db_session):
    voices = VoiceRepository(db_session, CIPHER)
    courses = CourseRepository(db_session)
    voice = await voices.create(make_voice())
    course = await courses.create(make_course(voice_profile_id=voice.id))

    await voices.delete(voice.id)

    reloaded = await courses.get(course.id)
    assert reloaded is not None
    assert reloaded.voice_profile_id is None


# ----------------------------------------------------------------------- runs


async def test_run_crud_and_status_transitions(db_session):
    repo = RunRepository(db_session)
    created = await repo.create(
        GenerationRun(program_name="Docker", params={"depth": "deep"}, cost_cap_usd=Decimal("5"))
    )
    assert created.id is not None
    assert await repo.get(created.id) == created
    assert await repo.get(uuid.uuid4()) is None

    running = await repo.update(created.id, status="running", phase="spec")
    assert running.started_at is not None and running.finished_at is None
    assert running.phase == "spec"

    done = await repo.update(created.id, status="completed", phase="deliver")
    assert done.finished_at is not None and done.finished_at >= done.started_at
    assert await repo.get(created.id) == done

    with pytest.raises(ValidationError):
        await repo.update(created.id, status="running", finished_at=utc_now())
    with pytest.raises(TypeError):
        await repo.update(created.id, cost_usd=Decimal("1"))
    with pytest.raises(NotFoundError):
        await repo.update(uuid.uuid4(), status="running")


async def test_checkpoint_round_trip(db_session):
    repo = RunRepository(db_session)
    run = await repo.create(GenerationRun(program_name="Docker"))
    assert await repo.load_checkpoint(run.id) is None

    checkpoint = Checkpoint(
        run_id=run.id,
        phase="execute",
        completed_task_ids=["1.1", "1.2"],
        current_task_id="2.1",
        state={"season": 2, "lessons": ["s02e01"], "nested": {"ok": True}},
    )
    await repo.save_checkpoint(run.id, checkpoint)
    assert await repo.load_checkpoint(run.id) == checkpoint
    assert (await repo.get(run.id)).checkpoint == checkpoint

    with pytest.raises(ValueError):
        await repo.save_checkpoint(run.id, checkpoint.model_copy(update={"run_id": uuid.uuid4()}))


async def test_append_log(db_session):
    repo = RunRepository(db_session)
    run = await repo.create(GenerationRun(program_name="Docker"))
    first = LogEntry(message="started", phase="understand")
    second = LogEntry(level="WARNING", message="slow source", data={"url": "https://example.com"})

    await repo.append_log(run.id, first)
    await repo.append_log(run.id, second)

    assert (await repo.get(run.id)).logs == [first, second]
    with pytest.raises(NotFoundError):
        await repo.append_log(uuid.uuid4(), first)


async def test_add_cost_enforces_cap(db_session):
    repo = RunRepository(db_session)
    run = await repo.create(GenerationRun(program_name="Docker", cost_cap_usd=Decimal("1.00")))

    assert await repo.add_cost(run.id, Decimal("0.40")) == Decimal("0.4")
    assert await repo.add_cost(run.id, "0.60") == Decimal("1.0")  # reaching the cap is fine
    with pytest.raises(BudgetExceededError):
        await repo.add_cost(run.id, Decimal("0.01"))
    assert (await repo.get(run.id)).cost_usd == Decimal("1.0")

    with pytest.raises(ValueError):
        await repo.add_cost(run.id, Decimal("-0.5"))
    with pytest.raises(NotFoundError):
        await repo.add_cost(uuid.uuid4(), Decimal("0.1"))

    uncapped = await repo.create(GenerationRun(program_name="Docker"))
    assert await repo.add_cost(uncapped.id, 123.25) == Decimal("123.25")


async def test_list_resumable(db_session):
    repo = RunRepository(db_session)
    t0 = utc_now() - timedelta(hours=1)

    def at(minutes: int) -> dict:
        ts = t0 + timedelta(minutes=minutes)
        return {"created_at": ts, "updated_at": ts}

    paused = await repo.create(
        GenerationRun(program_name="A", status="paused", started_at=t0, **at(1))
    )
    queued = await repo.create(GenerationRun(program_name="B", **at(2)))
    running = await repo.create(
        GenerationRun(program_name="C", status="running", started_at=t0, **at(3))
    )
    await repo.create(
        GenerationRun(
            program_name="D", status="completed", started_at=t0, finished_at=t0, **at(4)
        )
    )
    await repo.create(GenerationRun(program_name="E", status="cancelled", finished_at=t0, **at(5)))

    resumable = await repo.list_resumable()
    assert [r.id for r in resumable] == [paused.id, queued.id, running.id]
    assert [r.id for r in await repo.list_resumable(limit=1)] == [paused.id]
