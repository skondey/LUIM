"""Property test: Credit reservations stay safe under concurrency (Req 9.6, 11.2, 11.3).

One user starts with a random balance (possibly negative, set with an Admin
adjustment). Up to 8 threads, released together by a barrier, each call
``InMemoryCreditLedger.reserve`` once. Afterwards:

* every request either wrote exactly one ``reserve`` row for its amount or was
  refused with :class:`InsufficientCredits` carrying a correct shortfall, and a
  refused request left no row behind;
* the total reserved never exceeds the starting balance, no reservation drives
  the balance below zero and a negative starting balance refuses everything;
* the outcomes match a serial ordering: successes in ledger-id order, each
  refusal placed where the balance equalled the balance it reported. Replaying
  that ordering one request at a time on a fresh ledger gives the same outcomes
  and the same final balance.

The DB-backed variant of this property is task 27.4.
"""

# Feature: paid-access-security-and-assistant, Property 48: Reservation safety under concurrency

from __future__ import annotations

import threading
import uuid

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.billing.ledger import InMemoryCreditLedger, InsufficientCredits, LedgerChange

ADMIN = "admin-test"
REASON = "property test starting balance"
JOIN_TIMEOUT = 10.0


def _ledger_with_balance(user: uuid.UUID, start: int) -> InMemoryCreditLedger:
    ledger = InMemoryCreditLedger()
    if start > 0:
        ledger.grant(user, start)
    elif start < 0:
        ledger.adjust(user, start, actor_id=ADMIN, reason=REASON)
    assert ledger.balance(user) == start
    return ledger


def _run_concurrently(
    ledger: InMemoryCreditLedger, user: uuid.UUID, requests: list[tuple[uuid.UUID, int]]
) -> list[object]:
    """Call ``reserve`` for every request from its own thread, all released at once."""
    results: list[object] = [None] * len(requests)
    barrier = threading.Barrier(len(requests), timeout=JOIN_TIMEOUT)

    def worker(i: int, run_id: uuid.UUID, amount: int) -> None:
        try:
            barrier.wait()
            results[i] = ledger.reserve(user, amount, run_id=run_id)
        except BaseException as exc:  # recorded and checked below
            results[i] = exc

    threads = [
        threading.Thread(target=worker, args=(i, run_id, amount), daemon=True)
        for i, (run_id, amount) in enumerate(requests)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(JOIN_TIMEOUT)
        assert not t.is_alive(), "reserve deadlocked or hung"
    return results


@settings(max_examples=100, deadline=None)
@given(
    start=st.integers(min_value=-500, max_value=1000),
    amounts=st.lists(st.integers(min_value=1, max_value=400), min_size=1, max_size=8),
)
def test_concurrent_reservations_never_exceed_balance(start: int, amounts: list[int]) -> None:
    """**Validates: Requirements 9.6, 11.2, 11.3**"""
    user = uuid.uuid4()
    ledger = _ledger_with_balance(user, start)
    requests = [(uuid.uuid4(), amount) for amount in amounts]

    results = _run_concurrently(ledger, user, requests)

    # Each request fully succeeded or failed cleanly with InsufficientCredits.
    succeeded: list[tuple[int, uuid.UUID, int, LedgerChange]] = []  # (entry id, run_id, amount, change)
    refused: list[tuple[uuid.UUID, int, InsufficientCredits]] = []
    for (run_id, amount), result in zip(requests, results, strict=True):
        if isinstance(result, LedgerChange):
            assert len(result.entries) == 1
            entry = result.entries[0]
            assert (entry.kind, entry.amount, entry.run_id, entry.user_id) == ("reserve", amount, run_id, user)
            assert result.balance_before >= amount and result.balance_before >= 0
            assert result.balance == result.balance_before - amount
            assert result.balance >= 0
            succeeded.append((entry.id, run_id, amount, result))
        else:
            assert isinstance(result, InsufficientCredits), f"unexpected outcome {result!r}"
            assert result.requested == amount
            assert result.shortfall == amount - result.available
            assert result.available < 0 or result.available < amount
            assert result.negative_balance == (result.available < 0)
            refused.append((run_id, amount, result))

    # The ledger holds exactly the successful reservations; refusals wrote nothing.
    reserve_rows = [e for e in ledger.entries(user) if e.kind == "reserve"]
    assert sorted(e.run_id for e in reserve_rows) == sorted(r for _, r, _, _ in succeeded)
    assert not {r for r, _, _ in refused} & {e.run_id for e in reserve_rows}

    # Total reserved never exceeds the balance; nothing goes negative because of a reservation.
    total = sum(a for _, _, a, _ in succeeded)
    final = ledger.balance(user)
    assert total <= max(start, 0)
    assert final == start - total
    assert ledger.recompute(user) == final
    if start < 0:
        assert not succeeded  # a negative balance refuses every new reservation
    else:
        assert final >= 0

    # Witness serial ordering: successes in lock (entry id) order, so the
    # balance before success k is start - (sum of earlier successes).
    succeeded.sort(key=lambda s: s[0])
    prefix = [start]
    for _, _, amount, change in succeeded:
        assert change.balance_before == prefix[-1]
        prefix.append(prefix[-1] - amount)
    # Balances strictly decrease, so each refusal's reported balance pins its slot.
    slots: dict[int, list[tuple[uuid.UUID, int]]] = {}
    for run_id, amount, exc in refused:
        assert exc.available in prefix, "refusal saw a balance no serial order produces"
        slots.setdefault(prefix.index(exc.available), []).append((run_id, amount))
    order: list[tuple[uuid.UUID, int, bool]] = [(r, a, False) for r, a in slots.get(0, [])]
    for k, (_, run_id, amount, _) in enumerate(succeeded, start=1):
        order.append((run_id, amount, True))
        order.extend((r, a, False) for r, a in slots.get(k, []))
    assert len(order) == len(requests)

    # Replaying the witness serially reproduces every outcome and the final balance.
    serial = _ledger_with_balance(user, start)
    for run_id, amount, expected_ok in order:
        try:
            serial.reserve(user, amount, run_id=run_id)
            ok = True
        except InsufficientCredits:
            ok = False
        assert ok == expected_ok
    assert serial.balance(user) == final
