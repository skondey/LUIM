"""Assistant context builder (task 14.4; Req 25.1, 25.12, 26.1, 26.7).

The Assistant cannot fetch anything itself (design decision 10). For every
message the backend calls :func:`build_context`, and the result is the only
data the LLM sees besides the system prompt and the message:

* ``passages`` - the top-k Knowledge_Base chunks for the message, searched in
  the RAG store with :data:`~ddi_ai.assistant.kb.KB_FILTERS` (``doc_type='kb'``).
  Chunks of entries that were edited or removed are dropped with
  :meth:`KnowledgeBase.is_current`, so every passage cites a current entry.
* ``account`` - an :class:`AccountSummary` of the *caller's own* account (role,
  active Entitlements, Credit balance, owned course titles), only when the
  :class:`~ddi_ai.access.model.Subject` carries a valid Session. It is read
  fresh on every call, keyed only by ``subject.user_id``, and never cached, so
  a change shows in the next reply and nothing carries over between messages
  (Req 25.1, 26.7).

Isolation (Req 26.1): the account sources are only ever asked about
``subject.user_id``. The summary holds no user id, email, name, ledger rows,
payment data or other PII; just the four fields the requirements allow.

Session validity: the Access_Gate builds a Subject with a ``user_id`` only for
a valid, unrevoked Session; absent, expired or revoked Sessions arrive as
:data:`~ddi_ai.access.model.ANONYMOUS`. A Session still waiting for MFA, or an
account with no role (migration-orphaned, Req 12.7), is treated as anonymous
too: such a caller is not fully signed in.

Failure (Req 25.12): if any part of the account summary cannot be retrieved, or
a source returns malformed data, the context is KB-only with
``account_unavailable=True`` and contains no role, Entitlement, Credit or course
data at all (no partial summary). Knowledge_Base search errors propagate: the
caller decides how to report an unavailable Assistant (Req 24.7).

``k`` defaults to :data:`DEFAULT_KB_TOP_K`; there is no ``assistant.*`` setting
for it yet.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from ddi_ai.access.model import Entitlement, Role, ScopeKind, Subject
from ddi_ai.assistant.kb import KB_FILTERS, KnowledgeBase

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.billing.entitlements import EntitlementStore
    from ddi_ai.billing.ledger import CreditLedger
    from ddi_ai.rag.store import Filters, SearchHit

logger = logging.getLogger(__name__)

__all__ = [
    "DEFAULT_KB_TOP_K",
    "KB_OVERFETCH",
    "MAX_KB_TOP_K",
    "AccountSummary",
    "AssistantContext",
    "ContextBuilder",
    "CreditBalanceSource",
    "EntitlementScopesSource",
    "EntitlementSummary",
    "KBPassage",
    "KBSearch",
    "OwnedCoursesSource",
    "SqlAccountSource",
    "build_context",
    "has_valid_session",
]

DEFAULT_KB_TOP_K = 6
MAX_KB_TOP_K = 50
# Stale chunks are dropped after search, so ask the store for more than k.
KB_OVERFETCH = 3

T = TypeVar("T")
MaybeAwaitable = T | Awaitable[T]


# ============================================================== protocols


class KBSearch(Protocol):
    """RAG store search (:meth:`ddi_ai.rag.store.RAGStore.search`)."""

    async def search(self, query: str, k: int = 8, filters: Filters | None = None) -> list[SearchHit]: ...


class CreditBalanceSource(Protocol):
    """Available Credit balance of one user (``InMemoryCreditLedger`` fits as is)."""

    def balance(self, user_id: str) -> MaybeAwaitable[int]: ...


class EntitlementScopesSource(Protocol):
    """Entitlements of one user active at ``now`` (``InMemoryEntitlementStore`` fits as is)."""

    def active_scopes(self, user_id: str, now: datetime | None = None) -> MaybeAwaitable[Iterable[Entitlement]]: ...


class OwnedCoursesSource(Protocol):
    """Titles of the courses one user owns (their Custom_Courses)."""

    def owned_course_titles(self, user_id: str) -> MaybeAwaitable[Iterable[str]]: ...


# ================================================================== types


@dataclass(frozen=True)
class KBPassage:
    """One Knowledge_Base chunk; ``kb_id`` is the source reference the Assistant may cite."""

    kb_id: str
    title: str
    text: str
    route: str | None = None
    score: float = 0.0


@dataclass(frozen=True)
class EntitlementSummary:
    """What one active Entitlement grants. ``course`` is the course ref for ``course`` scopes."""

    scope: ScopeKind
    course: str | None = None
    valid_until: datetime | None = None


@dataclass(frozen=True)
class AccountSummary:
    """The caller's own account, and nothing else (Req 25.1, 26.1). Holds no identifiers or PII."""

    role: Role
    entitlements: tuple[EntitlementSummary, ...] = ()
    credit_balance: int = 0
    owned_course_titles: tuple[str, ...] = ()


