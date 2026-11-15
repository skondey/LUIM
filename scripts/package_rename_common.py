"""Shared code for the Package_Rename_Check and the rename script (LUIM rebrand, Req 34.15; design I.5).

``scripts/check_package_rename.py`` and ``scripts/rename_package.py`` both import this module, so the check and
the rewrite agree on which files are read, which occurrences count and which allowlist entries apply.
Standard library only, Python 3.11 or later.

The two patterns are the lowercase legacy package name and the lowercase legacy hyphenated name. They are built at
run time from parts, so this file does not contain them and does not match itself. Matching is case-sensitive.

Each occurrence is classified as:

* ``import``: the line starts with ``from`` or ``import`` followed by the legacy package name.
* ``module_path``: the legacy package name followed by a dot and a letter or an underscore.
* ``other``: every other occurrence, including every occurrence of the hyphenated name.

Allowlist: ``scripts/package_rename_allowlist.json`` (see :func:`load_allowlist`). Entries use the post-rename
form of each path, so a file still under the legacy directory is looked up under the new directory name.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

NEW_PACKAGE = "luim"
OLD_PACKAGE = "ddi" + "_ai"
OLD_HYPHENATED = "ddi" + "-ai"
PATTERN_TEXTS: tuple[str, ...] = (OLD_PACKAGE, OLD_HYPHENATED)

ALLOWED_KINDS: frozenset[str] = frozenset(
    {"internal_identifier", "legacy_alias", "stable_legacy_name", "storage_key", "migration_data", "legacy_fixture"}
)

# The check's own definitions. They are exempt by fixed path, not by allowlist entry.
SELF_FILES: frozenset[str] = frozenset(
    {
        "scripts/check_package_rename.py",
        "scripts/package_rename_common.py",
        "scripts/package_rename_allowlist.json",
    }
)

# Directories skipped by the walk that replaces ``git ls-files`` when git is unavailable.
WALK_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        ".hypothesis",
        "storage",
        "dist",
        "build",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
    }
)

SNIPPET_LIMIT = 120

_OCCURRENCE = re.compile("|".join(re.escape(text) for text in PATTERN_TEXTS))
_IMPORT_LINE = re.compile(r"^\s*(?:from|import)\s+" + re.escape(OLD_PACKAGE) + r"\b")
_MODULE_DOT = re.compile(r"\.[A-Za-z_]")


class RenameCheckError(Exception):
    """The check or the rename tooling cannot run. The caller exits with status 2."""


def normalise_path(path: str) -> str:
    """Return the post-rename form of a repository path: the legacy directory name becomes the new one."""
    if path == OLD_PACKAGE:
        return NEW_PACKAGE
    prefix = OLD_PACKAGE + "/"
    if path.startswith(prefix):
        return NEW_PACKAGE + "/" + path[len(prefix) :]
    return path


@dataclass(frozen=True)
class AllowEntry:
    path: str  # post-rename path of the file
    text: str  # exact permitted string
    kind: str
    reason: str


@dataclass(frozen=True)
class Allowlist:
    directories: tuple[str, ...]
    entries: tuple[AllowEntry, ...]

    def covers_path(self, path: str) -> bool:
        """True when the path lies under an allowlisted directory, such as ``.kiro/``."""
        normalised = normalise_path(path)
        return any(normalised.startswith(directory) for directory in self.directories)

    def texts_for(self, path: str) -> tuple[str, ...]:
        """The exact permitted strings of one file, looked up by its post-rename path."""
        key = normalise_path(path)
        return tuple(entry.text for entry in self.entries if entry.path == key)


def load_allowlist(path: Path) -> Allowlist:
    """Read and validate the allowlist JSON. Raises RenameCheckError when it is unusable."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RenameCheckError(f"allowlist {path} cannot be read ({exc.strerror})") from exc
    except json.JSONDecodeError as exc:
        raise RenameCheckError(f"allowlist {path} is not valid JSON ({exc})") from exc
    if not isinstance(raw, dict) or set(raw) != {"version", "directories", "entries"}:
        raise RenameCheckError(f"allowlist {path}: top-level keys must be exactly version, directories and entries")
    version = raw["version"]
    if type(version) is not int or version != 1:
        raise RenameCheckError(f"allowlist {path}: unsupported version {version!r}; expected 1")

    directories = raw["directories"]
    if not isinstance(directories, list) or not all(
        isinstance(item, str) and item.endswith("/") and item != "/" and normalise_path(item) == item
        for item in directories
    ):
        raise RenameCheckError(
            f"allowlist {path}: 'directories' must be a list of post-rename directory prefixes ending in '/'"
        )

    entries_raw = raw["entries"]
    if not isinstance(entries_raw, list):
        raise RenameCheckError(f"allowlist {path}: 'entries' must be a list")
    entries: list[AllowEntry] = []
    for index, item in enumerate(entries_raw):
        if not isinstance(item, dict) or set(item) != {"path", "text", "kind", "reason"}:
            raise RenameCheckError(f"allowlist {path}: entry {index} must have exactly the keys path, text, kind and reason")
        for key in ("path", "text", "kind", "reason"):
            if not isinstance(item[key], str) or not item[key].strip():
                raise RenameCheckError(f"allowlist {path}: entry {index} has an empty or non-text {key}")
        if item["kind"] not in ALLOWED_KINDS:
            raise RenameCheckError(f"allowlist {path}: entry {index} has an unknown kind {item['kind']!r}")
        if normalise_path(item["path"]) != item["path"]:
            raise RenameCheckError(f"allowlist {path}: entry {index} must name its path in the post-rename form")
        entries.append(AllowEntry(path=item["path"], text=item["text"], kind=item["kind"], reason=item["reason"]))

    return Allowlist(directories=tuple(directories), entries=tuple(entries))


