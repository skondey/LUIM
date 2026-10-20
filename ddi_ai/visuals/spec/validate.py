"""Diagram_Spec semantic validation (task 17.10; Req 31.1, 31.2, 31.18).

``parser.py`` checks syntax only. :func:`validate` checks what a parsed (or
code-built) :class:`~ddi_ai.visuals.spec.model.DiagramModel` means:

``vtype``
    the Visual type is one of :data:`~ddi_ai.visuals.spec.model.VISUAL_TYPES` (Req 31.1);
``undefined_category``
    every element's category is declared by a ``category`` line;
``undefined_icon``
    every ``icon=`` names an icon the spec can use: by default a tool of the
    :data:`ddi_ai.video_pipeline.icons.TOOLS` registry (bugfix 2.16);
``undefined_element``
    every connection joins two declared nodes, and every Build_Step targets a
    declared node or code block;
``duplicate_id``
    category ids are unique, and nodes and code blocks share one unique id
    namespace (repeated here for code-built models; the parser already rejects
    duplicates in text);
``step_anchor``
    every Build_Step is tied to a narrated word: its beat is one of the beats
    the Visual spans and its 0-based word index is inside that beat's
    narration (words are whitespace-separated, as in ``beats.py`` beat text);
fit (``fit``, ``overlap``, ``caption_safe_area``, ``min_font``)
    the diagram lays out inside the Visual_Region at or above the minimum font
    size with nothing overlapping, via :func:`ddi_ai.visuals.layout.fit_issues`
    (Req 31.18). The fit check runs only when the references are sound, so a
    single defect yields the issue that names it rather than layout noise.

Every issue is a :class:`~ddi_ai.visuals.spec.model.SpecIssue` naming the rule
and the source line and/or element. :func:`ensure_valid` and
:func:`parse_and_validate` raise one
:class:`~ddi_ai.visuals.spec.model.DiagramSpecError` listing all of them, which
the Visual_Planner feeds back for its single regeneration (Req 31.2).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from ddi_ai.video_pipeline.icons import TOOLS
from ddi_ai.visuals.beats import Beat
from ddi_ai.visuals.layout import LayoutSettings, TextMeasurer, fit_issues
from ddi_ai.visuals.palette import LessonPalette
from ddi_ai.visuals.spec.model import VISUAL_TYPES, DiagramModel, DiagramSpecError, SpecIssue
from ddi_ai.visuals.spec.parser import parse

#: Icon ids a Diagram_Spec may reference by default: the tool icon registry.
DEFAULT_ICONS: frozenset[str] = frozenset(TOOLS)

#: Rules checked here (layout adds ``fit``, ``overlap``, ``caption_safe_area`` and ``min_font``).
RULES: tuple[str, ...] = (
    "vtype",
    "undefined_category",
    "undefined_icon",
    "undefined_element",
    "duplicate_id",
    "step_anchor",
)

BeatsArg = Iterable[Beat] | Mapping[str, Beat | str]


def narrated_words(text: str) -> list[str]:
    """The narrated words of a beat, in order; Build_Step word indices point into this list."""
    return text.split()


def beat_words(beats: BeatsArg) -> dict[str, list[str]]:
    """``beat_id -> narrated words`` from :class:`~ddi_ai.visuals.beats.Beat` objects or a mapping.

    A mapping may hold beats or plain narration strings (``{"s1.b1": "Docker runs ..."}``).
    """
    out: dict[str, list[str]] = {}
    if isinstance(beats, Mapping):
        for beat_id, value in beats.items():
            text = value.text if isinstance(value, Beat) else str(value)
            out[str(beat_id)] = narrated_words(text)
        return out
    for beat in beats:
        out[beat.id] = narrated_words(beat.text)
    return out


def _issue(rule: str, message: str, line: int | None, element: str | None) -> SpecIssue:
    return SpecIssue(rule=rule, message=message, line=line, element=element)


def reference_issues(
    model: DiagramModel,
    beats: BeatsArg,
    *,
    icons: Collection[str] | None = None,
) -> list[SpecIssue]:
    """Visual type, reference and Build_Step anchor issues of ``model`` (empty = sound), in source order."""
    known_icons = DEFAULT_ICONS if icons is None else frozenset(icons)
    words = beat_words(beats)
    issues: list[SpecIssue] = []

    if model.visual_type not in VISUAL_TYPES:
        issues.append(
            _issue(
                "vtype",
                f"unknown Visual type {model.visual_type!r}; allowed: {', '.join(VISUAL_TYPES)}",
                None,
                model.visual_id,
            )
        )

    categories: dict[str, int | None] = {}
    for c in model.categories:
        if c.id in categories:
            issues.append(_issue("duplicate_id", f"category id {c.id!r} is defined more than once", c.line, c.id))
        else:
            categories[c.id] = c.line

    nodes: set[str] = set()
    targets: set[str] = set()  # nodes and code blocks (Build_Step targets)
    for e in model.elements:
        if e.id in targets:
            issues.append(_issue("duplicate_id", f"element id {e.id!r} is defined more than once", e.line, e.id))
        nodes.add(e.id)
        targets.add(e.id)
        if e.category not in categories:
            issues.append(
                _issue(
                    "undefined_category",
                    f"element {e.id!r} uses category {e.category!r}, which no `category` line defines",
                    e.line,
                    e.id,
                )
            )
        if e.icon is not None and e.icon not in known_icons:
            allowed = ", ".join(sorted(known_icons)) or "none"
            issues.append(
                _issue(
                    "undefined_icon",
                    f"element {e.id!r} references icon {e.icon!r}, which is not defined (known icons: {allowed})",
                    e.line,
                    e.id,
                )
            )
    for b in model.code_blocks:
        if b.id in targets:
            issues.append(_issue("duplicate_id", f"code block id {b.id!r} is already defined", b.line, b.id))
        targets.add(b.id)

    for c in model.connections:
        name = f"{c.src}{c.arrow}{c.dst}"
        for end in dict.fromkeys((c.src, c.dst)):
            if end not in nodes:
                issues.append(
                    _issue(
                        "undefined_element",
                        f"connection {name} references element {end!r}, which no `node` line defines",
                        c.line,
                        end,
                    )
                )

    for s in model.steps:
        if s.target not in targets:
            issues.append(
                _issue(
                    "undefined_element",
                    f"step {s.action} targets {s.target!r}, which no `node` or `code` line defines",
                    s.line,
                    s.target,
                )
            )
        beat = words.get(s.beat_id)
        if beat is None:
            spanned = ", ".join(words) or "none"
            issues.append(
                _issue(
                    "step_anchor",
                    f"step {s.action} {s.target} is anchored to beat {s.beat_id!r}, which this Visual does not "
                    f"span (beats: {spanned})",
                    s.line,
                    s.target,
                )
            )
        elif not 0 <= s.word_index < len(beat):
            issues.append(
                _issue(
                    "step_anchor",
                    f"step {s.action} {s.target} is anchored to word {s.word_index} of beat {s.beat_id!r}, "
                    f"which has {len(beat)} narrated words (valid: "
                    + (f"0-{len(beat) - 1})" if beat else "none)"),
                    s.line,
                    s.target,
                )
            )

    issues.sort(key=lambda i: (i.line is None, i.line or 0))  # stable: same-line issues keep check order
    return issues


def validate(
    model: DiagramModel,
    beats: BeatsArg,
    *,
    icons: Collection[str] | None = None,
    fit: bool = True,
    palette: LessonPalette | None = None,
    settings: LayoutSettings | None = None,
    measurer: TextMeasurer | None = None,
    code: Mapping[str, Sequence[str]] | None = None,
) -> list[SpecIssue]:
    """Every semantic issue of ``model`` (empty list: valid).

    ``beats`` are the Explanation_Beats the Visual spans (Build_Step anchors
    must fall on their narrated words). ``icons`` overrides the icon ids the
    spec may reference. The fit check (``fit=True``) lays the diagram out with
    ``palette``, ``settings``, ``measurer`` and ``code`` exactly as the
    renderer will, and runs only when no reference issue was found.
    """
    issues = reference_issues(model, beats, icons=icons)
    if fit and not issues:
        issues = fit_issues(model, palette, settings=settings, measurer=measurer, code=code)
    return issues


def ensure_valid(model: DiagramModel, beats: BeatsArg, **kwargs: Any) -> DiagramModel:
    """Return ``model`` if it is valid, else raise :class:`DiagramSpecError` listing every issue."""
    issues = validate(model, beats, **kwargs)
    if issues:
        raise DiagramSpecError(issues)
    return model


def parse_and_validate(text: str, beats: BeatsArg, **kwargs: Any) -> DiagramModel:
    """Parse Diagram_Spec ``text`` and validate it; any syntax or semantic issue raises :class:`DiagramSpecError`."""
    return ensure_valid(parse(text), beats, **kwargs)


__all__ = [
    "DEFAULT_ICONS",
    "RULES",
    "beat_words",
    "ensure_valid",
    "narrated_words",
    "parse_and_validate",
    "reference_issues",
    "validate",
]
