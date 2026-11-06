"""C3 status checks and the lesson progress indicator, spec ``author-voice-and-video-quality-fix``.

Covers the parts of bugfix.md 2.10-2.12 that the slide renderer already implements
(per-course identity from the brand kit, brand gradients and library photos with their
source recorded, 4.5:1 text contrast with a scrim, icons with source and licence) and
the lesson progress indicator added by task 3.6 (brand colours only, 4.5:1, no words).

Offline: Pillow only (no FFmpeg), tmp_path background folders.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageColor

from ddi_ai.brand.kit import AA_TEXT, load_brand_kit
from ddi_ai.config.schema import VideoBackgrounds
from ddi_ai.video_pipeline.icons import detect_tool, tool_icon
from ddi_ai.video_pipeline.slides import (
    HEIGHT,
    PROGRESS_BOX,
    WIDTH,
    SlideStyle,
    progress_fraction,
    render_concept,
    render_title_card,
    slide_background,
)

LESSON = "docker/s01e01"


@pytest.fixture(scope="module")
def kit():
    return load_brand_kit()


def _style(kit, directory: Path, mode: str = "auto", theme: str = "technology", **kw) -> SlideStyle:
    config = VideoBackgrounds(mode=mode, dir=str(directory), **kw)
    return SlideStyle.from_kit(kit, theme=kit.subject_themes[theme], backgrounds=config)


def _mkdir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def _checkerboard(path: Path, square: int = 40) -> Path:
    """A busy black / white photo stand-in: no single text colour reaches 4.5:1 on it."""
    img = Image.new("RGB", (WIDTH, HEIGHT), (255, 255, 255))
    for y in range(0, HEIGHT, square):
        for x in range((y // square) % 2 * square, WIDTH, 2 * square):
            img.paste((0, 0, 0), (x, y, x + square, y + square))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)
    return path


# ------------------------------------------------------------------ existing C3 behaviour


def test_c3_course_identity_is_deterministic_and_drawn_from_the_brand_kit(kit):
    """2.10: the same course always gets the same theme; every colour is a brand-kit colour."""
    a = SlideStyle.from_kit(kit, domain="technology", program_name="Docker")
    b = SlideStyle.from_kit(kit, domain="technology", program_name="Docker")
    assert (a.background, a.text, a.accent, a.accent_2) == (b.background, b.text, b.accent, b.accent_2)
    assert a.theme is not None
    assert (a.background, a.accent, a.accent_2) == (a.theme.background, a.theme.accent, a.theme.accent_2)
    assert any(t.accent == a.accent and t.background == a.background for t in kit.subject_themes.values())
    assert a.text in (kit.colors.text, kit.colors.text_on_dark)
    other = SlideStyle.from_kit(kit, domain="law")
    assert (other.background, other.accent) != (a.background, a.accent)  # courses differ by subject


def test_c3_brand_gradient_backgrounds_are_deterministic_and_vary_across_slides(kit, tmp_path):
    """2.10: without photos the background is a brand gradient, stable per slide, varied per lesson."""
    style = _style(kit, tmp_path / "empty")
    first = slide_background(style, lesson=LESSON, slide_index=0)
    assert first.mode == "gradient"
    assert first.image.tobytes() == slide_background(style, lesson=LESSON, slide_index=0).image.tobytes()
    variants = {slide_background(style, lesson=LESSON, slide_index=i).image.tobytes() for i in range(8)}
    assert len(variants) >= 2


def test_c3_library_photo_background_records_its_source(kit, tmp_path):
    """2.10, 2.12: photos come from the ``assets/backgrounds`` layout and the file used is recorded."""
    Image.new("RGB", (800, 800), (30, 60, 90)).save(_mkdir(tmp_path / "technology") / "racks.png")
    render = render_title_card(_style(kit, tmp_path, "image"), title="Hello", lesson=LESSON)
    assert render.background_mode == "image"
    assert render.background_source == "technology/racks.png"


def test_c3_text_keeps_aa_contrast_with_a_scrim_on_a_busy_photo(kit, tmp_path):
    """2.11: over a black / white photo every text element (and the progress bar) still reaches 4.5:1."""
    _checkerboard(tmp_path / "technology" / "busy.png")
    style = _style(kit, tmp_path, "image", overlay_opacity=0.0, blur_radius=0.0)
    render = render_title_card(style, title="Installing Docker", subtitle="Docker Fundamentals",
                               label="Lesson s01e03", lesson=LESSON, progress=(0, 3))  # fmt: skip
    assert render.background_mode == "image"
    assert {c.element for c in render.checks} >= {"title", "subtitle", "label", "progress"}
    assert render.contrast_ok, [(c.element, c.ratio) for c in render.checks if not c.passes]
    assert min(c.ratio for c in render.checks) >= AA_TEXT


def test_c3_concept_icon_records_source_and_licence(tmp_path):
    """2.12: a concept keyword maps to its tool icon, with the icon's source and licence recorded."""
    tool = detect_tool(text="Deploying pods with Kubernetes")
    assert tool == "kubernetes"
    icon = tool_icon(tool, 64, fill="#22d3ee", text_color="#0b1630", icons_dir=tmp_path)
    assert icon is not None and icon.source.strip() and icon.licence.strip()


