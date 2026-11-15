"""Screen-capture integration and clip timing (task 19.2; Req 13.2, 13.3, 13.9).

Turns the Demo Engineer's real recordings (``courses/<slug>/demos/<id>/``:
``terminal.cast``, ``browser.webm``, ``shotlist.json``) into video segments
that line up with the narration.

* **Terminal casts** (asciicast v2) are rendered with Pillow by a small
  terminal emulator (:class:`TerminalScreen`: printable text, ``\\r``, ``\\n``,
  backspace, tab, line wrap and scroll, SGR colors, clear screen / line,
  cursor moves; other escape sequences are stripped). Events are quantised to
  the 30 fps frame grid and only distinct screen states are written as PNGs,
  each with its exact on-screen duration, then FFmpeg encodes them
  (concat demuxer). Only real cast output is drawn, never anything else.
  If the ``agg`` binary is on PATH and enabled, it renders the cast to GIF
  instead and the GIF is encoded like any recorded clip.
* **Browser recordings** (.webm) are used as-is: trimmed, scaled and padded
  to 1920x1080.
* **Sync.** Each clip has a media span (from the shot list) and the section
  gets a frame budget from the narration timing. :func:`fit_clips` keeps clips
  in order; if the footage is shorter than the narration the last frame is
  frozen, if it is longer the end is trimmed (reported as a warning).
* **Slide dwell** (Req 2.4, 2.7). With a ``pace`` (``ResolvedPace`` or its
  snapshot), :meth:`Compositor.slide` holds a slide for at least its
  ``required_dwell`` and records ``{slide_id, words, required_dwell_s,
  measured_s}`` in :attr:`Compositor.slide_qa`. The pacing values are
  re-checked (:func:`ddi_ai.pacing.preflight.assert_render_inputs`) before
  the first segment is written.
* **Atomic outputs.** :func:`atomic_render_dir` stages a render in a temp
  directory next to its destination and moves it into place only on success,
  so a failed or refused render never leaves earlier outputs half overwritten.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import tempfile
from array import array
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from ddi_ai.video_pipeline.ffmpeg import (
    EncodeSettings,
    FFmpegRunner,
    agg_command,
    concat_images_segment,
    concat_list,
    media_segment,
    still_segment,
    zoom_crop,
    zoom_filter,
)
from ddi_ai.video_pipeline.slides import (
    HEIGHT,
    WIDTH,
    SlideDwell,
    SlideStyle,
    _line_height,
    _rgb,
    _text_width,
    ensure_contrast,
    slide_frames,
)

logger = logging.getLogger(__name__)

TERMINAL_BG = "#0b1120"
TERMINAL_FG = "#e5e7eb"
# Standard ANSI 16-color palette (xterm-like). Contrast-adjusted on render.
ANSI_COLORS = (
    "#1f2937", "#ef4444", "#22c55e", "#eab308", "#3b82f6", "#d946ef", "#06b6d4", "#e5e7eb",
    "#6b7280", "#f87171", "#4ade80", "#facc15", "#60a5fa", "#e879f9", "#22d3ee", "#ffffff",
)  # fmt: skip

_ESCAPE = re.compile(
    r"\x1b\[(?P<params>[0-9;?]*)(?P<cmd>[@-~])"  # CSI
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"  # OSC (title etc.): stripped
    r"|\x1b[()][0-9A-Za-z]"  # charset selection: stripped
    r"|\x1b[@-_]"  # other 2-byte escapes: stripped
)

Cell = tuple[str, int]  # (char, color index; -1 = default)
Snapshot = tuple[tuple[Cell, ...], ...]


class CastError(ValueError):
    """The cast file is not a readable asciicast v2 recording."""


# ================================================================ terminal emulator


class TerminalScreen:
    """Minimal terminal: enough for recorded command sessions."""

    def __init__(self, cols: int = 100, rows: int = 30) -> None:
        if cols <= 0 or rows <= 0:
            raise ValueError("terminal size must be positive")
        self.cols, self.rows = cols, rows
        self.x = self.y = 0
        self.color = -1
        self.bold = False
        self.grid: list[list[Cell]] = [self._blank_row() for _ in range(rows)]

    def _blank_row(self) -> list[Cell]:
        return [(" ", -1)] * self.cols

    def _newline(self) -> None:
        self.y += 1
        if self.y >= self.rows:
            self.grid.pop(0)
            self.grid.append(self._blank_row())
            self.y = self.rows - 1

    def _put(self, ch: str) -> None:
        if self.x >= self.cols:
            self.x = 0
            self._newline()
        color = self.color + 8 if self.bold and 0 <= self.color < 8 else self.color
        row = self.grid[self.y]
        row[self.x] = (ch, color)
        self.x += 1

    def _sgr(self, params: str) -> None:
        codes = [int(p) if p.isdigit() else 0 for p in params.split(";")] if params else [0]
        i = 0
        while i < len(codes):
            c = codes[i]
            if c == 0:
                self.color, self.bold = -1, False
            elif c == 1:
                self.bold = True
            elif c == 22:
                self.bold = False
            elif 30 <= c <= 37:
                self.color = c - 30
            elif 90 <= c <= 97:
                self.color = c - 90 + 8
            elif c == 39:
                self.color = -1
            elif c in (38, 48):  # extended color: 38;5;n or 38;2;r;g;b (fg mapped to default)
                skip = 2 if i + 1 < len(codes) and codes[i + 1] == 5 else 4
                if c == 38 and skip == 2 and i + 2 < len(codes) and codes[i + 2] < 16:
                    self.color = codes[i + 2]
                i += skip
            i += 1

    def _csi(self, params: str, cmd: str) -> None:
        nums = [int(p) if p.isdigit() else 0 for p in params.lstrip("?").split(";")] if params else []
        n = nums[0] if nums and nums[0] > 0 else 1
        if cmd == "m":
            self._sgr(params)
        elif cmd == "J":
            mode = nums[0] if nums else 0
            if mode in (2, 3):
                self.grid = [self._blank_row() for _ in range(self.rows)]
            elif mode == 0:
                self.grid[self.y][self.x :] = [(" ", -1)] * (self.cols - self.x)
                for r in range(self.y + 1, self.rows):
                    self.grid[r] = self._blank_row()
            elif mode == 1:
                for r in range(self.y):
                    self.grid[r] = self._blank_row()
                self.grid[self.y][: self.x + 1] = [(" ", -1)] * min(self.cols, self.x + 1)
        elif cmd == "K":
            mode = nums[0] if nums else 0
            row = self.grid[self.y]
            if mode == 0:
                row[self.x :] = [(" ", -1)] * (self.cols - min(self.x, self.cols))
            elif mode == 1:
                row[: self.x + 1] = [(" ", -1)] * min(self.cols, self.x + 1)
            else:
                self.grid[self.y] = self._blank_row()
            self.grid[self.y] = self.grid[self.y][: self.cols]
        elif cmd in "Hf":
            row = (nums[0] if len(nums) > 0 and nums[0] > 0 else 1) - 1
            col = (nums[1] if len(nums) > 1 and nums[1] > 0 else 1) - 1
            self.y, self.x = min(row, self.rows - 1), min(col, self.cols - 1)
        elif cmd == "A":
            self.y = max(0, self.y - n)
        elif cmd == "B":
            self.y = min(self.rows - 1, self.y + n)
        elif cmd == "C":
            self.x = min(self.cols - 1, self.x + n)
        elif cmd == "D":
            self.x = max(0, self.x - n)
        elif cmd == "G":
            self.x = min(self.cols - 1, n - 1)
        # Anything else (modes, scroll regions, ...) is ignored.

    def feed(self, data: str) -> None:
        pos = 0
        for m in _ESCAPE.finditer(data):
            self._text(data[pos : m.start()])
            if m.group("cmd"):
                self._csi(m.group("params") or "", m.group("cmd"))
            pos = m.end()
        self._text(data[pos:])

    def _text(self, text: str) -> None:
        for ch in text:
            if ch == "\r":
                self.x = 0
            elif ch == "\n":
                self._newline()
            elif ch == "\b":
                self.x = max(0, self.x - 1)
            elif ch == "\t":
                self.x = min(self.cols - 1, (self.x // 8 + 1) * 8)
            elif ch == "\x1b" or ord(ch) < 32 or ord(ch) == 127:
                continue  # stray control characters (bell, lone ESC, ...)
            else:
                self._put(ch)

    def snapshot(self) -> Snapshot:
        return tuple(tuple(row) for row in self.grid)

    def lines(self) -> list[str]:
        return ["".join(ch for ch, _ in row).rstrip() for row in self.grid]


def snapshot_lines(snap: Snapshot) -> list[str]:
    return ["".join(ch for ch, _ in row).rstrip() for row in snap]


# ================================================================ cast -> states


@dataclass
class CastTimeline:
    """Distinct screen states of a cast on the frame grid."""

    cols: int
    rows: int
    fps: int
    duration: float
    states: list[tuple[int, Snapshot]]  # (first frame shown, screen), frames strictly increasing
    title: str = ""

    def state_at(self, frame: int) -> int:
        """Index of the state visible at ``frame``."""
        idx = 0
        for i, (f, _) in enumerate(self.states):
            if f <= frame:
                idx = i
            else:
                break
        return idx

    def window(self, start_frame: int, frames: int) -> list[tuple[int, int]]:
        """``[(state index, frame count), ...]`` covering ``frames`` frames from ``start_frame``."""
        out: list[tuple[int, int]] = []
        frame, end = start_frame, start_frame + frames
        while frame < end:
            i = self.state_at(frame)
            nxt = self.states[i + 1][0] if i + 1 < len(self.states) else end
            count = min(nxt, end) - frame
            if out and out[-1][0] == i:
                out[-1] = (i, out[-1][1] + count)
            else:
                out.append((i, count))
            frame += count
        return out


def parse_cast_text(text: str) -> tuple[dict, list[tuple[float, str, str]]]:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise CastError("empty cast")
    try:
        header = json.loads(lines[0])
    except ValueError as exc:
        raise CastError(f"bad cast header: {exc}") from exc
    if not isinstance(header, dict) or header.get("version") != 2:
        raise CastError("only asciicast v2 is supported")
    events: list[tuple[float, str, str]] = []
    for ln in lines[1:]:
        try:
            ev = json.loads(ln)
        except ValueError as exc:
            raise CastError(f"bad cast event: {exc}") from exc
        if isinstance(ev, list) and len(ev) == 3 and isinstance(ev[0], (int, float)) and isinstance(ev[2], str):
            events.append((float(ev[0]), str(ev[1]), ev[2]))
    return header, events


def cast_timeline(text: str, fps: int = 30) -> CastTimeline:
    """Replay a cast through :class:`TerminalScreen`, one state per frame that changes."""
    header, events = parse_cast_text(text)
    cols, rows = int(header.get("width") or 100), int(header.get("height") or 30)
    screen = TerminalScreen(cols, rows)
    states: list[tuple[int, Snapshot]] = [(0, screen.snapshot())]
    last_t = 0.0
    for t, kind, data in sorted(events, key=lambda e: e[0]):
        if kind != "o":
            continue
        last_t = max(last_t, t)
        frame = max(0, math.ceil(t * fps - 1e-6))
        screen.feed(data)
        snap = screen.snapshot()
        if states[-1][0] == frame:
            states[-1] = (frame, snap)
        elif snap != states[-1][1]:
            states.append((frame, snap))
    # Drop consecutive duplicates created by same-frame overwrites.
    deduped: list[tuple[int, Snapshot]] = []
    for f, snap in states:
        if deduped and deduped[-1][1] == snap:
            continue
        deduped.append((f, snap))
    return CastTimeline(cols, rows, fps, last_t, deduped, title=str(header.get("title") or ""))


# ================================================================ terminal rendering


@dataclass
class TerminalLayout:
    font_size: int
    cell_w: float
    line_h: int
    x0: int
    y0: int
    panel: tuple[int, int, int, int]


def terminal_layout(style: SlideStyle, cols: int, rows: int) -> TerminalLayout:
    margin, bar = 70, 56
    panel = (margin, margin, WIDTH - margin, HEIGHT - margin)
    inner_w = panel[2] - panel[0] - 60
    inner_h = panel[3] - panel[1] - bar - 40
    size = 40
    while size > 10:
        f = style.fonts.get("mono", size)
        if cols * _text_width(f, "M") <= inner_w and rows * _line_height(f) <= inner_h:
            break
        size -= 1
    f = style.fonts.get("mono", size)
    return TerminalLayout(size, _text_width(f, "M"), _line_height(f), panel[0] + 30, panel[1] + bar + 20, panel)


def render_terminal(style: SlideStyle, snap: Snapshot, *, title: str = "", layout: TerminalLayout | None = None) -> Image.Image:
    """One terminal state on the course background, as a 1920x1080 RGB image."""
    rows, cols = len(snap), len(snap[0]) if snap else 0
    layout = layout or terminal_layout(style, cols, rows)
    img = Image.new("RGB", (WIDTH, HEIGHT), _rgb(style.background))
    draw = ImageDraw.Draw(img)
    x0, y0, x1, y1 = layout.panel
    draw.rounded_rectangle([x0, y0, x1, y1], radius=20, fill=_rgb(TERMINAL_BG))
    for i, dot in enumerate(("#ef4444", "#eab308", "#22c55e")):  # decorative window controls
        cx = x0 + 34 + i * 30
        draw.ellipse([cx - 8, y0 + 20, cx + 8, y0 + 36], fill=_rgb(dot))
    if title:
        f_title = style.fonts.get("body", 26)
        color, _ = ensure_contrast("#cbd5e1", TERMINAL_BG)
        draw.text((x0 + 140, y0 + 14), title[:90], font=f_title, fill=_rgb(color))
    font = style.fonts.get("mono", layout.font_size)
    fg_default, _ = ensure_contrast(TERMINAL_FG, TERMINAL_BG)
    palette = [ensure_contrast(c, TERMINAL_BG)[0] for c in ANSI_COLORS]
    for r, row in enumerate(snap):
        y = layout.y0 + r * layout.line_h
        c = 0
        while c < len(row):  # draw runs of the same color
            color = row[c][1]
            start = c
            while c < len(row) and row[c][1] == color:
                c += 1
            text = "".join(ch for ch, _ in row[start:c])
            if not text.strip():
                continue
            fill = fg_default if color < 0 else palette[color]
            draw.text((layout.x0 + start * layout.cell_w, y), text, font=font, fill=_rgb(fill))
    return img


# ================================================================ timing


@dataclass(frozen=True)
class ClipFit:
    used_frames: int  # media frames shown
    freeze_frames: int  # extra frames holding the last frame


def fit_clips(media_frames: Sequence[int], target_frames: int) -> list[ClipFit]:
    """Fit ordered clips into ``target_frames``: freeze the last frame when short, trim the end when long."""
    fits: list[ClipFit] = []
    remaining = max(0, target_frames)
    for frames in media_frames:
        used = min(max(0, frames), remaining)
        fits.append(ClipFit(used, 0))
        remaining -= used
    if remaining > 0:
        last = max((i for i, f in enumerate(fits) if f.used_frames > 0), default=len(fits) - 1)
        if last >= 0:
            fits[last] = ClipFit(fits[last].used_frames, remaining)
    return fits


# ================================================================ segments


SLIDE_QA_FILE = "slide_qa.json"


@dataclass
class Compositor:
    """Writes one encoded segment per clip into ``workdir``.

    ``pace`` (a ``ResolvedPace`` or its snapshot, optional): slide durations come
    from ``required_dwell`` and per-slide QA records are kept in :attr:`slide_qa`.
    Without it slides last exactly the frames they are given (previous behaviour).
    """

    runner: FFmpegRunner
    settings: EncodeSettings
    style: SlideStyle
    workdir: Path
    agg: str | None = None
    pace: Any | None = None
    segments: list[Path] = field(default_factory=list)
    slide_qa: list[SlideDwell] = field(default_factory=list)
    _count: int = 0

    def __post_init__(self) -> None:
        if self.pace is not None:
            # Req 2.6: refuse before any segment is written.
            from ddi_ai.pacing.preflight import assert_render_inputs

            assert_render_inputs(self.pace, step="render")

    def _next(self, suffix: str = ".mp4") -> Path:
        self._count += 1
        return self.workdir / f"seg_{self._count:04d}{suffix}"

    def slide(
        self,
        png: Path,
        frames: int,
        *,
        slide_id: str | None = None,
        words: int | None = None,
        narration_s: float | None = None,
    ) -> Path:
        """Still segment of ``png``.

        With :attr:`pace` and the slide's on-screen ``words``, the segment lasts at
        least the slide's required dwell (Req 2.4): ``frames`` is raised to
        ``ceil(required_dwell * fps)`` when shorter. ``narration_s`` is the slide's
        narration including inserted pauses (0 when the slide has none). A QA
        record ``{slide_id, words, required_dwell_s, measured_s}`` is appended to
        :attr:`slide_qa` (Req 2.7); ``slide_id`` defaults to the PNG name.
        """
        fps = self.settings.fps
        record: SlideDwell | None = None
        if self.pace is not None and words is not None:
            frames, required = slide_frames(self.pace, words, narration_s or 0.0, fps, frames=frames)
            record = SlideDwell(
                slide_id=slide_id or Path(png).stem,
                words=int(words),
                required_dwell_s=round(required, 6),
                measured_s=round(frames / fps, 6),
            )
        out = self._next()
        self.runner.run(still_segment(self.runner.ffmpeg, png, out, frames, self.settings, self.style.background))
        self.segments.append(out)
        if record is not None:
            self.slide_qa.append(record)
        return out

    def slide_frames(self, frames: Sequence[Path], frame_counts: Sequence[int], total: int) -> Path:
        """Segment of an animated slide: each PNG frame held for its ``frame_counts`` video frames.

        The frame sequence goes through the concat demuxer like terminal states, so it reuses
        :func:`concat_images_segment` (scale / pad / fps / yuv420p, exact frame count ``total``).
        """
        if len(frames) != len(frame_counts) or not frames:
            raise ValueError("a frame sequence needs one count per frame")
        if sum(frame_counts) != total:
            raise ValueError(f"frame counts add up to {sum(frame_counts)}, not {total}")
        fps = self.settings.fps
        out = self._next()
        list_file = out.with_suffix(".txt")
        list_file.write_text(concat_list([(p, n / fps) for p, n in zip(frames, frame_counts, strict=True)]), encoding="utf-8")
        self.runner.run(concat_images_segment(self.runner.ffmpeg, list_file, out, total, self.settings, self.style.background))
        self.segments.append(out)
        return out

    def slide_qa_records(self) -> list[dict[str, Any]]:
        """Per-slide QA records for the lesson's QA data (Req 2.7)."""
        return [r.to_dict() for r in self.slide_qa]

    def write_slide_qa(self, path: Path | None = None) -> Path:
        """Write :meth:`slide_qa_records` as JSON (default ``workdir/slide_qa.json``)."""
        target = Path(path) if path is not None else self.workdir / SLIDE_QA_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.slide_qa_records(), indent=2) + "\n", encoding="utf-8")
        return target

    def terminal(
        self,
        cast: Path,
        *,
        media_start: float,
        frames: int,
        freeze_frames: int,
        title: str = "",
        demo: Any | None = None,
        panel: Any | None = None,
    ) -> Path:
        """Segment of ``frames + freeze_frames`` frames from ``media_start`` of a cast.

        ``demo`` (:class:`~ddi_ai.video_pipeline.demo_render.DemoClipOptions`): paced,
        framed and zoomed rendering; ``media_start`` is then in the paced timeline.
        Without it the cast is drawn as recorded (or with ``agg``).
        """
        fps = self.settings.fps
        out = self._next()
        total = frames + freeze_frames
        if demo is not None:
            from ddi_ai.video_pipeline.demo_render import prepare_clip, write_clip_frames

            clip = prepare_clip(cast.read_text(encoding="utf-8"), self.style, demo, fps=fps)
            entries = write_clip_frames(
                clip, out.parent, out.stem, media_start=media_start, frames=frames,
                freeze_frames=freeze_frames, fps=fps, panel=panel,
            )  # fmt: skip
            list_file = out.with_suffix(".txt")
            list_file.write_text(concat_list(list(entries)), encoding="utf-8")
            bg = clip.painter.theme.background
            self.runner.run(concat_images_segment(self.runner.ffmpeg, list_file, out, max(1, total), self.settings, bg))
            self.segments.append(out)
            return out
        if self.agg:
            gif = out.with_suffix(".gif")
            self.runner.run(agg_command(self.agg, cast, gif))
            self.runner.run(
                media_segment(
                    self.runner.ffmpeg, gif, out,
                    media_start=media_start, media_duration=max(frames, 1) / fps, frames=total,
                    freeze_seconds=freeze_frames / fps + 1 / fps, s=self.settings, pad_color=TERMINAL_BG,
                )
            )  # fmt: skip
            self.segments.append(out)
            return out
        timeline = cast_timeline(cast.read_text(encoding="utf-8"), fps)
        window = timeline.window(int(round(media_start * fps)), max(frames, 1))
        if freeze_frames:
            i, n = window[-1]
            window[-1] = (i, n + freeze_frames)
        if frames == 0 and window:  # nothing of the media fits: show its first state
            window = [(window[0][0], total)]
        layout = terminal_layout(self.style, timeline.cols, timeline.rows)
        entries: list[tuple[str | Path, float | None]] = []
        written: dict[int, Path] = {}
        for idx, count in window:
            if idx not in written:
                png = out.with_name(f"{out.stem}_state{idx:05d}.png")
                render_terminal(self.style, timeline.states[idx][1], title=title, layout=layout).save(png, format="PNG")
                written[idx] = png
            entries.append((written[idx], count / fps))
        list_file = out.with_suffix(".txt")
        list_file.write_text(concat_list(entries), encoding="utf-8")
        self.runner.run(concat_images_segment(self.runner.ffmpeg, list_file, out, total, self.settings, TERMINAL_BG))
        self.segments.append(out)
        return out

    def media(
        self,
        source: Path,
        *,
        media_start: float,
        frames: int,
        freeze_frames: int,
        zoom_box: Sequence[float] | None = None,
        source_size: tuple[int, int] = (WIDTH, HEIGHT),
    ) -> Path:
        """A recorded clip; ``zoom_box`` (x, y, w, h in source pixels) zooms to that element with a
        callout box in the brand accent (presentation only: the real frames are cropped, not edited)."""
        fps = self.settings.fps
        out = self._next()
        pre = None
        if zoom_box is not None:
            crop, callout = zoom_crop(zoom_box, source_size, (self.settings.width, self.settings.height))
            pre = zoom_filter(crop, callout, (self.settings.width, self.settings.height), self.style.accent)
        self.runner.run(
            media_segment(
                self.runner.ffmpeg, source, out,
                media_start=media_start, media_duration=max(frames, 1) / fps, frames=frames + freeze_frames,
                freeze_seconds=(freeze_frames + 1) / fps if freeze_frames else 0.0, s=self.settings,
                pad_color=self.style.background, pre_filter=pre,
            )
        )  # fmt: skip
        self.segments.append(out)
        return out

    def segments_list(self) -> Path:
        path = self.workdir / "segments.txt"
        path.write_text(concat_list([(p, None) for p in self.segments]), encoding="utf-8")
        return path


