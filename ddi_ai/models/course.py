"""Course domain model: the shape of ``course.json`` (Req 1.2, Req 3).

Structure::

    Course
    ├── learning_outcomes[]        stable ids, referenced by lessons/quizzes/projects
    ├── seasons[]                  7-11 content seasons, numbered 1..N
    │   ├── lessons[]              4-8 lessons, ids sNNeMM, 5-15 minutes each
    │   ├── quiz
    │   └── project
    └── capstone                   the final season, numbered N+1

Season-count decision (Req 3.1 + 3.3): the curriculum has 8-12 seasons *in
total* and the capstone *is* the final season. So ``seasons`` holds 7-11 content
seasons and ``capstone.season_number`` must equal ``len(seasons) + 1``. Use
:attr:`Course.total_seasons` for the 8-12 figure.

Asset references are relative storage keys (see :data:`StorageKey`); they are
optional so a course can be persisted while still being planned/generated.

Learning-outcome *coverage* (every outcome has a lesson, quiz item and practice
task, Req 3.5) is a quality gate built in task 24.1. These models only enforce
referential integrity: every referenced outcome id must exist.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, Field, model_serializer, model_validator

from ddi_ai.models.base import (
    DomainModel,
    Identifier,
    NonEmptyStr,
    StorageKey,
    find_duplicates,
    utc_now,
)
from ddi_ai.models.practice import DemoKind, PracticeModality

# Must equal ddi_ai.db.tables.COURSE_STATUSES (asserted in tests).
CourseStatus = Literal["draft", "planning", "generating", "review", "published", "failed"]
CourseLevel = Literal["beginner", "intermediate", "advanced"]
LessonType = Literal["intro", "theory", "hands-on", "demo", "lab", "review", "summary"]
QuestionKind = Literal["multiple_choice", "multi_select", "true_false", "short_answer", "practical"]
SandboxKind = Literal["install"]

# Bounds from requirements.md
MIN_LESSON_MINUTES = 5  # Req 3.2 / glossary "Lesson"
MAX_LESSON_MINUTES = 15
MIN_LESSONS_PER_SEASON = 4  # Req 3.2 / glossary "Season"
MAX_LESSONS_PER_SEASON = 8
MIN_TOTAL_SEASONS = 8  # Req 3.1, capstone included (Req 3.3)
MAX_TOTAL_SEASONS = 12
MAX_THUMBNAIL_TITLE_WORDS = 6  # Req 14.4
MAX_THUMBNAIL_ALTERNATES = 2  # Req 14.7/14.11: thumb.png + thumb_alt1/alt2

DEFAULT_SYNTHETIC_VOICE_DISCLOSURE = (
    "Narration in this course is generated with a consented synthetic clone of the "
    "instructor's voice."
)

_LESSON_ID = r"^s(\d{2})e(\d{2})$"


def _check_short_title(value: str) -> str:
    words = value.split()
    if not words:
        raise ValueError("short_title must not be blank")
    if len(words) > MAX_THUMBNAIL_TITLE_WORDS:
        raise ValueError(
            f"short_title has {len(words)} words; thumbnails allow at most "
            f"{MAX_THUMBNAIL_TITLE_WORDS}"
        )
    return value


ShortTitle = Annotated[str, AfterValidator(_check_short_title)]
"""Thumbnail title: 1-6 words (Req 14.4)."""


# --------------------------------------------------------------------- pieces


class LearningOutcome(DomainModel):
    id: Identifier  # e.g. "lo-01"; stable so coverage checks can key on it
    description: NonEmptyStr
    bloom_level: (
        Literal["remember", "understand", "apply", "analyze", "evaluate", "create"] | None
    ) = None
    # Course-level outcomes ("co-*") only: the lesson-level outcome ids ("lo-*") they
    # are made of. A course outcome counts as taught / assessed through these.
    component_ids: list[Identifier] = Field(default_factory=list)


class Thumbnail(DomainModel):
    """Primary thumbnail plus A/B alternates and alt text (Req 14)."""

    key: StorageKey
    alternates: list[StorageKey] = Field(default_factory=list, max_length=MAX_THUMBNAIL_ALTERNATES)
    alt_text: NonEmptyStr  # Req 22.3: every image has alt text


class LessonAssets(DomainModel):
    """Relative storage keys for every per-lesson artifact (Req 1.2)."""

    script: StorageKey | None = None
    video: StorageKey | None = None
    audio: StorageKey | None = None
    thumbnail: Thumbnail | None = None
    captions_srt: StorageKey | None = None
    captions_vtt: StorageKey | None = None
    transcript: StorageKey | None = None
    notes: StorageKey | None = None
    quiz: StorageKey | None = None
    widgets: list[StorageKey] = Field(default_factory=list)
    demo: StorageKey | None = None
    sandbox_spec: StorageKey | None = None


class QuizQuestion(DomainModel):
    id: Identifier
    kind: QuestionKind
    prompt: NonEmptyStr
    options: list[NonEmptyStr] = Field(default_factory=list)
    # Correct option(s) for choice questions; reference answer otherwise.
    answers: list[NonEmptyStr] = Field(min_length=1)
    explanation: str | None = None
    learning_outcome_ids: list[Identifier] = Field(default_factory=list)

    @model_validator(mode="after")
    def _choices(self) -> QuizQuestion:
        if self.kind in ("multiple_choice", "multi_select", "true_false"):
            if len(self.options) < 2:
                raise ValueError(f"{self.kind} question {self.id!r} needs at least 2 options")
            if find_duplicates(self.options):
                raise ValueError(f"question {self.id!r} has duplicate options")
            missing = [a for a in self.answers if a not in self.options]
            if missing:
                raise ValueError(f"question {self.id!r} answers not in options: {missing}")
            if self.kind != "multi_select" and len(self.answers) != 1:
                raise ValueError(f"{self.kind} question {self.id!r} must have exactly one answer")
        return self


class Quiz(DomainModel):
    title: NonEmptyStr
    # May be empty while the course is still being planned.
    questions: list[QuizQuestion] = Field(default_factory=list)
    pass_threshold: float = Field(default=0.7, ge=0.0, le=1.0)
    asset: StorageKey | None = None

    @model_validator(mode="after")
    def _unique_questions(self) -> Quiz:
        dupes = find_duplicates([q.id for q in self.questions])
        if dupes:
            raise ValueError(f"duplicate quiz question ids: {dupes}")
        return self


class Project(DomainModel):
    """A season project (Req 3.2)."""

    title: NonEmptyStr
    brief: NonEmptyStr
    deliverables: list[NonEmptyStr] = Field(default_factory=list)
    learning_outcome_ids: list[Identifier] = Field(default_factory=list)
    sandbox_spec: StorageKey | None = None
    validator: StorageKey | None = None  # executable check of real state (Req 16)
    asset: StorageKey | None = None


class Capstone(Project):
    """The capstone, delivered as the final season (Req 3.3)."""

    season_number: int = Field(ge=MIN_TOTAL_SEASONS, le=MAX_TOTAL_SEASONS)
    short_title: ShortTitle | None = None
    rubric: list[NonEmptyStr] = Field(default_factory=list)
    thumbnail: Thumbnail | None = None


# ------------------------------------------------------- demo / practice plans

MAX_DEMO_STEPS = 12
# Practice that can be checked automatically against real state or a definite answer.
AUTO_VALIDATABLE_MODALITIES = frozenset(
    {"terminal_sandbox", "code_sandbox", "spreadsheet_task", "simulation", "lab_simulation", "problem_set"}
)
# Practice graded against a rubric (open-ended answers).
RUBRIC_MODALITIES = frozenset({"case_analysis", "document_task", "scenario_chat", "design_task"})
# Modalities that are *not* hands-on practice (Req 16: practical lessons need more).
NO_HANDS_ON_MODALITIES = frozenset({"none", "quiz_only"})
MIN_RUBRIC_ITEMS = 2

DemoStep = Annotated[str, Field(min_length=1, max_length=300)]


class DemoPlan(DomainModel):
    """How a lesson demonstrates its topic (Req 13 video layers).

    ``screen_capture`` is real recorded execution, so it needs a sandbox run.
    ``generated_video`` is optional and feature-flagged downstream; it must say why.
    """

    kind: DemoKind = "none"
    rationale: str = ""
    steps: list[DemoStep] = Field(default_factory=list, max_length=MAX_DEMO_STEPS)  # what to show
    requires_sandbox_execution: bool = False
    # "install": an install / setup lesson recorded in a clean install sandbox (the tool is not
    # preinstalled; egress limited to sandbox.install_egress_allowlist). None: a regular sandbox.
    sandbox_kind: SandboxKind | None = None

    @model_validator(mode="after")
    def _kind_rules(self) -> DemoPlan:
        if self.kind == "screen_capture" and not self.requires_sandbox_execution:
            raise ValueError("screen_capture demos must set requires_sandbox_execution (real recorded execution)")
        if self.kind == "generated_video" and not self.rationale.strip():
            raise ValueError("generated_video demos need a rationale")
        return self

    @model_serializer(mode="wrap")
    def _omit_default_sandbox_kind(self, handler):  # type: ignore[no-untyped-def]
        """Leave ``sandbox_kind`` out while it is None, so course.json files and the lesson
        fingerprints of existing courses stay byte-identical (no cache invalidation)."""
        data = handler(self)
        if isinstance(data, dict) and data.get("sandbox_kind") is None:
            data.pop("sandbox_kind", None)
        return data


class PracticePlan(DomainModel):
    """How a learner practices a lesson (Req 16).

    Auto-validated practice must say what real state / answer the validator
    checks; open-ended practice is rubric-graded (at least two criteria).
    """

    modality: PracticeModality = "quiz_only"
    rationale: str = ""
    task: str | None = None
    auto_validatable: bool = False
    validator_hint: str | None = None  # what real state / definite answer to check
    rubric: list[NonEmptyStr] = Field(default_factory=list)
    physical_practice_note: str | None = None  # physical skills: supervised real-world practice

    @model_validator(mode="after")
    def _grading(self) -> PracticePlan:
        if self.auto_validatable and self.modality in AUTO_VALIDATABLE_MODALITIES:
            if not (self.validator_hint or "").strip():
                raise ValueError(f"auto-validated {self.modality} practice needs a validator_hint")
        if self.modality in RUBRIC_MODALITIES and not self.auto_validatable:
            if len(self.rubric) < MIN_RUBRIC_ITEMS:
                raise ValueError(
                    f"rubric-graded {self.modality} practice needs at least {MIN_RUBRIC_ITEMS} rubric items"
                )
        return self


# -------------------------------------------------------------------- lessons


class Lesson(DomainModel):
    id: str = Field(pattern=_LESSON_ID)  # "s01e03" = season 1, lesson 3
    title: NonEmptyStr
    short_title: ShortTitle | None = None  # thumbnail title, <= 6 words (Req 14.4)
    type: LessonType = "theory"
    practical: bool = False  # hands-on lessons get demos/sandboxes
    duration_minutes: int = Field(ge=MIN_LESSON_MINUTES, le=MAX_LESSON_MINUTES)
    summary: str | None = None
    learning_outcome_ids: list[Identifier] = Field(default_factory=list)
    prerequisites: list[str] = Field(default_factory=list)  # earlier lesson ids
    assets: LessonAssets = Field(default_factory=LessonAssets)
    demo: DemoPlan = Field(default_factory=DemoPlan)
    # None = not planned yet (older course.json files); once planned, practical
    # lessons must get hands-on practice (Req 16).
    practice: PracticePlan | None = None

    @model_validator(mode="after")
    def _practical_has_hands_on(self) -> Lesson:
        if self.practical and self.practice is not None and self.practice.modality in NO_HANDS_ON_MODALITIES:
            raise ValueError(
                f"lesson {self.id}: practical lessons need hands-on practice, "
                f"not {self.practice.modality!r}"
            )
        return self

    @property
    def season_number(self) -> int:
        return int(self.id[1:3])

    @property
    def number(self) -> int:
        return int(self.id[4:6])

    @property
    def thumbnail_title(self) -> str:
        """Text for the thumbnail: ``short_title`` or the title when short enough."""
        if self.short_title:
            return self.short_title
        words = self.title.split()
        return " ".join(words[:MAX_THUMBNAIL_TITLE_WORDS])

    @staticmethod
    def make_id(season: int, number: int) -> str:
        return f"s{season:02d}e{number:02d}"


class Season(DomainModel):
    number: int = Field(ge=1, le=MAX_TOTAL_SEASONS - 1)
    title: NonEmptyStr
    short_title: ShortTitle | None = None
    summary: str | None = None
    lessons: list[Lesson] = Field(
        min_length=MIN_LESSONS_PER_SEASON, max_length=MAX_LESSONS_PER_SEASON
    )
    quiz: Quiz
    project: Project
    thumbnail: Thumbnail | None = None

    @property
    def id(self) -> str:
        return f"s{self.number:02d}"

    @property
    def duration_minutes(self) -> int:
        return sum(lesson.duration_minutes for lesson in self.lessons)

    @model_validator(mode="after")
    def _lesson_numbering(self) -> Season:
        ids = [lesson.id for lesson in self.lessons]
        dupes = find_duplicates(ids)
        if dupes:
            raise ValueError(f"season {self.number}: duplicate lesson ids {dupes}")
        expected = [Lesson.make_id(self.number, i) for i in range(1, len(self.lessons) + 1)]
        if ids != expected:
            raise ValueError(
                f"season {self.number}: lessons must be numbered sequentially "
                f"{expected[0]}..{expected[-1]}, got {ids}"
            )
        return self


# --------------------------------------------------------------------- course


class Course(DomainModel):
    """Top-level ``course.json`` document."""

    id: UUID | None = None  # database id, once persisted
    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=255)
    title: NonEmptyStr = Field(max_length=500)
    program_name: NonEmptyStr = Field(max_length=255)  # the original single input (Req 1.1)
    level: CourseLevel | None = None
    language: str = Field(default="en", pattern=r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$", max_length=16)
    status: CourseStatus = "draft"
    voice_profile_id: UUID | None = None
    audience: str | None = None
    prerequisites: list[NonEmptyStr] = Field(default_factory=list)  # learner prerequisites
    learning_outcomes: list[LearningOutcome] = Field(default_factory=list)
    seasons: list[Season] = Field(
        min_length=MIN_TOTAL_SEASONS - 1, max_length=MAX_TOTAL_SEASONS - 1
    )
    capstone: Capstone
    synthetic_voice_disclosure: NonEmptyStr = DEFAULT_SYNTHETIC_VOICE_DISCLOSURE  # Req 11.9
    tool_versions: dict[NonEmptyStr, NonEmptyStr] = Field(default_factory=dict)  # Req 23.3
    trailer_video: StorageKey | None = None  # Req 1.3
    promo_thumbnail: Thumbnail | None = None
    landing_page_url: str | None = None
    created_at: AwareDatetime = Field(default_factory=utc_now)
    updated_at: AwareDatetime = Field(default_factory=utc_now)

    # -- derived ------------------------------------------------------------

    @property
    def total_seasons(self) -> int:
        """Season count including the capstone (8-12, Req 3.1)."""
        return len(self.seasons) + 1

    @property
    def lessons(self) -> list[Lesson]:
        return [lesson for season in self.seasons for lesson in season.lessons]

    @property
    def total_minutes(self) -> int:
        return sum(season.duration_minutes for season in self.seasons)

    def lesson(self, lesson_id: str) -> Lesson | None:
        return next((x for x in self.lessons if x.id == lesson_id), None)

    # -- validation ---------------------------------------------------------

    @model_validator(mode="after")
    def _structure(self) -> Course:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must not be before created_at")

        numbers = [s.number for s in self.seasons]
        if numbers != list(range(1, len(self.seasons) + 1)):
            raise ValueError(f"seasons must be numbered sequentially from 1, got {numbers}")
        if self.capstone.season_number != len(self.seasons) + 1:
            raise ValueError(
                f"capstone must be the final season ({len(self.seasons) + 1}), "
                f"got {self.capstone.season_number}"
            )

        # Seasons already guarantee unique ids internally and the season prefix
        # makes them unique across seasons; this guards against future changes.
        lesson_ids = [x.id for x in self.lessons]
        dupes = find_duplicates(lesson_ids)
        if dupes:
            raise ValueError(f"duplicate lesson ids: {dupes}")

        outcome_ids = [o.id for o in self.learning_outcomes]
        dupes = find_duplicates(outcome_ids)
        if dupes:
            raise ValueError(f"duplicate learning outcome ids: {dupes}")
        known = set(outcome_ids)

        def check_refs(where: str, refs: list[str]) -> None:
            unknown = [r for r in refs if r not in known]
            if unknown:
                raise ValueError(f"{where} references unknown learning outcomes {unknown}")

        order = {lesson_id: i for i, lesson_id in enumerate(lesson_ids)}
        for season in self.seasons:
            for lesson in season.lessons:
                check_refs(f"lesson {lesson.id}", lesson.learning_outcome_ids)
                for prereq in lesson.prerequisites:
                    if prereq not in order:
                        raise ValueError(f"lesson {lesson.id}: unknown prerequisite {prereq!r}")
                    if order[prereq] >= order[lesson.id]:
                        raise ValueError(
                            f"lesson {lesson.id}: prerequisite {prereq!r} must come earlier"
                        )
            for q in season.quiz.questions:
                check_refs(f"season {season.number} quiz question {q.id}", q.learning_outcome_ids)
            check_refs(f"season {season.number} project", season.project.learning_outcome_ids)
        check_refs("capstone", self.capstone.learning_outcome_ids)
        return self
