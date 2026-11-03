"""Property 27: Visual descriptions (task 18.7; Req 31.17).

For any diagram model, the planner's fallback :func:`describe` yields a
description of 1-3 sentences that names every category (the check used is
:func:`description_ok`, which the planner applies to the LLM's drafts), and a
missing, empty or over-long description fails that check. The lesson texts
built from a plan (:func:`beat_texts`, :func:`render_transcript`,
:func:`render_notes`, :func:`alt_texts`) carry each non-demo Visual's
description at the beat where the Visual appears, and never describe demos.

Labels are drawn from a punctuation-heavy alphabet (sentence stops, closing
quotes and brackets, whitespace) as well as arbitrary Unicode, because those
are the characters that decide sentence boundaries.
"""

from __future__ import annotations

from typing import Any

from hypothesis import assume, example, given, settings
from hypothesis import strategies as st

from ddi_ai.video_pipeline.captions import split_sentences
from ddi_ai.visuals.labels import normalise
from ddi_ai.visuals.pipeline import alt_texts, beat_texts, render_notes, render_transcript
from ddi_ai.visuals.planner import (
    MAX_DESCRIPTION_SENTENCES,
    DemoRef,
    PlanBeat,
    PlanVisual,
    VisualPlan,
    describe,
    description_ok,
)
from ddi_ai.visuals.spec import ARROWS, VISUAL_TYPES, Category, Connection, DiagramModel, Element

# --- strategies ---------------------------------------------------------------------------

_PUNCT_TEXT = st.text(alphabet=st.sampled_from(list("abcXYZ09 \t\n.!?\u2026\"')]\u201d\u2019(,;:-")), max_size=14)
_LABEL = _PUNCT_TEXT | st.text(max_size=14)


@st.composite
def _models(draw: st.DrawFn) -> DiagramModel:
    n_cat = draw(st.integers(min_value=1, max_value=4))
    categories = tuple(Category(id=f"c{i}", label=draw(_LABEL)) for i in range(n_cat))
    n_el = draw(st.integers(min_value=0, max_value=5))
    elements = tuple(
        Element(id=f"e{i}", category=draw(st.sampled_from([c.id for c in categories])), label=draw(_LABEL))
        for i in range(n_el)
    )
    connections: tuple[Connection, ...] = ()
    if elements:
        ids = [e.id for e in elements]
        connections = tuple(
            draw(
                st.lists(
                    st.builds(Connection, src=st.sampled_from(ids), arrow=st.sampled_from(ARROWS),
                              dst=st.sampled_from(ids), label=st.none() | _LABEL),  # fmt: skip
                    max_size=4,
                )
            )
        )
    return DiagramModel(
        visual_type=draw(st.sampled_from(VISUAL_TYPES)),
        visual_id="v1",
        title=draw(st.none() | _LABEL),
        categories=categories,
        elements=elements,
        connections=connections,
    )


# A realistic label shape ("(e.g.)") whose closing bracket after a stop ends a sentence.
_EG_MODEL = DiagramModel(
    visual_type="architecture",
    visual_id="v1",
    categories=(Category("c0", "Client (e.g.) app"), Category("c1", "Server (e.g.) API"),
                Category("c2", "Store (e.g.) DB")),  # fmt: skip
)


# --- properties ---------------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 27: Visual descriptions
@settings(max_examples=200, deadline=None)
@given(model=_models())
@example(model=_EG_MODEL)
def test_fallback_description_has_one_to_three_sentences_naming_every_category(model: DiagramModel) -> None:
    """**Validates: Requirements 31.17**"""
    text = describe(model)
    sentences = split_sentences(text)
    assert 1 <= len(sentences) <= MAX_DESCRIPTION_SENTENCES, sentences
    hay = normalise(text)
    for c in model.categories:
        assert normalise(c.label) in hay, c.label
    assert description_ok(text, model)


# Feature: paid-access-security-and-assistant, Property 27: Visual descriptions
@settings(max_examples=100, deadline=None)
@given(model=_models(), blank=st.sampled_from([None, "", " ", "\n\t "]), extra=st.integers(min_value=1, max_value=3))
def test_missing_empty_or_long_descriptions_fail_the_check(model: DiagramModel, blank: str | None, extra: int) -> None:
    """**Validates: Requirements 31.17**"""
    assert not description_ok(blank, model)

    # Every category named, but more than three sentences.
    names = ", ".join(" ".join(c.label.replace(".", " ").replace("!", " ").replace("?", " ").split())
                      for c in model.categories)  # fmt: skip
    head = f"This diagram shows {names} here."
    long = " ".join([head] + [f"Sentence number {k} adds detail." for k in range(MAX_DESCRIPTION_SENTENCES + extra - 1)])
    assume(len(split_sentences(long)) > MAX_DESCRIPTION_SENTENCES)
    assert not description_ok(long, model)

    # One sentence that leaves out a category name.
    short = "This diagram shows it."
    needle = normalise(model.categories[0].label)
    assume(needle and needle not in normalise(short))
    assert not description_ok(short, model)


