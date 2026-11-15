#!/usr/bin/env python3
"""Rename the legacy code package to luim (LUIM rebrand, Req 34.1, 34.16, 34.17; design I.6 and I.8).

Usage::

    python scripts/rename_package.py [--dry-run | --check] [--with-shim] [--no-git] [--root PATH]

States. ``pre``: the legacy package directory holds the package and ``luim/`` does not. ``moved``: ``luim/``
holds the package and the legacy directory is absent or holds only the Compatibility_Shim. Any other layout is a
conflict and stops the script with exit status 2.

Steps, in order: move the paths in PATH_MOVES (``git mv`` for tracked paths in a git work tree, else
``os.rename``); rewrite every occurrence of the legacy names that the allowlist does not permit, with the rules of
scripts/package_rename_common.py; apply the fix-ups (remove the CI guard lines and, with --with-shim, write the
shim with its package, build and allowlist lines).

Exit status: 0 on success, on --dry-run and on --check with nothing pending; 1 when --check finds a pending move,
rewrite or fix-up; 2 when the script cannot run safely or a step fails. Nothing is written outside the root.
"""

from __future__ import annotations

import sys

# Set before any project import so no bytecode is written next to the tooling.
sys.dont_write_bytecode = True

import argparse  # noqa: E402
import contextlib  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
from collections.abc import Sequence  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402
from pathlib import Path  # noqa: E402

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from package_rename_common import (  # noqa: E402
    NEW_PACKAGE,
    OLD_HYPHENATED,
    OLD_PACKAGE,
    SELF_FILES,
    Allowlist,
    RenameCheckError,
    _inside_permitted,
    decode_text,
    find_occurrences,
    list_files,
    load_allowlist,
)

PRE = "pre"
MOVED = "moved"
GIT_MV = "git mv"
OS_RENAME = "os.rename"

ALLOWLIST_PATH = "scripts/package_rename_allowlist.json"
MANIFEST_PATH = "tests/fixtures/legacy/manifest.json"
CI_PATH = ".github/workflows/ci.yml"
PYPROJECT_PATH = "pyproject.toml"
DOCKERFILE_PATH = "Dockerfile"
SHIM_PATH = f"{OLD_PACKAGE}/__init__.py"

# Each move runs when the source exists and the target does not (design I.6, rule 3).
PATH_MOVES: tuple[tuple[str, str], ...] = (
    (OLD_PACKAGE, NEW_PACKAGE),
    (
        f"monitoring/grafana/provisioning/dashboards/{OLD_HYPHENATED}.yml",
        f"monitoring/grafana/provisioning/dashboards/{NEW_PACKAGE}.yml",
    ),
)

CI_GUARD_MARKER = "# luim-rename: guarded until scripts/rename_package.py runs"
CI_GUARD_LINE = "if: hashFiles('luim/__init__.py') != ''"

SHIM_MARKER = "Compatibility_Shim (Req 34.16)"
SHIM_COPY_LINE = f"COPY {OLD_PACKAGE} ./{OLD_PACKAGE}"
SHIM_REASON = "Compatibility_Shim (Req 34.16, design I.8)"
_INCLUDE_LINE = re.compile(r"^(\s*include\s*=\s*\[)(.*)(\]\s*)$")

# Placeholders keep the legacy names out of this file; they are filled in at run time.
SHIM_TEMPLATE = '''"""@MARKER@: @LEGACY@ re-exports @NEW@ (Req 34.16)."""

import importlib
import importlib.abc
import importlib.util
import sys
import warnings

warnings.warn("@LEGACY@ is deprecated; import @NEW@", DeprecationWarning, stacklevel=2)

_LEGACY_PREFIX = "@LEGACY@."
_NEW_PREFIX = "@NEW@."


class _AliasLoader(importlib.abc.Loader):
    """Hands back the @NEW@ module object, so both names give one module."""

    def __init__(self, module):
        self._module = module

    def create_module(self, spec):
        return self._module

    def exec_module(self, module):
        module.__spec__ = self._module.__spec__


class _AliasFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith(_LEGACY_PREFIX):
            return None
        module = importlib.import_module(_NEW_PREFIX + fullname[len(_LEGACY_PREFIX):])
        return importlib.util.spec_from_loader(fullname, _AliasLoader(module))


if not any(isinstance(finder, _AliasFinder) for finder in sys.meta_path):
    sys.meta_path.insert(0, _AliasFinder())
'''


