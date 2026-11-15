"""Task 1.5: example tests for branding resolution and submission validation.

The property tests of task 1.6 cover the same functions over generated inputs.
"""

from __future__ import annotations

import copy
import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from ddi_ai.branding import fields as f
from ddi_ai.branding.derive import DerivedPalette
from ddi_ai.branding.resolve import (
    CERTIFICATE_FIELDS,
    PUBLIC_FIELDS,
    RENDER_FIELDS,
    ROLE_TOKENS,
    OrgBranding,
    ResolvedField,
    certificate_view,
    pair_fields,
    public_view,
    render_fields,
    resolve_effective,
    resolve_org,
)
from ddi_ai.branding.validate import (
    LEVEL_ORG,
    LEVEL_USER,
    AssetInfo,
    ValidationContext,
    validate_submission,
)
from ddi_ai.config.schema import BrandingSection

REPO = Path(__file__).resolve().parents[2]
_DOC = json.loads((REPO / "config" / "branding" / "default.json").read_text("utf-8"))
DEFAULT: dict[str, Any] = {**_DOC["fields"], "locked_fields": _DOC["locked_fields"]}
GLYPHS: list[str] = json.loads((REPO / "config" / "branding" / "icon_set.json").read_text("utf-8"))["glyphs"]
FONTS: list[str] = BrandingSection().allowed_fonts

USER_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
USER_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
ORG_LOGO = "11111111-1111-4111-8111-111111111111"
ORG_MARK = "22222222-2222-4222-8222-222222222222"
A_LOGO = "33333333-3333-4333-8333-333333333333"
B_LOGO = "44444444-4444-4444-8444-444444444444"
ASSETS = {
    ORG_LOGO: AssetInfo("org", None, "logo"),
    ORG_MARK: AssetInfo("org", None, "brand_mark"),
    A_LOGO: AssetInfo("user", USER_A, "logo"),
    B_LOGO: AssetInfo("user", USER_B, "logo"),
}
DARK = DEFAULT["background"]


def ctx(**kwargs: Any) -> ValidationContext:
    base: dict[str, Any] = {
        "default": DEFAULT,
        "allowed_fonts": FONTS,
        "allowed_glyphs": GLYPHS,
        "lookup_asset": ASSETS.get,
        "user_id": USER_A,
    }
    base.update(kwargs)
    return ValidationContext(**base)


# --------------------------------------------------------------- resolution


def test_default_only_resolves_every_field_from_default() -> None:
    eff = resolve_effective(DEFAULT)
    assert set(eff.values) == set(f.FIELDS)
    assert all(eff.sources[name] == "default" for name in f.FIELDS)
    for name in f.VALUE_FIELDS:
        assert eff.values[name] == DEFAULT[name]
    assert eff.locked_fields == ()
    assert eff.replaced_colour_fields == () and eff.pair_failures == ()


def test_override_then_org_then_default() -> None:
    org = OrgBranding({"tagline": "Org tagline", "product_name": "Org", "assistant_name": "Helper"})
    override = {"product_name": "Mine", "assistant_name": "Ignored"}  # assistant_name is Org-only
    eff = resolve_effective(DEFAULT, org, override)
    assert eff.resolved("product_name") == ResolvedField("Mine", "user")
    assert (eff.values["tagline"], eff.sources["tagline"]) == ("Org tagline", "org")
    assert (eff.values["assistant_name"], eff.sources["assistant_name"]) == ("Helper", "org")
    assert (eff.values["footer_text"], eff.sources["footer_text"]) == (DEFAULT["footer_text"], "default")
    assert (eff.values["milestone_default"], eff.sources["milestone_default"]) == (
        DEFAULT["milestone_default"], "default")  # Req 10.10


def test_empty_values_are_set() -> None:
    org = OrgBranding({"tagline": "", "inspiration_topics": []})
    eff = resolve_effective(DEFAULT, org, {"hero_features": [], "quote_text": ""})
    assert (eff.values["tagline"], eff.sources["tagline"]) == ("", "org")
    assert (eff.values["inspiration_topics"], eff.sources["inspiration_topics"]) == ([], "org")
    assert (eff.values["hero_features"], eff.sources["hero_features"]) == ([], "user")
    assert (eff.values["quote_text"], eff.sources["quote_text"]) == ("", "user")


def test_locked_field_ignores_and_keeps_the_override() -> None:
    override = {"product_name": "Mine"}
    before = copy.deepcopy(override)
    locked = resolve_effective(DEFAULT, OrgBranding({}, ("product_name",)), override)
    assert (locked.values["product_name"], locked.sources["product_name"]) == ("Luim", "default")
    assert locked.locked_fields == ("product_name",)
    assert locked.override == before and override == before
    unlocked = resolve_effective(DEFAULT, OrgBranding({}, ()), override)
    assert (unlocked.values["product_name"], unlocked.sources["product_name"]) == ("Mine", "user")


