"""Assessment models: questions, quizzes, projects, capstones (task 22; Req 3.2, 3.5, 5.11).

* :class:`Question` enforces the per-question rules: single-choice questions have
  exactly one correct option, options are never duplicated (case/space
  insensitive), ordering answers are a permutation of the items, short answers
  carry a rubric, and every question has an explanation, a learning outcome, a
  difficulty and a source citation.
* :class:`AssessmentQuiz` enforces the quiz sizes: lesson quizzes 5-8 questions,
  season quizzes exactly 10 questions with an 80% pass threshold.
* :class:`ProjectSpec` is a season project or the capstone (brief, milestones,
  deliverables, rubric). Reference solutions are :class:`ReferenceSolution`
  documents stored apart from learner-facing files (see the Assessment Designer).
* :func:`coverage_report` maps outcomes to the questions and project items that
  assess them and lists the uncovered ones (Req 3.5 / 18.2).

Softer quiz checks (answer-position balance, outcome coverage, code-question
rules) live in :func:`ddi_ai.assessment.quiz_generator.validate_quiz`.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Literal

from pydantic import Field, model_validator

from ddi_ai.models.base import DomainModel, Identifier, NonEmptyStr, find_duplicates
from ddi_ai.models.practice import PracticeModality

QuestionType = Literal["multiple_choice", "true_false", "code_output", "ordering", "short_answer"]
SelectMode = Literal["single", "multiple"]
QuestionDifficulty = Literal["easy", "medium", "hard"]
QuizKind = Literal["lesson", "season"]
ProjectKind = Literal["season_project", "capstone"]

# Questions answered by picking option ids.
CHOICE_TYPES = frozenset({"multiple_choice", "true_false", "code_output"})
# Single-answer questions whose correct option position is balanced across a quiz.
BALANCED_TYPES = frozenset({"multiple_choice", "code_output"})

LESSON_QUIZ_MIN_QUESTIONS = 5
LESSON_QUIZ_MAX_QUESTIONS = 8
LESSON_PASS_THRESHOLD = 0.7  # same default as ddi_ai.models.course.Quiz
SEASON_QUIZ_QUESTIONS = 10  # Req 3.2 / design.md "quiz": 10 questions
SEASON_PASS_THRESHOLD = 0.8  # Req 3.2 / design.md "pass_threshold": 0.8
MIN_CODE_QUESTIONS = 1  # per lesson quiz, only when the lesson has code/terminal samples
MAX_CODE_QUESTIONS = 2
MIN_CHOICE_OPTIONS = 3
MAX_CHOICE_OPTIONS = 6
MIN_ORDER_ITEMS = 2
MAX_ORDER_ITEMS = 8
TRUE_FALSE_TEXTS = ("True", "False")
MIN_PROJECT_RUBRIC = 2
MIN_CAPSTONE_MILESTONES = 2

_LESSON_ID = r"^s\d{2}e\d{2}$"
_SCOPE_ID = r"^s\d{2}(e\d{2})?$"
_SLUG = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"


def normalize_text(text: str) -> str:
    """Casefolded text with collapsed whitespace (duplicate checks, keyword scoring)."""
    return " ".join(text.split()).casefold()


# --------------------------------------------------------------------- pieces


class Option(DomainModel):
    id: Identifier  # "a", "b", ... stable: shuffling reorders options, never renames them
    text: NonEmptyStr


class CodeSnippet(DomainModel):
    code: NonEmptyStr
    language: str = Field(default="", max_length=32, pattern=r"^[A-Za-z0-9_+#.-]*$")


class SourceCitation(DomainModel):
    """Where a question's answer is taught: the lesson (and section) and/or a research source."""

    lesson_id: str | None = Field(default=None, pattern=_LESSON_ID)
    section: str | None = Field(default=None, max_length=200)  # script section or concept heading
    source_id: str | None = Field(default=None, pattern=r"^S[1-9][0-9]*$")  # TopicMap source id
    title: str | None = None
    url: str | None = None

    @model_validator(mode="after")
    def _has_reference(self) -> SourceCitation:
        if not (self.lesson_id or self.source_id or self.url):
            raise ValueError("a source citation needs a lesson_id, source_id or url")
        return self


class RubricCriterion(DomainModel):
    """One graded criterion. ``keywords`` drive the deterministic first-pass scorer."""

    criterion: NonEmptyStr
    points: int = Field(default=1, ge=1, le=10)
    keywords: list[NonEmptyStr] = Field(default_factory=list)
    learning_outcome_id: Identifier | None = None


# ------------------------------------------------------------------ questions


