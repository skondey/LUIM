"""Task 5.4: ``ddi_ai.learning.service`` over the in-memory store (design Part E).

Real collaborators: :class:`InMemoryLearningStore`, :class:`LearningCatalog` over a
``LocalFileStorage`` and the in-memory Catalogue, the platform :class:`Envelope` and a
:class:`BrandingService` over the test Default_Branding tree. The Display_Name store is a small
fixed stand-in. Property tests for these flows are tasks 5.5 and 5.6.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from ddi_ai.access.model import LEARNER, Entitlement, Scope, Subject
from ddi_ai.accounts.display_name import DisplayNameRecord
from ddi_ai.billing.catalogue import CatalogueService, CourseListing, CourseRecord, InMemoryCatalogueStore
from ddi_ai.branding.defaults import DefaultBranding, load_default_branding
from ddi_ai.branding.service import BrandingService
from ddi_ai.branding.store import InMemoryBrandingStore
from ddi_ai.learning.catalog import LearningCatalog, course_key
from ddi_ai.learning.service import (
    RULE_CONTROL_CHARS,
    RULE_NOT_WHOLE_NUMBER,
    RULE_OUT_OF_RANGE,
    RULE_TOO_LONG,
    RULE_TOO_SHORT,
    CourseNotFound,
    LearningInvalid,
    LearningService,
    LearningUnavailable,
    LessonUnavailable,
    ProfileDataUnavailable,
    milestone_aad,
)
from ddi_ai.learning.store import GoalsRecord, InMemoryLearningStore
from ddi_ai.security.crypto import Envelope
from ddi_ai.storage.files import LocalFileStorage

KEK = "learning-test-kek-" + "k" * 32
T0 = datetime(2027, 1, 18, 11, 30, tzinfo=UTC)  # a Monday
AUCKLAND_SUMMER = timezone(timedelta(hours=13))  # T0 is already 19 January there
INTRO = "intro-docker"
KUBE = "kube-basics"
LOCKED = "locked-course"


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class FixedNames:
    """Display_Name store stand-in: every account is called ``name``."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def get(self, user_id: object) -> DisplayNameRecord:
        return DisplayNameRecord(name=self.name)

    async def set(self, user_id: object, name: str) -> None:
        self.name = name


def course_doc(slug: str, title: str, lessons: list[str], *, labs: frozenset[str] = frozenset()) -> dict[str, Any]:
    return {
        "slug": slug,
        "title": title,
        "program_name": "Docker",
        "seasons": [
            {
                "number": 1,
                "title": "Basics",
                "lessons": [
                    {"id": lid, "title": lid, "assets": {"sandbox_spec": f"sandbox/{lid}.json"} if lid in labs else {}}
                    for lid in lessons
                ],
                "quiz": {"title": "Quiz", "questions": [{"id": "q1"}]},
            }
        ],
        "capstone": {"title": "Capstone", "brief": "Build it"},
    }


@dataclass
class World:
    service: LearningService
    store: InMemoryLearningStore
    storage: LocalFileStorage
    envelope: Envelope
    clock: Clock
    subject: Subject
    default: DefaultBranding

    def write(self, slug: str, title: str, lessons: list[str], **kw: Any) -> None:
        self.storage.save(course_key(slug), json.dumps(course_doc(slug, title, lessons, **kw)).encode("utf-8"))

    def subject_for(self, *slugs: str) -> Subject:
        return Subject(
            user_id=str(uuid.uuid4()),
            role=LEARNER,
            email_verified=True,
            entitlements=frozenset(Entitlement(Scope.course(s)) for s in slugs),
        )


@pytest.fixture
def default(default_branding_tree: Any) -> DefaultBranding:
    return load_default_branding(default_branding_tree.default_file, default_branding_tree.asset_root)


def build_world(tmp_path, default: DefaultBranding, envelope: Envelope | None = None) -> World:
    storage = LocalFileStorage(tmp_path / "storage")
    catalogue = InMemoryCatalogueStore()
    for slug, title, lessons, labs in (
        (INTRO, "Intro to Docker", ["s01e01", "s01e02"], frozenset({"s01e02"})),
        (KUBE, "Kubernetes basics", ["s01e01"], frozenset()),
        (LOCKED, "Locked course", ["s01e01"], frozenset()),
    ):
        doc = course_doc(slug, title, lessons, labs=labs)
        storage.save(course_key(slug), json.dumps(doc).encode("utf-8"))
        catalogue.put_course(CourseRecord(slug, title, "published", "beginner", doc))
        catalogue.put_listing(CourseListing(slug, "catalogue", for_sale=True))
    if envelope is None:
        envelope = Envelope(KEK)
        envelope.create_data_key("profile")
    clock = Clock(T0)
    store = InMemoryLearningStore(clock=clock)
    service = LearningService(
        store,
        LearningCatalog(CatalogueService(catalogue), storage, icons={"default": "✧"}),
        envelope,
        branding=BrandingService(InMemoryBrandingStore(), default),
        display_names=FixedNames("Ada Lovelace"),
        clock=clock,
    )
    world = World(service, store, storage, envelope, clock, Subject(), default)
    world.subject = world.subject_for(INTRO, KUBE)
    return world


