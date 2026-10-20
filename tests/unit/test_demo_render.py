"""Paced, framed and zoomed terminal demos (C4). Pillow only, no FFmpeg."""

from __future__ import annotations

import json

import pytest

from ddi_ai.agents.scriptwriter import LessonScriptDocument
from ddi_ai.agents.video_producer import build_edl
from ddi_ai.brand.kit import contrast_ratio, load_brand_kit
from ddi_ai.config.schema import VideoSection
from ddi_ai.demo.executor import parse_cast
from ddi_ai.video_pipeline.compositor import snapshot_lines
from ddi_ai.video_pipeline.demo_render import (
    DemoClipOptions,
    DemoPacing,
    DemoTheme,
    cd_target,
    demo_layout,
    frame_plan,
    panel_for,
    prepare_clip,
    recorded_text,
    retime_cast,
)
from ddi_ai.video_pipeline.ffmpeg import zoom_crop
from ddi_ai.video_pipeline.icons import BADGE_LICENCE, detect_tool, tool_icon
from ddi_ai.video_pipeline.slides import SlideStyle

SLUG, LESSON = "docker", "s01e01"
KEY = f"courses/{SLUG}/demos/{LESSON}/terminal.cast"
PACING = DemoPacing(typing_cps=10, pause_before_command_s=0.5, pause_after_command_s=0.8, pause_after_output_s=1.5,
                    pause_per_output_line_s=0.04, max_pause_after_output_s=4.0, min_pace_scale=0.5,
                    max_pace_stretch=1.5)  # fmt: skip

# Shape written by DemoExecutor: prompt, one event per typed char, Enter, real output, prompt.
EVENTS = [
    [0.0, "o", "$ "],
    [0.5, "o", "l"],
    [0.535, "o", "s"],
    [0.57, "o", "\r\n"],
    [0.8, "o", "\x1b[34ma.txt\x1b[0m\r\nb.txt\r\n"],
    [1.2, "o", "$ "],
]
CAST = "\n".join([json.dumps({"version": 2, "width": 100, "height": 30, "timestamp": 0}), *map(json.dumps, EVENTS)])


@pytest.fixture(scope="module")
def style():
    return SlideStyle.from_kit(load_brand_kit(), domain="software")


# ---------------------------------------------------------------- pacing


def test_pacing_math_typing_pauses_and_output_reading_time():
    rc = retime_cast(CAST, PACING)
    assert rc.paced and [s.role for s in rc.steps] == ["prompt", "type", "type", "enter", "output", "prompt"]
    # prompt; +0.5 lead-in; 10 chars/s; Enter after the last char; +0.8; +1.5 + 2 lines * 0.04
    assert rc.times == pytest.approx([0.0, 0.5, 0.6, 0.7, 1.5, 1.5 + 1.58])
    assert rc.span(0.5, 1.2) == pytest.approx((0.0, 3.08))
    assert PACING.output_pause(200) == 4.0  # capped
    assert PACING.output_pause(0) == 1.5
    assert [t for t, _, _ in rc.events(2.0)] == pytest.approx([2 * t for t in rc.times])  # linear in scale


def test_command_without_output_still_pauses():
    header = json.dumps({"version": 2, "width": 100, "height": 30, "timestamp": 0})
    cast = "\n".join([header, *(json.dumps(e) for i, e in enumerate(EVENTS) if i != 4)])
    rc = retime_cast(cast, PACING)
    assert [s.role for s in rc.steps][-2:] == ["enter", "prompt"]
    assert rc.times[-1] == pytest.approx(0.7 + 0.8 + 1.5)


def test_real_output_is_preserved_byte_for_byte():
    rc = retime_cast(CAST, PACING)
    original = [e[2] for e in EVENTS]
    assert [data for _, _, data in rc.events(1.3)] == original  # same data, same order
    _, events = parse_cast(rc.text(1.3))
    assert [e[2] for e in events] == original
    assert recorded_text(rc.text()) == recorded_text(CAST) == "".join(original)


def test_unknown_cast_shape_keeps_recorded_timing():
    cast = "\n".join([json.dumps({"version": 2, "width": 80, "height": 20}), json.dumps([0.0, "o", "$ "]),
                      json.dumps([0.2, "o", "echo hello"]), json.dumps([0.5, "o", "\r\nhello\r\n$ "])])  # fmt: skip
    rc = retime_cast(cast, PACING)
    assert not rc.paced and rc.times == [0.0, 0.2, 0.5]


