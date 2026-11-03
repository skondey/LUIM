"""Frame-diff check with synthetic PIL frames (task 18.11; Req 32.4)."""

from __future__ import annotations

import math

import pytest
from PIL import Image, ImageDraw

from ddi_ai.video_pipeline.ffmpeg import FFmpegRunner
from ddi_ai.visuals.framecheck import (
    FFmpegFrameSource,
    change_visible,
    check_event,
    check_events,
    crop_box,
    frame_command,
    mean_abs_diff,
)

SIZE = (64, 36)
BG = (20, 20, 20)
LEFT = {"x": 0, "y": 0, "w": 32, "h": 36}
RIGHT = {"x": 32, "y": 0, "w": 32, "h": 36}


def _frame(box: tuple[int, int, int, int] | None = None, color: tuple[int, int, int] = (255, 0, 0)) -> Image.Image:
    im = Image.new("RGB", SIZE, BG)
    if box is not None:
        ImageDraw.Draw(im).rectangle(box, fill=color)
    return im


class FakeVideo:
    """Frames at multiples of 1/fps; a red box appears in the left half at ``change_at``."""

    def __init__(self, change_at: float, fps: float = 10.0) -> None:
        self.change_at = change_at
        self.fps = fps
        self.calls = 0

    def frames(self, start_s: float, end_s: float) -> list[tuple[float, Image.Image]]:
        self.calls += 1
        first = math.ceil(start_s * self.fps - 1e-6)
        last = math.floor(end_s * self.fps + 1e-6)
        out = []
        for k in range(max(0, first), last + 1):
            ts = k / self.fps
            out.append((ts, _frame((4, 4, 20, 20)) if ts >= self.change_at - 1e-9 else _frame()))
        return out


def _event(t: float, kind: str = "build_step", area: dict | None = None, beat: str = "b1") -> dict:
    return {"t": t, "kind": kind, "visual_id": "v1", "beat_id": beat, "area": area, "target": "a"}


# ---------------------------------------------------------------- pure comparison


def test_identical_frames_have_zero_difference() -> None:
    assert mean_abs_diff(_frame(), _frame()) == 0.0


def test_difference_is_mean_over_area_and_channels() -> None:
    black = Image.new("RGB", (10, 10), (0, 0, 0))
    white = Image.new("RGB", (10, 10), (255, 255, 255))
    assert mean_abs_diff(black, white) == pytest.approx(255.0)
    half = Image.new("RGB", (10, 10), (0, 0, 0))
    ImageDraw.Draw(half).rectangle((0, 0, 4, 9), fill=(255, 255, 255))  # left 5 columns
    assert mean_abs_diff(black, half) == pytest.approx(127.5)
    assert mean_abs_diff(black, half, {"x": 5, "y": 0, "w": 5, "h": 10}) == 0.0


def test_change_outside_the_area_is_not_counted() -> None:
    before, after = _frame(), _frame((40, 4, 60, 20))  # box in the right half
    assert mean_abs_diff(before, after, LEFT) == 0.0
    assert mean_abs_diff(before, after, RIGHT) > 1.0
    assert mean_abs_diff(before, after) > 0.0


def test_crop_box_clips_and_rejects_empty_areas() -> None:
    assert crop_box(None, SIZE) == (0, 0, 64, 36)
    assert crop_box({"x": -5, "y": 30, "w": 20, "h": 20}, SIZE) == (0, 30, 15, 36)
    with pytest.raises(ValueError):
        crop_box({"x": 100, "y": 0, "w": 10, "h": 10}, SIZE)
    with pytest.raises(ValueError):
        mean_abs_diff(_frame(), Image.new("RGB", (10, 10)))


def test_change_visible_uses_threshold() -> None:
    before = _frame()
    faint = Image.new("RGB", SIZE, (21, 20, 20))  # mean difference 1/3
    assert change_visible(before, [faint], threshold=1.0) == (False, pytest.approx(1 / 3))
    assert change_visible(before, [faint, _frame((0, 0, 63, 35))], threshold=1.0)[0] is True
    assert change_visible(before, [], threshold=1.0) == (False, 0.0)


# ---------------------------------------------------------------- event checks


def test_change_inside_the_window_passes() -> None:
    result = check_event(_event(1.0, area=LEFT), FakeVideo(change_at=1.0), fps=10.0)
    assert result.passed and result.diff is not None and result.diff > 1.0
    assert result.beat_id == "b1" and result.area == LEFT


def test_change_rendered_late_fails() -> None:
    result = check_event(_event(1.0, area=LEFT), FakeVideo(change_at=1.5), fps=10.0)
    assert not result.passed
    assert result.diff == 0.0 and "no frame within ±100 ms" in result.reason


def test_change_in_another_element_area_fails() -> None:
    assert not check_event(_event(1.0, area=RIGHT), FakeVideo(change_at=1.0), fps=10.0).passed


def test_change_at_video_start_has_no_frame_before() -> None:
    result = check_event(_event(0.0, "visual_appear"), FakeVideo(change_at=0.0), fps=10.0)
    assert result.passed and result.diff is None and "start of the video" in result.reason


def test_unreadable_frames_fail() -> None:
    class Empty:
        def frames(self, start_s: float, end_s: float) -> list:
            return []

    result = check_event(_event(1.0), Empty(), fps=10.0)
    assert not result.passed and "could not be read" in result.reason


def test_check_events_filters_kinds_sorts_and_shares_frames() -> None:
    video = FakeVideo(change_at=1.0)
    events = [
        _event(1.0, area=LEFT),
        _event(3.0, "zoom"),  # presentation-only motion: not checked
        _event(1.0, "visual_appear", area=None),
        _event(0.5, area=LEFT),  # nothing changes at 0.5 s
    ]
    results = check_events(events, video, fps=10.0)
    assert [(r.t, r.kind, r.passed) for r in results] == [
        (0.5, "build_step", False), (1.0, "build_step", True), (1.0, "visual_appear", True)
    ]
    assert video.calls == 2  # one read per timestamp
    assert results[0].to_dict()["t"] == 0.5
    with pytest.raises(ValueError):
        check_events(events, video, fps=0)


# ---------------------------------------------------------------- ffmpeg source


def test_frame_command_reads_the_window_at_fps() -> None:
    argv = frame_command("ffmpeg", "lesson.mp4", 0.8, 1.1, 30, "out/f_%05d.png")
    assert argv[0] == "ffmpeg"
    assert argv[argv.index("-ss") + 1] == "0.800"
    assert argv[argv.index("-i") + 1] == "lesson.mp4"
    assert argv[argv.index("-vf") + 1] == "fps=30"
    assert argv[-1] == "out/f_%05d.png"
    assert float(argv[argv.index("-t") + 1]) == pytest.approx(0.3 + 0.5 / 30, abs=1e-3)


def test_ffmpeg_source_runs_through_the_runner() -> None:
    runner = FFmpegRunner(dry_run=True)
    source = FFmpegFrameSource("lesson.mp4", runner, fps=30)
    assert source.frames(0.8, 1.1) == []  # dry run writes no frames
    assert len(runner.commands) == 1 and "lesson.mp4" in runner.commands[0]
    result = check_event(_event(1.0), source, fps=30)
    assert not result.passed
