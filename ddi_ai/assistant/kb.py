"""Knowledge_Base loader for the Platform Assistant (task 14.1; Req 25.1, 25.2, 25.3).

The Knowledge_Base has three kinds of entry, each with a stable id the
Assistant cites as a source reference (Req 25.2):

* ``file`` - operator markdown in ``assistant.knowledge_base_dir`` (default
  ``knowledge_base/``). Every ``*.md`` file except ``README.md`` is one entry
  and starts with YAML front matter::

      ---
      id: getting-started        # required, 1-64 of [a-z0-9._-], starts with a letter or digit
      title: Getting started     # required, 1-200 characters
      route: /programs/new       # optional in-app route, starts with a single "/"
      ---
      Entry text (markdown, not blank).

  Unknown keys, missing or invalid values, an empty body and ids used by more
  than one file reject the entry with a :class:`KBEntryError` naming the file
  and every reason. Ids with ``:`` are reserved for generated entries.
* ``plan`` - one ``plan:<plan id>`` entry per *valid* Plan from
  :func:`ddi_ai.billing.plans.load_plans`. Name, price, currency, period and
  Credit amount are copied exactly as configured (``Plan.price_text``), and also
  kept in :attr:`KBEntry.facts` for the plan-fact check (Req 25.3). Rejected
  Plans get no entry, so the Assistant has no value to state for them.
* ``legal`` - one ``legal:<type>`` entry per ``legal.documents`` type, for the
  version currently in effect (latest ``effective_date`` not after today).

Indexing reuses :mod:`ddi_ai.rag`: entries are split with
:class:`~ddi_ai.rag.chunker.TextChunker` into :class:`~ddi_ai.rag.chunker.Chunk`
objects with ``doc_type='kb'`` and no ``course_slug``, then written with
:meth:`RAGStore.index`. :class:`~ddi_ai.rag.store.PgVectorRAGStore` stores
``doc_type`` in ``documents.source_type`` and a missing course slug as
``course_id NULL``. The chunk content hash covers the entry digest, so editing
an entry indexes fresh chunks; chunks of older versions stay in the table and
are recognised by :meth:`KnowledgeBase.is_current` (their ``kb_digest`` no
longer matches), so callers drop them from search results.

KB content itself is operator-supplied; nothing here invents entries.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml

from ddi_ai.billing.plans import Plan, load_plans
from ddi_ai.rag.chunker import Chunk, TextChunker, content_hash

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.rag.store import IndexResult, RAGStore

logger = logging.getLogger(__name__)

__all__ = [
    "FRONT_MATTER_KEYS",
    "KB_FILTERS",
    "KB_SOURCE_TYPE",
    "LEGAL_ID_PREFIX",
    "PLAN_ID_PREFIX",
    "KBEntry",
    "KBEntryError",
    "KnowledgeBase",
    "build_knowledge_base",
    "entry_metadata",
    "index_knowledge_base",
    "kb_chunks",
    "legal_entries",
    "load_knowledge_base",
    "load_markdown_entries",
    "parse_entry",
    "plan_entries",
]

# documents.source_type for Knowledge_Base chunks; also the RAG doc_type filter value.
KB_SOURCE_TYPE = "kb"
KB_FILTERS: Mapping[str, str] = {"doc_type": KB_SOURCE_TYPE}
PLAN_ID_PREFIX = "plan:"
LEGAL_ID_PREFIX = "legal:"
FRONT_MATTER_KEYS = frozenset({"id", "title", "route"})
TITLE_MAX = 200
ROUTE_MAX = 200
README_NAME = "readme.md"

_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
# In-app path plus optional query/fragment; no scheme, host or whitespace.
_ROUTE_RE = re.compile(r"/[A-Za-z0-9._~/%?=&#+-]*")
_FENCE = "---"
_REPO_ROOT = Path(__file__).resolve().parents[2]

LEGAL_TITLES: Mapping[str, str] = {
    "terms": "Terms of service",
    "privacy": "Privacy policy",
    "cookies": "Cookie policy",
}

EntrySource = Literal["file", "plan", "legal"]


# ================================================================== types


@dataclass(frozen=True, slots=True)
class KBEntry:
    """One Knowledge_Base entry the Assistant may cite by :attr:`id`."""

    id: str
    title: str
    body: str
    source: EntrySource
    route: str | None = None
    path: str | None = None  # file the entry came from (file and legal entries)
    # Exact configured values for generated entries (plan price, currency, ...).
    facts: Mapping[str, str] = field(default_factory=dict)

    @property
    def text(self) -> str:
        """Title plus body: the text that is chunked and embedded."""
        return f"{self.title}\n\n{self.body}"

    @property
    def digest(self) -> str:
        """sha256 over id, title, route and body; changes whenever the entry does."""
        payload = json.dumps([self.id, self.title, self.route or "", self.body], ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class KBEntryError(ValueError):
    """A Knowledge_Base entry left out, with every reason (names the file or config key)."""

    def __init__(self, source: str, entry_id: str | None, reasons: Sequence[str]) -> None:
        self.source = source
        self.entry_id = entry_id
        self.reasons = tuple(reasons)
        super().__init__(self.message)

    @property
    def message(self) -> str:
        label = self.source + (f" ({self.entry_id!r})" if self.entry_id else "")
        return f"Knowledge_Base entry {label} rejected: " + "; ".join(self.reasons)


@dataclass(frozen=True)
class KnowledgeBase:
    """The current Knowledge_Base: valid entries in load order, plus rejected ones."""

    entries: tuple[KBEntry, ...] = ()
    errors: tuple[KBEntryError, ...] = ()
    _by_id: dict[str, KBEntry] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        by_id: dict[str, KBEntry] = {}
        for entry in self.entries:
            if entry.id in by_id:
                raise ValueError(f"duplicate Knowledge_Base id {entry.id!r}")
            by_id[entry.id] = entry
        object.__setattr__(self, "_by_id", by_id)

    def __len__(self) -> int:
        return len(self.entries)

    def __contains__(self, kb_id: object) -> bool:
        return isinstance(kb_id, str) and kb_id in self._by_id

    def get(self, kb_id: str) -> KBEntry | None:
        return self._by_id.get(kb_id)

    @property
    def ids(self) -> frozenset[str]:
        return frozenset(self._by_id)

    def is_current(self, metadata: Mapping[str, Any]) -> bool:
        """True when an indexed chunk's metadata belongs to the current version of an entry."""
        entry = self._by_id.get(str(metadata.get("kb_id", "")))
        return entry is not None and metadata.get("kb_digest") == entry.digest


