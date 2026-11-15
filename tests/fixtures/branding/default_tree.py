"""A test Default_Branding tree on disk (task 2.3).

:func:`write_default_branding_tree` writes, under a directory such as ``tmp_path``:

    <root>/config/branding/default.json      the committed Default_Branding values, with
                                             icon_owner filled in when it is still empty
    <root>/<logo path>                       a synthetic Logo (opaque starfield by default)
    <root>/<brand_mark / hero_art path>      a synthetic Brand_Mark
    <root>/assets/fonts/fonts.json           the committed font manifest, with a placeholder
                                             for every font and licence file it names

The image paths are the ones the document names (``design/luim/assets/logo.png`` and
``design/luim/assets/brand.png`` for the committed file), so the tree has the repository layout
and ``<root>`` is the asset root. ``tests/conftest.py`` points the configured Default_Branding at
such a tree for every test, so no test depends on the real ``logo.png`` or on the operator's
``icon_owner``.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.fixtures.branding.logos import animated_gif_logo, brand_mark, png_bytes, starfield_logo

REPO = Path(__file__).resolve().parents[3]
REAL_DEFAULT_FILE = REPO / "config" / "branding" / "default.json"
DEFAULT_FILE_REL = "config/branding/default.json"
REAL_FONT_MANIFEST = REPO / "assets" / "fonts" / "fonts.json"
FONT_MANIFEST_REL = "assets/fonts/fonts.json"
# Stand-in bytes for the font and licence files of the test manifest. The startup check
# (Req 31.9) only needs a readable file; nothing renders with the test manifest.
PLACEHOLDER_FONT = b"test font placeholder: not a real TTF\n"

# Same value as tests/branding/strategies.py ICON_OWNER.
TEST_ICON_OWNER = "Test Owner"

IMAGE_FIELDS: tuple[str, ...] = ("logo", "brand_mark", "hero_art")


@dataclass(frozen=True, slots=True)
class DefaultBrandingTree:
    root: Path
    default_file: Path
    asset_root: Path
    document: Mapping[str, Any]
    font_manifest: Path | None = None

    def image(self, field: str) -> Path:
        """Absolute path of the image ``field`` names."""
        return self.asset_root / self.document["fields"][field]["file"]


def real_document() -> dict[str, Any]:
    """The committed ``config/branding/default.json``, decoded."""
    return json.loads(REAL_DEFAULT_FILE.read_text("utf-8"))


def document_for_tests(*, icon_owner: str = TEST_ICON_OWNER) -> dict[str, Any]:
    """The committed document with ``icon_owner`` set when it is still empty.

    (Not named ``test_*``, so pytest never collects it from a module that imports it.)
    """
    doc = real_document()
    if not doc["fields"].get("icon_owner"):
        doc["fields"]["icon_owner"] = icon_owner
    return doc


def write_document(path: Path, document: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def write_test_font_manifest(root: Path) -> Path:
    """Write ``<root>/assets/fonts/fonts.json`` with a placeholder for every file it names.

    The manifest is the committed one, so its families match ``branding.allowed_fonts``; each
    self-hosted font file and licence file is a small placeholder. Startup checks then pass
    before the operator has downloaded DM Sans and Manrope (task 6), and no test depends on
    the real font files.
    """
    manifest = json.loads(REAL_FONT_MANIFEST.read_text("utf-8"))
    path = root / FONT_MANIFEST_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    for family in manifest.get("families", []):
        names = [entry.get("file") for entry in family.get("files") or []]
        names.append(family.get("licence_file"))
        for name in names:
            if isinstance(name, str) and name and "/" not in name and "\\" not in name:
                (path.parent / name).write_bytes(PLACEHOLDER_FONT)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def write_default_branding_tree(
    root: Path,
    *,
    document: Mapping[str, Any] | None = None,
    logo: bytes | None = None,
    mark: bytes | None = None,
) -> DefaultBrandingTree:
    """Write a valid Default_Branding tree under ``root`` and return its paths.

    ``document`` replaces the default test document; ``logo`` and ``mark`` replace the image
    bytes (PNG of :func:`starfield_logo` and :func:`brand_mark` by default). Image fields that do
    not hold ``{"file": "<path>"}`` are left without a file, so callers can build broken trees.
    """
    doc = copy.deepcopy(dict(document)) if document is not None else document_for_tests()
    root.mkdir(parents=True, exist_ok=True)
    logo_data = logo if logo is not None else png_bytes(starfield_logo())
    mark_data = mark if mark is not None else png_bytes(brand_mark())
    fields = doc.get("fields") or {}
    written: set[str] = set()
    for name in IMAGE_FIELDS:
        ref = fields.get(name)
        if not isinstance(ref, Mapping) or not isinstance(ref.get("file"), str):
            continue
        rel = ref["file"]
        if rel in written:
            continue
        target = root / rel
        if root.resolve() not in target.resolve().parents:
            continue  # never write outside the tree
        target.parent.mkdir(parents=True, exist_ok=True)
        if name == "logo" and logo is None and rel.lower().endswith(".gif"):
            target.write_bytes(animated_gif_logo())  # the committed logo path is an animated GIF
        else:
            target.write_bytes(logo_data if name == "logo" else mark_data)
        written.add(rel)
    default_file = write_document(root / DEFAULT_FILE_REL, doc)
    font_manifest = write_test_font_manifest(root)
    return DefaultBrandingTree(
        root=root, default_file=default_file, asset_root=root, document=doc, font_manifest=font_manifest
    )


__all__ = [
    "DEFAULT_FILE_REL",
    "FONT_MANIFEST_REL",
    "IMAGE_FIELDS",
    "REAL_DEFAULT_FILE",
    "REAL_FONT_MANIFEST",
    "TEST_ICON_OWNER",
    "DefaultBrandingTree",
    "document_for_tests",
    "real_document",
    "write_default_branding_tree",
    "write_document",
    "write_test_font_manifest",
]
