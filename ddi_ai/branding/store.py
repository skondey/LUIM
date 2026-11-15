"""Branding persistence: Org_Branding, User_Branding_Override and Brand_Asset rows (design Part A, C).

Tables (``ddi_ai.db.tables``, migration 0012): ``org_branding`` (one row, id 1),
``user_branding_override`` (one row per user) and ``brand_assets``.

Compare-and-set (Req 22.12, 23.8, 24.7)
    Every write names the version it was based on. No row lock is held while the
    Branding_Service validates; the write itself is one short transaction built around
    ``UPDATE ... SET ..., version = version + 1 WHERE <key> AND version = :expected RETURNING
    version``. Zero rows means the stored version moved on: :class:`BrandingVersionConflict`
    carries the current version and nothing is saved. When the expected version is 0 the
    row may not exist yet, so the write first runs ``INSERT ... ON CONFLICT DO NOTHING``
    (version 0, no field set) and then the same UPDATE. Two concurrent writes with the same
    version therefore save exactly one: the second UPDATE waits for the first one's row lock,
    re-reads the row and no longer matches ``version = :expected``.

Same transaction
    A write may carry a new ``brand_assets`` row (upload step 8) and Audit_Log entries
    (Org changes, Req 24.5, 24.11). Both go into the transaction of the compare-and-set, so a
    failed audit append, a version conflict or a missing asset rolls back all of it.

Asset references and garbage collection (Req 23.7)
    Before a write commits, every Brand_Asset its values reference is read ``FOR SHARE``; a
    missing row raises :class:`BrandAssetUnavailable`. :meth:`SqlBrandingStore.delete_asset_row`
    (the GC job's delete) locks the asset row ``FOR UPDATE``, re-checks that no stored value
    references it and only then deletes the file (``before_delete``) and the row. Whichever
    transaction takes the asset lock first wins: either the write sees the asset gone and
    fails, or the GC sees the new reference and keeps the row and its file. A dangling
    reference cannot be committed, and a referenced asset never loses its file.

Versions only grow: a user reset stores an empty override with ``version + 1``, and an Admin
reset of another user's override (:meth:`clear_override`) does the same without a version
check, so a client holding an old version can never match again after a reset.

:class:`InMemoryBrandingStore` has the same semantics for tests and DB-less development. Its
values go through a JSON round trip, as JSONB does, so lists come back as lists and
non-JSON values are refused in both stores.
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import uuid
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from ddi_ai.branding.assets import (
    FORMATS,
    ROLES,
    STORAGE_PREFIX,
    AssetGcSource,
    BrandAssetRecord,
    StoredAsset,
    parse_asset_id,
)
from ddi_ai.branding.fields import ASSET_FIELDS
from ddi_ai.branding.resolve import OrgBranding
from ddi_ai.branding.validate import ASSET_REF_KEY
from ddi_ai.security.audit import AuditEntry

ORG_ROW_ID = 1  # ddi_ai.db.tables.ORG_BRANDING_ROW_ID

AuditSink = Callable[[AuditEntry], Awaitable[object]]
Clock = Callable[[], datetime]

_REP_COLOR_RE = re.compile(r"^#[0-9a-f]{6}$")
_MAX_PX = 4096  # ddi_ai.db.tables.BRAND_ASSET_MAX_PX


def _utc_now() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- #
# Records and errors
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class OrgBrandingRecord:
    """The stored Org_Branding row. Version 0 with no field set is the seeded row."""

    values: Mapping[str, Any] = field(default_factory=dict)
    locked_fields: tuple[str, ...] = ()
    version: int = 0
    updated_by: str | None = None
    updated_at: datetime | None = None

    def as_org(self) -> OrgBranding:
        """The resolution input (:class:`ddi_ai.branding.resolve.OrgBranding`), as a copy."""
        return OrgBranding(copy.deepcopy(dict(self.values)), tuple(self.locked_fields))


@dataclass(frozen=True, slots=True)
class OverrideRecord:
    """A user's stored User_Branding_Override. ``version`` is 0 when no row exists."""

    user_id: str
    values: Mapping[str, Any] = field(default_factory=dict)
    version: int = 0
    updated_at: datetime | None = None


class BrandingStoreError(Exception):
    """Base class for branding store refusals."""


