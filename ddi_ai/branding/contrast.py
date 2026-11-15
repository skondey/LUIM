"""Shared contrast algorithm (design Part B; Req 22.4, 22.8, 22.9, 29.2).

``frontend/src/branding/contrast.ts`` ports this module with the same order of operations, so
both produce the same IEEE-754 doubles for the same input:

```text
lin[c]        = srgb_linear.json[c]                       (c in 0..255)
L(rgb)        = 0.2126 * lin[r] + 0.7152 * lin[g] + 0.0722 * lin[b]
ratio(a, b)   = (max(La, Lb) + 0.05) / (min(La, Lb) + 0.05)
ratio_2dp(x)  = floor(x * 100) / 100
passes(a,b,m) = ratio(a, b) >= m                          (unrounded)
mix(a, b, t)  = per channel floor(a + (b - a) * t + 0.5)
over(top, alpha, bottom) = mix(bottom, top, alpha)
```

**The linearisation table.** ``config/branding/srgb_linear.json`` holds the 256 sRGB-to-linear
values with 17 significant digits; ``scripts/gen_contrast_vectors.py`` writes it from
:func:`srgb_to_linear`. A 17-significant-digit decimal converts back to the exact double it was
printed from, so the file and :func:`compute_linear_table` hold bit-identical values on the
machine that generated the file. This module reads the file when it exists and otherwise
computes the same table in code, which is the state of a checkout before the operator runs the
generator (checkpoint 6). The TypeScript port always reads the file, because ``Math.pow`` and
C ``pow`` are not guaranteed to round alike.

Colours are ``"#rrggbb"`` strings (either letter case) or ``(r, g, b)`` tuples of 0..255 ints.
Every function that returns a colour returns a lower-case ``"#rrggbb"`` string.

The module has no imports from ``ddi_ai`` so ``ddi_ai.brand.kit`` can delegate to it.
"""

from __future__ import annotations

import functools
import json
import math
import re
from collections.abc import Sequence
from pathlib import Path
from typing import TypeAlias

RGB: TypeAlias = tuple[int, int, int]
ColourLike: TypeAlias = "str | RGB"
HSL: TypeAlias = tuple[float, float, float]  # hue in degrees [0, 360), saturation and lightness in percent

# WCAG 2.1 relative-luminance coefficients and flare term.
COEFF_R = 0.2126
COEFF_G = 0.7152
COEFF_B = 0.0722
FLARE = 0.05

# Required ratios (Req 22.4, 22.5).
TEXT_MIN = 4.5
NON_TEXT_MIN = 3.0

TABLE_SIZE = 256
TABLE_FILE = Path(__file__).resolve().parents[2] / "config" / "branding" / "srgb_linear.json"

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


# --------------------------------------------------------------------------- #
# Colour parsing
# --------------------------------------------------------------------------- #


def parse_hex(colour: str) -> RGB:
    """``"#rrggbb"`` (either letter case) to ``(r, g, b)``; ``ValueError`` for anything else."""
    if not isinstance(colour, str) or _HEX.fullmatch(colour) is None:
        raise ValueError(f"not a #rrggbb colour: {colour!r}")
    return int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16)


