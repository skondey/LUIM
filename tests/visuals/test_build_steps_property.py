"""Property 23: Build-step semantics (task 17.14).

Diagram models with 1-6 elements (and sometimes a code block) get random
Build_Step sequences of every action. ``renderer.step_states`` is checked
against an independent replay of the steps, without rendering:

* there are n + 1 states: state 0 before any step, state k right after step k;
* items that no ``show`` step targets are visible from state 0, and items a
  ``show`` step introduces are hidden until their first ``show`` or ``highlight``;
* a ``show`` adds its target and nothing ever disappears (the visible set never
  shrinks); visible ids keep model order;
* a ``highlight`` makes its target visible and it alone carries the highlight
  until the next highlight step or the end;
* ``zoom`` / ``pan`` set the focus and change neither visibility nor highlight;
* a step targeting an undefined id raises ``DiagramSpecError`` naming it.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.visuals.renderer import step_states
from ddi_ai.visuals.spec.model import (
    STEP_ACTIONS,
    BuildStep,
    Category,
    CodeBlock,
    DiagramModel,
    DiagramSpecError,
    Element,
)

CATEGORIES = (Category("c0", "Service"), Category("c1", "Store"))


@st.composite
def models_with_steps(draw: st.DrawFn) -> DiagramModel:
    """A model whose Build_Steps all target defined elements or code blocks."""
    n_elements = draw(st.integers(min_value=1, max_value=6))
    elements = tuple(Element(f"n{i}", f"c{i % 2}", f"Item {i}") for i in range(n_elements))
    code_blocks = (CodeBlock("k0", 1, 2),) if draw(st.booleans()) else ()
    targets = [e.id for e in elements] + [b.id for b in code_blocks]
    steps = tuple(
        BuildStep(draw(st.sampled_from(STEP_ACTIONS)), draw(st.sampled_from(targets)), "b1", i, line=10 + i)  # type: ignore[arg-type]
        for i in range(draw(st.integers(min_value=0, max_value=10)))
    )
    return DiagramModel(
        visual_type="architecture",
        visual_id="v1",
        categories=CATEGORIES,
        elements=elements,
        code_blocks=code_blocks,
        steps=steps,
    )


# Feature: paid-access-security-and-assistant, Property 23: Build-step semantics
@settings(max_examples=200, deadline=None)
@given(model=models_with_steps())
def test_step_states_follow_build_step_semantics(model: DiagramModel) -> None:
    """**Validates: Requirements 31.9**"""
    order = [e.id for e in model.elements] + [b.id for b in model.code_blocks]
    states = step_states(model)

    assert len(states) == len(model.steps) + 1
    assert [s.index for s in states] == list(range(len(states)))
    assert states[0].step is None
    assert [s.step for s in states[1:]] == list(model.steps)

    # Independent replay.
    introduced = {s.target for s in model.steps if s.action == "show"}
    visible = {t for t in order if t not in introduced}
    highlight: str | None = None
    focus: str | None = None

    first = states[0]
    assert first.visible == tuple(t for t in order if t in visible)
    assert (first.highlight, first.focus) == (None, None)

    previous = first
    for step, state in zip(model.steps, states[1:], strict=True):
        if step.action in ("show", "highlight"):
            visible.add(step.target)
        if step.action == "highlight":
            highlight = step.target
        if step.action in ("zoom", "pan"):
            focus = step.target

        assert state.visible == tuple(t for t in order if t in visible)  # model order, exact set
        assert set(previous.visible) <= set(state.visible), "an element disappeared"
        if step.action == "show":
            assert set(state.visible) == set(previous.visible) | {step.target}
        if step.action == "highlight":
            assert step.target in state.visible
        if step.action in ("zoom", "pan"):
            assert state.visible == previous.visible and state.highlight == previous.highlight
        assert state.highlight == highlight  # most recent highlight, until the next one
        assert state.focus == focus
        previous = state

    # Items introduced by a show step are hidden until their first show / highlight.
    for target in introduced:
        first_on = next(
            i for i, s in enumerate(model.steps, start=1) if s.target == target and s.action in ("show", "highlight")
        )
        assert all(target not in s.visible for s in states[:first_on])
        assert all(target in s.visible for s in states[first_on:])


# Feature: paid-access-security-and-assistant, Property 23: Build-step semantics
@settings(max_examples=200, deadline=None)
@given(model=models_with_steps(), action=st.sampled_from(STEP_ACTIONS), data=st.data())
def test_undefined_step_target_is_rejected(model: DiagramModel, action: str, data: st.DataObject) -> None:
    """**Validates: Requirements 31.9**"""
    at = data.draw(st.integers(min_value=0, max_value=len(model.steps)))
    bad = BuildStep(action, "ghost", "b1", 0, line=99)  # type: ignore[arg-type]
    broken = DiagramModel(
        visual_type=model.visual_type,
        visual_id=model.visual_id,
        categories=model.categories,
        elements=model.elements,
        code_blocks=model.code_blocks,
        steps=model.steps[:at] + (bad,) + model.steps[at:],
    )
    with pytest.raises(DiagramSpecError) as exc:
        step_states(broken)
    assert [(i.rule, i.element, i.line) for i in exc.value.issues] == [("undefined_element", "ghost", 99)]
