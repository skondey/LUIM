"""Fail when a dependency or base image is not pinned (paid-access task 25.2; Req 23.6).

Rules, each offender is printed with its file (and line where known):

* every ``requirements*.txt`` at the repo root pins each requirement with ``==``
  (ranges, bare names, editable installs and direct URLs are named one by one)
  and carries ``--hash=`` lines (``pip-compile --generate-hashes``); missing
  hashes are summarised once per file to keep the output readable;
* ``frontend/package-lock.json`` exists;
* ``frontend/package.json`` ``dependencies`` / ``devDependencies`` /
  ``optionalDependencies`` use exact versions only (no ``^``, ``~``, ranges,
  ``x``, ``*``, ``latest``, tags or URLs);
* every ``Dockerfile*`` / ``*.Dockerfile`` (outside vendored, generated and
  course-content directories) has ``FROM`` images with an explicit tag that is
  not ``latest``, not floating (``lts``, ``alpine``) and not major-only
  (``node:20``, ``node:20-alpine``). ``@sha256:`` digests, ``scratch`` and
  references to an earlier build stage pass. Global ``ARG`` defaults are
  substituted; an unresolved variable fails.

Exit status: 0 all pinned, 1 at least one offender.

Usage::

    python scripts/check_pins.py
    python scripts/check_pins.py --root path/to/checkout
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

PACKAGE_JSON = Path("frontend") / "package.json"
PACKAGE_LOCK = Path("frontend") / "package-lock.json"
NPM_SECTIONS = ("dependencies", "devDependencies", "optionalDependencies")
HASH_SAMPLE = 3

# Not scanned for Dockerfiles: VCS/tool caches, vendored packages, build output and
# generated course content under storage/ (sandbox exercises, not Platform images).
EXCLUDED_DIRS = frozenset(
    {
        ".git", ".hg", ".venv", "venv", "env", "node_modules", "dist", "build", "storage",
        ".hypothesis", ".pytest_cache", "__pycache__", ".mypy_cache", ".ruff_cache", ".tox", ".kiro",
    }
)

_COMMENT = re.compile(r"(?:^|\s+)#.*$")
_REQ_NAME = re.compile(r"^(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(?:\[[^\]]*\])?\s*(?P<spec>.*)$")
_EXACT_PIP = re.compile(r"==\s*[0-9A-Za-z][0-9A-Za-z.+!_-]*")
_EXACT_NPM = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
_VARIABLE = re.compile(r"\$\{(\w+)(?::-([^}]*))?\}|\$(\w+)")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_VERSION = re.compile(r"\d+(?:\.\d+)*")


@dataclass(frozen=True)
class Offender:
    path: str
    line: int | None
    message: str

    def __str__(self) -> str:
        where = f"{self.path}:{self.line}" if self.line is not None else self.path
        return f"{where}: {self.message}"


# ---------------------------------------------------------------- requirements


def _logical_lines(text: str) -> Iterator[tuple[int, str]]:
    """``(first line number, text)`` with comments removed and ``\\`` continuations joined."""
    parts: list[str] = []
    start = 0
    for number, raw in enumerate(text.splitlines(), start=1):
        line = _COMMENT.sub("", raw).rstrip()
        if not parts:
            start = number
        if line.endswith("\\"):
            parts.append(line[:-1])
            continue
        parts.append(line)
        joined = " ".join(p.strip() for p in parts).strip()
        parts = []
        if joined:
            yield start, joined
    if parts:
        joined = " ".join(p.strip() for p in parts).strip()
        if joined:
            yield start, joined


def check_requirements(text: str, path: str) -> list[Offender]:
    """Unpinned requirements (one offender each) plus one summary of requirements without ``--hash``."""
    offenders: list[Offender] = []
    unhashed: list[tuple[int, str]] = []
    for number, line in _logical_lines(text):
        if line.startswith("-"):
            option = line.split(None, 1)[0].split("=", 1)[0]
            if option in ("-e", "--editable"):
                offenders.append(Offender(path, number, f"{line!r} is an editable install, not a pinned version"))
            continue  # -r / -c / --index-url and other pip options
        requirement, *rest = re.split(r"\s+(?=--)", line, maxsplit=1)
        options = rest[0] if rest else ""
        requirement = requirement.split(";", 1)[0].strip()
        if "--hash=" not in options:
            unhashed.append((number, requirement))
        if "@" in requirement or "://" in requirement or requirement.startswith((".", "/")):
            offenders.append(Offender(path, number, f"{requirement!r} is a direct reference, not a pinned version"))
            continue
        match = _REQ_NAME.match(requirement)
        spec = match.group("spec").strip() if match else requirement
        if match is None or not _EXACT_PIP.fullmatch(spec):
            found = spec or "no version"
            name = match.group("name") if match else requirement
            offenders.append(Offender(path, number, f"{name} is not pinned with == (found {found!r})"))
    if unhashed:
        sample = ", ".join(f"line {n} {req}" for n, req in unhashed[:HASH_SAMPLE])
        more = ", ..." if len(unhashed) > HASH_SAMPLE else ""
        offenders.append(
            Offender(
                path,
                unhashed[0][0],
                f"{len(unhashed)} requirement(s) without --hash ({sample}{more}); "
                "regenerate with pip-compile --generate-hashes",
            )
        )
    return offenders


# ---------------------------------------------------------------- npm


def check_package_json(text: str, path: str) -> list[Offender]:
    """Each non-exact version in the npm dependency sections."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return [Offender(path, exc.lineno, f"invalid JSON ({exc.msg})")]
    if not isinstance(data, dict):
        return [Offender(path, None, "top level is not a JSON object")]
    offenders: list[Offender] = []
    for section in NPM_SECTIONS:
        deps = data.get(section)
        if deps is None:
            continue
        if not isinstance(deps, dict):
            offenders.append(Offender(path, None, f"{section} is not an object"))
            continue
        for name, spec in deps.items():
            if not isinstance(spec, str) or not _EXACT_NPM.fullmatch(spec.strip()):
                offenders.append(Offender(path, None, f"{section}.{name}: {spec!r} is not an exact version"))
    return offenders


