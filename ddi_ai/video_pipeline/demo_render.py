"""Realistic, paced and zoomed terminal demos (C4; Req 2.13-2.16, 3.7).

Presentation only. The recorded cast (``demos/<id>/<section>.cast`` /
``terminal.cast``) is never edited: every event keeps its exact data, in the
same order. What changes is *when* each event appears, how the terminal is
framed and how big it is drawn:

* **Pacing** (:func:`retime_cast`). Casts written by
  :class:`~ddi_ai.demo.executor.DemoExecutor` have a fixed shape per command:
  prompt ``"$ "``, one event per typed character, ``"\\r\\n"`` (Enter), the
  real output in one event, the next prompt. Each event is re-timed with
  :class:`DemoPacing`: ``pause_before_command_s`` after the prompt, typing at
  ``typing_cps`` characters per second, ``pause_after_command_s`` after Enter,
  and after the output ``pause_after_output_s`` plus
  ``pause_per_output_line_s`` per output line (capped). Casts of another shape
  keep their recorded timing. All durations scale linearly, so the video
  producer can speed the demo up (down to ``min_pace_scale``) or slow it down
  (up to ``max_pace_stretch``) to cover the narration, then hold the last
  frame; narration is never cut.
* **Window** (:func:`render_frame`). A terminal window with a title bar
  (three window dots, the tool icon and ``bash — <lesson>``), a dark theme
  from the brand kit's panel colour (``SlideStyle.code_panel``; a light panel
  colour falls back to a neutral dark), a coloured prompt
  (``user@sandbox:~/workspace$`` from ``video.demo.prompt``; the shown
  directory follows successful ``cd`` commands), ANSI colours from the
  recorded output, a block cursor (solid while typing, blinking when idle)
  and the current command highlighted with the brand accent. All text
  colours are WCAG-AA checked against what is behind them.
* **Zoom** (:func:`demo_layout`). The font is the largest that fits the
  widest line of the cast, never below ``video.demo.min_font_px`` (30 px at
  1080p). If the cast is too wide for that, lines are re-wrapped at the
  visible width (like resizing a terminal window: same text, other line
  breaks). Only the last rows that fit are shown, following the cursor, with a
  smooth pan when output grows (long output pans down from its command).
* **Split layout** (``video.demo.layout: split``). The terminal takes 70% of
  the width; a side panel shows the tool icon, the concept keyword of the shot
  and the narration's sentences, the one being spoken highlighted, so talking
  and demo happen together.
* **Real output only** (:func:`unrecorded_lines`, Req 30.5). Zoom, crop, pan
  and the highlight / callout band add no command or output text: every line
  in the terminal window is a line, or a contiguous slice of a line, of the
  recorded cast (the configured prompt stands for the recorded ``"$ "``).
"""

from __future__ import annotations

import bisect
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageDraw

from ddi_ai.brand.kit import relative_luminance
from ddi_ai.video_pipeline.compositor import (
    ANSI_COLORS,
    TERMINAL_BG,
    TERMINAL_FG,
    CastError,
    Snapshot,
    TerminalScreen,
    parse_cast_text,
)
from ddi_ai.video_pipeline.icons import ToolIcon, tool_icon
from ddi_ai.video_pipeline.slides import (
    HEIGHT,
    WIDTH,
    SlideStyle,
    _hex,
    _line_height,
    _rgb,
    _text_width,
    ensure_contrast,
    wrap_text,
)

CAST_PROMPT = "$ "
DEFAULT_PROMPT = "user@sandbox:~/workspace$ "
DEFAULT_MIN_FONT_PX = 30
MAX_FONT_PX = 36
HISTORY_ROWS = 160  # emulator scrollback (rows kept above the visible window)
BLINK_FRAMES = 15  # cursor on / off every 0.5 s at 30 fps
IDLE_BEFORE_BLINK = 15
PAN_MIN_FRAMES = 8
SPLIT_TERMINAL_SHARE = 0.70
TEXT_PAD = 12  # px left of the first column inside the text area
_EPS = 1e-6

Role = Literal["prompt", "type", "enter", "output", "other"]
Layout = Literal["split", "full"]
Box = tuple[int, int, int, int]
_PROMPT_PARTS = re.compile(r"^(?P<who>[^:\s]+)(?P<colon>:)(?P<dir>[^$#]*?)(?P<end>[$#] ?)$")
_CD = re.compile(r"^\s*cd\s+(?P<dir>[A-Za-z0-9._/~-]+)\s*$")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[()][0-9A-Za-z]|\x1b[@-_]")


# ================================================================ pacing