class Question(DomainModel):
    id: Identifier
    type: QuestionType
    select: SelectMode = "single"  # multiple_choice only may be "multiple"
    stem: NonEmptyStr
    code: CodeSnippet | None = None  # required for code_output; optional context otherwise
    options: list[Option] = Field(default_factory=list)  # choices, or the items to order
    correct_option_ids: list[Identifier] = Field(default_factory=list)  # choice types
    correct_order: list[Identifier] = Field(default_factory=list)  # ordering
    rubric: list[RubricCriterion] = Field(default_factory=list)  # short_answer
    reference_answer: str | None = None  # short_answer model answer
    explanation: NonEmptyStr
    learning_outcome_id: Identifier
    difficulty: QuestionDifficulty = "medium"
    source: SourceCitation
    points: int = Field(default=1, ge=1, le=10)

    @model_validator(mode="after")
    def _rules(self) -> Question:
        qid = self.id
        ids = [o.id for o in self.options]
        if dupes := find_duplicates(ids):
            raise ValueError(f"question {qid!r}: duplicate option ids {dupes}")
        if dupes := find_duplicates([normalize_text(o.text) for o in self.options]):
            raise ValueError(f"question {qid!r}: duplicate options {dupes}")
        if self.select == "multiple" and self.type != "multiple_choice":
            raise ValueError(f"question {qid!r}: only multiple_choice questions can select multiple options")

        if self.type in CHOICE_TYPES:
            if self.correct_order or self.rubric:
                raise ValueError(f"question {qid!r}: choice questions use correct_option_ids only")
            if self.type == "true_false":
                if sorted(normalize_text(o.text) for o in self.options) != ["false", "true"]:
                    raise ValueError(f"true_false question {qid!r} needs exactly the options True and False")
            elif not MIN_CHOICE_OPTIONS <= len(self.options) <= MAX_CHOICE_OPTIONS:
                raise ValueError(
                    f"{self.type} question {qid!r} needs {MIN_CHOICE_OPTIONS}-{MAX_CHOICE_OPTIONS} options, "
                    f"got {len(self.options)}"
                )
            if self.type == "code_output" and self.code is None:
                raise ValueError(f"code_output question {qid!r} needs the code to predict")
            if dupes := find_duplicates(self.correct_option_ids):
                raise ValueError(f"question {qid!r}: duplicate correct options {dupes}")
            unknown = [c for c in self.correct_option_ids if c not in ids]
            if unknown:
                raise ValueError(f"question {qid!r}: correct options {unknown} are not options")
            if self.select == "single":
                if len(self.correct_option_ids) != 1:
                    raise ValueError(
                        f"single-choice question {qid!r} must have exactly one correct option, "
                        f"got {len(self.correct_option_ids)}"
                    )
            elif not 1 <= len(self.correct_option_ids) < len(self.options):
                raise ValueError(
                    f"multi-select question {qid!r} needs at least one correct and one incorrect option"
                )
        elif self.type == "ordering":
            if self.correct_option_ids or self.rubric:
                raise ValueError(f"ordering question {qid!r} uses correct_order only")
            if not MIN_ORDER_ITEMS <= len(self.options) <= MAX_ORDER_ITEMS:
                raise ValueError(f"ordering question {qid!r} needs {MIN_ORDER_ITEMS}-{MAX_ORDER_ITEMS} items")
            if len(self.correct_order) != len(ids) or set(self.correct_order) != set(ids):
                raise ValueError(f"ordering question {qid!r}: correct_order must list every item exactly once")
        else:  # short_answer
            if self.options or self.correct_option_ids or self.correct_order:
                raise ValueError(f"short_answer question {qid!r} has no options")
            if not self.rubric:
                raise ValueError(f"short_answer question {qid!r} needs a rubric")
        return self

    @property
    def correct_positions(self) -> list[int]:
        """0-based display positions of the correct options (choice types)."""
        wanted = set(self.correct_option_ids)
        return [i for i, o in enumerate(self.options) if o.id in wanted]

    @property
    def is_balanced_single_choice(self) -> bool:
        return self.type in BALANCED_TYPES and self.select == "single"


# --------------------------------------------------------------------- quizzes


