"""Task 2.1: Brand_Asset inspection, sanitising, storage and GC selection (design Part C).

Example tests only. Properties 13 and 14 and the shared image generators are task 2.2
(``test_assets_property.py``, ``tests/fixtures/branding/images.py``). Every image is built in
memory with Pillow, so nothing depends on files in the repository.
"""

from __future__ import annotations

import io
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from PIL import Image, features
from PIL.PngImagePlugin import PngInfo

from ddi_ai.branding import assets as a
from ddi_ai.storage.files import LocalFileStorage

_PNG_HEADER_ONLY = b"\x89PNG\r\n\x1a\n"
HAS_WEBP = features.check("webp")
needs_webp = pytest.mark.skipif(not HAS_WEBP, reason="Pillow built without WebP")

KEY_RE = re.compile(r"^branding/assets/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.(png|jpg|webp)$")


def _img(size: tuple[int, int] = (16, 12), mode: str = "RGB", colour: Any = (40, 90, 200)) -> Image.Image:
    return Image.new(mode, size, colour)


def _encode(img: Image.Image, fmt: str, **kwargs: Any) -> bytes:
    buf = io.BytesIO()
    img.save(buf, fmt, **kwargs)
    return buf.getvalue()


def _png(**kwargs: Any) -> bytes:
    return _encode(_img(**kwargs), "PNG")


def _jpeg(**kwargs: Any) -> bytes:
    return _encode(_img(**kwargs), "JPEG", quality=95)


def _webp(**kwargs: Any) -> bytes:
    return _encode(_img(**kwargs), "WEBP", lossless=True)


def _reason(result: object) -> str:
    assert isinstance(result, a.AssetRejection), result
    return result.reason


# ------------------------------------------------------------------ inspect_image


@pytest.mark.parametrize(
    ("data", "fmt"),
    [(_png(), "png"), (_jpeg(), "jpeg"), pytest.param(None, "webp", marks=needs_webp)],
)
def test_accepts_single_frame_png_jpeg_webp(data: bytes | None, fmt: str) -> None:
    data = data if data is not None else _webp()
    facts = a.inspect_image(data)
    assert isinstance(facts, a.ImageFacts)
    assert (facts.format, facts.width, facts.height, facts.byte_size) == (fmt, 16, 12, len(data))
    assert facts.content_type == a.CONTENT_TYPES[fmt]


@pytest.mark.parametrize(
    "data",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>',
        b"<!doctype html><html><script>alert(1)</script></html>",
        b"GIF89a\x01\x00\x01\x00\x00\x00\x00;",
        b"",
    ],
)
def test_rejects_non_raster_formats_by_content(data: bytes) -> None:
    assert _reason(a.inspect_image(data)) == a.REASON_FORMAT


def test_size_limit_is_inclusive() -> None:
    data = _png(size=(64, 64))
    assert isinstance(a.inspect_image(data, max_bytes=len(data)), a.ImageFacts)
    assert _reason(a.inspect_image(data, max_bytes=len(data) - 1)) == a.REASON_TOO_LARGE


def test_default_size_limit_is_2_mib() -> None:
    assert a.DEFAULT_MAX_BYTES == 2_097_152
    assert _reason(a.inspect_image(_PNG_HEADER_ONLY + b"\0" * a.DEFAULT_MAX_BYTES)) == a.REASON_TOO_LARGE


@pytest.mark.parametrize("size", [(4097, 1), (1, 4097)])
def test_rejects_more_than_4096_px(size: tuple[int, int]) -> None:
    assert _reason(a.inspect_image(_png(size=size, mode="L", colour=0))) == a.REASON_DIMENSIONS


def test_accepts_4096_px() -> None:
    assert isinstance(a.inspect_image(_png(size=(4096, 1), mode="L", colour=0)), a.ImageFacts)


def test_rejects_apng() -> None:
    frames = [_img(colour=(255, 0, 0)), _img(colour=(0, 0, 255))]
    data = _encode(frames[0], "PNG", save_all=True, append_images=frames[1:], duration=100)
    assert _reason(a.inspect_image(data)) == a.REASON_ANIMATED


@needs_webp
def test_rejects_animated_webp() -> None:
    frames = [_img(colour=(255, 0, 0)), _img(colour=(0, 0, 255))]
    data = _encode(frames[0], "WEBP", save_all=True, append_images=frames[1:], duration=100, lossless=True)
    assert _reason(a.inspect_image(data)) == a.REASON_ANIMATED


