"""Task 7.15: the test Org_Branding used by the end-to-end accessibility suite (Req 33.6).

``frontend/e2e/fixtures/org-branding.json`` is the Org submission that ``luim.a11y.spec.ts`` applies
under the second branding. These tests check it against the server validator (``validate_submission``
at Org level), so the suite never tests a branding the server would refuse. They also check the
differences the requirement names: the Product_Name, all seven Theme_Tokens and all three fonts must
differ from Default_Branding.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ddi_ai.branding import fields as f
from ddi_ai.branding.validate import LEVEL_ORG, ValidationContext, validate_submission
from ddi_ai.config.schema import BrandingSection

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "frontend" / "e2e" / "fixtures" / "org-branding.json"
DEFAULT_FILE = REPO / "config" / "branding" / "default.json"
ICON_SET_FILE = REPO / "config" / "branding" / "icon_set.json"

FONTS = BrandingSection().allowed_fonts
GLYPHS = tuple(json.loads(ICON_SET_FILE.read_text("utf-8"))["glyphs"])
DIFFERING_FIELDS = ("product_name", *f.THEME_TOKENS, "font_body", "font_heading", "font_wordmark")


def _fixture_fields() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text("utf-8"))["fields"]


def _default_document() -> dict[str, Any]:
    doc = json.loads(DEFAULT_FILE.read_text("utf-8"))
    return {**doc["fields"], "locked_fields": doc["locked_fields"]}


def _validate(fields: dict[str, Any]):  # type: ignore[no-untyped-def]
    ctx = ValidationContext(default=_default_document(), allowed_fonts=FONTS, allowed_glyphs=GLYPHS)
    return validate_submission(LEVEL_ORG, fields, ctx)


def test_fixture_holds_only_branding_fields() -> None:
    assert set(_fixture_fields()) <= set(f.VALUE_FIELDS)


def test_fixture_passes_the_server_validator_and_contrast_check() -> None:
    result = _validate(_fixture_fields())
    assert result.problems == (), [problem.to_dict() for problem in result.problems]
    assert result.pairs == (), [pair.to_dict() for pair in result.pairs]
    assert result.ok


def test_fixture_differs_from_default_in_every_named_field() -> None:
    default = _default_document()
    fixture = _fixture_fields()
    assert set(DIFFERING_FIELDS) <= set(fixture), "the fixture must set every field the suite relies on"
    unchanged = [name for name in DIFFERING_FIELDS if fixture[name] == default[name]]
    assert unchanged == [], f"fixture values equal Default_Branding: {unchanged}"


def test_validator_rejects_a_low_contrast_variant() -> None:
    """The check can fail: text the colour of the background breaks the text pair."""
    fields = {**_fixture_fields(), "text": _fixture_fields()["background"]}
    result = _validate(fields)
    assert not result.ok
    assert any(pair.foreground == "text" and pair.background == "background" for pair in result.pairs)
