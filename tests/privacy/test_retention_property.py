"""Property 69: Retention purge (task 13.6).

For any set of records (unverified accounts with or without an exemption,
Assistant conversations, pseudonymised financial records, Audit_Log entries)
with timestamps spread around their category's cutoff, including exactly on
it, and any retention config (the financial legal period configured or not),
one :func:`run_retention` run at ``now`` with the in-memory purgers:

- deletes exactly the records older than their category's period
  (age > period); financial records are all kept while the legal period is not
  configured; unverified accounts that are verified, being deleted, Admins or
  have a purchase are kept whatever their age;
- keeps every other record, and the Audit_Log chain still verifies;
- writes ``privacy.retention_started`` before and ``privacy.retention_completed``
  after the purge, with the same run id, the start and finish times and a count
  per category, zeros included.

**Validates: Requirements 22.2, 22.3**
"""

# Feature: paid-access-security-and-assistant, Property 69: Retention purge

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.privacy.retention import (
    ACTION_RETENTION_COMPLETED,
    ACTION_RETENTION_STARTED,
    CATEGORY_ASSISTANT_CONVERSATIONS,
    CATEGORY_AUDIT_LOG,
    CATEGORY_FINANCIAL_RECORDS,
    CATEGORY_UNVERIFIED_ACCOUNTS,
    RETENTION_ACTOR,
    ConversationRecord,
    FinancialRecordRow,
    InMemoryAuditPurger,
    InMemoryConversationPurger,
    InMemoryFinancialRecordPurger,
    InMemoryUnverifiedAccountPurger,
    UnverifiedAccountRecord,
    hours,
    run_retention,
)
from ddi_ai.security.audit import AuditEntry, InMemoryAuditStore

T0 = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
HOUR_S = 3600
# Ages of financial records are spread around this period when the legal period is unset.
DEFAULT_FINANCIAL_H = 24 * 365 * 7
SEEDED_ACTION = "test.event"

EXEMPTIONS = (None, None, "verified", "deleting", "admin", "purchases")  # None: subject to the purge


@st.composite
def ages(draw, period_s: int) -> int:
    """Seconds before ``now``: anywhere up to 3 periods, or right at the cutoff."""
    return draw(st.one_of(st.integers(0, 3 * period_s), st.sampled_from([period_s - 1, period_s, period_s + 1])))


@dataclass(frozen=True)
class Scenario:
    unverified_h: int
    conversations_h: int
    audit_h: int
    financial_h: int | None
    accounts: tuple[tuple[int, str | None], ...]  # (age s, exemption)
    conversations: tuple[int, ...]
    financial: tuple[int, ...]
    audit: tuple[int, ...]


@st.composite
def scenarios(draw) -> Scenario:
    unverified_h = draw(st.integers(1, 24 * 60))
    conversations_h = draw(st.integers(1, 24 * 90))
    audit_h = draw(st.integers(1, 24 * 800))
    financial_h = draw(st.one_of(st.none(), st.integers(1, 24 * 365 * 10)))
    fin_period_s = (financial_h or DEFAULT_FINANCIAL_H) * HOUR_S
    return Scenario(
        unverified_h=unverified_h,
        conversations_h=conversations_h,
        audit_h=audit_h,
        financial_h=financial_h,
        accounts=tuple(
            draw(st.lists(st.tuples(ages(unverified_h * HOUR_S), st.sampled_from(EXEMPTIONS)), max_size=8))
        ),
        conversations=tuple(draw(st.lists(ages(conversations_h * HOUR_S), max_size=8))),
        financial=tuple(draw(st.lists(ages(fin_period_s), max_size=6))),
        audit=tuple(draw(st.lists(ages(audit_h * HOUR_S), max_size=8))),
    )


def account(age_s: int, exemption: str | None) -> UnverifiedAccountRecord:
    created = T0 - timedelta(seconds=age_s)
    return UnverifiedAccountRecord(
        created_at=created,
        email_verified_at=created + timedelta(hours=1) if exemption == "verified" else None,
        deletion_state="pending" if exemption == "deleting" else None,
        role="admin" if exemption == "admin" else "student",
        has_purchases=exemption == "purchases",
    )