# ================================================================ visual timeline (task 18.17)

#: Zoom factor of presentation-only focus frames (highlight move / zoom / pan, Req 29.5).
FOCUS_SCALE = 1.06
#: Extra horizontal / vertical shift (share of the frame) of every second focus frame, so
#: consecutive motion events always change the picture.
FOCUS_PAN = (0.02, 0.01)
_STEP_EVENTS = frozenset({"build_step"})
_MOTION_EVENTS = frozenset({"highlight_move", "zoom", "pan"})
_T_EPS = 1e-6


@dataclass(frozen=True)
class DemoSegment:
    """The real recording shown for a demo Visual (Req 30.5): nothing is drawn over it."""

    kind: str  # "terminal" (asciicast) | "browser" (video)
    path: Path
    start_s: float
    end_s: float
    label: str = ""
    zoom_box: Sequence[float] | None = None


@dataclass(frozen=True)
class VisualPiece:
    """One encoded segment of a visual timeline (video frames ``start_frame`` .. + ``frames``)."""

    start_frame: int
    frames: int
    kind: str  # "visual" | "demo" | "blank"
    visual_id: str | None = None
    keyframe: int | None = None  # Diagram_Renderer keyframe shown (Build_Step state)
    motion: str | None = None  # presentation-only focus (highlight_move / zoom / pan)

    def to_dict(self) -> dict[str, Any]:
        return {"start_frame": self.start_frame, "frames": self.frames, "kind": self.kind,
                "visual_id": self.visual_id, "keyframe": self.keyframe, "motion": self.motion}  # fmt: skip