class BrandingVersionConflict(BrandingStoreError):
    """The write's expected version is not the stored one; nothing was saved (409)."""

    def __init__(self, current_version: int) -> None:
        super().__init__(f"version conflict (current version {current_version})")
        self.current_version = int(current_version)


class BrandAssetUnavailable(BrandingStoreError):
    """A referenced Brand_Asset row does not exist (any more); nothing was saved (422)."""

    def __init__(self, fields: Sequence[str], asset_ids: Sequence[str]) -> None:
        super().__init__("referenced Brand_Asset is not available: " + ", ".join(fields))
        self.fields = tuple(fields)
        self.asset_ids = tuple(asset_ids)


# --------------------------------------------------------------------------- #
# Protocol
# --------------------------------------------------------------------------- #


@runtime_checkable
class BrandingStore(AssetGcSource, Protocol):
    """Persistence used by the Branding_Service and the asset GC job.

    Writes return the new version. ``values`` replace the stored values as a whole (the
    service merges a partial submission into the stored values before calling). ``audit``
    entries are appended in the same transaction; any failure saves nothing.
    """

    async def org(self) -> OrgBrandingRecord: ...

    async def save_org(
        self,
        *,
        expected_version: int,
        values: Mapping[str, Any],
        locked_fields: Sequence[str],
        actor_id: str | None,
        new_asset: BrandAssetRecord | None = None,
        audit: Sequence[AuditEntry] = (),
    ) -> int: ...

    async def override(self, user_id: object) -> OverrideRecord: ...

    async def save_override(
        self,
        user_id: object,
        *,
        expected_version: int,
        values: Mapping[str, Any],
        new_asset: BrandAssetRecord | None = None,
        audit: Sequence[AuditEntry] = (),
    ) -> int: ...

    async def clear_override(self, user_id: object, *, audit: Sequence[AuditEntry] = ()) -> int: ...

    async def asset(self, asset_id: object) -> BrandAssetRecord | None: ...

    async def assets(self, asset_ids: Iterable[object]) -> dict[str, BrandAssetRecord]: ...


# --------------------------------------------------------------------------- #
# Shared checks
# --------------------------------------------------------------------------- #


def _user_key(user_id: object) -> str:
    """Canonical user id. Branding rows belong to platform accounts (UUIDs) only."""
    try:
        return str(uuid.UUID(str(user_id)))
    except (ValueError, TypeError):
        raise ValueError("user_id is not a platform account id") from None


def _optional_user(user_id: object) -> str | None:
    """``updated_by`` / ``uploaded_by``: the account id, or ``None`` for anything else."""
    if user_id is None:
        return None
    try:
        return str(uuid.UUID(str(user_id)))
    except (ValueError, TypeError):
        return None


def _expected(version: object) -> int:
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        raise ValueError("expected_version must be a whole number >= 0")
    return version


def _json_values(values: object) -> dict[str, Any]:
    """A JSON-object copy of ``values``, as JSONB would store and return it."""
    if not isinstance(values, Mapping) or not all(isinstance(k, str) for k in values):
        raise ValueError("branding values must be a mapping of field names")
    try:
        out = json.loads(json.dumps(dict(values), allow_nan=False))
    except (TypeError, ValueError):
        raise ValueError("branding values must be JSON data") from None
    # Asset ids are stored in canonical form, so the GC re-check can compare them as text.
    for name, asset_id in asset_refs(out).items():
        out[name] = {**out[name], ASSET_REF_KEY: asset_id}
    return out


def _locks(locked_fields: object) -> list[str]:
    if isinstance(locked_fields, str | bytes) or not isinstance(locked_fields, Sequence):
        raise ValueError("locked_fields must be a list of field names")
    items = list(locked_fields)
    if not all(isinstance(item, str) for item in items):
        raise ValueError("locked_fields must be a list of field names")
    return items


def asset_refs(values: Mapping[str, Any]) -> dict[str, str]:
    """``field -> canonical asset id`` for every Brand_Asset reference in ``values``."""
    out: dict[str, str] = {}
    for name in ASSET_FIELDS:
        ref = values.get(name)
        if isinstance(ref, Mapping):
            asset_id = parse_asset_id(ref.get(ASSET_REF_KEY))
            if asset_id is not None:
                out[name] = asset_id
    return out


def _unavailable(refs: Mapping[str, str], present: Collection[str]) -> BrandAssetUnavailable | None:
    missing = {name: aid for name, aid in refs.items() if aid not in present}
    if not missing:
        return None
    return BrandAssetUnavailable(sorted(missing), sorted(set(missing.values())))