@dataclass
class Plan:
    """Everything one run would change. Nothing here touches the disk until the caller writes it."""

    warning: str | None = None
    # real path -> (logical path after the moves, [(line number, old line, new line)])
    rewrites: dict[str, tuple[str, list[tuple[int, str, str]]]] = field(default_factory=dict)
    # (path, description) for every fix-up
    fixups: list[tuple[str, str]] = field(default_factory=list)
    # real path -> complete new text of every file to write
    contents: dict[str, str] = field(default_factory=dict)


# --------------------------------------------------------------------------- root, state and git


def _git_toplevel(cwd: Path) -> Path | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, check=False
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    top = proc.stdout.decode("utf-8", errors="replace").strip()
    return Path(top).resolve() if top else None


def _git_ls_files(root: Path, rel: str) -> list[str]:
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z", "--", rel], cwd=root, capture_output=True, check=False
        )
    except OSError:
        return []
    if proc.returncode != 0:
        return []
    return [os.fsdecode(item) for item in proc.stdout.split(b"\0") if item]


def _find_root(explicit: Path | None) -> Path:
    if explicit is not None:
        root = explicit.resolve()
        if not root.is_dir() or not (root / "pyproject.toml").is_file():
            raise RenameCheckError(f"{root} is not a repository root (no pyproject.toml there); nothing was changed")
        return root
    top = _git_toplevel(_SCRIPT_DIR)
    if top is not None and (top / "pyproject.toml").is_file():
        return top
    for parent in _SCRIPT_DIR.parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    raise RenameCheckError(
        f"not inside the repository: no pyproject.toml found from {_SCRIPT_DIR} upwards; nothing was changed"
    )


def _inside(root: Path, rel: str) -> Path:
    """The path for ``rel``, refused when it resolves (through a symlink or ``..``) outside the root."""
    candidate = root / rel
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise RenameCheckError(f"{rel} resolves to {resolved}, outside the root {root}; nothing was changed")
    return candidate


def _is_shim_dir(old_dir: Path) -> bool:
    if not old_dir.is_dir():
        return False
    names = sorted(entry.name for entry in old_dir.iterdir() if entry.name != "__pycache__")
    if names != ["__init__.py"]:
        return False
    try:
        return SHIM_MARKER in (old_dir / "__init__.py").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False


def _detect_state(root: Path) -> str:
    old_dir = _inside(root, OLD_PACKAGE)
    new_dir = _inside(root, NEW_PACKAGE)
    old_present = old_dir.exists() and not _is_shim_dir(old_dir)
    if old_present and new_dir.exists():
        raise RenameCheckError(
            f"conflict: {old_dir} and {new_dir} both exist; resolve by hand. Nothing was changed."
        )
    if old_present and (old_dir / "__init__.py").is_file():
        return PRE
    if not old_present and (new_dir / "__init__.py").is_file():
        return MOVED
    raise RenameCheckError(
        f"conflict: cannot tell the rename state from {old_dir} and {new_dir}; nothing was changed"
    )


def _state_label(state: str) -> str:
    if state == PRE:
        return "pre (the legacy package directory holds the package; the new one does not exist)"
    return "moved (the new package directory holds the package)"


# --------------------------------------------------------------------------- moves


def _ensure_no_untracked(root: Path, rel: str) -> None:
    """Refuse a git mv of a directory that holds files git does not track (they would be left behind)."""
    tracked = set(_git_ls_files(root, rel))
    base = _inside(root, rel).resolve()
    extra: list[str] = []
    if base.is_dir():
        for current, dirnames, filenames in os.walk(base):
            dirnames[:] = [name for name in dirnames if name != "__pycache__"]
            for name in filenames:
                relative = (Path(current) / name).relative_to(root).as_posix()
                if relative not in tracked:
                    extra.append(relative)
    if extra:
        raise RenameCheckError(
            f"{rel} holds files that git does not track ({', '.join(sorted(extra)[:5])}); "
            "commit or move them, or run with --no-git. Nothing was changed."
        )


