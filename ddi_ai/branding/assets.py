"""Brand_Asset inspection, sanitising, storage and garbage collection (design Part C; Req 23).

The upload route, the Default_Branding loader and ``check_images`` all call :func:`inspect_image`,
so uploads, startup and CI apply the same checks with the same reason codes (Req 3.5, 3.10,
23.1, 23.2). The checks run in the design's order:

1. Size: more than ``max_bytes`` (default 2,097,152) is ``asset_too_large``.
2. Format from content only (magic bytes). File names, extensions and declared types are never
   seen here. SVG, HTML and anything that is not PNG, JPEG or WebP is ``asset_format``.
3. Decode with Pillow, restricted to the sniffed format. Width or height over ``max_px``
   (default 4096) is ``asset_dimensions``, checked from the header before any pixel data is
   decoded. Any decode error, including a truncated file, is ``asset_corrupt``.
4. More than one frame (APNG, animated WebP, multi-picture JPEG) is ``asset_animated``.
5. Bytes after the end of the image data are ``asset_trailing_data``: PNG chunks are walked to
   ``IEND``, JPEG segments and entropy-coded data are walked to the first top-level ``EOI``,
   and the WebP RIFF size must equal the file length. A structure that ends before its
   terminator is truncated, which is ``asset_corrupt``.

Accepted images are re-encoded from pixel data only (step 6): a new image of the same width and
height is created and the pixels pasted in, so no EXIF, XMP, IPTC, ICC or text chunk is carried
over. PNG keeps alpha, JPEG is written at quality 90, WebP is lossless when the source has alpha.
The result is stored under ``branding/assets/<uuid4>.<ext>`` (step 7); the id is random and holds
no file name, uploader or time. For Logos the representative colour and opaque flag are computed
once with the ``prepare_logos`` sampler (decision ac).

:func:`staged_upload` stores the sanitised file and deletes it again when anything inside its
``with`` block fails, so a failed database write keeps no file (Req 23.10).

:func:`gc_unreferenced` deletes assets that no stored Org_Branding or override value references
and that are older than the minimum age: the file first, then the row, both only after the
store re-checked the asset under its row lock (Req 23.7).

Process-wide Pillow settings (``Image.MAX_IMAGE_PIXELS``, ``ImageFile.LOAD_TRUNCATED_IMAGES``)
are not changed. The pixel limit is enforced from the header before decoding, which is stricter
than the global, and truncation is caught by the structure walk of step 5 even if another part
of the process enables truncated loading.
"""

from __future__ import annotations

import hashlib
import io
import logging
import math
import uuid
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, BinaryIO, Literal, Protocol

from PIL import Image, ImageStat

from ddi_ai.brand.prepare_logos import has_real_alpha, sample_logo_colors
from ddi_ai.branding.fields import ASSET_FIELDS
from ddi_ai.branding.validate import ASSET_REF_KEY, AssetInfo
from ddi_ai.storage.files import FileStorage

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Limits, formats and reason codes
# --------------------------------------------------------------------------- #

DEFAULT_MAX_BYTES = 2_097_152  # branding.asset_max_bytes default (Req 23.2: 2 MB)
DEFAULT_MAX_PX = 4096  # branding.asset_max_px default (Req 23.2)
DEFAULT_GC_MIN_AGE = timedelta(minutes=60)  # branding.asset_gc_min_age_minutes default

ROLES: tuple[str, ...] = ASSET_FIELDS  # "logo", "brand_mark", "hero_art"
ROLE_LOGO = "logo"

# "gif" is only ever the Default_Branding logo (see inspect_default_logo_gif); Brand_Asset uploads
# are PNG, JPEG or WebP (FORMATS).
Format = Literal["png", "jpeg", "webp", "gif"]
FORMATS: tuple[Format, ...] = ("png", "jpeg", "webp")
CONTENT_TYPES: Mapping[str, str] = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
}
EXTENSIONS: Mapping[str, str] = {"png": "png", "jpeg": "jpg", "webp": "webp"}
# File extensions of the Default_Branding logo, which may also be an animated GIF.
LOGO_EXTENSIONS: Mapping[str, str] = {**EXTENSIONS, "gif": "gif"}
_PIL_FORMATS: Mapping[str, tuple[str, ...]] = {"png": ("PNG",), "jpeg": ("JPEG", "MPO"), "webp": ("WEBP",)}
_PIL_OPEN: Mapping[str, list[str]] = {"png": ["PNG"], "jpeg": ["JPEG"], "webp": ["WEBP"]}

