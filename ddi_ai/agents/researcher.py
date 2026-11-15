"""Researcher sub-agent (Req 2.1, 5.1).

Pipeline for one program name:

1. Profile the subject. With a :class:`SubjectProfiler`, any subject works:
   table subjects use the keyword fast path, anything else gets one small LLM
   call that plans queries, source hints, review/safety flags and practice
   modalities (``ddi_ai.agents.subject_profiler``). Without a profiler the
   keyword table alone is used (an explicit ``domain`` always overrides).
   The profile's queries are run; fetched pages are deduped by final URL and
   ranked so pages matching the preferred source hints come first (stable).
2. Build a numbered source pack (S1, S2, ...) from the fetched text.
3. Ask the LLM, in a fresh conversation, for a :class:`TopicMapDraft` grounded
   only in that pack; the pre-classified domain is passed as a hint the model may correct.
4. Repair/validate it into a :class:`TopicMap`. Citations are attached from the
   fetched pages, never from the model's output. Review flags are the OR of the
   subject profile and the final domain's table flag (never downgraded); practice
   modalities, physical-skill and safety notes come from the subject profile.
5. Optionally store ``sources.json`` and ``topic_map.json`` as research artifacts
   (the full RAG store is a later task).

If no page can be fetched, research fails instead of answering from model memory.

CLI::

    python -m ddi_ai.agents.researcher --program "Beekeeping" [--domain science] [--json] [--max-pages N]
        [--no-profiler]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from pydantic import ValidationError

from ddi_ai.agents.base import SubAgent
from ddi_ai.agents.domains import PROFILES, DomainProfile, classify_program, is_preferred_source, profile_for
from ddi_ai.agents.research_models import SourceRef, TopicMap, TopicMapDraft, build_topic_map, slugify
from ddi_ai.agents.subject_profiler import SubjectProfile, SubjectProfiler, table_profile
from ddi_ai.llm.client import LLMClient
from ddi_ai.llm.errors import LLMConfigError, LLMError, LLMStructuredOutputError
from ddi_ai.research.types import PageContent, SearchResult
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

# Software templates, kept for backward compatibility; per-domain templates live in domains.PROFILES.
QUERY_TEMPLATES = PROFILES["software"].query_templates

ADVICE_GUARD = "Do not give legal/medical/financial advice; describe concepts educationally."
PHYSICAL_SKILL_NOTE = (
    "Physical skill: practice must happen in supervised real-world settings; "
    "say so in the map and do not imply online practice replaces it."
)
MAX_SAFETY_NOTES = 6


class WebTool(Protocol):
    """What the Researcher needs from the web tool (``ddi_ai.research.search.WebResearchTool``)."""

    async def search(self, query: str, max_results: int = 10) -> list[SearchResult]: ...

    async def fetch(self, url: str) -> PageContent: ...

    async def search_and_fetch(self, query: str, max_results: int = 5) -> list[PageContent]: ...


class ResearchError(Exception):
    """Research could not produce a grounded topic map.

    ``truncated`` is True when the model's answer was cut off at its output token limit.
    """

    def __init__(self, message: str, *, truncated: bool = False) -> None:
        super().__init__(message)
        self.truncated = truncated


TRUNCATION_HINT = (
    "the model's answer was too long and got cut off; "
    "try --max-pages 4 or raise llm.router.researcher.max_tokens in config/base.yaml"
)


@dataclass
class ResearchResult:
    topic_map: TopicMap
    fixes: list[str] = field(default_factory=list)
    artifacts: list[str] = field(default_factory=list)
    cost_usd: Decimal = Decimal("0")
    tokens: int = 0
    # Domain metadata: the pre-research classification, the queries run, and the
    # review flag derived from the final domain (also stored on the TopicMap).
    classified_domain: str = "other"
    queries: list[str] = field(default_factory=list)
    review_required: bool = False
    review_reason: str | None = None
    # Subject profile used for queries/ranking/notes (None when no profiler was given).
    profile: SubjectProfile | None = None


class Researcher(SubAgent):
    name = "researcher"
    role = "researcher"

    def __init__(
        self,
        llm: LLMClient,
        web: WebTool,
        storage: FileStorage | None = None,
        *,
        max_queries: int = 4,
        max_pages: int = 8,
        max_chars_per_page: int = 6000,
        prompt_version: str = "v2",  # v2: domain-neutral prompts with {{domain_hint}} (v1 kept for history)
        profiler: SubjectProfiler | None = None,
    ) -> None:
        super().__init__(llm, prompt_version=prompt_version)
        self.web = web
        self.storage = storage
        # None keeps the keyword-table-only behavior.
        self.profiler = profiler
        self.max_queries = max(1, max_queries)
        self.max_pages = max(1, max_pages)
        self.max_chars_per_page = max(200, max_chars_per_page)

    # ---------------------------------------------------------- steps

    @staticmethod
    def resolve_domain(program_name: str, domain: str | None = None) -> str:
        """``domain`` when given (validated), else the keyword classification of ``program_name``."""
        if domain is None or not domain.strip():
            return classify_program(program_name)
        domain = domain.strip().lower()
        try:
            profile_for(domain)
        except ValueError as exc:
            raise ResearchError(str(exc)) from exc
        return domain

    def queries_for(
        self, program_name: str, domain: str | None = None, *, profile: SubjectProfile | None = None
    ) -> list[str]:
        """The subject profile's queries when given, else the table templates; at most ``max_queries``."""
        if profile is not None:
            return list(profile.search_queries[: self.max_queries])
        table = profile_for(self.resolve_domain(program_name, domain))
        return table.queries(program_name)[: self.max_queries]

    @staticmethod
    def rank_pages(pages: list[PageContent], profile: DomainProfile | SubjectProfile) -> list[PageContent]:
        """Pages matching the profile's preferred source hints first; ties keep their order."""
        hints = profile.preferred_source_hints
        return sorted(pages, key=lambda p: 0 if is_preferred_source(p.final_url or p.url, hints) else 1)

    async def gather_pages(
        self, program_name: str, domain: str | None = None, *, profile: SubjectProfile | None = None
    ) -> list[PageContent]:
        """Fetch, dedupe and rank pages for ``program_name``; at most ``max_pages`` are kept.

        Uses ``profile`` (queries and source hints) when given, else the domain table.
        Up to ``2 * max_pages`` candidates are collected (stopping early once
        ``max_pages`` preferred pages are found) so ranking can favor
        authoritative sources over the first hits.
        """
        ranking: DomainProfile | SubjectProfile = (
            profile if profile is not None else profile_for(self.resolve_domain(program_name, domain))
        )
        queries = self.queries_for(program_name, ranking.domain, profile=profile)
        return await self.gather_pages_for_queries(queries, ranking.preferred_source_hints)

    async def gather_pages_for_queries(
        self,
        queries: Sequence[str],
        profile_hints: Sequence[str] = (),
        *,
        max_pages: int | None = None,
        exclude_urls: Iterable[str] = (),
    ) -> list[PageContent]:
        """Run ``queries``; dedupe pages by final URL, rank by ``profile_hints``, keep ``max_pages``.

        ``exclude_urls`` (e.g. sources already in a topic map) are skipped; URLs are
        compared without a trailing slash. Up to ``2 * max_pages`` candidates are
        collected, stopping early once ``max_pages`` preferred pages are found.
        """
        limit = max(1, max_pages if max_pages is not None else self.max_pages)
        hints = tuple(profile_hints)
        candidate_limit = limit * 2
        candidates: list[PageContent] = []
        preferred = 0
        seen: set[str] = {u.rstrip("/") for u in exclude_urls if u}
        for query in queries:
            if len(candidates) >= candidate_limit or preferred >= limit:
                break
            try:
                found = await self.web.search_and_fetch(query, max_results=min(5, limit))
            except Exception as exc:  # noqa: BLE001 - one failed query should not end research
                logger.warning("research query %r failed: %s", query, exc)
                continue
            for page in found:
                key = (page.final_url or page.url or "").rstrip("/")
                if not key or key in seen or not (page.text or "").strip():
                    continue
                if page.url and page.url.rstrip("/") in seen:
                    continue
                seen.add(key)
                candidates.append(page)
                if is_preferred_source(key, hints):
                    preferred += 1
                if len(candidates) >= candidate_limit:
                    break
        ranked = sorted(candidates, key=lambda p: 0 if is_preferred_source(p.final_url or p.url, hints) else 1)
        return ranked[:limit]

    def source_pack(self, sources: list[SourceRef], pages: list[PageContent]) -> str:
        blocks = []
        for ref, page in zip(sources, pages):
            text = page.text.strip()
            if len(text) > self.max_chars_per_page:
                text = text[: self.max_chars_per_page].rstrip() + " [...]"
            title = (page.title or "").strip() or "(untitled)"
            blocks.append(f"{ref.id} | {title} | {page.final_url or page.url}\n{text}")
        return "\n\n---\n\n".join(blocks)

    @staticmethod
    def domain_notes(profile: DomainProfile | SubjectProfile) -> str:
        """Extra prompt guidance: review reason, safety notes, physical-skill line, advice guard."""
        parts: list[str] = []
        if profile.review_required:
            parts.append(f"{(profile.review_reason or '').rstrip('. ')}.")
        safety = list(getattr(profile, "safety_notes", []) or [])
        if safety:
            parts.append("Safety notes: " + "; ".join(n.rstrip(". ") for n in safety) + ".")
        if getattr(profile, "physical_skill", False):
            parts.append(PHYSICAL_SKILL_NOTE)
        if profile.review_required or safety:
            parts.append(ADVICE_GUARD)
        return " ".join(parts) if parts else "none"

    def build_messages(
        self,
        program_name: str,
        sources: list[SourceRef],
        pages: list[PageContent],
        *,
        level: str | None,
        language: str,
        domain: str | None = None,
        profile: SubjectProfile | None = None,
    ) -> list[dict[str, Any]]:
        if profile is None:
            profile = profile_for(self.resolve_domain(program_name, domain))
        messages = self.new_conversation()
        messages.append(
            {
                "role": "user",
                "content": self.prompt(
                    "topic_map",
                    program=program_name,
                    level=level or "unspecified (cover beginner to advanced)",
                    language=language,
                    domain_hint=profile.domain,
                    domain_notes=self.domain_notes(profile),
                    domains=", ".join(PROFILES),
                    source_ids=", ".join(s.id for s in sources),
                    source_pack=self.source_pack(sources, pages),
                ),
            }
        )
        return messages

    # ------------------------------------------------------------ run

    async def research(
        self, program_name: str, *, level: str | None = None, language: str = "en", domain: str | None = None
    ) -> ResearchResult:
        """Research ``program_name`` and return a grounded topic map.

        ``domain`` overrides the keyword classification of the program name. With a
        profiler, any subject is supported; without one the keyword table is used.
        ``cost_usd`` includes the profiling call; ``tokens`` is the topic-map call.

        Raises:
            ResearchError: unknown ``domain``, nothing could be fetched, or the model
                output could not be repaired.
            LLMConfigError / BudgetExceededError / LLMError: from the LLM client.
        """
        program = program_name.strip()
        if not program:
            raise ResearchError("program name is empty")

        hint = self.resolve_domain(program, domain)  # validates an explicit domain before any call
        cost_before = Decimal(str(self.llm.usage.cost_usd))
        profile: SubjectProfile | None = None
        if self.profiler is not None:
            profile = await self.profiler.profile(
                program, level=level, language=language, domain=hint if domain else None
            )
            hint = profile.domain
        queries = self.queries_for(program, hint, profile=profile)
        logger.info(
            "research %r: domain %s (%s), queries %s",
            program, hint, "explicit" if domain else (f"profile:{profile.source}" if profile else "classified"),
            queries,
        )

        pages = await self.gather_pages(program, hint, profile=profile)
        if not pages:
            raise ResearchError(
                f"no sources could be fetched for {program!r}; refusing to build a topic map from model memory"
            )
        sources = [SourceRef(id=f"S{i}", citation=page.citation) for i, page in enumerate(pages, start=1)]
        messages = self.build_messages(
            program, sources, pages, level=level, language=language, domain=hint, profile=profile
        )

        try:
            draft, response = await self.llm.complete_json(messages, TopicMapDraft, role=self.role)
        except LLMStructuredOutputError as exc:
            truncated = bool(getattr(exc, "truncated", False))
            raise ResearchError(
                f"the model did not return a valid topic map: {exc}", truncated=truncated
            ) from exc
        cost = Decimal(str(self.llm.usage.cost_usd)) - cost_before

        final = profile_for(draft.domain)
        if draft.domain != hint:
            logger.info("research %r: model corrected domain %s -> %s", program, hint, draft.domain)
        # Review flag: OR of the final domain's table flag and the subject profile (or the
        # pre-classified table domain without a profiler). Never silently downgraded
        # (Req: flag medical/legal/financial/safety-critical topics).
        before: DomainProfile | SubjectProfile = profile if profile is not None else profile_for(hint)
        review = final if final.review_required else before
        review_required = bool(review.review_required)
        review_reason = review.review_reason if review_required else None

        # Practice metadata: an LLM profile knows the subject better than the table; table
        # and fallback profiles defer to the final (possibly model-corrected) domain.
        final_table = table_profile(program, final.domain)
        planned = profile if profile is not None and profile.source == "llm" else final_table
        physical_skill = planned.physical_skill or final_table.physical_skill
        safety_notes = list(dict.fromkeys([*(profile.safety_notes if profile else []), *final_table.safety_notes]))
        try:
            topic_map, fixes = build_topic_map(
                program,
                draft,
                sources,
                review_required=review_required,
                review_reason=review_reason,
                practice_style=final.practice_style,
                practice_modalities=planned.practice_modalities,
                physical_skill=physical_skill,
                safety_notes=safety_notes[:MAX_SAFETY_NOTES],
                subject_profile_source=profile.source if profile is not None else None,
            )
        except ValidationError as exc:
            raise ResearchError(f"topic map for {program!r} is invalid after repair: {exc}") from exc
        for fix in fixes:
            logger.info("topic map fix: %s", fix)
        if review_required:
            logger.info("research %r flagged for human review: %s", program, review_reason)

        artifacts = self._store(topic_map, pages) if self.storage is not None else []
        return ResearchResult(
            topic_map,
            fixes,
            artifacts,
            cost,
            response.total_tokens,
            classified_domain=hint,
            queries=queries,
            review_required=review_required,
            review_reason=review_reason,
            profile=profile,
        )

    def _store(self, topic_map: TopicMap, pages: list[PageContent]) -> list[str]:
        assert self.storage is not None
        stamp = topic_map.created_at.strftime("%Y%m%dT%H%M%S%fZ")
        prefix = f"research/{slugify(topic_map.program_name, fallback='program')}/{stamp}"
        sources_doc = [
            {
                **ref.model_dump(mode="json"),
                "final_url": page.final_url,
                "chars": len(page.text),
                "truncated": bool(page.truncated) or len(page.text) > self.max_chars_per_page,
            }
            for ref, page in zip(topic_map.sources, pages)
        ]
        return [
            self.storage.save(f"{prefix}/sources.json", json.dumps(sources_doc, indent=2).encode("utf-8")),
            self.storage.save(f"{prefix}/topic_map.json", topic_map.to_json().encode("utf-8")),
        ]


