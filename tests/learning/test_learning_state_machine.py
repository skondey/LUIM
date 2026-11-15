"""Task 5.5: stateful property tests for learning records (design Part E).

- Property 19: Saved_List set semantics.
- Property 20: Lesson completion and Course_Progress.
- Property 22: Completion dates and Certificates.
- Property 23: My learning partition and order.

Each property has its own Hypothesis ``RuleBasedStateMachine``. All four drive the real
:class:`LearningService` over :class:`InMemoryLearningStore`, a :class:`LearningCatalog` over
:class:`LocalFileStorage` (a fresh directory per example) and the in-memory Catalogue, and a
:class:`BrandingService` over the test Default_Branding tree. One injected clock feeds the
service, the learning store and the Catalogue, and a rule moves it forward. Each machine owns an
event loop and runs every service call to completion on it, so steps run one after another.

The world has two learners. Four Catalogue courses are reachable through Entitlements that a
rule grants and withdraws, and one custom course is owned by the first learner only. Titles
differ in case only (``apple cloud`` and ``Apple Cloud``) or sort differently with and without
case (``Zebra ops`` and ``apple cloud``). A rule replaces a course's lesson set by rewriting
``courses/<slug>/spec/course.json``; every lesson has a lab and every season a quiz.

The shared base class keeps a small pure model: current lesson sets, Entitlements, Lesson
Completions with their times, Learning_Events, completion dates and Saved_Lists. Every operation
predicts its outcome from the model, checks the service's answer, checks that a refused
operation changed nothing, and then updates the model. The ``store_matches_model`` invariant
compares every store table with the model after every step.

Course files. The catalog caches a parsed course file by the storage ETag (modification time
and size). Two rewrites inside the file system's timestamp resolution could keep the same
modification time, so every write is padded to a size no earlier write had: each write gets a
new ETag whatever the clock resolution.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from collections.abc import Callable, Coroutine, Iterable, Sequence
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule, run_state_machine_as_test

from ddi_ai.access.model import LEARNER, Entitlement, Scope, Subject
from ddi_ai.accounts.display_name import DisplayNameRecord
from ddi_ai.billing.catalogue import CatalogueService, CourseListing, CourseRecord, InMemoryCatalogueStore
from ddi_ai.branding.defaults import DefaultBranding, load_default_branding
from ddi_ai.branding.service import BrandingService
from ddi_ai.branding.store import InMemoryBrandingStore
from ddi_ai.learning.catalog import LearningCatalog, course_key
from ddi_ai.learning.service import CourseNotFound, LearningService, LessonUnavailable
from ddi_ai.learning.store import EVENT_LAB_PASSED, EVENT_LESSON_COMPLETED, InMemoryLearningStore
from ddi_ai.storage.files import LocalFileStorage

T0 = datetime(2027, 1, 18, 11, 30, tzinfo=UTC)  # a Monday
ME = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
USERS: tuple[str, ...] = (ME, OTHER)
DISPLAY_NAME = "Ada Lovelace"
ICONS = {"default": "✧"}

CATALOGUE: dict[str, str] = {
    "alpha-ops": "Zebra ops",
    "beta-cloud": "apple cloud",
    "gamma-data": "Apple Cloud",  # equal to beta-cloud ignoring case
    "delta-web": "mango web",
}
OWN = "own-notes"  # ME's custom course; OTHER never sees it
TITLES: dict[str, str] = {**CATALOGUE, OWN: "Notes on Kafka"}
MISSING = "no-such-course"
SLUGS: tuple[str, ...] = (*TITLES, MISSING)
LESSON_POOL: tuple[str, ...] = ("s01e01", "s01e02", "s01e03", "s02e01", "s02e02")
MALFORMED: tuple[str, ...] = ("S01E01", "s1e01", "../s01e01")
INITIAL_LESSONS: dict[str, tuple[str, ...]] = {
    "alpha-ops": ("s01e01", "s01e02"),
    "beta-cloud": ("s01e01",),
    "gamma-data": ("s01e01", "s01e02", "s02e01"),
    "delta-web": (),  # a course with no lessons: Course_Progress 0
    OWN: ("s01e01", "s02e01"),
}
PAD_BASE = 4096  # every course file is PAD_BASE + revision bytes (see the module docstring)

# Zone argument as the browser reports it -> the zone the platform must use (unknown or empty: UTC).
ZONES: dict[str, tzinfo] = {
    "UTC": UTC,
    "Pacific/Auckland": ZoneInfo("Pacific/Auckland"),
    "America/Los_Angeles": ZoneInfo("America/Los_Angeles"),
    "Not/AZone": UTC,
    "": UTC,
}

SLOW = [HealthCheck.too_slow, HealthCheck.data_too_large, HealthCheck.filter_too_much]
SETTINGS = settings(max_examples=100, stateful_step_count=20, deadline=None, suppress_health_check=SLOW)

users = st.sampled_from(USERS)
slugs = st.sampled_from(SLUGS)
course_slugs = st.sampled_from(tuple(TITLES))
lesson_args = st.sampled_from(LESSON_POOL + MALFORMED)
lesson_sets = st.lists(st.sampled_from(LESSON_POOL), unique=True, max_size=len(LESSON_POOL)).map(
    lambda ids: tuple(sorted(ids))
)
access_sets = st.frozensets(st.sampled_from(tuple(CATALOGUE)))
zones = st.sampled_from(tuple(ZONES))

Key = tuple[Any, ...]


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class FixedNames:
    """Display_Name store stand-in: every account is called :data:`DISPLAY_NAME`."""

    async def get(self, user_id: object) -> DisplayNameRecord:
        return DisplayNameRecord(name=DISPLAY_NAME)


def course_file(slug: str, lessons: Sequence[str], revision: int) -> bytes:
    """``course.json`` with ``lessons`` grouped into seasons by id, exactly PAD_BASE + revision bytes."""
    by_season: dict[int, list[str]] = {}
    for lid in lessons:
        by_season.setdefault(int(lid[1:3]), []).append(lid)
    doc: dict[str, Any] = {
        "slug": slug,
        "title": TITLES[slug],
        "program_name": "Learning",
        "level": "beginner",
        "seasons": [
            {
                "number": number,
                "title": f"Season {number}",
                "lessons": [
                    {"id": lid, "title": lid, "assets": {"sandbox_spec": f"sandbox/{lid}.json"}} for lid in ids
                ],
                "quiz": {"title": "Quiz", "questions": [{"id": "q1"}]},
            }
            for number, ids in sorted(by_season.items())
        ],
        "capstone": {"title": "Capstone", "brief": "Build it"},
        "pad": "",
    }
    target = PAD_BASE + revision
    unpadded = len(json.dumps(doc))
    assert unpadded < target
    doc["pad"] = "." * (target - unpadded)
    data = json.dumps(doc).encode("ascii")
    assert len(data) == target
    return data


def assert_ordered(keys: Sequence[Key]) -> None:
    assert all(a <= b for a, b in zip(keys, keys[1:], strict=False)), keys


def assert_top(chosen: Sequence[str], candidates: Iterable[str], k: int, key: Callable[[str], Key]) -> None:
    """``chosen`` is a valid first ``k`` of ``candidates`` in ``key`` order (ties in any order)."""
    pool = set(candidates)
    assert set(chosen) <= pool and len(chosen) == min(k, len(pool))
    rest = pool - set(chosen)
    if chosen and rest:
        assert max(key(s) for s in chosen) <= min(key(s) for s in rest)


# --------------------------------------------------------------------------- #
# Model and base machine
# --------------------------------------------------------------------------- #


class LearningMachine(RuleBasedStateMachine):
    """Model, operations and the store invariant shared by the four machines (no rules here)."""

    def __init__(self, default: DefaultBranding, root: Path) -> None:
        super().__init__()
        self.loop = asyncio.new_event_loop()
        self.clock = Clock(T0)
        self.dir = Path(tempfile.mkdtemp(prefix="learning-sm-", dir=root))
        self.storage = LocalFileStorage(self.dir)
        self.revision = 0
        # Model.
        self.lessons: dict[str, tuple[str, ...]] = dict(INITIAL_LESSONS)
        self.lesson_rev: dict[str, int] = dict.fromkeys(TITLES, 0)
        self.access: dict[str, frozenset[str]] = {u: frozenset(CATALOGUE) for u in USERS}
        self.done: dict[tuple[str, str, str], datetime] = {}
        self.events: list[tuple[str, str, str, str | None, datetime]] = []
        self.dates: dict[tuple[str, str], date] = {}
        self.saved: set[tuple[str, str]] = set()
        self.seen: dict[tuple[str, str], tuple[int, int]] = {}  # (lesson set revision, progress)

        catalogue = InMemoryCatalogueStore()
        for slug, title in TITLES.items():
            doc = json.loads(self.write_course(slug))
            if slug == OWN:
                catalogue.put_course(CourseRecord(slug, title, "draft", "beginner", doc))
                catalogue.put_listing(CourseListing.custom(slug, ME))
            else:
                catalogue.put_course(CourseRecord(slug, title, "published", "beginner", doc))
                catalogue.put_listing(CourseListing(slug, "catalogue", for_sale=True))
        self.store = InMemoryLearningStore(clock=self.clock)
        self.service = LearningService(
            self.store,
            LearningCatalog(CatalogueService(catalogue, clock=self.clock), self.storage, icons=ICONS),
            None,
            branding=BrandingService(InMemoryBrandingStore(), default),
            display_names=FixedNames(),  # type: ignore[arg-type]
            clock=self.clock,
        )

    def teardown(self) -> None:
        try:
            self.loop.run_until_complete(self.loop.shutdown_default_executor())
        finally:
            self.loop.close()
            shutil.rmtree(self.dir, ignore_errors=True)

    def run(self, coro: Coroutine[Any, Any, Any]) -> Any:
        return self.loop.run_until_complete(coro)

    # ------------------------------------------------------------ model reads

    def write_course(self, slug: str) -> bytes:
        self.revision += 1
        data = course_file(slug, self.lessons[slug], self.revision)
        self.storage.save(course_key(slug), data)
        return data

    def accessible(self, user: str) -> frozenset[str]:
        """The My learning list: entitled Catalogue courses and the user's own custom course."""
        return self.access[user] | ({OWN} if user == ME else frozenset())

    def subject(self, user: str) -> Subject:
        return Subject(
            user_id=user,
            role=LEARNER,
            email_verified=True,
            entitlements=frozenset(Entitlement(Scope.course(s)) for s in self.access[user]),
        )

    def progress(self, user: str, slug: str) -> int:
        """floor(100 x completed current lessons / current lessons), 0 for no lessons."""
        lessons = self.lessons[slug]
        if not lessons:
            return 0
        done = sum(1 for lid in lessons if (user, slug, lid) in self.done)
        return (100 * done) // len(lessons)

    def latest_event(self, user: str, slug: str) -> datetime | None:
        times = [at for (u, s, _kind, _lid, at) in self.events if u == user and s == slug]
        return max(times) if times else None

    def order_key(self, user: str, slug: str) -> Key:
        """Req 9.5, 12.11: latest Learning_Event newest first, then courses without one by title ignoring case."""
        latest = self.latest_event(user, slug)
        title = TITLES[slug].casefold()
        return (0, -latest.timestamp(), title) if latest is not None else (1, 0.0, title)

    def available_lessons(self) -> list[tuple[str, str, str]]:
        return [(u, s, lid) for u in USERS for s in sorted(self.accessible(u)) for lid in self.lessons[s]]

    def set_date(self, user: str, slug: str, day: date) -> None:
        """A completion date is recorded once and never replaced (Req 17.3)."""
        assert (user, slug) not in self.dates
        self.dates[(user, slug)] = day

    def observe(self, user: str, slug: str, progress: int) -> None:
        """Req 15.6: Course_Progress never goes down while the lesson set is unchanged."""
        rev = self.lesson_rev[slug]
        previous = self.seen.get((user, slug))
        if previous is not None and previous[0] == rev:
            assert progress >= previous[1], (user, slug, previous, progress)
        self.seen[(user, slug)] = (rev, progress)

    def snapshot(self) -> tuple[Any, ...]:
        """Every stored learning record: what a refused operation must leave unchanged."""
        s = self.store
        return (
            dict(s.lesson_completions),
            [dict(e) for e in s.learning_events],
            dict(s.course_completions_rows),
            dict(s.saved_courses),
        )

    def view(self, user: str) -> list[dict[str, Any]]:
        return self.run(self.service.courses(self.subject(user)))["courses"]

    # ------------------------------------------------------------ operations

    def op_complete(self, user: str, slug: str, lesson: str, tz: str) -> None:
        available = slug in self.accessible(user) and lesson in self.lessons.get(slug, ())
        before = self.snapshot()
        call = self.service.complete_lesson(self.subject(user), slug, lesson, tz)
        if not available:
            with pytest.raises(LessonUnavailable) as info:
                self.run(call)
            assert info.value.status == 404 and info.value.body()["error"] == "lesson_unavailable"
            assert self.snapshot() == before  # no Lesson_Completion, no Learning_Event, no date
            return
        result = self.run(call)
        key = (user, slug, lesson)
        if key in self.done:  # Req 15.4: a repeat records nothing and keeps the original time
            assert result["created"] is False
            assert result["completed_at"] == self.done[key].isoformat()
            assert self.snapshot() == before
        else:
            now = self.clock.now
            assert result["created"] is True and result["completed_at"] == now.isoformat()
            self.done[key] = now
            self.events.append((user, slug, EVENT_LESSON_COMPLETED, lesson, now))  # exactly one event
            if self.progress(user, slug) == 100 and (user, slug) not in self.dates:
                self.set_date(user, slug, now.astimezone(ZONES[tz]).date())
        assert result["progress"] == self.progress(user, slug)
        stored = self.dates.get((user, slug))
        assert result["completed_on"] == (stored.isoformat() if stored is not None else None)
        self.observe(user, slug, result["progress"])

    def op_lab(self, user: str, slug: str, lesson: str) -> None:
        available = slug in self.accessible(user) and lesson in self.lessons.get(slug, ())
        before = self.snapshot()
        call = self.service.record_event(self.subject(user), slug, EVENT_LAB_PASSED, lesson_id=lesson)
        if not available:
            with pytest.raises(LessonUnavailable):
                self.run(call)
            assert self.snapshot() == before
            return
        assert self.run(call) == {"occurred_at": self.clock.now.isoformat()}
        self.events.append((user, slug, EVENT_LAB_PASSED, lesson, self.clock.now))

    def op_save(self, user: str, slug: str) -> None:
        before = self.snapshot()
        call = self.service.save(self.subject(user), slug)
        if slug in self.accessible(user):  # nothing is listed without a Plan: visible == My learning
            assert self.run(call) == {"saved": True}
            self.saved.add((user, slug))
        else:
            with pytest.raises(CourseNotFound) as info:
                self.run(call)
            assert info.value.status == 404
            assert self.snapshot() == before

    def op_unsave(self, user: str, slug: str) -> None:
        assert self.run(self.service.unsave(self.subject(user), slug)) == {"saved": False}
        self.saved.discard((user, slug))

    def op_change_lessons(self, slug: str, lessons: tuple[str, ...]) -> None:
        self.lessons[slug] = lessons
        self.lesson_rev[slug] += 1
        self.write_course(slug)

    def saved_now(self, user: str) -> frozenset[str]:
        return self.run(self.store.saved(user))

    # ------------------------------------------------------------ store invariant

    @invariant()
    def store_matches_model(self) -> None:
        s = self.store
        assert {(str(u), c, lid): at for (u, c, lid), at in s.lesson_completions.items()} == self.done
        assert [
            (str(e["user_id"]), e["course_slug"], e["kind"], e["lesson_id"], e["occurred_at"]) for e in s.learning_events
        ] == self.events
        assert {(str(u), c): row[0] for (u, c), row in s.course_completions_rows.items()} == self.dates
        assert {(str(u), c) for (u, c) in s.saved_courses} == self.saved