# ----------------------------------------------------- narration coverage (EDL)


def demo_script(demo_seconds: float) -> LessonScriptDocument:
    rows = [("shot_01", "title_card", "slide", 2.0), ("shot_02", "demo", "screen_capture", demo_seconds)]
    sections, t = [], 0.0
    for sid, name, shot, d in rows:
        sections.append({
            "id": sid, "section": name, "shot": shot, "attrs": {"demo": shot, "concept": "List files"} if name == "demo" else {},
            "start_seconds": t, "end_seconds": t + d, "narration": "We list the files. Then we read the output.",
            "word_count": 8,
            "samples": [{"kind": "terminal", "language": "bash", "code": "$ ls", "commands": ["ls"]}] if name == "demo" else [],
        })  # fmt: skip
        t += d
    return LessonScriptDocument.model_validate({
        "course_slug": SLUG, "course_title": "Docker", "lesson_id": LESSON, "lesson_title": "Files",
        "lesson_type": "hands_on", "template": "hands_on", "domain": "software", "technical": True,
        "physical_skill": False, "words_per_minute": 150, "planned_seconds": 60, "estimated_seconds": t,
        "sections": sections,
    })  # fmt: skip


SHOTLIST = {"review_required": False, "shots": [
    {"id": "demo_01", "order": 1, "kind": "terminal", "source": "terminal.cast", "section_id": "shot_02",
     "label": "ls", "media_start_seconds": 0.5, "media_end_seconds": 1.2, "failed": False},
]}  # fmt: skip


def demo_entry(seconds: float):
    edl = build_edl(demo_script(seconds), None, SHOTLIST, outro_seconds=0, casts={KEY: retime_cast(CAST, PACING)},
                    pacing=PACING)  # fmt: skip
    return next(e for e in edl.entries if e.id == "shot_02")


def test_demo_slows_down_then_holds_to_cover_long_narration():
    entry = demo_entry(20.0)
    (clip,) = entry.clips
    assert clip.pace_scale == pytest.approx(1.5)  # max stretch
    assert clip.frames == round(3.08 * 1.5 * 30) and clip.freeze_frames == entry.frames - clip.frames > 0
    assert clip.media_start_seconds == 0.0 and clip.media_end_seconds == pytest.approx(3.08 * 1.5)
    assert entry.tool == "bash" and entry.demo_keyword == "List files"
    assert not entry.warnings


def test_demo_speeds_up_to_fit_short_narration_and_never_cuts_it():
    fits = demo_entry(2.5)
    (clip,) = fits.clips
    assert clip.pace_scale == pytest.approx(2.5 / 3.08, abs=1e-3) and clip.total_frames == fits.frames
    too_short = demo_entry(1.0)
    (clip,) = too_short.clips
    assert clip.pace_scale == 0.5 and clip.total_frames == too_short.frames == 30  # the narration span is kept
    assert any("fastest pacing" in w for w in too_short.warnings)


def test_without_pacing_inputs_the_recorded_timing_is_kept():
    entry = next(e for e in build_edl(demo_script(3.0), None, SHOTLIST, outro_seconds=0).entries if e.id == "shot_02")
    (clip,) = entry.clips
    assert clip.pace_scale is None and clip.frames == 21 and clip.freeze_frames == 69


# ---------------------------------------------------------------- zoom / layout


@pytest.mark.parametrize("mode", ["split", "full"])
def test_zoom_keeps_text_at_least_min_font(style, mode):
    wide = demo_layout(style, cols=100, content_cols=100, min_font=30, mode=mode)
    narrow = demo_layout(style, cols=100, content_cols=20, min_font=30, mode=mode)
    for lay in (wide, narrow):
        assert lay.font_size >= 30
        inner_w = lay.inner[2] - lay.inner[0]
        assert lay.cols_visible * lay.cell_w <= inner_w and lay.rows_visible * lay.line_h <= lay.inner[3] - lay.inner[1]
    assert narrow.font_size >= wide.font_size
    if wide.emu_cols < 100:  # too wide at 30 px: re-wrapped at the visible width, never shrunk
        assert wide.font_size == 30 and wide.emu_cols == wide.cols_visible


