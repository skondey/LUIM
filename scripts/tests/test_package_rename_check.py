"""Tests for scripts/check_package_rename.py (Package_Rename_Check, Requirements 34.15 and 34.20; design Property 53).

No legacy package name appears in this file. Every legacy name is assembled at run time, so the check passes on
this file. Trees are built in pytest temporary directories.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_package_rename as cpr  # noqa: E402
import package_rename_common as prc  # noqa: E402

LEGACY_PKG = "ddi" + "_ai"
LEGACY_HYPHEN = "ddi" + "-ai"

LEGACY_DIR_FILE = f"{LEGACY_PKG}/core.py"
LEGACY_NAME_FILE = f"docs/{LEGACY_HYPHEN}-notes.md"

CONTENT_FILES = (
    "docs/guide.md",
    "scripts/tool.py",
    "config/app.yaml",
    "luim/cli.py",
    LEGACY_DIR_FILE,
    LEGACY_NAME_FILE,
)
TWIN_FILE = "docs/twin.md"
EXEMPT_FILE = ".kiro/specs/plan.md"

# A file name that contains a legacy name is a finding with no line number.
PATH_FINDINGS = (
    (LEGACY_DIR_FILE, None, "other", LEGACY_PKG),
    (LEGACY_NAME_FILE, None, "other", LEGACY_HYPHEN),
)

KINDS = ("import", "from_import", "module_path", "other", "hyphen", "lookalike", "clean")


def _line(kind: str, serial: int) -> tuple[str, tuple[str, str] | None]:
    """One line of text and the (kind, matched) of its legacy occurrence, or None when it has none.

    The trailing tag is unique per line, so an allowlist entry built from one whole line matches only that line.
    """
    tag = f"  # r{serial:04d}"
    if kind == "import":
        return f"import {LEGACY_PKG}{tag}", ("import", LEGACY_PKG)
    if kind == "from_import":
        return f"from {LEGACY_PKG} import helper{tag}", ("import", LEGACY_PKG)
    if kind == "module_path":
        return f'command = "python -m {LEGACY_PKG}.cli"{tag}', ("module_path", LEGACY_PKG)
    if kind == "other":
        return f'label = "{LEGACY_PKG}"{tag}', ("other", LEGACY_PKG)
    if kind == "hyphen":
        return f'url = "{LEGACY_HYPHEN}.example"{tag}', ("other", LEGACY_HYPHEN)
    if kind == "lookalike":
        return f'note = "DDI_AI ddi.ai ddi_api"{tag}', None
    return f"plain text line{tag}", None


def _render(plan: dict[str, list[tuple[str, bool]]]):
    """Tree files, the in-memory allowlist and the expected findings for one generated plan."""
    serial = 0
    files: dict[str, str] = {}
    entries: list[prc.AllowEntry] = []
    expected: list[tuple] = []
    allowed_records: list[tuple[str, tuple[str, str]]] = []
    for path in CONTENT_FILES:
        rows: list[str] = []
        for number, (kind, allowed) in enumerate(plan[path], start=1):
            serial += 1
            text, legacy = _line(kind, serial)
            rows.append(text)
            if legacy is None:
                continue
            if allowed:
                entries.append(
                    prc.AllowEntry(
                        path=prc.normalise_path(path),
                        text=text,
                        kind="internal_identifier",
                        reason="generated fixture",
                    )
                )
                allowed_records.append((text, legacy))
            else:
                expected.append((path, number, legacy[0], legacy[1]))
        files[path] = "".join(row + "\n" for row in rows)

    # The twin repeats every allowlisted line in a file without entries. Each copy must still be reported.
    files[TWIN_FILE] = "".join(text + "\n" for text, _ in allowed_records)
    for number, (_, (kind, matched)) in enumerate(allowed_records, start=1):
        expected.append((TWIN_FILE, number, kind, matched))

    files[EXEMPT_FILE] = f"import {LEGACY_PKG}\n"
    expected.extend(PATH_FINDINGS)
    allowlist = prc.Allowlist(directories=(".kiro/",), entries=tuple(entries))
    return files, allowlist, expected


def _write_tree(root: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))


_PLAN = st.fixed_dictionaries(
    {
        path: st.lists(st.tuples(st.sampled_from(KINDS), st.booleans()), min_size=1, max_size=4)
        for path in CONTENT_FILES
    }
)


# Feature: luim-rebrand-and-custom-branding, Property 53: Package_Rename_Check detection
@settings(max_examples=100, deadline=None)
@given(plan=_PLAN)
def test_package_rename_check_detection(tmp_path_factory, plan):
    """Property 53: Package_Rename_Check detection.

    Every unallowlisted lowercase occurrence is reported once with its path, line (or file name for a path
    match), kind and matched text. Allowlisted occurrences, lookalikes and the exempt `.kiro/` file are not
    reported. An entry suppresses only its exact line in its own file, and an entry written for the new path
    covers the same file under the legacy directory.

    **Validates: Requirements 34.15, 34.20**
    """
    files, allowlist, expected = _render(plan)
    root = tmp_path_factory.mktemp("check53", numbered=True)
    _write_tree(root, files)

    result = prc.scan_repository(root, allowlist, use_git=False)

    actual = Counter((f.path, f.line, f.kind, f.matched) for f in result.findings)
    assert actual == Counter(expected)
    assert result.scanned == len(CONTENT_FILES) + 1


def test_each_kind_is_reported_with_its_line_number():
    text = "\n".join(
        [
            f"import {LEGACY_PKG}",
            f"from {LEGACY_PKG} import helper",
            f'command = "python -m {LEGACY_PKG}.cli"',
            f'label = "{LEGACY_PKG}"',
            f'url = "{LEGACY_HYPHEN}"',
            "DDI_AI ddi.ai ddi_api",
        ]
    )
    empty = prc.Allowlist(directories=(), entries=())

    findings = prc.scan_content("docs/a.md", text, empty)

    assert [(f.line, f.kind, f.matched) for f in findings] == [
        (1, "import", LEGACY_PKG),
        (2, "import", LEGACY_PKG),
        (3, "module_path", LEGACY_PKG),
        (4, "other", LEGACY_PKG),
        (5, "other", LEGACY_HYPHEN),
    ]
    assert findings[0].render() == f"docs/a.md:1: import: {LEGACY_PKG} | import {LEGACY_PKG}"


def test_path_name_match_has_no_line_and_renders_as_file_name(tmp_path: Path):
    root = tmp_path / "tree"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / f"{LEGACY_HYPHEN}-notes.md").write_text("Clean text.\n", encoding="utf-8")
    empty = prc.Allowlist(directories=(), entries=())

    result = prc.scan_repository(root, empty, use_git=False)

    assert [f.render() for f in result.findings] == [
        f"docs/{LEGACY_HYPHEN}-notes.md (file name): other: {LEGACY_HYPHEN}"
    ]


ALLOWED_LINE = f"import {LEGACY_PKG}  # legacy alias"
ALLOWED_ENTRY = {
    "path": "luim/compat/legacy.py",
    "text": ALLOWED_LINE,
    "kind": "legacy_alias",
    "reason": "fixture",
}


def test_import_outside_the_allowlist_fails_and_the_allowlisted_location_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    root = tmp_path / "tree"
    _write_tree(root, {"docs/notes.md": ALLOWED_LINE + "\n", "luim/compat/legacy.py": ALLOWED_LINE + "\n"})
    allowlist = tmp_path / "allowlist.json"
    allowlist.write_text(
        json.dumps({"version": 1, "directories": [".kiro/"], "entries": [ALLOWED_ENTRY]}), encoding="utf-8"
    )

    status = cpr.main(["--root", str(root), "--allowlist", str(allowlist)])

    assert status == 1
    assert capsys.readouterr().out.splitlines() == [f"docs/notes.md:1: import: {LEGACY_PKG} | {ALLOWED_LINE}"]


def test_same_import_in_the_allowlisted_location_alone_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    root = tmp_path / "tree"
    _write_tree(root, {"luim/compat/legacy.py": ALLOWED_LINE + "\n"})
    allowlist = tmp_path / "allowlist.json"
    allowlist.write_text(
        json.dumps({"version": 1, "directories": [".kiro/"], "entries": [ALLOWED_ENTRY]}), encoding="utf-8"
    )

    status = cpr.main(["--root", str(root), "--allowlist", str(allowlist)])

    assert status == 0
    assert capsys.readouterr().out.startswith("Package_Rename_Check passed")


@pytest.mark.parametrize(
    ("content", "kind"),
    [
        (f"import {LEGACY_PKG}\\n", "import"),
        (f'command = "python -m {LEGACY_PKG}.workers.celery_app"\\n', "module_path"),
    ],
    ids=["import-statement", "module-path"],
)
def test_req_34_20_cli_fixture_fails_outside_allowlist_and_passes_inside(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str, kind: str
):
    """Requirement 34.20: the CLI reports both required fixture forms and honors exact entries."""
    root = tmp_path / "tree"
    allowed_path = "luim/compat/legacy.py"
    entry = {
        "path": allowed_path,
        "text": content.rstrip("\\n"),
        "kind": "legacy_alias",
        "reason": "Req 34.20 fixture",
    }
    _write_tree(root, {"docs/notes.md": content, allowed_path: content})
    allowlist = tmp_path / "allowlist.json"
    allowlist.write_text(
        json.dumps({"version": 1, "directories": [".kiro/"], "entries": [entry]}), encoding="utf-8"
    )

    status = cpr.main(["--root", str(root), "--allowlist", str(allowlist)])

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out.splitlines() == [
        f"docs/notes.md:1: {kind}: {LEGACY_PKG} | {content.rstrip()}"
    ]


@pytest.mark.parametrize(
    "document",
    [
        {"version": 2, "directories": [], "entries": []},
        {"version": 1, "directories": [], "entries": [{"path": "docs/a.md", "text": "x", "kind": "unknown", "reason": "r"}]},
        {"version": 1, "directories": [], "entries": [], "extra": True},
    ],
    ids=["unsupported-version", "unknown-kind", "extra-top-level-key"],
)
def test_invalid_allowlist_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str], document: dict):
    allowlist = tmp_path / "allowlist.json"
    allowlist.write_text(json.dumps(document), encoding="utf-8")

    status = cpr.main(["--root", str(tmp_path), "--allowlist", str(allowlist)])

    captured = capsys.readouterr()
    assert status == 2
    assert "Package_Rename_Check cannot run" in captured.err
    assert captured.out == ""
