"""Task 5.4: ``ddi_ai.learning.catalog`` (design Part E).

Covers the course-facts parser (lesson order, invalid ids, labs and quizzes), the icon table,
the ETag cache of ``spec/course.json`` (with and without a backend ``etag``) and the My learning
list (Entitlements, own custom courses and the Admin/Author role bypass).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest

from ddi_ai.access.model import ADMIN, AUTHOR, LEARNER, Entitlement, Scope, Subject
from ddi_ai.billing.catalogue import CatalogueService, CourseListing, CourseRecord, InMemoryCatalogueStore
from ddi_ai.learning.catalog import (
    DEFAULT_ICON_KEY,
    DEFAULT_ICON_SET_FILE,
    LearningCatalog,
    course_icon,
    course_key,
    load_course_icons,
    meta_key,
    parse_course_facts,
    parse_hours,
)
from ddi_ai.storage.files import LocalFileStorage


def course_doc(slug: str, title: str, seasons: list[list[str]], *, program: str = "Docker", labs=(), quiz=True) -> dict:
    return {
        "slug": slug,
        "title": title,
        "program_name": program,
        "level": "beginner",
        "seasons": [
            {
                "number": n,
                "title": f"Season {n}",
                "lessons": [
                    {"id": lid, "title": lid, "assets": {"sandbox_spec": f"sandbox/{lid}.json"} if lid in labs else {}}
                    for lid in ids
                ],
                "quiz": {"title": "Quiz", "questions": [{"id": "q1"}] if quiz else []},
            }
            for n, ids in enumerate(seasons, start=1)
        ],
        "capstone": {"title": "Capstone", "brief": "Build it"},
    }


def write_course(storage: LocalFileStorage, doc: dict[str, Any]) -> None:
    storage.save(course_key(doc["slug"]), json.dumps(doc).encode("utf-8"))


class NoEtagStorage:
    """A backend without ``etag``: the catalog falls back to hashing the bytes."""

    def __init__(self, inner: LocalFileStorage) -> None:
        self.inner = inner
        self.reads = 0

    def read_bytes(self, key: str) -> bytes:
        self.reads += 1
        return self.inner.read_bytes(key)

    def list(self, prefix: str = "") -> list[str]:
        return self.inner.list(prefix)

    def exists(self, key: str) -> bool:
        return self.inner.exists(key)


def test_parse_course_facts_orders_lessons_and_skips_bad_ids() -> None:
    doc = course_doc("intro", "Intro", [["s01e01", "s01e02", "bad", "s01e01"], ["s02e01"]], labs={"s01e02"})
    facts = parse_course_facts("intro", doc)
    assert facts is not None
    assert facts.lesson_ids == ("s01e01", "s01e02", "s02e01")
    assert facts.total_seasons == 3  # two seasons and the capstone
    assert facts.season_of("s02e01") == 2
    assert facts.has_lab("s01e02") and not facts.has_lab("s01e01")
    assert facts.has_quiz(1) and not facts.has_quiz(7)


def test_parse_course_facts_refuses_non_courses() -> None:
    assert parse_course_facts("intro", ["not", "a", "course"]) is None
    assert parse_course_facts("Not A Slug", course_doc("x", "X", [["s01e01"]])) is None
    assert parse_course_facts("intro", {"seasons": []}) is None  # no title
    assert parse_course_facts("intro", {"seasons": []}, fallback_title="Row title").title == "Row title"
    empty = parse_course_facts("intro", course_doc("intro", "Intro", [[]], quiz=False))
    assert empty is not None and empty.lesson_ids == () and not empty.has_quiz(1)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(5, 5), (2.5, 2.5), (500, 500), (0, None), (501, None), (True, None), ("5", None), (float("nan"), None)],
)
def test_parse_hours(value: object, expected: object) -> None:
    assert parse_hours({"hours": value}) == expected


def test_icons_come_from_the_allowed_icon_set() -> None:
    icons = load_course_icons()
    doc = json.loads(DEFAULT_ICON_SET_FILE.read_text("utf-8"))
    assert set(icons.values()) <= set(doc["glyphs"])
    assert course_icon(icons, "Docker for developers") == icons["technology"]
    assert course_icon(icons, "zzqx vvbn") == icons[DEFAULT_ICON_KEY]


def test_lesson_set_is_cached_by_etag_and_follows_file_changes(tmp_path) -> None:
    storage = LocalFileStorage(tmp_path)
    catalog = LearningCatalog(None, storage, icons={"default": "✧"})
    write_course(storage, course_doc("intro", "Intro", [["s01e01", "s01e02"]]))
    first = catalog.facts("intro")
    assert first is not None and first.lesson_ids == ("s01e01", "s01e02")
    assert catalog.facts("intro") is first  # unchanged file: the parsed facts are reused

    write_course(storage, course_doc("intro", "Intro", [["s01e01", "s01e02", "s01e03"]]))
    assert catalog.facts("intro").lesson_ids == ("s01e01", "s01e02", "s01e03")
    storage.delete(course_key("intro"))
    assert catalog.facts("intro") is None


def test_cache_without_backend_etag_uses_the_content_hash(tmp_path) -> None:
    inner = LocalFileStorage(tmp_path)
    storage = NoEtagStorage(inner)
    catalog = LearningCatalog(None, storage, icons={"default": "✧"})  # type: ignore[arg-type]
    write_course(inner, course_doc("intro", "Intro", [["s01e01"]]))
    first = catalog.facts("intro")
    assert catalog.facts("intro") is first
    write_course(inner, course_doc("intro", "Intro", [["s01e01", "s01e02"]]))
    assert catalog.facts("intro").lesson_ids == ("s01e01", "s01e02")


def test_hours_from_course_meta(tmp_path) -> None:
    storage = LocalFileStorage(tmp_path)
    write_course(storage, course_doc("intro", "Intro", [["s01e01"]]))
    lookups: list[str] = []

    def run_hours(slug: str) -> object:
        lookups.append(slug)
        return 12

    catalog = LearningCatalog(None, storage, icons={"default": "✧"}, run_hours=run_hours)
    assert catalog.hours("intro") == 12 and lookups == ["intro"]
    storage.save(meta_key("intro"), json.dumps({"hours": 4}).encode())
    assert catalog.hours("intro") == 4


def _subject(role: str, *slugs: str) -> Subject:
    return Subject(
        user_id=str(uuid.uuid4()),
        role=role,  # type: ignore[arg-type]
        email_verified=True,
        entitlements=frozenset(Entitlement(Scope.course(s)) for s in slugs),
    )


@pytest.fixture
def world(tmp_path):
    storage = LocalFileStorage(tmp_path)
    paid = course_doc("paid-course", "Paid course", [["s01e01", "s01e02"]])
    write_course(storage, paid)
    write_course(storage, course_doc("studio-only", "Studio only", [["s01e01"]]))
    owner = str(uuid.uuid4())
    store = InMemoryCatalogueStore(
        courses=[
            CourseRecord("paid-course", "Paid course", "published", "beginner", paid),
            CourseRecord(
                "own-course", "Own course", "draft", "advanced", course_doc("own-course", "Own", [["s01e01"]])
            ),
        ],
        listings=[
            CourseListing("paid-course", "catalogue", for_sale=True),
            CourseListing.custom("own-course", owner),
        ],
    )
    catalog = LearningCatalog(CatalogueService(store), storage)
    return catalog, owner


async def test_my_learning_lists_entitled_and_own_courses(world) -> None:
    catalog, owner = world
    learner = _subject(LEARNER, "paid-course")
    assert sorted(c.slug for c in await catalog.my_learning(learner)) == ["paid-course"]
    assert await catalog.my_learning(_subject(LEARNER)) == []

    own = Subject(user_id=owner, role=LEARNER, email_verified=True)
    [course] = await catalog.my_learning(own)
    # No spec file: the course row's course_json gives the lesson set; the row's level is kept.
    assert (course.slug, course.lesson_ids, course.level) == ("own-course", ("s01e01",), "advanced")
    card = course.card()
    assert set(card) == {"slug", "title", "level", "hours", "seasons", "icon"}
    assert card["seasons"] == 2 and card["icon"]


@pytest.mark.parametrize("role", [ADMIN, AUTHOR])
async def test_role_bypass_adds_every_stored_course(world, role: str) -> None:
    catalog, _owner = world
    slugs = sorted(c.slug for c in await catalog.my_learning(_subject(role)))
    assert slugs == ["paid-course", "studio-only"]


async def test_course_and_visible(world) -> None:
    catalog, _owner = world
    learner = _subject(LEARNER, "paid-course")
    assert (await catalog.course(learner, "paid-course")).lesson_ids == ("s01e01", "s01e02")
    assert await catalog.course(learner, "studio-only") is None
    assert await catalog.course(learner, "../etc") is None
    assert await catalog.visible(learner, "paid-course")
    assert not await catalog.visible(_subject(LEARNER), "studio-only")
