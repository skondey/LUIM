"""Audit_Log hash chain (task 3.5): example tests on the in-memory store.

Covers Req 20.1 (fields, anonymous actor, ms timestamps), 20.2 (genesis, gap-free
chain), 20.4 (no email addresses), 20.5 (verify count / first failure), 20.7
(no update/delete path), 20.8 (write failure surfaces) and 22.3 (purge keeps the
remaining chain verifiable).
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from ddi_ai.access.middleware import AccessRefusal
from ddi_ai.db.tables import AUDIT_GENESIS_HASH
from ddi_ai.security.audit import (
    ACTION_ACCESS_REFUSED,
    ANONYMOUS_ACTOR,
    AuditEntry,
    AuditEntryError,
    AuditPurgeError,
    AuditVerification,
    AuditWriteError,
    InMemoryAuditStore,
    canonical_json,
    chain_hash,
    refusal_sink,
)

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


def entry(i: int = 0, **kw) -> AuditEntry:
    base = dict(
        action="auth.sign_in",
        outcome="success",
        actor_id=f"user-{i}",
        source_ip="203.0.113.7",
        details={"n": i},
        ts=T0 + timedelta(hours=i),
    )
    base.update(kw)
    return AuditEntry(**base)


async def filled(n: int) -> InMemoryAuditStore:
    store = InMemoryAuditStore()
    for i in range(n):
        await store.append(entry(i))
    return store


# --- append -------------------------------------------------------------------


async def test_first_entry_chains_to_genesis():
    store = InMemoryAuditStore()
    rec = await store.append(entry())

    assert rec.seq == 1
    assert rec.prev_hash == AUDIT_GENESIS_HASH
    expected = hashlib.sha256(AUDIT_GENESIS_HASH.encode() + canonical_json(rec.content())).hexdigest()
    assert rec.hash == expected
    assert store.head == (1, rec.hash)


async def test_sequence_is_gap_free_and_linked_under_concurrent_appends():
    store = InMemoryAuditStore()
    await asyncio.gather(*(store.append(entry(i)) for i in range(25)))

    records = store.records
    assert [r.seq for r in records] == list(range(1, 26))
    for prev, cur in zip(records, records[1:], strict=False):
        assert cur.prev_hash == prev.hash


async def test_entry_fields_anonymous_actor_and_ms_utc_timestamp():
    store = InMemoryAuditStore()
    local = timezone(timedelta(hours=2))
    ts = datetime(2026, 3, 1, 14, 30, 15, 123987, tzinfo=local)
    rec = await store.append(
        AuditEntry(action="auth.sign_in", outcome="failure", source_ip=" 198.51.100.4 ", ts=ts)
    )

    assert rec.actor_id == ANONYMOUS_ACTOR
    assert rec.target_id is None
    assert rec.outcome == "failure"
    assert rec.source_ip == "198.51.100.4"
    assert rec.ts == datetime(2026, 3, 1, 12, 30, 15, 123000, tzinfo=UTC)
    assert rec.content()["ts"] == "2026-03-01T12:30:15.123+00:00"


async def test_default_timestamp_comes_from_clock():
    store = InMemoryAuditStore(clock=lambda: T0)
    rec = await store.append(AuditEntry(action="consent.changed", outcome="success", actor_id="u1"))
    assert rec.ts == T0


def test_hash_ignores_key_order():
    a = chain_hash(AUDIT_GENESIS_HASH, {"x": 1, "y": {"b": 2, "a": 1}})
    b = chain_hash(AUDIT_GENESIS_HASH, {"y": {"a": 1, "b": 2}, "x": 1})
    assert a == b


@pytest.mark.parametrize(
    "kw",
    [
        {"actor_id": "alice@example.com"},
        {"target_id": "bob@example.org"},
        {"details": {"note": "failed sign-in for carol@example.net"}},
        {"details": {"nested": [{"email": "dave@example.com"}]}},
    ],
)
async def test_email_addresses_are_rejected(kw):
    store = InMemoryAuditStore()
    with pytest.raises(AuditEntryError):
        await store.append(entry(**kw))
    assert store.records == []
    assert store.head == (0, AUDIT_GENESIS_HASH)


@pytest.mark.parametrize(
    "kw",
    [
        {"outcome": "maybe"},
        {"action": ""},
        {"action": "Sign In"},
        {"actor_id": "x" * 65},
        {"source_ip": "not-an-ip"},
        {"details": {"amount": 1.5}},
        {"ts": datetime(2026, 1, 1, 12, 0)},  # naive
    ],
)
async def test_invalid_entries_are_rejected_without_side_effects(kw):
    store = await filled(2)
    head = store.head
    with pytest.raises(AuditEntryError):
        await store.append(entry(**kw))
    assert store.head == head
    assert len(store.records) == 2


async def test_write_failure_raises_and_changes_nothing():
    store = await filled(1)
    store.unavailable = True
    with pytest.raises(AuditWriteError):
        await store.append(entry(1))
    assert store.head[0] == 1
    assert len(store.records) == 1


def test_store_has_no_update_or_delete_api():
    store = InMemoryAuditStore()
    for name in ("update", "delete", "remove", "edit"):
        assert not hasattr(store, name)


# --- verify -------------------------------------------------------------------


async def test_verify_empty_log():
    assert await InMemoryAuditStore().verify() == AuditVerification(ok=True, verified=0)


async def test_verify_reports_count():
    store = await filled(5)
    assert await store.verify() == AuditVerification(ok=True, verified=5)


async def test_verify_detects_modified_entry():
    store = await filled(5)
    store.unsafe_replace(3, details={"n": 999})

    result = await store.verify()
    assert result == AuditVerification(ok=False, verified=2, failed_seq=3, reason="hash_mismatch")


async def test_verify_detects_deleted_middle_entry():
    store = await filled(5)
    store.unsafe_delete(2)

    result = await store.verify()
    assert result == AuditVerification(ok=False, verified=1, failed_seq=2, reason="missing_entry")


async def test_verify_detects_deleted_tail_entry():
    store = await filled(3)
    store.unsafe_delete(3)

    result = await store.verify()
    assert result == AuditVerification(ok=False, verified=2, failed_seq=3, reason="missing_entry")


async def test_verify_detects_rewritten_tail_via_head():
    store = await filled(3)
    # Rewrite the last entry and recompute its hash consistently: only the head disagrees.
    last = store.records[-1]
    forged = replace(last, details={"n": -1})
    store.unsafe_replace(3, details=forged.details, hash=forged.expected_hash(last.prev_hash))

    result = await store.verify()
    assert result == AuditVerification(ok=False, verified=3, failed_seq=3, reason="hash_mismatch")


# --- purge --------------------------------------------------------------------


async def test_purge_moves_anchor_and_keeps_chain_verifiable():
    store = await filled(6)  # ts = T0 + 0h .. 5h
    purged_last = store.records[2]

    deleted = await store.purge(T0 + timedelta(hours=3))

    assert deleted == 3
    assert [r.seq for r in store.records] == [4, 5, 6]
    assert store.anchor == (3, purged_last.hash)
    assert await store.verify() == AuditVerification(ok=True, verified=3)

    rec = await store.append(entry(9))
    assert rec.seq == 7
    assert await store.verify() == AuditVerification(ok=True, verified=4)


async def test_purge_with_nothing_old_is_a_no_op():
    store = await filled(3)
    assert await store.purge(T0 - timedelta(days=1)) == 0
    assert store.anchor == (0, AUDIT_GENESIS_HASH)
    assert len(store.records) == 3


async def test_purge_everything_then_verify():
    store = await filled(3)
    assert await store.purge(T0 + timedelta(days=1)) == 3
    assert store.records == []
    assert await store.verify() == AuditVerification(ok=True, verified=0)
    assert await store.purge(T0 + timedelta(days=1)) == 0


async def test_purge_refuses_broken_chain():
    store = await filled(4)
    store.unsafe_replace(2, prev_hash="0" * 64)

    with pytest.raises(AuditPurgeError):
        await store.purge(T0 + timedelta(hours=3))
    assert len(store.records) == 4
    assert store.anchor == (0, AUDIT_GENESIS_HASH)


async def test_purge_requires_aware_cutoff():
    store = await filled(1)
    with pytest.raises(AuditEntryError):
        await store.purge(datetime(2026, 1, 1))


# --- Access_Gate middleware adapter -----------------------------------------------


async def test_refusal_sink_writes_access_refusals():
    store = InMemoryAuditStore()
    sink = refusal_sink(store.append)
    at = datetime(2026, 2, 1, 9, 0, 0, 250000, tzinfo=UTC)

    await sink(AccessRefusal("role", 403, "forbidden", "GET", "/api/admin/users/{user_id}", "user-7", at))
    await sink(AccessRefusal("no_policy", 403, "forbidden", "POST", "/api/things", None, at))

    first, second = store.records
    assert first.action == ACTION_ACCESS_REFUSED
    assert first.outcome == "failure"
    assert first.actor_id == "user-7"
    assert first.ts == at
    assert first.details == {
        "reason": "role",
        "status": 403,
        "code": "forbidden",
        "method": "GET",
        "route": "/api/admin/users/{user_id}",
    }
    assert second.actor_id == ANONYMOUS_ACTOR
    assert second.details["reason"] == "no_policy"
    assert await store.verify() == AuditVerification(ok=True, verified=2)
