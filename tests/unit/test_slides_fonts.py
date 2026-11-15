"""Brand font lookup (glob, variable fonts) and once-per-process fallback warnings."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from ddi_ai.video_pipeline import slides
from ddi_ai.video_pipeline.slides import find_fonts


def test_variable_google_fonts_are_found_by_glob(tmp_path: Path) -> None:
    # Bracket-free names of the vendored variable fonts, as listed in assets/fonts/fonts.json.
    for name in ("Fraunces-VariableFont.ttf", "Fraunces-Italic-VariableFont.ttf",
                 "Inter-VariableFont.ttf", "Inter-Italic-VariableFont.ttf"):
        (tmp_path / name).write_bytes(b"not a real font; lookup only")
    fonts = find_fonts(tmp_path)
    assert fonts.heading == tmp_path / "Fraunces-VariableFont.ttf"  # upright preferred over italic
    assert fonts.body == tmp_path / "Inter-VariableFont.ttf"
    assert not any("Fraunces" in w or "Inter" in w for w in fonts.warnings)


def test_missing_font_warning_logged_once_per_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(slides, "_FONTSET_CACHE", {})
    monkeypatch.setattr(slides, "_LOGGED_FONT_WARNINGS", set())
    caplog.set_level(logging.WARNING, logger=slides.__name__)

    first = find_fonts(tmp_path)  # empty dir: Fraunces and Inter both missing
    slides._FONTSET_CACHE.clear()  # force a fresh lookup, as a new FontSet would
    second = find_fonts(tmp_path)

    assert any("Fraunces not found" in w for w in first.warnings)
    assert first.warnings == second.warnings  # still reported on the FontSet
    logged = [r.getMessage() for r in caplog.records if "not found under" in r.getMessage()]
    assert sorted(logged) == sorted(set(logged))  # no duplicates
    assert sum("Fraunces not found" in m for m in logged) == 1
    assert sum("Inter not found" in m for m in logged) == 1
