"""Task 3.1: branding tables and the in-memory branding store (design Part A, C; Req 21.9, 22.12, 23.8, 24.7).

Example tests of :class:`InMemoryBrandingStore` and the table definitions. The stateful
properties (3, 4, 7, 8) are task 3.3; the PostgreSQL store is exercised against a real
database in ``tests/branding/test_store_integration.py`` (task 5.8, ``integration``).
"""

from __future__ import annotations

import asyncio
import io
import unicodedata
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from PIL import Image
from sqlalchemy import CheckConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from ddi_ai.branding import assets as a
from ddi_ai.branding.store import (
    BrandAssetUnavailable,
    BrandingStore,
    BrandingVersionConflict,
    InMemoryBrandingStore,
    asset_record,
    check_asset_record,
)
from ddi_ai.db import tables
from ddi_ai.db.base import Base
from ddi_ai.security.audit import AuditEntry, InMemoryAuditStore
from ddi_ai.storage.files import LocalFileStorage

NOW = datetime(2027, 1, 20, 10, 0, tzinfo=UTC)
ADMIN = str(uuid.uuid4())
USER = str(uuid.uuid4())
OTHER = str(uuid.uuid4())


def _entry(action: str = "branding.org.changed") -> AuditEntry:
    return AuditEntry(action=action, outcome="success", actor_id=ADMIN, details={"changes": []}, ts=NOW)


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 6), (40, 90, 200)).save(buf, "PNG")
    return buf.getvalue()


def _row(role: str = "brand_mark", owner: str | None = None, age: timedelta = timedelta(hours=3)) -> a.BrandAssetRecord:
    asset_id = str(uuid.uuid4())
    return a.BrandAssetRecord(
        id=asset_id,
        owner_kind="user" if owner else "org",
        owner_user_id=owner,
        role=role,
        format="png",
        storage_key=a.storage_key(asset_id, "png"),
        created_at=NOW - age,
        sha256="0" * 64,
        rep_color="#123456" if role == "logo" else None,
        uploaded_by=owner or ADMIN,
    )


@pytest.fixture
def audit() -> InMemoryAuditStore:
    return InMemoryAuditStore()


@pytest.fixture
def store(audit: InMemoryAuditStore) -> InMemoryBrandingStore:
    return InMemoryBrandingStore(audit=audit.append, clock=lambda: NOW)


# ------------------------------------------------------------------ tables


def test_branding_tables_are_registered_with_the_design_constraints() -> None:
    org = Base.metadata.tables["org_branding"]
    override = Base.metadata.tables["user_branding_override"]
    assets = Base.metadata.tables["brand_assets"]

    assert set(org.c.keys()) == {"id", "values", "locked_fields", "version", "updated_by", "updated_at"}
    assert set(override.c.keys()) == {"user_id", "values", "version", "updated_at"}
    assert [c.name for c in override.primary_key] == ["user_id"]
    assert {c.name for c in assets.c} >= {
        "id", "owner_kind", "owner_user_id", "uploaded_by", "role", "format", "rep_color", "opaque",
        "width", "height", "byte_size", "sha256", "storage_key", "created_at",
    }

    def checks(table: Any) -> set[str]:
        """Short CHECK names (``single_row``), whether or not the naming convention was applied yet."""
        prefix = f"ck_{table.name}_"
        names = {str(c.name) for c in table.constraints if isinstance(c, CheckConstraint)}
        return {n[len(prefix):] if n.startswith(prefix) else n for n in names}

    assert checks(org) >= {"single_row", "locked_fields_array", "version_non_negative"}
    assert checks(override) >= {"version_non_negative"}
    assert checks(assets) >= {
        "owner_kind", "role", "format", "rep_color", "logo_rep_color", "owner_user", "width", "height",
        "byte_size_positive",
    }
    fks = {(fk.parent.table.name, fk.parent.name): fk.ondelete for fk in
           [*org.foreign_keys, *override.foreign_keys, *assets.foreign_keys]}
    assert fks == {
        ("org_branding", "updated_by"): "SET NULL",
        ("user_branding_override", "user_id"): "CASCADE",
        ("brand_assets", "owner_user_id"): "CASCADE",
        ("brand_assets", "uploaded_by"): "SET NULL",
    }
    assert assets.c.storage_key.unique and assets.c.owner_user_id.index and assets.c.created_at.index


