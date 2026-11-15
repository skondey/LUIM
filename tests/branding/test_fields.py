"""Task 1.2: the Branding_Field registry matches the Req 21.1 table."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ddi_ai.branding import fields as f
from ddi_ai.branding.fields import FieldKind
from ddi_ai.branding.text import text_problem

REPO = Path(__file__).resolve().parents[2]
DEFAULT_FILE = REPO / "config" / "branding" / "default.json"

# Req 21.1 table, row by row: (name, kind, user-overridable, min, max).
TEXT_ROWS = [
    ("product_name", True, 1, 40),
    ("workspace_label", True, 0, 40),
    ("workspace_subtitle", True, 0, 40),
    ("tagline", True, 0, 80),
    ("footer_text", True, 0, 120),
    ("greeting", True, 0, 60),
    ("hero_eyebrow", True, 0, 40),
    ("hero_headline", True, 0, 40),
    ("hero_highlight", True, 0, 40),
    ("hero_lead", True, 0, 200),
    ("promo_kicker", True, 0, 40),
    ("promo_title", True, 0, 60),
    ("promo_body", True, 0, 120),
    ("promo_cta", True, 1, 40),
    ("logo_alt", True, 1, 120),
    ("brand_mark_alt", True, 1, 120),
    ("quote_text", True, 0, 280),
    ("quote_attribution", True, 0, 80),
    ("milestone_default", False, 1, 120),
    ("assistant_name", False, 1, 30),
    ("icon_owner", False, 1, 80),
]
OTHER_ROWS = [
    ("wordmark_dot", FieldKind.BOOL, True),
    ("hero_features", FieldKind.TEXT_LIST, True),
    ("logo", FieldKind.ASSET, True),
    ("brand_mark", FieldKind.ASSET, True),
    ("hero_art", FieldKind.ASSET, True),
    *((token, FieldKind.COLOUR, True) for token in
      ("background", "panel", "line", "text", "muted", "accent", "accent_2")),
    ("font_body", FieldKind.FONT, True),
    ("font_heading", FieldKind.FONT, True),
    ("font_wordmark", FieldKind.FONT, True),
    ("inspiration_topics", FieldKind.TOPICS, True),
    ("use_subject_themes", FieldKind.BOOL, False),
    ("locked_fields", FieldKind.LOCKS, False),
]


def test_registry_has_exactly_the_req_21_1_fields() -> None:
    expected = {row[0] for row in TEXT_ROWS} | {row[0] for row in OTHER_ROWS}
    assert set(f.FIELDS) == expected
    assert len(f.FIELDS) == len(TEXT_ROWS) + len(OTHER_ROWS)
    assert all(spec.org for spec in f.FIELDS.values())  # every field is settable by the Org
    assert all(name == spec.name for name, spec in f.FIELDS.items())


@pytest.mark.parametrize(("name", "user", "lo", "hi"), TEXT_ROWS, ids=[r[0] for r in TEXT_ROWS])
def test_text_field_limits(name: str, user: bool, lo: int, hi: int) -> None:
    spec = f.spec(name)
    assert (spec.kind, spec.user, spec.min_len, spec.max_len) == (FieldKind.TEXT, user, lo, hi)
    assert spec.placeholders is (name == "greeting")


@pytest.mark.parametrize(("name", "kind", "user"), OTHER_ROWS, ids=[r[0] for r in OTHER_ROWS])
def test_other_field_kinds(name: str, kind: FieldKind, user: bool) -> None:
    spec = f.spec(name)
    assert (spec.kind, spec.user) == (kind, user)


def test_list_field_limits() -> None:
    features = f.spec("hero_features")
    assert (features.min_items, features.max_items, features.item_min_len, features.item_max_len) == (0, 4, 1, 30)
    topics = f.spec("inspiration_topics")
    assert (topics.min_items, topics.max_items, topics.item_min_len, topics.item_max_len) == (0, 12, 1, 40)
    assert f.TOPIC_KEYS == {"label", "glyph", "tint"}


def test_field_groups() -> None:
    assert f.THEME_TOKENS == ("background", "panel", "line", "text", "muted", "accent", "accent_2")
    assert f.ORG_ONLY == {"milestone_default", "assistant_name", "icon_owner", "use_subject_themes",
                          "locked_fields"}  # Req 22.1
    assert f.USER_OVERRIDABLE == set(f.FIELDS) - f.ORG_ONLY
    assert not f.USER_OVERRIDABLE & f.ORG_ONLY
    assert f.COLOUR_FIELDS == set(f.THEME_TOKENS) | {"inspiration_topics"}
    assert f.COLOUR_FIELDS <= f.USER_OVERRIDABLE
    assert set(f.VALUE_FIELDS) == set(f.FIELDS) - {"locked_fields"}
    assert f.ASSET_FIELDS == ("logo", "brand_mark", "hero_art")
    assert f.FONT_FIELDS == ("font_body", "font_heading", "font_wordmark")


def test_registry_is_read_only() -> None:
    with pytest.raises(TypeError):
        f.FIELDS["extra"] = f.spec("tagline")  # type: ignore[index]
    with pytest.raises(AttributeError):
        f.spec("tagline").max_len = 1  # type: ignore[misc]


def test_unknown_field_raises() -> None:
    with pytest.raises(KeyError):
        f.spec("website")


@pytest.mark.parametrize("value", ["#070a10", "#EDCF8B", "#AbCdEf", "#000000"])
def test_colour_pattern_accepts_six_hex_digits(value: str) -> None:
    assert f.is_colour(value)


@pytest.mark.parametrize("value", ["#fff", "070a10", "#070a1", "#070a100", "#070a1g", " #070a10",
                                   "#070a10\n", "", None, 0x070A10])
def test_colour_pattern_rejects_everything_else(value: object) -> None:
    assert not f.is_colour(value)


def test_default_values_fit_the_registry() -> None:
    """Every Default_Branding value fits its FieldSpec (icon_owner is set by the operator)."""
    values = json.loads(DEFAULT_FILE.read_text("utf-8"))["fields"]
    assert set(values) == set(f.VALUE_FIELDS)
    for name, value in values.items():
        spec = f.spec(name)
        if spec.kind is FieldKind.TEXT:
            if name == "icon_owner":
                continue
            assert text_problem(value, spec.min_len, spec.max_len, placeholders=spec.placeholders) is None, name
        elif spec.kind is FieldKind.BOOL:
            assert isinstance(value, bool), name
        elif spec.kind is FieldKind.COLOUR:
            assert f.is_colour(value), name
        elif spec.kind is FieldKind.TEXT_LIST:
            assert spec.min_items <= len(value) <= spec.max_items, name
            assert all(text_problem(item, spec.item_min_len, spec.item_max_len) is None for item in value)
        elif spec.kind is FieldKind.TOPICS:
            assert spec.min_items <= len(value) <= spec.max_items, name
            for topic in value:
                assert set(topic) == f.TOPIC_KEYS
                assert text_problem(topic["label"], spec.item_min_len, spec.item_max_len) is None
                assert f.is_colour(topic["tint"])
