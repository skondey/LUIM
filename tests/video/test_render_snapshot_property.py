"""Task 9.5: render snapshot properties (design Part G; Requirements 1.9, 27.1-27.13, 32.4).

- Property 45 (Render snapshot capture): the captured snapshot holds the Org-resolved Req 27.1
  fields, its Logo and Brand_Mark copies have the bytes of the resolved images, and the snapshot
  is the same whatever a User_Branding_Override holds.
- Property 46 (Run Brand_Kit from snapshot): the Brand_Kit a run renders with takes its name,
  tagline, colours, fonts and logo variants from the snapshot, keeps or maps the subject themes by
  ``use_subject_themes``, follows the text-colour and plate rules, and does not change when
  Org_Branding changes after the run started.

Both properties run the real capture (``ddi_ai.branding.render.capture_with_store``) against an
in-memory branding store and a temporary file storage. Default_Branding files and the base Brand_Kit
are built from synthetic Logos under temporary directories.

**Validates: Requirements 27.1, 27.3** (Property 45)
**Validates: Requirements 1.9, 27.2, 27.4, 27.5, 27.7, 27.8, 27.13, 32.4** (Property 46)
"""

from __future__ import annotations

import copy
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.brand.kit import DEFAULT_THEME, LOGO_VARIANTS, BrandKit, SubjectTheme, contrast_ratio
from ddi_ai.brand.kit import pick_full_logo, text_color_for
from ddi_ai.branding import fields as f
from ddi_ai.branding.defaults import DefaultBranding, load_default_branding
from ddi_ai.branding.render import (
    IMAGE_FIELDS,
    SOURCE_ORG,
    VALUE_FIELDS,
    default_render_snapshot,
    kit_for_run,
    kit_from_snapshot,
)
from ddi_ai.branding.resolve import render_fields
from ddi_ai.branding.store import InMemoryBrandingStore
from ddi_ai.models.run import GenerationRun
from ddi_ai.storage.files import LocalFileStorage
from tests.branding.strategies import stored_colours, stored_overrides, valid_defaults, valid_orgs
from tests.fixtures.branding.default_tree import document_for_tests, write_default_branding_tree
from tests.fixtures.branding.logos import binary_alpha_logo, brand_mark, png_bytes, starfield_logo, transparent_logo
from tests.fixtures.branding.render_runs import (
    OWNER_ID,
    base_kit,
    capture,
    stored_image_bytes,
    stored_org,
    write_org,
    write_override,
)

RUN_ID = "11111111-1111-4111-8111-111111111111"
PNG_DEFAULT_LOGO = "design/luim/assets/logo.png"  # the Default_Branding logo when it is a PNG


# --------------------------------------------------------------------------- #
# Generators
# --------------------------------------------------------------------------- #


@st.composite
def logo_bytes(draw: st.DrawFn) -> bytes:
    """PNG bytes of a synthetic Logo: opaque starfield, partial alpha or binary alpha, 8-72 px a side."""
    kind = draw(st.sampled_from(("starfield", "transparent", "binary_alpha")))
    width = draw(st.integers(min_value=8, max_value=72))
    height = draw(st.integers(min_value=8, max_value=72))
    if kind == "starfield":
        return png_bytes(starfield_logo(width, height, seed=draw(st.integers(min_value=0, max_value=10_000))))
    if kind == "transparent":
        return png_bytes(transparent_logo(width, height))
    return png_bytes(binary_alpha_logo(width, height))


@st.composite
def mark_bytes(draw: st.DrawFn) -> bytes:
    """PNG bytes of a synthetic Brand_Mark, 8-48 px a side."""
    return png_bytes(brand_mark(draw(st.integers(min_value=8, max_value=48))))


def _default_document(values: Mapping[str, Any]) -> dict[str, Any]:
    """The Default_Branding file for a generated set of values (schema version 1)."""
    return {
        "schema_version": 1,
        "fields": {name: copy.deepcopy(values[name]) for name in f.VALUE_FIELDS},
        "locked_fields": list(values["locked_fields"]),
    }


@st.composite
def subject_theme_map(draw: st.DrawFn, base_themes: Mapping[str, SubjectTheme]) -> dict[str, SubjectTheme]:
    """The base subject themes, each either kept or given new palette colours."""
    out: dict[str, SubjectTheme] = {}
    for key, theme in base_themes.items():
        if draw(st.booleans()):
            out[key] = theme.model_copy(
                update={
                    "accent": draw(stored_colours),
                    "accent_2": draw(stored_colours),
                    "background_dark": draw(stored_colours),
                    "background_light": draw(stored_colours),
                    "default_background": draw(st.sampled_from(("dark", "light"))),
                }
            )
        else:
            out[key] = theme
    return out


