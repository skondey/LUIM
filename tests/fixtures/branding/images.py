"""Hypothesis generators for Brand_Asset files (task 2.2; design Testing Strategy).

Every file is built in memory with Pillow, so nothing depends on files in the repository:

- :func:`valid_images`: single-frame PNG, JPEG and WebP files in several modes, optionally
  carrying EXIF, XMP, IPTC, text chunks, a JPEG comment or a private chunk, each holding a
  random planted marker.
- :func:`with_appended_payload`: a valid file with bytes after the end of the image data.
- :func:`truncated_images`: a valid file cut short at a random offset.
- :func:`animated_images`: APNG, animated WebP and multi-picture JPEG (MPO) files.
- :func:`foreign_files`: SVG, HTML, PDF, WAVE, GIF, BMP, TIFF, PPM and random bytes.
- :func:`upload_files`: any of the above.

Each strategy returns an :class:`ImageCase` that says what the bytes are, so a test can compute
the expected outcome without asking the code under test. WebP cases are left out when Pillow is
built without WebP (:data:`HAS_WEBP`).

The upload checks (``ddi_ai.branding.assets``) never see a file name or a declared type, so these
generators produce bytes only; tests pair them with any name or type they like.
"""

from __future__ import annotations

import io
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from hypothesis import strategies as st
from PIL import Image, features
from PIL.PngImagePlugin import PngInfo

HAS_WEBP: bool = bool(features.check("webp"))

RASTER_FORMATS: tuple[str, ...] = ("png", "jpeg", "webp") if HAS_WEBP else ("png", "jpeg")
PIL_NAMES: Mapping[str, str] = {"png": "PNG", "jpeg": "JPEG", "webp": "WEBP"}

# What the bytes of a case are.
KIND_VALID = "valid"
KIND_TRAILING = "trailing"
KIND_TRUNCATED = "truncated"
KIND_ANIMATED = "animated"
KIND_FOREIGN = "foreign"

# Metadata a valid file can carry. Each one holds a planted marker.
META_EXIF = "exif"
META_XMP = "xmp"
META_TEXT = "text"  # PNG tEXt and zTXt
META_IPTC = "iptc"  # JPEG APP13 Photoshop/IPTC
META_COMMENT = "comment"  # JPEG COM
META_PRIVATE = "private"  # PNG private ancillary chunk, JPEG APP15

METADATA_BY_FORMAT: Mapping[str, tuple[str, ...]] = {
    "png": (META_EXIF, META_XMP, META_TEXT, META_PRIVATE),
    "jpeg": (META_EXIF, META_XMP, META_IPTC, META_COMMENT, META_PRIVATE),
    "webp": (META_EXIF, META_XMP),
}
MODES_BY_FORMAT: Mapping[str, tuple[str, ...]] = {
    "png": ("RGB", "RGBA", "L", "LA", "P"),
    "jpeg": ("RGB", "L"),
    "webp": ("RGB", "RGBA"),
}
_BANDS: Mapping[str, int] = {"RGB": 3, "RGBA": 4, "L": 1, "LA": 2}

ANIMATIONS: tuple[str, ...] = ("apng", "mpo") + (("webp",) if HAS_WEBP else ())

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

# Payloads appended after the image data (polyglot and smuggling attempts).
PAYLOADS: tuple[bytes, ...] = (
    b"<script>alert(1)</script>",
    b"<?php echo shell_exec($_GET['c']); ?>",
    b"PK\x03\x04\x14\x00\x00\x00\x08\x00payload.txt",
    b"<html><body>payload</body></html>\xff\xd9",  # ends in a JPEG EOI marker
    b"\x00",
)

# Non-raster documents, including the SVG and HTML files of Req 33.4.
FOREIGN_DOCUMENTS: tuple[bytes, ...] = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><script>alert(1)</script></svg>',
    b'<?xml version="1.0" encoding="UTF-8"?><svg xmlns="http://www.w3.org/2000/svg"/>',
    b"<!doctype html><html><body onload=alert(1)>logo</body></html>",
    b"%PDF-1.7\n%payload\n",
    b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00",  # RIFF, but not WebP
    b"",
)
PILLOW_FOREIGN_FORMATS: tuple[str, ...] = ("GIF", "BMP", "TIFF", "PPM")

