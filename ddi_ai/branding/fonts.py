"""Font manifest (``assets/fonts/fonts.json``): loader, startup check, file lookup, CSS stacks.

The manifest lists each Allowed_Font_List family with its TTF files (style and weight range),
licence file and fallback families. The browser ``@font-face`` sheet, the startup check
(Req 31.9) and the renderer (Req 27.10) all use it, so the dashboard and Pillow draw a family
from the same file.

- ``load_font_manifest(path)`` parses and checks the file and raises ``FontManifestError``.
- ``check_allowed_fonts(allowed, manifest)`` raises ``MissingFontError`` naming every allowed
  family that is not in the manifest or, for a non-system family, has a font file missing on
  disk. Each family is also logged. ``create_app`` and worker start call it (Req 31.9).
- ``font_file(family, role)`` gives the TTF path for a style (``"normal"`` or ``"italic"``), or
  ``None`` for a system family, an unknown family or an unreadable file, so the renderer can
  use the Default_Branding font of the same role instead (Req 27.12).
- ``css_font_stack(family)`` gives the CSS ``font-family`` value: the family, its fallbacks and
  a generic ``serif`` or ``sans-serif`` (Req 31.8).

File names in the manifest are plain names inside the manifest's directory.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from ddi_ai.branding.text import has_control_chars

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MANIFEST_PATH = REPO_ROOT / "assets" / "fonts" / "fonts.json"

MANIFEST_VERSION = 1
GENERIC_FAMILIES = ("serif", "sans-serif")
STYLES = ("normal", "italic")
FONT_EXTENSIONS = (".ttf",)  # Pillow reads TTF reliably (design decision 6)
MAX_WEIGHT = 1000

FontStyle = Literal["normal", "italic"]


class FontManifestError(ValueError):
    """The manifest cannot be read or breaks a rule. ``path`` names the file."""

    def __init__(self, path: Path | str, reason: str) -> None:
        self.path = str(path)
        self.reason = reason
        super().__init__(f"font manifest invalid: {self.path}: {reason}")


class MissingFontError(RuntimeError):
    """Allowed_Font_List families without a usable self-hosted font (Req 31.9)."""

    def __init__(self, problems: Mapping[str, str]) -> None:
        self.problems = dict(problems)
        self.families = tuple(self.problems)
        detail = "; ".join(f"{family}: {reason}" for family, reason in self.problems.items())
        super().__init__(f"Allowed_Font_List check failed: {detail}")


@dataclass(frozen=True, slots=True)
class FontFile:
    file: str
    style: FontStyle
    weight: tuple[int, int]


@dataclass(frozen=True, slots=True)
class FontFamily:
    family: str
    system: bool
    generic_fallback: str
    fallbacks: tuple[str, ...] = ()
    licence_file: str | None = None
    upstream_commit: str | None = None
    files: tuple[FontFile, ...] = ()

    def file_for(self, style: FontStyle) -> FontFile | None:
        return next((f for f in self.files if f.style == style), None)


@dataclass(frozen=True, slots=True)
class FontManifest:
    path: Path
    families: Mapping[str, FontFamily]

    @property
    def directory(self) -> Path:
        return self.path.parent

    def family(self, name: str) -> FontFamily | None:
        return self.families.get(name)

    def path_of(self, file: str) -> Path:
        return self.directory / file

    def font_file(self, family: str, role: FontStyle = "normal") -> Path | None:
        """TTF path of ``family`` in style ``role``; italic falls back to the upright file.

        ``None`` for an unknown or system family, or when the file is missing or unreadable.
        """
        if role not in STYLES:
            raise ValueError(f"font role must be one of {STYLES}, got {role!r}")
        entry = self.families.get(family)
        if entry is None or entry.system:
            return None
        chosen = entry.file_for(role) or entry.file_for("normal")
        if chosen is None:
            return None
        path = self.path_of(chosen.file)
        return path if _readable(path) else None

    def fallback_stack(self, family: str) -> tuple[str, ...]:
        """``family``, its fallbacks, then its generic family, without repeats."""
        entry = self.families[family]
        stack: list[str] = []
        for name in (entry.family, *entry.fallbacks, entry.generic_fallback):
            if name not in stack:
                stack.append(name)
        return tuple(stack)

    def css_stack(self, family: str) -> str:
        """CSS ``font-family`` value, e.g. ``"DM Sans", "Arial", sans-serif``."""
        return ", ".join(
            name if name in GENERIC_FAMILIES else _css_string(name)
            for name in self.fallback_stack(family)
        )


def _readable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.R_OK)


def _css_string(name: str) -> str:
    escaped = name.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


# ------------------------------------------------------------------ loading


def _plain_file_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and value not in ("", ".", "..")
        and "/" not in value
        and "\\" not in value
        and not value.startswith(".")
        and not has_control_chars(value)
    )


def _family_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and value != ""
        and value == value.strip()
        and not has_control_chars(value)
    )


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_file(path: Path, family: str, raw: object) -> FontFile:
    if not isinstance(raw, dict):
        raise FontManifestError(path, f"{family}: each files entry must be an object")
    file = raw.get("file")
    if not _plain_file_name(file) or not str(file).lower().endswith(FONT_EXTENSIONS):
        raise FontManifestError(path, f"{family}: file must be a plain .ttf file name, got {file!r}")
    style = raw.get("style")
    if style not in STYLES:
        raise FontManifestError(path, f"{family}: {file}: style must be one of {STYLES}")
    weight = raw.get("weight")
    if (
        not isinstance(weight, list)
        or len(weight) != 2
        or not all(_is_int(w) for w in weight)
        or not 1 <= weight[0] <= weight[1] <= MAX_WEIGHT
    ):
        raise FontManifestError(path, f"{family}: {file}: weight must be [low, high] within 1-{MAX_WEIGHT}")
    return FontFile(file=file, style=style, weight=(weight[0], weight[1]))


def _parse_family(path: Path, raw: object) -> FontFamily:
    if not isinstance(raw, dict):
        raise FontManifestError(path, "each families entry must be an object")
    name = raw.get("family")
    if not _family_name(name):
        raise FontManifestError(path, f"family must be a non-empty name, got {name!r}")
    system = raw.get("system")
    if not isinstance(system, bool):
        raise FontManifestError(path, f"{name}: system must be true or false")
    generic = raw.get("generic_fallback")
    if generic not in GENERIC_FAMILIES:
        raise FontManifestError(path, f"{name}: generic_fallback must be one of {GENERIC_FAMILIES}")
    fallbacks = raw.get("fallbacks", [])
    if not isinstance(fallbacks, list) or not all(_family_name(f) for f in fallbacks):
        raise FontManifestError(path, f"{name}: fallbacks must be a list of family names")
    commit = raw.get("upstream_commit")
    if commit is not None and not isinstance(commit, str):
        raise FontManifestError(path, f"{name}: upstream_commit must be a string or null")

    raw_files = raw.get("files") or []
    if not isinstance(raw_files, list):
        raise FontManifestError(path, f"{name}: files must be a list")
    if system:
        if raw_files:
            raise FontManifestError(path, f"{name}: a system family lists no files")
        return FontFamily(name, True, generic, tuple(fallbacks), None, commit, ())

    if not raw_files:
        raise FontManifestError(path, f"{name}: a self-hosted family needs at least one file")
    files = tuple(_parse_file(path, name, item) for item in raw_files)
    styles = [f.style for f in files]
    if len(set(styles)) != len(styles):
        raise FontManifestError(path, f"{name}: at most one file per style")
    if "normal" not in styles:
        raise FontManifestError(path, f"{name}: a self-hosted family needs a normal-style file")
    licence = raw.get("licence_file")
    if not _plain_file_name(licence):
        raise FontManifestError(path, f"{name}: licence_file must be a plain file name")
    return FontFamily(name, False, generic, tuple(fallbacks), licence, commit, files)


def parse_font_manifest(data: Any, path: Path | str = DEFAULT_MANIFEST_PATH) -> FontManifest:
    """Check already-decoded manifest JSON. ``path`` anchors the file names."""
    path = Path(path)
    if not isinstance(data, dict):
        raise FontManifestError(path, "top level must be an object")
    if data.get("version") != MANIFEST_VERSION:
        raise FontManifestError(path, f"version must be {MANIFEST_VERSION}")
    raw_families = data.get("families")
    if not isinstance(raw_families, list) or not raw_families:
        raise FontManifestError(path, "families must be a non-empty list")
    families: dict[str, FontFamily] = {}
    for raw in raw_families:
        entry = _parse_family(path, raw)
        if entry.family.casefold() in {name.casefold() for name in families}:
            raise FontManifestError(path, f"family {entry.family!r} is listed more than once")
        families[entry.family] = entry
    return FontManifest(path=path, families=MappingProxyType(families))


def load_font_manifest(path: Path | str = DEFAULT_MANIFEST_PATH) -> FontManifest:
    """Read and check the manifest at ``path``."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FontManifestError(path, "file not found") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise FontManifestError(path, f"cannot be read ({type(exc).__name__})") from None
    except json.JSONDecodeError as exc:
        raise FontManifestError(path, f"not valid JSON (line {exc.lineno})") from None
    return parse_font_manifest(data, path)