def check_asset_record(record: BrandAssetRecord) -> BrandAssetRecord:
    """The ``brand_assets`` CHECK constraints, applied before an insert. Returns a canonical copy."""
    asset_id = parse_asset_id(record.id)
    if asset_id is None:
        raise ValueError("Brand_Asset id must be a UUID")
    if record.owner_kind not in ("org", "user"):
        raise ValueError("owner_kind must be org or user")
    owner = _optional_user(record.owner_user_id)
    if (record.owner_kind == "user") != (owner is not None):
        raise ValueError("a user Brand_Asset needs its owner's id; an Org Brand_Asset has none")
    if record.role not in ROLES:
        raise ValueError("role must be logo, brand_mark or hero_art")
    if record.format not in FORMATS:
        raise ValueError("format must be png, jpeg or webp")
    if record.rep_color is not None and not _REP_COLOR_RE.match(record.rep_color):
        raise ValueError("rep_color must be # and six lower-case hex digits")
    if (record.role == "logo") != (record.rep_color is not None):
        raise ValueError("exactly the Logo carries a representative colour")
    if not (1 <= record.width <= _MAX_PX and 1 <= record.height <= _MAX_PX):
        raise ValueError("width and height must be 1..4096")
    if record.byte_size <= 0:
        raise ValueError("byte_size must be positive")
    if not record.storage_key.startswith(STORAGE_PREFIX) or len(record.storage_key) > 255:
        raise ValueError("storage_key must be under branding/assets/")
    if record.created_at.tzinfo is None or record.created_at.utcoffset() is None:
        raise ValueError("created_at must be timezone-aware")
    return replace(
        record, id=asset_id, owner_user_id=owner, uploaded_by=_optional_user(record.uploaded_by)
    )


def _owned_by(new_asset: BrandAssetRecord | None, user_key: str | None) -> None:
    """A new Org asset must be an Org row; a new override asset must belong to that user."""
    if new_asset is None:
        return
    if user_key is None:
        if new_asset.owner_kind != "org":
            raise ValueError("an Org_Branding write can only add an Org Brand_Asset")
    elif new_asset.owner_kind != "user" or _optional_user(new_asset.owner_user_id) != user_key:
        raise ValueError("an override write can only add a Brand_Asset owned by that user")


def asset_record(
    stored: StoredAsset,
    *,
    owner_kind: str,
    owner_user_id: object | None,
    uploaded_by: object | None,
    created_at: datetime,
) -> BrandAssetRecord:
    """The ``brand_assets`` row for a file stored by :func:`ddi_ai.branding.assets.store_asset`."""
    return check_asset_record(
        BrandAssetRecord(
            id=stored.id,
            owner_kind=owner_kind,  # type: ignore[arg-type]  # checked by check_asset_record
            owner_user_id=_optional_user(owner_user_id),
            role=stored.role,
            format=stored.format,
            storage_key=stored.storage_key,
            created_at=created_at,
            width=stored.width,
            height=stored.height,
            byte_size=stored.byte_size,
            sha256=stored.sha256,
            rep_color=stored.rep_color,
            opaque=stored.opaque,
            uploaded_by=_optional_user(uploaded_by),
        )
    )


# --------------------------------------------------------------------------- #
# In memory
# --------------------------------------------------------------------------- #


