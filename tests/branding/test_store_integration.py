"""``SqlBrandingStore`` and the branding privacy coverage on PostgreSQL (luim task 5.8).

Runs on a throwaway database migrated to head (``migrated_store_db_url``, tests/conftest.py) and
skips when Postgres is unreachable. The Org_Branding row is shared, so the Org tests read its
version first and put its values back afterwards.

* Concurrent writes with the same expected version save exactly one. Every other writer gets
  :class:`BrandingVersionConflict` with the new version, and only the winner's Audit_Log entry is
  appended (Req 24.7).
* A forced Audit_Log append failure rolls back the whole write: the Org or override row, the new
  Brand_Asset row and the audit entry written before the failure (Req 24.11).
* The export's ``branding.json`` holds the user's override and Brand_Asset rows and files.
  Account deletion removes them, while Org assets the user uploaded stay without the user's id
  (Req 24.12).
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import text

from ddi_ai.branding.assets import BrandAssetRecord
from ddi_ai.branding.store import BrandingVersionConflict, SqlBrandingStore
from ddi_ai.branding.validate import ASSET_REF_KEY
from ddi_ai.privacy.deletion import SqlAccountData
from ddi_ai.security.audit import AuditEntry, AuditLog
from ddi_ai.storage.files import LocalFileStorage
from tests.integration.luim_sql import export_files, json_file, make_envelope, new_user, run, store_sessionmaker
from tests.integration.sql_auth import delete_users

pytestmark = pytest.mark.integration

WRITERS = 12
GATHER_TIMEOUT_S = 60
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"luim-test-image" * 4


class FailingAuditLog:
    """The real :class:`AuditLog`: the entry is inserted in the write's transaction, then the append raises."""

    def __init__(self) -> None:
        self.inner = AuditLog()
        self.appended = 0

    async def append(self, session: Any, entry: AuditEntry) -> Any:
        await self.inner.append(session, entry)
        self.appended += 1
        raise RuntimeError("forced audit append failure")


def asset_record(owner: uuid.UUID | None, *, uploaded_by: uuid.UUID | None = None) -> BrandAssetRecord:
    asset_id = str(uuid.uuid4())
    return BrandAssetRecord(
        id=asset_id,
        owner_kind="user" if owner is not None else "org",
        owner_user_id=str(owner) if owner is not None else None,
        role="logo",
        format="png",
        storage_key=f"branding/assets/{asset_id}.png",
        created_at=datetime.now(UTC),
        width=16,
        height=16,
        byte_size=len(PNG_BYTES),
        sha256=hashlib.sha256(PNG_BYTES).hexdigest(),
        rep_color="#112233",
        opaque=True,
        uploaded_by=str(uploaded_by or owner) if (uploaded_by or owner) else None,
    )


def org_entry() -> AuditEntry:
    return AuditEntry(action="branding.org_updated", outcome="success", details={"fields": ["tagline"]})


def override_entry() -> AuditEntry:
    return AuditEntry(action="branding.override_updated", outcome="success", details={"fields": ["tagline"]})


async def audit_rows(sessionmaker: Any) -> int:
    async with sessionmaker() as session:
        return int((await session.execute(text("SELECT count(*) FROM audit_log"))).scalar_one())


async def gather(*calls: Any) -> list[Any]:
    async with asyncio.timeout(GATHER_TIMEOUT_S):
        return await asyncio.gather(*calls, return_exceptions=True)


def split(results: list[Any]) -> tuple[list[int], list[BrandingVersionConflict]]:
    unexpected = [r for r in results if isinstance(r, BaseException) and not isinstance(r, BrandingVersionConflict)]
    assert not unexpected, unexpected
    return [r for r in results if isinstance(r, int)], [r for r in results if isinstance(r, BrandingVersionConflict)]


# --------------------------------------------------------------------------- #
# Compare-and-set
# --------------------------------------------------------------------------- #


def test_concurrent_same_version_override_writes_save_exactly_one(migrated_store_db_url: str) -> None:
    """**Validates: Requirements 24.7**"""
    run(_override_race(migrated_store_db_url))


