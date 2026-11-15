"""Branded slide frames for the video pipeline (task 19.1; Req 13.4, 22).

Design decision (deviation from the task text): slides are rendered in Python
with Pillow as 1920x1080 PNG frames, not with Remotion. Pillow is already a
pinned dependency, needs no Node toolchain or headless browser, and gives
deterministic, byte-stable frames that FFmpeg turns into video segments
(:mod:`ddi_ai.video_pipeline.ffmpeg`). A Remotion renderer can be plugged in
later behind the same "PNG frame per slide" contract; see
``ddi_ai/video_pipeline/remotion/README.md``.

Templates: :func:`render_title_card`, :func:`render_concept` (bullets, with a
``reveal`` count used for progressive "animation" shots),
:func:`render_code` (monospace with simple token coloring) and
:func:`render_outro`.

Branding comes only from the brand kit (``discovery/brand_kit.json``): the
subject theme's background and accents, the kit's text colors, the
logo (:func:`ddi_ai.brand.kit.pick_logo` on lesson slides; the full-colour
:func:`ddi_ai.brand.kit.pick_full_logo` on title cards and the outro), and the
outro's name / tagline / website. Nothing about the brand is invented here.

Backgrounds (``video.backgrounds``, :class:`BackgroundSettings`):

* ``image`` - a photo from ``assets/backgrounds/<theme>/`` (else ``any/``),
  picked deterministically per lesson and slide (:func:`pick_background_image`),
  cover-cropped to 1920x1080, blurred and washed with the theme background
  color (stronger on the left, where the text sits);
* ``gradient`` - a diagonal gradient from the theme background toward the
  theme ``accent`` / ``accent_2`` with soft radial glows (brand kit colors only);
* ``solid`` - the flat theme background (the previous look);
* ``auto`` (default) - ``image`` when photos exist, else ``gradient``.

Code and terminal panels stay solid.

Lesson progress indicator (``progress=(step, total)`` on every template,
bugfix 2.10): a thin bar along the top of the slide, filled to
``(step + 1) / total`` (:func:`progress_fraction`). It is a graphic only (no
words, so on-screen word counts and slide dwell are unchanged). Its colour is
the first brand colour (theme ``accent``, ``accent_2``, theme text colour) that
reaches 4.5:1 against every sample behind the bar; when none does, a scrim
panel is added as for text. It is recorded as a ``progress`` contrast check.

Fonts: Fraunces (headings) and Inter (body) when their font files are present
under ``assets/fonts/``; otherwise the kit's fallbacks found on the system
(Georgia / Segoe UI / Arial / DejaVu), else Pillow's bundled default font.
Each fallback is reported once as a warning.

Children animation (``animation=SlideAnimation(...)`` on every template): the same
slide drawn as a frame sequence (:class:`SlideAnimation`, :mod:`ddi_ai.video_pipeline.animation`).
The background drifts slowly, the text fades in, and on title cards and the outro the
Default_Branding GIF logo plays its own frames. Text words and colours are fixed for all frames;
each text colour is chosen against the first and last background, and the checks sample those
two frames. Without ``animation`` the output is the static slide, byte for byte.

Accessibility: every text color is checked with the WCAG 2.1 formula
(:func:`ddi_ai.brand.kit.contrast_ratio`) against the *effective* background:
the pixels actually behind the text (sampled in 8x8 blocks), using the sample
with the lowest contrast. A color below 4.5:1 is moved toward black or white
(:func:`ensure_contrast`); when no color works over a busy region, a rounded
translucent panel in the theme background color is added behind the text
block and made more opaque until the text passes. Text is drawn last, after
every panel, and re-verified against the final background. Every check is
returned in :attr:`SlideRender.checks` so tests and QA can verify it.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

from ddi_ai.brand.kit import (
    AA_TEXT,
    REPO_ROOT,
    BrandKit,
    SubjectTheme,
    contrast_ratio,
    load_brand_kit,
    pick_full_logo,
    pick_logo,
    relative_luminance,
    text_color_for,
    theme_for,
)
from ddi_ai.branding.fonts import FontManifestError, load_font_manifest
from ddi_ai.pacing import formulas as _pacing
from ddi_ai.video_pipeline.animation import LogoAnimation, SlideAnimation, logo_needs_plate

logger = logging.getLogger(__name__)

WIDTH = 1920
HEIGHT = 1080
MARGIN = 120
ACCENT_BAR = 18
FONTS_DIR = REPO_ROOT / "assets" / "fonts"
BACKGROUNDS_DIR = REPO_ROOT / "assets" / "backgrounds"
ANY_THEME_DIR = "any"  # images usable with every subject theme
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
CODE_PANEL = "#0f172a"  # kit.colors.text (dark navy) is used when a kit is present
MAX_BULLETS = 6
MAX_CODE_LINES = 20

# Text-backing panels (only drawn when the background behind text is too busy).
PANEL_PAD = 28
PANEL_RADIUS = 24
PANEL_ALPHAS = (0.45, 0.6, 0.75, 0.9, 1.0)
# Extra headroom over 4.5:1 on non-uniform backgrounds: samples are 8x8 block
# averages, so single pixels may differ slightly.
CONTRAST_MARGIN = 0.1
SAMPLE_BLOCK = 8

# Lesson progress indicator (bugfix 2.10): a thin bar above the heading / logo area.
PROGRESS_BOX = (MARGIN, 36, WIDTH - MARGIN, 46)
PROGRESS_OUTLINE = 2
# Children animation (SlideAnimation): background zoom up to MOTION_ZOOM (x1.04) over a slide,
# panned across the spare width by MOTION_PAN (0..1 of the spare width).
MOTION_ZOOM = 0.04
MOTION_PAN = 1.0
# Bump when slide drawing changes so stored lesson videos re-render (part of the video fingerprint).
# 1: lesson progress indicator. Children animation adds no bump: static slides are byte-identical.
SLIDE_RENDER_VERSION = 1

FontKind = Literal["heading", "body", "mono"]
Font = ImageFont.FreeTypeFont | ImageFont.ImageFont
BackgroundMode = Literal["auto", "image", "gradient", "solid"]
Box = tuple[int, int, int, int]
_RGB = tuple[int, int, int]
_Sample = tuple[float, _RGB]  # (relative luminance, color)
_Op = Callable[[Image.Image, ImageDraw.ImageDraw], None]

# Syntax colors are design choices (not brand facts); all are contrast-checked.
_CODE_COLORS = {
    "plain": "#e5e7eb",
    "comment": "#94a3b8",
    "number": "#fca5a5",
    "prompt": "#86efac",
}
_TOKEN = re.compile(
    r"(?P<comment>(?:#|//).*$|^\s*--\s.*$)"
    r"|(?P<string>\"(?:[^\"\\]|\\.)*\"?|'(?:[^'\\]|\\.)*'?)"
    r"|(?P<number>\b\d+(?:\.\d+)?\b)"
    r"|(?P<keyword>\b(?:def|class|return|if|else|elif|for|while|import|from|as|in|not|and|or|with|try|except|"
    r"function|const|let|var|async|await|true|false|null|None|True|False|"
    r"SELECT|FROM|WHERE|INSERT|INTO|UPDATE|DELETE|CREATE|TABLE|JOIN|"
    r"RUN|COPY|CMD|ENTRYPOINT|WORKDIR|ENV|EXPOSE)\b)"
)
_PROMPT = re.compile(r"^(\s*\$\s)")


# ================================================================ contrast


def _hex(rgb: Sequence[int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb[:3])


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def ensure_contrast(fg: str, bg: str, minimum: float = AA_TEXT) -> tuple[str, float]:
    """``fg`` (or ``fg`` moved toward black / white) with >= ``minimum`` contrast on ``bg``."""
    ratio = contrast_ratio(fg, bg)
    if ratio >= minimum:
        return fg.lower(), ratio
    target = (255, 255, 255) if relative_luminance(bg) < 0.18 else (0, 0, 0)
    r, g, b = _rgb(fg)
    for step in range(1, 21):
        t = step / 20
        candidate = _hex(
            (round(r + (target[0] - r) * t), round(g + (target[1] - g) * t), round(b + (target[2] - b) * t))
        )
        ratio = contrast_ratio(candidate, bg)
        if ratio >= minimum:
            return candidate, ratio
    other = "#000000" if target == (255, 255, 255) else "#ffffff"
    best = max((_hex(target), other), key=lambda c: contrast_ratio(c, bg))
    return best, contrast_ratio(best, bg)


@dataclass(frozen=True)
class ContrastCheck:
    element: str
    foreground: str
    background: str  # effective background: the sample behind the text with the lowest contrast
    ratio: float
    box: Box | None = None  # canvas region the check covers (None: solid panel color)

    @property
    def passes(self) -> bool:
        return self.ratio >= AA_TEXT


def _channel(c: int) -> float:
    s = c / 255
    return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4


_LINEAR = tuple(_channel(c) for c in range(256))


def _lum(rgb: Sequence[int]) -> float:
    """WCAG relative luminance (same formula as :func:`ddi_ai.brand.kit.relative_luminance`)."""
    return 0.2126 * _LINEAR[rgb[0]] + 0.7152 * _LINEAR[rgb[1]] + 0.0722 * _LINEAR[rgb[2]]


def _ratio(l1: float, l2: float) -> float:
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return round((hi + 0.05) / (lo + 0.05), 2)


def _worst(lum: float, samples: Sequence[_Sample]) -> _Sample:
    """The sample with the lowest contrast against a color of luminance ``lum``."""
    return min(samples, key=lambda s: _ratio(lum, s[0]))


def _clamp_box(box: Sequence[float]) -> Box:
    x0 = max(0, min(WIDTH - 1, math.floor(box[0])))
    y0 = max(0, min(HEIGHT - 1, math.floor(box[1])))
    x1 = max(x0 + 1, min(WIDTH, math.ceil(box[2])))
    y1 = max(y0 + 1, min(HEIGHT, math.ceil(box[3])))
    return x0, y0, x1, y1


def _samples(image: Image.Image, box: Box) -> list[_Sample]:
    """Distinct block-average colors of ``image`` inside ``box`` (8x8 blocks, coarser for huge boxes)."""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    step = SAMPLE_BLOCK
    while (w // step) * (h // step) > 6000:
        step *= 2
    region = image.crop(box)
    small = region.resize((max(1, w // step), max(1, h // step)), Image.Resampling.BOX)
    colors = small.getcolors(small.width * small.height) or []
    return [(_lum(rgb), tuple(rgb[:3])) for _, rgb in colors]  # type: ignore[misc]


def _mean_hex(image: Image.Image, box: Box) -> str:
    pixel = image.crop(box).resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
    return _hex(pixel)  # type: ignore[arg-type]


# ================================================================ backgrounds


@dataclass(frozen=True)
class BackgroundSettings:
    """``video.backgrounds`` (:class:`ddi_ai.config.schema.VideoBackgrounds`) with ``dir`` resolved."""

    mode: BackgroundMode = "auto"
    dir: Path = BACKGROUNDS_DIR
    overlay_opacity: float = 0.55
    blur_radius: float = 6.0
    vary_per_slide: bool = True

    @classmethod
    def from_config(cls, config: Any = None) -> BackgroundSettings:
        """From a ``VideoBackgrounds`` model, a mapping, or None (defaults). Relative dirs resolve against the repo root."""
        if config is None:
            return cls()
        if isinstance(config, BackgroundSettings):
            return config

        def get(key: str, default: Any) -> Any:
            value = config.get(key) if isinstance(config, Mapping) else getattr(config, key, None)
            return default if value is None else value

        directory = Path(str(get("dir", BACKGROUNDS_DIR)))
        if not directory.is_absolute():
            directory = REPO_ROOT / directory
        mode = str(get("mode", "auto"))
        if mode not in ("auto", "image", "gradient", "solid"):
            raise ValueError(f"unknown video.backgrounds.mode {mode!r}")
        return cls(
            mode=mode,  # type: ignore[arg-type]
            dir=directory,
            overlay_opacity=min(1.0, max(0.0, float(get("overlay_opacity", 0.55)))),
            blur_radius=max(0.0, float(get("blur_radius", 6.0))),
            vary_per_slide=bool(get("vary_per_slide", True)),
        )

    def fingerprint(self) -> dict[str, Any]:
        """JSON-able form for reuse fingerprints (repo-relative dir when possible)."""
        try:
            directory = self.dir.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
        except ValueError:
            directory = self.dir.as_posix()
        return {
            "mode": self.mode,
            "dir": directory,
            "overlay_opacity": self.overlay_opacity,
            "blur_radius": self.blur_radius,
            "vary_per_slide": self.vary_per_slide,
        }


def _image_files(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    files = [
        p for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS and not p.name.startswith(".")
    ]  # fmt: skip
    return sorted(files, key=lambda p: (p.name.lower(), p.name))


def find_background_images(directory: str | Path, theme: str | None) -> list[Path]:
    """Images in ``directory/<theme>/``; when there are none, images in ``directory/any/``."""
    root = Path(directory)
    for folder in ([theme] if theme else []) + [ANY_THEME_DIR]:
        files = _image_files(root / folder)
        if files:
            return files
    return []


def background_inventory(directory: str | Path) -> list[list[str | int]]:
    """``[["<folder>/<file>", size_bytes], ...]`` for every background image (for fingerprints)."""
    root = Path(directory)
    if not root.is_dir():
        return []
    out: list[list[str | int]] = []
    for folder in sorted((d for d in root.iterdir() if d.is_dir()), key=lambda d: (d.name.lower(), d.name)):
        for f in _image_files(folder):
            try:
                out.append([f"{folder.name}/{f.name}", f.stat().st_size])
            except OSError:
                continue
    return out


def _seed(text: str) -> int:
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:12], 16)


def pick_background_image(
    images: Sequence[Path], lesson: str, slide_index: int, *, vary: bool = True
) -> Path | None:
    """Deterministic pick: a lesson-hash offset plus the slide index (consecutive slides differ).

    ``vary=False`` gives every slide of the lesson the same image.
    """
    if not images:
        return None
    return images[(_seed(lesson) + (slide_index if vary else 0)) % len(images)]


def cover_crop(image: Image.Image, size: tuple[int, int] = (WIDTH, HEIGHT)) -> Image.Image:
    """Scale ``image`` to cover ``size`` and center-crop the overflow (CSS ``object-fit: cover``)."""
    return ImageOps.fit(image.convert("RGB"), size, method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))


@lru_cache(maxsize=8)
def _overlay_mask(opacity: float) -> Image.Image:
    """Alpha of the theme-color wash: ~1.3x ``opacity`` top-left (text side) to ~0.7x bottom-right."""
    gw, gh = 64, 36
    small = Image.new("L", (gw, gh))
    small.putdata(
        [
            max(0, min(255, round(255 * opacity * (1.3 - 0.45 * (i + 0.5) / gw - 0.15 * (j + 0.5) / gh))))
            for j in range(gh)
            for i in range(gw)
        ]
    )
    return small.resize((WIDTH, HEIGHT), Image.Resampling.BILINEAR)


@lru_cache(maxsize=6)
def _image_layer(path: str, mtime_ns: int, size: int, blur: float, opacity: float, overlay: str) -> Image.Image:
    """Cover-cropped, blurred, washed photo (cached; ``mtime_ns`` / ``size`` invalidate edits)."""
    del mtime_ns, size  # cache key only
    with Image.open(path) as src:
        # Fast JPEG decode at a reduced scale; both sides stay >= WIDTH so EXIF rotation still covers the frame.
        src.draft("RGB", (WIDTH, WIDTH))
        img = ImageOps.exif_transpose(src).convert("RGB")
    img = cover_crop(img)
    if blur > 0:
        img = img.filter(ImageFilter.GaussianBlur(blur))
    if opacity > 0:
        img = Image.composite(Image.new("RGB", (WIDTH, HEIGHT), _rgb(overlay)), img, _overlay_mask(opacity))
    return img


def _mixf(a: Sequence[float], b: Sequence[float], t: float) -> tuple[float, float, float]:
    return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t


# Gradient strength: how far the stops / glows move from the theme background
# toward the accents. Kept moderate so the theme's own text color usually
# keeps 4.5:1 without a backing panel.
_STOP_ACCENT, _STOP_ACCENT_2 = 0.38, 0.34
_GLOW_ACCENT, _GLOW_ACCENT_2 = 0.30, 0.22
_GLOW_JITTER = ((0.0, 0.0), (0.06, -0.04), (-0.05, 0.05), (0.04, 0.06))


@lru_cache(maxsize=32)
def _gradient_layer(background: str, accent: str, accent_2: str, variant: int) -> Image.Image:
    """Diagonal background -> accent -> accent_2 gradient with two soft radial glows.

    ``variant`` (0-15) mirrors / flips the layout and nudges the glows so
    consecutive slides are not identical. Computed on a small grid and
    upscaled (bicubic) for smoothness and speed.
    """
    gw, gh = 192, 108
    aspect = WIDTH / HEIGHT
    b, a1, a2 = _rgb(background), _rgb(accent), _rgb(accent_2)
    stops = ((0.0, b), (0.55, _mixf(b, a1, _STOP_ACCENT)), (1.0, _mixf(b, a2, _STOP_ACCENT_2)))
    jx, jy = _GLOW_JITTER[(variant >> 2) % len(_GLOW_JITTER)]
    glows = ((0.80 + jx, 0.20 + jy, 0.55, a1, _GLOW_ACCENT), (0.14 - jx, 0.86 - jy, 0.60, a2, _GLOW_ACCENT_2))
    pixels: list[tuple[int, int, int]] = []
    for j in range(gh):
        v = (j + 0.5) / gh
        for i in range(gw):
            u = (i + 0.5) / gw
            t = (u * aspect + v) / (aspect + 1)
            color: tuple[float, float, float] = stops[-1][1]  # type: ignore[assignment]
            for (t0, c0), (t1, c1) in zip(stops, stops[1:], strict=False):
                if t <= t1:
                    color = _mixf(c0, c1, (t - t0) / (t1 - t0))
                    break
            for cx, cy, r, glow, strength in glows:
                d2 = (((u - cx) * aspect) ** 2 + (v - cy) ** 2) / (r * r)
                if d2 < 1.0:
                    color = _mixf(color, glow, strength * (1.0 - d2) ** 2)
            pixels.append((round(color[0]), round(color[1]), round(color[2])))
    small = Image.new("RGB", (gw, gh))
    small.putdata(pixels)
    img = small.resize((WIDTH, HEIGHT), Image.Resampling.BICUBIC)
    if variant & 1:
        img = ImageOps.mirror(img)
    if variant & 2:
        img = ImageOps.flip(img)
    return img


@dataclass(frozen=True)
class SlideBackground:
    """The background layer of one slide (shared / cached: do not draw on ``image``)."""

    image: Image.Image
    mode: Literal["image", "gradient", "solid"]
    source: str | None = None  # "<folder>/<file>" in image mode
    warnings: tuple[str, ...] = ()


def slide_background(style: SlideStyle, *, lesson: str = "", slide_index: int = 0) -> SlideBackground:
    """Background for slide ``slide_index`` of ``lesson`` under ``style.backgrounds``."""
    settings = style.backgrounds
    warnings: list[str] = []
    mode: str = settings.mode
    index = slide_index if settings.vary_per_slide else 0
    if mode in ("auto", "image"):
        path = pick_background_image(style.background_images(), lesson, slide_index, vary=settings.vary_per_slide)
        if path is not None:
            try:
                stat = path.stat()
                image = _image_layer(
                    str(path), stat.st_mtime_ns, stat.st_size, settings.blur_radius, settings.overlay_opacity,
                    style.background,
                )  # fmt: skip
                return SlideBackground(image, "image", f"{path.parent.name}/{path.name}")
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                warnings.append(f"background image {path.name} unreadable ({exc}); using a gradient")
        elif mode == "image":
            theme = style.theme.name if style.theme else None
            warnings.append(
                f"no background images in {settings.dir} for theme {theme!r} or {ANY_THEME_DIR!r}; using a gradient"
            )
        mode = "gradient"
    if mode == "gradient" and style.theme is not None:
        image = _gradient_layer(style.background, style.accent, style.accent_2, _seed(f"{lesson}#{index}") % 16)
        return SlideBackground(image, "gradient", None, tuple(warnings))
    # Solid: explicit, or no brand theme (gradients use brand colors only).
    return SlideBackground(Image.new("RGB", (WIDTH, HEIGHT), _rgb(style.background)), "solid", None, tuple(warnings))


# ================================================================ fonts


_SYSTEM_FONTS: dict[FontKind, tuple[str, ...]] = {
    "heading": ("georgia.ttf", "Georgia.ttf", "DejaVuSerif.ttf", "LiberationSerif-Regular.ttf", "Times New Roman.ttf"),
    "body": ("segoeui.ttf", "arial.ttf", "Arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf", "Helvetica.ttc"),
    "mono": ("consola.ttf", "cour.ttf", "DejaVuSansMono.ttf", "LiberationMono-Regular.ttf", "Menlo.ttc", "Courier New.ttf"),
}
_BRAND_FONT_GLOBS: dict[FontKind, tuple[str, ...]] = {
    "heading": ("Fraunces*.ttf", "Fraunces*.otf"),
    "body": ("Inter*.ttf", "Inter*.otf"),
    "mono": ("*Mono*.ttf", "*Mono*.otf"),
}


def _system_font_dirs() -> list[Path]:
    dirs: list[Path] = []
    if sys.platform.startswith("win"):
        dirs.append(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts")
    elif sys.platform == "darwin":
        dirs += [Path("/System/Library/Fonts"), Path("/Library/Fonts"), Path.home() / "Library/Fonts"]
    else:
        dirs += [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path.home() / ".fonts"]
    return [d for d in dirs if d.is_dir()]


def _find_system_font(names: Sequence[str]) -> Path | None:
    for d in _system_font_dirs():
        for name in names:
            direct = d / name
            if direct.is_file():
                return direct
            if not sys.platform.startswith("win"):
                for hit in d.rglob(name):
                    return hit
    return None


def _brand_font(kind: FontKind, fonts_dir: Path) -> Path | None:
    if not fonts_dir.is_dir():
        return None
    hits: list[Path] = []
    for pattern in _BRAND_FONT_GLOBS[kind]:
        hits += [p for p in fonts_dir.glob(pattern) if p.is_file()]
    # Prefer upright, regular-ish files (no Italic) for a stable look.
    hits.sort(key=lambda p: ("italic" in p.name.lower(), len(p.name), p.name))
    return hits[0] if hits else None


@dataclass
class FontSet:
    """Font files per role; ``None`` = Pillow's bundled default font."""

    heading: Path | None = None
    body: Path | None = None
    mono: Path | None = None
    warnings: list[str] = field(default_factory=list)

    def get(self, kind: FontKind, size: int) -> Font:
        return _load_font(str(getattr(self, kind) or ""), size)