class InMemoryBrandingStore:
    """:class:`BrandingStore` in memory, with the rules of :class:`SqlBrandingStore` (tests).

    The Org_Branding row exists from the start (version 0, no field set), as after migration
    0012. Within a write the order is: version check, new asset row, reference check, audit
    entries, then the change is applied. ``audit`` is called before anything is applied, so
    a failing sink changes nothing; with several entries, entries written before the failing
    one stay in the sink (a SQL transaction would roll them back too).
    """

    def __init__(self, *, audit: AuditSink | None = None, clock: Clock = _utc_now) -> None:
        self.audit_sink = audit
        self.clock = clock
        self._org = OrgBrandingRecord()
        self._overrides: dict[str, OverrideRecord] = {}
        self._assets: dict[str, BrandAssetRecord] = {}
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------- helpers

    def _now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return value

    async def _write_audit(self, entries: Sequence[AuditEntry]) -> None:
        if entries and self.audit_sink is None:
            raise RuntimeError("InMemoryBrandingStore needs an audit sink for audited writes")
        for entry in entries:
            assert self.audit_sink is not None
            await self.audit_sink(entry)

    def _stage_asset(self, new_asset: BrandAssetRecord | None) -> dict[str, BrandAssetRecord]:
        """The asset table with ``new_asset`` added (not yet applied)."""
        assets = dict(self._assets)
        if new_asset is not None:
            row = check_asset_record(new_asset)
            if row.id in assets:
                raise ValueError("duplicate Brand_Asset id")
            if any(a.storage_key == row.storage_key for a in assets.values()):
                raise ValueError("duplicate Brand_Asset storage_key")
            assets[row.id] = row
        return assets

    # ------------------------------------------------------------- Org_Branding

    async def org(self) -> OrgBrandingRecord:
        org = self._org
        return replace(org, values=copy.deepcopy(dict(org.values)))

    async def save_org(
        self,
        *,
        expected_version: int,
        values: Mapping[str, Any],
        locked_fields: Sequence[str],
        actor_id: str | None,
        new_asset: BrandAssetRecord | None = None,
        audit: Sequence[AuditEntry] = (),
    ) -> int:
        expected = _expected(expected_version)
        stored = _json_values(values)
        locks = _locks(locked_fields)
        _owned_by(new_asset, None)
        async with self._lock:
            if self._org.version != expected:
                raise BrandingVersionConflict(self._org.version)
            assets = self._stage_asset(new_asset)
            problem = _unavailable(asset_refs(stored), assets)
            if problem is not None:
                raise problem
            await self._write_audit(audit)
            self._assets = assets
            self._org = OrgBrandingRecord(
                values=stored,
                locked_fields=tuple(locks),
                version=expected + 1,
                updated_by=_optional_user(actor_id),
                updated_at=self._now(),
            )
            return self._org.version

    # ------------------------------------------------------------- overrides

    async def override(self, user_id: object) -> OverrideRecord:
        key = _user_key(user_id)
        row = self._overrides.get(key)
        if row is None:
            return OverrideRecord(user_id=key)
        return replace(row, values=copy.deepcopy(dict(row.values)))

    async def save_override(
        self,
        user_id: object,
        *,
        expected_version: int,
        values: Mapping[str, Any],
        new_asset: BrandAssetRecord | None = None,
        audit: Sequence[AuditEntry] = (),
    ) -> int:
        key = _user_key(user_id)
        expected = _expected(expected_version)
        stored = _json_values(values)
        _owned_by(new_asset, key)
        async with self._lock:
            current = self._overrides.get(key)
            current_version = current.version if current is not None else 0
            if current_version != expected:
                raise BrandingVersionConflict(current_version)
            assets = self._stage_asset(new_asset)
            problem = _unavailable(asset_refs(stored), assets)
            if problem is not None:
                raise problem
            await self._write_audit(audit)
            self._assets = assets
            row = OverrideRecord(user_id=key, values=stored, version=expected + 1, updated_at=self._now())
            self._overrides[key] = row
            return row.version

    async def clear_override(self, user_id: object, *, audit: Sequence[AuditEntry] = ()) -> int:
        key = _user_key(user_id)
        async with self._lock:
            current = self._overrides.get(key)
            await self._write_audit(audit)
            if current is None:
                return 0
            row = OverrideRecord(user_id=key, values={}, version=current.version + 1, updated_at=self._now())
            self._overrides[key] = row
            return row.version

    # ------------------------------------------------------------- assets

    async def asset(self, asset_id: object) -> BrandAssetRecord | None:
        canonical = parse_asset_id(asset_id)
        return self._assets.get(canonical) if canonical is not None else None

    async def assets(self, asset_ids: Iterable[object]) -> dict[str, BrandAssetRecord]:
        wanted = {c for a in asset_ids if (c := parse_asset_id(a)) is not None}
        return {aid: self._assets[aid] for aid in sorted(wanted) if aid in self._assets}

    # ------------------------------------------------------------- AssetGcSource

    async def asset_rows(self) -> list[BrandAssetRecord]:
        return list(self._assets.values())

    def _all_values(self) -> list[Mapping[str, Any]]:
        return [self._org.values, *(row.values for row in self._overrides.values())]

    async def stored_branding_values(self) -> list[Mapping[str, Any]]:
        out: list[Mapping[str, Any]] = []
        for values in self._all_values():
            refs = asset_refs(values)
            if refs:
                out.append({name: {ASSET_REF_KEY: aid} for name, aid in refs.items()})
        return out

    async def delete_asset_row(self, asset_id: str, *, before_delete: Callable[[], object] | None = None) -> bool:
        canonical = parse_asset_id(asset_id)
        if canonical is None:
            return False
        async with self._lock:
            if canonical not in self._assets:
                return False
            if any(canonical in asset_refs(values).values() for values in self._all_values()):
                return False
            if before_delete is not None:
                before_delete()  # raises -> the row stays
            del self._assets[canonical]
            return True