@settings(max_examples=150, deadline=None)
@given(sc=scenarios())
def test_purge_deletes_exactly_the_expired_records_and_audits_the_run(sc: Scenario) -> None:
    accounts = {f"a{i}": account(age, ex) for i, (age, ex) in enumerate(sc.accounts)}
    conversations = {
        f"c{i}": ConversationRecord(last_message_at=T0 - timedelta(seconds=age)) for i, age in enumerate(sc.conversations)
    }
    financial = {
        f"f{i}": FinancialRecordRow(status_changed_at=T0 - timedelta(seconds=age)) for i, age in enumerate(sc.financial)
    }
    # The Audit_Log is appended in time order, as in production.
    audit_ages = sorted(sc.audit, reverse=True)

    # Expected outcome, from ages and periods only.
    def expired(age_s: int, period_h: int) -> bool:
        return age_s > period_h * HOUR_S

    kept_accounts = {
        f"a{i}" for i, (age, ex) in enumerate(sc.accounts) if ex is not None or not expired(age, sc.unverified_h)
    }
    kept_conversations = {f"c{i}" for i, age in enumerate(sc.conversations) if not expired(age, sc.conversations_h)}
    kept_financial = {
        f"f{i}" for i, age in enumerate(sc.financial) if sc.financial_h is None or not expired(age, sc.financial_h)
    }
    kept_audit = [i for i, age in enumerate(audit_ages) if not expired(age, sc.audit_h)]
    expected_counts = {
        CATEGORY_UNVERIFIED_ACCOUNTS: len(accounts) - len(kept_accounts),
        CATEGORY_ASSISTANT_CONVERSATIONS: len(conversations) - len(kept_conversations),
        CATEGORY_AUDIT_LOG: len(audit_ages) - len(kept_audit),
        CATEGORY_FINANCIAL_RECORDS: len(financial) - len(kept_financial),
    }

    async def scenario() -> None:
        audit = InMemoryAuditStore(clock=lambda: T0)
        for i, age in enumerate(audit_ages):
            await audit.append(
                AuditEntry(action=SEEDED_ACTION, outcome="success", details={"i": i}, ts=T0 - timedelta(seconds=age))
            )
        purgers = [
            InMemoryUnverifiedAccountPurger(accounts, hours(sc.unverified_h)),
            InMemoryConversationPurger(conversations, hours(sc.conversations_h)),
            InMemoryAuditPurger(audit, hours(sc.audit_h)),
            InMemoryFinancialRecordPurger(financial, hours(sc.financial_h)),
        ]

        report = await run_retention(purgers, audit=audit.append, clock=lambda: T0)

        # Exactly the expired records are gone; every other record remains.
        assert report.ok and report.failed == {}
        assert report.counts == expected_counts
        assert set(accounts) == kept_accounts
        assert set(conversations) == kept_conversations
        assert set(financial) == kept_financial
        assert [r.details["i"] for r in audit.records if r.action == SEEDED_ACTION] == kept_audit
        assert (await audit.verify()).ok

        # The run is audited at start and end, with per-category counts (zeros included).
        [start] = [r for r in audit.records if r.action == ACTION_RETENTION_STARTED]
        [end] = [r for r in audit.records if r.action == ACTION_RETENTION_COMPLETED]
        assert start.seq < end.seq
        assert start.actor_id == end.actor_id == RETENTION_ACTOR
        assert start.details["run_id"] == end.details["run_id"] == report.run_id
        assert start.details["categories"] == list(expected_counts)
        assert end.outcome == "success" and "failed" not in end.details
        assert end.details["counts"] == expected_counts
        stamp = T0.isoformat(timespec="milliseconds")
        assert start.details["started_at"] == end.details["started_at"] == stamp
        assert end.details["finished_at"] == stamp

    asyncio.run(scenario())
