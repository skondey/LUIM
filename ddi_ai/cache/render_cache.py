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


def _canonical_sha256(data: Any) -> str:
    payload = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _plain(value: Any) -> Any:
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


def visual_plan_cache_key(
    *,
    beat_narrations: Iterable[str],
    research_facts: Mapping[str, str],
    brand_kit_sha256: str,
    planner_prompt_version: int | str,
    visuals_config: Any,
) -> str:
    """Visual_Plan key (Req 32.8).

    ``beat_narrations`` keep their order (beat order is meaningful); ``research_facts``
    maps fact id -> content hash and is order-independent.
    """
    return _canonical_sha256({
        "kind": "visual_plan",
        "beats": [str(t) for t in beat_narrations],
        "facts": sorted((str(k), str(v)) for k, v in research_facts.items()),
        "brand_kit": str(brand_kit_sha256),
        "prompt_version": str(planner_prompt_version),
        "visuals": _plain(visuals_config),
    })


def visual_render_cache_key(
    *,
    brand_kit_sha256: str,
    visual_identity: str,
    resolution: str | tuple[int, int],
    reduced_motion: bool,
    pacing_fingerprint: str,
    render_version: int,
    printed_spec: str | None = None,
    demo_segment_id: str | None = None,
    cast_sha256: str | None = None,
) -> str:
    """Rendered Visual key (Req 32.8): a printed Diagram_Spec, or a demo segment id + cast sha256."""
    if (printed_spec is None) == (demo_segment_id is None):
        raise ValueError("exactly one of printed_spec or demo_segment_id is required")
    if demo_segment_id is not None and not cast_sha256:
        raise ValueError("cast_sha256 is required with demo_segment_id")
    source: dict[str, Any] = (
        {"spec": printed_spec} if printed_spec is not None
        else {"demo_segment": str(demo_segment_id), "cast": str(cast_sha256)}
    )
    res = list(resolution) if isinstance(resolution, tuple) else str(resolution)
    return _canonical_sha256({
        "kind": "visual_render",
        "source": source,
        "brand_kit": str(brand_kit_sha256),
        "identity": str(visual_identity),
        "resolution": res,
        "reduced_motion": bool(reduced_motion),
        "pacing": str(pacing_fingerprint),
        "render_version": int(render_version),
    })


def mark_cache_status(qa: dict[str, Any], item_id: str, reused: bool) -> dict[str, Any]:
    """Record ``cache: reused|new`` for a Visual_Plan or rendered Visual in QA data (Req 32.8).

    Entries go under ``qa["cache"][item_id]``; the counts under ``qa["cache_summary"]``.
    """
    status = "reused" if reused else "new"
    entries = qa.setdefault("cache", {})
    entries[str(item_id)] = status
    qa["cache_summary"] = {
        "reused": sum(1 for s in entries.values() if s == "reused"),
        "new": sum(1 for s in entries.values() if s == "new"),
    }
    return qa


class RenderCache:
    def __init__(self, storage: FileStorage, prefix: str = "cache/render/") -> None:
        self.storage = storage
        self.prefix = prefix if prefix.endswith("/") else prefix + "/"

    def _index(self, key: str) -> str:
        return f"{self.prefix}{key[:2]}/{key}.json"

    def get(self, key: str) -> str | None:
        """Output storage key of a previous render, if it still exists.

        Unreadable entries (bad JSON, non-object, missing or non-string ``output``) are misses.
        """
        index = self._index(key)
        try:
            if not self.storage.exists(index):
                return None
            doc = json.loads(self.storage.read_bytes(index))
            output = doc.get("output") if isinstance(doc, dict) else None
            if isinstance(output, str) and output and self.storage.exists(output):
                return output
        except (OSError, ValueError, TypeError, AttributeError):
            logger.warning("unreadable render cache entry %s treated as a miss", index)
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


__all__ = [
    "RenderCache",
    "file_sha256",
    "mark_cache_status",
    "render_cache_key",
    "visual_plan_cache_key",
    "visual_render_cache_key",
]
