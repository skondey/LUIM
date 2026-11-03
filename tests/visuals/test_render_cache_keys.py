"""Visual_Plan / rendered Visual cache keys, corrupt entries, cache status (task 18.13, Req 32.8)."""

from __future__ import annotations

from typing import Any

import pytest

from ddi_ai.agents.video_producer import RENDER_VERSION
from ddi_ai.cache.render_cache import (
    RenderCache,
    mark_cache_status,
    visual_plan_cache_key,
    visual_render_cache_key,
)
from ddi_ai.storage.files import LocalFileStorage

PLAN: dict[str, Any] = {
    "beat_narrations": ["Containers share the kernel.", "Run docker ps."],
    "research_facts": {"F1": "a" * 64, "F2": "b" * 64},
    "brand_kit_sha256": "c" * 64,
    "planner_prompt_version": 1,
    "visuals_config": {"max_static_interval_s": 8.0, "enabled": True},
}

RENDER: dict[str, Any] = {
    "brand_kit_sha256": "c" * 64,
    "visual_identity": "ddi-default",
    "resolution": "1920x1080",
    "reduced_motion": False,
    "pacing_fingerprint": "d" * 64,
    "render_version": RENDER_VERSION,
    "printed_spec": "flow\n  a -> b\n",
}


@pytest.fixture
def storage(tmp_path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


def test_render_version_is_4() -> None:
    assert RENDER_VERSION == 4


def test_plan_key_is_stable_and_fact_order_independent() -> None:
    key = visual_plan_cache_key(**PLAN)
    assert key == visual_plan_cache_key(**PLAN)
    reordered = {**PLAN, "research_facts": {"F2": "b" * 64, "F1": "a" * 64},
                 "visuals_config": {"enabled": True, "max_static_interval_s": 8.0}}
    assert key == visual_plan_cache_key(**reordered)
    assert len(key) == 64


@pytest.mark.parametrize("field, value", [
    ("beat_narrations", ["Containers share the kernel.", "Run docker ps -a."]),
    ("beat_narrations", ["Run docker ps.", "Containers share the kernel."]),
    ("research_facts", {"F1": "a" * 64, "F2": "e" * 64}),
    ("research_facts", {"F1": "a" * 64, "F3": "b" * 64}),
    ("brand_kit_sha256", "f" * 64),
    ("planner_prompt_version", 2),
    ("visuals_config", {"max_static_interval_s": 6.0, "enabled": True}),
])
def test_plan_key_changes_when_any_input_changes(field: str, value: Any) -> None:
    assert visual_plan_cache_key(**PLAN) != visual_plan_cache_key(**{**PLAN, field: value})


def test_render_key_is_stable() -> None:
    assert visual_render_cache_key(**RENDER) == visual_render_cache_key(**RENDER)


@pytest.mark.parametrize("field, value", [
    ("brand_kit_sha256", "f" * 64),
    ("visual_identity", "ddi-alt"),
    ("resolution", "1280x720"),
    ("reduced_motion", True),
    ("pacing_fingerprint", "e" * 64),
    ("render_version", RENDER_VERSION + 1),
    ("printed_spec", "flow\n  a -> c\n"),
])
def test_render_key_changes_when_any_input_changes(field: str, value: Any) -> None:
    assert visual_render_cache_key(**RENDER) != visual_render_cache_key(**{**RENDER, field: value})


def test_demo_render_key_uses_segment_and_cast() -> None:
    base = {k: v for k, v in RENDER.items() if k != "printed_spec"}
    demo = visual_render_cache_key(**base, demo_segment_id="seg-1", cast_sha256="1" * 64)
    assert demo != visual_render_cache_key(**base, demo_segment_id="seg-2", cast_sha256="1" * 64)
    assert demo != visual_render_cache_key(**base, demo_segment_id="seg-1", cast_sha256="2" * 64)
    with pytest.raises(ValueError):
        visual_render_cache_key(**base)
    with pytest.raises(ValueError):
        visual_render_cache_key(**base, demo_segment_id="seg-1")
    with pytest.raises(ValueError):
        visual_render_cache_key(**RENDER, demo_segment_id="seg-1", cast_sha256="1" * 64)


@pytest.mark.parametrize("entry", [b"{not json", b"\xff\xfe\x00", b"[1, 2]", b'{"stored_at": "x"}',
                                   b'{"output": 5}', b'{"output": ""}'])
def test_unreadable_entry_is_a_miss_and_is_rerendered(storage: LocalFileStorage, entry: bytes) -> None:
    cache = RenderCache(storage)
    key = visual_render_cache_key(**RENDER)
    storage.save(cache._index(key), entry)
    assert cache.get(key) is None

    def render() -> str:
        storage.save("visuals/out.mp4", b"mp4")
        return "visuals/out.mp4"

    assert cache.render_or_reuse(key, render) == ("visuals/out.mp4", False)
    assert cache.render_or_reuse(key, render) == ("visuals/out.mp4", True)


def test_mark_cache_status_records_reused_and_new() -> None:
    qa: dict[str, Any] = {"lesson_id": "s01e01"}
    mark_cache_status(qa, "visual_plan", reused=True)
    mark_cache_status(qa, "s1.b1", reused=False)
    mark_cache_status(qa, "s1.b2", reused=True)
    assert qa["cache"] == {"visual_plan": "reused", "s1.b1": "new", "s1.b2": "reused"}
    assert qa["cache_summary"] == {"reused": 2, "new": 1}
    assert qa["lesson_id"] == "s01e01"
