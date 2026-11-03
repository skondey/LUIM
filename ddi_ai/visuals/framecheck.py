"""Frame-diff check of recorded Visual changes against the rendered video (task 18.11; Req 32.4).

Every Build_Step and Visual appearance recorded in the lesson's timeline QA
data (``Schedule.qa_data()["events"]``, Req 29.10) must be visible in the MP4.
For a change recorded at ``t`` the check reads the frames inside the window
``[t - 100 ms, t + 100 ms]`` and the frame just before that window, crops each
to the changed element's ``area`` (the whole frame when the event has none)
and computes the mean absolute pixel difference of every window frame against
the frame before the window. The change is visible when at least one window
frame differs by more than ``threshold`` (0-255 scale, averaged over the RGB
channels). A recorded change with no visible difference is a Visual_Gate
failure.

The comparison (:func:`mean_abs_diff`, :func:`change_visible`) is pure: PIL
images in, a number out. Frames come from a :class:`FrameSource`;
:class:`FFmpegFrameSource` extracts them with ffmpeg through
:class:`~ddi_ai.video_pipeline.ffmpeg.FFmpegRunner` (one command per checked
timestamp), and tests inject synthetic frames instead.

A change less than one frame plus 100 ms after the start of the video has no
frame before its window; it is recorded as passed with that reason (the
Visual appears on a fresh video).
"""

from __future__ import annotations

import math
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from PIL import Image, ImageChops, ImageStat

from ddi_ai.video_pipeline.ffmpeg import FFmpegRunner

#: Half-width of the check window around a recorded change (Req 32.4).
WINDOW_S = 0.1
#: Mean absolute difference (0-255) above which a cropped frame counts as changed.
DEFAULT_THRESHOLD = 1.0
DEFAULT_FPS = 30.0
#: Recorded changes that are checked: Visual appearances and Build_Steps (Req 29.10).
CHECKED_KINDS: frozenset[str] = frozenset({"visual_appear", "build_step"})
FRAMECHECK_SUFFIX = ".framecheck.json"

_EPS = 1e-6

Frame = tuple[float, Image.Image]


def framecheck_key(slug: str, lesson_id: str) -> str:
    """``courses/<slug>/qa/<lesson_id>.framecheck.json``: a lesson's stored frame-diff results."""
    return f"courses/{slug}/qa/{lesson_id}{FRAMECHECK_SUFFIX}"


# ================================================================ pure comparison


def _area_dict(area: Any) -> dict[str, int] | None:
    if area is None:
        return None
    if isinstance(area, Mapping):
        values = {k: area.get(k) for k in ("x", "y", "w", "h")}
    else:
        values = {k: getattr(area, k, None) for k in ("x", "y", "w", "h")}
    for k, v in values.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ValueError(f"area.{k} must be a finite number, got {v!r}")
    return {k: int(v) for k, v in values.items()}  # type: ignore[arg-type]


def crop_box(area: Any, size: tuple[int, int]) -> tuple[int, int, int, int]:
    """``area`` (``x, y, w, h``; None = whole frame) clipped to a ``size`` frame as a PIL box.

    Raises:
        ValueError: the area lies entirely outside the frame or is empty.
    """
    width, height = size
    a = _area_dict(area)
    if a is None:
        return (0, 0, width, height)
    left, top = max(0, a["x"]), max(0, a["y"])
    right, bottom = min(width, a["x"] + a["w"]), min(height, a["y"] + a["h"])
    if right <= left or bottom <= top:
        raise ValueError(f"area {a} has no pixels inside the {width}x{height} frame")
    return (left, top, right, bottom)


def mean_abs_diff(a: Image.Image, b: Image.Image, area: Any = None) -> float:
    """Mean absolute RGB difference (0-255) of ``a`` and ``b`` inside ``area``.

    Raises:
        ValueError: the frames differ in size, or ``area`` has no pixels in the frame.
    """
    if a.size != b.size:
        raise ValueError(f"frame sizes differ: {a.size} vs {b.size}")
    box = crop_box(area, a.size)
    ca = a.convert("RGB").crop(box)
    cb = b.convert("RGB").crop(box)
    stat = ImageStat.Stat(ImageChops.difference(ca, cb))
    return float(sum(stat.mean) / len(stat.mean))