STORAGE_PREFIX = "branding/assets/"

REASON_TOO_LARGE = "asset_too_large"
REASON_FORMAT = "asset_format"
REASON_CORRUPT = "asset_corrupt"
REASON_DIMENSIONS = "asset_dimensions"
REASON_ANIMATED = "asset_animated"
REASON_TRAILING = "asset_trailing_data"
# Default_Branding logo (animated GIF) only; these never come from an upload.
REASON_FRAMES = "asset_frames"
REASON_PIXELS = "asset_pixels"
REASONS: tuple[str, ...] = (
    REASON_TOO_LARGE,
    REASON_FORMAT,
    REASON_CORRUPT,
    REASON_DIMENSIONS,
    REASON_ANIMATED,
    REASON_TRAILING,
)

JPEG_QUALITY = 90
WEBP_QUALITY = 90

# branding.default_logo_* defaults (config/base.yaml and ddi_ai/config/schema.py).
DEFAULT_LOGO_MAX_BYTES = 8_388_608
DEFAULT_LOGO_MAX_FRAMES = 300
DEFAULT_LOGO_MAX_PIXELS = 200_000_000  # width x height x frames, all frames together

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_GIF_MAGICS = (b"GIF87a", b"GIF89a")
_ALPHA_MODES = frozenset({"RGBA", "LA", "PA", "RGBa", "La"})


# --------------------------------------------------------------------------- #
# Results
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class ImageFacts:
    """What :func:`inspect_image` learned about an accepted file."""

    format: Format
    width: int
    height: int
    has_alpha: bool
    byte_size: int

    @property
    def content_type(self) -> str:
        return CONTENT_TYPES[self.format]


@dataclass(frozen=True, slots=True)
class AssetRejection:
    """A failed check: ``reason`` is one of :data:`REASONS`; ``message`` never echoes file content."""

    reason: str
    message: str

    status: int = 422

    def body(self) -> dict[str, str]:
        return {"error": self.reason, "message": self.message}


class AssetRejected(Exception):
    """Raised by the upload helpers when :func:`inspect_image` rejects the file."""

    def __init__(self, rejection: AssetRejection) -> None:
        super().__init__(rejection.reason)
        self.rejection = rejection

    @property
    def reason(self) -> str:
        return self.rejection.reason


class AssetStorageError(Exception):
    """The sanitised file could not be stored; nothing from the upload is kept (Req 23.10)."""


def _reject(reason: str, **limits: int) -> AssetRejection:
    messages = {
        REASON_TOO_LARGE: "The file is larger than {max_bytes} bytes.",
        REASON_FORMAT: "The file must be a PNG, JPEG or WebP image.",
        REASON_CORRUPT: "The file could not be decoded as a complete image.",
        REASON_DIMENSIONS: "The image must be at most {max_px} pixels wide and {max_px} pixels tall.",
        REASON_ANIMATED: "The image must have exactly one frame.",
        REASON_TRAILING: "The file contains data after the end of the image.",
        REASON_FRAMES: "The animation must have at most {max_frames} frames.",
        REASON_PIXELS: "The animation must decode to at most {max_pixels} pixels in total.",
    }
    return AssetRejection(reason, messages[reason].format(**limits))


# --------------------------------------------------------------------------- #
# Step 1: bounded reading
# --------------------------------------------------------------------------- #


def read_capped(fp: BinaryIO, max_bytes: int = DEFAULT_MAX_BYTES, chunk: int = 65536) -> bytes:
    """Read at most ``max_bytes + 1`` bytes, enough to tell an oversized file apart."""
    limit = max_bytes + 1
    buf = bytearray()
    while len(buf) < limit:
        part = fp.read(min(chunk, limit - len(buf)))
        if not part:
            break
        buf += part
    return bytes(buf)