# ---------------------------------------------------------------- CLI


def _make_web_tool(storage: FileStorage, user_agent: str | None = None) -> Any:
    # Picks Brave automatically when BRAVE_SEARCH_API_KEY is configured.
    from ddi_ai.research.search import USER_AGENT, FileSearchCache, WebResearchTool

    return WebResearchTool(cache=FileSearchCache(storage), user_agent=user_agent or USER_AGENT)


def _print_result(result: ResearchResult) -> None:
    tm = result.topic_map
    print(f"{tm.resolved_name}  (domain: {tm.domain}; pre-classified: {result.classified_domain})")
    if tm.review_required:
        print(f"HUMAN REVIEW REQUIRED: {tm.review_reason}")
    if result.profile is not None:
        p = result.profile
        print(f"Subject profile: {p.source} (subject: {p.subject}; profile domain: {p.domain}; "
              f"confidence {p.confidence:.2f})")
        if p.field_description:
            print(f"Field: {p.field_description}")
        if p.authoritative_source_types:
            print("Source types: " + ", ".join(p.authoritative_source_types))
    else:
        print("Subject profile: off (keyword table only)")
    if tm.practice_style:
        print(f"Practice style: {tm.practice_style}")
    if tm.practice_modalities:
        print("Practice modalities: " + ", ".join(tm.practice_modalities))
    print(f"Physical skill: {'yes - needs supervised real-world practice' if tm.physical_skill else 'no'}")
    if tm.safety_notes:
        print("Safety notes: " + "; ".join(tm.safety_notes))
    if result.queries:
        print("Queries: " + " | ".join(result.queries))
    if tm.summary:
        print(tm.summary)
    print("\nCategories: " + ", ".join(tm.categories))
    print("\nConcepts (prerequisites first):")
    for c in tm.ordered_concepts():
        prereqs = f" ({', '.join(c.prerequisites)})" if c.prerequisites else ""
        oos = f"  [OUT-OF-SCOPE -> {c.suggested_home or '?'}]" if c.out_of_scope else ""
        print(f"  [{c.difficulty}] {c.name}{prereqs}{oos}")
    print("\nSources:")
    for s in tm.sources:
        print(f"  {s.id} {s.citation.title} - {s.citation.url}")
    if tm.scope_notes:
        print("\nScope notes:")
        for note in tm.scope_notes:
            print(f"  - {note}")
    if result.fixes:
        print("\nFixes applied:")
        for fix in result.fixes:
            print(f"  - {fix}")
    if result.artifacts:
        print("\nArtifacts: " + ", ".join(result.artifacts))
    print(f"\nCost: ${result.cost_usd:.4f}  tokens: {result.tokens}")