def test_table_value_sets_match_the_branding_modules() -> None:
    assert tables.BRAND_ASSET_ROLES == a.ROLES
    assert tables.BRAND_ASSET_FORMATS == a.FORMATS


def test_values_column_is_quoted_in_postgres_ddl() -> None:
    for name in ("org_branding", "user_branding_override"):
        ddl = str(CreateTable(Base.metadata.tables[name]).compile(dialect=postgresql.dialect()))
        assert '"values" JSONB' in ddl, ddl


# ------------------------------------------------------------------ protocol and Org_Branding


def test_in_memory_store_satisfies_the_protocol(store: InMemoryBrandingStore) -> None:
    assert isinstance(store, BrandingStore)


async def test_org_row_starts_seeded_and_writes_bump_the_version(store: InMemoryBrandingStore) -> None:
    org = await store.org()
    assert (dict(org.values), org.locked_fields, org.version) == ({}, (), 0)

    name = unicodedata.normalize("NFC", "Cafe\u0301 Academy")
    values = {"product_name": name, "tagline": "", "hero_features": ("One", "Two"), "accent": "#e0b84f"}
    assert await store.save_org(
        expected_version=0, values=values, locked_fields=["product_name"], actor_id=ADMIN, audit=[_entry()]
    ) == 1

    org = await store.org()
    # Round trip: same stored fields, the empty string kept as set, lists as lists, order kept.
    assert dict(org.values) == {"product_name": name, "tagline": "", "hero_features": ["One", "Two"],
                                "accent": "#e0b84f"}
    assert org.locked_fields == ("product_name",)
    assert (org.version, org.updated_by, org.updated_at) == (1, ADMIN, NOW)
    assert org.as_org().locked_fields == ("product_name",)

    assert await store.save_org(expected_version=1, values={}, locked_fields=[], actor_id=ADMIN) == 2
    assert (await store.org()).version == 2


async def test_reads_return_copies(store: InMemoryBrandingStore) -> None:
    await store.save_org(expected_version=0, values={"hero_features": ["A"]}, locked_fields=[], actor_id=ADMIN)
    first = await store.org()
    first.values["hero_features"].append("B")  # type: ignore[index]
    assert (await store.org()).values["hero_features"] == ["A"]


async def test_stale_org_version_conflicts_and_changes_nothing(
    store: InMemoryBrandingStore, audit: InMemoryAuditStore
) -> None:
    await store.save_org(expected_version=0, values={"tagline": "One"}, locked_fields=[], actor_id=ADMIN)
    with pytest.raises(BrandingVersionConflict) as err:
        await store.save_org(
            expected_version=0, values={"tagline": "Two"}, locked_fields=[], actor_id=ADMIN, audit=[_entry()]
        )
    assert err.value.current_version == 1
    org = await store.org()
    assert (dict(org.values), org.version) == ({"tagline": "One"}, 1)
    assert audit.records == []


async def test_concurrent_writes_with_the_same_version_save_exactly_one(store: InMemoryBrandingStore) -> None:
    results = await asyncio.gather(
        *(
            store.save_org(expected_version=0, values={"tagline": f"T{i}"}, locked_fields=[], actor_id=ADMIN)
            for i in range(5)
        ),
        return_exceptions=True,
    )
    saved = [r for r in results if isinstance(r, int)]
    conflicts = [r for r in results if isinstance(r, BrandingVersionConflict)]
    assert saved == [1] and len(conflicts) == 4
    assert all(c.current_version == 1 for c in conflicts)
    assert (await store.org()).version == 1


async def test_audit_failure_saves_nothing(store: InMemoryBrandingStore, audit: InMemoryAuditStore) -> None:
    audit.unavailable = True
    new = _row("logo")
    with pytest.raises(Exception, match="unavailable"):
        await store.save_org(
            expected_version=0,
            values={"logo": {"asset_id": new.id}},
            locked_fields=[],
            actor_id=ADMIN,
            new_asset=new,
            audit=[_entry()],
        )
    assert (await store.org()).version == 0
    assert await store.asset(new.id) is None