class _AsyncReadable(Protocol):
    def read(self, size: int = -1) -> Awaitable[bytes]: ...


async def aread_capped(fp: _AsyncReadable, max_bytes: int = DEFAULT_MAX_BYTES, chunk: int = 65536) -> bytes:
    """Async :func:`read_capped`, for ``UploadFile``-like objects."""
    limit = max_bytes + 1
    buf = bytearray()
    while len(buf) < limit:
        part = await fp.read(min(chunk, limit - len(buf)))
        if not part:
            break
        buf += part
    return bytes(buf)


# --------------------------------------------------------------------------- #
# Step 2: content sniffing
# --------------------------------------------------------------------------- #


def sniff_format(data: bytes) -> Format | None:
    """The format named by the magic bytes, or ``None``. Nothing else is consulted."""
    if data.startswith(_PNG_MAGIC):
        return "png"
    if data.startswith(_JPEG_MAGIC):
        return "jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def sniff_logo_format(data: bytes) -> Format | None:
    """:func:`sniff_format`, plus ``"gif"`` for the Default_Branding logo (the only field that may be a GIF)."""
    if data.startswith(_GIF_MAGICS):
        return "gif"
    return sniff_format(data)


def first_frame(data: bytes) -> Image.Image:
    """The first frame of a PNG, JPEG, WebP or GIF file, as RGBA. A still image is its only frame.

    Every Logo reads through this function: the Brand_Kit files, the run snapshot's variants and the
    colour sample, so an animated GIF Logo gives the same pixels everywhere.
    """
    with Image.open(io.BytesIO(data)) as img:
        img.seek(0)
        return img.convert("RGBA")


# --------------------------------------------------------------------------- #
# Step 5: structure walks (end offset of the image data, None when truncated)
# --------------------------------------------------------------------------- #


def _png_end(data: bytes) -> int | None:
    """Offset just after the ``IEND`` chunk, or ``None`` when the chunk structure is cut short."""
    i, n = len(_PNG_MAGIC), len(data)
    while i + 12 <= n:
        length = int.from_bytes(data[i : i + 4], "big")
        if length > 0x7FFFFFFF:
            return None
        ctype = data[i + 4 : i + 8]
        end = i + 12 + length
        if end > n:
            return None
        i = end
        if ctype == b"IEND":
            return i
    return None