def _xywh(area: Any) -> tuple[float, float, float, float] | None:
    if area is None:
        return None
    get = area.get if isinstance(area, dict) else (lambda k: getattr(area, k, None))
    values = [get(k) for k in ("x", "y", "w", "h")]
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values):
        return None
    return tuple(float(v) for v in values)  # type: ignore[return-value]


def focus_frame(src: Path, area: Any, out: Path, *, n: int = 1, scale: float = FOCUS_SCALE) -> Path:
    """A presentation-only focus of keyframe ``src`` on ``area`` (Req 29.5): a slight zoom, panned
    on every second call. Only the Visual's own pixels are used, so no content is invented."""
    with Image.open(src) as im:
        img = im.convert("RGB")
    width, height = img.size
    x, y, w, h = _xywh(area) or (0.0, 0.0, float(width), float(height))
    cx, cy = x + w / 2, y + h / 2
    if n % 2 == 0:
        cx, cy = cx + width * FOCUS_PAN[0], cy + height * FOCUS_PAN[1]
    cw, ch = width / scale, height / scale
    left = min(max(0.0, cx - cw / 2), width - cw)
    top = min(max(0.0, cy - ch / 2), height - ch)
    box = (int(round(left)), int(round(top)), int(round(left + cw)), int(round(top + ch)))
    img.crop(box).resize((width, height), Image.Resampling.LANCZOS).save(out, format="PNG")
    return out


