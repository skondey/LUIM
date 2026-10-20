"""Entitlements: rights to a Scope for a validity window (Req 7.2, 7.3, 9.3-9.5, 13.1).

Model
    An Entitlement grants one :class:`~ddi_ai.access.model.Scope` (one catalogue
    course, all catalogue courses or Program_Builder) from a source (``purchase``,
    ``subscription`` or ``admin_grant``). It is *active* at ``now`` when its
    status is ``active`` and ``valid_from <= now < valid_until`` (half-open,
    ``valid_until=None`` is open-ended), exactly as
    :meth:`ddi_ai.access.model.Entitlement.is_active` checks it. Datetimes are
    timezone-aware and stored in UTC.

Operations (same names and rules on both backends)
    ``grant``         create an Entitlement. Idempotent per source reference:
                      a second grant with the same ``(user, source, source_ref,
                      scope)`` returns the existing row instead of a new one
                      (webhook redelivery, Req 9.2). See :func:`merge_grant` for
                      what a repeated grant may change (subscription renewals).
    ``revoke``        set one Entitlement of the user to ``revoked`` (Admin, Req 13.1).
    ``revoke_source`` revoke every Entitlement created by a purchase or
                      subscription (full refund or chargeback, Req 9.5).
    ``expire``        set ``expired`` on active Entitlements whose window has
                      ended (the 30 s beat job, Req 9.4). The Access_Gate checks
                      the window itself, so access ends on time regardless.
    ``active_scopes`` the user's Entitlements active at ``now``, as the
                      :class:`ddi_ai.access.model.Entitlement` values the
                      Access_Gate puts on ``Subject.entitlements`` (Req 7.2, 7.3).

Rules
    - ``purchase`` and ``subscription`` grants need a ``source_ref`` (the purchase
      or subscription id); an ``admin_grant`` may omit it, and then every grant
      creates a new Entitlement.
    - ``valid_from`` defaults to the current UTC time; ``valid_until`` must be
      later than ``valid_from``. Admin grants also need ``valid_until`` later
      than now (Req 13.1); subscription grants need ``valid_until`` (the current
      period end reported by the Payment_Provider, Req 9.3).
    - ``revoked`` is final: a later grant for the same source reference (for
      example an out-of-order ``checkout.session.completed`` after a refund)
      leaves it revoked.

Audit
    This module writes no Audit_Log entries. Like the Credit_Ledger, the SQL
    store runs in the caller's transaction and never commits, so the webhook
    processor or Admin action records the entry in the same transaction (Req
    9.3-9.5, 13.2). Every write returns :class:`EntitlementChange` with the
    previous and new values (:meth:`EntitlementRecord.snapshot`) for that entry.

Backends
    :class:`EntitlementStore` runs on PostgreSQL (``entitlements`` table from
    migration 0007). It is stateless; every method takes an ``AsyncSession``.
    The table has no unique key for the source reference, so ``grant`` takes a
    transaction-scoped advisory lock on the key before looking it up, which
    makes concurrent grants of the same reference produce one row.
    :class:`SqlEntitlementSource` adapts it to the Access_Gate's
    ``EntitlementSource`` protocol.

    :class:`InMemoryEntitlementStore` has the same rules behind a
    ``threading.Lock`` for tests and DB-less development. Its methods are
    synchronous; its ``async active()`` also satisfies ``EntitlementSource``.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from ddi_ai.access.model import Entitlement, Scope

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

__all__ = [
    "ENTITLEMENT_SOURCES",
    "ENTITLEMENT_STATUSES",
    "EntitlementChange",
    "EntitlementError",
    "EntitlementNotFound",
    "EntitlementRecord",
    "EntitlementSourceKind",
    "EntitlementStore",
    "EntitlementValueError",
    "GrantRequest",
    "InMemoryEntitlementStore",
    "SqlEntitlementSource",
    "active_entitlements",
    "check_grant",
    "merge_grant",
    "should_expire",
]

EntitlementSourceKind = Literal["purchase", "subscription", "admin_grant"]
ChangeAction = Literal["created", "renewed", "unchanged", "revoked", "expired"]
# Same values as ddi_ai.db.tables.ENTITLEMENT_SOURCES / ENTITLEMENT_STATUSES
# (not imported so the pure model stays free of SQLAlchemy).
ENTITLEMENT_SOURCES: tuple[str, ...] = ("purchase", "subscription", "admin_grant")
ENTITLEMENT_STATUSES: tuple[str, ...] = ("active", "expired", "revoked")
SCOPE_REF_MAX = 255  # entitlements.scope_ref is VARCHAR(255)


# --- errors -----------------------------------------------------------------------------


class EntitlementError(Exception):
    """Base class: the operation was refused and nothing was written."""


class EntitlementValueError(EntitlementError, ValueError):
    """An argument is invalid (scope, source, reference or validity window)."""


class EntitlementNotFound(EntitlementError):
    """No Entitlement with that id belongs to the user (also hides other users' rows)."""


# --- pure model -------------------------------------------------------------------------


@dataclass(frozen=True)
class EntitlementRecord:
    """One ``entitlements`` row."""

    id: uuid.UUID
    user_id: uuid.UUID
    scope: Scope
    source: str
    source_ref: uuid.UUID | None
    status: str
    valid_from: datetime
    valid_until: datetime | None = None

    def to_gate(self) -> Entitlement:
        """The value the Access_Gate checks (scope, status and window)."""
        return Entitlement(
            scope=self.scope, status=self.status, valid_from=self.valid_from, valid_until=self.valid_until  # type: ignore[arg-type]
        )

    def is_active(self, now: datetime) -> bool:
        return self.to_gate().is_active(now)

    def snapshot(self) -> dict[str, Any]:
        """JSON-ready values for Audit_Log ``before``/``after`` (Req 9.3-9.5, 13.2)."""
        return {
            "id": str(self.id),
            "scope_kind": self.scope.kind,
            "scope_ref": self.scope.ref,
            "source": self.source,
            "source_ref": None if self.source_ref is None else str(self.source_ref),
            "status": self.status,
            "valid_from": self.valid_from.isoformat(),
            "valid_until": None if self.valid_until is None else self.valid_until.isoformat(),
        }


@dataclass(frozen=True)
class EntitlementChange:
    """Result of a write: the row before (``None`` when created) and after."""

    action: ChangeAction
    before: EntitlementRecord | None
    after: EntitlementRecord

    @property
    def changed(self) -> bool:
        return self.before != self.after

    @property
    def created(self) -> bool:
        return self.before is None


@dataclass(frozen=True)
class GrantRequest:
    """A validated grant (see :func:`check_grant`)."""

    user_id: uuid.UUID
    scope: Scope
    source: str
    source_ref: uuid.UUID | None
    valid_from: datetime
    valid_until: datetime | None

    @property
    def idempotent(self) -> bool:
        """Grants carrying a source reference are deduplicated on it."""
        return self.source_ref is not None

    def matches(self, record: EntitlementRecord) -> bool:
        """``record`` was created by an earlier grant with the same key."""
        return (
            self.source_ref is not None
            and record.user_id == self.user_id
            and record.source == self.source
            and record.source_ref == self.source_ref
            and record.scope == self.scope
        )

    def lock_key(self) -> str:
        return f"entitlement:{self.user_id}:{self.source}:{self.source_ref}:{self.scope.kind}:{self.scope.ref or ''}"


def _uuid(value: object, name: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise EntitlementValueError(f"{name} must be a UUID") from exc


def _utc(value: object, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise EntitlementValueError(f"{name} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def _opt_utc(value: object | None, name: str) -> datetime | None:
    return None if value is None else _utc(value, name)


def _scope(value: object) -> Scope:
    if not isinstance(value, Scope):
        raise EntitlementValueError("scope must be an access Scope")
    if value.ref is not None and len(value.ref) > SCOPE_REF_MAX:
        raise EntitlementValueError(f"scope ref must be at most {SCOPE_REF_MAX} characters")
    return value


def _source(value: object) -> str:
    if value not in ENTITLEMENT_SOURCES:
        raise EntitlementValueError(f"source must be one of {', '.join(ENTITLEMENT_SOURCES)}")
    return str(value)


def check_grant(
    user_id: object,
    scope: object,
    *,
    source: object,
    source_ref: object | None,
    valid_from: object | None,
    valid_until: object | None,
    now: datetime,
) -> GrantRequest:
    """Validate a grant (rules in the module docstring) or raise :class:`EntitlementValueError`."""
    now = _utc(now, "now")
    src = _source(source)
    ref = None if source_ref is None else _uuid(source_ref, "source_ref")
    if ref is None and src != "admin_grant":
        raise EntitlementValueError(f"a {src} Entitlement needs a source_ref")
    start = now if valid_from is None else _utc(valid_from, "valid_from")
    end = _opt_utc(valid_until, "valid_until")
    if end is not None and end <= start:
        raise EntitlementValueError("valid_until must be later than valid_from")
    if src == "subscription" and end is None:
        raise EntitlementValueError("a subscription Entitlement needs valid_until (the current period end)")
    if src == "admin_grant" and end is not None and end <= now:
        raise EntitlementValueError("valid_until must be later than the current time")
    return GrantRequest(
        user_id=_uuid(user_id, "user_id"),
        scope=_scope(scope),
        source=src,
        source_ref=ref,
        valid_from=start,
        valid_until=end,
    )


def merge_grant(existing: EntitlementRecord, grant: GrantRequest, now: datetime) -> EntitlementRecord:
    """The row after a repeated grant of ``existing``'s source reference.

    - ``revoked`` stays revoked.
    - A subscription grant moves the window end to the new period end (renewal,
      Req 9.3) and re-activates an ``expired`` row if the new window is open at
      ``now``. The start is kept.
    - Any other repeat changes nothing.
    """
    if existing.status == "revoked" or grant.source != "subscription":
        return existing
    end = grant.valid_until
    if end is not None and end <= existing.valid_from:
        raise EntitlementValueError("valid_until must be later than the existing valid_from")
    merged = replace(existing, valid_until=end)
    if merged.status == "expired" and replace(merged, status="active").is_active(now):
        merged = replace(merged, status="active")
    return merged


def should_expire(record: EntitlementRecord, now: datetime) -> bool:
    """``active`` with a window that has ended at ``now`` (``now >= valid_until``)."""
    return record.status == "active" and record.valid_until is not None and now >= record.valid_until


def active_entitlements(records: Iterable[EntitlementRecord], now: datetime) -> frozenset[Entitlement]:
    """Gate values of the records active at ``now`` (Req 7.2, 7.3)."""
    return frozenset(r.to_gate() for r in records if r.is_active(now))


def _utc_now() -> datetime:
    return datetime.now(UTC)


# --- PostgreSQL backend ---------------------------------------------------------------------


def _table() -> Any:
    from ddi_ai.db.tables import Entitlement as EntitlementRow

    return EntitlementRow.__table__


def _record_from_row(row: Mapping[str, Any]) -> EntitlementRecord:
    return EntitlementRecord(
        id=row["id"],
        user_id=row["user_id"],
        scope=Scope(row["scope_kind"], row["scope_ref"]),
        source=row["source"],
        source_ref=row["source_ref"],
        status=row["status"],
        valid_from=row["valid_from"],
        valid_until=row["valid_until"],
    )


class EntitlementStore:
    """Entitlements on PostgreSQL. Stateless; runs in the caller's transaction and never commits."""

    def __init__(self, *, clock: Callable[[], datetime] = _utc_now) -> None:
        self.clock = clock

    async def _find_key(self, session: AsyncSession, grant: GrantRequest) -> EntitlementRecord | None:
        from sqlalchemy import select

        t = _table()
        scope_ref = t.c.scope_ref.is_(None) if grant.scope.ref is None else t.c.scope_ref == grant.scope.ref
        row = (
            await session.execute(
                select(t)
                .where(
                    t.c.user_id == grant.user_id,
                    t.c.source == grant.source,
                    t.c.source_ref == grant.source_ref,
                    t.c.scope_kind == grant.scope.kind,
                    scope_ref,
                )
                .order_by(t.c.created_at, t.c.id)
                .limit(1)
                .with_for_update()
            )
        ).one_or_none()
        return None if row is None else _record_from_row(row._mapping)

    async def _save(self, session: AsyncSession, record: EntitlementRecord) -> None:
        from sqlalchemy import func, update

        t = _table()
        await session.execute(
            update(t)
            .where(t.c.id == record.id)
            .values(status=record.status, valid_until=record.valid_until, updated_at=func.now())
        )

    async def entitlements(self, session: AsyncSession, user_id: object) -> list[EntitlementRecord]:
        """All of the user's Entitlements, oldest first."""
        from sqlalchemy import select

        t = _table()
        uid = _uuid(user_id, "user_id")
        rows = (
            await session.execute(select(t).where(t.c.user_id == uid).order_by(t.c.created_at, t.c.id))
        ).all()
        return [_record_from_row(r._mapping) for r in rows]

    async def grant(
        self,
        session: AsyncSession,
        user_id: object,
        scope: Scope,
        *,
        source: EntitlementSourceKind,
        source_ref: object | None = None,
        valid_from: datetime | None = None,
        valid_until: datetime | None = None,
    ) -> EntitlementChange:
        from sqlalchemy import func, insert, select

        now = self.clock()
        g = check_grant(
            user_id, scope, source=source, source_ref=source_ref,
            valid_from=valid_from, valid_until=valid_until, now=now,
        )
        if g.idempotent:
            # Serialise grants of the same key: there is no unique index to conflict on.
            await session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(g.lock_key(), 0))))
            existing = await self._find_key(session, g)
            if existing is not None:
                merged = merge_grant(existing, g, now)
                if merged == existing:
                    return EntitlementChange("unchanged", existing, existing)
                await self._save(session, merged)
                return EntitlementChange("renewed", existing, merged)
        t = _table()
        new_id = (
            await session.execute(
                insert(t)
                .values(
                    user_id=g.user_id,
                    scope_kind=g.scope.kind,
                    scope_ref=g.scope.ref,
                    source=g.source,
                    source_ref=g.source_ref,
                    status="active",
                    valid_from=g.valid_from,
                    valid_until=g.valid_until,
                )
                .returning(t.c.id)
            )
        ).scalar_one()
        record = EntitlementRecord(
            id=new_id, user_id=g.user_id, scope=g.scope, source=g.source, source_ref=g.source_ref,
            status="active", valid_from=g.valid_from, valid_until=g.valid_until,
        )
        return EntitlementChange("created", None, record)

    async def revoke(self, session: AsyncSession, user_id: object, entitlement_id: object) -> EntitlementChange:
        """Set the user's Entitlement to ``revoked`` (no-op if it already is)."""
        from sqlalchemy import select

        t = _table()
        uid = _uuid(user_id, "user_id")
        try:
            eid = _uuid(entitlement_id, "entitlement_id")
        except EntitlementValueError:
            raise EntitlementNotFound("entitlement not found") from None
        row = (
            await session.execute(select(t).where(t.c.id == eid, t.c.user_id == uid).with_for_update())
        ).one_or_none()
        if row is None:
            raise EntitlementNotFound("entitlement not found")
        before = _record_from_row(row._mapping)
        if before.status == "revoked":
            return EntitlementChange("unchanged", before, before)
        after = replace(before, status="revoked")
        await self._save(session, after)
        return EntitlementChange("revoked", before, after)

    async def revoke_source(
        self, session: AsyncSession, user_id: object, source: EntitlementSourceKind, source_ref: object
    ) -> list[EntitlementChange]:
        """Revoke every not-yet-revoked Entitlement created by ``source_ref`` (Req 9.5)."""
        from sqlalchemy import select

        t = _table()
        uid = _uuid(user_id, "user_id")
        src = _source(source)
        ref = _uuid(source_ref, "source_ref")
        rows = (
            await session.execute(
                select(t)
                .where(t.c.user_id == uid, t.c.source == src, t.c.source_ref == ref, t.c.status != "revoked")
                .order_by(t.c.created_at, t.c.id)
                .with_for_update()
            )
        ).all()
        changes: list[EntitlementChange] = []
        for row in rows:
            before = _record_from_row(row._mapping)
            after = replace(before, status="revoked")
            await self._save(session, after)
            changes.append(EntitlementChange("revoked", before, after))
        return changes

    async def expire(
        self, session: AsyncSession, now: datetime | None = None, *, user_id: object | None = None
    ) -> list[EntitlementChange]:
        """Set ``expired`` on active Entitlements whose window ended by ``now`` (Req 9.4)."""
        from sqlalchemy import func, update

        t = _table()
        at = _utc(self.clock() if now is None else now, "now")
        conditions = [t.c.status == "active", t.c.valid_until.is_not(None), t.c.valid_until <= at]
        if user_id is not None:
            conditions.append(t.c.user_id == _uuid(user_id, "user_id"))
        rows = (
            await session.execute(
                update(t).where(*conditions).values(status="expired", updated_at=func.now()).returning(*t.c)
            )
        ).all()
        changes = []
        for row in rows:
            after = _record_from_row(row._mapping)
            changes.append(EntitlementChange("expired", replace(after, status="active"), after))
        return changes

    async def active_scopes(
        self, session: AsyncSession, user_id: object, now: datetime | None = None
    ) -> frozenset[Entitlement]:
        """The user's Entitlements active at ``now``, as Access_Gate values (Req 7.2, 7.3)."""
        from sqlalchemy import or_, select

        t = _table()
        uid = _uuid(user_id, "user_id")
        at = _utc(self.clock() if now is None else now, "now")
        rows = (
            await session.execute(
                select(t).where(
                    t.c.user_id == uid,
                    t.c.status == "active",
                    t.c.valid_from <= at,
                    or_(t.c.valid_until.is_(None), t.c.valid_until > at),
                )
            )
        ).all()
        # Re-check in Python so both backends share one definition of "active".
        return active_entitlements((_record_from_row(r._mapping) for r in rows), at)


class SqlEntitlementSource:
    """Access_Gate ``EntitlementSource`` over :class:`EntitlementStore` (own read-only session)."""

    def __init__(
        self, sessionmaker: Callable[[], Any] | None = None, store: EntitlementStore | None = None
    ) -> None:
        self._sessionmaker = sessionmaker
        self._store = store or EntitlementStore()

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    async def active(self, user_id: str, now: datetime) -> frozenset[Entitlement]:
        async with self._maker()() as session:
            return await self._store.active_scopes(session, user_id, now)


# --- in-memory backend ---------------------------------------------------------------------


class InMemoryEntitlementStore:
    """Thread-safe in-memory Entitlements with the same rules as :class:`EntitlementStore`."""

    def __init__(self, *, clock: Callable[[], datetime] = _utc_now) -> None:
        self.clock = clock
        self._rows: dict[uuid.UUID, EntitlementRecord] = {}  # insertion order = creation order
        self._lock = threading.Lock()

    def entitlements(self, user_id: object) -> list[EntitlementRecord]:
        uid = _uuid(user_id, "user_id")
        with self._lock:
            return [r for r in self._rows.values() if r.user_id == uid]

    def grant(
        self,
        user_id: object,
        scope: Scope,
        *,
        source: EntitlementSourceKind,
        source_ref: object | None = None,
        valid_from: datetime | None = None,
        valid_until: datetime | None = None,
    ) -> EntitlementChange:
        now = self.clock()
        g = check_grant(
            user_id, scope, source=source, source_ref=source_ref,
            valid_from=valid_from, valid_until=valid_until, now=now,
        )
        with self._lock:
            if g.idempotent:
                existing = next((r for r in self._rows.values() if g.matches(r)), None)
                if existing is not None:
                    merged = merge_grant(existing, g, now)
                    if merged == existing:
                        return EntitlementChange("unchanged", existing, existing)
                    self._rows[merged.id] = merged
                    return EntitlementChange("renewed", existing, merged)
            record = EntitlementRecord(
                id=uuid.uuid4(), user_id=g.user_id, scope=g.scope, source=g.source, source_ref=g.source_ref,
                status="active", valid_from=g.valid_from, valid_until=g.valid_until,
            )
            self._rows[record.id] = record
            return EntitlementChange("created", None, record)

    def revoke(self, user_id: object, entitlement_id: object) -> EntitlementChange:
        uid = _uuid(user_id, "user_id")
        try:
            eid = _uuid(entitlement_id, "entitlement_id")
        except EntitlementValueError:
            raise EntitlementNotFound("entitlement not found") from None
        with self._lock:
            before = self._rows.get(eid)
            if before is None or before.user_id != uid:
                raise EntitlementNotFound("entitlement not found")
            if before.status == "revoked":
                return EntitlementChange("unchanged", before, before)
            after = replace(before, status="revoked")
            self._rows[eid] = after
            return EntitlementChange("revoked", before, after)

    def revoke_source(
        self, user_id: object, source: EntitlementSourceKind, source_ref: object
    ) -> list[EntitlementChange]:
        uid = _uuid(user_id, "user_id")
        src = _source(source)
        ref = _uuid(source_ref, "source_ref")
        with self._lock:
            changes = []
            for before in list(self._rows.values()):
                same_source = (before.user_id, before.source, before.source_ref) == (uid, src, ref)
                if same_source and before.status != "revoked":
                    after = replace(before, status="revoked")
                    self._rows[after.id] = after
                    changes.append(EntitlementChange("revoked", before, after))
            return changes

    def expire(self, now: datetime | None = None, *, user_id: object | None = None) -> list[EntitlementChange]:
        at = _utc(self.clock() if now is None else now, "now")
        uid = None if user_id is None else _uuid(user_id, "user_id")
        with self._lock:
            changes = []
            for before in list(self._rows.values()):
                if (uid is None or before.user_id == uid) and should_expire(before, at):
                    after = replace(before, status="expired")
                    self._rows[after.id] = after
                    changes.append(EntitlementChange("expired", before, after))
            return changes

    def active_scopes(self, user_id: object, now: datetime | None = None) -> frozenset[Entitlement]:
        at = _utc(self.clock() if now is None else now, "now")
        return active_entitlements(self.entitlements(user_id), at)

    async def active(self, user_id: str, now: datetime) -> frozenset[Entitlement]:
        """Access_Gate ``EntitlementSource``."""
        return self.active_scopes(user_id, now)