@lru_cache(maxsize=256)
def _load_font(path: str, size: int) -> Font:
    if path:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            logger.warning("cannot load font %s; using the default font", path)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow: bitmap font, size ignored
        return ImageFont.load_default()


_FONTSET_CACHE: dict[tuple[str, str | None, str | None], FontSet] = {}
# Font fallback warnings already logged in this process (each is logged once).
_LOGGED_FONT_WARNINGS: set[str] = set()


def _log_font_warning_once(message: str) -> bool:
    """Log ``message`` the first time it is seen in this process; True if it was logged."""
    if message in _LOGGED_FONT_WARNINGS:
        return False
    _LOGGED_FONT_WARNINGS.add(message)
    logger.warning(message)
    return True


def _manifest_font(directory: Path, family: str) -> Path | None:
    """The TTF file that the font manifest in ``directory`` gives ``family`` (Req 27.10), else None."""
    try:
        manifest = load_font_manifest(directory / "fonts.json")
    except FontManifestError:
        return None
    return manifest.font_file(family)


def find_fonts(
    fonts_dir: str | Path | None = None,
    *,
    heading_family: str | None = None,
    body_family: str | None = None,
) -> FontSet:
    """Brand fonts from ``assets/fonts``, else system / default fallbacks.

    Without families the heading and body files come from the Fraunces and Inter globs. A
    ``heading_family`` or ``body_family`` (Allowed_Font_List names) takes the TTF file the font
    manifest gives that family, so the renderer draws the file the dashboard serves (Req 27.10).
    A family with no usable file falls back to the glob lookup for its role, with a warning.
    The result is cached per (directory, families).
    """
    directory = Path(fonts_dir) if fonts_dir is not None else FONTS_DIR
    key = (str(directory), heading_family, body_family)
    cached = _FONTSET_CACHE.get(key)
    if cached is not None:
        return cached
    fs = FontSet()
    wanted = {"heading": "Fraunces", "body": "Inter", "mono": "a monospace font"}
    families = {"heading": heading_family, "body": body_family}
    for kind in ("heading", "body", "mono"):
        requested = families.get(kind)
        path = _manifest_font(directory, requested) if requested else None
        if requested and path is None:
            fs.warnings.append(
                f"{requested} has no usable font file under {directory}; "
                f"using the {wanted[kind]} lookup for {kind} text"
            )
        if path is None:
            path = _brand_font(kind, directory)  # type: ignore[arg-type]
        if path is None:
            path = _find_system_font(_SYSTEM_FONTS[kind])  # type: ignore[index]
            where = path.name if path else "Pillow default font"
            if kind != "mono" or path is None:
                fs.warnings.append(f"{wanted[kind]} not found under {directory}; using {where} for {kind} text")
        setattr(fs, kind, path)
    for w in fs.warnings:
        _log_font_warning_once(w)
    _FONTSET_CACHE[key] = fs
    return fs


