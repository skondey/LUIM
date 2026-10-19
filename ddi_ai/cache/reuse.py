"""Input fingerprints for reusing paid EXECUTE / VERIFY outputs on resumed runs.

Same idea as narration (``narration_is_current``) and demos (``ShotList.fingerprint``):
an output is regenerated only when what went into it changed. A fingerprint is
the sha256 of the canonical JSON of the inputs that matter (script content,
spec / config bits, prompt version, model). Volatile keys such as
``generated_at`` are ignored so re-saving an unchanged script does not
invalidate anything.

Records live outside the packaged course folders, so they never ship::

    courses/<slug>/cache/<stage>/<item>.json   {"fingerprint", "outputs": [keys], "saved_at"}

An item is reusable when its record has the same fingerprint and every output
key still exists. ``execute.force_regenerate`` bypasses all of this.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable, Mapping
from typing import Any

from ddi_ai.models.base import utc_now
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger("ddi_ai.cache.reuse")

CACHE_DIR = "cache"
# Timestamps that change on every save without changing the content.
VOLATILE_KEYS = frozenset({"generated_at", "created_at", "updated_at", "saved_at"})


def _stable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _stable(v) for k, v in value.items() if str(k) not in VOLATILE_KEYS}
    if isinstance(value, (list, tuple)):
        return [_stable(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_stable(v) for v in value)
    if hasattr(value, "model_dump"):
        return _stable(value.model_dump(mode="json"))
    return value


def fingerprint(*parts: Any) -> str:
    """sha256 hex of the canonical JSON of ``parts`` (volatile timestamp keys dropped)."""
    payload = json.dumps(_stable(list(parts)), ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def route_model(llm: Any, role: str | None) -> str:
    """``provider/model`` the client would use for ``role`` ("" for fakes without routing)."""
    resolve = getattr(llm, "resolve_route", None)
    if resolve is None:
        return ""
    try:
        route = resolve(role)
        return f"{route.provider}/{route.model}"
    except Exception:  # noqa: BLE001 - fake / misconfigured client: model not part of the key
        return ""


def record_key(slug: str, stage: str, item: str) -> str:
    return f"courses/{slug}/{CACHE_DIR}/{stage}/{item}.json"


def reusable_outputs(storage: FileStorage | None, slug: str, stage: str, item: str, fp: str) -> list[str] | None:
    """The saved output keys when ``item`` was made from the same inputs and they all still exist."""
    if storage is None or not slug or not fp:
        return None
    key = record_key(slug, stage, item)
    try:
        if not storage.exists(key):
            return None
        doc = json.loads(storage.read_bytes(key).decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("fingerprint") != fp:
        return None
    outputs = [str(k) for k in doc.get("outputs") or []]
    if not outputs or not all(storage.exists(k) for k in outputs):
        return None
    return outputs


def remember(storage: FileStorage | None, slug: str, stage: str, item: str, fp: str, outputs: Iterable[str]) -> None:
    """Record that ``outputs`` were made from inputs with fingerprint ``fp``."""
    if storage is None or not slug or not fp:
        return
    doc = {"fingerprint": fp, "outputs": [str(k) for k in outputs if k], "saved_at": utc_now().isoformat()}
    if not doc["outputs"]:
        return
    storage.save(record_key(slug, stage, item), (json.dumps(doc, indent=2) + "\n").encode("utf-8"))


def forget(storage: FileStorage | None, slug: str, stage: str, item: str) -> None:
    """Drop the record (the output was regenerated without a cacheable result)."""
    if storage is None or not slug:
        return
    try:
        storage.delete(record_key(slug, stage, item))
    except OSError:
        pass


def reuse_line(stage: str, reused: int, total: int) -> str:
    """``<stage>: reused N/M (no changes)``."""
    return f"{stage}: reused {reused}/{total} (no changes)"


__all__ = [
    "CACHE_DIR",
    "fingerprint",
    "forget",
    "record_key",
    "remember",
    "reusable_outputs",
    "reuse_line",
    "route_model",
]