@dataclass(frozen=True)
class AssistantContext:
    """Everything the LLM may use for one message."""

    passages: tuple[KBPassage, ...] = ()
    account: AccountSummary | None = None
    # Signed-in caller whose summary could not be retrieved (Req 25.12).
    account_unavailable: bool = False

    @property
    def kb_ids(self) -> tuple[str, ...]:
        """Distinct cited-able entry ids, in passage order."""
        return tuple(dict.fromkeys(p.kb_id for p in self.passages))


class _MalformedAccountData(ValueError):
    """An account source returned something that is not the expected shape."""


# ================================================================ helpers


def _utc_now() -> datetime:
    return datetime.now(UTC)


def has_valid_session(subject: Subject) -> bool:
    """True when the caller is fully signed in (see module docstring)."""
    return subject.user_id is not None and subject.role is not None and not subject.mfa_pending


async def _resolve(value: MaybeAwaitable[T]) -> T:
    if inspect.isawaitable(value):
        return await value
    return value


def _summarise_entitlements(values: Iterable[Any], now: datetime) -> tuple[EntitlementSummary, ...]:
    out: set[EntitlementSummary] = set()
    for ent in values:
        if not isinstance(ent, Entitlement):
            raise _MalformedAccountData(f"entitlement source returned {type(ent).__name__}")
        if ent.is_active(now):  # re-check: only Entitlements active right now
            out.add(EntitlementSummary(ent.scope.kind, ent.scope.ref, ent.valid_until))
    far = datetime.max.replace(tzinfo=UTC)
    return tuple(sorted(out, key=lambda e: (e.scope, e.course or "", e.valid_until or far)))


