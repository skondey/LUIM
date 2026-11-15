#!/usr/bin/env python3
"""Package_Rename_Check: fail when the legacy package name appears outside the allowlist (LUIM rebrand, Req 34.15, 34.20).

Scans every tracked file for the lowercase legacy package name and the lowercase legacy hyphenated name, in file
contents and in file paths. The file list is ``git ls-files -z``; when git is unavailable or the root is not a git
work tree, the directory is walked instead and a warning goes to stderr. An occurrence passes only when it lies
inside an allowlisted occurrence of an entry for that file. The rules live in scripts/package_rename_common.py, and
the allowlist is scripts/package_rename_allowlist.json.

Output, one line per finding on stdout::

    path:line: kind: matched text | line text (at most 120 characters)
    path (file name): kind: matched text

``kind`` is ``import``, ``module_path`` or ``other``.

Exit status: 0 when there is no finding, 1 when there is at least one finding, 2 when the check cannot run (root not
a directory, allowlist missing or invalid, or a file cannot be read).

Usage::

    python scripts/check_package_rename.py
    python scripts/check_package_rename.py --root path/to/checkout --allowlist path/to/allowlist.json
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from package_rename_common import RenameCheckError, load_allowlist, scan_repository

DEFAULT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ALLOWLIST = Path(__file__).resolve().parent / "package_rename_allowlist.json"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail when the legacy package name appears outside the allowlist.")
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_ROOT,
        help="repository root whose files are scanned (default: %(default)s)",
    )
    parser.add_argument(
        "--allowlist",
        type=Path,
        default=DEFAULT_ALLOWLIST,
        help="allowlist JSON file (default: %(default)s)",
    )
    args = parser.parse_args(argv)
    try:
        allowlist = load_allowlist(args.allowlist)
        result = scan_repository(args.root.resolve(), allowlist)
    except RenameCheckError as exc:
        print(f"Package_Rename_Check cannot run: {exc}", file=sys.stderr)
        return 2
    if result.warning is not None:
        print(f"warning: {result.warning}", file=sys.stderr)
    if result.findings:
        for finding in result.findings:
            print(finding.render())
        return 1
    print(f"Package_Rename_Check passed: {result.scanned} file(s) scanned.")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    except AttributeError:
        pass
    sys.exit(main())
