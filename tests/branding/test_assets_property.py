"""Task 2.2: Brand_Asset properties 13 and 14 (design Part C, Correctness Properties).

- Property 13 (upload acceptance and sanitising) runs over the files of
  ``tests/fixtures/branding/images.py``: valid PNG, JPEG and WebP files with planted EXIF, XMP,
  IPTC, text and private chunks; the same files with appended payloads or cut short; APNG,
  animated WebP and multi-picture JPEG files; and SVG, HTML and other non-raster content. Each
  file is paired with a random file name, declared type, role and byte and pixel limits. The
  expected outcome is computed from what the generator built, never by asking the code.
- Property 14 (asset garbage collection selection) runs over random ``brand_assets`` rows and
  stored Org_Branding and override values, through both ``select_unreferenced`` and the
  ``gc_unreferenced`` job.

Every image is built in memory. WebP cases are left out when Pillow lacks WebP.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import re
import tempfile
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from PIL import Image

from ddi_ai.branding import assets as a
from ddi_ai.branding.fields import ASSET_FIELDS
from ddi_ai.branding.validate import ASSET_REF_KEY
from ddi_ai.storage.files import LocalFileStorage
from tests.fixtures.branding.images import (
    KIND_ANIMATED,
    KIND_FOREIGN,
    KIND_TRAILING,
    KIND_TRUNCATED,
    PIL_NAMES,
    ImageCase,
    upload_files,
)

SLOW = [HealthCheck.too_slow, HealthCheck.data_too_large, HealthCheck.filter_too_much]

# Written out here rather than read from the module, so a wrong mapping in the code fails.
CONTENT_TYPES = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp"}
EXTENSIONS = {"png": "png", "jpeg": "jpg", "webp": "webp"}
KEY_RE = re.compile(
    r"^branding/assets/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\.(png|jpg|webp)$"
)
# Image.info keys under which Pillow exposes metadata it read from a file.
METADATA_INFO_KEYS = (
    "exif",
    "xmp",
    "XML:com.adobe.xmp",
    "icc_profile",
    "comment",
    "photoshop",
    "Comment",
    "Description",
)

FILE_NAMES = (
    "logo.png",
    "logo.svg",
    "brand-mark.webp",
    "hero.JPG",
    "evil.svg.png",
    "index.html.png",
    "../../etc/passwd",
    "C:\\Windows\\win.ini",
    "",
)
DECLARED_TYPES = (
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/svg+xml",
    "text/html",
    "application/octet-stream",
    "",
)


# --------------------------------------------------------------------------- #
# Property 13
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Upload:
    """One upload attempt: the file, what the client claims about it, and the configured limits."""

    case: ImageCase
    file_name: str
    declared_type: str
    role: str
    max_bytes: int
    max_px: int


@st.composite
def uploads(draw: st.DrawFn) -> Upload:
    case = draw(upload_files())
    size = len(case.data)
    max_bytes = draw(
        st.one_of(
            st.just(a.DEFAULT_MAX_BYTES),
            st.just(a.DEFAULT_MAX_BYTES),
            st.integers(min_value=size, max_value=size + 64),  # the limit is inclusive
            st.integers(min_value=0, max_value=max(size - 1, 0)),
        )
    )
    max_px = a.DEFAULT_MAX_PX
    side = max(case.width, case.height)
    # Truncated files may fail before or after the header is read, so their pixel limit stays at
    # the default; every other file with a size gets limits on both sides of its larger side.
    if case.kind != KIND_TRUNCATED and side > 0:
        options = [st.just(a.DEFAULT_MAX_PX), st.integers(min_value=side, max_value=a.DEFAULT_MAX_PX)]
        if side > 1:
            options.append(st.integers(min_value=1, max_value=side - 1))
        max_px = draw(st.one_of(*options))
    return Upload(
        case=case,
        file_name=draw(st.sampled_from(FILE_NAMES)),
        declared_type=draw(st.sampled_from(DECLARED_TYPES)),
        role=draw(st.sampled_from(a.ROLES)),
        max_bytes=max_bytes,
        max_px=max_px,
    )


def expected_reason(case: ImageCase, max_bytes: int, max_px: int) -> str | None:
    """The first failing check in the design's order, from what the generator built."""
    if len(case.data) > max_bytes:
        return a.REASON_TOO_LARGE
    if case.kind == KIND_FOREIGN:
        return a.REASON_FORMAT
    if case.kind == KIND_TRUNCATED:
        # Cut inside the magic bytes the content names no format; otherwise it is incomplete.
        return a.REASON_FORMAT if case.format is None else a.REASON_CORRUPT
    if max(case.width, case.height) > max_px:
        return a.REASON_DIMENSIONS
    if case.kind == KIND_ANIMATED:
        return a.REASON_ANIMATED
    if case.kind == KIND_TRAILING:
        return a.REASON_TRAILING
    return None


class _CommitFailed(Exception):
    """The database transaction after the file write failed."""


