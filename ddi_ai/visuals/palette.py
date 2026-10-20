"""Brand palette for Diagram_Renderer visuals (task 17.6; Req 31.5-31.7, 31.14, 31.20).

Every colour comes from the Brand_Kit (``discovery/brand_kit.json``) only
(Req 31.5, bugfix 3.9). Nothing here mixes, darkens or invents colours.

* :func:`brand_accents` lists the Brand_Kit colours usable as category
  colours on the Visual background, in this order: the subject theme's
  ``accent`` and ``accent_2``, then ``colors.accent``, ``logo_colors.gold``,
  ``logo_colors.blue``, then the other themes' ``accent`` / ``accent_2`` in kit
  order. A colour is kept only if it reaches 3:1 (WCAG 1.4.11 non-text
  contrast, :data:`ddi_ai.brand.kit.AA_GRAPHICS`) against the background, and
  only if it is not a duplicate or near-duplicate (RGB distance below
  :data:`NEAR_DUPLICATE_DISTANCE`, e.g. ``#cc9f5f`` vs ``#cc9f5e``) of a colour
  already listed, so "distinct accents" really are distinguishable.
* :func:`assign` computes the per-lesson category assignment once, so a
  category has the same colour, shape and legend entry in every Visual of the
  lesson (Req 31.5, 31.7). Categories are numbered in first-appearance order
  across the lesson's Visuals; category *i* gets glyph ``Glyph.for_index(i)``
  (``SHAPES[i]`` while ``i < len(SHAPES)``) and, when nothing forces otherwise,
  colour ``accents[i % n]``. When the lesson has more categories than accents,
  the colour pick is greedy: the first colour (rotating from ``i % n``) used by
  the fewest already-coloured categories that share a Visual with it. A
  diagram whose categories are all new therefore gets ``min(k, n)`` distinct
  accents, which gives the ">= 3 distinct accents" rule of Req 31.5 whenever
  the kit has >= 3 usable accents.
* Glyphs (shape + pattern + variant) are unique per category across the whole
  lesson, so categories sharing a colour always differ by shape or pattern and
  carry their text label (Req 31.6, 31.14).
* A :class:`ColourShortageWarning` is recorded for each Visual in which two or
  more categories share a colour: always when the Visual has more categories
  than usable accents (Req 31.6), and in the rare case where the lesson-wide
  assignment cannot keep a smaller Visual's colours apart. The warning is
  informational and never fails the Visual_Gate on its own.
* A missing, unreadable or invalid Brand_Kit, an unknown subject theme, or no
  accent reaching 3:1 raises :class:`BrandKitError` naming the missing data
  before anything is rendered (Req 31.20).

Text drawn on a category fill uses the Brand_Kit text colour with the higher
contrast (:func:`ddi_ai.brand.kit.text_color_for`); the renderer applies
``ensure_contrast`` for 4.5:1 text as described in the design.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ddi_ai.brand.kit import (
    AA_GRAPHICS,
    DEFAULT_KIT_PATH,
    DEFAULT_THEME,
    BrandKit,
    SubjectTheme,
    contrast_ratio,
    load_brand_kit,
    text_color_for,
)

#: Minimum contrast of a category colour against the Visual background (WCAG 1.4.11).
MIN_ACCENT_CONTRAST = AA_GRAPHICS

#: Two kit colours closer than this (Euclidean distance in 0-255 RGB) count as one accent.
NEAR_DUPLICATE_DISTANCE = 20.0

#: Element shapes, assigned in category order (``SHAPES[i]`` for the first categories).
SHAPES: tuple[str, ...] = ("rounded_rect", "ellipse", "hexagon", "diamond", "parallelogram", "octagon")

#: Fill patterns, combined with shapes once every shape has been used.
PATTERNS: tuple[str, ...] = ("solid", "stripes", "dots", "crosshatch")

#: A legend is shown when a diagram has at least this many categories (Req 31.7).
LEGEND_MIN_CATEGORIES = 2

_HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


class BrandKitError(RuntimeError):
    """The Brand_Kit cannot be used for diagrams (Req 31.20).

    ``missing`` names the missing or unusable Brand_Kit data (a file path, a
    field path such as ``colors.accent``, or a description).
    """

    def __init__(self, missing: Sequence[str], detail: str = "") -> None:
        self.missing: tuple[str, ...] = tuple(dict.fromkeys(missing))
        self.detail = detail
        message = "Brand_Kit unusable for diagrams; missing: " + ", ".join(self.missing)
        if detail:
            message += f" ({detail})"
        super().__init__(message)


# --------------------------------------------------------------------------- #
# Colour helpers
# --------------------------------------------------------------------------- #


def _norm(hex_color: str) -> str:
    """``#RGB`` / ``#RRGGBB`` -> lowercase ``#rrggbb``."""
    if not isinstance(hex_color, str) or not _HEX.match(hex_color):
        raise ValueError(f"not a hex colour: {hex_color!r}")
    h = hex_color[1:].lower()
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return "#" + h


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = _norm(hex_color)[1:]
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _distance(a: str, b: str) -> float:
    return math.dist(_rgb(a), _rgb(b))


