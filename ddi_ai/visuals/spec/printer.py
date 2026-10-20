"""Canonical Diagram_Spec pretty printer (task 17.4; Req 31.3).

:func:`print_spec` formats a :class:`~ddi_ai.visuals.spec.model.DiagramModel`
as Diagram_Spec text that :func:`ddi_ai.visuals.spec.parser.parse` accepts, so
``parse(print_spec(m))`` is equivalent to ``m`` for every printable model.

Canonical form:

* order: header, categories (first-use order by element declaration, then any
  unused categories in declaration order), elements (declaration order),
  connections, code blocks, Build_Steps (order kept);
* single spaces between tokens, ``node <id> : <category>`` with spaced colon,
  no comments or blank lines, ``\\n`` after every line;
* strings are double-quoted with ``\\`` ``"`` and newline, carriage return and
  tab escaped (``\\\\ \\" \\n \\r \\t``).

The printed text is also the canonical form used in render cache keys, so the
output depends only on the model's content. Models that cannot be expressed in
the grammar (bad ident, unknown Visual type, arrow or action, negative index,
bad slot or code range, duplicate ids the parser would reject) raise ``ValueError`` instead of producing text that
would not parse back.
"""

from __future__ import annotations

from ddi_ai.visuals.spec.model import (
    ARROWS,
    STEP_ACTIONS,
    VISUAL_TYPES,
    BuildStep,
    Category,
    CodeBlock,
    Connection,
    DiagramModel,
    Element,
    is_ident,
)

_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def quote(value: str) -> str:
    """Quote ``value`` as a grammar ``string``."""
    if not isinstance(value, str):
        raise ValueError(f"string value must be a str, got {type(value).__name__}")
    return '"' + "".join(_ESCAPES.get(ch, ch) for ch in value) + '"'


def _ident(value: object, what: str) -> str:
    if not is_ident(value):
        raise ValueError(f"{what} {value!r} is not a valid identifier (letter, then letters, digits, _ - .)")
    return value  # type: ignore[return-value]


def _nat(value: object, what: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{what} must be an int >= {minimum}, got {value!r}")
    return value


def ordered_categories(model: DiagramModel) -> list[Category]:
    """Categories in first-use order (by element declaration), then unused ones in declaration order."""
    by_id: dict[str, Category] = {}
    for c in model.categories:
        by_id.setdefault(c.id, c)
    out: list[Category] = []
    seen: set[str] = set()
    for e in model.elements:
        cat = by_id.get(e.category)
        if cat is not None and cat.id not in seen:
            seen.add(cat.id)
            out.append(cat)
    for c in model.categories:
        if c.id not in seen:
            seen.add(c.id)
            out.append(c)
    return out


def _header(m: DiagramModel) -> str:
    if m.visual_type not in VISUAL_TYPES:
        raise ValueError(f"unknown Visual type {m.visual_type!r}; allowed: {', '.join(VISUAL_TYPES)}")
    line = f"visual {m.visual_type} {_ident(m.visual_id, 'visual id')}"
    if m.title is not None:
        line += f" {quote(m.title)}"
    return line


def _category(c: Category) -> str:
    return f"category {_ident(c.id, 'category id')} {quote(c.label)}"


def _element(e: Element) -> str:
    line = f"node {_ident(e.id, 'element id')} : {_ident(e.category, 'element category')} {quote(e.label)}"
    if e.icon is not None:
        line += f" icon={_ident(e.icon, 'icon')}"
    if e.slot is not None:
        if not isinstance(e.slot, tuple) or len(e.slot) not in (1, 2):
            raise ValueError(f"element {e.id!r}: slot must be a tuple of 1 or 2 ints, got {e.slot!r}")
        line += " slot=" + ",".join(str(_nat(v, f"element {e.id!r} slot")) for v in e.slot)
    return line


def _connection(c: Connection) -> str:
    if c.arrow not in ARROWS:
        raise ValueError(f"unknown arrow {c.arrow!r}; allowed: {' '.join(ARROWS)}")
    line = f"edge {_ident(c.src, 'edge source')} {c.arrow} {_ident(c.dst, 'edge target')}"
    if c.label is not None:
        line += f" {quote(c.label)}"
    return line


def _code(c: CodeBlock) -> str:
    start = _nat(c.start_line, f"code {c.id!r} start line", 1)
    end = _nat(c.end_line, f"code {c.id!r} end line", start)
    return f"code {_ident(c.id, 'code block id')} lines={start}-{end}"


def _step(s: BuildStep) -> str:
    if s.action not in STEP_ACTIONS:
        raise ValueError(f"unknown Build_Step action {s.action!r}; allowed: {', '.join(STEP_ACTIONS)}")
    return (
        f"step {s.action} {_ident(s.target, 'step target')} "
        f"at {_ident(s.beat_id, 'beat id')}:{_nat(s.word_index, 'word index')}"
    )


def _check_unique(model: DiagramModel) -> None:
    seen: set[str] = set()
    for c in model.categories:
        if c.id in seen:
            raise ValueError(f"duplicate category id {c.id!r}")
        seen.add(c.id)
    seen = set()
    for item in (*model.elements, *model.code_blocks):  # one namespace: Build_Step targets
        if item.id in seen:
            raise ValueError(f"duplicate element id {item.id!r}")
        seen.add(item.id)


def print_spec(model: DiagramModel) -> str:
    """Canonical Diagram_Spec text for ``model`` (ends with a newline)."""
    _check_unique(model)
    lines = [_header(model)]
    lines += [_category(c) for c in ordered_categories(model)]
    lines += [_element(e) for e in model.elements]
    lines += [_connection(c) for c in model.connections]
    lines += [_code(c) for c in model.code_blocks]
    lines += [_step(s) for s in model.steps]
    return "\n".join(lines) + "\n"
