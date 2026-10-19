"""Validator output parsing and script safety checks (tasks 16.2, 16.3; Req 16.12).

* :func:`parse_validator_output` is strict: stdout must be exactly one JSON
  object matching :class:`~ddi_ai.sandbox.models.ValidatorOutput`. Anything
  else (prose, two objects, ``"passed": "true"``, a passing result with a
  failing check, a zero exit code mismatch) is a *failed* validation.
* :func:`lint_script` is a sanity check for generated validator / solution
  scripts. It is not a sandbox escape defence (the container is), it just
  rejects obviously wrong or destructive scripts before they are stored.
"""

from __future__ import annotations

import json
import re

from pydantic import ValidationError

from ddi_ai.sandbox.models import (
    ExecResult,
    ValidationResult,
    ValidatorOutput,
    interpreter_for,
)

MAX_OUTPUT_CHARS = 64_000
# Hosts a validator may contact without egress: the sandbox's own sidecars.
INTERNAL_HOSTS = frozenset({"registry", "docker", "localhost", "127.0.0.1"})
TIMEOUT_EXIT_CODES = frozenset({124, 143})  # coreutils timeout / busybox timeout (SIGTERM)

_DESTRUCTIVE: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\brm\s+(?:-[A-Za-z-]+\s+)*(?:--no-preserve-root\s+)?(?:-[A-Za-z-]+\s+)*/(?:\*|\s|;|$)", re.M),
     "deletes the root filesystem (rm -rf /)"),
    (re.compile(r"--no-preserve-root"), "uses --no-preserve-root"),
    (re.compile(r":\s*\(\s*\)\s*\{[^}]*:\s*\|\s*:"), "contains a fork bomb"),
    (re.compile(r"\bmkfs(?:\.\w+)?\b"), "formats a filesystem"),
    (re.compile(r"\bdd\b[^\n]*\bof=/dev/"), "writes to a raw device"),
    (re.compile(r"\b(?:shutdown|reboot|halt|poweroff)\b"), "shuts the machine down"),
    (re.compile(r"docker\.sock"), "references the Docker socket"),
    (re.compile(r"\bchmod\s+(?:-R\s+)?[0-7]*777\s+/(?:\s|$)"), "makes / world-writable"),
)
_NETWORK_INSTALLS = re.compile(
    r"\b(?:pip3?\s+install|npm\s+(?:install|i)\b|yarn\s+add|apk\s+add|apt(?:-get)?\s+install|git\s+clone\s+\S*://)"
)
_NETWORK_TOOLS = re.compile(r"\b(?:curl|wget|nc|ncat|ssh|scp|telnet|ftp)\b")
_URL_HOST = re.compile(r"\b[a-z][a-z0-9+.-]*://(?:[^@/\s\"']*@)?([^/:\s\"'?#]+)", re.I)


def lint_script(
    content: str, *, allow_egress: bool = False, require_json: bool = True, has_bash: bool = True
) -> list[str]:
    """Problems with a generated validator (or solution when ``require_json=False``). Empty = ok."""
    problems: list[str] = []
    interpreter = interpreter_for(content)
    if interpreter is None:
        problems.append("missing or unsupported shebang (use #!/bin/sh or #!/bin/bash)")
    elif interpreter == "bash" and not has_bash:
        problems.append("uses bash but the image only has POSIX sh")
    for pattern, why in _DESTRUCTIVE:
        if pattern.search(content):
            problems.append(why)
    if not allow_egress:
        if _NETWORK_INSTALLS.search(content):
            problems.append("installs packages / clones over the network but the sandbox has no egress")
        external = sorted({h.lower() for h in _URL_HOST.findall(content)} - INTERNAL_HOSTS)
        if external:
            problems.append(f"contacts external hosts without egress: {external}")
        elif _NETWORK_TOOLS.search(content) and not _URL_HOST.search(content):
            # e.g. `nc example.com 80` or `ssh host`: no URL to prove the target is internal
            for match in re.finditer(r"\b(?:nc|ncat|ssh|scp|telnet|ftp)\s+(?:-\S+\s+)*([A-Za-z0-9.-]+)", content):
                if match.group(1).lower() not in INTERNAL_HOSTS:
                    problems.append(f"network call to {match.group(1)!r} without egress")
                    break
    if require_json and '"passed"' not in content:
        problems.append('does not print the {"passed": ..., "checks": [...]} JSON result')
    return problems


def parse_validator_output(stdout: str) -> ValidatorOutput:
    """Strictly parse validator stdout. Raises ``ValueError`` when it is not one valid object."""
    text = stdout.strip()
    if not text:
        raise ValueError("validator printed nothing")
    if len(text) > MAX_OUTPUT_CHARS:
        raise ValueError(f"validator output is larger than {MAX_OUTPUT_CHARS} characters")
    try:
        data = json.loads(text)  # the whole stdout must be one JSON document
    except json.JSONDecodeError as exc:
        raise ValueError(f"validator output is not a single JSON object: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ValueError("validator output must be a JSON object")
    try:
        # JSON-mode strict validation: no "true" -> True or 1 -> True coercion.
        return ValidatorOutput.model_validate_json(text, strict=True)
    except ValidationError as exc:
        raise ValueError(f"validator output does not match the schema: {exc.errors()[0]['msg']}") from exc


def result_from_exec(validator_id: str, run: ExecResult, *, timeout_seconds: float) -> ValidationResult:
    """Turn a validator exec into a :class:`ValidationResult` (fail closed)."""
    base = {
        "validator_id": validator_id,
        "exit_code": run.exit_code,
        "duration_seconds": round(run.duration_seconds, 3),
    }
    timed_out = run.timed_out or (
        run.exit_code in TIMEOUT_EXIT_CODES and run.duration_seconds >= timeout_seconds * 0.9
    )
    if timed_out:
        return ValidationResult(
            **base, passed=False, timed_out=True, error=f"validator timed out after {timeout_seconds:g}s"
        )
    try:
        out = parse_validator_output(run.stdout)
    except ValueError as exc:
        return ValidationResult(**base, passed=False, error=f"malformed validator output: {exc}")
    passed = out.passed
    error: str | None = None
    if passed and not all(c.passed for c in out.checks):
        passed, error = False, "validator reported passed=true with failing checks"
    elif passed and run.exit_code != 0:
        passed, error = False, f"validator reported passed=true but exited with {run.exit_code}"
    return ValidationResult(**base, passed=passed, checks=list(out.checks), error=error)


__all__ = [
    "INTERNAL_HOSTS",
    "TIMEOUT_EXIT_CODES",
    "lint_script",
    "parse_validator_output",
    "result_from_exec",
]
