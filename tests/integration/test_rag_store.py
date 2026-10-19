"""Integration test for the pgvector RAG store (task 23; Req 4.7).

Runs against the throwaway migrated database from conftest.py (skipped when
Postgres at DATABASE_URL, default 127.0.0.1:15432, is unreachable). Uses the
deterministic HashingEmbedder, so no embedding API key is needed.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text

from ddi_ai.rag.chunker import HashingEmbedder, SourceDocument, TextChunker, WordTokenCounter
from ddi_ai.rag.store import PgVectorRAGStore, RRFReranker

pytestmark = pytest.mark.integration


def make_store(session) -> PgVectorRAGStore:
    @asynccontextmanager
    async def factory():
        yield session  # shared test session; the fixture rolls everything back

    return PgVectorRAGStore(HashingEmbedder(1536), factory, reranker=RRFReranker())


DOCS = [
    SourceDocument("Docker networking: bridge networks connect containers", "docker", "script", "net", lesson_id="s01e01"),
    SourceDocument("Volumes persist data outside containers", "docker", "transcript", "vol", lesson_id="s01e02"),
    SourceDocument("Multi-stage builds keep images small", "docker", "script", "build", lesson_id="s01e03"),
    SourceDocument("Docker networking in another course", "other-course", "script", "other"),
]


async def test_insert_search_and_dedupe(db_session):
    store = make_store(db_session)
    await store.ping()
    chunker = TextChunker(50, 0, counter=WordTokenCounter())

    first = await store.index_documents(DOCS, chunker)
    second = await store.index_documents(DOCS, chunker)
    assert first.added == 4
    assert second.added == 0 and second.skipped == 4

    hits = await store.search("Docker networking", 3, {"course_slug": "docker"})
    assert hits[0].meta("source_id") == "net"
    assert all(h.meta("course_slug") == "docker" for h in hits)
    assert 0 < hits[0].vector_score <= 1

    scripts = await store.search("containers", 10, {"course_slug": "docker", "doc_type": "script"})
    assert {h.meta("source_id") for h in scripts} == {"net", "build"}
    lesson = await store.search("containers", 10, {"lesson_id": "s01e02"})
    assert [h.meta("source_id") for h in lesson] == ["vol"]
    assert await store.count({"course_slug": "docker"}) == 3

    stored = await db_session.scalar(
        text("SELECT vector_dims(embedding) FROM documents WHERE metadata->>'source_id' = 'net'")
    )
    assert stored == 1536


async def test_hnsw_cosine_index_exists(db_session):
    indexdef = await db_session.scalar(
        text("SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_documents_embedding_hnsw'")
    )
    assert indexdef is not None and "hnsw" in indexdef and "vector_cosine_ops" in indexdef