def to_hex(rgb: RGB) -> str:
    """``(r, g, b)`` to lower-case ``"#rrggbb"``."""
    r, g, b = _channels(rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def rgb_triplet(colour: ColourLike) -> str:
    """The CSS ``-rgb`` triplet: ``"#edcf8b"`` -> ``"237 207 139"``."""
    r, g, b = as_rgb(colour)
    return f"{r} {g} {b}"


def as_rgb(colour: ColourLike) -> RGB:
    """Accept a ``"#rrggbb"`` string or an ``(r, g, b)`` tuple; return the tuple."""
    if isinstance(colour, str):
        return parse_hex(colour)
    return _channels(colour)


def normalise(colour: ColourLike) -> str:
    """Lower-case ``"#rrggbb"`` form of ``colour``."""
    return to_hex(as_rgb(colour))


def _channels(rgb: object) -> RGB:
    if not isinstance(rgb, (tuple, list)) or len(rgb) != 3:
        raise ValueError(f"not an (r, g, b) colour: {rgb!r}")
    out = []
    for c in rgb:
        if isinstance(c, bool) or not isinstance(c, int) or not 0 <= c <= 255:
            raise ValueError(f"channel out of range 0..255: {rgb!r}")
        out.append(c)
    return out[0], out[1], out[2]


# --------------------------------------------------------------------------- #
# Linearisation table
# --------------------------------------------------------------------------- #


def srgb_to_linear(c: int) -> float:
    """WCAG 2.1 sRGB-to-linear value of one 8-bit channel (the formula the table is built from)."""
    s = c / 255
    return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4


def compute_linear_table() -> tuple[float, ...]:
    """The 256 linear values computed with :func:`srgb_to_linear`."""
    return tuple(srgb_to_linear(c) for c in range(TABLE_SIZE))


def load_linear_table(path: Path) -> tuple[float, ...]:
    """Read and validate a table file: 256 finite numbers in [0, 1], non-decreasing, 0 first, 1 last."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path}: cannot read the sRGB linearisation table ({exc})") from exc
    if not isinstance(data, list) or len(data) != TABLE_SIZE:
        raise ValueError(f"{path}: expected a list of {TABLE_SIZE} numbers")
    table: list[float] = []
    for i, value in enumerate(data):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{path}: entry {i} is not a number")
        v = float(value)
        if not math.isfinite(v) or not 0.0 <= v <= 1.0:
            raise ValueError(f"{path}: entry {i} is outside [0, 1]")
        if table and v < table[-1]:
            raise ValueError(f"{path}: entry {i} is smaller than entry {i - 1}")
        table.append(v)
    if table[0] != 0.0 or table[-1] != 1.0:
        raise ValueError(f"{path}: entry 0 must be 0 and entry 255 must be 1")
    return tuple(table)


@functools.cache
def linear_table() -> tuple[float, ...]:
    """The table in use: ``config/branding/srgb_linear.json`` when present, else computed in code."""
    if TABLE_FILE.is_file():
        return load_linear_table(TABLE_FILE)
    return compute_linear_table()


# --------------------------------------------------------------------------- #
# Luminance and ratio
# --------------------------------------------------------------------------- #


def luminance(colour: ColourLike) -> float:
    """WCAG 2.1 relative luminance, by table lookup."""
    r, g, b = as_rgb(colour)
    lin = linear_table()
    return COEFF_R * lin[r] + COEFF_G * lin[g] + COEFF_B * lin[b]


def ratio(a: ColourLike, b: ColourLike) -> float:
    """Unrounded contrast ratio in [1, 21]. Pass or fail always uses this value (Req 22.4)."""
    la, lb = luminance(a), luminance(b)
    return (max(la, lb) + FLARE) / (min(la, lb) + FLARE)


def ratio_2dp(x: float) -> float:
    """A ratio rounded down to 2 decimal places, as reported (decision k)."""
    return math.floor(x * 100) / 100


def passes(a: ColourLike, b: ColourLike, minimum: float) -> bool:
    """True when the unrounded ratio of ``a`` on ``b`` is at least ``minimum``."""
    return ratio(a, b) >= minimum


# --------------------------------------------------------------------------- #
# Mixing and compositing
# --------------------------------------------------------------------------- #


def mix(a: ColourLike, b: ColourLike, t: float) -> str:
    """Per channel ``floor(a + (b - a) * t + 0.5)``: ``t = 0`` gives ``a``, ``t = 1`` gives ``b``."""
    if not 0.0 <= t <= 1.0:
        raise ValueError(f"mix weight must be in [0, 1], got {t!r}")
    ca, cb = as_rgb(a), as_rgb(b)
    out = tuple(_clamp_channel(math.floor(x + (y - x) * t + 0.5)) for x, y in zip(ca, cb))
    return to_hex((out[0], out[1], out[2]))


def over(top: ColourLike, alpha: float, bottom: ColourLike) -> str:
    """``top`` drawn at opacity ``alpha`` over an opaque ``bottom``."""
    return mix(bottom, top, alpha)


def _clamp_channel(v: int) -> int:
    return 0 if v < 0 else 255 if v > 255 else v


# --------------------------------------------------------------------------- #
# HSL (CSS Color 4 sample conversions, on unrounded floats)
# --------------------------------------------------------------------------- #


def rgb_to_hsl(colour: ColourLike) -> HSL:
    """``(hue, saturation %, lightness %)``. Achromatic colours get hue 0 (CSS uses NaN; 0 keeps
    the result a plain number, and the hue has no effect when saturation is 0)."""
    r8, g8, b8 = as_rgb(colour)
    red, green, blue = r8 / 255, g8 / 255, b8 / 255
    mx = max(red, green, blue)
    mn = min(red, green, blue)
    hue, sat, light = 0.0, 0.0, (mn + mx) / 2
    d = mx - mn
    if d != 0:
        sat = 0.0 if light in (0.0, 1.0) else (mx - light) / min(light, 1 - light)
        if mx == red:
            hue = (green - blue) / d + (6 if green < blue else 0)
        elif mx == green:
            hue = (blue - red) / d + 2
        else:
            hue = (red - green) / d + 4
        hue = hue * 60
    if sat < 0:
        hue += 180
        sat = abs(sat)
    if hue >= 360:
        hue -= 360
    return hue, sat * 100, light * 100


def hsl_to_rgb(hue: float, sat: float, light: float) -> str:
    """CSS Color 4 ``hslToRgb``; each channel rounded with ``floor(x * 255 + 0.5)``."""
    s = sat / 100
    lt = light / 100

    def f(n: int) -> int:
        k = math.fmod(n + hue / 30, 12)
        a = s * min(lt, 1 - lt)
        x = lt - a * max(-1, min(k - 3, 9 - k, 1))
        return _clamp_channel(math.floor(x * 255 + 0.5))

    return to_hex((f(0), f(8), f(4)))


def _clamp_percent(v: float) -> float:
    return 0.0 if v < 0 else 100.0 if v > 100 else v


# --------------------------------------------------------------------------- #
# Lightness procedures (Req 29.2)
# --------------------------------------------------------------------------- #


def dim(colour: ColourLike, points: float, surface: ColourLike) -> str:
    """Move the HSL lightness of ``colour`` by ``points`` toward ``surface`` (darker on dark themes)."""
    h, s, lt = rgb_to_hsl(colour)
    toward = -1 if luminance(colour) >= luminance(surface) else 1
    return hsl_to_rgb(h, s, _clamp_percent(lt + toward * points))


def adjust_to_pass(fg: ColourLike, bg: ColourLike, minimum: float) -> str | None:
    """The nearest colour of ``fg``'s hue and saturation that reaches ``minimum`` on ``bg``.

    1. ``fg`` itself when it already passes.
    2. Otherwise lightness moves in 1-point steps: up when ``fg`` is at least as luminous as
       ``bg``, down otherwise (the direction that raises contrast).
    3. The first candidate whose unrounded ratio passes is returned.
    4. ``None`` when the clamp (0 or 100) is reached without a pass.
    """
    fg_rgb, bg_rgb = as_rgb(fg), as_rgb(bg)
    if passes(fg_rgb, bg_rgb, minimum):
        return to_hex(fg_rgb)
    h, s, lt = rgb_to_hsl(fg_rgb)
    step = 1 if luminance(fg_rgb) >= luminance(bg_rgb) else -1
    k = 1
    while True:
        lk = _clamp_percent(lt + step * k)
        candidate = hsl_to_rgb(h, s, lk)
        if passes(candidate, bg_rgb, minimum):
            return candidate
        if lk in (0.0, 100.0):
            return None
        k += 1


def min_ratio(colour: ColourLike, surfaces: Sequence[ColourLike]) -> float:
    """The lowest unrounded ratio of ``colour`` against any of ``surfaces``."""
    return min(ratio(colour, s) for s in surfaces)


__all__ = [
    "COEFF_B",
    "COEFF_G",
    "COEFF_R",
    "FLARE",
    "NON_TEXT_MIN",
    "TABLE_FILE",
    "TEXT_MIN",
    "adjust_to_pass",
    "as_rgb",
    "compute_linear_table",
    "dim",
    "hsl_to_rgb",
    "linear_table",
    "load_linear_table",
    "luminance",
    "min_ratio",
    "mix",
    "normalise",
    "over",
    "parse_hex",
    "passes",
    "ratio",
    "ratio_2dp",
    "rgb_to_hsl",
    "rgb_triplet",
    "srgb_to_linear",
    "to_hex",
]
