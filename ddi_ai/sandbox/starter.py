"""Starter-file templates, example validators and in-memory tar archives (task 16.2).

Layout (shipped as package data)::

    ddi_ai/sandbox/templates/<environment>/...   starter files, copied to /workspace
    ddi_ai/sandbox/validators/<environment>.sh   example validator for that template
    ddi_ai/sandbox/validators/<environment>.solution.sh   reference solution

Files reach a container through :func:`build_archive` + the Docker
``put_archive`` API (a tar built in memory), never through host bind mounts.
"""

from __future__ import annotations

import io
import tarfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from ddi_ai.sandbox.models import (
    ENVIRONMENTS,
    SANDBOX_GID,
    SANDBOX_UID,
    StarterFile,
    ValidatorScript,
    safe_relative_path,
)

PACKAGE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = PACKAGE_DIR / "templates"
VALIDATORS_DIR = PACKAGE_DIR / "validators"
EXECUTABLE_SUFFIXES = (".sh",)


class TemplateNotFoundError(LookupError):
    """No starter template / validator exists for an environment."""


@dataclass(frozen=True)
class ArchiveEntry:
    path: str  # relative path inside the archive
    data: bytes
    mode: int = 0o644


def _check_env(environment: str) -> str:
    if environment not in ENVIRONMENTS:
        raise TemplateNotFoundError(f"unknown sandbox environment {environment!r}; expected one of {ENVIRONMENTS}")
    return environment


def load_starter_files(environment: str) -> list[StarterFile]:
    """Starter files of ``templates/<environment>/`` (sorted by path)."""
    base = TEMPLATES_DIR / _check_env(environment)
    if not base.is_dir():
        raise TemplateNotFoundError(f"no starter template for {environment!r} at {base}")
    files: list[StarterFile] = []
    for path in sorted(p for p in base.rglob("*") if p.is_file()):
        rel = path.relative_to(base).as_posix()
        if "__pycache__" in rel:
            continue
        content = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        files.append(StarterFile(path=rel, content=content, executable=rel.endswith(EXECUTABLE_SUFFIXES)))
    return files


def load_validator(environment: str, *, validator_id: str | None = None, timeout_seconds: int = 30) -> ValidatorScript:
    """The example validator ``validators/<environment>.sh``."""
    path = VALIDATORS_DIR / f"{_check_env(environment)}.sh"
    if not path.is_file():
        raise TemplateNotFoundError(f"no example validator for {environment!r} at {path}")
    return ValidatorScript(
        id=validator_id or f"{environment}-check",
        filename=path.name,
        content=path.read_text(encoding="utf-8").replace("\r\n", "\n"),
        timeout_seconds=timeout_seconds,
    )


def load_reference_solution(environment: str) -> str | None:
    path = VALIDATORS_DIR / f"{_check_env(environment)}.solution.sh"
    return path.read_text(encoding="utf-8").replace("\r\n", "\n") if path.is_file() else None


def build_archive(
    entries: Iterable[ArchiveEntry], *, uid: int = SANDBOX_UID, gid: int = SANDBOX_GID, dir_mode: int = 0o755
) -> bytes:
    """An uncompressed tar (bytes) with the entries and their parent directories.

    Ownership is set explicitly so files belong to the sandbox user (or root
    for validators); paths are re-checked so nothing escapes the target dir.
    """
    buf = io.BytesIO()
    now = int(time.time())
    seen_dirs: set[str] = set()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for entry in entries:
            rel = safe_relative_path(entry.path)
            parts = rel.split("/")
            for i in range(1, len(parts)):
                d = "/".join(parts[:i])
                if d not in seen_dirs:
                    seen_dirs.add(d)
                    info = tarfile.TarInfo(d)
                    info.type = tarfile.DIRTYPE
                    info.mode, info.uid, info.gid, info.mtime = dir_mode, uid, gid, now
                    tar.addfile(info)
            info = tarfile.TarInfo(rel)
            info.size = len(entry.data)
            info.mode, info.uid, info.gid, info.mtime = entry.mode, uid, gid, now
            tar.addfile(info, io.BytesIO(entry.data))
    return buf.getvalue()


def starter_archive(files: Iterable[StarterFile]) -> bytes:
    """Tar of starter files owned by the sandbox user (1000:1000)."""
    return build_archive(
        ArchiveEntry(f.path, f.content.encode("utf-8"), 0o755 if f.executable else 0o644) for f in files
    )


def validator_archive(validator: ValidatorScript) -> bytes:
    """Tar with ``validators/<filename>`` owned by root, so learners cannot edit it."""
    return build_archive(
        [ArchiveEntry(f"validators/{validator.filename}", validator.content.encode("utf-8"), 0o755)],
        uid=0,
        gid=0,
    )


__all__ = [
    "TEMPLATES_DIR",
    "VALIDATORS_DIR",
    "ArchiveEntry",
    "TemplateNotFoundError",
    "build_archive",
    "load_reference_solution",
    "load_starter_files",
    "load_validator",
    "starter_archive",
    "validator_archive",
]
