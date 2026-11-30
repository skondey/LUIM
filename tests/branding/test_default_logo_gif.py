"""Animated GIF handling for synthetic Default_Branding logos.

Accept a valid synthetic animated GIF logo and a Default_Branding document whose logo is a GIF.
Reject each GIF limit (bytes, frames, total pixels, pixels per side), cut-short or trailing data,
a non-GIF, a GIF in any other image field, and a GIF upload. The committed Default_Branding logo
is a PNG and is covered by the general image checks.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from luim.branding import assets
from luim.branding.assets import (
    REASON_CORRUPT,
    REASON_DIMENSIONS,
    REASON_FORMAT,
    REASON_FRAMES,
    REASON_PIXELS,
    REASON_TOO_LARGE,
    REASON_TRAILING,
    DefaultLogoLimits,
    inspect_default_logo_gif,
    inspect_image,
    sanitise,
)
from luim.branding.defaults import DefaultBrandingError, load_default_branding
from tests.fixtures.branding.default_tree import document_for_tests, write_default_branding_tree
from tests.fixtures.branding.logos import png_bytes, starfield_logo

REPO = Path(__file__).resolve().parents[2]
COMMITTED_PNG = REPO / "design" / "luim" / "assets" / "logo.png"
GIF_LOGO = "design/luim/assets/logo.gif"
SIZE = (12, 8)
FRAMES = 3


def make_gif(frames: int = FRAMES, size: tuple[int, int] = SIZE) -> bytes:
    """A small animated GIF with a different colour in every frame (Pillow does not merge them)."""
    images = [Image.new("RGB", size, (60 * (i + 1), 20, 200 - 40 * i)).quantize(colors=16) for i in range(frames)]
    buf = io.BytesIO()
    images[0].save(buf, format="GIF", save_all=True, append_images=images[1:], duration=50, loop=0)
    return buf.getvalue()


ROOMY = DefaultLogoLimits()


def _reason(result: object) -> str:
    assert isinstance(result, assets.AssetRejection), result
    return result.reason


def test_animated_gif_is_accepted_for_the_default_logo() -> None:
    data = make_gif()
    facts = inspect_default_logo_gif(data, ROOMY)
    assert isinstance(facts, assets.ImageFacts)
    assert (facts.format, facts.width, facts.height, facts.byte_size) == ("gif", SIZE[0], SIZE[1], len(data))
    assert facts.content_type == "image/gif"


def test_committed_logo_png_passes_general_image_limits() -> None:
    facts = inspect_image(COMMITTED_PNG.read_bytes())
    assert isinstance(facts, assets.ImageFacts)
    assert (facts.format, facts.width, facts.height) == ("png", 960, 640)


def test_document_with_a_gif_logo_loads(tmp_path: Path) -> None:
    doc = document_for_tests()
    doc["fields"]["logo"] = {"file": GIF_LOGO}
    tree = write_default_branding_tree(tmp_path, document=doc, logo=make_gif())
    loaded = load_default_branding(tree.default_file, tree.asset_root)
    assert loaded.images["logo"].facts.format == "gif"
    assert loaded.fields["logo"] == {"file": GIF_LOGO}


@pytest.mark.parametrize(
    ("data", "limits", "max_px", "reason"),
    [
        pytest.param(make_gif(), DefaultLogoLimits(max_bytes=100), 4096, REASON_TOO_LARGE, id="bytes"),
        pytest.param(make_gif(), DefaultLogoLimits(max_frames=FRAMES - 1), 4096, REASON_FRAMES, id="frames"),
        pytest.param(
            make_gif(),
            DefaultLogoLimits(max_pixels=SIZE[0] * SIZE[1] * FRAMES - 1),
            4096,
            REASON_PIXELS,
            id="pixels",
        ),
        pytest.param(make_gif(), ROOMY, SIZE[0] - 1, REASON_DIMENSIONS, id="side"),
        pytest.param(make_gif() + b"<script>", ROOMY, 4096, REASON_TRAILING, id="trailing"),
        pytest.param(make_gif()[:-1], ROOMY, 4096, REASON_CORRUPT, id="no-trailer"),
        pytest.param(png_bytes(starfield_logo()), ROOMY, 4096, REASON_FORMAT, id="not-a-gif"),
    ],
)
def test_gif_logo_limits_and_structure_reject(
    data: bytes, limits: DefaultLogoLimits, max_px: int, reason: str
) -> None:
    assert _reason(inspect_default_logo_gif(data, limits, max_px=max_px)) == reason


def test_upload_path_still_refuses_gif() -> None:
    # Brand_Asset uploads (Req 23) never accept GIF, however small the file.
    assert _reason(sanitise(make_gif(), role="logo")) == REASON_FORMAT


def test_gif_in_another_image_field_is_refused(tmp_path: Path) -> None:
    doc = document_for_tests()
    doc["fields"]["brand_mark"] = {"file": "design/luim/assets/mark.gif"}
    tree = write_default_branding_tree(tmp_path, document=doc, mark=make_gif())
    with pytest.raises(DefaultBrandingError) as info:
        load_default_branding(tree.default_file, tree.asset_root)
    assert any(p.field == "brand_mark" and p.check == "extension" for p in info.value.problems)