def _pending_moves(root: Path, use_git: bool) -> list[tuple[str, str, str]]:
    moves: list[tuple[str, str, str]] = []
    for source, target in PATH_MOVES:
        src = _inside(root, source)
        dst = _inside(root, target)
        if not os.path.lexists(src) or os.path.lexists(dst):
            continue
        if use_git and _git_ls_files(root, source):
            _ensure_no_untracked(root, source)
            moves.append((source, target, GIT_MV))
        else:
            moves.append((source, target, OS_RENAME))
    return moves


def _remove_pycache_leftover(src: Path) -> None:
    """After git mv, the source holds only __pycache__ folders (checked beforehand); remove them."""
    if not src.is_dir():
        return
    for path in src.rglob("*"):
        if path.is_file() and "__pycache__" not in path.relative_to(src).parts:
            raise RenameCheckError(
                f"{src} still holds {path.relative_to(src).as_posix()} after git mv; move it by hand"
            )
    shutil.rmtree(src)


def _perform_moves(root: Path, moves: list[tuple[str, str, str]]) -> None:
    for source, target, method in moves:
        src = _inside(root, source)
        dst = _inside(root, target)
        if method == GIT_MV:
            proc = subprocess.run(
                ["git", "mv", "--", source, target], cwd=root, capture_output=True, check=False
            )
            if proc.returncode != 0:
                message = proc.stderr.decode("utf-8", errors="replace").strip()
                raise RenameCheckError(
                    f"git mv {source} {target} failed: {message}; no file contents were rewritten"
                )
            _remove_pycache_leftover(src)
        else:
            try:
                os.rename(src, dst)
            except OSError as exc:
                raise RenameCheckError(
                    f"cannot move {source} to {target} ({exc.strerror}); no file contents were rewritten"
                ) from exc


# --------------------------------------------------------------------------- text helpers


def _logical_path(real: str, moves: dict[str, str]) -> str:
    """The path a file will have after the pending moves; the allowlist is looked up with it."""
    for source, target in moves.items():
        if real == source:
            return target
        if real.startswith(source + "/"):
            return target + real[len(source) :]
    return real


def _read_text(root: Path, rel: str) -> str | None:
    """Text of a UTF-8 file, or None when the file is absent or is not text (NUL bytes or invalid UTF-8)."""
    candidate = _inside(root, rel)
    if not candidate.is_file():
        return None
    try:
        data = candidate.read_bytes()
    except OSError as exc:
        raise RenameCheckError(f"{rel} cannot be read ({exc.strerror})") from exc
    return decode_text(data)


def _fixup_text(root: Path, contents: dict[str, str], rel: str, *, required: bool) -> str | None:
    if rel in contents:
        return contents[rel]
    text = _read_text(root, rel)
    if text is None and required:
        raise RenameCheckError(f"{rel} is missing or is not UTF-8 text; the fix-up cannot be applied")
    return text


def _rewrite_text(logical: str, text: str, allowlist: Allowlist) -> tuple[str, list[tuple[int, str, str]]] | None:
    """Replace every legacy occurrence the allowlist does not permit. Line count and newlines are unchanged."""
    permitted = allowlist.texts_for(logical)
    unpermitted = [occ for occ in find_occurrences(text) if not _inside_permitted(occ, text, permitted)]
    if not unpermitted:
        return None
    pieces: list[str] = []
    cursor = 0
    for occ in unpermitted:
        pieces.append(text[cursor : occ.start])
        pieces.append(NEW_PACKAGE)
        cursor = occ.end
    pieces.append(text[cursor:])
    new_text = "".join(pieces)
    old_lines = text.split("\n")
    new_lines = new_text.split("\n")
    numbers = sorted({text.count("\n", 0, occ.start) + 1 for occ in unpermitted})
    return new_text, [(number, old_lines[number - 1], new_lines[number - 1]) for number in numbers]


