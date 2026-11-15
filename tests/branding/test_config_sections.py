"""Task 1.1: branding data files and the `branding`, `learning` and `research` config sections.

The config tests load through ``load_config`` so the YAML defaults, the schema bounds and the
error messages are checked together. The data-file tests check only structure and the links
between the three files; the Req 3.2/3.3 values themselves are covered by the loader tests
(task 2.4), and `icon_owner` is left for the operator to fill in.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from ddi_ai.config.loader import PROFILES, ConfigError, load_config

REPO = Path(__file__).resolve().parents[2]
NEW_SECTIONS = ("branding", "learning", "research")
DEFAULT_FILE = REPO / "config" / "branding" / "default.json"
ICON_SET_FILE = REPO / "config" / "branding" / "icon_set.json"
FONT_MANIFEST = REPO / "assets" / "fonts" / "fonts.json"

# Req 21.1 Branding_Fields (locked_fields sits beside `fields` in the file).
REQ_21_1_FIELDS = {
    "product_name", "wordmark_dot", "workspace_label", "workspace_subtitle", "tagline",
    "footer_text", "greeting", "hero_eyebrow", "hero_headline", "hero_highlight", "hero_lead",
    "hero_features", "promo_kicker", "promo_title", "promo_body", "promo_cta",
    "logo", "brand_mark", "hero_art", "logo_alt", "brand_mark_alt",
    "background", "panel", "line", "text", "muted", "accent", "accent_2",
    "font_body", "font_heading", "font_wordmark", "inspiration_topics",
    "quote_text", "quote_attribution", "milestone_default", "assistant_name", "icon_owner",
    "use_subject_themes",
}


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _load(overrides: dict | None = None):
    return load_config("test", env={}, overrides=overrides)


def _rejected(overrides: dict) -> str:
    with pytest.raises(ConfigError) as info:
        _load(overrides)
    return str(info.value)


# ------------------------------------------------------------ config sections


def test_section_defaults_match_design() -> None:
    cfg = _load()
    b = cfg.branding
    assert b.default_file == "config/branding/default.json"
    assert b.asset_root == "."
    assert b.icon_set_file == "config/branding/icon_set.json"
    assert b.srgb_table_file == "config/branding/srgb_linear.json"
    assert b.font_manifest == "assets/fonts/fonts.json"
    assert b.allowed_fonts == ["DM Sans", "Manrope", "Inter", "Fraunces", "Georgia", "Arial"]
    assert (b.asset_max_bytes, b.asset_max_px, b.asset_gc_min_age_minutes) == (2097152, 4096, 60)
    assert (cfg.learning.write_rate_limit_per_minute, cfg.learning.search_max_results,
            cfg.learning.search_max_query_chars) == (60, 50, 200)
    assert cfg.research.user_agent_contact is None


def test_schema_defaults_match_base_yaml(tmp_path: Path) -> None:
    """The schema defaults equal the base.yaml values, so a deployment without the sections works."""
    base = yaml.safe_load((REPO / "config" / "base.yaml").read_text("utf-8"))
    for key in NEW_SECTIONS:
        base.pop(key)
    root = tmp_path / "config"
    (root / "profiles").mkdir(parents=True)
    (root / "base.yaml").write_text(yaml.safe_dump(base), "utf-8")
    for name in PROFILES:
        (root / "profiles" / f"{name}.yaml").write_text("{}", "utf-8")
    bare = load_config("test", env={}, config_dir=root)
    full = _load()
    for key in NEW_SECTIONS:
        assert getattr(bare, key) == getattr(full, key), key


def test_relative_branding_paths_resolve_against_repo_root() -> None:
    b = _load().branding
    assert b.resolve(b.default_file) == REPO / "config" / "branding" / "default.json"
    absolute = (REPO / "elsewhere" / "default.json").resolve()
    assert b.resolve(str(absolute)) == absolute


BOUNDS = [
    (("branding", "asset_max_bytes"), 1, 10485760),
    (("branding", "asset_max_px"), 1, 8192),
    (("branding", "asset_gc_min_age_minutes"), 10, 1440),
    (("branding", "default_logo_max_bytes"), 1, 16777216),
    (("branding", "default_logo_max_frames"), 1, 600),
    (("branding", "default_logo_max_pixels"), 1, 1000000000),
    (("learning", "write_rate_limit_per_minute"), 1, 600),
    (("learning", "search_max_results"), 1, 500),
    (("learning", "search_max_query_chars"), 1, 1000),
]


@pytest.mark.parametrize(("path", "lo", "hi"), BOUNDS, ids=[".".join(p) for p, _, _ in BOUNDS])
def test_bounded_settings_accept_edges_and_reject_outside(path: tuple[str, str], lo: int, hi: int) -> None:
    section, key = path
    for value in (lo, hi):
        assert getattr(getattr(_load({section: {key: value}}), section), key) == value
    for value in (lo - 1, hi + 1, 2.5, "many", True):
        message = _rejected({section: {key: value}})
        assert f"{section}.{key} must be a whole number" in message


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("https://learn.example.com/", "https://learn.example.com"),
        ("http://learn.example.com/contact", "http://learn.example.com/contact"),
        ("ops@example.com", "ops@example.com"),
        ("   ", None),
        (None, None),
    ],
)
def test_user_agent_contact_accepts_url_or_email(value: str | None, expected: str | None) -> None:
    assert _load({"research": {"user_agent_contact": value}}).research.user_agent_contact == expected


@pytest.mark.parametrize(
    "value",
    ["ftp://example.com", "not a contact", "ops(at)example.com", "https://x.example/\r\nX-Evil: 1",
     "ops@example.com\x07", "https://learn.example.com/?q=1", 42],
)
def test_user_agent_contact_rejects_anything_else(value: object) -> None:
    message = _rejected({"research": {"user_agent_contact": value}})
    assert "research.user_agent_contact must be an http(s) URL" in message


@pytest.mark.parametrize(
    "fonts",
    [[], ["DM Sans", "dm sans"], [" Inter"], ["Inter\x00"], [""]],
    ids=["empty", "duplicate-casefold", "leading-space", "control-char", "empty-name"],
)
def test_allowed_fonts_rejects_invalid_lists(fonts: list[str]) -> None:
    assert "branding.allowed_fonts" in _rejected({"branding": {"allowed_fonts": fonts}})


def test_unknown_keys_in_new_sections_are_rejected() -> None:
    for section in ("branding", "learning", "research"):
        assert f"{section}.typo" in _rejected({section: {"typo": 1}})


# ----------------------------------------------------------------- data files


def test_default_branding_file_shape() -> None:
    data = _json(DEFAULT_FILE)
    assert set(data) == {"schema_version", "fields", "locked_fields"}
    assert data["schema_version"] == 1
    assert data["locked_fields"] == []
    assert set(data["fields"]) == REQ_21_1_FIELDS
    assert isinstance(data["fields"]["icon_owner"], str)  # set by the operator (Open Question 1)
    assert data["fields"]["logo"] == {"file": "design/luim/assets/Luim-moving-logo.gif"}
    assert data["fields"]["brand_mark"] == {"file": "design/luim/assets/brand.png"}
    assert data["fields"]["hero_art"] == {"file": "design/luim/assets/brand.png"}


def test_default_fonts_and_glyphs_come_from_the_allowed_sets() -> None:
    fields = _json(DEFAULT_FILE)["fields"]
    allowed_fonts = _load().branding.allowed_fonts
    for key in ("font_body", "font_heading", "font_wordmark"):
        assert fields[key] in allowed_fonts
    glyphs = set(_json(ICON_SET_FILE)["glyphs"])
    assert {topic["glyph"] for topic in fields["inspiration_topics"]} <= glyphs


def test_icon_set_shape() -> None:
    icon_set = _json(ICON_SET_FILE)
    assert icon_set["version"] == 1
    glyphs = icon_set["glyphs"]
    assert glyphs and len(glyphs) == len(set(glyphs))
    assert all(isinstance(g, str) and len(g) == 1 for g in glyphs)
    course_icons = icon_set["course_icons"]
    assert "default" in course_icons
    assert set(course_icons.values()) <= set(glyphs)


def test_font_manifest_matches_allowed_fonts() -> None:
    manifest = _json(FONT_MANIFEST)
    assert manifest["version"] == 1
    families = {entry["family"]: entry for entry in manifest["families"]}
    assert len(families) == len(manifest["families"])
    assert set(families) == set(_load().branding.allowed_fonts)

    assert {name for name, e in families.items() if e["system"]} == {"Georgia", "Arial"}
    for name, entry in families.items():
        assert entry["generic_fallback"] in ("serif", "sans-serif"), name
        if entry["system"]:
            assert not entry.get("files"), name
            continue
        assert entry["licence_file"].endswith("-OFL.txt"), name
        assert "upstream_commit" in entry, name
        assert entry["files"], name
        for item in entry["files"]:
            assert item["file"].endswith(".ttf"), name
            assert not any(ch in item["file"] for ch in "[],"), item["file"]  # bracket-free names
            assert item["style"] in ("normal", "italic"), name
            lo, hi = item["weight"]
            assert 1 <= lo < hi <= 1000, name
    for name in ("DM Sans", "Manrope"):
        assert families[name]["upstream_commit"]  # "TO-BE-SET-BY-OPERATOR" until checkpoint 6
    assert [f["file"] for f in families["DM Sans"]["files"]] == ["DMSans-VariableFont.ttf"]
    assert [f["file"] for f in families["Manrope"]["files"]] == ["Manrope-VariableFont.ttf"]
    assert families["DM Sans"]["licence_file"] == "DMSans-OFL.txt"
    assert families["Manrope"]["licence_file"] == "Manrope-OFL.txt"
    assert [f["file"] for f in families["Inter"]["files"]] == [
        "Inter-VariableFont.ttf", "Inter-Italic-VariableFont.ttf"]
    assert [f["file"] for f in families["Fraunces"]["files"]] == [
        "Fraunces-VariableFont.ttf", "Fraunces-Italic-VariableFont.ttf"]

# ------------------------------------------------------ app.name and User-Agents (task 10.5)


def test_app_name_defaults_to_luim() -> None:
    assert _load().app.name == "LUIM"


def test_app_name_is_nfc_normalised_and_trimmed() -> None:
    assert _load({"app": {"name": "  Cafe\u0301  "}}).app.name == "Caf\u00e9"


def test_app_name_accepts_forty_code_points() -> None:
    assert _load({"app": {"name": "x" * 40}}).app.name == "x" * 40


@pytest.mark.parametrize("value", ["", "   ", "x" * 41, "Bad\x07Name", "Tab\tName", 42])
def test_app_name_rejects_bad_length_or_control_characters(value: object) -> None:
    assert "app.name" in _rejected({"app": {"name": value}})


def test_auth_user_agent_uses_app_name_with_hyphens() -> None:
    from ddi_ai.accounts.breach import auth_user_agent

    assert auth_user_agent("LUIM") == "LUIM-Auth-Service"
    assert auth_user_agent("Acme Learn") == "Acme-Learn-Auth-Service"


def test_research_contact_falls_back_to_public_base_url() -> None:
    from ddi_ai.research.search import research_contact, research_user_agent_for

    base = _load({"app": {"public_base_url": "https://learn.example.com"}})
    assert research_contact(base) == "https://learn.example.com"
    assert research_user_agent_for(base).startswith("LUIM/0.1 (+https://learn.example.com; ")
    assert research_contact(_load()) is None
