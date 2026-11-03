"""Retention purge (task 13.5; Req 9.2, 22.2, 22.3, 22.9, 27.6).

Real collaborators: the hash-chained InMemoryAuditStore, InMemoryRateLimiter,
InMemoryWebhookStore with InMemoryBillingJobs (the billing purge is reused) and
the AlertDispatcher over InMemoryAlertStore. Exports use a small archive store
implementing the ExportFilePurge protocol (export.py is separate work).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from ddi_ai.billing.webhooks import InMemoryWebhookStore, ReviewItem, StoredEvent
from ddi_ai.config.schema import RetentionSection
from ddi_ai.privacy.retention import (
    ACTION_RETENTION_COMPLETED,
    ACTION_RETENTION_FAILED,
    ACTION_RETENTION_STARTED,
    ALERT_KIND_RETENTION_FAILED,
    CATEGORIES,
    RETRY_DELAY,
    ConversationRecord,
    ExportPurger,
    FinancialRecordRow,
    InMemoryAuditPurger,
    InMemoryConversationPurger,
    InMemoryFinancialRecordPurger,
    InMemoryUnverifiedAccountPurger,
    RateLimitPurger,
    UnverifiedAccountRecord,
    WebhookIdPurger,
    hours,
    run_retention,
)
from ddi_ai.security.alerts import AlertDispatcher, InMemoryAlertStore
from ddi_ai.security.audit import AuditEntry, InMemoryAuditStore
from ddi_ai.security.ratelimit import InMemoryRateLimiter
from ddi_ai.workers.billing import InMemoryBillingJobs

T0 = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
WEEK_S = 7 * 24 * 3600.0
OLD_IP_KEY = "ip:198.51.100.1"
NEW_IP_KEY = "ip:198.51.100.2"
FINANCIAL_HOURS = 24 * 365 * 7  # 7 years

EXPECTED = {
    "unverified_accounts": 1,
    "assistant_conversations": 1,
    "ratelimit_ip": 2,  # one window hit + one daily counter
    "audit_log": 3,
    "webhook_ids": 1,
    "exports": 1,
    "financial_records": 1,
}


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


@dataclass
class ExportArchives:
    """Completed export archives by request id; the download window is 7 days."""

    clock: Clock
    files: dict[str, datetime] = field(default_factory=dict)

    async def purge_expired(self) -> int:
        cutoff = self.clock() - timedelta(days=7)
        doomed = [key for key, completed in self.files.items() if completed < cutoff]
        for key in doomed:
            del self.files[key]
        return len(doomed)


class World:
    def __init__(self, cfg: RetentionSection | None = None) -> None:
        cfg = cfg or RetentionSection(financial_records=FINANCIAL_HOURS)
        self.clock = Clock()
        self.audit = InMemoryAuditStore(clock=self.clock)
        self.alert_store = InMemoryAlertStore(self.audit)
        self.alerts = AlertDispatcher(self.alert_store, clock=self.clock)

        self.accounts: dict[str, UnverifiedAccountRecord] = {}
        self.conversations: dict[str, ConversationRecord] = {}
        self.financial: dict[str, FinancialRecordRow] = {}
        self.rl_now = [T0.timestamp()]
        self.limiter = InMemoryRateLimiter(clock=lambda: self.rl_now[0])
        self.webhooks = InMemoryWebhookStore(audit=self.audit, clock=self.clock)
        self.exports = ExportArchives(self.clock)

        self.conversation_purger = InMemoryConversationPurger(self.conversations, hours(cfg.assistant_conversations))
        self.purgers = [
            InMemoryUnverifiedAccountPurger(self.accounts, hours(cfg.unverified_accounts)),
            self.conversation_purger,
            RateLimitPurger(self.limiter, hours(cfg.ratelimit_ip)),
            InMemoryAuditPurger(self.audit, hours(cfg.audit_log)),
            WebhookIdPurger(InMemoryBillingJobs(webhooks=self.webhooks, audit=self.audit, clock=self.clock)),
            ExportPurger(self.exports),
            InMemoryFinancialRecordPurger(self.financial, hours(cfg.financial_records)),
        ]

    async def run(self):
        return await run_retention(self.purgers, audit=self.audit.append, alerts=self.alerts, clock=self.clock)

    def end_entry(self):
        return [r for r in self.audit.records if r.action in (ACTION_RETENTION_COMPLETED, ACTION_RETENTION_FAILED)][-1]

    async def seed(self) -> None:
        """One expired and at least one live record per category."""
        days = timedelta(days=1)
        self.accounts.update({
            "old_unverified": UnverifiedAccountRecord(created_at=T0 - 8 * days),
            "new_unverified": UnverifiedAccountRecord(created_at=T0 - 6 * days),
            "old_verified": UnverifiedAccountRecord(created_at=T0 - 30 * days, email_verified_at=T0 - 29 * days),
            "old_with_purchase": UnverifiedAccountRecord(created_at=T0 - 30 * days, has_purchases=True),
            "old_deleting": UnverifiedAccountRecord(created_at=T0 - 30 * days, deletion_state="pending"),
            "old_admin": UnverifiedAccountRecord(created_at=T0 - 30 * days, role="admin"),
        })
        self.conversations.update({
            "idle": ConversationRecord(last_message_at=T0 - 31 * days),
            "recent": ConversationRecord(last_message_at=T0 - 29 * days),
        })
        self.financial.update({
            "past_legal_period": FinancialRecordRow(status_changed_at=T0 - 8 * 365 * days),
            "within_legal_period": FinancialRecordRow(status_changed_at=T0 - 6 * 365 * days),
        })
        # Rate-limit state: a daily counter two days ago, an old and a recent window hit.
        self.rl_now[0] = (T0 - 2 * days).timestamp()
        assert self.limiter.hit_daily(OLD_IP_KEY, 50) is None
        self.rl_now[0] = (T0 - timedelta(hours=30)).timestamp()
        assert self.limiter.hit(OLD_IP_KEY, 1, WEEK_S) is None
        self.rl_now[0] = (T0 - timedelta(hours=1)).timestamp()
        assert self.limiter.hit(NEW_IP_KEY, 1, WEEK_S) is None
        self.rl_now[0] = T0.timestamp()
        # Audit_Log: three entries past 1 year, two recent.
        for age in (400, 390, 380, 10, 5):
            await self.audit.append(AuditEntry(action="test.event", outcome="success", ts=T0 - age * days))
        # Webhook ids: processed > 30 d (purged); recent, unprocessed and under review (kept).
        def event(event_id: str, processed: datetime | None) -> StoredEvent:
            return StoredEvent(event_id=event_id, type="invoice.paid", created=T0 - 60 * days,
                               payload_ct=b"ct", processed_at=processed)
        self.webhooks.events.update({
            "evt_old": event("evt_old", T0 - 40 * days),
            "evt_recent": event("evt_recent", T0 - 10 * days),
            "evt_unprocessed": event("evt_unprocessed", None),
            "evt_review": event("evt_review", T0 - 40 * days),
        })
        self.webhooks.reviews["evt_review"] = ReviewItem("evt_review", "ref", T0 - 40 * days)
        self.exports.files.update({"expired": T0 - 8 * days, "downloadable": T0 - 6 * days})


async def test_each_category_purges_only_expired_records() -> None:
    world = World()
    await world.seed()

    report = await world.run()

    assert report.ok and report.retry_after is None
    assert report.counts == EXPECTED
    assert set(world.accounts) == {"new_unverified", "old_verified", "old_with_purchase", "old_deleting", "old_admin"}
    assert set(world.conversations) == {"recent"}
    assert set(world.financial) == {"within_legal_period"}
    assert set(world.webhooks.events) == {"evt_recent", "evt_unprocessed", "evt_review"}
    assert set(world.exports.files) == {"downloadable"}
    assert [r.ts for r in world.audit.records if r.action == "test.event"] == [T0 - timedelta(days=d) for d in (10, 5)]
    # The old IP hit is gone (a new hit is allowed); the recent one still counts.
    assert world.limiter.hit(OLD_IP_KEY, 1, WEEK_S) is None
    assert world.limiter.hit(NEW_IP_KEY, 1, WEEK_S) is not None


async def test_run_audits_start_end_and_every_count_including_zero() -> None:
    world = World()

    report = await world.run()

    assert report.ok
    start = next(r for r in world.audit.records if r.action == ACTION_RETENTION_STARTED)
    end = world.end_entry()
    assert start.seq < end.seq
    assert start.details["run_id"] == end.details["run_id"] == report.run_id
    assert end.action == ACTION_RETENTION_COMPLETED and end.outcome == "success"
    assert end.details["counts"] == {category: 0 for category in CATEGORIES}
    assert end.details["started_at"] == start.details["started_at"] == "2026-03-02T09:00:00.000+00:00"
    assert end.details["finished_at"] == "2026-03-02T09:00:00.000+00:00"
    assert "failed" not in end.details
    assert world.alert_store.alerts == {}


async def test_failing_category_keeps_records_audits_partial_counts_alerts_and_others_run() -> None:
    world = World()
    await world.seed()
    world.conversation_purger.unavailable = True

    report = await world.run()

    assert not report.ok
    assert report.failed == {"assistant_conversations": "PurgeStoreUnavailable"}
    assert report.counts == {**EXPECTED, "assistant_conversations": 0}
    assert set(world.conversations) == {"idle", "recent"}  # nothing deleted in the failed category
    assert set(world.exports.files) == {"downloadable"}  # later categories still ran

    end = world.end_entry()
    assert end.action == ACTION_RETENTION_FAILED and end.outcome == "failure"
    assert end.details["counts"] == report.counts
    assert end.details["failed"] == report.failed

    [alert] = world.alert_store.alerts.values()
    assert alert.kind == ALERT_KIND_RETENTION_FAILED
    rows = {row["category"]: row for row in alert.payload["categories"]}
    assert rows["assistant_conversations"]["error"] == "PurgeStoreUnavailable"
    assert rows["ratelimit_ip"]["deleted"] == 2

    assert report.retry_after == RETRY_DELAY <= timedelta(hours=24)
    # The retry deletes what the failed run kept, and nothing is purged twice.
    world.conversation_purger.unavailable = False
    world.clock.now = T0 + RETRY_DELAY
    retry = await world.run()
    assert retry.ok
    assert retry.counts["assistant_conversations"] == 1
    assert set(world.conversations) == {"recent"}


async def test_no_purge_when_start_entry_cannot_be_written() -> None:
    world = World()
    await world.seed()
    world.alert_store = InMemoryAlertStore(InMemoryAuditStore())
    world.alerts = AlertDispatcher(world.alert_store, clock=world.clock)
    world.audit.unavailable = True

    report = await world.run()

    assert not report.audited and not report.ok and report.retry_after == RETRY_DELAY
    assert set(report.counts.values()) == {0}
    assert len(world.conversations) == 2 and len(world.exports.files) == 2
    assert [a.kind for a in world.alert_store.alerts.values()] == [ALERT_KIND_RETENTION_FAILED]


async def test_audit_chain_verifies_from_anchor_after_purge() -> None:
    world = World()
    await world.seed()
    last_purged = world.audit.records[2]

    await world.run()

    assert world.audit.anchor == (last_purged.seq, last_purged.hash)
    assert min(r.seq for r in world.audit.records) == last_purged.seq + 1
    verification = await world.audit.verify()
    assert verification.ok
    assert verification.verified == len(world.audit.records)


async def test_financial_records_kept_while_legal_period_unset() -> None:
    world = World(RetentionSection())  # financial_records: OPERATOR, not configured
    world.financial[str(uuid.uuid4())] = FinancialRecordRow(status_changed_at=T0 - timedelta(days=36500))

    report = await world.run()

    assert report.counts["financial_records"] == 0
    assert len(world.financial) == 1