@dataclass(frozen=True)
class DemoPacing:
    """Render-time demo pacing (``video.demo``)."""

    typing_cps: float = 14.0
    pause_before_command_s: float = 0.5
    pause_after_command_s: float = 0.8
    pause_after_output_s: float = 1.5
    pause_per_output_line_s: float = 0.04
    max_pause_after_output_s: float = 4.0
    min_pace_scale: float = 0.5
    max_pace_stretch: float = 1.5

    @classmethod
    def from_config(cls, demo: Any | None) -> DemoPacing:
        """From ``video.demo`` (model / object / mapping) or ``ResolvedPace.demo``; missing keys keep defaults."""
        if demo is None:
            return cls()
        values = {}
        for name in cls.__dataclass_fields__:
            value = demo.get(name) if isinstance(demo, Mapping) else getattr(demo, name, None)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                values[name] = float(value)
        return cls(**values)

    @classmethod
    def from_pace(cls, pace: Any) -> DemoPacing:
        """Typing and hold values of the active Pace_Profile (``ResolvedPace.demo``, Req 2.5).

        ``pace`` is a ``ResolvedPace``, its JSON snapshot (``ResolvedPace.to_dict()``),
        or the demo part alone (``VideoDemoPacing`` or its mapping).
        """
        if pace is None:
            raise ValueError("no Pace_Profile given for demo pacing")
        if isinstance(pace, Mapping):
            demo = pace.get("demo", pace)
        else:
            demo = getattr(pace, "demo", pace)
        return cls.from_config(demo)

    @property
    def char_seconds(self) -> float:
        return 1.0 / self.typing_cps if self.typing_cps > 0 else 0.0

    def output_pause(self, lines: int) -> float:
        """Reading time after an output of ``lines`` lines."""
        base = self.pause_after_output_s
        return max(base, min(self.max_pause_after_output_s, base + self.pause_per_output_line_s * max(0, lines)))

    def clamp_scale(self, scale: float) -> float:
        return min(self.max_pace_stretch, max(self.min_pace_scale, scale))


@dataclass(frozen=True)
class CastStep:
    """One output event of a cast with its role in the executor's command pattern."""

    t: float  # recorded time
    data: str  # exact recorded data
    role: Role
    command: int  # index of the command this event belongs to (-1: before the first)


def classify_cast(events: Sequence[tuple[float, str, str]]) -> list[CastStep]:
    """Roles of the ``"o"`` events (other event kinds are not drawn and are dropped)."""
    out: list[CastStep] = []
    state = "idle"
    command = -1
    for t, kind, data in events:
        if kind != "o":
            continue
        role: Role
        if data == CAST_PROMPT:
            role, state = "prompt", "idle"
        elif state == "typing" and data == "\r\n":
            role, state = "enter", "ran"
        elif state in ("idle", "typing") and len(data) == 1:
            if state == "idle":
                command += 1
            role, state = "type", "typing"
        elif state == "ran":
            role = "output"
        else:
            role = "other"
        out.append(CastStep(float(t), data, role, command))
    return out


@dataclass
class RetimedCast:
    """A cast with presentation timing (at scale 1). Event data and order are the recording's."""

    header: dict[str, Any]
    steps: list[CastStep]
    times: list[float]  # presentation time per step at scale 1
    paced: bool  # False: unknown cast shape, recorded timing kept
    lead_in: float = 0.0  # pause between a prompt and the first typed character
    _recorded: list[float] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        self._recorded = [s.t for s in self.steps]

    @property
    def duration(self) -> float:
        return self.times[-1] if self.times else 0.0

    @property
    def command_count(self) -> int:
        return max((s.command for s in self.steps), default=-1) + 1

    def map_start(self, recorded: float) -> float:
        """Presentation time of the first event at or after ``recorded`` (scale 1)."""
        i = bisect.bisect_left(self._recorded, recorded - _EPS)
        return self.times[i] if i < len(self.times) else self.duration

    def map_end(self, recorded: float) -> float:
        """Presentation time of the last event at or before ``recorded`` (scale 1)."""
        i = bisect.bisect_right(self._recorded, recorded + _EPS) - 1
        return self.times[i] if i >= 0 else 0.0

    def span(self, start: float, end: float) -> tuple[float, float]:
        """Presentation window for a recorded ``[start, end]`` (e.g. shot media spans), with the lead-in."""
        a = max(0.0, self.map_start(start) - self.lead_in)
        return a, max(a, self.map_end(end))

    def events(self, scale: float = 1.0) -> list[tuple[float, str, str]]:
        return [(round(t * scale, 6), "o", s.data) for t, s in zip(self.times, self.steps, strict=True)]

    def text(self, scale: float = 1.0) -> str:
        """The paced cast as asciicast v2 (same header, same event data)."""
        from ddi_ai.demo.executor import dump_cast

        return dump_cast(self.header, self.events(scale))