@pytest.mark.parametrize(
    "build",
    [
        lambda: _png() + b"<script>alert(1)</script>",
        lambda: _jpeg() + b"PK\x03\x04payload",
        # A payload that itself ends in an EOI marker is still found.
        lambda: _jpeg() + b"<html>payload</html>\xff\xd9",
        pytest.param(lambda: _webp() + b"payload!", marks=needs_webp),
    ],
)
def test_rejects_trailing_data(build: Any) -> None:
    assert _reason(a.inspect_image(build())) == a.REASON_TRAILING


@pytest.mark.parametrize(
    "build",
    [
        lambda: _png(size=(64, 64))[:-20],
        lambda: _png()[:-12],  # IEND missing
        lambda: _jpeg(size=(64, 64))[: len(_jpeg(size=(64, 64))) // 2],
        lambda: _PNG_HEADER_ONLY + b"not a chunk",
    ],
)
def test_rejects_truncated_or_corrupt(build: Any) -> None:
    assert _reason(a.inspect_image(build())) == a.REASON_CORRUPT


def test_jpeg_with_eoi_bytes_inside_exif_is_not_trailing_data() -> None:
    # The EXIF APP1 segment carries its own FFD8...FFD9 bytes; the walk skips it by length.
    exif = Image.Exif()
    exif[0x927C] = b"\xff\xd8\xff\xd9 embedded"  # MakerNote, UNDEFINED type
    data = _encode(_img(size=(32, 32)), "JPEG", exif=exif.tobytes())
    assert b"\xff\xd8\xff\xd9 embedded" in data
    assert isinstance(a.inspect_image(data), a.ImageFacts)


def test_rejection_body_names_the_check_and_not_the_content() -> None:
    rejection = a.inspect_image(b"<svg>secret</svg>")
    assert isinstance(rejection, a.AssetRejection)
    assert rejection.status == 422
    assert rejection.body()["error"] == "asset_format"
    assert "secret" not in rejection.body()["message"]


# ----------------------------------------------------------------- sanitising


def test_jpeg_exif_is_removed() -> None:
    exif = Image.Exif()
    exif[0x010E] = "secret-description"
    exif[0x013B] = "secret-artist"
    data = _encode(_img(size=(20, 10)), "JPEG", exif=exif.tobytes(), quality=95)
    assert b"secret" in data

    out = a.sanitise(data)
    assert isinstance(out, a.SanitisedImage)
    assert b"secret" not in out.data
    with Image.open(io.BytesIO(out.data)) as img:
        assert img.format == "JPEG"
        assert img.size == (20, 10)
        assert len(img.getexif()) == 0
        assert "icc_profile" not in img.info


def test_png_text_chunks_are_removed_and_pixels_kept() -> None:
    src = Image.new("RGBA", (8, 6), (10, 20, 30, 0))
    src.putpixel((3, 2), (200, 100, 50, 128))
    info = PngInfo()
    info.add_text("Comment", "secret-comment")
    info.add_itxt("XML:com.adobe.xmp", "<x:xmpmeta>secret-xmp</x:xmpmeta>")
    data = _encode(src, "PNG", pnginfo=info)
    assert b"secret" in data

    out = a.sanitise(data)
    assert isinstance(out, a.SanitisedImage)
    assert b"secret" not in out.data
    assert out.facts.format == "png" and out.facts.has_alpha
    with Image.open(io.BytesIO(out.data)) as img:
        assert img.mode == "RGBA"
        assert img.tobytes() == src.tobytes()
        assert not getattr(img, "text", {})


def test_trailing_payload_never_reaches_output() -> None:
    assert isinstance(a.sanitise(_png() + b"EVIL"), a.AssetRejection)


@needs_webp
def test_webp_with_alpha_is_lossless() -> None:
    src = Image.new("RGBA", (9, 7), (1, 2, 3, 4))
    src.putpixel((0, 0), (250, 120, 30, 255))
    out = a.sanitise(_encode(src, "WEBP", lossless=True))
    assert isinstance(out, a.SanitisedImage)
    with Image.open(io.BytesIO(out.data)) as img:
        assert img.format == "WEBP"
        assert img.convert("RGBA").getpixel((0, 0)) == (250, 120, 30, 255)


def test_palette_png_with_transparency_keeps_alpha() -> None:
    src = Image.new("P", (4, 4), 0)
    src.putpalette([0, 0, 0, 255, 0, 0] + [0] * (254 * 3))
    src.putpixel((1, 1), 1)
    data = _encode(src, "PNG", transparency=0)
    out = a.sanitise(data)
    assert isinstance(out, a.SanitisedImage)
    with Image.open(io.BytesIO(out.data)) as img:
        assert img.mode == "RGBA"
        assert img.getpixel((0, 0))[3] == 0
        assert img.getpixel((1, 1)) == (255, 0, 0, 255)


def test_sixteen_bit_greyscale_is_scaled_not_clipped() -> None:
    src = Image.new("I;16", (2, 1))
    src.putpixel((0, 0), 0)
    src.putpixel((1, 0), 32768)
    out = a.sanitise(_encode(src, "PNG"))
    assert isinstance(out, a.SanitisedImage)
    with Image.open(io.BytesIO(out.data)) as img:
        assert img.convert("L").getpixel((1, 0)) == 128


def test_unknown_role_is_a_programming_error() -> None:
    with pytest.raises(ValueError):
        a.sanitise(_png(), role="favicon")


# ------------------------------------------------------- Logo representative colour


def test_opaque_logo_rep_colour_from_sampler() -> None:
    img = Image.new("RGB", (40, 20), (230, 140, 40))  # warm half
    img.paste((40, 80, 210), (20, 0, 40, 20))  # cool half
    out = a.sanitise(_encode(img, "PNG"), role="logo")
    assert isinstance(out, a.SanitisedImage)
    assert out.opaque is True
    assert out.rep_color is not None and re.fullmatch(r"#[0-9a-f]{6}", out.rep_color)
    r, _g, b = (int(out.rep_color[i : i + 2], 16) for i in (1, 3, 5))
    assert b > r


def test_logo_rep_colour_falls_back_to_mean_border() -> None:
    out = a.sanitise(_png(size=(10, 10), colour=(128, 128, 128)), role="logo")
    assert isinstance(out, a.SanitisedImage)
    assert out.rep_color == "#808080"
    assert out.opaque is True


def test_transparent_logo_is_not_opaque() -> None:
    img = Image.new("RGBA", (30, 30), (0, 0, 0, 0))
    img.paste((40, 80, 210, 255), (10, 10, 20, 20))
    out = a.sanitise(_encode(img, "PNG"), role="logo")
    assert isinstance(out, a.SanitisedImage)
    assert out.opaque is False


def test_non_logo_roles_have_no_rep_colour() -> None:
    out = a.sanitise(_png(), role="hero_art")
    assert isinstance(out, a.SanitisedImage)
    assert out.rep_color is None and out.opaque is False


def test_mean_border_colour_of_one_pixel() -> None:
    assert a.mean_border_colour(Image.new("RGB", (1, 1), (1, 2, 3))) == "#010203"


def test_mean_border_colour_flattens_transparency_over_white() -> None:
    assert a.mean_border_colour(Image.new("RGBA", (5, 5), (0, 0, 0, 0))) == "#ffffff"


# ------------------------------------------------------------------- storage


def test_store_asset_writes_sanitised_file_under_random_key(tmp_path: Any) -> None:
    storage = LocalFileStorage(tmp_path)
    stored = a.store_asset(storage, _jpeg(size=(30, 20)), "brand_mark")
    assert KEY_RE.fullmatch(stored.storage_key)
    assert stored.storage_key == f"branding/assets/{stored.id}.jpg"
    assert stored.content_type == "image/jpeg"
    assert (stored.width, stored.height) == (30, 20)
    body = storage.read_bytes(stored.storage_key)
    assert stored.byte_size == len(body)
    assert isinstance(a.inspect_image(body), a.ImageFacts)


def test_store_asset_ids_are_unique(tmp_path: Any) -> None:
    storage = LocalFileStorage(tmp_path)
    ids = {a.store_asset(storage, _png(), "hero_art").id for _ in range(5)}
    assert len(ids) == 5


def test_rejected_upload_stores_nothing(tmp_path: Any) -> None:
    storage = LocalFileStorage(tmp_path)
    with pytest.raises(a.AssetRejected) as info:
        a.store_asset(storage, _png() + b"payload", "logo")
    assert info.value.reason == a.REASON_TRAILING
    assert storage.list("branding") == []


def test_staged_upload_deletes_file_when_commit_fails(tmp_path: Any) -> None:
    storage = LocalFileStorage(tmp_path)
    with pytest.raises(RuntimeError):
        with a.staged_upload(storage, _png(), "logo") as asset:
            assert storage.exists(asset.storage_key)
            raise RuntimeError("transaction failed")
    assert storage.list("branding") == []


def test_staged_upload_keeps_file_on_success(tmp_path: Any) -> None:
    storage = LocalFileStorage(tmp_path)
    with a.staged_upload(storage, _png(), "logo") as asset:
        pass
    assert storage.list("branding") == [asset.storage_key]
    assert asset.rep_color is not None


class _FailingStorage(LocalFileStorage):
    """Writes the file, then fails, like a disk that fills up after the write starts."""

    def save(self, key: str, data: Any) -> str:
        super().save(key, data)
        raise OSError("disk full")


def test_storage_failure_keeps_no_file(tmp_path: Any) -> None:
    storage = _FailingStorage(tmp_path)
    with pytest.raises(a.AssetStorageError):
        a.store_asset(storage, _png(), "logo")
    assert storage.list("branding") == []


@pytest.mark.parametrize("bad", ["../etc/passwd", "not-a-uuid", "", "a" * 100])
def test_storage_key_only_accepts_uuids(bad: str) -> None:
    with pytest.raises(ValueError):
        a.storage_key(bad, "png")


def test_read_capped_stops_after_limit_plus_one() -> None:
    assert len(a.read_capped(io.BytesIO(b"x" * 1000), max_bytes=10)) == 11
    assert a.read_capped(io.BytesIO(b"abc"), max_bytes=10) == b"abc"


# ------------------------------------------------------------- GC selection

NOW = datetime(2027, 1, 15, 12, 0, tzinfo=UTC)


def _record(age: timedelta, owner: str = "org") -> a.BrandAssetRecord:
    asset_id = str(uuid.uuid4())
    return a.BrandAssetRecord(
        id=asset_id,
        owner_kind=owner,  # type: ignore[arg-type]
        owner_user_id=str(uuid.uuid4()) if owner == "user" else None,
        role="logo",
        format="png",
        storage_key=a.storage_key(asset_id, "png"),
        created_at=NOW - age,
        rep_color="#123456",
    )


def test_referenced_asset_ids_reads_asset_fields_only() -> None:
    a_id, b_id = str(uuid.uuid4()), str(uuid.uuid4())
    values = [
        {"logo": {"asset_id": a_id.upper()}, "product_name": {"asset_id": str(uuid.uuid4())}},
        {"hero_art": {"asset_id": b_id}, "brand_mark": {"asset_id": "not-a-uuid"}},
        None,
        {"brand_mark": "loose string"},
    ]
    assert a.referenced_asset_ids(values) == {a_id, b_id}


def test_select_unreferenced_respects_references_and_age() -> None:
    old_ref = _record(timedelta(hours=5))
    old_free = _record(timedelta(hours=5), owner="user")
    young_free = _record(timedelta(minutes=30))
    exactly_min_age = _record(timedelta(minutes=60))
    chosen = a.select_unreferenced(
        [old_ref, old_free, young_free, exactly_min_age], {old_ref.id}, now=NOW, min_age=timedelta(hours=1)
    )
    assert chosen == [old_free]


class _MemoryGcSource:
    def __init__(self, rows: list[a.BrandAssetRecord], values: list[dict[str, Any]]) -> None:
        self.rows = {row.id: row for row in rows}
        self.values = values

    async def asset_rows(self) -> list[a.BrandAssetRecord]:
        return list(self.rows.values())

    async def stored_branding_values(self) -> list[dict[str, Any]]:
        return self.values

    async def delete_asset_row(self, asset_id: str, *, before_delete: Any = None) -> bool:
        if asset_id not in self.rows:
            return False
        if before_delete is not None:
            before_delete()
        del self.rows[asset_id]
        return True


async def test_gc_unreferenced_deletes_file_then_row(tmp_path: Any) -> None:
    storage = LocalFileStorage(tmp_path)
    keep, drop = _record(timedelta(hours=3)), _record(timedelta(hours=3))
    for row in (keep, drop):
        storage.save(row.storage_key, _png())
    source = _MemoryGcSource([keep, drop], [{"logo": {"asset_id": keep.id}}])

    report = await a.gc_unreferenced(source, storage, now=NOW)

    assert (report.selected, report.deleted_files, report.deleted_rows, report.failed) == (1, 1, 1, ())
    assert storage.exists(keep.storage_key) and not storage.exists(drop.storage_key)
    assert set(source.rows) == {keep.id}


async def test_gc_never_touches_keys_outside_branding_assets(tmp_path: Any) -> None:
    storage = LocalFileStorage(tmp_path)
    storage.save("courses/x/video.mp4", b"video")
    rogue = a.BrandAssetRecord(
        id=str(uuid.uuid4()),
        owner_kind="org",
        owner_user_id=None,
        role="hero_art",
        format="png",
        storage_key="courses/x/video.mp4",
        created_at=NOW - timedelta(days=2),
    )
    report = await a.gc_unreferenced(_MemoryGcSource([rogue], []), storage, now=NOW)
    assert report.failed == (rogue.id,)
    assert storage.exists("courses/x/video.mp4")