def _check_balance(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _MalformedAccountData(f"credit source returned {type(value).__name__}")
    return value


def _clean_titles(values: Iterable[Any]) -> tuple[str, ...]:
    if isinstance(values, str):
        raise _MalformedAccountData("course source returned a single string")
    titles: dict[str, None] = {}
    for title in values:
        if not isinstance(title, str):
            raise _MalformedAccountData(f"course source returned {type(title).__name__}")
        text = " ".join(title.split())
        if text:
            titles.setdefault(text, None)
    return tuple(titles)


async def _search_passages(store: KBSearch, kb: KnowledgeBase, message: str, k: int) -> tuple[KBPassage, ...]:
    query = message.strip()
    if k <= 0 or not query:
        return ()
    hits = await store.search(query, k=k * KB_OVERFETCH, filters=KB_FILTERS)
    passages: list[KBPassage] = []
    for hit in hits:
        if not kb.is_current(hit.metadata):
            continue
        entry = kb.get(str(hit.metadata["kb_id"]))
        assert entry is not None  # is_current implies the entry exists
        passages.append(KBPassage(entry.id, entry.title, hit.text, entry.route, hit.score))
        if len(passages) == k:
            break
    return tuple(passages)


async def _account_summary(
    subject: Subject,
    credits: CreditBalanceSource,
    entitlements: EntitlementScopesSource,
    courses: OwnedCoursesSource | None,
    now: datetime,
) -> AccountSummary:
    user_id = subject.user_id
    assert user_id is not None and subject.role is not None  # has_valid_session()

    async def titles() -> Iterable[str]:
        return () if courses is None else await _resolve(courses.owned_course_titles(user_id))

    balance, scopes, owned = await asyncio.gather(
        _resolve(credits.balance(user_id)),
        _resolve(entitlements.active_scopes(user_id, now)),
        titles(),
    )
    return AccountSummary(
        role=subject.role,
        entitlements=_summarise_entitlements(scopes, now),
        credit_balance=_check_balance(balance),
        owned_course_titles=_clean_titles(owned),
    )


# ================================================================ builder


async def build_context(
    subject: Subject,
    message: str,
    *,
    store: KBSearch,
    kb: KnowledgeBase,
    credits: CreditBalanceSource,
    entitlements: EntitlementScopesSource,
    courses: OwnedCoursesSource | None = None,
    k: int = DEFAULT_KB_TOP_K,
    now: datetime | None = None,
) -> AssistantContext:
    """KB passages for ``message`` plus, for a valid Session, the caller's own :class:`AccountSummary`.

    Account data is fetched on every call; nothing is cached between messages.
    """
    k = min(max(k, 0), MAX_KB_TOP_K)
    passages = await _search_passages(store, kb, message, k)
    if not has_valid_session(subject):
        return AssistantContext(passages=passages)
    at = now or _utc_now()
    try:
        account = await _account_summary(subject, credits, entitlements, courses, at)
    except Exception as exc:  # any failure -> KB-only, no partial account data (Req 25.12)
        logger.warning("assistant: account summary unavailable (%s)", type(exc).__name__)
        return AssistantContext(passages=passages, account_unavailable=True)
    return AssistantContext(passages=passages, account=account)


@dataclass
class ContextBuilder:
    """:func:`build_context` with its dependencies bound (one per app)."""

    store: KBSearch
    kb: KnowledgeBase
    credits: CreditBalanceSource
    entitlements: EntitlementScopesSource
    courses: OwnedCoursesSource | None = None
    k: int = DEFAULT_KB_TOP_K
    clock: Callable[[], datetime] = field(default=_utc_now)

    async def build_context(self, subject: Subject, message: str) -> AssistantContext:
        return await build_context(
            subject, message, store=self.store, kb=self.kb, credits=self.credits,
            entitlements=self.entitlements, courses=self.courses, k=self.k, now=self.clock(),
        )


# ========================================================= SQL adapter


class SqlAccountSource:
    """All three account sources over PostgreSQL, each read in its own short read-only session.

    Reuses :meth:`CreditLedger.balance` and :meth:`EntitlementStore.active_scopes`.
    Owned course titles are the caller's Custom_Courses (``course_listings.kind='custom'``
    with ``owner_user_id`` = the caller), joined to ``courses`` by slug.
    """

    def __init__(
        self,
        sessionmaker: Callable[[], Any] | None = None,
        *,
        ledger: CreditLedger | None = None,
        store: EntitlementStore | None = None,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._ledger = ledger
        self._store = store

    def _maker(self) -> Callable[[], Any]:
        if self._sessionmaker is None:
            from ddi_ai.db.session import get_async_sessionmaker

            self._sessionmaker = get_async_sessionmaker()
        return self._sessionmaker

    async def balance(self, user_id: str) -> int:
        if self._ledger is None:
            from ddi_ai.billing.ledger import CreditLedger

            self._ledger = CreditLedger()
        async with self._maker()() as session:
            return await self._ledger.balance(session, user_id)

    async def active_scopes(self, user_id: str, now: datetime | None = None) -> frozenset[Entitlement]:
        if self._store is None:
            from ddi_ai.billing.entitlements import EntitlementStore

            self._store = EntitlementStore()
        async with self._maker()() as session:
            return await self._store.active_scopes(session, user_id, now)

    async def owned_course_titles(self, user_id: str) -> Sequence[str]:
        from sqlalchemy import select

        from ddi_ai.db.tables import Course, CourseListing

        uid = uuid.UUID(str(user_id))
        stmt = (
            select(Course.title)
            .join(CourseListing, CourseListing.slug == Course.slug)
            .where(CourseListing.owner_user_id == uid, CourseListing.kind == "custom")
            .order_by(Course.title)
        )
        async with self._maker()() as session:
            return [str(t) for t in (await session.execute(stmt)).scalars().all()]
