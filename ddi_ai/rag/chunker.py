"""Token-aware chunking and embedders for the RAG store (task 23.1; Req 4.7).

* :class:`TextChunker` is a small recursive splitter in the style of LangChain's
  ``RecursiveCharacterTextSplitter`` (``langchain-text-splitters`` is not a
  dependency): split on paragraphs, then lines, sentences, words, and finally
  hard token windows, then merge the pieces into chunks of at most
  ``chunk_tokens`` tokens with up to ``overlap_tokens`` tokens of overlap.
* Tokens are counted with tiktoken ``cl100k_base`` (the text-embedding-3
  tokenizer) via LiteLLM's bundled offline copy. If tiktoken cannot load, an
  approximate 4-chars-per-token counter is used instead.
* :class:`Chunk.content_hash` covers course, document type, source, lesson and
  normalized text (not the chunk index), so re-indexing the same content is a
  no-op in every store.
* Embedders: :class:`LiteLLMEmbedder` (OpenAI ``text-embedding-3-small``,
  1536 dims, cost-tracked through :class:`~ddi_ai.llm.client.LLMClient`) and
  :class:`HashingEmbedder` (deterministic feature hashing, pure Python) for
  tests and offline runs.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import math
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.llm.client import LLMClient

logger = logging.getLogger(__name__)

DocType = Literal["research_page", "topic_map", "script", "transcript"]
DOC_TYPES: tuple[str, ...] = ("research_page", "topic_map", "script", "transcript")
DEFAULT_CHUNK_TOKENS = 500
DEFAULT_OVERLAP_TOKENS = 50
DEFAULT_EMBEDDING_DIM = 1536
# Paragraph, line, sentence end, clause, word, then hard token windows ("").
SEPARATORS: tuple[str, ...] = ("\n\n", "\n", ". ", "? ", "! ", "; ", ", ", " ", "")
TIKTOKEN_ENCODING = "cl100k_base"


# ================================================================ tokens


@runtime_checkable
class TokenCounter(Protocol):
    def count(self, text: str) -> int: ...

    def split(self, text: str, size: int) -> list[str]:
        """Hard-split ``text`` into consecutive windows of at most ``size`` tokens."""
        ...


class ApproxTokenCounter:
    """~4 characters per token (OpenAI's rule of thumb). Deterministic, no dependencies."""

    chars_per_token = 4

    def count(self, text: str) -> int:
        return math.ceil(len(text) / self.chars_per_token)

    def split(self, text: str, size: int) -> list[str]:
        step = max(1, size * self.chars_per_token)
        return [text[i : i + step] for i in range(0, len(text), step)]


class WordTokenCounter:
    """One token per whitespace-separated word. Additive over word boundaries (tests)."""

    def count(self, text: str) -> int:
        return len(text.split())

    def split(self, text: str, size: int) -> list[str]:
        words = re.findall(r"\S+\s*", text)
        return ["".join(words[i : i + size]) for i in range(0, len(words), max(1, size))]


class TiktokenCounter:
    """Exact counts with a tiktoken encoding."""

    def __init__(self, encoding: Any) -> None:
        self._enc = encoding

    def count(self, text: str) -> int:
        return len(self._enc.encode(text, disallowed_special=()))

    def split(self, text: str, size: int) -> list[str]:
        ids = self._enc.encode(text, disallowed_special=())
        return [self._enc.decode(ids[i : i + size]) for i in range(0, len(ids), max(1, size))]


def _litellm_tokenizer_dir() -> Path | None:
    """LiteLLM ships cl100k_base offline; point tiktoken at it to avoid a download."""
    try:
        spec = importlib.util.find_spec("litellm")
    except (ImportError, ValueError):
        return None
    if spec is None or not spec.origin:
        return None
    path = Path(spec.origin).parent / "litellm_core_utils" / "tokenizers"
    return path if path.is_dir() else None


_DEFAULT_COUNTER: TokenCounter | None = None


def default_token_counter() -> TokenCounter:
    """tiktoken ``cl100k_base`` if it loads offline, else :class:`ApproxTokenCounter`."""
    global _DEFAULT_COUNTER
    if _DEFAULT_COUNTER is None:
        try:
            cache = _litellm_tokenizer_dir()
            if cache is not None:
                os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(cache))
            import tiktoken

            _DEFAULT_COUNTER = TiktokenCounter(tiktoken.get_encoding(TIKTOKEN_ENCODING))
        except Exception as exc:  # noqa: BLE001 - missing package or no offline BPE file
            logger.info("tiktoken unavailable (%s); using ~4 chars/token estimate", type(exc).__name__)
            _DEFAULT_COUNTER = ApproxTokenCounter()
    return _DEFAULT_COUNTER