def test_failing_override_colour_resolves_from_org() -> None:
    org = OrgBranding({"text": "#ffffff"})
    override = {"text": DARK, "tagline": "kept"}
    eff = resolve_effective(DEFAULT, org, override)
    assert eff.replaced_colour_fields == ("text",)
    assert (eff.values["text"], eff.sources["text"]) == ("#ffffff", "org")
    assert eff.sources["tagline"] == "user"
    assert eff.pair_failures == ()
    assert override == {"text": DARK, "tagline": "kept"}  # stored override unchanged


def test_failing_topic_tint_replaces_the_whole_list() -> None:
    topics = [{"label": "Mine", "glyph": GLYPHS[0], "tint": DEFAULT["text"]}]
    eff = resolve_effective(DEFAULT, None, {"inspiration_topics": topics})
    assert "inspiration_topics" in eff.replaced_colour_fields
    assert eff.values["inspiration_topics"] == DEFAULT["inspiration_topics"]
    assert eff.pair_failures == ()


def test_fallback_can_be_switched_off() -> None:
    eff = resolve_effective(DEFAULT, None, {"text": DARK}, contrast_fallback=False)
    assert eff.values["text"] == DARK and eff.replaced_colour_fields == ()
    assert any((p.foreground, p.background) == ("text", "background") for p in eff.pair_failures)


def test_org_colours_failing_against_default_resolve_from_default() -> None:
    org = resolve_org(DEFAULT, OrgBranding({"muted": DARK}))
    assert org.org_replaced_colour_fields == ("muted",)
    assert (org.values["muted"], org.sources["muted"]) == (DEFAULT["muted"], "default")
    assert org.pair_failures == ()


def test_results_do_not_share_state_with_inputs() -> None:
    org_values = {"hero_features": ["One"]}
    eff = resolve_effective(DEFAULT, OrgBranding(org_values))
    eff.value("hero_features").append("Two")
    assert eff.values["hero_features"] == ["One"] and org_values == {"hero_features": ["One"]}


def test_default_must_hold_every_value_field() -> None:
    partial = {k: v for k, v in DEFAULT.items() if k != "tagline"}
    with pytest.raises(ValueError, match="tagline"):
        resolve_effective(partial)


def test_role_tokens_cover_every_palette_role() -> None:
    roles = {fld.name for fld in dataclasses.fields(DerivedPalette) if fld.name != "topics"}
    assert set(ROLE_TOKENS) == roles
    assert all(tokens <= set(f.THEME_TOKENS) for tokens in ROLE_TOKENS.values())


def test_public_certificate_and_render_views_are_org_resolved() -> None:
    org = OrgBranding({"product_name": "Org", "tagline": "", "logo": {"asset_id": ORG_LOGO}})
    public = public_view(DEFAULT, org)
    assert tuple(public) == PUBLIC_FIELDS and len(public) == 16
    assert public["product_name"] == "Org" and public["logo"] == {"asset_id": ORG_LOGO}
    assert certificate_view(DEFAULT, org) == {"product_name": "Org", "wordmark_dot": True, "tagline": ""}
    assert tuple(certificate_view(DEFAULT, org)) == CERTIFICATE_FIELDS
    render = render_fields(DEFAULT, org)
    assert tuple(render) == RENDER_FIELDS
    assert render["logo"].source == "org" and render["brand_mark"].source == "default"


# --------------------------------------------------------------- validation


def test_valid_org_submission_is_normalised() -> None:
    result = validate_submission(
        LEVEL_ORG,
        {"product_name": "Cafe\u0301", "accent": "#EDCF8B", "logo": {"asset_id": ORG_LOGO.upper()}},
        ctx(org=OrgBranding({"tagline": "Stored"}, ())),
    )
    assert result.ok, result.body()
    assert result.stored_values == {
        "tagline": "Stored",
        "product_name": "Caf\u00e9",
        "accent": "#edcf8b",
        "logo": {"asset_id": ORG_LOGO},
    }
    assert result.effective is not None and result.effective.values["product_name"] == "Caf\u00e9"


def test_every_failing_field_is_reported() -> None:
    submission = {
        "website": "x",
        "product_name": "x" * 41,
        "tagline": "bad\u0007",
        "greeting": "Hi {user}",
        "panel": "#12345",
        "font_body": "Comic Sans",
        "hero_features": ["a", "b", "c", "d", "e"],
        "inspiration_topics": [{"label": "T", "glyph": "★", "tint": "#123456"}],
        "promo_cta": "",
        "wordmark_dot": "yes",
    }
    result = validate_submission(LEVEL_ORG, submission, ctx())
    assert not result.ok and result.effective is None and result.stored_values == {}
    rules = {p.name: p.rule for p in result.problems}
    assert rules == {
        "website": "unknown_field",
        "product_name": "too_long",
        "tagline": "control_characters",
        "greeting": "placeholder",
        "panel": "invalid_colour",
        "font_body": "font_not_allowed",
        "hero_features": "too_many_items",
        "inspiration_topics": "glyph_not_allowed",
        "promo_cta": "too_short",
        "wordmark_dot": "invalid_type",
    }
    body = result.body()
    assert body["error"] == "invalid_input" and set(body) == {"error", "message", "fields", "pairs"}
    assert all(set(item) == {"name", "rule", "message"} for item in body["fields"])
    assert "Comic Sans" not in json.dumps(body)  # submitted values are not echoed