async def _override_race(db_url: str) -> None:
    async with store_sessionmaker(db_url) as sm:
        store = SqlBrandingStore(sm)
        uid = await new_user(sm, make_envelope())
        try:
            # Version 0: no row yet, so every writer also races on the first INSERT.
            for expected in (0, 1):
                results = await gather(
                    *(
                        store.save_override(uid, expected_version=expected, values={"tagline": f"v{expected}-{i}"})
                        for i in range(WRITERS)
                    )
                )
                saved, conflicts = split(results)
                assert saved == [expected + 1]
                assert len(conflicts) == WRITERS - 1
                assert {c.current_version for c in conflicts} == {expected + 1}
                winner = next(i for i, r in enumerate(results) if isinstance(r, int))
                row = await store.override(uid)
                assert (row.version, dict(row.values)) == (expected + 1, {"tagline": f"v{expected}-{winner}"})
        finally:
            await delete_users(sm, [uid])


def test_concurrent_same_version_org_writes_save_exactly_one_and_audit_once(migrated_store_db_url: str) -> None:
    """**Validates: Requirements 24.7**"""
    run(_org_race(migrated_store_db_url))


async def _org_race(db_url: str) -> None:
    async with store_sessionmaker(db_url) as sm:
        store = SqlBrandingStore(sm)
        start = await store.org()
        audits_before = await audit_rows(sm)
        try:
            results = await gather(
                *(
                    store.save_org(
                        expected_version=start.version,
                        values={"tagline": f"org-{i}"},
                        locked_fields=["tagline"],
                        actor_id=None,
                        audit=[org_entry()],
                    )
                    for i in range(WRITERS)
                )
            )
            saved, conflicts = split(results)
            assert saved == [start.version + 1]
            assert {c.current_version for c in conflicts} == {start.version + 1}
            winner = next(i for i, r in enumerate(results) if isinstance(r, int))
            org = await store.org()
            assert (org.version, dict(org.values), tuple(org.locked_fields)) == (
                start.version + 1,
                {"tagline": f"org-{winner}"},
                ("tagline",),
            )
            assert await audit_rows(sm) == audits_before + 1  # the winner's entry only
        finally:
            current = await store.org()
            await store.save_org(
                expected_version=current.version,
                values=dict(start.values),
                locked_fields=list(start.locked_fields),
                actor_id=None,
            )


# --------------------------------------------------------------------------- #
# Same transaction: a failed audit append saves nothing
# --------------------------------------------------------------------------- #


def test_a_failing_audit_append_rolls_back_the_org_write_and_its_asset(migrated_store_db_url: str) -> None:
    """**Validates: Requirements 24.11**"""
    run(_org_audit_rollback(migrated_store_db_url))


async def _org_audit_rollback(db_url: str) -> None:
    async with store_sessionmaker(db_url) as sm:
        plain = SqlBrandingStore(sm)
        failing = SqlBrandingStore(sm, audit_log=FailingAuditLog())
        before = await plain.org()
        audits_before = await audit_rows(sm)
        asset = asset_record(None)

        with pytest.raises(RuntimeError, match="forced audit append failure"):
            await failing.save_org(
                expected_version=before.version,
                values={**before.values, "tagline": "never saved", "logo": {ASSET_REF_KEY: asset.id}},
                locked_fields=["tagline"],
                actor_id=None,
                new_asset=asset,
                audit=[org_entry()],
            )

        after = await plain.org()
        assert (after.version, dict(after.values), tuple(after.locked_fields)) == (
            before.version,
            dict(before.values),
            tuple(before.locked_fields),
        )
        assert await plain.asset(asset.id) is None
        assert await audit_rows(sm) == audits_before


def test_a_failing_audit_append_rolls_back_the_override_write_and_its_asset(migrated_store_db_url: str) -> None:
    """**Validates: Requirements 24.11**"""
    run(_override_audit_rollback(migrated_store_db_url))