# ================================================================ style


@dataclass
class SlideStyle:
    """Colors, fonts, logo and backgrounds for one course (from the brand kit + subject theme)."""

    kit: BrandKit | None
    theme: SubjectTheme | None
    background: str
    text: str
    accent: str
    accent_2: str
    code_panel: str
    fonts: FontSet
    warnings: list[str] = field(default_factory=list)
    backgrounds: BackgroundSettings = field(default_factory=BackgroundSettings)
    _images: list[Path] | None = field(default=None, init=False, repr=False, compare=False)

    @classmethod
    def from_kit(
        cls,
        kit: BrandKit | None = None,
        *,
        domain: str | None = None,
        program_name: str | None = None,
        theme: SubjectTheme | None = None,
        fonts: FontSet | None = None,
        backgrounds: Any = None,
    ) -> SlideStyle:
        """``backgrounds``: ``video.backgrounds`` config (model / mapping / :class:`BackgroundSettings`); None = defaults."""
        warnings: list[str] = []
        if kit is None:
            try:
                kit = load_brand_kit()
            except (OSError, ValueError) as exc:
                warnings.append(f"brand kit unavailable ({exc}); neutral colors and no logo")
                kit = None
        if kit is not None and theme is None:
            theme = theme_for(kit, domain, program_name)
        background = theme.background if theme else "#0f172a"
        text = text_color_for(background, kit).color
        accent = theme.accent if theme else "#e5e7eb"
        accent_2 = theme.accent_2 if theme else "#cbd5e1"
        panel = kit.colors.text if kit else CODE_PANEL
        fonts = fonts or find_fonts()
        return cls(
            kit, theme, background, text, accent, accent_2, panel, fonts, warnings + list(fonts.warnings),
            backgrounds=BackgroundSettings.from_config(backgrounds),
        )  # fmt: skip

    def background_images(self) -> list[Path]:
        """Background photos for this style's theme (``<dir>/<theme>/``, else ``<dir>/any/``); cached."""
        if self._images is None:
            name = self.theme.name if self.theme is not None and self.theme.name else None
            self._images = find_background_images(self.backgrounds.dir, name)
        return self._images


