"""Branding_Field registry (Req 21.1).

One ``FieldSpec`` per Branding_Field states its kind, the levels that may set it and its
limits. Validation (``validate.py``), resolution (``resolve.py``), the Default_Branding loader
and the test generators all read this registry, so the limits live in one place.

Text limits count Unicode code points after NFC normalisation (``text.py``). A ``None`` limit
means the kind has no such bound.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType


class FieldKind(str, Enum):
    TEXT = "text"  # NFC text, min_len..max_len code points
    BOOL = "bool"
    COLOUR = "colour"  # "#rrggbb", either letter case on input, stored lower-case
    FONT = "font"  # member of branding.allowed_fonts
    ASSET = "asset"  # Brand_Asset reference (Req 23)
    TEXT_LIST = "text_list"  # list of text items, order kept
    TOPICS = "topics"  # list of {label, glyph, tint}, order kept
    LOCKS = "locks"  # duplicate-free subset of USER_OVERRIDABLE


@dataclass(frozen=True, slots=True)
class FieldSpec:
    name: str
    kind: FieldKind
    org: bool  # settable in Org_Branding
    user: bool  # settable in a User_Branding_Override
    min_len: int | None = None  # TEXT: code points
    max_len: int | None = None
    min_items: int | None = None  # TEXT_LIST, TOPICS
    max_items: int | None = None
    item_min_len: int | None = None  # TEXT_LIST items, TOPICS labels
    item_max_len: int | None = None
    placeholders: bool = False  # TEXT: only "{name}" is allowed (greeting)


# "#" and exactly six hexadecimal digits, either letter case (Req 21.1, 22.1).
COLOUR_PATTERN = re.compile(r"^#[0-9a-fA-F]{6}$")

# Theme_Tokens, in the order of Req 3.3.
THEME_TOKENS: tuple[str, ...] = ("background", "panel", "line", "text", "muted", "accent", "accent_2")
ASSET_FIELDS: tuple[str, ...] = ("logo", "brand_mark", "hero_art")
FONT_FIELDS: tuple[str, ...] = ("font_body", "font_heading", "font_wordmark")

# Inspiration_Topic item limits (Req 21.1).
TOPIC_LABEL_MIN = 1
TOPIC_LABEL_MAX = 40
TOPIC_KEYS: frozenset[str] = frozenset({"label", "glyph", "tint"})


def _text(name: str, lo: int, hi: int, *, user: bool = True, placeholders: bool = False) -> FieldSpec:
    return FieldSpec(name, FieldKind.TEXT, org=True, user=user, min_len=lo, max_len=hi,
                     placeholders=placeholders)


def _plain(name: str, kind: FieldKind, *, user: bool = True) -> FieldSpec:
    return FieldSpec(name, kind, org=True, user=user)


_SPECS: tuple[FieldSpec, ...] = (
    _text("product_name", 1, 40),
    _plain("wordmark_dot", FieldKind.BOOL),
    _text("workspace_label", 0, 40),
    _text("workspace_subtitle", 0, 40),
    _text("tagline", 0, 80),
    _text("footer_text", 0, 120),
    _text("greeting", 0, 60, placeholders=True),
    _text("hero_eyebrow", 0, 40),
    _text("hero_headline", 0, 40),
    _text("hero_highlight", 0, 40),
    _text("hero_lead", 0, 200),
    FieldSpec("hero_features", FieldKind.TEXT_LIST, org=True, user=True,
              min_items=0, max_items=4, item_min_len=1, item_max_len=30),
    _text("promo_kicker", 0, 40),
    _text("promo_title", 0, 60),
    _text("promo_body", 0, 120),
    _text("promo_cta", 1, 40),
    *(_plain(name, FieldKind.ASSET) for name in ASSET_FIELDS),
    _text("logo_alt", 1, 120),
    _text("brand_mark_alt", 1, 120),
    *(_plain(name, FieldKind.COLOUR) for name in THEME_TOKENS),
    *(_plain(name, FieldKind.FONT) for name in FONT_FIELDS),
    FieldSpec("inspiration_topics", FieldKind.TOPICS, org=True, user=True,
              min_items=0, max_items=12, item_min_len=TOPIC_LABEL_MIN, item_max_len=TOPIC_LABEL_MAX),
    _text("quote_text", 0, 280),
    _text("quote_attribution", 0, 80),
    _text("milestone_default", 1, 120, user=False),
    _text("assistant_name", 1, 30, user=False),
    _text("icon_owner", 1, 80, user=False),
    _plain("use_subject_themes", FieldKind.BOOL, user=False),
    _plain("locked_fields", FieldKind.LOCKS, user=False),
)

# Every Branding_Field of Req 21.1, in the table's order.
FIELDS: Mapping[str, FieldSpec] = MappingProxyType({spec.name: spec for spec in _SPECS})

# Fields that hold a branding value. ``locked_fields`` is a setting about other fields and sits
# beside ``fields`` in the Default_Branding file.
VALUE_FIELDS: tuple[str, ...] = tuple(name for name in FIELDS if name != "locked_fields")

# Org_Branding-only fields (Req 22.1): a User_Branding_Override may not name them.
ORG_ONLY: frozenset[str] = frozenset(name for name, spec in FIELDS.items() if not spec.user)

# Fields marked "yes" in the User_Branding_Override column; the only valid ``locked_fields`` items.
USER_OVERRIDABLE: frozenset[str] = frozenset(name for name, spec in FIELDS.items() if spec.user)

# Fields that carry colours and take part in the Req 22.10 fallback (decision d).
COLOUR_FIELDS: frozenset[str] = frozenset(THEME_TOKENS) | {"inspiration_topics"}


def spec(name: str) -> FieldSpec:
    """The ``FieldSpec`` of ``name``; ``KeyError`` for an unknown field."""
    return FIELDS[name]


def is_colour(value: object) -> bool:
    """True when ``value`` is a ``#rrggbb`` string (either letter case)."""
    return isinstance(value, str) and COLOUR_PATTERN.fullmatch(value) is not None
