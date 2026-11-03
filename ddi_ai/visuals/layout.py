"""Deterministic Diagram_Renderer layout (task 17.8; Req 31.13, 31.14, 31.15, 31.18).

:func:`layout` places one :class:`~ddi_ai.visuals.spec.model.DiagramModel` in
the frame. It is a pure function of the model, the lesson palette (glyphs and
legend names), the :class:`LayoutSettings` and the fonts: no randomness, no
clock, no set iteration, so the same inputs give an identical :class:`Layout`
(the base of pixel-identical frames, Req 31.4).

Frame geometry
    The Visual_Region is the full frame minus the Caption_Safe_Area, a band at
    the bottom of ``ceil(height * caption_safe_area_pct / 100)`` pixels
    (``visuals.caption_safe_area_pct``, default 15, 10..25; Req 31.15).
    Everything is placed inside :attr:`Layout.content`, the Visual_Region
    inset by a margin, so nothing reaches the Caption_Safe_Area.

Text
    Text is measured with the brand fonts from
    :func:`ddi_ai.video_pipeline.slides.find_fonts` through Pillow
    (:class:`TextMeasurer`). The minimum font size is ``video.demo.min_font_px``
    (30 px at 1080p, bugfix 2.15) scaled in proportion to frame height
    (:func:`scaled_min_font`, Req 31.14). Layout first tries a slightly larger
    preferred size and steps down to the minimum; it never goes below it.

Per Visual type (design Part A2)
    * architecture, flow: left-to-right layers (longest path over the
      connections, back edges of cycles ignored), ``slot=col[,row]`` overrides;
    * sequence: lanes (participants as lane headers, lifelines, one message
      row per connection in declaration order);
    * layers: a vertical stack of equal-width bands (``slot=level``);
    * comparison, before_after: two columns (by category when there are
      exactly two, else alternating; ``slot=col[,row]``);
    * timeline: a horizontal axis (``slot=position``);
    * icon_composition: a near-square grid; comparison_table: a grid with one
      column per category (``slot=col,row``);
    * code_highlight: code panels (mono font) with annotations to the right.

Fit (Req 31.18)
    :func:`layout_issues` checks the result: every element, label, legend
    entry, title and code panel inside the Visual_Region (and none in the
    Caption_Safe_Area), every connection and guide inside it, every text at or
    above the scaled minimum font size, element labels inside their shapes and
    no two boxes overlapping. If no font size from preferred down to the
    minimum gives a clean layout, :func:`layout` raises :class:`LayoutError`
    (a :class:`~ddi_ai.visuals.spec.model.DiagramSpecError`) naming the
    elements that do not fit.

Contrast (Req 31.13)
    :func:`plan_colours` resolves text colours (Brand_Kit text colours first,
    ``ensure_contrast`` only as a fallback) and checks every text item at
    4.5:1 and every meaningful graphic at 3:1 against the adjacent colour with
    the lowest contrast. Since layout guarantees no overlaps, the colours
    adjacent to an element's edge are the Visual background, and its label
    sits on the element fill.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from ddi_ai.brand.kit import AA_GRAPHICS, AA_TEXT, BrandKit, contrast_ratio
from ddi_ai.video_pipeline.slides import FontSet, ensure_contrast, find_fonts
from ddi_ai.visuals.palette import LEGEND_MIN_CATEGORIES, Glyph, LessonPalette
from ddi_ai.visuals.spec.model import DiagramModel, DiagramSpecError, Element, SpecIssue

FontKind = Literal["heading", "body", "mono"]
LayoutKind = Literal["layered", "lanes", "stack", "two_column", "axis", "grid", "code_panel"]

#: Frame height at which ``video.demo.min_font_px`` and the spacing constants apply.
REFERENCE_HEIGHT = 1080
DEFAULT_CAPTION_SAFE_AREA_PCT = 15.0
MIN_CAPTION_SAFE_AREA_PCT = 10.0
MAX_CAPTION_SAFE_AREA_PCT = 25.0
DEFAULT_MIN_FONT_PX = 30

# Sizes in px at 1080p, scaled by frame height.
PREFERRED_FONT_PX = 36  # first size tried; layout steps down to the minimum
FONT_STEP_PX = 2
TITLE_SCALE = 1.25  # title size relative to label size
MARGIN_PX = 48  # inset of the content area inside the Visual_Region
PAD_PX = 16  # padding inside shapes and around labels
COL_GAP_PX = 72
ROW_GAP_PX = 36
SECTION_GAP_PX = 32  # between title, body and legend
LEGEND_GAP_PX = 32  # between legend entries
LINE_SPACING = 0.2  # extra space between wrapped lines, times font size
ICON_SCALE = 1.5  # icon square side, times label line height
ANNOTATION_SHARE = 0.3  # code_highlight: max annotation width share of the body

#: Layout family per Visual type (design Part A2).
LAYOUT_KINDS: dict[str, LayoutKind] = {
    "architecture": "layered",
    "flow": "layered",
    "sequence": "lanes",
    "layers": "stack",
    "comparison": "two_column",
    "before_after": "two_column",
    "timeline": "axis",
    "icon_composition": "grid",
    "comparison_table": "grid",
    "code_highlight": "code_panel",
}

# Shape bounding box from the content box (cw x ch): W = fx*cw + fth*ch, H = fy*ch (+ padding).
# The content box is inscribed in the drawn shape, so text never touches the outline.
_SHAPE_FACTORS: dict[str, tuple[float, float, float]] = {
    "rounded_rect": (1.0, 0.0, 1.0),
    "ellipse": (1.42, 0.0, 1.42),
    "hexagon": (1.0, 1.0, 1.0),
    "diamond": (2.0, 0.0, 2.0),
    "parallelogram": (1.0, 0.6, 1.0),
    "octagon": (1.2, 0.0, 1.2),
}


# --------------------------------------------------------------------------- #
# Geometry
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Rect:
    """Axis-aligned integer rectangle; ``right``/``bottom`` are exclusive."""

    x: int
    y: int
    w: int
    h: int

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    @property
    def cx(self) -> int:
        return self.x + self.w // 2

    @property
    def cy(self) -> int:
        return self.y + self.h // 2

    def intersects(self, other: Rect) -> bool:
        """True if the two rectangles share a region of positive area."""
        if self.w <= 0 or self.h <= 0 or other.w <= 0 or other.h <= 0:
            return False
        return self.x < other.right and other.x < self.right and self.y < other.bottom and other.y < self.bottom

    def contains(self, other: Rect) -> bool:
        return self.x <= other.x and self.y <= other.y and other.right <= self.right and other.bottom <= self.bottom

    def contains_point(self, point: tuple[int, int]) -> bool:
        px, py = point
        return self.x <= px <= self.right and self.y <= py <= self.bottom

    def inset(self, d: int) -> Rect:
        return Rect(self.x + d, self.y + d, max(0, self.w - 2 * d), max(0, self.h - 2 * d))


def caption_safe_height(height: int, pct: float = DEFAULT_CAPTION_SAFE_AREA_PCT) -> int:
    """Height in px of the Caption_Safe_Area at the bottom of the frame (Req 31.15)."""
    return math.ceil(height * pct / 100)


def caption_safe_area(width: int, height: int, pct: float = DEFAULT_CAPTION_SAFE_AREA_PCT) -> Rect:
    h = caption_safe_height(height, pct)
    return Rect(0, height - h, width, h)


def visual_region(width: int, height: int, pct: float = DEFAULT_CAPTION_SAFE_AREA_PCT) -> Rect:
    """The full frame minus the Caption_Safe_Area."""
    return Rect(0, 0, width, height - caption_safe_height(height, pct))


def scaled_min_font(height: int, min_font_px: int = DEFAULT_MIN_FONT_PX) -> int:
    """Minimum font size at ``height``: ``min_font_px`` at 1080p, proportional to frame height (Req 31.14)."""
    return max(1, math.ceil(min_font_px * height / REFERENCE_HEIGHT))


@dataclass(frozen=True)
class LayoutSettings:
    """Frame size, Caption_Safe_Area share and the 1080p minimum font size."""

    width: int = 1920
    height: int = 1080
    caption_safe_area_pct: float = DEFAULT_CAPTION_SAFE_AREA_PCT
    min_font_px: int = DEFAULT_MIN_FONT_PX

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise ValueError(f"frame size must be positive, got {self.width}x{self.height}")
        if not MIN_CAPTION_SAFE_AREA_PCT <= self.caption_safe_area_pct <= MAX_CAPTION_SAFE_AREA_PCT:
            raise ValueError(
                f"visuals.caption_safe_area_pct must be {MIN_CAPTION_SAFE_AREA_PCT:g}..{MAX_CAPTION_SAFE_AREA_PCT:g}, "
                f"got {self.caption_safe_area_pct!r}"
            )
        if self.min_font_px < 1:
            raise ValueError(f"video.demo.min_font_px must be >= 1, got {self.min_font_px!r}")

    @classmethod
    def from_config(cls, config: Any, *, width: int = 1920, height: int = 1080) -> LayoutSettings:
        """Read ``visuals.caption_safe_area_pct`` and ``video.demo.min_font_px`` (missing = defaults)."""
        visuals = getattr(config, "visuals", None)
        demo = getattr(getattr(config, "video", None), "demo", None)
        pct = getattr(visuals, "caption_safe_area_pct", None)
        min_font = getattr(demo, "min_font_px", None)
        return cls(
            width=width,
            height=height,
            caption_safe_area_pct=float(DEFAULT_CAPTION_SAFE_AREA_PCT if pct is None else pct),
            min_font_px=int(DEFAULT_MIN_FONT_PX if min_font is None else min_font),
        )

    def px(self, base: float) -> int:
        """A 1080p size scaled to this frame height (at least 1)."""
        return max(1, round(base * self.height / REFERENCE_HEIGHT))

    @property
    def min_font(self) -> int:
        return scaled_min_font(self.height, self.min_font_px)

    @property
    def region(self) -> Rect:
        return visual_region(self.width, self.height, self.caption_safe_area_pct)

    @property
    def caption_area(self) -> Rect:
        return caption_safe_area(self.width, self.height, self.caption_safe_area_pct)

    def font_sizes(self) -> tuple[int, ...]:
        """Label sizes tried in order: preferred down to the scaled minimum (never below it)."""
        low = self.min_font
        high = max(low, self.px(PREFERRED_FONT_PX))
        return (*range(high, low, -self.px(FONT_STEP_PX)), low)


# --------------------------------------------------------------------------- #
# Text measurement
# --------------------------------------------------------------------------- #


class TextMeasurer:
    """Measures text with the brand fonts (Pillow ``ImageFont``); results are cached per instance."""

    def __init__(self, fonts: FontSet | None = None) -> None:
        self.fonts = fonts if fonts is not None else find_fonts()
        self._widths: dict[tuple[str, int, str], int] = {}
        self._heights: dict[tuple[str, int], int] = {}

    def width(self, text: str, kind: FontKind, size: int) -> int:
        key = (kind, size, text)
        cached = self._widths.get(key)
        if cached is None:
            cached = math.ceil(self.fonts.get(kind, size).getlength(text)) if text else 0
            self._widths[key] = cached
        return cached

    def line_height(self, kind: FontKind, size: int) -> int:
        key = (kind, size)
        cached = self._heights.get(key)
        if cached is None:
            font = self.fonts.get(kind, size)
            try:
                ascent, descent = font.getmetrics()  # type: ignore[union-attr]
                cached = ascent + descent
            except AttributeError:  # bitmap font without metrics
                box = font.getbbox("Ag")
                cached = int(box[3] - box[1])
            cached = max(1, int(cached))
            self._heights[key] = cached
        return cached

    def wrap(self, text: str, kind: FontKind, size: int, max_width: int) -> tuple[str, ...]:
        """Greedy word wrap; a single word wider than ``max_width`` stays on its own line."""
        words = text.split()
        if not words:
            return ("",)
        lines: list[str] = []
        current = words[0]
        for word in words[1:]:
            candidate = f"{current} {word}"
            if self.width(candidate, kind, size) <= max_width:
                current = candidate
            else:
                lines.append(current)
                current = word
        lines.append(current)
        return tuple(lines)


_DEFAULT_MEASURER: TextMeasurer | None = None


def default_measurer() -> TextMeasurer:
    """Process-wide measurer over the brand fonts from ``assets/fonts``."""
    global _DEFAULT_MEASURER
    if _DEFAULT_MEASURER is None:
        _DEFAULT_MEASURER = TextMeasurer()
    return _DEFAULT_MEASURER


# --------------------------------------------------------------------------- #
# Layout result
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class TextBlock:
    """One or more lines of text; ``rect`` is the measured bounding box."""

    lines: tuple[str, ...]
    rect: Rect
    font: FontKind
    size: int
    line_height: int
    spacing: int

    @property
    def text(self) -> str:
        return " ".join(self.lines)

    def at(self, x: int, y: int) -> TextBlock:
        return replace(self, rect=Rect(x, y, self.rect.w, self.rect.h))

    def line_rect(self, index: int) -> Rect:
        """Box of line ``index`` (0-based), e.g. for code-line highlights."""
        return Rect(self.rect.x, self.rect.y + index * (self.line_height + self.spacing), self.rect.w, self.line_height)


@dataclass(frozen=True)
class PlacedElement:
    id: str
    category: str
    glyph: Glyph
    rect: Rect  # bounding box of the drawn shape
    label: TextBlock  # inside ``rect`` (inscribed in the shape)
    cell: tuple[int, int]  # (column / lane / position, row) after compaction
    icon: Rect | None = None  # icon square left of the label (Req 31.8)
    marker: Rect | None = None  # numbered marker for glyph variants > 0


@dataclass(frozen=True)
class PlacedConnection:
    src: str
    arrow: str
    dst: str
    points: tuple[tuple[int, int], ...]  # polyline from the src side to the dst side
    label: TextBlock | None = None

    @property
    def name(self) -> str:
        return f"{self.src}{self.arrow}{self.dst}"


@dataclass(frozen=True)
class PlacedLegendEntry:
    category: str
    name: str
    glyph: Glyph
    swatch: Rect
    text: TextBlock
    rect: Rect  # swatch + text


@dataclass(frozen=True)
class PlacedCodeBlock:
    id: str
    rect: Rect  # the code panel
    text: TextBlock  # mono text inside the panel


@dataclass(frozen=True)
class Guide:
    """A non-text graphic that carries meaning: a lifeline or a timeline axis."""

    kind: Literal["lifeline", "axis"]
    owner: str  # element id for lifelines, the Visual id for the axis
    points: tuple[tuple[int, int], ...]

    @property
    def name(self) -> str:
        return f"{self.kind}:{self.owner}"


@dataclass(frozen=True)
class Layout:
    visual_id: str
    visual_type: str
    kind: LayoutKind
    width: int
    height: int
    region: Rect  # Visual_Region (frame minus Caption_Safe_Area)
    caption_safe_area: Rect
    content: Rect  # region inset by the margin; every item lies inside it
    body: Rect  # content minus title and legend
    font_size: int  # label / legend / code size used
    min_font_size: int  # scaled minimum (Req 31.14)
    title: TextBlock | None
    elements: tuple[PlacedElement, ...]
    connections: tuple[PlacedConnection, ...]
    legend: tuple[PlacedLegendEntry, ...]
    code_blocks: tuple[PlacedCodeBlock, ...] = ()
    guides: tuple[Guide, ...] = ()

    def element(self, element_id: str) -> PlacedElement:
        for el in self.elements:
            if el.id == element_id:
                return el
        raise KeyError(element_id)

    def boxes(self) -> list[tuple[str, Rect]]:
        """Named solid boxes that must not overlap one another."""
        out: list[tuple[str, Rect]] = []
        if self.title is not None:
            out.append(("title", self.title.rect))
        out += [(el.id, el.rect) for el in self.elements]
        out += [(c.name, c.label.rect) for c in self.connections if c.label is not None]
        out += [(f"legend:{e.category}", e.rect) for e in self.legend]
        out += [(f"code:{b.id}", b.rect) for b in self.code_blocks]
        return out

    def texts(self) -> list[tuple[str, TextBlock]]:
        """Every text item with its owner's name."""
        out: list[tuple[str, TextBlock]] = []
        if self.title is not None:
            out.append(("title", self.title))
        out += [(el.id, el.label) for el in self.elements]
        out += [(c.name, c.label) for c in self.connections if c.label is not None]
        out += [(f"legend:{e.category}", e.text) for e in self.legend]
        out += [(f"code:{b.id}", b.text) for b in self.code_blocks]
        return out


