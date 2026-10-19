"""Unit tests for the fingerprint records behind resume reuse (ddi_ai.cache.reuse)."""

from __future__ import annotations

from ddi_ai.cache.reuse import fingerprint, record_key, remember, reusable_outputs, reuse_line
from ddi_ai.config.loader import load_config
from ddi_ai.storage.files import LocalFileStorage


def test_fingerprint_ignores_timestamps_but_not_content() -> None:
    a = {"lesson_id": "s01e01", "generated_at": "2025-01-01T00:00:00", "sections": [{"narration": "Hi"}]}
    b = {**a, "generated_at": "2026-02-02T00:00:00"}
    c = {**a, "sections": [{"narration": "Hello"}]}
    assert fingerprint(a, "v1") == fingerprint(b, "v1")
    assert fingerprint(a, "v1") != fingerprint(c, "v1")
    assert fingerprint(a, "v1") != fingerprint(a, "v2")  # prompt version is part of the key


def test_record_needs_same_fingerprint_and_existing_outputs(tmp_path) -> None:
    storage = LocalFileStorage(tmp_path)
    out = storage.save("courses/docker/widgets/s01e01.json", b"{}")
    remember(storage, "docker", "widgets", "s01e01", "fp-1", [out])
    assert record_key("docker", "widgets", "s01e01") == "courses/docker/cache/widgets/s01e01.json"
    assert reusable_outputs(storage, "docker", "widgets", "s01e01", "fp-1") == [out]
    assert reusable_outputs(storage, "docker", "widgets", "s01e01", "fp-2") is None
    storage.delete(out)
    assert reusable_outputs(storage, "docker", "widgets", "s01e01", "fp-1") is None  # output gone: miss


def test_force_regenerate_defaults_off_and_reuse_line() -> None:
    assert load_config("test", env={}).execute.force_regenerate is False
    assert reuse_line("sandboxes", 10, 10) == "sandboxes: reused 10/10 (no changes)"
