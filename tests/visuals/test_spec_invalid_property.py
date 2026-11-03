"""Property 20: Invalid Diagram_Specs are rejected precisely (task 17.11).

Generates valid Diagram_Spec models together with the Explanation_Beats they
span (every Build_Step anchored to a narrated word), checks the unmodified spec
validates clean, then injects exactly one defect of a known kind and checks
that parsing plus validation reports exactly that rule, naming the defective
line and/or element:

* syntax: an unknown line, a malformed ``edge`` or ``step`` line (parser);
* unknown Visual type: in the header text (parser) and on a code-built model;
* undefined category / icon on a node line;
* undefined element at one end of a connection, or as a Build_Step target;
* Build_Step anchored to an unknown beat or past the beat's last narrated word;
* duplicate category / element / code block id on a code-built model.

Reference checks run with ``fit=False`` so the outcome does not depend on
layout; one path also runs :func:`parse_and_validate` with the fit check on,
which must report the same single issue (fit is skipped while references are
broken).
"""

from __future__ import annotations

import string
from dataclasses import dataclass, replace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.visuals.spec import (
    ARROWS,
    STEP_ACTIONS,
    VISUAL_TYPES,
    BuildStep,
    Category,
    CodeBlock,
    Connection,
    DiagramModel,
    DiagramSpecError,
    Element,
    parse,
    print_spec,
)
from ddi_ai.visuals.spec.model import IDENT_PATTERN, is_ident
from ddi_ai.visuals.spec.validate import (
    DEFAULT_ICONS,
    ensure_valid,
    parse_and_validate,
    reference_issues,
    validate,
)

# --- strategies ---------------------------------------------------------------------------

_IDENT = st.from_regex(IDENT_PATTERN, fullmatch=True).filter(lambda s: len(s) <= 24)
_LABEL = st.text(max_size=12)
_ICONS = sorted(i for i in DEFAULT_ICONS if is_ident(i))
_WORD = st.text(alphabet=string.ascii_letters + string.digits + "'.,-", min_size=1, max_size=8)


def _fresh(draw: st.DrawFn, taken: set[str] | frozenset[str]) -> str:
    """An identifier not in ``taken``."""
    return draw(_IDENT.filter(lambda s: s not in taken))


@st.composite
def _beats(draw: st.DrawFn) -> dict[str, str]:
    """``beat_id -> narration`` for the beats a Visual spans (each with at least one word)."""
    ids = draw(st.lists(_IDENT, min_size=1, max_size=3, unique=True))
    return {bid: " ".join(draw(st.lists(_WORD, min_size=1, max_size=8))) for bid in ids}


def _anchor(draw: st.DrawFn, beats: dict[str, str]) -> tuple[str, int]:
    beat_id = draw(st.sampled_from(sorted(beats)))
    n_words = len(beats[beat_id].split())
    return beat_id, draw(st.integers(min_value=0, max_value=n_words - 1))


def _step(draw: st.DrawFn, target: str, beats: dict[str, str]) -> BuildStep:
    beat_id, word = _anchor(draw, beats)
    return BuildStep(action=draw(st.sampled_from(STEP_ACTIONS)), target=target, beat_id=beat_id, word_index=word)


@st.composite
def _valid_specs(draw: st.DrawFn) -> tuple[DiagramModel, dict[str, str]]:
    """A valid model (>= 1 category and element, known icons, sound references and anchors) and its beats."""
    beats = draw(_beats())
    category_ids = draw(st.lists(_IDENT, min_size=1, max_size=3, unique=True))
    categories = tuple(Category(id=cid, label=draw(_LABEL)) for cid in category_ids)

    n_elements = draw(st.integers(min_value=1, max_value=4))
    n_code = draw(st.integers(min_value=0, max_value=2))
    ids = draw(st.lists(_IDENT, min_size=n_elements + n_code, max_size=n_elements + n_code, unique=True))
    element_ids, code_ids = ids[:n_elements], ids[n_elements:]

    elements = tuple(
        Element(
            id=eid,
            category=draw(st.sampled_from(category_ids)),
            label=draw(_LABEL),
            icon=draw(st.none() | st.sampled_from(_ICONS)),
        )
        for eid in element_ids
    )
    code_blocks = []
    for cid in code_ids:
        start = draw(st.integers(min_value=1, max_value=50))
        code_blocks.append(CodeBlock(id=cid, start_line=start, end_line=draw(st.integers(start, start + 20))))
    connections = tuple(
        Connection(
            src=draw(st.sampled_from(element_ids)),
            arrow=draw(st.sampled_from(ARROWS)),
            dst=draw(st.sampled_from(element_ids)),
            label=draw(st.none() | _LABEL),
        )
        for _ in range(draw(st.integers(min_value=0, max_value=4)))
    )
    steps = tuple(
        _step(draw, draw(st.sampled_from(ids)), beats) for _ in range(draw(st.integers(min_value=0, max_value=4)))
    )
    model = DiagramModel(
        visual_type=draw(st.sampled_from(VISUAL_TYPES)),  # type: ignore[arg-type]
        visual_id=draw(_IDENT),
        title=draw(st.none() | _LABEL),
        categories=categories,
        elements=elements,
        connections=connections,
        code_blocks=tuple(code_blocks),
        steps=steps,
    )
    return model, beats


