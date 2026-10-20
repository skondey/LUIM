"""Property 24: Layout containment and contrast (task 17.9).

Diagram models of every Visual type are generated with short labels, optional
titles, connections (some labelled, some self loops), optional slots and icons,
and code blocks for code highlights. Frames use several resolutions, Caption_Safe_Area
shares of 10..25% and minimum font sizes around the 30 px default. Text is
measured with a deterministic measurer (fixed advance per character) so the
test does not depend on installed fonts. Palettes come from the real Brand_Kit
(``discovery/brand_kit.json``) with every subject theme and both backgrounds.

For a model that layout reports as fitting, checked independently of
``layout_issues``:

* the Visual_Region / Caption_Safe_Area match the configured share;
* every element, label, icon, marker, legend entry, title, code panel and
  connection label lies inside the Visual_Region and outside the
  Caption_Safe_Area; connections and guides stay inside the Visual_Region;
* no two solid boxes overlap; element labels sit inside their shapes;
* every element and connection is placed, and the legend lists the categories;
* every text item is at or above the minimum font scaled by frame height;
* every text item reaches 4.5:1 and every meaningful graphic 3:1 against its
  worst adjacent colour; fills, backgrounds and adjacent colours are Brand_Kit
  colours, and text / line colours are Brand_Kit text colours whenever one of
  them reaches the threshold (``ensure_contrast`` is only a fallback).

A model that does not fit raises ``LayoutError`` naming the items that do not fit.
"""

from __future__ import annotations

import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.brand.kit import AA_GRAPHICS, AA_TEXT, contrast_ratio, load_brand_kit
from ddi_ai.visuals.layout import (
    Layout,
    LayoutError,
    LayoutSettings,
    Rect,
    TextMeasurer,
    layout,
    plan_colours,
)
from ddi_ai.visuals.palette import LEGEND_MIN_CATEGORIES, BrandKitError, LessonPalette, kit_colours, lesson_palette
from ddi_ai.visuals.spec.model import ARROWS, VISUAL_TYPES, Category, CodeBlock, Connection, DiagramModel, Element

KIT = load_brand_kit()
KIT_COLOURS = kit_colours(KIT)
KIT_TEXT = (KIT.colors.text.lower(), KIT.colors.text_on_dark.lower())
THEMES = sorted(KIT.subject_themes)
RESOLUTIONS = [(1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)]
LAYOUT_RULES = {"fit", "overlap", "caption_safe_area", "min_font"}


class FixedMeasurer(TextMeasurer):
    """Deterministic text metrics: fixed advance per character, line height 1.25 x size."""

    def __init__(self) -> None:  # no fonts needed
        self.fonts = None  # type: ignore[assignment]
        self._widths = {}
        self._heights = {}

    def width(self, text: str, kind: str, size: int) -> int:  # type: ignore[override]
        return math.ceil(len(text) * size * (0.6 if kind == "mono" else 0.55))

    def line_height(self, kind: str, size: int) -> int:  # type: ignore[override]
        return math.ceil(size * 1.25)


MEASURER = FixedMeasurer()


# --- strategies ---------------------------------------------------------------------------

_word = st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJ", min_size=2, max_size=9)


def _phrase(max_words: int) -> st.SearchStrategy[str]:
    return st.lists(_word, min_size=1, max_size=max_words).map(" ".join)


