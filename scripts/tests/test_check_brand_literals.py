"""Tests for scripts/check_brand_literals.py (Brand_Literal_Check, Requirements 2.6 to 2.8 and 33.10).

No Legacy_Brand_Literal appears in this file. Every literal is assembled at run time, so the check
passes on this file. Fixture repositories are built in pytest temporary directories.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_brand_literals as cbl  # noqa: E402

# Built from parts so that this file does not contain the literal text.
LEGACY_VOICE_PREFIX = "DDI-" + "Ai voice profile "
LEGACY_NAME_MIXED = "DDI-" + "Ai"
LEGACY_NAME_UPPER = "DDI-" + "AI"
OLD_TWO_WORD_NAME = "Desert" + " " + "Diamond"

_SAFE_FILLER = st.text(alphabet=" .,:;!?()[]{}0123456789\t", max_size=10)
_SEPARATORS = (" ", "-", "_", "")
_WORD_FAMILIES = (
    ("desert", "diamond", "inc"),
    ("desert", "diamond"),
    ("discovery", "and", "pursuit"),
)


@st.composite
def legacy_literal(draw: st.DrawFn) -> str:
    """A Legacy_Brand_Literal variant: any letter case, and a space, hyphen, underscore or nothing between words."""
    if draw(st.booleans()):
        return draw(st.sampled_from([LEGACY_NAME_MIXED, LEGACY_NAME_UPPER]))
    words = draw(st.sampled_from(_WORD_FAMILIES))
    seps = draw(st.lists(st.sampled_from(_SEPARATORS), min_size=len(words) - 1, max_size=len(words) - 1))
    text = words[0] + "".join(sep + word for sep, word in zip(seps, words[1:]))
    flags = draw(st.lists(st.booleans(), min_size=len(text), max_size=len(text)))
    return "".join(char.upper() if flag else char.lower() for char, flag in zip(text, flags))


_ITEM = st.one_of(
    legacy_literal().map(lambda value: ("literal", value)),
    st.just(("legacy", LEGACY_VOICE_PREFIX)),
    st.sampled_from(["ddi-ai", "ddi_ai"]).map(lambda value: ("decoy", value)),
    st.just(("clean", "")),
)
_LINE = st.tuples(_SAFE_FILLER, _ITEM, _SAFE_FILLER)


def _allowlist(allowed_path: str | None) -> cbl.Allowlist:
    entries: tuple[cbl.AllowEntry, ...] = ()
    if allowed_path is not None:
        entries = (cbl.AllowEntry(path=allowed_path, literal=LEGACY_VOICE_PREFIX, reason="test"),)
    return cbl.Allowlist(directories=(".kiro/",), entries=entries)


def _render(lines: list, binary: bool) -> tuple[bytes, list[tuple[int, str, str, int]]]:
    """File bytes for the lines, and (index, kind, value, byte offset of the item) for each line."""
    raw = bytearray(b"\xff\xfe\n" if binary else b"")
    spans = []
    for index, (prefix, (kind, value), suffix) in enumerate(lines):
        if index:
            raw += b"\n"
        start = len(raw) + len(prefix)
        raw += (prefix + value + suffix).encode("ascii")
        spans.append((index, kind, value, start))
    return bytes(raw), spans


def _expected(path: str, path_variant: str | None, spans: list, binary: bool, suppress_legacy: bool) -> list[str]:
    out: list[str] = []
    if path_variant is not None:
        out.append(f"{path} (file name): {path_variant}")
    for index, kind, value, start in spans:
        if kind == "literal":
            match = value
        elif kind == "legacy" and not suppress_legacy:
            match = LEGACY_NAME_MIXED
        else:
            continue
        where = f"{path}@{start}" if binary else f"{path}:{index + 1}"
        out.append(f"{where}: {match}")
    return out


# Feature: luim-rebrand-and-custom-branding, Property 36: Brand_Literal_Check detection
@settings(max_examples=100, deadline=None)
@given(
    lines=st.lists(_LINE, min_size=1, max_size=6),
    path_variant=st.none() | legacy_literal(),
    binary=st.booleans(),
    allowlisted=st.booleans(),
)
def test_brand_literal_detection(lines, path_variant, binary, allowlisted):
    """Property 36: Brand_Literal_Check detection.

    Every generated literal variant is reported with its path and line (text) or byte offset (binary),
    or as "file name" in a path. Lower-case ddi-ai and ddi_ai are never reported. An allowlist entry
    suppresses only the occurrences of its exact string in its own file.

    **Validates: Requirements 2.6, 2.7, 2.8**
    """
    path = f"docs/{path_variant}.md" if path_variant is not None else "docs/plain-notes.md"
    other = "docs/other-notes.md"
    raw, spans = _render(lines, binary)

    allow = _allowlist(path if allowlisted else None)
    assert cbl.scan_file(path, raw, allow) == _expected(path, path_variant, spans, binary, allowlisted)
    assert cbl.scan_file(other, raw, allow) == _expected(other, None, spans, binary, suppress_legacy=False)


needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not on PATH")


def _tracked_repo(root: Path, files: dict[str, str]) -> Path:
    """A git repository whose index tracks ``files``, which are written as UTF-8 with LF endings."""
    repo = root / "checkout"
    repo.mkdir()
    for name, text in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "--", *files], cwd=repo, check=True)
    return repo


def _run_check(repo: Path, entries: list[dict[str, str]], capsys: pytest.CaptureFixture[str]) -> tuple[int, list[str]]:
    allowlist = repo.parent / "allowlist.json"
    allowlist.write_text(json.dumps({"directories": [".kiro/"], "entries": entries}), encoding="utf-8")
    status = cbl.main(["--repo", str(repo), "--allowlist", str(allowlist)])
    return status, capsys.readouterr().out.splitlines()


VOICE_ENTRY = {
    "path": "voice/verification.py",
    "literal": LEGACY_VOICE_PREFIX,
    "reason": "legacy voice-clone prefix (test fixture)",
}


@needs_git
def test_literal_in_non_allowlisted_file_fails_with_path_and_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    repo = _tracked_repo(tmp_path, {"docs/guide.md": f"# Guide\n\nWelcome to {OLD_TWO_WORD_NAME}.\n"})
    status, lines = _run_check(repo, [], capsys)
    assert status == 1
    assert lines == [f"docs/guide.md:3: {OLD_TWO_WORD_NAME}"]


@needs_git
def test_same_literal_passes_in_allowlisted_location(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    repo = _tracked_repo(tmp_path, {"voice/verification.py": f'PREFIX = "{LEGACY_VOICE_PREFIX}"\n'})
    status, lines = _run_check(repo, [VOICE_ENTRY], capsys)
    assert status == 0
    assert lines == ["Brand_Literal_Check passed: 1 tracked file(s) scanned."]


@needs_git
def test_allowlist_entry_does_not_cover_another_literal_in_the_same_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    repo = _tracked_repo(
        tmp_path,
        {"voice/verification.py": f'PREFIX = "{LEGACY_VOICE_PREFIX}"\nlabel = "{OLD_TWO_WORD_NAME}"\n'},
    )
    status, lines = _run_check(repo, [VOICE_ENTRY], capsys)
    assert status == 1
    assert lines == [f"voice/verification.py:2: {OLD_TWO_WORD_NAME}"]


@needs_git
def test_file_under_allowlisted_directory_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    repo = _tracked_repo(tmp_path, {".kiro/specs/rebrand/tasks.md": f"Rename {OLD_TWO_WORD_NAME}.\n"})
    status, _lines = _run_check(repo, [], capsys)
    assert status == 0


@pytest.mark.parametrize(
    "document_text",
    [
        "{not json",
        json.dumps({"directories": [".kiro/"], "entries": [{"path": "docs/guide.md", "literal": "x"}]}),
        json.dumps({"directories": ["kiro"], "entries": []}),
    ],
    ids=["malformed-json", "entry-missing-reason", "directory-without-slash"],
)
def test_invalid_allowlist_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str], document_text: str):
    repo = tmp_path / "repo"
    repo.mkdir()
    allowlist = tmp_path / "allowlist.json"
    allowlist.write_text(document_text, encoding="utf-8")

    status = cbl.main(["--repo", str(repo), "--allowlist", str(allowlist)])

    captured = capsys.readouterr()
    assert status == 2
    assert "Brand_Literal_Check cannot run" in captured.err
    assert captured.out == ""


def test_directory_that_is_not_a_git_work_tree_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    repo = tmp_path / "plain"
    repo.mkdir()
    (repo / "notes.md").write_text("Plain text.\n", encoding="utf-8")
    allowlist = tmp_path / "allowlist.json"
    allowlist.write_text(json.dumps({"directories": [".kiro/"], "entries": []}), encoding="utf-8")

    status = cbl.main(["--repo", str(repo), "--allowlist", str(allowlist)])

    captured = capsys.readouterr()
    assert status == 2
    assert "Brand_Literal_Check cannot run" in captured.err
