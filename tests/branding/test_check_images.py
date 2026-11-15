"""Example tests for the CI image check, the configured loader and the test fixtures (task 2.3).

The loader properties and the real-file tests are in ``test_defaults_property.py`` and
``test_defaults.py`` (task 2.4). Every tree here is generated in ``tmp_path``.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from PIL import Image

from ddi_ai.branding import defaults
from ddi_ai.branding.assets import logo_facts
from ddi_ai.branding.check_images import EXIT_FAILED, EXIT_OK, EXIT_UNREADABLE, run
from ddi_ai.branding.defaults import DefaultBrandingError, load_configured_default_branding, load_default_branding
from ddi_ai.config.schema import BrandingSection
from tests.fixtures.branding.default_tree import (
    document_for_tests,
    write_default_branding_tree,
)
from tests.fixtures.branding.logos import OPAQUE, SYNTHETIC_LOGOS, png_bytes

LOGO = "design/luim/assets/Luim-moving-logo.gif"  # the committed Default logo (animated GIF)
LOGO_PNG = "design/luim/assets/logo.png"  # a PNG logo, for the PNG rules


def _png_logo_document() -> dict:
    doc = document_for_tests()
    doc["fields"]["logo"] = {"file": LOGO_PNG}
    return doc


def _check(tree_root: Path, default_file: str = "config/branding/default.json") -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = run(default_file, ".", max_bytes=2_097_152, max_px=4096, out=out, err=err, base=tree_root)
    return code, out.getvalue(), err.getvalue()


def test_valid_tree_passes(tmp_path: Path) -> None:
    write_default_branding_tree(tmp_path)
    code, out, _err = _check(tmp_path)
    assert code == EXIT_OK
    assert "OK" in out


def test_missing_logo_names_path_and_check(tmp_path: Path) -> None:
    tree = write_default_branding_tree(tmp_path)
    tree.image("logo").unlink()
    code, out, _err = _check(tmp_path)
    assert code == EXIT_FAILED
    assert out.splitlines() == [f"{LOGO}: exists: file not found"]


@pytest.mark.parametrize(
    ("data", "line"),
    [
        (png_bytes(Image.new("RGB", (5000, 10))), f"{LOGO_PNG}: dimensions: 5000x10 exceeds 4096 px"),
        (png_bytes(Image.new("RGB", (8, 8))) + b"<script>", f"{LOGO_PNG}: trailing_data: has data after the end of the image"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", f"{LOGO_PNG}: format: not a PNG, JPEG, WebP or GIF image (checked by content, not by name)"),
    ],
    ids=["dimensions", "trailing", "svg-named-png"],
)
def test_bad_logo_fails_with_the_check(tmp_path: Path, data: bytes, line: str) -> None:
    write_default_branding_tree(tmp_path, document=_png_logo_document(), logo=data)
    code, out, _err = _check(tmp_path)
    assert code == EXIT_FAILED
    assert line in out.splitlines()


def test_unreadable_default_file_exits_2(tmp_path: Path) -> None:
    code, _out, err = _check(tmp_path)
    assert code == EXIT_UNREADABLE
    assert err.startswith("config/branding/default.json: read: file not found")

    target = tmp_path / "config" / "branding" / "default.json"
    target.parent.mkdir(parents=True)
    target.write_text("{not json", "utf-8")
    code, _out, err = _check(tmp_path)
    assert code == EXIT_UNREADABLE
    assert "not valid JSON" in err


def test_empty_icon_owner_is_reported_by_name(tmp_path: Path) -> None:
    doc = document_for_tests()
    doc["fields"]["icon_owner"] = ""
    tree = write_default_branding_tree(tmp_path, document=doc)
    with pytest.raises(DefaultBrandingError) as info:
        load_default_branding(tree.default_file, tree.asset_root)
    assert info.value.field == "icon_owner"
    assert info.value.path == str(tree.default_file)
    assert "(field icon_owner)" in str(info.value)


def test_missing_logo_error_names_the_image(tmp_path: Path) -> None:
    tree = write_default_branding_tree(tmp_path)
    tree.image("logo").unlink()
    with pytest.raises(DefaultBrandingError) as info:
        load_default_branding(tree.default_file, tree.asset_root)
    err = info.value
    assert (err.path, err.field, err.reason) == (LOGO, "logo", "file not found")
    assert str(err).startswith(f"Default_Branding invalid: {LOGO} (field logo): file not found")


def test_configured_loader_uses_the_test_tree(default_branding_tree) -> None:
    loaded = load_configured_default_branding(BrandingSection())
    written = json.loads(default_branding_tree.default_file.read_text("utf-8"))
    assert loaded.path == default_branding_tree.default_file
    assert loaded.value("icon_owner") == written["fields"]["icon_owner"]
    assert loaded.logo_opaque is True  # the starfield Logo
    assert loaded.default_version == defaults.default_version_of(default_branding_tree.default_file.read_bytes())
    assert written["schema_version"] == 1


@pytest.mark.parametrize("name", sorted(SYNTHETIC_LOGOS))
def test_synthetic_logo_opaque_flags(name: str) -> None:
    rep, opaque = logo_facts(SYNTHETIC_LOGOS[name]())
    assert opaque is OPAQUE[name]
    assert rep.startswith("#") and len(rep) == 7