def change_visible(
    before: Image.Image, window: Sequence[Image.Image], area: Any = None, threshold: float = DEFAULT_THRESHOLD
) -> tuple[bool, float]:
    """``(visible, largest difference)``: does any ``window`` frame differ from ``before`` by more than ``threshold``?"""
    diffs = [mean_abs_diff(before, frame, area) for frame in window]
    best = max(diffs, default=0.0)
    return best > threshold, best


# ================================================================ results


@dataclass(frozen=True)
class FrameCheck:
    """Frame-diff result of one recorded change (Req 32.4)."""

    t: float
    kind: str
    passed: bool
    visual_id: str | None = None
    beat_id: str | None = None
    target: str | None = None
    area: dict[str, int] | None = None
    diff: float | None = None  # largest mean absolute difference in the window
    threshold: float = DEFAULT_THRESHOLD
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "t": round(self.t, 3),
            "kind": self.kind,
            "passed": self.passed,
            "visual_id": self.visual_id,
            "beat_id": self.beat_id,
            "target": self.target,
            "area": self.area,
            "diff": None if self.diff is None else round(self.diff, 4),
            "threshold": self.threshold,
            "reason": self.reason,
        }


# ================================================================ frame sources


class FrameSource(Protocol):
    """Decoded video frames between two timestamps (seconds), in time order."""

    def frames(self, start_s: float, end_s: float) -> list[Frame]: ...


def frame_command(
    ffmpeg: str, video: str | Path, start_s: float, end_s: float, fps: float, pattern: str | Path
) -> list[str]:
    """ffmpeg argv writing the frames of ``[start_s, end_s]`` at ``fps`` as numbered PNGs (0-based)."""
    duration = max(0.0, end_s - start_s) + 0.5 / fps
    return [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-ss", f"{max(0.0, start_s):.3f}",
        "-i", str(video),
        "-t", f"{duration:.3f}",
        "-vf", f"fps={fps:g}",
        "-start_number", "0",
        str(pattern),
    ]  # fmt: skip


@dataclass
class FFmpegFrameSource:
    """Frames of ``video`` extracted with ``runner`` into a temporary folder."""

    video: str | Path
    runner: FFmpegRunner
    fps: float = DEFAULT_FPS

    def frames(self, start_s: float, end_s: float) -> list[Frame]:
        start = max(0.0, start_s)
        with tempfile.TemporaryDirectory(prefix="ddi-framecheck-") as tmp:
            pattern = Path(tmp) / "f_%05d.png"
            self.runner.run(frame_command(self.runner.ffmpeg, self.video, start, end_s, self.fps, pattern))
            out: list[Frame] = []
            for i, path in enumerate(sorted(Path(tmp).glob("f_*.png"))):
                with Image.open(path) as im:
                    im.load()
                    out.append((start + i / self.fps, im.copy()))
        return out


# ================================================================ checks


def _event_fields(event: Any) -> dict[str, Any]:
    if not isinstance(event, Mapping):
        to_dict = getattr(event, "to_dict", None)
        event = to_dict() if callable(to_dict) else {}
    return dict(event)


def check_event(
    event: Any, source: FrameSource, *, fps: float = DEFAULT_FPS, threshold: float = DEFAULT_THRESHOLD
) -> FrameCheck:
    """Frame-diff check of one recorded change (a ``RenderEvent`` or its ``to_dict()``)."""
    e = _event_fields(event)
    t = float(e["t"])
    kind = str(e.get("kind"))
    meta = {"visual_id": e.get("visual_id"), "beat_id": e.get("beat_id"), "target": e.get("target")}
    try:
        area = _area_dict(e.get("area"))
    except ValueError as exc:
        return FrameCheck(t, kind, False, area=None, threshold=threshold, reason=f"invalid area: {exc}", **meta)
    lo, hi = t - WINDOW_S, t + WINDOW_S
    step = 1.0 / fps
    ref = lo - step
    if ref < -_EPS:
        return FrameCheck(t, kind, True, area=area, threshold=threshold,
                          reason="no frame before the window (change at the start of the video)", **meta)  # fmt: skip
    frames = sorted(source.frames(ref, hi), key=lambda f: f[0])
    before = [img for ts, img in frames if ts < lo - _EPS]
    window = [img for ts, img in frames if lo - _EPS <= ts <= hi + _EPS]
    if not before:
        return FrameCheck(t, kind, False, area=area, threshold=threshold,
                          reason="the frame before the ±100 ms window could not be read", **meta)  # fmt: skip
    if not window:
        return FrameCheck(t, kind, False, area=area, threshold=threshold,
                          reason="no rendered frame within ±100 ms of the recorded change", **meta)  # fmt: skip
    try:
        visible, diff = change_visible(before[-1], window, area, threshold)
    except ValueError as exc:
        return FrameCheck(t, kind, False, area=area, threshold=threshold, reason=str(exc), **meta)
    reason = "" if visible else (
        f"no frame within ±100 ms differs from the frame before inside the changed area "
        f"(largest difference {diff:.2f}, threshold {threshold:g})"
    )
    return FrameCheck(t, kind, visible, area=area, diff=diff, threshold=threshold, reason=reason, **meta)