def configured_manifest_path(config_or_section: Any) -> Path:
    """``branding.font_manifest`` of an ``AppConfig`` or ``BrandingSection``, resolved.

    A relative path is taken from the repository root (``/app`` in images).
    ``tests/conftest.py`` replaces this function to point every test at a generated manifest,
    so the test suite does not depend on the operator's font downloads.
    """
    section = getattr(config_or_section, "branding", config_or_section)
    path = Path(section.font_manifest)
    return path if path.is_absolute() else REPO_ROOT / path


def check_configured_fonts(config_or_section: Any) -> FontManifest:
    """Startup check (Req 31.9): every ``branding.allowed_fonts`` family has a usable font.

    Loads the configured manifest and runs :func:`check_allowed_fonts`. Raises
    :class:`FontManifestError` or :class:`MissingFontError`; returns the manifest.
    """
    section = getattr(config_or_section, "branding", config_or_section)
    manifest = load_font_manifest(configured_manifest_path(section))
    check_allowed_fonts(section.allowed_fonts, manifest)
    return manifest


@lru_cache(maxsize=1)
def default_manifest() -> FontManifest:
    """The repository manifest, loaded once per process."""
    return load_font_manifest(DEFAULT_MANIFEST_PATH)


# ------------------------------------------------------------ startup check