def list_files(root: Path, *, use_git: bool = True) -> tuple[list[str], str | None]:
    """Relative POSIX paths of the files to check, sorted, with a warning when git was not used.

    The list is ``git ls-files -z``. When git is not installed or root is not a git work tree, the tree is
    walked instead and the second item explains why.
    """
    if not root.is_dir():
        raise RenameCheckError(f"root {root} is not a directory")
    if not use_git:
        return _walk_files(root), None
    listed, warning = _git_files(root)
    if listed is not None:
        return listed, None
    return _walk_files(root), warning


def _git_files(root: Path) -> tuple[list[str] | None, str | None]:
    try:
        proc = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=False)
    except FileNotFoundError:
        return None, "git is not installed; scanning the directory tree instead"
    except OSError as exc:
        return None, f"git cannot be started ({exc.strerror}); scanning the directory tree instead"
    if proc.returncode != 0:
        return None, f"{root} is not a git work tree; scanning the directory tree instead"
    return sorted(os.fsdecode(raw) for raw in proc.stdout.split(b"\0") if raw), None


def _walk_files(root: Path) -> list[str]:
    def fail(exc: OSError) -> None:
        raise RenameCheckError(f"{exc.filename} cannot be listed ({exc.strerror})") from exc

    found: list[str] = []
    for current, dirnames, filenames in os.walk(root, onerror=fail):
        dirnames[:] = [name for name in dirnames if name not in WALK_SKIP_DIRS]
        for name in filenames:
            relative = os.path.relpath(os.path.join(current, name), root)
            found.append(relative.replace(os.sep, "/"))
    return sorted(found)


def decode_text(data: bytes) -> str | None:
    """The text of a file that is UTF-8 without NUL bytes, or None for a binary file."""
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


@dataclass(frozen=True)
class Occurrence:
    start: int
    end: int
    matched: str
    kind: str  # import, module_path or other


def _classify(text: str, start: int, end: int, matched: str) -> str:
    if matched != OLD_PACKAGE:
        return "other"
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", start)
    if line_end == -1:
        line_end = len(text)
    line = text[line_start:line_end]
    # A byte-order mark at the start of the line is ignored: \s does not match U+FEFF.
    bom = 1 if line.startswith("\ufeff") else 0
    import_match = _IMPORT_LINE.match(line[bom:])
    if import_match is not None and import_match.end() == start - line_start - bom + len(OLD_PACKAGE):
        return "import"
    if _MODULE_DOT.match(text, end) is not None:
        return "module_path"
    return "other"


def find_occurrences(text: str) -> list[Occurrence]:
    """Every lowercase occurrence of either pattern in the text, classified."""
    return [
        Occurrence(match.start(), match.end(), match.group(0), _classify(text, match.start(), match.end(), match.group(0)))
        for match in _OCCURRENCE.finditer(text)
    ]


def _inside_permitted(occurrence: Occurrence, text: str, permitted: Iterable[str]) -> bool:
    """True when the occurrence lies inside an occurrence of one of the permitted strings in this text."""
    for needle in permitted:
        index = text.find(needle)
        while index != -1:
            if index <= occurrence.start and occurrence.end <= index + len(needle):
                return True
            index = text.find(needle, index + 1)
    return False


@dataclass(frozen=True)
class Finding:
    path: str
    line: int | None  # None for a match in the file path
    kind: str
    matched: str
    snippet: str = ""

    def render(self) -> str:
        if self.line is None:
            return f"{self.path} (file name): {self.kind}: {self.matched}"
        return f"{self.path}:{self.line}: {self.kind}: {self.matched} | {self.snippet}"


def scan_path_name(path: str) -> list[Finding]:
    """Matches in a tracked path. No allowlist entry covers a path; only the allowlisted directories do."""
    return [Finding(path, None, "other", match.group(0)) for match in _OCCURRENCE.finditer(path)]


def scan_content(path: str, text: str, allowlist: Allowlist) -> list[Finding]:
    """Matches in the text of one file that are not inside a permitted occurrence."""
    permitted = allowlist.texts_for(path)
    findings: list[Finding] = []
    for occurrence in find_occurrences(text):
        if _inside_permitted(occurrence, text, permitted):
            continue
        line_start = text.rfind("\n", 0, occurrence.start) + 1
        line_end = text.find("\n", occurrence.start)
        if line_end == -1:
            line_end = len(text)
        findings.append(
            Finding(
                path=path,
                line=text.count("\n", 0, occurrence.start) + 1,
                kind=occurrence.kind,
                matched=occurrence.matched,
                snippet=text[line_start:line_end].strip()[:SNIPPET_LIMIT],
            )
        )
    return findings


@dataclass(frozen=True)
class ScanResult:
    findings: tuple[Finding, ...]
    scanned: int
    warning: str | None


def scan_repository(root: Path, allowlist: Allowlist, *, use_git: bool = True) -> ScanResult:
    """Check every listed file that is not exempt. Raises RenameCheckError when a file cannot be read."""
    paths, warning = list_files(root, use_git=use_git)
    findings: list[Finding] = []
    scanned = 0
    for path in paths:
        if path in SELF_FILES or allowlist.covers_path(path):
            continue
        scanned += 1
        findings.extend(scan_path_name(path))
        full = root / path
        if full.is_symlink() or not full.is_file():
            continue
        try:
            data = full.read_bytes()
        except OSError as exc:
            raise RenameCheckError(f"{path} cannot be read ({exc.strerror})") from exc
        text = decode_text(data)
        if text is not None:
            findings.extend(scan_content(path, text, allowlist))
    return ScanResult(findings=tuple(findings), scanned=scanned, warning=warning)
