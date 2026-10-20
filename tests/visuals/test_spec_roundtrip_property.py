"""Property 19: Diagram_Spec round trip (task 17.5).

Generates valid diagram models (any Visual type, unique category ids, elements
and code blocks sharing one id namespace, elements referencing declared
categories, connections between elements, Build_Steps targeting elements or
code blocks, arbitrary Unicode labels and titles) and checks that
``parse(print_spec(model))`` is equivalent to ``model``.

The printer emits categories in first-use order, so the parsed model equals the
original exactly once its categories are put in that canonical order. Printing
the parsed model again reproduces the same text.
"""

from __future__ import annotations

from dataclasses import replace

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
    Element,
    equivalent,
    parse,
    print_spec,
)
from ddi_ai.visuals.spec.model import IDENT_PATTERN
from ddi_ai.visuals.spec.printer import ordered_categories

# --- strategies ---------------------------------------------------------------------------

_IDENT = st.from_regex(IDENT_PATTERN, fullmatch=True).filter(lambda s: len(s) <= 24)
_LABEL = st.text(max_size=20)  # any Unicode, including quotes, backslashes, newlines and tabs
_NAT = st.integers(min_value=0, max_value=10_000)


@st.composite
def _models(draw: st.DrawFn) -> DiagramModel:
    category_ids = draw(st.lists(_IDENT, min_size=0, max_size=4, unique=True))
    categories = tuple(Category(id=cid, label=draw(_LABEL)) for cid in category_ids)

    n_elements = draw(st.integers(min_value=0, max_value=6)) if category_ids else 0
    n_code = draw(st.integers(min_value=0, max_value=3))
    ids = draw(st.lists(_IDENT, min_size=n_elements + n_code, max_size=n_elements + n_code, unique=True))
    element_ids, code_ids = ids[:n_elements], ids[n_elements:]

    elements = tuple(
        Element(
            id=eid,
            category=draw(st.sampled_from(category_ids)),
            label=draw(_LABEL),
            icon=draw(st.none() | _IDENT),
            slot=draw(st.none() | st.tuples(_NAT) | st.tuples(_NAT, _NAT)),
        )
        for eid in element_ids
    )

    code_blocks = []
    for cid in code_ids:
        start = draw(st.integers(min_value=1, max_value=500))
        end = draw(st.integers(min_value=start, max_value=start + 200))
        code_blocks.append(CodeBlock(id=cid, start_line=start, end_line=end))

    connections: tuple[Connection, ...] = ()
    if element_ids:
        connections = tuple(
            draw(
                st.lists(
                    st.builds(
                        Connection,
                        src=st.sampled_from(element_ids),
                        arrow=st.sampled_from(ARROWS),
                        dst=st.sampled_from(element_ids),
                        label=st.none() | _LABEL,
                    ),
                    max_size=6,
                )
            )
        )

    steps: tuple[BuildStep, ...] = ()
    if ids:
        steps = tuple(
            draw(
                st.lists(
                    st.builds(
                        BuildStep,
                        action=st.sampled_from(STEP_ACTIONS),
                        target=st.sampled_from(ids),
                        beat_id=_IDENT,
                        word_index=_NAT,
                    ),
                    max_size=6,
                )
            )
        )

    return DiagramModel(
        visual_type=draw(st.sampled_from(VISUAL_TYPES)),
        visual_id=draw(_IDENT),
        title=draw(st.none() | _LABEL),
        categories=categories,
        elements=elements,
        connections=connections,
        code_blocks=tuple(code_blocks),
        steps=steps,
    )


# --- property -----------------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 19: Diagram_Spec round trip
@settings(max_examples=200, deadline=None)
@given(model=_models())
def test_diagram_spec_round_trip(model: DiagramModel) -> None:
    """**Validates: Requirements 31.3**"""
    text = print_spec(model)
    parsed = parse(text)

    # Req 31.3 equivalence: type, elements (category, label, icon), connections, ordered steps.
    assert equivalent(parsed, model)

    # Exact equality once categories are in the printer's canonical first-use order.
    assert parsed == replace(model, categories=tuple(ordered_categories(model)))

    # The printed form is canonical: printing the parsed model reproduces the text.
    assert print_spec(parsed) == text
