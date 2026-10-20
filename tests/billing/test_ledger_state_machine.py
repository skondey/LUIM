"""Stateful property test for the Credit_Ledger invariant (Req 9.5, 11.4, 11.9).

A Hypothesis ``RuleBasedStateMachine`` drives :class:`InMemoryCreditLedger` with
random sequences of purchase grants, system grants, Admin adjustments,
reservations, settlements, releases and refund reversals, and compares every
result with a small independent model kept by the test:

* the available balance equals grants + adjustments - debits - reversals -
  active reservations, both as cached by the ledger and as recomputed from the
  rows (Req 11.3, 11.9); a released reservation no longer reduces it;
* a reservation is refused (nothing written) exactly when the balance is below
  the amount or below zero, with the right shortfall; a reservation never makes
  the balance negative, and only reversals or negative adjustments can;
* settling debits ``min(actual, reserved)`` and releases the rest, so a debit
  never exceeds the reservation (Req 11.4); every reservation is closed at most
  once, and a second settle/release is refused without writing anything;
* a refund reversal removes the purchase's granted Credits minus those already
  debited (FIFO attribution, modelled here separately); reversing the same
  purchase again reverses nothing (Req 9.5);
* rows are append-only with increasing ids, and another user's reservations are
  invisible (``ReservationNotFound``) and untouched.

The ledger has no expiry operation and no idempotency-key API (webhook
de-duplication lives in the webhook layer, Property 46), so "no double apply"
is checked at ledger level through repeated settle/release/reverse calls.
"""

# Feature: paid-access-security-and-assistant, Property 47: Credit_Ledger invariant

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass

import pytest
from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import Bundle, RuleBasedStateMachine, invariant, multiple, rule

from ddi_ai.billing.ledger import (
    InMemoryCreditLedger,
    InsufficientCredits,
    LedgerChange,
    LedgerEntry,
    LedgerValueError,
    ReservationClosed,
    ReservationNotFound,
    available_balance,
    reservation_states,
)

ADMIN = "admin-1"
REASON = "manual correction in test"
OTHER_GRANT = 10
OTHER_RESERVE = 4

grant_amounts = st.integers(min_value=1, max_value=200)
reserve_amounts = st.integers(min_value=1, max_value=300)
actual_costs = st.integers(min_value=0, max_value=400)
adjust_amounts = st.one_of(st.integers(min_value=1, max_value=150), st.integers(min_value=-150, max_value=-1))


@dataclass
class _ModelReservation:
    amount: int
    open: bool = True
    debited: int = 0


