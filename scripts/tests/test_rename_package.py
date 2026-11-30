"""Tests for scripts/rename_package.py (LUIM rebrand, Requirements 34.1 and 34.15; design Property 54).

No legacy package name appears in this file. Every legacy name is assembled at run time. Trees are built in
pytest temporary directories. Every run passes --root explicitly, so the real repository is never the target.
"""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

# rename_package sets sys.dont_write_bytecode at import; restore the flag the test session had.
_BYTECODE_FLAG = sys.dont_write_bytecode
import rename_package as rp  # noqa: E402

sys.dont_write_bytecode = _BYTECODE_FLAG

import package_rename_common as prc  # noqa: E402

OLD_PKG = "ddi" + "_ai"
OLD_HY = "ddi" + "-ai"
NEW_PKG = "luim"
CI_PATH = ".github/workflows/ci.yml"
ALLOWLIST_PATH = "scripts/package_rename_allowlist.json"
MANIFEST_PATH = "tests/fixtures/legacy/manifest.json"
PYPROJECT_PATH = "pyproject.toml"
GRAFANA_OLD = f"monitoring/grafana/provisioning/dashboards/{OLD_HY}.yml"
GRAFANA_NEW = "monitoring/grafana/provisioning/dashboards/luim.yml"
BINARY = b"\x00\xff" + OLD_PKG.encode() + b"\x00" + OLD_HY.encode() + b"\xfe"
MANIFEST = b'{"version": 1, "files": {}}\n'

GUARD_BARE = "if: hashFiles('luim/__init__.py') != ''"
CI_BEFORE_LINES = [
    "name: CI",
    "on: [push]",
    "jobs:",
    "  checks:",
    "    runs-on: ubuntu-latest",
    "    steps:",
    "      - uses: actions/checkout@v4",
    "      # luim-rename: guarded until scripts/rename_package.py runs",
    "      - name: Package rename check",
    "        " + GUARD_BARE,
    "        run: python scripts/check_package_rename.py",
    "      # luim-rename: guarded until scripts/rename_package.py runs",
    "      - name: Rename script check",
    "        " + GUARD_BARE,
    "        run: python scripts/rename_package.py --check",
]
CI_BEFORE = "\n".join(CI_BEFORE_LINES) + "\n"
CI_AFTER = "\n".join(line for line in CI_BEFORE_LINES if line.strip() != GUARD_BARE) + "\n"

PYPROJECT_BEFORE = f'[project]\nname = "{OLD_HY}"\nversion = "0.1.0"\n\n[tool.setuptools.packages.find]\ninclude = ["{OLD_PKG}*"]\n'
PYPROJECT_AFTER = f'[project]\nname = "{NEW_PKG}"\nversion = "0.1.0"\n\n[tool.setuptools.packages.find]\ninclude = ["{NEW_PKG}*"]\n'

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")


# --------------------------------------------------------------------------- helpers


def _snapshot(base: Path) -> dict[str, tuple[int, bytes]]:
    """Every file under base, with its modification time and bytes."""
    return {
        path.relative_to(base).as_posix(): (path.stat().st_mtime_ns, path.read_bytes())
        for path in sorted(base.rglob("*"))
        if path.is_file()
    }


def _outside(snapshot: dict) -> dict:
    return {key: value for key, value in snapshot.items() if not key.startswith("checkout/")}


def _read_tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }


def _write_tree(root: Path, files: dict[str, bytes]) -> None:
    for relative, data in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def _run(argv: list[str]) -> tuple[int, str]:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        status = rp.main(argv)
    return status, buffer.getvalue()


def _args(root: Path, use_git: bool, *flags: str) -> list[str]:
    argv = ["--root", str(root), *flags]
    if not use_git:
        argv.append("--no-git")
    return argv


def _git_track_all(root: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)


def _allowlist_bytes(entries: list[dict]) -> bytes:
    document = {"version": 1, "directories": [".kiro/"], "entries": entries}
    return (json.dumps(document, indent=2) + "\n").encode("utf-8")


# --------------------------------------------------------------------------- Property 54 tree generator

KINDS = ("import", "from_import", "module_path", "other", "hyphen", "lookalike", "clean")


def _line(kind: str, serial: int) -> tuple[str, tuple[str, str] | None]:
    """A line of text and the (kind, matched) of its legacy occurrence. The tag makes each line unique."""
    tag = f"  # r{serial:04d}"
    if kind == "import":
        return f"import {OLD_PKG}{tag}", ("import", OLD_PKG)
    if kind == "from_import":
        return f"from {OLD_PKG} import helper{tag}", ("import", OLD_PKG)
    if kind == "module_path":
        return f'command = "python -m {OLD_PKG}.cli"{tag}', ("module_path", OLD_PKG)
    if kind == "other":
        return f'label = "{OLD_PKG}"{tag}', ("other", OLD_PKG)
    if kind == "hyphen":
        return f'url = "{OLD_HY}.example"{tag}', ("other", OLD_HY)
    if kind == "lookalike":
        return f'note = "DDI_AI ddi.ai ddi_api"{tag}', None
    return f"plain text line{tag}", None


