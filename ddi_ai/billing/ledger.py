"""Credit_Ledger: append-only Credit accounting with atomic reservations (Req 9.5, 9.6, 11.2-11.4, 11.9, 13.1).

Model
    Every change is a new ``credit_ledger`` row; rows are never updated. Amounts
    are positive magnitudes except ``adjust``, which is signed. For a reservation
    ``r``::

        settled(r) = sum(debit.amount + release.amount  where reservation_id = r)
        active(r)  = r.amount - settled(r)                      (always >= 0)
        available  = sum(grant) + sum(adjust) - sum(debit) - sum(reversal) - sum_r active(r)

    So a reserve lowers ``available`` by its amount, a release gives the amount
    back, a debit moves Credits from "reserved" to "spent" (no change to
    ``available``) and a released reservation no longer reduces the balance
    (Req 11.9). :func:`available_balance` is the formula; :func:`balance_delta`
    is its per-row change, used to keep the cached ``credit_accounts.available``
    in step with every insert.

Operations (same names and rules on both backends)
    ``grant``    add Credits (purchase, subscription invoice or system grant).
    ``reserve``  hold Credits for a Program_Builder run. Refused with
                 :class:`InsufficientCredits` (carrying the shortfall) when the
                 balance is below the amount or below zero (Req 9.6, 11.3); no row
                 is written then.
    ``settle``   debit ``min(actual, active)`` and release the rest, so a debit
                 never exceeds what was reserved (Req 11.4). Additional approved
                 Credits (Req 11.5) are separate reservations, settled one by one.
    ``release``  give back the whole active remainder of a reservation.
    ``reverse``  refund/chargeback: remove the Credits a purchase granted minus
                 those already debited (Req 9.5). May leave the balance negative.
    ``adjust``   signed Admin adjustment, -100,000..+100,000, non-zero, with a
                 10-500 character reason (Req 13.1).
    ``balance``  the cached available balance (0 for a user with no account row).

Debit attribution for reversals
    Credits are fungible, so "Credits of purchase P already debited" uses a fixed
    first-in-first-out rule (:func:`debited_by_purchase`): grants and positive
    adjustments are sources in ledger order; each debit consumes the oldest
    sources with Credits left. A reversal of P empties P's sources. Negative
    adjustments and other reversals lower the balance but are not attributed, so
    a reversal is never smaller than "granted minus debited" for that purchase.
    Reversing the same purchase twice reverses nothing the second time.

Backends
    :class:`CreditLedger` runs on PostgreSQL (tables and append-only trigger from
    migration 0007). It is stateless: every method takes the caller's
    ``AsyncSession`` and never commits, so a ledger change, the webhook or admin
    action that caused it and its Audit_Log entry commit or roll back together
    (Req 9.9, 13.2). Each operation first locks the user's ``credit_accounts`` row
    ``FOR UPDATE`` (creating it at 0 if missing), so the balance check, the insert
    and the ``available`` update are one atomic step and concurrent reservations
    for one user can never exceed the balance (Req 11.2).

    :class:`InMemoryCreditLedger` has the same semantics behind a
    ``threading.Lock`` (the ``FOR UPDATE`` equivalent), for tests and DB-less
    development. Its methods are synchronous and take no session.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

__all__ = [
    "ADJUST_MAX",
    "ADJUST_MIN",
    "LEDGER_KINDS",
    "REASON_MAX",
    "REASON_MIN",
    "SETTLING_KINDS",
    "SYSTEM_ACTOR",
    "CreditLedger",
    "InMemoryCreditLedger",
    "InsufficientCredits",
    "LedgerChange",
    "LedgerEntry",
    "LedgerError",
    "LedgerKind",
    "LedgerValueError",
    "ReservationClosed",
    "ReservationNotFound",
    "ReservationState",
    "available_balance",
    "balance_delta",
    "check_reserve",
    "debited_by_purchase",
    "reservation_states",
    "reversible_credits",
    "split_settlement",
]

LedgerKind = Literal["grant", "reserve", "debit", "release", "reversal", "adjust"]
# Same values as ddi_ai.db.tables.CREDIT_LEDGER_KINDS / CREDIT_SETTLING_KINDS
# (not imported so the pure model stays free of SQLAlchemy).
LEDGER_KINDS: tuple[str, ...] = ("grant", "reserve", "debit", "release", "reversal", "adjust")
SETTLING_KINDS: tuple[str, ...] = ("debit", "release")

SYSTEM_ACTOR = "system"  # actor_id for webhook and metering entries
ACTOR_MAX = 64  # credit_ledger.actor_id is VARCHAR(64)
REASON_MIN = 10  # Admin reason bounds (Req 13.1, 13.5)
REASON_MAX = 500  # credit_ledger.reason is VARCHAR(500)
ADJUST_MIN = -100_000
ADJUST_MAX = 100_000
AMOUNT_MAX = 2**63 - 1  # BIGINT


# --- errors ---------------------------------------------------------------------------


class LedgerError(Exception):
    """Base class: the ledger operation was refused and nothing was written."""


class LedgerValueError(LedgerError, ValueError):
    """An argument is invalid (amount, reason, actor or id)."""


class InsufficientCredits(LedgerError):
    """``reserve`` refused: the balance is below the amount or below zero (Req 9.6, 11.3).

    ``shortfall`` is the number of Credits the user must add before the
    reservation would succeed (``requested - available``); ``negative_balance``
    tells the caller to show the Req 9.6 message with the negative balance.
    """

    def __init__(self, *, available: int, requested: int) -> None:
        self.available = available
        self.requested = requested
        self.shortfall = requested - available
        self.negative_balance = available < 0
        super().__init__(
            f"insufficient credits: available {available}, requested {requested}, shortfall {self.shortfall}"
        )


class ReservationNotFound(LedgerError):
    """No ``reserve`` entry with that id belongs to the user (also hides other users' entries)."""


class ReservationClosed(LedgerError):
    """The reservation has already been fully debited or released."""


# --- pure model -------------------------------------------------------------------------


@dataclass(frozen=True)
class LedgerEntry:
    """One ``credit_ledger`` row."""

    id: int
    user_id: uuid.UUID
    kind: str
    amount: int
    actor_id: str
    created_at: datetime
    reservation_id: int | None = None
    purchase_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    reason: str | None = None


@dataclass(frozen=True)
class ReservationState:
    """A reservation and how much of it is still held."""

    id: int
    amount: int
    settled: int
    run_id: uuid.UUID | None = None

    @property
    def active(self) -> int:
        return self.amount - self.settled


@dataclass(frozen=True)
class LedgerChange:
    """Result of a ledger operation: the rows written and the balance before and after.

    ``entries`` is empty when nothing was owed (a reversal of a fully debited or
    already reversed purchase). ``uncovered`` is the part of a settlement's
    actual cost above the active reservation, which was not debited (Req 11.4).
    """

    entries: tuple[LedgerEntry, ...]
    balance_before: int
    balance: int
    uncovered: int = 0

    @property
    def entry(self) -> LedgerEntry | None:
        """The single row of a grant/reserve/adjust/reverse (``None`` if nothing was written)."""
        return self.entries[0] if self.entries else None

    def _total(self, kind: str) -> int:
        return sum(e.amount for e in self.entries if e.kind == kind)

    @property
    def debited(self) -> int:
        return self._total("debit")

    @property
    def released(self) -> int:
        return self._total("release")

    @property
    def reversed(self) -> int:
        return self._total("reversal")


def balance_delta(kind: str, amount: int) -> int:
    """Change to ``available`` caused by one row (the per-row form of the balance formula)."""
    if kind in ("grant", "adjust", "release"):
        return amount
    if kind in ("reserve", "reversal"):
        return -amount
    if kind == "debit":
        return 0  # -debit, and active(r) shrinks by the same amount
    raise LedgerValueError(f"unknown ledger kind {kind!r}")


def reservation_states(entries: Iterable[LedgerEntry]) -> dict[int, ReservationState]:
    """Every reservation in ``entries`` with its settled total."""
    rows = list(entries)
    settled: dict[int, int] = {}
    for e in rows:
        if e.kind in SETTLING_KINDS and e.reservation_id is not None:
            settled[e.reservation_id] = settled.get(e.reservation_id, 0) + e.amount
    return {
        e.id: ReservationState(id=e.id, amount=e.amount, settled=settled.get(e.id, 0), run_id=e.run_id)
        for e in rows
        if e.kind == "reserve"
    }


def available_balance(entries: Iterable[LedgerEntry]) -> int:
    """``sum(grant) + sum(adjust) - sum(debit) - sum(reversal) - sum_r active(r)`` (Req 11.3, 11.9)."""
    rows = list(entries)
    totals = dict.fromkeys(LEDGER_KINDS, 0)
    for e in rows:
        totals[e.kind] += e.amount
    active = sum(r.active for r in reservation_states(rows).values())
    return totals["grant"] + totals["adjust"] - totals["debit"] - totals["reversal"] - active


def debited_by_purchase(entries: Iterable[LedgerEntry]) -> dict[uuid.UUID, int]:
    """Credits of each purchase already debited, by FIFO attribution (see module docstring)."""
    sources: list[list[Any]] = []  # [purchase_id | None, credits left]
    debited: dict[uuid.UUID, int] = {}
    for e in sorted(entries, key=lambda x: x.id):
        if e.kind == "grant" or (e.kind == "adjust" and e.amount > 0):
            sources.append([e.purchase_id, e.amount])
        elif e.kind == "debit":
            left = e.amount
            for src in sources:
                if left == 0:
                    break
                take = min(left, src[1])
                if take > 0:
                    src[1] -= take
                    left -= take
                    if src[0] is not None:
                        debited[src[0]] = debited.get(src[0], 0) + take
        elif e.kind == "reversal" and e.purchase_id is not None:
            for src in sources:
                if src[0] == e.purchase_id:
                    src[1] = 0
    return debited


def reversible_credits(entries: Iterable[LedgerEntry], purchase_id: uuid.UUID) -> int:
    """Credits a refund of ``purchase_id`` must reverse: granted - already debited - already reversed (Req 9.5)."""
    rows = list(entries)
    granted = sum(e.amount for e in rows if e.kind == "grant" and e.purchase_id == purchase_id)
    reversed_ = sum(e.amount for e in rows if e.kind == "reversal" and e.purchase_id == purchase_id)
    debited = debited_by_purchase(rows).get(purchase_id, 0)
    return max(0, granted - debited - reversed_)


def check_reserve(available: int, amount: int) -> None:
    """Raise :class:`InsufficientCredits` unless ``amount`` can be reserved from ``available``."""
    if available < 0 or available < amount:
        raise InsufficientCredits(available=available, requested=amount)


def split_settlement(active: int, actual: int) -> tuple[int, int, int]:
    """``(debit, release, uncovered)`` for settling ``actual`` Credits against an active reservation."""
    debit = min(actual, active)
    return debit, active - debit, actual - debit


# --- validation ---------------------------------------------------------------------------


def _uuid(value: object, name: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError) as exc:
        raise LedgerValueError(f"{name} must be a UUID") from exc


def _opt_uuid(value: object | None, name: str) -> uuid.UUID | None:
    return None if value is None else _uuid(value, name)


def _whole(value: object, name: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise LedgerValueError(f"{name} must be a whole number")
    if value < minimum or value > AMOUNT_MAX:
        raise LedgerValueError(f"{name} must be between {minimum} and {AMOUNT_MAX}")
    return value


def _reservation_id(value: object) -> int:
    return _whole(value, "reservation_id", minimum=1)


def _actor(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > ACTOR_MAX:
        raise LedgerValueError(f"actor_id must be 1-{ACTOR_MAX} characters")
    return value


def _opt_reason(value: object | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise LedgerValueError("reason must be text")
    text = value.strip()
    if len(text) > REASON_MAX:
        raise LedgerValueError(f"reason must be at most {REASON_MAX} characters")
    return text or None


def _admin_reason(value: object) -> str:
    text = _opt_reason(value)
    if text is None or len(text) < REASON_MIN:
        raise LedgerValueError(f"reason must be {REASON_MIN}-{REASON_MAX} characters")
    return text


def _adjust_amount(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise LedgerValueError("amount must be a whole number")
    if value == 0 or not ADJUST_MIN <= value <= ADJUST_MAX:
        raise LedgerValueError(f"amount must be non-zero and between {ADJUST_MIN} and {ADJUST_MAX}")
    return value


@dataclass(frozen=True)
class _Row:
    """A validated row about to be inserted (no id or timestamp yet)."""

    kind: str
    amount: int
    actor_id: str
    reservation_id: int | None = None
    purchase_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    reason: str | None = None


def _settlement_rows(
    state: ReservationState, actual: int | None, actor_id: str
) -> tuple[list[_Row], int]:
    """Rows that settle ``state`` (``actual=None`` releases everything) and the uncovered cost."""
    if state.active <= 0:
        raise ReservationClosed(f"reservation {state.id} is already settled")
    if actual is None:
        debit, release, uncovered = 0, state.active, 0
    else:
        debit, release, uncovered = split_settlement(state.active, actual)
    rows = [
        _Row(kind=kind, amount=amount, actor_id=actor_id, reservation_id=state.id, run_id=state.run_id)
        for kind, amount in (("debit", debit), ("release", release))
        if amount > 0
    ]
    return rows, uncovered


# --- PostgreSQL backend ---------------------------------------------------------------------


def _tables() -> tuple[Any, Any]:
    from ddi_ai.db.tables import CreditAccount, CreditLedgerEntry

    return CreditAccount.__table__, CreditLedgerEntry.__table__


def _entry_from_row(row: Mapping[str, Any]) -> LedgerEntry:
    return LedgerEntry(
        id=int(row["id"]),
        user_id=row["user_id"],
        kind=row["kind"],
        amount=int(row["amount"]),
        actor_id=row["actor_id"],
        created_at=row["created_at"],
        reservation_id=None if row["reservation_id"] is None else int(row["reservation_id"]),
        purchase_id=row["purchase_id"],
        run_id=row["run_id"],
        reason=row["reason"],
    )


class CreditLedger:
    """Credit_Ledger on PostgreSQL. Stateless; runs in the caller's transaction and never commits.

    SQLAlchemy errors propagate unchanged; the caller rolls back. Ledger
    refusals (:class:`LedgerError`) are raised before anything is written, but
    the account row lock is held until the caller's transaction ends.
    """

    async def _lock_account(self, session: AsyncSession, user_id: uuid.UUID) -> int:
        """Create the account row at 0 if missing, lock it ``FOR UPDATE`` and return ``available``."""
        from sqlalchemy import select
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        accounts, _ = _tables()
        await session.execute(
            pg_insert(accounts)
            .values(user_id=user_id, available=0)
            .on_conflict_do_nothing(index_elements=[accounts.c.user_id])
        )
        available = (
            await session.execute(
                select(accounts.c.available).where(accounts.c.user_id == user_id).with_for_update()
            )
        ).scalar_one()
        return int(available)

    async def _write(
        self, session: AsyncSession, user_id: uuid.UUID, before: int, rows: list[_Row], uncovered: int = 0
    ) -> LedgerChange:
        """Insert ``rows`` and update ``available`` (account row already locked)."""
        from sqlalchemy import func, insert, update

        accounts, ledger = _tables()
        written: list[LedgerEntry] = []
        balance = before
        for row in rows:
            result = await session.execute(
                insert(ledger)
                .values(
                    user_id=user_id,
                    kind=row.kind,
                    amount=row.amount,
                    reservation_id=row.reservation_id,
                    purchase_id=row.purchase_id,
                    run_id=row.run_id,
                    actor_id=row.actor_id,
                    reason=row.reason,
                )
                .returning(ledger.c.id, ledger.c.created_at)
            )
            inserted = result.one()
            written.append(
                LedgerEntry(
                    id=int(inserted.id),
                    user_id=user_id,
                    kind=row.kind,
                    amount=row.amount,
                    actor_id=row.actor_id,
                    created_at=inserted.created_at,
                    reservation_id=row.reservation_id,
                    purchase_id=row.purchase_id,
                    run_id=row.run_id,
                    reason=row.reason,
                )
            )
            balance += balance_delta(row.kind, row.amount)
        if balance != before:
            await session.execute(
                update(accounts)
                .where(accounts.c.user_id == user_id)
                .values(available=balance, updated_at=func.now())
            )
        return LedgerChange(entries=tuple(written), balance_before=before, balance=balance, uncovered=uncovered)

    async def _reservation(
        self, session: AsyncSession, user_id: uuid.UUID, reservation_id: int
    ) -> ReservationState:
        from sqlalchemy import func, select

        _, ledger = _tables()
        reserve = (
            await session.execute(
                select(ledger.c.id, ledger.c.amount, ledger.c.run_id).where(
                    ledger.c.id == reservation_id,
                    ledger.c.user_id == user_id,
                    ledger.c.kind == "reserve",
                )
            )
        ).one_or_none()
        if reserve is None:
            raise ReservationNotFound(f"reservation {reservation_id} not found")
        settled = (
            await session.execute(
                select(func.coalesce(func.sum(ledger.c.amount), 0)).where(
                    ledger.c.reservation_id == reservation_id,
                    ledger.c.kind.in_(SETTLING_KINDS),
                )
            )
        ).scalar_one()
        return ReservationState(
            id=int(reserve.id), amount=int(reserve.amount), settled=int(settled), run_id=reserve.run_id
        )

    async def entries(self, session: AsyncSession, user_id: object) -> list[LedgerEntry]:
        """All of the user's ledger rows in insertion order."""
        from sqlalchemy import select

        _, ledger = _tables()
        uid = _uuid(user_id, "user_id")
        rows = (
            await session.execute(select(ledger).where(ledger.c.user_id == uid).order_by(ledger.c.id))
        ).all()
        return [_entry_from_row(r._mapping) for r in rows]

    async def balance(self, session: AsyncSession, user_id: object) -> int:
        """Cached available balance (0 when the user has no account row yet)."""
        from sqlalchemy import select

        accounts, _ = _tables()
        uid = _uuid(user_id, "user_id")
        value = (
            await session.execute(select(accounts.c.available).where(accounts.c.user_id == uid))
        ).scalar_one_or_none()
        return 0 if value is None else int(value)

    async def recompute(self, session: AsyncSession, user_id: object) -> int:
        """Balance recomputed from the ledger rows (for consistency checks)."""
        return available_balance(await self.entries(session, user_id))

    async def grant(
        self,
        session: AsyncSession,
        user_id: object,
        amount: int,
        *,
        actor_id: str = SYSTEM_ACTOR,
        purchase_id: object | None = None,
        reason: str | None = None,
    ) -> LedgerChange:
        uid = _uuid(user_id, "user_id")
        row = _Row(
            kind="grant",
            amount=_whole(amount, "amount", minimum=1),
            actor_id=_actor(actor_id),
            purchase_id=_opt_uuid(purchase_id, "purchase_id"),
            reason=_opt_reason(reason),
        )
        before = await self._lock_account(session, uid)
        return await self._write(session, uid, before, [row])

    async def reserve(
        self,
        session: AsyncSession,
        user_id: object,
        amount: int,
        *,
        actor_id: str = SYSTEM_ACTOR,
        run_id: object | None = None,
    ) -> LedgerChange:
        """Atomically check the balance and reserve ``amount`` (Req 11.2, 11.3, 9.6)."""
        uid = _uuid(user_id, "user_id")
        row = _Row(
            kind="reserve",
            amount=_whole(amount, "amount", minimum=1),
            actor_id=_actor(actor_id),
            run_id=_opt_uuid(run_id, "run_id"),
        )
        before = await self._lock_account(session, uid)
        check_reserve(before, row.amount)
        return await self._write(session, uid, before, [row])

    async def settle(
        self,
        session: AsyncSession,
        user_id: object,
        reservation_id: int,
        actual: int,
        *,
        actor_id: str = SYSTEM_ACTOR,
    ) -> LedgerChange:
        """Debit ``min(actual, active)`` and release the rest of the reservation (Req 11.4)."""
        uid = _uuid(user_id, "user_id")
        rid = _reservation_id(reservation_id)
        actual = _whole(actual, "actual", minimum=0)
        actor = _actor(actor_id)
        before = await self._lock_account(session, uid)
        rows, uncovered = _settlement_rows(await self._reservation(session, uid, rid), actual, actor)
        return await self._write(session, uid, before, rows, uncovered)

    async def release(
        self,
        session: AsyncSession,
        user_id: object,
        reservation_id: int,
        *,
        actor_id: str = SYSTEM_ACTOR,
    ) -> LedgerChange:
        """Release the whole active remainder of the reservation."""
        uid = _uuid(user_id, "user_id")
        rid = _reservation_id(reservation_id)
        actor = _actor(actor_id)
        before = await self._lock_account(session, uid)
        rows, _ = _settlement_rows(await self._reservation(session, uid, rid), None, actor)
        return await self._write(session, uid, before, rows)

    async def reverse(
        self,
        session: AsyncSession,
        user_id: object,
        purchase_id: object,
        *,
        actor_id: str = SYSTEM_ACTOR,
        reason: str | None = None,
    ) -> LedgerChange:
        """Reverse the purchase's granted Credits minus those already debited (Req 9.5)."""
        uid = _uuid(user_id, "user_id")
        pid = _uuid(purchase_id, "purchase_id")
        actor = _actor(actor_id)
        note = _opt_reason(reason)
        before = await self._lock_account(session, uid)
        amount = reversible_credits(await self.entries(session, uid), pid)
        rows = (
            [_Row(kind="reversal", amount=amount, actor_id=actor, purchase_id=pid, reason=note)]
            if amount > 0
            else []
        )
        return await self._write(session, uid, before, rows)

    async def adjust(
        self,
        session: AsyncSession,
        user_id: object,
        amount: int,
        *,
        actor_id: str,
        reason: str,
    ) -> LedgerChange:
        """Signed Admin adjustment with a 10-500 character reason (Req 13.1)."""
        uid = _uuid(user_id, "user_id")
        row = _Row(
            kind="adjust", amount=_adjust_amount(amount), actor_id=_actor(actor_id), reason=_admin_reason(reason)
        )
        before = await self._lock_account(session, uid)
        return await self._write(session, uid, before, [row])


# --- in-memory backend ---------------------------------------------------------------------


def _utc_now() -> datetime:
    return datetime.now(UTC)


class InMemoryCreditLedger:
    """Thread-safe in-memory Credit_Ledger with the same rules as :class:`CreditLedger`.

    One lock serialises all operations (the ``FOR UPDATE`` equivalent), so each
    operation's check, inserts and balance update are atomic. Entry ids are
    global and increasing, like ``BIGSERIAL``. There is no update or delete API.
    """

    def __init__(self, *, clock: Callable[[], datetime] = _utc_now) -> None:
        self.clock = clock
        self._entries: dict[uuid.UUID, list[LedgerEntry]] = {}
        self._available: dict[uuid.UUID, int] = {}
        self._next_id = 1
        self._lock = threading.Lock()

    # Reads

    def entries(self, user_id: object) -> list[LedgerEntry]:
        uid = _uuid(user_id, "user_id")
        with self._lock:
            return list(self._entries.get(uid, ()))

    def balance(self, user_id: object) -> int:
        uid = _uuid(user_id, "user_id")
        with self._lock:
            return self._available.get(uid, 0)

    def recompute(self, user_id: object) -> int:
        return available_balance(self.entries(user_id))

    # Writes (caller holds self._lock)

    def _write(self, uid: uuid.UUID, rows: list[_Row], uncovered: int = 0) -> LedgerChange:
        before = self._available.get(uid, 0)
        now = self.clock()
        written: list[LedgerEntry] = []
        balance = before
        for row in rows:
            written.append(
                LedgerEntry(
                    id=self._next_id,
                    user_id=uid,
                    kind=row.kind,
                    amount=row.amount,
                    actor_id=row.actor_id,
                    created_at=now,
                    reservation_id=row.reservation_id,
                    purchase_id=row.purchase_id,
                    run_id=row.run_id,
                    reason=row.reason,
                )
            )
            self._next_id += 1
            balance += balance_delta(row.kind, row.amount)
        self._entries.setdefault(uid, []).extend(written)
        self._available[uid] = balance
        return LedgerChange(entries=tuple(written), balance_before=before, balance=balance, uncovered=uncovered)

    def _reservation(self, uid: uuid.UUID, reservation_id: int) -> ReservationState:
        state = reservation_states(self._entries.get(uid, ())).get(reservation_id)
        if state is None:
            raise ReservationNotFound(f"reservation {reservation_id} not found")
        return state

    def grant(
        self,
        user_id: object,
        amount: int,
        *,
        actor_id: str = SYSTEM_ACTOR,
        purchase_id: object | None = None,
        reason: str | None = None,
    ) -> LedgerChange:
        uid = _uuid(user_id, "user_id")
        row = _Row(
            kind="grant",
            amount=_whole(amount, "amount", minimum=1),
            actor_id=_actor(actor_id),
            purchase_id=_opt_uuid(purchase_id, "purchase_id"),
            reason=_opt_reason(reason),
        )
        with self._lock:
            return self._write(uid, [row])

    def reserve(
        self,
        user_id: object,
        amount: int,
        *,
        actor_id: str = SYSTEM_ACTOR,
        run_id: object | None = None,
    ) -> LedgerChange:
        uid = _uuid(user_id, "user_id")
        row = _Row(
            kind="reserve",
            amount=_whole(amount, "amount", minimum=1),
            actor_id=_actor(actor_id),
            run_id=_opt_uuid(run_id, "run_id"),
        )
        with self._lock:
            check_reserve(self._available.get(uid, 0), row.amount)
            return self._write(uid, [row])

    def settle(
        self,
        user_id: object,
        reservation_id: int,
        actual: int,
        *,
        actor_id: str = SYSTEM_ACTOR,
    ) -> LedgerChange:
        uid = _uuid(user_id, "user_id")
        rid = _reservation_id(reservation_id)
        actual = _whole(actual, "actual", minimum=0)
        actor = _actor(actor_id)
        with self._lock:
            rows, uncovered = _settlement_rows(self._reservation(uid, rid), actual, actor)
            return self._write(uid, rows, uncovered)

    def release(self, user_id: object, reservation_id: int, *, actor_id: str = SYSTEM_ACTOR) -> LedgerChange:
        uid = _uuid(user_id, "user_id")
        rid = _reservation_id(reservation_id)
        actor = _actor(actor_id)
        with self._lock:
            rows, _ = _settlement_rows(self._reservation(uid, rid), None, actor)
            return self._write(uid, rows)

    def reverse(
        self,
        user_id: object,
        purchase_id: object,
        *,
        actor_id: str = SYSTEM_ACTOR,
        reason: str | None = None,
    ) -> LedgerChange:
        uid = _uuid(user_id, "user_id")
        pid = _uuid(purchase_id, "purchase_id")
        actor = _actor(actor_id)
        note = _opt_reason(reason)
        with self._lock:
            amount = reversible_credits(self._entries.get(uid, ()), pid)
            rows = (
                [_Row(kind="reversal", amount=amount, actor_id=actor, purchase_id=pid, reason=note)]
                if amount > 0
                else []
            )
            return self._write(uid, rows)

    def adjust(self, user_id: object, amount: int, *, actor_id: str, reason: str) -> LedgerChange:
        uid = _uuid(user_id, "user_id")
        row = _Row(
            kind="adjust", amount=_adjust_amount(amount), actor_id=_actor(actor_id), reason=_admin_reason(reason)
        )
        with self._lock:
            return self._write(uid, [row])
