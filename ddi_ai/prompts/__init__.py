"""Versioned prompt templates.

Prompts live in ``ddi_ai/prompts/<agent>/<version>/<name>.md`` so a prompt change
is a new version directory rather than an in-place edit. Templates use
``{{placeholder}}`` markers (see :func:`render_prompt`), which leaves JSON braces
in the prompt text untouched.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

PROMPTS_ROOT = Path(__file__).resolve().parent
_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


class PromptNotFoundError(FileNotFoundError):
    """The requested prompt file does not exist."""


def _check_segment(kind: str, value: str) -> str:
    if not isinstance(value, str) or not _SEGMENT.fullmatch(value):
        raise ValueError(f"invalid prompt {kind} {value!r}: use letters, digits, '_' or '-' only")
    return value


@lru_cache(maxsize=128)
def load_prompt(agent: str, name: str, version: str = "v1") -> str:
    """Return the text of ``<agent>/<version>/<name>.md``.

    Raises:
        ValueError: a path segment is not a plain name (e.g. contains ``..`` or ``/``).
        PromptNotFoundError: the file does not exist.
    """
    parts = [_check_segment("agent", agent), _check_segment("version", version), _check_segment("name", name)]
    path = PROMPTS_ROOT.joinpath(parts[0], parts[1], f"{parts[2]}.md").resolve()
    if PROMPTS_ROOT not in path.parents:  # defense in depth
        raise ValueError(f"prompt path escapes the prompts package: {path}")
    if not path.is_file():
        raise PromptNotFoundError(f"prompt not found: {agent}/{version}/{name}.md")
    return path.read_text(encoding="utf-8")


def render_prompt(template: str, **values: object) -> str:
    """Fill ``{{key}}`` placeholders. Unknown placeholders raise ``KeyError``."""

    def sub(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            raise KeyError(f"missing prompt variable {key!r}")
        return str(values[key])

    return _PLACEHOLDER.sub(sub, template)


__all__ = ["PROMPTS_ROOT", "PromptNotFoundError", "load_prompt", "render_prompt"]