def _render_text_file(lines, bom, final_path, counter, entries, exempt):
    """Bytes before and after the rename of one generated text file. Appends allowlist entries."""
    before: list[str] = []
    after: list[str] = []
    for kind, allowed, ending in lines:
        counter[0] += 1
        text, legacy = _line(kind, counter[0])
        before.append(text + ending)
        if legacy is not None and allowed and not exempt:
            entries.append(
                {
                    "path": prc.normalise_path(final_path),
                    "text": text,
                    "kind": "internal_identifier",
                    "reason": "generated fixture",
                }
            )
        keep = exempt or legacy is None or allowed
        after.append((text if keep else text.replace(legacy[1], NEW_PKG, 1)) + ending)
    prefix = b"\xef\xbb\xbf" if bom else b""
    return prefix + "".join(before).encode("utf-8"), prefix + "".join(after).encode("utf-8")


def _build_property_tree(tree: dict) -> tuple[dict[str, bytes], dict[str, bytes]]:
    """The initial files of one generated tree and the files expected after a full apply."""
    pkg = OLD_PKG if tree["state"] == "pre" else NEW_PKG
    counter = [0]
    entries: list[dict] = []
    initial: dict[str, bytes] = {}
    expected: dict[str, bytes] = {}

    init_py = b'"""Package root."""\n'
    initial[f"{pkg}/__init__.py"] = init_py
    expected[f"{NEW_PKG}/__init__.py"] = init_py

    specs = (
        (tree["core"], f"{pkg}/core.py", f"{NEW_PKG}/core.py", False),
        (tree["mod"], f"{pkg}/sub/mod.py", f"{NEW_PKG}/sub/mod.py", False),
        (tree["notes"], "docs/notes.md", "docs/notes.md", False),
        (tree["plan"], ".kiro/specs/plan/tasks.md", ".kiro/specs/plan/tasks.md", True),
    )
    for (lines, bom), start, final, exempt in specs:
        before, after = _render_text_file(lines, bom, final, counter, entries, exempt)
        initial[start] = before
        expected[final] = after

    initial[f"{pkg}/data.bin"] = BINARY
    expected[f"{NEW_PKG}/data.bin"] = BINARY
    initial[CI_PATH] = CI_BEFORE.encode("utf-8")
    expected[CI_PATH] = CI_AFTER.encode("utf-8")
    initial[PYPROJECT_PATH] = PYPROJECT_BEFORE.encode("utf-8")
    expected[PYPROJECT_PATH] = PYPROJECT_AFTER.encode("utf-8")
    initial[MANIFEST_PATH] = MANIFEST
    expected[MANIFEST_PATH] = MANIFEST
    allowlist = _allowlist_bytes(entries)
    initial[ALLOWLIST_PATH] = allowlist
    expected[ALLOWLIST_PATH] = allowlist
    return initial, expected


_KIND = st.sampled_from(KINDS)
_LINE = st.tuples(_KIND, st.booleans(), st.sampled_from(["\n", "\r\n"]))
_TEXT_FILE = st.tuples(st.lists(_LINE, min_size=1, max_size=5), st.booleans())
_TREE = st.fixed_dictionaries(
    {
        "state": st.sampled_from(["pre", "moved"]),
        "core": _TEXT_FILE,
        "mod": _TEXT_FILE,
        "notes": _TEXT_FILE,
        "plan": _TEXT_FILE,
    }
)


# Feature: luim-rebrand-and-custom-branding, Property 54: Rename script is safe and idempotent
@pytest.mark.parametrize("use_git", [False, pytest.param(True, marks=needs_git)], ids=["plain", "git"])
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(tree=_TREE)
def test_rename_script_is_safe_and_idempotent(tmp_path_factory, use_git, tree):
    """Property 54: Rename script is safe and idempotent.

    A dry run and a --check before the apply write nothing, and --check exits 1 while changes are pending. The
    apply moves the package, rewrites only unallowlisted occurrences, keeps line endings, BOMs, binary files and
    the exempt .kiro file byte-identical, and removes the CI guard lines. A second apply changes nothing and
    --check then exits 0. No file outside the checkout changes.

    **Validates: Requirements 34.1, 34.15**
    """
    base = tmp_path_factory.mktemp("rename54", numbered=True)
    root = base / "checkout"
    root.mkdir()
    initial, expected = _build_property_tree(tree)
    _write_tree(root, initial)
    (base / "outside").mkdir()
    (base / "outside" / "keep.txt").write_bytes(b"keep")
    if use_git:
        _git_track_all(root)

    before = _snapshot(base)
    status, output = _run(_args(root, use_git, "--dry-run"))
    assert status == 0, output
    assert _snapshot(base) == before

    status, output = _run(_args(root, use_git, "--check"))
    assert status == 1, output
    assert _snapshot(base) == before

    status, output = _run(_args(root, use_git))
    assert status == 0, output
    assert _read_tree(root) == expected
    assert _outside(_snapshot(base)) == _outside(before)

    status, output = _run(_args(root, use_git, "--check"))
    assert status == 0, output

    settled = _snapshot(base)
    status, output = _run(_args(root, use_git))
    assert status == 0, output
    assert "nothing pending" in output
    assert _snapshot(base) == settled


