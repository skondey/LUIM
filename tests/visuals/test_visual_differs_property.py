# Feature: paid-access-security-and-assistant, Property 13: Visual difference rule
"""Property 13: Visual difference rule (task 18.5).

*For any* pair of consecutive Visuals, ``differs(prev, cur)`` is true if and
only if the type differs, the spec or demo reference differs, or ``cur`` reuses
the base and adds at least one Build_Step anchored inside ``cur``'s beat. After
post-processing, every non-first beat's Visual differs from the previous one,
or that beat is recorded as a gate failure.

**Validates: Requirements 29.2, 29.3**
"""

from __future__ import annotations

from dataclasses import replace

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.visuals.beats import Beat
from ddi_ai.visuals.planner import BeatDraft, BeatVisual, RecordedDemo, _resolve, differs
from ddi_ai.visuals.spec.model import (
    STEP_ACTIONS,
    VISUAL_TYPES,
    BuildStep,
    Category,
    Connection,
    DiagramModel,
    Element,
)
from ddi_ai.visuals.timeline import DEMO_TYPE

BEAT_IDS = ("s1.b1", "s1.b2", "s1.b3", "s1.b4")
LABELS = ("client", "daemon", "image", "registry", "volume")
DEMO_REFS = (("cast-01", 0.0, 4.2), ("cast-01", 4.2, 8.0), ("cast-02", 0.0, 4.2))
MUTATIONS = ("type", "label", "element", "category", "connection")
DEMO_TYPE_PAIRS = ((DEMO_TYPE, DEMO_TYPE), (DEMO_TYPE, "diagram"), ("diagram", DEMO_TYPE), ("diagram", "diagram"))


# ------------------------------------------------------------- differs(prev, cur) oracle


@st.composite
def diagram_models(draw):
    n = draw(st.integers(1, 4))
    elements = tuple(Element(f"e{i}", "c1", draw(st.sampled_from(LABELS))) for i in range(n))
    connections = tuple(Connection(f"e{i}", "->", f"e{i + 1}") for i in range(n - 1) if draw(st.booleans()))
    steps = tuple(
        BuildStep(
            draw(st.sampled_from(STEP_ACTIONS)),
            f"e{draw(st.integers(0, n - 1))}",
            draw(st.sampled_from(BEAT_IDS)),
            draw(st.integers(0, 5)),
        )
        for _ in range(draw(st.integers(0, 3)))
    )
    return DiagramModel(
        visual_type=draw(st.sampled_from(VISUAL_TYPES)),
        visual_id="v1",
        categories=(Category("c1", "tools"),),
        elements=elements,
        connections=connections,
        steps=steps,
    )


def mutate(model: DiagramModel, how: str) -> DiagramModel:
    """A model whose spec content certainly differs from ``model``'s."""
    if how == "type":
        return replace(model, visual_type=next(t for t in VISUAL_TYPES if t != model.visual_type))
    if how == "label":
        first = model.elements[0]
        return replace(model, elements=(replace(first, label=first.label + " v2"), *model.elements[1:]))
    if how == "element":
        return replace(model, elements=(*model.elements, Element(f"e{len(model.elements)}", "c1", "extra")))
    if how == "category":
        return replace(model, categories=(Category("c1", "services"),))
    return replace(model, connections=(*model.connections, Connection("e0", "<->", "e0", "loop")))


def reuse(model: DiagramModel) -> DiagramModel:
    """The same Visual content with only non-semantic changes (id, title, layout slots)."""
    return replace(
        model,
        visual_id="v9",
        title="Another title",
        elements=tuple(replace(e, slot=(k,)) for k, e in enumerate(model.elements)),
    )


