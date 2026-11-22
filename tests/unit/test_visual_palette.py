"""Example tests for the Diagram_Renderer brand palette (task 17.6; Req 31.5-31.7, 31.14, 31.20).

Uses the real ``discovery/brand_kit.json``; failure cases use copies of it
written to ``tmp_path`` or edited in memory.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from luim.brand.kit import DEFAULT_KIT_PATH, contrast_ratio, load_brand_kit
from luim.visuals.palette import (
    MIN_ACCENT_CONTRAST,
    SHAPES,
    BrandKitError,
    Glyph,
    assign,
    brand_accents,
    kit_colours,
    lesson_palette,
    load_kit,
    visual_background,
)


@pytest.fixture(scope="module")
def kit():
    return load_brand_kit()


@pytest.fixture
def kit_data():
    return json.loads(DEFAULT_KIT_PATH.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# brand_accents
# --------------------------------------------------------------------------- #


def test_default_theme_accents_order_contrast_and_dedup(kit):
    accents = brand_accents(kit, "default")
    bg = visual_background(kit, "default")
    assert bg == "#070a10"  # Default_Branding background (Req 3.3)
    # Theme accent and accent_2 first; colors.accent duplicates the theme accent and is dropped.
    # Then the logo gold and logo blue, which both reach 3:1 on the dark background.
    assert accents[:4] == ("#edcf8b", "#b88b44", "#fce17f", "#5787a9")
    assert len(set(accents)) == len(accents)
    assert all(contrast_ratio(a, bg) >= MIN_ACCENT_CONTRAST for a in accents)
    assert set(accents) <= kit_colours(kit)


def test_light_theme_drops_low_contrast_accents(kit):
    # Business uses the light background: the gold accent (#e8c547) fails 3:1; accent_2 and logo blue pass.
    accents = brand_accents(kit, "business")
    assert visual_background(kit, "business") == "#f4f7fc"
    assert accents[:2] == ("#0369a1", "#5787a9")
    assert "#e8c547" not in accents


def test_background_override_must_be_a_kit_colour(kit):
    light = brand_accents(kit, "default", background="#f4f7fc")
    assert all(contrast_ratio(a, "#f4f7fc") >= MIN_ACCENT_CONTRAST for a in light)
    with pytest.raises(ValueError, match="not a Brand_Kit colour"):
        brand_accents(kit, "default", background="#123456")


# --------------------------------------------------------------------------- #
# assign
# --------------------------------------------------------------------------- #


def test_same_category_same_colour_shape_and_legend_across_visuals(kit):
    accents = brand_accents(kit, "technology")
    visuals = {
        "v1": ["client", "server"],
        "v2": ["server", "db", "cache"],
        "v3": ["client", "db"],
        "v4": ["cache"],
    }
    pal = assign(visuals, accents, background=visual_background(kit, "technology"), kit=kit)

    assert pal.categories == ("client", "server", "db", "cache")  # first-appearance order
    assert [e.colour for e in pal.entries] == list(accents[:4])  # accents[i] while categories <= accents
    assert [e.glyph.shape for e in pal.entries] == list(SHAPES[:4])
    assert pal.legend(visuals["v1"])[0] == pal.legend(visuals["v3"])[0] == pal.entry("client")
    assert pal.legend(visuals["v2"])[0] == pal.entry("server")
    assert pal.legend(visuals["v4"]) == ()  # one category: no legend
    assert pal.warnings == ()
    assert all(e.label_colour in (kit.colors.text, kit.colors.text_on_dark) for e in pal.entries)


def test_assignment_is_deterministic(kit):
    accents = brand_accents(kit)
    visuals = {"a": ["x", "y", "z"], "b": ["z", "w"]}
    bg = visual_background(kit)
    assert assign(visuals, accents, background=bg, kit=kit) == assign(visuals, accents, background=bg, kit=kit)


def test_three_categories_get_three_distinct_accents_even_past_the_accent_count(kit):
    accents = brand_accents(kit)[:3]
    pal = assign({"v1": ["a", "b", "c"], "v2": ["d", "e", "f"]}, accents, background="#081a45", kit=kit)
    for _vid, ids in pal.visuals:
        assert len({pal.colour(c) for c in ids}) == 3
    assert pal.warnings == ()


def test_colour_shortage_reuses_colours_with_distinct_shapes_and_warns(kit):
    accents = brand_accents(kit)[:2]
    pal = assign({"v1": ["a", "b", "c"], "v2": ["a", "b"]}, accents, background="#081a45", kit=kit)

    assert {pal.colour(c) for c in "abc"} <= set(accents)
    assert pal.colour("c") == pal.colour("a")
    assert len({pal.glyph(c) for c in "abc"}) == 3
    warning = pal.warning_for("v1")
    assert warning is not None
    assert (warning.visual_id, warning.categories, warning.accents) == ("v1", 3, 2)
    assert warning.shared == ("a", "c")
    assert "v1" in warning.message and "3 element categories" in warning.message
    assert pal.warning_for("v2") is None


def test_category_objects_pairs_and_names(kit):
    accents = brand_accents(kit)
    service = SimpleNamespace(id="svc", label="Service")
    pal = assign({"v1": [service, ("db", "Database")], "v2": ["svc"]}, accents, background="#081a45", kit=kit)
    assert [(e.category, e.name) for e in pal.entries] == [("svc", "Service"), ("db", "Database")]
    assert pal.entry("svc") == pal.entry(service)
    with pytest.raises(KeyError):
        pal.entry("unknown")


def test_glyphs_are_unique_beyond_the_shape_list():
    glyphs = [Glyph.for_index(i) for i in range(100)]
    assert len(set(glyphs)) == 100
    assert [g.shape for g in glyphs[: len(SHAPES)]] == list(SHAPES)


def test_lesson_palette_uses_only_kit_colours(kit):
    pal = lesson_palette(kit, "technology", {"v1": ["a", "b", "c"]})
    assert pal.background == "#0b1630"
    assert {e.colour for e in pal.entries} | {e.label_colour for e in pal.entries} <= kit_colours(kit)
    assert all(contrast_ratio(e.colour, pal.background) >= MIN_ACCENT_CONTRAST for e in pal.entries)


# --------------------------------------------------------------------------- #
# BrandKitError (Req 31.20)
# --------------------------------------------------------------------------- #


def test_missing_kit_file_raises(tmp_path):
    missing = tmp_path / "brand_kit.json"
    with pytest.raises(BrandKitError) as info:
        lesson_palette(missing, None, {"v1": ["a"]})
    assert str(missing) in info.value.missing


def test_unreadable_kit_file_raises(tmp_path):
    bad = tmp_path / "brand_kit.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(BrandKitError, match="unreadable"):
        load_kit(bad)


def test_kit_missing_accent_field_is_named(kit_data):
    del kit_data["colors"]["accent"]
    with pytest.raises(BrandKitError) as info:
        brand_accents(kit_data)
    assert "colors.accent" in info.value.missing


def test_unknown_theme_is_named(kit):
    with pytest.raises(BrandKitError) as info:
        brand_accents(kit, "no-such-theme")
    assert info.value.missing == ("subject_themes.no-such-theme",)


def test_no_accent_reaching_contrast_raises(kit_data):
    data = copy.deepcopy(kit_data)
    navy = data["subject_themes"]["default"]["background_dark"]
    data["colors"]["accent"] = navy
    data["logo_colors"]["gold"] = navy
    data["logo_colors"]["blue"] = navy
    for theme in data["subject_themes"].values():
        theme["accent"] = navy
        theme["accent_2"] = navy
    with pytest.raises(BrandKitError, match="accent colours"):
        brand_accents(data, "default")


def test_assign_with_no_accents_raises(kit):
    with pytest.raises(BrandKitError):
        assign({"v1": ["a"]}, (), background="#081a45", kit=kit)
