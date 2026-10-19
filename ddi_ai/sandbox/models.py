"""Sandbox data models (tasks 16.1-16.3; Req 4.3, 16).

* :class:`SandboxSpec` is the per-lesson practice environment written by the
  Sandbox Builder to ``courses/<slug>/sandboxes/<lesson_id>.json``: image (from
  a per-environment allow-list), starter files, tasks with progressive hints,
  validator scripts, a reference solution, resources and TTL.
* :class:`ValidationResult` is what :meth:`SandboxManager.validate_completion`
  returns after running a validator inside the sandbox.

Every model forbids unknown keys (:class:`~ddi_ai.models.base.DomainModel`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath
from typing import Literal, get_args

from pydantic import Field, StrictBool, field_validator, model_validator

from ddi_ai.models.base import DomainModel, Identifier, NonEmptyStr, find_duplicates

SandboxEnvironment = Literal[
    "docker", "python", "node", "linux-shell", "git", "sql", "spreadsheet", "documents"
]
ENVIRONMENTS: tuple[str, ...] = get_args(SandboxEnvironment)
SpecSource = Literal["llm", "fallback"]

# Learner images allowed per environment; the first entry is the default.
# Only official / widely used images with pinned major tags.
IMAGE_ALLOW_LIST: dict[str, tuple[str, ...]] = {
    "docker": ("docker:27-cli",),  # talks to the dind sidecar over the sandbox network
    "python": ("python:3.12-slim",),
    "node": ("node:22-slim",),
    "linux-shell": ("alpine:3.20", "debian:12-slim", "ubuntu:24.04"),
    "git": ("alpine/git:2.45.2",),
    "sql": ("python:3.12-slim",),  # sqlite via `python -m sqlite3` (3.12+)
    "spreadsheet": ("python:3.12-slim",),
    "documents": ("python:3.12-slim",),
}
DEFAULT_IMAGE: dict[str, str] = {env: images[0] for env, images in IMAGE_ALLOW_LIST.items()}
# Images that ship bash; everything else gets POSIX sh validators only.
IMAGES_WITH_BASH = frozenset({"python:3.12-slim", "node:22-slim", "debian:12-slim", "ubuntu:24.04"})

DIND_IMAGE = "docker:27-dind"
REGISTRY_IMAGE = "registry:2"
SIDECAR_IMAGES = frozenset({DIND_IMAGE, REGISTRY_IMAGE})

WORKDIR = "/workspace"
TOOLS_DIR = "/opt/ddi"  # root-owned: validators live here, learners cannot edit them
SANDBOX_UID = 1000
SANDBOX_GID = 1000

MAX_STARTER_FILES = 40
MAX_FILE_BYTES = 256 * 1024
MAX_SCRIPT_CHARS = 20_000
MIN_TTL_MINUTES = 5
MAX_TTL_MINUTES = 240
DEFAULT_TTL_MINUTES = 60

_LESSON_ID = r"^s(\d{2})e(\d{2})$"
_SHEBANGS: dict[str, str] = {
    "#!/bin/sh": "sh",
    "#!/usr/bin/env sh": "sh",
    "#!/bin/bash": "bash",
    "#!/usr/bin/env bash": "bash",
}


def interpreter_for(script: str) -> str | None:
    """``"sh"`` / ``"bash"`` from the script's shebang, None when missing or unknown."""
    first = script.lstrip("\ufeff").split("\n", 1)[0].strip()
    first = re.sub(r"\s+", " ", first)
    if first.endswith(" -e") or first.endswith(" -eu"):
        first = first.rsplit(" ", 1)[0]
    return _SHEBANGS.get(first)


def safe_relative_path(value: str) -> str:
    """Normalize a workspace-relative POSIX path; reject absolute paths and ``..``."""
    cleaned = value.replace("\\", "/").strip()
    pure = PurePosixPath(cleaned)
    if not cleaned or pure.is_absolute() or (len(cleaned) > 1 and cleaned[1] == ":"):
        raise ValueError(f"path must be relative to {WORKDIR}: {value!r}")
    parts = [p for p in pure.parts if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"path may not be empty or contain '..': {value!r}")
    return "/".join(parts)


# --------------------------------------------------------------------- spec


class StarterFile(DomainModel):
    """A file placed in ``/workspace`` before the learner starts (Req 16.10)."""

    path: str  # relative to /workspace
    content: str = Field(max_length=MAX_FILE_BYTES)
    executable: bool = False

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        return safe_relative_path(value)


class SandboxResources(DomainModel):
    cpus: float = Field(default=1.0, gt=0, le=4)
    memory_mb: int = Field(default=1024, ge=64, le=8192)
    disk_mb: int = Field(default=1024, ge=16, le=8192)  # size of the tmpfs-backed workspace
    pids_limit: int = Field(default=256, ge=16, le=4096)


class ValidatorScript(DomainModel):
    """Executable check of real sandbox state (Req 16.12).

    Must print exactly one JSON object on stdout::

        {"passed": bool, "checks": [{"name": str, "passed": bool, "message": str}]}
    """

    id: Identifier
    filename: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*\.sh$", max_length=80)
    content: str = Field(min_length=1, max_length=MAX_SCRIPT_CHARS)
    timeout_seconds: int = Field(default=30, ge=1, le=120)

    @field_validator("content")
    @classmethod
    def _shebang(cls, value: str) -> str:
        value = value.replace("\r\n", "\n")
        if interpreter_for(value) is None:
            raise ValueError("validator must start with #!/bin/sh or #!/bin/bash (or /usr/bin/env)")
        return value

    @property
    def interpreter(self) -> str:
        return interpreter_for(self.content) or "sh"


