"""Diagram_Spec diagram model (task 17.4; Req 31.1-31.3).

One :class:`DiagramModel` describes one Visual. Every part is a frozen
dataclass, so a parsed model can be cached, hashed and shared safely.

Items parsed from text keep their 1-based source ``line``. The line is metadata
for error reporting (``spec/validate.py`` names the defective line, Req 31.2)
and is excluded from ``==`` and hashing, so a parsed model equals one built in
code with the same content.

:func:`equivalent` implements the equivalence of Req 31.3: same Visual type,
same elements (keyed by id) with the same categories, labels and icons, same
connections (a set keyed by ``(src, dst, label, direction)``), and the same
Build_Steps in the same order tied to the same narrated words. Category labels
and code blocks are compared too, since they are part of what the spec
declares. Layout hints (``slot``), the Visual id, the title and source lines
are not part of equivalence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

VisualType = Literal[
    "architecture",
    "flow",
    "sequence",
    "layers",
    "comparison",
    "timeline",
    "before_after",
    "icon_composition",
    "code_highlight",
    "comparison_table",
]
Arrow = Literal["->", "<-", "<->", "--"]
StepAction = Literal["show", "highlight", "zoom", "pan"]

#: The Visual types of Req 31.1, in grammar order.
VISUAL_TYPES: tuple[str, ...] = (
    "architecture",
    "flow",
    "sequence",
    "layers",
    "comparison",
    "timeline",
    "before_after",
    "icon_composition",
    "code_highlight",
    "comparison_table",
)
#: Connection directions: forward, backward, both ways, undirected.
ARROWS: tuple[str, ...] = ("->", "<-", "<->", "--")
STEP_ACTIONS: tuple[str, ...] = ("show", "highlight", "zoom", "pan")

IDENT_PATTERN = r"[A-Za-z][A-Za-z0-9_.\-]*"
_IDENT_RE = re.compile(IDENT_PATTERN)


def is_ident(value: object) -> bool:
    """True if ``value`` matches the grammar's ``ident`` (ASCII letter, then letters, digits, ``_ - .``)."""
    return isinstance(value, str) and _IDENT_RE.fullmatch(value) is not None


@dataclass(frozen=True)
class Category:
    """An element category; its colour and shape are assigned later by ``palette.py``."""

    id: str
    label: str
    line: int | None = field(default=None, compare=False, hash=False, repr=False)


@dataclass(frozen=True)
class Element:
    """A diagram node: ``node <id> : <category> "label" [icon=<id>] [slot=<int>[,<int>]]``."""

    id: str
    category: str
    label: str
    icon: str | None = None
    slot: tuple[int, ...] | None = None  # 1 or 2 non-negative ints (layout hint)
    line: int | None = field(default=None, compare=False, hash=False, repr=False)


@dataclass(frozen=True)
class Connection:
    """An edge between two elements; ``arrow`` is its direction."""

    src: str
    arrow: Arrow
    dst: str
    label: str | None = None
    line: int | None = field(default=None, compare=False, hash=False, repr=False)


@dataclass(frozen=True)
class CodeBlock:
    """A script code block shown by a code highlight: ``code <id> lines=<start>-<end>`` (1-based, inclusive)."""

    id: str
    start_line: int
    end_line: int
    line: int | None = field(default=None, compare=False, hash=False, repr=False)


@dataclass(frozen=True)
class BuildStep:
    """A Build_Step anchored to a narrated word: ``word_index`` is 0-based within the beat's narration."""

    action: StepAction
    target: str
    beat_id: str
    word_index: int
    line: int | None = field(default=None, compare=False, hash=False, repr=False)


@dataclass(frozen=True)
class DiagramModel:
    """A parsed Diagram_Spec (one Visual)."""

    visual_type: VisualType
    visual_id: str
    title: str | None = None
    categories: tuple[Category, ...] = ()
    elements: tuple[Element, ...] = ()
    connections: tuple[Connection, ...] = ()
    code_blocks: tuple[CodeBlock, ...] = ()
    steps: tuple[BuildStep, ...] = ()


@dataclass(frozen=True)
class SpecIssue:
    """One broken rule in a Diagram_Spec, naming the line and/or element (Req 31.2)."""

    rule: str
    message: str
    line: int | None = None
    element: str | None = None

    def __str__(self) -> str:
        where = []
        if self.line is not None:
            where.append(f"line {self.line}")
        if self.element is not None:
            where.append(f"element {self.element!r}")
        prefix = ", ".join(where)
        return f"{prefix}: [{self.rule}] {self.message}" if prefix else f"[{self.rule}] {self.message}"


class DiagramSpecError(ValueError):
    """A Diagram_Spec is invalid. ``issues`` lists every problem found; ``line``/``rule`` are the first's."""

    def __init__(self, issues: list[SpecIssue] | tuple[SpecIssue, ...]) -> None:
        if not issues:
            raise ValueError("DiagramSpecError needs at least one issue")
        self.issues: tuple[SpecIssue, ...] = tuple(issues)
        super().__init__("invalid Diagram_Spec: " + "; ".join(str(i) for i in self.issues))

    @property
    def line(self) -> int | None:
        return self.issues[0].line

    @property
    def rule(self) -> str:
        return self.issues[0].rule

    @property
    def element(self) -> str | None:
        return self.issues[0].element


def equivalent(a: DiagramModel, b: DiagramModel) -> bool:
    """Diagram model equivalence of Req 31.3 (see module docstring)."""
    return _signature(a) == _signature(b)


def _signature(m: DiagramModel) -> tuple[object, ...]:
    return (
        m.visual_type,
        {c.id: c.label for c in m.categories},
        {e.id: (e.category, e.label, e.icon) for e in m.elements},
        frozenset((c.src, c.dst, c.label, c.arrow) for c in m.connections),
        {c.id: (c.start_line, c.end_line) for c in m.code_blocks},
        [(s.action, s.target, s.beat_id, s.word_index) for s in m.steps],
    )
