"""Diagram_Spec model, parser and printer examples (task 17.4; Req 31.1-31.3)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from ddi_ai.visuals.spec import (
    ARROWS,
    VISUAL_TYPES,
    BuildStep,
    Category,
    CodeBlock,
    Connection,
    DiagramModel,
    DiagramSpecError,
    Element,
    equivalent,
    parse,
    print_spec,
)

SAMPLE = """\
# client/daemon architecture
visual architecture v2 "Client and daemon"
category tool "Tool"
category service "Service"

node client : tool "Docker CLI" icon=docker slot=0,1
node daemon : service "dockerd"
edge client -> daemon "REST API"
step show client at intro.b2:0
step highlight daemon at intro.b2:5
"""

CANONICAL = """\
visual architecture v2 "Client and daemon"
category tool "Tool"
category service "Service"
node client : tool "Docker CLI" icon=docker slot=0,1
node daemon : service "dockerd"
edge client -> daemon "REST API"
step show client at intro.b2:0
step highlight daemon at intro.b2:5
"""

SAMPLE_MODEL = DiagramModel(
    visual_type="architecture",
    visual_id="v2",
    title="Client and daemon",
    categories=(Category("tool", "Tool"), Category("service", "Service")),
    elements=(
        Element("client", "tool", "Docker CLI", icon="docker", slot=(0, 1)),
        Element("daemon", "service", "dockerd"),
    ),
    connections=(Connection("client", "->", "daemon", "REST API"),),
    steps=(BuildStep("show", "client", "intro.b2", 0), BuildStep("highlight", "daemon", "intro.b2", 5)),
)


def _issue_of(text: str) -> DiagramSpecError:
    with pytest.raises(DiagramSpecError) as info:
        parse(text)
    return info.value


# ---------------------------------------------------------------- parsing


def test_parse_sample_builds_the_model() -> None:
    model = parse(SAMPLE)
    assert model == SAMPLE_MODEL


def test_parse_records_source_lines() -> None:
    model = parse(SAMPLE)
    assert [c.line for c in model.categories] == [3, 4]
    assert [e.line for e in model.elements] == [6, 7]
    assert model.connections[0].line == 8
    assert [s.line for s in model.steps] == [9, 10]


def test_parse_accepts_crlf_indentation_and_tight_colon() -> None:
    text = 'visual flow f1\r\n  category c "C"\r\n\tnode a:c "A"\r\n'
    model = parse(text)
    assert model.elements == (Element("a", "c", "A"),)


def test_parse_code_block_and_single_slot() -> None:
    model = parse(
        "visual code_highlight c1\n"
        'category code "Code"\n'
        'node note : code "Note" slot=4\n'
        "code snippet lines=3-7\n"
        "step highlight snippet at shot_01.b1:2\n"
    )
    assert model.elements[0].slot == (4,)
    assert model.code_blocks == (CodeBlock("snippet", 3, 7),)
    assert model.steps == (BuildStep("highlight", "snippet", "shot_01.b1", 2),)


# ---------------------------------------------------------------- printing


def test_print_is_canonical() -> None:
    assert print_spec(parse(SAMPLE)) == CANONICAL
    assert print_spec(SAMPLE_MODEL) == CANONICAL


def test_print_orders_categories_by_first_use() -> None:
    model = DiagramModel(
        visual_type="layers",
        visual_id="l1",
        categories=(Category("b", "B"), Category("unused", "U"), Category("a", "A")),
        elements=(Element("x", "a", "X"), Element("y", "b", "Y"), Element("z", "a", "Z")),
    )
    lines = print_spec(model).splitlines()
    assert lines[1:4] == ['category a "A"', 'category b "B"', 'category unused "U"']
    assert equivalent(parse(print_spec(model)), model)


def test_print_escapes_strings_and_round_trips() -> None:
    label = 'say "hi" \\ path\nnext\tend\r'
    model = DiagramModel(
        visual_type="flow",
        visual_id="f1",
        title="",
        categories=(Category("c", label),),
        elements=(Element("a", "c", label),),
        connections=(Connection("a", "--", "a", label),),
    )
    text = print_spec(model)
    assert '"say \\"hi\\" \\\\ path\\nnext\\tend\\r"' in text
    assert text.count("\n") == 4  # one per line; no raw newline leaks from a label
    assert parse(text) == model


@pytest.mark.parametrize("vtype", VISUAL_TYPES)
@pytest.mark.parametrize("arrow", ARROWS)
def test_round_trip_every_type_and_arrow(vtype: str, arrow: str) -> None:
    model = DiagramModel(
        visual_type=vtype,  # type: ignore[arg-type]
        visual_id="v-1.x",
        categories=(Category("c", "C"),),
        elements=(Element("a", "c", "A"), Element("b", "c", "B")),
        connections=(Connection("a", arrow, "b"),),  # type: ignore[arg-type]
        steps=(BuildStep("show", "a", "s.b1", 0), BuildStep("zoom", "b", "s.b1", 3), BuildStep("pan", "a", "s.b2", 1)),
    )
    back = parse(print_spec(model))
    assert equivalent(back, model)
    assert back == model


@pytest.mark.parametrize(
    "model",
    [
        DiagramModel("flow", "1bad"),
        DiagramModel("flow", "f", elements=(Element("a b", "c", "A"),)),
        DiagramModel("flow", "f", steps=(BuildStep("show", "a", "s.b1", -1),)),
        DiagramModel("flow", "f", steps=(BuildStep("fade", "a", "s.b1", 0),)),  # type: ignore[arg-type]
        DiagramModel("pie", "f"),  # type: ignore[arg-type]
        DiagramModel("flow", "f", code_blocks=(CodeBlock("k", 5, 2),)),
        DiagramModel("flow", "f", elements=(Element("a", "c", "A"), Element("a", "c", "B"))),
    ],
)
def test_print_rejects_unprintable_models(model: DiagramModel) -> None:
    with pytest.raises(ValueError):
        print_spec(model)


# ---------------------------------------------------------------- equivalence


def test_equivalence_ignores_connection_order_slot_title_and_lines() -> None:
    base = parse(SAMPLE + 'edge daemon <- client "events"\n')
    shuffled = replace(
        base,
        title=None,
        connections=tuple(reversed(base.connections)),
        elements=(replace(base.elements[0], slot=None), base.elements[1]),
    )
    assert equivalent(base, shuffled)


def test_equivalence_detects_content_changes() -> None:
    m = SAMPLE_MODEL
    assert not equivalent(m, replace(m, visual_type="flow"))
    assert not equivalent(m, replace(m, steps=tuple(reversed(m.steps))))
    assert not equivalent(m, replace(m, elements=(replace(m.elements[0], icon=None), m.elements[1])))
    assert not equivalent(m, replace(m, elements=(replace(m.elements[0], category="service"), m.elements[1])))
    assert not equivalent(m, replace(m, connections=(replace(m.connections[0], arrow="<->"),)))
    assert not equivalent(m, replace(m, connections=(replace(m.connections[0], label=None),)))
    assert not equivalent(m, replace(m, steps=(m.steps[0], replace(m.steps[1], word_index=6))))


# ---------------------------------------------------------------- errors


def test_unknown_visual_type_names_line_and_rule() -> None:
    err = _issue_of("# c\nvisual pie_chart v1\n")
    assert (err.line, err.rule) == (2, "vtype")
    assert "pie_chart" in str(err)


@pytest.mark.parametrize(
    ("bad_line", "rule", "element"),
    [
        ("node a : c", "element", None),
        ('node a : c "A" icon=', "element", None),
        ('edge a => b "x"', "connection", None),
        ('category c Label', "category", None),
        ("code k lines=3", "code", None),
        # The line parses, so the bad range also names its code block (Req 31.2: line and/or element).
        ("code k lines=5-2", "code", "k"),
        ("step show a at intro.b1", "step", None),
        ("step fade a at intro.b1:0", "step", None),
        ('box a "A"', "line", None),
        ('category c "bad \\q"', "string", None),
        ("visual flow again", "header", None),
    ],
)
def test_syntax_errors_name_line_and_rule(bad_line: str, rule: str, element: str | None) -> None:
    err = _issue_of(f'visual flow f1\ncategory ok "OK"\n{bad_line}\n')
    assert (err.line, err.rule, err.element) == (3, rule, element)
    where = "line 3" if element is None else f"line 3, element {element!r}"
    assert str(err).startswith(f"invalid Diagram_Spec: {where}: [{rule}]")


def test_missing_or_empty_header() -> None:
    err = _issue_of('node a : c "A"\n')
    assert (err.line, err.rule) == (1, "header")
    err = _issue_of("\n# only a comment\n")
    assert (err.line, err.rule) == (1, "header")


def test_duplicate_ids_name_the_element() -> None:
    err = _issue_of('visual flow f1\nnode a : c "A"\ncode a lines=1-2\n')
    assert (err.line, err.rule, err.element) == (3, "duplicate_id", "a")
    err = _issue_of('visual flow f1\ncategory c "C"\ncategory c "D"\n')
    assert (err.line, err.rule, err.element) == (3, "duplicate_id", "c")


def test_all_issues_are_collected() -> None:
    err = _issue_of('visual flow f1\nnode a\nedge a -> \nstep show a at b.b1:0\nwhat\n')
    assert [(i.line, i.rule) for i in err.issues] == [(2, "element"), (3, "connection"), (5, "line")]
