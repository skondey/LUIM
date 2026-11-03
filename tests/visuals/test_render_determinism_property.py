"""Property 21: Deterministic rendering (task 17.13).

Small valid diagram models (every non-code Visual type, 1-4 elements in 1-3
categories, optional tool icons, connections and Build_Steps) are rendered twice
with the same inputs: the real Brand_Kit, the lesson palette, the course
``SlideStyle`` and its font measurer, a fixed resolution and the bundled icons.
Both runs must give the same number of keyframes and byte-identical PNGs, the
PNGs must carry no time or text metadata chunks, and the transition schedule
(timestamps) must be identical for the same step times and reduced-motion flag.
Models that do not fit the frame (``LayoutError``) are discarded.
"""

from __future__ import annotations

import struct

from hypothesis import assume, given, settings
from hypothesis import strategies as st

from ddi_ai.brand.kit import load_brand_kit
from ddi_ai.video_pipeline.slides import SlideStyle
from ddi_ai.visuals.layout import LayoutError, LayoutSettings, TextMeasurer
from ddi_ai.visuals.palette import lesson_palette
from ddi_ai.visuals.renderer import RenderedVisual, plan_transitions, render_visual
from ddi_ai.visuals.spec.model import (
    ARROWS,
    STEP_ACTIONS,
    VISUAL_TYPES,
    BuildStep,
    Category,
    Connection,
    DiagramModel,
    Element,
)

KIT = load_brand_kit()
STYLE = SlideStyle.from_kit(KIT)
MEASURER = TextMeasurer(STYLE.fonts)
SETTINGS = LayoutSettings(width=1280, height=720)

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
FORBIDDEN_CHUNKS = {b"tIME", b"tEXt", b"iTXt", b"zTXt"}

_word = st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEF", min_size=2, max_size=8)


def _phrase(max_words: int) -> st.SearchStrategy[str]:
    return st.lists(_word, min_size=1, max_size=max_words).map(" ".join)


@st.composite
def small_models(draw: st.DrawFn) -> DiagramModel:
    """A small valid diagram model: every reference (category, connection end, step target) is defined."""
    vtype = draw(st.sampled_from([t for t in VISUAL_TYPES if t != "code_highlight"]))
    n_cats = draw(st.integers(min_value=1, max_value=3))
    categories = tuple(Category(f"c{i}", draw(_phrase(2))) for i in range(n_cats))
    n_elements = draw(st.integers(min_value=1, max_value=4))
    elements = tuple(
        Element(
            id=f"n{i}",
            category=draw(st.sampled_from(categories)).id,
            label=draw(_phrase(2)),
            icon=draw(st.none() | st.just("docker")),
        )
        for i in range(n_elements)
    )
    ids = [e.id for e in elements]
    connections = tuple(
        Connection(draw(st.sampled_from(ids)), draw(st.sampled_from(ARROWS)), draw(st.sampled_from(ids)))
        for _ in range(draw(st.integers(min_value=0, max_value=3)))
    )
    steps = tuple(
        BuildStep(draw(st.sampled_from(STEP_ACTIONS)), draw(st.sampled_from(ids)), "b1", 2 * i)  # type: ignore[arg-type]
        for i in range(draw(st.integers(min_value=0, max_value=4)))
    )
    return DiagramModel(
        visual_type=vtype,  # type: ignore[arg-type]
        visual_id="v1",
        title=draw(st.none() | _phrase(3)),
        categories=categories,
        elements=elements,
        connections=connections,
        steps=steps,
    )


def _chunk_types(png: bytes) -> list[bytes]:
    """Chunk types of a PNG, in file order (length, type, data, CRC per chunk)."""
    assert png[:8] == PNG_SIGNATURE
    types: list[bytes] = []
    pos = 8
    while pos < len(png):
        (length,) = struct.unpack(">I", png[pos : pos + 4])
        types.append(png[pos + 4 : pos + 8])
        pos += 12 + length
    assert pos == len(png), "truncated PNG chunk"
    return types


def _render(model: DiagramModel) -> RenderedVisual:
    palette = lesson_palette(KIT, None, {model.visual_id: model.categories})
    return render_visual(model, palette, KIT, style=STYLE, settings=SETTINGS, measurer=MEASURER)


# Feature: paid-access-security-and-assistant, Property 21: Deterministic rendering
@settings(max_examples=25, deadline=None)
@given(model=small_models(), reduced_motion=st.booleans())
def test_same_inputs_render_byte_identical_keyframes(model: DiagramModel, reduced_motion: bool) -> None:
    """**Validates: Requirements 31.4**"""
    try:
        first = _render(model)
    except LayoutError:
        assume(False)
        return
    second = _render(model)

    # Same frame count and byte-identical frames.
    assert len(first.keyframes) == len(second.keyframes) == len(model.steps) + 1
    assert first.pngs == second.pngs
    assert (first.width, first.height) == (second.width, second.height)
    assert first.renderer_version == second.renderer_version

    # No timestamps or text metadata in any keyframe.
    for png in first.pngs:
        types = _chunk_types(png)
        assert types[0] == b"IHDR" and types[-1] == b"IEND"
        assert not FORBIDDEN_CHUNKS & set(types), f"metadata chunks {sorted(FORBIDDEN_CHUNKS & set(types))}"

    # Same timestamps: the transition schedule is identical for the same step times.
    times = [float(i) for i in range(len(model.steps))]
    assert plan_transitions(first, times, reduced_motion=reduced_motion) == plan_transitions(
        second, times, reduced_motion=reduced_motion
    )
