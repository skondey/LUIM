"""Property test for the Audit_Log hash chain (design Property 66).

Random entry sequences are appended to :class:`InMemoryAuditStore`, which shares
the chain, verify and purge rules (``_link`` / ``_ChainVerifier``) with the
PostgreSQL backend. No database is used. Every stored hash is also recomputed
here from the documented formula ``sha256(prev_hash || canonical_json(content))``
independently of ``chain_hash``.

Tampering is simulated with the store's ``unsafe_*`` helpers, which stand in for
direct database edits that bypass the append-only triggers. After a purge the
chain is anchored to the hash of the last purged entry.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import string
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.db.tables import AUDIT_GENESIS_HASH
from ddi_ai.security.audit import AuditEntry, AuditRecord, InMemoryAuditStore, chain_hash

BASE_TS = datetime(2026, 1, 1, tzinfo=UTC)

# --- strategies ---------------------------------------------------------------------

_ids = st.text(alphabet=string.ascii_letters + string.digits + "-_:", min_size=1, max_size=64)
# Any printable text without "@" (emails are rejected by design) or surrogates.
_text = st.text(
    alphabet=st.characters(exclude_categories=("Cs",), exclude_characters="@"),
    max_size=12,
)
_keys = st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=6)
_json = st.recursive(
    st.none() | st.booleans() | st.integers(min_value=-(2**63), max_value=2**63) | _text,
    lambda children: st.lists(children, max_size=3) | st.dictionaries(_keys, children, max_size=3),
    max_leaves=6,
)


@st.composite
def entry_batches(draw, min_size: int = 1, max_size: int = 20, start: datetime = BASE_TS):
    """Entries with strictly increasing millisecond timestamps starting after ``start``."""
    gaps = draw(st.lists(st.integers(min_value=1, max_value=10_000), min_size=min_size, max_size=max_size))
    entries = []
    ts = start
    for gap in gaps:
        ts += timedelta(milliseconds=gap)
        entries.append(
            AuditEntry(
                action=draw(st.from_regex(r"[a-z][a-z0-9_.]{0,20}", fullmatch=True)),
                outcome=draw(st.sampled_from(["success", "failure"])),
                actor_id=draw(st.none() | _ids),
                target_id=draw(st.none() | _ids),
                source_ip=draw(st.none() | st.ip_addresses().map(str)),
                details=draw(st.dictionaries(_keys, _json, max_size=4)),
                ts=ts,
            )
        )
    return entries


# --- helpers ------------------------------------------------------------------------


def reference_hash(prev_hash: str, record: AuditRecord) -> str:
    """The chain formula, written out independently of ``chain_hash``."""
    content = {
        "seq": record.seq,
        "ts": record.ts.astimezone(UTC).isoformat(timespec="milliseconds"),
        "actor_id": record.actor_id,
        "target_id": record.target_id,
        "action": record.action,
        "outcome": record.outcome,
        "source_ip": record.source_ip,
        "details": record.details,
    }
    payload = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(prev_hash.encode("ascii") + payload.encode("ascii")).hexdigest()


async def filled_store(entries: list[AuditEntry]) -> tuple[InMemoryAuditStore, list[AuditRecord]]:
    store = InMemoryAuditStore()
    records = [await store.append(entry) for entry in entries]
    return store, records


def _modified(record: AuditRecord, field: str) -> dict:
    """A change to one hashed field that always differs from the original value."""
    if field == "outcome":
        return {"outcome": "failure" if record.outcome == "success" else "success"}
    if field == "action":
        return {"action": record.action + "x"}
    if field == "actor_id":
        return {"actor_id": record.actor_id + "x"}
    if field == "details":
        return {"details": {**record.details, "_tampered": 1}}  # "_" never appears in generated keys
    if field == "ts":
        return {"ts": record.ts + timedelta(milliseconds=1)}
    raise AssertionError(field)


# --- properties -----------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 66: Audit hash chain
@settings(max_examples=150, deadline=None)
@given(entry_batches())
def test_appended_chain_verifies(entries):
    """Appending any entries yields contiguous seqs 1..n, each linked to its
    predecessor by the documented hash, and verification succeeds with count n.

    **Validates: Requirements 20.2, 20.5**
    """

    async def run():
        store, records = await filled_store(entries)
        return store, records, await store.verify()

    store, records, result = asyncio.run(run())
    n = len(entries)

    assert [r.seq for r in records] == list(range(1, n + 1))
    assert [r.seq for r in store.records] == list(range(1, n + 1))
    prev = AUDIT_GENESIS_HASH
    for record in records:
        assert record.prev_hash == prev
        assert record.hash == reference_hash(prev, record)
        assert record.hash == chain_hash(prev, record.content())
        prev = record.hash
    assert store.head == (n, prev)
    assert result.ok and result.verified == n
    assert result.failed_seq is None and result.reason is None


# Feature: paid-access-security-and-assistant, Property 66: Audit hash chain
@settings(max_examples=200, deadline=None)
@given(
    entry_batches(),
    st.data(),
    st.sampled_from(["outcome", "action", "actor_id", "details", "ts"]),
    st.booleans(),
)
def test_modification_reports_first_affected_seq(entries, data, field, rehash):
    """Changing any hashed field of entry k fails at k with hash_mismatch. If the
    attacker also recomputes that entry's hash, the break shows at k+1 (or at the
    head when k is the last entry), still as hash_mismatch.

    **Validates: Requirements 20.2, 20.5**
    """
    n = len(entries)
    k = data.draw(st.integers(min_value=1, max_value=n), label="k")

    async def run():
        store, records = await filled_store(entries)
        changes = _modified(records[k - 1], field)
        if rehash:
            tampered = replace(records[k - 1], **changes)
            changes["hash"] = chain_hash(tampered.prev_hash, tampered.content())
        store.unsafe_replace(k, **changes)
        return await store.verify()

    result = asyncio.run(run())

    expected = min(k + 1, n) if rehash else k
    assert not result.ok
    assert (result.failed_seq, result.reason) == (expected, "hash_mismatch")
    if not (rehash and k == n):
        assert result.verified == expected - 1


# Feature: paid-access-security-and-assistant, Property 66: Audit hash chain
@settings(max_examples=150, deadline=None)
@given(entry_batches(), st.data())
def test_deletion_reports_missing_entry(entries, data):
    """Deleting entry k (including the last one) fails at k with missing_entry.

    **Validates: Requirements 20.2, 20.5**
    """
    k = data.draw(st.integers(min_value=1, max_value=len(entries)), label="k")

    async def run():
        store, _ = await filled_store(entries)
        store.unsafe_delete(k)
        return await store.verify()

    result = asyncio.run(run())

    assert not result.ok
    assert (result.failed_seq, result.reason) == (k, "missing_entry")
    assert result.verified == k - 1


# Feature: paid-access-security-and-assistant, Property 66: Audit hash chain
@settings(max_examples=150, deadline=None)
@given(entry_batches(min_size=2), st.data())
def test_reordering_reports_first_swapped_seq(entries, data):
    """Swapping the stored rows of entries i < j (sequence numbers rewritten to
    keep them contiguous) fails at i with hash_mismatch.

    **Validates: Requirements 20.2, 20.5**
    """
    n = len(entries)
    i = data.draw(st.integers(min_value=1, max_value=n - 1), label="i")
    j = data.draw(st.integers(min_value=i + 1, max_value=n), label="j")

    async def run():
        store, records = await filled_store(entries)
        rec_i, rec_j = records[i - 1], records[j - 1]
        store.unsafe_replace(i, **{**vars(rec_j), "seq": i})
        store.unsafe_replace(j, **{**vars(rec_i), "seq": j})
        return await store.verify()

    result = asyncio.run(run())

    assert not result.ok
    assert (result.failed_seq, result.reason) == (i, "hash_mismatch")
    assert result.verified == i - 1


# Feature: paid-access-security-and-assistant, Property 66: Audit hash chain
@settings(max_examples=150, deadline=None)
@given(
    entry_batches(max_size=25),
    st.data(),
    entry_batches(min_size=0, max_size=5, start=BASE_TS + timedelta(days=1)),
)
def test_purged_prefix_still_verifies_from_anchor(entries, data, later):
    """Purging any prefix (in one or more steps) removes exactly that prefix,
    anchors the chain to the last purged entry's hash, and verification still
    succeeds for the rest, including entries appended afterwards. Tampering with
    the first remaining entry is still detected relative to the anchor.

    **Validates: Requirements 20.5, 22.3**
    """
    n = len(entries)
    cuts = sorted(data.draw(st.lists(st.integers(min_value=0, max_value=n), min_size=1, max_size=3), label="cuts"))
    delete_first_remaining = data.draw(st.booleans(), label="delete_first_remaining")

    async def run():
        store, records = await filled_store(entries)
        purged_total = 0
        for p in cuts:
            # Entries 1..p are strictly older than `before`; p + 1.. are not.
            before = records[p].ts if p < n else records[-1].ts + timedelta(milliseconds=1)
            purged_total += await store.purge(before)
            assert [r.seq for r in store.records] == list(range(p + 1, n + 1))
            assert store.anchor == ((p, records[p - 1].hash) if p else (0, AUDIT_GENESIS_HASH))
            after_purge = await store.verify()
            assert after_purge.ok and after_purge.verified == n - p, after_purge

        appended = [await store.append(entry) for entry in later]
        final = await store.verify()

        tampered = None
        p = cuts[-1]
        if delete_first_remaining and p < n + len(later):
            store.unsafe_delete(p + 1)
            tampered = await store.verify()
        return store, purged_total, appended, final, tampered

    store, purged_total, appended, final, tampered = asyncio.run(run())
    p = cuts[-1]

    assert purged_total == p
    assert [r.seq for r in appended] == list(range(n + 1, n + len(later) + 1))
    assert final.ok and final.verified == n - p + len(later), final
    if tampered is not None:
        assert (tampered.ok, tampered.failed_seq, tampered.reason) == (False, p + 1, "missing_entry")
