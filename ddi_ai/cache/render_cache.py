"""Render cache (task 31.6, Req 17.6 / 2.8).

Key = sha256(canonical EDL JSON + sorted input asset sha256s). If a render with
the same key was stored and its output object still exists, re-encoding is
skipped. Index entries live at ``cache/render/<aa>/<key>.json``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from ddi_ai.models.base import utc_now
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger("ddi_ai.cache.render")


def file_sha256(path: str | os.PathLike[str], chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _edl_data(edl: Any) -> Any:
    if hasattr(edl, "model_dump"):
        return edl.model_dump(mode="json")
    if isinstance(edl, (str, bytes)):
        return json.loads(edl)
    return edl


def render_cache_key(edl: Any, asset_sha256s: Mapping[str, str] | Iterable[str]) -> str:
    """Stable key: EDL (dict / JSON / pydantic model) + input asset hashes (order-independent)."""
    assets: Any
    if isinstance(asset_sha256s, Mapping):
        assets = sorted((str(k), str(v)) for k, v in asset_sha256s.items())
    else:
        assets = sorted(str(h) for h in asset_sha256s)
    payload = json.dumps({"edl": _edl_data(edl), "assets": assets}, sort_keys=True,
                         separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class RenderCache:
    def __init__(self, storage: FileStorage, prefix: str = "cache/render/") -> None:
        self.storage = storage
        self.prefix = prefix if prefix.endswith("/") else prefix + "/"

    def _index(self, key: str) -> str:
        return f"{self.prefix}{key[:2]}/{key}.json"

    def get(self, key: str) -> str | None:
        """Output storage key of a previous render, if it still exists."""
        index = self._index(key)
        try:
            if not self.storage.exists(index):
                return None
            output = json.loads(self.storage.read_bytes(index)).get("output")
        except (OSError, ValueError, AttributeError):
            return None
        if isinstance(output, str) and self.storage.exists(output):
            return output
        return None

    def put(self, key: str, output_key: str, **meta: Any) -> None:
        doc = {"output": output_key, "stored_at": utc_now().isoformat(), **meta}
        self.storage.save(self._index(key), json.dumps(doc, sort_keys=True).encode("utf-8"))

    def render_or_reuse(self, key: str, render: Callable[[], str]) -> tuple[str, bool]:
        """Return ``(output_key, hit)``; ``render()`` runs only on a miss. Failures are not cached."""
        hit = self.get(key)
        if hit is not None:
            logger.info("render cache hit %s -> %s", key[:12], hit)
            return hit, True
        output = render()
        self.put(key, output)
        return output, False


__all__ = ["RenderCache", "file_sha256", "render_cache_key"]
