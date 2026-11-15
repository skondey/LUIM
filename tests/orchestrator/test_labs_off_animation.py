"""Example tests: a labs-off children's course keeps its animation (Requirements 6.6, 11.10).

The stage runner is the real :class:`LessonStageRunner`. The videos stage is a fake factory that
reads the run's animation with ``_animation_of`` and writes its summary note with
``_animation_note``, as the real videos stage does. The sandboxes and demos stages are recorded
so the tests can show that the labs-off run skips them.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

import pytest

from ddi_ai.config.loader import load_config
from ddi_ai.config.schema import EXECUTE_STAGES
from ddi_ai.models.course import Capstone, Course, LearningOutcome, Lesson, Project, Quiz, Season
from ddi_ai.models.run import GenerationRun
from ddi_ai.orchestrator.agent import PhaseContext
from ddi_ai.orchestrator.stages import (
    LABS_OFF_REASON,
    LessonStageRunner,
    _animation_note,
    _animation_of,
)
from ddi_ai.storage.files import LocalFileStorage

SLUG = "kids-docker"
T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
LESSONS = ("s01e01", "s01e02", "s01e03", "s01e04")
LAB_STAGES = ("sandboxes", "demos")
OTHER_STAGES = ("thumbnails", "assessments", "widgets")
LAB_WORD = re.compile(r"\blabs?\b", re.IGNORECASE)


def make_course() -> Course:
    seasons = [
        Season(
            number=season_number,
            title=f"Season {season_number}",
            lessons=[
                Lesson(
                    id=Lesson.make_id(season_number, lesson_number),
                    title=f"Lesson {season_number}.{lesson_number}",
                    duration_minutes=10,
                    learning_outcome_ids=["lo-01"],
                )
                for lesson_number in (1, 2, 3, 4)
            ],
            quiz=Quiz(title=f"Quiz {season_number}"),
            project=Project(title=f"Project {season_number}", brief="Build something."),
        )
        for season_number in range(1, 8)
    ]
    return Course(
        slug=SLUG,
        title="Kids Docker",
        program_name="Docker",
        learning_outcomes=[LearningOutcome(id="lo-01", description="Run a container")],
        seasons=seasons,
        capstone=Capstone(season_number=8, title="Capstone", brief="Ship an app."),
        created_at=T0,
        updated_at=T0,
    )


@pytest.fixture
def storage(tmp_path) -> LocalFileStorage:
    s = LocalFileStorage(tmp_path / "storage")
    s.save(f"courses/{SLUG}/spec/course.json", make_course().model_dump_json().encode())
    for lid in LESSONS:
        s.save(f"courses/{SLUG}/scripts/{lid}.json", json.dumps({"lesson_id": lid, "sections": []}).encode())
    return s


def make_ctx(params: dict[str, Any]) -> PhaseContext:
    run = GenerationRun(program_name="Docker", phase="execute", params=params)
    scripts = {lid: {"json": f"courses/{SLUG}/scripts/{lid}.json"} for lid in LESSONS}
    state = {
        "spec": {"placeholder": False, "course_slug": SLUG},
        "execute": {"placeholder": False, "course_slug": SLUG, "scripts": scripts},
    }
    return PhaseContext(run=run, state=state, config=load_config("test", env={}))


def recorder(calls: list[str], name: str):
    def factory(ctx: PhaseContext):
        def stage(s):
            calls.append(name)
            return {"items": {lid: {"ok": True} for lid in s.lesson_ids}, "failed": {}}

        return stage

    return factory


def videos_recorder(calls: list[str], animations: list[str | None]):
    """Fake Video_Stage: reads the run's animation as videos_stage does and writes the same note."""

    def factory(ctx: PhaseContext):
        animation = _animation_of(ctx)
        animations.append(animation)

        def stage(s):
            calls.append("videos")
            items = {lid: {"rendered": True, "reused": False} for lid in s.lesson_ids}
            return {"items": items, "failed": {}, **_animation_note(s, animation)}

        return stage

    return factory


def run_labs_off(storage: LocalFileStorage, params: dict[str, Any]):
    """Run every EXECUTE stage for a labs-off run. Returns the context, the stages that ran, and
    the animation each videos stage received."""
    calls: list[str] = []
    animations: list[str | None] = []
    ctx = make_ctx({"labs": False, **params})
    factories = {name: recorder(calls, name) for name in (*LAB_STAGES, *OTHER_STAGES)}
    factories["videos"] = videos_recorder(calls, animations)
    LessonStageRunner(factories, storage_factory=lambda: storage, stages=list(EXECUTE_STAGES))(ctx)
    return ctx, calls, animations


def test_labs_off_children_course_reaches_the_videos_stage_with_animation(storage):
    ctx, calls, animations = run_labs_off(storage, {"children_animation": True})

    assert ctx.state["execute"]["animation"] == "children"
    assert animations == ["children"]
    assert "videos" in calls
    assert not set(LAB_STAGES) & set(calls)

    stages = ctx.state["execute"]["stages"]
    for name in LAB_STAGES:
        assert stages[name] == {"status": "skipped", "reason": LABS_OFF_REASON}
    assert stages["videos"]["status"] == "ok"
    assert stages["videos"]["animation"] == "children"
    assert {result["status"] for result in stages.values()} <= {"ok", "skipped"}  # no failed stage

    animation_lines = [entry.message for entry in ctx.run.logs if "animation" in entry.message]
    assert animation_lines
    assert not [message for message in animation_lines if LAB_WORD.search(message)]


def test_labs_off_without_children_animation_leaves_the_animation_off(storage):
    ctx, calls, animations = run_labs_off(storage, {"children_animation": False})

    assert animations == [None]
    assert "animation" not in ctx.state["execute"]
    stages = ctx.state["execute"]["stages"]
    assert "animation" not in stages["videos"]
    assert stages["videos"]["status"] == "ok"
    assert not set(LAB_STAGES) & set(calls)
    assert not [entry for entry in ctx.run.logs if "animation" in entry.message]