# ================================================================ parsing


def _split_front_matter(text: str) -> tuple[str, str] | None:
    """``(front matter, body)`` when ``text`` opens with a ``---`` fenced block, else ``None``."""
    lines = text.lstrip("\ufeff").splitlines(keepends=True)
    if not lines or lines[0].strip() != _FENCE:
        return None
    for i in range(1, len(lines)):
        if lines[i].strip() == _FENCE:
            return "".join(lines[1:i]), "".join(lines[i + 1 :])
    return None


def _check_id(raw: Any, reasons: list[str]) -> None:
    if raw is None:
        reasons.append("id is required")
    elif not isinstance(raw, str):
        reasons.append(f"id must be text, got {type(raw).__name__} {raw!r} (quote it in the front matter)")
    elif raw.startswith((PLAN_ID_PREFIX, LEGAL_ID_PREFIX)) or ":" in raw:
        reasons.append(f"id {raw!r} must not contain ':' (reserved for generated plan: and legal: entries)")
    elif not _ID_RE.fullmatch(raw):
        reasons.append(
            f"id {raw!r} must be 1-64 lower-case letters, digits, '.', '_' or '-', starting with a letter or digit"
        )


def _check_route(raw: Any, reasons: list[str]) -> str | None:
    if raw is None:
        return None
    if (
        not isinstance(raw, str)
        or len(raw) > ROUTE_MAX
        or raw.startswith("//")
        or not _ROUTE_RE.fullmatch(raw)
    ):
        reasons.append(
            f"route must be an in-app path starting with a single '/' "
            f"(at most {ROUTE_MAX} characters), got {raw!r}"
        )
        return None
    return raw


def parse_entry(text: str, source: str) -> KBEntry:
    """Parse one Knowledge_Base markdown file. Raises :class:`KBEntryError` naming ``source``."""
    split = _split_front_matter(text)
    if split is None:
        reason = (
            "missing front matter: the file must start with a '---' line, "
            "then id/title/route, then a closing '---' line"
        )
        raise KBEntryError(source, None, (reason,))
    front, body = split
    try:
        data = yaml.safe_load(front) if front.strip() else {}
    except yaml.YAMLError as exc:
        reason = f"front matter is not valid YAML: {' '.join(str(exc).split())}"
        raise KBEntryError(source, None, (reason,)) from None
    if data is None:
        data = {}
    if not isinstance(data, Mapping):
        raise KBEntryError(source, None, (f"front matter must be key: value pairs, got {type(data).__name__}",))

    reasons: list[str] = []
    raw_id = data.get("id")
    _check_id(raw_id, reasons)

    title = data.get("title")
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > TITLE_MAX:
        reasons.append(f"title is required: 1-{TITLE_MAX} characters of text, not blank")

    route = _check_route(data.get("route"), reasons)

    unknown = sorted(str(k) for k in data if k not in FRONT_MATTER_KEYS)
    if unknown:
        reasons.append(f"unknown front-matter key(s): {', '.join(unknown)} (allowed: id, title, route)")

    body = body.strip()
    if not body:
        reasons.append("body is empty: add the entry text below the closing '---' line")

    entry_id = raw_id if isinstance(raw_id, str) and raw_id else None
    if reasons:
        raise KBEntryError(source, entry_id, reasons)
    assert isinstance(raw_id, str) and isinstance(title, str)  # narrowed above
    return KBEntry(id=raw_id, title=title.strip(), body=body, source="file", route=route, path=source)


