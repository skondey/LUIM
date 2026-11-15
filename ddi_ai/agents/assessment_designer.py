"""Assessment Designer sub-agent (task 22.3; Req 5.11, 3.2).

Per season it produces a season quiz (10 questions, pass 0.8, via
:class:`~ddi_ai.assessment.quiz_generator.QuizGenerator`), optional lesson
quizzes, and a season project; for the final season it produces the capstone
spec (brief, milestones, deliverables, rubric). Works for any subject: quiz
material comes from each lesson's ``script.json`` when it exists (code
questions only when the script has code / terminal samples), else from the
curriculum lesson.

Coverage: every learning outcome of the scope must be assessed by at least one
quiz question or project item (milestone / rubric criterion), see
:func:`~ddi_ai.assessment.models.coverage_report`. Uncovered outcomes are
reported in ``uncovered_before_fill``; by default each gets a project rubric
criterion (recorded in ``gaps_filled``) so the final report is complete.

Reference solutions (code projects only) are :class:`ReferenceSolution`
documents stored apart from learner files::

    courses/<slug>/quizzes/<id>.json                    learner quiz files
    courses/<slug>/assessments/<project id>.json        learner project / capstone spec
    courses/<slug>/assessments/<scope>-report.json      coverage + warnings + review flag
    courses/<slug>/assessments/solutions/<id>.json      instructor-only reference solutions

``topic_map.review_required`` is carried onto every quiz, project and report.

CLI::

    python -m ddi_ai.agents.assessment_designer --latest docker --season 1 [--lesson-quizzes] [--no-save]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from ddi_ai.agents.base import SubAgent
from ddi_ai.agents.research_models import TopicMap
from ddi_ai.assessment.models import (
    MIN_CAPSTONE_MILESTONES,
    AssessmentQuiz,
    CoverageReport,
    Milestone,
    PracticeExam,
    ProjectSpec,
    Question,
    QuestionBank,
    ReferenceSolution,
    RubricCriterion,
    SourceCitation,
    coverage_report,
)
from ddi_ai.assessment.quiz_generator import (
    LessonMaterial,
    QuizGenerationError,
    QuizGenerator,
    QuizIssue,
    RubricDraft,
    answer_position_issue,
    arrange_questions,
    load_quiz,
    material_from_lesson,
    material_from_script,
    save_quiz,
    stable_seed,
)
from ddi_ai.cache.reuse import fingerprint, forget, remember, reusable_outputs, route_model
from ddi_ai.llm.client import LLMClient
from ddi_ai.llm.errors import BudgetExceededError, LLMAccountError, LLMConfigError, LLMError
from ddi_ai.models.base import DomainModel, Identifier, utc_now
from ddi_ai.models.course import Course, Lesson, Project
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

ASSESSMENTS_DIR = "assessments"
REUSE_STAGE = "assessments"  # ddi_ai.cache.reuse record folder
SOLUTIONS_DIR = "solutions"
MAX_TEXT = 1200
MAX_RUBRIC = 12
MAX_SOURCES = 10
PHYSICAL_NOTE = (
    "The platform cannot check physical technique: assess knowledge, decisions and safety, and ask for a log "
    "of supervised real-world practice."
)


class AssessmentDesignError(Exception):
    """The requested season / capstone does not exist."""


# ------------------------------------------------------------------ drafts


def _drop_nulls(data: Any) -> Any:
    return {k: v for k, v in data.items() if v is not None} if isinstance(data, dict) else data


def _str_list(value: Any) -> Any:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(v) for v in value if v is not None and not isinstance(v, (dict, list))]
    return value


class _Lenient(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def _nulls(cls, data: Any) -> Any:
        return _drop_nulls(data)


class MilestoneDraft(_Lenient):
    title: str = ""
    description: str = ""
    learning_outcome_ids: list[str] = Field(default_factory=list)

    @field_validator("learning_outcome_ids", mode="before")
    @classmethod
    def _ids(cls, value: Any) -> Any:
        return _str_list(value)


class SolutionDraft(_Lenient):
    language: str = ""
    code: str = ""
    explanation: str = ""


class ProjectDraft(_Lenient):
    title: str = ""
    brief: str = ""
    milestones: list[MilestoneDraft] = Field(default_factory=list)
    deliverables: list[str] = Field(default_factory=list)
    rubric: list[RubricDraft] = Field(default_factory=list)
    reference_solution: SolutionDraft | None = None

    @field_validator("deliverables", mode="before")
    @classmethod
    def _deliverables(cls, value: Any) -> Any:
        return _str_list(value)


class _Rejected(ValueError):
    pass


# ------------------------------------------------------------------ outputs


class AssessmentReport(DomainModel):
    """``courses/<slug>/assessments/<scope>-report.json`` (no answers or solutions)."""

    course_slug: str
    scope_id: str  # "s01" or "capstone"
    kind: Literal["season", "capstone"]
    outcome_ids: list[Identifier]
    coverage: CoverageReport
    uncovered_before_fill: list[Identifier] = Field(default_factory=list)
    gaps_filled: list[str] = Field(default_factory=list)
    quiz_ids: list[str] = Field(default_factory=list)
    project_id: str
    project_source: Literal["llm", "fallback"]
    has_reference_solution: bool = False
    quiz_issues: list[QuizIssue] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    review_required: bool = False
    review_reason: str | None = None
    generated_at: str = Field(default_factory=lambda: utc_now().isoformat())


@dataclass
class AssessmentResult:
    report: AssessmentReport
    project: ProjectSpec
    season_quiz: AssessmentQuiz | None = None
    lesson_quizzes: list[AssessmentQuiz] = field(default_factory=list)
    solutions: list[ReferenceSolution] = field(default_factory=list)
    saved: list[str] = field(default_factory=list)
    reused: bool = False  # loaded from storage: same inputs as the saved result, no LLM call

    @property
    def coverage(self) -> CoverageReport:
        return self.report.coverage

    @property
    def quizzes(self) -> list[AssessmentQuiz]:
        return ([self.season_quiz] if self.season_quiz else []) + self.lesson_quizzes


@dataclass
class QuestionBankResult:
    bank: QuestionBank
    warnings: list[str] = field(default_factory=list)
    saved: list[str] = field(default_factory=list)
    reused: bool = False  # loaded from storage: same inputs as the saved bank, no LLM call


# ------------------------------------------------------------------ storage


def assessments_prefix(course_slug: str) -> str:
    return f"courses/{course_slug}/{ASSESSMENTS_DIR}"


def project_key(course_slug: str, project_id: str) -> str:
    return f"{assessments_prefix(course_slug)}/{project_id}.json"


def solution_key(course_slug: str, solution_id: str) -> str:
    return f"{assessments_prefix(course_slug)}/{SOLUTIONS_DIR}/{solution_id}.json"


def report_key(course_slug: str, scope_id: str) -> str:
    return f"{assessments_prefix(course_slug)}/{scope_id}-report.json"


def _json_bytes(model: DomainModel) -> bytes:
    return (model.to_json() + "\n").encode("utf-8")


def save_result(storage: FileStorage, result: AssessmentResult) -> list[str]:
    slug = result.report.course_slug
    saved = [save_quiz(storage, q) for q in result.quizzes]
    saved.append(storage.save(project_key(slug, result.project.id), _json_bytes(result.project)))
    saved += [storage.save(solution_key(slug, s.id), _json_bytes(s)) for s in result.solutions]
    saved.append(storage.save(report_key(slug, result.report.scope_id), _json_bytes(result.report)))
    return saved


def load_result(storage: FileStorage, course_slug: str, scope_id: str) -> AssessmentResult:
    """The saved result of ``scope_id`` ("s01" / "capstone"); raises OSError / ValueError when incomplete."""
    report = AssessmentReport.from_json(storage.read_bytes(report_key(course_slug, scope_id)))
    project = ProjectSpec.from_json(storage.read_bytes(project_key(course_slug, report.project_id)))
    quizzes = [load_quiz(storage, course_slug, qid) for qid in report.quiz_ids]
    solutions = []
    if report.has_reference_solution:
        solutions.append(
            ReferenceSolution.from_json(storage.read_bytes(solution_key(course_slug, f"{project.id}-solution")))
        )
    return AssessmentResult(
        report=report,
        project=project,
        season_quiz=next((q for q in quizzes if q.kind == "season"), None),
        lesson_quizzes=[q for q in quizzes if q.kind == "lesson"],
        solutions=solutions,
        reused=True,
    )


def question_bank_key(course_slug: str, season_id: str) -> str:
    return f"{assessments_prefix(course_slug)}/question-bank-{season_id}.json"


def practice_exam_key(course_slug: str) -> str:
    return f"{assessments_prefix(course_slug)}/practice_exam.json"


def save_question_bank(storage: FileStorage, bank: QuestionBank) -> str:
    return storage.save(question_bank_key(bank.course_slug, bank.scope_id), _json_bytes(bank))


def load_question_bank(storage: FileStorage, course_slug: str, season_id: str) -> QuestionBank:
    return QuestionBank.from_json(storage.read_bytes(question_bank_key(course_slug, season_id)))


def save_practice_exam(storage: FileStorage, exam: PracticeExam) -> str:
    return storage.save(practice_exam_key(exam.course_slug), _json_bytes(exam))


def select_exam_questions(banks: Sequence[QuestionBank], count: int) -> list[Question]:
    """Up to ``count`` questions from the banks, spread across learning outcomes.

    Round-robin over the outcomes (in order of first appearance), taking each outcome's
    questions in bank order: every outcome is asked once before any is asked twice.
    """
    pools: dict[str, list[Question]] = {}
    for bank in banks:
        for q in bank.questions:
            pools.setdefault(q.learning_outcome_id, []).append(q)
    picked: list[Question] = []
    while len(picked) < count and any(pools.values()):
        for outcome in list(pools):
            if pools[outcome] and len(picked) < count:
                picked.append(pools[outcome].pop(0))
    return picked


def build_practice_exam(
    course: Course,
    banks: Sequence[QuestionBank],
    *,
    exam_name: str,
    question_count: int,
    pass_mark: float,
) -> PracticeExam:
    """One practice exam drawn from the question banks (no LLM call, deterministic)."""
    picked = select_exam_questions(banks, question_count)
    if not picked:
        raise AssessmentDesignError(f"course {course.slug!r}: no question bank has questions for the practice exam")
    seed = stable_seed(course.slug, "practice-exam")
    questions = arrange_questions(picked, seed)
    warnings: list[str] = []
    if len(questions) < question_count:
        warnings.append(f"the question banks hold {len(questions)} questions; the exam asks {question_count}")
    if issue := answer_position_issue(questions):
        warnings.append(issue)
    reviewed = [b for b in banks if b.review_required]
    return PracticeExam(
        id="practice-exam",
        course_slug=course.slug,
        title=exam_name.strip() or course.title,
        question_count=question_count,
        pass_mark=pass_mark,
        questions=questions,
        learning_outcome_ids=list(dict.fromkeys(q.learning_outcome_id for q in questions)),
        seed=seed,
        warnings=warnings,
        review_required=bool(reviewed),
        review_reason=reviewed[0].review_reason if reviewed else None,
    )


def load_scripts(storage: FileStorage, course_slug: str, lesson_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    """``courses/<slug>/scripts/<lesson_id>.json`` for the lessons that have one."""
    out: dict[str, dict[str, Any]] = {}
    for lesson_id in lesson_ids:
        key = f"courses/{course_slug}/scripts/{lesson_id}.json"
        if storage.exists(key):
            try:
                out[lesson_id] = json.loads(storage.read_bytes(key))
            except ValueError as exc:
                logger.warning("unreadable script %s: %s", key, exc)
    return out


# ------------------------------------------------------------------ helpers


def _clean(text: Any, limit: int = MAX_TEXT) -> str:
    return " ".join(str(text or "").split())[:limit]


def _minify(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def topic_sources(topic_map: TopicMap | None) -> tuple[SourceCitation, ...]:
    if topic_map is None:
        return ()
    return tuple(
        SourceCitation(source_id=s.id, title=s.citation.title or None, url=s.citation.url or None)
        for s in topic_map.sources[:MAX_SOURCES]
    )


def review_reason(topic_map: TopicMap | None) -> str | None:
    if topic_map is None or not topic_map.review_required:
        return None
    return (topic_map.review_reason or "").strip() or f"{topic_map.domain} subject: expert review required"


# ------------------------------------------------------------------ agent


class AssessmentDesigner(SubAgent):
    """Season quizzes, season projects and the capstone, with outcome coverage."""

    name = "assessment_designer"
    role = "assessment"

    def __init__(
        self,
        llm: LLMClient,
        *,
        prompt_version: str = "v1",
        quiz_generator: QuizGenerator | None = None,
        fill_coverage_gaps: bool = True,
    ) -> None:
        super().__init__(llm, prompt_version=prompt_version)
        self.quizzes = quiz_generator or QuizGenerator(llm, prompt_version=prompt_version)
        self.fill_coverage_gaps = fill_coverage_gaps

    # ------------------------------------------------------------ public

    def materials(
        self,
        course: Course,
        lessons: Sequence[Lesson],
        *,
        scripts: Mapping[str, Any] | None = None,
        topic_map: TopicMap | None = None,
    ) -> list[LessonMaterial]:
        scripts = scripts or {}
        sources = topic_sources(topic_map)
        physical = bool(topic_map and topic_map.physical_skill)
        out: list[LessonMaterial] = []
        for lesson in lessons:
            if lesson.id in scripts and scripts[lesson.id] is not None:
                out.append(material_from_script(course, lesson, scripts[lesson.id]))
            else:
                out.append(material_from_lesson(course, lesson, sources=sources, physical_skill=physical))
        return out

    async def design_season(
        self,
        course: Course,
        season_number: int,
        *,
        topic_map: TopicMap | None = None,
        scripts: Mapping[str, Any] | None = None,
        include_lesson_quizzes: bool = False,
        storage: FileStorage | None = None,
        force: bool = False,
    ) -> AssessmentResult:
        """Season quiz + project. With ``storage``, a saved result made from the same
        inputs (:meth:`fingerprint`) is loaded instead of calling the LLM unless ``force``."""
        season = next((s for s in course.seasons if s.number == season_number), None)
        if season is None:
            if season_number == course.total_seasons:
                return await self.design_capstone(
                    course, topic_map=topic_map, scripts=scripts, storage=storage, force=force
                )
            raise AssessmentDesignError(
                f"course {course.slug!r} has seasons 1-{len(course.seasons)} and capstone {course.total_seasons}; "
                f"no season {season_number}"
            )
        fp = self.fingerprint(
            course, season.id, season.model_dump(mode="json"), [les.id for les in season.lessons],
            scripts=scripts, topic_map=topic_map, include_lesson_quizzes=include_lesson_quizzes,
        )
        if not force and (reused := self._reusable(storage, course.slug, season.id, fp)) is not None:
            return reused
        result = await self._design_season(
            course, season, topic_map=topic_map, scripts=scripts,
            include_lesson_quizzes=include_lesson_quizzes, storage=storage,
        )
        self._remember(storage, course.slug, season.id, fp, result)
        return result

    # ------------------------------------------------------------- reuse

    def fingerprint(
        self,
        course: Course,
        scope_id: str,
        scope: Any,
        lesson_ids: Sequence[str],
        *,
        scripts: Mapping[str, Any] | None,
        topic_map: TopicMap | None,
        include_lesson_quizzes: bool = False,
    ) -> str:
        """Scripts of the covered lessons + scope plan + outcomes + research flags + prompt / model."""
        scripts = scripts or {}
        quiz_role = getattr(self.quizzes, "role", None)
        return fingerprint(
            "assessment",
            {
                "course": {"slug": course.slug, "title": course.title, "total_seasons": course.total_seasons},
                "outcomes": [o.model_dump(mode="json") for o in course.learning_outcomes],
                "scope_id": scope_id,
                "scope": scope,
                "scripts": {lid: scripts.get(lid) for lid in lesson_ids},
                "review_reason": review_reason(topic_map),
                "physical_skill": bool(topic_map and topic_map.physical_skill),
                "sources": [s.model_dump(mode="json") for s in topic_sources(topic_map)],
                "include_lesson_quizzes": include_lesson_quizzes,
                "fill_coverage_gaps": self.fill_coverage_gaps,
                "prompt_version": [self.prompt_version, getattr(self.quizzes, "prompt_version", None)],
                "model": [route_model(self.llm, self.role), route_model(self.llm, quiz_role)],
            },
        )

    def _reusable(self, storage: FileStorage | None, slug: str, scope_id: str, fp: str) -> AssessmentResult | None:
        outputs = reusable_outputs(storage, slug, REUSE_STAGE, scope_id, fp)
        if outputs is None or storage is None:
            return None
        try:
            result = load_result(storage, slug, scope_id)
        except (OSError, ValueError) as exc:  # ValidationError is a ValueError
            logger.info("%s/%s: saved assessment unreadable (%s); regenerating", slug, scope_id, exc)
            return None
        result.saved = outputs
        logger.info("%s/%s: assessment inputs unchanged; reused", slug, scope_id)
        return result

    @staticmethod
    def _remember(storage: FileStorage | None, slug: str, scope_id: str, fp: str, result: AssessmentResult) -> None:
        """Record a complete LLM result as reusable; a fallback / missing quiz is retried next run."""
        if storage is None:
            return
        r = result.report
        complete = (
            r.project_source == "llm"
            and (r.kind == "capstone" or result.season_quiz is not None)
            and not any("not generated" in w for w in r.warnings)
        )
        if complete:
            remember(storage, slug, REUSE_STAGE, scope_id, fp, result.saved)
        else:
            forget(storage, slug, REUSE_STAGE, scope_id)

    async def _design_season(
        self,
        course: Course,
        season: Any,
        *,
        topic_map: TopicMap | None,
        scripts: Mapping[str, Any] | None,
        include_lesson_quizzes: bool,
        storage: FileStorage | None,
    ) -> AssessmentResult:
        warnings: list[str] = []
        issues: list[QuizIssue] = []
        reason = review_reason(topic_map)
        descriptions = {o.id: o.description for o in course.learning_outcomes}
        outcome_ids = list(
            dict.fromkeys(
                [*(o for les in season.lessons for o in les.learning_outcome_ids), *season.project.learning_outcome_ids]
            )
        )
        materials = self.materials(course, season.lessons, scripts=scripts, topic_map=topic_map)
        has_code = any(m.has_code for m in materials)

        season_quiz: AssessmentQuiz | None = None
        try:
            result = await self.quizzes.generate_season_quiz(
                materials,
                course_slug=course.slug,
                season_number=season.number,
                season_title=season.title,
                extra_outcomes={o: descriptions.get(o, o) for o in season.project.learning_outcome_ids},
                review_reason=reason,
            )
            season_quiz = result.quiz
            issues += result.issues
            warnings += result.warnings
        except (BudgetExceededError, LLMConfigError, LLMAccountError):
            raise
        except (QuizGenerationError, LLMError) as exc:
            warnings.append(f"{season.id}: season quiz not generated ({exc})")

        lesson_quizzes: list[AssessmentQuiz] = []
        if include_lesson_quizzes:
            for m in materials:
                if not m.outcomes:
                    warnings.append(f"{m.lesson_id}: no learning outcomes, no lesson quiz")
                    continue
                try:
                    r = await self.quizzes.generate_lesson_quiz(m, course_slug=course.slug, review_reason=reason)
                except (BudgetExceededError, LLMConfigError, LLMAccountError):
                    raise
                except (QuizGenerationError, LLMError) as exc:
                    warnings.append(f"{m.lesson_id}: lesson quiz not generated ({exc})")
                    continue
                lesson_quizzes.append(r.quiz)
                issues += r.issues
                warnings += r.warnings

        project, solution, source = await self._project(
            kind="season_project",
            course=course,
            season_number=season.number,
            baseline=season.project,
            lessons=season.lessons,
            outcome_ids=outcome_ids,
            has_code=has_code,
            topic_map=topic_map,
            reason=reason,
            warnings=warnings,
        )
        return self._finish(
            course, season.id, "season", outcome_ids, [*([season_quiz] if season_quiz else []), *lesson_quizzes],
            project, solution, source, issues, warnings, reason, storage,
            season_quiz=season_quiz, lesson_quizzes=lesson_quizzes,
        )

    async def design_capstone(
        self,
        course: Course,
        *,
        topic_map: TopicMap | None = None,
        scripts: Mapping[str, Any] | None = None,
        storage: FileStorage | None = None,
        force: bool = False,
    ) -> AssessmentResult:
        """Capstone spec; reused like :meth:`design_season` (keyed by every lesson's script)."""
        fp = self.fingerprint(
            course, "capstone", course.capstone.model_dump(mode="json"), [les.id for les in course.lessons],
            scripts=scripts, topic_map=topic_map,
        )
        if not force and (reused := self._reusable(storage, course.slug, "capstone", fp)) is not None:
            return reused
        result = await self._design_capstone(course, topic_map=topic_map, scripts=scripts, storage=storage)
        self._remember(storage, course.slug, "capstone", fp, result)
        return result

    async def _design_capstone(
        self,
        course: Course,
        *,
        topic_map: TopicMap | None,
        scripts: Mapping[str, Any] | None,
        storage: FileStorage | None,
    ) -> AssessmentResult:
        warnings: list[str] = []
        reason = review_reason(topic_map)
        cap = course.capstone
        outcome_ids = list(cap.learning_outcome_ids) or [o.id for o in course.learning_outcomes]
        materials = self.materials(course, course.lessons, scripts=scripts, topic_map=topic_map)
        has_code = any(m.has_code for m in materials)
        project, solution, source = await self._project(
            kind="capstone",
            course=course,
            season_number=cap.season_number,
            baseline=cap,
            lessons=course.lessons,
            outcome_ids=outcome_ids,
            has_code=has_code,
            topic_map=topic_map,
            reason=reason,
            warnings=warnings,
            extra_rubric=list(cap.rubric),
        )
        return self._finish(
            course, "capstone", "capstone", outcome_ids, [], project, solution, source, [], warnings, reason, storage
        )

    # ------------------------------------------------------- question bank

    async def design_question_bank(
        self,
        course: Course,
        season_number: int,
        *,
        count: int,
        topic_map: TopicMap | None = None,
        scripts: Mapping[str, Any] | None = None,
        storage: FileStorage | None = None,
        force: bool = False,
    ) -> QuestionBankResult:
        """A season's question bank: ``count`` questions, each tagged with its learning outcome.

        With ``storage``, a bank made from the same inputs is loaded instead of calling the
        LLM, unless ``force``. A failed generation raises (the caller records it).
        """
        season = next((s for s in course.seasons if s.number == season_number), None)
        if season is None:
            raise AssessmentDesignError(f"course {course.slug!r} has no season {season_number}")
        scope_id = f"{season.id}-bank"
        fp = self.fingerprint(
            course, scope_id, {"count": count, "season": season.model_dump(mode="json")},
            [les.id for les in season.lessons], scripts=scripts, topic_map=topic_map,
        )  # fmt: skip
        if not force and (reused := self._reusable_bank(storage, course.slug, season.id, scope_id, fp)) is not None:
            return reused
        reason = review_reason(topic_map)
        materials = self.materials(course, season.lessons, scripts=scripts, topic_map=topic_map)
        questions, warnings = await self.quizzes.generate_question_bank(
            materials, course_slug=course.slug, season_number=season.number, count=count, review_reason=reason,
        )
        outcome_ids = list(dict.fromkeys(o for les in season.lessons for o in les.learning_outcome_ids))
        taught = {q.learning_outcome_id for q in questions}
        if missing := [o for o in outcome_ids if o not in taught]:
            warnings.append(f"{season.id}: outcomes with no question in the bank: {missing}")
        bank = QuestionBank(
            course_slug=course.slug,
            scope_id=season.id,
            questions=questions,
            learning_outcome_ids=outcome_ids,
            review_required=bool(reason),
            review_reason=reason,
        )
        saved = [save_question_bank(storage, bank)] if storage is not None else []
        if storage is not None:
            remember(storage, course.slug, REUSE_STAGE, scope_id, fp, saved)
        return QuestionBankResult(bank=bank, warnings=warnings, saved=saved)

    def _reusable_bank(
        self, storage: FileStorage | None, slug: str, season_id: str, scope_id: str, fp: str
    ) -> QuestionBankResult | None:
        outputs = reusable_outputs(storage, slug, REUSE_STAGE, scope_id, fp)
        if outputs is None or storage is None:
            return None
        try:
            bank = load_question_bank(storage, slug, season_id)
        except (OSError, ValueError) as exc:  # ValidationError is a ValueError
            logger.info("%s/%s: saved question bank unreadable (%s); regenerating", slug, scope_id, exc)
            return None
        logger.info("%s/%s: question bank inputs unchanged; reused", slug, scope_id)
        return QuestionBankResult(bank=bank, saved=outputs, reused=True)

    # ------------------------------------------------------------ project

    def build_project_messages(
        self,
        *,
        kind: str,
        course: Course,
        baseline: Project,
        lessons: Sequence[Lesson],
        outcome_ids: Sequence[str],
        has_code: bool,
        topic_map: TopicMap | None,
        reason: str | None,
    ) -> list[dict[str, Any]]:
        descriptions = {o.id: o.description for o in course.learning_outcomes}
        lesson_data = [
            {
                "id": les.id,
                "title": les.title,
                **({"summary": _clean(les.summary, 300)} if les.summary else {}),
                **({"practice": les.practice.modality} if les.practice else {}),
                "outcomes": list(les.learning_outcome_ids),
            }
            for les in lessons
        ]
        messages = self.new_conversation()
        messages.append(
            {
                "role": "user",
                "content": self.prompt(
                    "project",
                    subject=course.title,
                    kind="capstone project" if kind == "capstone" else "season project",
                    title_hint=baseline.title,
                    brief_hint=_clean(baseline.brief, 600),
                    deliverables_hint=_minify(list(baseline.deliverables)) if baseline.deliverables else "none",
                    review_note=reason or "none",
                    physical_note=PHYSICAL_NOTE if topic_map and topic_map.physical_skill else "not a physical skill",
                    outcomes=_minify([{"id": o, "text": descriptions.get(o, o)} for o in outcome_ids]),
                    lessons=_minify(lesson_data),
                    min_milestones=MIN_CAPSTONE_MILESTONES if kind == "capstone" else 1,
                    solution_rule=(
                        "the lessons use code / terminal work: include `reference_solution` with working code "
                        "or commands that complete the project (it is stored apart from learner files)"
                        if has_code
                        else "none: this subject has no code, set `reference_solution` to null"
                    ),
                ),
            }
        )
        return messages

    async def _project(
        self,
        *,
        kind: Literal["season_project", "capstone"],
        course: Course,
        season_number: int,
        baseline: Project,
        lessons: Sequence[Lesson],
        outcome_ids: Sequence[str],
        has_code: bool,
        topic_map: TopicMap | None,
        reason: str | None,
        warnings: list[str],
        extra_rubric: Sequence[str] = (),
    ) -> tuple[ProjectSpec, ReferenceSolution | None, Literal["llm", "fallback"]]:
        pid = "capstone" if kind == "capstone" else f"s{season_number:02d}-project"
        draft: ProjectDraft | None = None
        try:
            draft, _ = await self.llm.complete_json(
                self.build_project_messages(
                    kind=kind, course=course, baseline=baseline, lessons=lessons, outcome_ids=outcome_ids,
                    has_code=has_code, topic_map=topic_map, reason=reason,
                ),
                ProjectDraft,
                role=self.role,
            )
        except (BudgetExceededError, LLMConfigError, LLMAccountError):
            raise
        except LLMError as exc:
            warnings.append(f"{pid}: project draft unusable ({exc}); using the planned project")

        modality = self._modality(lessons)
        common = {
            "id": pid,
            "kind": kind,
            "course_slug": course.slug,
            "season_number": season_number,
            "learning_outcome_ids": list(outcome_ids),
            "practice_modality": modality,
            "review_required": bool(reason),
            "review_reason": reason,
        }
        if draft is not None:
            try:
                spec = self._from_draft(draft, common, baseline, outcome_ids, warnings)
                solution = self._solution(draft, spec, has_code, warnings)
                if solution is not None:
                    spec = spec.model_copy(update={"has_reference_solution": True})
                return spec, solution, "llm"
            except (_Rejected, ValidationError) as exc:
                msg = exc.errors()[0].get("msg") if isinstance(exc, ValidationError) else str(exc)
                warnings.append(f"{pid}: project draft rejected ({msg}); using the planned project")
        if has_code:
            warnings.append(f"{pid}: no reference solution (fallback project)")
        return self._fallback(common, course, baseline, lessons, outcome_ids, extra_rubric, topic_map), None, "fallback"

    @staticmethod
    def _modality(lessons: Sequence[Lesson]) -> str:
        modalities = [les.practice.modality for les in lessons if les.practice is not None]
        hands_on = [m for m in modalities if m not in ("none", "quiz_only")]
        if not hands_on:
            return "none"
        return max(dict.fromkeys(hands_on), key=hands_on.count)

    def _from_draft(
        self,
        draft: ProjectDraft,
        common: dict[str, Any],
        baseline: Project,
        outcome_ids: Sequence[str],
        warnings: list[str],
    ) -> ProjectSpec:
        known = set(outcome_ids)
        pid = common["id"]

        def keep(ids: Sequence[str], where: str) -> list[str]:
            out = []
            for o in ids:
                o = o.strip()
                if o in known:
                    out.append(o)
                else:
                    warnings.append(f"{pid}: dropped unknown outcome {o!r} from {where}")
            return list(dict.fromkeys(out))

        milestones = [
            Milestone(
                id=f"m{n}",
                title=_clean(m.title, 200),
                description=_clean(m.description) or _clean(m.title, 200),
                learning_outcome_ids=keep(m.learning_outcome_ids, f"milestone {n}"),
            )
            for n, m in enumerate((m for m in draft.milestones if _clean(m.title)), 1)
        ]
        rubric: list[RubricCriterion] = []
        for n, r in enumerate(draft.rubric[:MAX_RUBRIC], 1):
            if not _clean(r.criterion):
                continue
            outcome = keep([r.learning_outcome_id], f"rubric {n}") if r.learning_outcome_id else []
            rubric.append(
                RubricCriterion(
                    criterion=_clean(r.criterion, 300),
                    points=min(max(int(r.points or 1), 1), 10),
                    keywords=[k for k in (_clean(x, 60) for x in r.keywords) if k],
                    learning_outcome_id=outcome[0] if outcome else None,
                )
            )
        minimum = MIN_CAPSTONE_MILESTONES if common["kind"] == "capstone" else 1
        if len(milestones) < minimum:
            raise _Rejected(f"{len(milestones)} milestones (need {minimum})")
        if len(rubric) < 2:
            raise _Rejected(f"{len(rubric)} rubric criteria (need 2)")
        deliverables = [d for d in (_clean(x, 300) for x in draft.deliverables) if d] or list(baseline.deliverables)
        return ProjectSpec(
            **common,
            title=_clean(draft.title, 200) or baseline.title,
            brief=_clean(draft.brief, 4000) or baseline.brief,
            milestones=milestones,
            deliverables=deliverables or [f"Your completed {baseline.title}"],
            rubric=rubric,
        )

    def _solution(
        self, draft: ProjectDraft, spec: ProjectSpec, has_code: bool, warnings: list[str]
    ) -> ReferenceSolution | None:
        s = draft.reference_solution
        code = (s.code if s else "").replace("\r\n", "\n").strip("\n")
        if not has_code:
            if code.strip():
                warnings.append(f"{spec.id}: ignored a reference solution for a project without code")
            return None
        if not code.strip():
            warnings.append(f"{spec.id}: the draft has no reference solution")
            return None
        return ReferenceSolution(
            id=f"{spec.id}-solution",
            course_slug=spec.course_slug,
            for_item=spec.id,
            language=re.sub(r"[^A-Za-z0-9_+#.-]", "", s.language if s else "")[:32],
            code=code,
            explanation=_clean(s.explanation if s else ""),
        )

    def _fallback(
        self,
        common: dict[str, Any],
        course: Course,
        baseline: Project,
        lessons: Sequence[Lesson],
        outcome_ids: Sequence[str],
        extra_rubric: Sequence[str],
        topic_map: TopicMap | None,
    ) -> ProjectSpec:
        """Deterministic spec from the planned project: one rubric criterion per outcome."""
        descriptions = {o.id: o.description for o in course.learning_outcomes}
        if common["kind"] == "capstone":
            milestones = [
                Milestone(id="m1", title="Plan", description=f"Plan your approach to: {baseline.title}."),
                Milestone(
                    id="m2", title="Build", description=_clean(baseline.brief), learning_outcome_ids=list(outcome_ids)
                ),
                Milestone(id="m3", title="Review and present", description="Check your work against the rubric and present it."),
            ]
        else:
            milestones = [
                Milestone(
                    id=f"m{n}",
                    title=f"Apply: {les.title}"[:200],
                    description=_clean(les.practice.task if les.practice and les.practice.task else les.summary)
                    or les.title,
                    learning_outcome_ids=[o for o in les.learning_outcome_ids if o in outcome_ids],
                )
                for n, les in enumerate(lessons, 1)
            ]
        rubric = [
            RubricCriterion(criterion=f"Demonstrates: {descriptions.get(o, o)}"[:300], points=2, learning_outcome_id=o)
            for o in outcome_ids
        ] + [RubricCriterion(criterion=_clean(r, 300)) for r in extra_rubric if _clean(r)]
        if len(rubric) < 2:
            rubric.append(RubricCriterion(criterion="Submission is complete and clearly explained"))
        brief = baseline.brief
        if topic_map and topic_map.physical_skill:
            brief = f"{brief} {PHYSICAL_NOTE}"
        return ProjectSpec(
            **common,
            title=baseline.title,
            brief=brief,
            milestones=milestones,
            deliverables=list(baseline.deliverables) or [f"Your completed {baseline.title}"],
            rubric=rubric,
        )

    # ------------------------------------------------------------ finish

    def _finish(
        self,
        course: Course,
        scope_id: str,
        kind: Literal["season", "capstone"],
        outcome_ids: Sequence[str],
        quizzes: Sequence[AssessmentQuiz],
        project: ProjectSpec,
        solution: ReferenceSolution | None,
        source: Literal["llm", "fallback"],
        issues: list[QuizIssue],
        warnings: list[str],
        reason: str | None,
        storage: FileStorage | None,
        *,
        season_quiz: AssessmentQuiz | None = None,
        lesson_quizzes: Sequence[AssessmentQuiz] = (),
    ) -> AssessmentResult:
        before = coverage_report(outcome_ids, quizzes, [project])
        gaps: list[str] = []
        if before.uncovered:
            warnings.append(f"{scope_id}: outcomes not assessed by any question or project item: {before.uncovered}")
            if self.fill_coverage_gaps:
                descriptions = {o.id: o.description for o in course.learning_outcomes}
                added = [
                    RubricCriterion(
                        criterion=f"Demonstrates: {descriptions.get(o, o)}"[:300], points=2, learning_outcome_id=o
                    )
                    for o in before.uncovered
                ]
                project = ProjectSpec.model_validate({**project.model_dump(), "rubric": [*project.rubric, *added]})
                gaps = [f"{project.id}/rubric-{len(project.rubric) - len(added) + i}: {o}" for i, o in enumerate(before.uncovered, 1)]
        coverage = coverage_report(outcome_ids, quizzes, [project]) if gaps else before
        report = AssessmentReport(
            course_slug=course.slug,
            scope_id=scope_id,
            kind=kind,
            outcome_ids=list(outcome_ids),
            coverage=coverage,
            uncovered_before_fill=list(before.uncovered),
            gaps_filled=gaps,
            quiz_ids=[q.id for q in quizzes],
            project_id=project.id,
            project_source=source,
            has_reference_solution=solution is not None,
            quiz_issues=issues,
            warnings=warnings,
            review_required=bool(reason),
            review_reason=reason,
        )
        result = AssessmentResult(
            report=report,
            project=project,
            season_quiz=season_quiz,
            lesson_quizzes=list(lesson_quizzes),
            solutions=[solution] if solution else [],
        )
        if storage is not None:
            result.saved = save_result(storage, result)
        return result


# ------------------------------------------------------------------ CLI


def _render(result: AssessmentResult, course_source: str) -> str:
    r = result.report
    out = [f"{r.scope_id} ({r.kind}) for {r.course_slug}", f"course: {course_source}"]
    for q in result.quizzes:
        types = sorted({x.type for x in q.questions})
        out.append(f"  quiz {q.id}: {len(q.questions)} questions, pass {q.pass_threshold:g} ({', '.join(types)})")
    p = result.project
    out.append(
        f"  project {p.id} [{r.project_source}]: {len(p.milestones)} milestones, {len(p.rubric)} rubric criteria"
        f"{', reference solution' if r.has_reference_solution else ''}"
    )
    out.append(f"  coverage: {len(r.outcome_ids) - len(r.coverage.uncovered)}/{len(r.outcome_ids)} outcomes")
    if r.uncovered_before_fill:
        out.append(f"  uncovered before fill: {', '.join(r.uncovered_before_fill)}")
    if r.review_required:
        out.append(f"  REVIEW REQUIRED: {r.review_reason}")
    if r.quiz_issues:
        out += ["", "Quiz issues:"] + [f"  - [{i.severity}] {i.message}" for i in r.quiz_issues]
    if r.warnings:
        out += ["", "Warnings:"] + [f"  - {w}" for w in r.warnings]
    if result.saved:
        out += ["", "Saved:"] + [f"  {k}" for k in result.saved]
    return "\n".join(out)


async def _run(args: argparse.Namespace) -> tuple[AssessmentResult, str]:
    from ddi_ai.agents.scriptwriter import LexicalResearchRetriever, load_course
    from ddi_ai.config.loader import load_config
    from ddi_ai.storage.files import get_storage

    storage = get_storage()
    _, topic_map, _ = LexicalResearchRetriever.from_storage(storage, args.latest)
    course, course_source = load_course(storage, args.latest, topic_map)
    scripts = load_scripts(storage, course.slug, [les.id for les in course.lessons])
    designer = AssessmentDesigner(LLMClient(load_config(args.profile)))
    target = None if args.no_save else storage
    if args.capstone:
        result = await designer.design_capstone(course, topic_map=topic_map, scripts=scripts, storage=target)
    else:
        result = await designer.design_season(
            course, args.season, topic_map=topic_map, scripts=scripts,
            include_lesson_quizzes=args.lesson_quizzes, storage=target,
        )
    return result, course_source


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Design a season's quiz + project, or the capstone.")
    parser.add_argument("--latest", metavar="SLUG", required=True, help="newest research/<slug>/*/topic_map.json")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--season", type=int, help="season number (the last number is the capstone)")
    group.add_argument("--capstone", action="store_true", help="design the capstone")
    parser.add_argument("--lesson-quizzes", action="store_true", help="also write a quiz per lesson")
    parser.add_argument("--profile", choices=["dev", "test", "prod"], default=None)
    parser.add_argument("--no-save", action="store_true", help="do not write courses/<slug>/quizzes|assessments")
    parser.add_argument("--json", action="store_true", help="print the report JSON")
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    from ddi_ai.agents.scriptwriter import ScriptwriterError
    from ddi_ai.curriculum.engine import CurriculumError

    try:
        result, course_source = asyncio.run(_run(args))
    except LLMConfigError as exc:
        print(f"LLM configuration error: {exc}", file=sys.stderr)
        return 2
    except (AssessmentDesignError, ScriptwriterError, CurriculumError, ValidationError, OSError, LLMError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(result.report.to_json() if args.json else _render(result, course_source))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "AssessmentDesignError",
    "AssessmentDesigner",
    "AssessmentReport",
    "AssessmentResult",
    "MilestoneDraft",
    "ProjectDraft",
    "QuestionBankResult",
    "SolutionDraft",
    "assessments_prefix",
    "build_practice_exam",
    "load_question_bank",
    "load_result",
    "load_scripts",
    "practice_exam_key",
    "project_key",
    "question_bank_key",
    "report_key",
    "review_reason",
    "save_practice_exam",
    "save_result",
    "select_exam_questions",
    "solution_key",
    "topic_sources",
]