def test_user_submission_rejects_org_only_and_locked_fields_even_when_null() -> None:
    org = OrgBranding({}, ("accent",))
    result = validate_submission(
        LEVEL_USER, {"assistant_name": None, "locked_fields": None, "accent": None, "tagline": "ok"}, ctx(org=org)
    )
    rules = {p.name: p.rule for p in result.problems}
    assert rules == {"assistant_name": "org_only_field", "locked_fields": "org_only_field", "accent": "locked_field"}
    assert not result.ok


def test_user_null_clears_and_keeps_other_stored_fields() -> None:
    stored = {"tagline": "Mine", "footer_text": "Also mine"}
    result = validate_submission(LEVEL_USER, {"tagline": None}, ctx(override=stored))
    assert result.ok
    assert result.stored_values == {"footer_text": "Also mine"}
    assert stored == {"tagline": "Mine", "footer_text": "Also mine"}
    assert result.effective is not None and result.effective.sources["tagline"] == "default"


def test_contrast_failure_is_reported_with_pairs() -> None:
    result = validate_submission(LEVEL_ORG, {"text": DARK}, ctx())
    assert not result.ok and result.problems == ()
    pair = next(p for p in result.body()["pairs"] if (p["foreground"], p["background"]) == ("text", "background"))
    assert pair == {"foreground": "text", "background": "background", "ratio": 1.0, "required": 4.5}


def test_pairs_with_an_invalid_colour_are_left_out() -> None:
    result = validate_submission(LEVEL_ORG, {"text": "#zzzzzz", "muted": DARK}, ctx())
    assert {p.name for p in result.problems} == {"text"}
    assert result.pairs, "muted on background must still be reported"
    assert any((p.foreground, p.background) == ("muted", "background") for p in result.pairs)
    assert all("text" not in pair_fields(p) for p in result.pairs)


@pytest.mark.parametrize(
    ("level", "field", "asset_id", "ok"),
    [
        (LEVEL_ORG, "logo", ORG_LOGO, True),
        (LEVEL_ORG, "logo", A_LOGO, False),  # user asset in Org_Branding
        (LEVEL_ORG, "logo", ORG_MARK, False),  # wrong role
        (LEVEL_USER, "logo", A_LOGO, True),
        (LEVEL_USER, "logo", B_LOGO, False),  # another user's asset
        (LEVEL_USER, "logo", ORG_LOGO, False),
        (LEVEL_USER, "logo", "55555555-5555-4555-8555-555555555555", False),  # missing
        (LEVEL_USER, "logo", "not-a-uuid", False),
    ],
)
def test_asset_references(level: str, field: str, asset_id: str, ok: bool) -> None:
    result = validate_submission(level, {field: {"asset_id": asset_id}}, ctx())  # type: ignore[arg-type]
    assert result.ok is ok
    if not ok:
        assert [(p.name, p.rule) for p in result.problems] == [(field, "asset_unavailable")]


def test_deleted_asset_is_unavailable() -> None:
    assets = {ORG_LOGO: AssetInfo("org", None, "logo", deleted=True)}
    result = validate_submission(LEVEL_ORG, {"logo": {"asset_id": ORG_LOGO}}, ctx(lookup_asset=assets.get))
    assert [(p.name, p.rule) for p in result.problems] == [("logo", "asset_unavailable")]


@pytest.mark.parametrize(
    ("locks", "rule"),
    [(["tagline", "tagline"], "duplicate_items"), (["assistant_name"], "not_lockable"), ("tagline", "invalid_type")],
)
def test_invalid_locks(locks: object, rule: str) -> None:
    result = validate_submission(LEVEL_ORG, {"locked_fields": locks}, ctx())
    assert [(p.name, p.rule) for p in result.problems] == [("locked_fields", rule)]


def test_org_locks_are_saved_and_null_clears_them() -> None:
    saved = validate_submission(LEVEL_ORG, {"locked_fields": ["accent", "tagline"]}, ctx())
    assert saved.ok and saved.stored_locks == ("accent", "tagline")
    cleared = validate_submission(LEVEL_ORG, {"locked_fields": None}, ctx(org=OrgBranding({}, ("accent",))))
    assert cleared.ok and cleared.stored_locks == ()


def test_org_submission_ignores_stored_overrides() -> None:
    submission = {"accent": "#ffcc00", "text": DARK}
    plain = validate_submission(LEVEL_ORG, submission, ctx())
    other = validate_submission(LEVEL_ORG, submission, ctx(override={"background": "#ffffff", "text": "#000000"}))
    assert plain.body() == other.body()
