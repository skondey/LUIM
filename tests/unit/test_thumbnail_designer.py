"""Unit tests for the Thumbnail Designer (task 20.2). Offline: placeholder art, fake LLM."""

from __future__ import annotations

import io
import itertools
import json
import math

from PIL import Image, ImageStat

from ddi_ai.agents.thumbnail_designer import (
    FORMATS,
    OVERLAY_STEPS,
    ThumbnailDesigner,
    ThumbnailItem,
    badge_text,
    compose_thumbnail,
    display_title,
    fallback_concept,
    thumbnail_key,
)
from ddi_ai.brand.kit import AA_TEXT, contrast_ratio, load_brand_kit, theme_for
from ddi_ai.config.loader import load_config
from ddi_ai.image.generator import BrandedPlaceholderProvider, GeneratedImage, ImageRequest, render_placeholder
from ddi_ai.llm import LLMClient
from ddi_ai.storage.files import LocalFileStorage

KIT = load_brand_kit()
TECH = theme_for(KIT, "software")
LESSONS = [
    ("s01e01", "Introduction to Docker"),
    ("s01e02", "Images, Containers and the Docker Engine Explained"),
    ("s01e03", "Writing Your First Dockerfile"),
    ("s02e01", "Volumes and Persistent Data"),
    ("s02e02", "Networking Between Containers"),
]


def items() -> list[ThumbnailItem]:
    return [ThumbnailItem.for_lesson(i, t, f"Learn {t.lower()}.") for i, t in LESSONS]


class FakeLLM:
    def __init__(self, *replies: str):
        self.replies = list(replies)

    async def __call__(self, **kwargs):
        return {
            "choices": [{"message": {"role": "assistant", "content": self.replies.pop(0)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 30},
        }


async def _no_sleep(_d: float) -> None:
    return None


class PaidProvider(BrandedPlaceholderProvider):
    """Placeholder art that reports a price, to exercise the cost cap."""

    name = "paid"
    cost_per_image_usd = 1.0

    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, request: ImageRequest) -> GeneratedImage:
        self.calls += 1
        art = await super().generate(request)
        art.provider, art.cost_usd = self.name, 1.0
        return art


# ------------------------------------------------------------------- helpers


def test_title_and_badge_rules():
    assert display_title("Images, Containers and the Docker Engine Explained") == "Images, Containers and the Docker Engine"
    assert len(display_title("one two three four five six seven eight").split()) == 6
    assert badge_text("s01e03") == "Season 1 · Lesson 3"
    concept = fallback_concept("Introduction to Docker", None, TECH)
    assert concept == fallback_concept("Introduction to Docker", None, TECH)  # deterministic
    assert "docker" in concept.concept


# ------------------------------------------------------------------- compose


def test_outputs_have_exact_sizes_and_contrast_passes():
    bg = render_placeholder(("#0b1630", "#22d3ee", "#e8c547"), 7, 1344, 768)
    for fmt, size in FORMATS.items():
        out = compose_thumbnail(bg, size, title="Introduction to Docker", badge="Season 1 · Lesson 1",
                                theme=TECH, kit=KIT)
        assert out.image.size == size, fmt
        assert out.passes and out.contrast >= AA_TEXT
        assert contrast_ratio(out.text_color, out.local_background) >= AA_TEXT
        assert out.logo_variant  # a logo was placed


def test_overlay_strengthens_on_bright_art():
    white = Image.new("RGB", (1344, 768), (255, 255, 255))
    out = compose_thumbnail(white, FORMATS["16x9"], title="Writing Your First Dockerfile", badge="Season 1 · Lesson 3",
                            theme=TECH, kit=KIT)
    assert out.passes and out.contrast >= AA_TEXT
    assert out.overlay_strength > OVERLAY_STEPS[0]


# --------------------------------------------------------------------- batch


async def test_five_lessons_consistent_branding(tmp_path):
    storage = LocalFileStorage(tmp_path)
    designer = ThumbnailDesigner(BrandedPlaceholderProvider(), storage, kit=KIT)
    batch = await designer.design_items("docker", items(), TECH, "Docker Fundamentals")

    assert [r.id for r in batch.items] == [i for i, _ in LESSONS]
    assert batch.palette == [TECH.background_dark, TECH.accent, TECH.accent_2, KIT.colors.primary]
    assert {r.text_color for r in batch.items} == {KIT.colors.text_on_dark}
    assert all(r.passes_contrast for r in batch.items)
    for fmt in FORMATS:
        assert len({r.logo[fmt] for r in batch.items}) == 1  # same logo variant on every thumbnail

    means = []
    for r in batch.items:
        for fmt, size in FORMATS.items():
            key = thumbnail_key("docker", r.id, fmt)
            assert r.keys[fmt] == key
            img = Image.open(io.BytesIO(storage.read_bytes(key)))
            assert img.size == size and img.format == "PNG"
        means.append(ImageStat.Stat(Image.open(io.BytesIO(storage.read_bytes(r.keys["16x9"]))).convert("RGB")).mean)
    for a, b in itertools.combinations(means, 2):
        assert math.dist(a, b) < 60  # same theme palette -> similar overall color

    manifest = json.loads(storage.read_bytes(batch.manifest_key))
    assert [i["id"] for i in manifest["items"]] == [i for i, _ in LESSONS]
    assert all(i["alt_text"] for i in manifest["items"])

    # Re-running one lesson keeps the other manifest entries.
    again = await designer.design_items("docker", items()[:1], TECH)
    manifest = json.loads(storage.read_bytes(again.manifest_key))
    assert len(manifest["items"]) == 5


async def test_rerun_is_deterministic(tmp_path):
    a = ThumbnailDesigner(BrandedPlaceholderProvider(), LocalFileStorage(tmp_path / "a"), kit=KIT)
    b = ThumbnailDesigner(BrandedPlaceholderProvider(), LocalFileStorage(tmp_path / "b"), kit=KIT)
    ra, _ = await a.design_item("docker", items()[0], TECH)
    rb, _ = await b.design_item("docker", items()[0], TECH)
    assert a.storage.read_bytes(ra.keys["1x1"]) == b.storage.read_bytes(rb.keys["1x1"])


async def test_cost_cap_switches_to_placeholder():
    paid = PaidProvider()
    designer = ThumbnailDesigner(paid, None, kit=KIT, max_cost_usd=2.5, concurrency=2)
    batch = await designer.design_items("docker", items()[:4], TECH)
    assert paid.calls == 2
    assert batch.cost_usd == 2.0
    assert [r.provider for r in batch.items].count("placeholder") == 2
    assert any("cost cap" in w for w in batch.warnings)


async def test_llm_concept_used_and_fallback_on_bad_reply():
    cfg = load_config("test", env={"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef"})
    good = json.dumps({"concept": "Stacked translucent cubes on a calm dark field", "motifs": ["cubes"]})
    llm = LLMClient(cfg, FakeLLM(good), sleep=_no_sleep)
    designer = ThumbnailDesigner(BrandedPlaceholderProvider(), None, llm=llm, kit=KIT)
    result, images = await designer.design_item("docker", items()[0], TECH)
    assert result.concept_source == "llm" and "cubes" in result.concept
    assert {fmt: im.size for fmt, im in images.items()} == FORMATS

    bad = LLMClient(cfg, FakeLLM("not json", "still not json"), sleep=_no_sleep)
    designer = ThumbnailDesigner(BrandedPlaceholderProvider(), None, llm=bad, kit=KIT)
    result, _ = await designer.design_item("docker", items()[0], TECH)
    assert result.concept_source == "fallback" and result.warnings


def test_cli_rejects_missing_course(tmp_path, monkeypatch, capsys):
    from ddi_ai.agents import thumbnail_designer as td

    monkeypatch.setattr("ddi_ai.storage.files.get_storage", lambda *a, **k: LocalFileStorage(tmp_path))
    monkeypatch.setattr("ddi_ai.config.loader.load_config", lambda *a, **k: load_config("test", env={}))
    assert td.main(["--slug", "docker", "--placeholder", "--no-llm"]) == 1
    assert "course.json not found" in capsys.readouterr().err


# ------------------------------------------------------------ reuse on resume


class CountingPlaceholder(BrandedPlaceholderProvider):
    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, request: ImageRequest) -> GeneratedImage:
        self.calls += 1
        return await super().generate(request)


