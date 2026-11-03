"""Shared test world for the Assistant service and routes (task 14.9).

Real collaborators (guard, context builder, CapService over InMemoryCostUsageStore,
InMemoryRateLimiter, Envelope, ConversationLog over InMemoryConversationStore,
SupportHandoff over InMemorySupportStore); only the LLM is a scripted fake.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from ddi_ai.assistant.context import ContextBuilder
from ddi_ai.assistant.guard import AssistantGuard
from ddi_ai.assistant.handoff import SUPPORT_CATEGORY, InMemorySupportStore, SupportHandoff
from ddi_ai.assistant.kb import KBEntry, KnowledgeBase
from ddi_ai.assistant.service import (
    ASSISTANT_CATEGORY,
    AssistantService,
    ConversationLog,
    InMemoryConversationStore,
    LLMUsage,
    RateLimits,
    ip_blind_indexer,
)
from ddi_ai.billing.caps import CapLimits, CapService, InMemoryCostUsageStore
from ddi_ai.billing.entitlements import InMemoryEntitlementStore
from ddi_ai.billing.ledger import InMemoryCreditLedger
from ddi_ai.security.crypto import Envelope
from ddi_ai.security.ratelimit import InMemoryRateLimiter

KEK = "k" * 32
INDEX_KEY = "i" * 32
NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
COST = "0.0012345671"  # recorded as 0.001235 (6 dp, rounded up)

KB = KnowledgeBase(
    (KBEntry(id="getting-started", title="Getting started", body="Open the guide to start.", source="file"),)
)

REPLY_MESSAGE = (
    "To get started, open the getting started guide and follow the steps there. "
    "It explains everything you need for your first course."
)
REPLY = json.dumps(
    {
        "message": REPLY_MESSAGE,
        "actions": [{"id": "open_pricing", "label": "See plans"}],
        "sources": [{"kb_id": "getting-started"}],
        "account_facts": [],
        "unknown": False,
    }
)


def chunks(text: str, size: int = 10) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def ts(self) -> float:
        return self.now.timestamp()

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class EmptySearch:
    """KB search with no passages (the guard validates cited ids against :data:`KB`)."""

    async def search(self, query: str, k: int = 8, filters=None) -> list:
        return []


@dataclass
class ScriptedLLM:
    """Yields ``parts`` then the cost; or sleeps ``delay_first`` / raises ``error`` first."""

    parts: list[str] = field(default_factory=lambda: chunks(REPLY))
    cost: str | None = COST
    delay_first: float = 0.0
    error: Exception | None = None
    calls: list[list[dict[str, str]]] = field(default_factory=list)

    async def stream(self, messages: Sequence[Mapping[str, str]]) -> AsyncIterator[str | LLMUsage]:
        self.calls.append([dict(m) for m in messages])
        if self.delay_first:
            await asyncio.sleep(self.delay_first)
        if self.error is not None:
            raise self.error
        for part in self.parts:
            yield part
        if self.cost is not None:
            yield LLMUsage(Decimal(self.cost))


@dataclass
class World:
    service: AssistantService
    llm: ScriptedLLM
    usage: InMemoryCostUsageStore
    caps: CapService
    limiter: InMemoryRateLimiter
    store: InMemoryConversationStore
    log: ConversationLog
    envelope: Envelope
    support_store: InMemorySupportStore
    handoff: SupportHandoff
    clock: Clock

    def ip_key(self, ip: str) -> str:
        return ip_blind_indexer(INDEX_KEY)(ip)


def build_world(
    *,
    llm: ScriptedLLM | None = None,
    rate_limits: RateLimits | None = None,
    limits: CapLimits | None = None,
    first_token_timeout_s: float = 30.0,
) -> World:
    clock = Clock()
    envelope = Envelope(KEK)
    envelope.create_data_key(ASSISTANT_CATEGORY)
    envelope.create_data_key(SUPPORT_CATEGORY)
    usage = InMemoryCostUsageStore()
    caps = CapService(
        usage,
        limits or CapLimits(asst_user=Decimal("0.50"), asst_ip=Decimal("0.10"), asst_platform=Decimal("100.00")),
        clock=clock,
    )
    limiter = InMemoryRateLimiter(clock=clock.ts)
    store = InMemoryConversationStore()
    log = ConversationLog(store, envelope)
    llm = llm or ScriptedLLM()
    context = ContextBuilder(
        store=EmptySearch(), kb=KB, credits=InMemoryCreditLedger(), entitlements=InMemoryEntitlementStore(),
        clock=clock,
    )
    service = AssistantService(
        guard=AssistantGuard(kb=KB, max_message_chars=200, secrets=("seeded-test-secret-value",)),
        context=context,
        llm=llm,
        limiter=limiter,
        caps=caps,
        conversations=log,
        ip_hasher=ip_blind_indexer(INDEX_KEY),
        rate_limits=rate_limits or RateLimits(),
        first_token_timeout_s=first_token_timeout_s,
        clock=clock,
    )
    support_store = InMemorySupportStore()
    handoff = SupportHandoff(support_store, envelope, log, limiter=limiter, clock=clock)
    return World(service, llm, usage, caps, limiter, store, log, envelope, support_store, handoff, clock)