def _remove_ci_guards(text: str) -> tuple[str, list[int]]:
    """Drop the guard line of each step that follows the marker comment. Returns the text and removed line numbers."""
    kept: list[str] = []
    removed: list[int] = []
    armed = False
    in_step = False
    for number, line in enumerate(text.splitlines(keepends=True), start=1):
        bare = line.strip()
        if bare == CI_GUARD_MARKER:
            armed, in_step = True, False
            kept.append(line)
            continue
        if armed:
            if bare.startswith("- "):
                if in_step:
                    armed = False
                else:
                    in_step = True
            elif in_step and bare == CI_GUARD_LINE:
                removed.append(number)
                armed = False
                continue
        kept.append(line)
    return "".join(kept), removed


def _shim_text() -> str:
    return (
        SHIM_TEMPLATE.replace("@MARKER@", SHIM_MARKER)
        .replace("@LEGACY@", OLD_PACKAGE)
        .replace("@NEW@", NEW_PACKAGE)
    )


def _add_shim_to_pyproject(text: str) -> str:
    """Add the shim package to the include list of [tool.setuptools.packages.find]."""
    quoted = f'"{OLD_PACKAGE}"'
    lines = text.splitlines(keepends=True)
    in_section = False
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        if body.strip().startswith("["):
            in_section = body.strip() == "[tool.setuptools.packages.find]"
            continue
        if not in_section:
            continue
        match = _INCLUDE_LINE.match(body)
        if match is None:
            continue
        items = match.group(2)
        if quoted in items:
            return text
        joiner = ", " if items.strip() else ""
        lines[index] = match.group(1) + items + joiner + quoted + match.group(3) + line[len(body) :]
        return "".join(lines)
    raise RenameCheckError(
        "pyproject.toml: [tool.setuptools.packages.find] has no single-line include list; "
        "add the shim package by hand. Nothing was changed."
    )


def _add_shim_copy(text: str) -> str:
    """Insert the shim COPY after the first build-stage copy of the new package."""
    lines = text.splitlines(keepends=True)
    if any(line.strip() == SHIM_COPY_LINE for line in lines):
        return text
    build_copy = f"COPY {NEW_PACKAGE} ./{NEW_PACKAGE}"
    for index, line in enumerate(lines):
        if line.strip() == build_copy:
            ending = line[len(line.rstrip("\r\n")) :]
            if not ending:
                ending = "\n"
                lines[index] = line + ending
            lines.insert(index + 1, SHIM_COPY_LINE + ending)
            return "".join(lines)
    raise RenameCheckError(
        "Dockerfile: no build-stage line 'COPY luim ./luim' to follow; add the shim copy by hand. "
        "Nothing was changed."
    )


def _shim_entries() -> list[dict[str, str]]:
    entries = [
        {"path": f"{NEW_PACKAGE}/__init__.py", "text": line.strip(), "kind": "legacy_alias", "reason": SHIM_REASON}
        for line in _shim_text().splitlines()
        if OLD_PACKAGE in line or OLD_HYPHENATED in line
    ]
    entries.append(
        {
            "path": PYPROJECT_PATH,
            "text": f'"{OLD_PACKAGE}"',
            "kind": "legacy_alias",
            "reason": "Compatibility_Shim package list (design I.8)",
        }
    )
    entries.append(
        {
            "path": DOCKERFILE_PATH,
            "text": SHIM_COPY_LINE,
            "kind": "legacy_alias",
            "reason": "Compatibility_Shim build copy (design I.8)",
        }
    )
    return entries