# --------------------------------------------------------------------------- #
# Property 19: Saved_List set semantics
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 19: Saved_List set semantics
class SavedListMachine(LearningMachine):
    """**Validates: Requirements 12.8**

    Saves and removals by two learners, while Entitlements come and go. Adding twice equals
    adding once, removing an unsaved course changes nothing, and adding then removing a course
    that was not saved restores the list. Losing access never removes a saved course.
    """

    @rule(user=users, slug=slugs)
    def save(self, user: str, slug: str) -> None:
        self.op_save(user, slug)

    @rule(user=users, slug=slugs)
    def unsave(self, user: str, slug: str) -> None:
        self.op_unsave(user, slug)

    @rule(data=st.data())
    def save_twice_equals_once(self, data: st.DataObject) -> None:
        pairs = [(u, s) for u in USERS for s in sorted(self.accessible(u))]  # ME always has OWN
        user, slug = data.draw(st.sampled_from(pairs), label="visible course")
        before = self.saved_now(user)
        self.op_save(user, slug)
        once = self.saved_now(user)
        self.op_save(user, slug)
        twice = self.saved_now(user)
        assert twice == once == before | {slug}

    @rule(data=st.data())
    def unsave_unsaved_changes_nothing(self, data: st.DataObject) -> None:
        pairs = [(u, s) for u in USERS for s in SLUGS if (u, s) not in self.saved]  # MISSING is never saved
        user, slug = data.draw(st.sampled_from(pairs), label="unsaved course")
        before = {u: self.saved_now(u) for u in USERS}
        self.op_unsave(user, slug)
        assert {u: self.saved_now(u) for u in USERS} == before

    def _visible_unsaved(self) -> list[tuple[str, str]]:
        return [(u, s) for u in USERS for s in sorted(self.accessible(u)) if (u, s) not in self.saved]

    @precondition(lambda self: self._visible_unsaved())
    @rule(data=st.data())
    def save_then_unsave_restores(self, data: st.DataObject) -> None:
        user, slug = data.draw(st.sampled_from(self._visible_unsaved()), label="visible unsaved course")
        before = {u: self.saved_now(u) for u in USERS}
        self.op_save(user, slug)
        self.op_unsave(user, slug)
        assert {u: self.saved_now(u) for u in USERS} == before

    @rule(user=users, entitled=access_sets)
    def set_access(self, user: str, entitled: frozenset[str]) -> None:
        self.access[user] = entitled  # the Saved_List keeps courses the user can no longer view


