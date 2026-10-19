"""Subject profiler: plan how to research ANY subject (Req 3.4).

The keyword table in :mod:`ddi_ai.agents.domains` is a fast path, not a
whitelist. For a program name the table recognizes, the
:class:`SubjectProfile` is built deterministically from the table (no LLM
call). For anything else ("Beekeeping", "Maritime Navigation", "Wine Making",
...) one small LLM call proposes *how* to research the subject: search
queries, kinds of authoritative sources, ranking hints, review/safety flags
and practice modalities. The model states no facts about the subject, and the
profile never contains URLs. If that call fails, research continues with the
generic "other" profile (``source="fallback"``).

Changing the topic therefore needs zero code changes.

* :class:`SubjectProfileDraft` is what the LLM returns (lenient).
* :func:`profile_from_draft` repairs a draft into a strict :class:`SubjectProfile`
  (queries get the subject prepended, hints are cleaned, counts clamped, review
  reasons filled in) and records each repair.
* :class:`SubjectProfile` itself is strict: an invalid hint, a query without the
  subject, or ``review_required`` without ``review_reason`` is a validation error.
"""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ddi_ai.agents.base import SubAgent
from ddi_ai.agents.domains import REVIEW_REASON, classify_program, is_known, profile_for
from ddi_ai.agents.research_models import DOMAINS, Domain
from ddi_ai.llm.client import LLMClient
from ddi_ai.llm.errors import BudgetExceededError, LLMAccountError, LLMConfigError
from ddi_ai.models.practice import PRACTICE_MODALITIES, PracticeModality
from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

ProfileSource = Literal["table", "llm", "fallback"]

MIN_QUERIES, MAX_QUERIES = 4, 6
MAX_HINTS = 10
MAX_HINT_CHARS = 40
MAX_DESCRIPTION_WORDS = 40
MAX_MODALITIES = 5
MAX_SAFETY_NOTES = 6
MAX_SOURCE_TYPES = 8
MAX_NAMED_BODIES = 5
# Named organizations below this confidence are dropped (the model may have invented them).
MIN_NAMED_BODY_CONFIDENCE = 0.6

CACHE_PREFIX = "research-cache/profiles"

# DomainProfile.practice_style -> practice modalities, best first.
STYLE_MODALITIES: dict[str, tuple[str, ...]] = {
    "sandbox": ("terminal_sandbox", "code_sandbox"),
    "problem_sets": ("problem_set",),
    "lab_simulation": ("lab_simulation", "simulation"),
    "case_analysis": ("case_analysis",),
    "scenario_roleplay": ("scenario_chat",),
    "essay_discussion": ("document_task",),
    "worked_exercises": ("problem_set", "quiz_only"),
}

TRADES_SAFETY_NOTE = "hands-on work with tools, equipment or hazardous materials; follow local safety rules"

# Generic kinds of authoritative sources per table domain (types, never invented names).
_SOURCE_TYPES: dict[str, tuple[str, ...]] = {
    "software": ("official documentation", "vendor getting-started guides", "maintainer tutorials"),
    "cloud": ("cloud provider documentation", "certification exam guides", "architecture whitepapers"),
    "data": ("official library documentation", "university course materials", "textbooks"),
    "security": ("government security agencies", "security standards bodies", "certification exam objectives"),
    "engineering": ("university course syllabi", "engineering textbooks", "professional engineering societies"),
    "mathematics": ("university course syllabi", "open textbooks", "mathematical reference works"),
    "science": ("university course syllabi", "open textbooks", "government science agencies"),
    "health": ("clinical guidelines", "public health agencies", "medical textbooks"),
    "psychology": ("professional psychology associations", "university course syllabi", "textbooks"),
    "business": ("business school course materials", "professional associations", "textbooks"),
    "finance": ("financial regulators", "investor education sites", "professional finance bodies"),
    "law": ("statutes and official legal codes", "court decisions", "law school course materials"),
    "humanities": ("academic encyclopedias", "primary texts", "university course syllabi"),
    "language": ("language framework references", "national language institutes", "university language courses"),
    "arts": ("museum education resources", "university course materials", "practitioner guides"),
    "education": ("education ministries and agencies", "teacher-training curricula", "education research"),
    "trades": ("occupational safety agencies", "apprenticeship curricula", "trade certification bodies"),
    "gemology": ("gemological institutes", "grading standards", "gemology course materials"),
    "other": ("textbooks", "university course materials", "professional associations"),
}