def load_markdown_entries(directory: Path) -> tuple[list[KBEntry], list[KBEntryError]]:
    """Parse every ``*.md`` in ``directory`` (not recursive, README.md skipped), sorted by name.

    Entries sharing an id are all rejected: a source reference must name one entry.
    """
    directory = Path(directory)
    if not directory.is_dir():
        return [], [KBEntryError(str(directory), None, ("Knowledge_Base directory not found",))]
    parsed: list[KBEntry] = []
    errors: list[KBEntryError] = []
    for path in sorted(directory.glob("*.md")):
        if not path.is_file() or path.name.lower() == README_NAME:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            errors.append(KBEntryError(path.name, None, ("file is not valid UTF-8",)))
            continue
        except OSError as exc:
            errors.append(KBEntryError(path.name, None, (f"cannot read file ({type(exc).__name__})",)))
            continue
        try:
            parsed.append(parse_entry(text, path.name))
        except KBEntryError as exc:
            errors.append(exc)

    files: dict[str, list[str]] = {}
    for entry in parsed:
        files.setdefault(entry.id, []).append(entry.path or "")
    entries: list[KBEntry] = []
    for entry in parsed:
        names = files[entry.id]
        if len(names) > 1:
            reason = f"id {entry.id!r} is used by more than one file ({', '.join(names)})"
            errors.append(KBEntryError(entry.path or "", entry.id, (reason,)))
        else:
            entries.append(entry)
    return entries, errors


# ======================================================= generated entries


def plan_entries(plans: Iterable[Plan]) -> list[KBEntry]:
    """One ``plan:<id>`` entry per valid Plan, with every value exactly as configured (Req 25.3)."""
    out: list[KBEntry] = []
    for plan in plans:
        facts: dict[str, str] = {
            "plan_id": plan.id,
            "name": plan.name,
            "type": plan.type,
            "price": plan.price_text,
            "currency": plan.currency,
        }
        lines = [
            f"Plan name: {plan.name}",
            f"Plan id: {plan.id}",
            f"Plan type: {plan.type}",
            f"Price: {plan.price_text} {plan.currency}",
        ]
        if plan.period_months is not None:
            facts["period_months"] = str(plan.period_months)
            unit = "month" if plan.period_months == 1 else "months"
            lines.append(f"Billing period: every {plan.period_months} {unit}")
        if plan.credits is not None:
            facts["credits"] = str(plan.credits)
            lines.append(f"Credits: {plan.credits}")
        if plan.course_slug is not None:
            facts["course_slug"] = plan.course_slug
            lines.append(f"Course: {plan.course_slug}")
        out.append(
            KBEntry(
                id=f"{PLAN_ID_PREFIX}{plan.id}",
                title=plan.name,
                body="\n".join(lines),
                source="plan",
                route="/pricing",
                facts=facts,
            )
        )
    return out


def _field(doc: Any, key: str) -> Any:
    return doc.get(key) if isinstance(doc, Mapping) else getattr(doc, key, None)