async def _override_audit_rollback(db_url: str) -> None:
    async with store_sessionmaker(db_url) as sm:
        uid = await new_user(sm, make_envelope())
        plain = SqlBrandingStore(sm)
        failing = SqlBrandingStore(sm, audit_log=FailingAuditLog())
        asset = asset_record(uid)
        audits_before = await audit_rows(sm)
        try:
            with pytest.raises(RuntimeError, match="forced audit append failure"):
                await failing.save_override(
                    uid,
                    expected_version=0,
                    values={"tagline": "never saved", "logo": {ASSET_REF_KEY: asset.id}},
                    new_asset=asset,
                    audit=[override_entry()],
                )

            row = await plain.override(uid)
            assert (row.version, dict(row.values)) == (0, {})  # no override row was created
            assert await plain.asset(asset.id) is None
            assert await audit_rows(sm) == audits_before
        finally:
            await delete_users(sm, [uid])


# --------------------------------------------------------------------------- #
# Export and deletion
# --------------------------------------------------------------------------- #


def test_export_and_deletion_cover_the_override_and_the_users_assets(
    migrated_store_db_url: str, tmp_path: Any
) -> None:
    """**Validates: Requirements 24.12**"""
    run(_export_and_deletion(migrated_store_db_url, tmp_path))


async def _export_and_deletion(db_url: str, tmp_path: Any) -> None:
    async with store_sessionmaker(db_url) as sm:
        envelope = make_envelope()
        store = SqlBrandingStore(sm)
        storage = LocalFileStorage(tmp_path / "files")
        uid = await new_user(sm, envelope)
        other = await new_user(sm, envelope)
        mine, theirs = asset_record(uid), asset_record(other)
        org_asset = asset_record(None, uploaded_by=uid)
        org_start = await store.org()
        try:
            for asset in (mine, theirs, org_asset):
                storage.save(asset.storage_key, PNG_BYTES)
            values = {"tagline": "Mine", "logo": {ASSET_REF_KEY: mine.id}}
            assert await store.save_override(uid, expected_version=0, values=values, new_asset=mine) == 1
            await store.save_override(
                other,
                expected_version=0,
                values={"tagline": "Theirs", "logo": {ASSET_REF_KEY: theirs.id}},
                new_asset=theirs,
            )
            # The user also uploads an Org asset as an Admin and is the last Org editor.
            await store.save_org(
                expected_version=org_start.version,
                values=dict(org_start.values),
                locked_fields=list(org_start.locked_fields),
                actor_id=str(uid),
                new_asset=org_asset,
            )

            files = await export_files(sm, envelope, uid, brand_assets=storage)
            branding = json_file(files, "branding.json")
            assert branding["override"]["values"] == values
            assert branding["override"]["version"] == 1
            assert [(a["id"], a["role"], a["included"]) for a in branding["assets"]] == [(mine.id, "logo", True)]
            assert files[branding["assets"][0]["file"]] == PNG_BYTES
            assert not any(theirs.id in name or org_asset.id in name for name in files)
            assert "branding.json" in json_file(files, "manifest.json")["files"]

            accounts = SqlAccountData(envelope, sm)
            media = await accounts.media(uid)
            assert mine.storage_key in media.file_keys
            assert theirs.storage_key not in media.file_keys
            assert org_asset.storage_key not in media.file_keys
            counts = await accounts.delete_rows(uid, keep_request_id=uuid.uuid4())
            assert (counts["user_branding_override"], counts["brand_assets"]) == (1, 1)

            assert (await store.override(uid)).version == 0  # no row left
            assert await store.asset(mine.id) is None
            kept = await store.asset(org_asset.id)
            assert kept is not None and kept.uploaded_by is None
            assert (await store.org()).updated_by is None
            # Nothing of the other user changed.
            other_row = await store.override(other)
            assert dict(other_row.values) == {"tagline": "Theirs", "logo": {ASSET_REF_KEY: theirs.id}}
            assert await store.asset(theirs.id) is not None
        finally:
            await delete_users(sm, [uid, other])
            await store.delete_asset_row(org_asset.id)  # unreferenced now: the GC delete applies
