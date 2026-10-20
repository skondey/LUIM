"""Property 22: Brand palette consistency (task 17.7).

Uses the real Brand_Kit (``discovery/brand_kit.json``) with every subject theme
and both theme backgrounds. Lessons are generated as ordered Visuals, each
listing element categories drawn from a shared pool of up to 20 ids (so glyph
shape/pattern pairs never run out). Smaller kits are simulated by passing a
non-empty prefix of the real accent list to ``assign``.

Checked guarantees:

* every colour (accents, category fills, label colours, background) is a
  Brand_Kit colour; accents reach 3:1 against the background and are not
  near-duplicates;
* a category has one colour, glyph and legend entry for the whole lesson,
  numbered in first-appearance order; glyphs are unique, so categories that
  share a colour differ by shape or pattern;
* a ColourShortageWarning is recorded for a Visual exactly when two of its
  categories share a colour, and always when it has more categories than
  accents;
* ">= 3 distinct accents" (min(k, n) in general) holds for the lesson's first
  Visual, for every Visual of a lesson whose Visuals do not share categories
  (then a warning is recorded exactly when k > n), and for every Visual when
  the whole lesson fits within the accents (category i gets accent i).

The ">= 3 distinct accents" rule cannot hold for every Visual lesson-wide when
the lesson has more categories than accents and categories recur across
Visuals in conflicting combinations; those Visuals are covered by the
warning-exactness check instead.
"""

from __future__ import annotations

import math
from collections import Counter

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.brand.kit import contrast_ratio, load_brand_kit
from ddi_ai.visuals.palette import (
    LEGEND_MIN_CATEGORIES,
    MIN_ACCENT_CONTRAST,
    NEAR_DUPLICATE_DISTANCE,
    SHAPES,
    BrandKitError,
    LessonPalette,
    accent_candidates,
    assign,
    brand_accents,
    kit_colours,
    lesson_palette,
)

KIT = load_brand_kit()
KIT_COLOURS = kit_colours(KIT)
TEXT_COLOURS = {KIT.colors.text.lower(), KIT.colors.text_on_dark.lower()}
THEMES = sorted(KIT.subject_themes)
POOL = [f"cat{i}" for i in range(20)]


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


# --- strategies ---------------------------------------------------------------------------


@st.composite
def theme_and_background(draw: st.DrawFn) -> tuple[str, str]:
    """A subject theme name and one of its two backgrounds."""
    name = draw(st.sampled_from(THEMES))
    theme = KIT.subject_themes[name]
    return name, draw(st.sampled_from([theme.background_dark, theme.background_light]))


@st.composite
def lessons(draw: st.DrawFn, pool: list[str] = POOL) -> dict[str, list[str]]:
    """Visual id -> categories (may repeat within and across Visuals; may be empty)."""
    n_visuals = draw(st.integers(min_value=1, max_value=6))
    return {
        f"v{i}": draw(st.lists(st.sampled_from(pool), min_size=0, max_size=8)) for i in range(n_visuals)
    }


@st.composite
def disjoint_lessons(draw: st.DrawFn) -> dict[str, list[str]]:
    """Lessons whose Visuals never share a category (every Visual's categories are new)."""
    sizes = draw(st.lists(st.integers(min_value=0, max_value=8), min_size=1, max_size=5))
    ids = iter(draw(st.permutations(POOL)))
    visuals: dict[str, list[str]] = {}
    for i, size in enumerate(sizes):
        taken = [next(ids, None) for _ in range(size)]
        visuals[f"v{i}"] = [c for c in taken if c is not None]
    return visuals


@st.composite
def accent_subset(draw: st.DrawFn, accents: tuple[str, ...]) -> tuple[str, ...]:
    """A non-empty prefix of the real accent list (simulates kits with 1..n accents)."""
    return accents[: draw(st.integers(min_value=1, max_value=len(accents)))]


# --- shared checks ------------------------------------------------------------------------


def _first_appearance(visuals: dict[str, list[str]]) -> list[str]:
    return list(dict.fromkeys(c for cats in visuals.values() for c in cats))