def font_problems(allowed: Iterable[str], manifest: FontManifest) -> dict[str, str]:
    """``{family: reason}`` for each allowed family that cannot be served or rendered."""
    problems: dict[str, str] = {}
    for name in allowed:
        entry = manifest.family(name)
        if entry is None:
            problems[name] = f"not listed in {manifest.path}"
            continue
        if entry.system:
            continue
        missing = [f.file for f in entry.files if not _readable(manifest.path_of(f.file))]
        if missing:
            problems[name] = "self-hosted font file not found: " + ", ".join(
                str(manifest.path_of(file)) for file in missing
            )
    return problems


def check_allowed_fonts(allowed: Iterable[str], manifest: FontManifest) -> None:
    """Raise ``MissingFontError`` when an allowed family has no usable font (Req 31.9)."""
    problems = font_problems(allowed, manifest)
    for family, reason in problems.items():
        logger.error("Allowed_Font_List family %r cannot be used: %s", family, reason)
    if problems:
        raise MissingFontError(problems)


# ------------------------------------------------------- module-level helpers


def font_file(family: str, role: FontStyle = "normal", manifest: FontManifest | None = None) -> Path | None:
    """``FontManifest.font_file`` on ``manifest``, or on the repository manifest."""
    return (manifest or default_manifest()).font_file(family, role)


def css_font_stack(family: str, manifest: FontManifest | None = None) -> str:
    """``FontManifest.css_stack`` on ``manifest``, or on the repository manifest."""
    return (manifest or default_manifest()).css_stack(family)
