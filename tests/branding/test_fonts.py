"""Task 1.2: font manifest loader, Allowed_Font_List check, font file lookup and CSS stacks.

Most tests build a manifest in ``tmp_path`` with placeholder font files, because the check only
needs the files to exist and be readable. The two ``test_repository_*`` tests read the real
``assets/fonts`` folder: they fail, naming the missing files, until the operator adds DM Sans
and Manrope and renames the Fraunces and Inter files (checkpoint 6, steps 2 and 3).
"""

from __future__ import annotations

import copy
import json
import logging
from pathlib import Path

import pytest

from ddi_ai.branding import fonts
from ddi_ai.branding.fonts import FontManifestError, MissingFontError
from ddi_ai.config.loader import load_config

REPO = Path(__file__).resolve().parents[2]

SAMPLE = {
    "version": 1,
    "families": [
        {"family": "DM Sans", "system": False, "generic_fallback": "sans-serif", "fallbacks": ["Arial"],
         "licence_file": "DMSans-OFL.txt", "upstream_commit": "TO-BE-SET-BY-OPERATOR",
         "files": [{"file": "DMSans-VariableFont.ttf", "style": "normal", "weight": [100, 1000]}]},
        {"family": "Fraunces", "system": False, "generic_fallback": "serif", "fallbacks": ["Georgia"],
         "licence_file": "Fraunces-OFL.txt", "upstream_commit": None,
         "files": [{"file": "Fraunces-VariableFont.ttf", "style": "normal", "weight": [100, 900]},
                   {"file": "Fraunces-Italic-VariableFont.ttf", "style": "italic", "weight": [100, 900]}]},
        {"family": "Georgia", "system": True, "generic_fallback": "serif", "fallbacks": []},
        {"family": "Arial", "system": True, "generic_fallback": "sans-serif", "fallbacks": []},
    ],
}
ALLOWED = ["DM Sans", "Fraunces", "Georgia", "Arial"]


