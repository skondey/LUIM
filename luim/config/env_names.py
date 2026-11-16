"""Environment variable names: LUIM_ names, with the DDI_ names still read as a fallback.

Rules, applied to upper-cased names (Req 34.5 to 34.8):

* ``LUIM_X`` set, ``DDI_X`` unset: ``LUIM_X`` is used.
* ``LUIM_X`` unset, ``DDI_X`` set: the ``DDI_X`` value is used under ``LUIM_X``, and a
  ``deprecated`` notice is logged.
* both set: ``LUIM_X`` is used whatever the values, and an ``ignored`` notice is logged.
* neither set: nothing is used.

A name counts as set when it is present and its value is not blank, which is how the loader
already treats empty values. Notices name variables only, never values.

:func:`canonicalise` maps a whole environment mapping. :func:`read` serves a direct reader
that looks up one setting.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

__all__ = ["EnvNotice", "canonicalise", "log_notices", "luim_name", "read"]

LEGACY_PREFIX = "DDI_"
CURRENT_PREFIX = "LUIM_"

_logger = logging.getLogger(__name__)
_logged: set[tuple[str, str]] = set()
_logged_lock = threading.Lock()


def luim_name(name: str) -> str | None:
    """LUIM_Env_Name of a ``DDI_`` variable: ``DDI_X`` -> ``LUIM_X``, ``DDI__A__B`` -> ``LUIM__A__B``.

    Returns None for every other name. The name is upper-cased first, as the loader does.
    """
    upper = name.upper()
    if upper.startswith(LEGACY_PREFIX) and len(upper) > len(LEGACY_PREFIX):
        return CURRENT_PREFIX + upper[len(LEGACY_PREFIX):]
    return None


@dataclass(frozen=True)
class EnvNotice:
    """One deprecation or precedence warning about a ``DDI_`` variable. Holds names, never values."""

    kind: Literal["deprecated", "ignored"]
    legacy: str  # e.g. "DDI_DATA_KEK"
    current: str  # e.g. "LUIM_DATA_KEK"

    def message(self) -> str:
        if self.kind == "deprecated":
            return f"environment variable {self.legacy} is deprecated; use {self.current}"
        return f"environment variable {self.legacy} is ignored because {self.current} is set"


def _is_set(value: str | None) -> bool:
    return value is not None and value.strip() != ""


def _resolve(
    get: Callable[[str], str | None], legacy: str, current: str
) -> tuple[str | None, EnvNotice | None]:
    """The value to use under ``current`` (None when unset) and the notice for this pair."""
    current_value = get(current)
    legacy_value = get(legacy)
    if _is_set(current_value):
        if _is_set(legacy_value):
            return current_value, EnvNotice("ignored", legacy, current)
        return current_value, None
    if _is_set(legacy_value):
        return legacy_value, EnvNotice("deprecated", legacy, current)
    return None, None


def canonicalise(env: Mapping[str, str]) -> tuple[dict[str, str], tuple[EnvNotice, ...]]:
    """Return ``env`` with every ``DDI_`` name removed and its value moved to the LUIM name.

    Other keys pass through unchanged. The second item holds one notice per ``DDI_`` name that
    was set (deprecated or ignored). The function does not log; pass the notices to
    :func:`log_notices`.
    """
    upper = {k.upper(): v for k, v in env.items()}
    result = {k: v for k, v in env.items() if luim_name(k) is None}
    notices: list[EnvNotice] = []
    for current in dict.fromkeys(t for t in map(luim_name, env) if t is not None):
        legacy = LEGACY_PREFIX + current[len(CURRENT_PREFIX):]
        value, notice = _resolve(upper.get, legacy, current)
        if notice is not None:
            notices.append(notice)
        if value is not None and notice is not None and notice.kind == "deprecated":
            result[current] = value
    return result, tuple(notices)


def log_notices(notices: Iterable[EnvNotice], logger: logging.Logger) -> None:
    """Log each notice as a warning, at most once per process for each (kind, legacy name)."""
    for notice in notices:
        key = (notice.kind, notice.legacy)
        with _logged_lock:
            if key in _logged:
                continue
            _logged.add(key)
        logger.warning(notice.message())


def read(env: Mapping[str, str], suffix: str) -> str | None:
    """Value of ``LUIM_<suffix>``, else of ``DDI_<suffix>``, for a direct reader.

    Pass the suffix without a prefix, for example ``"API_KEYS"``. Returns None when neither name
    is set. The deprecation or precedence notice is logged once per process.
    """
    key = suffix.upper()
    value, notice = _resolve(env.get, LEGACY_PREFIX + key, CURRENT_PREFIX + key)
    if notice is not None:
        log_notices((notice,), _logger)
    return value
