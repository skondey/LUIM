"""Topic-map models for the Researcher (Req 2.1, 5.1).

* :class:`TopicMapDraft` / :class:`ConceptDraft` are what the LLM returns. They
  are lenient (free-form ids, no cross-checks) and carry no URLs or dates.
* :class:`TopicMap` is the validated result: slug ids, known prerequisites, no
  cycles, known categories, and sources whose citations come from fetched pages.
* :func:`build_topic_map` turns a draft into a :class:`TopicMap`, repairing what
  it can and recording every repair in a ``fixes`` list.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal, get_args

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from ddi_ai.models.base import DomainModel, Identifier, NonEmptyStr, find_duplicates, utc_now
from ddi_ai.research.types import Citation

Difficulty = Literal["beginner", "intermediate", "advanced"]
# Broad subject families (Req 3.4: any domain). Values are only ever added, never
# removed or renamed, so stored topic maps keep loading. Per-domain research
# behavior lives in ``ddi_ai.agents.domains``.
Domain = Literal[
    "software",
    "cloud",
    "data",
    "security",
    "engineering",
    "mathematics",
    "science",
    "health",
    "psychology",
    "business",
    "finance",
    "law",
    "humanities",
    "language",
    "arts",
    "education",
    "trades",
    "gemology",
    "other",
]
DOMAINS: tuple[str, ...] = get_args(Domain)
DEFAULT_CATEGORY = "General"


# ------------------------------------------------------------- LLM drafts


class ConceptDraft(BaseModel):
    id: str
    name: str
    summary: str = ""
    category: str = ""
    difficulty: Difficulty = "beginner"
    prerequisites: list[str] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)
    out_of_scope: bool = False
    suggested_home: str | None = None
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)


class TopicMapDraft(BaseModel):
    resolved_name: str
    domain: Domain = "other"
    summary: str = ""
    categories: list[str] = Field(default_factory=list)
    concepts: list[ConceptDraft] = Field(default_factory=list)
    scope_notes: list[str] = Field(default_factory=list)

    @field_validator("domain", mode="before")
    @classmethod
    def _lenient_domain(cls, value: Any) -> Any:
        """Accept " Law " as "law"; an unknown family becomes "other" instead of failing the draft."""
        if value is None:
            return "other"
        if isinstance(value, str):
            value = value.strip().lower()
            return value if value in DOMAINS else "other"
        return value


# ---------------------------------------------------------- final models


class SourceRef(DomainModel):
    id: str = Field(pattern=r"^S[1-9][0-9]*$")
    citation: Citation


class Concept(DomainModel):
    id: Identifier
    name: NonEmptyStr
    summary: str = ""
    category: NonEmptyStr
    difficulty: Difficulty
    prerequisites: list[str] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)
    out_of_scope: bool = False
    suggested_home: str | None = None
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)


def _find_cycle(concepts: Sequence[Concept]) -> list[str] | None:
    graph = {c.id: c.prerequisites for c in concepts}
    state: dict[str, int] = {}  # 1 = on stack, 2 = done
    stack: list[str] = []

    def visit(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for nxt in graph.get(node, []):
            if state.get(nxt) == 1:
                return stack[stack.index(nxt):] + [nxt]
            if nxt not in state:
                found = visit(nxt)
                if found:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for c in concepts:
        if c.id not in state:
            found = visit(c.id)
            if found:
                return found
    return None


class TopicMap(DomainModel):
    program_name: NonEmptyStr
    resolved_name: NonEmptyStr
    domain: Domain
    summary: str = ""
    categories: list[NonEmptyStr] = Field(min_length=1)
    concepts: list[Concept] = Field(min_length=1)
    sources: list[SourceRef] = Field(default_factory=list)
    scope_notes: list[str] = Field(default_factory=list)
    created_at: AwareDatetime = Field(default_factory=utc_now)
    # Domain metadata (defaults keep older topic_map.json files loading).
    review_required: bool = False
    review_reason: str | None = None
    practice_style: str | None = None
    # Subject-profile metadata (Req 3.4 any subject; defaults keep older files loading).
    # practice_modalities holds ddi_ai.models.practice.PracticeModality values, best first.
    practice_modalities: list[str] = Field(default_factory=list)
    physical_skill: bool = False
    safety_notes: list[str] = Field(default_factory=list)
    subject_profile_source: Literal["table", "llm", "fallback"] | None = None

    @model_validator(mode="after")
    def check_graph(self) -> TopicMap:
        ids = [c.id for c in self.concepts]
        if dupes := find_duplicates(ids):
            raise ValueError(f"duplicate concept ids: {dupes}")
        if dupes := find_duplicates(self.categories):
            raise ValueError(f"duplicate categories: {dupes}")
        source_ids = [s.id for s in self.sources]
        if dupes := find_duplicates(source_ids):
            raise ValueError(f"duplicate source ids: {dupes}")
        known, known_sources, cats = set(ids), set(source_ids), set(self.categories)
        for c in self.concepts:
            if c.category not in cats:
                raise ValueError(f"concept {c.id!r} has unknown category {c.category!r}")
            missing = [p for p in c.prerequisites if p not in known]
            if missing:
                raise ValueError(f"concept {c.id!r} has unknown prerequisites {missing}")
            if c.id in c.prerequisites:
                raise ValueError(f"concept {c.id!r} lists itself as a prerequisite")
            bad_sources = [s for s in c.source_ids if s not in known_sources]
            if bad_sources:
                raise ValueError(f"concept {c.id!r} cites unknown sources {bad_sources}")
        if cycle := _find_cycle(self.concepts):
            raise ValueError(f"prerequisite cycle: {' -> '.join(cycle)}")
        return self

    def concept(self, concept_id: str) -> Concept:
        for c in self.concepts:
            if c.id == concept_id:
                return c
        raise KeyError(concept_id)

    def ordered_concepts(self) -> list[Concept]:
        """Concepts with prerequisites first; ties keep the original order."""
        remaining = list(self.concepts)
        done: set[str] = set()
        ordered: list[Concept] = []
        while remaining:
            for i, c in enumerate(remaining):
                if all(p in done for p in c.prerequisites):
                    ordered.append(remaining.pop(i))
                    done.add(c.id)
                    break
            else:  # pragma: no cover - the validator guarantees a DAG
                raise ValueError("prerequisite cycle")
        return ordered


# ---------------------------------------------------------------- builder

_NON_SLUG = re.compile(r"[^a-z0-9._-]+")


def slugify(value: str, *, fallback: str = "concept", max_length: int = 64) -> str:
    """Lowercase identifier matching ``^[a-z0-9][a-z0-9._-]*$``."""
    slug = _NON_SLUG.sub("-", value.strip().lower())
    slug = re.sub(r"-{2,}", "-", slug)
    slug = re.sub(r"^[^a-z0-9]+", "", slug)[:max_length].rstrip("-._")
    return slug or fallback


def _source_id(raw: str) -> str:
    value = raw.strip().upper()
    return f"S{value}" if value.isdigit() else value


def build_topic_map(
    program_name: str,
    draft: TopicMapDraft,
    sources: Sequence[SourceRef],
    *,
    created_at: datetime | None = None,
    review_required: bool = False,
    review_reason: str | None = None,
    practice_style: str | None = None,
    practice_modalities: Sequence[str] = (),
    physical_skill: bool = False,
    safety_notes: Sequence[str] = (),
    subject_profile_source: str | None = None,
) -> tuple[TopicMap, list[str]]:
    """Repair ``draft`` into a valid :class:`TopicMap`.

    Repairs (each recorded in ``fixes``): ids slugified and de-duplicated,
    unknown / self prerequisites dropped, unknown source ids dropped, missing
    categories added, and cycles broken by removing the back-edge found by a DFS
    that visits concepts and prerequisites in their original order.

    Raises:
        pydantic.ValidationError: e.g. the draft has no concepts.
    """
    fixes: list[str] = []

    # 1. ids
    ids: list[str] = []
    alias: dict[str, str] = {}
    used: set[str] = set()
    for c in draft.concepts:
        base = slugify(c.id or c.name)
        slug, n = base, 2
        while slug in used:
            slug = f"{base[:60]}-{n}"
            n += 1
        if slug != c.id:
            fixes.append(f"concept id {c.id!r} normalized to {slug!r}")
        used.add(slug)
        ids.append(slug)
        for key in (c.id, c.id.strip(), slugify(c.id), slugify(c.name), c.name.strip().lower()):
            if key:
                alias.setdefault(key, slug)

    # 2. categories
    categories: list[str] = []
    by_lower: dict[str, str] = {}
    for cat in draft.categories:
        cat = cat.strip()
        if cat and cat.lower() not in by_lower:
            by_lower[cat.lower()] = cat
            categories.append(cat)

    # 3. per-concept fields
    known_sources = {s.id for s in sources}
    concept_data: list[dict] = []
    for c, cid in zip(draft.concepts, ids):
        cat = c.category.strip() or DEFAULT_CATEGORY
        if cat.lower() not in by_lower:
            by_lower[cat.lower()] = cat
            categories.append(cat)
            fixes.append(f"category {cat!r} (used by {cid!r}) added to categories")
        cat = by_lower[cat.lower()]

        prereqs: list[str] = []
        for p in c.prerequisites:
            target = alias.get(p) or alias.get(p.strip()) or alias.get(slugify(p)) or alias.get(p.strip().lower())
            if target is None:
                fixes.append(f"dropped unknown prerequisite {p!r} from {cid!r}")
            elif target == cid:
                fixes.append(f"dropped self-prerequisite from {cid!r}")
            elif target not in prereqs:
                prereqs.append(target)

        src: list[str] = []
        for s in c.source_ids:
            sid = _source_id(s)
            if sid not in known_sources:
                fixes.append(f"dropped unknown source id {s!r} from {cid!r}")
            elif sid not in src:
                src.append(sid)

        concept_data.append(
            {
                "id": cid,
                "name": c.name.strip() or cid,
                "summary": c.summary.strip(),
                "category": cat,
                "difficulty": c.difficulty,
                "prerequisites": prereqs,
                "source_ids": src,
                "out_of_scope": c.out_of_scope,
                "suggested_home": (c.suggested_home or "").strip() or None,
                "confidence": c.confidence,
            }
        )

    # 4. break cycles: DFS in original order, drop back-edges
    graph = {d["id"]: d["prerequisites"] for d in concept_data}
    state: dict[str, int] = {}

    def visit(node: str) -> None:
        state[node] = 1
        kept: list[str] = []
        for nxt in graph[node]:
            if state.get(nxt) == 1:
                fixes.append(f"broke prerequisite cycle by removing {node!r} -> {nxt!r}")
                continue
            if nxt not in state:
                visit(nxt)
            kept.append(nxt)
        graph[node][:] = kept
        state[node] = 2

    for d in concept_data:
        if d["id"] not in state:
            visit(d["id"])

    topic_map = TopicMap(
        program_name=program_name.strip(),
        resolved_name=draft.resolved_name.strip() or program_name.strip(),
        domain=draft.domain,
        summary=draft.summary.strip(),
        categories=categories or [DEFAULT_CATEGORY],
        concepts=[Concept(**d) for d in concept_data],
        sources=list(sources),
        scope_notes=[n.strip() for n in draft.scope_notes if n.strip()],
        created_at=created_at or utc_now(),
        review_required=review_required,
        review_reason=review_reason if review_required else None,
        practice_style=practice_style,
        practice_modalities=list(practice_modalities),
        physical_skill=physical_skill,
        safety_notes=list(safety_notes),
        subject_profile_source=subject_profile_source,
    )
    return topic_map, fixes


# ------------------------------------------------------------------ merge


def next_source_number(topic_map: TopicMap) -> int:
    """The first unused S-number after the map's sources (``S9`` when S1..S8 exist)."""
    numbers = [int(s.id[1:]) for s in topic_map.sources]
    return max(numbers, default=0) + 1