async def test_audited_write_without_a_sink_is_refused() -> None:
    bare = InMemoryBrandingStore()
    with pytest.raises(RuntimeError):
        await bare.save_org(expected_version=0, values={}, locked_fields=[], actor_id=ADMIN, audit=[_entry()])
    assert (await bare.org()).version == 0


@pytest.mark.parametrize("bad", [-1, True, 1.0, "1"])
async def test_expected_version_must_be_a_whole_number(store: InMemoryBrandingStore, bad: Any) -> None:
    with pytest.raises(ValueError):
        await store.save_org(expected_version=bad, values={}, locked_fields=[], actor_id=ADMIN)


async def test_values_must_be_json_data(store: InMemoryBrandingStore) -> None:
    with pytest.raises(ValueError):
        await store.save_org(expected_version=0, values={"x": float("nan")}, locked_fields=[], actor_id=ADMIN)
    with pytest.raises(ValueError):
        await store.save_org(expected_version=0, values={"x": object()}, locked_fields=[], actor_id=ADMIN)
    assert (await store.org()).version == 0


# ------------------------------------------------------------------ assets in writes


async def test_upload_inserts_the_asset_with_the_write(tmp_path: Any, store: InMemoryBrandingStore) -> None:
    stored = a.store_asset(LocalFileStorage(tmp_path), _png(), "logo")
    row = asset_record(stored, owner_kind="org", owner_user_id=None, uploaded_by=ADMIN, created_at=NOW)
    await store.save_org(
        expected_version=0,
        values={"logo": {"asset_id": stored.id.upper()}},
        locked_fields=[],
        actor_id=ADMIN,
        new_asset=row,
        audit=[_entry("branding.org.asset_uploaded")],
    )
    saved = await store.asset(stored.id)
    assert saved == row and saved.rep_color == stored.rep_color and saved.info().owner_kind == "org"
    # Asset ids are stored in canonical (lower-case) form.
    assert (await store.org()).values["logo"] == {"asset_id": stored.id}
    assert await store.assets([stored.id, "nope", str(uuid.uuid4())]) == {stored.id: row}


async def test_reference_to_a_missing_asset_saves_nothing(store: InMemoryBrandingStore) -> None:
    missing = str(uuid.uuid4())
    with pytest.raises(BrandAssetUnavailable) as err:
        await store.save_override(USER, expected_version=0, values={"brand_mark": {"asset_id": missing}})
    assert err.value.fields == ("brand_mark",) and err.value.asset_ids == (missing,)
    assert (await store.override(USER)).version == 0


async def test_new_asset_must_belong_to_the_target(store: InMemoryBrandingStore) -> None:
    with pytest.raises(ValueError):
        await store.save_org(expected_version=0, values={}, locked_fields=[], actor_id=ADMIN, new_asset=_row(owner=USER))
    with pytest.raises(ValueError):
        await store.save_override(USER, expected_version=0, values={}, new_asset=_row(owner=OTHER))
    with pytest.raises(ValueError):
        await store.save_override(USER, expected_version=0, values={}, new_asset=_row())


@pytest.mark.parametrize(
    "change",
    [
        {"role": "logo", "rep_color": None},
        {"role": "hero_art", "rep_color": "#123456"},
        {"rep_color": "#ABCDEF", "role": "logo"},
        {"owner_kind": "user", "owner_user_id": None},
        {"owner_kind": "org", "owner_user_id": USER},
        {"format": "gif"},
        {"width": 4097},
        {"byte_size": 0},
        {"storage_key": "courses/x.png"},
        {"created_at": datetime(2027, 1, 1)},
    ],
)
def test_asset_rows_follow_the_table_checks(change: dict[str, Any]) -> None:
    from dataclasses import replace

    with pytest.raises(ValueError):
        check_asset_record(replace(_row(), **change))


# ------------------------------------------------------------------ overrides