def _allowlist_with_entries(text: str, entries: list[dict[str, str]]) -> tuple[str, int]:
    """Append the entries missing from the allowlist JSON, keeping the existing layout. Returns text and count."""
    data = json.loads(text)
    existing = {(item["path"], item["text"]) for item in data["entries"]}
    missing: dict[tuple[str, str], dict[str, str]] = {}
    for item in entries:
        key = (item["path"], item["text"])
        if key not in existing:
            missing.setdefault(key, item)
    if not missing:
        return text, 0
    closing = text.rfind("\n  ]\n}")
    if closing == -1:
        raise RenameCheckError(
            "scripts/package_rename_allowlist.json has an unexpected layout; add the shim entries by hand"
        )
    head = text[:closing].rstrip()
    separator = "," if data["entries"] else ""
    body = ",\n".join("    " + json.dumps(item, ensure_ascii=False) for item in missing.values())
    new_text = head + separator + "\n" + body + text[closing:]
    json.loads(new_text)
    return new_text, len(missing)


# --------------------------------------------------------------------------- plan


def _build_plan(
    root: Path,
    state: str,
    logical_moves: dict[str, str],
    use_git: bool,
    allowlist: Allowlist,
    with_shim: bool,
) -> Plan:
    plan = Plan()
    listed, plan.warning = list_files(root, use_git=use_git)
    for real in listed:
        if real in SELF_FILES:
            continue
        logical = _logical_path(real, logical_moves)
        if allowlist.covers_path(logical):
            continue
        if _inside(root, real).is_symlink():
            continue
        text = _read_text(root, real)
        if text is None:
            continue
        rewritten = _rewrite_text(logical, text, allowlist)
        if rewritten is not None:
            new_text, changes = rewritten
            plan.rewrites[real] = (logical, changes)
            plan.contents[real] = new_text

    ci = _fixup_text(root, plan.contents, CI_PATH, required=False)
    if ci is not None:
        new_ci, removed = _remove_ci_guards(ci)
        if removed:
            plan.contents[CI_PATH] = new_ci
            lines = ", ".join(str(number) for number in removed)
            plan.fixups.append((CI_PATH, f"remove the CI guard line at line {lines}"))

    if with_shim:
        _plan_shim(root, state, plan, allowlist)
    return plan


def _plan_shim(root: Path, state: str, plan: Plan, allowlist: Allowlist) -> None:
    # Before the move the file at the shim path is the real package __init__, which the move takes away.
    existing = _read_text(root, SHIM_PATH) if state == MOVED else None
    shim = _shim_text()
    if existing != shim:
        if existing is not None and SHIM_MARKER not in existing:
            raise RenameCheckError(f"{SHIM_PATH} exists and is not the Compatibility_Shim; nothing was changed")
        plan.contents[SHIM_PATH] = shim
        plan.fixups.append((SHIM_PATH, "write the Compatibility_Shim (Req 34.16)"))

    pyproject = _fixup_text(root, plan.contents, PYPROJECT_PATH, required=True) or ""
    new_pyproject = _add_shim_to_pyproject(pyproject)
    if new_pyproject != pyproject:
        plan.contents[PYPROJECT_PATH] = new_pyproject
        plan.fixups.append((PYPROJECT_PATH, f'add "{OLD_PACKAGE}" to the package include list'))

    dockerfile = _fixup_text(root, plan.contents, DOCKERFILE_PATH, required=True) or ""
    new_dockerfile = _add_shim_copy(dockerfile)
    if new_dockerfile != dockerfile:
        plan.contents[DOCKERFILE_PATH] = new_dockerfile
        plan.fixups.append((DOCKERFILE_PATH, f"add '{SHIM_COPY_LINE}' after the build-stage copy"))

    allow_text = _fixup_text(root, plan.contents, ALLOWLIST_PATH, required=True) or ""
    new_allow, added = _allowlist_with_entries(allow_text, _shim_entries())
    if added:
        plan.contents[ALLOWLIST_PATH] = new_allow
        plan.fixups.append((ALLOWLIST_PATH, f"add {added} Compatibility_Shim allowlist entries"))


# --------------------------------------------------------------------------- writing and report


def _write_atomic(root: Path, rel: str, data: bytes) -> None:
    target = _inside(root, rel)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".rename-", suffix=".tmp")
    except OSError as exc:
        raise RenameCheckError(f"cannot write {rel} ({exc.strerror}); nothing was written to it") from exc
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if target.exists():
            os.chmod(tmp_name, stat.S_IMODE(target.stat().st_mode))
        os.replace(tmp_name, target)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise RenameCheckError(
            f"cannot write {rel} ({exc.strerror}); files already written are complete, re-run to finish"
        ) from exc