def merge_topic_maps(
    base: TopicMap,
    extra: TopicMapDraft,
    new_sources: Sequence[SourceRef],
    *,
    scope_notes: Sequence[str] = (),
) -> tuple[TopicMap, list[str]]:
    """Add the NEW concepts of ``extra`` (grounded in ``new_sources``) to ``base``.

    Rules (each repair recorded in ``fixes``):

    * ``new_sources`` ids must not clash with base source ids (``ValueError``).
    * A draft concept must cite at least one of ``new_sources``; base source ids
      and unknown ids are dropped, and an uncited concept is dropped (ungrounded).
    * A draft concept whose id or name matches a base concept is skipped.
    * New ids are slugified and made unique against the base and each other.
    * Prerequisites may name new or base concepts (by id or name); unknown ones
      are dropped. Base concepts never gain prerequisites, so cycles can only
      form among new concepts; they are broken like :func:`build_topic_map`.
    * Unknown categories are appended (case-insensitive match to existing ones).
    * Everything else of ``base`` (domain, review/safety flags, practice
      metadata, ``created_at``) is preserved; ``scope_notes`` are appended.

    Raises:
        ValueError: clashing source ids.
        pydantic.ValidationError: the merged map is invalid (should not happen).
    """
    fixes: list[str] = []
    base_source_ids = {s.id for s in base.sources}
    clash = [s.id for s in new_sources if s.id in base_source_ids]
    if clash:
        raise ValueError(f"new source ids clash with existing sources: {clash}")
    new_source_ids = {s.id for s in new_sources}

    base_ids = {c.id for c in base.concepts}
    base_alias: dict[str, str] = {}
    for c in base.concepts:
        for key in (c.id, slugify(c.name), c.name.strip().lower()):
            base_alias.setdefault(key, c.id)
    base_name_slugs = {slugify(c.name) for c in base.concepts}

    # 1. grounding + duplicates
    kept: list[ConceptDraft] = []
    for c in extra.concepts:
        label = c.id or c.name
        src: list[str] = []
        for s in c.source_ids:
            sid = _source_id(s)
            if sid in new_source_ids:
                if sid not in src:
                    src.append(sid)
            else:
                fixes.append(f"dropped source id {s!r} from new concept {label!r} (not a new source)")
        if not src:
            fixes.append(f"dropped new concept {label!r}: it cites none of the new sources")
            continue
        if slugify(c.id or c.name) in base_ids or slugify(c.name) in base_name_slugs:
            fixes.append(f"skipped new concept {label!r}: already in the topic map")
            continue
        kept.append(c.model_copy(update={"source_ids": src}))

    # 2. ids, unique against base and each other
    used = set(base_ids)
    ids: list[str] = []
    alias: dict[str, str] = {}
    for c in kept:
        root = slugify(c.id or c.name)
        slug, n = root, 2
        while slug in used:
            slug = f"{root[:60]}-{n}"
            n += 1
        if slug != c.id:
            fixes.append(f"new concept id {c.id!r} normalized to {slug!r}")
        used.add(slug)
        ids.append(slug)
        for key in (c.id, c.id.strip(), slugify(c.id), slugify(c.name), c.name.strip().lower()):
            if key:
                alias.setdefault(key, slug)

    # 3. categories
    categories = list(base.categories)
    by_lower = {cat.lower(): cat for cat in categories}
    concept_data: list[dict] = []
    for c, cid in zip(kept, ids):
        cat = c.category.strip() or DEFAULT_CATEGORY
        if cat.lower() not in by_lower:
            by_lower[cat.lower()] = cat
            categories.append(cat)
            fixes.append(f"category {cat!r} (used by new concept {cid!r}) added to categories")
        cat = by_lower[cat.lower()]

        prereqs: list[str] = []
        for p in c.prerequisites:
            keys = (p, p.strip(), slugify(p), p.strip().lower())
            target = next((alias[k] for k in keys if k in alias), None)
            if target is None:
                target = next((base_alias[k] for k in keys if k in base_alias), None)
            if target is None:
                fixes.append(f"dropped unknown prerequisite {p!r} from new concept {cid!r}")
            elif target == cid:
                fixes.append(f"dropped self-prerequisite from new concept {cid!r}")
            elif target not in prereqs:
                prereqs.append(target)
        concept_data.append(
            {
                "id": cid,
                "name": c.name.strip() or cid,
                "summary": c.summary.strip(),
                "category": cat,
                "difficulty": c.difficulty,
                "prerequisites": prereqs,
                "source_ids": list(c.source_ids),
                "out_of_scope": c.out_of_scope,
                "suggested_home": (c.suggested_home or "").strip() or None,
                "confidence": c.confidence,
            }
        )

    # 4. break cycles among new concepts (base concepts are already a DAG)
    graph = {d["id"]: d["prerequisites"] for d in concept_data}
    state: dict[str, int] = {}

    def visit(node: str) -> None:
        state[node] = 1
        keep: list[str] = []
        for nxt in graph[node]:
            if nxt in graph:
                if state.get(nxt) == 1:
                    fixes.append(f"broke prerequisite cycle by removing {node!r} -> {nxt!r}")
                    continue
                if nxt not in state:
                    visit(nxt)
            keep.append(nxt)
        graph[node][:] = keep
        state[node] = 2

    for d in concept_data:
        if d["id"] not in state:
            visit(d["id"])

    notes = list(base.scope_notes)
    for note in [*extra.scope_notes, *scope_notes]:
        note = note.strip()
        if note and note not in notes:
            notes.append(note)

    data = base.model_dump()
    data.update(
        categories=categories,
        concepts=[*data["concepts"], *concept_data],
        sources=[*data["sources"], *(s.model_dump() for s in new_sources)],
        scope_notes=notes,
    )
    return TopicMap.model_validate(data), fixes


__all__ = [
    "Concept",
    "ConceptDraft",
    "DOMAINS",
    "Difficulty",
    "Domain",
    "SourceRef",
    "TopicMap",
    "TopicMapDraft",
    "build_topic_map",
    "merge_topic_maps",
    "next_source_number",
    "slugify",
]