# --- defects ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Defect:
    kind: str
    rule: str
    line: int | None
    element: str | None
    mode: str  # "text" (parser rejects), "model" (printed, parsed, validated), "code" (code-built model)
    model: DiagramModel | None = None
    text: str | None = None


# Printed line numbers (1-based): header, categories, elements, connections, code blocks, steps.
def _element_line(m: DiagramModel, i: int) -> int:
    return 2 + len(m.categories) + i


def _connection_line(m: DiagramModel, j: int) -> int:
    return 2 + len(m.categories) + len(m.elements) + j


def _step_line(m: DiagramModel, s: int) -> int:
    return 2 + len(m.categories) + len(m.elements) + len(m.connections) + len(m.code_blocks) + s


def _printed_lines(m: DiagramModel) -> list[str]:
    """The printed spec's lines, split only at ``\\n`` like the parser.

    ``str.splitlines`` would also split inside quoted labels at characters such as
    ``\\x1c``, ``\\x85`` or ``\\u2028``, which the grammar keeps verbatim in strings.
    """
    return print_spec(m).split("\n")[:-1]


def _insert(items: tuple, pos: int, item: object) -> tuple:
    return (*items[:pos], item, *items[pos:])


_KINDS = (
    "syntax",
    "vtype_text",
    "vtype_code",
    "undefined_category",
    "undefined_icon",
    "undefined_connection_end",
    "undefined_step_target",
    "step_unknown_beat",
    "step_word_out_of_range",
    "duplicate_id",
)