def compose_visual_timeline(
    comp: Compositor,
    schedule: Any,
    keyframes: Mapping[str, Sequence[Path]],
    demos: Mapping[str, DemoSegment],
    *,
    background: Path,
    warnings: list[str] | None = None,
) -> list[VisualPiece]:
    """Encode a :class:`~ddi_ai.visuals.timeline.Schedule` as Compositor segments.

    * Each ``visual`` span shows its Diagram_Renderer keyframes: keyframe 0 at
      its appearance and keyframe *k* from Build_Step *k* on. ``zoom`` / ``pan``
      Build_Steps and the scheduler's presentation-only motion events show a
      :func:`focus_frame` of the current keyframe on the event's area.
    * Each ``demo`` span shows the real recording from the plan's segment start,
      its last frame held when the narration is longer, trimmed when shorter.
    * Time before the first Visual and after the last one shows ``background``.

    Frame boundaries are ``round(t * fps)`` of the scheduled times, so the
    video changes on the frame nearest to each recorded RenderEvent (Req 29.10).
    """
    warnings = warnings if warnings is not None else []
    fps = comp.settings.fps

    def fr(t: float) -> int:
        return max(0, int(round(float(t) * fps)))

    total = max(1, fr(schedule.duration_s))
    pieces: list[VisualPiece] = []
    focus_dir = comp.workdir / "focus"
    focus_dir.mkdir(parents=True, exist_ok=True)
    motions = 0

    def still(png: Path, a: int, b: int, kind: str, vid: str | None = None,
              kf: int | None = None, motion: str | None = None) -> None:  # fmt: skip
        if b > a:
            comp.slide(png, b - a)
            pieces.append(VisualPiece(a, b - a, kind, vid, kf, motion))

    def focus(base: Path, area: Any) -> Path:
        nonlocal motions
        motions += 1
        return focus_frame(base, area, focus_dir / f"focus_{motions:04d}.png", n=motions)

    steps_done: dict[str, int] = {}
    cursor = 0
    events = sorted(schedule.events, key=lambda e: float(e.t))
    for span in sorted(schedule.spans, key=lambda s: float(s.start)):
        a, b = max(cursor, fr(span.start)), min(total, fr(span.end))
        if a > cursor:
            still(background, cursor, a, "blank")
        if b <= a:
            cursor = max(cursor, a)
            continue
        vid = span.visual_id
        if span.kind == "demo":
            seg = demos.get(vid or "")
            if seg is None:
                warnings.append(f"demo Visual {vid}: no recording available; background shown")
                still(background, a, b, "blank", vid)
            else:
                media = max(0, fr(seg.end_s) - fr(seg.start_s))
                fit = fit_clips([media], b - a)[0]
                if seg.kind == "terminal":
                    comp.terminal(seg.path, media_start=seg.start_s, frames=fit.used_frames,
                                  freeze_frames=fit.freeze_frames, title=seg.label)  # fmt: skip
                else:
                    comp.media(seg.path, media_start=seg.start_s, frames=fit.used_frames,
                               freeze_frames=fit.freeze_frames, zoom_box=seg.zoom_box)  # fmt: skip
                pieces.append(VisualPiece(a, b - a, "demo", vid))
            cursor = b
            continue
        frames = list(keyframes.get(vid or "") or ())
        if not frames:
            warnings.append(f"Visual {vid}: no rendered keyframes; background shown")
            still(background, a, b, "blank", vid)
            cursor = b
            continue
        k = steps_done.get(vid or "", 0)
        current, motion, pos = frames[min(k, len(frames) - 1)], None, a
        lo, hi = float(span.start) - _T_EPS, float(span.end) - _T_EPS
        for e in events:
            if e.visual_id != vid or e.kind not in _STEP_EVENTS | _MOTION_EVENTS or not lo <= float(e.t) < hi:
                continue
            f = min(b, max(a, fr(e.t)))
            if f > pos:
                still(current, pos, f, "visual", vid, k, motion)
                pos = f
            if e.kind in _STEP_EVENTS:
                k += 1
                base = frames[min(k, len(frames) - 1)]
                if getattr(e, "action", None) in ("zoom", "pan"):
                    current, motion = focus(base, e.area), str(e.action)
                else:
                    current, motion = base, None
            else:
                current, motion = focus(frames[min(k, len(frames) - 1)], e.area), str(e.kind)
        still(current, pos, b, "visual", vid, k, motion)
        steps_done[vid or ""] = k
        cursor = b
    if cursor < total:
        still(background, cursor, total, "blank")
    return pieces