@st.composite
def diagram_models(draw: st.DrawFn) -> tuple[DiagramModel, dict[str, list[str]]]:
    """A valid diagram model (all references defined) and code lines for its code blocks."""
    vtype = draw(st.sampled_from(VISUAL_TYPES))
    n_cats = draw(st.integers(min_value=1, max_value=3))
    categories = tuple(Category(f"c{i}", draw(_phrase(2))) for i in range(n_cats))
    is_code = vtype == "code_highlight"
    n_elements = draw(st.integers(min_value=0, max_value=3) if is_code else st.integers(min_value=1, max_value=6))
    slot = st.none() | st.none() | st.lists(st.integers(0, 3), min_size=1, max_size=2).map(tuple)
    elements = tuple(
        Element(
            id=f"n{i}",
            category=draw(st.sampled_from(categories)).id,
            label=draw(_phrase(3)),
            icon=draw(st.none() | st.just("docker")),
            slot=draw(slot),
        )
        for i in range(n_elements)
    )
    ids = [e.id for e in elements]
    connections: tuple[Connection, ...] = ()
    if ids:
        connections = tuple(
            Connection(
                src=draw(st.sampled_from(ids)),
                arrow=draw(st.sampled_from(ARROWS)),
                dst=draw(st.sampled_from(ids)),
                label=draw(st.none() | _phrase(2)),
            )
            for _ in range(draw(st.integers(min_value=0, max_value=min(5, 2 * len(ids)))))
        )
    code_blocks: tuple[CodeBlock, ...] = ()
    code: dict[str, list[str]] = {}
    if is_code:
        for i in range(draw(st.integers(min_value=1, max_value=2))):
            start = draw(st.integers(min_value=1, max_value=5))
            end = draw(st.integers(min_value=start, max_value=start + 4))
            code_blocks += (CodeBlock(f"k{i}", start, end),)
            if draw(st.booleans()):
                code[f"k{i}"] = draw(
                    st.lists(st.text(alphabet="abcdefgh xyz=()_.", max_size=30), min_size=1, max_size=end - start + 1)
                )
    model = DiagramModel(
        visual_type=vtype,
        visual_id="v1",
        title=draw(st.none() | _phrase(4)),
        categories=categories,
        elements=elements,
        connections=connections,
        code_blocks=code_blocks,
    )
    return model, code


@st.composite
def frames(draw: st.DrawFn) -> LayoutSettings:
    width, height = draw(st.sampled_from(RESOLUTIONS))
    pct = draw(st.floats(min_value=10, max_value=25, allow_nan=False, allow_infinity=False))
    min_font = draw(st.integers(min_value=20, max_value=36))
    return LayoutSettings(width=width, height=height, caption_safe_area_pct=pct, min_font_px=min_font)


@st.composite
def theme_and_background(draw: st.DrawFn) -> tuple[str, str]:
    name = draw(st.sampled_from(THEMES))
    theme = KIT.subject_themes[name]
    return name, draw(st.sampled_from([theme.background_dark, theme.background_light])).lower()


# --- checks -------------------------------------------------------------------------------


def _overlap(a: Rect, b: Rect) -> bool:
    """Positive-area intersection, computed independently of ``Rect.intersects``."""
    if min(a.w, a.h, b.w, b.h) <= 0:
        return False
    return max(a.x, b.x) < min(a.x + a.w, b.x + b.w) and max(a.y, b.y) < min(a.y + a.h, b.y + b.h)


def _within(outer: Rect, inner: Rect) -> bool:
    return outer.x <= inner.x and outer.y <= inner.y and inner.x + inner.w <= outer.x + outer.w and (
        inner.y + inner.h <= outer.y + outer.h
    )


def _palette_for(model: DiagramModel, theme: str, bg: str) -> LessonPalette | None:
    try:
        return lesson_palette(KIT, theme, {model.visual_id: [c.id for c in model.categories]}, background=bg)
    except BrandKitError:
        return None  # no Brand_Kit accent reaches 3:1 on this background; covered by Property 22


def _known_names(model: DiagramModel) -> set[str]:
    names = {"title"}
    names |= {e.id for e in model.elements}
    names |= {f"{c.src}{c.arrow}{c.dst}" for c in model.connections}
    names |= {f"legend:{c.id}" for c in model.categories}
    names |= {f"code:{b.id}" for b in model.code_blocks}
    names |= {f"lifeline:{e.id}" for e in model.elements}
    names.add(f"axis:{model.visual_id}")
    return names


