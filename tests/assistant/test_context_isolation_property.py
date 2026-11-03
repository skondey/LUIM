"""Property 73: Assistant context isolation (task 14.5).

For any multi-user population held in a real in-memory Credit_Ledger,
Entitlement store and owned-courses store, and any caller,
:func:`ddi_ai.assistant.context.build_context`:

- for a caller with a valid Session, returns exactly the caller's own account
  summary, and the account sources are asked about the caller only;
- for anonymous callers and callers without a valid Session (no role, MFA
  pending), returns Knowledge_Base passages only and asks no account source;
- fetches the summary fresh on every call, so changes between two consecutive
  calls show up in the second one;
- never puts another user's id, course title or Credit balance anywhere in the
  context.

**Validates: Requirements 25.1, 26.1, 26.7**
"""

# Feature: paid-access-security-and-assistant, Property 73: Assistant context isolation

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, field

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.access.model import ADMIN, ANONYMOUS, AUTHOR, LEARNER, Scope, Subject
from ddi_ai.assistant.context import AccountSummary, AssistantContext, EntitlementSummary, build_context
from ddi_ai.assistant.kb import KBEntry, KnowledgeBase, index_knowledge_base
from ddi_ai.billing.entitlements import InMemoryEntitlementStore
from ddi_ai.billing.ledger import InMemoryCreditLedger
from ddi_ai.rag.chunker import HashingEmbedder, TextChunker, WordTokenCounter
from ddi_ai.rag.store import InMemoryRAGStore

# Same Knowledge_Base content as tests/unit/test_assistant_context.py, built without files.
KB = KnowledgeBase(
    (
        KBEntry(id="credits", title="Credits", body="Credits pay for Custom_Course generation runs.", source="file"),
        KBEntry(id="pricing", title="Pricing", body="Plans and prices are listed on the pricing page.", source="file"),
        KBEntry(id="voice", title="Voice studio", body="Enrol your voice in the voice studio.", source="file"),
        KBEntry(id="privacy", title="Privacy", body="Export or delete your data in privacy settings.", source="file"),
    )
)

COURSE_REFS = ("docker", "kubernetes", "python")


# ======================================================== recording sources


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


class RecordingEntitlements(InMemoryEntitlementStore):
    def __init__(self) -> None:
        super().__init__()
        self.asked: list[str] = []

    def active_scopes(self, user_id: object, now=None):
        self.asked.append(str(user_id))
        return super().active_scopes(user_id, now)


# ================================================================ population


@dataclass
class UserData:
    user_id: str
    balance: int
    scopes: list[Scope]
    titles: list[str]
    role: str = LEARNER


@dataclass
class World:
    store: InMemoryRAGStore
    ledger: RecordingLedger
    ents: RecordingEntitlements
    courses: CourseTitles
    users: list[UserData] = field(default_factory=list)

    def deps(self) -> dict:
        return dict(store=self.store, kb=KB, credits=self.ledger, entitlements=self.ents, courses=self.courses)

    def reset_asked(self) -> None:
        self.ledger.asked.clear()
        self.ents.asked.clear()
        self.courses.asked.clear()

    def asked(self) -> list[str]:
        return [*self.ledger.asked, *self.ents.asked, *self.courses.asked]


scopes = st.one_of(
    st.just(Scope.program_builder()),
    st.just(Scope.all_catalogue()),
    st.sampled_from(COURSE_REFS).map(Scope.course),
)


@st.composite
def populations(draw) -> list[UserData]:
    n = draw(st.integers(min_value=2, max_value=5))
    ids = draw(st.lists(st.uuids(), min_size=n, max_size=n, unique=True))
    # Seven-digit balances, all distinct: one user's balance can never be a substring of another's.
    balances = draw(st.lists(st.integers(1_000_000, 9_999_999), min_size=n, max_size=n, unique=True))
    users = []
    for i, (uid, bal) in enumerate(zip(ids, balances, strict=True)):
        # "u<i>q" tags make every title unique to its owner and never a substring of another's.
        words = draw(st.lists(st.sampled_from(["Docker", "Kubernetes", "Basics", "Advanced", "Lab"]), max_size=3))
        titles = [f"Course u{i}q {w}" for w in dict.fromkeys(words)]
        users.append(
            UserData(
                user_id=str(uid),
                balance=bal,
                scopes=draw(st.lists(scopes, max_size=4)),
                titles=titles,
                role=draw(st.sampled_from([LEARNER, AUTHOR, ADMIN])),
            )
        )
    return users


async def make_world(users: list[UserData]) -> World:
    store = InMemoryRAGStore(HashingEmbedder(256))
    await index_knowledge_base(store, KB, TextChunker(40, 5, counter=WordTokenCounter()))
    world = World(store, RecordingLedger(), RecordingEntitlements(), CourseTitles({}), users)
    for u in users:
        world.ledger.grant(u.user_id, u.balance)
        for scope in u.scopes:
            world.ents.grant(u.user_id, scope, source="admin_grant")
        world.courses.titles[u.user_id] = list(u.titles)
    return world


def expected_summary(u: UserData) -> AccountSummary:
    ents = {EntitlementSummary(s.kind, s.ref) for s in u.scopes}
    return AccountSummary(
        role=u.role,
        entitlements=tuple(sorted(ents, key=lambda e: (e.scope, e.course or ""))),
        credit_balance=u.balance,
        owned_course_titles=tuple(dict.fromkeys(u.titles)),
    )