def test_rendered_terminal_shows_real_output_with_prompt_and_chrome(style):
    options = DemoClipOptions(pacing=PACING, layout="split", title="bash — Files", tool="docker")
    clip = prepare_clip(CAST, style, options)
    last = clip.states[-1]
    lines = snapshot_lines(last.snap)
    assert lines[0] == "user@sandbox:~/workspace$ ls"
    assert lines[1:3] == ["a.txt", "b.txt"]  # real output text (ANSI colour kept as cell colour)
    assert any(color >= 0 for ch, color in last.snap[1] if ch != " ")
    assert last.highlight == (0, 0)  # the command that ran is highlighted
    assert clip.layout.font_size >= 30
    panel = panel_for("List files", ["We list the files.", "Then we read the output."], entry_frames=90, offset_frames=0)
    plan = frame_plan(clip.states, clip.layout, start_frame=0, frames=60, freeze_frames=60, panel=panel)
    assert sum(n for _, n in plan) == 120
    held = [k for k, _ in plan if k.state == plan[-1][0].state]
    assert {k.cursor_on for k in held} == {True, False}  # the cursor blinks while the last frame is held
    assert {k.bullet for k, _ in plan} == {0, 1}  # the side panel follows the narration
    image = clip.render(plan[0][0])
    assert image.size == (1920, 1080)


def test_theme_text_meets_wcag_aa(style):
    theme = DemoTheme.from_style(style)
    assert contrast_ratio(theme.fg, theme.terminal_bg) >= 4.5
    assert contrast_ratio(theme.fg_band, theme.band) >= 4.5
    assert contrast_ratio(theme.title_fg, theme.title_bg) >= 4.5
    assert contrast_ratio(theme.panel_dim, theme.panel_bg) >= 4.5
    assert all(contrast_ratio(c, theme.terminal_bg) >= 4.5 for c in theme.palette)


def test_prompt_directory_follows_successful_cd():
    assert cd_target("~/workspace", "cd app") == "~/workspace/app"
    assert cd_target("~/workspace/app", "cd ..") == "~/workspace"
    assert cd_target("~/workspace", "cd /tmp") == "/tmp"
    assert cd_target("~/workspace", "cd app && ls") is None


def test_browser_zoom_crop_and_callout():
    crop, callout = zoom_crop((900, 500, 120, 40), (1920, 1080), (1920, 1080))
    w, h, x, y = crop
    assert 0 <= x and 0 <= y and x + w <= 1920 and y + h <= 1080
    assert abs(w / h - 16 / 9) < 0.02 and w <= 1920 / 1.0 and w >= 1920 / 2.5 - 2
    cx, cy, cw, ch = callout
    assert 0 <= cx and cx + cw <= 1920 and 0 <= cy and cy + ch <= 1080 and cw > 120  # zoomed in


# ---------------------------------------------------------------- icons


def test_tool_detection_and_badge_fallback(tmp_path):
    assert detect_tool(["docker run nginx:1.27-alpine"]) == "docker"
    assert detect_tool(["ls", "kubectl get pods"]) == "kubernetes"
    assert detect_tool(["sudo apt-get install -y curl"]) == "linux"
    assert detect_tool([], "Terraform state") == "terraform"
    assert detect_tool(["ls", "cat a.txt"]) == "bash"
    assert detect_tool([]) is None
    icon = tool_icon("git", 64, fill="#2563eb", text_color="#ffffff", icons_dir=tmp_path)
    assert icon is not None and icon.source == "generated" and icon.licence == BADGE_LICENCE
    assert icon.image.size == (64, 64) and icon.image.mode == "RGBA"
    assert tool_icon("cobol", 64, fill="#2563eb", text_color="#ffffff") is None


def test_render_version_and_demo_config_defaults():
    from ddi_ai.agents.video_producer import RENDER_VERSION

    demo = VideoSection().demo
    assert RENDER_VERSION >= 3
    assert (demo.typing_cps, demo.pause_after_command_s, demo.pause_after_output_s, demo.min_font_px) == (14.0, 0.8, 1.5, 30)
    assert VideoSection().demo_ratio_target == 0.6