def check_events(
    events: Iterable[Any],
    source: FrameSource,
    *,
    fps: float = DEFAULT_FPS,
    threshold: float = DEFAULT_THRESHOLD,
    kinds: frozenset[str] = CHECKED_KINDS,
) -> list[FrameCheck]:
    """:func:`check_event` for every recorded change whose kind is in ``kinds``, in time order.

    Frames are read once per timestamp, so several changes at the same instant share them.
    """
    if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not math.isfinite(fps) or fps <= 0:
        raise ValueError(f"fps must be a number > 0, got {fps!r}")
    cache: dict[tuple[float, float], list[Frame]] = {}

    class _Cached:
        def frames(self, start_s: float, end_s: float) -> list[Frame]:
            key = (round(start_s, 6), round(end_s, 6))
            if key not in cache:
                cache[key] = source.frames(start_s, end_s)
            return cache[key]

    cached = _Cached()
    rows = [_event_fields(e) for e in events]
    rows = [r for r in rows if r.get("kind") in kinds]
    rows.sort(key=lambda r: float(r["t"]))
    return [check_event(r, cached, fps=fps, threshold=threshold) for r in rows]


def check_video(
    video: str | Path,
    events: Iterable[Any],
    *,
    runner: FFmpegRunner | None = None,
    fps: float = DEFAULT_FPS,
    threshold: float = DEFAULT_THRESHOLD,
    kinds: frozenset[str] = CHECKED_KINDS,
) -> list[FrameCheck]:
    """Frame-diff check of ``events`` against the rendered ``video`` using ffmpeg."""
    source = FFmpegFrameSource(video, runner or FFmpegRunner.create(), fps)
    return check_events(events, source, fps=fps, threshold=threshold, kinds=kinds)


#: ``(slug, lesson_id, recorded events) -> frame-diff results`` (None: no rendered video to check).
FrameChecker = Callable[[str, str, Sequence[Mapping[str, Any]]], list[FrameCheck] | None]


def ffmpeg_frame_checker(
    video_path: Callable[[str, str], Path | None],
    *,
    runner: FFmpegRunner | None = None,
    fps: float = DEFAULT_FPS,
    threshold: float = DEFAULT_THRESHOLD,
) -> FrameChecker:
    """A :data:`FrameChecker` for the QA_Critic: ``video_path(slug, lesson_id)`` locates the lesson MP4."""

    def checker(slug: str, lesson_id: str, events: Sequence[Mapping[str, Any]]) -> list[FrameCheck] | None:
        path = video_path(slug, lesson_id)
        if path is None or not Path(path).is_file():
            return None
        return check_video(path, events, runner=runner, fps=fps, threshold=threshold)

    return checker


__all__ = [
    "CHECKED_KINDS",
    "DEFAULT_FPS",
    "DEFAULT_THRESHOLD",
    "FRAMECHECK_SUFFIX",
    "WINDOW_S",
    "FFmpegFrameSource",
    "FrameCheck",
    "FrameChecker",
    "FrameSource",
    "change_visible",
    "check_event",
    "check_events",
    "check_video",
    "crop_box",
    "ffmpeg_frame_checker",
    "frame_command",
    "framecheck_key",
    "mean_abs_diff",
]