def _palette(theme: SubjectTheme) -> tuple[str, str, str, str, str]:
    return (theme.accent, theme.accent_2, theme.background_dark, theme.background_light, theme.default_background)


def _run_palette(snapshot: Mapping[str, Any]) -> tuple[str, str, str, str, str]:
    return (snapshot["accent"], snapshot["accent_2"], snapshot["background"], snapshot["text"], "dark")


@pytest.fixture(scope="module")
def kit_source(tmp_path_factory: pytest.TempPathFactory) -> tuple[DefaultBranding, BrandKit]:
    """A Default_Branding tree with synthetic images, and the base Brand_Kit built from it."""
    root = tmp_path_factory.mktemp("render_property")
    tree = write_default_branding_tree(root / "default", document=document_for_tests())
    default = load_default_branding(tree.default_file, tree.asset_root)
    return default, base_kit(default, root / "kit")


# --------------------------------------------------------------------------- #
# Property 45: Render snapshot capture
# --------------------------------------------------------------------------- #


# Feature: luim-rebrand-and-custom-branding, Property 45: Render snapshot capture
@settings(max_examples=100, deadline=None)
@given(data=st.data())
def test_property_45_render_snapshot_capture(data: st.DataObject) -> None:
    """**Validates: Requirements 27.1, 27.3**"""
    default_values = data.draw(valid_defaults())
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        # The Default_Branding logo is either the committed animated GIF path (Req 27.1: its copy
        # keeps the GIF bytes) or a PNG at its own path, because a PNG cannot sit at a .gif path.
        document = _default_document(default_values)
        animated = data.draw(st.booleans())
        if animated:
            default_logo = None  # write_default_branding_tree writes the animated GIF
        else:
            document["fields"]["logo"] = {"file": PNG_DEFAULT_LOGO}
            default_logo = data.draw(logo_bytes())
        tree = write_default_branding_tree(
            root / "default",
            document=document,
            logo=default_logo,
            mark=data.draw(mark_bytes()),
        )
        default = load_default_branding(tree.default_file, tree.asset_root)

        org = data.draw(st.one_of(st.none(), valid_orgs(default_values)))
        org_text: dict[str, Any] = {}
        org_images: dict[str, bytes] = {}
        locks: tuple[str, ...] = ()
        if org is not None:
            org_text = {name: value for name, value in org.values.items() if name not in f.ASSET_FIELDS}
            org_images = {
                name: data.draw(logo_bytes() if name == "logo" else mark_bytes())
                for name in f.ASSET_FIELDS
                if name in org.values
            }
            locks = tuple(org.locked_fields)

        store_a = InMemoryBrandingStore()
        storage_a = LocalFileStorage(root / "a")
        if org is not None:
            write_org(store_a, storage_a, org_text, images=org_images, locks=locks)
        snap_a = capture(RUN_ID, store_a, storage_a, default)

        # The same Org_Branding, with an override that holds text and an image of its own.
        override = {name: value for name, value in data.draw(stored_overrides(max_size=6)).items()
                    if name not in f.ASSET_FIELDS}
        user_logo = data.draw(st.one_of(st.none(), logo_bytes()))
        store_b = InMemoryBrandingStore()
        storage_b = LocalFileStorage(root / "b")
        if org is not None:
            write_org(store_b, storage_b, org_text, images=org_images, locks=locks)
        write_override(
            store_b, storage_b, OWNER_ID, override, images={} if user_logo is None else {"logo": user_logo}
        )
        snap_b = capture(RUN_ID, store_b, storage_b, default)
        assert snap_b == snap_a, "a User_Branding_Override changed the render snapshot"

        # The Org-resolved values of Req 27.1, computed from the stored Org_Branding.
        org_stored = stored_org(store_a)
        expected = render_fields(default.values(), org_stored)
        for name in VALUE_FIELDS:
            assert snap_a[name] == expected[name].value, name
        for name in IMAGE_FIELDS:
            resolved = expected[name]
            assert snap_a[name]["source"] == resolved.source, name
            if resolved.source == SOURCE_ORG:
                want = stored_image_bytes(store_a, storage_a, org_stored.values, name)
            else:
                want = default.image_path(name).read_bytes()
            got = storage_a.read_bytes(snap_a[name]["variants"]["full_color"]["file"])
            assert got == want, f"{name}: the copy is not the resolved image"


# --------------------------------------------------------------------------- #
# Property 46: Run Brand_Kit from snapshot
# --------------------------------------------------------------------------- #