# ============================================================== documents


@dataclass(frozen=True)
class SourceDocument:
    """One document to index: a research page, topic-map entry, lesson script or transcript."""

    text: str
    course_slug: str
    doc_type: str
    source_id: str
    lesson_id: str | None = None
    url: str | None = None
    title: str | None = None
    # Research extras so chunks map back to ResearchSnippet (see rag.retriever).
    kind: str | None = None
    concept_id: str | None = None
    source_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.doc_type not in DOC_TYPES:
            raise ValueError(f"doc_type must be one of {DOC_TYPES}, got {self.doc_type!r}")
        if not self.course_slug.strip():
            raise ValueError("course_slug must not be empty")
        if not self.source_id.strip():
            raise ValueError("source_id must not be empty")


@dataclass(frozen=True)
class Chunk:
    text: str
    chunk_index: int
    token_count: int
    content_hash: str
    metadata: dict[str, Any] = field(default_factory=dict, compare=False)

    @property
    def course_slug(self) -> str:
        return str(self.metadata.get("course_slug", ""))

    @property
    def doc_type(self) -> str:
        return str(self.metadata.get("doc_type", ""))


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def content_hash(course_slug: str, doc_type: str, source_id: str, lesson_id: str | None, text: str) -> str:
    """sha256 over identity + normalized text. Chunk index is excluded on purpose."""
    payload = json.dumps([course_slug, doc_type, source_id, lesson_id or "", _normalize(text)], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def document_metadata(doc: SourceDocument) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "course_slug": doc.course_slug,
        "doc_type": doc.doc_type,
        "source_id": doc.source_id,
        "lesson_id": doc.lesson_id,
        "url": doc.url,
        "title": doc.title,
        "kind": doc.kind,
        "concept_id": doc.concept_id,
        "source_ids": list(doc.source_ids),
    }
    return {k: v for k, v in meta.items() if v not in (None, [])}


# ================================================================ chunker


class TextChunker:
    """Recursive, token-aware splitter with overlap."""

    def __init__(
        self,
        chunk_tokens: int = DEFAULT_CHUNK_TOKENS,
        overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
        *,
        counter: TokenCounter | None = None,
        separators: Sequence[str] = SEPARATORS,
    ) -> None:
        if chunk_tokens <= 0:
            raise ValueError("chunk_tokens must be positive")
        if not 0 <= overlap_tokens < chunk_tokens:
            raise ValueError("overlap_tokens must be >= 0 and smaller than chunk_tokens")
        self.chunk_tokens = chunk_tokens
        self.overlap_tokens = overlap_tokens
        self.counter = counter or default_token_counter()
        self.separators = tuple(separators)

    # ---------------------------------------------------------- splitting

    def _pieces(self, text: str, separators: Sequence[str]) -> list[str]:
        """Pieces of at most ``chunk_tokens`` tokens each; separators stay attached."""
        if self.counter.count(text) <= self.chunk_tokens:
            return [text]
        for i, sep in enumerate(separators):
            if sep == "":
                return [p for p in self.counter.split(text, self.chunk_tokens) if p]
            if sep not in text:
                continue
            parts = text.split(sep)
            pieces = [p + sep for p in parts[:-1]] + [parts[-1]]
            out: list[str] = []
            for piece in pieces:
                if not piece:
                    continue
                if self.counter.count(piece) <= self.chunk_tokens:
                    out.append(piece)
                else:
                    out.extend(self._pieces(piece, separators[i + 1 :]))
            return out
        return [p for p in self.counter.split(text, self.chunk_tokens) if p]

    def split_text(self, text: str) -> list[str]:
        """Chunks of at most ``chunk_tokens`` tokens; consecutive chunks share up to
        ``overlap_tokens`` tokens of trailing/leading pieces."""
        text = text.strip()
        if not text:
            return []
        pieces = self._pieces(text, self.separators)
        sizes = [self.counter.count(p) for p in pieces]
        chunks: list[str] = []
        window: list[int] = []  # indexes into pieces
        total = 0
        for i, size in enumerate(sizes):
            if window and total + size > self.chunk_tokens:
                chunks.append("".join(pieces[j] for j in window).strip())
                # Keep a tail of at most overlap_tokens that still leaves room for piece i.
                while window and (total > self.overlap_tokens or total + size > self.chunk_tokens):
                    total -= sizes[window.pop(0)]
            window.append(i)
            total += size
        if window:
            chunks.append("".join(pieces[j] for j in window).strip())
        return [c for c in chunks if c]

    def chunk(self, doc: SourceDocument) -> list[Chunk]:
        meta = document_metadata(doc)
        out: list[Chunk] = []
        seen: set[str] = set()
        for text in self.split_text(doc.text):
            digest = content_hash(doc.course_slug, doc.doc_type, doc.source_id, doc.lesson_id, text)
            if digest in seen:  # repeated passage inside one document
                continue
            seen.add(digest)
            out.append(Chunk(text, len(out), self.counter.count(text), digest, dict(meta)))
        return out

    def chunk_many(self, docs: Sequence[SourceDocument]) -> list[Chunk]:
        chunks: list[Chunk] = []
        for doc in docs:
            chunks.extend(self.chunk(doc))
        return chunks