@st.composite
def _cases(draw: st.DrawFn) -> tuple[DiagramModel, dict[str, str], Defect]:
    model, beats = draw(_valid_specs())
    kind = draw(st.sampled_from(_KINDS))
    category_ids = {c.id for c in model.categories}
    element_ids = [e.id for e in model.elements]
    all_ids = set(element_ids) | {b.id for b in model.code_blocks}

    if kind == "syntax":
        lines = _printed_lines(model)
        a, b = draw(_IDENT), draw(_IDENT)
        bad, rule = draw(
            st.sampled_from(
                [
                    (f"{draw(st.sampled_from(['bogus', 'nodes', 'edges', 'arrow']))} {a}", "line"),
                    (f"edge {a} => {b}", "connection"),
                    (f"step show {a} at {b}", "step"),
                ]
            )
        )
        line = draw(st.integers(min_value=2, max_value=len(lines) + 1))
        lines.insert(line - 1, bad)
        return model, beats, Defect(kind, rule, line, None, "text", text="\n".join(lines) + "\n")

    if kind == "vtype_text":
        lines = _printed_lines(model)
        lines[0] = f"visual {_fresh(draw, frozenset(VISUAL_TYPES))} {model.visual_id}"
        return model, beats, Defect(kind, "vtype", 1, None, "text", text="\n".join(lines) + "\n")

    if kind == "vtype_code":
        bad = draw(st.text(max_size=12).filter(lambda s: s not in VISUAL_TYPES))
        bad_model = replace(model, visual_type=bad)  # type: ignore[arg-type]
        return model, beats, Defect(kind, "vtype", None, model.visual_id, "code", model=bad_model)

    if kind in ("undefined_category", "undefined_icon"):
        i = draw(st.integers(min_value=0, max_value=len(model.elements) - 1))
        e = model.elements[i]
        if kind == "undefined_category":
            bad_e = replace(e, category=_fresh(draw, category_ids))
        else:
            bad_e = replace(e, icon=_fresh(draw, DEFAULT_ICONS))
        elements = (*model.elements[:i], bad_e, *model.elements[i + 1 :])
        bad_model = replace(model, elements=elements)
        return model, beats, Defect(kind, kind, _element_line(model, i), e.id, "model", model=bad_model)

    if kind == "undefined_connection_end":
        ghost = _fresh(draw, all_ids)
        other = draw(st.sampled_from(element_ids))
        src, dst = (ghost, other) if draw(st.booleans()) else (other, ghost)
        conn = Connection(src=src, arrow=draw(st.sampled_from(ARROWS)), dst=dst)
        j = draw(st.integers(min_value=0, max_value=len(model.connections)))
        bad_model = replace(model, connections=_insert(model.connections, j, conn))
        return model, beats, Defect(kind, "undefined_element", _connection_line(model, j), ghost, "model", bad_model)

    if kind in ("undefined_step_target", "step_unknown_beat", "step_word_out_of_range"):
        if kind == "undefined_step_target":
            target = _fresh(draw, all_ids)
            step = _step(draw, target, beats)
            rule = "undefined_element"
        else:
            target = draw(st.sampled_from(sorted(all_ids)))
            step = _step(draw, target, beats)
            if kind == "step_unknown_beat":
                step = replace(step, beat_id=_fresh(draw, set(beats)))
            else:
                n_words = len(beats[step.beat_id].split())
                step = replace(step, word_index=n_words + draw(st.integers(min_value=0, max_value=50)))
            rule = "step_anchor"
        s = draw(st.integers(min_value=0, max_value=len(model.steps)))
        bad_model = replace(model, steps=_insert(model.steps, s, step))
        return model, beats, Defect(kind, rule, _step_line(model, s), target, "model", bad_model)

    assert kind == "duplicate_id"
    which = draw(st.sampled_from(["category", "element", "code"]))
    if which == "category":
        dup = draw(st.sampled_from(sorted(category_ids)))
        bad_model = replace(model, categories=(*model.categories, Category(id=dup, label="again")))
    elif which == "element":
        e = draw(st.sampled_from(model.elements))
        dup = e.id
        bad_model = replace(model, elements=(*model.elements, replace(e, label="again")))
    else:
        dup = draw(st.sampled_from(element_ids))
        bad_model = replace(model, code_blocks=(*model.code_blocks, CodeBlock(id=dup, start_line=1, end_line=1)))
    return model, beats, Defect(kind, "duplicate_id", None, dup, "code", model=bad_model)


# --- property -----------------------------------------------------------------------------


def _triples(issues) -> list[tuple[str, int | None, str | None]]:
    return [(i.rule, i.line, i.element) for i in issues]


# Feature: paid-access-security-and-assistant, Property 20: Invalid Diagram_Specs are rejected precisely
@settings(max_examples=100, deadline=None)
@given(case=_cases())
def test_invalid_diagram_specs_are_rejected_precisely(case: tuple[DiagramModel, dict[str, str], Defect]) -> None:
    """**Validates: Requirements 31.1, 31.2**"""
    model, beats, defect = case
    expected = [(defect.rule, defect.line, defect.element)]

    # The unmodified spec is valid, as text and as a code-built model.
    assert validate(parse(print_spec(model)), beats, fit=False) == []
    assert reference_issues(model, beats) == []

    if defect.mode == "text":
        assert defect.text is not None
        with pytest.raises(DiagramSpecError) as exc:
            parse(defect.text)
        issues = exc.value.issues
    elif defect.mode == "model":
        assert defect.model is not None
        text = print_spec(defect.model)
        issues = validate(parse(text), beats, fit=False)
        # With the fit check on, the same single reference issue is reported (fit is skipped).
        with pytest.raises(DiagramSpecError) as exc:
            parse_and_validate(text, beats)
        assert _triples(exc.value.issues) == expected
    else:
        assert defect.model is not None
        issues = validate(defect.model, beats, fit=False)
        with pytest.raises(DiagramSpecError) as exc:
            ensure_valid(defect.model, beats, fit=False)
        assert _triples(exc.value.issues) == expected

    # Exactly the injected rule, naming the defective line and/or element.
    assert _triples(issues) == expected, (defect.kind, [str(i) for i in issues])
    message = str(exc.value)
    assert f"[{defect.rule}]" in message
    if defect.line is not None:
        assert f"line {defect.line}" in message
    if defect.element is not None:
        assert repr(defect.element) in message