class AssessmentQuiz(DomainModel):
    """A lesson or season quiz, stored as ``courses/<slug>/quizzes/<id>.json``."""

    id: Identifier  # "s01e03-quiz" / "s01-quiz"
    kind: QuizKind
    course_slug: str = Field(pattern=_SLUG, max_length=255)
    scope_id: str = Field(pattern=_SCOPE_ID)  # lesson id or season id ("s01")
    title: NonEmptyStr
    questions: list[Question] = Field(min_length=1)
    pass_threshold: float = Field(ge=0.0, le=1.0)
    seed: int = Field(ge=0)  # shuffle / position-balance seed (reproducible)
    learning_outcome_ids: list[Identifier] = Field(default_factory=list)  # outcomes this quiz must assess
    review_required: bool = False
    review_reason: str | None = None

    @model_validator(mode="after")
    def _structure(self) -> AssessmentQuiz:
        if dupes := find_duplicates([q.id for q in self.questions]):
            raise ValueError(f"quiz {self.id!r}: duplicate question ids {dupes}")
        n = len(self.questions)
        is_lesson_scope = "e" in self.scope_id
        if self.kind == "lesson":
            if not is_lesson_scope:
                raise ValueError(f"lesson quiz {self.id!r} needs a lesson scope id, got {self.scope_id!r}")
            if not LESSON_QUIZ_MIN_QUESTIONS <= n <= LESSON_QUIZ_MAX_QUESTIONS:
                raise ValueError(
                    f"lesson quiz {self.id!r} needs {LESSON_QUIZ_MIN_QUESTIONS}-{LESSON_QUIZ_MAX_QUESTIONS} "
                    f"questions, got {n}"
                )
        else:
            if is_lesson_scope:
                raise ValueError(f"season quiz {self.id!r} needs a season scope id, got {self.scope_id!r}")
            if n != SEASON_QUIZ_QUESTIONS:
                raise ValueError(f"season quiz {self.id!r} needs {SEASON_QUIZ_QUESTIONS} questions, got {n}")
            if abs(self.pass_threshold - SEASON_PASS_THRESHOLD) > 1e-9:
                raise ValueError(f"season quiz {self.id!r} pass threshold must be {SEASON_PASS_THRESHOLD}")
        if self.review_required and not (self.review_reason or "").strip():
            raise ValueError(f"quiz {self.id!r}: review_reason is required when review_required is true")
        return self

    def question(self, question_id: str) -> Question | None:
        return next((q for q in self.questions if q.id == question_id), None)


# -------------------------------------------------------------------- projects


class Milestone(DomainModel):
    id: Identifier  # "m1", "m2", ...
    title: NonEmptyStr
    description: NonEmptyStr
    learning_outcome_ids: list[Identifier] = Field(default_factory=list)


class ProjectSpec(DomainModel):
    """Season project or capstone spec (learner-facing: never holds a solution)."""

    id: Identifier  # "s01-project" / "capstone"
    kind: ProjectKind
    course_slug: str = Field(pattern=_SLUG, max_length=255)
    season_number: int = Field(ge=1, le=12)
    title: NonEmptyStr
    brief: NonEmptyStr
    milestones: list[Milestone] = Field(min_length=1)
    deliverables: list[NonEmptyStr] = Field(min_length=1)
    rubric: list[RubricCriterion] = Field(min_length=MIN_PROJECT_RUBRIC)
    learning_outcome_ids: list[Identifier] = Field(default_factory=list)
    practice_modality: PracticeModality = "none"
    has_reference_solution: bool = False  # the solution lives in courses/<slug>/assessments/solutions/
    review_required: bool = False
    review_reason: str | None = None

    @model_validator(mode="after")
    def _structure(self) -> ProjectSpec:
        if dupes := find_duplicates([m.id for m in self.milestones]):
            raise ValueError(f"project {self.id!r}: duplicate milestone ids {dupes}")
        if self.kind == "capstone" and len(self.milestones) < MIN_CAPSTONE_MILESTONES:
            raise ValueError(f"capstone {self.id!r} needs at least {MIN_CAPSTONE_MILESTONES} milestones")
        if self.review_required and not (self.review_reason or "").strip():
            raise ValueError(f"project {self.id!r}: review_reason is required when review_required is true")
        return self

    def outcome_items(self) -> list[tuple[str, str]]:
        """``(item ref, outcome id)`` for every milestone and rubric criterion that assesses an outcome."""
        items: list[tuple[str, str]] = []
        for m in self.milestones:
            items += [(f"{self.id}/{m.id}", o) for o in m.learning_outcome_ids]
        for i, c in enumerate(self.rubric, start=1):
            if c.learning_outcome_id:
                items.append((f"{self.id}/rubric-{i}", c.learning_outcome_id))
        return items


class ReferenceSolution(DomainModel):
    """Instructor-only solution for a code exercise or project (never learner-facing)."""

    id: Identifier  # "s01e03-solution" / "s01-project-solution"
    course_slug: str = Field(pattern=_SLUG, max_length=255)
    for_item: NonEmptyStr  # lesson id or project id
    language: str = Field(default="", max_length=32, pattern=r"^[A-Za-z0-9_+#.-]*$")
    code: NonEmptyStr
    explanation: str = ""


# ------------------------------------------------------------ certification


