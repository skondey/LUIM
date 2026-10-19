"""Unit tests for the RAG store (task 23; Req 4.7). No database, no network."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from ddi_ai.agents.scriptwriter import LexicalResearchRetriever, ResearchRetriever
from ddi_ai.config.loader import load_config
from ddi_ai.llm import LLMClient
from ddi_ai.rag.chunker import (
    ApproxTokenCounter,
    HashingEmbedder,
    SourceDocument,
    TextChunker,
    WordTokenCounter,
)
from ddi_ai.rag.retriever import VectorResearchRetriever, index_research, make_research_retriever
from ddi_ai.rag.store import InMemoryRAGStore, RRFReranker, SearchHit, reciprocal_rank_fusion
from ddi_ai.storage.files import LocalFileStorage

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"
KEYS_ENV = {"OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}


class CountingEmbedder(HashingEmbedder):
    """Real hashing embeddings; counts how many texts were embedded."""

    def __init__(self, dim: int = 256) -> None:
        super().__init__(dim)
        self.calls = 0
        self.texts = 0

    async def embed(self, texts):
        self.calls += 1
        self.texts += len(texts)
        return await super().embed(texts)


def doc(text: str, *, slug="docker", doc_type="script", source_id="s1", lesson_id=None) -> SourceDocument:
    return SourceDocument(text, slug, doc_type, source_id, lesson_id=lesson_id)


def research_storage(tmp_path) -> LocalFileStorage:
    storage = LocalFileStorage(tmp_path)
    storage.save("research/docker/20250115T100500000000Z/topic_map.json", FIXTURE.read_bytes())
    return storage


# ------------------------------------------------------------------ chunker


def test_chunks_respect_limit_and_overlap():
    # 40 sentences of 8 unique words: sentence-sized pieces make overlap exact.
    text = " ".join(" ".join(f"w{s}x{i}" for i in range(7)) + f" end{s}." for s in range(40))
    chunker = TextChunker(50, 10, counter=WordTokenCounter())
    chunks = chunker.split_text(text)

    assert len(chunks) > 1
    assert all(len(c.split()) <= 50 for c in chunks)
    for a, b in zip(chunks, chunks[1:]):
        wa, wb = a.split(), b.split()
        overlap = max(n for n in range(0, 11) if n == 0 or wa[-n:] == wb[:n])
        assert 0 < overlap <= 10
    # Nothing is lost: every word appears in some chunk.
    assert set(text.split()) == set(" ".join(chunks).split())


def test_hard_split_without_separators_stays_within_limit():
    chunker = TextChunker(100, 0, counter=ApproxTokenCounter())
    chunks = chunker.split_text("x" * 5000)
    assert len(chunks) == 13
    assert all(ApproxTokenCounter().count(c) <= 100 for c in chunks)


def test_chunk_metadata_and_stable_hashes():
    chunker = TextChunker(50, 5, counter=WordTokenCounter())
    d = SourceDocument("alpha beta gamma", "docker", "transcript", "t1", lesson_id="s01e01", url="https://x")
    (c,) = chunker.chunk(d)
    assert c.metadata == {
        "course_slug": "docker", "doc_type": "transcript", "source_id": "t1", "lesson_id": "s01e01", "url": "https://x",
    }
    assert chunker.chunk(SourceDocument("alpha  beta\ngamma", "docker", "transcript", "t1", lesson_id="s01e01"))[
        0
    ].content_hash == c.content_hash  # whitespace-normalized
    with pytest.raises(ValueError):
        SourceDocument("x", "docker", "pdf", "t1")


# -------------------------------------------------------------------- store


async def test_reindexing_is_idempotent():
    embedder = CountingEmbedder()
    store = InMemoryRAGStore(embedder)
    chunker = TextChunker(20, 4, counter=WordTokenCounter())
    docs = [doc(" ".join(f"w{i}" for i in range(60)), source_id="a"), doc("short text", source_id="b")]

    first = await store.index_documents(docs, chunker)
    embedded = embedder.texts
    second = await store.index_documents(docs, chunker)

    assert first.added == len(store) > 2
    assert second.added == 0 and second.skipped == first.total
    assert embedder.texts == embedded  # nothing re-embedded


async def test_search_filters():
    store = InMemoryRAGStore(HashingEmbedder(256))
    await store.index_documents(
        [
            doc("docker networking bridge", slug="docker", doc_type="script", source_id="1", lesson_id="l1"),
            doc("docker networking overlay", slug="docker", doc_type="transcript", source_id="2", lesson_id="l2"),
            doc("docker networking host", slug="k8s", doc_type="script", source_id="3", lesson_id="l1"),
        ],
        TextChunker(50, 0, counter=WordTokenCounter()),
    )

    def ids(hits):
        return sorted(h.meta("source_id") for h in hits)

    assert ids(await store.search("docker networking", 10)) == ["1", "2", "3"]
    assert ids(await store.search("docker networking", 10, {"course_slug": "docker"})) == ["1", "2"]
    assert ids(await store.search("docker networking", 10, {"doc_type": "script"})) == ["1", "3"]
    assert ids(await store.search("docker networking", 10, {"course_slug": "docker", "lesson_id": "l1"})) == ["1"]
    assert ids(await store.search("docker networking", 10, {"doc_type": ["script", "transcript"], "lesson_id": "l2"})) == ["2"]
    assert await store.count({"course_slug": "k8s"}) == 1
    with pytest.raises(ValueError, match="unknown filter"):
        await store.search("x", 1, {"course": "docker"})


async def test_search_ranks_related_text_first():
    store = InMemoryRAGStore(HashingEmbedder(), reranker=RRFReranker())
    await store.index_documents(
        [
            doc("Docker networking: bridge networks connect containers", source_id="net"),
            doc("Volumes persist data outside containers", source_id="vol"),
            doc("Multi-stage builds keep images small", source_id="build"),
        ],
        TextChunker(50, 0, counter=WordTokenCounter()),
    )
    hits = await store.search("Docker networking", 2)
    assert hits[0].meta("source_id") == "net"
    assert len(hits) == 2


def test_reciprocal_rank_fusion():
    fused = reciprocal_rank_fusion([["a", "b", "c"], ["c", "b"]], k=60)
    assert fused["a"] == pytest.approx(1 / 61)
    assert fused["b"] == pytest.approx(2 / 62)
    assert fused["c"] == pytest.approx(1 / 63 + 1 / 61)


async def test_rrf_rerank_combines_vector_and_lexical_order():
    def hit(name, text, score):
        return SearchHit(text, {"source_id": name}, score, name, 0, score)

    # Vector order A, B, C; lexical order C (both terms), B (one term); A has no query terms.
    hits = [hit("A", "unrelated words here", 0.9), hit("B", "kernel notes", 0.8), hit("C", "kernel namespaces kernel", 0.7)]
    reranked = await RRFReranker().rerank("kernel namespaces", hits)

    assert [h.meta("source_id") for h in reranked] == ["C", "B", "A"]
    assert reranked[0].score == pytest.approx(1 / 63 + 1 / 61)
    assert reranked[-1].lexical_score == 0


# ---------------------------------------------------------------- retriever


async def test_retriever_maps_snippets_and_caches(tmp_path):
    storage = research_storage(tmp_path)
    embedder = CountingEmbedder()
    store = InMemoryRAGStore(embedder, reranker=RRFReranker())
    result, topic_map, _ = await index_research(storage, "Docker", store)
    again, _, _ = await index_research(storage, "Docker", store)
    assert result.added > 0 and again.added == 0

    retriever = VectorResearchRetriever(store, "Docker")
    assert isinstance(retriever, ResearchRetriever)
    snippets = await retriever.retrieve("Docker networking bridge", k=4, concept_ids=["volumes"])
    assert snippets[0].concept_id == "volumes"  # requested concept first
    assert snippets[0].source_ids == ("S1",) and snippets[0].kind == "concept"
    assert any(s.concept_id in {"network-drivers", "bridge-networks"} for s in snippets)
    assert len(snippets) <= 4

    calls = embedder.calls
    misses = retriever.cache_misses
    assert await retriever.retrieve("Docker networking bridge", k=4, concept_ids=["volumes"]) == snippets
    assert embedder.calls == calls  # served from cache: no query embedding
    assert retriever.cache_misses == misses and retriever.cache_hits == 2  # concept + general search

    hints = await retriever.prerequisite_hints(topic_map.concept("bridge-networks"))
    assert hints and "bridge-networks" not in hints


async def test_factory_falls_back_to_lexical_when_disabled(tmp_path):
    storage = research_storage(tmp_path)
    config = load_config("test", env={})
    assert config.rag.enabled is False
    assert isinstance(await make_research_retriever(config, storage, "Docker"), LexicalResearchRetriever)


async def test_factory_falls_back_when_store_unusable(tmp_path):
    storage = research_storage(tmp_path)
    # 64-d embeddings cannot go into vector(1536): the pgvector store refuses before connecting.
    config = load_config("test", env={}, overrides={"rag": {"enabled": True, "embedder": "hashing", "embedding_dim": 64}})
    assert isinstance(await make_research_retriever(config, storage, "Docker"), LexicalResearchRetriever)


async def test_factory_returns_vector_retriever_with_working_store(tmp_path):
    storage = research_storage(tmp_path)
    config = load_config("test", env={}, overrides={"rag": {"enabled": True, "embedder": "hashing"}})
    store = InMemoryRAGStore(HashingEmbedder())
    retriever = await make_research_retriever(config, storage, "Docker", store=store)
    assert isinstance(retriever, VectorResearchRetriever)
    assert len(store) > 0  # research was indexed


# ------------------------------------------------------------- LLM embed


async def test_llm_embed_records_cost():
    seen = {}

    async def fake_embedding(**kwargs):
        seen.update(kwargs)
        return {
            "data": [{"index": i, "embedding": [0.1, 0.2, 0.3]} for i in range(len(kwargs["input"]))],
            "usage": {"prompt_tokens": 1000},
        }

    llm = LLMClient(load_config("test", env=KEYS_ENV), embedding_fn=fake_embedding, use_litellm_helpers=False)
    response = await llm.embed(["a", "b"], model="text-embedding-3-small", provider="openai")

    assert seen["model"] == "openai/text-embedding-3-small"
    assert len(response.vectors) == 2
    assert response.cost_usd == Decimal("0.00002")  # 1000 tokens at $0.02 / 1M
    assert llm.usage.calls == 1 and llm.usage.cost_usd == Decimal("0.00002")
