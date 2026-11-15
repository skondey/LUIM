"""Opt-in LLM response cache (task 31.6, Req 17.6).

:class:`CachedLLMClient` wraps :class:`ddi_ai.llm.client.LLMClient` and caches
``complete`` / ``complete_json`` results as JSON in a :class:`FileStorage`
(``cache/llm/<aa>/<sha256>.json``). The key is the sha256 of the resolved
model, role, messages, schema name and call params. Entries expire after
``ttl_seconds``.

Rules:

* Disabled by default. Enable with config ``cache.llm.enabled: true`` (read
  by :meth:`CachedLLMClient.from_config`; the section is optional, so configs
  without it keep caching off) or ``enabled=True``.
* Errors are never cached: exceptions propagate and nothing is written.
  Truncated replies (``finish_reason`` "length") are not cached either.
* A hit reports ``cost_usd = 0`` and ``latency_s = 0`` (no provider call).
* Every other attribute is delegated to the wrapped client.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import fields
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, TypeVar

from ddi_ai.compat.legacy_names import to_legacy_path
from ddi_ai.models.base import utc_now
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger("ddi_ai.cache.llm")

T = TypeVar("T")
DEFAULT_TTL_SECONDS = 7 * 86400
CACHE_FORMAT = 1


def _canonical(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def llm_cache_key(
    *,
    kind: str,
    model: str,
    messages: Any,
    schema_name: str | None = None,
    params: Mapping[str, Any] | None = None,
    role: str | None = None,
) -> str:
    """Stable sha256 over model + messages + schema name + params (+ role, call kind)."""
    payload = {
        "v": CACHE_FORMAT,
        "kind": kind,
        "model": model,
        "role": role,
        "messages": messages,
        "schema": schema_name,
        "params": dict(params or {}),
    }
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def _cfg_get(obj: Any, name: str) -> Any:
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


class JsonFileCache:
    """``{stored_at, data}`` envelopes with a TTL in a :class:`FileStorage`."""

    def __init__(self, storage: FileStorage, prefix: str, ttl_seconds: float,
                 clock: Callable[[], datetime] = utc_now) -> None:
        self.storage = storage
        self.prefix = prefix if prefix.endswith("/") else prefix + "/"
        self.ttl = timedelta(seconds=ttl_seconds)
        self.clock = clock

    def path(self, key: str) -> str:
        return f"{self.prefix}{key[:2]}/{key}.json"

    def get(self, key: str) -> Any | None:
        path = self.path(key)
        try:
            if not self.storage.exists(path):
                return None
            env = json.loads(self.storage.read_bytes(path))
            stored_at = datetime.fromisoformat(env["stored_at"])
            data = env["data"]
        except (OSError, ValueError, KeyError, TypeError):
            logger.debug("discarding unreadable cache entry %s", path)
            self._delete(path)
            return None
        if self.ttl.total_seconds() > 0 and self.clock() - stored_at > self.ttl:
            self._delete(path)
            return None
        return data

    def set(self, key: str, data: Any) -> None:
        env = {"stored_at": self.clock().isoformat(), "data": data}
        try:
            self.storage.save(self.path(key), _canonical(env).encode("utf-8"))
        except OSError as exc:
            logger.warning("cache write failed for %s: %s", key, exc)

    def _delete(self, path: str) -> None:
        try:
            self.storage.delete(path)
        except OSError:
            pass


def _response_to_dict(resp: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in fields(resp):
        if f.name == "raw":
            continue
        value = getattr(resp, f.name)
        out[f.name] = str(value) if isinstance(value, Decimal) else value
    return out


def _response_from_dict(data: Mapping[str, Any]) -> Any:
    from ddi_ai.llm.client import LLMResponse

    names = {f.name for f in fields(LLMResponse)} - {"raw"}
    kwargs = {k: v for k, v in data.items() if k in names}
    kwargs["cost_usd"] = Decimal("0")  # served from cache: no provider cost
    kwargs["latency_s"] = 0.0
    return LLMResponse(**kwargs)


class CachedLLMClient:
    """Caching wrapper with the same ``complete`` / ``complete_json`` signatures as LLMClient."""

    def __init__(
        self,
        inner: Any,
        storage: FileStorage,
        *,
        enabled: bool = False,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        prefix: str = "cache/llm/",
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.inner = inner
        self.enabled = enabled
        self.cache = JsonFileCache(storage, prefix, ttl_seconds, clock)
        self.hits = 0
        self.misses = 0

    @classmethod
    def from_config(cls, inner: Any, storage: FileStorage, config: Any, **kwargs: Any) -> CachedLLMClient:
        """Reads optional ``config.cache.llm.{enabled, ttl_seconds}`` (default: disabled)."""
        llm_cfg = _cfg_get(_cfg_get(config, "cache"), "llm")
        enabled = bool(_cfg_get(llm_cfg, "enabled") or False)
        ttl = _cfg_get(llm_cfg, "ttl_seconds")
        if ttl is not None:
            kwargs.setdefault("ttl_seconds", float(ttl))
        return cls(inner, storage, enabled=enabled, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def _model(self, role: str | None, route: Any) -> str:
        resolved = self.inner.resolve_route(role, route)
        return str(getattr(resolved, "model", None) or resolved)

    async def complete(self, messages: Any, role: str | None = None, *, route: Any = None, **overrides: Any) -> Any:
        if not self.enabled:
            return await self.inner.complete(messages, role, route=route, **overrides)
        key = llm_cache_key(kind="complete", model=self._model(role, route), messages=messages,
                            params=overrides, role=role)
        hit = self.cache.get(key)
        if isinstance(hit, Mapping):
            try:
                resp = _response_from_dict(hit["response"])
                self.hits += 1
                return resp
            except (KeyError, TypeError):
                pass
        self.misses += 1
        resp = await self.inner.complete(messages, role, route=route, **overrides)  # errors propagate, not cached
        if not getattr(resp, "truncated", False):
            self.cache.set(key, {"response": _response_to_dict(resp)})
        return resp

    async def complete_json(
        self, messages: Any, schema: type[T], role: str | None = None, *, route: Any = None, **overrides: Any
    ) -> tuple[T, Any]:
        if not self.enabled:
            return await self.inner.complete_json(messages, schema, role, route=route, **overrides)
        key = llm_cache_key(kind="complete_json", model=self._model(role, route), messages=messages,
                            schema_name=to_legacy_path(f"{schema.__module__}.{schema.__qualname__}"),
                            params=overrides, role=role)
        hit = self.cache.get(key)
        if isinstance(hit, Mapping):
            try:
                instance = schema.model_validate(hit["instance"])  # type: ignore[attr-defined]
                resp = _response_from_dict(hit["response"])
                self.hits += 1
                return instance, resp
            except Exception:  # schema changed or bad entry: treat as a miss
                logger.debug("stale LLM cache entry %s", key)
        self.misses += 1
        instance, resp = await self.inner.complete_json(messages, schema, role, route=route, **overrides)
        if not getattr(resp, "truncated", False):
            self.cache.set(key, {"instance": instance.model_dump(mode="json"),  # type: ignore[attr-defined]
                                 "response": _response_to_dict(resp)})
        return instance, resp


__all__ = ["CachedLLMClient", "DEFAULT_TTL_SECONDS", "JsonFileCache", "llm_cache_key"]
