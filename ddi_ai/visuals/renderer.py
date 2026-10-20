"""Diagram_Renderer: keyframe PNGs per Build_Step state + transitions (task 17.12).

Requirements 31.4, 31.8, 31.9, 31.12, 31.13, 31.16, 31.19.

:func:`render_visual` turns one valid :class:`~ddi_ai.visuals.spec.model.DiagramModel`
into one PNG keyframe per Build_Step state:

* keyframe 0 is the state before any Build_Step (title, legend and every
  element that no ``show`` step introduces); keyframe *k* (1-based) is the
  state right after Build_Step *k*. A Visual with *n* Build_Steps therefore
  has *n + 1* keyframes;
* a ``show`` step makes its target appear and every element already shown
  stays visible; a ``highlight`` step highlights its target from that step
  until the next highlight step or the end of the Visual (Req 31.9);
  ``zoom`` / ``pan`` steps record the focus element for the Compositor
  (keyframes stay unzoomed, so they are reusable).

Drawing is done with Pillow on the course :class:`SlideStyle` (brand fonts,
code panel colour) over the :func:`~ddi_ai.visuals.layout.layout` result:

* every colour comes from the lesson palette (Brand_Kit accents, background)
  and :func:`~ddi_ai.visuals.layout.plan_colours` (Brand_Kit text colours);
* each category keeps its glyph (shape, fill pattern, numbered marker), and
  the legend is drawn in every keyframe of a diagram with >= 2 categories;
* a highlight is a ring around the element in a Brand_Kit accent other than
  the element's fill, :data:`HIGHLIGHT_FACTOR` x the base outline width, on
  the Visual background (so it reaches 3:1 like every palette accent);
* tool icons come from :func:`ddi_ai.video_pipeline.icons.tool_icon` with the
  element label beside them, and each used icon's source and licence is
  recorded (Req 31.8). When no icon file exists for the tool (only a generated
  badge or nothing), the category shape is drawn in the icon slot, no
  substitute logo is drawn, and a :class:`MissingIconNote` goes to the QA
  report (Req 31.19).

There is deliberately no API for terminal or browser window chrome: that
styling belongs to ``demo_render`` and real recorded demo content only
(Req 31.12).

Rendering uses no randomness, clock or set iteration, and PNGs are written
without metadata, so the same inputs (spec, Brand_Kit, visual identity,
resolution, :data:`RENDERER_VERSION`) give byte-identical keyframes (Req 31.4).

:func:`plan_transitions` schedules the change into each keyframe at its
Build_Step time: slide-ins, cross-fades, zooms and pans normally; with
reduced motion only cuts and cross-fades of at most
:data:`REDUCED_MOTION_MAX_MS` that complete within
:data:`STEP_TOLERANCE_MS` of the step (Req 31.16). The flash limiter
(:func:`check_flash_limit`) rejects any schedule with more than
:data:`MAX_FLASHES_PER_SECOND` luminance flashes in any 1-second window.
"""

from __future__ import annotations

import bisect
import io
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageChops, ImageDraw

from ddi_ai.brand.kit import BrandKit
from ddi_ai.video_pipeline.icons import tool_icon, tool_label
from ddi_ai.video_pipeline.slides import FontSet, SlideStyle
from ddi_ai.visuals.layout import (
    ColourPlan,
    ContrastResult,
    Layout,
    LayoutSettings,
    PlacedConnection,
    PlacedElement,
    Rect,
    TextBlock,
    TextMeasurer,
    layout,
    plan_colours,
)
from ddi_ai.visuals.palette import ColourShortageWarning, LessonPalette
from ddi_ai.visuals.spec.model import BuildStep, DiagramModel, DiagramSpecError, SpecIssue

#: Bump when rendering output changes (part of the rendered-Visual cache key).
RENDERER_VERSION = 1

# Sizes in px at 1080p, scaled by frame height.
BASE_OUTLINE_PX = 3
HIGHLIGHT_FACTOR = 2  # highlight ring width = 2 x base outline (Req 31.9)
ARROW_PX = 16
PATTERN_SPACING_PX = 14