def kit_colours(kit: BrandKit) -> frozenset[str]:
    """Every colour the Brand_Kit defines (normalised ``#rrggbb``)."""
    colours = [
        kit.colors.primary,
        kit.colors.accent,
        kit.colors.background,
        kit.colors.text,
        kit.colors.text_on_dark,
        kit.logo_colors.gold,
        kit.logo_colors.blue,
    ]
    for theme in kit.subject_themes.values():
        colours += [theme.accent, theme.accent_2, theme.background_dark, theme.background_light]
    return frozenset(_norm(c) for c in colours)


# --------------------------------------------------------------------------- #
# Brand_Kit loading and theme / background resolution
# --------------------------------------------------------------------------- #


def load_kit(kit: BrandKit | Mapping[str, Any] | str | Path | None = None) -> BrandKit:
    """Return a usable :class:`BrandKit` or raise :class:`BrandKitError`.

    ``kit`` may be a loaded kit, the kit's JSON as a mapping, a path to a kit
    file, or None for ``discovery/brand_kit.json``.
    """
    if isinstance(kit, BrandKit):
        return kit
    if isinstance(kit, Mapping):
        source = "Brand_Kit data"
    else:
        source = str(kit) if kit is not None else str(DEFAULT_KIT_PATH)
    try:
        if isinstance(kit, Mapping):
            return BrandKit.model_validate(dict(kit))
        return load_brand_kit(kit)
    except ValidationError as exc:
        errors = exc.errors()
        fields = [".".join(str(p) for p in err.get("loc", ())) or "<root>" for err in errors]
        detail = "; ".join(f"{f}: {err.get('msg', 'invalid')}" for f, err in zip(fields, errors, strict=True))
        raise BrandKitError(fields, f"{source}: {detail}") from exc
    except FileNotFoundError as exc:
        raise BrandKitError([source], "file not found") from exc
    except (OSError, ValueError) as exc:  # unreadable, not JSON, or rejected by the model
        raise BrandKitError([source], f"unreadable: {exc}") from exc


def resolve_theme(kit: BrandKit, theme: SubjectTheme | str | None = None) -> SubjectTheme:
    """The subject theme object; ``None`` = the kit's default theme."""
    if isinstance(theme, SubjectTheme):
        return theme
    name = theme or DEFAULT_THEME
    found = kit.subject_themes.get(name)
    if found is None:
        raise BrandKitError([f"subject_themes.{name}"], "subject theme not defined in the Brand_Kit")
    return found


def visual_background(
    kit: BrandKit, theme: SubjectTheme | str | None = None, background: str | None = None
) -> str:
    """Visual background: the theme's default background, or ``background`` if given.

    An explicit ``background`` must itself be a Brand_Kit colour.
    """
    resolved = resolve_theme(kit, theme)
    if background is None:
        return _norm(resolved.background)
    bg = _norm(background)
    if bg not in kit_colours(kit):
        raise ValueError(f"background {background!r} is not a Brand_Kit colour")
    return bg


def accent_candidates(kit: BrandKit, theme: SubjectTheme | str | None = None) -> list[tuple[str, str]]:
    """``(kit field, colour)`` pairs in palette priority order, before filtering."""
    resolved = resolve_theme(kit, theme)
    out = [
        (f"subject_themes.{resolved.name or '?'}.accent", resolved.accent),
        (f"subject_themes.{resolved.name or '?'}.accent_2", resolved.accent_2),
        ("colors.accent", kit.colors.accent),
        ("logo_colors.gold", kit.logo_colors.gold),
        ("logo_colors.blue", kit.logo_colors.blue),
    ]
    for name, other in kit.subject_themes.items():
        if other is resolved or (resolved.name and name == resolved.name):
            continue
        out += [(f"subject_themes.{name}.accent", other.accent), (f"subject_themes.{name}.accent_2", other.accent_2)]
    return out


