"""Unit tests for Diagram_Spec semantic validation (task 17.10; Req 31.1, 31.2, 31.18)."""

from __future__ import annotations

import pytest

from ddi_ai.visuals.beats import Beat
from ddi_ai.visuals.spec import (
    BuildStep,
    Category,
    CodeBlock,
    DiagramModel,
    DiagramSpecError,
    Element,
    parse,
)
from ddi_ai.visuals.spec.validate import (
    DEFAULT_ICONS,
    beat_words,
    ensure_valid,
    parse_and_validate,
    validate,
)

BEATS = [
    Beat(id="s1.b1", section_id="s1", sentences=(0,), text="Docker builds an image from a Dockerfile."),
    Beat(id="s1.b2", section_id="s1", sentences=(1,), text="The container runs it."),
]

VALID = """\
visual architecture v1 "Build and run"
category tool "Tool"
category artefact "Artefact"
node docker : tool "Docker" icon=docker
node image : artefact "Image"
edge docker -> image "builds"
step show docker at s1.b1:0
step show image at s1.b1:3
step highlight image at s1.b2:3
"""


def _rules(issues):
    return [i.rule for i in issues]


def _with_line(text: str, line_no: int, replacement: str) -> str:
    lines = text.splitlines()
    lines[line_no - 1] = replacement
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------- valid specs


def test_valid_spec_passes_including_fit():
    model = parse_and_validate(VALID, BEATS)
    assert model.visual_id == "v1"
    assert validate(model, BEATS) == []


def test_beats_may_be_a_mapping_of_narration():
    narration = {b.id: b.text for b in BEATS}
    assert validate(parse(VALID), narration, fit=False) == []
    assert beat_words(narration)["s1.b2"] == ["The", "container", "runs", "it."]


def test_default_icons_are_the_tool_registry():
    assert {"docker", "kubernetes", "git"} <= DEFAULT_ICONS


# --------------------------------------------------------------------- references


def test_undefined_category_names_line_and_element():
    text = _with_line(VALID, 5, 'node image : storage "Image"')
    issues = validate(parse(text), BEATS, fit=False)
    assert _rules(issues) == ["undefined_category"]
    assert issues[0].line == 5 and issues[0].element == "image"
    assert "storage" in issues[0].message


def test_undefined_icon_names_line_and_element():
    text = _with_line(VALID, 4, 'node docker : tool "Docker" icon=dockr')
    issues = validate(parse(text), BEATS, fit=False)
    assert _rules(issues) == ["undefined_icon"]
    assert issues[0].line == 4 and issues[0].element == "docker"
    # The same id is fine when the caller defines it.
    assert validate(parse(text), BEATS, icons={"dockr"}, fit=False) == []


def test_undefined_element_in_connection():
    text = _with_line(VALID, 6, 'edge docker -> registry "pushes"')
    issues = validate(parse(text), BEATS, fit=False)
    assert _rules(issues) == ["undefined_element"]
    assert issues[0].line == 6 and issues[0].element == "registry"


def test_undefined_step_target():
    text = _with_line(VALID, 7, "step show ghost at s1.b1:0")
    issues = validate(parse(text), BEATS, fit=False)
    assert _rules(issues) == ["undefined_element"]
    assert issues[0].line == 7 and issues[0].element == "ghost"


def test_step_may_target_a_code_block():
    text = 'visual code_highlight c1\ncode snippet lines=1-3\nstep highlight snippet at s1.b1:1\n'
    assert validate(parse(text), BEATS, fit=False) == []


# --------------------------------------------------------------------- Build_Step anchors


def test_step_anchored_to_unknown_beat():
    text = _with_line(VALID, 8, "step show image at s2.b1:0")
    issues = validate(parse(text), BEATS, fit=False)
    assert _rules(issues) == ["step_anchor"]
    assert issues[0].line == 8 and "s2.b1" in issues[0].message