class LedgerMachine(RuleBasedStateMachine):
    """**Validates: Requirements 9.5, 11.4, 11.9**"""

    purchases = Bundle("purchases")
    reservations = Bundle("reservations")

    def __init__(self) -> None:
        super().__init__()
        self.ledger = InMemoryCreditLedger()
        self.user = uuid.uuid4()

        # Independent model of the user's ledger.
        self.granted = 0
        self.adjusted = 0
        self.debited = 0
        self.reversed = 0
        self.res: dict[int, _ModelReservation] = {}
        self.sources: list[list] = []  # FIFO [purchase_id | None, credits left]
        self.granted_by: dict[uuid.UUID, int] = defaultdict(int)
        self.debited_by: dict[uuid.UUID, int] = defaultdict(int)
        self.reversed_by: dict[uuid.UUID, int] = defaultdict(int)
        self.entry_count = 0
        self.may_be_negative = False
        self.snapshot: list[LedgerEntry] = []

        # A second user whose reservation must stay invisible and untouched.
        self.other = uuid.uuid4()
        self.ledger.grant(self.other, OTHER_GRANT)
        change = self.ledger.reserve(self.other, OTHER_RESERVE)
        assert change.entry is not None
        self.foreign_rid = change.entry.id

    # --- model helpers ---------------------------------------------------------------

    @property
    def model_balance(self) -> int:
        active = sum(r.amount for r in self.res.values() if r.open)
        return self.granted + self.adjusted - self.debited - self.reversed - active

    def _consume(self, debit: int) -> None:
        """Attribute a debit to the oldest sources with Credits left."""
        left = debit
        for src in self.sources:
            if left == 0:
                break
            take = min(left, src[1])
            if take > 0:
                src[1] -= take
                left -= take
                if src[0] is not None:
                    self.debited_by[src[0]] += take

    def _written(self, change: LedgerChange, before: int) -> None:
        assert change.balance_before == before
        self.entry_count += len(change.entries)
        for e in change.entries:
            assert e.user_id == self.user

    # --- rules -------------------------------------------------------------------------

    @rule(target=purchases, amount=grant_amounts)
    def grant_purchase(self, amount: int) -> uuid.UUID:
        pid = uuid.uuid4()
        before = self.model_balance
        change = self.ledger.grant(self.user, amount, purchase_id=pid)
        self._written(change, before)
        assert len(change.entries) == 1 and change.balance == before + amount
        self.granted += amount
        self.granted_by[pid] += amount
        self.sources.append([pid, amount])
        return pid

    @rule(amount=grant_amounts)
    def grant_system(self, amount: int) -> None:
        before = self.model_balance
        change = self.ledger.grant(self.user, amount)
        self._written(change, before)
        assert len(change.entries) == 1 and change.balance == before + amount
        self.granted += amount
        self.sources.append([None, amount])

    @rule(amount=adjust_amounts)
    def adjust(self, amount: int) -> None:
        before = self.model_balance
        change = self.ledger.adjust(self.user, amount, actor_id=ADMIN, reason=REASON)
        self._written(change, before)
        assert len(change.entries) == 1 and change.balance == before + amount
        self.adjusted += amount
        if amount > 0:
            self.sources.append([None, amount])
        else:
            self.may_be_negative = True

    @rule(target=reservations, amount=reserve_amounts)
    def reserve(self, amount: int):
        before = self.model_balance
        if before < 0 or before < amount:
            with pytest.raises(InsufficientCredits) as info:
                self.ledger.reserve(self.user, amount, run_id=uuid.uuid4())
            err = info.value
            assert err.available == before
            assert err.requested == amount
            assert err.shortfall == amount - before
            assert err.negative_balance == (before < 0)
            return multiple()
        change = self.ledger.reserve(self.user, amount, run_id=uuid.uuid4())
        self._written(change, before)
        entry = change.entry
        assert entry is not None and len(change.entries) == 1
        assert entry.kind == "reserve" and entry.amount == amount
        assert change.balance == before - amount >= 0
        self.res[entry.id] = _ModelReservation(amount=amount)
        return entry.id

    @rule(rid=reservations, actual=actual_costs)
    def settle(self, rid: int, actual: int) -> None:
        r = self.res[rid]
        before = self.model_balance
        if not r.open:
            with pytest.raises(ReservationClosed):
                self.ledger.settle(self.user, rid, actual)
            return
        change = self.ledger.settle(self.user, rid, actual)
        self._written(change, before)
        debit = min(actual, r.amount)
        release = r.amount - debit
        assert change.debited == debit <= r.amount
        assert change.released == release
        assert change.uncovered == actual - debit
        assert len(change.entries) == int(debit > 0) + int(release > 0)
        assert all(e.reservation_id == rid for e in change.entries)
        assert change.balance == before + release
        r.open = False
        r.debited = debit
        self.debited += debit
        self._consume(debit)

    @rule(rid=reservations)
    def release(self, rid: int) -> None:
        r = self.res[rid]
        before = self.model_balance
        if not r.open:
            with pytest.raises(ReservationClosed):
                self.ledger.release(self.user, rid)
            return
        change = self.ledger.release(self.user, rid)
        self._written(change, before)
        assert change.debited == 0 and change.released == r.amount and len(change.entries) == 1
        assert change.balance == before + r.amount
        r.open = False

    @rule(pid=purchases)
    def reverse(self, pid: uuid.UUID) -> None:
        before = self.model_balance
        expected = max(0, self.granted_by[pid] - self.debited_by[pid] - self.reversed_by[pid])
        change = self.ledger.reverse(self.user, pid)
        self._written(change, before)
        assert change.reversed == expected
        assert len(change.entries) == (1 if expected else 0)
        assert change.balance == before - expected
        if expected:
            for src in self.sources:
                if src[0] == pid:
                    src[1] = 0
            self.reversed_by[pid] += expected
            self.reversed += expected
            self.may_be_negative = True
        assert self.reversed_by[pid] <= self.granted_by[pid]

    @rule(rid=reservations, actual=actual_costs)
    def settle_as_other_user(self, rid: int, actual: int) -> None:
        with pytest.raises(ReservationNotFound):
            self.ledger.settle(self.other, rid, actual)

    @rule()
    def release_foreign_reservation(self) -> None:
        with pytest.raises(ReservationNotFound):
            self.ledger.release(self.user, self.foreign_rid)

    @rule(amount=st.integers(min_value=-5, max_value=0))
    def reserve_invalid_amount(self, amount: int) -> None:
        with pytest.raises(LedgerValueError):
            self.ledger.reserve(self.user, amount)

    # --- invariants ----------------------------------------------------------------------

    @invariant()
    def balance_equals_entries_and_model(self) -> None:
        entries = self.ledger.entries(self.user)
        assert len(entries) == self.entry_count
        assert entries[: len(self.snapshot)] == self.snapshot  # append-only
        ids = [e.id for e in entries]
        assert ids == sorted(set(ids))
        self.snapshot = entries
        balance = self.ledger.balance(self.user)
        assert balance == available_balance(entries) == self.ledger.recompute(self.user)
        assert balance == self.model_balance
        if not self.may_be_negative:
            assert balance >= 0

    @invariant()
    def reservations_close_exactly_once(self) -> None:
        entries = self.ledger.entries(self.user)
        states = reservation_states(entries)
        assert set(states) == set(self.res)
        for rid, state in states.items():
            model = self.res[rid]
            assert state.amount == model.amount
            assert state.active == (model.amount if model.open else 0)
            settling = [e for e in entries if e.reservation_id == rid]
            debits = [e.amount for e in settling if e.kind == "debit"]
            releases = [e.amount for e in settling if e.kind == "release"]
            assert len(debits) <= 1 and len(releases) <= 1
            assert sum(debits) == model.debited <= model.amount
            assert sum(debits) + sum(releases) == (0 if model.open else model.amount)

    @invariant()
    def other_user_untouched(self) -> None:
        assert self.ledger.balance(self.other) == OTHER_GRANT - OTHER_RESERVE
        assert len(self.ledger.entries(self.other)) == 2


LedgerMachine.TestCase.settings = settings(
    max_examples=100,
    stateful_step_count=40,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
TestLedgerStateMachine = LedgerMachine.TestCase