# --------------------------------------------------------------------------- #
# Errors and fit validation
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class LayoutIssue(SpecIssue):
    """A fit problem; ``others`` names the other items involved (e.g. an overlap partner)."""

    others: tuple[str, ...] = ()


class LayoutError(DiagramSpecError):
    """The diagram does not fit the Visual_Region at the minimum font size (Req 31.18)."""

    def __init__(self, issues: Sequence[SpecIssue], visual_id: str | None = None) -> None:
        super().__init__(list(issues))
        self.visual_id = visual_id

    @property
    def elements(self) -> tuple[str, ...]:
        """Every element / item named by the issues, in issue order."""
        names: list[str] = []
        for issue in self.issues:
            if issue.element is not None:
                names.append(issue.element)
            names += list(getattr(issue, "others", ()))
        return tuple(dict.fromkeys(names))


def _source_lines(model: DiagramModel | None) -> dict[str, int | None]:
    if model is None:
        return {}
    lines: dict[str, int | None] = {e.id: e.line for e in model.elements}
    for c in model.connections:
        lines.setdefault(f"{c.src}{c.arrow}{c.dst}", c.line)
    for b in model.code_blocks:
        lines.setdefault(f"code:{b.id}", b.line)
    return lines


def layout_issues(result: Layout, model: DiagramModel | None = None) -> list[SpecIssue]:
    """Every containment, Caption_Safe_Area, minimum-font and overlap problem of ``result`` (empty = fits)."""
    lines = _source_lines(model)
    issues: list[SpecIssue] = []
    pct = round(result.caption_safe_area.h * 100 / result.height, 1) if result.height else 0

    def add(rule: str, name: str, message: str, others: tuple[str, ...] = ()) -> None:
        issues.append(LayoutIssue(rule=rule, message=message, line=lines.get(name), element=name, others=others))

    bounds, caption = result.content, result.caption_safe_area
    boxes = result.boxes()
    for name, rect in boxes:
        if rect.intersects(caption):
            add("caption_safe_area", name, f"{name} extends into the Caption_Safe_Area (bottom {pct:g}% of the frame)")
        elif not bounds.contains(rect):
            add("fit", name, f"{name} does not fit inside the Visual_Region at {result.font_size}px text")
    for name, block in result.texts():
        if block.size < result.min_font_size:
            add("min_font", name, f"{name} text is {block.size}px, below the minimum {result.min_font_size}px")
    for el in result.elements:
        if not el.rect.contains(el.label.rect):
            add("fit", el.id, f"label of {el.id} does not fit inside its shape")
    for block in result.code_blocks:
        if not block.rect.contains(block.text.rect):
            add("fit", f"code:{block.id}", f"code block {block.id} text does not fit inside its panel")
    for conn in result.connections:
        if not all(bounds.contains_point(p) for p in conn.points):
            add("fit", conn.name, f"connection {conn.name} runs outside the Visual_Region")
    for guide in result.guides:
        if not all(bounds.contains_point(p) for p in guide.points):
            add("fit", guide.name, f"{guide.name} runs outside the Visual_Region")
    for i, (a, ra) in enumerate(boxes):
        for b, rb in boxes[i + 1 :]:
            if ra.intersects(rb):
                add("overlap", a, f"{a} overlaps {b}", (b,))
    return issues