def brand_accents(
    kit: BrandKit | Mapping[str, Any] | str | Path | None,
    theme: SubjectTheme | str | None = None,
    *,
    background: str | None = None,
) -> tuple[str, ...]:
    """Ordered, de-duplicated Brand_Kit accents with >= 3:1 against the Visual background.

    Raises :class:`BrandKitError` when the kit is unusable or no accent passes.
    """
    loaded = load_kit(kit)
    resolved = resolve_theme(loaded, theme)
    bg = visual_background(loaded, resolved, background)
    candidates = accent_candidates(loaded, resolved)
    accents: list[str] = []
    for _field, colour in candidates:
        c = _norm(colour)
        if contrast_ratio(c, bg) < MIN_ACCENT_CONTRAST:
            continue
        if any(_distance(c, a) < NEAR_DUPLICATE_DISTANCE for a in accents):
            continue
        accents.append(c)
    if not accents:
        raise BrandKitError(
            [f"accent colours with >= {MIN_ACCENT_CONTRAST:g}:1 contrast against background {bg}"],
            "checked " + ", ".join(f for f, _ in candidates),
        )
    return tuple(accents)


# --------------------------------------------------------------------------- #
# Per-lesson assignment
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Glyph:
    """Non-colour encoding of a category (Req 31.6, 31.14).

    ``variant`` > 0 only once every shape/pattern pair is taken; the renderer
    then adds a numbered marker so the glyph stays unique.
    """

    shape: str
    pattern: str = "solid"
    variant: int = 0

    @classmethod
    def for_index(cls, index: int) -> Glyph:
        if index < 0:
            raise ValueError("category index must be >= 0")
        n_shapes, n_patterns = len(SHAPES), len(PATTERNS)
        return cls(
            SHAPES[index % n_shapes],
            PATTERNS[(index // n_shapes) % n_patterns],
            index // (n_shapes * n_patterns),
        )


@dataclass(frozen=True)
class LegendEntry:
    """A category's colour, shape and name, identical in every Visual of the lesson."""

    category: str  # category identifier from the Diagram_Spec
    name: str  # display name shown in the legend and as the text label
    colour: str  # Brand_Kit accent, ``#rrggbb``
    glyph: Glyph
    label_colour: str  # Brand_Kit text colour for text drawn on ``colour``
    index: int  # first-appearance position in the lesson

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "name": self.name,
            "colour": self.colour,
            "shape": self.glyph.shape,
            "pattern": self.glyph.pattern,
            "variant": self.glyph.variant,
            "label_colour": self.label_colour,
        }


@dataclass(frozen=True)
class ColourShortageWarning:
    """QA-report warning: categories in one Visual share a colour (Req 31.6). Never fails the gate alone."""

    visual_id: str
    categories: int  # number of element categories in the Visual
    accents: int  # number of usable Brand_Kit accent colours
    shared: tuple[str, ...]  # categories whose colour is reused in this Visual
    kind: str = field(default="colour_shortage", init=False)

    @property
    def message(self) -> str:
        return (
            f"Visual {self.visual_id}: {self.categories} element categories, "
            f"{self.accents} Brand_Kit accent colour(s) available; colours reused for "
            f"{', '.join(self.shared)} with distinct shapes/patterns and text labels"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "visual_id": self.visual_id,
            "categories": self.categories,
            "accents": self.accents,
            "shared": list(self.shared),
            "message": self.message,
        }


@dataclass(frozen=True)
class LessonPalette:
    """The lesson's category -> colour/glyph/legend assignment (computed once by :func:`assign`)."""

    background: str
    accents: tuple[str, ...]
    entries: tuple[LegendEntry, ...]  # lesson first-appearance order
    visuals: tuple[tuple[str, tuple[str, ...]], ...]  # (visual id, its category ids)
    warnings: tuple[ColourShortageWarning, ...]
    _by_id: dict[str, LegendEntry] = field(default_factory=dict, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_by_id", {e.category: e for e in self.entries})

    @property
    def categories(self) -> tuple[str, ...]:
        return tuple(e.category for e in self.entries)

    def entry(self, category: Any) -> LegendEntry:
        cid, _name = _category(category)
        try:
            return self._by_id[cid]
        except KeyError:
            raise KeyError(f"category {cid!r} is not part of this lesson's palette") from None

    def colour(self, category: Any) -> str:
        return self.entry(category).colour

    def glyph(self, category: Any) -> Glyph:
        return self.entry(category).glyph

    def legend(self, categories: Iterable[Any]) -> tuple[LegendEntry, ...]:
        """Legend entries for one diagram (empty below :data:`LEGEND_MIN_CATEGORIES` categories)."""
        ids = list(dict.fromkeys(_category(c)[0] for c in categories))
        if len(ids) < LEGEND_MIN_CATEGORIES:
            return ()
        return tuple(self.entry(cid) for cid in ids)

    def warning_for(self, visual_id: str) -> ColourShortageWarning | None:
        return next((w for w in self.warnings if w.visual_id == visual_id), None)


def _category(category: Any) -> tuple[str, str]:
    """``(id, display name)`` from a str, an ``(id, name)`` pair, or an object with id/label/name."""
    if isinstance(category, str):
        if not category:
            raise ValueError("category identifier must not be empty")
        return category, category
    if (
        isinstance(category, Sequence)
        and len(category) == 2
        and all(isinstance(p, str) for p in category)
        and category[0]
    ):
        return category[0], category[1] or category[0]
    cid = getattr(category, "id", None) or getattr(category, "ident", None) or getattr(category, "name", None)
    if not isinstance(cid, str) or not cid:
        raise TypeError(f"cannot read a category identifier from {category!r}")
    name = getattr(category, "label", None) or getattr(category, "name", None) or cid
    return cid, str(name)


def assign(
    visuals: Mapping[str, Iterable[Any]],
    accents: Sequence[str],
    *,
    background: str,
    kit: BrandKit,
) -> LessonPalette:
    """Assign every category of a lesson a colour, glyph and legend entry, once.

    ``visuals`` maps each Visual id (in lesson order) to its element
    categories (str ids, ``(id, name)`` pairs or objects with ``id`` and
    ``label``/``name``). The first name seen for a category is its legend name.
    ``accents`` is normally :func:`brand_accents` output.
    """
    if not accents:
        raise BrandKitError(["accent colours"], "no Brand_Kit accent colours to assign")
    palette = tuple(dict.fromkeys(_norm(a) for a in accents))
    n = len(palette)

    order: list[str] = []
    names: dict[str, str] = {}
    per_visual: list[tuple[str, tuple[str, ...]]] = []
    for visual_id, cats in visuals.items():
        ids: list[str] = []
        for c in cats:
            cid, name = _category(c)
            if cid not in names:
                names[cid] = name
                order.append(cid)
            if cid not in ids:
                ids.append(cid)
        per_visual.append((str(visual_id), tuple(ids)))

    together: dict[str, set[str]] = {cid: set() for cid in order}
    for _vid, ids in per_visual:
        for a in ids:
            together[a].update(b for b in ids if b != a)

    colour_index: dict[str, int] = {}
    for i, cid in enumerate(order):
        used = Counter(colour_index[o] for o in together[cid] if o in colour_index)
        rotation = [(i + k) % n for k in range(n)]
        colour_index[cid] = min(rotation, key=lambda j: used[j])  # ties -> rotation order

    entries = tuple(
        LegendEntry(
            category=cid,
            name=names[cid],
            colour=palette[colour_index[cid]],
            glyph=Glyph.for_index(i),
            label_colour=text_color_for(palette[colour_index[cid]], kit).color,
            index=i,
        )
        for i, cid in enumerate(order)
    )

    warnings: list[ColourShortageWarning] = []
    for visual_id, ids in per_visual:
        counts = Counter(colour_index[c] for c in ids)
        shared = tuple(c for c in ids if counts[colour_index[c]] > 1)
        if shared:
            warnings.append(ColourShortageWarning(visual_id, len(ids), n, shared))

    return LessonPalette(
        background=_norm(background),
        accents=palette,
        entries=entries,
        visuals=tuple(per_visual),
        warnings=tuple(warnings),
    )


def lesson_palette(
    kit: BrandKit | Mapping[str, Any] | str | Path | None,
    theme: SubjectTheme | str | None,
    visuals: Mapping[str, Iterable[Any]],
    *,
    background: str | None = None,
) -> LessonPalette:
    """Pre-flight + assignment: load the kit, pick accents, assign categories (raises :class:`BrandKitError`)."""
    loaded = load_kit(kit)
    resolved = resolve_theme(loaded, theme)
    bg = visual_background(loaded, resolved, background)
    accents = brand_accents(loaded, resolved, background=bg)
    return assign(visuals, accents, background=bg, kit=loaded)


__all__ = [
    "LEGEND_MIN_CATEGORIES",
    "MIN_ACCENT_CONTRAST",
    "NEAR_DUPLICATE_DISTANCE",
    "PATTERNS",
    "SHAPES",
    "BrandKitError",
    "ColourShortageWarning",
    "Glyph",
    "LegendEntry",
    "LessonPalette",
    "accent_candidates",
    "assign",
    "brand_accents",
    "kit_colours",
    "lesson_palette",
    "load_kit",
    "resolve_theme",
    "visual_background",
]
