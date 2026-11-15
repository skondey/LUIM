"""Synthetic Logos for tests (task 2.3; design Testing Strategy, "Synthetic Logos").

Every image is built in memory with Pillow, so no test needs the real
``design/luim/assets/logo.png``:

- :func:`starfield_logo`: opaque RGB, a dark blue night with random light dots (the "starfield")
  and a gold mark with a gold wordmark bar. ``has_real_alpha`` is false, so it is "opaque".
- :func:`transparent_logo`: the same gold shapes on a fully transparent background, drawn at
  four times the size and scaled down, so the edges have partial alpha.
- :func:`binary_alpha_logo`: the same shapes with alpha only 0 or 255 (no anti-aliasing).
- :func:`one_by_one_logo`: a single opaque pixel.
- :func:`brand_mark`: a small transparent square mark, for ``brand_mark`` and ``hero_art``.

:data:`SYNTHETIC_LOGOS` maps a name to its builder; :func:`png_bytes` encodes an image as PNG.
The images are deterministic for a given size and seed.
"""

from __future__ import annotations

import io
import random
from collections.abc import Callable, Mapping
from types import MappingProxyType

from PIL import Image, ImageDraw

# Test colours (test code may hold colour literals; component code may not, Req 3.4).
NIGHT = (10, 22, 60)  # dark, saturated blue: the sampler's cool colour for the starfield
GOLD = (237, 207, 139)
GOLD_DARK = (184, 139, 68)
STAR_MIN = 200

SUPERSAMPLE = 4

DEFAULT_SIZE = (240, 96)


def _draw_shapes(draw: ImageDraw.ImageDraw, width: int, height: int, scale: int = 1) -> None:
    """A diamond mark on the left and a wordmark bar on the right, in gold."""
    w, h = width * scale, height * scale
    cy = h // 2
    r = max(1, int(h * 0.36))
    cx = max(r, int(w * 0.18))
    draw.polygon([(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)], fill=(*GOLD, 255))
    inner = max(1, r // 3)
    draw.polygon([(cx, cy - inner), (cx + inner, cy), (cx, cy + inner), (cx - inner, cy)], fill=(*GOLD_DARK, 255))
    x0 = min(w - 1, cx + r + max(1, int(w * 0.06)))
    x1 = max(x0, w - max(1, int(w * 0.06)))
    bar = max(1, int(h * 0.14))
    draw.rectangle([x0, cy - bar, x1, cy + bar], fill=(*GOLD, 255))


def starfield_logo(width: int = DEFAULT_SIZE[0], height: int = DEFAULT_SIZE[1], *, seed: int = 0,
                   stars: int = 60) -> Image.Image:
    """Opaque RGB Logo: dark night, light dots, gold shapes."""
    rng = random.Random(seed)
    img = Image.new("RGB", (width, height), NIGHT)
    for _ in range(stars):
        level = rng.randint(STAR_MIN, 255)
        img.putpixel((rng.randrange(width), rng.randrange(height)), (level, level, min(255, level + 10)))
    draw = ImageDraw.Draw(img, "RGBA")
    _draw_shapes(draw, width, height)
    return img


def transparent_logo(width: int = DEFAULT_SIZE[0], height: int = DEFAULT_SIZE[1]) -> Image.Image:
    """RGBA Logo: gold shapes on full transparency, anti-aliased edges (partial alpha)."""
    big = Image.new("RGBA", (width * SUPERSAMPLE, height * SUPERSAMPLE), (0, 0, 0, 0))
    _draw_shapes(ImageDraw.Draw(big), width, height, SUPERSAMPLE)
    return big.resize((width, height), Image.Resampling.LANCZOS)


def binary_alpha_logo(width: int = DEFAULT_SIZE[0], height: int = DEFAULT_SIZE[1]) -> Image.Image:
    """RGBA Logo whose alpha channel holds only 0 and 255."""
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    _draw_shapes(ImageDraw.Draw(img), width, height)
    alpha = img.getchannel("A").point(lambda v: 255 if v >= 128 else 0)
    img.putalpha(alpha)
    return img


def one_by_one_logo(colour: tuple[int, int, int] = GOLD) -> Image.Image:
    """A 1x1 opaque Logo."""
    return Image.new("RGB", (1, 1), colour)


def brand_mark(size: int = 64) -> Image.Image:
    """A transparent square Brand_Mark with the gold diamond."""
    big = Image.new("RGBA", (size * SUPERSAMPLE, size * SUPERSAMPLE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(big)
    c = size * SUPERSAMPLE // 2
    r = int(c * 0.8)
    draw.polygon([(c, c - r), (c + r, c), (c, c + r), (c - r, c)], fill=(*GOLD, 255))
    return big.resize((size, size), Image.Resampling.LANCZOS)


def png_bytes(img: Image.Image) -> bytes:
    """``img`` encoded as PNG, with no metadata."""
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def animated_gif_logo(frames: int = 3) -> bytes:
    """An animated GIF Logo: the starfield, a little brighter in each frame (the Default logo may be a GIF)."""
    base = starfield_logo()
    images = [base.point(lambda v, k=k: min(255, v + 40 * k)).quantize(colors=64) for k in range(frames)]
    buf = io.BytesIO()
    images[0].save(buf, "GIF", save_all=True, append_images=images[1:], duration=50, loop=0)
    return buf.getvalue()


SYNTHETIC_LOGOS: Mapping[str, Callable[[], Image.Image]] = MappingProxyType(
    {
        "starfield": starfield_logo,
        "transparent": transparent_logo,
        "binary_alpha": binary_alpha_logo,
        "one_by_one": one_by_one_logo,
    }
)

# Whether each synthetic Logo counts as opaque (``not has_real_alpha``).
OPAQUE: Mapping[str, bool] = MappingProxyType(
    {"starfield": True, "transparent": False, "binary_alpha": False, "one_by_one": True}
)


__all__ = [
    "DEFAULT_SIZE",
    "GOLD",
    "NIGHT",
    "OPAQUE",
    "SYNTHETIC_LOGOS",
    "binary_alpha_logo",
    "brand_mark",
    "animated_gif_logo",
    "one_by_one_logo",
    "png_bytes",
    "starfield_logo",
    "transparent_logo",
]