class QuestionBank(DomainModel):
    """One season's question bank, ``courses/<slug>/assessments/question-bank-<season>.json``.

    Every question carries its learning outcome (``learning_outcome_id``) and source citation.
    """

    course_slug: str = Field(pattern=_SLUG, max_length=255)
    scope_id: str = Field(pattern=r"^s\d{2}$")  # season id
    questions: list[Question] = Field(min_length=1)
    learning_outcome_ids: list[Identifier] = Field(default_factory=list)  # outcomes the season teaches
    review_required: bool = False
    review_reason: str | None = None

    @model_validator(mode="after")
    def _structure(self) -> QuestionBank:
        if dupes := find_duplicates([q.id for q in self.questions]):
            raise ValueError(f"question bank {self.scope_id!r}: duplicate question ids {dupes}")
        if self.review_required and not (self.review_reason or "").strip():
            raise ValueError(f"question bank {self.scope_id!r}: review_reason is required when review_required is true")
        return self


class PracticeExam(DomainModel):
    """The certification practice exam, ``courses/<slug>/assessments/practice_exam.json``.

    Drawn from the season question banks. ``pass_mark`` is the share of points needed to pass.
    The exam has no time limit.
    """

    id: Identifier  # "practice-exam"
    course_slug: str = Field(pattern=_SLUG, max_length=255)
    title: NonEmptyStr  # certification.exam_name, else the course title
    question_count: int = Field(ge=1, le=200)  # configured size; questions may be fewer (see warnings)
    pass_mark: float = Field(gt=0.0, le=1.0)
    questions: list[Question] = Field(min_length=1)
    learning_outcome_ids: list[Identifier] = Field(default_factory=list)
    seed: int = Field(ge=0)
    warnings: list[str] = Field(default_factory=list)
    review_required: bool = False
    review_reason: str | None = None

    @model_validator(mode="after")
    def _structure(self) -> PracticeExam:
        if dupes := find_duplicates([q.id for q in self.questions]):
            raise ValueError(f"practice exam {self.id!r}: duplicate question ids {dupes}")
        if len(self.questions) > self.question_count:
            raise ValueError(f"practice exam {self.id!r} has {len(self.questions)} questions, more than {self.question_count}")
        if self.review_required and not (self.review_reason or "").strip():
            raise ValueError(f"practice exam {self.id!r}: review_reason is required when review_required is true")
        return self


# -------------------------------------------------------------------- coverage


class OutcomeCoverageRow(DomainModel):
    outcome_id: Identifier
    question_ids: list[str] = Field(default_factory=list)  # "<quiz id>/<question id>"
    project_items: list[str] = Field(default_factory=list)  # "<project id>/<milestone or rubric-N>"

    @property
    def covered(self) -> bool:
        return bool(self.question_ids or self.project_items)


class CoverageReport(DomainModel):
    rows: list[OutcomeCoverageRow] = Field(default_factory=list)
    uncovered: list[Identifier] = Field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.uncovered


def coverage_report(
    outcome_ids: Iterable[str],
    quizzes: Sequence[AssessmentQuiz] = (),
    projects: Sequence[ProjectSpec] = (),
) -> CoverageReport:
    """Every outcome must be assessed by at least one question or project item.

    A project's ``learning_outcome_ids`` declaration alone does not count: a
    milestone or rubric criterion has to name the outcome.
    """
    rows: list[OutcomeCoverageRow] = []
    for outcome in dict.fromkeys(outcome_ids):
        questions = [f"{z.id}/{q.id}" for z in quizzes for q in z.questions if q.learning_outcome_id == outcome]
        items = [ref for p in projects for ref, o in p.outcome_items() if o == outcome]
        rows.append(OutcomeCoverageRow(outcome_id=outcome, question_ids=questions, project_items=items))
    return CoverageReport(rows=rows, uncovered=[r.outcome_id for r in rows if not r.covered])


__all__ = [
    "BALANCED_TYPES",
    "CHOICE_TYPES",
    "LESSON_PASS_THRESHOLD",
    "LESSON_QUIZ_MAX_QUESTIONS",
    "LESSON_QUIZ_MIN_QUESTIONS",
    "MAX_CHOICE_OPTIONS",
    "MAX_CODE_QUESTIONS",
    "MAX_ORDER_ITEMS",
    "MIN_CHOICE_OPTIONS",
    "MIN_CODE_QUESTIONS",
    "SEASON_PASS_THRESHOLD",
    "SEASON_QUIZ_QUESTIONS",
    "TRUE_FALSE_TEXTS",
    "AssessmentQuiz",
    "CodeSnippet",
    "CoverageReport",
    "Milestone",
    "Option",
    "OutcomeCoverageRow",
    "PracticeExam",
    "ProjectSpec",
    "Question",
    "QuestionBank",
    "QuestionDifficulty",
    "QuestionType",
    "QuizKind",
    "ReferenceSolution",
    "RubricCriterion",
    "SourceCitation",
    "coverage_report",
    "normalize_text",
]