_CHANNEL = st.integers(min_value=0, max_value=255)

# A planted marker: ASCII, so it appears literally wherever it is stored uncompressed, and long
# enough that it never appears in a re-encoded file by chance.
markers: st.SearchStrategy[bytes] = st.integers(min_value=0, max_value=2**48 - 1).map(
    lambda n: b"LUIM-PLANT-%012x" % n
)


@dataclass(frozen=True, repr=False)
class ImageCase:
    """Generated file bytes and what they are.

    ``format`` is the raster format the leading bytes claim (``None`` for foreign files and for
    truncated files cut inside the magic bytes). ``width`` and ``height`` are the image size
    (0 for foreign files). ``markers`` are planted byte strings that appear literally in
    ``data`` and must never reach a stored file.
    """

    data: bytes
    kind: str
    format: str | None
    width: int
    height: int
    mode: str | None = None
    metadata: tuple[str, ...] = ()
    markers: tuple[bytes, ...] = ()

    def __repr__(self) -> str:
        return (
            f"ImageCase(kind={self.kind!r}, format={self.format!r}, size={self.width}x{self.height}, "
            f"mode={self.mode!r}, metadata={self.metadata!r}, bytes={len(self.data)}, "
            f"head={self.data[:16]!r})"
        )


def claimed_format(data: bytes) -> str | None:
    """The raster format named by the magic bytes. A test oracle, written apart from the code."""
    if data[:8] == PNG_MAGIC:
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


# --------------------------------------------------------------------------- #
# Metadata builders
# --------------------------------------------------------------------------- #


def exif_block(marker: bytes) -> bytes:
    """An ``Exif\\0\\0`` block with the marker as ImageDescription and Artist."""
    exif = Image.Exif()
    exif[0x010E] = marker.decode("ascii")
    exif[0x013B] = marker.decode("ascii")
    return exif.tobytes()


def xmp_packet(marker: bytes) -> bytes:
    return (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
        b'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description>'
        + marker
        + b"</rdf:Description></rdf:RDF></x:xmpmeta>"
    )


def photoshop_iptc(marker: bytes) -> bytes:
    """An APP13 ``Photoshop 3.0`` payload with one IPTC resource (record 2:120, caption)."""
    record = b"\x1c\x02\x78" + len(marker).to_bytes(2, "big") + marker
    block = b"8BIM\x04\x04\x00\x00" + len(record).to_bytes(4, "big") + record
    if len(block) % 2:
        block += b"\x00"
    return b"Photoshop 3.0\x00" + block


def insert_png_chunk(data: bytes, chunk_type: bytes, payload: bytes) -> bytes:
    """Insert a well-formed chunk (correct length and CRC) right after ``IHDR``."""
    at = len(PNG_MAGIC) + 12 + int.from_bytes(data[8:12], "big")
    crc = zlib.crc32(chunk_type + payload).to_bytes(4, "big")
    chunk = len(payload).to_bytes(4, "big") + chunk_type + payload + crc
    return data[:at] + chunk + data[at:]


def insert_jpeg_segment(data: bytes, marker: int, payload: bytes) -> bytes:
    """Insert a well-formed marker segment right after ``SOI``."""
    segment = bytes((0xFF, marker)) + (len(payload) + 2).to_bytes(2, "big") + payload
    return data[:2] + segment + data[2:]


