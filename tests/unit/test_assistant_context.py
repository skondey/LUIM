"""Unit tests for the Assistant context builder (task 14.4; Req 25.1, 25.12, 26.1, 26.7).

Real in-memory RAG store, Credit_Ledger and Entitlement store. No DB, no network.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ddi_ai.access.model import ANONYMOUS, LEARNER, Scope, Subject
from ddi_ai.assistant.context import (
    AccountSummary,
    AssistantContext,
    ContextBuilder,
    EntitlementSummary,
    build_context,
    has_valid_session,
)
from ddi_ai.assistant.kb import KnowledgeBase, build_knowledge_base, index_knowledge_base
from ddi_ai.billing.entitlements import InMemoryEntitlementStore
from ddi_ai.billing.ledger import InMemoryCreditLedger
from ddi_ai.rag.chunker import HashingEmbedder, TextChunker, WordTokenCounter
from ddi_ai.rag.store import InMemoryRAGStore

ALICE = str(uuid.uuid4())
BOB = str(uuid.uuid4())

ENTRIES = {
    "credits.md": ("credits", "Credits", "Credits pay for Custom_Course generation runs."),
    "pricing.md": ("pricing", "Pricing", "Plans and prices are listed on the pricing page."),
    "voice.md": ("voice", "Voice studio", "Enrol your voice in the voice studio."),
    "privacy.md": ("privacy", "Privacy", "Export or delete your data in privacy settings."),
}


class CourseTitles:
    """In-memory owned-course titles per user; records which users were asked about."""

    def __init__(self, titles: dict[str, list[str]]) -> None:
        self.titles = titles
        self.asked: list[str] = []

    async def owned_course_titles(self, user_id: str) -> Iterable[str]:
        self.asked.append(user_id)
        return list(self.titles.get(user_id, []))


class RecordingLedger(InMemoryCreditLedger):
    def __init__(self) -> None:
        super().__init__()
        self.asked: list[str] = []

    def balance(self, user_id: object) -> int:
        self.asked.append(str(user_id))
        return super().balance(user_id)


class BrokenLedger:
    def balance(self, user_id: str) -> int:
        raise ConnectionError("db down")


class BadLedger:
    def balance(self, user_id: str) -> object:
        return "100"  # not an int


def write_kb(directory: Path, entries: dict[str, tuple[str, str, str]]) -> KnowledgeBase:
    directory.mkdir(parents=True, exist_ok=True)
    for name, (kb_id, title, body) in entries.items():
        (directory / name).write_text(f"---\nid: {kb_id}\ntitle: {title}\n---\n{body}\n", encoding="utf-8")
    return build_knowledge_base(directory)


def chunker() -> TextChunker:
    return TextChunker(40, 5, counter=WordTokenCounter())


def user(user_id: str = ALICE, **kwargs) -> Subject:
    return Subject(user_id=user_id, role=kwargs.pop("role", LEARNER), email_verified=True, **kwargs)


@pytest.fixture
async def world(tmp_path):
    kb = write_kb(tmp_path / "kb", ENTRIES)
    store = InMemoryRAGStore(HashingEmbedder(256))
    await index_knowledge_base(store, kb, chunker())

    ledger = RecordingLedger()
    ledger.grant(ALICE, 120)
    ledger.grant(BOB, 9999)

    ents = InMemoryEntitlementStore()
    ents.grant(ALICE, Scope.program_builder(), source="admin_grant")
    ents.grant(BOB, Scope.all_catalogue(), source="admin_grant")

    courses = CourseTitles({ALICE: ["Docker basics", " Docker  basics ", "Kubernetes 101"], BOB: ["Bob's secret course"]})
    deps = dict(store=store, kb=kb, credits=ledger, entitlements=ents, courses=courses)
    return deps


async def test_anonymous_gets_kb_only_and_no_account_lookup(world):
    ctx = await build_context(ANONYMOUS, "How do credits work?", **world)
    assert ctx.passages and ctx.account is None and not ctx.account_unavailable
    assert world["credits"].asked == [] and world["courses"].asked == []
    assert "credits" in ctx.kb_ids


async def test_signed_in_user_gets_only_their_own_summary(world):
    ctx = await build_context(user(), "How many credits do I have?", **world)
    assert ctx.account == AccountSummary(
        role=LEARNER,
        entitlements=(EntitlementSummary("program_builder"),),
        credit_balance=120,
        owned_course_titles=("Docker basics", "Kubernetes 101"),
    )
    # Only the caller was looked up; nothing of Bob's is anywhere in the context.
    assert set(world["credits"].asked) == {ALICE} and set(world["courses"].asked) == {ALICE}
    assert "9999" not in repr(ctx.account) and "Bob" not in repr(ctx) and BOB not in repr(ctx)
    assert ALICE not in repr(ctx)  # the summary carries no identifiers


async def test_summary_is_fetched_fresh_for_each_message(world):
    first = await build_context(user(), "credits", **world)
    world["credits"].grant(ALICE, 30)
    pb = world["entitlements"].entitlements(ALICE)[0]
    world["entitlements"].revoke(ALICE, pb.id)
    world["entitlements"].grant(ALICE, Scope.course("docker"), source="admin_grant")

    second = await build_context(user(), "credits", **world)
    assert first.account is not None and second.account is not None
    assert first.account.credit_balance == 120 and second.account.credit_balance == 150
    assert second.account.entitlements == (EntitlementSummary("course", "docker"),)
    assert world["credits"].asked == [ALICE, ALICE]


@pytest.mark.parametrize("credits", [BrokenLedger(), BadLedger()])
async def test_account_failure_returns_kb_only_with_flag(world, credits):
    ctx = await build_context(user(), "How do credits work?", **{**world, "credits": credits})
    assert ctx.account is None and ctx.account_unavailable
    assert ctx.passages  # still answers from the Knowledge_Base


@pytest.mark.parametrize(
    "subject",
    [ANONYMOUS, Subject(user_id=ALICE, role=None), Subject(user_id=ALICE, role=LEARNER, mfa_pending=True)],
)
async def test_subjects_without_a_full_session_are_anonymous(world, subject):
    assert not has_valid_session(subject)
    ctx = await build_context(subject, "credits", **world)
    assert ctx.account is None and not ctx.account_unavailable
    assert world["credits"].asked == []


async def test_expired_entitlements_are_left_out(world):
    later = datetime(3000, 1, 1, tzinfo=UTC)
    ctx = await build_context(user(BOB), "catalogue", **world, now=later)
    assert ctx.account is not None
    assert ctx.account.entitlements == (EntitlementSummary("all_catalogue"),)  # open-ended stays active
    ents = InMemoryEntitlementStore()
    ents.grant(ALICE, Scope.course("docker"), source="admin_grant", valid_until=datetime(2999, 1, 1, tzinfo=UTC))
    ctx = await build_context(user(), "catalogue", **{**world, "entitlements": ents}, now=later)
    assert ctx.account is not None and ctx.account.entitlements == ()


async def test_top_k_and_empty_message(world):
    ctx = await build_context(ANONYMOUS, "voice studio privacy pricing credits", **world, k=2)
    assert len(ctx.passages) == 2
    assert (await build_context(ANONYMOUS, "   ", **world)).passages == ()
    assert (await build_context(ANONYMOUS, "credits", **world, k=0)).passages == ()


async def test_stale_chunks_of_edited_entries_are_dropped(tmp_path, world):
    store = world["store"]
    edited = dict(ENTRIES, **{"credits.md": ("credits", "Credits", "Credits are now bought in packs only.")})
    kb2 = write_kb(tmp_path / "kb2", edited)
    await index_knowledge_base(store, kb2, chunker())  # old chunks stay in the store

    ctx = await build_context(ANONYMOUS, "credits Custom_Course generation packs", **{**world, "kb": kb2}, k=4)
    texts = " ".join(p.text for p in ctx.passages)
    assert "packs only" in texts and "generation runs" not in texts
    assert all(p.kb_id in kb2 for p in ctx.passages)
    credits = next(p for p in ctx.passages if p.kb_id == "credits")
    assert credits.title == "Credits" and credits.route is None


async def test_context_builder_binds_dependencies(world):
    builder = ContextBuilder(**world, k=3)
    ctx = await builder.build_context(user(), "voice studio")
    assert isinstance(ctx, AssistantContext)
    assert ctx.account is not None and ctx.account.credit_balance == 120
    assert 0 < len(ctx.passages) <= 3


async def test_courses_source_is_optional(world):
    ctx = await build_context(user(), "credits", **{**world, "courses": None})
    assert ctx.account is not None and ctx.account.owned_course_titles == ()