# --------------------------------------------------------------------------- #
# PostgreSQL
# --------------------------------------------------------------------------- #


class SqlBrandingStore:
    """:class:`BrandingStore` on PostgreSQL (migration 0012); one transaction per call.

    ``audit_log`` defaults to :class:`ddi_ai.security.audit.AuditLog`; its ``append`` runs in
    the write's transaction. Every statement is built with SQLAlchemy Core, so all values are
    bound parameters.
    """

    def __init__(self, sessionmaker: Callable[[], Any] | None = None, *, audit_log: Any = None) -> None:
        self._sessionmaker = sessionmaker
        self._audit_log = audit_log

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    def _log(self) -> Any:
        if self._audit_log is None:
            from ddi_ai.security.audit import AuditLog

            self._audit_log = AuditLog()
        return self._audit_log

    @staticmethod
    def _tables() -> tuple[Any, Any, Any]:
        from ddi_ai.db.tables import BrandAsset, OrgBranding, UserBrandingOverride

        return OrgBranding.__table__, UserBrandingOverride.__table__, BrandAsset.__table__

    # ------------------------------------------------------------- helpers

    @staticmethod
    def _record(row: Mapping[str, Any]) -> BrandAssetRecord:
        def _opt(value: Any) -> str | None:
            return str(value) if value is not None else None

        return BrandAssetRecord(
            id=str(row["id"]),
            owner_kind=row["owner_kind"],
            owner_user_id=_opt(row["owner_user_id"]),
            role=row["role"],
            format=row["format"],
            storage_key=row["storage_key"],
            created_at=row["created_at"],
            width=int(row["width"]),
            height=int(row["height"]),
            byte_size=int(row["byte_size"]),
            sha256=str(row["sha256"]).strip(),
            rep_color=row["rep_color"].strip() if row["rep_color"] is not None else None,
            opaque=bool(row["opaque"]),
            uploaded_by=_opt(row["uploaded_by"]),
        )

    async def _insert_asset(self, session: Any, new_asset: BrandAssetRecord) -> None:
        from sqlalchemy import insert

        _, _, a = self._tables()
        row = check_asset_record(new_asset)
        await session.execute(
            insert(a).values(
                id=uuid.UUID(row.id),
                owner_kind=row.owner_kind,
                owner_user_id=uuid.UUID(row.owner_user_id) if row.owner_user_id else None,
                uploaded_by=uuid.UUID(row.uploaded_by) if row.uploaded_by else None,
                role=row.role,
                format=row.format,
                rep_color=row.rep_color,
                opaque=row.opaque,
                width=row.width,
                height=row.height,
                byte_size=row.byte_size,
                sha256=row.sha256,
                storage_key=row.storage_key,
                created_at=row.created_at,
            )
        )

    async def _check_refs(self, session: Any, values: Mapping[str, Any]) -> None:
        """Lock every referenced asset row FOR SHARE; raise when one is missing."""
        from sqlalchemy import select

        refs = asset_refs(values)
        if not refs:
            return
        _, _, a = self._tables()
        ids = sorted(set(refs.values()))
        rows = (
            await session.execute(
                select(a.c.id)
                .where(a.c.id.in_([uuid.UUID(i) for i in ids]))
                .order_by(a.c.id)
                .with_for_update(read=True)
            )
        ).all()
        problem = _unavailable(refs, {str(r[0]) for r in rows})
        if problem is not None:
            raise problem

    async def _append_audit(self, session: Any, entries: Sequence[AuditEntry]) -> None:
        for entry in entries:
            await self._log().append(session, entry)  # raises -> the whole write rolls back

    @staticmethod
    def _ref_columns(table: Any) -> list[Any]:
        """``values #>> '{<field>,asset_id}'`` for each asset field."""
        return [table.c["values"][(name, ASSET_REF_KEY)].astext.label(name) for name in ASSET_FIELDS]

    # ------------------------------------------------------------- Org_Branding

    async def org(self) -> OrgBrandingRecord:
        from sqlalchemy import select

        o, _, _ = self._tables()
        async with self._maker()() as session:
            row = (
                await session.execute(
                    select(o.c["values"], o.c.locked_fields, o.c.version, o.c.updated_by, o.c.updated_at).where(
                        o.c.id == ORG_ROW_ID
                    )
                )
            ).one_or_none()
        if row is None:
            return OrgBrandingRecord()
        m = row._mapping
        return OrgBrandingRecord(
            values=dict(m["values"] or {}),
            locked_fields=tuple(str(x) for x in (m["locked_fields"] or [])),
            version=int(m["version"]),
            updated_by=str(m["updated_by"]) if m["updated_by"] is not None else None,
            updated_at=m["updated_at"],
        )

    async def save_org(
        self,
        *,
        expected_version: int,
        values: Mapping[str, Any],
        locked_fields: Sequence[str],
        actor_id: str | None,
        new_asset: BrandAssetRecord | None = None,
        audit: Sequence[AuditEntry] = (),
    ) -> int:
        from sqlalchemy import func, select, update
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        expected = _expected(expected_version)
        stored = _json_values(values)
        locks = _locks(locked_fields)
        actor = _optional_user(actor_id)
        _owned_by(new_asset, None)
        o, _, _ = self._tables()
        async with self._maker()() as session, session.begin():
            if expected == 0:
                await session.execute(
                    pg_insert(o).values(id=ORG_ROW_ID).on_conflict_do_nothing(index_elements=[o.c.id])
                )
            new_version = (
                await session.execute(
                    update(o)
                    .where(o.c.id == ORG_ROW_ID, o.c.version == expected)
                    .values(
                        {
                            o.c["values"]: stored,
                            o.c.locked_fields: locks,
                            o.c.version: o.c.version + 1,
                            o.c.updated_by: uuid.UUID(actor) if actor else None,
                            o.c.updated_at: func.now(),
                        }
                    )
                    .returning(o.c.version)
                )
            ).scalar_one_or_none()
            if new_version is None:
                current = (
                    await session.execute(select(o.c.version).where(o.c.id == ORG_ROW_ID))
                ).scalar_one_or_none()
                raise BrandingVersionConflict(int(current or 0))
            if new_asset is not None:
                await self._insert_asset(session, new_asset)
            await self._check_refs(session, stored)
            await self._append_audit(session, audit)
        return int(new_version)

    # ------------------------------------------------------------- overrides

    async def override(self, user_id: object) -> OverrideRecord:
        from sqlalchemy import select

        key = _user_key(user_id)
        _, u, _ = self._tables()
        async with self._maker()() as session:
            row = (
                await session.execute(
                    select(u.c["values"], u.c.version, u.c.updated_at).where(u.c.user_id == uuid.UUID(key))
                )
            ).one_or_none()
        if row is None:
            return OverrideRecord(user_id=key)
        m = row._mapping
        return OverrideRecord(
            user_id=key, values=dict(m["values"] or {}), version=int(m["version"]), updated_at=m["updated_at"]
        )

    async def save_override(
        self,
        user_id: object,
        *,
        expected_version: int,
        values: Mapping[str, Any],
        new_asset: BrandAssetRecord | None = None,
        audit: Sequence[AuditEntry] = (),
    ) -> int:
        from sqlalchemy import func, select, update
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        uid = uuid.UUID(_user_key(user_id))
        expected = _expected(expected_version)
        stored = _json_values(values)
        _owned_by(new_asset, str(uid))
        _, u, _ = self._tables()
        async with self._maker()() as session, session.begin():
            if expected == 0:
                await session.execute(
                    pg_insert(u).values(user_id=uid).on_conflict_do_nothing(index_elements=[u.c.user_id])
                )
            new_version = (
                await session.execute(
                    update(u)
                    .where(u.c.user_id == uid, u.c.version == expected)
                    .values({u.c["values"]: stored, u.c.version: u.c.version + 1, u.c.updated_at: func.now()})
                    .returning(u.c.version)
                )
            ).scalar_one_or_none()
            if new_version is None:
                current = (
                    await session.execute(select(u.c.version).where(u.c.user_id == uid))
                ).scalar_one_or_none()
                raise BrandingVersionConflict(int(current or 0))
            if new_asset is not None:
                await self._insert_asset(session, new_asset)
            await self._check_refs(session, stored)
            await self._append_audit(session, audit)
        return int(new_version)

    async def clear_override(self, user_id: object, *, audit: Sequence[AuditEntry] = ()) -> int:
        from sqlalchemy import func, update

        uid = uuid.UUID(_user_key(user_id))
        _, u, _ = self._tables()
        async with self._maker()() as session, session.begin():
            new_version = (
                await session.execute(
                    update(u)
                    .where(u.c.user_id == uid)
                    .values({u.c["values"]: {}, u.c.version: u.c.version + 1, u.c.updated_at: func.now()})
                    .returning(u.c.version)
                )
            ).scalar_one_or_none()
            await self._append_audit(session, audit)
        return int(new_version or 0)

    # ------------------------------------------------------------- assets

    async def asset(self, asset_id: object) -> BrandAssetRecord | None:
        found = await self.assets([asset_id])
        return next(iter(found.values()), None)

    async def assets(self, asset_ids: Iterable[object]) -> dict[str, BrandAssetRecord]:
        from sqlalchemy import select

        wanted = sorted({c for a in asset_ids if (c := parse_asset_id(a)) is not None})
        if not wanted:
            return {}
        _, _, a = self._tables()
        async with self._maker()() as session:
            rows = (await session.execute(select(a).where(a.c.id.in_([uuid.UUID(i) for i in wanted])))).all()
        records = (self._record(r._mapping) for r in rows)
        return {r.id: r for r in records}

    # ------------------------------------------------------------- AssetGcSource

    async def asset_rows(self) -> list[BrandAssetRecord]:
        from sqlalchemy import select

        _, _, a = self._tables()
        async with self._maker()() as session:
            rows = (await session.execute(select(a).order_by(a.c.created_at))).all()
        return [self._record(r._mapping) for r in rows]

    async def stored_branding_values(self) -> list[Mapping[str, Any]]:
        from sqlalchemy import select

        o, u, _ = self._tables()
        out: list[Mapping[str, Any]] = []
        async with self._maker()() as session:
            for table in (o, u):
                for row in (await session.execute(select(*self._ref_columns(table)))).all():
                    refs = {
                        name: {ASSET_REF_KEY: value}
                        for name, value in row._mapping.items()
                        if value is not None
                    }
                    if refs:
                        out.append(refs)
        return out

    async def delete_asset_row(self, asset_id: str, *, before_delete: Callable[[], object] | None = None) -> bool:
        """Delete the row only if it exists and no stored value references it (one transaction).

        ``before_delete`` (the GC job's file delete) runs while the row is locked ``FOR UPDATE``
        and after the re-check, so a write that references the asset either committed before
        (the re-check sees it and nothing is deleted) or waits for this transaction and then
        finds the row gone (:class:`BrandAssetUnavailable`). If it raises, the transaction
        rolls back and the row stays.
        """
        from sqlalchemy import delete, exists, or_, select

        canonical = parse_asset_id(asset_id)
        if canonical is None:
            return False
        aid = uuid.UUID(canonical)
        o, u, a = self._tables()

        def _references(table: Any) -> Any:
            return exists().where(
                or_(*(table.c["values"][(name, ASSET_REF_KEY)].astext == canonical for name in ASSET_FIELDS))
            )

        async with self._maker()() as session, session.begin():
            locked = (
                await session.execute(select(a.c.id).where(a.c.id == aid).with_for_update())
            ).scalar_one_or_none()
            if locked is None:
                return False
            referenced = (await session.execute(select(or_(_references(o), _references(u))))).scalar_one()
            if referenced:
                return False
            if before_delete is not None:
                before_delete()  # raises -> rollback, the row stays
            await session.execute(delete(a).where(a.c.id == aid))
        return True


__all__ = [
    "ORG_ROW_ID",
    "AuditSink",
    "BrandAssetUnavailable",
    "BrandingStore",
    "BrandingStoreError",
    "BrandingVersionConflict",
    "InMemoryBrandingStore",
    "OrgBrandingRecord",
    "OverrideRecord",
    "SqlBrandingStore",
    "asset_record",
    "asset_refs",
    "check_asset_record",
]