def encode(
    img: Image.Image,
    fmt: str,
    *,
    metadata: Mapping[str, bytes] | None = None,
    quality: int = 90,
    lossless: bool = False,
    transparency: int | None = None,
) -> bytes:
    """Encode ``img`` as ``fmt`` with the given metadata kinds, each holding its marker."""
    planted = dict(metadata or {})
    buf = io.BytesIO()
    if fmt == "png":
        info = PngInfo()
        png_kwargs: dict[str, object] = {"pnginfo": info}
        if (m := planted.get(META_TEXT)) is not None:
            info.add_text("Comment", m.decode("ascii"))
            info.add_text("Description", m.decode("ascii"), zip=True)
        if (m := planted.get(META_XMP)) is not None:
            info.add_itxt("XML:com.adobe.xmp", xmp_packet(m).decode("ascii"))
        if (m := planted.get(META_EXIF)) is not None:
            png_kwargs["exif"] = exif_block(m)
        if transparency is not None:
            png_kwargs["transparency"] = transparency
        img.save(buf, "PNG", **png_kwargs)
        data = buf.getvalue()
        if (m := planted.get(META_PRIVATE)) is not None:
            data = insert_png_chunk(data, b"prVt", m)
        return data
    if fmt == "jpeg":
        jpeg_kwargs: dict[str, object] = {"quality": quality}
        if (m := planted.get(META_EXIF)) is not None:
            jpeg_kwargs["exif"] = exif_block(m)
        if (m := planted.get(META_XMP)) is not None:
            jpeg_kwargs["xmp"] = xmp_packet(m)
        if (m := planted.get(META_COMMENT)) is not None:
            jpeg_kwargs["comment"] = m
        img.save(buf, "JPEG", **jpeg_kwargs)
        data = buf.getvalue()
        if (m := planted.get(META_IPTC)) is not None:
            data = insert_jpeg_segment(data, 0xED, photoshop_iptc(m))
        if (m := planted.get(META_PRIVATE)) is not None:
            data = insert_jpeg_segment(data, 0xEF, b"LUIM\x00" + m)
        return data
    if fmt == "webp":
        webp_kwargs: dict[str, object] = {"lossless": lossless, "quality": quality}
        if (m := planted.get(META_EXIF)) is not None:
            webp_kwargs["exif"] = exif_block(m)
        if (m := planted.get(META_XMP)) is not None:
            webp_kwargs["xmp"] = xmp_packet(m)
        img.save(buf, "WEBP", **webp_kwargs)
        return buf.getvalue()
    raise ValueError(f"unknown raster format {fmt!r}")


# --------------------------------------------------------------------------- #
# Strategies
# --------------------------------------------------------------------------- #


def _colour(bands: int) -> st.SearchStrategy[tuple[int, ...]]:
    return st.tuples(*([_CHANNEL] * bands))


@st.composite
def pil_images(draw: st.DrawFn, mode: str, max_side: int = 32) -> Image.Image:
    """A small image in ``mode`` (RGB, RGBA, L, LA or P): a fill plus a few single pixels."""
    width = draw(st.integers(min_value=1, max_value=max_side))
    height = draw(st.integers(min_value=1, max_value=max_side))
    points = st.tuples(st.integers(0, width - 1), st.integers(0, height - 1))
    if mode == "P":
        palette = draw(st.lists(_CHANNEL, min_size=6, max_size=6))
        img = Image.new("P", (width, height), 0)
        img.putpalette(palette + [0] * (768 - len(palette)))
        for x, y in draw(st.lists(points, max_size=4)):
            img.putpixel((x, y), 1)
        return img
    bands = _BANDS[mode]
    fill = draw(_colour(bands))
    img = Image.new(mode, (width, height), fill[0] if bands == 1 else fill)
    for (x, y), colour in draw(st.lists(st.tuples(points, _colour(bands)), max_size=4)):
        img.putpixel((x, y), colour[0] if bands == 1 else colour)
    return img


@st.composite
def valid_images(
    draw: st.DrawFn,
    formats: Sequence[str] = RASTER_FORMATS,
    with_metadata: bool = True,
    max_side: int = 32,
) -> ImageCase:
    """A single-frame PNG, JPEG or WebP file, optionally carrying planted metadata."""
    fmt = draw(st.sampled_from(tuple(formats)))
    mode = draw(st.sampled_from(MODES_BY_FORMAT[fmt]))
    img = draw(pil_images(mode, max_side))
    kinds = draw(st.lists(st.sampled_from(METADATA_BY_FORMAT[fmt]), unique=True)) if with_metadata else []
    planted = {kind: draw(markers) for kind in kinds}
    transparency = 0 if mode == "P" and draw(st.booleans()) else None
    data = encode(
        img,
        fmt,
        metadata=planted,
        quality=draw(st.sampled_from((50, 75, 90, 95))),
        lossless=draw(st.booleans()),
        transparency=transparency,
    )
    return ImageCase(
        data=data,
        kind=KIND_VALID,
        format=fmt,
        width=img.width,
        height=img.height,
        mode=mode,
        metadata=tuple(kinds),
        markers=tuple(planted.values()),
    )