def retime_cast(text: str, pacing: DemoPacing | None = None, *, pace: Any | None = None) -> RetimedCast:
    """Presentation timing for a recorded cast (see module docstring). Raises :class:`CastError`.

    ``pace`` (a ``ResolvedPace`` or its snapshot) takes the demo values of the
    active Pace_Profile (``ResolvedPace.demo``) and replaces ``pacing``.
    """
    if pace is not None:
        pacing = DemoPacing.from_pace(pace)
    pacing = pacing or DemoPacing()
    header, events = parse_cast_text(text)
    steps = classify_cast(sorted(events, key=lambda e: e[0]))
    roles = {s.role for s in steps}
    if "type" not in roles or "enter" not in roles or "other" in roles:
        return RetimedCast(header, steps, [s.t for s in steps], paced=False)
    char = pacing.char_seconds
    t = 0.0
    times: list[float] = []
    last: Role | None = None
    lines = 0
    for s in steps:
        if s.role == "prompt":
            if last == "output":
                t += pacing.output_pause(lines)
            elif last == "enter":  # the command printed nothing
                t += pacing.pause_after_command_s + pacing.output_pause(0)
        elif s.role == "type":
            t += char if last == "type" else pacing.pause_before_command_s
        elif s.role == "enter":
            t += char
        elif s.role == "output":
            if last == "enter":
                t += pacing.pause_after_command_s
                lines = 0
            lines += s.data.count("\n")
        times.append(round(t, 6))
        last = s.role
    return RetimedCast(header, steps, times, paced=True, lead_in=pacing.pause_before_command_s)


def content_columns(steps: Sequence[CastStep], prompt: str, limit: int) -> int:
    """Widest line the cast shows (prompt + command, output lines), capped at ``limit`` columns."""
    widest = 0
    line = 0
    for s in steps:
        data = prompt if s.role == "prompt" else _ANSI.sub("", s.data)
        for ch in data:
            if ch in "\r\n":
                line = 0
            else:
                line += 8 - line % 8 if ch == "\t" else 1
                widest = max(widest, line)
    return max(1, min(limit, widest))


# ================================================================ prompt


def prompt_parts(prompt: str) -> tuple[str, str, str, str] | None:
    m = _PROMPT_PARTS.match(prompt)
    return (m["who"], m["colon"], m["dir"], m["end"]) if m else None


def prompt_ansi(prompt: str, directory: str | None = None) -> str:
    """The configured prompt with ANSI colours (user@host green, directory blue)."""
    parts = prompt_parts(prompt)
    if parts is None:
        return f"\x1b[1;32m{prompt}\x1b[0m"
    who, colon, dirname, end = parts
    return f"\x1b[1;32m{who}\x1b[0m{colon}\x1b[1;34m{directory if directory is not None else dirname}\x1b[0m{end}"


def cd_target(directory: str, command: str) -> str | None:
    """Directory shown after a successful simple ``cd <dir>`` (None: not a simple cd)."""
    m = _CD.match(command)
    if not m or m["dir"] in ("-", "~"):
        return None
    target = m["dir"]
    parts = [""] if target.startswith("/") else directory.split("/")
    for seg in target.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if len(parts) > 1:
                parts.pop()
            continue
        parts.append(seg)
    shown = "/".join(parts)
    return shown or "/"


# ================================================================ emulator states


class TrackingScreen(TerminalScreen):
    """:class:`TerminalScreen` that counts scrolled-off rows."""

    def __init__(self, cols: int, rows: int) -> None:
        super().__init__(cols, rows)
        self.scrolled = 0

    def _newline(self) -> None:
        if self.y + 1 >= self.rows:
            self.scrolled += 1
        super()._newline()


@dataclass(frozen=True)
class DemoState:
    frame: int  # first frame shown
    snap: Snapshot  # rows 0..used-1 of the emulator
    cursor: tuple[int, int]  # (col, row)
    highlight: tuple[int, int] | None  # current command rows (first, last), emulator rows
    typing: bool
    command: int
    scrolled: int


def demo_states(
    retimed: RetimedCast, *, scale: float, fps: int, cols: int, prompt: str = DEFAULT_PROMPT
) -> list[DemoState]:
    """Screen states on the frame grid (one per frame that changes), with cursor and highlight."""
    rows = max(int(retimed.header.get("height") or 30), HISTORY_ROWS)
    screen = TrackingScreen(cols, rows)
    parts = prompt_parts(prompt)
    directory = parts[2] if parts else None
    show_prompt = prompt != CAST_PROMPT
    states: list[DemoState] = []
    typed = ""
    had_output = False
    hl_start: int | None = None  # absolute rows (row + scrolled)
    hl_end: int | None = None
    used = 1
    interned: dict[tuple[Any, ...], tuple[Any, ...]] = {}  # identical rows shared between states

    def push(t: float, step: CastStep | None) -> None:
        nonlocal used
        used = max(used, screen.y + 1)
        snap = tuple(interned.setdefault(row_t, row_t) for row_t in (tuple(row) for row in screen.grid[:used]))
        highlight = None
        if hl_start is not None:
            last = hl_end if hl_end is not None else screen.y + screen.scrolled
            a, b = hl_start - screen.scrolled, last - screen.scrolled
            if b >= 0:
                highlight = (max(0, a), b)
        state = DemoState(
            frame=max(0, math.ceil(t * scale * fps - 1e-6)),
            snap=snap,
            cursor=(min(screen.x, cols - 1), screen.y),
            highlight=highlight,
            typing=step is not None and step.role == "type",
            command=step.command if step is not None else -1,
            scrolled=screen.scrolled,
        )
        if states and states[-1].frame == state.frame:
            states[-1] = state  # several events in one frame: the frame shows the last
        else:
            states.append(state)

    push(0.0, None)
    for t, step in zip(retimed.times, retimed.steps, strict=True):
        if step.role == "prompt":
            if show_prompt and parts is not None and typed and not had_output:
                new_dir = cd_target(directory or "", typed)
                if new_dir is not None:
                    directory = new_dir
            screen.feed(prompt_ansi(prompt, directory) if show_prompt else step.data)
            typed, had_output = "", False
        else:
            if step.role == "type":
                if not typed:
                    hl_start, hl_end = screen.y + screen.scrolled, None
                typed += step.data
            elif step.role == "enter":
                hl_end = screen.y + screen.scrolled
            elif step.role == "output":
                had_output = True
            screen.feed(step.data)
        push(t, step)
    # Same-frame overwrites and identical consecutive screens collapse into one state.
    deduped: list[DemoState] = []
    for s in states:
        if deduped and (s.snap, s.cursor, s.highlight, s.typing) == (
            deduped[-1].snap, deduped[-1].cursor, deduped[-1].highlight, deduped[-1].typing
        ):
            continue
        deduped.append(s)
    return deduped