def _write(root: Path, data: object, *, files: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / "fonts.json"
    path.write_text(json.dumps(data), "utf-8")
    if files and isinstance(data, dict):
        for family in data.get("families", []):
            for item in family.get("files", []):
                (root / item["file"]).write_bytes(b"\x00\x01\x00\x00placeholder")
    return path


def _manifest(tmp_path: Path, data: object = SAMPLE, *, files: bool = True) -> fonts.FontManifest:
    return fonts.load_font_manifest(_write(tmp_path, data, files=files))


def _variant(**changes: object) -> dict:
    """SAMPLE with the first family's keys changed (``None`` removes a key)."""
    data = copy.deepcopy(SAMPLE)
    for key, value in changes.items():
        if value is None:
            data["families"][0].pop(key, None)
        else:
            data["families"][0][key] = value
    return data


# ----------------------------------------------------------------- loader


def test_loader_reads_families(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    assert list(manifest.families) == ALLOWED
    dm = manifest.family("DM Sans")
    assert dm is not None and not dm.system
    assert dm.files == (fonts.FontFile("DMSans-VariableFont.ttf", "normal", (100, 1000)),)
    assert dm.licence_file == "DMSans-OFL.txt"
    assert dm.upstream_commit == "TO-BE-SET-BY-OPERATOR"
    georgia = manifest.family("Georgia")
    assert georgia is not None and georgia.system and georgia.files == ()
    assert manifest.directory == tmp_path
    assert manifest.family("Comic Sans") is None


def test_repository_manifest_loads_and_covers_the_allowed_fonts() -> None:
    manifest = fonts.load_font_manifest(fonts.DEFAULT_MANIFEST_PATH)
    allowed = load_config("test", env={}).branding.allowed_fonts
    assert set(manifest.families) == set(allowed)
    assert fonts.default_manifest().families.keys() == manifest.families.keys()


def test_missing_file_is_reported_with_its_path(tmp_path: Path) -> None:
    with pytest.raises(FontManifestError) as info:
        fonts.load_font_manifest(tmp_path / "nope.json")
    assert info.value.path == str(tmp_path / "nope.json")
    assert "file not found" in str(info.value)


def test_invalid_json_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "fonts.json"
    path.write_text("{not json", "utf-8")
    with pytest.raises(FontManifestError, match="not valid JSON"):
        fonts.load_font_manifest(path)


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        ([], "top level"),
        ({**SAMPLE, "version": 2}, "version"),
        ({"version": 1, "families": []}, "families"),
        (_variant(family=""), "family must be"),
        (_variant(family=" DM Sans"), "family must be"),
        (_variant(system="no"), "system"),
        (_variant(generic_fallback="monospace"), "generic_fallback"),
        (_variant(fallbacks="Arial"), "fallbacks"),
        (_variant(upstream_commit=7), "upstream_commit"),
        (_variant(files=[]), "at least one file"),
        (_variant(files=None), "at least one file"),
        (_variant(licence_file=None), "licence_file"),
        (_variant(licence_file="../OFL.txt"), "licence_file"),
        (_variant(files=[{"file": "../evil.ttf", "style": "normal", "weight": [100, 900]}]), "plain .ttf"),
        (_variant(files=[{"file": "sub/a.ttf", "style": "normal", "weight": [100, 900]}]), "plain .ttf"),
        (_variant(files=[{"file": "a.woff2", "style": "normal", "weight": [100, 900]}]), "plain .ttf"),
        (_variant(files=[{"file": "a.ttf", "style": "oblique", "weight": [100, 900]}]), "style"),
        (_variant(files=[{"file": "a.ttf", "style": "normal", "weight": [900, 100]}]), "weight"),
        (_variant(files=[{"file": "a.ttf", "style": "normal", "weight": [0, 900]}]), "weight"),
        (_variant(files=[{"file": "a.ttf", "style": "normal", "weight": [100, 1001]}]), "weight"),
        (_variant(files=[{"file": "a.ttf", "style": "normal", "weight": [True, 900]}]), "weight"),
        (_variant(files=[{"file": "a.ttf", "style": "normal", "weight": [100]}]), "weight"),
        (_variant(files=[{"file": "a.ttf", "style": "italic", "weight": [100, 900]}]), "normal-style"),
        (_variant(files=[{"file": "a.ttf", "style": "normal", "weight": [100, 900]},
                         {"file": "b.ttf", "style": "normal", "weight": [100, 900]}]), "one file per style"),
        ({**SAMPLE, "families": [*SAMPLE["families"], {**SAMPLE["families"][2], "family": "georgia"}]},
         "more than once"),
        ({**SAMPLE, "families": [{**SAMPLE["families"][2], "files": [
            {"file": "g.ttf", "style": "normal", "weight": [400, 400]}]}]}, "system family lists no files"),
    ],
)
def test_loader_rejects_invalid_manifests(tmp_path: Path, data: object, reason: str) -> None:
    with pytest.raises(FontManifestError) as info:
        _manifest(tmp_path, data, files=False)
    assert reason in info.value.reason
    assert str(tmp_path / "fonts.json") in str(info.value)


# ---------------------------------------------------- Allowed_Font_List check


def test_check_passes_when_every_self_hosted_file_exists(tmp_path: Path) -> None:
    fonts.check_allowed_fonts(ALLOWED, _manifest(tmp_path))


