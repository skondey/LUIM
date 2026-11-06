"""Audit_Log: append-only, hash-chained audit trail (Req 20.1, 20.2, 20.4, 20.5, 20.7, 20.8, 22.3).

Chain
    Entry ``n`` stores ``prev_hash`` (the hash of entry ``n-1``, or the genesis
    value for entry 1) and ``hash = sha256(prev_hash || canonical_json(content))``
    as lowercase hex. ``prev_hash`` is the 64 ASCII hex characters and
    ``content`` is ``{seq, ts, actor_id, target_id, action, outcome, source_ip,
    details}`` serialised with sorted keys and no whitespace. ``ts`` is UTC at
    millisecond precision (``2026-01-01T00:00:00.000+00:00``).

Append (:meth:`AuditLog.append`)
    Runs in the caller's transaction: ``SELECT seq, hash FROM audit_head FOR
    UPDATE``, INSERT the entry with ``seq = head.seq + 1`` and ``prev_hash =
    head.hash``, then UPDATE ``audit_head``. The row lock serialises writers, so
    sequence numbers are gap-free. Migration 0006 triggers re-check both rules
    and make the log append-only (UPDATE/DELETE/TRUNCATE rejected). Any failure
    raises :class:`AuditWriteError`; the caller must roll back the action it was
    recording (Req 20.8). The Admin alert for that case goes through a separate
    path that does not depend on the audit write.

Verify (:meth:`AuditLog.verify`)
    Starts at ``audit_anchor`` (genesis until the first purge), recomputes every
    entry's hash in sequence order up to ``audit_head`` and reports either the
    number verified or the first failing sequence number with reason
    ``hash_mismatch`` or ``missing_entry`` (Req 20.5). For a consistent snapshot
    under concurrent purges, run it in a REPEATABLE READ transaction.

Purge (:meth:`AuditLog.purge`)
    Calls ``audit_purge(before)``, which deletes the oldest run of entries older
    than ``before`` after checking it links to the anchor, and moves the anchor
    to its last entry, so the remaining chain still verifies (Req 22.3).

Entries identify users by id only (Req 20.4): ids and ``details`` that contain
an email address are rejected. Unauthenticated actions use
:data:`ANONYMOUS_ACTOR`. ``details`` holds JSON values only (str, int, bool,
None, lists, objects); floats are rejected because JSONB may print them
differently on the way back, which would break verification. Pass amounts as
int or str.

:class:`InMemoryAuditStore` has the same chain, verify and purge semantics
without a database, for tests. :func:`refusal_sink` adapts either backend to
the Access_Gate middleware's audit sink (``DefaultDenyMiddleware(audit=...)``).
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import TIMESTAMP, bindparam, func, insert, select, update
from sqlalchemy.exc import SQLAlchemyError

from ddi_ai.db.tables import (
    AUDIT_GENESIS_HASH,
    AUDIT_OUTCOMES,
    AuditAnchor,
    AuditHead,
    AuditLogEntry,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from ddi_ai.access.middleware import AccessRefusal

# Fixed actor id for unauthenticated actions (Req 20.1). Never a valid user id.
ANONYMOUS_ACTOR = "anonymous"

ACTION_ACCESS_REFUSED = "access.refused"
ACTION_TAMPER_REJECTED = "audit.tamper_rejected"

ID_MAX_LENGTH = 64  # audit_log.actor_id / target_id are VARCHAR(64)
_ACTION_RE = re.compile(r"^[a-z][a-z0-9_.]{0,63}$")  # audit_log.action is VARCHAR(64)
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

Outcome = Literal["success", "failure"]
FailureReason = Literal["hash_mismatch", "missing_entry"]


# --- errors ---------------------------------------------------------------------


class AuditError(Exception):
    """Base class: the audit entry was not recorded or the operation failed."""


class AuditEntryError(AuditError, ValueError):
    """The entry is invalid (bad action/outcome, email in an id or details, ...)."""


class AuditWriteError(AuditError):
    """The entry could not be written; the recorded action must be rolled back (Req 20.8)."""


class AuditPurgeError(AuditError):
    """The purge was refused (broken chain) or failed; nothing was deleted."""


# --- entries and records ----------------------------------------------------------


@dataclass(frozen=True)
class AuditEntry:
    """What the caller wants recorded. ``actor_id=None`` means anonymous; ``ts=None`` means now."""

    action: str
    outcome: Outcome
    actor_id: str | None = None
    target_id: str | None = None
    source_ip: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict)
    ts: datetime | None = None


@dataclass(frozen=True)
class AuditRecord:
    """A stored Audit_Log entry: one link of the chain."""

    seq: int
    ts: datetime
    actor_id: str
    target_id: str | None
    action: str
    outcome: str
    source_ip: str | None
    details: dict[str, Any]
    prev_hash: str
    hash: str

    def content(self) -> dict[str, Any]:
        """The hashed fields (everything except ``prev_hash`` and ``hash``)."""
        return {
            "seq": self.seq,
            "ts": format_ts(self.ts),
            "actor_id": self.actor_id,
            "target_id": self.target_id,
            "action": self.action,
            "outcome": self.outcome,
            "source_ip": self.source_ip,
            "details": self.details,
        }

    def expected_hash(self, prev_hash: str) -> str:
        return chain_hash(prev_hash, self.content())


@dataclass(frozen=True)
class AuditVerification:
    """Result of chain verification (Req 20.5).

    ``verified`` counts entries that checked out (all of them when ``ok``).
    On failure, ``failed_seq`` is the first failing sequence number.
    """

    ok: bool
    verified: int
    failed_seq: int | None = None
    reason: FailureReason | None = None


# --- hashing -----------------------------------------------------------------------


def canonical_json(value: Any) -> bytes:
    """Deterministic JSON: sorted keys, no whitespace, ASCII-escaped, no NaN."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode(
        "ascii"
    )


