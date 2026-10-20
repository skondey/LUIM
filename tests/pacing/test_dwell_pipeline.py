"""Slide dwell, per-slide QA records, demo pacing and atomic outputs in the video pipeline.

Task 16.13 (Req 2.4, 2.5, 2.6, 2.7). FFmpeg is never run: the compositor uses a
dry-run runner that only records argv lists, and slides are drawn with Pillow.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from ddi_ai.config.schema import PacingSection
from ddi_ai.pacing.preflight import PacingConfigError
from ddi_ai.pacing.profile import resolve_pace
from ddi_ai.video_pipeline.compositor import Compositor, atomic_render_dir
from ddi_ai.video_pipeline.demo_render import DemoClipOptions, DemoPacing, prepare_clip, retime_cast
from ddi_ai.video_pipeline.ffmpeg import EncodeSettings, FFmpegRunner, still_segment
from ddi_ai.video_pipeline.slides import (
    FontSet,
    SlideDwell,
    SlideStyle,
    dwell_frames,
    render_code,
    render_concept,
    slide_frames,
)

FPS = 30
CAST = "\n".join(
    json.dumps(e)
    for e in (
        {"version": 2, "width": 100, "height": 30, "timestamp": 0},
        [0.0, "o", "$ "],
        [0.5, "o", "l"],
        [0.535, "o", "s"],
        [0.57, "o", "\r\n"],
        [0.8, "o", "\x1b[34ma.txt\x1b[0m\r\nb.txt\r\n"],
        [1.2, "o", "$ "],
    )
)


@pytest.fixture
def slow():
    return resolve_pace()  # min_slide_dwell_s 4.0, reading_s_per_word 0.3, demo typing 10 cps / hold 2.0 s


@pytest.fixture
def style():
    # No brand kit and no fonts on disk: solid background, Pillow's default font.
    return SlideStyle(
        kit=None, theme=None, background="#0f172a", text="#ffffff", accent="#38bdf8", accent_2="#a78bfa",
        code_panel="#020617", fonts=FontSet(),
    )  # fmt: skip


def _compositor(tmp_path: Path, style: SlideStyle, pace=None) -> Compositor:
    return Compositor(FFmpegRunner(dry_run=True), EncodeSettings(fps=FPS), style, tmp_path, pace=pace)


def _png(tmp_path: Path, name: str = "slide.png") -> Path:
    path = tmp_path / name
    path.write_bytes(b"png")  # never decoded: the runner does not execute FFmpeg
    return path


# ------------------------------------------------------------------ dwell frames


def test_dwell_frames_round_up_to_whole_frames():
    assert dwell_frames(4.0, 30) == 120
    assert dwell_frames(4.01, 30) == 121
    assert dwell_frames(0.3 * 7, 30) == 63  # 2.0999999999999996 s
    assert dwell_frames(0.0, 30) == 1
    with pytest.raises(ValueError):
        dwell_frames(4.0, 0)


@pytest.mark.parametrize(
    ("words", "narration_s", "frames", "expected_frames", "expected_required"),
    [
        (5, 0.0, 0, 120, 4.0),  # minimum dwell
        (20, 2.0, 0, 180, 6.0),  # reading allowance 0.3 s * 20 words
        (3, 7.5, 0, 255, 8.5),  # narration + 1 s
        (3, 7.5, 300, 300, 8.5),  # a longer narration span is kept
    ],
)
def test_slide_frames_follow_required_dwell(slow, words, narration_s, frames, expected_frames, expected_required):
    got_frames, required = slide_frames(slow, words, narration_s, FPS, frames=frames)
    assert required == pytest.approx(expected_required)
    assert got_frames == expected_frames
    assert got_frames / FPS >= required


# ------------------------------------------------------------------ compositor


def test_slide_without_pace_keeps_given_frames(tmp_path, style):
    comp = _compositor(tmp_path, style)
    png = _png(tmp_path)
    out = comp.slide(png, 45)
    assert comp.runner.commands == [[str(a) for a in still_segment("ffmpeg", png, out, 45, comp.settings, style.background)]]
    assert comp.slide_qa == [] and comp.slide_qa_records() == []


def test_slide_with_pace_holds_required_dwell_and_records_qa(tmp_path, style, slow):
    comp = _compositor(tmp_path, style, slow)
    png = _png(tmp_path)
    out = comp.slide(png, 60, slide_id="s1-intro", words=10, narration_s=2.0)  # dwell max(4, 3, 3) = 4 s

    assert comp.runner.commands[-1] == [str(a) for a in still_segment("ffmpeg", png, out, 120, comp.settings, style.background)]
    assert comp.slide_qa_records() == [
        {"slide_id": "s1-intro", "words": 10, "required_dwell_s": 4.0, "measured_s": 4.0}
    ]
    assert comp.slide_qa[0].shortfall_s is None

    # Longer than the dwell: the narration span is kept and measured as rendered.
    comp.slide(png, 300, words=2, narration_s=9.0)
    rec = comp.slide_qa[-1]
    assert (rec.slide_id, rec.required_dwell_s, rec.measured_s) == ("slide", 10.0, 10.0)


def test_slide_with_pace_but_no_word_count_is_unchanged(tmp_path, style, slow):
    comp = _compositor(tmp_path, style, slow)
    png = _png(tmp_path)
    out = comp.slide(png, 45)
    assert comp.runner.commands[-1] == [str(a) for a in still_segment("ffmpeg", png, out, 45, comp.settings, style.background)]
    assert comp.slide_qa == []


def test_write_slide_qa_json(tmp_path, style, slow):
    comp = _compositor(tmp_path, style, slow)
    comp.slide(_png(tmp_path), 0, slide_id="a", words=0)
    path = comp.write_slide_qa()
    assert path == tmp_path / "slide_qa.json"
    assert json.loads(path.read_text(encoding="utf-8")) == [
        {"slide_id": "a", "words": 0, "required_dwell_s": 4.0, "measured_s": 4.0}
    ]


def test_compositor_refuses_invalid_pace_before_writing(tmp_path, style, slow):
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(PacingConfigError, match="min_slide_dwell_s"):
        _compositor(work, style, replace(slow, min_slide_dwell_s=20.0))
    assert list(work.iterdir()) == []


def test_slide_dwell_record_reports_shortfall():
    assert SlideDwell("x", 3, 4.0, 3.9).shortfall_s is None  # within 100 ms
    assert SlideDwell("x", 3, 4.0, 3.5).shortfall_s == pytest.approx(0.5)


# ------------------------------------------------------------------ on-screen words


def test_rendered_slides_count_visible_words(style):
    concept = render_concept(style, heading="Docker images", bullets=["Images are read-only templates", "Containers run images"])
    assert concept.onscreen_words == 2 + 4 + 3
    hidden = render_concept(style, heading="Docker images", bullets=["Images are read-only templates"], reveal=0)
    assert hidden.onscreen_words == 2  # unrevealed bullets are not on screen

    code = render_code(style, heading="Run it", code="docker run hello-world", caption="Start a container", language="bash")
    assert code.onscreen_words == 2 + 3 + 3 + 1


# ------------------------------------------------------------------ demo pacing (Req 2.5)


def test_demo_pacing_comes_from_resolved_pace(slow):
    expected = DemoPacing(typing_cps=10.0, pause_after_output_s=2.0)  # slow preset demo keys
    assert DemoPacing.from_pace(slow) == expected
    assert DemoPacing.from_pace(slow.to_dict()) == expected  # stored snapshot
    assert DemoPacing.from_pace(slow.demo) == expected
    standard = resolve_pace(PacingSection(profile="standard"))
    assert DemoPacing.from_pace(standard) == DemoPacing()  # matches the video.demo defaults
    with pytest.raises(ValueError):
        DemoPacing.from_pace(None)


def test_retime_cast_uses_pace_demo_values(slow):
    rc = retime_cast(CAST, pace=slow)
    # prompt; +0.5 lead-in; 10 chars/s; Enter; +0.8; +max(2.0, 2.0 + 2 lines * 0.04)
    assert rc.times == pytest.approx([0.0, 0.5, 0.6, 0.7, 1.5, 1.5 + 2.08])
    # Without a pace the current default pacing is unchanged.
    assert retime_cast(CAST).times == retime_cast(CAST, DemoPacing()).times
    assert retime_cast(CAST, pace=slow).duration > retime_cast(CAST).duration


def test_prepare_clip_takes_pace(style, slow):
    clip = prepare_clip(CAST, style, DemoClipOptions(), pace=slow)
    assert clip.retimed.times == retime_cast(CAST, pace=slow).times
    assert clip.painter.options.pacing == DemoPacing.from_pace(slow)


# ------------------------------------------------------------------ atomic outputs


def _staging_dirs(parent: Path, dest: Path) -> list[Path]:
    return [p for p in parent.iterdir() if p.name.startswith(f".{dest.name}.")]


def test_atomic_render_dir_creates_destination(tmp_path):
    dest = tmp_path / "videos"
    with atomic_render_dir(dest) as stage:
        assert stage.parent == tmp_path and not dest.exists()
        (stage / "lesson.mp4").write_bytes(b"v1")
        (stage / "qa").mkdir()
        (stage / "qa" / "slide_qa.json").write_text("[]", encoding="utf-8")
    assert (dest / "lesson.mp4").read_bytes() == b"v1"
    assert (dest / "qa" / "slide_qa.json").read_text(encoding="utf-8") == "[]"
    assert _staging_dirs(tmp_path, dest) == []


def test_atomic_render_dir_replaces_files_and_keeps_others(tmp_path):
    dest = tmp_path / "videos"
    dest.mkdir()
    (dest / "lesson.mp4").write_bytes(b"old")
    (dest / "other.vtt").write_text("WEBVTT\n", encoding="utf-8")
    with atomic_render_dir(dest) as stage:
        (stage / "lesson.mp4").write_bytes(b"new")
        assert (dest / "lesson.mp4").read_bytes() == b"old"  # untouched until success
    assert (dest / "lesson.mp4").read_bytes() == b"new"
    assert (dest / "other.vtt").read_text(encoding="utf-8") == "WEBVTT\n"
    assert _staging_dirs(tmp_path, dest) == []


def test_failed_render_leaves_destination_unchanged(tmp_path):
    dest = tmp_path / "videos"
    dest.mkdir()
    (dest / "lesson.mp4").write_bytes(b"old")
    with pytest.raises(RuntimeError), atomic_render_dir(dest) as stage:
        (stage / "lesson.mp4").write_bytes(b"half")
        raise RuntimeError("encoder crashed")
    assert (dest / "lesson.mp4").read_bytes() == b"old"
    assert sorted(p.name for p in dest.iterdir()) == ["lesson.mp4"]
    assert _staging_dirs(tmp_path, dest) == []
