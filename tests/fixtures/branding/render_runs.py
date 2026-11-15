"""Shared helpers for the render tests (task 9.5; design Part G; Requirements 27.1-27.13, 33.8).

The helpers write Org_Branding and User_Branding_Override state into an in-memory branding store
with real Brand_Asset rows (``store_asset`` and ``asset_record``), capture Render_Branding_Snapshots
through ``capture_with_store``, and build the Brand_Kit a run renders with from the Default_Branding
of a test tree. Images are synthetic Logos from ``tests/fixtures/branding/logos.py``. Nothing here
reads ``design/luim/assets/logo.png`` or writes into ``discovery/`` or ``assets/brand/``: every
output goes under the directory the caller passes.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from ddi_ai.brand.kit import BrandKit, load_brand_kit
from ddi_ai.branding.assets import store_asset
from ddi_ai.branding.build_kit import KIT_FILE, build_outputs, write_outputs
from ddi_ai.branding.defaults import DefaultBranding
from ddi_ai.branding.render import capture_with_store
from ddi_ai.branding.resolve import OrgBranding
from ddi_ai.branding.store import BrandingStore, asset_record
from ddi_ai.storage.files import LocalFileStorage

# The user who owns the override images (the same id as tests/branding/strategies.py USER_ID).
OWNER_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def base_kit(default: DefaultBranding, root: Path) -> BrandKit:
    """The Brand_Kit that ``build_kit`` writes for ``default``, written under ``root`` and loaded from there."""
    write_outputs(root, build_outputs(default=default))
    return load_brand_kit(root / KIT_FILE, root=root)


def _now() -> datetime:
    return datetime.now(UTC)


async def _write_org_async(
    store: BrandingStore,
    storage: LocalFileStorage,
    values: Mapping[str, Any],
    images: Mapping[str, bytes],
    locks: tuple[str, ...],
) -> int:
    current = (await store.org()).version
    so_far: dict[str, Any] = dict(values)
    for name, data in images.items():
        stored = store_asset(storage, data, name)
        so_far[name] = {"asset_id": stored.id}
        record = asset_record(
            stored, owner_kind="org", owner_user_id=None, uploaded_by=None, created_at=_now()
        )
        current = await store.save_org(
            expected_version=current,
            values=dict(so_far),
            locked_fields=list(locks),
            actor_id=None,
            new_asset=record,
        )
    if not images:
        current = await store.save_org(
            expected_version=current, values=dict(so_far), locked_fields=list(locks), actor_id=None
        )
    return current


def write_org(
    store: BrandingStore,
    storage: LocalFileStorage,
    values: Mapping[str, Any] | None = None,
    *,
    images: Mapping[str, bytes] | None = None,
    locks: tuple[str, ...] = (),
) -> int:
    """Save Org_Branding: the text values, each image as a stored Brand_Asset. Returns the new version.

    Each image is saved in its own write because a write adds one asset row. The values replace
    the stored values as a whole, as the service does.
    """
    return asyncio.run(_write_org_async(store, storage, dict(values or {}), dict(images or {}), tuple(locks)))


def write_override(
    store: BrandingStore,
    storage: LocalFileStorage,
    user_id: str,
    values: Mapping[str, Any] | None = None,
    *,
    images: Mapping[str, bytes] | None = None,
) -> int:
    """Save a User_Branding_Override for ``user_id``: text values and user-owned images."""

    async def job() -> int:
        current = (await store.override(user_id)).version
        so_far: dict[str, Any] = dict(values or {})
        for name, data in (images or {}).items():
            stored = store_asset(storage, data, name)
            so_far[name] = {"asset_id": stored.id}
            record = asset_record(
                stored, owner_kind="user", owner_user_id=user_id, uploaded_by=user_id, created_at=_now()
            )
            current = await store.save_override(
                user_id, expected_version=current, values=dict(so_far), new_asset=record
            )
        if not images:
            current = await store.save_override(user_id, expected_version=current, values=dict(so_far))
        return current

    return asyncio.run(job())


def stored_image_bytes(store: BrandingStore, storage: LocalFileStorage, values: Mapping[str, Any], name: str) -> bytes:
    """The bytes of the Brand_Asset that ``values[name]`` references, as they are in storage."""
    asset_id = values[name]["asset_id"]
    record = asyncio.run(store.asset(asset_id))
    assert record is not None, f"no Brand_Asset row for {name}"
    return storage.read_bytes(record.storage_key)


def stored_org(store: BrandingStore) -> OrgBranding:
    """The stored Org_Branding as a resolution input: stored values (with asset references) and locks."""
    return asyncio.run(store.org()).as_org()


def capture(run_id: str | UUID, store: BrandingStore, storage: LocalFileStorage, default: DefaultBranding) -> dict[str, Any]:
    """Capture a Render_Branding_Snapshot with the given store and storage (Req 27.1)."""
    return asyncio.run(capture_with_store(run_id, store=store, storage=storage, default=default))


__all__ = [
    "OWNER_ID",
    "base_kit",
    "capture",
    "stored_image_bytes",
    "stored_org",
    "write_org",
    "write_override",
]
