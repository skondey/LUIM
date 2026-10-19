"""Targeted research for coverage gaps reported by the Curriculum Architect (task 7.2).

:class:`GapResearcher` takes an existing :class:`TopicMap` and a list of gap
names (or ``GapDraft``-like objects with ``name`` / ``why``) and:

1. orders the gaps so safety-critical ones (sting, allergy, hazard, first aid,
   ...) come first; they are never dropped by ``max_gaps``;
2. runs 2 targeted queries per gap (``"<subject> <gap>"`` and
   ``"<subject> <gap> guide"``), plus ``"<gap> safety guidance"`` for safety
   gaps and for review-required / physical-skill subjects;
3. fetches and ranks pages through :meth:`Researcher.gather_pages_for_queries`,
   skipping URLs already in the map, and numbers them after the existing
   S-ids (S9, S10, ... when S1..S8 exist);
4. makes ONE ``researcher`` LLM call (prompt ``researcher/v2/gaps.md``) for new
   concepts grounded only in those new sources, and merges them with
   :func:`~ddi_ai.agents.research_models.merge_topic_maps`;
5. reports gaps without a supporting concept as ``failed``; an unsupported
   safety gap also adds the scope note ``safety gap not covered by sources: <name>``
   and a warning;
6. with storage, saves ``research/<slug>/<stamp>/{topic_map,sources,notes}.json``
   in a new stamp directory (so ``--latest`` picks the richer map next time).

:func:`make_research_more` adapts it to the architect's ``research_more`` callback.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from ddi_ai.agents.domains import profile_for
from ddi_ai.agents.research_models import (
    ConceptDraft,
    SourceRef,
    TopicMap,
    TopicMapDraft,
    merge_topic_maps,
    next_source_number,
    slugify,
)
from ddi_ai.agents.researcher import Researcher
from ddi_ai.llm.errors import LLMStructuredOutputError
from ddi_ai.models.base import utc_now
from ddi_ai.research.types import PageContent

logger = logging.getLogger(__name__)

DEFAULT_MAX_GAPS = 6
PAGES_PER_GAP = 2
MAX_CONCEPTS_PER_GAP = 4
SAFETY_PATTERN = re.compile(
    r"\b(safety|safe\s+handling|allerg\w*|anaphyla\w*|stings?|stinging|hazard\w*|injur\w*|"
    r"toxic\w*|poison\w*|emergenc\w*|first[\s-]aid)\b",
    re.IGNORECASE,
)
SAFETY_NOTE_PREFIX = "safety gap not covered by sources: "


def is_safety_gap(name: str, why: str = "") -> bool:
    """True when the gap name or reason mentions a safety keyword."""
    return bool(SAFETY_PATTERN.search(f"{name} {why}"))


# ------------------------------------------------------------- LLM draft


class GapConceptDraft(ConceptDraft):
    gap: str = ""  # the gap name this concept closes


class GapTopicMapDraft(TopicMapDraft):
    """What the gap prompt returns: only NEW concepts (and NEW categories)."""

    resolved_name: str = ""
    concepts: list[GapConceptDraft] = Field(default_factory=list)


# ---------------------------------------------------------------- result


@dataclass(frozen=True)
class Gap:
    name: str
    why: str = ""
    safety: bool = False


@dataclass
class GapResearchResult:
    topic_map: TopicMap
    added_concepts: list[str] = field(default_factory=list)  # new concept ids
    sources_added: int = 0
    failed: list[str] = field(default_factory=list)  # gap names the sources did not support
    cost_usd: Decimal = Decimal("0")
    warnings: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # gaps beyond max_gaps (never safety gaps)
    fixes: list[str] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    artifacts: list[str] = field(default_factory=list)
    researched: list[str] = field(default_factory=list)  # gap names researched, in order


def _normalize(gaps: Sequence[Any]) -> list[Gap]:
    out: list[Gap] = []
    seen: set[str] = set()
    for g in gaps:
        if isinstance(g, str):
            name, why = g, ""
        else:
            name, why = str(getattr(g, "name", "") or ""), str(getattr(g, "why", "") or "")
        name = " ".join(name.split())
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        out.append(Gap(name, " ".join(why.split()), is_safety_gap(name, why)))
    return out


class GapResearcher:
    """Research coverage gaps and merge new grounded concepts into a topic map."""

    def __init__(
        self,
        researcher: Researcher,
        *,
        pages_per_gap: int = PAGES_PER_GAP,
        language: str = "en",
    ) -> None:
        self.researcher = researcher
        self.llm = researcher.llm
        self.pages_per_gap = max(1, pages_per_gap)
        self.language = language

    # ------------------------------------------------------------ steps

    @staticmethod
    def order_gaps(gaps: Sequence[Any], max_gaps: int = DEFAULT_MAX_GAPS) -> tuple[list[Gap], list[Gap]]:
        """(to research, skipped): safety gaps first and always kept; others up to ``max_gaps`` in total."""
        normalized = _normalize(gaps)
        safety = [g for g in normalized if g.safety]
        other = [g for g in normalized if not g.safety]
        room = max(0, max_gaps - len(safety))
        return [*safety, *other[:room]], other[room:]

    @staticmethod
    def queries_for(topic_map: TopicMap, gap: Gap) -> list[str]:
        subject = topic_map.resolved_name
        queries = [f"{subject} {gap.name}", f"{subject} {gap.name} guide"]
        if gap.safety or topic_map.review_required or topic_map.physical_skill:
            queries.append(f"{gap.name} safety guidance")
        return queries

    def build_messages(
        self,
        topic_map: TopicMap,
        gaps: list[Gap],
        gap_sources: dict[str, list[str]],
        sources: list[SourceRef],
        pages: list[PageContent],
    ) -> list[dict[str, Any]]:
        r = self.researcher
        existing = "\n".join(f"{c.id} | {c.name} | {c.category}" for c in topic_map.concepts)
        gap_lines = "\n".join(
            f"- {g.name}" + (f" ({g.why})" if g.why else "") + (" [safety]" if g.safety else "")
            + f" -> {', '.join(gap_sources.get(g.name, [])) or 'no sources'}"
            for g in gaps
        )
        messages = r.new_conversation()
        messages.append(
            {
                "role": "user",
                "content": r.prompt(
                    "gaps",
                    subject=topic_map.resolved_name,
                    domain=topic_map.domain,
                    domain_notes=_domain_notes(topic_map),
                    language=self.language,
                    categories=", ".join(topic_map.categories),
                    existing=existing,
                    gaps=gap_lines,
                    source_ids=", ".join(s.id for s in sources),
                    max_concepts=MAX_CONCEPTS_PER_GAP * len(gaps),
                    source_pack=r.source_pack(sources, pages),
                ),
            }
        )
        return messages

    # -------------------------------------------------------------- run

    async def research_gaps(
        self, topic_map: TopicMap, gaps: Sequence[Any], *, max_gaps: int = DEFAULT_MAX_GAPS
    ) -> GapResearchResult:
        """Research ``gaps`` and return the merged map (``topic_map`` unchanged if nothing was added).

        Raises:
            LLMConfigError / BudgetExceededError / LLMError: from the LLM client
                (an unusable structured reply marks every gap as failed instead).
        """
        cost_before = Decimal(str(self.llm.usage.cost_usd))
        todo, skipped = self.order_gaps(gaps, max_gaps)
        result = GapResearchResult(
            topic_map=topic_map,
            skipped=[g.name for g in skipped],
            researched=[g.name for g in todo],
        )
        if not todo:
            return result

        try:
            hints: tuple[str, ...] = profile_for(topic_map.domain).preferred_source_hints
        except ValueError:
            hints = ()
        known_urls = {s.citation.url.rstrip("/") for s in topic_map.sources}
        number = next_source_number(topic_map)
        sources: list[SourceRef] = []
        pages: list[PageContent] = []
        gap_sources: dict[str, list[str]] = {}
        for gap in todo:
            queries = self.queries_for(topic_map, gap)
            result.queries += queries
            found = await self.researcher.gather_pages_for_queries(
                queries, hints, max_pages=self.pages_per_gap, exclude_urls=known_urls
            )
            for page in found:
                known_urls.add((page.final_url or page.url).rstrip("/"))
                ref = SourceRef(id=f"S{number}", citation=page.citation)
                number += 1
                sources.append(ref)
                pages.append(page)
                gap_sources.setdefault(gap.name, []).append(ref.id)

        merged, added, fixes = topic_map, [], []
        draft: GapTopicMapDraft | None = None
        if sources:
            try:
                draft, _ = await self.llm.complete_json(
                    self.build_messages(topic_map, todo, gap_sources, sources, pages),
                    GapTopicMapDraft,
                    role=self.researcher.role,
                )
            except LLMStructuredOutputError as exc:
                result.warnings.append(f"gap research reply unusable: {exc}")
                draft = None
            if draft is not None:
                try:
                    merged, fixes = merge_topic_maps(topic_map, draft, sources)
                except (ValueError, ValidationError) as exc:
                    result.warnings.append(f"gap research merge failed: {exc}")
                    merged, fixes = topic_map, []
                base_ids = {c.id for c in topic_map.concepts}
                added = [c for c in merged.concepts if c.id not in base_ids]
        result.fixes = fixes

        # Which gaps are covered: a new concept names the gap, or cites a source fetched for it.
        covered: set[str] = set()
        draft_gap: dict[str, str] = {}
        if draft is not None:
            for c in draft.concepts:
                draft_gap[slugify(c.name)] = c.gap.strip().lower()
        for gap in todo:
            own = set(gap_sources.get(gap.name, []))
            for c in added:
                if draft_gap.get(slugify(c.name)) == gap.name.lower() or own & set(c.source_ids):
                    covered.add(gap.name)
                    break
        result.failed = [g.name for g in todo if g.name not in covered]

        notes = [f"{SAFETY_NOTE_PREFIX}{g.name}" for g in todo if g.safety and g.name not in covered]
        for note in notes:
            result.warnings.append(note)
        if added:
            stamp_note = (
                f"gap research added {len(added)} concept(s) for: "
                + ", ".join(g.name for g in todo if g.name in covered)
            )
            notes.insert(0, stamp_note)
        if notes:
            data = merged.model_dump()
            data["scope_notes"] = [*merged.scope_notes, *(n for n in notes if n not in merged.scope_notes)]
            merged = TopicMap.model_validate(data)

        result.topic_map = merged
        result.added_concepts = [c.id for c in added]
        cited = {sid for c in added for sid in c.source_ids}
        result.sources_added = len(sources)
        if added and self.researcher.storage is not None:
            result.artifacts = self._store(merged, sources, pages, result, cited)
        result.cost_usd = Decimal(str(self.llm.usage.cost_usd)) - cost_before
        for gap in todo:
            logger.info("gap %r: %s", gap.name, "covered" if gap.name in covered else "not covered")
        return result

    def _store(
        self,
        topic_map: TopicMap,
        sources: list[SourceRef],
        pages: list[PageContent],
        result: GapResearchResult,
        cited: set[str],
    ) -> list[str]:
        storage = self.researcher.storage
        assert storage is not None
        stamp = utc_now().strftime("%Y%m%dT%H%M%S%fZ")
        prefix = f"research/{slugify(topic_map.program_name, fallback='program')}/{stamp}"
        new_by_id = {ref.id: page for ref, page in zip(sources, pages)}
        sources_doc = []
        for ref in topic_map.sources:
            entry: dict[str, Any] = ref.model_dump(mode="json")
            page = new_by_id.get(ref.id)
            if page is not None:
                entry.update(
                    final_url=page.final_url,
                    chars=len(page.text),
                    truncated=bool(page.truncated) or len(page.text) > self.researcher.max_chars_per_page,
                    gap_research=True,
                    cited=ref.id in cited,
                )
            sources_doc.append(entry)
        notes = {
            "kind": "gap research",
            "researched": result.researched,
            "added_concepts": result.added_concepts,
            "failed": result.failed,
            "skipped": result.skipped,
            "queries": result.queries,
            "fixes": result.fixes,
            "warnings": result.warnings,
        }
        return [
            storage.save(f"{prefix}/sources.json", json.dumps(sources_doc, indent=2).encode("utf-8")),
            storage.save(f"{prefix}/topic_map.json", topic_map.to_json().encode("utf-8")),
            storage.save(f"{prefix}/notes.json", json.dumps(notes, indent=2).encode("utf-8")),
        ]


def _domain_notes(topic_map: TopicMap) -> str:
    parts: list[str] = []
    if topic_map.review_required and topic_map.review_reason:
        parts.append(topic_map.review_reason.rstrip(". ") + ".")
    if topic_map.safety_notes:
        parts.append("Safety notes: " + "; ".join(n.rstrip(". ") for n in topic_map.safety_notes) + ".")
    if topic_map.physical_skill:
        parts.append("Physical skill: practice happens in supervised real-world settings.")
    return " ".join(parts) if parts else "none"


ResearchMore = Callable[[list[str]], Awaitable[TopicMap | None]]


def make_research_more(
    gap_researcher: GapResearcher,
    topic_map: TopicMap,
    *,
    max_gaps: int = DEFAULT_MAX_GAPS,
    results: list[GapResearchResult] | None = None,
) -> ResearchMore:
    """Adapter for ``CurriculumArchitect.design(research_more=...)``.

    Returns the merged map, or None when no concept was added. Each
    :class:`GapResearchResult` is appended to ``results`` (when given) for reporting.
    """

    async def research_more(names: list[str]) -> TopicMap | None:
        result = await gap_researcher.research_gaps(topic_map, names, max_gaps=max_gaps)
        if results is not None:
            results.append(result)
        return result.topic_map if result.added_concepts else None

    return research_more


__all__ = [
    "DEFAULT_MAX_GAPS",
    "Gap",
    "GapConceptDraft",
    "GapResearchResult",
    "GapResearcher",
    "GapTopicMapDraft",
    "SAFETY_NOTE_PREFIX",
    "is_safety_gap",
    "make_research_more",
]
