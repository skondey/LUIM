"""In-memory lexical Knowledge_Base search for the Assistant (bugfix C7; Req 2.30).

When the embedding provider cannot be used (``rag.enabled`` is false, or the
LiteLLM embedder's provider key is not configured), the Assistant searches the
Knowledge_Base with :class:`LexicalKBStore` instead of the pgvector store: BM25
over the same chunks :func:`~ddi_ai.assistant.kb.kb_chunks` would index, held in
memory. It needs no embedder, no database and no network call.

The store implements ``search(query, k, filters)`` like
:meth:`ddi_ai.rag.store.RAGStore.search` and returns
:class:`~ddi_ai.rag.store.SearchHit` objects carrying the chunk metadata
(``kb_id``, ``kb_digest``, ...), so :class:`~ddi_ai.assistant.context.ContextBuilder`
and :meth:`KnowledgeBase.is_current` treat its hits exactly like vector hits.
Chunks with no query term are not returned.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from ddi_ai.assistant.kb import KnowledgeBase, kb_chunks
from ddi_ai.rag.chunker import Chunk, TextChunker
from ddi_ai.rag.store import Filters, SearchHit, bm25_scores, matches_filters, normalize_filters

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.config.schema import AppConfig

__all__ = ["LexicalKBStore", "lexical_fallback_reason"]


def lexical_fallback_reason(config: AppConfig) -> str | None:
    """Why the Assistant must search the Knowledge_Base lexically, or ``None`` when embeddings can be used.

    Checks configuration only (no network call): ``rag.enabled`` false, or the
    ``litellm`` embedder's provider key (and Azure's ``api_base``) not set.
    The offline ``hashing`` embedder needs no key.
    """
    from ddi_ai.llm.client import PROVIDER_KEYS

    rag = config.rag
    if not rag.enabled:
        return "rag.enabled is false"
    if rag.embedder == "hashing":
        return None
    provider = rag.embedding_provider
    if provider not in PROVIDER_KEYS:
        return f"unsupported embedding provider {provider!r}"
    field_name, env_name = PROVIDER_KEYS[provider]
    secret = getattr(config.secrets, field_name, None)
    value = secret.get_secret_value().strip() if secret is not None else ""
    if not value:
        return f"{env_name} is not set"
    if provider == "azure" and not config.llm.azure.api_base:
        return "AZURE_API_BASE is not set"
    return None


class LexicalKBStore:
    """BM25 search over in-memory Knowledge_Base chunks (no embedder, no database)."""

    def __init__(self, chunks: Sequence[Chunk]) -> None:
        unique: dict[str, Chunk] = {}
        for chunk in chunks:
            unique.setdefault(chunk.content_hash, chunk)
        self._chunks: tuple[Chunk, ...] = tuple(unique.values())

    @classmethod
    def from_knowledge_base(cls, kb: KnowledgeBase, chunker: TextChunker | None = None) -> LexicalKBStore:
        return cls(kb_chunks(kb, chunker))

    def __len__(self) -> int:
        return len(self._chunks)

    async def count(self, filters: Filters | None = None) -> int:
        flt = normalize_filters(filters)
        return sum(1 for c in self._chunks if matches_filters(c.metadata, flt))

    async def search(self, query: str, k: int = 8, filters: Filters | None = None) -> list[SearchHit]:
        """Top ``k`` chunks matching ``filters`` by BM25; ties keep the Knowledge_Base order."""
        if k <= 0 or not query.strip():
            return []
        flt = normalize_filters(filters)
        candidates = [c for c in self._chunks if matches_filters(c.metadata, flt)]
        if not candidates:
            return []
        scores = bm25_scores(query, [c.text for c in candidates])
        order = sorted((i for i, s in enumerate(scores) if s > 0), key=lambda i: (-scores[i], i))
        hits: list[SearchHit] = []
        for i in order[:k]:
            chunk, score = candidates[i], round(scores[i], 6)
            hits.append(
                SearchHit(
                    chunk.text, dict(chunk.metadata), score, chunk.content_hash, chunk.chunk_index,
                    lexical_score=score,
                )
            )
        return hits
