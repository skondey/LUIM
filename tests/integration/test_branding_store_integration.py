"""``SqlBrandingStore`` and the branding privacy coverage on PostgreSQL (luim task 5.8).

Runs on the session's migrated throwaway database (``migrated_db_url``); skipped when Postgres
is unreachable. ``org_branding`` is one shared row, so the Org tests read its current version
first and put the values back afterwards.

* Concurrent writes with the same expected version save exactly one; every other writer gets
  :class:`BrandingVersionConflict` with the new version, and only the winner's Audit_Log entry
  is appended (Req 22.12, 24.7, 24.11).
* A forced Audit_Log append failure rolls back the whole write: the Org row, the new
  Brand_Asset row and the Audit_Log entry written before the failure (Req 24.11).
* The export's ``branding.json`` holds the user's override, Brand_Asset rows and files, and
  account deletion removes them while Org assets the user uploaded stay without the user's id
  (Req 24.12).
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select

from ddi_ai.branding.assets import BrandAssetRecord
from ddi_ai.branding.store import BrandingVersionConflict, SqlBrandingStore
from ddi_ai.branding.validate import ASSET_REF_KEY
from ddi_ai.db.tables import AuditHead
from ddi_ai.privacy.deletion import SqlAccountData
from ddi_ai.security.audit import AuditEntry, AuditLog
from ddi_ai.storage.files import LocalFileStorage
from tests.integration.luim_sql import export_files, json_file, make_envelope, new_user
from tests.integration.sql_auth import delete_users, make_engine, make_sessionmaker

pytestmark = pytest.mark.integration

WRITERS = 12
GATHER_TIMEOUT_S = 60
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"luim-test-image" * 4


@pytest_asyncio.fixture
async def sessionmaker(migrated_db_url: str) -> AsyncIterator[Any]:
    # NullPool: every concurrent call gets its own connection.
    engine = make_engine(migrated_db_url, pooled=False)
    try:
        yield make_sessionmaker(engine)
    finally:
        await engine.dispose()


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


async def audit_seq(sessionmaker: Any) -> int:
    head = AuditHead.__table__
    async with sessionmaker() as session:
        return int((await session.execute(select(head.c.seq))).scalar_one())


async def gather(*calls: Any) -> list[Any]:
    async with asyncio.timeout(GATHER_TIMEOUT_S):
        return await asyncio.gather(*calls, return_exceptions=True)


def split(results: list[Any]) -> tuple[list[int], list[BrandingVersionConflict]]:
    unexpected = [r for r in results if isinstance(r, BaseException) and not isinstance(r, BrandingVersionConflict)]
    assert not unexpected, unexpected
    return [r for r in results if isinstance(r, int)], [r for r in results if isinstance(r, BrandingVersionConflict)]


async def test_concurrent_same_version_override_writes_save_exactly_one(sessionmaker: Any) -> None:
    """**Validates: Requirements 24.7**"""
    store = SqlBrandingStore(sessionmaker)
    uid = await new_user(sessionmaker, make_envelope())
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
        await delete_users(sessionmaker, [uid])


async def test_concurrent_same_version_org_writes_save_exactly_one_with_one_audit_entry(sessionmaker: Any) -> None:
    """**Validates: Requirements 24.7, 24.11**"""
    store = SqlBrandingStore(sessionmaker)
    start = await store.org()
    seq_before = await audit_seq(sessionmaker)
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
        assert (org.version, dict(org.values), org.locked_fields) == (
            start.version + 1,
            {"tagline": f"org-{winner}"},
            ("tagline",),
        )
        assert await audit_seq(sessionmaker) == seq_before + 1  # the winner's entry only
    finally:
        current = await store.org()
        await store.save_org(
            expected_version=current.version,
            values=dict(start.values),
            locked_fields=list(start.locked_fields),
            actor_id=None,
        )


class FailingAuditLog:
    """The real :class:`AuditLog`: the entry is inserted in the write's transaction, then this raises."""

    def __init__(self) -> None:
        self.inner = AuditLog()
        self.appended = 0

    async def append(self, session: Any, entry: AuditEntry) -> Any:
        await self.inner.append(session, entry)
        self.appended += 1
        raise RuntimeError("forced audit append failure")