@pytest.fixture
def world(tmp_path, default: DefaultBranding) -> World:
    return build_world(tmp_path, default)


def lesson_events(world: World) -> list[dict[str, Any]]:
    return [e for e in world.store.learning_events if e["kind"] == "lesson_completed"]


# ----------------------------------------------------------------- completions


async def test_completion_is_recorded_once_and_dates_the_course_in_the_users_zone(world: World) -> None:
    svc, subject = world.service, world.subject
    first = await svc.complete_lesson(subject, INTRO, "s01e01", AUCKLAND_SUMMER)
    assert first == {"completed_at": T0.isoformat(), "created": True, "progress": 50, "completed_on": None}

    world.clock.now = T0 + timedelta(hours=1)
    again = await svc.complete_lesson(subject, INTRO, "s01e01", "UTC")
    assert again["created"] is False and again["completed_at"] == first["completed_at"] and again["progress"] == 50
    assert len(lesson_events(world)) == 1  # Req 15.4: no second Learning_Event

    last = await svc.complete_lesson(subject, INTRO, "s01e02", AUCKLAND_SUMMER)
    assert last["progress"] == 100
    assert last["completed_on"] == "2027-01-19"  # 12:30 UTC is 01:30 on 19 January at UTC+13
    assert [e["season"] for e in lesson_events(world)] == [1, 1]


@pytest.mark.parametrize(
    ("slug", "lesson_id"),
    [
        (INTRO, "s09e09"),  # not in the course
        (KUBE, "s01e02"),  # in another course only
        (LOCKED, "s01e01"),  # no Entitlement
        (INTRO, "../s01e01"),  # malformed id
        ("Not-A-Slug", "s01e01"),
        ("no-such-course", "s01e01"),
    ],
)
async def test_unavailable_lessons_record_nothing(world: World, slug: str, lesson_id: str) -> None:
    with pytest.raises(LessonUnavailable) as info:
        await world.service.complete_lesson(world.subject, slug, lesson_id)
    assert info.value.status == 404 and info.value.body()["error"] == "lesson_unavailable"
    assert world.store.lesson_completions == {} and world.store.learning_events == []


async def test_completion_uses_the_subjects_id_only(world: World) -> None:
    await world.service.complete_lesson(world.subject, INTRO, "s01e01")
    [(user_id, slug, lesson_id)] = world.store.lesson_completions
    assert (str(user_id), slug, lesson_id) == (world.subject.user_id, INTRO, "s01e01")


async def test_lab_and_quiz_events(world: World) -> None:
    svc, subject = world.service, world.subject
    assert await svc.record_event(subject, INTRO, "lab_passed", lesson_id="s01e02") == {"occurred_at": T0.isoformat()}
    assert await svc.record_event(subject, INTRO, "quiz_submitted", season=1)
    assert [(e["kind"], e["lesson_id"], e["season"]) for e in world.store.learning_events] == [
        ("lab_passed", "s01e02", 1),
        ("quiz_submitted", None, 1),
    ]
    for kwargs in ({"lesson_id": "s01e01"}, {"lesson_id": None}):  # s01e01 has no lab
        with pytest.raises(LessonUnavailable):
            await svc.record_event(subject, INTRO, "lab_passed", **kwargs)
    with pytest.raises(LessonUnavailable):
        await svc.record_event(subject, INTRO, "quiz_submitted", season=2)
    with pytest.raises(LessonUnavailable):
        await svc.record_event(subject, LOCKED, "quiz_submitted", season=1)
    with pytest.raises(LearningInvalid):
        await svc.record_event(subject, INTRO, "lesson_completed", lesson_id="s01e01")
    assert len(world.store.learning_events) == 2


# ----------------------------------------------------------------- stats and goals