# --------------------------------------------------------------------------- #
# Property 20: Lesson completion and Course_Progress
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 20: Lesson completion and Course_Progress
class CompletionMachine(LearningMachine):
    """**Validates: Requirements 15.4, 15.5, 15.6, 15.7, 15.8**

    Completion requests (available lessons, repeats, lessons of other courses or not in the
    current set, malformed ids, missing courses, courses without an Entitlement) mixed with
    lesson-set changes and Entitlement changes.
    """

    @rule(user=users, slug=slugs, lesson=lesson_args, tz=zones)
    def complete_any(self, user: str, slug: str, lesson: str, tz: str) -> None:
        self.op_complete(user, slug, lesson, tz)

    @precondition(lambda self: self.available_lessons())
    @rule(data=st.data(), tz=zones)
    def complete_available(self, data: st.DataObject, tz: str) -> None:
        user, slug, lesson = data.draw(st.sampled_from(self.available_lessons()), label="available lesson")
        self.op_complete(user, slug, lesson, tz)

    def _repeatable(self) -> list[tuple[str, str, str]]:
        return sorted(k for k in self.done if k[1] in self.accessible(k[0]) and k[2] in self.lessons[k[1]])

    @precondition(lambda self: self._repeatable())
    @rule(data=st.data(), tz=zones)
    def repeat_completion(self, data: st.DataObject, tz: str) -> None:
        user, slug, lesson = data.draw(st.sampled_from(self._repeatable()), label="completed lesson")
        self.op_complete(user, slug, lesson, tz)

    @rule(slug=course_slugs, lessons=lesson_sets)
    def change_lessons(self, slug: str, lessons: tuple[str, ...]) -> None:
        self.op_change_lessons(slug, lessons)  # stored completions stay (checked by the store invariant)

    @rule(user=users, entitled=access_sets)
    def set_access(self, user: str, entitled: frozenset[str]) -> None:
        self.access[user] = entitled

    @rule(seconds=st.integers(min_value=1, max_value=6 * 3600))
    def advance_clock(self, seconds: int) -> None:
        self.clock.now += timedelta(seconds=seconds)

    @rule(user=users, slug=slugs)
    def read_course(self, user: str, slug: str) -> None:
        call = self.service.course(self.subject(user), slug)
        if slug not in self.accessible(user):
            with pytest.raises(CourseNotFound):
                self.run(call)
            return
        body = self.run(call)
        assert body["progress"] == self.progress(user, slug)
        assert body["completed_lesson_ids"] == [lid for lid in self.lessons[slug] if (user, slug, lid) in self.done]
        self.observe(user, slug, body["progress"])

    @invariant()
    def progress_matches_current_lessons(self) -> None:
        for user in USERS:
            for item in self.view(user):
                slug, progress = item["slug"], item["progress"]
                lessons = self.lessons[slug]
                assert progress == self.progress(user, slug)
                assert 0 <= progress <= 100
                if not lessons:
                    assert progress == 0
                all_done = bool(lessons) and all((user, slug, lid) in self.done for lid in lessons)
                assert (progress == 100) == all_done
                self.observe(user, slug, progress)


