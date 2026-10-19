"""RAG store: idempotent indexing and filtered semantic search (task 23.2; Req 4.7).

* :class:`RAGStore` holds the shared logic: content-hash dedupe (only new
  chunks are embedded and written, so re-indexing is idempotent), query
  embedding, vector candidates (``k * candidate_multiplier``) and optional
  reranking.
* :class:`PgVectorRAGStore` uses the ``documents`` table from migration 0001
  (``vector(1536)`` + HNSW ``vector_cosine_ops`` index) and orders by cosine
  distance (``<=>``). ``doc_type`` is stored in ``source_type``; the other
  filter keys live in the JSONB ``metadata`` column.
* :class:`InMemoryRAGStore` is the same thing over a dict, for tests.
* Rerankers: :class:`CrossEncoderReranker` when ``sentence-transformers`` is
  installed (optional, not a dependency), else :class:`RRFReranker`, which
  fuses the vector ranking with a BM25 ranking by reciprocal rank fusion.

Filters: ``course_slug``, ``doc_type``, ``lesson_id`` (plus ``concept_id`` and
``source_id``). A value may be a string or a sequence of strings (any-of).
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import math
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from ddi_ai.agents.scriptwriter import BM25_B, BM25_K1, tokenize
from ddi_ai.rag.chunker import Chunk, Embedder, SourceDocument, TextChunker

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

logger = logging.getLogger(__name__)

FILTER_KEYS = frozenset({"course_slug", "doc_type", "lesson_id", "concept_id", "source_id"})
RRF_K = 60  # standard reciprocal-rank-fusion constant
DEFAULT_CANDIDATE_MULTIPLIER = 4
DOCUMENTS_UNIQUE_CONSTRAINT = "uq_documents_course_id_content_hash"

Filters = Mapping[str, str | Sequence[str] | None]


# ================================================================ types


@dataclass(frozen=True)
class SearchHit:
    text: str
    metadata: dict[str, Any] = field(compare=False)
    score: float  # final score (after reranking)
    content_hash: str
    chunk_index: int = 0
    vector_score: float = 0.0  # cosine similarity in [-1, 1]
    lexical_score: float = 0.0  # BM25 among the candidates (RRF reranker only)

    def meta(self, key: str) -> Any:
        return self.metadata.get(key)


@dataclass(frozen=True)
class IndexResult:
    added: int
    skipped: int  # already stored (or duplicated within the batch)

    @property
    def total(self) -> int:
        return self.added + self.skipped


def normalize_filters(filters: Filters | None) -> dict[str, tuple[str, ...]]:
    """``{"doc_type": "script"}`` -> ``{"doc_type": ("script",)}``; ``None`` values are dropped."""
    out: dict[str, tuple[str, ...]] = {}
    for key, value in (filters or {}).items():
        if key not in FILTER_KEYS:
            raise ValueError(f"unknown filter {key!r}; expected one of {sorted(FILTER_KEYS)}")
        if value is None:
            continue
        values = (value,) if isinstance(value, str) else tuple(str(v) for v in value)
        out[key] = values
    return out


def matches_filters(metadata: Mapping[str, Any], filters: Mapping[str, tuple[str, ...]]) -> bool:
    return all(str(metadata.get(key)) in values for key, values in filters.items())


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


# ============================================================== reranking


@runtime_checkable
class Reranker(Protocol):
    async def rerank(self, query: str, hits: Sequence[SearchHit]) -> list[SearchHit]: ...


def bm25_scores(query: str, texts: Sequence[str]) -> list[float]:
    """BM25 of ``query`` against each text, with IDF computed over ``texts``."""
    terms = set(tokenize(query))
    docs = [tokenize(t) for t in texts]
    if not terms or not docs:
        return [0.0] * len(texts)
    n = len(docs)
    avgdl = (sum(len(d) for d in docs) / n) or 1.0
    df = {t: sum(1 for d in docs if t in d) for t in terms}
    scores: list[float] = []
    for doc in docs:
        score = 0.0
        for term in terms:
            tf = doc.count(term)
            if not tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            score += idf * tf * (BM25_K1 + 1) / (tf + BM25_K1 * (1 - BM25_B + BM25_B * len(doc) / avgdl))
        scores.append(score)
    return scores


def reciprocal_rank_fusion(rankings: Sequence[Sequence[str]], k: int = RRF_K) -> dict[str, float]:
    """``sum(1 / (k + rank))`` over every ranking an item appears in (rank starts at 1)."""
    fused: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, 1):
            fused[item] = fused.get(item, 0.0) + 1.0 / (k + rank)
    return fused


class RRFReranker:
    """Fuses the vector order of the candidates with their BM25 order (RRF).

    Candidates without any query term are left out of the lexical ranking
    (they only score from the vector ranking). Ties keep the vector order.
    """

    def __init__(self, k: int = RRF_K) -> None:
        self.k = k

    async def rerank(self, query: str, hits: Sequence[SearchHit]) -> list[SearchHit]:
        if not hits:
            return []
        lexical = bm25_scores(query, [h.text for h in hits])
        ids = [str(i) for i in range(len(hits))]
        lexical_order = sorted((i for i in range(len(hits)) if lexical[i] > 0), key=lambda i: (-lexical[i], i))
        fused = reciprocal_rank_fusion([ids, [ids[i] for i in lexical_order]], self.k)
        order = sorted(range(len(hits)), key=lambda i: (-fused[ids[i]], i))
        return [
            replace(hits[i], score=round(fused[ids[i]], 8), lexical_score=round(lexical[i], 6)) for i in order
        ]


class CrossEncoderReranker:
    """sentence-transformers cross-encoder (optional dependency; model loads lazily in a thread)."""

    def __init__(self, model_name: str = "cross-encoder/ms-marco-MiniLM-L-6-v2") -> None:
        self.model_name = model_name
        self._model: Any | None = None

    @staticmethod
    def available() -> bool:
        try:
            return importlib.util.find_spec("sentence_transformers") is not None
        except (ImportError, ValueError):
            return False

    def _predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        if self._model is None:
            from sentence_transformers import CrossEncoder  # type: ignore[import-not-found]

            self._model = CrossEncoder(self.model_name)
        return [float(s) for s in self._model.predict(pairs)]

    async def rerank(self, query: str, hits: Sequence[SearchHit]) -> list[SearchHit]:
        if not hits:
            return []
        scores = await asyncio.to_thread(self._predict, [(query, h.text) for h in hits])
        order = sorted(range(len(hits)), key=lambda i: (-scores[i], i))
        return [replace(hits[i], score=round(scores[i], 6)) for i in order]


def make_reranker(name: str = "auto", cross_encoder_model: str | None = None) -> Reranker | None:
    """``auto``: cross-encoder if sentence-transformers is installed, else RRF. ``none``: no reranking."""
    if name == "none":
        return None
    if name in ("auto", "cross_encoder"):
        if CrossEncoderReranker.available():
            return CrossEncoderReranker(cross_encoder_model or "cross-encoder/ms-marco-MiniLM-L-6-v2")
        if name == "cross_encoder":
            logger.warning("sentence-transformers is not installed; using the RRF (BM25 + vector) reranker")
    elif name != "rrf":
        raise ValueError(f"unknown reranker {name!r}")
    return RRFReranker()


# ================================================================== store


class RAGStore(ABC):
    """Shared indexing/search logic; subclasses provide storage and vector search."""

    def __init__(
        self,
        embedder: Embedder,
        *,
        reranker: Reranker | None = None,
        candidate_multiplier: int = DEFAULT_CANDIDATE_MULTIPLIER,
    ) -> None:
        self.embedder = embedder
        self.reranker = reranker
        self.candidate_multiplier = max(1, candidate_multiplier)

    # ----------------------------------------------------- backend hooks

    @abstractmethod
    async def _existing(self, hashes: Sequence[str]) -> set[str]: ...

    @abstractmethod
    async def _insert(self, chunks: Sequence[Chunk], vectors: Sequence[Sequence[float]]) -> int: ...

    @abstractmethod
    async def _vector_search(
        self, vector: Sequence[float], limit: int, filters: Mapping[str, tuple[str, ...]]
    ) -> list[SearchHit]: ...

    @abstractmethod
    async def count(self, filters: Filters | None = None) -> int: ...

    # ------------------------------------------------------------ public

    async def index(self, chunks: Sequence[Chunk]) -> IndexResult:
        """Embed and store chunks whose content hash is not stored yet."""
        unique: dict[str, Chunk] = {}
        for chunk in chunks:
            unique.setdefault(chunk.content_hash, chunk)
        existing = await self._existing(list(unique)) if unique else set()
        new = [c for h, c in unique.items() if h not in existing]
        added = 0
        if new:
            vectors = await self.embedder.embed([c.text for c in new])
            if len(vectors) != len(new):
                raise ValueError(f"embedder returned {len(vectors)} vectors for {len(new)} chunks")
            added = await self._insert(new, vectors)
        result = IndexResult(added=added, skipped=len(chunks) - added)
        logger.info("RAG index: %d new chunk(s), %d skipped", result.added, result.skipped)
        return result

    async def index_documents(self, docs: Sequence[SourceDocument], chunker: TextChunker | None = None) -> IndexResult:
        return await self.index((chunker or TextChunker()).chunk_many(docs))

    async def search(self, query: str, k: int = 8, filters: Filters | None = None) -> list[SearchHit]:
        """Top ``k`` chunks by cosine similarity among those matching ``filters``, reranked."""
        if k <= 0 or not query.strip():
            return []
        flt = normalize_filters(filters)
        vector = (await self.embedder.embed([query]))[0]
        limit = k * self.candidate_multiplier if self.reranker is not None else k
        hits = await self._vector_search(vector, limit, flt)
        if self.reranker is not None and len(hits) > 1:
            hits = await self.reranker.rerank(query, hits)
        return hits[:k]


class InMemoryRAGStore(RAGStore):
    """Dict-backed store with exact cosine search (tests, offline runs)."""

    def __init__(self, embedder: Embedder, **kwargs: Any) -> None:
        super().__init__(embedder, **kwargs)
        self._rows: dict[str, tuple[Chunk, list[float]]] = {}  # insertion-ordered

    def __len__(self) -> int:
        return len(self._rows)

    async def _existing(self, hashes: Sequence[str]) -> set[str]:
        return {h for h in hashes if h in self._rows}

    async def _insert(self, chunks: Sequence[Chunk], vectors: Sequence[Sequence[float]]) -> int:
        added = 0
        for chunk, vec in zip(chunks, vectors, strict=True):
            if chunk.content_hash not in self._rows:
                self._rows[chunk.content_hash] = (chunk, [float(x) for x in vec])
                added += 1
        return added

    async def _vector_search(
        self, vector: Sequence[float], limit: int, filters: Mapping[str, tuple[str, ...]]
    ) -> list[SearchHit]:
        scored = [
            (cosine(vector, vec), i, chunk)
            for i, (chunk, vec) in enumerate(self._rows.values())
            if matches_filters(chunk.metadata, filters)
        ]
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [
            SearchHit(c.text, dict(c.metadata), round(s, 6), c.content_hash, c.chunk_index, round(s, 6))
            for s, _, c in scored[:limit]
        ]

    async def count(self, filters: Filters | None = None) -> int:
        flt = normalize_filters(filters)
        return sum(1 for chunk, _ in self._rows.values() if matches_filters(chunk.metadata, flt))


SessionFactory = Callable[[], Any]  # () -> async context manager yielding an AsyncSession


class PgVectorRAGStore(RAGStore):
    """Postgres + pgvector store over the ``documents`` table (migration 0001)."""

    def __init__(
        self,
        embedder: Embedder,
        session_factory: SessionFactory | None = None,
        *,
        engine: AsyncEngine | None = None,
        **kwargs: Any,
    ) -> None:
        from ddi_ai.db.tables import TEXT_EMBEDDING_DIM

        if embedder.dim != TEXT_EMBEDDING_DIM:
            raise ValueError(
                f"embedder produces {embedder.dim}-d vectors but documents.embedding is "
                f"vector({TEXT_EMBEDDING_DIM}); change rag.embedding_dim or add a migration"
            )
        super().__init__(embedder, **kwargs)
        if session_factory is None:
            from ddi_ai.db.session import get_async_sessionmaker

            session_factory = get_async_sessionmaker()
        self._session_factory = session_factory
        self._engine = engine  # owned engine (from_url); disposed by aclose()
        self._course_ids: dict[str, uuid.UUID | None] = {}

    @classmethod
    def from_url(cls, url: str, embedder: Embedder, **kwargs: Any) -> PgVectorRAGStore:
        """Store with its own small engine for ``url`` (plain ``postgresql://`` is fine)."""
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        from ddi_ai.db.session import CONNECT_ARGS, to_sqlalchemy_url
        from ddi_ai.db.tables import TEXT_EMBEDDING_DIM

        if embedder.dim != TEXT_EMBEDDING_DIM:  # fail before creating an engine
            raise ValueError(f"embedder produces {embedder.dim}-d vectors; documents.embedding is {TEXT_EMBEDDING_DIM}-d")
        engine = create_async_engine(
            to_sqlalchemy_url(url, async_=True),
            pool_size=2,
            max_overflow=2,
            pool_pre_ping=True,
            connect_args=dict(CONNECT_ARGS),
        )
        return cls(embedder, async_sessionmaker(bind=engine, expire_on_commit=False), engine=engine, **kwargs)

    async def aclose(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()

    async def ping(self) -> None:
        """Raise if the DB is unreachable, pgvector is missing, or migrations have not run."""
        from sqlalchemy import text

        async with self._session_factory() as session:
            ext = await session.scalar(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
            if ext is None:
                raise RuntimeError("pgvector extension is not installed (run `alembic upgrade head`)")
            table = await session.scalar(text("SELECT to_regclass('documents')::text"))
            if table is None:
                raise RuntimeError("documents table is missing (run `alembic upgrade head`)")

    async def _course_id(self, session: AsyncSession, slug: str) -> uuid.UUID | None:
        if slug not in self._course_ids:
            from sqlalchemy import select

            from ddi_ai.db.tables import Course

            self._course_ids[slug] = await session.scalar(select(Course.id).where(Course.slug == slug))
        return self._course_ids[slug]

    async def _existing(self, hashes: Sequence[str]) -> set[str]:
        from sqlalchemy import select

        from ddi_ai.db.tables import Document

        async with self._session_factory() as session:
            rows = await session.scalars(select(Document.content_hash).where(Document.content_hash.in_(list(hashes))))
            return set(rows)

    async def _insert(self, chunks: Sequence[Chunk], vectors: Sequence[Sequence[float]]) -> int:
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        from ddi_ai.db.tables import Document

        table = Document.__table__
        async with self._session_factory() as session:
            rows = []
            for chunk, vec in zip(chunks, vectors, strict=True):
                meta = dict(chunk.metadata)
                rows.append(
                    {
                        "course_id": await self._course_id(session, chunk.course_slug),
                        "source_type": chunk.doc_type,
                        "source_uri": meta.get("url"),
                        "title": (meta.get("title") or None) and str(meta["title"])[:500],
                        "chunk_index": chunk.chunk_index,
                        "content": chunk.text,
                        "metadata": meta,
                        "embedding": [float(x) for x in vec],
                        "content_hash": chunk.content_hash,
                    }
                )
            stmt = (
                pg_insert(table)
                .values(rows)
                .on_conflict_do_nothing(constraint=DOCUMENTS_UNIQUE_CONSTRAINT)
                .returning(table.c.id)
            )
            inserted = len((await session.execute(stmt)).all())
            await session.commit()
            return inserted

    def _apply_filters(self, stmt: Any, filters: Mapping[str, tuple[str, ...]]) -> Any:
        from ddi_ai.db.tables import Document

        for key, values in filters.items():
            if key == "doc_type":
                stmt = stmt.where(Document.source_type.in_(values))
            else:
                stmt = stmt.where(Document.meta[key].astext.in_(values))
        return stmt

    async def _vector_search(
        self, vector: Sequence[float], limit: int, filters: Mapping[str, tuple[str, ...]]
    ) -> list[SearchHit]:
        from sqlalchemy import select

        from ddi_ai.db.tables import Document

        distance = Document.embedding.cosine_distance([float(x) for x in vector]).label("distance")
        stmt = select(
            Document.content, Document.meta, Document.content_hash, Document.chunk_index, distance
        ).where(Document.embedding.is_not(None))
        stmt = self._apply_filters(stmt, filters).order_by(distance).limit(limit)
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()
        hits = []
        for content, meta, digest, index, dist in rows:
            sim = round(1.0 - float(dist), 6)
            hits.append(SearchHit(content, dict(meta or {}), sim, digest, int(index), sim))
        return hits

    async def count(self, filters: Filters | None = None) -> int:
        from sqlalchemy import func, select

        from ddi_ai.db.tables import Document

        stmt = self._apply_filters(select(func.count()).select_from(Document), normalize_filters(filters))
        async with self._session_factory() as session:
            return int(await session.scalar(stmt) or 0)


__all__ = [
    "FILTER_KEYS",
    "CrossEncoderReranker",
    "IndexResult",
    "InMemoryRAGStore",
    "PgVectorRAGStore",
    "RAGStore",
    "RRFReranker",
    "Reranker",
    "SearchHit",
    "bm25_scores",
    "cosine",
    "make_reranker",
    "matches_filters",
    "normalize_filters",
    "reciprocal_rank_fusion",
]