@st.composite
def with_appended_payload(draw: st.DrawFn, base: st.SearchStrategy[ImageCase] | None = None) -> ImageCase:
    """A valid file followed by a payload and a planted marker."""
    case = draw(base if base is not None else valid_images())
    payload = draw(st.one_of(st.sampled_from(PAYLOADS), st.binary(min_size=1, max_size=64)))
    marker = draw(markers)
    return replace(case, data=case.data + payload + marker, kind=KIND_TRAILING, markers=(*case.markers, marker))


@st.composite
def truncated_images(draw: st.DrawFn, base: st.SearchStrategy[ImageCase] | None = None) -> ImageCase:
    """A valid file cut short at a random offset (at least one byte kept, at least one removed)."""
    case = draw(base if base is not None else valid_images())
    cut = draw(st.integers(min_value=1, max_value=len(case.data) - 1))
    data = case.data[:cut]
    return replace(
        case,
        data=data,
        kind=KIND_TRUNCATED,
        format=claimed_format(data),
        markers=tuple(m for m in case.markers if m in data),
    )


@st.composite
def animated_images(draw: st.DrawFn, kinds: Sequence[str] = ANIMATIONS, max_side: int = 24) -> ImageCase:
    """An APNG, animated WebP or multi-picture JPEG with 2-3 frames of different solid colours.

    The colours differ so the encoders cannot merge the frames into one.
    """
    which = draw(st.sampled_from(tuple(kinds)))
    width = draw(st.integers(min_value=1, max_value=max_side))
    height = draw(st.integers(min_value=1, max_value=max_side))
    colours = draw(st.lists(_colour(3), min_size=2, max_size=3, unique=True))
    frames = [Image.new("RGB", (width, height), colour) for colour in colours]
    buf = io.BytesIO()
    if which == "apng":
        frames[0].save(buf, "PNG", save_all=True, append_images=frames[1:], duration=100, loop=0)
        fmt = "png"
    elif which == "webp":
        frames[0].save(buf, "WEBP", save_all=True, append_images=frames[1:], duration=100, lossless=True)
        fmt = "webp"
    elif which == "mpo":
        frames[0].save(buf, "MPO", save_all=True, append_images=frames[1:])
        fmt = "jpeg"
    else:
        raise ValueError(f"unknown animation kind {which!r}")
    return ImageCase(data=buf.getvalue(), kind=KIND_ANIMATED, format=fmt, width=width, height=height, mode="RGB")


@st.composite
def foreign_files(draw: st.DrawFn) -> ImageCase:
    """Content that is not PNG, JPEG or WebP: documents, other raster formats, random bytes."""
    source = draw(st.sampled_from(("document", "pillow", "random")))
    if source == "document":
        data = draw(st.sampled_from(FOREIGN_DOCUMENTS))
    elif source == "pillow":
        img = draw(pil_images("RGB", max_side=16))
        buf = io.BytesIO()
        img.save(buf, draw(st.sampled_from(PILLOW_FOREIGN_FORMATS)))
        data = buf.getvalue()
    else:
        data = draw(st.binary(max_size=64).filter(lambda b: claimed_format(b) is None))
    return ImageCase(data=data, kind=KIND_FOREIGN, format=None, width=0, height=0)


def upload_files() -> st.SearchStrategy[ImageCase]:
    """Any uploaded file: valid (drawn twice as often), trailing, truncated, animated or foreign."""
    return st.one_of(
        valid_images(),
        valid_images(),
        with_appended_payload(),
        truncated_images(),
        animated_images(),
        foreign_files(),
    )


__all__ = [
    "ANIMATIONS",
    "FOREIGN_DOCUMENTS",
    "HAS_WEBP",
    "KIND_ANIMATED",
    "KIND_FOREIGN",
    "KIND_TRAILING",
    "KIND_TRUNCATED",
    "KIND_VALID",
    "METADATA_BY_FORMAT",
    "MODES_BY_FORMAT",
    "PAYLOADS",
    "PIL_NAMES",
    "RASTER_FORMATS",
    "ImageCase",
    "animated_images",
    "claimed_format",
    "encode",
    "exif_block",
    "foreign_files",
    "insert_jpeg_segment",
    "insert_png_chunk",
    "markers",
    "photoshop_iptc",
    "pil_images",
    "truncated_images",
    "upload_files",
    "valid_images",
    "with_appended_payload",
    "xmp_packet",
]
