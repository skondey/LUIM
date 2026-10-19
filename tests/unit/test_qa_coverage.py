"""Unit tests for the content coverage gate (task 24.1; Req 2.9, 3.5)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ddi_ai.agents.research_models import TopicMap
from ddi_ai.curriculum.engine import CurriculumEngine
from ddi_ai.models.course import Course
from ddi_ai.qa.coverage import assessed_outcome_ids, check_coverage, sandbox_lessons
from ddi_ai.qa.findings import Finding, GateResult
from ddi_ai.storage.files import LocalFileStorage

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"


@pytest.fixture(scope="module")
def course() -> Course:
    return CurriculumEngine().generate_curriculum(TopicMap.from_json(FIXTURE.read_bytes())).course


def _save_json(storage: LocalFileStorage, key: str, data: dict) -> None:
    storage.save(key, json.dumps(data).encode("utf-8"))


def write_complete_course(storage: LocalFileStorage, course: Course) -> str:
    root = f"courses/{course.slug}"
    storage.save(f"{root}/spec/course.json", course.model_dump_json().encode("utf-8"))
    for season in course.seasons:
        for lesson in season.lessons:
            _save_json(storage, f"{root}/scripts/{lesson.id}.json", {"sections": [{"narration": "Hello."}]})
            storage.save(f"{root}/narration/{lesson.id}.wav", b"RIFF")
            storage.save(f"{root}/videos/{lesson.id}.mp4", b"mp4")
        sid = f"s{season.number:02d}"
        outcomes = sorted({o for lesson in season.lessons for o in lesson.learning_outcome_ids})
        _save_json(storage, f"{root}/quizzes/{sid}-quiz.json",
                   {"questions": [{"id": f"q{i}", "learning_outcome_id": o} for i, o in enumerate(outcomes)]})
        _save_json(storage, f"{root}/assessments/{sid}-project.json",
                   {"milestones": [{"id": "m1", "learning_outcome_ids": outcomes}], "rubric": []})
    all_outcomes = [o.id for o in course.learning_outcomes]
    _save_json(storage, f"{root}/assessments/capstone.json",
               {"milestones": [{"id": "m1", "learning_outcome_ids": all_outcomes}]})
    for lesson in sandbox_lessons(course):
        _save_json(storage, f"{root}/sandboxes/{lesson.id}.json", {"reference_solution": "docker run hello-world"})
    return root


def test_complete_course_passes(tmp_path: Path, course: Course) -> None:
    storage = LocalFileStorage(tmp_path)
    write_complete_course(storage, course)
    result = check_coverage(storage, course.slug)
    assert result.passed, result.findings
    assert result.gate == "coverage"


def test_incomplete_course_reports_missing_items(tmp_path: Path, course: Course) -> None:
    storage = LocalFileStorage(tmp_path)
    root = write_complete_course(storage, course)
    first = course.seasons[0].lessons[0].id
    storage.delete(f"{root}/videos/{first}.mp4")
    storage.delete(f"{root}/narration/{first}.wav")
    storage.delete(f"{root}/scripts/{first}.json")
    storage.delete(f"{root}/quizzes/s01-quiz.json")
    storage.delete(f"{root}/assessments/capstone.json")

    result = check_coverage(storage, course.slug)
    assert not result.passed
    messages = {(f.item, f.message) for f in result.findings}
    assert (first, "lesson video missing") in messages
    assert (first, "narration audio missing") in messages
    assert (first, "lesson script missing") in messages
    assert ("s01", "season quiz missing") in messages
    assert ("capstone", "capstone spec missing") in messages


def test_optional_media_not_required(tmp_path: Path, course: Course) -> None:
    storage = LocalFileStorage(tmp_path)
    root = write_complete_course(storage, course)
    for key in storage.list(f"{root}/narration") + storage.list(f"{root}/videos"):
        storage.delete(key)
    assert check_coverage(storage, course.slug, require_narration=False, require_video=False).passed
    assert not check_coverage(storage, course.slug).passed


def test_unassessed_and_untaught_outcomes_flagged(tmp_path: Path, course: Course) -> None:
    storage = LocalFileStorage(tmp_path)
    root = write_complete_course(storage, course)
    data = json.loads(course.model_dump_json())
    data["learning_outcomes"].append({"id": "lo-orphan", "description": "Unplanned outcome"})
    _save_json(storage, f"{root}/spec/course.json", data)
    result = check_coverage(storage, course.slug)
    orphan = [f for f in result.findings if f.item == "lo-orphan"]
    assert {f.message for f in orphan} == {
        "learning outcome is not taught by any lesson",
        "learning outcome is not assessed by any quiz question or project item",
    }


def test_sandbox_without_reference_solution(tmp_path: Path, course: Course) -> None:
    lessons = sandbox_lessons(course)
    if not lessons:
        pytest.skip("fixture course has no sandbox lessons")
    storage = LocalFileStorage(tmp_path)
    root = write_complete_course(storage, course)
    _save_json(storage, f"{root}/sandboxes/{lessons[0].id}.json", {"reference_solution": ""})
    if len(lessons) > 1:
        storage.delete(f"{root}/sandboxes/{lessons[1].id}.json")
    result = check_coverage(storage, course.slug)
    assert any(f.item == lessons[0].id and "reference_solution" in f.message for f in result.findings)
    assert not result.passed


def test_missing_course_spec_blocks(tmp_path: Path) -> None:
    result = check_coverage(LocalFileStorage(tmp_path), "no-such-course")
    assert not result.passed
    assert result.findings[0].severity == "blocker"


def test_assessed_outcome_ids_reads_questions_milestones_rubric() -> None:
    doc = {
        "questions": [{"learning_outcome_id": "lo-01"}],
        "milestones": [{"learning_outcome_ids": ["lo-02"]}],
        "rubric": [{"learning_outcome_id": "lo-03"}, {"criterion": "x"}],
        "learning_outcome_ids": ["lo-99"],  # top-level declaration does not count as assessment
    }
    assert assessed_outcome_ids(doc) == {"lo-01", "lo-02", "lo-03"}


def test_gate_result_minor_findings_still_pass() -> None:
    minor = Finding(gate="g", severity="minor", item="x", message="m")
    major = minor.model_copy(update={"severity": "major"})
    assert GateResult.from_findings("g", [minor]).passed
    assert not GateResult.from_findings("g", [minor, major]).passed