def test_check_names_a_family_without_font_files(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    manifest = _manifest(tmp_path)
    (tmp_path / "DMSans-VariableFont.ttf").unlink()
    with caplog.at_level(logging.ERROR, logger=fonts.__name__), pytest.raises(MissingFontError) as info:
        fonts.check_allowed_fonts(ALLOWED, manifest)
    assert info.value.families == ("DM Sans",)
    assert "DMSans-VariableFont.ttf" in info.value.problems["DM Sans"]
    assert "DM Sans" in str(info.value)
    assert any("DM Sans" in record.getMessage() for record in caplog.records)  # Req 31.9: logged


def test_check_requires_every_listed_style(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    (tmp_path / "Fraunces-Italic-VariableFont.ttf").unlink()
    with pytest.raises(MissingFontError) as info:
        fonts.check_allowed_fonts(ALLOWED, manifest)
    assert info.value.families == ("Fraunces",)


def test_check_reports_every_failing_family(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path, files=False)
    with pytest.raises(MissingFontError) as info:
        fonts.check_allowed_fonts([*ALLOWED, "Comic Sans"], manifest)
    assert info.value.families == ("DM Sans", "Fraunces", "Comic Sans")
    assert "not listed" in info.value.problems["Comic Sans"]


def test_check_ignores_system_families_and_unlisted_manifest_entries(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path, files=False)
    fonts.check_allowed_fonts(["Georgia", "Arial"], manifest)  # system fonts need no file
    fonts.check_allowed_fonts([], manifest)


def test_check_rejects_a_directory_in_place_of_a_font(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path, files=False)
    (tmp_path / "DMSans-VariableFont.ttf").mkdir()
    with pytest.raises(MissingFontError):
        fonts.check_allowed_fonts(["DM Sans"], manifest)


# ----------------------------------------------------------- font_file


def test_font_file_returns_the_file_for_each_style(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    assert manifest.font_file("Fraunces") == tmp_path / "Fraunces-VariableFont.ttf"
    assert manifest.font_file("Fraunces", "italic") == tmp_path / "Fraunces-Italic-VariableFont.ttf"
    # No italic file: the upright file is used (the renderer cannot synthesise a missing file).
    assert manifest.font_file("DM Sans", "italic") == tmp_path / "DMSans-VariableFont.ttf"
    assert fonts.font_file("DM Sans", manifest=manifest) == tmp_path / "DMSans-VariableFont.ttf"


def test_font_file_is_none_for_system_unknown_and_missing(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    assert manifest.font_file("Georgia") is None
    assert manifest.font_file("Comic Sans") is None
    (tmp_path / "DMSans-VariableFont.ttf").unlink()
    assert manifest.font_file("DM Sans") is None  # Req 27.12: caller uses the Default font


def test_font_file_rejects_unknown_roles(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        _manifest(tmp_path).font_file("DM Sans", "bold")  # type: ignore[arg-type]


# ----------------------------------------------------------- CSS stacks


def test_css_stacks_end_with_a_generic_family(tmp_path: Path) -> None:
    manifest = _manifest(tmp_path)
    assert manifest.css_stack("DM Sans") == '"DM Sans", "Arial", sans-serif'
    assert manifest.css_stack("Fraunces") == '"Fraunces", "Georgia", serif'
    assert manifest.css_stack("Georgia") == '"Georgia", serif'
    assert manifest.fallback_stack("Arial") == ("Arial", "sans-serif")
    assert fonts.css_font_stack("Arial", manifest) == '"Arial", sans-serif'


def test_css_stack_has_no_repeats_and_escapes_quotes(tmp_path: Path) -> None:
    data = _variant(family='My "Font"\\', fallbacks=['My "Font"\\', "Arial", "sans-serif"])
    manifest = _manifest(tmp_path, data)
    assert manifest.css_stack('My "Font"\\') == '"My \\"Font\\"\\\\", "Arial", sans-serif'


def test_css_stack_of_unknown_family_raises(tmp_path: Path) -> None:
    with pytest.raises(KeyError):
        _manifest(tmp_path).css_stack("Comic Sans")


def test_repository_stacks_end_with_serif_or_sans_serif() -> None:
    manifest = fonts.load_font_manifest(fonts.DEFAULT_MANIFEST_PATH)
    for family in manifest.families:
        assert manifest.css_stack(family).rsplit(", ", 1)[-1] in ("serif", "sans-serif"), family


# ------------------------------------------------- repository font files


def test_repository_fonts_are_present_for_every_allowed_family() -> None:
    """Req 31.9. Fails, naming each file, until checkpoint 6 steps 2 and 3 are done."""
    manifest = fonts.load_font_manifest(fonts.DEFAULT_MANIFEST_PATH)
    allowed = load_config("test", env={}).branding.allowed_fonts
    assert fonts.font_problems(allowed, manifest) == {}


def test_repository_licence_files_are_present() -> None:
    """Req 31.1: the licence text of each self-hosted family is in the repository."""
    manifest = fonts.load_font_manifest(fonts.DEFAULT_MANIFEST_PATH)
    missing = [
        str(manifest.path_of(entry.licence_file))
        for entry in manifest.families.values()
        if not entry.system and not manifest.path_of(entry.licence_file or "").is_file()
    ]
    assert missing == []
