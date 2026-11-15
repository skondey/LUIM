"""Shared helpers for the animated logo and children style tests (tests/video).

Not a test module. Builds a synthetic animated GIF logo (three frames in three
colours on a transparent background), slide styles with a fixed font set and
background mode, and the static slides the golden hashes are taken from.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from PIL import Image, ImageDraw

from ddi_ai.brand.kit import load_brand_kit
from ddi_ai.video_pipeline.slides import (
    BackgroundSettings,
    FontSet,
    SlideRender,
    SlideStyle,
    render_code,
    render_concept,
    render_outro,
    render_title_card,
)

GIF_SIZE = (240, 160)
GIF_COLOURS = ((220, 40, 40), (40, 170, 70), (40, 90, 230))
GIF_DURATION_MS = 100

LESSON = "docker/s01e01"


def make_gif(
    path: Path,
    *,
    size: tuple[int, int] = GIF_SIZE,
    colours: tuple[tuple[int, int, int], ...] = GIF_COLOURS,
    durations: tuple[int, ...] | None = None,
) -> Path:
    """Write an animated GIF: one disc per frame, each in its own colour, transparent outside the disc."""
    durations = durations or tuple(GIF_DURATION_MS for _ in colours)
    # Palette index 0 is the transparent key; index i + 1 is colours[i]. Each frame is a disc in one colour.
    palette = [0, 0, 0]
    for colour in colours:
        palette += list(colour)
    palette += [0] * (768 - len(palette))
    w, h = size
    frames: list[Image.Image] = []
    for index in range(len(colours)):
        frame = Image.new("P", size, 0)
        frame.putpalette(palette)
        ImageDraw.Draw(frame).ellipse([w * 0.1, h * 0.1, w * 0.9, h * 0.9], fill=index + 1)
        frames.append(frame)
    frames[0].save(
        path,
        save_all=True,
        append_images=frames[1:],
        duration=list(durations),
        loop=0,
        disposal=2,
        transparency=0,
    )
    return path


def kit_style(
    tmp: Path, mode: str = "gradient", *, theme: str | None = None, program: str = "Docker Fundamentals"
) -> SlideStyle:
    """A slide style with the committed brand kit, no font files (Pillow default font) and a fixed background mode."""
    kit = load_brand_kit()
    subject = kit.subject_themes[theme] if theme else None
    backgrounds = BackgroundSettings(mode=mode, dir=tmp / "no-backgrounds")  # type: ignore[arg-type]
    return SlideStyle.from_kit(
        kit, domain="software", program_name=program, theme=subject, fonts=FontSet(), backgrounds=backgrounds
    )


def static_slides(style: SlideStyle) -> dict[str, SlideRender]:
    """Every static template with the arguments the golden hashes were taken with."""
    return {
        "title_card": render_title_card(
            style, title="Running your first container", subtitle="Docker Fundamentals",
            label="Lesson s01e01", lesson=LESSON, progress=(0, 3),
        ),  # fmt: skip
        "concept": render_concept(
            style, heading="Key ideas", bullets=["Images are templates", "Containers are running images"],
            lesson=LESSON, slide_index=1, progress=(1, 4),
        ),  # fmt: skip
        "concept_reveal": render_concept(
            style, heading="Key ideas", bullets=["Images are templates", "Containers are running images"],
            reveal=1, lesson=LESSON, slide_index=2,
        ),  # fmt: skip
        "code": render_code(
            style, heading="Run a container", code='docker run "hello" # say hi\nprint(42)',
            caption="Starts a container from an image.", language="bash", lesson=LESSON, slide_index=3,
        ),  # fmt: skip
        "outro": render_outro(
            style, course_title="Docker Fundamentals", closing="Thanks for learning", lesson=LESSON, progress=(2, 3),
        ),  # fmt: skip
    }


def png_sha256(render: SlideRender, scratch: Path) -> str:
    """sha256 of the PNG file :meth:`SlideRender.save` writes (the bytes a stored slide has)."""
    path = render.save(scratch / "frame.png")
    return hashlib.sha256(path.read_bytes()).hexdigest()