# Transitions (ms).
MOTION_MS: dict[str, tuple[str, int]] = {
    "show": ("slide_in", 400),
    "highlight": ("cross_fade", 300),
    "zoom": ("zoom", 600),
    "pan": ("pan", 600),
}
REDUCED_FADE_MS = 200
REDUCED_MOTION_MAX_MS = 300
STEP_TOLERANCE_MS = 250
MIN_FADE_MS = 80  # shorter gaps become cuts

# Flash limiter (Req 31.16; WCAG 2.3.1 general flash threshold).
MAX_FLASHES_PER_SECOND = 3
FLASH_WINDOW_MS = 1000
FLASH_LUMINANCE_DELTA = 0.1  # relative luminance change that counts as a flash
FLASH_MIN_AREA = (341 * 256) / (1024 * 768)  # 25% of a 10-degree field at 1024x768, as a frame share

TransitionKind = Literal["cut", "cross_fade", "slide_in", "zoom", "pan"]

_POLYGON_SHAPES = frozenset({"hexagon", "diamond", "parallelogram", "octagon"})


# --------------------------------------------------------------------------- #
# Build_Step states
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class StepState:
    """What a keyframe shows: visible element / code block ids (model order), highlight and focus."""

    index: int  # keyframe index
    step: BuildStep | None  # the Build_Step that led here (None for keyframe 0)
    visible: tuple[str, ...]
    highlight: str | None = None
    focus: str | None = None  # zoom / pan target for the Compositor


def step_states(model: DiagramModel) -> tuple[StepState, ...]:
    """One state before the Build_Steps plus one after each Build_Step (Req 31.9)."""
    targets = [e.id for e in model.elements] + [b.id for b in model.code_blocks]
    known = set(targets)
    issues = [
        SpecIssue(
            rule="undefined_element",
            message=f"Build_Step {s.action} targets {s.target!r}, which is not defined",
            line=s.line,
            element=s.target,
        )
        for s in model.steps
        if s.target not in known
    ]
    if issues:
        raise DiagramSpecError(issues)
    introduced = {s.target for s in model.steps if s.action == "show"}
    shown = {t for t in targets if t not in introduced}
    highlight: str | None = None
    focus: str | None = None

    def visible() -> tuple[str, ...]:
        return tuple(t for t in targets if t in shown)

    states = [StepState(0, None, visible())]
    for i, step in enumerate(model.steps, start=1):
        if step.action == "show":
            shown.add(step.target)
        elif step.action == "highlight":
            highlight = step.target
            shown.add(step.target)  # a highlighted element is always on screen
        else:
            focus = step.target
        states.append(StepState(i, step, visible(), highlight, focus))
    return tuple(states)


# --------------------------------------------------------------------------- #
# Results
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class IconRecord:
    """A tool icon drawn in a Visual, with its source and licence (Req 31.8, bugfix 2.12)."""

    element: str
    tool: str
    label: str  # tool name
    source: str
    licence: str

    def to_dict(self) -> dict[str, str]:
        return {"element": self.element, "tool": self.tool, "label": self.label, "source": self.source,
                "licence": self.licence}  # fmt: skip


@dataclass(frozen=True)
class MissingIconNote:
    """QA-report note: no icon is available for a tool; the category shape was drawn (Req 31.19)."""

    visual_id: str
    element: str
    tool: str
    kind: str = field(default="missing_icon", init=False)

    @property
    def message(self) -> str:
        return (
            f"Visual {self.visual_id}: no icon available for tool {self.tool!r} (element {self.element!r}); "
            "drew the category shape with its text label"
        )

    def to_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "visual_id": self.visual_id, "element": self.element, "tool": self.tool,
                "message": self.message}  # fmt: skip


@dataclass(frozen=True)
class Keyframe:
    """One PNG keyframe; luminance figures compare it with the previous keyframe (flash limiter)."""

    index: int
    state: StepState
    png: bytes
    luminance_delta: float = 0.0  # |mean relative luminance change| over the changed box
    changed_area: float = 0.0  # changed box as a share of the frame

    def image(self) -> Image.Image:
        with Image.open(io.BytesIO(self.png)) as img:
            return img.convert("RGB")