def chain_hash(prev_hash: str, content: Mapping[str, Any]) -> str:
    """``sha256(prev_hash || canonical_json(content))`` as lowercase hex."""
    return hashlib.sha256(prev_hash.encode("ascii") + canonical_json(dict(content))).hexdigest()


def format_ts(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat(timespec="milliseconds")


def utc_now_ms() -> datetime:
    now = datetime.now(UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


# --- normalisation / validation ---------------------------------------------------------


def _aware_utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise AuditEntryError(f"{name} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def _ts_ms(value: datetime) -> datetime:
    ts = _aware_utc(value, "ts")
    return ts.replace(microsecond=ts.microsecond // 1000 * 1000)


def _ip(value: Any) -> str | None:
    """Canonical text of an IP (str, ``ipaddress`` address or interface from the driver)."""
    if value is None:
        return None
    if isinstance(value, ipaddress.IPv4Interface | ipaddress.IPv6Interface):
        value = value.ip
    if isinstance(value, ipaddress.IPv4Address | ipaddress.IPv6Address):
        return str(value)
    try:
        return str(ipaddress.ip_address(str(value).strip()))
    except ValueError as exc:
        raise AuditEntryError("source_ip is not a valid IP address") from exc


def _no_email(value: str, where: str) -> None:
    if _EMAIL_RE.search(value):
        raise AuditEntryError(f"{where} must not contain an email address; use the user id (Req 20.4)")


def _id(value: str | None, name: str, *, required: bool) -> str | None:
    if value is None:
        if required:
            raise AuditEntryError(f"{name} is required")
        return None
    if not isinstance(value, str) or not value or len(value) > ID_MAX_LENGTH:
        raise AuditEntryError(f"{name} must be a non-empty string of at most {ID_MAX_LENGTH} characters")
    _no_email(value, name)
    return value


def _plain(value: Any, path: str) -> Any:
    """Copy ``value`` as plain JSON data, rejecting floats, non-str keys and emails."""
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, str):
        _no_email(value, path)
        return value
    if isinstance(value, float):
        raise AuditEntryError(f"{path}: floats are not allowed in details; use int or str")
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise AuditEntryError(f"{path}: keys must be strings")
            _no_email(key, path)
            out[key] = _plain(item, f"{path}.{key}")
        return out
    if isinstance(value, list | tuple):
        return [_plain(item, f"{path}[{i}]") for i, item in enumerate(value)]
    raise AuditEntryError(f"{path}: {type(value).__name__} is not a JSON value")


def _prepare(entry: AuditEntry, clock: Callable[[], datetime]) -> dict[str, Any]:
    """Validate and normalise ``entry``: every field except seq and the hashes."""
    if not isinstance(entry.action, str) or not _ACTION_RE.match(entry.action):
        raise AuditEntryError("action must match [a-z][a-z0-9_.]* and be at most 64 characters")
    if entry.outcome not in AUDIT_OUTCOMES:
        raise AuditEntryError(f"outcome must be one of {AUDIT_OUTCOMES}")
    if not isinstance(entry.details, Mapping):
        raise AuditEntryError("details must be a mapping")
    actor = _id(entry.actor_id, "actor_id", required=False) or ANONYMOUS_ACTOR
    return {
        "ts": _ts_ms(entry.ts if entry.ts is not None else clock()),
        "actor_id": actor,
        "target_id": _id(entry.target_id, "target_id", required=False),
        "action": entry.action,
        "outcome": entry.outcome,
        "source_ip": _ip(entry.source_ip),
        "details": _plain(entry.details, "details"),
    }


def _link(prepared: Mapping[str, Any], seq: int, prev_hash: str) -> AuditRecord:
    unhashed = AuditRecord(seq=seq, prev_hash=prev_hash, hash="", **prepared)
    return replace(unhashed, hash=unhashed.expected_hash(prev_hash))


class _ChainVerifier:
    """Incremental verification shared by the SQL and in-memory backends."""

    def __init__(self, anchor_seq: int, anchor_hash: str) -> None:
        self.expected = anchor_seq + 1
        self.prev = anchor_hash
        self.verified = 0

    def _fail(self, seq: int, reason: FailureReason) -> AuditVerification:
        return AuditVerification(ok=False, verified=self.verified, failed_seq=seq, reason=reason)

    def feed(self, record: AuditRecord) -> AuditVerification | None:
        """Check the next record (ascending seq); return a failure or None."""
        if record.seq != self.expected:
            return self._fail(self.expected, "missing_entry")
        if record.prev_hash != self.prev or record.hash != record.expected_hash(self.prev):
            return self._fail(record.seq, "hash_mismatch")
        self.prev = record.hash
        self.expected += 1
        self.verified += 1
        return None

    def finish(self, head_seq: int, head_hash: str) -> AuditVerification:
        if self.expected - 1 < head_seq:
            return self._fail(self.expected, "missing_entry")
        if self.prev != head_hash:
            # The entries chain together but not to the head: the tail was rewritten.
            return self._fail(head_seq, "hash_mismatch")
        return AuditVerification(ok=True, verified=self.verified)


# --- PostgreSQL backend -----------------------------------------------------------------

_LOG = AuditLogEntry.__table__
_HEAD = AuditHead.__table__
_ANCHOR = AuditAnchor.__table__


def _record_from_row(row: Mapping[str, Any]) -> AuditRecord:
    return AuditRecord(
        seq=int(row["seq"]),
        ts=_aware_utc(row["ts"], "ts"),
        actor_id=row["actor_id"],
        target_id=row["target_id"],
        action=row["action"],
        outcome=row["outcome"],
        source_ip=_ip(row["source_ip"]),
        details=dict(row["details"] or {}),
        prev_hash=row["prev_hash"],
        hash=row["hash"],
    )


class AuditLog:
    """Audit_Log on PostgreSQL (tables and triggers from migration 0006).

    Stateless: every method takes the caller's ``AsyncSession`` and never
    commits. Callers own the transaction, so the entry and the action it
    records commit or roll back together.
    """

    def __init__(self, *, clock: Callable[[], datetime] = utc_now_ms) -> None:
        self.clock = clock

    async def append(self, session: AsyncSession, entry: AuditEntry) -> AuditRecord:
        """Append ``entry`` in the caller's transaction and return the stored record.

        Raises :class:`AuditEntryError` for an invalid entry (nothing written) and
        :class:`AuditWriteError` if the database rejects the write. Either way the
        caller must reject the action being recorded (Req 20.8).
        """
        prepared = _prepare(entry, self.clock)
        try:
            head = (
                await session.execute(
                    select(_HEAD.c.seq, _HEAD.c.hash).where(_HEAD.c.id == 1).with_for_update()
                )
            ).one_or_none()
            if head is None:
                raise AuditWriteError("audit_head is missing (run `alembic upgrade head`)")
            record = _link(prepared, int(head.seq) + 1, head.hash)
            await session.execute(
                insert(_LOG).values(
                    seq=record.seq,
                    ts=record.ts,
                    actor_id=record.actor_id,
                    target_id=record.target_id,
                    action=record.action,
                    outcome=record.outcome,
                    source_ip=record.source_ip,
                    details=record.details,
                    prev_hash=record.prev_hash,
                    hash=record.hash,
                )
            )
            await session.execute(
                update(_HEAD).where(_HEAD.c.id == 1).values(seq=record.seq, hash=record.hash)
            )
        except SQLAlchemyError as exc:
            raise AuditWriteError(f"audit entry could not be written ({type(exc).__name__})") from exc
        return record

    async def verify(self, session: AsyncSession, *, batch_size: int = 1000) -> AuditVerification:
        """Recompute the chain from the anchor to the head (Req 20.5)."""
        anchor = (await session.execute(select(_ANCHOR.c.seq, _ANCHOR.c.hash).where(_ANCHOR.c.id == 1))).one_or_none()
        head = (await session.execute(select(_HEAD.c.seq, _HEAD.c.hash).where(_HEAD.c.id == 1))).one_or_none()
        if anchor is None or head is None:
            raise AuditError("audit_head/audit_anchor are missing (run `alembic upgrade head`)")
        head_seq = int(head.seq)
        verifier = _ChainVerifier(int(anchor.seq), anchor.hash)
        last = int(anchor.seq)
        while True:
            rows = (
                await session.execute(
                    select(_LOG)
                    .where(_LOG.c.seq > last, _LOG.c.seq <= head_seq)
                    .order_by(_LOG.c.seq)
                    .limit(batch_size)
                )
            ).all()
            if not rows:
                break
            for row in rows:
                failure = verifier.feed(_record_from_row(row._mapping))
                if failure is not None:
                    return failure
            last = int(rows[-1]._mapping["seq"])
        return verifier.finish(head_seq, head.hash)

    async def purge(self, session: AsyncSession, before: datetime) -> int:
        """Delete entries older than ``before`` via ``audit_purge()``; return the count (Req 22.3)."""
        cutoff = _aware_utc(before, "before")
        try:
            result = await session.execute(
                select(func.audit_purge(bindparam("before", cutoff, type_=TIMESTAMP(timezone=True))))
            )
        except SQLAlchemyError as exc:
            raise AuditPurgeError(f"audit purge failed ({type(exc).__name__}); nothing purged") from exc
        return int(result.scalar_one())

    def access_refusal_sink(
        self, session_factory: Callable[[], Any]
    ) -> Callable[[AccessRefusal], Awaitable[None]]:
        """Access_Gate audit sink writing each refusal in its own transaction.

        ``session_factory`` is an ``async_sessionmaker``. Refusals change no data,
        so they do not share the request's transaction.
        """

        async def append(entry: AuditEntry) -> None:
            async with session_factory() as session, session.begin():
                await self.append(session, entry)

        return refusal_sink(append)


ENTRIES_LIMIT_MAX = 500


class SqlAuditReader:
    """Admin_Console reads of the PostgreSQL Audit_Log (``GET /api/admin/audit``, ``POST .../verify``).

    Each call uses its own session from ``sessionmaker``. :meth:`verify` runs in
    a REPEATABLE READ transaction so a concurrent purge cannot split the snapshot.
    """

    def __init__(self, sessionmaker: Callable[[], Any], log: AuditLog | None = None) -> None:
        self._maker = sessionmaker
        self.log = log or AuditLog()

    async def entries(
        self,
        *,
        limit: int = 100,
        before_seq: int | None = None,
        action: str | None = None,
        actor_id: str | None = None,
        target_id: str | None = None,
    ) -> list[AuditRecord]:
        """Newest first; ``before_seq`` pages backwards; filters are exact matches."""
        stmt = select(_LOG)
        if before_seq is not None:
            stmt = stmt.where(_LOG.c.seq < before_seq)
        if action is not None:
            stmt = stmt.where(_LOG.c.action == action)
        if actor_id is not None:
            stmt = stmt.where(_LOG.c.actor_id == actor_id)
        if target_id is not None:
            stmt = stmt.where(_LOG.c.target_id == target_id)
        stmt = stmt.order_by(_LOG.c.seq.desc()).limit(max(1, min(int(limit), ENTRIES_LIMIT_MAX)))
        async with self._maker() as session:
            rows = (await session.execute(stmt)).all()
        return [_record_from_row(row._mapping) for row in rows]

    async def verify(self) -> AuditVerification:
        async with self._maker() as session:
            # Begins the (read-only) transaction at REPEATABLE READ; closing the session ends it.
            await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            return await self.log.verify(session)


# --- in-memory backend ------------------------------------------------------------------


class AuditRecords(list):  # type: ignore[type-arg] - list[AuditRecord]
    """Snapshot of the in-memory Audit_Log, oldest first.

    A plain list (``store.records``, ``store.records[-1]``, ``== []``) that can also be
    called (``store.records()``), for tests written against either spelling.
    """

    def __call__(self) -> list[AuditRecord]:
        return list(self)


class InMemoryAuditStore:
    """Audit_Log with the same chain, verify and purge rules, held in memory (tests).

    ``append`` is serialised by a lock (the ``FOR UPDATE`` equivalent) and
    changes nothing when it fails. There is no update or delete API; the
    ``unsafe_*`` methods simulate out-of-band tampering for verification tests.
    Set ``unavailable = True`` to make writes fail like a database outage.
    """

    def __init__(self, *, clock: Callable[[], datetime] = utc_now_ms) -> None:
        self.clock = clock
        self.unavailable = False
        self._entries: dict[int, AuditRecord] = {}
        self._head: tuple[int, str] = (0, AUDIT_GENESIS_HASH)
        self._anchor: tuple[int, str] = (0, AUDIT_GENESIS_HASH)
        self._lock = asyncio.Lock()

    @property
    def head(self) -> tuple[int, str]:
        return self._head

    @property
    def anchor(self) -> tuple[int, str]:
        return self._anchor

    @property
    def records(self) -> AuditRecords:
        return AuditRecords(self._entries[seq] for seq in sorted(self._entries))

    async def append(self, entry: AuditEntry) -> AuditRecord:
        prepared = _prepare(entry, self.clock)
        async with self._lock:
            if self.unavailable:
                raise AuditWriteError("audit store unavailable")
            head_seq, head_hash = self._head
            record = _link(prepared, head_seq + 1, head_hash)
            self._entries[record.seq] = record
            self._head = (record.seq, record.hash)
            return record

    async def entries(
        self,
        *,
        limit: int = 100,
        before_seq: int | None = None,
        action: str | None = None,
        actor_id: str | None = None,
        target_id: str | None = None,
    ) -> list[AuditRecord]:
        """Same reads as :meth:`SqlAuditReader.entries`: newest first, exact-match filters."""
        bounded = max(1, min(int(limit), ENTRIES_LIMIT_MAX))
        out: list[AuditRecord] = []
        for seq in sorted(self._entries, reverse=True):
            record = self._entries[seq]
            if before_seq is not None and seq >= before_seq:
                continue
            if (action is not None and record.action != action) or (
                actor_id is not None and record.actor_id != actor_id
            ) or (target_id is not None and record.target_id != target_id):
                continue
            out.append(record)
            if len(out) >= bounded:
                break
        return out

    async def verify(self) -> AuditVerification:
        async with self._lock:
            anchor_seq, anchor_hash = self._anchor
            head_seq, head_hash = self._head
            verifier = _ChainVerifier(anchor_seq, anchor_hash)
            for seq in sorted(s for s in self._entries if anchor_seq < s <= head_seq):
                failure = verifier.feed(self._entries[seq])
                if failure is not None:
                    return failure
            return verifier.finish(head_seq, head_hash)

    async def purge(self, before: datetime) -> int:
        """Same rules as ``audit_purge(before)`` in migration 0006."""
        cutoff_ts = _aware_utc(before, "before")
        async with self._lock:
            if not self._entries:
                return 0
            newer = [seq for seq, rec in self._entries.items() if rec.ts >= cutoff_ts]
            cutoff = min(newer) - 1 if newer else max(self._entries)
            anchor_seq, anchor_hash = self._anchor
            if cutoff <= anchor_seq:
                return 0
            run = [self._entries[seq] for seq in sorted(self._entries) if seq <= cutoff]
            if len(run) != cutoff - anchor_seq:
                raise AuditPurgeError(f"chain broken between seq {anchor_seq} and {cutoff}; nothing purged")
            prev = anchor_hash
            for offset, rec in enumerate(run, start=1):
                if rec.seq != anchor_seq + offset or rec.prev_hash != prev:
                    raise AuditPurgeError(f"chain broken between seq {anchor_seq} and {cutoff}; nothing purged")
                prev = rec.hash
            following = self._entries.get(cutoff + 1)
            if following is not None and following.prev_hash != prev:
                raise AuditPurgeError(f"entry {cutoff + 1} does not chain to entry {cutoff}; nothing purged")
            for rec in run:
                del self._entries[rec.seq]
            self._anchor = (cutoff, prev)
            return len(run)

    # Test-only tampering, standing in for direct database edits that bypass the triggers.

    def unsafe_replace(self, seq: int, /, **changes: Any) -> None:
        """Overwrite fields of the row stored at ``seq``; ``changes`` may include a new ``seq`` value."""
        self._entries[seq] = replace(self._entries[seq], **changes)

    def unsafe_delete(self, seq: int) -> None:
        del self._entries[seq]


# --- adapters -------------------------------------------------------------------------------


def refusal_entry(refusal: AccessRefusal) -> AuditEntry:
    """Audit entry for an Access_Gate refusal (Req 12.3, 13.6, 7.11)."""
    return AuditEntry(
        action=ACTION_ACCESS_REFUSED,
        outcome="failure",
        actor_id=refusal.user_id,
        details={
            "reason": refusal.reason,
            "status": refusal.status,
            "code": refusal.code,
            "method": refusal.method,
            "route": refusal.route,
        },
        ts=refusal.at,
    )


def refusal_sink(
    append: Callable[[AuditEntry], Awaitable[object]],
) -> Callable[[AccessRefusal], Awaitable[None]]:
    """Wrap an append function as a ``DefaultDenyMiddleware`` audit sink.

    In-memory: ``refusal_sink(store.append)``. PostgreSQL: use
    :meth:`AuditLog.access_refusal_sink`. Errors propagate to the middleware,
    which logs them and keeps the refusal.
    """

    async def sink(refusal: AccessRefusal) -> None:
        await append(refusal_entry(refusal))

    return sink


def tamper_rejected_entry(
    *,
    actor_id: str | None,
    seq: int,
    operation: Literal["update", "delete"],
    source_ip: str | None = None,
) -> AuditEntry:
    """Entry recording a rejected attempt to change Audit_Log entry ``seq`` (Req 20.7)."""
    return AuditEntry(
        action=ACTION_TAMPER_REJECTED,
        outcome="failure",
        actor_id=actor_id,
        source_ip=source_ip,
        details={"seq": seq, "operation": operation},
    )


__all__ = [
    "ACTION_ACCESS_REFUSED",
    "ACTION_TAMPER_REJECTED",
    "ANONYMOUS_ACTOR",
    "AuditEntry",
    "AuditEntryError",
    "AuditError",
    "AuditLog",
    "AuditPurgeError",
    "AuditRecord",
    "AuditRecords",
    "AuditVerification",
    "AuditWriteError",
    "ENTRIES_LIMIT_MAX",
    "InMemoryAuditStore",
    "SqlAuditReader",
    "canonical_json",
    "chain_hash",
    "format_ts",
    "refusal_entry",
    "refusal_sink",
    "tamper_rejected_entry",
    "utc_now_ms",
]
