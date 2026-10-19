"""Unit and property tests for the Pydantic domain models (task 3.1)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import get_args
from uuid import uuid4

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from ddi_ai.db import tables
from ddi_ai.models import course as course_mod
from ddi_ai.models import run as run_mod
from ddi_ai.models import voice as voice_mod
from ddi_ai.models.course import (
    Capstone,
    Course,
    LearningOutcome,
    Lesson,
    LessonAssets,
    Project,
    Quiz,
    QuizQuestion,
    Season,
    Thumbnail,
)
from ddi_ai.models.run import Checkpoint, GenerationRun, LogEntry
from ddi_ai.models.voice import ConsentRecord, ConsentScope, LiveVerification, VoiceProfile

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)

# ----------------------------------------------------------------- builders


def make_season(number: int, lessons: int = 4, minutes: int = 10) -> Season:
    return Season(
        number=number,
        title=f"Season {number}",
        lessons=[
            Lesson(
                id=Lesson.make_id(number, i),
                title=f"Lesson {number}.{i}",
                duration_minutes=minutes,
                learning_outcome_ids=["lo-01"],
            )
            for i in range(1, lessons + 1)
        ],
        quiz=Quiz(title=f"Quiz {number}"),
        project=Project(title=f"Project {number}", brief="Build something."),
    )


def make_course(content_seasons: int = 7, **overrides) -> Course:
    data = dict(
        slug="docker-fundamentals",
        title="Docker Fundamentals",
        program_name="Docker",
        learning_outcomes=[LearningOutcome(id="lo-01", description="Run a container")],
        seasons=[make_season(n) for n in range(1, content_seasons + 1)],
        capstone=Capstone(
            season_number=content_seasons + 1, title="Capstone", brief="Ship an app."
        ),
        created_at=T0,
        updated_at=T0,
    )
    data.update(overrides)
    return Course(**data)


def make_consent(**overrides) -> ConsentRecord:
    data = dict(
        speaker_name="Jane Lecturer",
        speaker_id="user-1",
        signed_at=T0,
        expires_at=T0 + timedelta(days=365),
        scope=ConsentScope(all_courses=True, uses=["narration"]),
        verification=LiveVerification(
            phrase="seven purple lanterns", passed=True, similarity=0.91, verified_at=T0
        ),
        signature="sig-abc",
    )
    data.update(overrides)
    return ConsentRecord(**data)


# ------------------------------------------------- literals match DB tuples


@pytest.mark.parametrize(
    ("literal", "db_values"),
    [
        (course_mod.CourseStatus, tables.COURSE_STATUSES),
        (voice_mod.VoiceProfileStatus, tables.VOICE_PROFILE_STATUSES),
        (voice_mod.VoiceProviderName, tables.VOICE_PROVIDERS),
        (run_mod.RunMode, tables.RUN_MODES),
        (run_mod.RunPhase, tables.RUN_PHASES),
        (run_mod.RunStatus, tables.RUN_STATUSES),
    ],
)
def test_literals_match_db_check_constraints(literal, db_values):
    assert get_args(literal) == db_values


def test_embedding_dim_matches_db():
    assert voice_mod.SPEAKER_EMBEDDING_DIM == tables.SPEAKER_EMBEDDING_DIM


# --------------------------------------------------------------------- course


def test_valid_course_construction():
    c = make_course()
    assert c.total_seasons == 8
    assert len(c.lessons) == 28
    assert c.total_minutes == 280
    assert c.lesson("s02e03").season_number == 2
    assert c.lesson("s02e03").number == 3
    assert c.synthetic_voice_disclosure


@pytest.mark.parametrize("minutes", [4, 16, 0])
def test_lesson_duration_out_of_bounds_rejected(minutes):
    with pytest.raises(ValidationError, match="duration_minutes"):
        Lesson(id="s01e01", title="x", duration_minutes=minutes)


@pytest.mark.parametrize("minutes", [5, 15])
def test_lesson_duration_bounds_inclusive(minutes):
    assert Lesson(id="s01e01", title="x", duration_minutes=minutes).duration_minutes == minutes


@pytest.mark.parametrize("count", [3, 9])
def test_lessons_per_season_bounds(count):
    with pytest.raises(ValidationError, match="lessons"):
        make_season(1, lessons=count)


@pytest.mark.parametrize("content_seasons", [6, 12])
def test_season_count_bounds(content_seasons):
    # 6 content + capstone = 7 total (< 8); 12 content + capstone = 13 (> 12)
    with pytest.raises(ValidationError):
        make_course(content_seasons=content_seasons)


def test_max_season_count_accepted():
    assert make_course(content_seasons=11).total_seasons == 12


def test_capstone_must_be_final_season():
    with pytest.raises(ValidationError, match="capstone must be the final season"):
        make_course(capstone=Capstone(season_number=9, title="C", brief="b"))


def test_short_title_max_six_words():
    Lesson(id="s01e01", title="x", short_title="One two three four five six", duration_minutes=5)
    with pytest.raises(ValidationError, match="at most 6"):
        Lesson(id="s01e01", title="x", short_title="one two three four five six seven", duration_minutes=5)


def test_duplicate_lesson_id_rejected():
    s = make_season(1)
    lessons = list(s.lessons)
    lessons[1] = lessons[0]
    with pytest.raises(ValidationError, match="duplicate lesson ids"):
        Season(number=1, title="S", lessons=lessons, quiz=s.quiz, project=s.project)


def test_non_sequential_lessons_rejected():
    s = make_season(1)
    lessons = [*s.lessons[:3], Lesson(id="s01e09", title="x", duration_minutes=5)]
    with pytest.raises(ValidationError, match="sequentially"):
        Season(number=1, title="S", lessons=lessons, quiz=s.quiz, project=s.project)


def test_unknown_learning_outcome_reference_rejected():
    with pytest.raises(ValidationError, match="unknown learning outcomes"):
        make_course(learning_outcomes=[])


def test_prerequisite_must_come_earlier():
    seasons = [make_season(n) for n in range(1, 8)]
    first = seasons[0]
    bad = first.lessons[0].model_copy(update={"prerequisites": ["s02e01"]})
    seasons[0] = first.model_copy(update={"lessons": [bad, *first.lessons[1:]]})
    with pytest.raises(ValidationError, match="must come earlier"):
        make_course(seasons=seasons)


def test_storage_key_must_be_relative():
    assert LessonAssets(video="courses\\x\\v.mp4").video == "courses/x/v.mp4"
    for bad in ("/etc/passwd", "../escape.mp4", "C:/x.mp4"):
        with pytest.raises(ValidationError):
            LessonAssets(video=bad)


def test_thumbnail_alternates_limited_and_alt_text_required():
    Thumbnail(key="t/thumb.png", alternates=["t/thumb_alt1.png", "t/thumb_alt2.png"], alt_text="A")
    with pytest.raises(ValidationError):
        Thumbnail(key="t.png", alternates=["a.png", "b.png", "c.png"], alt_text="A")
    with pytest.raises(ValidationError):
        Thumbnail(key="t.png", alt_text="")


def test_quiz_answer_must_be_an_option():
    with pytest.raises(ValidationError, match="answers not in options"):
        QuizQuestion(id="q1", kind="multiple_choice", prompt="?", options=["a", "b"], answers=["c"])


def test_naive_datetime_rejected():
    with pytest.raises(ValidationError):
        make_course(created_at=datetime(2026, 1, 1), updated_at=datetime(2026, 1, 1))


def test_unknown_field_rejected():
    with pytest.raises(ValidationError):
        Course.from_json(make_course().to_json().replace('"slug"', '"slugg"', 1))


def test_demo_plan_rules():
    from ddi_ai.models.course import DemoPlan

    assert DemoPlan().kind == "none"
    with pytest.raises(ValidationError, match="requires_sandbox_execution"):
        DemoPlan(kind="screen_capture")
    assert DemoPlan(kind="screen_capture", requires_sandbox_execution=True).requires_sandbox_execution
    with pytest.raises(ValidationError, match="rationale"):
        DemoPlan(kind="generated_video")
    DemoPlan(kind="generated_video", rationale="abstract process")
    with pytest.raises(ValidationError):
        DemoPlan(kind="slides", steps=[f"step {i}" for i in range(13)])  # at most 12 steps
    with pytest.raises(ValidationError):
        DemoPlan(kind="filmed_footage")


def test_practice_plan_rules():
    from ddi_ai.models.course import PracticePlan

    assert PracticePlan().modality == "quiz_only"
    PracticePlan(modality="none")
    with pytest.raises(ValidationError, match="validator_hint"):
        PracticePlan(modality="terminal_sandbox", auto_validatable=True)
    PracticePlan(modality="terminal_sandbox", auto_validatable=True, validator_hint="container web is running")
    PracticePlan(modality="terminal_sandbox")  # not auto-validated: no hint needed
    with pytest.raises(ValidationError, match="rubric"):
        PracticePlan(modality="case_analysis", rubric=["one criterion"])
    PracticePlan(modality="case_analysis", rubric=["identifies issues", "applies rules"])


def test_practical_lesson_needs_hands_on_practice():
    from ddi_ai.models.course import PracticePlan

    with pytest.raises(ValidationError, match="hands-on practice"):
        Lesson(id="s01e01", title="x", duration_minutes=5, practical=True, practice=PracticePlan(modality="quiz_only"))
    with pytest.raises(ValidationError, match="hands-on practice"):
        Lesson(id="s01e01", title="x", duration_minutes=5, practical=True, practice=PracticePlan(modality="none"))
    ok = Lesson(
        id="s01e01", title="x", duration_minutes=5, practical=True, practice=PracticePlan(modality="simulation")
    )
    assert Lesson.from_json(ok.to_json()) == ok
    # Unplanned practice (older course.json files) and theory lessons stay valid.
    assert Lesson(id="s01e01", title="x", duration_minutes=5, practical=True).practice is None
    Lesson(id="s01e01", title="x", duration_minutes=5, practice=PracticePlan(modality="quiz_only"))


def test_course_json_round_trip_example():
    c = make_course(voice_profile_id=uuid4(), tool_versions={"docker": "27.3.1"})
    assert Course.from_json(c.to_json()) == c
    assert Course.from_dict(c.to_dict()) == c


# ---------------------------------------------------------------------- voice


def test_consent_expiry_must_follow_signing():
    with pytest.raises(ValidationError, match="expires_at must be after signed_at"):
        make_consent(expires_at=T0)


def test_consent_validity_window():
    c = make_consent()
    assert not c.is_valid(T0 - timedelta(seconds=1))
    assert c.is_valid(T0)
    assert c.is_valid(T0 + timedelta(days=364))
    assert not c.is_valid(T0 + timedelta(days=365))


def test_consent_invalid_when_revoked_or_unverified():
    assert not make_consent(revoked_at=T0 + timedelta(days=1)).is_valid(T0 + timedelta(days=2))
    assert not make_consent(verification=None).is_valid(T0)
    with pytest.raises(ValueError):
        make_consent().is_valid(datetime(2026, 6, 1))  # naive


def test_consent_scope_requires_explicit_courses():
    with pytest.raises(ValidationError, match="course_ids or set all_courses"):
        ConsentScope(uses=["narration"])
    scope = ConsentScope(course_ids=["docker-fundamentals"], uses=["narration"])
    assert scope.permits("docker-fundamentals", "narration")
    assert not scope.permits("other-course", "narration")
    assert not scope.permits("docker-fundamentals", "marketing")


def test_consent_digest_ignores_signature():
    a = make_consent()
    assert a.payload_digest() == make_consent(signature="other").payload_digest()
    assert a.payload_digest() != make_consent(speaker_name="Someone Else").payload_digest()


def _profile(**overrides) -> VoiceProfile:
    data = dict(
        owner_id="user-1",
        name="Teaching voice",
        provider="elevenlabs",
        created_at=T0,
        updated_at=T0 + timedelta(hours=1),
    )
    data.update(overrides)
    return VoiceProfile(**data)


def test_active_profile_without_consent_rejected():
    with pytest.raises(ValidationError, match="requires a consent record"):
        _profile(status="active")


def test_active_profile_with_unverified_or_expired_consent_rejected():
    with pytest.raises(ValidationError, match="live verification"):
        _profile(status="active", consent=make_consent(verification=None))
    expired = make_consent(expires_at=T0 + timedelta(minutes=30))
    with pytest.raises(ValidationError, match="valid at activation"):
        _profile(status="active", consent=expired)


def test_active_profile_usability_tracks_consent():
    p = _profile(status="active", consent=make_consent(), quality_score=0.9)
    assert p.is_usable(T0 + timedelta(days=1))
    assert not p.is_usable(T0 + timedelta(days=400))
    assert p.can_serve("any-course", "narration", T0 + timedelta(days=1))
    assert VoiceProfile.from_json(p.to_json()) == p


def test_profile_field_rules():
    with pytest.raises(ValidationError):
        _profile(version=0)
    with pytest.raises(ValidationError):
        _profile(quality_score=1.5)
    with pytest.raises(ValidationError, match="256 dimensions"):
        _profile(embedding=[0.0] * 10)
    _profile(embedding=[0.1] * 256)
    with pytest.raises(ValidationError, match="revoked_at"):
        _profile(status="revoked")


# ------------------------------------------------------------------------ run


def test_run_defaults_and_log():
    run = GenerationRun(program_name="Docker")
    assert (run.mode, run.phase, run.status, run.cost_usd) == ("auto", "understand", "queued", 0)
    entry = run.log("researching", sources=3)
    assert entry.phase == "understand" and run.logs == [entry]


def test_run_cost_rules():
    with pytest.raises(ValidationError):
        GenerationRun(program_name="x", cost_usd=Decimal("-0.01"))
    with pytest.raises(ValidationError):
        GenerationRun(program_name="x", cost_usd=Decimal("0.00001"))  # > 4 decimal places
    run = GenerationRun(program_name="x", cost_usd=Decimal("12.5"), cost_cap_usd=Decimal("10"))
    assert run.over_budget


def test_run_status_timestamps():
    with pytest.raises(ValidationError, match="started_at"):
        GenerationRun(program_name="x", status="running")
    with pytest.raises(ValidationError, match="finished_at"):
        GenerationRun(program_name="x", status="completed", started_at=T0)
    with pytest.raises(ValidationError, match="before started_at"):
        GenerationRun(
            program_name="x", status="failed", started_at=T0, finished_at=T0 - timedelta(1)
        )


def test_checkpoint_rules():
    rid = uuid4()
    with pytest.raises(ValidationError, match="duplicate"):
        Checkpoint(run_id=rid, phase="execute", completed_task_ids=["a", "a"])
    with pytest.raises(ValidationError, match="different run"):
        GenerationRun(id=uuid4(), program_name="x", checkpoint=Checkpoint(run_id=rid, phase="spec"))


# ------------------------------------------------------- property: round-trip

_tz = st.integers(min_value=-14 * 60, max_value=14 * 60).map(
    lambda m: timezone(timedelta(minutes=m))
)
_aware = st.datetimes(
    min_value=datetime(2000, 1, 1), max_value=datetime(2100, 1, 1), timezones=_tz
)
_text = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=20
).filter(str.strip)
_json = st.recursive(
    st.none() | st.booleans() | st.integers(-(2**53), 2**53)
    | st.floats(allow_nan=False, allow_infinity=False) | st.text(max_size=10),
    lambda kids: st.lists(kids, max_size=3) | st.dictionaries(st.text(max_size=5), kids, max_size=3),
    max_leaves=8,
)


@st.composite
def courses(draw) -> Course:
    n_seasons = draw(st.integers(7, 11))
    outcome_ids = [f"lo-{i:02d}" for i in range(1, draw(st.integers(1, 4)) + 1)]
    seasons = []
    for n in range(1, n_seasons + 1):
        lessons = [
            Lesson(
                id=Lesson.make_id(n, i),
                title=draw(_text),
                duration_minutes=draw(st.integers(5, 15)),
                type=draw(st.sampled_from(get_args(course_mod.LessonType))),
                practical=draw(st.booleans()),
                learning_outcome_ids=draw(st.lists(st.sampled_from(outcome_ids), max_size=2)),
            )
            for i in range(1, draw(st.integers(4, 8)) + 1)
        ]
        seasons.append(
            Season(
                number=n,
                title=draw(_text),
                lessons=lessons,
                quiz=Quiz(title="Quiz", pass_threshold=draw(st.floats(0, 1))),
                project=Project(title="P", brief=draw(_text)),
            )
        )
    created = draw(_aware)
    return Course(
        slug="c-" + draw(st.from_regex(r"[a-z0-9]{1,10}", fullmatch=True)),
        title=draw(_text),
        program_name=draw(_text),
        level=draw(st.none() | st.sampled_from(get_args(course_mod.CourseLevel))),
        status=draw(st.sampled_from(tables.COURSE_STATUSES)),
        voice_profile_id=draw(st.none() | st.uuids()),
        learning_outcomes=[LearningOutcome(id=i, description="d") for i in outcome_ids],
        seasons=seasons,
        capstone=Capstone(season_number=n_seasons + 1, title="Cap", brief="b"),
        tool_versions=draw(st.dictionaries(_text, _text, max_size=3)),
        created_at=created,
        updated_at=created + draw(st.timedeltas(timedelta(0), timedelta(days=30))),
    )


@st.composite
def runs(draw) -> GenerationRun:
    run_id = draw(st.uuids())
    status = draw(st.sampled_from(tables.RUN_STATUSES))
    started = draw(_aware)
    needs_start = status not in ("queued", "cancelled")
    terminal = status in run_mod.TERMINAL_STATUSES
    return GenerationRun(
        id=run_id,
        program_name=draw(_text),
        mode=draw(st.sampled_from(tables.RUN_MODES)),
        phase=draw(st.sampled_from(tables.RUN_PHASES)),
        status=status,
        params=draw(st.dictionaries(st.text(max_size=5), _json, max_size=3)),
        checkpoint=draw(
            st.none()
            | st.builds(
                Checkpoint,
                run_id=st.just(run_id),
                phase=st.sampled_from(tables.RUN_PHASES),
                completed_task_ids=st.lists(_text, max_size=4, unique=True),
                state=st.dictionaries(st.text(max_size=5), _json, max_size=3),
                created_at=_aware,
            )
        ),
        logs=draw(
            st.lists(
                st.builds(
                    LogEntry,
                    timestamp=_aware,
                    level=st.sampled_from(get_args(run_mod.LogLevel)),
                    message=_text,
                    data=st.dictionaries(st.text(max_size=5), _json, max_size=2),
                ),
                max_size=3,
            )
        ),
        cost_usd=draw(st.decimals(min_value=0, max_value=10**7, places=4)),
        cost_cap_usd=draw(st.none() | st.decimals(min_value="0.0001", max_value=10**7, places=4)),
        started_at=started if needs_start else None,
        finished_at=started + timedelta(hours=1) if terminal else None,
        created_at=T0,
        updated_at=T0,
    )


@settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(courses())
def test_property_course_json_round_trip(course: Course):
    """**Validates: Requirements 1.2** — course.json survives serialize/parse unchanged."""
    assert Course.from_json(course.to_json()) == course
    assert Course.from_json(course.to_json(indent=None)) == course


@settings(max_examples=100, deadline=None)
@given(runs())
def test_property_run_json_round_trip(run: GenerationRun):
    """**Validates: Requirements 1.4** — run state (with checkpoint/logs) survives JSON."""
    assert GenerationRun.from_json(run.to_json()) == run