async def test_unchanged_thumbnails_are_reused_and_force_redraws(tmp_path):
    storage = LocalFileStorage(tmp_path)
    provider = CountingPlaceholder()
    designer = ThumbnailDesigner(provider, storage, kit=KIT)
    first = await designer.design_items("docker", items()[:2], TECH, "Docker Fundamentals")
    assert provider.calls == 2 and first.reused == 0 and all(r.fingerprint for r in first.items)

    again = await designer.design_items("docker", items()[:2], TECH, "Docker Fundamentals")
    assert provider.calls == 2 and again.reused == 2  # hit: nothing redrawn
    assert [r.keys for r in again.items] == [r.keys for r in first.items]

    renamed = [ThumbnailItem.for_lesson("s01e01", "Docker in Ten Minutes"), items()[1]]
    changed = await designer.design_items("docker", renamed, TECH, "Docker Fundamentals")
    assert provider.calls == 3 and changed.reused == 1  # new title: miss for that lesson only

    forced = await designer.design_items("docker", renamed, TECH, "Docker Fundamentals", force=True)
    assert provider.calls == 5 and forced.reused == 0  # force: miss


async def test_cost_capped_placeholder_is_not_reused(tmp_path):
    storage = LocalFileStorage(tmp_path)
    paid = PaidProvider()
    designer = ThumbnailDesigner(paid, storage, kit=KIT, max_cost_usd=0.5)
    batch = await designer.design_items("docker", items()[:1], TECH)
    assert batch.items[0].provider == "placeholder" and batch.items[0].fingerprint == ""
    again = await ThumbnailDesigner(paid, storage, kit=KIT).design_items("docker", items()[:1], TECH)
    assert again.reused == 0 and paid.calls == 1