# --------------------------------------------------------------------------- #
# Property 22: Completion dates and Certificates
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 22: Completion dates and Certificates
class CertificatesMachine(LearningMachine):
    """**Validates: Requirements 17.1, 17.3, 17.6**

    Completions in several zones across day boundaries, lesson sets that grow (hiding a
    Certificate) and shrink (decision q), Entitlement changes and Certificates requests by both
    learners. The store invariant shows a stored date never changes after it is set.
    """

    @rule(user=users, slug=slugs, lesson=lesson_args, tz=zones)
    def complete_any(self, user: str, slug: str, lesson: str, tz: str) -> None:
        self.op_complete(user, slug, lesson, tz)

    @precondition(lambda self: self.available_lessons())
    @rule(data=st.data(), tz=zones)
    def complete_available(self, data: st.DataObject, tz: str) -> None:
        user, slug, lesson = data.draw(st.sampled_from(self.available_lessons()), label="available lesson")
        self.op_complete(user, slug, lesson, tz)

    @rule(slug=course_slugs, lessons=lesson_sets)
    def change_lessons(self, slug: str, lessons: tuple[str, ...]) -> None:
        self.op_change_lessons(slug, lessons)

    @rule(user=users, entitled=access_sets)
    def set_access(self, user: str, entitled: frozenset[str]) -> None:
        self.access[user] = entitled

    @rule(seconds=st.integers(min_value=1, max_value=2 * 86_400))
    def advance_clock(self, seconds: int) -> None:
        self.clock.now += timedelta(seconds=seconds)

    @rule(user=users, tz=zones)
    def certificates(self, user: str, tz: str) -> None:
        expected: dict[str, date] = {}
        for slug in self.accessible(user):
            if self.progress(user, slug) != 100:
                continue  # Req 17.6: hidden while a lesson is missing
            if (user, slug) not in self.dates:  # decision q: 100 % reached by removing lessons
                latest = max(self.done[(user, slug, lid)] for lid in self.lessons[slug])
                self.set_date(user, slug, latest.astimezone(ZONES[tz]).date())
            expected[slug] = self.dates[(user, slug)]
        body = self.run(self.service.certificates(self.subject(user), tz))
        got = body["certificates"]
        assert len(got) == len(expected)
        assert {c["course_slug"]: c["completed_on"] for c in got} == {s: d.isoformat() for s, d in expected.items()}
        assert all(c["title"] == TITLES[c["course_slug"]] for c in got)
        assert_ordered([(-expected[c["course_slug"]].toordinal(), TITLES[c["course_slug"]].casefold()) for c in got])
        assert body["display_name"] == DISPLAY_NAME

    @invariant()
    def completion_dates_shown_only_at_100(self) -> None:
        for user in USERS:
            for item in self.view(user):
                slug = item["slug"]
                stored = self.dates.get((user, slug))
                if self.progress(user, slug) == 100 and stored is not None:
                    assert item["completed_on"] == stored.isoformat()
                else:
                    assert item["completed_on"] is None


