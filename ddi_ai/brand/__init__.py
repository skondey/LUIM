"""LUIM brand kit (Req 13.4 slides, Req 14.3 thumbnails, Req 22 contrast).

``prepare_logos`` (needs Pillow) is not imported here so the kit stays
importable without Pillow and ``python -m ddi_ai.brand.prepare_logos`` runs cleanly.
"""

from ddi_ai.brand.kit import (
    BrandKit,
    LogoVariant,
    SubjectTheme,
    TextColorChoice,
    contrast_ratio,
    load_brand_kit,
    pick_full_logo,
    pick_logo,
    text_color_for,
    theme_for,
)

__all__ = [
    "BrandKit",
    "LogoVariant",
    "SubjectTheme",
    "TextColorChoice",
    "contrast_ratio",
    "load_brand_kit",
    "pick_full_logo",
    "pick_logo",
    "text_color_for",
    "theme_for",
]
