"""Label grounding (task 17.16; Req 31.10, 31.11).

Every text label in a Visual must come from its sources: the narration of the
Explanation_Beats the Visual spans, the lesson's research facts, or the
lesson's recorded demo commands and output (Req 31.10). A label *matches* when
its normalised form is a contiguous substring of the normalised form of at
least one source (Req 31.11).

:func:`normalise` works one character at a time: compatibility decomposition
(NFKD), Unicode full case folding, then every punctuation (``P*``), separator
(``Z*``) and whitespace character is dropped. Because it is applied per
character, ``normalise(a + b) == normalise(a) + normalise(b)``, so any label
cut from a source always matches that source (Property 26). Symbols such as
``+``, ``$`` or ``→`` are not punctuation and are kept, so ``"C++"`` does not
match ``"C"``.

A label whose normalised form is empty (empty, whitespace-only or
punctuation-only) is the empty string, which is a substring of every string:
it matches as soon as there is at least one source, and never when there are
none. This keeps :func:`label_matches` an exact "iff" of the rule above.

:func:`diagram_labels` lists the labels of a :class:`DiagramModel` with the
Build_Step anchor at which each first appears; :func:`check_labels` turns the
unmatched ones into :class:`LabelMismatch` records carrying the label text,
Visual id, beat id and an ``mm:ss.s`` timestamp for the QA report.
"""

from __future__ import annotations

import math
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from ddi_ai.visuals.spec.model import DiagramModel

LabelKind = Literal["title", "category", "element", "connection"]

#: Resolves a Build_Step anchor ``(beat_id, word_index)`` to seconds from lesson start.
AnchorClock = Callable[[str, int], float]


# ================================================================ normalisation


def _drop(ch: str) -> bool:
    return ch.isspace() or unicodedata.category(ch)[0] in ("P", "Z")


def normalise(text: str) -> str:
    """``text`` case-folded with punctuation and whitespace removed (see module docstring)."""
    if not isinstance(text, str):
        raise TypeError(f"expected str, got {type(text).__name__}")
    out: list[str] = []
    for ch in text:
        for c in unicodedata.normalize("NFKD", ch).casefold():
            if not _drop(c):
                out.append(c)
    return "".join(out)


def label_matches(label: str, sources: Iterable[str]) -> bool:
    """True iff ``normalise(label)`` is a contiguous substring of ``normalise(s)`` for some source ``s``."""
    needle = normalise(label)
    return any(needle in normalise(source) for source in sources)


# ================================================================ timestamps


def format_timestamp(seconds: float) -> str:
    """Seconds as ``mm:ss.s`` rounded half up to a tenth; minutes grow past two digits.

    ``59.95`` becomes ``"01:00.0"``: rounding happens before splitting into
    minutes and seconds, so the seconds field is always ``00.0``-``59.9``.
    """
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds):
        raise ValueError(f"seconds must be a finite number >= 0, got {seconds!r}")
    if seconds < 0:
        raise ValueError(f"seconds must be a finite number >= 0, got {seconds!r}")
    # repr() gives the shortest decimal that round-trips, so 59.95 rounds as 59.95, not 59.9499...
    tenths = int((Decimal(repr(seconds)) * 10).to_integral_value(rounding=ROUND_HALF_UP))
    minutes, rest = divmod(tenths, 600)
    secs, tenth = divmod(rest, 10)
    return f"{minutes:02d}:{secs:02d}.{tenth}"


# ================================================================ records


@dataclass(frozen=True)
class LabelSite:
    """One text label in a Visual and the Build_Step anchor where it first appears.

    ``ref`` is the element id, category id, ``"src->dst"`` for a connection, or
    ``None`` for the title. ``beat_id``/``word_index`` are ``None`` only when
    the Visual has no Build_Steps at all.
    """

    text: str
    kind: LabelKind
    ref: str | None
    beat_id: str | None
    word_index: int | None


@dataclass(frozen=True)
class LabelMismatch:
    """A label with no matching source (Req 31.11); each one fails the Visual_Gate."""

    label: str
    visual_id: str
    beat_id: str | None
    at_s: float | None

    @property
    def timestamp(self) -> str | None:
        """``at_s`` as ``mm:ss.s`` (``None`` if unknown)."""
        return None if self.at_s is None else format_timestamp(self.at_s)

    @property
    def message(self) -> str:
        where = f"beat {self.beat_id}" if self.beat_id is not None else "no beat"
        when = self.timestamp or "--:--.-"
        return f"label {self.label!r} in Visual {self.visual_id} ({where}, {when}) matches no source"

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "visual_id": self.visual_id,
            "beat_id": self.beat_id,
            "timestamp": self.timestamp,
        }


# ================================================================ diagram labels


def diagram_labels(model: DiagramModel) -> list[LabelSite]:
    """Every text label in ``model`` with the Build_Step anchor at which it first appears.

    An element appears at the first step that targets it; a connection when
    the later of its two endpoints appears; a category with its first shown
    element. The title, and anything never targeted, falls back to the
    Visual's first step.
    """
    steps = model.steps
    first_step: dict[str, int] = {}
    for pos, step in enumerate(steps):
        first_step.setdefault(step.target, pos)
    fallback = 0 if steps else None

    def site(text: str, kind: LabelKind, ref: str | None, pos: int | None) -> LabelSite:
        pos = fallback if pos is None else pos
        if pos is None:
            return LabelSite(text, kind, ref, None, None)
        return LabelSite(text, kind, ref, steps[pos].beat_id, steps[pos].word_index)

    sites: list[LabelSite] = []
    if model.title:
        sites.append(site(model.title, "title", None, None))
    for category in model.categories:
        shown = [first_step[e.id] for e in model.elements if e.category == category.id and e.id in first_step]
        sites.append(site(category.label, "category", category.id, min(shown) if shown else None))
    for element in model.elements:
        sites.append(site(element.label, "element", element.id, first_step.get(element.id)))
    for conn in model.connections:
        if conn.label is None:
            continue
        ends = [first_step[e] for e in (conn.src, conn.dst) if e in first_step]
        pos = max(ends) if len(ends) == 2 else None
        sites.append(site(conn.label, "connection", f"{conn.src}->{conn.dst}", pos))
    return sites


def check_labels(
    visual_id: str,
    sites: Sequence[LabelSite],
    sources: Iterable[str],
    clock: AnchorClock | None = None,
) -> list[LabelMismatch]:
    """A :class:`LabelMismatch` for every site whose label matches no source, in ``sites`` order.

    ``clock`` resolves a site's anchor to seconds for the timestamp; without
    it (or without an anchor) the timestamp is ``None``.
    """
    normalised_sources = [normalise(s) for s in sources]
    mismatches: list[LabelMismatch] = []
    for s in sites:
        needle = normalise(s.text)
        if any(needle in src for src in normalised_sources):
            continue
        at_s = None
        if clock is not None and s.beat_id is not None and s.word_index is not None:
            at_s = clock(s.beat_id, s.word_index)
        mismatches.append(LabelMismatch(s.text, visual_id, s.beat_id, at_s))
    return mismatches


__all__ = [
    "AnchorClock",
    "LabelMismatch",
    "LabelSite",
    "check_labels",
    "diagram_labels",
    "format_timestamp",
    "label_matches",
    "normalise",
]
