"""Credit_Ledger (task 9.3): example tests on the pure model and the in-memory ledger.

Covers Req 9.5 (refund reversal = granted - already debited), 9.6 (negative
balance blocks reservations), 11.2 (atomic check-and-reserve under threads),
11.3 (refusal with the shortfall, no reservation), 11.4 (debit capped at the
reservation, rest released), 11.9 (balance formula) and 13.1 (signed admin
adjustments with a reason, append-only rows).
"""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime

import pytest

from ddi_ai.billing.ledger import (
    InMemoryCreditLedger,
    InsufficientCredits,
    LedgerEntry,
    LedgerValueError,
    ReservationClosed,
    ReservationNotFound,
    available_balance,
    balance_delta,
    debited_by_purchase,
    reversible_credits,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
ADMIN = "admin-1"
REASON = "support case 1234: comp credits"


@pytest.fixture
def ledger() -> InMemoryCreditLedger:
    return InMemoryCreditLedger(clock=lambda: T0)


@pytest.fixture
def user() -> uuid.UUID:
    return uuid.uuid4()


def _assert_consistent(ledger: InMemoryCreditLedger, user: uuid.UUID) -> None:
    assert ledger.balance(user) == ledger.recompute(user)


# --- pure model ---------------------------------------------------------------------------


def _e(id_: int, kind: str, amount: int, **kw) -> LedgerEntry:
    return LedgerEntry(id=id_, user_id=uuid.UUID(int=1), kind=kind, amount=amount, actor_id="system",
                       created_at=T0, **kw)


def test_balance_formula_counts_only_active_reservations() -> None:
    entries = [
        _e(1, "grant", 100),
        _e(2, "adjust", -10, reason=REASON),
        _e(3, "reserve", 40),
        _e(4, "debit", 25, reservation_id=3),
        _e(5, "release", 15, reservation_id=3),  # reservation 3 fully settled
        _e(6, "reserve", 20),  # still active
        _e(7, "reversal", 5),
    ]
    # 100 - 10 - 25 - 5 - 20
    assert available_balance(entries) == 40
    assert sum(balance_delta(e.kind, e.amount) for e in entries) == 40


def test_debit_attribution_is_fifo_and_skips_reversed_purchases() -> None:
    p1, p2 = uuid.uuid4(), uuid.uuid4()
    entries = [
        _e(1, "grant", 10, purchase_id=p1),
        _e(2, "grant", 10, purchase_id=p2),
        _e(3, "reserve", 15),
        _e(4, "debit", 15, reservation_id=3),
    ]
    assert debited_by_purchase(entries) == {p1: 10, p2: 5}
    assert reversible_credits(entries, p1) == 0
    assert reversible_credits(entries, p2) == 5
    entries.append(_e(5, "reversal", 5, purchase_id=p2))
    assert reversible_credits(entries, p2) == 0


# --- operations -----------------------------------------------------------------------------


def test_reserve_and_settle_debit_actual_and_release_rest(ledger, user) -> None:
    ledger.grant(user, 100, purchase_id=uuid.uuid4())
    run = uuid.uuid4()
    held = ledger.reserve(user, 30, run_id=run)
    assert (held.balance_before, held.balance) == (100, 70)
    rid = held.entry.id

    done = ledger.settle(user, rid, 12)
    assert (done.debited, done.released, done.uncovered) == (12, 18, 0)
    assert all(e.reservation_id == rid and e.run_id == run for e in done.entries)
    assert ledger.balance(user) == 88
    _assert_consistent(ledger, user)

    with pytest.raises(ReservationClosed):
        ledger.settle(user, rid, 1)


def test_settle_never_debits_more_than_reserved(ledger, user) -> None:
    ledger.grant(user, 50)
    rid = ledger.reserve(user, 10).entry.id
    done = ledger.settle(user, rid, 25)
    assert (done.debited, done.released, done.uncovered) == (10, 0, 15)
    assert ledger.balance(user) == 40
    _assert_consistent(ledger, user)


def test_reserve_refuses_shortfall_without_writing(ledger, user) -> None:
    ledger.grant(user, 5)
    with pytest.raises(InsufficientCredits) as exc:
        ledger.reserve(user, 8)
    assert (exc.value.available, exc.value.requested, exc.value.shortfall) == (5, 8, 3)
    assert exc.value.negative_balance is False
    assert [e.kind for e in ledger.entries(user)] == ["grant"]
    assert ledger.balance(user) == 5


def test_refund_reversal_can_go_negative_and_blocks_reservations(ledger, user) -> None:
    purchase = uuid.uuid4()
    ledger.grant(user, 10, purchase_id=purchase)
    rid = ledger.reserve(user, 8).entry.id

    rev = ledger.reverse(user, purchase)
    assert rev.reversed == 10  # nothing debited yet: the whole grant is reversed
    assert rev.balance == -8

    with pytest.raises(InsufficientCredits) as exc:
        ledger.reserve(user, 1)
    assert exc.value.negative_balance is True
    assert exc.value.shortfall == 9

    assert ledger.release(user, rid).released == 8
    assert ledger.balance(user) == 0
    assert ledger.reverse(user, purchase).entries == ()  # already reversed
    ledger.adjust(user, 5, actor_id=ADMIN, reason=REASON)
    assert ledger.reserve(user, 1).balance == 4
    _assert_consistent(ledger, user)


def test_reversal_excludes_credits_already_debited(ledger, user) -> None:
    purchase = uuid.uuid4()
    ledger.grant(user, 20, purchase_id=purchase)
    rid = ledger.reserve(user, 15).entry.id
    ledger.settle(user, rid, 6)
    rev = ledger.reverse(user, purchase)
    assert rev.reversed == 14
    assert rev.balance == 0
    _assert_consistent(ledger, user)


def test_reservations_are_private_to_their_user(ledger, user) -> None:
    other = uuid.uuid4()
    ledger.grant(user, 10)
    rid = ledger.reserve(user, 5).entry.id
    with pytest.raises(ReservationNotFound):
        ledger.settle(other, rid, 1)
    with pytest.raises(ReservationNotFound):
        ledger.release(user, rid + 100)
    assert ledger.balance(user) == 5


@pytest.mark.parametrize(
    ("amount", "reason"),
    [
        (0, REASON),
        (100_001, REASON),
        (-100_001, REASON),
        (True, REASON),
        (1.5, REASON),
        (10, "too short"),
        (10, "x" * 501),
        (10, None),
    ],
)
def test_adjust_rejects_invalid_input(ledger, user, amount, reason) -> None:
    with pytest.raises(LedgerValueError):
        ledger.adjust(user, amount, actor_id=ADMIN, reason=reason)
    assert ledger.entries(user) == []


def test_adjust_is_signed_and_appends(ledger, user) -> None:
    ledger.grant(user, 3)
    change = ledger.adjust(user, -100_000, actor_id=ADMIN, reason=f"  {REASON}  ")
    assert change.entry.amount == -100_000
    assert change.entry.reason == REASON
    assert change.entry.actor_id == ADMIN
    assert change.balance == 3 - 100_000
    assert [e.kind for e in ledger.entries(user)] == ["grant", "adjust"]
    _assert_consistent(ledger, user)


@pytest.mark.parametrize("amount", [0, -1, True])
def test_grant_and_reserve_require_positive_whole_amounts(ledger, user, amount) -> None:
    with pytest.raises(LedgerValueError):
        ledger.grant(user, amount)
    with pytest.raises(LedgerValueError):
        ledger.reserve(user, amount)


def test_concurrent_reservations_never_exceed_balance(ledger, user) -> None:
    ledger.grant(user, 50)
    barrier = threading.Barrier(20)
    results: list[bool] = []

    def worker() -> None:
        barrier.wait()
        try:
            ledger.reserve(user, 7)
            results.append(True)
        except InsufficientCredits:
            results.append(False)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count(True) == 7  # 7 * 7 = 49 <= 50 < 8 * 7
    assert ledger.balance(user) == 1
    _assert_consistent(ledger, user)
