"""Course versioning and incremental updates (task 31.5)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from ddi_ai.models.course import Capstone, Course, LearningOutcome, Lesson, Project, Quiz, Season
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.versioning.versions import (
    SourceMonitor,
    changelog_key,
    course_content_hash,
    course_key,
    diff_courses,
    load_versions,
    plan_incremental_update,
    record_version,
    script_json_key,
    source_hashes_key,
    text_hash,
)

SLUG = "docker-fundamentals"
T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
URL_A = "https://docs.example.com/a"
URL_B = "https://docs.example.com/b"


def make_course() -> Course:
    def season(n: int) -> Season:
        return Season(
            number=n,
            title=f"Season {n}",
            lessons=[
                Lesson(id=Lesson.make_id(n, i), title=f"Lesson {n}.{i}", duration_minutes=10,
                       learning_outcome_ids=["lo-01"])
                for i in range(1, 5)
            ],
            quiz=Quiz(title=f"Quiz {n}"),
            project=Project(title=f"Project {n}", brief="Build something."),
        )

    return Course(
        slug=SLUG, title="Docker Fundamentals", program_name="Docker",
        learning_outcomes=[LearningOutcome(id="lo-01", description="Run a container")],
        seasons=[season(n) for n in range(1, 8)],
        capstone=Capstone(season_number=8, title="Capstone", brief="Ship an app."),
        created_at=T0, updated_at=T0,
    )


def retitle(course: Course, lesson_id: str, title: str) -> Course:
    data = course.to_dict()
    for s in data["seasons"]:
        for lesson in s["lessons"]:
            if lesson["id"] == lesson_id:
                lesson["title"] = title
    return Course.from_dict(data)


class FakeFetcher:
    def __init__(self, pages: dict[str, str], failing: set[str] = frozenset()):
        self.pages = pages
        self.failing = failing
        self.calls: list[str] = []

    async def fetch(self, url: str):
        self.calls.append(url)
        if url in self.failing:
            raise ConnectionError("offline")
        return SimpleNamespace(text=self.pages[url])


@pytest.fixture
def storage(tmp_path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


def save_course(storage, course: Course) -> None:
    storage.save(course_key(SLUG), course.to_json().encode("utf-8"))


def save_scripts(storage, course: Course, fp: str = "fp1", cites: dict[str, list[str]] | None = None) -> None:
    cites = cites or {}
    for lesson in course.lessons:
        doc = {"lesson_id": lesson.id, "lesson_fingerprint": f"{fp}-{lesson.id}",
               "citations": [{"id": f"S{i}", "title": "t", "url": u} for i, u in enumerate(cites.get(lesson.id, []), 1)]}
        storage.save(script_json_key(SLUG, lesson.id), json.dumps(doc).encode("utf-8"))


def test_diff_courses_detects_changed_lesson_only():
    old = make_course()
    new = retitle(old, "s02e03", "Volumes in depth")
    diff = diff_courses(old, new)
    assert diff.changed == ["s02e03"] and not diff.added and not diff.removed


def test_content_hash_ignores_timestamps_and_assets():
    c = make_course()
    data = c.to_dict()
    data["updated_at"] = "2027-01-01T00:00:00Z"
    data["seasons"][0]["lessons"][0]["assets"]["video"] = "courses/x/videos/s01e01.mp4"
    assert course_content_hash(Course.from_dict(data)) == course_content_hash(c)


def test_record_version_writes_versions_and_changelog(storage):
    course = make_course()
    save_scripts(storage, course)
    v1 = record_version(storage, course, clock=lambda: T0)
    assert v1.version == 1 and v1.changes == ["initial version"]
    assert record_version(storage, course).version == 1  # unchanged -> no new version
    v2 = record_version(storage, retitle(course, "s01e02", "New title"))
    assert v2.version == 2 and v2.changes == ["changed lesson s01e02"]
    doc = json.loads(storage.read_bytes(f"courses/{SLUG}/versions.json"))
    assert [v["version"] for v in doc["versions"]] == [1, 2]
    assert {"version", "content_hash", "created_at", "changes"} <= set(doc["versions"][0])
    log = storage.read_bytes(changelog_key(SLUG)).decode()
    assert "## Version 1" in log and "## Version 2" in log and "changed lesson s01e02" in log
    assert len(load_versions(storage, SLUG)) == 2


def test_plan_regenerates_only_affected_lessons(storage):
    course = make_course()
    save_course(storage, course)
    save_scripts(storage, course)
    assert len(plan_incremental_update(storage, SLUG, check_sources=False)) == len(course.lessons)  # no version
    record_version(storage, course)
    assert plan_incremental_update(storage, SLUG, check_sources=False) == []

    updated = retitle(course, "s03e01", "Networking revisited")
    save_course(storage, updated)
    storage.delete(script_json_key(SLUG, "s05e04"))
    assert plan_incremental_update(storage, SLUG, check_sources=False) == ["s03e01", "s05e04"]


def test_source_monitor_first_run_then_change(storage):
    course = make_course()
    save_scripts(storage, course, cites={"s01e01": [URL_A], "s02e02": [URL_A, URL_B], "s04e01": [URL_B]})
    ids = [x.id for x in course.lessons]
    pages = {URL_A: "Docker  run\nstarts a container", URL_B: "Volumes persist data"}

    first = asyncio.run(SourceMonitor(storage, FakeFetcher(pages)).check(SLUG, ids))
    assert first.first_run and first.changed_urls == [] and first.lessons == []
    stored = json.loads(storage.read_bytes(source_hashes_key(SLUG)))
    assert stored[URL_A]["sha256"] == text_hash("docker run starts a container")

    pages_ws = {URL_A: "  DOCKER run starts   a container ", URL_B: pages[URL_B]}  # only whitespace/case
    same = asyncio.run(SourceMonitor(storage, FakeFetcher(pages_ws)).check(SLUG, ids))
    assert not same.first_run and same.changed_urls == []

    changed = {URL_A: pages[URL_A], URL_B: "Volumes and bind mounts persist data"}
    res = asyncio.run(SourceMonitor(storage, FakeFetcher(changed)).check(SLUG, ids))
    assert res.changed_urls == [URL_B] and res.lessons == ["s02e02", "s04e01"]


def test_fetch_errors_do_not_mark_changes(storage):
    course = make_course()
    save_course(storage, course)
    save_scripts(storage, course, cites={"s01e01": [URL_A]})
    record_version(storage, course)
    fetcher = FakeFetcher({URL_A: "v1"})
    assert plan_incremental_update(storage, SLUG, fetcher=fetcher) == []  # creates source_hashes.json
    assert storage.exists(source_hashes_key(SLUG))
    assert plan_incremental_update(storage, SLUG, fetcher=FakeFetcher({}, failing={URL_A})) == []
    assert plan_incremental_update(storage, SLUG, fetcher=FakeFetcher({URL_A: "v2"})) == ["s01e01"]