def legal_entries(
    documents: Iterable[Any] | None,
    *,
    root: Path = _REPO_ROOT,
    today: date | None = None,
) -> tuple[list[KBEntry], list[KBEntryError]]:
    """One ``legal:<type>`` entry per document type, for the version in effect on ``today``.

    ``documents`` are ``legal.documents`` items (``LegalDocument`` or mappings with
    ``type``, ``version``, ``effective_date`` and ``path``; relative paths resolve
    against ``root``). Types with no version in effect yet get no entry.
    """
    today = today or date.today()
    current: dict[str, Any] = {}
    for doc in documents or ():
        doc_type, effective = _field(doc, "type"), _field(doc, "effective_date")
        if not isinstance(doc_type, str) or not isinstance(effective, date) or effective > today:
            continue
        best = current.get(doc_type)
        if best is None or effective > _field(best, "effective_date"):
            current[doc_type] = doc

    entries: list[KBEntry] = []
    errors: list[KBEntryError] = []
    for doc_type in sorted(current):
        doc = current[doc_type]
        version, effective, raw_path = str(_field(doc, "version")), _field(doc, "effective_date"), _field(doc, "path")
        kb_id = f"{LEGAL_ID_PREFIX}{doc_type}"
        label = f"legal.documents ({doc_type} {version})"
        path = Path(str(raw_path or ""))
        path = path if path.is_absolute() else root / path
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            reason = "file is not valid UTF-8" if isinstance(exc, UnicodeDecodeError) else f"cannot read {raw_path!r}"
            errors.append(KBEntryError(label, kb_id, (reason,)))
            continue
        split = _split_front_matter(text)
        body = (split[1] if split is not None else text).strip()
        if not body:
            errors.append(KBEntryError(label, kb_id, (f"{raw_path!r} is empty",)))
            continue
        entries.append(
            KBEntry(
                id=kb_id,
                title=LEGAL_TITLES.get(doc_type, doc_type),
                body=f"Version: {version}\nEffective date: {effective.isoformat()}\n\n{body}",
                source="legal",
                route=f"/legal/{doc_type}",
                path=str(raw_path),
                facts={"type": doc_type, "version": version, "effective_date": effective.isoformat()},
            )
        )
    return entries, errors


# ================================================================ loading


def build_knowledge_base(
    directory: Path,
    *,
    plans: Iterable[Plan] = (),
    legal_documents: Iterable[Any] | None = (),
    root: Path = _REPO_ROOT,
    today: date | None = None,
) -> KnowledgeBase:
    """Markdown entries, then ``plan:*``, then ``legal:*``. Rejected entries are logged and kept in ``errors``."""
    files, file_errors = load_markdown_entries(directory)
    legal, legal_errors = legal_entries(legal_documents, root=root, today=today)
    kb = KnowledgeBase(tuple(files + plan_entries(plans) + legal), tuple(file_errors + legal_errors))
    for error in kb.errors:
        logger.warning("%s", error.message)
    logger.info("Knowledge_Base: %d entr(ies) loaded, %d rejected", len(kb.entries), len(kb.errors))
    return kb


def load_knowledge_base(cfg: Any, *, root: Path | None = None, today: date | None = None) -> KnowledgeBase:
    """Knowledge_Base from an AppConfig: ``assistant.knowledge_base_dir``, valid ``billing.plans``
    (rejected Plans are reported by :func:`load_plans` callers and get no entry) and ``legal.documents``."""
    if root is None:
        from ddi_ai.config.schema import REPO_ROOT

        root = REPO_ROOT
    valid, _rejected = load_plans(cfg)
    legal = getattr(getattr(cfg, "legal", None), "documents", None)
    return build_knowledge_base(
        cfg.assistant.knowledge_base_path(root), plans=valid, legal_documents=legal, root=root, today=today
    )


# =============================================================== indexing


def entry_metadata(entry: KBEntry) -> dict[str, Any]:
    """Chunk metadata. No ``course_slug``, so the pgvector store writes ``course_id NULL``."""
    meta: dict[str, Any] = {
        "doc_type": KB_SOURCE_TYPE,
        "source_id": entry.id,
        "kb_id": entry.id,
        "kb_source": entry.source,
        "kb_digest": entry.digest,
        "title": entry.title,
    }
    if entry.route is not None:
        meta["route"] = entry.route
    return meta


def kb_chunks(kb: KnowledgeBase, chunker: TextChunker | None = None) -> list[Chunk]:
    """RAG chunks (``doc_type='kb'``) for every entry. The hash covers the entry digest."""
    chunker = chunker or TextChunker()
    chunks: list[Chunk] = []
    for entry in kb.entries:
        meta = entry_metadata(entry)
        seen: set[str] = set()
        for text in chunker.split_text(entry.text):
            digest = content_hash("", KB_SOURCE_TYPE, f"{entry.id}#{entry.digest}", None, text)
            if digest in seen:  # repeated passage inside one entry
                continue
            seen.add(digest)
            chunks.append(Chunk(text, len(seen) - 1, chunker.counter.count(text), digest, dict(meta)))
    return chunks


async def index_knowledge_base(store: RAGStore, kb: KnowledgeBase, chunker: TextChunker | None = None) -> IndexResult:
    """Index the Knowledge_Base into ``documents`` (``source_type='kb'``) via :meth:`RAGStore.index`.

    Idempotent: unchanged entries are skipped by content hash.
    """
    return await store.index(kb_chunks(kb, chunker))
