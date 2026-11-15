"""Logo variants for the Brand_Kit (design Part G; Req 2.2, 3.6, 27.13).

``derive_variants(src)`` returns the three variants of one image, either the Logo or the Brand_Mark:

* ``full_color``: the source pixels, unchanged.
* ``black`` and ``white``: when the source has real transparency (minimum alpha below 250),
  every pixel's RGB is set to ``#000000`` or ``#ffffff`` and the alpha channel is kept exactly.
  When the source is opaque (for example a dark starfield), a recolour would be a filled
  rectangle, so both are pixel copies of the source marked ``plated``. Their visibility then
  comes from the plate fallback of ``pick_logo``.

Every output has the source size and alpha channel. ``use_on`` says on which side of a
background the variant reaches 3:1. Nothing here touches the disk.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from PIL import Image

from ddi_ai.brand.kit import contrast_ratio
from ddi_ai.brand.prepare_logos import has_real_alpha

BLACK = "#000000"
WHITE = "#ffffff"
FULL_COLOR_NOTE = "source pixels unchanged"
RECOLOUR_NOTE = "recoloured to a uniform colour; source alpha kept"
OPAQUE_NOTE = "opaque source: full image used; plate where contrast requires"

Side = Literal["light", "dark"]


@dataclass(frozen=True, slots=True)
class LogoVariantImage:
    """One variant: RGBA pixels with the source size and alpha, plus its status and note."""

    name: str
    image: Image.Image
    status: Literal["ready", "derived"]
    plated: bool
    note: str


def _recoloured(rgba: Image.Image, rgb: tuple[int, int, int]) -> Image.Image:
    out = Image.new("RGBA", rgba.size, (*rgb, 255))
    out.putalpha(rgba.getchannel("A"))
    return out


def derive_variants(src: Image.Image) -> dict[str, LogoVariantImage]:
    """``full_color``, ``black`` and ``white`` of ``src`` (RGB or RGBA, any size).

    ``full_color`` is ``ready``. ``black`` and ``white`` are ``derived``. They are recolours when
    ``src`` has real alpha, and ``plated`` pixel copies of ``src`` when it is opaque.
    """
    rgba = src.convert("RGBA")
    full = LogoVariantImage("full_color", rgba, "ready", False, FULL_COLOR_NOTE)
    if has_real_alpha(rgba):
        return {
            "full_color": full,
            "black": LogoVariantImage("black", _recoloured(rgba, (0, 0, 0)), "derived", False, RECOLOUR_NOTE),
            "white": LogoVariantImage("white", _recoloured(rgba, (255, 255, 255)), "derived", False, RECOLOUR_NOTE),
        }
    return {
        "full_color": full,
        "black": LogoVariantImage("black", rgba.copy(), "derived", True, OPAQUE_NOTE),
        "white": LogoVariantImage("white", rgba.copy(), "derived", True, OPAQUE_NOTE),
    }


def representative_colour(variant: LogoVariantImage, logo_blue: str) -> str:
    """The colour that stands for a variant: the sampled blue for full-colour and plated copies."""
    if variant.plated or variant.name == "full_color":
        return logo_blue
    return WHITE if variant.name == "white" else BLACK


def use_on(variant: LogoVariantImage, logo_blue: str) -> Side:
    """``light`` when the representative colour contrasts more with white than with black, else ``dark``."""
    rep = representative_colour(variant, logo_blue)
    return "light" if contrast_ratio(rep, WHITE) >= contrast_ratio(rep, BLACK) else "dark"


__all__ = [
    "BLACK",
    "WHITE",
    "LogoVariantImage",
    "derive_variants",
    "representative_colour",
    "use_on",
]