def _clip(text: str) -> str:
    stripped = text.strip()
    return stripped if len(stripped) <= 160 else stripped[:157] + "..."


def _report(label: str, moves: list[tuple[str, str, str]], plan: Plan, verb: str) -> list[str]:
    lines = [f"state: {label}"]
    for source, target, method in sorted(moves):
        lines.append(f"move: {source} -> {target} ({method})")
    for real in sorted(plan.rewrites, key=lambda path: plan.rewrites[path][0]):
        logical, changes = plan.rewrites[real]
        lines.append(f"rewrite: {logical}")
        for number, old, new in changes:
            lines.append(f"  {logical}:{number}: {_clip(old)} -> {_clip(new)}")
    for path, description in sorted(plan.fixups):
        lines.append(f"fixup: {path}: {description}")
    if not moves and not plan.contents:
        lines.append("nothing pending: the tree is already renamed")
    else:
        lines.append(
            f"{verb}: {len(moves)} move(s), {len(plan.rewrites)} file(s) rewritten, {len(plan.fixups)} fix-up(s)"
        )
    return lines


# --------------------------------------------------------------------------- entry point


def _run(args: argparse.Namespace) -> int:
    root = _find_root(args.root)
    state = _detect_state(root)
    use_git = (not args.no_git) and _git_toplevel(root) == root
    allowlist = load_allowlist(_inside(root, ALLOWLIST_PATH))
    manifest_present = _inside(root, MANIFEST_PATH).is_file()
    if state == PRE and not (args.dry_run or args.check) and not manifest_present:
        raise RenameCheckError(
            f"{MANIFEST_PATH} is missing; run scripts/gen_legacy_fixtures.py on the pre-rename tree first. "
            "Nothing was changed."
        )
    if state == PRE and not manifest_present:
        print(f"warning: {MANIFEST_PATH} is missing; applying the rename will stop until it exists", file=sys.stderr)

    moves = _pending_moves(root, use_git)
    logical_moves = {source: target for source, target, _ in moves}
    # Validate every step before the first change, so a refusal leaves the tree untouched.
    plan = _build_plan(root, state, logical_moves, use_git, allowlist, args.with_shim)
    if plan.warning:
        print(f"warning: {plan.warning}", file=sys.stderr)

    if args.dry_run or args.check:
        print("\n".join(_report(_state_label(state), moves, plan, "pending")))
        pending = bool(moves or plan.contents)
        return 1 if (args.check and pending) else 0

    if moves:
        _perform_moves(root, moves)
    final_state = _detect_state(root)
    final_allowlist = load_allowlist(_inside(root, ALLOWLIST_PATH))
    final = _build_plan(root, final_state, {}, use_git, final_allowlist, args.with_shim)
    for real in sorted(final.contents):
        _write_atomic(root, real, final.contents[real].encode("utf-8"))

    verify_allowlist = load_allowlist(_inside(root, ALLOWLIST_PATH))
    verify = _build_plan(root, _detect_state(root), {}, use_git, verify_allowlist, args.with_shim)
    if verify.contents or _pending_moves(root, use_git):
        raise RenameCheckError("the rename did not reach a clean state after writing; re-run and report the output")

    print("\n".join(_report(_state_label(state), moves, final, "applied")))
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Rename the legacy code package to luim, with the allowlist-aware rewrite and fix-ups (design I.6)."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the report and write nothing")
    mode.add_argument("--check", action="store_true", help="print pending changes; exit 1 if there are any")
    parser.add_argument(
        "--with-shim", action="store_true", help="also write the Compatibility_Shim and its package, build and allowlist lines"
    )
    parser.add_argument("--no-git", action="store_true", help="never run git; move paths with os.rename")
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="repository root (default: the git top level of this script, else the nearest parent with pyproject.toml)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        return _run(args)
    except (RenameCheckError, OSError) as exc:
        print(f"rename_package: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    except AttributeError:
        pass
    sys.exit(main())