async def test_override_first_write_and_compare_and_set(store: InMemoryBrandingStore) -> None:
    assert (await store.override(USER)).version == 0
    with pytest.raises(BrandingVersionConflict) as err:
        await store.save_override(USER, expected_version=1, values={"accent": "#ffcc00"})
    assert err.value.current_version == 0

    assert await store.save_override(USER, expected_version=0, values={"accent": "#ffcc00"}) == 1
    with pytest.raises(BrandingVersionConflict):
        await store.save_override(USER, expected_version=0, values={"accent": "#000000"})
    record = await store.override(uuid.UUID(USER))
    assert (dict(record.values), record.version, record.updated_at) == ({"accent": "#ffcc00"}, 1, NOW)
    # Other users and the Org_Branding are untouched.
    assert (await store.override(OTHER)).version == 0
    assert (await store.org()).version == 0


async def test_user_reset_is_an_empty_write_with_a_new_version(store: InMemoryBrandingStore) -> None:
    await store.save_override(USER, expected_version=0, values={"accent": "#ffcc00"})
    assert await store.save_override(USER, expected_version=1, values={}) == 2
    assert dict((await store.override(USER)).values) == {}


async def test_admin_clear_bumps_the_version_and_is_audited(
    store: InMemoryBrandingStore, audit: InMemoryAuditStore
) -> None:
    await store.save_override(USER, expected_version=0, values={"accent": "#ffcc00"})
    reset = AuditEntry(action="branding.override.admin_reset", outcome="success", actor_id=ADMIN,
                       target_id=USER, ts=NOW)
    assert await store.clear_override(USER, audit=[reset]) == 2
    assert dict((await store.override(USER)).values) == {}
    # A client still holding version 1 can no longer write.
    with pytest.raises(BrandingVersionConflict):
        await store.save_override(USER, expected_version=1, values={"accent": "#000000"})
    # No row: nothing to clear, the entry is still written.
    assert await store.clear_override(OTHER, audit=[reset]) == 0
    assert [r.action for r in audit.records] == ["branding.override.admin_reset"] * 2


async def test_override_needs_a_platform_account_id(store: InMemoryBrandingStore) -> None:
    with pytest.raises(ValueError):
        await store.override("dev-user")
    with pytest.raises(ValueError):
        await store.save_override("dev-user", expected_version=0, values={})


# ------------------------------------------------------------------ garbage collection source


async def test_gc_source_lists_references_and_rechecks_before_delete(store: InMemoryBrandingStore) -> None:
    used, free = _row("brand_mark", owner=USER), _row("hero_art", owner=USER)
    await store.save_override(USER, expected_version=0, values={"brand_mark": {"asset_id": used.id}}, new_asset=used)
    await store.save_override(USER, expected_version=1, values={"brand_mark": {"asset_id": used.id}}, new_asset=free)

    assert {r.id for r in await store.asset_rows()} == {used.id, free.id}
    assert await store.stored_branding_values() == [{"brand_mark": {"asset_id": used.id}}]
    assert a.referenced_asset_ids(await store.stored_branding_values()) == {used.id}

    assert await store.delete_asset_row(used.id) is False  # still referenced
    assert await store.delete_asset_row("not-a-uuid") is False
    assert await store.delete_asset_row(free.id) is True
    assert await store.delete_asset_row(free.id) is False  # already gone
    assert {r.id for r in await store.asset_rows()} == {used.id}


async def test_gc_job_runs_over_the_store(tmp_path: Any, store: InMemoryBrandingStore) -> None:
    storage = LocalFileStorage(tmp_path)
    kept, dropped = _row("hero_art"), _row("brand_mark")
    for row in (kept, dropped):
        storage.save(row.storage_key, _png())
    await store.save_org(expected_version=0, values={}, locked_fields=[], actor_id=ADMIN, new_asset=dropped)
    await store.save_org(
        expected_version=1, values={"hero_art": {"asset_id": kept.id}}, locked_fields=[], actor_id=ADMIN,
        new_asset=kept,
    )

    report = await a.gc_unreferenced(store, storage, now=NOW)

    assert (report.selected, report.deleted_files, report.deleted_rows, report.failed) == (1, 1, 1, ())
    assert storage.exists(kept.storage_key) and not storage.exists(dropped.storage_key)
    assert [r.id for r in await store.asset_rows()] == [kept.id]