_HINT = re.compile(r"^[a-z0-9./_-]+$")
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://")
_URLISH = re.compile(r"[a-z][a-z0-9+.-]*://|\bwww\.", re.IGNORECASE)
_WS = re.compile(r"\s+")


def _clean_text(value: Any) -> str:
    return _WS.sub(" ", str(value or "")).strip()


def _normalize_program(program: str) -> str:
    return _clean_text(program).casefold()


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for v in values:
        if v and v.casefold() not in seen:
            seen.add(v.casefold())
            out.append(v)
    return out


def _truncate_words(text: str, limit: int) -> str:
    words = text.split()
    return text if len(words) <= limit else " ".join(words[:limit])


def hint_error(hint: str) -> str | None:
    """Why ``hint`` is not a valid source hint, or None when it is valid."""
    if not isinstance(hint, str) or not hint:
        return "empty hint"
    if len(hint) > MAX_HINT_CHARS:
        return f"longer than {MAX_HINT_CHARS} chars"
    if not _HINT.fullmatch(hint):
        return "use lowercase letters, digits and . / _ - only (no spaces, no scheme)"
    if ".." in hint or not re.search(r"[a-z0-9]", hint):
        return "not a domain-like hint"
    return None


def clean_hint(raw: Any) -> str | None:
    """Best-effort repair of an LLM hint ("HTTPS://www.IMO.org/" -> "imo.org"); None when unusable."""
    hint = str(raw or "").strip().lower()
    hint = _SCHEME.sub("", hint).removeprefix("www.")
    hint = hint.split("?", 1)[0].split("#", 1)[0]
    if len(hint) > 1:
        hint = hint.rstrip("/")
    return hint if hint_error(hint) is None else None


def contains_subject(query: str, subject: str) -> bool:
    return subject.casefold() in query.casefold()


# ------------------------------------------------------------------ models