def _check_lesson(palette: LessonPalette, visuals: dict[str, list[str]], accents: tuple[str, ...]) -> None:
    """Colours, consistency, glyph uniqueness and warning exactness for any lesson."""
    n = len(accents)
    order = _first_appearance(visuals)

    # Every colour is a Brand_Kit colour (Req 31.5).
    assert palette.background in KIT_COLOURS
    assert palette.accents == accents
    for e in palette.entries:
        assert e.colour in accents
        assert e.colour in KIT_COLOURS
        assert e.label_colour in TEXT_COLOURS

    # One entry per category, in first-appearance order (Req 31.5, 31.7).
    assert list(palette.categories) == order
    assert [e.index for e in palette.entries] == list(range(len(order)))
    assert all(e.name == e.category for e in palette.entries)
    assert palette.visuals == tuple((vid, tuple(dict.fromkeys(cats))) for vid, cats in visuals.items())
    for i, e in enumerate(palette.entries[: len(SHAPES)]):
        assert e.glyph.shape == SHAPES[i]

    # Glyphs unique lesson-wide, so shared colours always differ by shape/pattern (Req 31.6, 31.14).
    assert len({(e.glyph.shape, e.glyph.pattern) for e in palette.entries}) == len(palette.entries)

    # Same colour, glyph and legend entry in every Visual (Req 31.5, 31.7).
    seen: dict[str, tuple[str, object, str]] = {}
    for vid, cats in visuals.items():
        ids = list(dict.fromkeys(cats))
        legend = palette.legend(cats)
        if len(ids) < LEGEND_MIN_CATEGORIES:
            assert legend == ()
        else:
            assert [e.category for e in legend] == ids
        for c in ids:
            e = palette.entry(c)
            assert e in legend or not legend
            view = (palette.colour(c), palette.glyph(c), e.name)
            assert seen.setdefault(c, view) == view

        # Warning exactly when colours are shared in this Visual; always when k > n (Req 31.6).
        colours = Counter(palette.colour(c) for c in ids)
        shared = tuple(c for c in ids if colours[palette.colour(c)] > 1)
        warning = palette.warning_for(vid)
        if len(ids) > n:
            assert warning is not None
        if shared:
            assert warning is not None
            assert warning.shared == shared
            assert warning.categories == len(ids)
            assert warning.accents == n
            for a in shared:
                for b in shared:
                    if a != b and palette.colour(a) == palette.colour(b):
                        ga, gb = palette.glyph(a), palette.glyph(b)
                        assert (ga.shape, ga.pattern) != (gb.shape, gb.pattern)
        else:
            assert warning is None
    assert len(palette.warnings) == len({w.visual_id for w in palette.warnings})

    # The lesson's first Visual always gets min(k, n) distinct accents (Req 31.5).
    first = list(dict.fromkeys(next(iter(visuals.values()))))
    assert len({palette.colour(c) for c in first}) == min(len(first), n)


# --- properties ---------------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 22: Brand palette consistency
@settings(max_examples=150, deadline=None)
@given(tb=theme_and_background(), visuals=lessons())
def test_lesson_palette_is_brand_only_and_consistent(tb: tuple[str, str], visuals: dict[str, list[str]]) -> None:
    """**Validates: Requirements 31.5, 31.6, 31.7, 31.14**"""
    theme, background = tb
    bg = background.lower()
    try:
        accents = brand_accents(KIT, theme, background=bg)
    except BrandKitError:
        # Only acceptable when no Brand_Kit candidate reaches 3:1 on this background.
        assert all(contrast_ratio(c, bg) < MIN_ACCENT_CONTRAST for _f, c in accent_candidates(KIT, theme))
        return

    # Accents: Brand_Kit colours, >= 3:1 on the background, not near-duplicates.
    assert accents
    for a in accents:
        assert a in KIT_COLOURS
        assert contrast_ratio(a, bg) >= MIN_ACCENT_CONTRAST
    for i, a in enumerate(accents):
        for b in accents[i + 1 :]:
            assert math.dist(_rgb(a), _rgb(b)) >= NEAR_DUPLICATE_DISTANCE

    palette = lesson_palette(KIT, theme, visuals, background=bg)
    assert palette.background == bg
    _check_lesson(palette, visuals, accents)

    # Computed once, deterministically.
    assert lesson_palette(KIT, theme, visuals, background=bg) == palette


# Feature: paid-access-security-and-assistant, Property 22: Brand palette consistency
@settings(max_examples=150, deadline=None)
@given(tb=theme_and_background(), visuals=disjoint_lessons(), data=st.data())
def test_fresh_diagrams_get_distinct_accents(
    tb: tuple[str, str], visuals: dict[str, list[str]], data: st.DataObject
) -> None:
    """**Validates: Requirements 31.5, 31.6, 31.7, 31.14**"""
    theme, background = tb
    bg = background.lower()
    accents = data.draw(accent_subset(brand_accents(KIT, theme, background=bg)))
    n = len(accents)

    palette = assign(visuals, accents, background=bg, kit=KIT)
    _check_lesson(palette, visuals, accents)

    for vid, cats in visuals.items():
        k = len(cats)
        distinct = {palette.colour(c) for c in cats}
        assert len(distinct) == min(k, n)
        if k >= 3 and n >= 3:
            assert len(distinct) >= 3
        # With no category reuse across Visuals, a warning is recorded exactly when k > n.
        assert (palette.warning_for(vid) is not None) == (k > n)


# Feature: paid-access-security-and-assistant, Property 22: Brand palette consistency
@settings(max_examples=100, deadline=None)
@given(tb=theme_and_background(), data=st.data())
def test_lesson_within_accent_budget_never_shares_colours(tb: tuple[str, str], data: st.DataObject) -> None:
    """**Validates: Requirements 31.5, 31.6, 31.7, 31.14**"""
    theme, background = tb
    bg = background.lower()
    accents = data.draw(accent_subset(brand_accents(KIT, theme, background=bg)))
    pool = POOL[: data.draw(st.integers(min_value=1, max_value=len(accents)))]
    visuals = data.draw(lessons(pool))

    palette = assign(visuals, accents, background=bg, kit=KIT)
    _check_lesson(palette, visuals, accents)

    # Category i of the lesson gets accent i: no colour is reused anywhere, so no warnings.
    assert [e.colour for e in palette.entries] == list(accents[: len(palette.entries)])
    assert palette.warnings == ()
    for cats in visuals.values():
        assert len({palette.colour(c) for c in cats}) == len(set(cats))