async def test_a_failing_audit_append_rolls_back_the_whole_org_write(sessionmaker: Any) -> None:
    """**Validates: Requirements 24.11**"""
    plain = SqlBrandingStore(sessionmaker)
    audit_log = FailingAuditLog()
    failing = SqlBrandingStore(sessionmaker, audit_log=audit_log)
    before = await plain.org()
    seq_before = await audit_seq(sessionmaker)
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

    assert audit_log.appended == 1  # the INSERT ran before the failure
    after = await plain.org()
    assert (after.version, dict(after.values), after.locked_fields) == (
        before.version,
        dict(before.values),
        before.locked_fields,
    )
    assert await plain.asset(asset.id) is None
    assert await audit_seq(sessionmaker) == seq_before


async def test_export_and_deletion_cover_the_override_and_the_users_assets(sessionmaker: Any, tmp_path: Any) -> None:
    """**Validates: Requirements 24.12** (export and deletion of the new branding data)."""
    envelope = make_envelope()
    store = SqlBrandingStore(sessionmaker)
    storage = LocalFileStorage(tmp_path / "files")
    uid = await new_user(sessionmaker, envelope)
    other = await new_user(sessionmaker, envelope)
    mine, theirs, org_asset = asset_record(uid), asset_record(other), asset_record(None, uploaded_by=uid)
    org_start = await store.org()
    try:
        for asset in (mine, theirs, org_asset):
            storage.save(asset.storage_key, PNG_BYTES)
        values = {"tagline": "Mine", "logo": {ASSET_REF_KEY: mine.id}}
        assert await store.save_override(uid, expected_version=0, values=values, new_asset=mine) == 1
        await store.save_override(
            other, expected_version=0, values={"tagline": "Theirs", "logo": {ASSET_REF_KEY: theirs.id}}, new_asset=theirs
        )
        # The user also uploads an Org asset as an Admin and is the last Org editor.
        await store.save_org(
            expected_version=org_start.version,
            values=dict(org_start.values),
            locked_fields=list(org_start.locked_fields),
            actor_id=str(uid),
            new_asset=org_asset,
        )

        files = await export_files(sessionmaker, envelope, uid, brand_assets=storage)
        branding = json_file(files, "branding.json")
        assert branding["override"]["values"] == values
        assert branding["override"]["version"] == 1
        assert [(a["id"], a["role"], a["included"]) for a in branding["assets"]] == [(mine.id, "logo", True)]
        assert files[branding["assets"][0]["file"]] == PNG_BYTES
        assert not any(theirs.id in name or org_asset.id in name for name in files)
        assert "branding.json" in json_file(files, "manifest.json")["files"]

        accounts = SqlAccountData(envelope, sessionmaker)
        media = await accounts.media(uid)
        assert mine.storage_key in media.file_keys
        assert theirs.storage_key not in media.file_keys and org_asset.storage_key not in media.file_keys
        counts = await accounts.delete_rows(uid, keep_request_id=uuid.uuid4())
        assert (counts["user_branding_override"], counts["brand_assets"]) == (1, 1)

        assert (await store.override(uid)).version == 0  # no row left
        assert await store.asset(mine.id) is None
        kept = await store.asset(org_asset.id)
        assert kept is not None and kept.uploaded_by is None
        assert (await store.org()).updated_by is None
        # Nothing of anyone else changed.
        assert dict((await store.override(other)).values) == {"tagline": "Theirs", "logo": {ASSET_REF_KEY: theirs.id}}
        assert await store.asset(theirs.id) is not None
    finally:
        await delete_users(sessionmaker, [uid, other])
        await store.delete_asset_row(org_asset.id)  # unreferenced: the GC delete applies