def _jpeg_end(data: bytes) -> int | None:
    """Offset just after the first top-level ``EOI`` marker, or ``None`` when cut short.

    Segment payloads (APPn, including an EXIF thumbnail with its own ``FFD9``) are skipped by
    their length, and entropy-coded data after ``SOS`` is skipped up to the next real marker, so
    a payload that merely ends in ``FFD9`` is still found as trailing data.
    """
    n = len(data)
    if n < 2 or data[0] != 0xFF or data[1] != 0xD8:
        return None
    i = 2
    while True:
        if i >= n or data[i] != 0xFF:
            return None
        while i < n and data[i] == 0xFF:  # fill bytes
            i += 1
        if i >= n:
            return None
        marker = data[i]
        i += 1
        if marker == 0xD9:  # EOI
            return i
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:  # TEM, RSTn: no length
            continue
        if i + 2 > n:
            return None
        seg_len = int.from_bytes(data[i : i + 2], "big")
        if seg_len < 2:
            return None
        i += seg_len
        if i > n:
            return None
        if marker == 0xDA:  # SOS: entropy-coded data follows
            while True:
                j = data.find(b"\xff", i)
                if j < 0 or j + 1 >= n:
                    return None
                nxt = data[j + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:  # stuffed byte or restart marker
                    i = j + 2
                    continue
                if nxt == 0xFF:  # fill byte before a marker
                    i = j + 1
                    continue
                i = j
                break


def _webp_end(data: bytes) -> int | None:
    """``8 + RIFF size``, or ``None`` when that is past the end of the file."""
    if len(data) < 12:
        return None
    end = 8 + int.from_bytes(data[4:8], "little")
    return end if end <= len(data) else None


_ENDS = {"png": _png_end, "jpeg": _jpeg_end, "webp": _webp_end}


# --------------------------------------------------------------------------- #
# Steps 1-5
# --------------------------------------------------------------------------- #


def _has_alpha(img: Image.Image) -> bool:
    return img.mode in _ALPHA_MODES or "transparency" in img.info


def _decode(
    data: bytes, max_bytes: int | None, max_px: int
) -> tuple[Image.Image, ImageFacts] | AssetRejection:
    """Steps 1-5. On success the caller owns (and closes) the loaded image."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data must be bytes")
    data = bytes(data)
    if max_bytes is not None and len(data) > max_bytes:
        return _reject(REASON_TOO_LARGE, max_bytes=max_bytes)
    fmt = sniff_format(data)
    if fmt is None:
        return _reject(REASON_FORMAT)

    try:
        img = Image.open(io.BytesIO(data), formats=_PIL_OPEN[fmt])
    except Image.DecompressionBombError:
        return _reject(REASON_DIMENSIONS, max_px=max_px)
    except Exception:  # Pillow raises many types for malformed input
        return _reject(REASON_CORRUPT)

    keep = False
    try:
        if img.format not in _PIL_FORMATS[fmt]:
            return _reject(REASON_FORMAT)
        width, height = img.size
        if width < 1 or height < 1:
            return _reject(REASON_CORRUPT)
        if width > max_px or height > max_px:
            return _reject(REASON_DIMENSIONS, max_px=max_px)
        try:
            img.load()
        except Image.DecompressionBombError:
            return _reject(REASON_DIMENSIONS, max_px=max_px)
        except Exception:
            return _reject(REASON_CORRUPT)
        if getattr(img, "n_frames", 1) > 1:
            return _reject(REASON_ANIMATED)
        end = _ENDS[fmt](data)
        if end is None:
            return _reject(REASON_CORRUPT)
        if end != len(data):
            return _reject(REASON_TRAILING)
        facts = ImageFacts(fmt, width, height, _has_alpha(img), len(data))
        keep = True
        return img, facts
    finally:
        if not keep:
            img.close()


def inspect_image(
    data: bytes, *, max_bytes: int = DEFAULT_MAX_BYTES, max_px: int = DEFAULT_MAX_PX
) -> ImageFacts | AssetRejection:
    """Run steps 1-5 on ``data`` and return the facts or the first failed check. Pure."""
    result = _decode(data, max_bytes, max_px)
    if isinstance(result, AssetRejection):
        return result
    img, facts = result
    img.close()
    return facts


# --------------------------------------------------------------------------- #
# Default_Branding logo: animated GIF (only that field; uploads never reach this)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class DefaultLogoLimits:
    """Limits for a Default_Branding logo that is an animated GIF (``branding.default_logo_*``)."""

    max_bytes: int = DEFAULT_LOGO_MAX_BYTES
    max_frames: int = DEFAULT_LOGO_MAX_FRAMES
    max_pixels: int = DEFAULT_LOGO_MAX_PIXELS


def _colour_table_bytes(packed: int) -> int:
    """Size of a colour table whose presence and size are given by a packed-fields byte."""
    return 3 * (2 << (packed & 0x07)) if packed & 0x80 else 0


def _gif_sub_blocks(data: bytes, i: int) -> int | None:
    """Offset just after the data sub-blocks that start at ``i`` (up to the zero-size block), or ``None``."""
    n = len(data)
    while i < n:
        size = data[i]
        if size == 0:
            return i + 1
        i += 1 + size
    return None


def _gif_scan(data: bytes) -> tuple[int, int] | None:
    """``(offset after the trailer, frame count)`` from the block structure, or ``None`` when cut short.

    Walks the logical screen descriptor, the global colour table and then the extension and image
    blocks, skipping each by its length. No pixel data is decoded.
    """
    n = len(data)
    if n < 13:
        return None
    i = 13 + _colour_table_bytes(data[10])
    frames = 0
    while i < n:
        block = data[i]
        if block == 0x3B:  # trailer ';'
            return i + 1, frames
        if block == 0x21:  # extension: label byte, then data sub-blocks
            following = _gif_sub_blocks(data, i + 2)
        elif block == 0x2C:  # image descriptor: 9 bytes, optional local colour table, LZW size, sub-blocks
            if i + 10 > n:
                return None
            frames += 1
            lzw = i + 10 + _colour_table_bytes(data[i + 9])
            if lzw >= n:
                return None
            following = _gif_sub_blocks(data, lzw + 1)
        else:
            return None
        if following is None:
            return None
        i = following
    return None


def inspect_default_logo_gif(
    data: bytes, limits: DefaultLogoLimits = DefaultLogoLimits(), *, max_px: int = DEFAULT_MAX_PX
) -> ImageFacts | AssetRejection:
    """Checks for the Default_Branding logo when it is an animated GIF. Pure.

    Order: size, GIF signature, block structure (cut short or data after the trailer), width and
    height from the logical screen, frame count, total pixels (width x height x frames), then the
    first frame decoded with Pillow. Later frames are not decoded. The file is kept as it is,
    because re-encoding a GIF would drop its animation.
    """
    if len(data) > limits.max_bytes:
        return _reject(REASON_TOO_LARGE, max_bytes=limits.max_bytes)
    if not data.startswith(_GIF_MAGICS):
        return _reject(REASON_FORMAT)
    scan = _gif_scan(data)
    if scan is None:
        return _reject(REASON_CORRUPT)
    end, frames = scan
    if end != len(data):
        return _reject(REASON_TRAILING)
    width = int.from_bytes(data[6:8], "little")
    height = int.from_bytes(data[8:10], "little")
    if width < 1 or height < 1 or frames < 1:
        return _reject(REASON_CORRUPT)
    if width > max_px or height > max_px:
        return _reject(REASON_DIMENSIONS, max_px=max_px)
    if frames > limits.max_frames:
        return _reject(REASON_FRAMES, max_frames=limits.max_frames)
    if width * height * frames > limits.max_pixels:
        return _reject(REASON_PIXELS, max_pixels=limits.max_pixels)
    try:
        with Image.open(io.BytesIO(data), formats=["GIF"]) as img:
            img.seek(0)
            has_alpha = _has_alpha(img)
            img.convert("RGBA").close()  # the first frame must decode
    except Exception:  # Pillow raises many types for malformed input
        return _reject(REASON_CORRUPT)
    return ImageFacts("gif", width, height, has_alpha, len(data))


# --------------------------------------------------------------------------- #
# Step 6: re-encoding from pixel data only
# --------------------------------------------------------------------------- #


def _eight_bit(img: Image.Image) -> Image.Image:
    """16- and 32-bit integer greyscale scaled to 8-bit ``L`` (``convert`` would clip)."""
    if img.mode == "I" or img.mode.startswith("I;16"):
        wide = img.convert("I")
        lo, hi = wide.getextrema()
        scale = 1 / 256 if hi > 255 else 1
        return wide.point(lambda v: v * scale).convert("L")
    return img


def _target_mode(fmt: Format, img: Image.Image, alpha: bool) -> str:
    if fmt == "jpeg":
        return "L" if img.mode in ("L", "1") else "RGB"
    return "RGBA" if alpha else "RGB"


def reencode(img: Image.Image, fmt: Format, has_alpha: bool) -> tuple[bytes, Image.Image]:
    """Encode the pixels of ``img`` into a fresh file of ``fmt``; returns the bytes and the clean image."""
    mode = _target_mode(fmt, img, has_alpha)
    pixels = _eight_bit(img).convert(mode)
    clean = Image.new(mode, pixels.size)
    clean.paste(pixels, (0, 0))
    if pixels is not img:
        pixels.close()
    buf = io.BytesIO()
    if fmt == "png":
        clean.save(buf, "PNG")
    elif fmt == "jpeg":
        clean.save(buf, "JPEG", quality=JPEG_QUALITY)
    elif has_alpha:
        clean.save(buf, "WEBP", lossless=True)
    else:
        clean.save(buf, "WEBP", quality=WEBP_QUALITY)
    return buf.getvalue(), clean


@dataclass(frozen=True, slots=True)
class SanitisedImage:
    """A re-encoded image: ``data`` is what gets stored."""

    facts: ImageFacts  # of the stored bytes
    data: bytes
    rep_color: str | None = None
    opaque: bool = False


def sanitise(
    data: bytes,
    *,
    role: str | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_px: int = DEFAULT_MAX_PX,
) -> SanitisedImage | AssetRejection:
    """Steps 1-6 and, for ``role == "logo"``, the representative colour and opaque flag."""
    if role is not None and role not in ROLES:
        raise ValueError(f"unknown Brand_Asset role {role!r}")
    result = _decode(data, max_bytes, max_px)
    if isinstance(result, AssetRejection):
        return result
    img, facts = result
    try:
        out, clean = reencode(img, facts.format, facts.has_alpha)
    finally:
        img.close()
    try:
        rep, opaque = logo_facts(clean) if role == ROLE_LOGO else (None, False)
    finally:
        clean.close()
    # The encoder's own output must pass the same structure checks (no byte cap: re-encoding
    # can grow a well-optimised file slightly).
    check = _decode(out, None, max_px)
    if isinstance(check, AssetRejection):  # pragma: no cover - Pillow output is well-formed
        raise AssetStorageError(f"re-encoded image failed {check.reason}")
    check[0].close()
    stored = check[1]
    return SanitisedImage(facts=stored, data=out, rep_color=rep, opaque=opaque)


# --------------------------------------------------------------------------- #
# Logo representative colour (decision ac)
# --------------------------------------------------------------------------- #


def mean_border_colour(img: Image.Image) -> str:
    """Mean colour of the outermost pixel ring, with transparency flattened over white."""
    rgba = img.convert("RGBA")
    flat = Image.new("RGB", rgba.size, (255, 255, 255))
    flat.paste(rgba, mask=rgba.getchannel("A"))
    w, h = flat.size
    boxes = [(0, 0, w, 1)]
    if h > 1:
        boxes.append((0, h - 1, w, h))
    if h > 2:
        boxes.append((0, 1, 1, h - 1))
        if w > 1:
            boxes.append((w - 1, 1, w, h - 1))
    sums = [0.0, 0.0, 0.0]
    count = 0
    for box in boxes:
        strip = flat.crop(box)
        stat = ImageStat.Stat(strip)
        for c in range(3):
            sums[c] += stat.sum[c]
        count += strip.width * strip.height
    channels = [min(255, math.floor(s / count + 0.5)) for s in sums]
    return "#{:02x}{:02x}{:02x}".format(*channels)


def logo_facts(img: Image.Image) -> tuple[str, bool]:
    """``(rep_color, opaque)``: the sampler's cool colour, else the mean border colour."""
    rgba = img.convert("RGBA")
    opaque = not has_real_alpha(rgba)
    sampled = sample_logo_colors(rgba)
    rep = sampled[1] if sampled else mean_border_colour(rgba)
    return rep.lower(), opaque


# --------------------------------------------------------------------------- #
# Step 7: storage
# --------------------------------------------------------------------------- #


def parse_asset_id(value: object) -> str | None:
    """Canonical lower-case UUID string, or ``None`` for anything else."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def storage_key(asset_id: str, fmt: str) -> str:
    """``branding/assets/<uuid>.<ext>``. ``asset_id`` must be a UUID; nothing else reaches the path."""
    canonical = parse_asset_id(asset_id)
    if canonical is None or fmt not in EXTENSIONS:
        raise ValueError("invalid Brand_Asset id or format")
    return f"{STORAGE_PREFIX}{canonical}.{EXTENSIONS[fmt]}"


@dataclass(frozen=True, slots=True)
class StoredAsset:
    """A sanitised file in storage, ready for its ``brand_assets`` row."""

    id: str
    role: str
    format: Format
    content_type: str
    storage_key: str
    width: int
    height: int
    byte_size: int
    sha256: str
    rep_color: str | None
    opaque: bool


def _delete_quietly(storage: FileStorage, key: str) -> None:
    try:
        storage.delete(key)
    except Exception:  # never mask the original failure
        log.warning("brand asset cleanup failed for %s", key, exc_info=True)


def store_asset(
    storage: FileStorage,
    data: bytes,
    role: str,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_px: int = DEFAULT_MAX_PX,
) -> StoredAsset:
    """Steps 1-7. Raises :class:`AssetRejected` (nothing stored) or :class:`AssetStorageError`."""
    if role not in ROLES:
        raise ValueError(f"unknown Brand_Asset role {role!r}")
    result = sanitise(data, role=role, max_bytes=max_bytes, max_px=max_px)
    if isinstance(result, AssetRejection):
        raise AssetRejected(result)
    asset_id = str(uuid.uuid4())
    key = storage_key(asset_id, result.facts.format)
    try:
        stored_key = storage.save(key, result.data)
    except Exception as exc:
        _delete_quietly(storage, key)
        raise AssetStorageError("the Brand_Asset could not be stored") from exc
    return StoredAsset(
        id=asset_id,
        role=role,
        format=result.facts.format,
        content_type=result.facts.content_type,
        storage_key=stored_key,
        width=result.facts.width,
        height=result.facts.height,
        byte_size=len(result.data),
        sha256=hashlib.sha256(result.data).hexdigest(),
        rep_color=result.rep_color,
        opaque=result.opaque,
    )


@contextmanager
def staged_upload(
    storage: FileStorage,
    data: bytes,
    role: str,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_px: int = DEFAULT_MAX_PX,
) -> Iterator[StoredAsset]:
    """Store the sanitised file and delete it again if the ``with`` block raises (Req 23.10).

    Use it around the database transaction (step 8), sync or async::

        with staged_upload(storage, data, "logo") as asset:
            await service.commit_asset(asset, ...)
    """
    asset = store_asset(storage, data, role, max_bytes=max_bytes, max_px=max_px)
    try:
        yield asset
    except BaseException:
        _delete_quietly(storage, asset.storage_key)
        raise


# --------------------------------------------------------------------------- #
# Rows and garbage collection
# --------------------------------------------------------------------------- #

OwnerKind = Literal["org", "user"]


@dataclass(frozen=True, slots=True)
class BrandAssetRecord:
    """One ``brand_assets`` row."""

    id: str
    owner_kind: OwnerKind
    owner_user_id: str | None
    role: str
    format: Format
    storage_key: str
    created_at: datetime
    width: int = 1
    height: int = 1
    byte_size: int = 1
    sha256: str = ""
    rep_color: str | None = None
    opaque: bool = False
    uploaded_by: str | None = None

    @property
    def content_type(self) -> str:
        return CONTENT_TYPES[self.format]

    def info(self) -> AssetInfo:
        """The view :func:`ddi_ai.branding.validate.validate_submission` checks references with."""
        return AssetInfo(owner_kind=self.owner_kind, owner_user_id=self.owner_user_id, role=self.role)


def referenced_asset_ids(stored_values: Iterable[Mapping[str, Any] | None]) -> frozenset[str]:
    """Canonical ids of every Brand_Asset named by the given Org_Branding and override values."""
    out: set[str] = set()
    for values in stored_values:
        if not isinstance(values, Mapping):
            continue
        for name in ASSET_FIELDS:
            ref = values.get(name)
            if isinstance(ref, Mapping):
                asset_id = parse_asset_id(ref.get(ASSET_REF_KEY))
                if asset_id is not None:
                    out.add(asset_id)
    return frozenset(out)


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)


def select_unreferenced(
    assets: Iterable[BrandAssetRecord],
    referenced: Iterable[str],
    *,
    now: datetime,
    min_age: timedelta = DEFAULT_GC_MIN_AGE,
) -> list[BrandAssetRecord]:
    """Assets that no stored value references and that are older than ``min_age`` (Property 14)."""
    keep = {parse_asset_id(a) for a in referenced} - {None}
    now = _aware(now)
    selected = []
    for asset in assets:
        canonical = parse_asset_id(asset.id)
        if canonical is None or canonical in keep:
            continue
        if now - _aware(asset.created_at) > min_age:
            selected.append(asset)
    return selected


class AssetGcSource(Protocol):
    """What the GC job needs from the branding store (``ddi_ai.branding.store`` implements it).

    ``delete_asset_row`` deletes only when the asset row exists and is still unreferenced, in
    one transaction that holds the asset row lock, and returns whether a row was deleted.
    ``before_delete`` (the GC job's file delete) is called inside that transaction after the
    re-check passed and before the row is deleted. If it raises, nothing is deleted and the
    exception propagates. A referenced asset therefore never loses its file.
    """

    async def asset_rows(self) -> Iterable[BrandAssetRecord]: ...

    async def stored_branding_values(self) -> Iterable[Mapping[str, Any]]: ...

    async def delete_asset_row(self, asset_id: str, *, before_delete: Callable[[], object] | None = None) -> bool: ...


@dataclass(frozen=True, slots=True)
class GcReport:
    selected: int
    deleted_files: int
    deleted_rows: int
    failed: tuple[str, ...] = ()


async def gc_unreferenced(
    source: AssetGcSource,
    storage: FileStorage,
    *,
    now: datetime | None = None,
    min_age: timedelta = DEFAULT_GC_MIN_AGE,
) -> GcReport:
    """Delete unreferenced, old-enough Brand_Assets: the file, then the row (Req 23.7).

    The selection is a snapshot, so each delete is re-checked by the store: the file is
    deleted only from inside :meth:`AssetGcSource.delete_asset_row`, after the store has
    locked the row and found it still unreferenced, and the row is deleted after the file.
    An asset that a concurrent write started to reference keeps both its row and its file. If
    the row delete fails after the file is gone, the row is still unreferenced and the next
    run deletes it (``storage.delete`` of a missing file is not an error).

    A failure on one asset is logged and left for the next hourly run.
    """
    now = now or datetime.now(UTC)
    rows = list(await source.asset_rows())
    referenced = referenced_asset_ids(await source.stored_branding_values())
    victims = select_unreferenced(rows, referenced, now=now, min_age=min_age)
    files = rows_deleted = 0
    failed: list[str] = []
    for asset in victims:
        removed: list[bool] = []

        def delete_file(key: str = asset.storage_key) -> None:
            removed.append(bool(storage.delete(key)))

        try:
            if not asset.storage_key.startswith(STORAGE_PREFIX):
                raise ValueError("storage key outside branding/assets/")
            if await source.delete_asset_row(asset.id, before_delete=delete_file):
                rows_deleted += 1
        except Exception:
            log.warning("brand asset gc failed for %s", asset.id, exc_info=True)
            failed.append(asset.id)
        if any(removed):
            files += 1
    return GcReport(len(victims), files, rows_deleted, tuple(failed))


__all__ = [
    "CONTENT_TYPES",
    "DEFAULT_GC_MIN_AGE",
    "DEFAULT_LOGO_MAX_BYTES",
    "DEFAULT_LOGO_MAX_FRAMES",
    "DEFAULT_LOGO_MAX_PIXELS",
    "DEFAULT_MAX_BYTES",
    "DEFAULT_MAX_PX",
    "EXTENSIONS",
    "FORMATS",
    "LOGO_EXTENSIONS",
    "REASONS",
    "REASON_ANIMATED",
    "REASON_CORRUPT",
    "REASON_DIMENSIONS",
    "REASON_FORMAT",
    "REASON_FRAMES",
    "REASON_PIXELS",
    "REASON_TOO_LARGE",
    "REASON_TRAILING",
    "ROLES",
    "STORAGE_PREFIX",
    "AssetGcSource",
    "AssetRejected",
    "AssetRejection",
    "AssetStorageError",
    "BrandAssetRecord",
    "DefaultLogoLimits",
    "GcReport",
    "ImageFacts",
    "inspect_default_logo_gif",
    "SanitisedImage",
    "StoredAsset",
    "aread_capped",
    "gc_unreferenced",
    "inspect_image",
    "logo_facts",
    "mean_border_colour",
    "parse_asset_id",
    "read_capped",
    "referenced_asset_ids",
    "reencode",
    "sanitise",
    "select_unreferenced",
    "first_frame",
    "sniff_format",
    "sniff_logo_format",
    "staged_upload",
    "store_asset",
    "storage_key",
]