@dataclass
class SlideRender:
    image: Image.Image  # the still: the static slide, or the first frame of an animated one
    template: str
    checks: list[ContrastCheck] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    background_mode: str = "solid"
    background_source: str | None = None  # "<folder>/<file>" of the photo in image mode
    background_image: Image.Image | None = None  # the background behind the text (incl. panels), no text
    visible_text: list[str] = field(default_factory=list)  # every text line drawn on the slide (Req 2.3)
    # Animated slides (SlideAnimation): one frame per entry, shown for ``frame_counts[i]`` video frames.
    # Frames go to ``frame_paths`` when the animation has a sink, else stay in ``frames``.
    frames: list[Image.Image] = field(default_factory=list)
    frame_paths: list[Path] = field(default_factory=list)
    frame_counts: list[int] = field(default_factory=list)

    @property
    def contrast_ok(self) -> bool:
        return all(c.passes for c in self.checks)

    @property
    def onscreen_words(self) -> int:
        """Whitespace-separated words of all text drawn on the slide (Req 2.3)."""
        return _pacing.onscreen_words(_pacing.SlideText(other=tuple(self.visible_text)))

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.image.save(p, format="PNG", optimize=False)
        return p


def write_frame(image: Image.Image, path: str | Path) -> Path:
    """One animated frame as PNG (fast compression: frames are intermediate, FFmpeg reads them once)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    image.save(p, format="PNG", compress_level=1)
    return p


def _text_box(font: Font, text: str, x: float, y: float) -> tuple[float, float, float, float]:
    left, top, right, bottom = font.getbbox(text)
    return x + left - 2, y + top - 2, x + right + 2, y + bottom + 2


def _text_drawer(xy: tuple[float, float], text: str, font: Font) -> Callable[[ImageDraw.ImageDraw, str], None]:
    def draw_text(draw: ImageDraw.ImageDraw, color: str) -> None:
        draw.text(xy, text, font=font, fill=_rgb(color))

    return draw_text


def _text_op(xy: tuple[float, float], text: str, font: Font, color: str) -> _Op:
    fill = _rgb(color)

    def op(image: Image.Image, draw: ImageDraw.ImageDraw) -> None:
        draw.text(xy, text, font=font, fill=fill)

    return op


def _drift_frame(image: Image.Image, progress: float) -> Image.Image:
    """``image`` zoomed in slowly (up to :data:`MOTION_ZOOM`) and panned across the spare width.

    Only pixels of ``image`` are moved (no colour is added), so a theme background stays in its palette.
    """
    zoom = 1.0 + MOTION_ZOOM * progress
    w, h = WIDTH / zoom, HEIGHT / zoom
    x0 = (WIDTH - w) * MOTION_PAN * progress
    y0 = (HEIGHT - h) / 2
    return image.transform(
        (WIDTH, HEIGHT), Image.Transform.EXTENT, (x0, y0, x0 + w, y0 + h), resample=Image.Resampling.BILINEAR
    )


class _Canvas:
    """A slide being drawn.

    Layers: the background (photo / gradient / solid), text-backing panels
    (added only when needed), then the foreground ops (accent bar, logo, code
    panel, text) drawn in order by :meth:`finish`. Text colors are chosen
    against the effective background behind them and re-verified at the end.
    """

    def __init__(
        self,
        style: SlideStyle,
        template: str,
        *,
        lesson: str = "",
        slide_index: int = 0,
        animation: SlideAnimation | None = None,
    ) -> None:
        self.style = style
        self.background = style.background  # theme background: solid fill, photo wash, panel color
        layer = slide_background(style, lesson=lesson, slide_index=slide_index)
        self.base = layer.image  # shared / cached: never drawn on
        self.bg = layer.image.copy()  # base + panels
        self.mask: Image.Image | None = None  # panel alpha (max of all panels)
        self.ops: list[_Op] = []
        self._text: list[bool] = []  # parallel to ops: True for text (faded in on animated slides)
        self._deciders: list[Callable[[Sequence[Image.Image]], None]] = []  # animated: fix each colour once
        self.animation = animation
        # Animated frames only: the background the checks sample (the frame without text), no checks
        # on the frames in between, and the logo frame being drawn.
        self._sample_image: Image.Image | None = None
        self._record_checks = True
        self._logo_animated: tuple[LogoAnimation, list[Image.Image]] | None = None
        self._logo_frame: Image.Image | None = None
        self.render = SlideRender(
            self.bg, template, warnings=list(layer.warnings), background_mode=layer.mode,
            background_source=layer.source,
        )  # fmt: skip
        self._panel_rgb = _rgb(self.background)
        # Text must stay on the theme text color's side (lighter than the background
        # on dark themes), so a panel in the theme background color can only help it.
        self._light_text = relative_luminance(style.text) > relative_luminance(self.background)

    # ------------------------------------------------------------ colors

    def color(self, element: str, fg: str, bg: str | None = None) -> str:
        """Color on a solid ``bg`` (default: the theme background), recorded as a check."""
        bg = bg or self.background
        chosen, ratio = ensure_contrast(fg, bg)
        self.render.checks.append(ContrastCheck(element, chosen, bg, ratio))
        return chosen

    def _accept(self, fg: str, samples: Sequence[_Sample], *, force: bool = False) -> str | None:
        """``fg`` (adjusted) if it reaches AA against every sample on the text side, else None."""
        if not samples:
            return fg.lower()
        uniform = len(samples) == 1
        target = AA_TEXT if uniform else AA_TEXT + CONTRAST_MARGIN
        candidate = fg.lower()
        for _ in range(4):
            worst = _worst(_lum(_rgb(candidate)), samples)
            if _ratio(_lum(_rgb(candidate)), worst[0]) >= target:
                break
            candidate, _ = ensure_contrast(candidate, _hex(worst[1]), target)
        cl = _lum(_rgb(candidate))
        lums = [s[0] for s in samples]
        if min(_ratio(cl, lum) for lum in lums) < target:
            return None
        if not force and not (uniform and samples[0][1] == self._panel_rgb):
            if self._light_text and cl <= max(lums):
                return None
            if not self._light_text and cl >= min(lums):
                return None
        return candidate

    def _best(self, fg: str, samples: Sequence[_Sample]) -> str:
        """Best effort without a panel: ``fg`` adjusted, else the candidate with the highest worst-case contrast."""
        chosen = self._accept(fg, samples, force=True)
        if chosen is not None:
            return chosen

        def worst_ratio(color: str) -> float:
            cl = _lum(_rgb(color))
            return min(_ratio(cl, s[0]) for s in samples)

        return max((self.style.text.lower(), "#ffffff", "#000000"), key=worst_ratio)

    def fit(self, fg: str, box: Sequence[float], *, allow_panel: bool = True) -> str:
        """Text color for ``box``; adds a translucent panel behind ``box`` when no color reaches AA."""
        box = _clamp_box(box)
        chosen = self._accept(fg, _samples(self.bg, box))
        if chosen is not None:
            return chosen
        if not allow_panel:
            return self._best(fg, _samples(self.bg, box))
        outer = _clamp_box((box[0] - PANEL_PAD, box[1] - PANEL_PAD, box[2] + PANEL_PAD, box[3] + PANEL_PAD))
        inner = (box[0] - outer[0], box[1] - outer[1], box[2] - outer[0], box[3] - outer[1])
        size = (outer[2] - outer[0], outer[3] - outer[1])
        old = self.mask.crop(outer) if self.mask is not None else Image.new("L", size, 0)
        base = self.base.crop(outer)
        fill = Image.new("RGB", size, self._panel_rgb)
        for alpha in PANEL_ALPHAS:
            shape = Image.new("L", size, 0)
            ImageDraw.Draw(shape).rounded_rectangle(
                [0, 0, size[0] - 1, size[1] - 1], radius=PANEL_RADIUS, fill=round(alpha * 255)
            )
            mask = ImageChops.lighter(old, shape)
            region = Image.composite(fill, base, mask)
            chosen = self._accept(fg, _samples(region, inner), force=alpha >= 1.0)
            if chosen is not None:
                if self.mask is None:
                    self.mask = Image.new("L", (WIDTH, HEIGHT), 0)
                self.mask.paste(mask, outer[:2])
                self.bg.paste(region, outer[:2])
                return chosen
        return self._best(fg, _samples(self.bg, box))

    # ------------------------------------------------------------ drawing

    def later(self, op: _Op, *, text: bool = False) -> None:
        """Foreground op, run in order by :meth:`finish`. ``text``: a text op (fades in on animated slides)."""
        self.ops.append(op)
        self._text.append(text)

    def _item(
        self,
        element: str,
        fg: str,
        chosen: str,
        box: Sequence[float],
        draw_fn: Callable[[ImageDraw.ImageDraw, str], None],
        *,
        text: bool = False,
    ) -> None:
        """Contrast-checked foreground element: verified against the final background, then drawn.

        Static slides re-check against the background and may recolour (the original rule). On
        animated slides the colour chosen at build time stays for every frame, and the check
        samples the frame without text on the first and the last frame only.
        """
        region = _clamp_box(box)
        colour = {"color": chosen}  # animated slides: fixed by _decide_colours before the first frame

        def decide(sources: Sequence[Image.Image]) -> None:
            # The static rule, applied to the backgrounds of the first and the last frame together: the
            # colour every frame then uses passes at both ends of the slide's motion.
            samples = [s for source in sources for s in _samples(source, region)]
            color = chosen
            if samples and min(_ratio(_lum(_rgb(color)), s[0]) for s in samples) < AA_TEXT:
                color = self._best(fg, samples)
            colour["color"] = color

        def op(image: Image.Image, draw: ImageDraw.ImageDraw) -> None:
            if self.animation is not None:
                color = colour["color"]
                if self._record_checks:
                    source = self._sample_image if self._sample_image is not None else self.bg
                    samples = _samples(source, region)
                    worst = _hex(_worst(_lum(_rgb(color)), samples)[1]) if samples else self.background.lower()
                    self.render.checks.append(ContrastCheck(element, color, worst, contrast_ratio(color, worst), region))
                draw_fn(draw, color)
                return
            samples = _samples(self.bg, region)
            color = chosen
            if samples and min(_ratio(_lum(_rgb(color)), s[0]) for s in samples) < AA_TEXT:
                color = self._best(fg, samples)
            worst = _hex(_worst(_lum(_rgb(color)), samples)[1]) if samples else self.background.lower()
            self.render.checks.append(ContrastCheck(element, color, worst, contrast_ratio(color, worst), region))
            draw_fn(draw, color)

        self._deciders.append(decide)
        self.later(op, text=text)

    def text(self, xy: tuple[float, float], text: str, font: Font, fill: str, element: str, bg: str | None = None) -> None:
        """One line of text; ``bg`` = drawn on a solid panel of that color (code panel)."""
        if not text:
            return
        if bg is not None:
            self.render.visible_text.append(text)
            self.later(_text_op(xy, text, font, self.color(element, fill, bg)), text=True)
            return
        self.lines([(xy[0], text)], font, xy[1], fill, element)

    def lines(
        self,
        rows: Sequence[tuple[float, str]],
        font: Font,
        y: float,
        fill: str,
        element: str,
        *,
        box_x0: float | None = None,
    ) -> float:
        """A text block (``(x, line)`` rows, one line height apart) in one color; returns the y below it.

        ``box_x0`` widens the block's contrast region to the left (bullet dots).
        """
        lh = _line_height(font)
        placed = [(x, y + i * lh, line) for i, (x, line) in enumerate(rows) if line]
        self.render.visible_text.extend(line for _, _, line in placed)
        if placed:
            boxes = [_text_box(font, line, x, ly) for x, ly, line in placed]
            block = (
                min(b[0] for b in boxes) if box_x0 is None else min(box_x0, *(b[0] for b in boxes)),
                min(b[1] for b in boxes),
                max(b[2] for b in boxes),
                max(b[3] for b in boxes),
            )
            color = self.fit(fill, block)
            for (x, ly, line), box in zip(placed, boxes, strict=True):
                self._item(element, fill, color, box, _text_drawer((x, ly), line, font), text=True)
        return y + lh * len(rows)

    def shape(self, element: str, fg: str, box: Sequence[float], draw_fn: Callable[[ImageDraw.ImageDraw, str], None]) -> None:
        """A small contrast-checked shape (bullet dot); never adds a panel."""
        self._item(element, fg, self.fit(fg, box, allow_panel=False), box, draw_fn)

    def accent_bar(self) -> None:
        # Decorative, non-text (WCAG 1.4.11 does not apply to decoration).
        accent = _rgb(self.style.accent)
        self.later(lambda image, draw: draw.rectangle([0, 0, ACCENT_BAR, HEIGHT], fill=accent))

    def progress(self, step: int, total: int) -> None:
        """Lesson progress bar at :data:`PROGRESS_BOX`, filled to :func:`progress_fraction` (bugfix 2.10).

        Colour: the first of the theme ``accent``, ``accent_2`` and text colour (brand kit only)
        reaching 4.5:1 against every sample behind the bar; otherwise :meth:`fit` adds a scrim.
        """
        fraction = progress_fraction(step, total)
        box = PROGRESS_BOX
        samples = _samples(self.bg, _clamp_box(box))
        target = AA_TEXT if len(samples) <= 1 else AA_TEXT + CONTRAST_MARGIN

        def reaches(color: str) -> bool:
            lum = _lum(_rgb(color))
            return all(_ratio(lum, s[0]) >= target for s in samples)

        brand = (self.style.accent, self.style.accent_2, self.style.text)
        chosen = next((c.lower() for c in brand if reaches(c)), None)
        if chosen is None:
            chosen = self.fit(self.style.text, box)
        x0, y0, x1, y1 = box
        filled = x0 + round((x1 - x0) * fraction)

        def draw_bar(draw: ImageDraw.ImageDraw, color: str) -> None:
            rgb = _rgb(color)
            draw.rectangle([x0, y0, x1, y1], outline=rgb, width=PROGRESS_OUTLINE)
            draw.rectangle([x0, y0, filled, y1], fill=rgb)

        self._item("progress", self.style.text, chosen, box, draw_bar)

    def logo(
        self,
        box: tuple[int, int, int, int],
        align: Literal["right", "center"] = "right",
        *,
        full_color: bool = False,
    ) -> None:
        """Logo variant picked against the average final background color in ``box``.

        ``full_color`` draws the full-colour Logo through ``pick_full_logo`` (title cards and outros,
        Req 27.13). Other slides keep ``pick_logo``, which may choose the black or white variant.

        Animated slides draw the animated GIF logo instead when ``full_color`` is set and the
        animation has one (:meth:`_animated_logo`).
        """
        if self.animation is not None and full_color and self.animation.logo is not None:
            self._animated_logo(box, align, self.animation.logo)
            return
        kit = self.style.kit
        if kit is None:
            return

        def op(image: Image.Image, draw: ImageDraw.ImageDraw) -> None:
            background = _mean_hex(self.bg, _clamp_box(box))
            variant = (
                pick_full_logo(kit, background) if full_color else pick_logo(kit, background, self.style.theme)
            )
            path = kit.resolve(variant.prepared)
            if not path.is_file():
                self.render.warnings.append(f"logo file missing: {variant.prepared}; slide has no logo")
                return
            try:
                with Image.open(path) as src:
                    logo = src.convert("RGBA")
            except OSError as exc:
                self.render.warnings.append(f"logo unreadable ({exc}); slide has no logo")
                return
            x0, y0, x1, y1 = box
            logo.thumbnail((x1 - x0, y1 - y0), Image.Resampling.LANCZOS)
            x = x1 - logo.width if align == "right" else x0 + (x1 - x0 - logo.width) // 2
            y = y0 + (y1 - y0 - logo.height) // 2
            if variant.needs_plate:
                pad = 16
                draw.rounded_rectangle(
                    [x - pad, y - pad, x + logo.width + pad, y + logo.height + pad], radius=18, fill=(255, 255, 255)
                )
            image.paste(logo, (x, y), logo)

        self.later(op)

    def _animated_logo(self, box: tuple[int, int, int, int], align: Literal["right", "center"], logo: LogoAnimation) -> None:
        """The GIF logo for an animated slide: its frame at each tick, placed and plated like the still.

        The plate decision and the position come from the first frame, so they do not change
        while the logo plays.
        """
        x0, y0, x1, y1 = box
        frames = logo.fitted((x1 - x0, y1 - y0))
        w, h = frames[0].size
        x = x1 - w if align == "right" else x0 + (x1 - x0 - w) // 2
        y = y0 + (y1 - y0 - h) // 2
        plate = logo_needs_plate(logo.still, _mean_hex(self.bg, _clamp_box(box)))
        self._logo_animated = (logo, frames)

        def op(image: Image.Image, draw: ImageDraw.ImageDraw) -> None:
            frame = self._logo_frame
            if frame is None:
                return
            if plate:
                pad = 16
                draw.rounded_rectangle([x - pad, y - pad, x + w + pad, y + h + pad], radius=18, fill=(255, 255, 255))
            image.paste(frame, (x, y), frame)

        self.later(op)

    def _moving_background(self, progress: float, fill: Image.Image | None) -> Image.Image:
        """The slide background at ``progress`` (0..1): the photo / gradient / solid base drifted, panels fixed.

        A new image every call (the base is shared). At progress 0 this is :attr:`bg` unchanged.
        """
        if progress <= 0:
            return self.bg.copy()
        warped = _drift_frame(self.base, progress)
        if self.mask is None or fill is None:
            return warped
        return Image.composite(fill, warped, self.mask)

    def _finish_animated(self) -> SlideRender:
        """One frame per tick. Each frame: the moving background, the non-text ops, then every op with the text
        blended in by :meth:`SlideAnimation.fade_alpha`. The text colour and words never change between frames."""
        anim = self.animation
        if anim is None:  # pragma: no cover - finish() routes here only with an animation
            raise RuntimeError("no animation")
        fill = Image.new("RGB", self.bg.size, self._panel_rgb) if self.mask is not None else None
        times = anim.tick_times()
        last = anim.ticks - 1
        # Colours are chosen against the first and the last background (the motion's two ends).
        ends = [self.bg, self._moving_background(anim.progress(times[last]), fill)]
        for decide in self._deciders:
            decide(ends)
        frames: list[Image.Image] = []
        first: Image.Image | None = None
        for k, t in enumerate(times):
            base = self._moving_background(anim.progress(t), fill)
            if self._logo_animated is not None:
                logo, logo_frames = self._logo_animated
                self._logo_frame = logo_frames[logo.frame_at(t)]
            plain = base.copy()  # non-text ops only: the text fades in over this
            plain_draw = ImageDraw.Draw(plain)
            self._record_checks = False
            for op, is_text in zip(self.ops, self._text, strict=True):
                if not is_text:
                    op(plain, plain_draw)
            full = base.copy()
            full_draw = ImageDraw.Draw(full)
            # Checks sample the background alone, as the static path does (base is not drawn on).
            self._sample_image = base
            self._record_checks = k in (0, last)
            for op in self.ops:
                op(full, full_draw)
            alpha = anim.fade_alpha(t)
            frame = full if alpha >= 1 else Image.blend(plain, full, alpha)
            if first is None:
                first = frame
            if anim.sink is not None:
                self.render.frame_paths.append(anim.sink(k, frame))
            else:
                self.render.frames.append(frame)
        self._sample_image = None
        self._record_checks = True
        self._logo_frame = None
        self.render.frame_counts = anim.tick_frames()
        self.render.image = first if first is not None else self.bg
        self.render.background_image = self.bg
        self.render.warnings += self.style.warnings
        return self.render

    def finish(self) -> SlideRender:
        if self.animation is not None:
            return self._finish_animated()
        image = self.bg.copy()
        draw = ImageDraw.Draw(image)
        for op in self.ops:
            op(image, draw)
        self.render.image = image
        self.render.background_image = self.bg
        self.render.warnings += self.style.warnings
        return self.render


# ================================================================ text layout


def _text_width(font: Font, text: str) -> float:
    return float(font.getlength(text))


def _line_height(font: Font) -> int:
    box = font.getbbox("Ag")
    return int((box[3] - box[1]) * 1.35) + 2


def wrap_text(text: str, font: Font, max_width: float, max_lines: int | None = None) -> list[str]:
    """Greedy word wrap by pixel width; over-long words are hard-split; '…' marks truncation."""
    words = " ".join(str(text).split()).split(" ")
    lines: list[str] = []
    line = ""
    for word in words:
        if not word:
            continue
        while _text_width(font, word) > max_width and len(word) > 1:
            cut = len(word)
            while cut > 1 and _text_width(font, word[:cut]) > max_width:
                cut -= 1
            if line:
                lines.append(line)
                line = ""
            lines.append(word[:cut])
            word = word[cut:]
        candidate = f"{line} {word}" if line else word
        if _text_width(font, candidate) <= max_width:
            line = candidate
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    if max_lines is not None and len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and _text_width(font, last + "…") > max_width:
            last = last[:-1]
        lines[-1] = last.rstrip() + "…"
    return lines


def _block(canvas: _Canvas, lines: Sequence[str], font: Font, x: float, y: float, fill: str, element: str) -> float:
    return canvas.lines([(x, line) for line in lines], font, y, fill, element)


def progress_fraction(step: int, total: int) -> float:
    """Share of the lesson shown as done on slide ``step`` (0-based) of ``total``: ``(step + 1) / total``."""
    for name, value in (("step", step), ("total", total)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"progress {name} must be a whole number, got {value!r}")
    if total < 1 or not 0 <= step < total:
        raise ValueError(f"progress step {step} is outside 0..{total - 1}")
    return (step + 1) / total


def _progress(canvas: _Canvas, progress: tuple[int, int] | None) -> None:
    if progress is not None:
        canvas.progress(*progress)


# ================================================================ templates


def render_title_card(
    style: SlideStyle,
    *,
    title: str,
    subtitle: str = "",
    label: str = "",
    lesson: str = "",
    slide_index: int = 0,
    progress: tuple[int, int] | None = None,
    animation: SlideAnimation | None = None,
) -> SlideRender:
    """Lesson title card: label (e.g. ``Lesson s01e01``), title, course title, logo top-right.

    ``lesson`` / ``slide_index`` select the background (deterministic per lesson and slide).
    ``progress`` = ``(step, total)`` draws the lesson progress bar (None: no bar).
    ``animation`` (children style): animated frames, see :class:`SlideAnimation`.
    """
    c = _Canvas(style, "title_card", lesson=lesson, slide_index=slide_index, animation=animation)
    c.accent_bar()
    _progress(c, progress)
    c.logo((WIDTH - MARGIN - 420, 70, WIDTH - MARGIN, 210), full_color=True)
    max_w = WIDTH - 2 * MARGIN
    y = 360.0
    if label:
        f = style.fonts.get("body", 40)
        c.text((MARGIN, y), label.upper(), f, style.accent, "label")
        y += _line_height(f) + 20
    f_title = style.fonts.get("heading", 96)
    y = _block(c, wrap_text(title, f_title, max_w, 3), f_title, MARGIN, y, style.text, "title")
    if subtitle:
        f_sub = style.fonts.get("body", 46)
        _block(c, wrap_text(subtitle, f_sub, max_w, 2), f_sub, MARGIN, y + 30, style.text, "subtitle")
    return c.finish()


def render_concept(
    style: SlideStyle,
    *,
    heading: str,
    bullets: Sequence[str],
    reveal: int | None = None,
    lesson: str = "",
    slide_index: int = 0,
    progress: tuple[int, int] | None = None,
    animation: SlideAnimation | None = None,
) -> SlideRender:
    """Heading + bullets. ``reveal`` shows only the first n bullets (progressive animation)."""
    c = _Canvas(style, "concept", lesson=lesson, slide_index=slide_index, animation=animation)
    c.accent_bar()
    _progress(c, progress)
    c.logo((WIDTH - MARGIN - 220, HEIGHT - 150, WIDTH - MARGIN, HEIGHT - 60))
    max_w = WIDTH - 2 * MARGIN
    f_head = style.fonts.get("heading", 72)
    y = _block(c, wrap_text(heading, f_head, max_w, 2), f_head, MARGIN, 110, style.text, "heading") + 40
    f_body = style.fonts.get("body", 44)
    shown = list(bullets)[:MAX_BULLETS]
    if reveal is not None:
        shown = shown[: max(0, reveal)]
    lh = _line_height(f_body)
    for bullet in shown:
        lines = wrap_text(bullet, f_body, max_w - 70, 2)
        if y + lh * len(lines) > HEIGHT - 170:
            break
        r = 9
        cy = y + lh * 0.42
        dot = (MARGIN + 6, cy - r, MARGIN + 6 + 2 * r, cy + r)
        end = c.lines([(MARGIN + 60, line) for line in lines], f_body, y, style.text, "bullet_text", box_x0=MARGIN)
        c.shape("bullet", style.accent, dot, lambda draw, color, dot=dot: draw.ellipse(dot, fill=_rgb(color)))
        y = end + 22
    return c.finish()


def code_tokens(line: str) -> list[tuple[str, str]]:
    """``[(kind, text), ...]`` for one code line; kinds: plain comment string number keyword prompt."""
    out: list[tuple[str, str]] = []
    prompt = _PROMPT.match(line)
    pos = 0
    if prompt:
        out.append(("prompt", prompt.group(1)))
        pos = prompt.end()
    for m in _TOKEN.finditer(line, pos):
        if m.start() > pos:
            out.append(("plain", line[pos : m.start()]))
        out.append((m.lastgroup or "plain", m.group(0)))
        pos = m.end()
    if pos < len(line):
        out.append(("plain", line[pos:]))
    return out


def render_code(
    style: SlideStyle,
    *,
    heading: str,
    code: str,
    caption: str = "",
    language: str = "",
    lesson: str = "",
    slide_index: int = 0,
    progress: tuple[int, int] | None = None,
    animation: SlideAnimation | None = None,
) -> SlideRender:
    """Code highlight: solid dark panel over the slide background, monospace lines with token colors."""
    c = _Canvas(style, "code", lesson=lesson, slide_index=slide_index, animation=animation)
    c.accent_bar()
    _progress(c, progress)
    max_w = WIDTH - 2 * MARGIN
    f_head = style.fonts.get("heading", 60)
    y = _block(c, wrap_text(heading, f_head, max_w, 1), f_head, MARGIN, 80, style.text, "heading") + 24
    panel_top, panel_bottom = int(y), HEIGHT - (190 if caption else 120)
    panel = style.code_panel
    panel_box = (MARGIN, panel_top, WIDTH - MARGIN, panel_bottom)
    behind = _mean_hex(c.bg, _clamp_box(panel_box))
    border = style.accent if contrast_ratio(panel, behind) < 1.5 else panel
    panel_fill, border_fill = _rgb(panel), _rgb(border)
    c.later(lambda image, draw: draw.rounded_rectangle(panel_box, radius=22, fill=panel_fill, outline=border_fill, width=3))
    lines = code.expandtabs(4).splitlines() or [""]
    avail_h = panel_bottom - panel_top - 80
    size = 36
    f_mono = style.fonts.get("mono", size)
    while size > 20 and (_line_height(f_mono) * min(len(lines), MAX_CODE_LINES) > avail_h):
        size -= 2
        f_mono = style.fonts.get("mono", size)
    lh = _line_height(f_mono)
    max_lines = max(1, min(MAX_CODE_LINES, avail_h // lh))
    if len(lines) > max_lines:
        lines = lines[: max_lines - 1] + ["…"]
    colors = {
        "plain": c.color("code_plain", _CODE_COLORS["plain"], panel),
        "comment": c.color("code_comment", _CODE_COLORS["comment"], panel),
        "string": c.color("code_string", style.accent_2, panel),
        "number": c.color("code_number", _CODE_COLORS["number"], panel),
        "keyword": c.color("code_keyword", style.accent, panel),
        "prompt": c.color("code_prompt", _CODE_COLORS["prompt"], panel),
    }
    x0, text_w = MARGIN + 44, WIDTH - 2 * MARGIN - 88
    ty = panel_top + 40
    for line in lines:
        x = float(x0)
        drawn: list[str] = []
        for kind, text in code_tokens(line):
            remaining = x0 + text_w - x
            if remaining <= 0:
                break
            if _text_width(f_mono, text) > remaining:
                while text and _text_width(f_mono, text + "…") > remaining:
                    text = text[:-1]
                text += "…"
            c.later(_text_op((x, ty), text, f_mono, colors[kind]), text=True)
            drawn.append(text)
            x += _text_width(f_mono, text)
        if drawn:
            c.render.visible_text.append("".join(drawn))
        ty += lh
    if language:
        f_lang = style.fonts.get("body", 26)
        lang = language.lower()
        c.text((WIDTH - MARGIN - 30 - _text_width(f_lang, lang), panel_top + 12), lang, f_lang, "#cbd5e1", "language", panel)
    if caption:
        f_cap = style.fonts.get("body", 38)
        _block(c, wrap_text(caption, f_cap, max_w, 1), f_cap, MARGIN, panel_bottom + 26, style.text, "caption")
    return c.finish()


def render_outro(
    style: SlideStyle,
    *,
    course_title: str = "",
    closing: str = "",
    lesson: str = "",
    slide_index: int = 0,
    progress: tuple[int, int] | None = None,
    animation: SlideAnimation | None = None,
) -> SlideRender:
    """Outro: logo, brand name / tagline / website from the kit, course title."""
    c = _Canvas(style, "outro", lesson=lesson, slide_index=slide_index, animation=animation)
    c.accent_bar()
    _progress(c, progress)
    c.logo((WIDTH // 2 - 360, 150, WIDTH // 2 + 360, 470), align="center", full_color=True)
    kit = style.kit
    y = 540.0
    max_w = WIDTH - 2 * MARGIN

    def centered(text: str, font: Font, fill: str, element: str) -> None:
        nonlocal y
        rows = [((WIDTH - _text_width(font, line)) / 2, line) for line in wrap_text(text, font, max_w, 2)]
        y = c.lines(rows, font, y, fill, element)

    if closing:
        centered(closing, style.fonts.get("heading", 64), style.text, "closing")
        y += 10
    if course_title:
        centered(course_title, style.fonts.get("body", 44), style.text, "course_title")
        y += 20
    if kit is not None:
        centered(kit.name, style.fonts.get("heading", 56), style.text, "brand_name")
        centered(kit.tagline, style.fonts.get("body", 36), style.accent, "tagline")
        centered(kit.website.removeprefix("https://").removeprefix("http://"), style.fonts.get("body", 32), style.text, "website")
    return c.finish()


# ================================================================ dwell (Req 2.4, 2.7)


@dataclass(frozen=True)
class SlideDwell:
    """Per-slide QA record ``{slide_id, words, required_dwell_s, measured_s}`` (Req 2.7)."""

    slide_id: str
    words: int  # on-screen words (Req 2.3)
    required_dwell_s: float  # Req 2.4
    measured_s: float  # on-screen duration of the rendered slide

    @property
    def shortfall_s(self) -> float | None:
        """Seconds short of the required dwell beyond the 100 ms tolerance, else None (Req 2.8)."""
        return _pacing.dwell_shortfall(self.required_dwell_s, self.measured_s)

    def to_dict(self) -> dict[str, Any]:
        return {
            "slide_id": self.slide_id,
            "words": self.words,
            "required_dwell_s": self.required_dwell_s,
            "measured_s": self.measured_s,
        }


def dwell_frames(required_s: float, fps: int) -> int:
    """Fewest whole frames at ``fps`` that last at least ``required_s`` seconds (at least 1)."""
    if isinstance(fps, bool) or not isinstance(fps, int) or fps <= 0:
        raise ValueError(f"fps must be a whole number > 0, got {fps!r}")
    # Rounding first keeps 4.0 s * 30 fps at 120 frames despite binary float error.
    return max(1, math.ceil(round(float(required_s) * fps, 6)))


def slide_frames(pace: Any, words: int, narration_s: float, fps: int, *, frames: int = 0) -> tuple[int, float]:
    """``(frames, required_dwell_s)`` for one slide (Req 2.4).

    The slide lasts at least ``frames`` (e.g. its narration span) and at least its
    required dwell ``max(min_slide_dwell_s, reading_s_per_word * words, narration_s + 1)``
    rounded up to whole frames. ``pace`` is a ``ResolvedPace`` or its snapshot.
    """
    required = _pacing.required_dwell(pace, words, narration_s)
    return max(int(frames), dwell_frames(required, fps)), required


__all__ = [
    "BACKGROUNDS_DIR",
    "HEIGHT",
    "PROGRESS_BOX",
    "SLIDE_RENDER_VERSION",
    "WIDTH",
    "BackgroundSettings",
    "ContrastCheck",
    "FontSet",
    "SlideBackground",
    "SlideDwell",
    "SlideRender",
    "SlideStyle",
    "background_inventory",
    "code_tokens",
    "cover_crop",
    "dwell_frames",
    "ensure_contrast",
    "find_background_images",
    "find_fonts",
    "pick_background_image",
    "progress_fraction",
    "render_code",
    "render_concept",
    "render_outro",
    "render_title_card",
    "slide_background",
    "slide_frames",
    "wrap_text",
    "write_frame",
]