# ============================================================== embedders


@runtime_checkable
class Embedder(Protocol):
    dim: int
    model: str

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


_WORD = re.compile(r"\w+", re.UNICODE)


class HashingEmbedder:
    """Deterministic feature-hashing embedder (unigrams + bigrams, signed, L2-normalized).

    No model, no network, no numpy. Texts sharing words get a positive cosine
    similarity, which is enough for tests and offline runs.
    """

    def __init__(self, dim: int = DEFAULT_EMBEDDING_DIM) -> None:
        if dim <= 0:
            raise ValueError("dim must be positive")
        self.dim = dim
        self.model = f"hashing-{dim}"

    def _features(self, text: str) -> list[str]:
        words = [w for w in _WORD.findall(text.lower()) if len(w) > 1 or w.isdigit()]
        return words + [f"{a} {b}" for a, b in zip(words, words[1:])]

    def embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for feature in self._features(text):
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            value = int.from_bytes(digest, "big")
            weight = 1.0 if " " not in feature else 0.5
            vec[value % self.dim] += weight if (value >> 63) & 1 else -weight
        norm = math.sqrt(sum(x * x for x in vec))
        if norm == 0:
            vec[0] = 1.0  # empty text: fixed unit vector (cosine stays defined)
            return vec
        return [x / norm for x in vec]

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self.embed_one(t) for t in texts]


class LiteLLMEmbedder:
    """Embeddings through :meth:`LLMClient.embed` (budget-checked and cost-tracked)."""

    def __init__(
        self,
        llm: LLMClient,
        *,
        model: str = "text-embedding-3-small",
        provider: str = "openai",
        dim: int = DEFAULT_EMBEDDING_DIM,
        batch_size: int = 64,
        role: str = "embeddings",
    ) -> None:
        self.llm = llm
        self.model = model
        self.provider = provider
        self.dim = dim
        self.batch_size = max(1, batch_size)
        self.role = role

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        extra: dict[str, Any] = {}
        if self.model.startswith("text-embedding-3"):
            extra["dimensions"] = self.dim  # v3 models can shorten; 1536 is the native size
        for start in range(0, len(texts), self.batch_size):
            batch = list(texts[start : start + self.batch_size])
            response = await self.llm.embed(batch, self.role, model=self.model, provider=self.provider, **extra)
            for vec in response.vectors:
                if len(vec) != self.dim:
                    raise ValueError(f"{self.model} returned {len(vec)}-d vectors; expected {self.dim}")
            vectors.extend(response.vectors)
        return vectors


__all__ = [
    "DOC_TYPES",
    "ApproxTokenCounter",
    "Chunk",
    "DocType",
    "Embedder",
    "HashingEmbedder",
    "LiteLLMEmbedder",
    "SourceDocument",
    "TextChunker",
    "TiktokenCounter",
    "TokenCounter",
    "WordTokenCounter",
    "content_hash",
    "default_token_counter",
    "document_metadata",
]