class NamedBody(BaseModel):
    """A well-known authoritative body (e.g. "IMO", "FAA") with the model's confidence that it is real and relevant."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=80)
    confidence: float = Field(ge=0.0, le=1.0)


class SubjectProfile(BaseModel):
    """How to research one subject. Built from the domain table or by the profiler LLM."""

    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=1, max_length=120)
    # Closest table domain; only used for theme/defaults ("other" allowed).
    domain: Domain
    field_description: str = Field(default="", max_length=400)
    search_queries: list[str] = Field(min_length=MIN_QUERIES, max_length=MAX_QUERIES)
    authoritative_source_types: list[str] = Field(default_factory=list, max_length=MAX_SOURCE_TYPES)
    named_bodies: list[NamedBody] = Field(default_factory=list, max_length=MAX_NAMED_BODIES)
    preferred_source_hints: list[str] = Field(default_factory=list, max_length=MAX_HINTS)
    review_required: bool = False
    review_reason: str | None = None
    safety_notes: list[str] = Field(default_factory=list, max_length=MAX_SAFETY_NOTES)
    practice_modalities: list[PracticeModality] = Field(min_length=1, max_length=MAX_MODALITIES)
    # True when real competence needs physical practice the platform cannot provide.
    physical_skill: bool = False
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    source: ProfileSource = "llm"

    @field_validator("field_description")
    @classmethod
    def _description_words(cls, value: str) -> str:
        if len(value.split()) > MAX_DESCRIPTION_WORDS:
            raise ValueError(f"field_description must be at most {MAX_DESCRIPTION_WORDS} words")
        return value

    @field_validator("preferred_source_hints")
    @classmethod
    def _hints(cls, value: list[str]) -> list[str]:
        for hint in value:
            if (err := hint_error(hint)) is not None:
                raise ValueError(f"invalid source hint {hint!r}: {err}")
        return value

    @field_validator("practice_modalities")
    @classmethod
    def _unique_modalities(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("practice_modalities must be unique")
        if "none" in value and len(value) > 1:
            raise ValueError("'none' cannot be combined with other practice modalities")
        return value

    @model_validator(mode="after")
    def _check(self) -> SubjectProfile:
        for q in self.search_queries:
            if not q.strip():
                raise ValueError("empty search query")
            if _URLISH.search(q):
                raise ValueError(f"search query must not contain a URL: {q!r}")
            if not contains_subject(q, self.subject):
                raise ValueError(f"search query {q!r} does not mention the subject {self.subject!r}")
        if len({q.casefold() for q in self.search_queries}) != len(self.search_queries):
            raise ValueError("duplicate search queries")
        if self.review_required and not (self.review_reason or "").strip():
            raise ValueError("review_reason is required when review_required is true")
        return self


class SubjectProfileDraft(BaseModel):
    """What the profiler LLM returns. Lenient: :func:`profile_from_draft` repairs it."""

    subject: str = ""
    domain: str = "other"
    field_description: str = ""
    search_queries: list[str] = Field(default_factory=list)
    authoritative_source_types: list[str] = Field(default_factory=list)
    named_bodies: list[NamedBody] = Field(default_factory=list)
    preferred_source_hints: list[str] = Field(default_factory=list)
    review_required: bool = False
    review_reason: str | None = None
    safety_notes: list[str] = Field(default_factory=list)
    practice_modalities: list[str] = Field(default_factory=list)
    physical_skill: bool = False
    confidence: float = 0.5


# ---------------------------------------------------------------- builders


def table_modalities(practice_style: str) -> list[str]:
    return list(STYLE_MODALITIES.get(practice_style, STYLE_MODALITIES["worked_exercises"]))


def table_profile(program: str, domain: str | None = None, *, source: ProfileSource = "table") -> SubjectProfile:
    """Deterministic profile from the domain table (``domain`` defaults to the classification)."""
    subject = _clean_text(program)[:120]
    if not subject:
        raise ValueError("program name is empty")
    dp = profile_for(domain or classify_program(subject))
    physical = dp.domain == "trades"
    label = "general" if dp.domain == "other" else dp.label.lower()
    return SubjectProfile(
        subject=subject,
        domain=dp.domain,
        field_description=_truncate_words(f"{subject}, a {label} subject.", MAX_DESCRIPTION_WORDS),
        search_queries=_dedupe(dp.queries(subject))[:MAX_QUERIES],
        authoritative_source_types=list(_SOURCE_TYPES.get(dp.domain, _SOURCE_TYPES["other"])),
        preferred_source_hints=list(dp.preferred_source_hints[:MAX_HINTS]),
        review_required=dp.review_required,
        review_reason=dp.review_reason if dp.review_required else None,
        safety_notes=[TRADES_SAFETY_NOTE] if physical else [],
        practice_modalities=table_modalities(dp.practice_style),
        physical_skill=physical,
        confidence=0.9 if is_known(dp.domain) else 0.3,
        source=source,
    )


def _with_review_wording(reason: str) -> str:
    reason = reason.strip().rstrip(".; ")
    return reason if "human review" in reason.lower() else f"{reason}; {REVIEW_REASON}"


def profile_from_draft(program: str, draft: SubjectProfileDraft) -> tuple[SubjectProfile, list[str]]:
    """Repair an LLM draft into a valid :class:`SubjectProfile` (``source="llm"``).

    Returns the profile and the list of repairs made. Review flags are never
    downgraded below the table flag for the chosen domain.
    """
    fixes: list[str] = []
    program = _clean_text(program)

    subject = _clean_text(draft.subject)[:120] or program
    if subject != _clean_text(draft.subject):
        fixes.append(f"subject set to {subject!r}")

    domain = _clean_text(draft.domain).lower()
    if domain not in DOMAINS:
        fixes.append(f"unknown domain {draft.domain!r} -> 'other'")
        domain = "other"
    table = profile_for(domain)

    description = _truncate_words(_clean_text(draft.field_description), MAX_DESCRIPTION_WORDS)[:400]
    if description != _clean_text(draft.field_description):
        fixes.append("field_description shortened")

    # Queries: no URLs, subject always present, deduped, 4-6.
    queries: list[str] = []
    for raw in draft.search_queries:
        q = _clean_text(raw)
        if not q:
            continue
        if _URLISH.search(q):
            fixes.append(f"dropped search query with a URL: {q!r}")
            continue
        if not contains_subject(q, subject):
            fixes.append(f"prepended subject to query {q!r}")
            q = f"{subject} {q}"
        if len(q) > 200:
            fixes.append(f"dropped overlong query {q[:40]!r}...")
            continue
        queries.append(q)
    queries = _dedupe(queries)
    if len(queries) > MAX_QUERIES:
        fixes.append(f"kept the first {MAX_QUERIES} of {len(queries)} queries")
        queries = queries[:MAX_QUERIES]
    if len(queries) < MIN_QUERIES:
        for q in profile_for("other").queries(subject):
            if len(queries) >= MIN_QUERIES:
                break
            if q.casefold() not in {x.casefold() for x in queries}:
                queries.append(q)
                fixes.append(f"added generic query {q!r}")

    source_types = _dedupe([_clean_text(t)[:80] for t in draft.authoritative_source_types])[:MAX_SOURCE_TYPES]
    if not source_types:
        source_types = list(_SOURCE_TYPES.get(domain, _SOURCE_TYPES["other"]))

    bodies: list[NamedBody] = []
    for body in draft.named_bodies:
        name = _clean_text(body.name)[:80]
        if not name or body.confidence < MIN_NAMED_BODY_CONFIDENCE:
            fixes.append(f"dropped low-confidence named body {body.name!r}")
            continue
        if name.casefold() not in {b.name.casefold() for b in bodies}:
            bodies.append(NamedBody(name=name, confidence=body.confidence))
    bodies = bodies[:MAX_NAMED_BODIES]

    hints: list[str] = []
    for raw in draft.preferred_source_hints:
        hint = clean_hint(raw)
        if hint is None:
            fixes.append(f"dropped invalid source hint {raw!r}")
        elif hint not in hints:
            if hint != raw:
                fixes.append(f"source hint {raw!r} cleaned to {hint!r}")
            hints.append(hint)
    if len(hints) > MAX_HINTS:
        fixes.append(f"kept the first {MAX_HINTS} source hints")
        hints = hints[:MAX_HINTS]
    if not hints:
        hints = list(table.preferred_source_hints[:MAX_HINTS])

    # Review: conservative OR of the model's flag and the table flag for the domain.
    review_required = bool(draft.review_required) or table.review_required
    review_reason: str | None = None
    if review_required:
        reason = _clean_text(draft.review_reason) if draft.review_required else ""
        if not reason:
            reason = table.review_reason or f"{subject} topic: {REVIEW_REASON}"
            fixes.append("review_reason filled in")
        review_reason = _with_review_wording(reason)

    safety = _dedupe([_clean_text(n)[:200] for n in draft.safety_notes])[:MAX_SAFETY_NOTES]

    modalities: list[str] = []
    for raw in draft.practice_modalities:
        m = _clean_text(raw).lower().replace(" ", "_").replace("-", "_")
        if m not in PRACTICE_MODALITIES:
            fixes.append(f"dropped unknown practice modality {raw!r}")
        elif m not in modalities:
            modalities.append(m)
    if "none" in modalities and len(modalities) > 1:
        modalities.remove("none")
        fixes.append("dropped 'none' next to deliverable practice modalities")
    if not modalities:
        modalities = table_modalities(table.practice_style)
        fixes.append(f"practice modalities defaulted to {modalities}")
    modalities = modalities[:MAX_MODALITIES]

    physical = bool(draft.physical_skill) or domain == "trades"

    profile = SubjectProfile(
        subject=subject,
        domain=domain,
        field_description=description,
        search_queries=queries,
        authoritative_source_types=source_types,
        named_bodies=bodies,
        preferred_source_hints=hints,
        review_required=review_required,
        review_reason=review_reason,
        safety_notes=safety,
        practice_modalities=modalities,
        physical_skill=physical,
        confidence=min(1.0, max(0.0, float(draft.confidence))),
        source="llm",
    )
    return profile, fixes


# ------------------------------------------------------------------- agent


class SubjectProfiler(SubAgent):
    """Builds a :class:`SubjectProfile` for any program name.

    Table fast path (no LLM) for recognized subjects; one ``profiler``-role LLM
    call otherwise. LLM profiles are cached in-process (by normalized program
    name + language) and, when ``storage`` is given, under
    ``research-cache/profiles/<sha256>.json``. Fallback profiles are not cached,
    so a transient failure is retried on the next run.
    """

    name = "subject_profiler"
    role = "profiler"

    def __init__(self, llm: LLMClient, storage: FileStorage | None = None, *, prompt_version: str = "v1") -> None:
        super().__init__(llm, prompt_version=prompt_version)
        self.storage = storage
        self._cache: dict[str, SubjectProfile] = {}

    # ------------------------------------------------------------ cache

    @staticmethod
    def cache_key(program_name: str, language: str = "en") -> str:
        return f"{_normalize_program(program_name)}|{(language or 'en').strip().lower()}"

    def _cache_path(self, key: str) -> str:
        digest = hashlib.sha256(f"{self.prompt_version}|{key}".encode()).hexdigest()
        return f"{CACHE_PREFIX}/{digest}.json"

    def _load_file(self, key: str) -> SubjectProfile | None:
        if self.storage is None:
            return None
        path = self._cache_path(key)
        try:
            if not self.storage.exists(path):
                return None
            profile = SubjectProfile.model_validate_json(self.storage.read_bytes(path))
        except Exception as exc:  # noqa: BLE001 - a bad cache entry is ignored, not fatal
            logger.warning("ignoring unreadable subject profile cache %s: %s", path, exc)
            return None
        return profile if profile.source == "llm" else None

    def _save_file(self, key: str, profile: SubjectProfile) -> None:
        if self.storage is None:
            return
        try:
            self.storage.save(self._cache_path(key), profile.model_dump_json(indent=2).encode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - caching is best effort
            logger.warning("could not cache subject profile: %s", exc)

    # -------------------------------------------------------------- run

    def build_messages(self, program: str, *, level: str | None, language: str) -> list[dict[str, Any]]:
        messages = self.new_conversation()
        messages.append(
            {
                "role": "user",
                "content": self.prompt(
                    "profile",
                    program=program,
                    level=level or "unspecified (beginner to advanced)",
                    language=language,
                    domains=", ".join(DOMAINS),
                    modalities=", ".join(PRACTICE_MODALITIES),
                ),
            }
        )
        return messages

    async def profile(
        self,
        program_name: str,
        *,
        level: str | None = None,
        language: str = "en",
        domain: str | None = None,
        force_llm: bool = False,
    ) -> SubjectProfile:
        """Profile ``program_name``.

        ``domain`` (explicit override) always uses the table profile for that domain.
        Otherwise a recognized subject uses the table fast path unless ``force_llm``.

        Raises:
            ValueError: empty program name or unknown explicit ``domain``.
            LLMConfigError / BudgetExceededError: from the LLM client (other LLM
                failures fall back to the generic profile instead).
        """
        program = _clean_text(program_name)
        if not program:
            raise ValueError("program name is empty")
        if domain is not None and domain.strip():
            return table_profile(program, profile_for(domain.strip().lower()).domain)

        classified = classify_program(program)
        if not force_llm and is_known(classified):
            return table_profile(program, classified)

        key = self.cache_key(program, language)
        if (cached := self._cache.get(key)) is not None:
            return cached
        if (cached := self._load_file(key)) is not None:
            self._cache[key] = cached
            return cached

        try:
            draft, _ = await self.llm.complete_json(
                self.build_messages(program, level=level, language=language), SubjectProfileDraft, role=self.role
            )
            profile, fixes = profile_from_draft(program, draft)
        except (LLMConfigError, BudgetExceededError, LLMAccountError):
            raise
        except Exception as exc:  # noqa: BLE001 - profiling must never block research
            logger.warning("subject profiling for %r failed (%s); falling back to the generic profile", program, exc)
            return table_profile(program, classified, source="fallback")

        for fix in fixes:
            logger.info("subject profile fix: %s", fix)
        logger.info(
            "subject profile %r: domain %s, review %s, physical %s, modalities %s",
            profile.subject, profile.domain, profile.review_required, profile.physical_skill,
            profile.practice_modalities,
        )
        self._cache[key] = profile
        self._save_file(key, profile)
        return profile


__all__ = [
    "CACHE_PREFIX",
    "STYLE_MODALITIES",
    "NamedBody",
    "ProfileSource",
    "SubjectProfile",
    "SubjectProfileDraft",
    "SubjectProfiler",
    "clean_hint",
    "hint_error",
    "profile_from_draft",
    "table_profile",
]
