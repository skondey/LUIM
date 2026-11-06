"""Lexical Knowledge_Base store and its selection rule (bugfix C7; Req 2.30)."""

from __future__ import annotations

from ddi_ai.assistant.kb import KB_FILTERS, KBEntry, KnowledgeBase
from ddi_ai.assistant.lexical_store import LexicalKBStore, lexical_fallback_reason
from ddi_ai.config.loader import load_config
from ddi_ai.rag.chunker import TextChunker, WordTokenCounter

KB = KnowledgeBase(
    (
        KBEntry(id="credits", title="Credits", body="Credits pay for generated courses.", source="file"),
        KBEntry(id="voice", title="Voice enrolment", body="Record samples to enrol your voice.", source="file"),
    )
)


def store() -> LexicalKBStore:
    return LexicalKBStore.from_knowledge_base(KB, TextChunker(50, 5, counter=WordTokenCounter()))


async def test_search_ranks_the_matching_entry_first_and_skips_non_matches():
    hits = await store().search("How do I enrol my voice?", k=4, filters=KB_FILTERS)

    assert [h.metadata["kb_id"] for h in hits] == ["voice"]
    assert KB.is_current(hits[0].metadata)


async def test_search_without_a_match_or_with_other_filters_returns_nothing():
    s = store()
    assert await s.search("kubernetes", k=4, filters=KB_FILTERS) == []
    assert await s.search("credits", k=4, filters={"doc_type": "script"}) == []
    assert await s.search("   ", k=4) == []


def test_fallback_reason_follows_rag_enabled_and_the_embedding_key():
    assert lexical_fallback_reason(load_config("test", env={})) == "rag.enabled is false"
    no_key = load_config("test", env={}, overrides={"rag": {"enabled": True}})
    assert lexical_fallback_reason(no_key) == "OPENAI_API_KEY is not set"
    with_key = load_config("test", env={"OPENAI_API_KEY": "sk-test"}, overrides={"rag": {"enabled": True}})
    assert lexical_fallback_reason(with_key) is None
    hashing = load_config("test", env={}, overrides={"rag": {"enabled": True, "embedder": "hashing"}})
    assert lexical_fallback_reason(hashing) is None
