"""SPEC phase documents (task 7.3, Req 2.6): requirements.md, design.md, tasks.md.

Deterministic renderers over the Docker fixture topic map and the engine plan.
No LLM, network or database.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest

from ddi_ai.agents.research_models import TopicMap
from ddi_ai.curriculum.engine import CurriculumEngine, CurriculumPlan
from ddi_ai.models.course import Course
from ddi_ai.models.practice import DEMO_KINDS
from ddi_ai.spec.documents import (
    SANDBOX_MODALITIES,
    cell,
    lesson_task_id,
    pronunciation_candidates,
    render_design,
    render_requirements,
    render_tasks,
    write_spec,
)
from ddi_ai.storage.files import LocalFileStorage

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"


@pytest.fixture(scope="module")
def docker_map() -> TopicMap:
    return TopicMap.from_json(FIXTURE.read_bytes())


@pytest.fixture(scope="module")
def docker_plan(docker_map: TopicMap) -> CurriculumPlan:
    return CurriculumEngine().generate_curriculum(docker_map)


@pytest.fixture(scope="module")
def review_map(docker_map: TopicMap) -> TopicMap:
    return docker_map.model_copy(
        update={
            "review_required": True,
            "review_reason": "safety-critical procedures",
            "physical_skill": True,
            "safety_notes": ["Wear eye protection"],
        }
    )


def _no_trailing_whitespace(text: str) -> bool:
    return text.endswith("\n") and all(line == line.rstrip() for line in text.splitlines())


def test_requirements_outcomes_ears_and_sources(docker_map, docker_plan):
    course = docker_plan.course
    text = render_requirements(course, docker_map, docker_plan)

    assert text.startswith(f"# Requirements: {course.title}\n")
    for oid in docker_plan.outcome_links:  # every course-level outcome
        assert f"- `{oid}`:" in text
    for outcome in course.learning_outcomes:  # and every lesson-level one
        assert f"`{outcome.id}`" in text
    assert course.synthetic_voice_disclosure in text
    assert "Audience: to be confirmed" in text

    assert re.search(r"^\d+\. WHEN a learner completes lesson s01e01, THE course SHALL ", text, re.M)
    assert re.search(r"^\d+\. WHERE lesson s\d{2}e\d{2} is practical, THE lesson SHALL provide terminal_sandbox", text, re.M)
    assert re.search(r"^\d+\. IF .+, THEN the lesson SHALL NOT publish\.$", text, re.M)
    assert text.count("As a learner, I want") == len(course.seasons) + 2  # seasons + capstone + quality

    for source in docker_map.sources:
        assert f"- {source.id}: {source.citation.title} <{source.citation.url}>" in text
    # out-of-scope concepts are reported with their suggested home
    assert "Kubernetes Deployments and ReplicaSets (`kubernetes-deployments`); suggested home: Kubernetes" in text
    assert "Safety and human review" not in text
    assert _no_trailing_whitespace(text)


def test_design_matrix_media_voice_and_sandbox(docker_map, docker_plan):
    course = docker_plan.course
    text = render_design(course, docker_map, docker_plan)

    for season in course.seasons:
        assert f"| {season.number} | {season.title} | {len(season.lessons)} | {season.duration_minutes} |" in text
    assert f"| {course.capstone.season_number} | {course.capstone.title} | - | - | capstone |" in text
    for lesson in course.lessons:
        assert f"| {lesson.id} | {lesson.title} | {lesson.type} | {lesson.duration_minutes} |" in text

    counts = Counter(x.demo.kind for x in course.lessons)
    for kind in DEMO_KINDS:
        assert f"| {kind} | {counts.get(kind, 0)} |" in text
    assert "No fabricated footage" in text
    assert "cloned voice" in text and "consent" in text
    assert "`CLI`" in text and "`DNS`" in text  # acronyms from concept names
    assert "| terminal_sandbox | yes |" in text
    assert "## Brand and theme" in text
    assert _no_trailing_whitespace(text)


def test_design_includes_architect_notes(docker_map, docker_plan):
    class Result:
        changes = ["renamed season 2"]
        warnings = ["s03e01: dropped screen_capture"]
        gaps: list = []
        draft_applied = True

    text = render_design(docker_plan.course, docker_map, docker_plan, architect=Result())
    assert "## Curriculum Architect review" in text
    assert "- renamed season 2" in text and "- s03e01: dropped screen_capture" in text


def test_tasks_checklist(docker_map, docker_plan):
    course = docker_plan.course
    text = render_tasks(course, docker_plan, topic_map=docker_map)

    assert text.count("- [ ] ") == len(re.findall(r"^\s*- \[ \] ", text, re.M))
    sandbox_lessons = 0
    for lesson in course.lessons:
        tid = lesson_task_id(lesson)
        assert f"- [ ] {tid}.script:" in text
        assert f"- [ ] {tid}.captions:" in text
        is_sandbox = lesson.practice is not None and lesson.practice.modality in SANDBOX_MODALITIES
        sandbox_lessons += is_sandbox
        for key in ("sandbox", "validator", "reference"):
            assert (f"- [ ] {tid}.{key}:" in text) is is_sandbox, (tid, key)
    assert sandbox_lessons > 0
    assert lesson_task_id(course.lessons[0]) == "S01.L01"
    for season in course.seasons:
        assert f"- [ ] S{season.number:02d}.quiz:" in text
        assert f"- [ ] S{season.number:02d}.project:" in text
    for tid in ("CAP.brief", "COURSE.trailer", "COURSE.landing", "QA.coverage", "QA.accuracy",
                "QA.voice", "QA.video", "QA.accessibility", "QA.originality"):
        assert f"- [ ] {tid}:" in text
    assert "REVIEW.human" not in text
    # season order is preserved
    positions = [text.index(f"## Season {s.number}:") for s in course.seasons]
    assert positions == sorted(positions)
    assert _no_trailing_whitespace(text)


def test_review_and_safety_sections(review_map):
    plan = CurriculumEngine().generate_curriculum(review_map)
    course = plan.course
    req = render_requirements(course, review_map, plan)
    assert "## Safety and human review" in req
    assert "safety-critical procedures" in req and "Wear eye protection" in req
    assert "qualified supervision" in req
    assert "IF a qualified human reviewer has not approved the course, THEN the course SHALL NOT publish." in req

    tasks = render_tasks(course, plan, topic_map=review_map)
    assert "- [ ] REVIEW.human: Qualified human review before publishing (safety-critical procedures)" in tasks
    # physical skills never get an executable sandbox
    assert ".sandbox:" not in tasks


def test_table_cells_escape_pipes(docker_map, docker_plan):
    course = docker_plan.course.model_copy(deep=True)
    course.seasons[0].lessons[1].title = "Build | Ship"
    text = render_design(course, docker_map, docker_plan)
    row = next(line for line in text.splitlines() if line.startswith(f"| {course.seasons[0].lessons[1].id} |"))
    assert "Build \\| Ship" in row
    assert len(re.findall(r"(?<!\\)\|", row)) == 9  # 8 columns -> 9 unescaped separators
    assert cell("a|b\nc") == "a\\|b c" and cell("") == "-"


def test_pronunciation_candidates():
    names = ["Docker CLI basics", "Container DNS", "K8s intro", "Volumes", "OAuth flows"]
    assert pronunciation_candidates(names) == ["CLI", "DNS", "K8s", "OAuth"]


def test_documents_are_deterministic(docker_map, docker_plan):
    course = docker_plan.course
    again = CurriculumEngine().generate_curriculum(docker_map)
    assert render_requirements(course, docker_map, docker_plan) == render_requirements(
        again.course, docker_map, again
    )
    assert render_design(course, docker_map, docker_plan) == render_design(again.course, docker_map, again)
    assert render_tasks(course, docker_plan) == render_tasks(again.course, again)


def test_write_spec_saves_four_files(tmp_path, docker_map, docker_plan):
    storage = LocalFileStorage(tmp_path)
    course = docker_plan.course
    keys = write_spec(storage, course, docker_map, docker_plan)
    assert keys == [
        "courses/docker/spec/requirements.md",
        "courses/docker/spec/design.md",
        "courses/docker/spec/tasks.md",
        "courses/docker/spec/course.json",
    ]
    assert storage.list("courses/docker/spec") == sorted(keys)
    assert Course.from_json(storage.read_bytes("courses/docker/spec/course.json")) == course
    assert storage.read_bytes(keys[0]).decode("utf-8") == render_requirements(course, docker_map, docker_plan)
    assert storage.read_bytes(keys[2]).decode("utf-8").startswith("# Tasks: ")