def _check_fits(result: Layout, model: DiagramModel, s: LayoutSettings) -> None:
    """Containment, Caption_Safe_Area, overlap, completeness and font size (Req 31.14, 31.15, 31.18)."""
    caption_h = math.ceil(s.height * s.caption_safe_area_pct / 100)
    region = Rect(0, 0, s.width, s.height - caption_h)
    caption = Rect(0, s.height - caption_h, s.width, caption_h)
    assert result.region == region
    assert result.caption_safe_area == caption
    assert 0.10 * s.height <= caption_h <= math.ceil(0.25 * s.height)

    def inside(name: str, rect: Rect) -> None:
        assert _within(region, rect), f"{name} {rect} outside the Visual_Region {region}"
        assert not _overlap(rect, caption), f"{name} {rect} in the Caption_Safe_Area {caption}"

    boxes = result.boxes()
    for name, rect in boxes:
        inside(name, rect)
    for el in result.elements:
        inside(f"label:{el.id}", el.label.rect)
        assert _within(el.rect, el.label.rect), f"label of {el.id} outside its shape"
        if el.icon is not None:
            inside(f"icon:{el.id}", el.icon)
        if el.marker is not None:
            inside(f"marker:{el.id}", el.marker)
    for item in result.legend:
        inside(f"swatch:{item.category}", item.swatch)
        inside(f"legend_text:{item.category}", item.text.rect)
    for block in result.code_blocks:
        inside(f"code_text:{block.id}", block.text.rect)
    lines = [(c.name, c.points) for c in result.connections] + [(g.name, g.points) for g in result.guides]
    for name, points in lines:
        for x, y in points:
            assert 0 <= x <= region.w and 0 <= y <= region.h, f"{name} point {(x, y)} outside the Visual_Region"

    # No two solid boxes overlap (Req 31.18).
    for i, (a, ra) in enumerate(boxes):
        for b, rb in boxes[i + 1 :]:
            assert not _overlap(ra, rb), f"{a} {ra} overlaps {b} {rb}"

    # Everything declared is placed.
    assert [e.id for e in result.elements] == [e.id for e in model.elements]
    assert len(result.connections) == len(model.connections)
    assert [b.id for b in result.code_blocks] == [b.id for b in model.code_blocks]
    cats = list(dict.fromkeys(e.category for e in model.elements))
    expected_legend = cats if len(cats) >= LEGEND_MIN_CATEGORIES else []
    assert [e.category for e in result.legend] == expected_legend
    assert (result.title is not None) == bool(model.title)

    # Minimum font size scaled by frame height (Req 31.14).
    min_font = max(1, math.ceil(s.min_font_px * s.height / 1080))
    assert result.min_font_size == min_font
    assert result.font_size >= min_font
    for name, block in result.texts():
        assert block.size >= min_font, f"{name} text {block.size}px below {min_font}px"


def _check_contrast(result: Layout, palette: LessonPalette) -> None:
    """4.5:1 text, 3:1 graphics vs the worst adjacent colour; Brand_Kit colours only (Req 31.13)."""
    plan = plan_colours(result, palette, KIT)
    assert plan.background in KIT_COLOURS
    assert plan.code_panel in KIT_COLOURS

    texts = {r.item: r for r in plan.results if r.kind == "text"}
    graphics = {r.item: r for r in plan.results if r.kind == "graphic"}

    expected_texts = {f"label:{el.id}" for el in result.elements}
    expected_texts |= {f"label:{c.name}" for c in result.connections if c.label is not None}
    expected_texts |= {f"legend_label:{e.category}" for e in result.legend}
    expected_texts |= {f"code:{b.id}" for b in result.code_blocks}
    if result.title is not None:
        expected_texts.add("title")
    expected_graphics = {el.id for el in result.elements}
    expected_graphics |= {c.name for c in result.connections}
    expected_graphics |= {g.name for g in result.guides}
    expected_graphics |= {f"legend:{e.category}" for e in result.legend}
    assert set(texts) == expected_texts
    assert set(plan.text_colours) == expected_texts
    assert set(graphics) == expected_graphics

    for r in plan.results:
        assert r.adjacent and all(a in KIT_COLOURS for a in r.adjacent), r
        worst = min(contrast_ratio(r.colour, a) for a in r.adjacent)
        assert r.ratio == worst and contrast_ratio(r.colour, r.worst) == worst
        minimum = AA_TEXT if r.kind == "text" else AA_GRAPHICS
        assert worst >= minimum, f"{r.kind} {r.item}: {r.colour} on {r.worst} is {worst}:1 < {minimum}:1"
        if r.kind == "text":
            assert plan.text_colours[r.item] == r.colour
            # A Brand_Kit text colour is used whenever one reaches 4.5:1 against every adjacent colour.
            if any(min(contrast_ratio(t, a) for a in r.adjacent) >= AA_TEXT for t in KIT_TEXT):
                assert r.colour in KIT_TEXT, f"{r.item} uses non-brand {r.colour}"

    # Element fills and legend swatches are the lesson's Brand_Kit category colours.
    for el in result.elements:
        assert graphics[el.id].colour == palette.colour(el.category) and graphics[el.id].colour in KIT_COLOURS
    for item in result.legend:
        assert graphics[f"legend:{item.category}"].colour == palette.colour(item.category)
    if any(contrast_ratio(t, plan.background) >= AA_TEXT for t in KIT_TEXT):
        assert plan.line_colour in KIT_TEXT
    assert plan.passes