def _assert_clean_stored_file(up: Upload, stored: a.StoredAsset, body: bytes) -> None:
    case = up.case
    assert case.format is not None
    fmt = case.format

    # Stored under a random id that holds no name, uploader or time.
    assert KEY_RE.fullmatch(stored.storage_key), stored.storage_key
    assert stored.storage_key == f"branding/assets/{stored.id}.{EXTENSIONS[fmt]}"
    assert uuid.UUID(stored.id).version == 4
    if up.file_name:
        assert up.file_name not in stored.storage_key

    # Same format and size, served with the matching content type.
    assert stored.format == fmt
    assert stored.content_type == CONTENT_TYPES[fmt]
    assert (stored.width, stored.height) == (case.width, case.height)
    assert stored.byte_size == len(body)
    assert stored.sha256 == hashlib.sha256(body).hexdigest()
    record = a.BrandAssetRecord(
        id=stored.id,
        owner_kind="org",
        owner_user_id=None,
        role=stored.role,
        format=stored.format,
        storage_key=stored.storage_key,
        created_at=datetime.now(UTC),
    )
    assert record.content_type == CONTENT_TYPES[fmt]
    assert (stored.rep_color is not None) == (up.role == "logo")

    # No planted byte survives, and the stored file passes the same checks.
    for marker in case.markers:
        assert marker not in body, marker
    facts = a.inspect_image(body, max_px=up.max_px)
    assert isinstance(facts, a.ImageFacts), facts
    assert (facts.format, facts.width, facts.height) == (fmt, case.width, case.height)

    # Re-encoded without EXIF, XMP, IPTC, ICC or text metadata.
    with Image.open(io.BytesIO(body)) as img:
        img.load()
        assert img.format == PIL_NAMES[fmt]
        assert img.size == (case.width, case.height)
        assert getattr(img, "n_frames", 1) == 1
        assert len(img.getexif()) == 0
        for key in METADATA_INFO_KEYS:
            assert not img.info.get(key), key
        assert not getattr(img, "text", None)


# Feature: luim-rebrand-and-custom-branding, Property 13: Upload acceptance and sanitising
@settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
@given(up=uploads())
def test_property_13_upload_acceptance_and_sanitising(up: Upload) -> None:
    """**Validates: Requirements 23.1, 23.2, 23.3, 23.4, 23.10, 33.9**"""
    case = up.case
    assert all(m in case.data for m in case.markers)  # the generator planted what it says
    expected = expected_reason(case, up.max_bytes, up.max_px)
    limits = {"max_bytes": up.max_bytes, "max_px": up.max_px}

    # Accepted if and only if the content is a single-frame PNG, JPEG or WebP within the limits
    # with nothing after the image data. Name and declared type play no part.
    facts = a.inspect_image(case.data, **limits)
    if expected is None:
        assert isinstance(facts, a.ImageFacts), (facts, case)
        assert (facts.format, facts.width, facts.height, facts.byte_size) == (
            case.format,
            case.width,
            case.height,
            len(case.data),
        )
        assert facts.content_type == CONTENT_TYPES[facts.format]
    else:
        assert isinstance(facts, a.AssetRejection), (facts, case)
        assert facts.reason == expected, (facts.reason, expected, case)
        assert facts.status == 422
        assert facts.body()["error"] == expected

    with tempfile.TemporaryDirectory() as root:
        storage = LocalFileStorage(root)

        if expected is not None:
            # A rejected upload stores nothing, through either upload helper.
            with pytest.raises(a.AssetRejected) as info:
                a.store_asset(storage, case.data, up.role, **limits)
            assert info.value.reason == expected
            with pytest.raises(a.AssetRejected):
                with a.staged_upload(storage, case.data, up.role, **limits):
                    pytest.fail("a rejected upload reached the commit step")
            assert storage.list() == []
            return

        stored = a.store_asset(storage, case.data, up.role, **limits)
        assert storage.list() == [stored.storage_key]
        _assert_clean_stored_file(up, stored, storage.read_bytes(stored.storage_key))

        # A failed commit after the write keeps no file; the same bytes get a fresh id.
        with pytest.raises(_CommitFailed):
            with a.staged_upload(storage, case.data, up.role, **limits) as staged:
                assert staged.id != stored.id
                assert storage.exists(staged.storage_key)
                raise _CommitFailed
        assert storage.list() == [stored.storage_key]


# --------------------------------------------------------------------------- #
# Property 14
# --------------------------------------------------------------------------- #

NOW = datetime(2027, 1, 15, 12, 0, tzinfo=UTC)
TEXT_FIELDS = ("product_name", "tagline")  # non-asset fields; an id stored there is no reference


@dataclass(frozen=True)
class GcWorld:
    rows: list[a.BrandAssetRecord]
    values: list[dict[str, Any] | None]  # Org_Branding (or None) then User_Branding_Overrides
    referenced: frozenset[str]  # canonical ids named by an asset field of some stored value
    min_age: timedelta


