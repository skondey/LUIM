"""Quiz generation, validation, deterministic shuffling and scoring (task 22.1; Req 3.2, 3.5).

Works for any subject. Questions come from the lesson material only (script
context: concept points, demo steps, practice task, code samples):

* **Lesson quizzes**: 5-8 questions. ``code_output`` questions are allowed only
  when the lesson shows code or terminal work (code samples, or a terminal/code
  sandbox practice); then the quiz carries 1-2 of them. A law, beekeeping or
  history lesson gets scenario / application questions instead.
* **Season quizzes**: exactly 10 questions over the season's lessons, pass
  threshold 0.8.

Flow (:class:`QuizGenerator`): one ``complete_json`` call returns a lenient
:class:`QuizDraft`; each draft question is converted in code into a strict
:class:`~ddi_ai.assessment.models.Question` (invalid ones are dropped with a
warning). Selection takes one question per learning outcome first, then fills
up to the size limit. If the quiz is short, misses an outcome or (lesson with
code) has no code question, one top-up call asks for the missing questions.
Options are then shuffled with a seed (:func:`arrange_questions`) so the correct
answer position is balanced and the result is reproducible. Finally
:func:`validate_quiz` reports any remaining issue (position balance, outcome
coverage, code-question rules, duplicate stems).

:func:`score_quiz` is deterministic: choice and ordering questions are
all-or-nothing; short answers get partial credit from rubric keywords and are
flagged ``needs_review`` for a human / LLM grader.

Quizzes are stored as ``courses/<slug>/quizzes/<id>.json`` (:func:`save_quiz`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from ddi_ai.agents.base import SubAgent
from ddi_ai.assessment.models import (
    CHOICE_TYPES,
    LESSON_PASS_THRESHOLD,
    LESSON_QUIZ_MAX_QUESTIONS,
    LESSON_QUIZ_MIN_QUESTIONS,
    MAX_CHOICE_OPTIONS,
    MAX_CODE_QUESTIONS,
    MIN_CODE_QUESTIONS,
    SEASON_PASS_THRESHOLD,
    SEASON_QUIZ_QUESTIONS,
    TRUE_FALSE_TEXTS,
    AssessmentQuiz,
    CodeSnippet,
    Option,
    Question,
    RubricCriterion,
    SourceCitation,
    normalize_text,
)
from ddi_ai.llm.client import LLMClient
from ddi_ai.llm.errors import LLMStructuredOutputError
from ddi_ai.models.base import DomainModel
from ddi_ai.models.course import Course, Lesson, Quiz as CourseQuiz, QuizQuestion
from ddi_ai.storage.files import FileStorage
from ddi_ai.templates.lesson_scripts import CodeSample, ConceptPoint, LessonScriptContext

logger = logging.getLogger(__name__)

# Practice modalities that put the learner at a terminal or code editor.
CODE_MODALITIES = frozenset({"terminal_sandbox", "code_sandbox"})
QUIZ_DIR = "quizzes"
MAX_TEXT_CHARS = 600
MAX_CODE_CHARS = 1200
MAX_SECTION_CHARS = 200
LESSON_QUIZ_TARGET = 6  # questions requested per lesson quiz (5-8 allowed)
TOPUP_SPARE = 2  # extra questions requested in the top-up call
BALANCE_MAX_SHARE = 0.5  # no single position may hold more than half of the answers
BALANCE_MIN_QUESTIONS = 3
_OPTION_IDS = "abcdefgh"


class QuizGenerationError(Exception):
    """The model did not produce enough valid questions for a quiz."""


# ------------------------------------------------------------ LLM-facing drafts
# Lenient on purpose: values are checked when converted, so one bad question
# costs one question, not the whole quiz.


def _as_list(value: Any) -> Any:
    if value is None:
        return []
    if isinstance(value, (str, int, float, bool)):
        return [str(value)]
    if isinstance(value, list):
        return [str(v) if isinstance(v, (int, float, bool)) else v for v in value]
    return value


def _drop_nulls(data: Any) -> Any:
    """``null`` from the model means "use the default"."""
    return {k: v for k, v in data.items() if v is not None} if isinstance(data, dict) else data


class RubricDraft(BaseModel):
    criterion: str = ""
    points: int = 1
    keywords: list[str] = Field(default_factory=list)
    learning_outcome_id: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _nulls(cls, data: Any) -> Any:
        return _drop_nulls(data)

    @field_validator("keywords", mode="before")
    @classmethod
    def _keyword_list(cls, value: Any) -> Any:
        return _as_list(value)


class QuestionDraft(BaseModel):
    type: str = "multiple_choice"
    select: str = "single"
    stem: str = ""
    code: str | None = None
    code_language: str | None = None
    options: list[str] = Field(default_factory=list)  # ordering: items in the CORRECT order
    correct: list[str] = Field(default_factory=list)  # correct option text(s)
    rubric: list[RubricDraft] = Field(default_factory=list)
    reference_answer: str | None = None
    explanation: str = ""
    learning_outcome_id: str = ""
    difficulty: str = "medium"
    lesson_id: str | None = None
    section: str | None = None
    source_id: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _nulls(cls, data: Any) -> Any:
        return _drop_nulls(data)

    @field_validator("options", "correct", mode="before")
    @classmethod
    def _string_lists(cls, value: Any) -> Any:
        return _as_list(value)


class QuizDraft(BaseModel):
    questions: list[QuestionDraft] = Field(default_factory=list)


# ------------------------------------------------------------------ material


def lesson_has_code(context: LessonScriptContext) -> bool:
    """True when the lesson shows code or terminal work (samples or a code/terminal sandbox)."""
    if context.demo_samples or context.exercise_samples:
        return True
    if any(c.code is not None for c in context.concepts):
        return True
    return context.practice_modality in CODE_MODALITIES


@dataclass(frozen=True)
class LessonMaterial:
    """What a quiz may ask about one lesson: script context, outcomes and citable sources."""

    context: LessonScriptContext
    outcomes: Mapping[str, str]  # outcome id -> description, in lesson order
    sources: tuple[SourceCitation, ...] = ()
    # Set from a script.json: True only when the script really shows code/terminal samples.
    # None = infer from the context (samples or a code/terminal practice modality).
    code_samples: bool | None = None

    @property
    def lesson_id(self) -> str:
        return self.context.lesson_id

    @property
    def outcome_ids(self) -> tuple[str, ...]:
        return tuple(self.outcomes)

    @property
    def has_code(self) -> bool:
        if self.code_samples is not None:
            return self.code_samples
        return lesson_has_code(self.context)

    def to_prompt(self) -> dict[str, Any]:
        c = self.context
        samples = [*c.demo_samples, *c.exercise_samples, *(p.code for p in c.concepts if p.code is not None)]
        data: dict[str, Any] = {
            "lesson_id": c.lesson_id,
            "title": c.lesson_title,
            "objectives": [{"id": k, "text": v} for k, v in self.outcomes.items()],
            "concepts": [
                {
                    "heading": p.heading,
                    "explanation": p.explanation[:MAX_TEXT_CHARS],
                    **({"example": p.example[:MAX_TEXT_CHARS]} if p.example else {}),
                }
                for p in c.concepts
            ],
        }
        if c.demo.steps:
            data["demo_steps"] = list(c.demo.steps)
        if c.practice is not None and c.practice.modality not in ("none", "quiz_only"):
            data["practice"] = {"modality": c.practice.modality, "task": c.practice.task or ""}
        if c.takeaways:
            data["takeaways"] = list(c.takeaways)
        if samples:
            data["code_samples"] = [
                {"language": s.language, "code": s.code[:MAX_CODE_CHARS], **({"caption": s.caption} if s.caption else {})}
                for s in samples
            ]
        if self.sources:
            data["sources"] = [
                {"id": s.source_id, "title": s.title or ""} for s in self.sources if s.source_id
            ]
        return data


def material_from_lesson(
    course: Course,
    lesson: Lesson,
    *,
    concepts: Sequence[ConceptPoint | Mapping[str, Any]] | None = None,
    sources: Sequence[SourceCitation] = (),
    physical_skill: bool = False,
    **extra: Any,
) -> LessonMaterial:
    """Build quiz material from a curriculum lesson (used until script.json files exist)."""
    points = list(concepts) if concepts else [
        ConceptPoint(heading=lesson.title, explanation=lesson.summary or lesson.title)
    ]
    context = LessonScriptContext.from_lesson(
        lesson,
        course_title=course.title,
        concepts=points,
        outcomes=course.learning_outcomes,
        physical_skill=physical_skill and lesson.demo.kind != "screen_capture",
        **extra,
    )
    descriptions = {o.id: o.description for o in course.learning_outcomes}
    outcomes = {i: descriptions.get(i, i) for i in lesson.learning_outcome_ids}
    return LessonMaterial(context=context, outcomes=outcomes, sources=tuple(sources))


_SCRIPT_CONTENT_SECTIONS = ("concept", "demo", "exercise", "summary")


def _script_mapping(script: Any) -> dict[str, Any]:
    if hasattr(script, "to_dict"):
        return script.to_dict()
    if isinstance(script, (str, bytes)):
        return json.loads(script)
    return dict(script)


def script_has_code(script: Any) -> bool:
    """True when a ``script.json`` (document, mapping or JSON text) has code / terminal samples."""
    doc = _script_mapping(script)
    return any(
        isinstance(s, Mapping) and str(s.get("code") or "").strip()
        for sec in doc.get("sections") or []
        if isinstance(sec, Mapping)
        for s in sec.get("samples") or []
    )


def material_from_script(course: Course, lesson: Lesson, script: Any) -> LessonMaterial:
    """Quiz material from a lesson's ``courses/<slug>/scripts/<lesson_id>.json``.

    Section narration becomes the concept material, code / terminal samples are
    kept, script citations become citable sources. ``code_output`` questions are
    allowed only when the script itself has samples.
    """
    doc = _script_mapping(script)
    concepts: list[ConceptPoint] = []
    demo_samples: list[CodeSample] = []
    exercise_samples: list[CodeSample] = []
    for sec in doc.get("sections") or []:
        if not isinstance(sec, Mapping):
            continue
        name = str(sec.get("section") or "")
        narration = _clean(str(sec.get("narration") or ""), MAX_TEXT_CHARS * 2)
        if name in _SCRIPT_CONTENT_SECTIONS and narration:
            attrs = sec.get("attrs") if isinstance(sec.get("attrs"), Mapping) else {}
            heading = _clean(str(attrs.get("title") or name.replace("_", " ").capitalize()), MAX_SECTION_CHARS)
            concepts.append(ConceptPoint(heading=heading, explanation=narration))
        for s in sec.get("samples") or []:
            if not isinstance(s, Mapping) or not str(s.get("code") or "").strip():
                continue
            sample = CodeSample(
                code=str(s["code"])[:MAX_CODE_CHARS],
                language=_language(str(s.get("language") or ("bash" if s.get("kind") == "terminal" else ""))),
                caption=_clean(str(s.get("caption") or ""), MAX_SECTION_CHARS) or None,
            )
            (demo_samples if name == "demo" else exercise_samples).append(sample)
    sources = tuple(
        SourceCitation(source_id=str(c["id"]), title=c.get("title") or None, url=c.get("url") or None)
        for c in doc.get("citations") or []
        if isinstance(c, Mapping) and re.fullmatch(r"S[1-9][0-9]*", str(c.get("id") or ""))
    )
    material = material_from_lesson(
        course,
        lesson,
        concepts=concepts or None,
        sources=sources,
        physical_skill=bool(doc.get("physical_skill")),
        demo_samples=demo_samples,
        exercise_samples=exercise_samples,
    )
    return LessonMaterial(
        context=material.context,
        outcomes=material.outcomes,
        sources=material.sources,
        code_samples=bool(demo_samples or exercise_samples),
    )


# ---------------------------------------------------------- shuffle / balance


def stable_seed(*parts: str) -> int:
    """Reproducible 32-bit seed from strings (independent of PYTHONHASHSEED)."""
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big")


def arrange_questions(questions: Sequence[Question], seed: int) -> list[Question]:
    """Shuffle options deterministically and balance correct-answer positions.

    * single-choice ``multiple_choice`` / ``code_output``: the correct option goes
      to the least-used position so far (ties broken by the seeded RNG), the
      distractors are shuffled around it;
    * multi-select: options shuffled;
    * ``true_false``: fixed order True, False;
    * ``ordering``: items shuffled, never left in the correct order;
    * ``short_answer``: unchanged.

    Option ids never change, so correct answers stay valid. Same input and seed
    give the same output.
    """
    rng = random.Random(seed)
    used: Counter[int] = Counter()
    out: list[Question] = []
    for q in questions:
        options = list(q.options)
        if q.is_balanced_single_choice:
            k = len(options)
            least = min(used[p] for p in range(k))
            target = rng.choice([p for p in range(k) if used[p] == least])
            used[target] += 1
            correct = next(o for o in options if o.id == q.correct_option_ids[0])
            distractors = [o for o in options if o.id != correct.id]
            rng.shuffle(distractors)
            options = [*distractors[:target], correct, *distractors[target:]]
        elif q.type == "true_false":
            order = {normalize_text(t): i for i, t in enumerate(TRUE_FALSE_TEXTS)}
            options.sort(key=lambda o: order.get(normalize_text(o.text), 99))
        elif q.type == "multiple_choice" or q.type == "ordering":
            rng.shuffle(options)
            if q.type == "ordering" and [o.id for o in options] == q.correct_order and len(options) > 1:
                options = [*options[1:], options[0]]
        out.append(q.model_copy(update={"options": options}))
    return out


def answer_position_issue(questions: Sequence[Question]) -> str | None:
    """Message when one position holds more than half of the single-choice answers."""
    positions = [q.correct_positions[0] for q in questions if q.is_balanced_single_choice and q.correct_positions]
    if len(positions) < BALANCE_MIN_QUESTIONS:
        return None
    position, count = Counter(positions).most_common(1)[0]
    if count / len(positions) > BALANCE_MAX_SHARE:
        return f"{count} of {len(positions)} single-choice answers are option {chr(65 + position)}"
    return None


# ------------------------------------------------------------------ validation


class QuizIssue(DomainModel):
    code: Literal[
        "answer_position_balance",
        "outcome_not_covered",
        "unknown_outcome",
        "code_question_not_allowed",
        "code_question_count",
        "duplicate_question",
    ]
    severity: Literal["error", "warning"]
    message: str
    question_id: str | None = None


def validate_quiz(
    quiz: AssessmentQuiz,
    *,
    required_outcome_ids: Sequence[str] | None = None,
    lesson_has_code: bool | None = None,
) -> list[QuizIssue]:
    """Quiz-level checks on top of the model validators. Empty list = clean.

    ``required_outcome_ids`` defaults to ``quiz.learning_outcome_ids``.
    ``lesson_has_code`` (lesson quizzes): False forbids ``code_output``
    questions; True expects 1-2 of them (warning otherwise).
    """
    issues: list[QuizIssue] = []
    if msg := answer_position_issue(quiz.questions):
        issues.append(QuizIssue(code="answer_position_balance", severity="error", message=msg))

    required = list(required_outcome_ids if required_outcome_ids is not None else quiz.learning_outcome_ids)
    assessed = {q.learning_outcome_id for q in quiz.questions}
    for outcome in dict.fromkeys(required):
        if outcome not in assessed:
            issues.append(
                QuizIssue(code="outcome_not_covered", severity="error", message=f"no question assesses {outcome}")
            )
    if required:
        for q in quiz.questions:
            if q.learning_outcome_id not in required:
                issues.append(
                    QuizIssue(
                        code="unknown_outcome",
                        severity="error",
                        message=f"{q.id} assesses {q.learning_outcome_id}, which is not an outcome of this quiz",
                        question_id=q.id,
                    )
                )

    code_questions = [q for q in quiz.questions if q.type == "code_output"]
    if lesson_has_code is False:
        for q in code_questions:
            issues.append(
                QuizIssue(
                    code="code_question_not_allowed",
                    severity="error",
                    message=f"{q.id} is a code_output question but the lesson has no code or terminal samples",
                    question_id=q.id,
                )
            )
    elif lesson_has_code is True and not MIN_CODE_QUESTIONS <= len(code_questions) <= MAX_CODE_QUESTIONS:
        issues.append(
            QuizIssue(
                code="code_question_count",
                severity="warning",
                message=f"lesson with code has {len(code_questions)} code questions "
                f"(expected {MIN_CODE_QUESTIONS}-{MAX_CODE_QUESTIONS})",
            )
        )

    seen: dict[str, str] = {}
    for q in quiz.questions:
        stem = normalize_text(q.stem)
        if stem in seen:
            issues.append(
                QuizIssue(
                    code="duplicate_question",
                    severity="error",
                    message=f"{q.id} repeats the stem of {seen[stem]}",
                    question_id=q.id,
                )
            )
        else:
            seen[stem] = q.id
    return issues


# --------------------------------------------------------------------- scoring


class QuestionResult(DomainModel):
    question_id: str
    answered: bool
    correct: bool
    earned: float
    points: int
    needs_review: bool = False  # short answers: keyword score is a first pass only


class QuizScore(DomainModel):
    quiz_id: str
    earned: float
    total: int
    score: float  # 0..1
    passed: bool
    pass_threshold: float
    results: list[QuestionResult]
    unknown_question_ids: list[str] = Field(default_factory=list)

    @property
    def needs_review(self) -> bool:
        return any(r.needs_review for r in self.results)


Answer = str | Sequence[str]


def _as_ids(value: Answer) -> list[str]:
    return [value] if isinstance(value, str) else [str(v) for v in value]


def _score_question(q: Question, given: Answer | None) -> QuestionResult:
    if given is None or (not isinstance(given, str) and len(given) == 0) or (isinstance(given, str) and not given.strip()):
        return QuestionResult(question_id=q.id, answered=False, correct=False, earned=0.0, points=q.points,
                              needs_review=False)
    if q.type in CHOICE_TYPES:
        correct = set(_as_ids(given)) == set(q.correct_option_ids)
        return QuestionResult(question_id=q.id, answered=True, correct=correct,
                              earned=float(q.points) if correct else 0.0, points=q.points)
    if q.type == "ordering":
        correct = _as_ids(given) == q.correct_order
        return QuestionResult(question_id=q.id, answered=True, correct=correct,
                              earned=float(q.points) if correct else 0.0, points=q.points)
    # short_answer: partial credit per rubric criterion whose keyword appears in the answer
    text = normalize_text(given if isinstance(given, str) else " ".join(given))
    weight = sum(c.points for c in q.rubric)
    met = sum(c.points for c in q.rubric if any(normalize_text(k) in text for k in c.keywords))
    earned = round(q.points * met / weight, 4) if weight else 0.0
    return QuestionResult(question_id=q.id, answered=True, correct=met == weight, earned=earned,
                          points=q.points, needs_review=True)


def score_questions(questions: Sequence[Question], answers: Mapping[str, Answer | None]) -> list[QuestionResult]:
    """Score each question with ``answers[question.id]``; unanswered questions score 0.

    Public wrapper over :func:`_score_question`, used by the practice exam
    (``ddi_ai/assessment/exam.py``). Answers for ids not in ``questions`` are ignored.
    """
    return [_score_question(q, answers.get(q.id)) for q in questions]


def score_quiz(quiz: AssessmentQuiz, answers: Mapping[str, Answer]) -> QuizScore:
    """Deterministic score. ``answers`` maps question id -> option id(s), item order or text.

    Choice questions: the set of chosen option ids must equal the correct set.
    Ordering: the item ids must be in the correct order. Short answer: keyword
    rubric partial credit, flagged for review. Unanswered questions score 0.
    """
    results = [_score_question(q, answers.get(q.id)) for q in quiz.questions]
    known = {q.id for q in quiz.questions}
    earned = round(sum(r.earned for r in results), 4)
    total = sum(r.points for r in results)
    score = round(earned / total, 6) if total else 0.0
    return QuizScore(
        quiz_id=quiz.id,
        earned=earned,
        total=total,
        score=score,
        passed=score + 1e-9 >= quiz.pass_threshold,
        pass_threshold=quiz.pass_threshold,
        results=results,
        unknown_question_ids=sorted(k for k in answers if k not in known),
    )


# ------------------------------------------------------------------ generator


@dataclass
class _QuizPlan:
    quiz_id: str
    kind: Literal["lesson", "season"]
    scope_id: str
    title: str
    course_slug: str
    subject: str
    request: int
    min_q: int
    max_q: int
    pass_threshold: float
    outcomes: dict[str, str]
    materials: list[LessonMaterial]
    has_code: bool

    @property
    def allow_code(self) -> bool:
        return self.has_code

    def material(self, lesson_id: str) -> LessonMaterial:
        return next(m for m in self.materials if m.lesson_id == lesson_id)


@dataclass
class QuizResult:
    quiz: AssessmentQuiz
    issues: list[QuizIssue] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def errors(self) -> list[QuizIssue]:
        return [i for i in self.issues if i.severity == "error"]


class _Skip(Exception):
    pass


_TYPE_ALIASES: dict[str, tuple[str, str]] = {
    **dict.fromkeys(("multiple_choice", "mcq", "single_choice", "choice", "single_select"), ("multiple_choice", "single")),
    **dict.fromkeys(
        ("multi_select", "multiple_select", "multiple_response", "select_all", "multiple_answer", "multi_choice"),
        ("multiple_choice", "multiple"),
    ),
    **dict.fromkeys(("true_false", "truefalse", "true_or_false", "boolean"), ("true_false", "single")),
    **dict.fromkeys(("code_output", "predict_output", "predict_the_output", "output"), ("code_output", "single")),
    **dict.fromkeys(("ordering", "order", "sequence", "sequencing"), ("ordering", "single")),
    **dict.fromkeys(("short_answer", "open", "open_ended", "free_text"), ("short_answer", "single")),
}
_DIFFICULTY = {"easy": "easy", "beginner": "easy", "medium": "medium", "intermediate": "medium",
               "hard": "hard", "advanced": "hard"}
_TRUE = {"true", "t", "yes", "a"}
_FALSE = {"false", "f", "no", "b"}


def _clean(text: str | None, limit: int | None = None) -> str:
    value = " ".join((text or "").split())
    return value[:limit] if limit else value


def _language(value: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9_+#.-]", "", value or "")[:32]


def _match_option(answer: str, texts: Sequence[str]) -> int | None:
    norm = normalize_text(answer)
    for i, text in enumerate(texts):
        if normalize_text(text) == norm:
            return i
    letter = norm.strip("().:] ")
    if len(letter) == 1 and "a" <= letter < chr(ord("a") + len(texts)):
        return ord(letter) - ord("a")
    return None


def _minify(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class QuizGenerator(SubAgent):
    """LLM-backed lesson and season quiz generator (prompts in ``assessment_designer/<version>``)."""

    name = "assessment_designer"
    role = "assessment"

    def __init__(self, llm: LLMClient, *, prompt_version: str = "v1") -> None:
        super().__init__(llm, prompt_version=prompt_version)

    # ------------------------------------------------------------ public

    async def generate_lesson_quiz(
        self,
        material: LessonMaterial,
        *,
        course_slug: str,
        seed: int | None = None,
        review_reason: str | None = None,
    ) -> QuizResult:
        lesson_id = material.lesson_id
        plan = _QuizPlan(
            quiz_id=f"{lesson_id}-quiz",
            kind="lesson",
            scope_id=lesson_id,
            title=f"{material.context.lesson_title}: lesson quiz",
            course_slug=course_slug,
            subject=material.context.course_title,
            request=LESSON_QUIZ_TARGET,
            min_q=LESSON_QUIZ_MIN_QUESTIONS,
            max_q=LESSON_QUIZ_MAX_QUESTIONS,
            pass_threshold=LESSON_PASS_THRESHOLD,
            outcomes=dict(material.outcomes),
            materials=[material],
            has_code=material.has_code,
        )
        return await self._generate(plan, seed, review_reason)

    async def generate_season_quiz(
        self,
        materials: Sequence[LessonMaterial],
        *,
        course_slug: str,
        season_number: int,
        season_title: str | None = None,
        extra_outcomes: Mapping[str, str] | None = None,
        seed: int | None = None,
        review_reason: str | None = None,
    ) -> QuizResult:
        if not materials:
            raise QuizGenerationError("a season quiz needs at least one lesson")
        outcomes: dict[str, str] = {}
        for m in materials:
            outcomes.update(m.outcomes)
        for k, v in (extra_outcomes or {}).items():
            outcomes.setdefault(k, v)
        season_id = f"s{season_number:02d}"
        plan = _QuizPlan(
            quiz_id=f"{season_id}-quiz",
            kind="season",
            scope_id=season_id,
            title=f"Season {season_number} quiz" + (f": {season_title}" if season_title else ""),
            course_slug=course_slug,
            subject=materials[0].context.course_title,
            request=SEASON_QUIZ_QUESTIONS + TOPUP_SPARE,
            min_q=SEASON_QUIZ_QUESTIONS,
            max_q=SEASON_QUIZ_QUESTIONS,
            pass_threshold=SEASON_PASS_THRESHOLD,
            outcomes=outcomes,
            materials=list(materials),
            has_code=any(m.has_code for m in materials),
        )
        return await self._generate(plan, seed, review_reason)

    async def generate_question_bank(
        self,
        materials: Sequence[LessonMaterial],
        *,
        course_slug: str,
        season_number: int,
        count: int,
        review_reason: str | None = None,
    ) -> tuple[list[Question], list[str]]:
        """``count`` outcome-tagged questions for a season's question bank (ids ``s01-bank-q01``...).

        Same pipeline as the season quiz (prompt, validation, one question per outcome first,
        one top-up), with ``count`` questions instead of the 10 a quiz must have.
        """
        if not materials:
            raise QuizGenerationError("a question bank needs at least one lesson")
        outcomes: dict[str, str] = {}
        for m in materials:
            outcomes.update(m.outcomes)
        season_id = f"s{season_number:02d}"
        plan = _QuizPlan(
            quiz_id=f"{season_id}-bank",
            kind="season",
            scope_id=season_id,
            title=f"Season {season_number} question bank",
            course_slug=course_slug,
            subject=materials[0].context.course_title,
            request=count + TOPUP_SPARE,
            min_q=count,
            max_q=count,
            pass_threshold=SEASON_PASS_THRESHOLD,
            outcomes=outcomes,
            materials=list(materials),
            has_code=any(m.has_code for m in materials),
        )
        selected, warnings = await self._draft(plan, review_reason)
        return [q.model_copy(update={"id": f"{plan.quiz_id}-q{n:02d}"}) for n, q in enumerate(selected, 1)], warnings

    # ------------------------------------------------------------ prompts

    def _code_rule(self, plan: _QuizPlan) -> str:
        if not plan.has_code:
            return (
                "This material has NO code or terminal samples. Do NOT write code_output questions and do not "
                "invent code. Use scenario / application questions instead: a short realistic situation, then "
                "ask what applies, what to do next or what went wrong."
            )
        if plan.kind == "lesson":
            return (
                f"Include {MIN_CODE_QUESTIONS}-{MAX_CODE_QUESTIONS} code_output questions built from the code or "
                "commands in the material (field `code`, plus `code_language`); the options are possible outputs "
                "or results. The other questions test concepts and application."
            )
        return (
            "Lessons with code samples may get code_output questions (field `code`, plus `code_language`); "
            "lessons without code get scenario / application questions."
        )

    def build_messages(self, plan: _QuizPlan, review_reason: str | None = None) -> list[dict[str, Any]]:
        types = ["multiple_choice", "true_false", "ordering", "short_answer"]
        if plan.allow_code:
            types.insert(2, "code_output")
        sources = [
            {"id": s.source_id, "title": s.title or ""}
            for m in plan.materials
            for s in m.sources
            if s.source_id
        ]
        messages = self.new_conversation()
        messages.append(
            {
                "role": "user",
                "content": self.prompt(
                    "quiz",
                    subject=plan.subject,
                    quiz_kind="lesson" if plan.kind == "lesson" else "season",
                    count=plan.request,
                    min_count=plan.min_q,
                    max_count=plan.max_q,
                    types=", ".join(types),
                    max_options=MAX_CHOICE_OPTIONS,
                    code_rule=self._code_rule(plan),
                    review_note=(review_reason or "none"),
                    outcomes=_minify([{"id": k, "text": v} for k, v in plan.outcomes.items()]),
                    material=_minify([m.to_prompt() for m in plan.materials]),
                    sources=_minify(list({s["id"]: s for s in sources}.values())) if sources else "none",
                ),
            }
        )
        return messages

    # ------------------------------------------------------------ steps

    async def _ask(self, messages: list[dict[str, Any]]) -> QuizDraft | None:
        try:
            draft, _ = await self.llm.complete_json(messages, QuizDraft, role=self.role)
        except LLMStructuredOutputError as exc:
            logger.warning("quiz draft unusable: %s", exc)
            return None
        return draft

    async def _draft(self, plan: _QuizPlan, review_reason: str | None) -> tuple[list[Question], list[str]]:
        """Ask the model (one top-up at most). Returns the selected valid questions and the warnings."""
        warnings: list[str] = []
        messages = self.build_messages(plan, review_reason)
        draft = await self._ask(messages)
        if draft is None:
            warnings.append(f"{plan.quiz_id}: first quiz draft was unusable")
        candidates = self._convert(draft.questions if draft else [], plan, warnings, start=1)
        selected = self._select(candidates, plan)

        missing = self._shortfall(selected, plan)
        if missing:
            topup = [
                *messages,
                {"role": "assistant", "content": draft.model_dump_json() if draft else "(unusable reply)"},
                {
                    "role": "user",
                    "content": self.prompt(
                        "quiz_topup",
                        count=missing["count"],
                        uncovered=_minify(missing["uncovered"]) if missing["uncovered"] else "none",
                        need_code="yes" if missing["need_code"] else "no",
                        code_rule=self._code_rule(plan),
                        existing=_minify([q.stem for q in selected]),
                    ),
                },
            ]
            more = await self._ask(topup)
            if more is None:
                warnings.append(f"{plan.quiz_id}: top-up quiz draft was unusable")
            else:
                candidates += self._convert(more.questions, plan, warnings, start=len(candidates) + 1)
                selected = self._select(candidates, plan)

        if len(selected) < plan.min_q:
            raise QuizGenerationError(
                f"{plan.quiz_id}: only {len(selected)} valid questions after one top-up "
                f"(need {plan.min_q}); warnings: {'; '.join(warnings) or 'none'}"
            )
        return selected, warnings

    async def _generate(self, plan: _QuizPlan, seed: int | None, review_reason: str | None) -> QuizResult:
        selected, warnings = await self._draft(plan, review_reason)
        selected = [q.model_copy(update={"id": f"{plan.quiz_id}-q{n:02d}"}) for n, q in enumerate(selected, 1)]
        seed = stable_seed(plan.course_slug, plan.quiz_id) if seed is None else seed
        quiz = AssessmentQuiz(
            id=plan.quiz_id,
            kind=plan.kind,
            course_slug=plan.course_slug,
            scope_id=plan.scope_id,
            title=plan.title,
            questions=arrange_questions(selected, seed),
            pass_threshold=plan.pass_threshold,
            seed=seed,
            learning_outcome_ids=list(plan.outcomes),
            review_required=bool(review_reason),
            review_reason=review_reason or None,
        )
        issues = validate_quiz(
            quiz,
            required_outcome_ids=list(plan.outcomes),
            lesson_has_code=plan.has_code if plan.kind == "lesson" else (None if plan.has_code else False),
        )
        return QuizResult(quiz=quiz, issues=issues, warnings=warnings)

    def _shortfall(self, selected: list[Question], plan: _QuizPlan) -> dict[str, Any] | None:
        assessed = {q.learning_outcome_id for q in selected}
        uncovered = [{"id": k, "text": v} for k, v in plan.outcomes.items() if k not in assessed]
        need_code = plan.kind == "lesson" and plan.has_code and not any(q.type == "code_output" for q in selected)
        short = max(plan.min_q - len(selected), 0)
        if not (short or uncovered or need_code):
            return None
        count = max(short, len(uncovered), int(need_code)) + TOPUP_SPARE
        return {"count": count, "uncovered": uncovered, "need_code": need_code}

    # ------------------------------------------------------------ convert

    def _convert(
        self, drafts: Sequence[QuestionDraft], plan: _QuizPlan, warnings: list[str], *, start: int
    ) -> list[Question]:
        out: list[Question] = []
        for n, d in enumerate(drafts, start):
            try:
                out.append(self._question(d, f"{plan.quiz_id}-c{n:02d}", plan))
            except _Skip as exc:
                warnings.append(f"{plan.quiz_id}: dropped draft question {n} ({exc})")
        return out

    def _question(self, d: QuestionDraft, qid: str, plan: _QuizPlan) -> Question:
        key = re.sub(r"[^a-z]+", "_", d.type.lower()).strip("_")
        kind = _TYPE_ALIASES.get(key)
        if kind is None:
            raise _Skip(f"unknown question type {d.type!r}")
        qtype, select = kind
        if qtype == "multiple_choice" and d.select.strip().lower() in ("multiple", "multi"):
            select = "multiple"
        if qtype == "code_output" and not plan.allow_code:
            raise _Skip("code_output question but the material has no code or terminal samples")

        lesson_ids = [m.lesson_id for m in plan.materials]
        lesson_id = d.lesson_id.strip() if d.lesson_id and d.lesson_id.strip() in lesson_ids else None
        outcome = d.learning_outcome_id.strip()
        if outcome not in plan.outcomes:
            pool = list(plan.material(lesson_id).outcomes) if lesson_id else list(plan.outcomes)
            if len(pool) != 1:
                raise _Skip(f"unknown learning outcome {d.learning_outcome_id!r}")
            outcome = pool[0]
        if lesson_id is None:
            lesson_id = next((m.lesson_id for m in plan.materials if outcome in m.outcomes), lesson_ids[0])

        known_sources = {s.source_id: s for m in plan.materials for s in m.sources if s.source_id}
        src = known_sources.get((d.source_id or "").strip())
        source = SourceCitation(
            lesson_id=lesson_id,
            section=_clean(d.section, MAX_SECTION_CHARS) or None,
            source_id=src.source_id if src else None,
            title=src.title if src else None,
            url=src.url if src else None,
        )

        texts = [_clean(t) for t in d.options if _clean(t)]
        options: list[Option] = []
        correct_ids: list[str] = []
        correct_order: list[str] = []
        rubric: list[RubricCriterion] = []
        if qtype == "true_false":
            options = [Option(id=_OPTION_IDS[i], text=t) for i, t in enumerate(TRUE_FALSE_TEXTS)]
            answer = normalize_text(d.correct[0]) if d.correct else ""
            if answer in _TRUE:
                correct_ids = ["a"]
            elif answer in _FALSE:
                correct_ids = ["b"]
            else:
                raise _Skip("true_false question without a True/False answer")
        elif qtype in CHOICE_TYPES:
            if len(texts) > len(_OPTION_IDS):
                raise _Skip(f"too many options ({len(texts)})")
            options = [Option(id=_OPTION_IDS[i], text=t) for i, t in enumerate(texts)]
            for answer in d.correct:
                index = _match_option(answer, texts)
                if index is None:
                    raise _Skip(f"correct answer {answer!r} is not one of the options")
                if _OPTION_IDS[index] not in correct_ids:
                    correct_ids.append(_OPTION_IDS[index])
        elif qtype == "ordering":
            if len(texts) > len(_OPTION_IDS):
                raise _Skip(f"too many items ({len(texts)})")
            options = [Option(id=_OPTION_IDS[i], text=t) for i, t in enumerate(texts)]
            correct_order = [o.id for o in options]  # drafts list items in the correct order
        else:
            for r in d.rubric:
                criterion = _clean(r.criterion)
                if not criterion:
                    continue
                rubric.append(
                    RubricCriterion(
                        criterion=criterion,
                        points=min(max(int(r.points or 1), 1), 10),
                        keywords=[k for k in (_clean(x) for x in r.keywords) if k],
                        learning_outcome_id=outcome,
                    )
                )

        code = None
        if d.code and d.code.strip():
            code = CodeSnippet(code=d.code.replace("\r\n", "\n").strip("\n"), language=_language(d.code_language))
        try:
            return Question(
                id=qid,
                type=qtype,  # type: ignore[arg-type]
                select=select,  # type: ignore[arg-type]
                stem=_clean(d.stem),
                code=code,
                options=options,
                correct_option_ids=correct_ids,
                correct_order=correct_order,
                rubric=rubric,
                reference_answer=_clean(d.reference_answer) or None,
                explanation=_clean(d.explanation),
                learning_outcome_id=outcome,
                difficulty=_DIFFICULTY.get(d.difficulty.strip().lower(), "medium"),  # type: ignore[arg-type]
                source=source,
            )
        except ValidationError as exc:
            first = exc.errors()[0]
            raise _Skip(str(first.get("msg", exc))) from exc

    # ------------------------------------------------------------ select

    def _select(self, questions: Sequence[Question], plan: _QuizPlan) -> list[Question]:
        """One question per outcome first (and one code question when expected), then fill in draft order."""
        unique: list[Question] = []
        stems: set[str] = set()
        for q in questions:
            stem = normalize_text(q.stem)
            if stem not in stems:
                stems.add(stem)
                unique.append(q)

        code_cap = MAX_CODE_QUESTIONS if plan.kind == "lesson" else None
        chosen: list[int] = []

        def take(index: int) -> bool:
            q = unique[index]
            if index in chosen or len(chosen) >= plan.max_q:
                return False
            if q.type == "code_output" and code_cap is not None:
                if sum(unique[i].type == "code_output" for i in chosen) >= code_cap:
                    return False
            chosen.append(index)
            return True

        for outcome in plan.outcomes:
            for i, q in enumerate(unique):
                if q.learning_outcome_id == outcome and take(i):
                    break
        if plan.kind == "lesson" and plan.has_code and not any(unique[i].type == "code_output" for i in chosen):
            for i, q in enumerate(unique):
                if q.type == "code_output" and take(i):
                    break
        target = plan.max_q if plan.kind == "season" else min(plan.max_q, max(plan.request, plan.min_q))
        for i in range(len(unique)):
            if len(chosen) >= target:
                break
            take(i)
        return [unique[i] for i in sorted(chosen)]


# --------------------------------------------------------------------- storage


def quiz_key(course_slug: str, quiz_id: str) -> str:
    return f"courses/{course_slug}/{QUIZ_DIR}/{quiz_id}.json"


def save_quiz(storage: FileStorage, quiz: AssessmentQuiz) -> str:
    return storage.save(quiz_key(quiz.course_slug, quiz.id), (quiz.to_json() + "\n").encode("utf-8"))


def load_quiz(storage: FileStorage, course_slug: str, quiz_id: str) -> AssessmentQuiz:
    return AssessmentQuiz.from_json(storage.read_bytes(quiz_key(course_slug, quiz_id)))


def to_course_quiz(quiz: AssessmentQuiz, *, asset: str | None = None) -> CourseQuiz:
    """Map to the ``course.json`` quiz shape so the course coverage gate sees the items."""
    questions: list[QuizQuestion] = []
    for q in quiz.questions:
        prompt = q.stem
        if q.code is not None:
            fence = "`" * max(3, max((len(r) for r in re.findall(r"`+", q.code.code)), default=0) + 1)
            prompt = f"{q.stem}\n\n{fence}{q.code.language}\n{q.code.code}\n{fence}"
        texts = {o.id: o.text for o in q.options}
        if q.type in CHOICE_TYPES:
            kind = "multi_select" if q.select == "multiple" else ("true_false" if q.type == "true_false" else "multiple_choice")
            options = [o.text for o in q.options]
            answers = [texts[i] for i in q.correct_option_ids]
        elif q.type == "ordering":
            kind, options = "short_answer", []
            answers = [" -> ".join(texts[i] for i in q.correct_order)]
        else:
            kind, options = "short_answer", []
            answers = [q.reference_answer or q.rubric[0].criterion]
        questions.append(
            QuizQuestion(
                id=q.id,
                kind=kind,  # type: ignore[arg-type]
                prompt=prompt,
                options=options,
                answers=answers,
                explanation=q.explanation,
                learning_outcome_ids=[q.learning_outcome_id],
            )
        )
    return CourseQuiz(title=quiz.title, questions=questions, pass_threshold=quiz.pass_threshold, asset=asset)


__all__ = [
    "CODE_MODALITIES",
    "LessonMaterial",
    "QuestionDraft",
    "QuestionResult",
    "QuizDraft",
    "QuizGenerationError",
    "QuizGenerator",
    "QuizIssue",
    "QuizResult",
    "QuizScore",
    "RubricDraft",
    "answer_position_issue",
    "arrange_questions",
    "lesson_has_code",
    "load_quiz",
    "material_from_lesson",
    "material_from_script",
    "quiz_key",
    "script_has_code",
    "save_quiz",
    "score_quiz",
    "stable_seed",
    "to_course_quiz",
    "validate_quiz",
]