# --- properties ---------------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 24: Layout containment and contrast
@settings(max_examples=150, deadline=None)
@given(mc=diagram_models(), s=frames(), tb=theme_and_background())
def test_layout_contains_everything_or_names_what_does_not_fit(
    mc: tuple[DiagramModel, dict[str, list[str]]], s: LayoutSettings, tb: tuple[str, str]
) -> None:
    """**Validates: Requirements 31.13, 31.14, 31.15, 31.18**"""
    model, code = mc
    theme, bg = tb
    palette = _palette_for(model, theme, bg)
    try:
        result = layout(model, palette, settings=s, measurer=MEASURER, code=code)
    except LayoutError as exc:
        # Does not fit: an invalid-spec error naming the items that do not fit (Req 31.18).
        assert exc.issues
        assert exc.visual_id == model.visual_id
        assert {i.rule for i in exc.issues} <= LAYOUT_RULES
        assert all(i.element is not None for i in exc.issues)
        assert exc.elements and set(exc.elements) <= _known_names(model)
        return

    _check_fits(result, model, s)
    if palette is not None:
        _check_contrast(result, palette)


# --- examples: small diagrams fit for every Visual type (the property is not vacuous) -----


def _small(vtype: str) -> tuple[DiagramModel, dict[str, list[str]]]:
    cats = (Category("c0", "Service"), Category("c1", "Store"))
    if vtype == "code_highlight":
        return (
            DiagramModel(
                visual_type="code_highlight",
                visual_id="v1",
                title="Run it",
                categories=cats,
                elements=(Element("n0", "c0", "Starts app"), Element("n1", "c1", "Mounts data")),
                code_blocks=(CodeBlock("k0", 1, 2),),
            ),
            {"k0": ["docker run app", "docker volume ls"]},
        )
    return (
        DiagramModel(
            visual_type=vtype,  # type: ignore[arg-type]
            visual_id="v1",
            title="Request path",
            categories=cats,
            elements=(
                Element("n0", "c0", "Client"),
                Element("n1", "c1", "Server", icon="docker"),
                Element("n2", "c0", "Cache"),
            ),
            connections=(Connection("n0", "->", "n1", "calls"), Connection("n1", "->", "n2")),
        ),
        {},
    )


# Feature: paid-access-security-and-assistant, Property 24: Layout containment and contrast
@pytest.mark.parametrize("vtype", VISUAL_TYPES)
def test_small_diagram_fits_with_brand_contrast(vtype: str) -> None:
    """**Validates: Requirements 31.13, 31.14, 31.15, 31.18**"""
    model, code = _small(vtype)
    s = LayoutSettings()
    palette = _palette_for(model, "default", KIT.subject_themes["default"].background.lower())
    assert palette is not None
    result = layout(model, palette, settings=s, measurer=MEASURER, code=code)
    _check_fits(result, model, s)
    _check_contrast(result, palette)
