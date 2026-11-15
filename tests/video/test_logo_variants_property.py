"""Task 9.2: Logo variant tests (design Part G; Requirements 2.2, 3.6, 27.6).

- Property 55 (Logo variant derivation) runs over generated RGB and RGBA images from 1x1 up:
  no transparency, binary alpha, partial alpha, and fully opaque RGBA.
- Example tests check that ``pick_full_logo`` sets ``needs_plate`` by the same 3:1 comparison as
  Property 56 (``logo_plate``). Property 56 itself is tested in ``tests/branding/test_plate_property.py``
  (task 2.2), so it is not repeated here.
- Example tests check that ``build_kit --check`` reports a difference for a modified committed
  output. They write into ``tmp_path`` with ``--out``, and Default_Branding comes from the synthetic
  tree that ``tests/conftest.py`` configures for every test, so the real Logo is never read.

**Validates: Requirements 2.2, 3.6, 27.6**
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from PIL import Image

from ddi_ai.brand.kit import BrandKit, contrast_ratio, pick_full_logo
from ddi_ai.brand.logo_variants import BLACK, WHITE, derive_variants, use_on
from ddi_ai.branding.build_kit import ASSET_DIR, KIT_FILE, EXIT_DIFFERS, EXIT_OK, build_outputs, main
from ddi_ai.branding.plate import logo_plate

PLATE_MIN = 3.0  # WCAG non-text minimum, as in Property 56


def _hex(value: int) -> str:
    return f"#{value:06x}"


hex_colours = st.integers(min_value=0, max_value=0xFFFFFF).map(_hex)


@st.composite
def source_images(draw: st.DrawFn) -> Image.Image:
    """A small RGB or RGBA image with no transparency, binary alpha, or partial alpha."""
    width = draw(st.integers(min_value=1, max_value=12))
    height = draw(st.integers(min_value=1, max_value=12))
    count = width * height
    rgb = draw(st.binary(min_size=3 * count, max_size=3 * count))
    kind = draw(st.sampled_from(["rgb", "opaque", "binary", "partial"]))
    base = Image.frombytes("RGB", (width, height), rgb)
    if kind == "rgb":
        return base
    raw_alpha = draw(st.binary(min_size=count, max_size=count))
    if kind == "opaque":
        alpha = bytes([255]) * count
    elif kind == "binary":
        alpha = bytes(255 if value >= 128 else 0 for value in raw_alpha)
    else:
        alpha = raw_alpha
    image = base.convert("RGBA")
    image.putalpha(Image.frombytes("L", (width, height), alpha))
    return image


# Feature: luim-rebrand-and-custom-branding, Property 55: Logo variant derivation
@settings(max_examples=100, deadline=None)
@given(src=source_images(), blue=hex_colours)
def test_property_55_logo_variant_derivation(src: Image.Image, blue: str) -> None:
    """**Validates: Requirements 2.2, 3.6**"""
    source = src.convert("RGBA")
    variants = derive_variants(src)
    assert set(variants) == {"full_color", "black", "white"}

    full = variants["full_color"]
    assert full.image.size == source.size
    assert full.image.tobytes() == source.tobytes()
    assert full.plated is False

    # The real-alpha test uses the source bytes directly, not the module's own helper.
    source_alpha = source.getchannel("A").tobytes()
    real_alpha = min(source_alpha) < 250
    for name, colour in (("black", (0, 0, 0)), ("white", (255, 255, 255))):
        variant = variants[name]
        assert variant.image.size == source.size
        assert variant.image.getchannel("A").tobytes() == source_alpha
        if real_alpha:
            assert variant.plated is False
            rgba_bytes = variant.image.tobytes()
            assert {tuple(rgba_bytes[i : i + 3]) for i in range(0, len(rgba_bytes), 4)} == {colour}
        else:
            assert variant.plated is True
            assert variant.image.tobytes() == source.tobytes()

    # use_on names the side on which the representative colour reaches 3:1. When exactly one
    # side reaches 3:1, that side is named. Otherwise the side with the higher contrast is named.
    for name, variant in variants.items():
        if name == "full_color" or variant.plated:
            rep = blue
        else:
            rep = WHITE if name == "white" else BLACK
        to_light = contrast_ratio(rep, WHITE)
        to_dark = contrast_ratio(rep, BLACK)
        if (to_light >= PLATE_MIN) != (to_dark >= PLATE_MIN):
            expected = "light" if to_light >= PLATE_MIN else "dark"
        else:
            expected = "light" if to_light >= to_dark else "dark"
        assert use_on(variant, blue) == expected, (name, rep, to_light, to_dark)


# --------------------------------------------------------------------------- #
# pick_full_logo: needs_plate follows the 3:1 comparison of Property 56
# --------------------------------------------------------------------------- #

DARK_SURFACE = "#070a10"
LIGHT_SURFACE = "#ffffff"


def _kit_with_blue(blue: str) -> BrandKit:
    """The Brand_Kit built from the synthetic Default_Branding tree, with ``logo_colors.blue`` set."""
    document = build_outputs().kit
    document = json.loads(json.dumps(document))
    document["logo_colors"]["blue"] = blue
    return BrandKit.model_validate(document)


@pytest.mark.parametrize(
    ("blue", "surface", "needs_plate"),
    [
        ("#081a45", DARK_SURFACE, True),  # navy on near-black: about 1.2:1, below 3:1
        ("#081a45", LIGHT_SURFACE, False),  # navy on white: well above 3:1
        ("#edcf8b", DARK_SURFACE, False),  # light gold on near-black: above 3:1
        ("#777777", "#777777", True),  # same colour: 1:1
    ],
)
def test_pick_full_logo_needs_plate_follows_three_to_one(blue: str, surface: str, needs_plate: bool) -> None:
    kit = _kit_with_blue(blue)
    logo = pick_full_logo(kit, surface)

    assert logo.name == "full_color"
    assert logo.needs_plate is needs_plate
    assert logo.contrast == contrast_ratio(blue, surface)
    # The same comparison as Property 56: a plate exactly when no candidate colour is needed to reach 3:1.
    assert (logo_plate(blue, surface, [WHITE, BLACK]) is not None) is needs_plate
    assert (contrast_ratio(blue, surface) < PLATE_MIN) is needs_plate


# --------------------------------------------------------------------------- #
# build_kit --check: a modified committed output is reported
# --------------------------------------------------------------------------- #


@pytest.fixture
def written_outputs(tmp_path: Path) -> Path:
    """Outputs written from the synthetic Default_Branding tree into ``tmp_path``, never the repository."""
    out = tmp_path / "outputs"
    assert main(["--out", str(out)]) == EXIT_OK
    return out


def test_check_passes_on_freshly_written_outputs(written_outputs: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--check", "--out", str(written_outputs)]) == EXIT_OK
    assert "match" in capsys.readouterr().out


def test_check_reports_a_modified_kit_json(written_outputs: Path, capsys: pytest.CaptureFixture[str]) -> None:
    kit_path = written_outputs / KIT_FILE
    document = json.loads(kit_path.read_text(encoding="utf-8"))
    document["tagline"] = "changed by hand"
    kit_path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")

    assert main(["--check", "--out", str(written_outputs)]) == EXIT_DIFFERS
    output = capsys.readouterr().out
    assert KIT_FILE.as_posix() in output
    assert "tagline" in output


def test_check_reports_a_modified_logo_image(written_outputs: Path, capsys: pytest.CaptureFixture[str]) -> None:
    image_path = written_outputs / ASSET_DIR / "logo_white.png"
    with Image.open(image_path) as image:
        pixels = image.convert("RGBA")
    pixels.putpixel((0, 0), (1, 2, 3, 255))
    pixels.save(image_path, "PNG")

    assert main(["--check", "--out", str(written_outputs)]) == EXIT_DIFFERS
    assert f"{(ASSET_DIR / 'logo_white.png').as_posix()}: decoded pixels differ" in capsys.readouterr().out


def test_check_reports_a_missing_output_file(written_outputs: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (written_outputs / ASSET_DIR / "logo_black_mark.png").unlink()

    assert main(["--check", "--out", str(written_outputs)]) == EXIT_DIFFERS
    assert f"{(ASSET_DIR / 'logo_black_mark.png').as_posix()}: missing" in capsys.readouterr().out
