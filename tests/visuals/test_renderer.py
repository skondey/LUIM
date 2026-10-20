"""Unit tests for the Diagram_Renderer (task 17.12; Req 31.4, 31.8, 31.9, 31.12, 31.16, 31.19)."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from ddi_ai.brand.kit import load_brand_kit
from ddi_ai.video_pipeline.slides import SlideStyle
from ddi_ai.visuals import renderer
from ddi_ai.visuals.layout import LayoutSettings, TextMeasurer
from ddi_ai.visuals.palette import lesson_palette
from ddi_ai.visuals.renderer import (
    REDUCED_MOTION_MAX_MS,
    STEP_TOLERANCE_MS,
    FlashLimitError,
    MissingIconNote,
    RenderedVisual,
    Transition,
    check_flash_limit,
    highlight_colour,
    peak_flashes,
    plan_transitions,
    render_visual,
)
from ddi_ai.visuals.spec.model import BuildStep, Category, Connection, DiagramModel, Element

KIT = load_brand_kit()
STYLE = SlideStyle.from_kit(KIT)
MEASURER = TextMeasurer(STYLE.fonts)
SETTINGS = LayoutSettings(width=1280, height=720)

MODEL = DiagramModel(
    visual_type="architecture",
    visual_id="v1",
    title="Pipeline",
    categories=(Category("svc", "Service"), Category("tool", "Tool")),
    elements=(
        Element("api", "svc", "API"),
        Element("db", "svc", "Store"),
        Element("dk", "tool", "Docker", icon="docker"),
    ),
    connections=(Connection("api", "->", "db"), Connection("dk", "->", "api")),
    steps=(
        BuildStep("show", "api", "b1", 0),
        BuildStep("show", "db", "b1", 2),
        BuildStep("highlight", "api", "b1", 4),
        BuildStep("show", "dk", "b1", 6),
        BuildStep("highlight", "dk", "b1", 8),
    ),
)
PALETTE = lesson_palette(KIT, None, {MODEL.visual_id: MODEL.categories})


def _render(icons_dir: Path) -> RenderedVisual:
    return render_visual(MODEL, PALETTE, KIT, style=STYLE, settings=SETTINGS, measurer=MEASURER, icons_dir=icons_dir)


def _rgb(hex_colour: str) -> tuple[int, int, int]:
    h = hex_colour.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


@pytest.fixture
def empty_icons(tmp_path: Path) -> Path:
    folder = tmp_path / "icons_empty"
    folder.mkdir()
    return folder


def test_same_input_gives_identical_bytes(empty_icons: Path) -> None:
    a, b = _render(empty_icons), _render(empty_icons)
    assert len(a.keyframes) == len(b.keyframes)
    assert a.pngs == b.pngs
    assert [k.png[:8] for k in a.keyframes] == [b"\x89PNG\r\n\x1a\n"] * len(a.keyframes)


def test_one_keyframe_per_step_state(empty_icons: Path) -> None:
    out = _render(empty_icons)
    assert len(out.keyframes) == len(MODEL.steps) + 1
    assert [k.state.step for k in out.keyframes] == [None, *MODEL.steps]
    assert [k.state.visible for k in out.keyframes] == [
        (),
        ("api",),
        ("api", "db"),
        ("api", "db"),
        ("api", "db", "dk"),
        ("api", "db", "dk"),
    ]
    assert [k.state.highlight for k in out.keyframes] == [None, None, None, "api", "api", "dk"]
    assert len(set(out.pngs)) == len(out.keyframes)  # every step changes the picture

    # db appears at its show step, filled with its category colour.
    db = out.layout.element("db")
    base = SETTINGS.px(renderer.BASE_OUTLINE_PX)
    probe = (db.rect.x + 2 * base + 1, db.rect.cy)
    assert out.keyframes[1].image().getpixel(probe) == _rgb(PALETTE.background)
    assert out.keyframes[2].image().getpixel(probe) == _rgb(PALETTE.colour("svc"))


def test_highlight_ring_is_accent_and_twice_the_outline(empty_icons: Path) -> None:
    out = _render(empty_icons)
    api = out.layout.element("api")
    base = SETTINGS.px(renderer.BASE_OUTLINE_PX)
    ring_w = renderer.HIGHLIGHT_FACTOR * base
    assert ring_w >= 2 * base
    ring = api.rect.inset(-(base + ring_w))
    probe = (ring.cx, ring.y + ring_w // 2)
    accent = _rgb(highlight_colour(PALETTE, PALETTE.colour("svc")))
    assert highlight_colour(PALETTE, PALETTE.colour("svc")) in PALETTE.accents
    assert out.keyframes[2].image().getpixel(probe) == _rgb(PALETTE.background)
    assert out.keyframes[3].image().getpixel(probe) == accent
    assert out.keyframes[5].image().getpixel(probe) == _rgb(PALETTE.background)  # highlight moved to dk


def test_missing_icon_draws_generic_shape_and_records_note(empty_icons: Path) -> None:
    out = _render(empty_icons)
    assert out.icons == ()
    assert out.qa_notes == (MissingIconNote("v1", "dk", "docker"),)
    note = out.qa_notes[0].to_dict()
    assert note["kind"] == "missing_icon" and "docker" in note["message"] and "v1" in note["message"]
    dk = out.layout.element("dk")
    assert dk.icon is not None
    # The icon slot shows the category shape (label colour outline on the fill), not a badge.
    crop = out.keyframes[-1].image().crop((dk.icon.x, dk.icon.y, dk.icon.right, dk.icon.bottom))
    colours = {c for _, c in crop.getcolors(maxcolors=1 << 16) or []}
    assert _rgb(PALETTE.colour("tool")) in colours


def test_available_icon_is_used_and_recorded(tmp_path: Path) -> None:
    folder = tmp_path / "icons"
    folder.mkdir()
    Image.new("RGBA", (64, 64), (10, 120, 200, 255)).save(folder / "docker.png")
    out = _render(folder)
    assert out.qa_notes == ()
    assert len(out.icons) == 1
    record = out.icons[0]
    assert (record.element, record.tool, record.label) == ("dk", "docker", "Docker")
    assert record.source.endswith("docker.png") and record.licence
    dk = out.layout.element("dk")
    assert dk.icon is not None
    assert out.keyframes[-1].image().getpixel((dk.icon.cx, dk.icon.cy)) == (10, 120, 200)


def test_reduced_motion_uses_short_cuts_or_fades(empty_icons: Path) -> None:
    out = _render(empty_icons)
    times = [0.5, 1.0, 1.2, 2.0, 2.05]
    reduced = plan_transitions(out, times, reduced_motion=True)
    assert len(reduced) == len(MODEL.steps)
    for tr, t in zip(reduced, times, strict=True):
        assert tr.kind in ("cut", "cross_fade")
        assert tr.duration_ms <= REDUCED_MOTION_MAX_MS
        assert abs(tr.start_ms - round(t * 1000)) <= STEP_TOLERANCE_MS
        assert tr.end_ms - round(t * 1000) <= STEP_TOLERANCE_MS
    assert reduced[3].kind == "cut"  # 50 ms gap to the next step

    normal = plan_transitions(out, times, reduced_motion=False)
    assert normal[0].kind == "slide_in"
    assert plan_transitions(out, times, reduced_motion=True) == reduced  # deterministic timestamps


def _flashes(*starts: int) -> list[Transition]:
    return [Transition(i + 1, "show", "cut", s, 0, flash=True) for i, s in enumerate(starts)]


def test_flash_limiter() -> None:
    check_flash_limit(_flashes(0, 400, 800, 1200))  # at most 3 in any 1 s window
    check_flash_limit([*_flashes(0, 100, 200), Transition(4, "show", "cut", 300, 0, flash=False)])
    assert peak_flashes(_flashes(0, 400, 800, 1200)) == (3, 0)
    with pytest.raises(FlashLimitError) as exc:
        check_flash_limit(_flashes(0, 250, 500, 750))
    assert (exc.value.count, exc.value.window_start_ms, exc.value.limit) == (4, 0, 3)


def test_no_window_chrome_api() -> None:
    names = [n.lower() for n in dir(renderer)]
    assert not [n for n in names if "chrome" in n or "terminal" in n or "browser" in n or "window_frame" in n]
