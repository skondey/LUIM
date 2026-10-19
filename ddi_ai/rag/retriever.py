"""RAG retrieval for the sub-agents (task 23.3; Req 4.7).

* :class:`VectorResearchRetriever` implements the Scriptwriter's
  :class:`~ddi_ai.agents.scriptwriter.ResearchRetriever` protocol over a
  :class:`~ddi_ai.rag.store.RAGStore`. Chunks map back to
  :class:`~ddi_ai.agents.scriptwriter.ResearchSnippet` (kind, source ids,
  concept id). Like the lexical retriever, the requested concepts come first.
  Results are cached per instance (one instance per run), keyed by
  ``(query, k, concept_ids, filters)``.
* :func:`index_research` indexes the newest research artifacts of a course
  (``topic_map.json`` + ``sources.json`` + gap-research ``notes.json``).
  Re-running it is a no-op thanks to content-hash dedupe.
* :func:`make_research_retriever` returns the vector retriever when
  ``rag.enabled`` and the database is reachable, else the lexical BM25
  retriever (the reason is logged).
* :meth:`VectorResearchRetriever.prerequisite_hints` suggests concepts that
  may be prerequisites of a concept. The Curriculum Architect is not wired to
  it: prerequisites are owned by the deterministic CurriculumEngine and the
  architect must never change them, so hints are advisory input for callers
  (e.g. a review report or a future engine option).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ddi_ai.agents.research_models import Concept, TopicMap, slugify
from ddi_ai.agents.scriptwriter import (
    DEFAULT_RETRIEVAL_K,
    LexicalResearchRetriever,
    ResearchRetriever,
    ResearchSnippet,
)
from ddi_ai.rag.chunker import Embedder, HashingEmbedder, LiteLLMEmbedder, SourceDocument, TextChunker
from ddi_ai.rag.store import Filters, IndexResult, PgVectorRAGStore, RAGStore, SearchHit, make_reranker

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.config.schema import AppConfig
    from ddi_ai.llm.client import LLMClient
    from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

RESEARCH_DOC_TYPES: tuple[str, ...] = ("topic_map", "research_page")
PER_CONCEPT_K = 2  # chunks fetched per requested concept before the general search
# Snippet kinds that come from a source page rather than the topic map itself.
_PAGE_KINDS = frozenset({"source"})


def course_slug_for(slug: str) -> str:
    """The slug research is stored under (``research/<slug>/...``)."""
    return slugify(slug, fallback="program")


def snippet_from_hit(hit: SearchHit) -> ResearchSnippet:
    meta = hit.metadata
    source_id = str(meta.get("source_id") or hit.content_hash[:12])
    sid = source_id if hit.chunk_index == 0 else f"{source_id}#{hit.chunk_index}"
    return ResearchSnippet(
        id=sid,
        kind=str(meta.get("kind") or meta.get("doc_type") or "note"),
        text=hit.text,
        source_ids=tuple(str(s) for s in meta.get("source_ids") or ()),
        concept_id=meta.get("concept_id"),
        score=round(float(hit.score), 6),
    )


def _freeze(filters: Mapping[str, Any]) -> tuple[tuple[str, Any], ...]:
    return tuple(
        sorted((k, v if isinstance(v, str) or v is None else tuple(v)) for k, v in filters.items())
    )


class VectorResearchRetriever:
    """Vector RAG retriever with a per-run in-memory cache."""

    def __init__(
        self,
        store: RAGStore,
        course_slug: str,
        *,
        doc_types: Sequence[str] = RESEARCH_DOC_TYPES,
        lesson_id: str | None = None,
        per_concept_k: int = PER_CONCEPT_K,
    ) -> None:
        self.store = store
        self.course_slug = course_slug_for(course_slug)
        self.doc_types = tuple(doc_types)
        self.lesson_id = lesson_id
        self.per_concept_k = per_concept_k
        self._cache: dict[tuple[Any, ...], list[SearchHit]] = {}
        self.cache_hits = 0
        self.cache_misses = 0

    @property
    def filters(self) -> dict[str, Any]:
        return {"course_slug": self.course_slug, "doc_type": self.doc_types, "lesson_id": self.lesson_id}

    async def search(self, query: str, k: int, filters: Filters | None = None) -> list[SearchHit]:
        """``store.search`` through the cache (key: query, k, filters)."""
        flt = {**self.filters, **(filters or {})}
        key = (query, k, _freeze(flt))
        cached = self._cache.get(key)
        if cached is not None:
            self.cache_hits += 1
            return list(cached)
        self.cache_misses += 1
        hits = await self.store.search(query, k, flt)
        self._cache[key] = list(hits)
        return hits

    def clear_cache(self) -> None:
        self._cache.clear()

    async def retrieve(
        self, query: str, *, k: int = DEFAULT_RETRIEVAL_K, concept_ids: Sequence[str] = ()
    ) -> list[ResearchSnippet]:
        if k <= 0:
            return []
        out: dict[str, ResearchSnippet] = {}
        for cid in dict.fromkeys(concept_ids):  # requested concepts first, deduped, in order
            for hit in await self.search(query or cid, self.per_concept_k, {"concept_id": cid}):
                snippet = snippet_from_hit(hit)
                out.setdefault(snippet.id, snippet)
        if query.strip():
            for hit in await self.search(query, k):
                snippet = snippet_from_hit(hit)
                out.setdefault(snippet.id, snippet)
        return list(out.values())[:k]

    async def prerequisite_hints(self, concept: Concept | str, *, k: int = 5) -> list[str]:
        """Concept ids whose research is closest to "what to know before ``concept``".

        Advisory only (vector similarity, not a dependency analysis). The
        concept itself is excluded.
        """
        name = concept.name if isinstance(concept, Concept) else str(concept)
        own = concept.id if isinstance(concept, Concept) else None
        query = f"{name}: prerequisites, background and fundamentals needed before learning {name}"
        hints: list[str] = []
        for hit in await self.search(query, k + 2, {"doc_type": "topic_map"}):
            cid = hit.metadata.get("concept_id")
            if cid and cid != own and cid != name and cid not in hints:
                hints.append(str(cid))
        return hints[:k]


# ================================================================ indexing


def research_documents(
    topic_map: TopicMap, course_slug: str, snippets: Sequence[ResearchSnippet]
) -> list[SourceDocument]:
    """Lexical research snippets -> RAG documents (source entries become research_page docs)."""
    urls = {ref.id: str(ref.citation.url) for ref in topic_map.sources}
    titles = {ref.id: ref.citation.title for ref in topic_map.sources}
    docs = []
    for s in snippets:
        page = s.kind in _PAGE_KINDS
        first_source = s.source_ids[0] if s.source_ids else None
        docs.append(
            SourceDocument(
                text=s.text,
                course_slug=course_slug,
                doc_type="research_page" if page else "topic_map",
                source_id=s.id,
                url=urls.get(first_source) if page and first_source else None,
                title=titles.get(first_source) if page and first_source else None,
                kind=s.kind,
                concept_id=s.concept_id,
                source_ids=s.source_ids,
            )
        )
    return docs


async def index_research(
    storage: FileStorage, slug: str, store: RAGStore, *, chunker: TextChunker | None = None
) -> tuple[IndexResult, TopicMap, str]:
    """Index the newest research artifacts of ``slug``. Returns ``(result, topic_map, key)``.

    Raises :class:`~ddi_ai.agents.scriptwriter.ScriptwriterError` if no
    ``topic_map.json`` exists for the course.
    """
    lexical, topic_map, key = LexicalResearchRetriever.from_storage(storage, slug)
    docs = research_documents(topic_map, course_slug_for(slug), lexical.snippets)
    result = await store.index_documents(docs, chunker)
    logger.info("indexed research %s: %d new, %d unchanged chunk(s)", key, result.added, result.skipped)
    return result, topic_map, key


# ================================================================= factory


def build_embedder(config: AppConfig, llm: LLMClient | None = None) -> Embedder:
    rag = config.rag
    if rag.embedder == "hashing":
        return HashingEmbedder(rag.embedding_dim)
    if llm is None:
        from ddi_ai.llm.client import LLMClient

        llm = LLMClient(config)
    return LiteLLMEmbedder(
        llm,
        model=rag.embedding_model,
        provider=rag.embedding_provider,
        dim=rag.embedding_dim,
        batch_size=rag.embed_batch_size,
    )


def build_chunker(config: AppConfig) -> TextChunker:
    return TextChunker(config.rag.chunk_tokens, config.rag.chunk_overlap_tokens)


async def make_research_retriever(
    config: AppConfig,
    storage: FileStorage,
    slug: str,
    *,
    llm: LLMClient | None = None,
    store: RAGStore | None = None,
) -> ResearchRetriever:
    """Vector retriever (research indexed first) when ``rag.enabled`` and the store works.

    Falls back to :class:`LexicalResearchRetriever` and logs why when RAG is
    disabled, the DB is unreachable / unmigrated, or indexing fails (e.g. no
    ``OPENAI_API_KEY``). Pass ``store`` to use a specific store (tests).
    """
    if not config.rag.enabled:
        logger.info("RAG disabled (rag.enabled=false); using lexical research retrieval")
        return LexicalResearchRetriever.from_storage(storage, slug)[0]
    owned = store is None
    try:
        if store is None:
            store = PgVectorRAGStore.from_url(
                config.database.url,
                build_embedder(config, llm),
                reranker=make_reranker(config.rag.reranker, config.rag.cross_encoder_model),
                candidate_multiplier=config.rag.candidate_multiplier,
            )
        if isinstance(store, PgVectorRAGStore):
            await store.ping()
        await index_research(storage, slug, store, chunker=build_chunker(config))
    except Exception as exc:  # noqa: BLE001 - any failure -> lexical fallback, logged
        logger.warning(
            "RAG unavailable (%s: %s); using lexical research retrieval",
            type(exc).__name__, str(exc)[:300],
        )
        if owned and isinstance(store, PgVectorRAGStore):
            await store.aclose()
        return LexicalResearchRetriever.from_storage(storage, slug)[0]
    return VectorResearchRetriever(store, slug)


__all__ = [
    "RESEARCH_DOC_TYPES",
    "VectorResearchRetriever",
    "build_chunker",
    "build_embedder",
    "course_slug_for",
    "index_research",
    "make_research_retriever",
    "research_documents",
    "snippet_from_hit",
]