# --------------------------------------------------------------------------- #
# Property 23: My learning partition and order
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 23: My learning partition and order
class MyLearningMachine(LearningMachine):
    """**Validates: Requirements 9.5, 9.7, 12.2, 12.3, 12.4, 12.11**

    Completions, lab passes, saves, lesson-set and Entitlement changes, and clock steps that may
    be zero (equal event times). The tabs, the Home "pick up" list and the learning path are
    taken from the service's list as the views take them, and checked against the model.
    """

    @rule(user=users, slug=slugs, lesson=lesson_args, tz=zones)
    def complete_any(self, user: str, slug: str, lesson: str, tz: str) -> None:
        self.op_complete(user, slug, lesson, tz)

    @precondition(lambda self: self.available_lessons())
    @rule(data=st.data(), tz=zones)
    def complete_available(self, data: st.DataObject, tz: str) -> None:
        user, slug, lesson = data.draw(st.sampled_from(self.available_lessons()), label="available lesson")
        self.op_complete(user, slug, lesson, tz)

    @rule(user=users, slug=slugs, lesson=lesson_args)
    def lab_any(self, user: str, slug: str, lesson: str) -> None:
        self.op_lab(user, slug, lesson)

    @precondition(lambda self: self.available_lessons())
    @rule(data=st.data())
    def lab_available(self, data: st.DataObject) -> None:
        user, slug, lesson = data.draw(st.sampled_from(self.available_lessons()), label="lab lesson")
        self.op_lab(user, slug, lesson)

    @rule(user=users, slug=slugs)
    def save(self, user: str, slug: str) -> None:
        self.op_save(user, slug)

    @rule(user=users, slug=slugs)
    def unsave(self, user: str, slug: str) -> None:
        self.op_unsave(user, slug)

    @rule(slug=course_slugs, lessons=lesson_sets)
    def change_lessons(self, slug: str, lessons: tuple[str, ...]) -> None:
        self.op_change_lessons(slug, lessons)

    @rule(user=users, entitled=access_sets)
    def set_access(self, user: str, entitled: frozenset[str]) -> None:
        self.access[user] = entitled

    @rule(seconds=st.integers(min_value=0, max_value=3 * 3600))
    def advance_clock(self, seconds: int) -> None:
        self.clock.now += timedelta(seconds=seconds)

    @invariant()
    def tabs_partition_and_order(self) -> None:
        for user in USERS:
            items = self.view(user)
            listed = [c["slug"] for c in items]
            visible = self.accessible(user)
            assert len(listed) == len(set(listed)) and set(listed) == visible
            for item in items:
                slug = item["slug"]
                latest = self.latest_event(user, slug)
                assert item["title"] == TITLES[slug]
                assert item["progress"] == self.progress(user, slug)
                assert item["saved"] == ((user, slug) in self.saved)
                assert item["last_event_at"] == (latest.isoformat() if latest is not None else None)

            in_progress = [c["slug"] for c in items if c["progress"] < 100]
            completed = [c["slug"] for c in items if c["progress"] == 100]
            saved_tab = [c["slug"] for c in items if c["saved"]]
            want_in_progress = {s for s in visible if 0 <= self.progress(user, s) <= 99}
            assert set(in_progress) == want_in_progress
            assert set(completed) == {s for s in visible if self.progress(user, s) == 100}
            mine = {s for (u, s) in self.saved if u == user}
            assert set(saved_tab) == mine & visible
            assert mine - visible <= self.saved_now(user)  # hidden, not removed (Req 12.4)

            def key(slug: str, user: str = user) -> Key:
                return self.order_key(user, slug)

            for tab in (listed, in_progress, completed, saved_tab):
                assert_ordered([key(s) for s in tab])
            assert_top(in_progress[:2], want_in_progress, 2, key)  # Home "pick up" (Req 9.5)
            assert_top(listed[:3], visible, 3, key)  # Home learning path (Req 9.7)


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #


@pytest.fixture
def default(default_branding_tree: Any) -> DefaultBranding:
    return load_default_branding(default_branding_tree.default_file, default_branding_tree.asset_root)


# Feature: luim-rebrand-and-custom-branding, Property 19: Saved_List set semantics
def test_property_19_saved_list_set_semantics(default: DefaultBranding, tmp_path: Path) -> None:
    """**Validates: Requirements 12.8**"""
    run_state_machine_as_test(lambda: SavedListMachine(default, tmp_path), settings=SETTINGS)


# Feature: luim-rebrand-and-custom-branding, Property 20: Lesson completion and Course_Progress
def test_property_20_lesson_completion_and_progress(default: DefaultBranding, tmp_path: Path) -> None:
    """**Validates: Requirements 15.4, 15.5, 15.6, 15.7, 15.8**"""
    run_state_machine_as_test(lambda: CompletionMachine(default, tmp_path), settings=SETTINGS)


# Feature: luim-rebrand-and-custom-branding, Property 22: Completion dates and Certificates
def test_property_22_completion_dates_and_certificates(default: DefaultBranding, tmp_path: Path) -> None:
    """**Validates: Requirements 17.1, 17.3, 17.6**"""
    run_state_machine_as_test(lambda: CertificatesMachine(default, tmp_path), settings=SETTINGS)


# Feature: luim-rebrand-and-custom-branding, Property 23: My learning partition and order
def test_property_23_my_learning_partition_and_order(default: DefaultBranding, tmp_path: Path) -> None:
    """**Validates: Requirements 9.5, 9.7, 12.2, 12.3, 12.4, 12.11**"""
    run_state_machine_as_test(lambda: MyLearningMachine(default, tmp_path), settings=SETTINGS)