@dataclass(frozen=True)
class RenderedVisual:
    visual_id: str
    width: int
    height: int
    keyframes: tuple[Keyframe, ...]
    icons: tuple[IconRecord, ...]
    qa_notes: tuple[MissingIconNote, ...]
    warnings: tuple[ColourShortageWarning, ...]
    contrast_failures: tuple[ContrastResult, ...]
    layout: Layout
    renderer_version: int = RENDERER_VERSION

    @property
    def pngs(self) -> tuple[bytes, ...]:
        return tuple(k.png for k in self.keyframes)

    def save(self, directory: str | Path) -> list[Path]:
        """Write ``<visual_id>.k<index>.png`` files; returns their paths in keyframe order."""
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        paths = []
        for k in self.keyframes:
            path = folder / f"{self.visual_id}.k{k.index:03d}.png"
            path.write_bytes(k.png)
            paths.append(path)
        return paths

    def qa_data(self) -> dict[str, Any]:
        return {
            "visual_id": self.visual_id,
            "renderer_version": self.renderer_version,
            "keyframes": len(self.keyframes),
            "icons": [i.to_dict() for i in self.icons],
            "notes": [n.to_dict() for n in self.qa_notes],
            "warnings": [w.to_dict() for w in self.warnings],
            "contrast_failures": [
                {"item": r.item, "kind": r.kind, "ratio": round(r.ratio, 2)} for r in self.contrast_failures
            ],
        }


# --------------------------------------------------------------------------- #
# Colour and geometry helpers
# --------------------------------------------------------------------------- #


def _rgb(hex_colour: str) -> tuple[int, int, int]:
    h = hex_colour.lstrip("#").lower()
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def highlight_colour(palette: LessonPalette, fill: str) -> str:
    """The Brand_Kit accent used for a highlight ring: the first accent unlike ``fill``."""
    fill = fill.lower()
    return next((a for a in palette.accents if a.lower() != fill), palette.accents[0])


def _box(rect: Rect) -> tuple[int, int, int, int]:
    """Pillow's inclusive box for ``rect``."""
    return rect.x, rect.y, rect.right - 1, rect.bottom - 1