# --------------------------------------------------------------------------- #
# Layout engine
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class _Box:
    """A measured element before placement."""

    w: int
    h: int
    text: TextBlock
    icon: int  # icon side (0 = none)
    marker: int  # marker side (0 = none)
    content_w: int
    content_h: int


class _Engine:
    def __init__(
        self,
        model: DiagramModel,
        palette: LessonPalette | None,
        settings: LayoutSettings,
        measurer: TextMeasurer,
        code: Mapping[str, Sequence[str]],
        size: int,
    ) -> None:
        self.m = model
        self.palette = palette
        self.s = settings
        self.t = measurer
        self.code = code
        self.size = size
        self.title_size = max(size, round(size * TITLE_SCALE))
        self.pad = settings.px(PAD_PX)
        self.gap = settings.px(COL_GAP_PX)
        self.row_gap = settings.px(ROW_GAP_PX)
        self.section_gap = settings.px(SECTION_GAP_PX)
        self.legend_gap = settings.px(LEGEND_GAP_PX)
        self.lh = measurer.line_height("body", size)
        self.region = settings.region
        self.content = self.region.inset(settings.px(MARGIN_PX))
        self.elements: dict[str, Element] = {e.id: e for e in model.elements}
        self.glyphs, self.names = self._categories()

    # ---------------------------------------------------------------- helpers

    def _categories(self) -> tuple[dict[str, Glyph], dict[str, str]]:
        order = list(dict.fromkeys([c.id for c in self.m.categories] + [e.category for e in self.m.elements]))
        names = {c.id: c.label for c in self.m.categories}
        glyphs: dict[str, Glyph] = {}
        for i, cid in enumerate(order):
            entry = None
            if self.palette is not None:
                try:
                    entry = self.palette.entry(cid)
                except KeyError:
                    entry = None
            if entry is not None:
                glyphs[cid], names[cid] = entry.glyph, entry.name
            else:
                glyphs[cid] = Glyph.for_index(i)
                names.setdefault(cid, cid)
        return glyphs, names

    def _text(self, lines: Sequence[str], kind: FontKind, size: int) -> TextBlock:
        lh = self.t.line_height(kind, size)
        spacing = round(size * LINE_SPACING)
        w = max((self.t.width(line, kind, size) for line in lines), default=0)
        h = len(lines) * lh + max(0, len(lines) - 1) * spacing
        return TextBlock(tuple(lines), Rect(0, 0, w, h), kind, size, lh, spacing)

    def _box(self, el: Element, max_w: int) -> _Box:
        glyph = self.glyphs[el.category]
        fx, fth, fy = _SHAPE_FACTORS.get(glyph.shape, _SHAPE_FACTORS["rounded_rect"])
        icon = round(self.lh * ICON_SCALE) if el.icon else 0
        marker = self.lh if glyph.variant > 0 else 0
        extra = (icon + self.pad if icon else 0) + (marker + self.pad if marker else 0)
        budget = max(1, math.floor((max_w - 2 * self.pad - fth * self.lh) / fx) - extra)
        text = self._text(self.t.wrap(el.label, "body", self.size, budget), "body", self.size)
        content_w = text.rect.w + extra
        content_h = max(text.rect.h, icon, marker)
        w = math.ceil(fx * content_w + fth * content_h) + 2 * self.pad
        h = math.ceil(fy * content_h) + 2 * self.pad
        return _Box(w, h, text, icon, marker, content_w, content_h)

    def _place(self, el: Element, box: _Box, rect: Rect, cell: tuple[int, int]) -> PlacedElement:
        left = rect.x + (rect.w - box.content_w) // 2
        text_x = left + (box.icon + self.pad if box.icon else 0)
        label = box.text.at(text_x, rect.y + (rect.h - box.text.rect.h) // 2)
        icon = Rect(left, rect.y + (rect.h - box.icon) // 2, box.icon, box.icon) if box.icon else None
        marker = (
            Rect(text_x + box.text.rect.w + self.pad, rect.y + (rect.h - box.marker) // 2, box.marker, box.marker)
            if box.marker
            else None
        )
        return PlacedElement(el.id, el.category, self.glyphs[el.category], rect, label, cell, icon, marker)

    def _label(self, text: str | None, max_w: int) -> TextBlock | None:
        if not text:
            return None
        return self._text(self.t.wrap(text, "body", self.size, max(1, max_w)), "body", self.size)

    def _put_label(
        self,
        block: TextBlock,
        cx: int,
        cy: int,
        body: Rect,
        avoid: list[Rect],
        offsets: Sequence[tuple[int, int]],
    ) -> TextBlock:
        """Centre ``block`` on (cx, cy) plus the first offset that stays in ``body`` and clear of ``avoid``."""
        w, h = block.rect.w, block.rect.h
        candidates = [Rect(cx - w // 2 + dx, cy - h // 2 + dy, w, h) for dx, dy in offsets]
        for rect in candidates:
            if body.contains(rect) and not any(rect.intersects(o) for o in avoid):
                return block.at(rect.x, rect.y)
        return block.at(candidates[0].x, candidates[0].y)

    def _vertical_offsets(self, block: TextBlock) -> list[tuple[int, int]]:
        step = block.rect.h + self.pad
        return [(0, 0)] + [(0, s * k * step) for k in (1, 2, 3) for s in (1, -1)]

    # ---------------------------------------------------------------- frame parts

    def _title(self) -> TextBlock | None:
        if not self.m.title:
            return None
        lines = self.t.wrap(self.m.title, "heading", self.title_size, self.content.w)
        block = self._text(lines, "heading", self.title_size)
        return block.at(self.content.x + max(0, (self.content.w - block.rect.w) // 2), self.content.y)

    def _legend(self) -> tuple[PlacedLegendEntry, ...]:
        cats = list(dict.fromkeys(e.category for e in self.m.elements))
        if len(cats) < LEGEND_MIN_CATEGORIES:
            return ()
        sw = self.lh
        items = []
        for cid in cats:
            text = self._text((self.names[cid],), "body", self.size)
            items.append((cid, text, sw + self.pad + text.rect.w))
        rows: list[list[tuple[str, TextBlock, int]]] = [[]]
        row_w = 0
        for item in items:
            need = item[2] + (self.legend_gap if rows[-1] else 0)
            if rows[-1] and row_w + need > self.content.w:
                rows.append([])
                row_w, need = 0, item[2]
            rows[-1].append(item)
            row_w += need
        total_h = len(rows) * self.lh + (len(rows) - 1) * self.pad
        y = self.content.bottom - total_h
        out: list[PlacedLegendEntry] = []
        for row in rows:
            width = sum(i[2] for i in row) + (len(row) - 1) * self.legend_gap
            x = self.content.x + max(0, (self.content.w - width) // 2)
            for cid, text, w in row:
                swatch = Rect(x, y + (self.lh - sw) // 2, sw, sw)
                placed = text.at(x + sw + self.pad, y + (self.lh - text.rect.h) // 2)
                rect = Rect(x, y, w, self.lh)
                out.append(PlacedLegendEntry(cid, self.names[cid], self.glyphs[cid], swatch, placed, rect))
                x += w + self.legend_gap
            y += self.lh + self.pad
        return tuple(out)

    # ---------------------------------------------------------------- cell assignment

    def _primary_cells(self, primary: Mapping[str, int], rows: Mapping[str, int]) -> dict[str, tuple[int, int]]:
        """Column per element from ``primary``; explicit rows from ``rows``, others take the next free row."""
        taken = {(primary[eid], r) for eid, r in rows.items()}
        cells: dict[str, tuple[int, int]] = {}
        for e in self.m.elements:
            col = primary[e.id]
            if e.id in rows:
                cells[e.id] = (col, rows[e.id])
                continue
            row = 0
            while (col, row) in taken:
                row += 1
            taken.add((col, row))
            cells[e.id] = (col, row)
        return cells

    def _linear_cells(self, ncols: int | None) -> dict[str, tuple[int, int]]:
        """Row-major positions (one row when ``ncols`` is None); ``slot=k`` or ``slot=col,row`` pins a cell."""

        def pos(k: int) -> tuple[int, int]:
            return (k, 0) if ncols is None else (k % ncols, k // ncols)

        cells: dict[str, tuple[int, int]] = {}
        for e in self.m.elements:
            if e.slot:
                cells[e.id] = (e.slot[0], e.slot[1]) if len(e.slot) > 1 else pos(e.slot[0])
        taken = set(cells.values())
        k = 0
        for e in self.m.elements:
            if e.id in cells:
                continue
            while pos(k) in taken:
                k += 1
            cells[e.id] = pos(k)
            taken.add(pos(k))
        return cells

    def _layered_cells(self) -> dict[str, tuple[int, int]]:
        layers = longest_path_layers(self.m)
        primary = {e.id: (e.slot[0] if e.slot else layers[e.id]) for e in self.m.elements}
        rows = {e.id: e.slot[1] for e in self.m.elements if e.slot and len(e.slot) > 1}
        return self._primary_cells(primary, rows)

    def _two_column_cells(self) -> dict[str, tuple[int, int]]:
        cats = list(dict.fromkeys(e.category for e in self.m.elements))
        primary: dict[str, int] = {}
        for i, e in enumerate(self.m.elements):
            if e.slot:
                primary[e.id] = e.slot[0]
            elif len(cats) == 2:
                primary[e.id] = cats.index(e.category)
            else:
                primary[e.id] = i % 2
        rows = {e.id: e.slot[1] for e in self.m.elements if e.slot and len(e.slot) > 1}
        return self._primary_cells(primary, rows)

    def _table_cells(self) -> dict[str, tuple[int, int]]:
        cats = list(dict.fromkeys(e.category for e in self.m.elements))
        primary = {e.id: (e.slot[0] if e.slot else cats.index(e.category)) for e in self.m.elements}
        rows = {e.id: e.slot[1] for e in self.m.elements if e.slot and len(e.slot) > 1}
        return self._primary_cells(primary, rows)

    def _stack_cells(self) -> dict[str, tuple[int, int]]:
        primary = {e.id: 0 for e in self.m.elements}
        rows = {e.id: e.slot[0] for e in self.m.elements if e.slot}
        return self._primary_cells(primary, rows)

    # ---------------------------------------------------------------- grid placement

    def _grid(
        self,
        body: Rect,
        cells: Mapping[str, tuple[int, int]],
        *,
        stretch: bool = False,
        budget: int | None = None,
        avoid: Sequence[Rect] = (),
    ) -> tuple[list[PlacedElement], list[PlacedConnection]]:
        if not cells:
            return [], []
        col_ids = sorted({c for c, _ in cells.values()})
        row_ids = sorted({r for _, r in cells.values()})
        ci = {c: i for i, c in enumerate(col_ids)}
        ri = {r: i for i, r in enumerate(row_ids)}
        compact = {eid: (ci[c], ri[r]) for eid, (c, r) in cells.items()}
        ncols, nrows = len(col_ids), len(row_ids)
        if budget is None:
            budget = max(self.lh, (body.w - (ncols - 1) * self.gap) // ncols)
        boxes = {eid: self._box(self.elements[eid], budget) for eid in cells}

        col_w, row_h = [0] * ncols, [0] * nrows
        for eid, (c, r) in compact.items():
            col_w[c] = max(col_w[c], boxes[eid].w)
            row_h[r] = max(row_h[r], boxes[eid].h)
        col_gaps, row_gaps = [self.gap] * (ncols - 1), [self.row_gap] * (nrows - 1)

        conns = [c for c in self.m.connections if c.src in compact and c.dst in compact]
        labels = [self._label(c.label, max(budget, body.w // 4)) for c in conns]
        for conn, label in zip(conns, labels, strict=True):
            if label is None:
                continue
            (ca, ra), (cb, rb) = compact[conn.src], compact[conn.dst]
            if ca != cb:
                g = min(ca, cb)
                col_gaps[g] = max(col_gaps[g], label.rect.w + 2 * self.pad)
            elif ra != rb:
                g = min(ra, rb)
                row_gaps[g] = max(row_gaps[g], label.rect.h + 2 * self.pad)

        total_w = sum(col_w) + sum(col_gaps)
        total_h = sum(row_h) + sum(row_gaps)
        col_x = [body.x + max(0, (body.w - total_w) // 2)]
        for i in range(ncols - 1):
            col_x.append(col_x[-1] + col_w[i] + col_gaps[i])
        row_y = [body.y + max(0, (body.h - total_h) // 2)]
        for i in range(nrows - 1):
            row_y.append(row_y[-1] + row_h[i] + row_gaps[i])

        placed: dict[str, PlacedElement] = {}
        for e in self.m.elements:
            if e.id not in compact:
                continue
            c, r = compact[e.id]
            box = boxes[e.id]
            w = col_w[c] if stretch else box.w
            rect = Rect(col_x[c] + (col_w[c] - w) // 2, row_y[r] + (row_h[r] - box.h) // 2, w, box.h)
            placed[e.id] = self._place(e, box, rect, (c, r))

        taken = [*avoid, *(p.rect for p in placed.values())]
        out: list[PlacedConnection] = []
        for conn, label in zip(conns, labels, strict=True):
            a, b = placed[conn.src].rect, placed[conn.dst].rect
            (ca, ra), (cb, rb) = compact[conn.src], compact[conn.dst]
            if ca < cb:
                p1, p2 = (a.right, a.cy), (b.x, b.cy)
            elif ca > cb:
                p1, p2 = (a.x, a.cy), (b.right, b.cy)
            elif ra < rb:
                p1, p2 = (a.cx, a.bottom), (b.cx, b.y)
            elif ra > rb:
                p1, p2 = (a.cx, a.y), (b.cx, b.bottom)
            else:  # same cell (self loop or slot collision)
                p1 = p2 = (a.right, a.cy)
            placed_label = None
            if label is not None:
                lw = label.rect.w
                if ca != cb:
                    g = min(ca, cb)
                    gx = col_x[g] + col_w[g] + col_gaps[g] // 2
                    t = (gx - p1[0]) / (p2[0] - p1[0]) if p2[0] != p1[0] else 0.5
                    gy = round(p1[1] + t * (p2[1] - p1[1]))
                    placed_label = self._put_label(label, gx, gy, body, taken, self._vertical_offsets(label))
                elif ra != rb:
                    g = min(ra, rb)
                    gy = row_y[g] + row_h[g] + row_gaps[g] // 2
                    right = p1[0] + self.pad + lw // 2
                    offsets = [(0, 0), (-(lw + 2 * self.pad), 0)]
                    placed_label = self._put_label(label, right, gy, body, taken, offsets)
                else:
                    placed_label = self._put_label(
                        label, a.right + self.pad + lw // 2, a.cy, body, taken, self._vertical_offsets(label)
                    )
                taken.append(placed_label.rect)
            out.append(PlacedConnection(conn.src, conn.arrow, conn.dst, (p1, p2), placed_label))
        return list(placed.values()), out

    # ---------------------------------------------------------------- per-kind layouts

    def _lanes(self, body: Rect) -> tuple[list[PlacedElement], list[PlacedConnection], list[Guide]]:
        cells = self._linear_cells(None)
        if not cells:
            return [], [], []
        lane_ids = sorted({c for c, _ in cells.values()})
        li = {c: i for i, c in enumerate(lane_ids)}
        lane = {eid: li[c] for eid, (c, _) in cells.items()}
        n = len(lane_ids)
        budget = max(self.lh, (body.w - (n - 1) * self.gap) // n)
        boxes = {e.id: self._box(e, budget) for e in self.m.elements}
        col_w = [0] * n
        for eid, k in lane.items():
            col_w[k] = max(col_w[k], boxes[eid].w)
        gaps = [self.gap] * (n - 1)

        msgs = [c for c in self.m.connections if c.src in lane and c.dst in lane]
        labels = [self._label(c.label, max(budget, body.w // 2)) for c in msgs]

        def centres() -> list[int]:
            lefts = [0]
            for k in range(n - 1):
                lefts.append(lefts[-1] + col_w[k] + gaps[k])
            return [lefts[k] + col_w[k] // 2 for k in range(n)]

        for conn, label in zip(msgs, labels, strict=True):
            if label is None:
                continue
            la, lb = sorted((lane[conn.src], lane[conn.dst]))
            need = label.rect.w + 2 * self.pad
            if la == lb:
                if la == n - 1:
                    continue
                lb = la + 1
                need += self.pad
            c = centres()
            deficit = need - (c[lb] - c[la])
            if deficit > 0:
                per = math.ceil(deficit / (lb - la))
                for g in range(la, lb):
                    gaps[g] += per

        c = centres()
        total_w = c[-1] + col_w[-1] - col_w[-1] // 2
        x0 = body.x + max(0, (body.w - total_w) // 2)
        cx = [x0 + v for v in c]
        header_h = max(b.h for b in boxes.values())
        placed: list[PlacedElement] = []
        for e in self.m.elements:
            k, box = lane[e.id], boxes[e.id]
            # Lane headers share one top edge (a single header row), whatever their shape's height.
            rect = Rect(cx[k] - box.w // 2, body.y, box.w, box.h)
            placed.append(self._place(e, box, rect, (k, 0)))

        y = body.y + header_h + self.row_gap
        loop_w = max(self.pad, self.gap // 2)
        out: list[PlacedConnection] = []
        for conn, label in zip(msgs, labels, strict=True):
            a, b = lane[conn.src], lane[conn.dst]
            arrow_y = y + (label.rect.h + self.pad if label is not None else 0)
            placed_label = None
            if a != b:
                points: tuple[tuple[int, int], ...] = ((cx[a], arrow_y), (cx[b], arrow_y))
                if label is not None:
                    placed_label = label.at((cx[a] + cx[b]) // 2 - label.rect.w // 2, y)
                y = arrow_y + self.row_gap
            else:
                points = (
                    (cx[a], arrow_y),
                    (cx[a] + loop_w, arrow_y),
                    (cx[a] + loop_w, arrow_y + self.pad),
                    (cx[a], arrow_y + self.pad),
                )
                if label is not None:
                    placed_label = label.at(cx[a] + self.pad, y)
                y = arrow_y + self.pad + self.row_gap
            out.append(PlacedConnection(conn.src, conn.arrow, conn.dst, points, placed_label))

        top = body.y + header_h
        bottom = max(top, body.bottom)
        guides = []
        for e in self.m.elements:
            el = next(p for p in placed if p.id == e.id)
            guides.append(Guide("lifeline", e.id, ((cx[lane[e.id]], el.rect.bottom), (cx[lane[e.id]], bottom))))
        return placed, out, guides

    def _code_panel(self, body: Rect) -> tuple[list[PlacedElement], list[PlacedConnection], list[PlacedCodeBlock]]:
        ann_budget = max(self.lh, round(body.w * ANNOTATION_SHARE))
        ann_w = max((self._box(e, ann_budget).w for e in self.m.elements), default=0)
        side = ann_w + self.gap if self.m.elements else 0
        panel_max_w = max(1, body.w - side)

        panels: list[tuple[str, TextBlock, int, int]] = []
        for cb in self.m.code_blocks:
            given = self.code.get(cb.id)
            if given is not None:
                lines = tuple(str(line).rstrip("\r\n").expandtabs(4) for line in given) or ("",)
            else:
                lines = ("",) * max(1, cb.end_line - cb.start_line + 1)
            text = self._text(lines, "mono", self.size)
            w = text.rect.w + 2 * self.pad if given is not None else panel_max_w
            panels.append((cb.id, text, w, text.rect.h + 2 * self.pad))

        block_w = max((p[2] for p in panels), default=0)
        group_w = block_w + side if panels else ann_w
        total_h = sum(p[3] for p in panels) + max(0, len(panels) - 1) * self.row_gap
        x0 = body.x + max(0, (body.w - group_w) // 2)
        y = body.y + max(0, (body.h - total_h) // 2)
        blocks: list[PlacedCodeBlock] = []
        for cid, text, w, h in panels:
            rect = Rect(x0, y, w, h)
            blocks.append(PlacedCodeBlock(cid, rect, text.at(x0 + self.pad, y + self.pad)))
            y += h + self.row_gap

        if not self.m.elements:
            return [], [], blocks
        ann_x = x0 + block_w + self.gap if panels else x0
        # Annotations sit right next to the panels; a too-wide panel pushes them out (flagged by the fit check).
        ann_body = Rect(ann_x, body.y, max(0, min(ann_w, body.right - ann_x)), body.h)
        cells = {e.id: (0, e.slot[0] if e.slot else i) for i, e in enumerate(self.m.elements)}
        elements, conns = self._grid(ann_body, cells, budget=ann_budget, avoid=[b.rect for b in blocks])
        return elements, conns, blocks

    # ---------------------------------------------------------------- run

    def run(self) -> Layout:
        title = self._title()
        legend = self._legend()
        top = title.rect.bottom + self.section_gap if title is not None else self.content.y
        bottom = (legend[0].rect.y - self.section_gap) if legend else self.content.bottom
        body = Rect(self.content.x, top, self.content.w, max(0, bottom - top))
        kind = LAYOUT_KINDS[self.m.visual_type]

        elements: list[PlacedElement] = []
        connections: list[PlacedConnection] = []
        guides: list[Guide] = []
        code_blocks: list[PlacedCodeBlock] = []
        if kind == "layered":
            elements, connections = self._grid(body, self._layered_cells())
        elif kind == "two_column":
            elements, connections = self._grid(body, self._two_column_cells())
        elif kind == "stack":
            elements, connections = self._grid(body, self._stack_cells(), stretch=True)
        elif kind == "axis":
            elements, connections = self._grid(body, self._linear_cells(None))
            if elements:
                cy = round(sum(e.rect.cy for e in elements) / len(elements))
                guides = [Guide("axis", self.m.visual_id, ((body.x, cy), (body.right, cy)))]
        elif kind == "grid":
            if self.m.visual_type == "comparison_table":
                cells = self._table_cells()
            else:
                cells = self._linear_cells(max(1, math.ceil(math.sqrt(len(self.m.elements)))))
            elements, connections = self._grid(body, cells)
        elif kind == "lanes":
            elements, connections, guides = self._lanes(body)
        else:
            elements, connections, code_blocks = self._code_panel(body)

        order = {e.id: i for i, e in enumerate(self.m.elements)}
        elements.sort(key=lambda p: order[p.id])
        return Layout(
            visual_id=self.m.visual_id,
            visual_type=self.m.visual_type,
            kind=kind,
            width=self.s.width,
            height=self.s.height,
            region=self.region,
            caption_safe_area=self.s.caption_area,
            content=self.content,
            body=body,
            font_size=self.size,
            min_font_size=self.s.min_font,
            title=title,
            elements=tuple(elements),
            connections=tuple(connections),
            legend=legend,
            code_blocks=tuple(code_blocks),
            guides=tuple(guides),
        )


def longest_path_layers(model: DiagramModel) -> dict[str, int]:
    """Layer (column) per element for layered layouts.

    Connections point from ``src`` to ``dst`` (``<-`` the other way; ``--`` and
    ``<->`` follow declaration order). Back edges found by a depth-first search
    in declaration order are ignored, so cycles still get a deterministic
    layering; each element sits one layer after its furthest predecessor.
    """
    ids = [e.id for e in model.elements]
    known = set(ids)
    adj: dict[str, list[str]] = {i: [] for i in ids}
    for c in model.connections:
        a, b = (c.dst, c.src) if c.arrow == "<-" else (c.src, c.dst)
        if a in known and b in known and a != b and b not in adj[a]:
            adj[a].append(b)

    state: dict[str, int] = {}  # 1 = on the DFS stack, 2 = finished
    finished: list[str] = []
    dag: dict[str, list[str]] = {i: [] for i in ids}
    for root in ids:
        if root in state:
            continue
        state[root] = 1
        stack = [(root, iter(adj[root]))]
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                state[node] = 2
                finished.append(node)
                stack.pop()
                continue
            seen = state.get(nxt)
            if seen == 1:  # back edge: ignore
                continue
            dag[node].append(nxt)
            if seen is None:
                state[nxt] = 1
                stack.append((nxt, iter(adj[nxt])))

    layer = dict.fromkeys(ids, 0)
    for node in reversed(finished):  # reverse post-order = topological order of the DAG
        for nxt in dag[node]:
            layer[nxt] = max(layer[nxt], layer[node] + 1)
    return layer


def layout(
    model: DiagramModel,
    palette: LessonPalette | None = None,
    *,
    settings: LayoutSettings | None = None,
    measurer: TextMeasurer | None = None,
    code: Mapping[str, Sequence[str]] | None = None,
) -> Layout:
    """Deterministic layout of ``model``, or :class:`LayoutError` naming what does not fit (Req 31.18).

    ``palette`` supplies each category's glyph and legend name (the lesson's
    assignment, Req 31.7); without it categories are numbered in declaration
    order. ``code`` maps code block ids to their script lines (code highlights).
    """
    if model.visual_type not in LAYOUT_KINDS:
        raise LayoutError(
            [SpecIssue(rule="visual_type", message=f"unknown Visual type {model.visual_type!r}")], model.visual_id
        )
    settings = settings or LayoutSettings()
    measurer = measurer or default_measurer()
    code = code or {}
    issues: list[SpecIssue] = []
    for size in settings.font_sizes():
        result = _Engine(model, palette, settings, measurer, code, size).run()
        issues = layout_issues(result, model)
        if not issues:
            return result
    raise LayoutError(issues, model.visual_id)


def fit_issues(
    model: DiagramModel,
    palette: LessonPalette | None = None,
    *,
    settings: LayoutSettings | None = None,
    measurer: TextMeasurer | None = None,
    code: Mapping[str, Sequence[str]] | None = None,
) -> list[SpecIssue]:
    """The fit check for ``spec/validate.py``: empty if the model lays out, else the issues."""
    try:
        layout(model, palette, settings=settings, measurer=measurer, code=code)
    except LayoutError as exc:
        return list(exc.issues)
    return []


# --------------------------------------------------------------------------- #
# Contrast (Req 31.13)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ContrastResult:
    item: str
    kind: Literal["text", "graphic"]
    colour: str
    adjacent: tuple[str, ...]
    worst: str  # adjacent colour with the lowest contrast
    ratio: float

    @property
    def minimum(self) -> float:
        return AA_TEXT if self.kind == "text" else AA_GRAPHICS

    @property
    def passes(self) -> bool:
        return self.ratio >= self.minimum


def worst_adjacent(colour: str, adjacent: Iterable[str]) -> tuple[str, float]:
    """The adjacent colour with the lowest contrast against ``colour`` (first on ties) and that ratio."""
    options = [(contrast_ratio(colour, a), a.lower()) for a in adjacent]
    if not options:
        raise ValueError("at least one adjacent colour is required")
    ratio, worst = min(options, key=lambda o: o[0])
    return worst, ratio


def check_text(item: str, colour: str, adjacent: Iterable[str]) -> ContrastResult:
    adj = tuple(a.lower() for a in adjacent)
    worst, ratio = worst_adjacent(colour, adj)
    return ContrastResult(item, "text", colour.lower(), adj, worst, ratio)


def check_graphic(item: str, colour: str, adjacent: Iterable[str]) -> ContrastResult:
    adj = tuple(a.lower() for a in adjacent)
    worst, ratio = worst_adjacent(colour, adj)
    return ContrastResult(item, "graphic", colour.lower(), adj, worst, ratio)


def text_colour_on(adjacent: Sequence[str], kit: BrandKit, preferred: str | None = None) -> str:
    """Text colour for text touching ``adjacent`` colours.

    Brand_Kit text colours (``preferred`` first, then ``colors.text`` and
    ``colors.text_on_dark``) are used when one reaches 4.5:1 against every
    adjacent colour; otherwise the best one is adjusted with ``ensure_contrast``
    against the worst adjacent colour.
    """
    candidates = list(dict.fromkeys(c.lower() for c in (preferred, kit.colors.text, kit.colors.text_on_dark) if c))
    best = max(candidates, key=lambda c: worst_adjacent(c, adjacent)[1])  # max keeps the first on ties
    worst, ratio = worst_adjacent(best, adjacent)
    if ratio >= AA_TEXT:
        return best
    return ensure_contrast(best, worst)[0]


@dataclass(frozen=True)
class ColourPlan:
    """Resolved colours for a :class:`Layout` and their contrast checks."""

    background: str
    line_colour: str  # connections, lifelines and the timeline axis
    code_panel: str
    text_colours: Mapping[str, str] = field(default_factory=dict)  # text item name -> colour
    results: tuple[ContrastResult, ...] = ()

    @property
    def failures(self) -> tuple[ContrastResult, ...]:
        return tuple(r for r in self.results if not r.passes)

    @property
    def passes(self) -> bool:
        return not self.failures


def plan_colours(result: Layout, palette: LessonPalette, kit: BrandKit, *, code_panel: str | None = None) -> ColourPlan:
    """Text colours and contrast checks for every text item and meaningful graphic of ``result``.

    Element fills are the category colours; labels sit on the fill. Every
    other item sits on the Visual background (layout guarantees no overlaps).
    Code text sits on the code panel (default ``colors.text``, as in slides).
    """
    bg = palette.background.lower()
    panel = (code_panel or kit.colors.text).lower()
    line = text_colour_on([bg], kit)
    text_colours: dict[str, str] = {}
    results: list[ContrastResult] = []

    def text(name: str, adjacent: Sequence[str], preferred: str | None = None) -> None:
        colour = text_colour_on(adjacent, kit, preferred)
        text_colours[name] = colour
        results.append(check_text(name, colour, adjacent))

    if result.title is not None:
        text("title", [bg])
    for el in result.elements:
        entry = palette.entry(el.category)
        results.append(check_graphic(el.id, entry.colour, [bg]))
        text(f"label:{el.id}", [entry.colour], entry.label_colour)
    for conn in result.connections:
        results.append(check_graphic(conn.name, line, [bg]))
        if conn.label is not None:
            text(f"label:{conn.name}", [bg])
    for guide in result.guides:
        results.append(check_graphic(guide.name, line, [bg]))
    for item in result.legend:
        entry = palette.entry(item.category)
        results.append(check_graphic(f"legend:{item.category}", entry.colour, [bg]))
        text(f"legend_label:{item.category}", [bg])
    for block in result.code_blocks:
        text(f"code:{block.id}", [panel])
    return ColourPlan(bg, line, panel, text_colours, tuple(results))


__all__ = [
    "DEFAULT_CAPTION_SAFE_AREA_PCT",
    "DEFAULT_MIN_FONT_PX",
    "LAYOUT_KINDS",
    "REFERENCE_HEIGHT",
    "ColourPlan",
    "ContrastResult",
    "Guide",
    "Layout",
    "LayoutError",
    "LayoutIssue",
    "LayoutSettings",
    "PlacedCodeBlock",
    "PlacedConnection",
    "PlacedElement",
    "PlacedLegendEntry",
    "Rect",
    "TextBlock",
    "TextMeasurer",
    "caption_safe_area",
    "caption_safe_height",
    "check_graphic",
    "check_text",
    "default_measurer",
    "fit_issues",
    "layout",
    "layout_issues",
    "longest_path_layers",
    "plan_colours",
    "scaled_min_font",
    "text_colour_on",
    "visual_region",
    "worst_adjacent",
]