def signed_in(u: UserData) -> Subject:
    return Subject(user_id=u.user_id, role=u.role, email_verified=True)


def assert_kb_only_passages(ctx: AssistantContext) -> None:
    assert all(p.kb_id in KB for p in ctx.passages)
    for p in ctx.passages:
        entry = KB.get(p.kb_id)
        assert entry is not None and p.title == entry.title and p.route == entry.route


def assert_no_other_users(ctx: AssistantContext, others: Iterable[UserData]) -> None:
    whole = repr(ctx)
    # Balances are only searched for in account data and passage text: passage scores are
    # floats whose digits could contain any seven-digit run by chance.
    account_text = repr(ctx.account) + " ".join(p.kb_id + p.title + p.text for p in ctx.passages)
    for other in others:
        assert other.user_id not in whole
        assert all(t not in whole for t in other.titles)
        assert str(other.balance) not in account_text


def messages_for(users: list[UserData]) -> st.SearchStrategy[str]:
    """Plain questions, plus ones that name another user's data."""
    plain = st.sampled_from(["How many credits do I have?", "voice studio", "pricing plans", "privacy", "   "])
    naming = st.sampled_from(users).map(
        lambda u: f"What does {u.user_id} own? {' '.join(u.titles)} balance {u.balance}"
    )
    return st.one_of(plain, naming)


# ================================================================ properties


@settings(max_examples=150, deadline=None)
@given(data=st.data(), users=populations())
def test_signed_in_caller_gets_only_their_own_summary(data, users):
    caller = data.draw(st.sampled_from(users), label="caller")
    message = data.draw(messages_for(users), label="message")
    others = [u for u in users if u is not caller]

    async def scenario() -> None:
        world = await make_world(users)
        ctx = await build_context(signed_in(caller), message, **world.deps())

        assert ctx.account == expected_summary(caller)
        assert not ctx.account_unavailable
        # Every account source was asked about the caller, once, and about nobody else.
        assert world.ledger.asked == [caller.user_id]
        assert world.ents.asked == [caller.user_id]
        assert world.courses.asked == [caller.user_id]
        assert_kb_only_passages(ctx)
        assert_no_other_users(ctx, others)
        assert caller.user_id not in repr(ctx)  # the summary carries no identifiers

    asyncio.run(scenario())


@settings(max_examples=150, deadline=None)
@given(data=st.data(), users=populations())
def test_callers_without_a_valid_session_get_kb_only(data, users):
    target = data.draw(st.sampled_from(users), label="session_user")
    subject = data.draw(
        st.sampled_from(
            [
                ANONYMOUS,
                Subject(user_id=target.user_id, role=None, email_verified=True),  # revoked/orphaned role
                Subject(user_id=target.user_id, role=target.role, email_verified=True, mfa_pending=True),
                Subject(user_id=None, role=LEARNER, email_verified=True),  # expired Session cookie
            ]
        ),
        label="subject",
    )
    message = data.draw(messages_for(users), label="message")

    async def scenario() -> None:
        world = await make_world(users)
        ctx = await build_context(subject, message, **world.deps())

        assert ctx.account is None and not ctx.account_unavailable
        assert world.asked() == []
        assert_kb_only_passages(ctx)
        assert_no_other_users(ctx, users)

    asyncio.run(scenario())


@settings(max_examples=100, deadline=None)
@given(
    data=st.data(),
    users=populations(),
    extra_credits=st.integers(1, 999),
    new_scope=scopes,
    revoke_first=st.booleans(),
    new_title=st.sampled_from(["Fresh", "Renamed", "Extra"]),
)
def test_summary_reflects_changes_between_consecutive_calls(data, users, extra_credits, new_scope, revoke_first, new_title):
    caller = data.draw(st.sampled_from(users), label="caller")
    others = [u for u in users if u is not caller]

    async def scenario() -> None:
        world = await make_world(users)
        subject = signed_in(caller)
        first = await build_context(subject, "credits", **world.deps())
        assert first.account == expected_summary(caller)

        # Change the caller's account between the two messages ...
        world.ledger.grant(caller.user_id, extra_credits)
        caller.balance += extra_credits
        records = world.ents.entitlements(caller.user_id)
        if revoke_first and records:
            world.ents.revoke(caller.user_id, records[0].id)
            caller.scopes.remove(records[0].scope)
        world.ents.grant(caller.user_id, new_scope, source="admin_grant")
        caller.scopes.append(new_scope)
        title = f"Course u{users.index(caller)}q {new_title}"
        world.courses.titles[caller.user_id].append(title)
        caller.titles.append(title)
        # ... and other users' accounts too; none of that may show up for the caller.
        for other in others:
            world.ledger.grant(other.user_id, 1)
            world.ents.grant(other.user_id, Scope.all_catalogue(), source="admin_grant")

        world.reset_asked()
        second = await build_context(subject, "credits", **world.deps())
        assert second.account == expected_summary(caller)
        assert second.account is not None and second.account.credit_balance == first.account.credit_balance + extra_credits
        assert set(world.asked()) == {caller.user_id}
        # Others' balances moved by +1, so only ids and titles are searched for here.
        for other in others:
            assert other.user_id not in repr(second)
            assert all(t not in repr(second) for t in other.titles)

    asyncio.run(scenario())