def _polygon(shape: str, box: tuple[int, int, int, int]) -> list[tuple[int, int]]:
    """Corner points of a polygon glyph, inscribing the label box laid out by ``layout.py``."""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    if shape == "hexagon":
        i = min(h // 2, w // 2)
        return [(x0 + i, y0), (x1 - i, y0), (x1, cy), (x1 - i, y1), (x0 + i, y1), (x0, cy)]
    if shape == "diamond":
        return [(cx, y0), (x1, cy), (cx, y1), (x0, cy)]
    if shape == "parallelogram":
        s = min(w // 3, round(0.3 * h))
        return [(x0 + s, y0), (x1, y0), (x1 - s, y1), (x0, y1)]
    c = min((w + h) // 12, min(w, h) // 3)  # octagon
    return [(x0 + c, y0), (x1 - c, y0), (x1, y0 + c), (x1, y1 - c), (x1 - c, y1), (x0 + c, y1), (x0, y1 - c),
            (x0, y0 + c)]  # fmt: skip


def _draw_shape(
    draw: ImageDraw.ImageDraw,
    shape: str,
    box: tuple[int, int, int, int],
    *,
    fill: Any = None,
    outline: Any = None,
    width: int = 1,
) -> None:
    x0, y0, x1, y1 = box
    if x1 <= x0 or y1 <= y0:
        return
    if shape == "ellipse":
        draw.ellipse(box, fill=fill, outline=outline, width=width)
    elif shape in _POLYGON_SHAPES:
        draw.polygon(_polygon(shape, box), fill=fill, outline=outline, width=width)
    else:  # rounded_rect and any unknown shape
        radius = max(1, min(x1 - x0, y1 - y0) // 5)
        draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def _pattern_mask(pattern: str, w: int, h: int, spacing: int, width: int) -> Image.Image:
    mask = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(mask)
    if pattern in ("stripes", "crosshatch"):
        for k in range(-h, w + h, spacing):
            draw.line([(k, h), (k + h, 0)], fill=255, width=width)
    if pattern == "crosshatch":
        for k in range(-h, w + h, spacing):
            draw.line([(k, 0), (k + h, h)], fill=255, width=width)
    if pattern == "dots":
        r = max(1, width)
        for y in range(spacing // 2, h, spacing):
            for x in range(spacing // 2, w, spacing):
                draw.ellipse([x - r, y - r, x + r, y + r], fill=255)
    return mask


# --------------------------------------------------------------------------- #
# Luminance (flash limiter input)
# --------------------------------------------------------------------------- #


def _linear(c: int) -> float:
    v = c / 255
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


_LINEAR = tuple(_linear(c) for c in range(256))


def mean_luminance(image: Image.Image) -> float:
    """Mean WCAG relative luminance of ``image`` (0..1), from its histogram."""
    hist = image.convert("RGB").histogram()
    n = max(1, image.width * image.height)
    r = sum(hist[i] * _LINEAR[i] for i in range(256))
    g = sum(hist[256 + i] * _LINEAR[i] for i in range(256))
    b = sum(hist[512 + i] * _LINEAR[i] for i in range(256))
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / n


def luminance_change(a: Image.Image, b: Image.Image) -> tuple[float, float]:
    """``(|mean luminance change| over the changed box, changed box share of the frame)``."""
    box = ImageChops.difference(a.convert("RGB"), b.convert("RGB")).getbbox()
    if box is None:
        return 0.0, 0.0
    delta = abs(mean_luminance(a.crop(box)) - mean_luminance(b.crop(box)))
    area = (box[2] - box[0]) * (box[3] - box[1]) / max(1, a.width * a.height)
    return delta, area


# --------------------------------------------------------------------------- #
# Painter
# --------------------------------------------------------------------------- #


class _Painter:
    def __init__(
        self,
        lay: Layout,
        plan: ColourPlan,
        palette: LessonPalette,
        settings: LayoutSettings,
        fonts: FontSet,
        measurer: TextMeasurer,
        icons: Mapping[str, Image.Image],
    ) -> None:
        self.lay = lay
        self.plan = plan
        self.palette = palette
        self.fonts = fonts
        self.t = measurer
        self.icons = icons
        self.base = settings.px(BASE_OUTLINE_PX)
        self.ring = HIGHLIGHT_FACTOR * self.base
        self.arrow = settings.px(ARROW_PX)
        self.spacing = settings.px(PATTERN_SPACING_PX)
        self.pad = settings.px(16)
        self.bg = _rgb(plan.background)
        self.line = _rgb(plan.line_colour)

    # ------------------------------------------------------------ primitives

    def _text_colour(self, key: str) -> tuple[int, int, int]:
        return _rgb(self.plan.text_colours.get(key, self.plan.line_colour))

    def _text(self, draw: ImageDraw.ImageDraw, block: TextBlock, colour: tuple[int, int, int], centre: bool) -> None:
        font = self.fonts.get(block.font, block.size)
        for i, line in enumerate(block.lines):
            r = block.line_rect(i)
            x = r.x + ((block.rect.w - self.t.width(line, block.font, block.size)) // 2 if centre else 0)
            draw.text((x, r.y), line, font=font, fill=colour)

    def _pattern(self, img: Image.Image, rect: Rect, shape: str, pattern: str, colour: str, holes: Sequence[Rect]) -> None:
        if pattern == "solid" or rect.w <= 2 * self.base or rect.h <= 2 * self.base:
            return
        area = Image.new("L", (rect.w, rect.h), 0)
        draw = ImageDraw.Draw(area)
        inner = self.base
        _draw_shape(draw, shape, (inner, inner, rect.w - 1 - inner, rect.h - 1 - inner), fill=255)
        for hole in holes:
            h = hole.inset(-self.pad // 2)
            draw.rectangle([h.x - rect.x, h.y - rect.y, h.right - rect.x - 1, h.bottom - rect.y - 1], fill=0)
        width = max(1, self.base // 2)
        mask = ImageChops.multiply(area, _pattern_mask(pattern, rect.w, rect.h, self.spacing, width))
        img.paste(_rgb(colour), (rect.x, rect.y, rect.right, rect.bottom), mask)

    def _arrowhead(self, draw: ImageDraw.ImageDraw, points: Sequence[tuple[int, int]]) -> None:
        tip = points[-1]
        frm = next((p for p in reversed(points[:-1]) if p != tip), None)
        if frm is None:
            return
        dx, dy = tip[0] - frm[0], tip[1] - frm[1]
        length = math.hypot(dx, dy)
        ux, uy = dx / length, dy / length
        bx, by = tip[0] - ux * self.arrow, tip[1] - uy * self.arrow
        px, py = -uy * self.arrow / 2, ux * self.arrow / 2
        draw.polygon([tip, (round(bx + px), round(by + py)), (round(bx - px), round(by - py))], fill=self.line)

    # ------------------------------------------------------------ parts

    def _connection(self, draw: ImageDraw.ImageDraw, conn: PlacedConnection) -> None:
        points = list(conn.points)
        if len(points) >= 2:
            draw.line(points, fill=self.line, width=self.base, joint="curve")
            if conn.arrow in ("->", "<->"):
                self._arrowhead(draw, points)
            if conn.arrow in ("<-", "<->"):
                self._arrowhead(draw, points[::-1])
        if conn.label is not None:
            self._text(draw, conn.label, self._text_colour(f"label:{conn.name}"), centre=True)

    def _element(self, img: Image.Image, draw: ImageDraw.ImageDraw, el: PlacedElement) -> None:
        entry = self.palette.entry(el.category)
        shape = el.glyph.shape
        _draw_shape(draw, shape, _box(el.rect), fill=_rgb(entry.colour), outline=self.line, width=self.base)
        holes = [r for r in (el.label.rect, el.icon, el.marker) if r is not None]
        self._pattern(img, el.rect, shape, el.glyph.pattern, entry.label_colour, holes)
        on_fill = _rgb(entry.label_colour)
        if el.icon is not None:
            icon = self.icons.get(el.id)
            if icon is not None:
                img.paste(icon, (el.icon.x, el.icon.y), icon)
            else:  # missing icon: the category's generic shape, never a substitute logo (Req 31.19)
                _draw_shape(draw, shape, _box(el.icon), outline=on_fill, width=self.base)
        if el.marker is not None:
            draw.ellipse(_box(el.marker), outline=on_fill, width=max(1, self.base // 2))
            font = self.fonts.get("body", self.lay.font_size)
            draw.text((el.marker.cx, el.marker.cy), str(el.glyph.variant), font=font, fill=on_fill, anchor="mm")
        self._text(draw, el.label, self._text_colour(f"label:{el.id}"), centre=True)

    def _highlight(self, draw: ImageDraw.ImageDraw, target: str) -> None:
        rect: Rect | None = None
        shape, fill = "rounded_rect", self.plan.code_panel
        for el in self.lay.elements:
            if el.id == target:
                rect, shape, fill = el.rect, el.glyph.shape, self.palette.colour(el.category)
                break
        else:
            for block in self.lay.code_blocks:
                if block.id == target:
                    rect = block.rect
                    break
        if rect is None:
            return
        ring = rect.inset(-(self.base + self.ring))  # ring on the background, a base width away from the shape
        colour = _rgb(highlight_colour(self.palette, fill))
        _draw_shape(draw, shape, _box(ring), outline=colour, width=self.ring)

    def _legend(self, img: Image.Image, draw: ImageDraw.ImageDraw) -> None:
        for item in self.lay.legend:
            entry = self.palette.entry(item.category)
            width = max(1, self.base // 2)
            _draw_shape(draw, item.glyph.shape, _box(item.swatch), fill=_rgb(entry.colour), outline=self.line, width=width)
            self._pattern(img, item.swatch, item.glyph.shape, item.glyph.pattern, entry.label_colour, ())
            self._text(draw, item.text, self._text_colour(f"legend_label:{item.category}"), centre=False)

    # ------------------------------------------------------------ frame

    def frame(self, state: StepState) -> Image.Image:
        lay = self.lay
        img = Image.new("RGB", (lay.width, lay.height), self.bg)
        draw = ImageDraw.Draw(img)
        visible = frozenset(state.visible)
        if lay.title is not None:
            self._text(draw, lay.title, self._text_colour("title"), centre=True)
        for guide in lay.guides:
            if guide.kind == "lifeline" and guide.owner not in visible:
                continue
            if len(guide.points) >= 2:
                draw.line(list(guide.points), fill=self.line, width=self.base)
        for block in lay.code_blocks:
            if block.id in visible:
                draw.rectangle(_box(block.rect), fill=_rgb(self.plan.code_panel))
                self._text(draw, block.text, self._text_colour(f"code:{block.id}"), centre=False)
        for conn in lay.connections:
            if conn.src in visible and conn.dst in visible:
                self._connection(draw, conn)
        for el in lay.elements:
            if el.id in visible:
                self._element(img, draw, el)
        if state.highlight is not None and state.highlight in visible:
            self._highlight(draw, state.highlight)
        self._legend(img, draw)  # whole time the diagram is on screen (Req 31.7)
        return img


def _png(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="PNG", optimize=False, compress_level=6)  # no metadata, no timestamps
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #


def render_visual(
    model: DiagramModel,
    palette: LessonPalette,
    kit: BrandKit,
    *,
    style: SlideStyle | None = None,
    settings: LayoutSettings | None = None,
    measurer: TextMeasurer | None = None,
    code: Mapping[str, Sequence[str]] | None = None,
    icons_dir: str | Path | None = None,
) -> RenderedVisual:
    """Render ``model`` as one PNG keyframe per Build_Step state (see module docstring).

    ``palette`` is the lesson's assignment (``palette.lesson_palette``, which
    raises ``BrandKitError`` for an unusable Brand_Kit before anything is
    rendered). Raises ``LayoutError`` / ``DiagramSpecError`` for a spec that
    does not fit or targets undefined items; no frames are produced then.
    """
    style = style or SlideStyle.from_kit(kit)
    settings = settings or LayoutSettings()
    measurer = measurer or TextMeasurer(style.fonts)
    fonts = measurer.fonts or style.fonts
    states = step_states(model)
    lay = layout(model, palette, settings=settings, measurer=measurer, code=code)
    plan = plan_colours(lay, palette, kit, code_panel=style.code_panel)

    by_id = {e.id: e for e in model.elements}
    icons: dict[str, Image.Image] = {}
    records: list[IconRecord] = []
    notes: list[MissingIconNote] = []
    for el in lay.elements:
        tool = by_id[el.id].icon
        if tool is None or el.icon is None:
            continue
        entry = palette.entry(el.category)
        found = tool_icon(tool, el.icon.w, fill=entry.colour, text_color=entry.label_colour, icons_dir=icons_dir)
        if found is None or found.source == "generated":
            notes.append(MissingIconNote(model.visual_id, el.id, tool))
            continue
        icons[el.id] = found.image
        records.append(IconRecord(el.id, tool, tool_label(tool), found.source, found.licence))

    painter = _Painter(lay, plan, palette, settings, fonts, measurer, icons)
    keyframes: list[Keyframe] = []
    previous: Image.Image | None = None
    for state in states:
        image = painter.frame(state)
        delta, area = luminance_change(previous, image) if previous is not None else (0.0, 0.0)
        keyframes.append(Keyframe(state.index, state, _png(image), delta, area))
        previous = image

    warning = palette.warning_for(model.visual_id)
    return RenderedVisual(
        visual_id=model.visual_id,
        width=lay.width,
        height=lay.height,
        keyframes=tuple(keyframes),
        icons=tuple(records),
        qa_notes=tuple(notes),
        warnings=(warning,) if warning is not None else (),
        contrast_failures=plan.failures,
        layout=lay,
    )


# --------------------------------------------------------------------------- #
# Transitions and flash limiter
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Transition:
    """Change into keyframe ``keyframe`` at its Build_Step time (ms from the Visual's start)."""

    keyframe: int
    action: str
    kind: TransitionKind
    start_ms: int
    duration_ms: int
    flash: bool = False

    @property
    def end_ms(self) -> int:
        return self.start_ms + self.duration_ms


class FlashLimitError(ValueError):
    """A transition schedule flashes more than the limit in some 1-second window (Req 31.16)."""

    def __init__(self, window_start_ms: int, count: int, limit: int) -> None:
        self.window_start_ms = window_start_ms
        self.count = count
        self.limit = limit
        super().__init__(
            f"{count} flashes in the 1 s window starting at {window_start_ms} ms (limit {limit} per second)"
        )


def peak_flashes(transitions: Sequence[Transition]) -> tuple[int, int]:
    """``(most flashes in any 1-second window, that window's start in ms)``; ``(0, 0)`` without flashes."""
    times = sorted(t.start_ms for t in transitions if t.flash)
    best, start = 0, 0
    for i, t in enumerate(times):
        count = bisect.bisect_left(times, t + FLASH_WINDOW_MS) - i
        if count > best:
            best, start = count, t
    return best, start


def check_flash_limit(transitions: Sequence[Transition], limit: int = MAX_FLASHES_PER_SECOND) -> None:
    """Raise :class:`FlashLimitError` if any 1-second window holds more than ``limit`` flashes."""
    count, start = peak_flashes(transitions)
    if count > limit:
        raise FlashLimitError(start, count, limit)


def is_flash(keyframe: Keyframe) -> bool:
    """A change into ``keyframe`` is a flash when a large enough area changes luminance by >= 10%."""
    return keyframe.luminance_delta >= FLASH_LUMINANCE_DELTA and keyframe.changed_area >= FLASH_MIN_AREA


def plan_transitions(
    rendered: RenderedVisual,
    step_times_s: Sequence[float],
    *,
    reduced_motion: bool = False,
    flash_limit: int = MAX_FLASHES_PER_SECOND,
) -> tuple[Transition, ...]:
    """Transitions into keyframes 1..n at the Build_Step times (seconds from the Visual's start).

    Each transition starts at its step time and is shortened so it ends by the
    next step; one shorter than :data:`MIN_FADE_MS` becomes a cut. With
    ``reduced_motion`` every transition is a cut or a cross-fade of
    :data:`REDUCED_FADE_MS`, so each step is fully shown within
    :data:`STEP_TOLERANCE_MS`. Raises :class:`FlashLimitError` (flash limiter).
    """
    frames = rendered.keyframes[1:]
    if len(step_times_s) != len(frames):
        raise ValueError(f"expected {len(frames)} Build_Step times, got {len(step_times_s)}")
    times = [round(float(t) * 1000) for t in step_times_s]
    if any(t < 0 for t in times) or any(b < a for a, b in zip(times, times[1:], strict=False)):
        raise ValueError("Build_Step times must be non-negative and non-decreasing")
    out: list[Transition] = []
    for i, (kf, start) in enumerate(zip(frames, times, strict=True)):
        action = kf.state.step.action if kf.state.step is not None else "show"
        kind, duration = ("cross_fade", REDUCED_FADE_MS) if reduced_motion else MOTION_MS.get(action, ("cross_fade", 300))
        if i + 1 < len(times):
            duration = min(duration, times[i + 1] - start)
        if duration < MIN_FADE_MS:
            kind, duration = "cut", 0
        out.append(Transition(kf.index, action, kind, start, duration, is_flash(kf)))  # type: ignore[arg-type]
    check_flash_limit(out, flash_limit)
    return tuple(out)


__all__ = [
    "BASE_OUTLINE_PX",
    "FLASH_LUMINANCE_DELTA",
    "FLASH_MIN_AREA",
    "HIGHLIGHT_FACTOR",
    "MAX_FLASHES_PER_SECOND",
    "REDUCED_FADE_MS",
    "REDUCED_MOTION_MAX_MS",
    "RENDERER_VERSION",
    "STEP_TOLERANCE_MS",
    "FlashLimitError",
    "IconRecord",
    "Keyframe",
    "MissingIconNote",
    "RenderedVisual",
    "StepState",
    "Transition",
    "check_flash_limit",
    "highlight_colour",
    "is_flash",
    "luminance_change",
    "mean_luminance",
    "peak_flashes",
    "plan_transitions",
    "render_visual",
    "step_states",
]