@st.composite
def visual_pairs(draw):
    prev_beat, cur_beat = draw(st.lists(st.sampled_from(BEAT_IDS), min_size=2, max_size=2, unique=True))
    prev_kind, cur_kind = draw(st.sampled_from(DEMO_TYPE_PAIRS))
    if prev_kind == cur_kind == DEMO_TYPE:
        a, b = draw(st.sampled_from(DEMO_REFS)), draw(st.sampled_from(DEMO_REFS))
        prev = BeatVisual(prev_beat, "d1", DEMO_TYPE, demo=a)
        cur = BeatVisual(cur_beat, draw(st.sampled_from(("d1", "d2"))), DEMO_TYPE, demo=b)
        return prev, cur, a != b
    if prev_kind != cur_kind:
        model = draw(diagram_models())
        demo = BeatVisual(prev_beat, "d1", DEMO_TYPE, demo=draw(st.sampled_from(DEMO_REFS)))
        diagram = BeatVisual(cur_beat, "v1", model.visual_type, model=model)
        if prev_kind == DEMO_TYPE:
            return demo, diagram, True
        return replace(diagram, beat_id=prev_beat), replace(demo, beat_id=cur_beat), True
    base = draw(diagram_models())
    how = draw(st.sampled_from((None, *MUTATIONS)))
    cur_model = reuse(base) if how is None else mutate(base, how)
    prev = BeatVisual(prev_beat, base.visual_id, base.visual_type, model=base)
    cur = BeatVisual(cur_beat, cur_model.visual_id, cur_model.visual_type, model=cur_model)
    if how is not None:
        return prev, cur, True
    return prev, cur, any(step.beat_id == cur_beat for step in cur_model.steps)


@settings(max_examples=100, deadline=None)
@given(pair=visual_pairs())
def test_differs_iff_type_reference_or_new_build_step(pair):
    prev, cur, expected = pair
    assert differs(prev, cur) is expected


# ------------------------------------------------------------- after post-processing

WORDS = ("Docker", "runs", "every", "container", "image", "builds", "fast", "layers")
DIAGRAM_TYPES = ("flow", "architecture", "layers")
DEMOS = (
    RecordedDemo(segment_id="cast-01", command="docker ps", output="CONTAINER ID", duration_s=4.0),
    RecordedDemo(segment_id="cast-02", command="git status", output="On branch main", start_s=4.0, duration_s=3.0),
)


def spec_text(vtype: str, vid: str, label: str, step: tuple[str, int] | None) -> str:
    lines = [f"visual {vtype} {vid}", f'category c1 "{label}"', f'node n1 : c1 "{label}"']
    if step is not None:
        lines.append(f"step show n1 at {step[0]}:{step[1]}")
    return "\n".join(lines) + "\n"


@st.composite
def lessons(draw):
    n = draw(st.integers(2, 6))
    beats = [
        Beat(id=f"s1.b{i + 1}", section_id="s1", sentences=(i,),
             text=" ".join(draw(st.lists(st.sampled_from(WORDS), min_size=4, max_size=6))))  # fmt: skip
        for i in range(n)
    ]
    drafts: dict[str, BeatDraft] = {}
    for b in beats:
        if draw(st.booleans()):
            drafts[b.id] = BeatDraft(
                beat_id=b.id, demoable=True, reason="The beat runs a command.",
                command=draw(st.sampled_from(("docker ps", "git status"))),
                visual_id=draw(st.sampled_from(("d1", "d2"))),
            )  # fmt: skip
            continue
        step = (b.id, draw(st.integers(0, 3))) if draw(st.booleans()) else None
        spec = (
            spec_text(draw(st.sampled_from(DIAGRAM_TYPES)), "va", draw(st.sampled_from(LABELS)), step)
            if draw(st.integers(0, 4))
            else None
        )
        drafts[b.id] = BeatDraft(beat_id=b.id, reason="Explains the idea.",
                                 visual_id=draw(st.sampled_from(("va", "vb"))), spec=spec)  # fmt: skip
    return beats, drafts


@settings(max_examples=100, deadline=None)
@given(lesson=lessons())
def test_every_beat_differs_from_the_previous_or_is_a_gate_failure(lesson):
    beats, drafts = lesson
    items = _resolve(beats, drafts, DEMOS, {"fit": False}).items

    if items[0].visual is None:
        assert items[0].problems
    for prev, cur in zip(items, items[1:]):
        codes = {code for code, _ in cur.problems}
        if cur.visual is None:
            assert codes, f"beat {cur.beat.id} has no Visual and no recorded failure"
            continue
        same = prev.visual is not None and not differs(prev.visual, cur.visual)
        assert ("not_different" in codes) == same
