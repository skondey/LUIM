"""Task 14.1: Brand_Kit output root (Requirement 10.9).

When Brand_Kit_Regeneration runs, it writes only beneath the ``--out`` directory, and no step of
this spec deletes a file. These tests run ``build_kit.main`` with the output root in ``tmp_path``
and compare the repository's ``assets/brand/`` and ``discovery/`` directories before and after.
Neither test deletes or modifies a file in the repository.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path

import pytest

from ddi_ai.brand.kit import REPO_ROOT
from ddi_ai.branding import defaults
from ddi_ai.branding.build_kit import ASSET_DIR, EXIT_DIFFERS, EXIT_OK, KIT_FILE, main
from tests.fixtures.branding.default_tree import write_default_branding_tree

# The repository directories that Requirement 10.9 protects, relative to REPO_ROOT.
REPO_DIRS: tuple[Path, ...] = (ASSET_DIR, Path("discovery"))

# (size in bytes, modification time in nanoseconds, SHA-256 of the content)
FileState = tuple[int, int, str]


def _tree_state(roots: Sequence[Path], base: Path) -> dict[str, FileState]:
    """Every file under ``roots``, keyed by its path relative to ``base``. A missing root is empty."""
    state: dict[str, FileState] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file():
                info = path.stat()
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                state[path.relative_to(base).as_posix()] = (info.st_size, info.st_mtime_ns, digest)
    return state


def _repo_state() -> dict[str, FileState]:
    return _tree_state([REPO_ROOT / name for name in REPO_DIRS], REPO_ROOT)


def _created_changed_or_removed(before: dict[str, FileState], after: dict[str, FileState]) -> set[str]:
    changed = {path for path, state in after.items() if before.get(path) != state}
    return changed | (before.keys() - after.keys())


def test_main_writes_only_beneath_the_out_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run with ``--out tmp_path`` writes its outputs under tmp_path and changes no repository file."""
    # The synthetic Default_Branding tree lives under tmp_path. Its files are written before the
    # first snapshot, so they are part of the baseline and do not count as writes of the run.
    tree = write_default_branding_tree(tmp_path / "default_branding")
    monkeypatch.setattr(defaults, "configured_paths", lambda _config_or_section: (tree.default_file, tree.asset_root))

    repo_before = _repo_state()
    out_before = _tree_state([tmp_path], tmp_path)
    assert KIT_FILE.as_posix() in repo_before  # the snapshot covers the committed Brand_Kit

    status = main(["--out", str(tmp_path)])

    assert status == EXIT_OK
    assert _repo_state() == repo_before, "a file in the repository was created, changed or removed"

    out_after = _tree_state([tmp_path], tmp_path)
    written = _created_changed_or_removed(out_before, out_after)
    assert KIT_FILE.as_posix() in written
    assert any(path.startswith(f"{ASSET_DIR.as_posix()}/") for path in written)
    assert all(path.startswith(("discovery/", f"{ASSET_DIR.as_posix()}/")) for path in written), sorted(written)


def test_plain_check_run_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``--check`` without ``--out`` compares the committed outputs and writes no file anywhere."""
    # Relative writes would land in tmp_path, so tmp_path is also watched.
    monkeypatch.chdir(tmp_path)
    repo_before = _repo_state()
    out_before = _tree_state([tmp_path], tmp_path)

    status = main(["--check"])

    # Exit 0 when the committed outputs match and 1 when they differ. Either way the run finished
    # its comparison, and neither status means it wrote anything.
    assert status in (EXIT_OK, EXIT_DIFFERS)
    assert _repo_state() == repo_before, "a repository file was created, changed or removed by --check"
    assert _tree_state([tmp_path], tmp_path) == out_before, "--check wrote a file under the working directory"
