"""Lesson script templates (Req 3.4).

Markdown templates rendered with Jinja2 (``StrictUndefined``, no autoescape)
from a validated :class:`LessonScriptContext`.

Template families, chosen by :func:`select_template` from the existing
:data:`~ddi_ai.models.course.LessonType` values:

* ``intro.md``    - ``intro``
* ``hands_on.md`` - ``hands-on``, ``demo``, ``lab`` (the curriculum engine's
  ``PRACTICAL_TYPES``), and any other lesson flagged ``practical``
* ``theory.md``   - ``theory``, ``review``, ``summary``

Every family renders the same sections in the same order (see
:data:`SECTION_ORDER`): title card, concept explanation, demo, exercise,
summary. Demo and exercise are omitted when the lesson has none. Each section
starts with a machine-readable marker on its own line, for the scriptwriter
(task 9.2) to split shots on::

    <!-- section: demo | shot: screen_capture | demo: screen_capture -->

The demo section adapts to the lesson's :data:`DemoKind` and the exercise to
its :data:`PracticeModality`, so templates work for any subject. Demo-heavy
technical lessons pass :class:`DemoSegment` items (``demo_segments``): the
demo then renders as one ``screen_capture`` section per segment, each marker
carrying ``demo_id: demo_NN`` and ``concept`` (and ``keyword``). Code and
terminal blocks appear only when samples are given. Physical-skill lessons
never use screen capture (there is no real footage to record), carry an
"illustration only" note on demos and a supervised-practice note on the
exercise.

Templates hold no brand facts; ``brand_name`` / ``presenter_name`` are optional
placeholders filled from the brand kit by the caller.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, get_args

from jinja2 import Environment, FileSystemLoader, StrictUndefined, TemplateNotFound, UndefinedError
from pydantic import Field, ValidationError, field_validator, model_validator

from ddi_ai.curriculum.engine import PHYSICAL_PRACTICE_NOTE, PRACTICAL_TYPES
from ddi_ai.models.base import DomainModel, NonEmptyStr
from ddi_ai.models.course import (
    MAX_LESSON_MINUTES,
    MIN_LESSON_MINUTES,
    DemoPlan,
    LearningOutcome,
    Lesson,
    LessonType,
    PracticePlan,
)
from ddi_ai.models.practice import DemoKind, PracticeModality

TEMPLATE_DIR = Path(__file__).resolve().parent

TemplateFamily = Literal["intro", "hands_on", "theory"]
SectionName = Literal["title_card", "concept", "demo", "exercise", "summary"]
ShotKind = Literal["slide", "screen_capture", "animation", "generated_video"]

TEMPLATE_FAMILIES: tuple[str, ...] = get_args(TemplateFamily)
SECTION_ORDER: tuple[str, ...] = get_args(SectionName)
SHOT_KINDS: tuple[str, ...] = get_args(ShotKind)

FAMILY_TEMPLATES: dict[str, str] = {
    "intro": "intro.md",
    "hands_on": "hands_on.md",
    "theory": "theory.md",
}

# Every LessonType maps to exactly one family (asserted in tests).
LESSON_TYPE_FAMILY: dict[str, TemplateFamily] = {
    "intro": "intro",
    "theory": "theory",
    "review": "theory",
    "summary": "theory",
    **{t: "hands_on" for t in PRACTICAL_TYPES},
}

# DemoKind -> video shot type for the demo section.
DEMO_SHOT: dict[str, ShotKind] = {
    "none": "slide",
    "slides": "slide",
    "worked_example": "slide",
    "animation": "animation",
    "screen_capture": "screen_capture",
    "generated_video": "generated_video",
}

DEMO_HEADINGS: dict[str, str] = {
    "none": "",
    "slides": "Walkthrough",
    "worked_example": "Worked example",
    "animation": "How it works",
    "screen_capture": "Live demo",
    "generated_video": "Illustration",
}

# Narration / production cue for the demo section, per DemoKind.
DEMO_GUIDANCE: dict[str, str] = {
    "none": "",
    "slides": "Explain it on slides, one idea per slide.",
    "worked_example": "Work through the example one step at a time, saying why each step is needed.",
    "animation": "Show it as an animated diagram and narrate each stage as it appears.",
    "screen_capture": "Recorded screen session of a real run. Narrate each step as it happens.",
    "generated_video": "Generated illustrative clip. It is not footage of a real event.",
}

# Learner instruction for the exercise section, per PracticeModality.
PRACTICE_GUIDANCE: dict[str, str] = {
    "none": "There is no online practice for this lesson.",
    "terminal_sandbox": "Open the terminal sandbox and work through the task.",
    "code_sandbox": "Open the code sandbox and complete the task.",
    "spreadsheet_task": "Open the spreadsheet and complete the task.",
    "document_task": "Write your answer in the document editor.",
    "simulation": "Open the simulation and complete the task.",
    "scenario_chat": "Work through the scenario in the role-play chat.",
    "case_analysis": "Read the case and write your analysis.",
    "problem_set": "Solve the problems and show your working.",
    "lab_simulation": "Run the virtual lab and record your observations.",
    "design_task": "Create your design and explain your choices.",
    "quiz_only": "Check your understanding in the season quiz.",
}

ILLUSTRATION_NOTE = (
    "Illustration only: this is not footage of a real demonstration. "
    "Learn the physical technique in person."
)

_LESSON_ID = r"^s(\d{2})e(\d{2})$"
_FENCE_OPEN = re.compile(r"^(`{3,}|~{3,})")
_MARKER = re.compile(r"^<!--\s*(section:.*?)\s*-->$")
_UNDEFINED_ATTR = re.compile(r"has no attribute '([^']+)'")
_UNDEFINED_NAME = re.compile(r"^'([^']+)' is undefined")


# --------------------------------------------------------------------- errors


class LessonTemplateError(ValueError):
    """A lesson script could not be rendered (unknown template, bad context)."""


class MissingTemplateVariableError(LessonTemplateError):
    """Rendering needs variables the caller did not supply."""

    def __init__(self, names: Iterable[str], *, template: str | None = None) -> None:
        self.names: tuple[str, ...] = tuple(names)
        self.template = template
        where = f"lesson script template {template!r}" if template else "lesson script context"
        super().__init__(f"{where} is missing required variable(s): {', '.join(self.names)}")


# -------------------------------------------------------------------- context


class CodeSample(DomainModel):
    """A code or terminal block. Only rendered when supplied."""

    code: NonEmptyStr
    language: str = Field(default="", max_length=32, pattern=r"^[A-Za-z0-9_+#.-]*$")
    caption: str | None = None

    @field_validator("code")
    @classmethod
    def _normalize(cls, value: str) -> str:
        value = value.replace("\r\n", "\n").strip("\n")
        if not value.strip():
            raise ValueError("code must not be blank")
        return value

    @property
    def fence(self) -> str:
        """Backtick fence longer than any backtick run inside the code."""
        longest = max((len(run) for run in re.findall(r"`+", self.code)), default=0)
        return "`" * max(3, longest + 1)


class ConceptPoint(DomainModel):
    """One idea in the concept explanation. ``example`` is a plain-language example."""

    heading: NonEmptyStr
    explanation: NonEmptyStr
    example: str | None = None
    code: CodeSample | None = None


_MARKER_UNSAFE = re.compile(r"\||-->|<!--|[\r\n]")
MAX_DEMO_SEGMENTS = 8


class DemoSegment(DomainModel):
    """One narrate-over-demo shot of a screen_capture demo (demo-heavy technical lessons).

    ``heading`` is the concept / tool / feature this shot introduces; ``samples``
    are the terminal commands typed on camera while the narration explains them.
    """

    heading: NonEmptyStr
    keyword: str | None = None  # short side-panel keyword (e.g. "docker run")
    steps: list[NonEmptyStr] = Field(default_factory=list)
    samples: list[CodeSample] = Field(default_factory=list)

    @property
    def marker_concept(self) -> str:
        """``heading`` safe inside a section marker (no ``|``, ``-->`` or newlines)."""
        return " ".join(_MARKER_UNSAFE.sub(" ", self.heading).split())[:120]

    @property
    def marker_keyword(self) -> str:
        return " ".join(_MARKER_UNSAFE.sub(" ", self.keyword or "").split())[:60]


class LessonScriptContext(DomainModel):
    """Everything a lesson script template can substitute."""

    course_title: NonEmptyStr
    lesson_id: str = Field(pattern=_LESSON_ID)
    lesson_title: NonEmptyStr
    lesson_type: LessonType = "theory"
    practical: bool = False
    duration_minutes: int = Field(ge=MIN_LESSON_MINUTES, le=MAX_LESSON_MINUTES)
    hook: str | None = None  # opening line, e.g. the lesson summary
    objectives: list[NonEmptyStr] = Field(default_factory=list)  # learning outcome descriptions
    prerequisites: list[NonEmptyStr] = Field(default_factory=list)  # earlier lesson ids / titles
    concepts: list[ConceptPoint] = Field(min_length=1)
    demo: DemoPlan = Field(default_factory=DemoPlan)
    demo_samples: list[CodeSample] = Field(default_factory=list)
    # Demo-heavy technical lessons: one screen_capture section per segment (demo_01, demo_02, ...).
    demo_segments: list[DemoSegment] = Field(default_factory=list, max_length=MAX_DEMO_SEGMENTS)
    practice: PracticePlan | None = None
    exercise_samples: list[CodeSample] = Field(default_factory=list)
    takeaways: list[NonEmptyStr] = Field(default_factory=list)
    next_lesson_title: str | None = None
    physical_skill: bool = False
    brand_name: str | None = None  # placeholder, filled from the brand kit
    presenter_name: str | None = None

    @model_validator(mode="after")
    def _no_footage_for_physical_skills(self) -> LessonScriptContext:
        if self.physical_skill and self.demo.kind == "screen_capture":
            raise ValueError(
                "physical-skill lessons cannot use a screen_capture demo: there is no real "
                "footage of the technique to record"
            )
        if self.demo_segments and self.demo.kind != "screen_capture":
            raise ValueError("demo_segments are screen_capture shots: the lesson demo must be screen_capture")
        return self

    # -- derived values used by the templates --------------------------------

    @property
    def season_number(self) -> int:
        return int(self.lesson_id[1:3])

    @property
    def lesson_number(self) -> int:
        return int(self.lesson_id[4:6])

    @property
    def family(self) -> TemplateFamily:
        return template_family(self)

    @property
    def has_demo(self) -> bool:
        return self.demo.kind != "none"

    @property
    def demo_shot(self) -> ShotKind:
        return DEMO_SHOT[self.demo.kind]

    @property
    def demo_heading(self) -> str:
        return DEMO_HEADINGS[self.demo.kind]

    @property
    def demo_guidance(self) -> str:
        return DEMO_GUIDANCE[self.demo.kind]

    @property
    def illustration_note(self) -> str | None:
        return ILLUSTRATION_NOTE if self.physical_skill and self.has_demo else None

    @property
    def practice_modality(self) -> PracticeModality:
        return self.practice.modality if self.practice is not None else "none"

    @property
    def practice_guidance(self) -> str:
        return PRACTICE_GUIDANCE[self.practice_modality]

    @property
    def supervised_practice_note(self) -> str | None:
        note = self.practice.physical_practice_note if self.practice is not None else None
        if note and note.strip():
            return note.strip()
        return PHYSICAL_PRACTICE_NOTE if self.physical_skill else None

    @property
    def has_exercise(self) -> bool:
        return self.practice_modality != "none" or self.supervised_practice_note is not None

    @classmethod
    def from_lesson(
        cls,
        lesson: Lesson,
        *,
        course_title: str,
        concepts: Sequence[ConceptPoint | Mapping[str, Any]],
        outcomes: Iterable[LearningOutcome] = (),
        physical_skill: bool = False,
        **extra: Any,
    ) -> LessonScriptContext:
        """Build a context from a curriculum :class:`Lesson`.

        ``outcomes`` (usually ``course.learning_outcomes``) supplies objective
        text for the lesson's outcome ids; ``extra`` sets any other field.
        """
        descriptions = {o.id: o.description for o in outcomes}
        data: dict[str, Any] = {
            "course_title": course_title,
            "lesson_id": lesson.id,
            "lesson_title": lesson.title,
            "lesson_type": lesson.type,
            "practical": lesson.practical,
            "duration_minutes": lesson.duration_minutes,
            "hook": lesson.summary,
            "objectives": [descriptions[i] for i in lesson.learning_outcome_ids if i in descriptions],
            "prerequisites": list(lesson.prerequisites),
            "concepts": list(concepts),
            "demo": lesson.demo,
            "practice": lesson.practice,
            "physical_skill": physical_skill,
            **extra,
        }
        return _coerce_context(data)


# ------------------------------------------------------------------ selection


def template_family(lesson: Lesson | LessonScriptContext | str) -> TemplateFamily:
    """Template family for a lesson, a context, or a bare lesson type."""
    if isinstance(lesson, str):
        lesson_type, practical = lesson, False
    elif isinstance(lesson, LessonScriptContext):
        lesson_type, practical = lesson.lesson_type, lesson.practical
    else:
        lesson_type, practical = lesson.type, bool(getattr(lesson, "practical", False))
    family = LESSON_TYPE_FAMILY.get(lesson_type)
    if family is None:
        raise LessonTemplateError(
            f"unknown lesson type {lesson_type!r}; expected one of {sorted(LESSON_TYPE_FAMILY)}"
        )
    if family == "theory" and practical:
        return "hands_on"
    return family


def select_template(lesson: Lesson | LessonScriptContext | str) -> str:
    """Template file name (relative to :data:`TEMPLATE_DIR`) for a lesson."""
    return FAMILY_TEMPLATES[template_family(lesson)]


# ------------------------------------------------------------------ rendering


@lru_cache(maxsize=1)
def _environment() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        undefined=StrictUndefined,
        autoescape=False,  # markdown output, not HTML
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )


def _coerce_context(value: LessonScriptContext | Mapping[str, Any]) -> LessonScriptContext:
    if isinstance(value, LessonScriptContext):
        return value
    try:
        return LessonScriptContext.model_validate(value)
    except ValidationError as exc:
        missing = [".".join(str(p) for p in err["loc"]) for err in exc.errors() if err["type"] == "missing"]
        if missing:
            raise MissingTemplateVariableError(missing) from exc
        raise LessonTemplateError(f"invalid lesson script context: {exc}") from exc


def _undefined_name(exc: UndefinedError) -> str:
    message = str(exc.message or exc)
    match = _UNDEFINED_ATTR.search(message) or _UNDEFINED_NAME.search(message)
    return match.group(1) if match else message


def render_template(template: str, variables: Mapping[str, Any]) -> str:
    """Render a lesson script template with raw variables.

    Raises :class:`MissingTemplateVariableError` naming the first variable the
    template needed but did not get, and :class:`LessonTemplateError` for an
    unknown template.
    """
    try:
        text = _environment().get_template(template).render(**variables)
    except TemplateNotFound as exc:
        raise LessonTemplateError(f"unknown lesson script template {exc.name!r}") from exc
    except UndefinedError as exc:
        raise MissingTemplateVariableError([_undefined_name(exc)], template=template) from exc
    return tidy_markdown(text)


def render_lesson_script(
    lesson_ctx: LessonScriptContext | Mapping[str, Any], *, template: str | None = None
) -> str:
    """Render a lesson script as markdown.

    ``lesson_ctx`` may be a context or a plain mapping (validated; missing
    fields raise :class:`MissingTemplateVariableError`). ``template`` overrides
    :func:`select_template`.
    """
    ctx = _coerce_context(lesson_ctx)
    return render_template(template or select_template(ctx), {"lesson": ctx})


# ------------------------------------------------------------ markdown helpers


def _fence_states(lines: Iterable[str]) -> Iterator[tuple[str, bool]]:
    """Yield ``(line, inside_code_fence)``; fence lines count as inside."""
    fence: str | None = None
    for line in lines:
        stripped = line.strip()
        if fence is None:
            match = _FENCE_OPEN.match(stripped)
            if match:
                fence = match.group(1)
                yield line, True
            else:
                yield line, False
        else:
            if stripped and stripped == fence[0] * len(stripped) and len(stripped) >= len(fence):
                fence = None
            yield line, True


def tidy_markdown(text: str) -> str:
    """Strip trailing spaces and collapse blank-line runs, leaving code blocks untouched."""
    out: list[str] = []
    for line, fenced in _fence_states(text.splitlines()):
        if fenced:
            out.append(line)
            continue
        line = line.rstrip()
        if not line and (not out or out[-1] == ""):
            continue
        out.append(line)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) + "\n"


@dataclass(frozen=True)
class SectionMarker:
    """A parsed ``<!-- section: ... | shot: ... -->`` marker."""

    section: str
    shot: str
    line: int  # 0-based line number in the script
    attrs: Mapping[str, str] = field(default_factory=dict)  # every key, including section/shot


def parse_section_markers(markdown: str) -> list[SectionMarker]:
    """Section markers in document order (markers inside code blocks are ignored)."""
    markers: list[SectionMarker] = []
    for number, (line, fenced) in enumerate(_fence_states(markdown.splitlines())):
        if fenced:
            continue
        match = _MARKER.match(line.strip())
        if not match:
            continue
        attrs: dict[str, str] = {}
        for part in match.group(1).split("|"):
            key, sep, value = part.partition(":")
            if sep:
                attrs[key.strip()] = value.strip()
        if "section" in attrs and "shot" in attrs:
            markers.append(SectionMarker(attrs["section"], attrs["shot"], number, attrs))
    return markers


__all__ = [
    "DEMO_GUIDANCE",
    "DEMO_HEADINGS",
    "DEMO_SHOT",
    "MAX_DEMO_SEGMENTS",
    "DemoSegment",
    "FAMILY_TEMPLATES",
    "ILLUSTRATION_NOTE",
    "LESSON_TYPE_FAMILY",
    "PRACTICE_GUIDANCE",
    "SECTION_ORDER",
    "SHOT_KINDS",
    "TEMPLATE_DIR",
    "TEMPLATE_FAMILIES",
    "CodeSample",
    "ConceptPoint",
    "DemoKind",
    "LessonScriptContext",
    "LessonTemplateError",
    "MissingTemplateVariableError",
    "SectionMarker",
    "SectionName",
    "ShotKind",
    "TemplateFamily",
    "parse_section_markers",
    "render_lesson_script",
    "render_template",
    "select_template",
    "template_family",
    "tidy_markdown",
]