uuids = st.uuids(version=4).map(str)


@st.composite
def gc_worlds(draw: st.DrawFn) -> GcWorld:
    min_age = timedelta(seconds=draw(st.integers(min_value=0, max_value=6 * 3600)))
    ids = draw(st.lists(uuids, max_size=8, unique=True))
    rows = []
    for asset_id in ids:
        age = draw(
            st.one_of(
                st.just(min_age),  # exactly the minimum age is not older than it
                st.just(min_age + timedelta(microseconds=1)),
                st.integers(min_value=0, max_value=12 * 3600).map(lambda s: timedelta(seconds=s)),
            )
        )
        owner = draw(st.sampled_from(("org", "user")))
        fmt = draw(st.sampled_from(a.FORMATS))
        rows.append(
            a.BrandAssetRecord(
                id=asset_id,
                owner_kind=owner,
                owner_user_id=draw(uuids) if owner == "user" else None,
                role=draw(st.sampled_from(a.ROLES)),
                format=fmt,
                storage_key=a.storage_key(asset_id, fmt),
                created_at=NOW - age,
            )
        )

    flags = draw(st.lists(st.sampled_from(("ref", "decoy", "none")), min_size=len(ids), max_size=len(ids)))
    to_reference = [i for i, flag in zip(ids, flags) if flag == "ref"]
    decoys = [i for i, flag in zip(ids, flags) if flag == "decoy"]
    phantoms = draw(st.lists(uuids, max_size=2))  # references to assets that have no row

    # st.builds(dict) gives a fresh dict per example (st.just({}) would share one).
    org: dict[str, Any] | None = draw(st.one_of(st.none(), st.builds(dict)))
    overrides: list[dict[str, Any]] = [{} for _ in range(draw(st.integers(min_value=0, max_value=3)))]
    containers: list[dict[str, Any]] = ([org] if org is not None else []) + overrides

    def place(name: str, value: Any) -> None:
        target = containers[draw(st.integers(0, len(containers) - 1))] if containers else None
        if target is None or name in target:
            target = {}
            overrides.append(target)
            containers.append(target)
        target[name] = value

    for asset_id in to_reference + phantoms:
        ref = asset_id.upper() if draw(st.booleans()) else asset_id
        place(draw(st.sampled_from(ASSET_FIELDS)), {ASSET_REF_KEY: ref})
    for asset_id in decoys:
        place(draw(st.sampled_from(TEXT_FIELDS)), asset_id)

    return GcWorld(
        rows=rows,
        values=[org, *overrides],
        referenced=frozenset(to_reference + phantoms),
        min_age=min_age,
    )


class _MemoryGcSource:
    """An in-memory branding store for the GC job (the SQL store is task 3.1)."""

    def __init__(self, rows: Iterable[a.BrandAssetRecord], values: list[Any], referenced: frozenset[str]) -> None:
        self.rows = {row.id: row for row in rows}
        self.values = values
        self.referenced = referenced

    async def asset_rows(self) -> list[a.BrandAssetRecord]:
        return list(self.rows.values())

    async def stored_branding_values(self) -> list[Mapping[str, Any]]:
        return self.values

    async def delete_asset_row(self, asset_id: str, *, before_delete: Any = None) -> bool:
        if asset_id in self.referenced or asset_id not in self.rows:  # the store re-checks under its lock
            return False
        if before_delete is not None:
            before_delete()  # the file goes first, inside the store's transaction
        del self.rows[asset_id]
        return True


# Feature: luim-rebrand-and-custom-branding, Property 14: Asset garbage collection selection
@settings(max_examples=100, deadline=None, suppress_health_check=SLOW)
@given(world=gc_worlds())
def test_property_14_asset_garbage_collection_selection(world: GcWorld) -> None:
    """**Validates: Requirements 23.7**"""
    referenced = a.referenced_asset_ids(world.values)
    assert referenced == world.referenced

    expected = [
        row for row in world.rows if row.id not in world.referenced and NOW - row.created_at > world.min_age
    ]
    assert a.select_unreferenced(world.rows, referenced, now=NOW, min_age=world.min_age) == expected

    deleted = {row.id for row in expected}
    kept = [row for row in world.rows if row.id not in deleted]
    with tempfile.TemporaryDirectory() as root:
        storage = LocalFileStorage(root)
        for row in world.rows:
            storage.save(row.storage_key, b"asset")
        source = _MemoryGcSource(world.rows, world.values, world.referenced)

        report = asyncio.run(a.gc_unreferenced(source, storage, now=NOW, min_age=world.min_age))

        assert report == a.GcReport(len(expected), len(expected), len(expected), ())
        assert set(source.rows) == {row.id for row in kept}
        assert storage.list() == sorted(row.storage_key for row in kept)
        # A referenced asset is never deleted, whatever its age.
        for row in world.rows:
            if row.id in world.referenced:
                assert row.id in source.rows and storage.exists(row.storage_key)