def _assert_kit_follows_snapshot(
    kit: BrandKit, snapshot: Mapping[str, Any], base: BrandKit, storage_root: Path
) -> None:
    bg, text = snapshot["background"], snapshot["text"]
    assert kit.name == snapshot["product_name"]
    assert kit.tagline == snapshot["tagline"]
    assert kit.website == ""
    assert kit.colors.primary == bg
    assert kit.colors.accent == snapshot["accent"]
    assert kit.colors.background == text
    assert kit.colors.text == bg
    assert kit.colors.text_on_dark == text
    assert kit.fonts.headings.family == snapshot["font_heading"]
    assert kit.fonts.body.family == snapshot["font_body"]
    assert kit.logo_colors.blue == snapshot["logo_colors"]["blue"]
    assert kit.logo_colors.gold == snapshot["logo_colors"]["gold"]

    default_theme = kit.subject_themes[DEFAULT_THEME]
    assert _palette(default_theme) == _run_palette(snapshot)

    on = snapshot["use_subject_themes"]
    for key, base_theme in base.subject_themes.items():
        if key == DEFAULT_THEME:
            continue
        expected = _palette(base_theme) if on else _run_palette(snapshot)
        assert _palette(kit.subject_themes[key]) == expected, f"subject theme {key}"

    # Logo and Brand_Mark variants are the snapshot files, byte for byte.
    for variant in LOGO_VARIANTS:
        logo_entry = snapshot["logo"]["variants"][variant]
        mark_entry = snapshot["brand_mark"]["variants"][variant]
        assert Path(kit.logos[variant].prepared) == storage_root.joinpath(*logo_entry["file"].split("/"))
        assert Path(kit.logos[variant].mark) == storage_root.joinpath(*mark_entry["file"].split("/"))
        assert kit.logos[variant].use_on == logo_entry["use_on"]


# Feature: luim-rebrand-and-custom-branding, Property 46: Run Brand_Kit from snapshot
@settings(max_examples=100, deadline=None)
@given(data=st.data())
def test_property_46_run_brand_kit_from_snapshot(data: st.DataObject, kit_source: tuple[DefaultBranding, BrandKit]) -> None:
    """**Validates: Requirements 1.9, 27.2, 27.4, 27.5, 27.7, 27.8, 27.13, 32.4**"""
    default, source_kit = kit_source
    base = source_kit.model_copy(update={"subject_themes": data.draw(subject_theme_map(source_kit.subject_themes))})
    assert base.root == source_kit.root

    with tempfile.TemporaryDirectory() as tmp:
        storage_root = Path(tmp) / "storage"
        storage = LocalFileStorage(storage_root)
        store = InMemoryBrandingStore()

        org = data.draw(st.one_of(st.none(), valid_orgs(default.values())))
        if org is not None:
            text = {name: value for name, value in org.values.items() if name not in f.ASSET_FIELDS}
            images = {
                name: data.draw(logo_bytes() if name == "logo" else mark_bytes())
                for name in f.ASSET_FIELDS
                if name in org.values
            }
            write_org(store, storage, text, images=images, locks=tuple(org.locked_fields))
        snapshot = capture(RUN_ID, store, storage, default)

        run = GenerationRun(program_name="Docker", phase="execute", render_branding_snapshot=snapshot)
        kit = kit_for_run(run, base, storage_root=storage_root)
        _assert_kit_follows_snapshot(kit, snapshot, base, storage_root)

        # Plate rule and text colour rule, for a background drawn from the snapshot or at random.
        bg = data.draw(st.one_of(st.just(snapshot["background"]), stored_colours))
        logo = pick_full_logo(kit, bg)
        assert logo.name == "full_color"
        assert logo.needs_plate == (contrast_ratio(kit.logo_colors.blue, bg) < 3.0)
        choice = text_color_for(snapshot["background"], kit)
        ratios = {
            snapshot["text"]: contrast_ratio(snapshot["text"], snapshot["background"]),
            snapshot["background"]: contrast_ratio(snapshot["background"], snapshot["background"]),
        }
        assert choice.ratio == max(ratios.values())
        assert ratios[choice.color] == choice.ratio

        # A resumed run uses the same kit, whatever Org_Branding says now.
        write_org(store, storage, {"product_name": "Changed after the run started"})
        resumed = kit_for_run(run, base, storage_root=storage_root)
        assert resumed.model_dump() == kit.model_dump()

        # A run without a snapshot (created before migration 0012) renders with the Default_Branding.
        bare = GenerationRun(program_name="Docker", phase="execute")
        fallback = kit_for_run(bare, base, storage_root=storage_root)
        expected_fallback = kit_from_snapshot(
            default_render_snapshot(default, base_kit=base), base, storage_root=storage_root
        )
        assert fallback.model_dump() == expected_fallback.model_dump()
        assert fallback.name == default.value("product_name")