def _failure_message(exc: Exception) -> str:
    """CLI text for a failed run; truncation gets a plain-language explanation first."""
    if getattr(exc, "truncated", False):
        return f"Research failed: {TRUNCATION_HINT}.\nDetails: {exc}"
    return f"Research failed: {exc}"


def _spent_usd(state: dict[str, Any]) -> Decimal | None:
    llm = state.get("llm")
    usage = getattr(llm, "usage", None)
    cost = getattr(usage, "cost_usd", None)
    return Decimal(str(cost)) if cost is not None else None


async def _run(args: argparse.Namespace, state: dict[str, Any] | None = None) -> ResearchResult:
    """Run one research job. ``state["llm"]`` is set to the client so the CLI can report spend on failure."""
    from ddi_ai.config.loader import load_config
    from ddi_ai.storage.files import get_storage

    from ddi_ai.research.search import research_user_agent_for

    storage = get_storage()
    config = load_config()
    web = _make_web_tool(storage, research_user_agent_for(config))
    try:
        llm = LLMClient(config)
        if state is not None:
            state["llm"] = llm
        profiler = None if getattr(args, "no_profiler", False) else SubjectProfiler(llm, storage)
        researcher = Researcher(llm, web, storage, max_pages=args.max_pages, profiler=profiler)
        return await researcher.research(
            args.program, level=args.level, language=args.language, domain=getattr(args, "domain", None)
        )
    finally:
        closer = getattr(web, "aclose", None)
        if callable(closer):
            await closer()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Research a program and print its topic map.")
    parser.add_argument("--program", required=True, help='subject to research, e.g. "Python"')
    parser.add_argument(
        "--domain", default=None, choices=list(PROFILES), help="override the domain classified from the program name"
    )
    parser.add_argument("--level", default=None, help="target learner level")
    parser.add_argument("--language", default="en")
    parser.add_argument("--max-pages", type=int, default=8)
    parser.add_argument("--json", action="store_true", help="print the topic map as JSON")
    parser.add_argument(
        "--no-profiler",
        action="store_true",
        help="skip the subject profiler and use only the keyword domain table",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    state: dict[str, Any] = {}
    try:
        result = asyncio.run(_run(args, state))
    except LLMConfigError as exc:
        print(f"LLM configuration error: {exc}", file=sys.stderr)
        return 2
    except (ResearchError, LLMError) as exc:
        print(_failure_message(exc), file=sys.stderr)
        spent = _spent_usd(state)
        if spent is not None:
            print(f"Cost spent before failing: ${spent:.4f}", file=sys.stderr)
        return 1

    if args.json:
        print(result.topic_map.to_json())
    else:
        _print_result(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
