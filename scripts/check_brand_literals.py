#!/usr/bin/env python3
"""Brand_Literal_Check: fail when a Legacy_Brand_Literal is in a tracked file or path (LUIM rebrand, Req 2.1, 2.6 to 2.8).

The files come from ``git ls-files -z``, so untracked and ignored files are not scanned.
Each tracked path is matched as text. Each file is then read as bytes:

* A file that decodes as UTF-8 is text. Each match prints ``path:line: literal``.
* Any other file is binary. Each match prints ``path@offset: literal``, where the offset is a byte offset.
  PNG ``zTXt`` chunks and compressed ``iTXt`` chunks are inflated and scanned too. Their offset is the
  file offset of the chunk's length field.
* A match in a path prints ``path (file name): literal``.

The four patterns come from the rebrand design, Part H. They match case-insensitively for the two
"multi-word" names, where a space, a hyphen, an underscore or nothing separates the words, and
case-sensitively for the product name. Where matches overlap, the longest one is reported.

Files under an allowlisted directory are skipped. Any other match passes only when it lies inside an
occurrence of an allowlist entry for that exact file path and literal. The allowlist is
``scripts/brand_literals_allowlist.json``.

Exit status: 0 when every match is allowed, 1 when at least one match is reported (one line each on
stdout), 2 when the check cannot run (git missing, not a repository, unreadable or invalid allowlist,
or a PNG whose text chunks cannot be read).

Usage::

    python scripts/check_brand_literals.py
    python scripts/check_brand_literals.py --repo path/to/checkout --allowlist path/to/allowlist.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

DEFAULT_REPO = Path(__file__).resolve().parents[1]
DEFAULT_ALLOWLIST = Path(__file__).resolve().parent / "brand_literals_allowlist.json"

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_INFLATED_BYTES = 64 * 1024 * 1024

# Built from pieces so that this file does not match its own patterns.
_SEP = "[ _-]?"
_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile("desert" + _SEP + "diamond" + _SEP + "inc", re.IGNORECASE),
    re.compile("desert" + _SEP + "diamond", re.IGNORECASE),
    re.compile("discovery" + _SEP + "and" + _SEP + "pursuit", re.IGNORECASE),
    re.compile("DDI-" + "A[Ii]"),
)


class CheckError(Exception):
    """The check cannot run or cannot finish. The script exits with status 2."""


@dataclass(frozen=True)
class AllowEntry:
    path: str
    literal: str
    reason: str


@dataclass(frozen=True)
class Allowlist:
    directories: tuple[str, ...]
    entries: tuple[AllowEntry, ...]

    def covers_file(self, path: str) -> bool:
        return any(path.startswith(directory) for directory in self.directories)

    def literals_for(self, path: str) -> tuple[str, ...]:
        return tuple(entry.literal for entry in self.entries if entry.path == path)


def load_allowlist(path: Path) -> Allowlist:
    """Read and validate the allowlist. Raises CheckError when it is unusable."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CheckError(f"allowlist {path} cannot be read ({exc.strerror})") from exc
    except json.JSONDecodeError as exc:
        raise CheckError(f"allowlist {path} is not valid JSON ({exc})") from exc
    if not isinstance(raw, dict) or set(raw) != {"directories", "entries"}:
        raise CheckError(f"allowlist {path}: top-level keys must be exactly 'directories' and 'entries'")

    directories = raw["directories"]
    if not isinstance(directories, list) or not all(
        isinstance(item, str) and item.endswith("/") and item != "/" for item in directories
    ):
        raise CheckError(f"allowlist {path}: 'directories' must be a list of directory prefixes ending in '/'")

    entries_raw = raw["entries"]
    if not isinstance(entries_raw, list):
        raise CheckError(f"allowlist {path}: 'entries' must be a list")
    entries: list[AllowEntry] = []
    for index, item in enumerate(entries_raw):
        if not isinstance(item, dict) or set(item) != {"path", "literal", "reason"}:
            raise CheckError(f"allowlist {path}: entry {index} must have exactly the keys path, literal and reason")
        if not all(isinstance(item[key], str) and item[key].strip() for key in ("path", "literal", "reason")):
            raise CheckError(f"allowlist {path}: entry {index} has an empty or non-text field")
        entries.append(AllowEntry(path=item["path"], literal=item["literal"], reason=item["reason"]))

    return Allowlist(directories=tuple(directories), entries=tuple(entries))


def tracked_files(repo: Path) -> list[str]:
    """Paths from ``git ls-files -z``, as POSIX-style strings relative to the repository root."""
    if not repo.is_dir():
        raise CheckError(f"repository {repo} is not a directory")
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=repo,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise CheckError("git is not installed or not on PATH") from exc
    except OSError as exc:
        raise CheckError(f"git cannot be started ({exc.strerror})") from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise CheckError(f"git ls-files failed in {repo}: {detail}")
    return [os.fsdecode(raw) for raw in proc.stdout.split(b"\0") if raw]


def find_spans(text: str) -> list[tuple[int, int]]:
    """Non-overlapping spans of every Legacy_Brand_Literal match. The longest match wins at each position."""
    candidates: list[tuple[int, int]] = []
    for pattern in _PATTERNS:
        candidates.extend((m.start(), m.end()) for m in pattern.finditer(text))
    candidates.sort(key=lambda span: (span[0], -(span[1] - span[0])))
    chosen: list[tuple[int, int]] = []
    reach = -1
    for start, end in candidates:
        if start >= reach:
            chosen.append((start, end))
            reach = end
    return chosen