# ------------------------------------------------------------------ progress indicator (task 3.6)


def test_progress_fraction_counts_the_current_slide_as_shown():
    assert progress_fraction(0, 4) == 0.25
    assert progress_fraction(3, 4) == 1.0
    for step, total in ((4, 4), (-1, 4), (0, 0)):
        with pytest.raises(ValueError):
            progress_fraction(step, total)
    with pytest.raises(TypeError):
        progress_fraction(True, 4)  # type: ignore[arg-type]


def test_progress_bar_uses_a_brand_colour_with_aa_contrast_for_every_theme(kit, tmp_path):
    """2.10, 2.11, 3.9: the bar is filled to the lesson position in a brand colour reaching 4.5:1."""
    x0, y0, x1, y1 = PROGRESS_BOX
    mid_y = (y0 + y1) // 2
    for name in kit.subject_themes:
        style = _style(kit, tmp_path / "empty", "solid", theme=name)
        render = render_concept(style, heading="Key ideas", bullets=["One idea"], lesson=LESSON, progress=(1, 4))
        checks = [c for c in render.checks if c.element == "progress"]
        assert len(checks) == 1 and checks[0].passes, (name, checks)
        colour = checks[0].foreground
        assert colour in {style.accent.lower(), style.accent_2.lower(), style.text.lower()}, (name, colour)
        assert render.image.getpixel((x0 + 10, mid_y)) == ImageColor.getrgb(colour)  # filled: 2 of 4
        assert render.image.getpixel((x1 - 10, mid_y)) == ImageColor.getrgb(style.background)  # not yet


def test_progress_bar_adds_no_words_and_is_off_by_default(kit, tmp_path):
    """The bar is a graphic: on-screen words (and so slide dwell) are unchanged; no bar without ``progress``."""
    style = _style(kit, tmp_path / "empty", "solid")
    plain = render_concept(style, heading="Key ideas", bullets=["One idea", "Two ideas"], lesson=LESSON)
    with_bar = render_concept(style, heading="Key ideas", bullets=["One idea", "Two ideas"], lesson=LESSON,
                              progress=(2, 5))  # fmt: skip
    assert with_bar.visible_text == plain.visible_text
    assert with_bar.onscreen_words == plain.onscreen_words
    assert "progress" not in {c.element for c in plain.checks}
    x0, y0, x1, y1 = PROGRESS_BOX
    assert plain.image.crop((x0, y0, x1 + 1, y1 + 1)).getcolors(1) is not None  # untouched band
