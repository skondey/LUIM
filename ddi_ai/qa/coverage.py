"""Content coverage gate (task 24.1; Req 2.9, 3.5).

Reads a finished course from storage and reports what is missing:

* every learning outcome is taught (named by at least one lesson) and assessed
  (named by a quiz question, a project milestone or a rubric criterion,
  mirroring :func:`ddi_ai.assessment.models.coverage_report`);
* every lesson has a script, narration and video;
* every season has a quiz and a project, and the course has a capstone;
* every sandbox-practice lesson has a sandbox spec with a reference solution.

Storage layout (``courses/<slug>/...``): ``spec/course.json``,
``scripts/<id>.json``, ``narration/<id>.wav``, ``videos/<id>.mp4``,
``quizzes/sNN-quiz.json``, ``assessments/sNN-project.json``,
``assessments/capstone.json``, ``sandboxes/<id>.json``.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from typing import Any

from ddi_ai.models.course import Course, Lesson
from ddi_ai.qa.findings import Finding, GateResult
from ddi_ai.storage.files import FileStorage

GATE = "coverage"
SANDBOX_MODALITIES: frozenset[str] = frozenset({"terminal_sandbox", "code_sandbox", "spreadsheet_task", "document_task"})


def course_prefix(slug: str) -> str:
    return f"courses/{slug}"


def load_course(storage: FileStorage, slug: str) -> Course:
    return Course.model_validate_json(storage.read_bytes(f"{course_prefix(slug)}/spec/course.json"))


def sandbox_lessons(course: Course) -> list[Lesson]:
    """Lessons whose practice modality needs a sandbox spec."""
    return [
        lesson
        for season in course.seasons
        for lesson in season.lessons
        if lesson.practice is not None and lesson.practice.modality in SANDBOX_MODALITIES
    ]


def outcome_components(course: Course) -> dict[str, set[str]]:
    """Course-level outcome id -> lesson-level outcome ids it is made of.

    Uses ``LearningOutcome.component_ids`` (set by the curriculum engine). For
    older ``course.json`` files without it, a ``co-*`` outcome is linked to the
    ``lo-*`` outcomes whose subject (description minus the leading verb) is
    named in the course outcome's member list (the text after ``": "``).
    """
    lesson_level = [o for o in course.learning_outcomes if not o.id.startswith("co-")]
    links: dict[str, set[str]] = {}
    for outcome in course.learning_outcomes:
        if outcome.component_ids:
            links[outcome.id] = set(outcome.component_ids)
        elif outcome.id.startswith("co-") and ": " in outcome.description:
            members = outcome.description.split(": ", 1)[1]
            links[outcome.id] = {
                o.id
                for o in lesson_level
                if " " in o.description and o.description.split(" ", 1)[1] in members
            }
    return links


def assessed_outcome_ids(doc: dict[str, Any]) -> set[str]:
    """Outcome ids named by questions, milestones or rubric criteria of a quiz / project JSON."""
    found: set[str] = set()
    for q in doc.get("questions") or []:
        if isinstance(q, dict) and q.get("learning_outcome_id"):
            found.add(q["learning_outcome_id"])
    for m in doc.get("milestones") or []:
        if isinstance(m, dict):
            found.update(m.get("learning_outcome_ids") or [])
    for r in doc.get("rubric") or []:
        if isinstance(r, dict) and r.get("learning_outcome_id"):
            found.add(r["learning_outcome_id"])
    return found


def _load_json(storage: FileStorage, key: str, findings: list[Finding]) -> dict[str, Any] | None:
    try:
        data = json.loads(storage.read_bytes(key))
    except (OSError, ValueError) as exc:
        findings.append(Finding(gate=GATE, severity="major", item=key, message=f"unreadable JSON: {exc}"))
        return None
    if not isinstance(data, dict):
        findings.append(Finding(gate=GATE, severity="major", item=key, message="expected a JSON object"))
        return None
    return data


def check_coverage(
    storage: FileStorage,
    slug: str,
    *,
    require_narration: bool = True,
    require_video: bool = True,
    lesson_ids: Collection[str] | None = None,
) -> GateResult:
    """``lesson_ids`` (partial run): per-lesson assets and sandbox specs are checked for these lessons only."""
    root = course_prefix(slug)
    selected = set(lesson_ids) if lesson_ids is not None else None
    findings: list[Finding] = []

    def missing(item: str, message: str, severity: str = "blocker") -> None:
        findings.append(Finding(gate=GATE, severity=severity, item=item, message=message))  # type: ignore[arg-type]

    try:
        course = load_course(storage, slug)
    except Exception as exc:  # noqa: BLE001 - any load failure blocks the gate
        missing(f"{root}/spec/course.json", f"course spec missing or invalid: {exc}")
        return GateResult.from_findings(GATE, findings)

    lessons = [lesson for season in course.seasons for lesson in season.lessons]
    outcome_ids = [o.id for o in course.learning_outcomes]
    components = outcome_components(course)

    # Outcomes taught by lessons (course-level outcomes through their lesson outcomes).
    taught = {oid for lesson in lessons for oid in lesson.learning_outcome_ids}
    for oid in outcome_ids:
        if not ({oid} | components.get(oid, set())) & taught:
            missing(oid, "learning outcome is not taught by any lesson")

    # Per-lesson assets.
    for lesson in lessons:
        if selected is not None and lesson.id not in selected:
            continue
        if not storage.exists(f"{root}/scripts/{lesson.id}.json"):
            missing(lesson.id, "lesson script missing")
        if require_narration and not storage.exists(f"{root}/narration/{lesson.id}.wav"):
            missing(lesson.id, "narration audio missing")
        if require_video and not storage.exists(f"{root}/videos/{lesson.id}.mp4"):
            missing(lesson.id, "lesson video missing")

    # Assessments: season quiz + project, capstone; collect assessed outcomes.
    assessed: set[str] = set()
    assessment_keys: list[str] = []
    for season in course.seasons:
        sid = f"s{season.number:02d}"
        for key, label in ((f"{root}/quizzes/{sid}-quiz.json", "quiz"), (f"{root}/assessments/{sid}-project.json", "project")):
            if storage.exists(key):
                assessment_keys.append(key)
            else:
                missing(sid, f"season {label} missing")
    capstone_key = f"{root}/assessments/capstone.json"
    if storage.exists(capstone_key):
        assessment_keys.append(capstone_key)
    else:
        missing("capstone", "capstone spec missing")
    # Lesson quizzes also assess outcomes.
    assessment_keys.extend(k for k in storage.list(f"{root}/quizzes") if k.endswith(".json") and k not in assessment_keys)
    for key in assessment_keys:
        doc = _load_json(storage, key, findings)
        if doc is not None:
            assessed |= assessed_outcome_ids(doc)
    for oid in outcome_ids:
        if not ({oid} | components.get(oid, set())) & assessed:
            missing(oid, "learning outcome is not assessed by any quiz question or project item", "major")

    # Sandbox specs with reference solutions (Req 16.15).
    for lesson in sandbox_lessons(course):
        if selected is not None and lesson.id not in selected:
            continue
        key = f"{root}/sandboxes/{lesson.id}.json"
        if not storage.exists(key):
            missing(lesson.id, f"{lesson.practice.modality} lesson has no sandbox spec")  # type: ignore[union-attr]
            continue
        doc = _load_json(storage, key, findings)
        if doc is not None and not str(doc.get("reference_solution") or "").strip():
            missing(lesson.id, "sandbox spec has no reference_solution", "major")

    return GateResult.from_findings(GATE, findings)


__all__ = [
    "GATE",
    "SANDBOX_MODALITIES",
    "assessed_outcome_ids",
    "check_coverage",
    "load_course",
    "outcome_components",
    "sandbox_lessons",
]