# --------------------------------------------------------------------------- example tests


def _pre_tree_files() -> dict[str, bytes]:
    """A small pre-rename tree with an allowlisted line, used by the example tests."""
    allowlist_entry = {
        "path": "docs/readme.md",
        "text": f"{OLD_HY}:kek:v1",
        "kind": "internal_identifier",
        "reason": "fixture",
    }
    return {
        f"{OLD_PKG}/__init__.py": b'"""Package root."""\n',
        f"{OLD_PKG}/core.py": f"from {OLD_PKG} import util\n".encode("utf-8"),
        "docs/readme.md": f"The key context is {OLD_HY}:kek:v1.\n".encode("utf-8"),
        PYPROJECT_PATH: PYPROJECT_BEFORE.encode("utf-8"),
        MANIFEST_PATH: MANIFEST,
        CI_PATH: CI_BEFORE.encode("utf-8"),
        ALLOWLIST_PATH: _allowlist_bytes([allowlist_entry]),
    }


@pytest.mark.parametrize("flags", [[], ["--dry-run"], ["--check"]], ids=["apply", "dry-run", "check"])
def test_conflict_state_exits_2_and_changes_nothing(tmp_path: Path, flags: list[str]):
    root = tmp_path / "checkout"
    files = _pre_tree_files()
    files[f"{NEW_PKG}/__init__.py"] = b'"""Other package."""\n'
    _write_tree(root, files)
    before = _snapshot(tmp_path)

    status, output = _run(["--root", str(root), "--no-git", *flags])

    assert status == 2
    assert "conflict" in output
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("flags", [[], ["--dry-run"], ["--check"]], ids=["apply", "dry-run", "check"])
def test_missing_root_exits_2_and_changes_nothing(tmp_path: Path, flags: list[str]):
    root = tmp_path / "not-a-checkout"
    _write_tree(root, {f"{OLD_PKG}/__init__.py": b'"""Package root."""\n'})
    before = _snapshot(tmp_path)

    status, output = _run(["--root", str(root), "--no-git", *flags])

    assert status == 2
    assert "pyproject.toml" in output
    assert _snapshot(tmp_path) == before


def test_with_shim_removes_ci_guards_and_keeps_yaml_valid(tmp_path: Path):
    root = tmp_path / "checkout"
    files = _pre_tree_files()
    files["Dockerfile"] = f"FROM python:3.12-slim\nWORKDIR /app\nCOPY {OLD_PKG} ./{OLD_PKG}\n".encode("utf-8")
    files[GRAFANA_OLD] = f"title: {OLD_HY}\n".encode("utf-8")
    _write_tree(root, files)

    status, output = _run(["--root", str(root), "--no-git", "--with-shim"])

    assert status == 0, output
    ci_text = (root / CI_PATH).read_text(encoding="utf-8")
    assert ci_text == CI_AFTER
    steps = yaml.safe_load(ci_text)["jobs"]["checks"]["steps"]
    guarded = [step for step in steps if step.get("name") in ("Package rename check", "Rename script check")]
    assert len(guarded) == 2
    assert all("if" not in step for step in guarded)

    pyproject = (root / PYPROJECT_PATH).read_text(encoding="utf-8")
    assert f'include = ["{NEW_PKG}*", "{OLD_PKG}"]' in pyproject
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    assert f"COPY {OLD_PKG} ./{OLD_PKG}" in dockerfile
    assert "DeprecationWarning" in (root / f"{OLD_PKG}/__init__.py").read_text(encoding="utf-8")
    assert (root / f"{NEW_PKG}/__init__.py").read_bytes() == b'"""Package root."""\n'
    assert (root / GRAFANA_NEW).read_text(encoding="utf-8") == "title: luim\n"
    assert not (root / GRAFANA_OLD).exists()
    assert (root / "docs/readme.md").read_text(encoding="utf-8") == f"The key context is {OLD_HY}:kek:v1.\n"

    status, output = _run(["--root", str(root), "--no-git", "--with-shim", "--check"])
    assert status == 0, output