async def test_stats_defaults_streak_and_week(world: World) -> None:
    svc, subject = world.service, world.subject
    stats = await svc.stats(subject, "")
    assert stats == {
        "streak": 0,
        "courses_total": 2,
        "courses_completed": 0,
        "week": {
            "days": 0,
            "goal": 7,
            "milestone_text": world.default.value("milestone_default"),
            "milestone_source": "default",
        },
    }

    world.clock.now = T0 - timedelta(days=1)  # Sunday
    await svc.complete_lesson(subject, KUBE, "s01e01")
    world.clock.now = T0  # Monday
    await svc.record_event(subject, INTRO, "lab_passed", lesson_id="s01e02")
    stats = await svc.stats(subject, "Not/AZone")  # unknown zone: UTC
    assert stats["streak"] == 2
    assert stats["week"]["days"] == 1  # the ISO week starts on Monday
    assert (stats["courses_total"], stats["courses_completed"]) == (2, 1)


async def test_goals_are_validated_and_the_milestone_text_is_encrypted(world: World) -> None:
    svc, subject = world.service, world.subject
    saved = await svc.set_goals(subject, weekly_goal=3, milestone_text="  Ship the capstone \u00a0")
    assert saved == {"weekly_goal": 3, "milestone_text": "Ship the capstone"}

    row = world.store.learner_goals[uuid.UUID(subject.user_id)]
    assert b"Ship the capstone" not in row.milestone_text_ct
    plain = world.envelope.decrypt_text("profile", row.milestone_text_ct, milestone_aad(subject.user_id))
    assert plain == "Ship the capstone"
    week = (await svc.stats(subject))["week"]
    assert (week["goal"], week["milestone_text"], week["milestone_source"]) == (3, "Ship the capstone", "user")

    cases = [
        ({"weekly_goal": 0, "milestone_text": "x" * 121}, {("weekly_goal", RULE_OUT_OF_RANGE), ("milestone_text", RULE_TOO_LONG)}),
        ({"weekly_goal": True}, {("weekly_goal", RULE_NOT_WHOLE_NUMBER)}),
        ({"weekly_goal": 2.0}, {("weekly_goal", RULE_NOT_WHOLE_NUMBER)}),
        ({"weekly_goal": None}, {("weekly_goal", RULE_NOT_WHOLE_NUMBER)}),
        ({"milestone_text": "   "}, {("milestone_text", RULE_TOO_SHORT)}),
        ({"milestone_text": "a\u0007b"}, {("milestone_text", RULE_CONTROL_CHARS)}),
        ({"weekly_goal": 5, "milestone_text": "a\u0085b"}, {("milestone_text", RULE_CONTROL_CHARS)}),
    ]
    for kwargs, expected in cases:
        with pytest.raises(LearningInvalid) as info:
            await svc.set_goals(subject, **kwargs)
        assert {(f["name"], f["rule"]) for f in info.value.body()["fields"]} == expected
        assert info.value.status == 422
    assert world.store.learner_goals[uuid.UUID(subject.user_id)] == row  # nothing changed

    # 120 code points after trimming and NFC is the limit (e + combining acute composes to one).
    assert (await svc.set_goals(subject, milestone_text=" " + "e\u0301" * 120 + " "))["milestone_text"] == "\u00e9" * 120


async def test_milestone_ciphertext_is_bound_to_its_owner(world: World) -> None:
    svc, subject = world.service, world.subject
    await svc.set_goals(subject, milestone_text="Mine")
    other = world.subject_for(INTRO)
    stolen = world.store.learner_goals[uuid.UUID(subject.user_id)]
    world.store.learner_goals[uuid.UUID(other.user_id)] = GoalsRecord(5, stolen.milestone_text_ct, T0)
    week = (await svc.stats(other))["week"]
    assert week["milestone_text"] == world.default.value("milestone_default")
    assert week["milestone_source"] == "unavailable" and week["goal"] == 5


async def test_unusable_profile_key_refuses_the_milestone_and_keeps_goals(tmp_path, default: DefaultBranding) -> None:
    world = build_world(tmp_path, default, envelope=Envelope(KEK))  # no profile data key
    svc, subject = world.service, world.subject
    with pytest.raises(ProfileDataUnavailable) as info:
        await svc.set_goals(subject, weekly_goal=4, milestone_text="Hello")
    assert info.value.status == 503 and info.value.body()["error"] == "profile_data_unavailable"
    assert world.store.learner_goals == {}
    assert await svc.set_goals(subject, weekly_goal=4) == {
        "weekly_goal": 4,
        "milestone_text": default.value("milestone_default"),
    }