def _occurrences(text: str, literal: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    if not literal:
        return spans
    index = text.find(literal)
    while index != -1:
        spans.append((index, index + len(literal)))
        index = text.find(literal, index + 1)
    return spans


def unallowed_spans(text: str, literals: Sequence[str]) -> list[tuple[int, int]]:
    """Matches in ``text`` that do not lie inside an occurrence of any permitted literal."""
    permitted = [span for literal in literals for span in _occurrences(text, literal)]
    return [
        (start, end)
        for start, end in find_spans(text)
        if not any(p_start <= start and end <= p_end for p_start, p_end in permitted)
    ]


def _inflate(payload: bytes, name: str, offset: int) -> str:
    inflater = zlib.decompressobj()
    try:
        out = inflater.decompress(payload, MAX_INFLATED_BYTES)
    except zlib.error as exc:
        raise CheckError(f"{name}: compressed PNG text chunk at offset {offset} cannot be inflated ({exc})") from exc
    if inflater.unconsumed_tail or not inflater.eof:
        raise CheckError(f"{name}: compressed PNG text chunk at offset {offset} is incomplete or too large")
    return out.decode("utf-8", errors="replace")


def png_text_chunks(data: bytes, name: str) -> list[tuple[int, str]]:
    """Inflated text of every zTXt chunk and compressed iTXt chunk, with each chunk's offset.

    Returns an empty list for non-PNG data. Raises CheckError when the chunk structure is damaged,
    so that the check fails closed rather than skipping text it cannot read.
    """
    if not data.startswith(PNG_SIGNATURE):
        return []
    found: list[tuple[int, str]] = []
    pos = len(PNG_SIGNATURE)
    while True:
        if pos + 8 > len(data):
            raise CheckError(f"{name}: PNG chunk header at offset {pos} is truncated")
        length = int.from_bytes(data[pos : pos + 4], "big")
        kind = data[pos + 4 : pos + 8]
        body_start = pos + 8
        body_end = body_start + length
        if body_end + 4 > len(data):
            raise CheckError(f"{name}: PNG chunk {kind.decode('latin-1')} at offset {pos} is truncated")
        body = data[body_start:body_end]
        if kind == b"zTXt":
            nul = body.find(b"\0")
            if nul < 0 or nul + 2 > len(body) or body[nul + 1] != 0:
                raise CheckError(f"{name}: zTXt chunk at offset {pos} is malformed or uses an unknown method")
            found.append((pos, _inflate(body[nul + 2 :], name, pos)))
        elif kind == b"iTXt":
            nul = body.find(b"\0")
            if nul < 0 or nul + 3 > len(body):
                raise CheckError(f"{name}: iTXt chunk at offset {pos} is malformed")
            if body[nul + 1]:
                if body[nul + 2] != 0:
                    raise CheckError(f"{name}: iTXt chunk at offset {pos} uses an unknown method")
                language_end = body.find(b"\0", nul + 3)
                if language_end < 0:
                    raise CheckError(f"{name}: iTXt chunk at offset {pos} is malformed")
                translated_end = body.find(b"\0", language_end + 1)
                if translated_end < 0:
                    raise CheckError(f"{name}: iTXt chunk at offset {pos} is malformed")
                found.append((pos, _inflate(body[translated_end + 1 :], name, pos)))
        if kind == b"IEND":
            return found
        pos = body_end + 4


def scan_file(path: str, data: bytes, allowlist: Allowlist) -> list[str]:
    """Output lines for every unallowed match in one tracked file."""
    literals = allowlist.literals_for(path)
    lines = [f"{path} (file name): {path[s:e]}" for s, e in unallowed_spans(path, literals)]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        binary = data.decode("latin-1")
        lines.extend(f"{path}@{s}: {binary[s:e]}" for s, e in unallowed_spans(binary, literals))
        for offset, chunk_text in png_text_chunks(data, path):
            lines.extend(f"{path}@{offset}: {chunk_text[s:e]}" for s, e in unallowed_spans(chunk_text, literals))
        return lines
    for s, e in unallowed_spans(text, literals):
        line_number = text.count("\n", 0, s) + 1
        lines.append(f"{path}:{line_number}: {text[s:e]}")
    return lines


def scan_repo(repo: Path, allowlist: Allowlist) -> tuple[list[str], int]:
    """Scan every tracked file. Returns the output lines and the number of files scanned.

    A tracked path that is missing from the working tree (for example, a staged deletion) has no
    content to scan and is skipped.
    """
    lines: list[str] = []
    scanned = 0
    for name in tracked_files(repo):
        if allowlist.covers_file(name):
            continue
        full = repo / name
        if not full.is_file():
            continue
        try:
            data = full.read_bytes()
        except OSError as exc:
            raise CheckError(f"{name} cannot be read ({exc.strerror})") from exc
        scanned += 1
        lines.extend(scan_file(name, data, allowlist))
    return lines, scanned


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail when a Legacy_Brand_Literal appears in a tracked file or path.")
    parser.add_argument(
        "--repo",
        type=Path,
        default=DEFAULT_REPO,
        help="repository root whose tracked files are scanned (default: %(default)s)",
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
        lines, scanned = scan_repo(args.repo.resolve(), allowlist)
    except CheckError as exc:
        print(f"Brand_Literal_Check cannot run: {exc}", file=sys.stderr)
        return 2
    if lines:
        for line in lines:
            print(line)
        return 1
    print(f"Brand_Literal_Check passed: {scanned} tracked file(s) scanned.")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    except AttributeError:
        pass
    sys.exit(main())
