"""Bug-condition exploration tests, spec ``author-voice-and-video-quality-fix``, defect C7 (backend).

Property 1 (Bug Condition): with no Knowledge_Base embedding key, the Assistant still answers
from the Knowledge_Base (lexical retrieval, no embedding call); a KB question ends in a
``done`` event, not ``503 assistant_unavailable`` (bugfix.md 1.23, 2.30).

These tests encode the EXPECTED behaviour. On the unfixed code they FAIL; the failure is
the counterexample that confirms the defect. Do not weaken them to make them pass.

The KB store under test is the one the real wiring builds: ``_wire_assistant``
(ddi_ai/api/wiring.py) runs with only its infrastructure replaced (no Postgres session
maker, a local Envelope instead of the stored data keys). Redis clients are created but
never contacted. The rest of the service is the shared offline test world
(tests/assistant/service_fakes.py). No embedding key is configured and nothing calls a
paid provider or the network.

Counterexample on unfixed code: ``_wire_assistant`` always builds
``PgVectorRAGStore(build_embedder(config), ...)`` with the LiteLLM/OpenAI embedder;
``RAGStore.search`` embeds the query first and raises ``LLMConfigError`` ("OPENAI_API_KEY
is not set"), so ``AssistantService.prepare`` answers ``Refusal(503, "assistant_unavailable")``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ddi_ai.access.model import ANONYMOUS
from ddi_ai.assistant.context import ContextBuilder
from ddi_ai.assistant.kb import KB_FILTERS
from ddi_ai.assistant.service import PreparedMessage
from ddi_ai.billing.entitlements import InMemoryEntitlementStore
from ddi_ai.billing.ledger import InMemoryCreditLedger
from ddi_ai.config.loader import load_config
from ddi_ai.security.crypto import Envelope
from tests.assistant.service_fakes import build_world

KEK = "k" * 40
IP = "203.0.113.7"
KB_ID = "install-help"
KB_ENTRY = f"""---
id: {KB_ID}
title: Installing Docker for the course
route: /courses/docker
---

To install Docker for the course, open the lesson "Installing Docker" and follow the steps
for your operating system. On Linux install Docker Engine packages; on Windows and Mac
install Docker Desktop. Verify with docker --version and docker info.
"""
QUESTION = "How do I install Docker for the course?"


class _NoDatabase:
    """Session maker of an environment without Postgres: any use fails like a refused connection."""

    def __call__(self, *args, **kwargs):
        raise ConnectionRefusedError("no database in this test")


async def _local_envelope(_maker, _kek, categories):
    envelope = Envelope(KEK)
    for category in categories:
        envelope.create_data_key(category)
    return envelope


@pytest.fixture
def no_embedding_key_config(tmp_path):
    kb_dir = tmp_path / "knowledge_base"
    kb_dir.mkdir()
    (kb_dir / f"{KB_ID}.md").write_text(KB_ENTRY, encoding="utf-8")
    # env={}: no OPENAI_API_KEY (the embedding key) and no other provider key; rrf avoids any model download.
    return load_config(
        "test",
        env={"DDI_DATA_KEK": KEK},
        overrides={"assistant": {"knowledge_base_dir": str(kb_dir)}, "rag": {"reranker": "rrf"}},
    )


@pytest.fixture
async def wired_context(no_embedding_key_config, monkeypatch) -> ContextBuilder:
    import ddi_ai.api.wiring as wiring
    import ddi_ai.db.session as db_session

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(db_session, "get_async_sessionmaker", lambda *a, **k: _NoDatabase())
    monkeypatch.setattr(wiring, "load_platform_envelope", _local_envelope)
    config = no_embedding_key_config
    assert config.secrets.openai_api_key is None

    state = SimpleNamespace()
    await wiring._wire_assistant(state, config)
    context = state.assistant_service.context
    assert isinstance(context, ContextBuilder)
    assert KB_ID in context.kb
    return context


async def test_kb_question_without_embedding_key_ends_in_done(wired_context):
    world = build_world()
    # The offline world, but with the Knowledge_Base store and KB the real wiring chose.
    world.service.context = ContextBuilder(
        store=wired_context.store, kb=wired_context.kb, credits=InMemoryCreditLedger(),
        entitlements=InMemoryEntitlementStore(), clock=world.clock,
    )  # fmt: skip

    prepared = await world.service.prepare(ANONYMOUS, QUESTION, ip=IP)

    assert isinstance(prepared, PreparedMessage), (
        f"KB question refused without an embedding key: {prepared!r} "
        f"(store: {type(wired_context.store).__name__})"
    )
    events = [e async for e in world.service.stream(prepared)]
    assert [e.event for e in events][-1] == "done"


async def test_wired_kb_store_answers_lexically_without_an_embedding_call(wired_context):
    hits = await wired_context.store.search(QUESTION, k=4, filters=KB_FILTERS)

    assert hits, "no Knowledge_Base passage found for a question the KB answers"
    top = hits[0]
    assert top.metadata.get("kb_id") == KB_ID
    assert wired_context.kb.is_current(top.metadata)  # passes the context builder's freshness check