# ----------------------------------------------------------------- lists


async def test_courses_are_ordered_by_latest_event_then_title(world: World) -> None:
    svc, subject = world.service, world.subject
    listed = (await svc.courses(subject))["courses"]
    assert [c["slug"] for c in listed] == [INTRO, KUBE]  # no events: title A to Z
    assert listed[0] == {
        "slug": INTRO,
        "title": "Intro to Docker",
        "level": "beginner",
        "hours": None,
        "seasons": 2,
        "icon": "✧",
        "progress": 0,
        "last_event_at": None,
        "saved": False,
        "completed_on": None,
    }
    world.clock.now = T0 + timedelta(minutes=5)
    await svc.complete_lesson(subject, KUBE, "s01e01")
    listed = (await svc.courses(subject))["courses"]
    assert [(c["slug"], c["progress"]) for c in listed] == [(KUBE, 100), (INTRO, 0)]
    assert listed[0]["last_event_at"] == (T0 + timedelta(minutes=5)).isoformat()
    assert listed[0]["completed_on"] == "2027-01-18"


async def test_course_detail(world: World) -> None:
    svc, subject = world.service, world.subject
    await svc.complete_lesson(subject, INTRO, "s01e02")
    assert await svc.course(subject, INTRO) == {
        "progress": 50,
        "completed_lesson_ids": ["s01e02"],
        "saved": False,
        "completed_on": None,
    }
    with pytest.raises(CourseNotFound):
        await svc.course(subject, LOCKED)


async def test_saved_list(world: World) -> None:
    svc, subject = world.service, world.subject
    assert await svc.save(subject, INTRO) == {"saved": True}
    assert await svc.save(subject, INTRO) == {"saved": True}  # idempotent
    assert [c["saved"] for c in (await svc.courses(subject))["courses"]] == [True, False]
    for slug in (LOCKED, "no-such-course", "Bad Slug"):  # not visible at save time
        with pytest.raises(CourseNotFound):
            await svc.save(subject, slug)
    assert await svc.unsave(subject, INTRO) == {"saved": False}
    assert await svc.unsave(subject, INTRO) == {"saved": False}
    assert world.store.saved_courses == {}


async def test_certificates_dates_order_and_hidden_courses(world: World) -> None:
    svc, subject = world.service, world.subject
    await svc.complete_lesson(subject, INTRO, "s01e01", "UTC")  # 18 January
    assert (await svc.certificates(subject))["certificates"] == []

    # Decision q: removing the missing lesson brings the course to 100 % without a stored date.
    world.write(INTRO, "Intro to Docker", ["s01e01"])
    world.clock.now = T0 + timedelta(days=2)
    body = await svc.certificates(subject, "UTC")
    assert body["certificates"] == [{"course_slug": INTRO, "title": "Intro to Docker", "completed_on": "2027-01-18"}]
    assert body["display_name"] == "Ada Lovelace"
    assert body["branding"] == {
        "product_name": world.default.value("product_name"),
        "wordmark_dot": world.default.value("wordmark_dot"),
        "tagline": world.default.value("tagline"),
    }

    await svc.complete_lesson(subject, KUBE, "s01e01", "UTC")  # 20 January
    dates = [(c["course_slug"], c["completed_on"]) for c in (await svc.certificates(subject))["certificates"]]
    assert dates == [(KUBE, "2027-01-20"), (INTRO, "2027-01-18")]

    # Req 17.6: a new lesson hides the Certificate; back at 100 % the recorded date returns.
    world.write(INTRO, "Intro to Docker", ["s01e01", "s01e03"])
    assert [c["course_slug"] for c in (await svc.certificates(subject))["certificates"]] == [KUBE]
    world.clock.now = T0 + timedelta(days=9)
    await svc.complete_lesson(subject, INTRO, "s01e03", "UTC")
    dates = dict((c["course_slug"], c["completed_on"]) for c in (await svc.certificates(subject))["certificates"])
    assert dates[INTRO] == "2027-01-18"


async def test_store_failures_become_learning_unavailable(tmp_path, default: DefaultBranding) -> None:
    world = build_world(tmp_path, default)

    class BrokenStore(InMemoryLearningStore):
        async def completions(self, user_id: object) -> dict:
            raise ConnectionError("database down")

    world.service.store = BrokenStore(clock=world.clock)
    with pytest.raises(LearningUnavailable) as info:
        await world.service.stats(world.subject)
    assert info.value.status == 503 and info.value.body() == {
        "error": "learning_unavailable",
        "message": LearningUnavailable.message,
    }