def state_index(states: Sequence[DemoState], frame: int) -> int:
    frames = [s.frame for s in states]
    return max(0, bisect.bisect_right(frames, frame) - 1)


# ================================================================ layout


@dataclass(frozen=True)
class DemoLayout:
    mode: Layout
    window: Box  # terminal window incl. title bar
    title_bar: int  # title bar height
    inner: Box  # text area
    panel: Box | None  # split layout side panel
    font_size: int
    cell_w: float
    line_h: int
    emu_cols: int  # emulator width (re-wrap when the cast is too wide for min_font)
    cols_visible: int
    rows_visible: int


def _boxes(mode: Layout) -> tuple[Box, Box | None]:
    top, bottom = 56, HEIGHT - 56
    if mode == "split":
        split = round(WIDTH * SPLIT_TERMINAL_SHARE)
        return (48, top, split - 12, bottom), (split + 12, top, WIDTH - 48, bottom)
    return (56, top, WIDTH - 56, bottom), None


def demo_layout(
    style: SlideStyle,
    *,
    cols: int,
    content_cols: int,
    min_font: int = DEFAULT_MIN_FONT_PX,
    mode: Layout = "split",
    title_bar: int = 60,
) -> DemoLayout:
    """Largest font (<= MAX_FONT_PX) that shows the widest line; never below ``min_font``."""
    window, panel = _boxes(mode)
    inner = (window[0] + 28, window[1] + title_bar + 18, window[2] - 28, window[3] - 22)
    inner_w, inner_h = inner[2] - inner[0], inner[3] - inner[1]
    min_font = max(1, int(min_font))
    text_w = inner_w - 2 * TEXT_PAD
    width = max(1, min(cols, content_cols))
    chosen: int | None = None
    for size in range(max(MAX_FONT_PX, min_font), min_font - 1, -1):
        if width * _text_width(style.fonts.get("mono", size), "M") <= text_w:
            chosen = size
            break
    size = chosen if chosen is not None else min_font
    font = style.fonts.get("mono", size)
    cell_w = max(1.0, _text_width(font, "M"))
    line_h = max(1, _line_height(font))
    fit_cols = max(10, int(text_w // cell_w))
    if chosen is None:  # too wide even at min_font: re-wrap at the visible width
        emu_cols, visible = min(cols, fit_cols), min(cols, fit_cols)
    else:
        emu_cols, visible = cols, min(cols, fit_cols)
    return DemoLayout(
        mode=mode, window=window, title_bar=title_bar, inner=inner, panel=panel, font_size=size, cell_w=cell_w,
        line_h=line_h, emu_cols=emu_cols, cols_visible=visible, rows_visible=max(1, inner_h // line_h),
    )  # fmt: skip


def view_top(state: DemoState, rows_visible: int) -> int:
    """First emulator row shown: the last rows up to the cursor."""
    bottom = max(state.cursor[1] + 1, 1)
    return max(0, bottom - rows_visible)


# ================================================================ theme / panel


def _mix(a: str, b: str, t: float) -> str:
    ra, rb = _rgb(a), _rgb(b)
    return _hex(tuple(round(x + (y - x) * t) for x, y in zip(ra, rb, strict=True)))


@dataclass(frozen=True)
class DemoTheme:
    """Colours for one course, all from the brand kit / subject theme; text WCAG-AA checked."""

    background: str
    terminal_bg: str
    title_bg: str
    border: str
    band: str  # current command highlight
    accent: str
    title_fg: str
    fg: str
    fg_band: str
    palette: tuple[str, ...]
    palette_band: tuple[str, ...]
    panel_bg: str
    panel_fg: str
    panel_dim: str
    panel_accent: str

    @classmethod
    def from_style(cls, style: SlideStyle) -> DemoTheme:
        panel_colour = style.code_panel or TERMINAL_BG
        terminal_bg = panel_colour if relative_luminance(panel_colour) < 0.2 else TERMINAL_BG
        title_bg = _mix(terminal_bg, "#ffffff", 0.08)
        band = _mix(terminal_bg, style.accent, 0.16)
        fg = ensure_contrast(TERMINAL_FG, terminal_bg)[0]
        fg_band = ensure_contrast(TERMINAL_FG, band)[0]
        panel_bg = _mix(terminal_bg, "#ffffff", 0.04)
        panel_fg = ensure_contrast(TERMINAL_FG, panel_bg)[0]
        return cls(
            background=style.background,
            terminal_bg=terminal_bg,
            title_bg=title_bg,
            border=_mix(terminal_bg, "#ffffff", 0.16),
            band=band,
            accent=style.accent,
            title_fg=ensure_contrast("#cbd5e1", title_bg)[0],
            fg=fg,
            fg_band=fg_band,
            palette=tuple(ensure_contrast(c, terminal_bg)[0] for c in ANSI_COLORS),
            palette_band=tuple(ensure_contrast(c, band)[0] for c in ANSI_COLORS),
            panel_bg=panel_bg,
            panel_fg=panel_fg,
            panel_dim=ensure_contrast(_mix(panel_fg, panel_bg, 0.35), panel_bg)[0],
            panel_accent=ensure_contrast(style.accent, panel_bg)[0],
        )


@dataclass(frozen=True)
class DemoPanel:
    """Side panel content: what the narration is talking about while the demo runs."""

    keyword: str = ""
    bullets: tuple[str, ...] = ()
    weights: tuple[int, ...] = ()  # words per bullet (spoken time share)
    entry_frames: int = 0  # frames of the whole shot (bullet timing)
    offset_frames: int = 0  # frames of the shot before this clip

    def bullet_at(self, clip_frame: int) -> int:
        if not self.bullets:
            return -1
        total = max(1, self.entry_frames)
        weights = list(self.weights) if len(self.weights) == len(self.bullets) else [1] * len(self.bullets)
        whole = max(1, sum(max(1, w) for w in weights))
        frame = self.offset_frames + clip_frame
        acc = 0.0
        for i, w in enumerate(weights):
            acc += max(1, w) / whole * total
            if frame < acc:
                return i
        return len(self.bullets) - 1


@dataclass
class DemoClipOptions:
    """Everything one paced terminal clip needs besides the cast."""

    pacing: DemoPacing = field(default_factory=DemoPacing)
    scale: float = 1.0
    layout: Layout = "split"
    min_font: int = DEFAULT_MIN_FONT_PX
    prompt: str = DEFAULT_PROMPT
    title: str = "bash"
    tool: str | None = None
    panel: DemoPanel = field(default_factory=DemoPanel)


# ================================================================ drawing


@dataclass
class _Painter:
    style: SlideStyle
    theme: DemoTheme
    layout: DemoLayout
    options: DemoClipOptions
    command_count: int
    _base_key: tuple[int, int] | None = None
    _base: Image.Image | None = None

    def _icon(self, size: int) -> ToolIcon | None:
        return tool_icon(self.options.tool, size, fill=self.theme.accent,
                         text_color=ensure_contrast(self.theme.terminal_bg, self.theme.accent)[0])  # fmt: skip

    def base(self, bullet: int, command: int) -> Image.Image:
        """Background, window chrome and side panel (frames come in order: one cached base)."""
        key = (bullet, command) if self.layout.panel is not None else (0, 0)
        if key == self._base_key and self._base is not None:
            return self._base
        t, lay = self.theme, self.layout
        img = Image.new("RGB", (WIDTH, HEIGHT), _rgb(t.background))
        draw = ImageDraw.Draw(img)
        x0, y0, x1, y1 = lay.window
        draw.rounded_rectangle([x0, y0, x1, y1], radius=18, fill=_rgb(t.terminal_bg), outline=_rgb(t.border), width=2)
        draw.rounded_rectangle([x0 + 2, y0 + 2, x1 - 2, y0 + lay.title_bar], radius=16, fill=_rgb(t.title_bg))
        draw.rectangle([x0 + 2, y0 + lay.title_bar - 16, x1 - 2, y0 + lay.title_bar], fill=_rgb(t.title_bg))
        draw.line([x0 + 2, y0 + lay.title_bar, x1 - 2, y0 + lay.title_bar], fill=_rgb(t.border), width=2)
        cy = y0 + lay.title_bar // 2
        for i, dot in enumerate(("#ef4444", "#eab308", "#22c55e")):  # generic window controls (not brand)
            cx = x0 + 32 + i * 28
            draw.ellipse([cx - 9, cy - 9, cx + 9, cy + 9], fill=_rgb(dot))
        font = self.style.fonts.get("body", 26)
        title = self.options.title[:90]
        icon = self._icon(32)
        text_w = _text_width(font, title) + (44 if icon else 0)
        tx = max(x0 + 130, (x0 + x1 - text_w) / 2)
        if icon is not None:
            img.paste(icon.image, (int(tx), cy - 16), icon.image)
            tx += 44
        box = font.getbbox("Ag")
        draw.text((tx, cy - (box[3] + box[1]) / 2), title, font=font, fill=_rgb(t.title_fg))
        if lay.panel is not None:
            self._panel(img, draw, bullet, command)
        self._base_key, self._base = key, img
        return img

    def _panel(self, img: Image.Image, draw: ImageDraw.ImageDraw, bullet: int, command: int) -> None:
        t, (x0, y0, x1, y1) = self.theme, self.layout.panel  # type: ignore[misc]
        panel = self.options.panel
        draw.rounded_rectangle([x0, y0, x1, y1], radius=18, fill=_rgb(t.panel_bg), outline=_rgb(t.border), width=2)
        pad = 32
        x, y, width = x0 + pad, y0 + pad, x1 - x0 - 2 * pad
        icon = self._icon(88)
        if icon is not None:
            img.paste(icon.image, (x, y), icon.image)
            y += 88 + 20
        if self.command_count > 0:
            small = self.style.fonts.get("body", 24)
            step = min(max(command, 0) + 1, self.command_count)
            draw.text((x, y), f"Command {step} of {self.command_count}", font=small, fill=_rgb(t.panel_accent))
            y += _line_height(small) + 8
        if panel.keyword:
            heading = self.style.fonts.get("heading", 40)
            for line in wrap_text(panel.keyword, heading, width, max_lines=3):
                draw.text((x, y), line, font=heading, fill=_rgb(t.panel_fg))
                y += _line_height(heading)
            y += 16
        body = self.style.fonts.get("body", 30)
        lh = _line_height(body)
        first = max(0, bullet - 1) if bullet >= 0 else 0
        for i in range(first, len(panel.bullets)):
            lines = wrap_text(panel.bullets[i], body, width - 24, max_lines=4)
            if y + len(lines) * lh > y1 - pad:
                break
            active = i == bullet
            if active:
                draw.rounded_rectangle([x - 4, y - 4, x + 6, y + len(lines) * lh], radius=3, fill=_rgb(t.panel_accent))
            for line in lines:
                draw.text((x + 24, y), line, font=body, fill=_rgb(t.panel_fg if active else t.panel_dim))
                y += lh
            y += 14

    def text_area(self, state: DemoState, top_px: int, cursor_on: bool) -> Image.Image:
        t, lay = self.theme, self.layout
        iw, ih = lay.inner[2] - lay.inner[0], lay.inner[3] - lay.inner[1]
        area = Image.new("RGB", (iw, ih), _rgb(t.terminal_bg))
        draw = ImageDraw.Draw(area)
        font = self.style.fonts.get("mono", lay.font_size)
        first = max(0, top_px // lay.line_h)
        last = min(len(state.snap) - 1, (top_px + ih) // lay.line_h + 1)
        hl = state.highlight
        if hl is not None:
            a, b = max(hl[0], first), min(hl[1], last)
            if a <= b:
                ya, yb = a * lay.line_h - top_px, (b + 1) * lay.line_h - top_px
                draw.rectangle([0, ya, iw, yb], fill=_rgb(t.band))
                draw.rectangle([0, ya, 5, yb], fill=_rgb(t.accent))
        for r in range(first, last + 1):
            row = state.snap[r]
            in_band = hl is not None and hl[0] <= r <= hl[1]
            fg = t.fg_band if in_band else t.fg
            palette = t.palette_band if in_band else t.palette
            y = r * lay.line_h - top_px
            c = 0
            limit = min(len(row), lay.cols_visible)
            while c < limit:
                color = row[c][1]
                start = c
                while c < limit and row[c][1] == color:
                    c += 1
                text = "".join(ch for ch, _ in row[start:c])
                if text.strip():
                    fill = fg if color < 0 else palette[color % len(palette)]
                    draw.text((TEXT_PAD + start * lay.cell_w, y), text, font=font, fill=_rgb(fill))
        cx, cy = state.cursor
        if cursor_on and first <= cy <= last and cx < lay.cols_visible:
            x, y = TEXT_PAD + cx * lay.cell_w, cy * lay.line_h - top_px
            draw.rectangle([x, y + 2, x + lay.cell_w - 1, y + lay.line_h - 2], fill=_rgb(t.fg))
            under = state.snap[cy][cx][0] if cy < len(state.snap) and cx < len(state.snap[cy]) else " "
            if under.strip():
                draw.text((x, y), under, font=font, fill=_rgb(t.terminal_bg))
        return area

    def frame(self, state: DemoState, top_px: int, cursor_on: bool, bullet: int) -> Image.Image:
        img = self.base(bullet, state.command).copy()
        img.paste(self.text_area(state, top_px, cursor_on), (self.layout.inner[0], self.layout.inner[1]))
        return img


def _ease(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


@dataclass(frozen=True)
class FrameKey:
    state: int
    top_px: int
    cursor_on: bool
    bullet: int


def frame_plan(
    states: Sequence[DemoState],
    layout: DemoLayout,
    *,
    start_frame: int,
    frames: int,
    freeze_frames: int,
    panel: DemoPanel | None = None,
) -> list[tuple[FrameKey, int]]:
    """Run-length list of ``(frame key, frame count)`` covering ``frames + freeze_frames`` frames.

    Frames past ``frames`` hold the last state of the window (the cursor keeps blinking).
    """
    total = max(1, frames + freeze_frames)
    last_media = start_frame + max(0, frames - 1)
    rows = layout.rows_visible
    lh = layout.line_h
    starts = [s.frame for s in states]

    def index_at(frame: int) -> int:
        return max(0, bisect.bisect_right(starts, frame) - 1)

    first_i = index_at(start_frame)
    # Pan schedule per state: (from px, to px, pan frames).
    pans: dict[int, tuple[int, int, int]] = {}
    prev_top: int | None = None
    prev_scrolled = 0
    for i in range(first_i, len(states)):
        s = states[i]
        top = view_top(s, rows)
        if prev_top is None or s.scrolled != prev_scrolled or top == prev_top:
            pans[i] = (top * lh, top * lh, 0)
        else:
            start_row = prev_top
            if s.highlight is not None and top - prev_top > rows and s.highlight[0] > prev_top:
                start_row = min(top, s.highlight[0])  # long output: start at its command
            nxt = states[i + 1].frame if i + 1 < len(states) else s.frame + total
            dur = max(1, nxt - max(s.frame, start_frame))
            n = int(min(max(PAN_MIN_FRAMES, abs(top - start_row) * 2 + 6), max(PAN_MIN_FRAMES, dur * 0.7)))
            pans[i] = (start_row * lh, top * lh, n)
        prev_top, prev_scrolled = top, s.scrolled
    plan: list[tuple[FrameKey, int]] = []
    for k in range(total):
        f = min(start_frame + k, last_media) if k < frames else last_media
        i = max(first_i, index_at(f))
        s = states[i]
        since = (start_frame + k) - max(s.frame, start_frame)
        a, b, n = pans.get(i, (0, 0, 0))
        top_px = b if n <= 0 or since >= n else round(a + (b - a) * _ease(since / n))
        cursor_on = s.typing or since < IDLE_BEFORE_BLINK or (since // BLINK_FRAMES) % 2 == 0
        bullet = panel.bullet_at(k) if panel is not None and layout.panel is not None else -1
        key = FrameKey(i, int(top_px), bool(cursor_on), bullet)
        if plan and plan[-1][0] == key:
            plan[-1] = (key, plan[-1][1] + 1)
        else:
            plan.append((key, 1))
    return plan


@dataclass
class PacedClip:
    """A paced, framed terminal clip ready to be written as PNG frames."""

    retimed: RetimedCast
    layout: DemoLayout
    states: list[DemoState]
    painter: _Painter

    def render(self, key: FrameKey) -> Image.Image:
        return self.painter.frame(self.states[key.state], key.top_px, key.cursor_on, key.bullet)


def prepare_clip(
    cast_text: str, style: SlideStyle, options: DemoClipOptions, *, fps: int = 30, pace: Any | None = None
) -> PacedClip:
    """Retime, lay out and emulate one recorded cast for rendering.

    ``pace`` (a ``ResolvedPace`` or its snapshot) replaces ``options.pacing`` with
    the active Pace_Profile's demo values (``ResolvedPace.demo``, Req 2.5).
    """
    if pace is not None:
        options = replace(options, pacing=DemoPacing.from_pace(pace))
    retimed = retime_cast(cast_text, options.pacing)
    scale = options.scale if retimed.paced else 1.0
    cols = int(retimed.header.get("width") or 100)
    prompt = options.prompt if retimed.paced else CAST_PROMPT
    widest = content_columns(retimed.steps, prompt, cols)
    layout = demo_layout(style, cols=cols, content_cols=widest, min_font=options.min_font, mode=options.layout)
    states = demo_states(retimed, scale=scale, fps=fps, cols=layout.emu_cols, prompt=prompt)
    painter = _Painter(style, DemoTheme.from_style(style), layout, options, retimed.command_count)
    return PacedClip(retimed, layout, states, painter)


def write_clip_frames(
    clip: PacedClip,
    out_dir: Path,
    stem: str,
    *,
    media_start: float,
    frames: int,
    freeze_frames: int,
    fps: int = 30,
    panel: DemoPanel | None = None,
) -> list[tuple[Path, float]]:
    """PNG frames + durations (seconds) for the concat demuxer; identical frames are written once."""
    plan = frame_plan(
        clip.states, clip.layout, start_frame=int(round(media_start * fps)), frames=frames,
        freeze_frames=freeze_frames, panel=panel,
    )  # fmt: skip
    written: dict[FrameKey, Path] = {}
    entries: list[tuple[Path, float]] = []
    for key, count in plan:
        if key not in written:
            path = out_dir / f"{stem}_f{len(written):05d}.png"
            clip.render(key).save(path, format="PNG", compress_level=1)
            written[key] = path
        entries.append((written[key], count / fps))
    return entries


def panel_for(keyword: str, bullets: Sequence[str], *, entry_frames: int, offset_frames: int) -> DemoPanel:
    return DemoPanel(
        keyword=keyword,
        bullets=tuple(bullets),
        weights=tuple(len(b.split()) for b in bullets),
        entry_frames=entry_frames,
        offset_frames=offset_frames,
    )


def recorded_text(cast_text: str) -> str:
    """Concatenated data of the recording's output events (what a paced render may show)."""
    _, events = parse_cast_text(cast_text)
    return "".join(data for _, kind, data in sorted(events, key=lambda e: e[0]) if kind == "o")


# ================================================================ real output only (Req 30.5)
#
# Zoom (font size / re-wrap at the visible width), crop (rows and columns outside the
# window), pan (scroll position) and the command highlight / callout band are drawn
# from the emulator state of the recorded cast; none of them writes text. The only
# text inside the terminal window that is not recorded byte for byte is the
# configured prompt (``video.demo.prompt``), which stands for the recorded ``"$ "``.
# The checks below make that guarantee testable: every text line in the terminal
# window is a line, or a contiguous slice of a line, of the recorded cast.


def _norm_line(text: str) -> str:
    return " ".join(text.split())


def recorded_lines(cast_text: str) -> list[str]:
    """Non-empty text lines of the recording's output: ANSI removed, whitespace collapsed,
    split at line feeds and carriage returns (each overwrite is its own line)."""
    text = _ANSI.sub("", recorded_text(cast_text))
    return [n for n in (_norm_line(part) for part in re.split(r"\r\n|\n|\r", text)) if n]


def _prompt_pattern(prompt: str) -> re.Pattern[str] | None:
    """The configured prompt as drawn (any directory shown after ``cd``), or None when the
    recorded ``"$ "`` is drawn as is."""
    if not prompt or prompt == CAST_PROMPT:
        return None
    parts = prompt_parts(prompt)
    if parts is None:
        return re.compile(r"^" + re.escape(_norm_line(prompt)) + r" ?")
    who, colon, _, end = parts
    return re.compile(r"^" + re.escape(who) + re.escape(colon) + r"[^$#]*?" + re.escape(end.strip()) + r" ?")


def terminal_lines(clip: PacedClip, key: FrameKey | None = None) -> list[str]:
    """Text lines drawn in the terminal window: the rows in view for frame ``key`` (cut at the
    visible columns), or with no ``key`` every row of every state (a superset of all frames)."""
    lay = clip.layout
    if key is None:
        snaps = [(s.snap, range(len(s.snap))) for s in clip.states]
    else:
        state = clip.states[key.state]
        ih = lay.inner[3] - lay.inner[1]
        first = max(0, key.top_px // lay.line_h)
        last = min(len(state.snap) - 1, (key.top_px + ih) // lay.line_h + 1)
        snaps = [(state.snap, range(first, last + 1))]
    out: list[str] = []
    for snap, rows in snaps:
        for r in rows:
            out.append("".join(ch for ch, _ in snap[r][: lay.cols_visible]).rstrip())
    return out


def unrecorded_lines(clip: PacedClip, cast_text: str, keys: Sequence[FrameKey] | None = None) -> list[str]:
    """Terminal-window lines that are neither a line nor a contiguous slice of a line of the
    recorded cast (empty: only real recorded output is shown, Req 30.5).

    ``keys``: the frames to check; None checks every row of every state. A leading
    configured prompt counts as the recorded ``"$ "`` it replaces.
    """
    recorded = recorded_lines(cast_text)
    prompt = _prompt_pattern(clip.painter.options.prompt if clip.retimed.paced else CAST_PROMPT)
    lines = (
        terminal_lines(clip)
        if keys is None
        else [line for k in dict.fromkeys(keys) for line in terminal_lines(clip, k)]
    )
    bad: list[str] = []
    for raw in lines:
        line = _norm_line(raw)
        if not line:
            continue
        candidates = [line]
        if prompt is not None and prompt.match(line):
            candidates.append(_norm_line(CAST_PROMPT + prompt.sub("", line, count=1)))
        if not any(c in rec for c in candidates for rec in recorded):
            bad.append(raw)
    return list(dict.fromkeys(bad))


__all__ = [
    "CAST_PROMPT",
    "CastError",
    "CastStep",
    "DemoClipOptions",
    "DemoLayout",
    "DemoPacing",
    "DemoPanel",
    "DemoState",
    "DemoTheme",
    "FrameKey",
    "PacedClip",
    "RetimedCast",
    "cd_target",
    "classify_cast",
    "content_columns",
    "demo_layout",
    "demo_states",
    "frame_plan",
    "panel_for",
    "prepare_clip",
    "prompt_ansi",
    "recorded_lines",
    "recorded_text",
    "retime_cast",
    "terminal_lines",
    "unrecorded_lines",
    "view_top",
    "write_clip_frames",
]