class SandboxTask(DomainModel):
    id: Identifier
    title: NonEmptyStr
    instruction: NonEmptyStr
    hints: list[NonEmptyStr] = Field(default_factory=list, max_length=5)  # progressive, Req 16.10
    validator_id: Identifier


class SandboxSpec(DomainModel):
    """Per-lesson sandbox specification (design.md "Sandbox Specification")."""

    schema_version: Literal[1] = 1
    lesson_id: str = Field(pattern=_LESSON_ID)
    title: NonEmptyStr
    environment: SandboxEnvironment
    image: NonEmptyStr
    starter_files: list[StarterFile] = Field(default_factory=list, max_length=MAX_STARTER_FILES)
    tasks: list[SandboxTask] = Field(min_length=1, max_length=10)
    validators: list[ValidatorScript] = Field(min_length=1, max_length=10)
    reference_solution: str | None = Field(default=None, max_length=MAX_SCRIPT_CHARS)  # Req 16.15
    resources: SandboxResources = Field(default_factory=SandboxResources)
    ttl_minutes: int = Field(default=DEFAULT_TTL_MINUTES, ge=MIN_TTL_MINUTES, le=MAX_TTL_MINUTES)
    allow_egress: bool = False  # Req 16.6: outbound network blocked by default
    requires_dind: bool = False
    registry: bool = False  # local registry:2 sidecar reachable as registry:5000
    read_only_rootfs: bool = True
    source: SpecSource = "llm"
    notes: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistency(self) -> SandboxSpec:
        allowed = IMAGE_ALLOW_LIST[self.environment]
        if self.image not in allowed:
            raise ValueError(
                f"image {self.image!r} is not allowed for environment {self.environment!r}; "
                f"allowed: {list(allowed)}"
            )
        if self.environment == "docker" and not self.requires_dind:
            raise ValueError("docker environment needs requires_dind (the learner CLI talks to a dind daemon)")
        if self.requires_dind and self.environment != "docker":
            raise ValueError("requires_dind is only valid for the docker environment")
        if self.registry and not self.requires_dind:
            raise ValueError("a registry sidecar is only useful with requires_dind")
        for what, ids in (
            ("validator", [v.id for v in self.validators]),
            ("validator filename", [v.filename for v in self.validators]),
            ("task", [t.id for t in self.tasks]),
            ("starter file path", [f.path for f in self.starter_files]),
        ):
            dupes = find_duplicates(ids)
            if dupes:
                raise ValueError(f"duplicate {what}s: {dupes}")
        known = {v.id for v in self.validators}
        missing = sorted({t.validator_id for t in self.tasks} - known)
        if missing:
            raise ValueError(f"tasks reference unknown validators: {missing}")
        if self.image not in IMAGES_WITH_BASH:
            bash = [v.id for v in self.validators if v.interpreter == "bash"]
            if bash:
                raise ValueError(f"image {self.image!r} has no bash; use #!/bin/sh for validators {bash}")
        return self

    def validator(self, validator_id: str) -> ValidatorScript:
        for v in self.validators:
            if v.id == validator_id:
                return v
        raise KeyError(f"no validator {validator_id!r} in sandbox spec for {self.lesson_id}")

    @property
    def ttl_seconds(self) -> int:
        return self.ttl_minutes * 60


# ---------------------------------------------------------------- results


class ValidatorCheck(DomainModel):
    name: NonEmptyStr
    passed: StrictBool
    message: str = ""


class ValidatorOutput(DomainModel):
    """The exact JSON a validator must print (parsed strictly)."""

    passed: StrictBool
    checks: list[ValidatorCheck] = Field(min_length=1)
    message: str | None = None


class ValidationResult(DomainModel):
    """Outcome of one validator run. Malformed output and timeouts are failures."""

    validator_id: str
    passed: bool
    checks: list[ValidatorCheck] = Field(default_factory=list)
    error: str | None = None  # why the run was not trusted (malformed JSON, timeout, ...)
    exit_code: int | None = None
    duration_seconds: float = 0.0
    timed_out: bool = False


@dataclass(frozen=True)
class ExecResult:
    stdout: str
    stderr: str
    exit_code: int
    duration_seconds: float
    timed_out: bool = False


@dataclass
class SandboxHandle:
    """A running sandbox. Everything is also discoverable by the ``ddi.sandbox.id`` label."""

    sandbox_id: str
    lesson_id: str
    container_id: str
    container_name: str
    network_name: str
    volumes: list[str]
    created_at: datetime
    expires_at: datetime
    spec: SandboxSpec
    sidecars: dict[str, str] = field(default_factory=dict)  # role -> container id
    workdir: str = WORKDIR


__all__ = [
    "DEFAULT_IMAGE",
    "DEFAULT_TTL_MINUTES",
    "DIND_IMAGE",
    "ENVIRONMENTS",
    "IMAGES_WITH_BASH",
    "IMAGE_ALLOW_LIST",
    "REGISTRY_IMAGE",
    "SANDBOX_GID",
    "SANDBOX_UID",
    "SIDECAR_IMAGES",
    "TOOLS_DIR",
    "WORKDIR",
    "ExecResult",
    "SandboxEnvironment",
    "SandboxHandle",
    "SandboxResources",
    "SandboxSpec",
    "SandboxTask",
    "StarterFile",
    "ValidationResult",
    "ValidatorCheck",
    "ValidatorOutput",
    "ValidatorScript",
    "interpreter_for",
    "safe_relative_path",
]