# ---------------------------------------------------------------- Dockerfiles


def _instructions(text: str) -> Iterator[tuple[int, str]]:
    """``(first line number, instruction)`` with ``\\`` continuations joined and comment lines dropped."""
    parts: list[str] = []
    start = 0
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not parts:
            start = number
        if line.endswith("\\"):
            parts.append(line[:-1].strip())
            continue
        parts.append(line)
        yield start, " ".join(p for p in parts if p)
        parts = []
    if parts:
        yield start, " ".join(p for p in parts if p)


def _substitute(value: str, args: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(3)
        if name in args:
            return args[name]
        if match.group(2) is not None:
            return match.group(2)
        return match.group(0)

    return _VARIABLE.sub(replace, value)


def image_problem(image: str, stages: set[str]) -> str | None:
    """Why the ``FROM`` image is not pinned, or ``None`` when it is."""
    if "$" in image:
        return "uses an unresolved build variable"
    lowered = image.lower()
    if lowered == "scratch" or lowered in stages:
        return None
    if "@" in image:
        digest = image.split("@", 1)[1]
        return None if _DIGEST.fullmatch(digest) else f"digest {digest!r} is not a sha256 digest"
    last = image.rsplit("/", 1)[-1]
    if ":" not in last:
        return "has no tag (defaults to latest)"
    tag = last.split(":", 1)[1]
    if tag.lower() == "latest":
        return "uses the latest tag"
    version = _VERSION.search(tag)
    if version is None:
        return f"tag {tag!r} has no version number (floating tag)"
    number = version.group(0)
    if "." not in number and len(number) < 8:  # 8+ digits: a date stamp such as 20240101
        return f"tag {tag!r} is major-only; pin at least major.minor"
    return None


def check_dockerfile(text: str, path: str) -> list[Offender]:
    """Each ``FROM`` whose image is not pinned to a specific version or digest."""
    offenders: list[Offender] = []
    global_args: dict[str, str] = {}
    stages: set[str] = set()
    seen_from = False
    for number, instruction in _instructions(text):
        tokens = instruction.split()
        keyword = tokens[0].upper()
        if keyword == "ARG" and not seen_from:
            for token in tokens[1:]:
                name, sep, value = token.partition("=")
                if sep:
                    global_args[name] = value.strip("'\"")
            continue
        if keyword != "FROM":
            continue
        seen_from = True
        rest = [t for t in tokens[1:] if not t.startswith("--")]
        if not rest:
            offenders.append(Offender(path, number, "FROM has no image"))
            continue
        image = rest[0]
        problem = image_problem(_substitute(image, global_args), stages)
        if problem is not None:
            offenders.append(Offender(path, number, f"FROM {image} {problem}"))
        if len(rest) >= 3 and rest[1].lower() == "as":
            stages.add(rest[2].lower())
    return offenders


def find_dockerfiles(root: Path) -> list[Path]:
    found: list[Path] = []
    for directory, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIRS)
        for name in sorted(filenames):
            if name.startswith("Dockerfile") or name.lower().endswith(".dockerfile"):
                found.append(Path(directory) / name)
    return found


# ---------------------------------------------------------------- repo


def _rel(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _read(path: Path, root: Path) -> tuple[str | None, Offender | None]:
    try:
        return path.read_text(encoding="utf-8"), None
    except (OSError, UnicodeDecodeError) as exc:
        return None, Offender(_rel(path, root), None, f"cannot read ({type(exc).__name__})")


def check_repo(root: Path) -> list[Offender]:
    offenders: list[Offender] = []

    requirements = sorted(root.glob("requirements*.txt"))
    if not requirements:
        offenders.append(Offender("requirements*.txt", None, "no requirements file found at the repo root"))
    for path in requirements:
        text, error = _read(path, root)
        offenders.extend([error] if error else check_requirements(text or "", _rel(path, root)))

    if not (root / PACKAGE_LOCK).is_file():
        offenders.append(Offender(PACKAGE_LOCK.as_posix(), None, "missing; commit the npm lock file (npm install)"))
    package_json = root / PACKAGE_JSON
    if not package_json.is_file():
        offenders.append(Offender(PACKAGE_JSON.as_posix(), None, "missing"))
    else:
        text, error = _read(package_json, root)
        offenders.extend([error] if error else check_package_json(text or "", PACKAGE_JSON.as_posix()))

    for path in find_dockerfiles(root):
        text, error = _read(path, root)
        offenders.extend([error] if error else check_dockerfile(text or "", _rel(path, root)))
    return offenders


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root (default: this checkout)")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    offenders = check_repo(root)
    for offender in offenders:
        print(f"check_pins: FAIL {offender}", file=sys.stderr)
    if offenders:
        print(f"check_pins: {len(offenders)} unpinned item(s)", file=sys.stderr)
        return 1
    print("check_pins: OK all dependencies and base images are pinned")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
