"""Interactive widget specifications (task 22.2; Req 5.10).

A widget spec is the JSON a frontend needs to render one interactive exercise.
Types (a Pydantic discriminated union on ``type``):

* ``code_editor``: starter code + what is checked (optionally runs in the lesson sandbox);
* ``fill_in_blank``: text / code with ``[[b1]]`` placeholders and accepted answers;
* ``drag_drop``: ``match`` items to targets or ``order`` items (keyboard alternative required);
* ``terminal_emulator``: a shell bound to the lesson's sandbox spec (``sandbox_lesson_id``);
* ``case_brief``: law-style structured brief (facts, issue, rule, application, conclusion);
* ``scenario_chat``: role-play with a persona, learner goals and a rubric;
* ``problem``: numeric / calculation answer with an absolute or relative tolerance;
* ``document_editor``: markdown document with required headings and a word count.

Every widget carries :class:`Accessibility` hints (aria label, screen-reader
description, keyboard alternative).

Generation (:class:`WidgetDesigner`) is deterministic first: the lesson's
:class:`~ddi_ai.models.course.PracticePlan` modality picks the widget types
(:func:`plan_widget_types`) and the lesson script (``script.json``) supplies
code / terminal samples (code editor starter, fill-in-blank, terminal commands)
and demo steps (ordering). The LLM is asked only to fill content that cannot be
derived (case facts, persona, problem numbers, document template); without an
LLM, or when its draft is unusable, a fallback built from the practice plan is
used, and a ``problem`` widget is dropped rather than given an invented answer.

Storage: ``courses/<slug>/widgets/<lesson_id>.json`` (:class:`LessonWidgets`).
JSON Schema for the frontend: :func:`export_schema` writes
``ddi_ai/interactive/schema/widgets.schema.json``::

    python -m ddi_ai.interactive.widget_specs --export-schema [--out PATH]
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from ddi_ai.agents.base import SubAgent
from ddi_ai.agents.sandbox_builder import needs_sandbox, sandbox_spec_key
from ddi_ai.assessment.models import RubricCriterion
from ddi_ai.cache.reuse import fingerprint, forget, remember, reusable_outputs, route_model
from ddi_ai.llm.client import LLMClient
from ddi_ai.llm.errors import BudgetExceededError, LLMAccountError, LLMConfigError, LLMError
from ddi_ai.models.base import DomainModel, Identifier, NonEmptyStr, StorageKey, find_duplicates
from ddi_ai.models.course import Lesson
from ddi_ai.models.practice import PracticeModality
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
WIDGETS_DIR = "widgets"
REUSE_STAGE = "widgets"  # ddi_ai.cache.reuse record folder
SCHEMA_PATH = Path(__file__).resolve().parent / "schema" / "widgets.schema.json"
SCHEMA_ID = "https://ddi-ai.local/schema/widgets.schema.json"
BLANK_PATTERN = re.compile(r"\[\[([a-z0-9][a-z0-9_-]*)\]\]")
MAX_SAMPLE_LINES = 12
MAX_TEXT_CHARS = 1500
MAX_ITEMS = 10
DEFAULT_DOCUMENT_HEADINGS = ("Summary", "Analysis", "Recommendation")
DEFAULT_DOCUMENT_MIN_WORDS = 120
CASE_BRIEF_FIELDS = (
    ("facts", "Facts", "The facts that matter, in your own words."),
    ("issue", "Issue", "The question that has to be decided."),
    ("rule", "Rule", "The rule or principle that applies."),
    ("application", "Application", "How the rule applies to these facts."),
    ("conclusion", "Conclusion", "Your answer to the issue."),
)
DEFAULT_RUBRIC = ("Identifies the key issue", "Applies the lesson's principle to the facts")

_LESSON_ID = r"^s\d{2}e\d{2}$"
_SLUG = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
_LANGUAGE = r"^[A-Za-z0-9_+#.-]*$"

WidgetType = Literal[
    "code_editor",
    "fill_in_blank",
    "drag_drop",
    "terminal_emulator",
    "case_brief",
    "scenario_chat",
    "problem",
    "document_editor",
]
WidgetSource = Literal["deterministic", "llm", "fallback"]

# ================================================================ models


class Accessibility(DomainModel):
    """Hints for assistive technology. ``keyboard_alternative`` is required for drag-drop."""

    aria_label: NonEmptyStr = Field(max_length=200)
    description: str = Field(default="", max_length=600)  # screen-reader instructions
    keyboard_alternative: str | None = Field(default=None, max_length=600)
    live_region: bool = False  # output / chat messages announced politely


class _WidgetBase(DomainModel):
    id: Identifier
    lesson_id: str = Field(pattern=_LESSON_ID)
    title: NonEmptyStr = Field(max_length=200)
    instructions: NonEmptyStr
    learning_outcome_ids: list[Identifier] = Field(default_factory=list)
    accessibility: Accessibility
    source: WidgetSource = "deterministic"


class CodeEditorWidget(_WidgetBase):
    type: Literal["code_editor"] = "code_editor"
    language: str = Field(default="", max_length=32, pattern=_LANGUAGE)
    starter_code: str = ""
    checks: list[NonEmptyStr] = Field(default_factory=list)  # what the grader / tests look for
    sandbox_lesson_id: str | None = Field(default=None, pattern=_LESSON_ID)  # run code in this sandbox
    has_reference_solution: bool = False  # the solution is never in the learner-facing spec


class Blank(DomainModel):
    id: Identifier
    answers: list[NonEmptyStr] = Field(min_length=1)  # accepted answers
    case_sensitive: bool = False
    hint: str | None = None

    def accepts(self, value: str) -> bool:
        given = " ".join(value.split())
        if self.case_sensitive:
            return any(given == " ".join(a.split()) for a in self.answers)
        return any(given.casefold() == " ".join(a.split()).casefold() for a in self.answers)


class FillInBlankWidget(_WidgetBase):
    type: Literal["fill_in_blank"] = "fill_in_blank"
    text: NonEmptyStr  # placeholders: [[b1]], [[b2]], ...
    blanks: list[Blank] = Field(min_length=1)
    monospace: bool = False  # render as code
    language: str = Field(default="", max_length=32, pattern=_LANGUAGE)

    @model_validator(mode="after")
    def _placeholders(self) -> FillInBlankWidget:
        found = BLANK_PATTERN.findall(self.text)
        if dupes := find_duplicates(found):
            raise ValueError(f"fill_in_blank {self.id!r}: placeholders used more than once {dupes}")
        ids = [b.id for b in self.blanks]
        if dupes := find_duplicates(ids):
            raise ValueError(f"fill_in_blank {self.id!r}: duplicate blank ids {dupes}")
        if sorted(found) != sorted(ids):
            raise ValueError(
                f"fill_in_blank {self.id!r}: placeholders {sorted(found)} do not match blanks {sorted(ids)}"
            )
        return self

    def check(self, answers: Mapping[str, str]) -> dict[str, bool]:
        return {b.id: b.accepts(answers.get(b.id, "")) for b in self.blanks}


class DragItem(DomainModel):
    id: Identifier
    text: NonEmptyStr


class DropTarget(DomainModel):
    id: Identifier
    label: NonEmptyStr


class DragDropWidget(_WidgetBase):
    type: Literal["drag_drop"] = "drag_drop"
    mode: Literal["match", "order"]
    items: list[DragItem] = Field(min_length=2, max_length=MAX_ITEMS)  # display order (shuffled)
    targets: list[DropTarget] = Field(default_factory=list)  # match mode
    matches: dict[str, str] = Field(default_factory=dict)  # item id -> target id (match mode)
    correct_order: list[str] = Field(default_factory=list)  # item ids (order mode)

    @model_validator(mode="after")
    def _answers(self) -> DragDropWidget:
        ids = [i.id for i in self.items]
        if dupes := find_duplicates(ids):
            raise ValueError(f"drag_drop {self.id!r}: duplicate item ids {dupes}")
        if not (self.accessibility.keyboard_alternative or "").strip():
            raise ValueError(f"drag_drop {self.id!r} needs a keyboard alternative")
        if self.mode == "order":
            if self.targets or self.matches:
                raise ValueError(f"drag_drop {self.id!r}: order mode uses correct_order only")
            if len(self.correct_order) != len(ids) or set(self.correct_order) != set(ids):
                raise ValueError(f"drag_drop {self.id!r}: correct_order must list every item exactly once")
        else:
            if self.correct_order:
                raise ValueError(f"drag_drop {self.id!r}: match mode uses matches only")
            target_ids = [t.id for t in self.targets]
            if not target_ids:
                raise ValueError(f"drag_drop {self.id!r}: match mode needs targets")
            if dupes := find_duplicates(target_ids):
                raise ValueError(f"drag_drop {self.id!r}: duplicate target ids {dupes}")
            if set(self.matches) != set(ids):
                raise ValueError(f"drag_drop {self.id!r}: every item needs exactly one target")
            unknown = sorted(t for t in self.matches.values() if t not in target_ids)
            if unknown:
                raise ValueError(f"drag_drop {self.id!r}: unknown targets {unknown}")
        return self

    def check(self, answer: Sequence[str] | Mapping[str, str]) -> bool:
        if self.mode == "order":
            return list(answer) == self.correct_order
        return dict(answer) == self.matches  # type: ignore[arg-type]


class TerminalEmulatorWidget(_WidgetBase):
    type: Literal["terminal_emulator"] = "terminal_emulator"
    sandbox_lesson_id: str = Field(pattern=_LESSON_ID)  # lesson whose sandbox spec backs the terminal
    sandbox_spec_key: StorageKey | None = None  # courses/<slug>/sandboxes/<lesson_id>.json
    shell: str = Field(default="bash", pattern=r"^[a-z0-9_-]{1,16}$")
    prompt: str = Field(default="$ ", max_length=32)
    suggested_commands: list[NonEmptyStr] = Field(default_factory=list)


class BriefField(DomainModel):
    id: Identifier
    label: NonEmptyStr
    guidance: str = ""
    required: bool = True
    min_words: int = Field(default=0, ge=0, le=2000)


class CaseBriefWidget(_WidgetBase):
    type: Literal["case_brief"] = "case_brief"
    case_title: NonEmptyStr
    facts: NonEmptyStr
    brief_fields: list[BriefField] = Field(min_length=2)  # e.g. issue, rule, application, conclusion
    rubric: list[RubricCriterion] = Field(min_length=2)
    disclaimer: str | None = None  # e.g. "educational analysis, not legal advice"

    @model_validator(mode="after")
    def _unique_fields(self) -> CaseBriefWidget:
        if dupes := find_duplicates([f.id for f in self.brief_fields]):
            raise ValueError(f"case_brief {self.id!r}: duplicate field ids {dupes}")
        return self


class Persona(DomainModel):
    name: NonEmptyStr
    role: NonEmptyStr
    background: str = ""
    tone: str = ""


class ScenarioChatWidget(_WidgetBase):
    type: Literal["scenario_chat"] = "scenario_chat"
    persona: Persona
    opening_line: NonEmptyStr
    learner_goals: list[NonEmptyStr] = Field(min_length=1)
    rubric: list[RubricCriterion] = Field(min_length=2)
    max_turns: int = Field(default=10, ge=2, le=40)
    safety_note: str | None = None


class ProblemWidget(_WidgetBase):
    type: Literal["problem"] = "problem"
    statement: NonEmptyStr
    answer: float
    tolerance: float = Field(default=0.0, ge=0.0)
    relative: bool = False  # tolerance is a fraction of |answer|
    unit: str | None = None
    hints: list[NonEmptyStr] = Field(default_factory=list)
    explanation: str = ""  # shown after the learner submits

    @model_validator(mode="after")
    def _finite(self) -> ProblemWidget:
        if not math.isfinite(self.answer) or not math.isfinite(self.tolerance):
            raise ValueError(f"problem {self.id!r}: answer and tolerance must be finite numbers")
        return self

    def check(self, value: float) -> bool:
        if not math.isfinite(value):
            return False
        allowed = self.tolerance * abs(self.answer) if self.relative else self.tolerance
        return abs(value - self.answer) <= allowed + 1e-12


class DocumentEditorWidget(_WidgetBase):
    type: Literal["document_editor"] = "document_editor"
    template_markdown: str = ""
    required_headings: list[NonEmptyStr] = Field(default_factory=list)
    min_words: int = Field(default=0, ge=0, le=20000)
    max_words: int | None = Field(default=None, ge=1, le=20000)
    rubric: list[RubricCriterion] = Field(default_factory=list)

    @model_validator(mode="after")
    def _word_limits(self) -> DocumentEditorWidget:
        if self.max_words is not None and self.max_words < self.min_words:
            raise ValueError(f"document_editor {self.id!r}: max_words is below min_words")
        return self


Widget = Annotated[
    Union[
        CodeEditorWidget,
        FillInBlankWidget,
        DragDropWidget,
        TerminalEmulatorWidget,
        CaseBriefWidget,
        ScenarioChatWidget,
        ProblemWidget,
        DocumentEditorWidget,
    ],
    Field(discriminator="type"),
]


class LessonWidgets(DomainModel):
    """``courses/<slug>/widgets/<lesson_id>.json``: every widget of one lesson."""

    schema_version: int = SCHEMA_VERSION
    course_slug: str = Field(pattern=_SLUG, max_length=255)
    lesson_id: str = Field(pattern=_LESSON_ID)
    practice_modality: PracticeModality = "none"
    widgets: list[Widget] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ids(self) -> LessonWidgets:
        if dupes := find_duplicates([w.id for w in self.widgets]):
            raise ValueError(f"lesson {self.lesson_id}: duplicate widget ids {dupes}")
        wrong = [w.id for w in self.widgets if w.lesson_id != self.lesson_id]
        if wrong:
            raise ValueError(f"lesson {self.lesson_id}: widgets {wrong} belong to another lesson")
        return self


# ================================================================ schema


def widgets_json_schema() -> dict[str, Any]:
    """JSON Schema (draft 2020-12) of :class:`LessonWidgets`, including every widget type."""
    schema = LessonWidgets.model_json_schema()
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": SCHEMA_ID, **schema}


def export_schema(path: str | Path = SCHEMA_PATH) -> Path:
    """Write the widget JSON Schema to ``path`` (default ``ddi_ai/interactive/schema/widgets.schema.json``)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(widgets_json_schema(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


# ================================================================ storage


def widgets_key(course_slug: str, lesson_id: str) -> str:
    return f"courses/{course_slug}/{WIDGETS_DIR}/{lesson_id}.json"


def save_widgets(storage: FileStorage, doc: LessonWidgets) -> str:
    return storage.save(widgets_key(doc.course_slug, doc.lesson_id), (doc.to_json() + "\n").encode("utf-8"))


def load_widgets(storage: FileStorage, course_slug: str, lesson_id: str) -> LessonWidgets:
    return LessonWidgets.from_json(storage.read_bytes(widgets_key(course_slug, lesson_id)))


# ================================================================ mapping

# Practice modality -> widget types (deterministic). "drag_drop" means "order the demo steps".
MODALITY_WIDGETS: dict[str, tuple[WidgetType, ...]] = {
    "terminal_sandbox": ("terminal_emulator", "fill_in_blank"),
    "code_sandbox": ("code_editor", "fill_in_blank"),
    "spreadsheet_task": ("problem",),
    "document_task": ("document_editor",),
    "case_analysis": ("case_brief",),
    "scenario_chat": ("scenario_chat",),
    "problem_set": ("problem",),
    "simulation": ("drag_drop",),
    "lab_simulation": ("drag_drop",),
    "design_task": ("document_editor",),
    "quiz_only": ("drag_drop",),
    "none": ("drag_drop",),
}
# Widget types whose content comes from the LLM (the rest is derived from the script / plan).
LLM_CONTENT_TYPES = frozenset({"case_brief", "scenario_chat", "problem", "document_editor"})


@dataclass(frozen=True)
class ScriptSampleRef:
    section: str
    kind: str  # "code" | "terminal"
    language: str
    code: str
    commands: tuple[str, ...] = ()


def _script_mapping(script: Any) -> dict[str, Any]:
    if script is None:
        return {}
    if hasattr(script, "to_dict"):
        return script.to_dict()
    if isinstance(script, (str, bytes)):
        return json.loads(script)
    return dict(script)


def script_samples(script: Any) -> list[ScriptSampleRef]:
    """Code / terminal samples of a ``script.json`` (document, mapping, JSON text or None)."""
    out: list[ScriptSampleRef] = []
    for sec in _script_mapping(script).get("sections") or []:
        if not isinstance(sec, Mapping):
            continue
        for s in sec.get("samples") or []:
            if not isinstance(s, Mapping) or not str(s.get("code") or "").strip():
                continue
            out.append(
                ScriptSampleRef(
                    section=str(sec.get("section") or ""),
                    kind="terminal" if s.get("kind") == "terminal" else "code",
                    language=re.sub(r"[^A-Za-z0-9_+#.-]", "", str(s.get("language") or ""))[:32],
                    code=str(s["code"]).replace("\r\n", "\n").strip("\n"),
                    commands=tuple(str(c) for c in s.get("commands") or [] if str(c).strip()),
                )
            )
    return out


def plan_widget_types(lesson: Lesson, script: Any = None) -> list[WidgetType]:
    """Widget types for a lesson, from its practice modality and script samples (no LLM).

    * fill-in-blank needs a code / terminal sample;
    * ordering (drag_drop) needs at least two demo steps;
    * a terminal / code lesson also gets an ordering widget when it has demo steps.
    """
    modality = lesson.practice.modality if lesson.practice is not None else "none"
    samples = script_samples(script)
    steps = list(lesson.demo.steps)
    out: list[WidgetType] = []
    for t in MODALITY_WIDGETS.get(modality, ()):
        if t == "fill_in_blank" and not samples:
            continue
        if t == "drag_drop" and len(steps) < 2:
            continue
        out.append(t)
    if modality in ("terminal_sandbox", "code_sandbox") and len(steps) >= 2:
        out.append("drag_drop")
    return list(dict.fromkeys(out))


# ================================================================ LLM drafts (lenient)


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


class RubricItemDraft(_Lenient):
    criterion: str = ""
    points: int = 1
    keywords: list[str] = Field(default_factory=list)

    @field_validator("keywords", mode="before")
    @classmethod
    def _kw(cls, value: Any) -> Any:
        return _str_list(value)


class BriefFieldDraft(_Lenient):
    label: str = ""
    guidance: str = ""


class CaseBriefDraft(_Lenient):
    case_title: str = ""
    facts: str = ""
    brief_fields: list[BriefFieldDraft] = Field(default_factory=list)
    rubric: list[RubricItemDraft] = Field(default_factory=list)


class ScenarioDraft(_Lenient):
    persona_name: str = ""
    persona_role: str = ""
    background: str = ""
    tone: str = ""
    opening_line: str = ""
    goals: list[str] = Field(default_factory=list)
    rubric: list[RubricItemDraft] = Field(default_factory=list)

    @field_validator("goals", mode="before")
    @classmethod
    def _goals(cls, value: Any) -> Any:
        return _str_list(value)


class ProblemDraft(_Lenient):
    statement: str = ""
    answer: float | str | None = None
    tolerance: float | str | None = None
    relative: bool = False
    unit: str | None = None
    explanation: str = ""
    hints: list[str] = Field(default_factory=list)

    @field_validator("hints", mode="before")
    @classmethod
    def _hints(cls, value: Any) -> Any:
        return _str_list(value)


class DocumentDraft(_Lenient):
    template_markdown: str = ""
    required_headings: list[str] = Field(default_factory=list)
    min_words: int | None = None
    rubric: list[RubricItemDraft] = Field(default_factory=list)

    @field_validator("required_headings", mode="before")
    @classmethod
    def _headings(cls, value: Any) -> Any:
        return _str_list(value)


class WidgetContentDraft(_Lenient):
    case_brief: CaseBriefDraft | None = None
    scenario_chat: ScenarioDraft | None = None
    problem: ProblemDraft | None = None
    document_editor: DocumentDraft | None = None


# ================================================================ generator


def _clean(text: Any, limit: int = MAX_TEXT_CHARS) -> str:
    return " ".join(str(text or "").split())[:limit]


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(float(value)) else None
    match = re.search(r"[-+]?\d[\d,]*(?:\.\d+)?(?:[eE][-+]?\d+)?|[-+]?\.\d+", str(value))
    if not match:
        return None
    try:
        number = float(match.group(0).replace(",", ""))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _rubric(drafts: Sequence[RubricItemDraft], fallback: Sequence[str], outcome: str | None) -> list[RubricCriterion]:
    items = [
        RubricCriterion(
            criterion=_clean(d.criterion, 300),
            points=min(max(int(d.points or 1), 1), 10),
            keywords=[k for k in (_clean(x, 60) for x in d.keywords) if k],
            learning_outcome_id=outcome,
        )
        for d in drafts
        if _clean(d.criterion)
    ]
    if len(items) >= 2:
        return items
    texts = [t for t in (_clean(x, 300) for x in fallback) if t] or list(DEFAULT_RUBRIC)
    if len(texts) < 2:
        texts.append(DEFAULT_RUBRIC[1])
    return [RubricCriterion(criterion=t, learning_outcome_id=outcome) for t in texts]


def _first_line(sample: ScriptSampleRef) -> tuple[int, str] | None:
    lines = sample.code.split("\n")
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped and not stripped.startswith(("#", "//", "--")):
            return i, line
    return None


def blank_out(sample: ScriptSampleRef) -> tuple[str, str] | None:
    """``(text with [[b1]], answer)``: the longest word-like token of the first real line (not its first word)."""
    if BLANK_PATTERN.search(sample.code):
        return None
    found = _first_line(sample)
    if found is None:
        return None
    index, line = found
    tokens = [(m.start(), m.end(), m.group(0)) for m in re.finditer(r"[A-Za-z_][A-Za-z0-9_.-]*", line)]
    prompt_offset = len(line) - len(line.lstrip("$> "))  # skip a "$ " prompt
    tokens = [t for t in tokens if t[0] >= prompt_offset]
    if not tokens:
        return None
    pool = tokens[1:] if len(tokens) > 1 else tokens
    start, end, word = max(pool, key=lambda t: (len(t[2]), -t[0]))
    lines = sample.code.split("\n")[:MAX_SAMPLE_LINES]
    if index >= len(lines):
        return None
    lines[index] = line[:start] + "[[b1]]" + line[end:]
    return "\n".join(lines), word


def _accessibility(kind: WidgetType, title: str, **extra: Any) -> Accessibility:
    hints: dict[str, tuple[str, str | None, bool]] = {
        "code_editor": (
            "Code editor. Tab inserts indentation; press Escape, then Tab, to move focus out of the editor.",
            "Use the Run and Check buttons, reachable with Tab, instead of keyboard shortcuts.",
            True,
        ),
        "fill_in_blank": ("Each blank is a labelled text field. Tab moves to the next blank.", None, False),
        "drag_drop": (
            "Arrange the items. Results are announced after you check your answer.",
            "Focus an item, press Space or Enter to pick it up, use the arrow keys to move it, and press "
            "Space or Enter to drop it. Each item also has Move up / Move down buttons (order) or a "
            "target dropdown (match).",
            True,
        ),
        "terminal_emulator": (
            "Terminal. Type a command and press Enter; new output is announced. "
            "Press Escape, then Tab, to leave the terminal.",
            "Suggested commands are buttons that copy the command into the terminal.",
            True,
        ),
        "case_brief": ("Form with one labelled text area per part of the brief.", None, False),
        "scenario_chat": (
            "Chat. Messages appear in a log that is announced; type your reply and press Enter to send.",
            "Shift+Enter adds a new line.",
            True,
        ),
        "problem": ("Enter a number in the answer field and press Check.", None, True),
        "document_editor": (
            "Markdown text editor. Required headings and the word count are listed below the editor.",
            None,
            True,
        ),
    }
    description, keyboard, live = hints[kind]
    data: dict[str, Any] = {
        "aria_label": f"{kind.replace('_', ' ').capitalize()}: {title}"[:200],
        "description": description,
        "keyboard_alternative": keyboard,
        "live_region": live,
        **extra,
    }
    return Accessibility(**data)


@dataclass
class WidgetBuildResult:
    widgets: LessonWidgets
    warnings: list[str] = field(default_factory=list)
    llm_used: bool = False
    storage_key: str | None = None
    reused: bool = False  # the saved widgets were made from the same inputs; no LLM call


class WidgetDesigner(SubAgent):
    """Interactive Designer: widget specs for one lesson (deterministic first, LLM for content)."""

    name = "interactive_designer"
    role = "interactive"

    def __init__(self, llm: LLMClient | None = None, *, prompt_version: str = "v1") -> None:
        super().__init__(llm, prompt_version=prompt_version)  # type: ignore[arg-type]

    async def build(
        self,
        lesson: Lesson,
        *,
        course_slug: str,
        course_title: str = "",
        script: Any = None,
        storage: FileStorage | None = None,
        force: bool = False,
    ) -> WidgetBuildResult:
        """Widgets for one lesson. With ``storage``, saved widgets made from the same inputs
        (:meth:`fingerprint`) are loaded instead of asking the LLM again, unless ``force``.
        A lesson whose LLM draft failed is not recorded as reusable (retried next run)."""
        warnings: list[str] = []
        types = plan_widget_types(lesson, script)
        samples = script_samples(script)
        need_llm = [t for t in types if t in LLM_CONTENT_TYPES]
        fp = self.fingerprint(lesson, course_slug, course_title, script, types)
        if not force and (reused := self._reusable(storage, course_slug, lesson.id, fp)) is not None:
            return reused
        draft: WidgetContentDraft | None = None
        if need_llm and self.llm is not None:
            draft = await self._ask(lesson, course_title, need_llm, script, warnings)
        elif need_llm:
            warnings.append(f"{lesson.id}: no LLM; {', '.join(need_llm)} built from the practice plan")

        widgets: list[Any] = []
        for t in types:
            try:
                w = self._widget(t, lesson, course_slug, samples, draft)
            except (ValidationError, ValueError) as exc:
                warnings.append(f"{lesson.id}: dropped {t} widget ({_first_error(exc)})")
                continue
            if w is None:
                warnings.append(f"{lesson.id}: no {t} widget (not enough material)")
                continue
            widgets.append(w)
        doc = LessonWidgets(
            course_slug=course_slug,
            lesson_id=lesson.id,
            practice_modality=lesson.practice.modality if lesson.practice is not None else "none",
            widgets=widgets,
            warnings=warnings,
        )
        key = save_widgets(storage, doc) if storage is not None else None
        if key is not None:
            if need_llm and self.llm is not None and draft is None:
                forget(storage, course_slug, REUSE_STAGE, lesson.id)  # LLM draft failed: retry next run
            else:
                remember(storage, course_slug, REUSE_STAGE, lesson.id, fp, [key])
        return WidgetBuildResult(widgets=doc, warnings=warnings, llm_used=draft is not None, storage_key=key)

    # ------------------------------------------------------------ reuse

    def fingerprint(self, lesson: Lesson, course_slug: str, course_title: str, script: Any, types: Sequence[str]) -> str:
        """Lesson plan + script content + planned widget types + prompt / model."""
        try:
            script_doc: Any = _script_mapping(script)
        except (TypeError, ValueError):
            script_doc = str(script)
        return fingerprint(
            "widgets",
            {
                "lesson": lesson.model_dump(mode="json"),
                "course_slug": course_slug,
                "course_title": course_title,
                "script": script_doc,
                "types": list(types),
                "llm": self.llm is not None,
                "prompt_version": self.prompt_version,
                "model": route_model(self.llm, self.role) if self.llm is not None else "",
            },
        )

    @staticmethod
    def _reusable(storage: FileStorage | None, course_slug: str, lesson_id: str, fp: str) -> WidgetBuildResult | None:
        outputs = reusable_outputs(storage, course_slug, REUSE_STAGE, lesson_id, fp)
        if outputs is None or storage is None:
            return None
        try:
            doc = load_widgets(storage, course_slug, lesson_id)
        except (OSError, ValueError):  # ValidationError is a ValueError
            return None
        logger.info("%s/%s: widget inputs unchanged; reused", course_slug, lesson_id)
        return WidgetBuildResult(widgets=doc, warnings=list(doc.warnings), storage_key=outputs[0], reused=True)

    # ------------------------------------------------------------ LLM

    def build_messages(
        self, lesson: Lesson, course_title: str, types: Sequence[str], script: Any
    ) -> list[dict[str, Any]]:
        p = lesson.practice
        narration = [
            {"section": str(s.get("section")), "narration": _clean(s.get("narration"), 800)}
            for s in _script_mapping(script).get("sections") or []
            if isinstance(s, Mapping) and str(s.get("section")) in ("concept", "demo", "exercise")
        ]
        lesson_data = {
            "id": lesson.id,
            "title": lesson.title,
            "summary": lesson.summary or "",
            "practice": {
                "modality": p.modality if p else "none",
                "task": (p.task if p else None) or "",
                "rubric": list(p.rubric) if p else [],
                "validator_hint": (p.validator_hint if p else None) or "",
            },
            "demo_steps": list(lesson.demo.steps),
            "script": narration,
        }
        messages = self.new_conversation()
        messages.append(
            {
                "role": "user",
                "content": self.prompt(
                    "widgets",
                    subject=course_title or lesson.title,
                    widget_types=", ".join(types),
                    lesson=json.dumps(lesson_data, ensure_ascii=False, separators=(",", ":")),
                ),
            }
        )
        return messages

    async def _ask(
        self, lesson: Lesson, course_title: str, types: Sequence[str], script: Any, warnings: list[str]
    ) -> WidgetContentDraft | None:
        try:
            draft, _ = await self.llm.complete_json(
                self.build_messages(lesson, course_title, types, script), WidgetContentDraft, role=self.role
            )
        except (BudgetExceededError, LLMConfigError, LLMAccountError):
            raise
        except LLMError as exc:
            warnings.append(f"{lesson.id}: widget content draft unusable ({exc}); using the practice plan")
            return None
        return draft

    # ------------------------------------------------------------ builders

    def _widget(
        self,
        kind: WidgetType,
        lesson: Lesson,
        slug: str,
        samples: Sequence[ScriptSampleRef],
        draft: WidgetContentDraft | None,
    ) -> Any:
        p = lesson.practice
        task = _clean(p.task if p else None) or _clean(lesson.summary) or f"Practice: {lesson.title}"
        outcomes = list(lesson.learning_outcome_ids)
        outcome = outcomes[0] if outcomes else None
        wid = f"{lesson.id}-{kind.replace('_', '-')}"
        base: dict[str, Any] = {"id": wid, "lesson_id": lesson.id, "learning_outcome_ids": outcomes}

        if kind == "terminal_emulator":
            commands: list[str] = []
            for s in samples:
                if s.kind == "terminal":
                    commands += list(s.commands) or [
                        ln.strip().lstrip("$ ").strip() for ln in s.code.split("\n") if ln.strip().startswith("$")
                    ]
            title = f"Terminal: {lesson.title}"
            return TerminalEmulatorWidget(
                **base,
                title=title[:200],
                instructions=task,
                sandbox_lesson_id=lesson.id,
                sandbox_spec_key=sandbox_spec_key(slug, lesson.id) if needs_sandbox(lesson) else None,
                suggested_commands=list(dict.fromkeys(c for c in commands if c))[:MAX_ITEMS],
                accessibility=_accessibility(kind, title),
            )

        if kind == "code_editor":
            code = next((s for s in samples if s.kind == "code" and s.section == "exercise"), None) or next(
                (s for s in samples if s.kind == "code"), None
            )
            title = f"Code: {lesson.title}"
            hint = _clean(p.validator_hint if p else None)
            return CodeEditorWidget(
                **base,
                title=title[:200],
                instructions=task,
                language=code.language if code else "",
                starter_code=code.code if code else "",
                checks=[hint] if hint else [],
                sandbox_lesson_id=lesson.id if needs_sandbox(lesson) else None,
                accessibility=_accessibility(kind, title),
            )

        if kind == "fill_in_blank":
            for s in samples:
                if (made := blank_out(s)) is not None:
                    text, answer = made
                    title = f"Complete the {'command' if s.kind == 'terminal' else 'code'}"
                    return FillInBlankWidget(
                        **base,
                        title=title,
                        instructions="Fill in the missing part, as shown in the lesson.",
                        text=text,
                        blanks=[Blank(id="b1", answers=[answer], case_sensitive=True)],
                        monospace=True,
                        language=s.language,
                        accessibility=_accessibility(kind, title),
                    )
            return None

        if kind == "drag_drop":
            steps = list(dict.fromkeys(_clean(x, 300) for x in lesson.demo.steps if _clean(x)))[:MAX_ITEMS]
            if len(steps) < 2:
                return None
            items = [DragItem(id=f"i{n}", text=t) for n, t in enumerate(steps, 1)]
            order = [i.id for i in items]
            shown = items[1::2] + items[0::2]  # deterministic, never the correct order for 2+ items
            if [i.id for i in shown] == order:
                shown = shown[::-1]
            title = "Put the steps in order"
            return DragDropWidget(
                **base,
                title=title,
                instructions=f"Order the steps of: {lesson.title}.",
                mode="order",
                items=shown,
                correct_order=order,
                accessibility=_accessibility(kind, title),
            )

        rubric_texts = list(p.rubric) if p else []
        if kind == "case_brief":
            d = draft.case_brief if draft and draft.case_brief else None
            facts = _clean(d.facts) if d else ""
            fields = [
                BriefField(id=f"f{n}", label=_clean(f.label, 80), guidance=_clean(f.guidance, 300))
                for n, f in enumerate(d.brief_fields if d else [], 1)
                if _clean(f.label)
            ]
            if len(fields) < 2:
                fields = [BriefField(id=i, label=label, guidance=g) for i, label, g in CASE_BRIEF_FIELDS]
            title = f"Case brief: {_clean(d.case_title, 150) if d and _clean(d.case_title) else lesson.title}"
            return CaseBriefWidget(
                **base,
                title=title[:200],
                instructions=task,
                case_title=(_clean(d.case_title, 200) if d else "") or lesson.title,
                facts=facts or task,
                brief_fields=fields,
                rubric=_rubric(d.rubric if d else [], rubric_texts, outcome),
                disclaimer="Educational analysis only; not advice for a real situation.",
                source="llm" if d and facts else "fallback",
                accessibility=_accessibility(kind, title),
            )

        if kind == "scenario_chat":
            d = draft.scenario_chat if draft and draft.scenario_chat else None
            use = bool(d and _clean(d.persona_role) and _clean(d.opening_line))
            title = f"Role-play: {lesson.title}"
            goals = [g for g in (_clean(x, 300) for x in (d.goals if d else [])) if g] or [task]
            return ScenarioChatWidget(
                **base,
                title=title[:200],
                instructions=task,
                persona=Persona(
                    name=(_clean(d.persona_name, 80) if use and d else "") or "Alex",
                    role=(_clean(d.persona_role, 120) if use and d else "") or "Person you are helping",
                    background=_clean(d.background, 600) if use and d else "",
                    tone=_clean(d.tone, 80) if use and d else "",
                ),
                opening_line=(_clean(d.opening_line, 400) if use and d else "")
                or "Hi, I could use some help with this. Where should we start?",
                learner_goals=goals[:MAX_ITEMS],
                rubric=_rubric(d.rubric if d else [], rubric_texts, outcome),
                source="llm" if use else "fallback",
                accessibility=_accessibility(kind, title),
            )

        if kind == "problem":
            d = draft.problem if draft and draft.problem else None
            answer = _number(d.answer) if d else None
            if d is None or answer is None or not _clean(d.statement):
                return None  # never invent a numeric answer
            tolerance = _number(d.tolerance) if d.tolerance is not None else None
            unit = _clean(d.unit, 30) or None
            title = f"Problem: {lesson.title}"
            return ProblemWidget(
                **base,
                title=title[:200],
                instructions="Work out the answer and enter it as a number"
                + (f" in {unit}." if unit else "."),
                statement=_clean(d.statement),
                answer=answer,
                tolerance=abs(tolerance) if tolerance is not None else 0.0,
                relative=bool(d.relative),
                unit=unit,
                hints=[h for h in (_clean(x, 300) for x in d.hints) if h][:5],
                explanation=_clean(d.explanation),
                source="llm",
                accessibility=_accessibility(kind, title),
            )

        if kind == "document_editor":
            d = draft.document_editor if draft and draft.document_editor else None
            headings = [h for h in (_clean(x, 100) for x in (d.required_headings if d else [])) if h]
            use = bool(d and headings)
            headings = headings or list(DEFAULT_DOCUMENT_HEADINGS)
            template = (d.template_markdown.strip() if use and d else "") or "\n\n".join(
                f"## {h}\n\nTODO" for h in headings
            )
            title = f"Write: {lesson.title}"
            min_words = d.min_words if use and d and d.min_words and d.min_words > 0 else DEFAULT_DOCUMENT_MIN_WORDS
            return DocumentEditorWidget(
                **base,
                title=title[:200],
                instructions=task,
                template_markdown=template[:6000],
                required_headings=headings[:MAX_ITEMS],
                min_words=min(min_words, 20000),
                rubric=_rubric(d.rubric if d else [], rubric_texts, outcome),
                source="llm" if use else "fallback",
                accessibility=_accessibility(kind, title),
            )
        raise ValueError(f"unknown widget type {kind!r}")


def _first_error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        errors = exc.errors()
        return str(errors[0].get("msg")) if errors else str(exc)
    return str(exc)


# ================================================================ CLI


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Interactive widget specs (task 22.2).")
    parser.add_argument("--export-schema", action="store_true", help="write the widgets JSON Schema")
    parser.add_argument("--out", default=str(SCHEMA_PATH), help=f"schema path (default: {SCHEMA_PATH})")
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.export_schema:
        parser.print_help()
        return 2
    path = export_schema(args.out)
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())


__all__ = [
    "LLM_CONTENT_TYPES",
    "MODALITY_WIDGETS",
    "SCHEMA_PATH",
    "Accessibility",
    "Blank",
    "BriefField",
    "CaseBriefWidget",
    "CodeEditorWidget",
    "DocumentEditorWidget",
    "DragDropWidget",
    "DragItem",
    "DropTarget",
    "FillInBlankWidget",
    "LessonWidgets",
    "Persona",
    "ProblemWidget",
    "ScenarioChatWidget",
    "TerminalEmulatorWidget",
    "Widget",
    "WidgetBuildResult",
    "WidgetContentDraft",
    "WidgetDesigner",
    "blank_out",
    "export_schema",
    "load_widgets",
    "plan_widget_types",
    "save_widgets",
    "script_samples",
    "widgets_json_schema",
    "widgets_key",
]