def test_step_anchored_past_last_narrated_word():
    last = len(BEATS[1].text.split()) - 1
    ok = _with_line(VALID, 9, f"step highlight image at s1.b2:{last}")
    assert validate(parse(ok), BEATS, fit=False) == []
    bad = _with_line(VALID, 9, f"step highlight image at s1.b2:{last + 1}")
    issues = validate(parse(bad), BEATS, fit=False)
    assert _rules(issues) == ["step_anchor"]
    assert issues[0].line == 9 and issues[0].element == "image"


def test_step_anchored_to_beat_without_words():
    issues = validate(parse(VALID), {"s1.b1": "Docker builds an image", "s1.b2": "   "}, fit=False)
    assert _rules(issues) == ["step_anchor"]
    assert issues[0].line == 9


# --------------------------------------------------------------------- code-built models


def test_unknown_visual_type_on_code_built_model():
    model = DiagramModel(visual_type="mindmap", visual_id="v9")  # type: ignore[arg-type]
    issues = validate(model, BEATS)
    assert _rules(issues) == ["vtype"]
    assert issues[0].element == "v9"


def test_duplicate_ids_on_code_built_model():
    model = DiagramModel(
        visual_type="flow",
        visual_id="v2",
        categories=(Category("c", "C"), Category("c", "C again")),
        elements=(Element("a", "c", "A"),),
        code_blocks=(CodeBlock("a", 1, 2),),
        steps=(BuildStep("show", "a", "s1.b1", 0),),
    )
    issues = validate(model, BEATS, fit=False)
    assert _rules(issues) == ["duplicate_id", "duplicate_id"]
    assert {i.element for i in issues} == {"c", "a"}


def test_issues_are_reported_together_in_line_order():
    text = VALID.replace("icon=docker", "icon=nope").replace("s1.b2:3", "s9.b9:0")
    issues = validate(parse(text), BEATS, fit=False)
    assert [(i.rule, i.line) for i in issues] == [("undefined_icon", 4), ("step_anchor", 9)]


# --------------------------------------------------------------------- errors


def test_parse_and_validate_raises_naming_line_and_rule():
    text = _with_line(VALID, 5, 'node image : storage "Image"')
    with pytest.raises(DiagramSpecError) as exc:
        parse_and_validate(text, BEATS)
    assert exc.value.rule == "undefined_category"
    assert exc.value.line == 5
    assert "line 5" in str(exc.value) and "undefined_category" in str(exc.value)


def test_syntax_errors_still_come_from_the_parser():
    with pytest.raises(DiagramSpecError) as exc:
        parse_and_validate(_with_line(VALID, 6, "edge docker => image"), BEATS)
    assert exc.value.rule == "connection" and exc.value.line == 6


def test_ensure_valid_returns_the_model():
    model = parse(VALID)
    assert ensure_valid(model, BEATS, fit=False) is model


# --------------------------------------------------------------------- fit (Req 31.18)


def _chain_spec(n: int) -> str:
    lines = ["visual flow chain", 'category step "Step"']
    lines += [f'node n{i} : step "Pipeline stage number {i}"' for i in range(n)]
    lines += [f"edge n{i} -> n{i + 1}" for i in range(n - 1)]
    return "\n".join(lines) + "\n"


def test_diagram_that_cannot_fit_is_invalid_naming_elements():
    model = parse(_chain_spec(30))
    issues = validate(model, BEATS)
    assert issues
    assert set(_rules(issues)) <= {"fit", "overlap", "caption_safe_area", "min_font"}
    named = {i.element for i in issues}
    assert named & {e.id for e in model.elements}
    # Element issues carry the node's source line.
    by_id = {e.id: e.line for e in model.elements}
    assert all(i.line == by_id[i.element] for i in issues if i.element in by_id)
    with pytest.raises(DiagramSpecError):
        ensure_valid(model, BEATS)


def test_fit_check_is_skipped_while_references_are_broken():
    text = _chain_spec(30).replace('category step "Step"', 'category stage "Stage"')
    issues = validate(parse(text), BEATS)
    assert set(_rules(issues)) == {"undefined_category"}
