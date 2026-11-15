"""Children animation for the lesson slides (run param ``children_animation``; ``video.animation``).

The video producer passes :data:`CHILDREN_STYLE` to the slide renderer when the run asks for it.
Three things move on every slide, all on one frame clock (``video.animation.fps``, never above
``video.fps``):

* **Animated logo.** When the Default_Branding logo is an animated GIF, the title cards and the
  outro play its own frames and timing (:class:`LogoAnimation`). The still image of that logo is
  its first frame (:func:`ddi_ai.branding.assets.first_frame`). The plate decision comes from that
  first frame as well (:func:`logo_needs_plate`), so it does not change during the animation.
* **Background motion.** A slow zoom and drift over each slide, drawn from the theme background
  pixels only (``slides._drift_frame``), so no colour leaves the brand palette.
* **Text fade-in.** Text blends in over :data:`TEXT_FADE_S` seconds. Words, colours and placement
  do not change. The contrast checks run on the first and the last frame of each text block.

Frame budget (config ``video.animation``; the numbers live in ``config/base.yaml``):

* ``max_frames_per_slide``: PNG frames one slide renders. A slide that would need more at the
  frame clock is rendered at a lower rate, each frame held longer.
* ``max_total_frames``: PNG frames one lesson renders. Animated slides share it evenly, and
  every slide gets at most ``max_total_frames // slides`` frames.
* A GIF logo with more frames than ``max_frames_per_slide`` is sampled evenly down to that
  count. Each kept frame keeps the total time of the frames it stands for.

The static path does not use this module. Without a style, slides render exactly as before.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from ddi_ai.brand.kit import AA_GRAPHICS, REPO_ROOT, contrast_ratio
from ddi_ai.branding.assets import logo_facts, sniff_logo_format

CHILDREN_STYLE = "children"
ANIMATION_STYLES: tuple[str, ...] = (CHILDREN_STYLE,)
TEXT_FADE_S = 0.6  # text fade-in at the start of each slide
DEFAULT_FRAME_MS = 100  # GIF frames without a delay play at 100 ms (the browser convention)
MIN_FRAME_MS = 10
# Bump when the animated rendering changes; part of the video fingerprint of animated runs only.
ANIMATION_VERSION = 1

FrameSink = Callable[[int, Image.Image], Path]


def _frame_ms(delay: object) -> int:
    ms = int(delay) if isinstance(delay, (int, float)) and delay else DEFAULT_FRAME_MS
    return max(MIN_FRAME_MS, ms)


@dataclass
class LogoAnimation:
    """The frames of an animated GIF logo (RGBA, the GIF canvas) and their display times.

    ``frames`` / ``durations_ms`` are already sampled to the frame budget; the durations of
    the sampled frames add up to the GIF's loop length, so the logo keeps its timing.
    """

    frames: list[Image.Image]
    durations_ms: list[int]
    source_frames: int
    warnings: list[str] = field(default_factory=list)
    _fitted: dict[tuple[int, int], list[Image.Image]] = field(default_factory=dict, repr=False)

    @property
    def loop_ms(self) -> int:
        return sum(self.durations_ms)

    @property
    def still(self) -> Image.Image:
        """The still image: the first frame of the GIF."""
        return self.frames[0]

    def frame_at(self, t_s: float) -> int:
        """Index of the frame shown ``t_s`` seconds after the logo starts (the loop repeats)."""
        t = round(float(t_s) * 1000) % self.loop_ms
        elapsed = 0
        for index, duration in enumerate(self.durations_ms):
            elapsed += duration
            if t < elapsed:
                return index
        return len(self.frames) - 1  # unreachable: t < loop_ms

    def fitted(self, size: tuple[int, int]) -> list[Image.Image]:
        """Every frame thumbnailed into ``size`` the way the static logo is (cached per size)."""
        key = (int(size[0]), int(size[1]))
        if key not in self._fitted:
            out = []
            for frame in self.frames:
                scaled = frame.copy()
                scaled.thumbnail(key, Image.Resampling.LANCZOS)
                out.append(scaled)
            self._fitted[key] = out
        return self._fitted[key]


def load_logo_gif(data: bytes, *, max_frames: int) -> LogoAnimation:
    """Frames and timing of an animated GIF, sampled evenly to ``max_frames``.

    Only the kept frames are converted to RGBA; the others are decoded and skipped. Raises
    ``ValueError`` for data that is not an animated GIF.
    """
    if max_frames < 2:
        raise ValueError("the frame budget must allow at least two frames")
    try:
        im = Image.open(io.BytesIO(data))
    except Exception as exc:  # Pillow raises several types for malformed input
        raise ValueError(f"not a readable image ({type(exc).__name__})") from exc
    with im:
        if im.format != "GIF":
            raise ValueError("not a GIF")
        count = int(getattr(im, "n_frames", 1))
        if count < 2:
            raise ValueError("the GIF has one frame; it is not animated")
        budget = min(count, max_frames)
        # Group j covers source frames [j*count//budget, (j+1)*count//budget); its first frame is kept.
        starts = {j * count // budget for j in range(budget)}
        frames: list[Image.Image] = []
        durations: list[int] = []
        for index in range(count):
            im.seek(index)
            ms = _frame_ms(im.info.get("duration"))
            if index in starts:
                frames.append(im.convert("RGBA"))
                durations.append(0)
            durations[-1] += ms
    warnings: list[str] = []
    if count > max_frames:
        warnings.append(
            f"animated logo has {count} frames; sampled {max_frames} evenly to the frame budget "
            "(video.animation.max_frames_per_slide)"
        )
    return LogoAnimation(frames=frames, durations_ms=durations, source_frames=count, warnings=warnings)


def logo_needs_plate(still: Image.Image, background_hex: str) -> bool:
    """The plate rule of :func:`ddi_ai.brand.kit.pick_full_logo` (AA_GRAPHICS), judged on the first frame.

    The logo colour is sampled from the still (:func:`ddi_ai.branding.assets.logo_facts`), not from
    the kit file, so the decision follows the GIF that is drawn.
    """
    colour, _opaque = logo_facts(still)
    return contrast_ratio(colour, background_hex) < AA_GRAPHICS


@dataclass(frozen=True)
class SlideAnimation:
    """Timing of one animated slide: ``ticks`` frames over ``frames`` video frames.

    ``sink(index, image)`` writes a frame to disk and returns its path. Without a sink the
    renderer keeps the frames in memory (tests only: 1080p frames are about 6 MB each).
    """

    style: str
    video_fps: int
    frames: int
    ticks: int
    logo: LogoAnimation | None = None
    fade_s: float = TEXT_FADE_S
    sink: FrameSink | None = None

    def __post_init__(self) -> None:
        if self.style not in ANIMATION_STYLES:
            raise ValueError(f"unknown animation style {self.style!r}")
        if self.video_fps <= 0 or self.frames < 1 or not 1 <= self.ticks <= self.frames:
            raise ValueError(f"need 1 <= ticks ({self.ticks}) <= frames ({self.frames}) and a positive fps")

    @property
    def duration_s(self) -> float:
        return self.frames / self.video_fps

    def _bounds(self) -> list[int]:
        """Video-frame index where each frame starts, plus the end. Integer maths keeps every frame >= 1 frame."""
        return [k * self.frames // self.ticks for k in range(self.ticks + 1)]

    def tick_frames(self) -> list[int]:
        """Video frames each rendered frame is shown for (sums to :attr:`frames`)."""
        bounds = self._bounds()
        return [bounds[k + 1] - bounds[k] for k in range(self.ticks)]

    def tick_times(self) -> list[float]:
        """Start time in seconds of each rendered frame."""
        return [b / self.video_fps for b in self._bounds()[:-1]]

    def progress(self, t_s: float) -> float:
        """Share of the slide elapsed at ``t_s`` (0..1)."""
        return min(1.0, max(0.0, t_s / self.duration_s))

    def fade_alpha(self, t_s: float) -> float:
        """Opacity of the text at ``t_s``: a linear fade-in over :attr:`fade_s`."""
        if self.fade_s <= 0:
            return 1.0
        return min(1.0, max(0.0, t_s / self.fade_s))


@dataclass(frozen=True)
class AnimationPlan:
    """The frame budget of one lesson, applied to each of its slides by :meth:`slide`."""

    style: str
    video_fps: int
    anim_fps: int
    allowance: int  # most frames one slide renders
    logo: LogoAnimation | None
    warnings: tuple[str, ...] = ()

    def slide(self, frames: int, sink: FrameSink | None = None) -> SlideAnimation:
        """Timing of a slide that lasts ``frames`` video frames."""
        desired = max(1, (frames * self.anim_fps + self.video_fps // 2) // self.video_fps)
        ticks = max(1, min(desired, self.allowance, frames))
        return SlideAnimation(self.style, self.video_fps, frames, ticks, logo=self.logo, sink=sink)


def build_plan(
    slide_frames: Sequence[int],
    *,
    style: str,
    video_fps: int,
    settings: Any,
    logo_gif: bytes | None = None,
    logo_warning: str | None = None,
) -> AnimationPlan:
    """Plan the animation of a lesson whose slides last ``slide_frames`` video frames each.

    ``settings`` is ``video.animation`` (``fps``, ``max_frames_per_slide``, ``max_total_frames``).
    ``logo_gif`` is the Default_Branding logo file when it is an animated GIF; ``logo_warning``
    explains why there is none. Every budget decision is returned in :attr:`AnimationPlan.warnings`.
    """
    if style not in ANIMATION_STYLES:
        raise ValueError(f"unknown animation style {style!r}")
    anim_fps = min(int(video_fps), int(settings.fps))
    budget = int(settings.max_frames_per_slide)
    warnings: list[str] = []
    allowance = budget
    n = len(slide_frames)
    if n:
        share = int(settings.max_total_frames) // n
        if share < budget:
            allowance = max(1, share)
            warnings.append(
                f"animation frame budget: {n} slides share max_total_frames ({settings.max_total_frames}); "
                f"each slide renders at most {allowance} frames"
            )
    desired = [max(1, (f * anim_fps + video_fps // 2) // video_fps) for f in slide_frames]
    capped = sum(1 for d in desired if d > allowance)
    if capped:
        warnings.append(
            f"{capped} of {n} slides render below the {anim_fps} fps frame clock to stay in the frame budget"
        )
    logo: LogoAnimation | None = None
    if logo_gif is not None:
        try:
            logo = load_logo_gif(logo_gif, max_frames=budget)
        except ValueError as exc:
            warnings.append(f"animated logo not used ({exc}); the still logo is drawn")
        else:
            warnings += logo.warnings
    elif logo_warning:
        warnings.append(logo_warning)
    return AnimationPlan(style, int(video_fps), anim_fps, allowance, logo, tuple(warnings))


def default_logo_gif(branding: Any | None = None) -> tuple[bytes | None, str | None]:
    """``(bytes, None)`` when the Default_Branding logo is an animated GIF, else ``(None, reason)``.

    ``branding`` is the ``branding`` config section or the app config (None: the repository's
    ``config/branding/default.json``). The file is read here; the startup check already validated it.
    """
    from ddi_ai.branding.defaults import DEFAULT_FILE, configured_paths, document_fields, read_document

    try:
        if branding is None:
            default_file, asset_root = DEFAULT_FILE, REPO_ROOT
        else:
            default_file, asset_root = configured_paths(branding)
        doc, _raw = read_document(default_file)
        entry: Any = document_fields(doc, default_file).get("logo")
        name = entry.get("file") if isinstance(entry, Mapping) else None
        if not isinstance(name, str):
            return None, "the Default_Branding logo has no file; the still logo is drawn"
        data = (asset_root / name).read_bytes()
    except Exception as exc:  # the loader checked these files; a failure here is reported, not fatal
        return None, f"the Default_Branding logo cannot be read ({type(exc).__name__}); the still logo is drawn"
    if sniff_logo_format(data) != "gif":
        return None, "the Default_Branding logo is not an animated GIF; the still logo is drawn"
    return data, None


__all__ = [
    "ANIMATION_STYLES",
    "ANIMATION_VERSION",
    "CHILDREN_STYLE",
    "TEXT_FADE_S",
    "AnimationPlan",
    "LogoAnimation",
    "SlideAnimation",
    "build_plan",
    "default_logo_gif",
    "load_logo_gif",
    "logo_needs_plate",
]