def insert_holds(samples: Sequence[int], sample_rate: int, holds: Iterable[Any]) -> array:
    """Narration samples with ``hold.seconds`` of silence inserted at each ``hold.narration_at_s``
    (the Slide_Dwell holds of :func:`ddi_ai.visuals.timeline.schedule`, Req 29.8)."""
    out = array("h")
    pos = 0
    n = len(samples)
    for hold in sorted(holds, key=lambda h: float(h.narration_at_s)):
        at = min(n, max(pos, int(round(float(hold.narration_at_s) * sample_rate))))
        out.extend(array("h", samples[pos:at]))
        out.extend(array("h", bytes(2 * max(0, int(round(float(hold.seconds) * sample_rate))))))
        pos = at
    out.extend(array("h", samples[pos:]))
    return out


def held_time(t: float, holds: Iterable[Any], *, end: bool = False) -> float:
    """Narration time ``t`` in video time: plus every hold inserted before it (at it, for a start)."""
    t = float(t)
    if end:
        return t + sum(float(h.seconds) for h in holds if float(h.narration_at_s) < t - _T_EPS)
    return t + sum(float(h.seconds) for h in holds if float(h.narration_at_s) <= t + _T_EPS)


# ================================================================ atomic outputs


def _promote(staging: Path, dest: Path) -> None:
    """Move every file of ``staging`` into ``dest``; each file is replaced atomically."""
    if not dest.exists():
        os.replace(staging, dest)  # whole directory in one rename
        return
    for src in sorted(p for p in staging.rglob("*") if p.is_file()):
        target = dest / src.relative_to(staging)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(src, target)


@contextmanager
def atomic_render_dir(dest: str | Path) -> Iterator[Path]:
    """Stage a render in a temp directory and move it into ``dest`` only on success.

    The staging directory is created next to ``dest`` (same file system, so the
    move is a rename). If the block raises, the staging directory is deleted and
    ``dest`` is left exactly as it was. On success a missing ``dest`` is created by
    renaming the staging directory; otherwise each staged file replaces its
    counterpart in ``dest`` with :func:`os.replace` (other files in ``dest`` stay).
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{dest.name}.", suffix=".tmp", dir=dest.parent))
    try:
        yield staging
        _promote(staging, dest)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


__all__ = [
    "SLIDE_QA_FILE",
    "CastError",
    "CastTimeline",
    "ClipFit",
    "Compositor",
    "DemoSegment",
    "TerminalScreen",
    "VisualPiece",
    "atomic_render_dir",
    "cast_timeline",
    "compose_visual_timeline",
    "fit_clips",
    "focus_frame",
    "held_time",
    "insert_holds",
    "parse_cast_text",
    "render_terminal",
    "snapshot_lines",
    "terminal_layout",
]