# --- lesson texts: description placement --------------------------------------------------

_TYPES = {"v1": "architecture", "v2": "flow", "v3": "sequence", "d1": "demo", "d2": "demo"}


def _script(n: int) -> dict[str, Any]:
    narration = " ".join(f"Sentence {k} is narrated here." for k in range(n))
    return {"lesson_id": "s01e01", "sections": [{"id": "concept", "narration": narration}]}


@st.composite
def _plans(draw: st.DrawFn) -> VisualPlan:
    picks = draw(st.lists(st.sampled_from([None, *_TYPES]), min_size=1, max_size=8))
    beats = []
    for i, vid in enumerate(picks):
        visual = None
        description = None
        if vid is not None:
            vtype = _TYPES[vid]
            if vtype == "demo":
                visual = PlanVisual(visual_id=vid, type="demo", demo_ref=DemoRef(segment_id=vid, start_s=0, end_s=1))
            else:
                visual = PlanVisual(visual_id=vid, type=vtype, spec=f"spec {vid}")
                description = f"Figure {vid} at beat {i} shows the Service category."
        beats.append(PlanBeat(beat_id=f"b{i}", sentences=[i], demoable=vid in ("d1", "d2"), reason="Explains.",
                              visual=visual, description=description))  # fmt: skip
    return VisualPlan(lesson_id="s01e01", beats=beats)


def _narration(i: int) -> str:
    return f"Sentence {i} is narrated here."


# Feature: paid-access-security-and-assistant, Property 27: Visual descriptions
@settings(max_examples=100, deadline=None)
@given(plan=_plans())
def test_descriptions_are_placed_where_each_visual_appears(plan: VisualPlan) -> None:
    """**Validates: Requirements 31.17**"""
    script = _script(len(plan.beats))

    # Reference: a non-demo Visual is described at a beat whose Visual differs from the previous beat's.
    expected: list[tuple[int, str, str]] = []  # (beat index, visual type, description)
    prev: str | None = None
    for i, pb in enumerate(plan.beats):
        vid = pb.visual.visual_id if pb.visual else None
        if pb.visual is not None and pb.visual.type != "demo" and vid != prev:
            expected.append((i, pb.visual.type, pb.description or ""))
        prev = vid

    texts = beat_texts(plan, script)
    assert [bt.beat_id for bt in texts] == [pb.beat_id for pb in plan.beats]
    assert [(int(bt.beat_id[1:]), bt.visual_type, bt.description) for bt in texts if bt.description] == expected
    for bt in texts:
        assert bt.narration == _narration(int(bt.beat_id[1:]))
        if bt.visual_type == "demo":
            assert bt.description is None

    # Transcript: each description line comes right before the narration of its beat.
    lines = render_transcript(script, plan).splitlines()
    marks = [k for k, line in enumerate(lines) if line.startswith("[Visual: ")]
    assert [lines[k] for k in marks] == [f"[Visual: {d}]" for _, _, d in expected]
    for k, (i, _, _) in zip(marks, expected, strict=True):
        assert next(line for line in lines[k + 1 :] if line) == _narration(i)

    # Notes: one figure line per appearance, with the Visual type.
    notes = [line for line in render_notes(script, plan).splitlines() if line.startswith("  - Figure (")]
    assert notes == [f"  - Figure ({t}): {d}" for _, t, d in expected]

    # Alt text: one row per non-demo Visual, its first description, every beat it spans.
    rows = {r["visual_id"]: r for r in alt_texts(plan)}
    non_demo = [pb for pb in plan.beats if pb.visual is not None and pb.visual.type != "demo"]
    assert set(rows) == {pb.visual.visual_id for pb in non_demo}  # type: ignore[union-attr]
    for vid, row in rows.items():
        spans = [pb for pb in non_demo if pb.visual.visual_id == vid]  # type: ignore[union-attr]
        assert row["beat_ids"] == [pb.beat_id for pb in spans]
        assert row["alt_text"] == spans[0].description
        assert row["type"] == _TYPES[vid]
