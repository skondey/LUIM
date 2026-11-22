"""Legal documents, acceptance and consent records (paid-access task 13.7; Req 5.4, 21.6, 22.5-22.10).

Real collaborators: the hash-chained InMemoryAuditStore, the InMemoryAccountStore
(its ``legal`` rows are the sign-up acceptances) and markdown files under
``tmp_path``. An injected clock decides which versions are in effect.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from luim.accounts.service import InMemoryAccountStore
from luim.config.schema import LegalDocument, RetentionSection
from luim.privacy.legal import (
    ACTION_COOKIE_CONSENT,
    ACTION_LEGAL_ACCEPTED,
    InMemoryLegalAcceptanceStore,
    LegalDocumentNotFound,
    LegalDocumentUnavailable,
    LegalService,
    LegalVersionNotCurrent,
    privacy_categories,
)
from luim.security.audit import ANONYMOUS_ACTOR, InMemoryAuditStore
from luim.security.egress import PII_CATEGORIES

T0 = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
IP = "203.0.113.7"


class Clock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def doc(tmp_path: Path, doc_type: str, version: str, effective: date, *, reaccept: bool = False) -> LegalDocument:
    path = tmp_path / f"{doc_type}_{version}.md"
    path.write_text(f"# {doc_type} {version}\n\nText of {doc_type} version {version}.\n", encoding="utf-8")
    return LegalDocument(
        type=doc_type, version=version, effective_date=effective, path=str(path), requires_reacceptance=reaccept
    )


class World:
    def __init__(self, tmp_path: Path, documents: list[LegalDocument], *, analytics: bool = False) -> None:
        self.clock = Clock()
        self.audit = InMemoryAuditStore(clock=self.clock)
        self.accounts = InMemoryAccountStore(audit=self.audit.append)
        self.store = InMemoryLegalAcceptanceStore(accounts=self.accounts, audit=self.audit.append)
        self.documents = documents
        self.service = LegalService(documents, self.store, analytics_enabled=analytics, clock=self.clock)
        self.user = uuid.uuid4()

    def signed_up_with(self, *pairs: tuple[str, str]) -> None:
        for doc_type, version in pairs:
            self.accounts.legal.append((self.user, doc_type, version, T0))

    def entries(self, action: str) -> list:
        return [r for r in self.audit.records if r.action == action]


@pytest.fixture
def docs(tmp_path: Path) -> list[LegalDocument]:
    return [
        doc(tmp_path, "terms", "1", date(2026, 1, 1)),
        doc(tmp_path, "terms", "2", date(2026, 3, 1), reaccept=True),
        doc(tmp_path, "terms", "3", date(2026, 6, 1), reaccept=True),  # not in effect yet
        doc(tmp_path, "privacy", "1", date(2026, 1, 1)),
        doc(tmp_path, "cookies", "1", date(2026, 1, 1)),
    ]


def test_version_in_effect_and_document_text(tmp_path: Path, docs: list[LegalDocument]) -> None:
    world = World(tmp_path, docs)

    assert [(d.type, d.version) for d in world.service.current_documents()] == [
        ("terms", "2"), ("privacy", "1"), ("cookies", "1")
    ]
    text = world.service.read("terms")
    body = text.public()
    assert body["version"] == "2" and body["effective_date"] == "2026-03-01" and body["url"] == "/legal/terms"
    assert "Text of terms version 2." in body["content"]

    with pytest.raises(LegalDocumentNotFound):
        world.service.read("eula")
    Path(docs[3].path).unlink()
    with pytest.raises(LegalDocumentUnavailable):
        world.service.read("privacy")


def test_no_reacceptance_in_force_needs_no_store(tmp_path: Path) -> None:
    plain = [doc(tmp_path, "terms", "1", date(2026, 1, 1)), doc(tmp_path, "privacy", "1", date(2026, 1, 1))]
    service = LegalService(plain, None, clock=Clock())

    assert not service.reacceptance_in_force()
    assert service.pending_for([]) == []


async def test_reacceptance_pending_until_the_current_version_is_accepted(
    tmp_path: Path, docs: list[LegalDocument]
) -> None:
    world = World(tmp_path, docs)
    world.signed_up_with(("terms", "1"), ("privacy", "1"))

    assert await world.service.needs_terms(str(world.user))
    assert [(d.type, d.version) for d in await world.service.pending(world.user)] == [("terms", "2")]

    outcome = await world.service.accept(world.user, [("terms", "2")], ip=IP)

    assert outcome.recorded == (("terms", "2"),) and not outcome.needs_terms
    assert not await world.service.needs_terms(str(world.user))
    (entry,) = world.entries(ACTION_LEGAL_ACCEPTED)
    assert entry.actor_id == str(world.user) and entry.target_id == str(world.user)
    assert entry.details == {"doc_type": "terms", "version": "2", "accepted_at": T0.isoformat()}
    assert entry.source_ip == IP and entry.ts == T0
    assert (world.user, "terms", "2", T0) in world.accounts.legal

    # Accepting the same version again records nothing new.
    again = await world.service.accept(world.user, [("terms", "2")])
    assert again.recorded == () and again.already_accepted == (("terms", "2"),)
    assert len(world.entries(ACTION_LEGAL_ACCEPTED)) == 1

    # Once v3 takes effect it is required again.
    world.clock.now = datetime(2026, 6, 2, tzinfo=UTC)
    assert [(d.type, d.version) for d in await world.service.pending(world.user)] == [("terms", "3")]


async def test_a_later_version_satisfies_an_earlier_reacceptance(tmp_path: Path) -> None:
    documents = [
        doc(tmp_path, "terms", "1", date(2026, 1, 1)),
        doc(tmp_path, "terms", "2", date(2026, 2, 1), reaccept=True),
        doc(tmp_path, "terms", "2.1", date(2026, 3, 1)),  # editorial update, no re-acceptance flag
    ]
    world = World(tmp_path, documents)
    world.signed_up_with(("terms", "1"))
    assert [(d.type, d.version) for d in await world.service.pending(world.user)] == [("terms", "2.1")]

    await world.service.accept(world.user, [("terms", "2.1")])

    assert await world.service.pending(world.user) == []


async def test_stale_or_unknown_versions_are_refused_and_nothing_is_recorded(
    tmp_path: Path, docs: list[LegalDocument]
) -> None:
    world = World(tmp_path, docs)
    for items in ([("terms", "1")], [("terms", "3")], [("terms", "2"), ("privacy", "9")], [("eula", "1")], []):
        with pytest.raises(LegalVersionNotCurrent):
            await world.service.accept(world.user, items)
    assert world.accounts.legal == [] and world.entries(ACTION_LEGAL_ACCEPTED) == []


async def test_audit_failure_records_no_acceptance(tmp_path: Path, docs: list[LegalDocument]) -> None:
    world = World(tmp_path, docs)

    async def failing(entry: object) -> None:
        raise RuntimeError("audit store down")

    world.store.audit_sink = failing
    with pytest.raises(RuntimeError):
        await world.service.accept(world.user, [("terms", "2"), ("privacy", "1")])
    assert world.accounts.legal == []


async def test_cookie_consent_is_audited_only_where_analytics_is_enabled(
    tmp_path: Path, docs: list[LegalDocument]
) -> None:
    disabled = World(tmp_path, docs)
    with pytest.raises(RuntimeError):
        await disabled.service.record_cookie_consent(None, "accept")
    assert disabled.entries(ACTION_COOKIE_CONSENT) == []

    world = World(tmp_path, docs, analytics=True)
    await world.service.record_cookie_consent(None, "accept", ip=IP)
    await world.service.record_cookie_consent(world.user, "reject")  # withdrawal
    with pytest.raises(ValueError):
        await world.service.record_cookie_consent(world.user, "maybe")

    anonymous, user = world.entries(ACTION_COOKIE_CONSENT)
    assert anonymous.actor_id == ANONYMOUS_ACTOR and anonymous.details["choice"] == "accept"
    assert anonymous.details["cookie_policy_version"] == "1"
    assert user.actor_id == str(world.user) and user.details["choice"] == "reject"


def test_privacy_categories_list_every_pii_category_with_purpose_and_retention() -> None:
    view = privacy_categories(retention=RetentionSection())

    assert [c["id"] for c in view] == list(PII_CATEGORIES)
    assert all(c["label"] and c["purpose"] and c["retention"] for c in view)
    by_id = {c["id"]: c for c in view}
    assert by_id["assistant_conversations"]["retention_key"] == "retention.assistant_conversations"
    assert by_id["assistant_conversations"]["retention_hours"] == 720
    assert by_id["support_messages"]["retention_key"] == "retention.support_messages"
    assert by_id["support_messages"]["retention_hours"] == 8760
