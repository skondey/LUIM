"""Slide backgrounds: photo library, brand gradients, effective-background contrast, reuse fingerprint."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from ddi_ai.agents.video_producer import VideoProducer
from ddi_ai.brand.kit import contrast_ratio, load_brand_kit
from ddi_ai.config.schema import VideoBackgrounds, VideoSection
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.video_pipeline.slides import (
    HEIGHT,
    WIDTH,
    SlideStyle,
    cover_crop,
    find_background_images,
    pick_background_image,
    render_concept,
    render_outro,
    render_title_card,
)

LESSON = "docker/s01e01"


@pytest.fixture(scope="module")
def kit():
    return load_brand_kit()


def _style(kit, directory: Path, mode: str, **kw) -> SlideStyle:
    config = VideoBackgrounds(mode=mode, dir=str(directory), **kw)
    return SlideStyle.from_kit(kit, theme=kit.subject_themes["technology"], backgrounds=config)


def _save(path: Path, size=(800, 800), color=(30, 60, 90)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def test_gradient_background_is_not_flat_and_solid_mode_is(kit, tmp_path):
    style = _style(kit, tmp_path / "empty", "auto")  # no images -> gradient
    render = render_concept(style, heading="Key ideas", bullets=["One idea"], lesson=LESSON, slide_index=1)
    assert render.background_mode == "gradient" and render.image.size == (WIDTH, HEIGHT)
    bg = render.background_image
    assert bg is not None
    assert len(bg.resize((32, 18)).getcolors(32 * 18)) > 20
    assert any(hi - lo > 20 for lo, hi in bg.getextrema())
    assert render.contrast_ok

    flat = render_concept(_style(kit, tmp_path / "empty", "solid"), heading="Key ideas", bullets=["One idea"])
    assert flat.background_mode == "solid"
    assert flat.background_image.getcolors(1) is not None  # exactly one color


def test_image_mode_picks_deterministic_file_and_cover_crops(kit, tmp_path):
    for name in ("a.jpg", "b.png", "c.jpeg"):
        _save(tmp_path / "technology" / name)
    _save(tmp_path / "any" / "z.jpg")
    (tmp_path / "technology" / "notes.txt").write_text("not an image", encoding="utf-8")

    images = find_background_images(tmp_path, "technology")
    assert [p.name for p in images] == ["a.jpg", "b.png", "c.jpeg"]
    assert [p.name for p in find_background_images(tmp_path, "law")] == ["z.jpg"]  # falls back to any/

    first = pick_background_image(images, LESSON, 3)
    assert first == pick_background_image(images, LESSON, 3)
    assert pick_background_image(images, LESSON, 4) != first  # consecutive slides differ
    assert pick_background_image(images, LESSON, 4, vary=False) == pick_background_image(images, LESSON, 0)

    # 4:1 image: red | green | blue quarters; cover-crop keeps only the green middle
    wide = Image.new("RGB", (4000, 1000), (0, 200, 0))
    wide.paste((200, 0, 0), (0, 0, 1000, 1000))
    wide.paste((0, 0, 200), (3000, 0, 4000, 1000))
    cropped = cover_crop(wide)
    assert cropped.size == (WIDTH, HEIGHT)
    for xy in ((5, HEIGHT // 2), (WIDTH - 5, HEIGHT // 2)):
        r, g, b = cropped.getpixel(xy)
        assert g > 150 and r < 50 and b < 50

    render = render_title_card(_style(kit, tmp_path, "image"), title="Hello", lesson=LESSON, slide_index=3)
    assert render.background_mode == "image"
    assert render.background_source == f"technology/{first.name}"
    assert render.image.size == (WIDTH, HEIGHT)


def test_text_meets_aa_on_effective_background_of_very_bright_image(kit, tmp_path):
    # smooth white -> pale yellow photo stand-in: far too bright for white text
    ramp = Image.new("RGB", (2, 1))
    ramp.putpixel((0, 0), (255, 255, 255))
    ramp.putpixel((1, 0), (255, 248, 200))
    (tmp_path / "technology").mkdir()
    ramp.resize((2400, 1350), Image.Resampling.BILINEAR).save(tmp_path / "technology" / "bright.png")
    style = _style(kit, tmp_path, "image", overlay_opacity=0.3)
    renders = [
        render_title_card(style, title="Running your first container", subtitle="Docker Fundamentals", label="Lesson s01e01"),
        render_concept(style, heading="Key ideas", bullets=["Images are templates", "Containers are running images"]),
        render_outro(style, course_title="Docker Fundamentals"),
    ]
    for render in renders:
        assert render.background_mode == "image"
        assert render.checks and render.contrast_ok, [c for c in render.checks if not c.passes]
        for check in render.checks:
            assert contrast_ratio(check.foreground, check.background) >= 4.5, check
            if check.box is None:
                continue
            # independent check: real pixels of the final background behind the text
            x0, y0, x1, y1 = check.box
            region = render.background_image.crop(check.box)
            grid = region.resize((min(40, x1 - x0), min(8, y1 - y0)), Image.Resampling.NEAREST)
            for _, rgb in grid.getcolors(grid.width * grid.height):
                assert contrast_ratio(check.foreground, "#{:02x}{:02x}{:02x}".format(*rgb)) >= 4.5, (check, rgb)


def test_fingerprint_changes_when_a_background_image_is_added(tmp_path):
    backgrounds = tmp_path / "backgrounds"
    (backgrounds / "technology").mkdir(parents=True)
    storage = LocalFileStorage(tmp_path / "store")

    def producer(**kw) -> VideoProducer:
        config = VideoSection(backgrounds=VideoBackgrounds(dir=str(backgrounds), **kw))
        return VideoProducer(storage, config, dry_run=True)

    before = producer().input_fingerprint("docker", "s01e01")
    assert producer().input_fingerprint("docker", "s01e01") == before
    _save(backgrounds / "technology" / "racks.jpg")
    added = producer().input_fingerprint("docker", "s01e01")
    assert added != before
    assert producer(mode="solid").input_fingerprint("docker", "s01e01") != added
