"""LLM / render caches and resource sampling (task 31.6)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from ddi_ai.cache import CachedLLMClient, RenderCache, file_sha256, llm_cache_key, log_resources, render_cache_key
from ddi_ai.llm.client import LLMResponse
from ddi_ai.models.run import GenerationRun
from ddi_ai.storage.files import LocalFileStorage

MSGS = [{"role": "user", "content": "Explain containers"}]


class Answer(BaseModel):
    text: str


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def response(text: str = "hi", finish: str = "stop") -> LLMResponse:
    return LLMResponse(text=text, model="m-1", provider="p", prompt_tokens=3, completion_tokens=2,
                       cost_usd=Decimal("0.01"), latency_s=0.5, finish_reason=finish)


class FakeLLM:
    def __init__(self, fail_times: int = 0, finish: str = "stop") -> None:
        self.calls = 0
        self.fail_times = fail_times
        self.finish = finish

    def resolve_route(self, role, route):
        return SimpleNamespace(model=route or f"model-for-{role}")

    async def complete(self, messages, role=None, *, route=None, **overrides):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("provider down")
        return response(f"reply {self.calls}", self.finish)

    async def complete_json(self, messages, schema, role=None, *, route=None, **overrides):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("provider down")
        return schema(text=f"json {self.calls}"), response(finish=self.finish)


@pytest.fixture
def storage(tmp_path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


def test_key_is_stable_and_sensitive():
    a = llm_cache_key(kind="c", model="m", messages=MSGS, params={"temperature": 0.2, "max_tokens": 10})
    b = llm_cache_key(kind="c", model="m", messages=[dict(MSGS[0])], params={"max_tokens": 10, "temperature": 0.2})
    assert a == b and len(a) == 64
    assert a != llm_cache_key(kind="c", model="m2", messages=MSGS, params={"temperature": 0.2, "max_tokens": 10})
    assert a != llm_cache_key(kind="c", model="m", messages=MSGS, params={"temperature": 0.3, "max_tokens": 10})
    assert a != llm_cache_key(kind="c", model="m", messages=MSGS, schema_name="X",
                              params={"temperature": 0.2, "max_tokens": 10})


def test_complete_hit_and_miss(storage):
    inner = FakeLLM()
    client = CachedLLMClient(inner, storage, enabled=True)
    first = asyncio.run(client.complete(MSGS, "writer", temperature=0))
    second = asyncio.run(client.complete(MSGS, "writer", temperature=0))
    assert inner.calls == 1 and (client.hits, client.misses) == (1, 1)
    assert second.text == first.text and second.cost_usd == Decimal("0")
    asyncio.run(client.complete(MSGS, "writer", temperature=1))  # different params -> miss
    asyncio.run(client.complete(MSGS, "critic", temperature=0))  # different model -> miss
    assert inner.calls == 3


def test_complete_json_cached(storage):
    inner = FakeLLM()
    client = CachedLLMClient(inner, storage, enabled=True)
    a, _ = asyncio.run(client.complete_json(MSGS, Answer, "writer"))
    b, resp = asyncio.run(client.complete_json(MSGS, Answer, "writer"))
    assert inner.calls == 1 and isinstance(b, Answer) and b == a and resp.model == "m-1"


def test_ttl_expiry(storage):
    clock = Clock()
    inner = FakeLLM()
    client = CachedLLMClient(inner, storage, enabled=True, ttl_seconds=60, clock=clock)
    asyncio.run(client.complete(MSGS))
    clock.now += timedelta(seconds=30)
    asyncio.run(client.complete(MSGS))
    assert inner.calls == 1
    clock.now += timedelta(seconds=61)
    asyncio.run(client.complete(MSGS))
    assert inner.calls == 2


def test_errors_and_truncated_replies_not_cached(storage):
    inner = FakeLLM(fail_times=1)
    client = CachedLLMClient(inner, storage, enabled=True)
    with pytest.raises(RuntimeError):
        asyncio.run(client.complete(MSGS))
    asyncio.run(client.complete(MSGS))
    assert inner.calls == 2
    assert storage.list("cache/llm") != []

    trunc = FakeLLM(finish="length")
    client2 = CachedLLMClient(trunc, storage, enabled=True, prefix="cache/llm-trunc/")
    asyncio.run(client2.complete(MSGS))
    asyncio.run(client2.complete(MSGS))
    assert trunc.calls == 2


def test_disabled_by_default_and_from_config(storage):
    inner = FakeLLM()
    client = CachedLLMClient(inner, storage)
    asyncio.run(client.complete(MSGS))
    asyncio.run(client.complete(MSGS))
    assert inner.calls == 2 and storage.list("cache/llm") == []
    assert CachedLLMClient.from_config(inner, storage, SimpleNamespace()).enabled is False
    on = CachedLLMClient.from_config(inner, storage, {"cache": {"llm": {"enabled": True, "ttl_seconds": 5}}})
    assert on.enabled and on.cache.ttl == timedelta(seconds=5)
    assert client.resolve_route("x", None).model == "model-for-x"  # delegation


def test_render_cache_key_and_reuse(storage, tmp_path):
    asset = tmp_path / "a.wav"
    asset.write_bytes(b"audio")
    h = file_sha256(asset)
    edl = {"clips": [{"src": "a.wav", "in": 0, "out": 5}]}
    key = render_cache_key(edl, [h, "b" * 64])
    assert key == render_cache_key('{"clips":[{"src":"a.wav","in":0,"out":5}]}', ["b" * 64, h])
    assert key != render_cache_key(edl, [file_sha256(asset), "c" * 64])

    cache = RenderCache(storage)
    renders = []

    def render() -> str:
        renders.append(1)
        storage.save("courses/x/videos/s01e01.mp4", b"video")
        return "courses/x/videos/s01e01.mp4"

    assert cache.render_or_reuse(key, render) == ("courses/x/videos/s01e01.mp4", False)
    assert cache.render_or_reuse(key, render) == ("courses/x/videos/s01e01.mp4", True)
    storage.delete("courses/x/videos/s01e01.mp4")  # output gone -> re-render
    assert cache.render_or_reuse(key, render)[1] is False
    assert len(renders) == 2


def test_log_resources_appends_run_log():
    run = GenerationRun(program_name="Docker")
    sample = log_resources(run, "execute", sampler=lambda: {"cpu_percent": 12.5, "memory_percent": 40.0})
    assert sample is not None and run.logs[-1].message == "resource sample"
    assert run.logs[-1].data["stage"] == "execute"
    assert log_resources(run, "execute", sampler=lambda: None) is None
