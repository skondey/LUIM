"""Shared builders for the author-voice-and-video-quality-fix exploration tests (not collected: no test_ prefix).

Fixtures are minimal copies of the stored Docker artefacts in ``tests/fixtures/author_voice_fix``;
nothing here reads ``storage/`` at runtime.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ddi_ai.models.course import Capstone, Course, LearningOutcome, Lesson, Project, Quiz, Season

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "author_voice_fix"
SLUG = "docker"
INSTALL_LESSON_ID = "s01e03"
CONTENT_SEASONS = 7  # + capstone = 8 seasons (MIN_TOTAL_SEASONS)
LESSONS_PER_SEASON = 4
T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fixture_json(name: str) -> Any:
    return json.loads(fixture_bytes(name).decode("utf-8"))


def install_lesson(**overrides: Any) -> Lesson:
    """Docker ``s01e03`` "Installing Docker" as stored (hands-on, demo ``worked_example``)."""
    data = fixture_json("docker_s01e03.lesson.json")
    data["learning_outcome_ids"] = ["lo-01"]  # the outcome of :func:`make_course`
    data.update(overrides)
    return Lesson.model_validate(data)


def make_course(slug: str = SLUG, *, lessons: dict[str, Lesson] | None = None) -> Course:
    """A valid 8-season course; ``lessons`` replaces lessons by id (e.g. ``{"s01e03": install_lesson()}``)."""
    replace = dict(lessons or {})

    def season(n: int) -> Season:
        items = []
        for i in range(1, LESSONS_PER_SEASON + 1):
            lid = Lesson.make_id(n, i)
            items.append(
                replace.get(lid)
                or Lesson(id=lid, title=f"Lesson {n}.{i}", duration_minutes=10, learning_outcome_ids=["lo-01"])
            )
        return Season(
            number=n, title=f"Season {n}", lessons=items, quiz=Quiz(title=f"Quiz {n}"),
            project=Project(title=f"Project {n}", brief="Build something."),
        )

    return Course(
        slug=slug,
        title="Docker: Complete Course",
        program_name="Docker",
        learning_outcomes=[LearningOutcome(id="lo-01", description="Run a container")],
        seasons=[season(n) for n in range(1, CONTENT_SEASONS + 1)],
        capstone=Capstone(season_number=CONTENT_SEASONS + 1, title="Capstone", brief="Ship an app."),
        created_at=T0,
        updated_at=T0,
    )
