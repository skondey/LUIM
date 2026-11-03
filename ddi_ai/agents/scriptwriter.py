"""Scriptwriter sub-agent (task 9.2; Req 5.3).

Turns one curriculum lesson into a narrated lesson script, for any subject.

1. **Research.** A :class:`ResearchRetriever` returns the research snippets
   relevant to the lesson (its concepts, scope and safety notes, sources, gap
   research notes). Until the RAG store exists (task 23) the
   :class:`LexicalResearchRetriever` ranks the course's research artifacts
   (``topic_map.json`` / ``sources.json`` / ``notes.json``) with BM25, boosting
   the lesson's own concepts. Task 23.3 swaps in a vector retriever with the
   same protocol.
2. **Draft.** One ``complete_json`` call (role ``scriptwriter``) returns a
   :class:`ScriptDraft`: concept points, demo steps, code / terminal samples,
   takeaways and narration per section with source citations (``S1``, ...).
   The draft is lenient; every field is validated when applied:

   * code and terminal samples are kept only for technical subjects
     (software / cloud / data / security, or a terminal / code sandbox lesson)
     and never for physical skills; prose never carries code fences;
   * a physical-skill lesson never gets a ``screen_capture`` demo (there is no
     real footage to record): it becomes a ``worked_example``;
   * citations must name a source of the topic map; unknown ids are dropped;
   * the script names no brand, company or presenter facts (the templates'
     brand fields stay empty; the brand kit fills them later);
   * an unusable draft falls back to a script built only from the research
     concept summaries (``draft_applied: false``);
   * **narrate-over-demo** (technical lessons, ``video.demo_ratio_target`` /
     run param ``demo_emphasis``): a planned slides / worked-example / no demo
     becomes a recorded ``screen_capture`` demo, and the draft's
     ``demo_segments`` become one screen_capture shot each (``demo_01``,
     ``demo_02``, ...; marker attrs ``demo_id`` / ``concept`` / ``keyword``)
     with their own commands and narration over the typing. When the demo
     share of the timeline is below the target, or a concept command is never
     demonstrated, one rebalance request is made (:meth:`Scriptwriter._rebalance`,
     budget-checked like :meth:`Scriptwriter.revise`). When nothing recordable
     was drafted the planned demo is kept (footage is never faked).
     Non-technical and physical-skill lessons are unchanged.
3. **Render.** The validated :class:`LessonScriptContext` goes through the
   task 9.1 templates. The section markers of the rendered markdown are the
   shot boundaries.
4. **Timeline.** Each section gets narration (missing narration is built from
   the section text) and an estimated duration: ``words / words_per_minute``
   (default 150 wpm, ``scripts.words_per_minute``), at least
   ``scripts.min_section_seconds``. Start / end seconds are added to the
   markers and the narration is written under each section.

Outputs (``courses/<slug>/scripts/<lesson_id>.md`` and ``.json``): the
markdown script and a :class:`LessonScriptDocument` with one entry per shot
(section, shot kind, start / end seconds, narration, samples, citations).

CLI::

    python -m ddi_ai.agents.scriptwriter --latest docker --lesson s01e01 [--no-save] [--json]

``--latest`` reads the newest ``research/<slug>/*/topic_map.json`` and the
course planned by the SPEC phase (``courses/<slug>/spec/course.json``, written
by ``python -m ddi_ai.orchestrator.agent --program ... --mode plan-only``);
without a saved course the deterministic curriculum engine plans one.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import math
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field, ValidationError

from ddi_ai.agents.base import SubAgent
from ddi_ai.agents.research_models import TopicMap, slugify
from ddi_ai.curriculum.engine import SCREEN_DOMAINS
from ddi_ai.llm.client import LLMClient
from ddi_ai.llm.errors import LLMConfigError, LLMError, LLMStructuredOutputError
from ddi_ai.llm.usage import estimate_cost
from ddi_ai.models.base import DomainModel, utc_now
from ddi_ai.models.course import MAX_DEMO_STEPS, Course, DemoPlan, Lesson, PracticePlan
from ddi_ai.storage.files import FileStorage
from ddi_ai.templates.lesson_scripts import (
    MAX_DEMO_SEGMENTS,
    CodeSample,
    ConceptPoint,
    DemoSegment,
    LessonScriptContext,
    LessonTemplateError,
    parse_section_markers,
    render_lesson_script,
    select_template,
    tidy_markdown,
)
from ddi_ai.visuals.demo_share import BALANCED_DEMO_RATIO, planned_demo_share
from ddi_ai.visuals.demo_share import DEFAULT_DEMO_RATIO_TARGET as _DEFAULT_DEMO_RATIO_TARGET

logger = logging.getLogger(__name__)

DEFAULT_WORDS_PER_MINUTE = 150
DEFAULT_MIN_SECTION_SECONDS = 3.0
MIN_SECTION_SECONDS_FLOOR = 0.5
DEFAULT_RETRIEVAL_K = 8
SCRIPT_DIR = "scripts"
SCHEMA_VERSION = 1

MAX_CONCEPT_POINTS = 6
MAX_SAMPLES_PER_SECTION = 6
MAX_TAKEAWAYS = 6
MAX_HOOK_WORDS = 40
MAX_PROSE_CHARS = 1200
MAX_SHORT_CHARS = 300
MAX_NARRATION_CHARS = 6000
MAX_SNIPPET_CHARS = 400

SANDBOX_MODALITIES = frozenset({"terminal_sandbox", "code_sandbox"})
TERMINAL_LANGUAGES = frozenset(
    {"bash", "sh", "shell", "console", "terminal", "zsh", "powershell", "ps", "ps1", "pwsh", "cmd", "bat"}
)
SECTION_NAMES = ("title_card", "concept", "demo", "exercise", "summary")
NARRATION_SECTIONS = frozenset(SECTION_NAMES)

# Narrate-over-demo (demo-heavy technical lessons). ``demo_heavy`` is the configured
# video.demo_ratio_target (default 0.7, Req 30.1); the value here is the default only.
DEFAULT_DEMO_RATIO_TARGET = _DEFAULT_DEMO_RATIO_TARGET
DEMO_EMPHASIS: dict[str, float] = {
    "demo_heavy": DEFAULT_DEMO_RATIO_TARGET,
    "balanced": BALANCED_DEMO_RATIO,
    "off": 0.0,
}
# Planned demo kinds a technical lesson shows as a recorded screen_capture when demo-heavy
# (animations and generated clips were chosen on purpose and are kept).
UPGRADABLE_DEMO_KINDS = frozenset({"none", "slides", "worked_example"})
DEMO_POLICY_VERSION = "narrate-over-demo/v1"
# Sections whose terminal samples must be demonstrated on camera (exercise samples are the learner's).
DEMONSTRATED_SECTIONS = frozenset({"concept"})


def demo_ratio_for(emphasis: Any, default: float = DEFAULT_DEMO_RATIO_TARGET) -> float:
    """Demo share target from the run param ``demo_emphasis``: ``demo_heavy`` (and no value) give
    ``default`` (``video.demo_ratio_target``), ``balanced`` 0.35, ``off`` 0, a number in [0, 0.95]
    that number; anything else gives ``default``. The strict run-start check that refuses an
    invalid value is :func:`ddi_ai.visuals.demo_share.validate_demo_settings` (Req 30.11)."""
    if isinstance(emphasis, str) and emphasis.strip().lower() == "demo_heavy":
        return float(default)
    if isinstance(emphasis, str) and emphasis.strip().lower() in DEMO_EMPHASIS:
        return DEMO_EMPHASIS[emphasis.strip().lower()]
    if isinstance(emphasis, (int, float)) and not isinstance(emphasis, bool) and 0 <= emphasis <= 0.95:
        return float(emphasis)
    return float(default)


def demo_policy(target: float) -> str:
    """Stamp written into technical scripts: which demo rules they were written under."""
    return f"{DEMO_POLICY_VERSION}@{target:.2f}" if target > 0 else ""

SampleKind = Literal["code", "terminal"]


class ScriptwriterError(Exception):
    """The lesson cannot be scripted (unknown lesson, nothing to teach from)."""


# ================================================================ retrieval


@dataclass(frozen=True)
class ResearchSnippet:
    """One retrievable piece of research.

    ``kind`` is ``summary``, ``concept``, ``scope_note``, ``safety_note``,
    ``source`` or ``note``. ``source_ids`` are topic-map source ids (``S1``).
    """

    id: str
    kind: str
    text: str
    source_ids: tuple[str, ...] = ()
    concept_id: str | None = None
    score: float = 0.0


@runtime_checkable
class ResearchRetriever(Protocol):
    """Retrieves research relevant to a query (lexical now, vector RAG in task 23.3)."""

    async def retrieve(
        self, query: str, *, k: int = DEFAULT_RETRIEVAL_K, concept_ids: Sequence[str] = ()
    ) -> list[ResearchSnippet]: ...


_TOKEN = re.compile(r"\w+", re.UNICODE)
_STOPWORDS = frozenset(
    "a an and are as at be by for from has have how in is it its of on or that the this to was were "
    "what when where which who why will with you your".split()
)
BM25_K1 = 1.5
BM25_B = 0.75
CONCEPT_BOOST = 5.0


def tokenize(text: str) -> list[str]:
    """Lowercase word tokens without stopwords and one-letter words (digits are kept)."""
    return [
        t for t in _TOKEN.findall(text.lower()) if t not in _STOPWORDS and (len(t) > 1 or t.isdigit())
    ]


class LexicalResearchRetriever:
    """BM25 over research snippets; snippets of the requested concepts get a fixed boost.

    Snippets of a requested concept are returned even without a lexical match.
    Ties keep the snippet order (deterministic).
    """

    def __init__(self, snippets: Sequence[ResearchSnippet]) -> None:
        self.snippets = list(snippets)
        self._tokens = [tokenize(s.text) for s in self.snippets]
        self._df: dict[str, int] = {}
        for tokens in self._tokens:
            for t in set(tokens):
                self._df[t] = self._df.get(t, 0) + 1
        lengths = [len(t) for t in self._tokens]
        self._avgdl = (sum(lengths) / len(lengths)) if lengths else 0.0

    def __len__(self) -> int:
        return len(self.snippets)

    # ------------------------------------------------------------ builders

    @classmethod
    def from_topic_map(
        cls,
        topic_map: TopicMap,
        *,
        notes: Iterable[str] = (),
        sources_doc: Sequence[Mapping[str, Any]] = (),
    ) -> LexicalResearchRetriever:
        """Snippets from a topic map plus optional ``notes.json`` lines and ``sources.json`` entries."""
        snippets: list[ResearchSnippet] = []
        if topic_map.summary.strip():
            snippets.append(ResearchSnippet("summary", "summary", topic_map.summary.strip()))
        for c in topic_map.concepts:
            if c.out_of_scope:
                continue
            text = f"{c.name} ({c.category}): {c.summary}".strip().rstrip(":")
            snippets.append(
                ResearchSnippet(f"concept:{c.id}", "concept", text, tuple(c.source_ids), concept_id=c.id)
            )
        for i, note in enumerate(topic_map.scope_notes, 1):
            if note.strip():
                snippets.append(ResearchSnippet(f"scope:{i}", "scope_note", note.strip()))
        for i, note in enumerate(topic_map.safety_notes, 1):
            if note.strip():
                snippets.append(ResearchSnippet(f"safety:{i}", "safety_note", note.strip()))
        extra = {str(e.get("id")): e for e in sources_doc if isinstance(e, Mapping)}
        for ref in topic_map.sources:
            cite = ref.citation
            parts = [cite.title]
            if cite.publisher:
                parts.append(f"({cite.publisher})")
            final_url = extra.get(ref.id, {}).get("final_url")
            parts.append(str(final_url or cite.url))
            snippets.append(ResearchSnippet(f"source:{ref.id}", "source", " ".join(parts), (ref.id,)))
        for i, note in enumerate(notes, 1):
            if str(note).strip():
                snippets.append(ResearchSnippet(f"note:{i}", "note", str(note).strip()))
        return cls(snippets)

    @classmethod
    def from_storage(cls, storage: FileStorage, slug: str) -> tuple[LexicalResearchRetriever, TopicMap, str]:
        """Index the newest ``research/<slug>/<stamp>/topic_map.json`` (+ its ``sources.json``)
        and every ``notes.json`` of the subject. Returns ``(retriever, topic_map, key)``."""
        prefix = f"research/{slugify(slug, fallback='program')}"
        keys = storage.list(prefix)
        maps = [k for k in keys if k.endswith("/topic_map.json")]
        if not maps:
            raise ScriptwriterError(
                f"no topic_map.json under {prefix!r}; run "
                f'`python -m ddi_ai.agents.researcher --program "{slug}"` first'
            )
        key = max(maps)  # timestamp directories sort chronologically
        topic_map = TopicMap.from_json(storage.read_bytes(key))
        sources_key = key.rsplit("/", 1)[0] + "/sources.json"
        sources_doc: list[Mapping[str, Any]] = []
        if sources_key in keys:
            try:
                loaded = json.loads(storage.read_bytes(sources_key))
                sources_doc = [e for e in loaded if isinstance(e, Mapping)] if isinstance(loaded, list) else []
            except ValueError:
                logger.warning("ignoring unreadable %s", sources_key)
        notes: list[str] = []
        for notes_key in (k for k in keys if k.endswith("/notes.json")):
            try:
                notes += notes_lines(json.loads(storage.read_bytes(notes_key)))
            except ValueError:
                logger.warning("ignoring unreadable %s", notes_key)
        return cls.from_topic_map(topic_map, notes=notes, sources_doc=sources_doc), topic_map, key

    # ------------------------------------------------------------ ranking

    def _bm25(self, query_terms: Sequence[str], index: int) -> float:
        tokens = self._tokens[index]
        if not tokens or not query_terms:
            return 0.0
        n = len(self.snippets)
        dl = len(tokens)
        score = 0.0
        for term in set(query_terms):
            tf = tokens.count(term)
            if not tf:
                continue
            df = self._df.get(term, 0)
            idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
            norm = tf + BM25_K1 * (1 - BM25_B + BM25_B * dl / (self._avgdl or 1.0))
            score += idf * tf * (BM25_K1 + 1) / norm
        return score

    def rank(self, query: str, *, concept_ids: Sequence[str] = ()) -> list[ResearchSnippet]:
        """Snippets with a positive score, best first.

        The requested concepts rank above everything else: their boost is the
        best lexical score plus :data:`CONCEPT_BOOST`.
        """
        terms = tokenize(query)
        wanted = set(concept_ids)
        lexical = [self._bm25(terms, i) for i in range(len(self.snippets))]
        boost = max(lexical, default=0.0) + CONCEPT_BOOST
        scored: list[tuple[float, int]] = []
        for i, snippet in enumerate(self.snippets):
            score = lexical[i]
            if snippet.concept_id is not None and snippet.concept_id in wanted:
                score += boost
            if score > 0:
                scored.append((score, i))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [_with_score(self.snippets[i], round(score, 6)) for score, i in scored]

    async def retrieve(
        self, query: str, *, k: int = DEFAULT_RETRIEVAL_K, concept_ids: Sequence[str] = ()
    ) -> list[ResearchSnippet]:
        return self.rank(query, concept_ids=concept_ids)[: max(0, k)]


def _with_score(snippet: ResearchSnippet, score: float) -> ResearchSnippet:
    return ResearchSnippet(snippet.id, snippet.kind, snippet.text, snippet.source_ids, snippet.concept_id, score)


def notes_lines(doc: Any) -> list[str]:
    """Searchable lines from a gap-research ``notes.json``: warnings and uncovered topics."""
    if not isinstance(doc, Mapping):
        return []
    lines = [str(w) for w in doc.get("warnings") or [] if str(w).strip()]
    lines += [f"not covered by sources: {name}" for name in doc.get("failed") or [] if str(name).strip()]
    return lines


# ================================================================ LLM draft
# Lenient on purpose: every value is checked when applied, so one bad field
# costs one item, not the whole draft.


class SampleDraft(BaseModel):
    code: str = ""
    language: str = ""
    caption: str | None = None


class ConceptPointDraft(BaseModel):
    heading: str = ""
    explanation: str = ""
    example: str | None = None
    code: SampleDraft | None = None
    citations: list[str] = Field(default_factory=list)


class NarrationDraft(BaseModel):
    section: str
    narration: str = ""
    citations: list[str] = Field(default_factory=list)


class DemoSegmentDraft(BaseModel):
    """One narrate-over-demo shot: the concept it introduces, the commands typed, the narration over them."""

    concept: str = ""
    keyword: str | None = None
    steps: list[str] = Field(default_factory=list)
    samples: list[SampleDraft] = Field(default_factory=list)
    narration: str = ""
    citations: list[str] = Field(default_factory=list)


class ScriptDraft(BaseModel):
    """What the model returns for one lesson."""

    hook: str | None = None
    concepts: list[ConceptPointDraft] = Field(default_factory=list)
    demo_steps: list[str] = Field(default_factory=list)
    demo_samples: list[SampleDraft] = Field(default_factory=list)
    demo_segments: list[DemoSegmentDraft] = Field(default_factory=list)
    exercise_samples: list[SampleDraft] = Field(default_factory=list)
    takeaways: list[str] = Field(default_factory=list)
    narration: list[NarrationDraft] = Field(default_factory=list)


# ================================================================ output


class ScriptSample(DomainModel):
    kind: SampleKind
    language: str = ""
    code: str
    caption: str | None = None
    commands: list[str] = Field(default_factory=list)  # terminal samples: one command per entry


class ScriptCitation(DomainModel):
    id: str = Field(pattern=r"^S[1-9][0-9]*$")
    title: str
    url: str


class ScriptSection(DomainModel):
    """One shot: a template section with its narration and estimated timing."""

    id: str  # shot_01, shot_02, ...
    section: str
    shot: str
    attrs: dict[str, str] = Field(default_factory=dict)  # every marker attribute
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(ge=0)
    narration: str
    word_count: int = Field(ge=0)
    samples: list[ScriptSample] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)

    @property
    def duration_seconds(self) -> float:
        return round(self.end_seconds - self.start_seconds, 1)


class LessonScriptDocument(DomainModel):
    """``courses/<slug>/scripts/<lesson_id>.json``."""

    schema_version: int = SCHEMA_VERSION
    course_slug: str
    course_title: str
    lesson_id: str
    lesson_title: str
    lesson_type: str
    template: str
    domain: str
    technical: bool
    physical_skill: bool
    words_per_minute: float
    planned_seconds: int
    estimated_seconds: float
    sections: list[ScriptSection]
    citations: list[ScriptCitation] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    draft_applied: bool = True
    prompt_version: str = "v1"
    lesson_fingerprint: str = ""
    generated_at: str = Field(default_factory=lambda: utc_now().isoformat())
    # Incremented by Scriptwriter.revise() each time flagged shots are rewritten
    # (documents written before revisions existed load as 0).
    revision: int = Field(default=0, ge=0)
    # Narrate-over-demo: share of the estimated duration in screen_capture shots, the target
    # it was written for (None: not a demo-heavy lesson) and the policy stamp (force_scripts).
    demo_ratio: float = Field(default=0.0, ge=0, le=1)
    demo_ratio_target: float | None = None
    # Planned Demo_Share of a Hands_On (technical) lesson to 2 dp (Req 30.2); None for other
    # lessons, which have no Demo_Share target (Req 30.8).
    planned_demo_share: float | None = Field(default=None, ge=0, le=1)
    demo_policy: str = ""
    demo_revised: bool = False  # one extra LLM call rebalanced talk toward demo


def demo_ratio(sections: Sequence[ScriptSection]) -> float:
    """Share of the timeline spent in ``screen_capture`` shots (0 when there is no timeline)."""
    total = sum(max(0.0, s.end_seconds - s.start_seconds) for s in sections)
    if total <= 0:
        return 0.0
    demo = sum(max(0.0, s.end_seconds - s.start_seconds) for s in sections if s.shot == "screen_capture")
    return round(min(1.0, demo / total), 4)


def demo_issues(document: LessonScriptDocument, target: float, *, expect_demo: bool = False) -> list[str]:
    """Why a technical lesson is not demo-heavy enough (empty: fine or not applicable).

    * the screen_capture share is below ``target``;
    * a command introduced by a concept shot is never typed in a screen_capture shot
      (every command / tool / feature is demonstrated while it is talked about);
    * ``expect_demo`` and there is no screen_capture shot with commands at all.
    """
    if target <= 0 or not document.technical or document.physical_skill:
        return []
    demos = [s for s in document.sections if s.shot == "screen_capture"]
    demonstrated = {c for s in demos for sample in s.samples for c in sample.commands}
    if not demonstrated:
        return ["the lesson has no recorded demo commands; add demo_segments with real commands"] if expect_demo else []
    issues: list[str] = []
    ratio = demo_ratio(document.sections)
    if ratio + 1e-9 < target:
        issues.append(f"demo shots are {ratio:.0%} of the lesson; at least {target:.0%} is required")
    for s in document.sections:
        if s.section not in DEMONSTRATED_SECTIONS:
            continue
        for sample in s.samples:
            for command in sample.commands:
                if command not in demonstrated:
                    issues.append(
                        f"command `{command}` is introduced in the {s.section} shot but never demonstrated "
                        "in a screen_capture shot"
                    )
    return list(dict.fromkeys(issues))


@dataclass
class LessonScript:
    """A generated script: markdown + JSON document, with what it cost."""

    markdown: str
    document: LessonScriptDocument
    cost_usd: Decimal = Decimal("0")
    tokens: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def lesson_id(self) -> str:
        return self.document.lesson_id

    def keys(self) -> tuple[str, str]:
        return script_keys(self.document.course_slug, self.document.lesson_id)

    def save(self, storage: FileStorage) -> list[str]:
        return save_script_files(storage, self.document.course_slug, self.lesson_id, self.markdown, self.document)


def script_prefix(course_slug: str) -> str:
    return f"courses/{course_slug}/{SCRIPT_DIR}"


def script_keys(course_slug: str, lesson_id: str) -> tuple[str, str]:
    """``(markdown key, json key)`` for a lesson script."""
    prefix = script_prefix(course_slug)
    return f"{prefix}/{lesson_id}.md", f"{prefix}/{lesson_id}.json"


def save_script_files(
    storage: FileStorage,
    course_slug: str,
    lesson_id: str,
    markdown: str,
    document: LessonScriptDocument | Mapping[str, Any],
) -> list[str]:
    md_key, json_key = script_keys(course_slug, lesson_id)
    doc = document.to_dict() if isinstance(document, LessonScriptDocument) else dict(document)
    return [
        storage.save(md_key, markdown.encode("utf-8")),
        storage.save(json_key, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")),
    ]


# ================================================================ timeline


def word_count(text: str) -> int:
    return len(text.split())


def estimate_seconds(text: str, words_per_minute: float = DEFAULT_WORDS_PER_MINUTE) -> float:
    """Spoken duration of ``text`` at ``words_per_minute``."""
    if words_per_minute <= 0:
        raise ValueError("words_per_minute must be positive")
    return word_count(text) * 60.0 / words_per_minute


def build_timeline(
    narrations: Sequence[str],
    words_per_minute: float = DEFAULT_WORDS_PER_MINUTE,
    min_section_seconds: float = DEFAULT_MIN_SECTION_SECONDS,
) -> list[tuple[float, float]]:
    """``(start, end)`` seconds per section, contiguous from 0, rounded to 0.1 s.

    Each section lasts ``max(min_section_seconds, words / wpm)``. Boundaries are
    rounded from the cumulative sum, so ``end[i] == start[i + 1]`` exactly.
    """
    # >= 0.5 s keeps every rounded section strictly longer than zero.
    if min_section_seconds < MIN_SECTION_SECONDS_FLOOR:
        raise ValueError(f"min_section_seconds must be at least {MIN_SECTION_SECONDS_FLOOR}")
    bounds = [0.0]
    for text in narrations:
        bounds.append(bounds[-1] + max(min_section_seconds, estimate_seconds(text, words_per_minute)))
    rounded = [round(b, 1) for b in bounds]
    return list(zip(rounded[:-1], rounded[1:]))


def clock(seconds: float) -> str:
    """``m:ss`` for a timestamp."""
    total = int(round(seconds))
    return f"{total // 60}:{total % 60:02d}"


# ================================================================ helpers

_FENCED = re.compile(r"(`{3,}|~{3,})[\s\S]*?(?:\1|$)")
_MARKUP = re.compile(r"<!--|-->")
_HEADING = re.compile(r"(^|\s)#{1,6}\s")
_LANGUAGE = re.compile(r"[^A-Za-z0-9_+#.-]")
_SOURCE_ID = re.compile(r"^S[1-9][0-9]*$")


def prose(text: str | None, limit: int = MAX_PROSE_CHARS) -> str | None:
    """One-line prose: no code fences, no HTML comments / markers, collapsed whitespace."""
    if text is None:
        return None
    text = _FENCED.sub(" ", str(text))
    text = _MARKUP.sub(" ", text)
    text = _HEADING.sub(r"\1", text)
    text = " ".join(text.split())
    return text[:limit].rstrip() or None


def _words(text: str, n: int) -> str:
    return " ".join(text.split()[:n])


def _minify(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def is_technical(topic_map: TopicMap, lesson: Lesson) -> bool:
    """Code / terminal samples are allowed: a screen domain or a sandbox lesson, never a physical skill."""
    if topic_map.physical_skill:
        return False
    if topic_map.domain in SCREEN_DOMAINS:
        return True
    return lesson.practice is not None and lesson.practice.modality in SANDBOX_MODALITIES


def lesson_concept_ids(lesson: Lesson, topic_map: TopicMap) -> list[str]:
    """Concepts a lesson teaches, from its ``lo-<concept-id>`` outcome ids (engine convention)."""
    known = {c.id for c in topic_map.concepts}
    found: list[str] = []
    for outcome_id in lesson.learning_outcome_ids:
        if not outcome_id.startswith("lo-"):
            continue
        candidate = outcome_id[3:]
        if candidate not in known and "-" in candidate:
            base, _, suffix = candidate.rpartition("-")
            candidate = base if suffix.isdigit() else candidate
        if candidate not in known:  # outcome ids are cut at 64 characters
            matches = [k for k in known if k.startswith(candidate)]
            candidate = matches[0] if len(matches) == 1 else candidate
        if candidate in known and candidate not in found:
            found.append(candidate)
    return found


def safe_demo(lesson: Lesson, topic_map: TopicMap, warnings: list[str]) -> DemoPlan:
    """The lesson's demo, without screen capture for physical skills (no real footage)."""
    demo = lesson.demo
    if topic_map.physical_skill and demo.kind == "screen_capture":
        warnings.append(
            f"{lesson.id}: screen_capture demo replaced by worked_example (physical skill, no real footage)"
        )
        return DemoPlan(kind="worked_example", rationale=demo.rationale, steps=list(demo.steps))
    return demo


def expected_sections(demo: DemoPlan, practice: PracticePlan | None, physical_skill: bool) -> list[str]:
    """Sections the templates render for this lesson (same rules as the 9.1 templates)."""
    sections = ["title_card", "concept"]
    if demo.kind != "none":
        sections.append("demo")
    modality = practice.modality if practice is not None else "none"
    note = practice.physical_practice_note if practice is not None else None
    if modality != "none" or (note and note.strip()) or physical_skill:
        sections.append("exercise")
    sections.append("summary")
    return sections


def _sample(draft: SampleDraft, warnings: list[str], where: str) -> CodeSample | None:
    language = _LANGUAGE.sub("", (draft.language or "").strip().lower())[:32]
    try:
        return CodeSample(code=draft.code, language=language, caption=prose(draft.caption, MAX_SHORT_CHARS))
    except ValidationError:
        warnings.append(f"invalid code sample in {where} dropped")
        return None


def _draft_prose(draft: ScriptDraft) -> list[str | None]:
    """Every free-text field of a draft (hook, explanations, examples, steps, takeaways, narration)."""
    texts: list[str | None] = [draft.hook]
    for point in draft.concepts:
        texts += [point.heading, point.explanation, point.example]
    texts += list(draft.demo_steps) + list(draft.takeaways)
    texts += [item.narration for item in draft.narration]
    return texts


def _samples(
    drafts: Sequence[SampleDraft], allowed: bool, warnings: list[str], where: str
) -> list[CodeSample]:
    drafts = [d for d in drafts if (d.code or "").strip()]
    if not drafts:
        return []
    if not allowed:
        warnings.append(f"{len(drafts)} code sample(s) dropped from {where}: not a technical subject")
        return []
    out = [s for d in drafts[:MAX_SAMPLES_PER_SECTION] if (s := _sample(d, warnings, where)) is not None]
    if len(drafts) > MAX_SAMPLES_PER_SECTION:
        warnings.append(f"{where}: only the first {MAX_SAMPLES_PER_SECTION} code samples kept")
    return out


def script_sample(sample: CodeSample) -> ScriptSample:
    kind: SampleKind = "terminal" if sample.language.lower() in TERMINAL_LANGUAGES else "code"
    commands: list[str] = []
    if kind == "terminal":
        for line in sample.code.splitlines():
            line = line.strip()
            if line.startswith("$ "):
                line = line[2:].strip()
            if line and not line.startswith("#"):
                commands.append(line)
    return ScriptSample(
        kind=kind, language=sample.language, code=sample.code, caption=sample.caption, commands=commands
    )


def lesson_fingerprint(course: Course, lesson: Lesson, topic_map: TopicMap, prompt_version: str) -> str:
    """Changes when the lesson, the course title, the research or the prompt changes."""
    payload = _minify(
        {
            "lesson": lesson.model_dump(mode="json"),
            "course_title": course.title,
            "research": topic_map.created_at.isoformat(),
            "prompt_version": prompt_version,
        }
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


# ================================================================ revision
# Rewrites only the shots the QA accuracy review flagged (see Scriptwriter.revise).

# Accuracy-review issue kinds (ddi_ai.qa.accuracy.ISSUE_KINDS; not imported: that module imports this one).
REVISABLE_KINDS = frozenset({"factual_error", "unsupported_claim", "outdated", "unsafe_advice"})
REVISION_LENGTH_TOLERANCE = 0.2  # rewritten narration stays within +-20 % of the original word count
MAX_REVISION_SNIPPETS = 16
# AccuracyReviewer message format: '<kind>: "<quote>" - <explanation>'
_FINDING_MESSAGE = re.compile(r'^\s*(?P<kind>[a-z_]+):\s*"(?P<quote>.*)"\s*-\s*(?P<explanation>.*)$', re.S)


class ShotRevisionDraft(BaseModel):
    shot_id: str = ""
    narration: str = ""
    on_screen_text: str | None = None


class RevisionDraft(BaseModel):
    """What the model returns for a revision request."""

    shots: list[ShotRevisionDraft] = Field(default_factory=list)


@dataclass(frozen=True)
class ShotIssue:
    """One accuracy finding attached to a shot."""

    kind: str
    quote: str
    explanation: str
    severity: str = "minor"


@dataclass(frozen=True)
class ShotRevision:
    """One rewritten shot."""

    shot_id: str
    narration_before: str
    narration_after: str
    on_screen_text: str | None = None
    issues: tuple[ShotIssue, ...] = ()


@dataclass
class RevisionResult:
    """Outcome of :meth:`Scriptwriter.revise`.

    ``document`` is a new object (the input is never mutated). ``kept_original``
    maps flagged shot ids that were not rewritten to the reason. ``reason`` is
    set when no LLM call was made or its reply was unusable: ``no_findings``,
    ``budget`` or ``invalid_json``.
    """

    document: LessonScriptDocument
    revisions: list[ShotRevision] = field(default_factory=list)
    kept_original: dict[str, str] = field(default_factory=dict)
    cost_usd: Decimal = Decimal("0")
    tokens: int = 0
    reason: str | None = None

    @property
    def revised_shot_ids(self) -> list[str]:
        return [r.shot_id for r in self.revisions]

    @property
    def changed(self) -> bool:
        return bool(self.revisions)


def parse_finding(finding: Any) -> tuple[str, str, ShotIssue] | None:
    """``(lesson_id, shot ref, issue)`` from an accuracy :class:`~ddi_ai.qa.findings.Finding`.

    ``finding.item`` is ``<lesson_id>/<shot id or section>``; ``finding.message``
    is ``<kind>: "<quote>" - <explanation>``. Anything else returns None.
    """
    item = str(getattr(finding, "item", "") or "")
    lesson_id, sep, ref = item.partition("/")
    if not sep or not ref.strip():
        return None
    match = _FINDING_MESSAGE.match(str(getattr(finding, "message", "") or ""))
    if match is None or match["kind"] not in REVISABLE_KINDS:
        return None
    issue = ShotIssue(
        kind=match["kind"],
        quote=match["quote"].strip(),
        explanation=match["explanation"].strip(),
        severity=str(getattr(finding, "severity", "minor")),
    )
    return lesson_id, ref.strip(), issue


def group_findings(document: LessonScriptDocument, findings: Iterable[Any]) -> dict[str, list[ShotIssue]]:
    """Issues per shot id of ``document`` (in shot order). A section name maps to its shots."""
    by_ref: dict[str, list[str]] = {}
    for s in document.sections:
        by_ref.setdefault(s.id, []).append(s.id)
        by_ref.setdefault(s.section, []).append(s.id)
    grouped: dict[str, list[ShotIssue]] = {}
    for finding in findings:
        parsed = parse_finding(finding)
        if parsed is None or parsed[0] != document.lesson_id:
            continue
        for shot_id in by_ref.get(parsed[1], []):
            if parsed[2] not in grouped.setdefault(shot_id, []):
                grouped[shot_id].append(parsed[2])
    order = [s.id for s in document.sections]
    return {sid: grouped[sid] for sid in order if sid in grouped}


def word_bounds(original: str, tolerance: float = REVISION_LENGTH_TOLERANCE) -> tuple[int, int]:
    """Allowed ``(min, max)`` word count for a rewrite of ``original``."""
    n = word_count(original)
    return max(1, math.floor(n * (1 - tolerance))), max(1, math.ceil(n * (1 + tolerance)))


def _snippet_line(snippet: ResearchSnippet | str) -> dict[str, Any]:
    if isinstance(snippet, ResearchSnippet):
        return {"sources": list(snippet.source_ids), "text": snippet.text[:MAX_SNIPPET_CHARS]}
    return {"sources": [], "text": str(snippet)[:MAX_SNIPPET_CHARS]}


# ================================================================ agent


@dataclass
class _Prepared:
    lesson: Lesson
    concept_ids: list[str]
    snippets: list[ResearchSnippet]
    technical: bool
    demo: DemoPlan
    sections: list[str]
    warnings: list[str]
    demo_heavy: bool = False  # narrate-over-demo segments are required
    planned_demo: DemoPlan | None = None  # the curriculum's demo when it was upgraded to screen_capture


class Scriptwriter(SubAgent):
    name = "scriptwriter"
    role = "scriptwriter"

    def __init__(
        self,
        llm: LLMClient,
        retriever: ResearchRetriever | None = None,
        *,
        prompt_version: str = "v1",
        words_per_minute: float | None = None,
        min_section_seconds: float | None = None,
        retrieval_k: int | None = None,
        demo_ratio_target: float | None = None,
    ) -> None:
        super().__init__(llm, prompt_version=prompt_version)
        self.retriever = retriever
        video = getattr(getattr(llm, "_config", None), "video", None)
        if demo_ratio_target is None:
            configured = getattr(video, "demo_ratio_target", None)
            demo_ratio_target = configured if isinstance(configured, (int, float)) else None
        self.demo_ratio_target = float(
            DEFAULT_DEMO_RATIO_TARGET if demo_ratio_target is None else demo_ratio_target
        )
        if not 0 <= self.demo_ratio_target <= 0.95:
            raise ValueError("demo_ratio_target must be between 0 and 0.95")
        scripts = getattr(getattr(llm, "_config", None), "scripts", None)
        self.words_per_minute = float(
            words_per_minute or getattr(scripts, "words_per_minute", None) or DEFAULT_WORDS_PER_MINUTE
        )
        self.min_section_seconds = float(
            min_section_seconds or getattr(scripts, "min_section_seconds", None) or DEFAULT_MIN_SECTION_SECONDS
        )
        self.retrieval_k = int(retrieval_k or getattr(scripts, "retrieval_k", None) or DEFAULT_RETRIEVAL_K)
        if self.words_per_minute <= 0:
            raise ValueError("words_per_minute must be positive")

    # ------------------------------------------------------------ public

    async def write(self, course: Course, lesson_id: str, topic_map: TopicMap) -> LessonScript:
        """Script one lesson (see module docstring).

        Raises:
            ScriptwriterError: unknown lesson id, or nothing to teach from.
            LLMConfigError / BudgetExceededError / LLMError: from the LLM client
                (an unusable structured reply falls back to research summaries).
        """
        usage = self.llm.usage
        cost_before = Decimal(str(usage.cost_usd))
        tokens_before = int(usage.total_tokens)

        prepared = await self.prepare(course, lesson_id, topic_map)
        draft_applied = True
        try:
            draft, _ = await self.llm.complete_json(
                self.build_messages(course, topic_map, prepared), ScriptDraft, role=self.role
            )
        except LLMStructuredOutputError as exc:
            prepared.warnings.append(f"script draft unusable, script built from research summaries only: {exc}")
            draft, draft_applied = ScriptDraft(), False

        base_warnings = list(prepared.warnings)
        markdown, document = self.assemble(course, topic_map, prepared, draft, draft_applied=draft_applied)
        if draft_applied and prepared.demo_heavy:
            issues = demo_issues(document, self.demo_ratio_target, expect_demo=True)
            if issues:
                markdown, document = await self._rebalance(
                    course, topic_map, prepared, draft, markdown, document, issues, base_warnings
                )
        return LessonScript(
            markdown=markdown,
            document=document,
            cost_usd=Decimal(str(usage.cost_usd)) - cost_before,
            tokens=int(usage.total_tokens) - tokens_before,
            warnings=list(document.warnings),
        )

    # ------------------------------------------------------------- steps

    async def prepare(self, course: Course, lesson_id: str, topic_map: TopicMap) -> _Prepared:
        lesson = course.lesson(lesson_id)
        if lesson is None:
            raise ScriptwriterError(f"course {course.slug!r} has no lesson {lesson_id!r}")
        warnings: list[str] = []
        concept_ids = lesson_concept_ids(lesson, topic_map)
        concept_text = " ".join(
            f"{topic_map.concept(cid).name} {topic_map.concept(cid).summary}" for cid in concept_ids
        )
        query = " ".join(
            filter(None, [lesson.title, lesson.summary or "", concept_text, " ".join(lesson.demo.steps)])
        )
        retriever = self.retriever or LexicalResearchRetriever.from_topic_map(topic_map)
        snippets = await retriever.retrieve(query, k=self.retrieval_k, concept_ids=concept_ids)
        if not snippets and not concept_ids:
            warnings.append(f"{lesson.id}: no research matched this lesson; the script stays general")
        demo = safe_demo(lesson, topic_map, warnings)
        technical = is_technical(topic_map, lesson)
        target = self.demo_ratio_target
        planned: DemoPlan | None = None
        if technical and target > 0 and demo.kind in UPGRADABLE_DEMO_KINDS:
            # Demo-heavy: what the lesson talks about is shown in a real recorded session.
            planned = demo
            demo = DemoPlan(
                kind="screen_capture",
                rationale=f"demo-heavy technical lesson (at least {target:.0%} narrate-over-demo)",
                steps=list(demo.steps),
                requires_sandbox_execution=True,
            )
            warnings.append(
                f"{lesson.id}: planned {planned.kind} demo shown as recorded screen_capture shots "
                f"(demo-heavy, target {target:.0%})"
            )
        return _Prepared(
            lesson=lesson,
            concept_ids=concept_ids,
            snippets=list(snippets),
            technical=technical,
            demo=demo,
            sections=expected_sections(demo, lesson.practice, topic_map.physical_skill),
            warnings=warnings,
            demo_heavy=technical and target > 0 and demo.kind == "screen_capture",
            planned_demo=planned,
        )

    def build_messages(self, course: Course, topic_map: TopicMap, prepared: _Prepared) -> list[dict[str, Any]]:
        lesson = prepared.lesson
        outcomes = {o.id: o.description for o in course.learning_outcomes}
        titles = {x.id: x.title for x in course.lessons}
        practice = lesson.practice
        lesson_info = {
            "id": lesson.id,
            "title": lesson.title,
            "type": lesson.type,
            "minutes": lesson.duration_minutes,
            "summary": lesson.summary,
            "objectives": [outcomes[i] for i in lesson.learning_outcome_ids if i in outcomes],
            "prerequisites": [titles.get(p, p) for p in lesson.prerequisites],
            "demo": {"kind": prepared.demo.kind, "steps": list(prepared.demo.steps)},
            "practice": (
                {"modality": practice.modality, "task": practice.task} if practice is not None else None
            ),
        }
        research = [
            {"kind": s.kind, "sources": list(s.source_ids), "text": s.text[:MAX_SNIPPET_CHARS]}
            for s in prepared.snippets
        ]
        sources = [
            {"id": s.id, "title": s.citation.title, "url": s.citation.url} for s in topic_map.sources
        ]
        flags = {
            "technical": prepared.technical,
            "physical_skill": topic_map.physical_skill,
            "review_required": topic_map.review_required,
            "review_reason": topic_map.review_reason,
        }
        if prepared.technical:
            code_rule = (
                "ALLOWED. Add code or terminal samples where they teach the lesson. Use only commands, "
                "flags and syntax supported by the research; mark terminal samples with language \"bash\" "
                "(or the real shell)."
            )
        else:
            code_rule = (
                "NOT ALLOWED. This is not a technical subject: leave every code field and sample list empty "
                "and never write code, commands or code fences."
            )
        target_words = int(lesson.duration_minutes * self.words_per_minute)
        sections = list(prepared.sections)
        if prepared.demo_heavy:
            demo_words = math.ceil(self.demo_ratio_target * target_words)
            sections = [("demo segments (demo_01, demo_02, ...)" if s == "demo" else s) for s in sections]
            demo_rule = (
                f"NARRATE-OVER-DEMO. This is a demo-heavy technical lesson: at least "
                f"{self.demo_ratio_target:.0%} of the spoken words (about {demo_words} of {target_words}) go into "
                '"demo_segments", spoken WHILE the commands run on screen in a real recorded terminal. Every command, '
                "tool or feature the lesson introduces gets its own segment, in teaching order (2-"
                f"{MAX_DEMO_SEGMENTS} segments). Each segment: "
                '{"concept": the idea / feature it introduces, "keyword": 1-3 words shown beside the terminal, '
                '"steps": what the viewer sees, "samples": [{"code": "$ <command>", "language": "bash"}] '
                '(1-4 commands), "narration": spoken text that says what is typed and why, then what to look for in '
                'the output, "citations"}. All segments run in order in ONE fresh sandbox, so later segments may use '
                "what earlier ones created. The output is recorded later: describe what to look for, never quote "
                'exact output, IDs or numbers you have not seen. Keep the "concept" narration a short overview with '
                'no command walkthroughs, leave "demo_samples" empty and write no narration for the section "demo" '
                "(each segment carries its own)."
            )
        else:
            demo_rule = 'None for this lesson: leave "demo_segments" empty.'
        messages = self.new_conversation()
        messages.append(
            {
                "role": "user",
                "content": self.prompt(
                    "write",
                    subject=topic_map.resolved_name,
                    domain=topic_map.domain,
                    course_title=course.title,
                    flags=_minify(flags),
                    safety_notes=_minify(list(topic_map.safety_notes)),
                    lesson=_minify(lesson_info),
                    sections=", ".join(sections),
                    target_words=target_words,
                    words_per_minute=int(self.words_per_minute),
                    code_rule=code_rule,
                    demo_rule=demo_rule,
                    research=_minify(research),
                    sources=_minify(sources),
                ),
            }
        )
        return messages

    def assemble(
        self,
        course: Course,
        topic_map: TopicMap,
        prepared: _Prepared,
        draft: ScriptDraft,
        *,
        draft_applied: bool = True,
    ) -> tuple[str, LessonScriptDocument]:
        """Validate the draft, render the template, add narration and timestamps."""
        lesson = prepared.lesson
        warnings = prepared.warnings
        known_sources = {s.id for s in topic_map.sources}
        cited: dict[str, list[str]] = {name: [] for name in SECTION_NAMES}

        def cite(section: str, ids: Iterable[str]) -> None:
            bucket = cited.setdefault(section, [])
            for raw in ids:
                sid = str(raw).strip().strip("[]").upper()
                if not _SOURCE_ID.match(sid) or sid not in known_sources:
                    warnings.append(f"unknown citation {raw!r} in {section} dropped")
                    continue
                if sid not in bucket:
                    bucket.append(sid)

        # Prose never carries code fences (prose() strips them); for a non-technical
        # lesson the model was told not to write code at all, so say it was removed.
        if not prepared.technical:
            fenced = sum(1 for text in _draft_prose(draft) if text and _FENCED.search(text))
            if fenced:
                warnings.append(f"code removed from {fenced} prose field(s): not a technical subject")

        # -- concept points
        concepts: list[ConceptPoint] = []
        concept_samples: list[CodeSample] = []
        for point in draft.concepts[:MAX_CONCEPT_POINTS]:
            heading, explanation = prose(point.heading, MAX_SHORT_CHARS), prose(point.explanation)
            if not heading or not explanation:
                warnings.append("concept point without heading or explanation dropped")
                continue
            code = _samples([point.code] if point.code else [], prepared.technical, warnings, "concept")
            concepts.append(
                ConceptPoint(
                    heading=heading,
                    explanation=explanation,
                    example=prose(point.example),
                    code=code[0] if code else None,
                )
            )
            concept_samples += code
            cite("concept", point.citations)
        if not concepts:
            concepts = self._research_concepts(lesson, topic_map, prepared.concept_ids)
            if draft_applied:
                warnings.append("no usable concept points in the draft; using research concept summaries")

        # -- demo, exercise, takeaways
        demo = prepared.demo
        steps = [s for s in (prose(x, MAX_SHORT_CHARS) for x in draft.demo_steps) if s][:MAX_DEMO_STEPS]
        if steps and demo.kind != "none":
            demo = demo.model_copy(update={"steps": steps})
        demo_samples = (
            _samples(draft.demo_samples, prepared.technical, warnings, "demo") if demo.kind != "none" else []
        )

        # -- narrate-over-demo segments (one screen_capture shot each)
        segments: list[DemoSegment] = []
        segment_narration: list[str] = []
        if prepared.demo_heavy and demo.kind == "screen_capture":
            for n, seg in enumerate(draft.demo_segments, 1):
                where = f"demo segment {n}"
                if len(segments) >= MAX_DEMO_SEGMENTS:
                    warnings.append(f"only the first {MAX_DEMO_SEGMENTS} demo segments kept")
                    break
                seg_samples = _samples(seg.samples, True, warnings, where)
                heading = prose(seg.concept, MAX_SHORT_CHARS) or prose(seg.keyword, MAX_SHORT_CHARS)
                if not heading or not any(script_sample(s).commands for s in seg_samples):
                    warnings.append(f"{where} dropped: it needs a concept and at least one terminal command")
                    continue
                seg_steps = [s for s in (prose(x, MAX_SHORT_CHARS) for x in seg.steps) if s][:MAX_DEMO_STEPS]
                segments.append(
                    DemoSegment(
                        heading=heading, keyword=prose(seg.keyword, 60), steps=seg_steps, samples=seg_samples
                    )
                )
                segment_narration.append(prose(seg.narration, MAX_NARRATION_CHARS) or "")
                cite(f"demo_{len(segments):02d}", seg.citations)
            if segments and demo_samples:
                shown = {c for s in segments for sample in s.samples for c in script_sample(sample).commands}
                lost = [c for s in demo_samples for c in script_sample(s).commands if c not in shown]
                if lost:
                    warnings.append(f"demo_samples ignored (demo segments carry the commands): {lost}")
                demo_samples = []
        if (
            prepared.planned_demo is not None
            and not segments
            and not any(script_sample(s).commands for s in demo_samples)
        ):
            # Nothing recordable was drafted: keep the curriculum's planned demo (never fake footage).
            demo = prepared.planned_demo.model_copy(update={"steps": list(demo.steps)})
            demo_samples = demo_samples if demo.kind != "none" else []
            warnings.append(f"no demo commands drafted; kept the planned {demo.kind} demo")
        exercise_samples = _samples(draft.exercise_samples, prepared.technical, warnings, "exercise")
        takeaways = [t for t in (prose(x, MAX_SHORT_CHARS) for x in draft.takeaways) if t][:MAX_TAKEAWAYS]
        hook = prose(draft.hook)
        hook = _words(hook, MAX_HOOK_WORDS) if hook else lesson.summary

        lessons = course.lessons
        index = next(i for i, x in enumerate(lessons) if x.id == lesson.id)
        titles = {x.id: x.title for x in lessons}
        try:
            ctx = LessonScriptContext.from_lesson(
                lesson,
                course_title=course.title,
                concepts=concepts,
                outcomes=course.learning_outcomes,
                physical_skill=topic_map.physical_skill,
                hook=hook,
                demo=demo,
                demo_samples=demo_samples,
                demo_segments=segments,
                exercise_samples=exercise_samples,
                takeaways=takeaways,
                prerequisites=[f"{titles.get(p, p)} ({p})" if p in titles else p for p in lesson.prerequisites],
                next_lesson_title=lessons[index + 1].title if index + 1 < len(lessons) else None,
            )
            markdown = render_lesson_script(ctx)
        except LessonTemplateError as exc:
            raise ScriptwriterError(f"{lesson.id}: script could not be rendered: {exc}") from exc

        # -- narration per rendered section
        drafted: dict[str, list[str]] = {}
        for item in draft.narration:
            section = item.section.strip().lower()
            text = prose(item.narration, MAX_NARRATION_CHARS)
            if section not in NARRATION_SECTIONS:
                warnings.append(f"narration for unknown section {item.section!r} ignored")
                continue
            if text:
                drafted.setdefault(section, []).append(text)
            cite(section, item.citations)

        markers = parse_section_markers(markdown)
        rendered = [m.section for m in markers]
        for section in drafted:
            if section not in rendered:
                warnings.append(f"narration for section {section!r} ignored: the lesson has no such section")
        if segments and drafted.get("demo"):
            warnings.append("narration for section 'demo' ignored: each demo segment has its own narration")

        def segment_index(marker: Any) -> int | None:
            demo_id = str(marker.attrs.get("demo_id") or "")
            if not segments or not demo_id.startswith("demo_") or not demo_id[5:].isdigit():
                return None
            pos = int(demo_id[5:]) - 1
            return pos if 0 <= pos < len(segments) else None

        narrations: list[str] = []
        for marker in markers:
            seg_i = segment_index(marker)
            if seg_i is not None:
                text = segment_narration[seg_i]
                if not text:
                    seg = segments[seg_i]
                    text = prose(" ".join([f"{seg.heading}.", *seg.steps]), MAX_NARRATION_CHARS) or seg.heading
                    if draft_applied:
                        warnings.append(f"no narration for demo segment {seg_i + 1}; built from its steps")
                narrations.append(text)
                continue
            text = " ".join(drafted.get(marker.section, []))
            if not text:
                text = self._fallback_narration(marker.section, ctx)
                if draft_applied:
                    warnings.append(f"no narration for {marker.section}; built from the section text")
            narrations.append(text)

        # The concept section rests on the lesson's research when the model cited nothing.
        if not cited["concept"]:
            for cid in prepared.concept_ids:
                for sid in topic_map.concept(cid).source_ids:
                    if sid in known_sources and sid not in cited["concept"]:
                        cited["concept"].append(sid)

        timeline = build_timeline(narrations, self.words_per_minute, self.min_section_seconds)
        samples_by_section = {"concept": concept_samples, "demo": demo_samples, "exercise": exercise_samples}

        def marker_samples(marker: Any) -> list[CodeSample]:
            seg_i = segment_index(marker)
            if seg_i is not None:
                return list(segments[seg_i].samples)
            return samples_by_section.get(marker.section, [])

        def marker_citations(marker: Any) -> list[str]:
            seg_i = segment_index(marker)
            key = f"demo_{seg_i + 1:02d}" if seg_i is not None else marker.section
            return list(cited.get(key, []))

        sections = [
            ScriptSection(
                id=f"shot_{i:02d}",
                section=marker.section,
                shot=marker.shot,
                attrs=dict(marker.attrs),
                start_seconds=start,
                end_seconds=end,
                narration=text,
                word_count=word_count(text),
                samples=[script_sample(s) for s in marker_samples(marker)],
                citations=marker_citations(marker),
            )
            for i, (marker, text, (start, end)) in enumerate(zip(markers, narrations, timeline), 1)
        ]
        markdown = annotate_markdown(markdown, sections)

        used = [sid for s in sections for sid in s.citations]
        by_id = {s.id: s for s in topic_map.sources}
        citations = [
            ScriptCitation(id=sid, title=by_id[sid].citation.title, url=by_id[sid].citation.url)
            for sid in dict.fromkeys(used)
        ]
        if citations:
            markdown = tidy_markdown(
                markdown
                + "\n## Sources\n\n"
                + "\n".join(f"- [{c.id}] {c.title} <{c.url}>" for c in citations)
                + "\n"
            )
        estimated = timeline[-1][1] if timeline else 0.0
        planned = lesson.duration_minutes * 60
        if estimated < planned * 0.5 or estimated > planned * 1.5:
            warnings.append(
                f"estimated narration {clock(estimated)} differs from the planned {lesson.duration_minutes} min"
            )
        document = LessonScriptDocument(
            course_slug=course.slug,
            course_title=course.title,
            lesson_id=lesson.id,
            lesson_title=lesson.title,
            lesson_type=lesson.type,
            template=select_template(ctx),
            domain=topic_map.domain,
            technical=prepared.technical,
            physical_skill=topic_map.physical_skill,
            words_per_minute=self.words_per_minute,
            planned_seconds=planned,
            estimated_seconds=estimated,
            sections=sections,
            citations=citations,
            warnings=list(dict.fromkeys(warnings)),
            draft_applied=draft_applied,
            prompt_version=self.prompt_version,
            lesson_fingerprint=lesson_fingerprint(course, lesson, topic_map, self.prompt_version),
            demo_ratio=demo_ratio(sections),
            demo_ratio_target=self.demo_ratio_target if prepared.demo_heavy else None,
            planned_demo_share=planned_demo_share(sections) if prepared.technical else None,
            demo_policy=demo_policy(self.demo_ratio_target) if prepared.technical else "",
        )
        return markdown, document

    async def _rebalance(
        self,
        course: Course,
        topic_map: TopicMap,
        prepared: _Prepared,
        draft: ScriptDraft,
        markdown: str,
        document: LessonScriptDocument,
        issues: Sequence[str],
        base_warnings: Sequence[str],
    ) -> tuple[str, LessonScriptDocument]:
        """One revision request when a demo-heavy lesson talks more than it demonstrates.

        Same pattern as :meth:`revise`: the call is skipped when its worst-case
        estimate exceeds what the budget has left, an unusable reply keeps the
        first script, and the rewrite is only kept when it is closer to the target.
        Never more than one extra call per lesson.
        """
        target = self.demo_ratio_target

        def with_notes(doc: LessonScriptDocument, notes: Sequence[str], **update: Any) -> LessonScriptDocument:
            return doc.model_copy(update={"warnings": list(dict.fromkeys([*doc.warnings, *notes])), **update})

        messages = self.build_messages(course, topic_map, prepared)
        messages.append({"role": "assistant", "content": draft.model_dump_json(exclude_defaults=True)})
        target_words = int(prepared.lesson.duration_minutes * self.words_per_minute)
        messages.append(
            {
                "role": "user",
                "content": self.prompt(
                    "rebalance",
                    issues="\n".join(f"- {i}" for i in issues),
                    ratio=f"{document.demo_ratio:.0%}",
                    target=f"{target:.0%}",
                    demo_words=math.ceil(target * target_words),
                    target_words=target_words,
                ),
            }
        )
        estimate = self.estimate_call_cost(messages, ScriptDraft)
        remaining = self.llm.usage.remaining_usd
        if remaining is not None and estimate > Decimal(str(remaining)):
            logger.info("%s: demo rebalance skipped, estimated $%.5f over budget", document.lesson_id, estimate)
            return markdown, with_notes(document, [f"{i} (revision skipped: budget)" for i in issues])
        try:
            new_draft, _ = await self.llm.complete_json(messages, ScriptDraft, role=self.role)
        except LLMStructuredOutputError as exc:
            logger.warning("%s: demo rebalance reply unusable, first script kept: %s", document.lesson_id, exc)
            return markdown, with_notes(document, [f"{i} (revision reply unusable)" for i in issues])

        prepared.warnings[:] = list(base_warnings)
        new_markdown, new_document = self.assemble(course, topic_map, prepared, new_draft)
        left = demo_issues(new_document, target, expect_demo=True)
        if new_document.demo_ratio + 1e-9 < document.demo_ratio and len(left) >= len(issues):
            return markdown, with_notes(
                document, [f"{i} (one revision tried; it was not closer to the target)" for i in issues],
                demo_revised=True,
            )
        return new_markdown, with_notes(new_document, [f"{i} (after one revision)" for i in left], demo_revised=True)

    # ---------------------------------------------------------- fallbacks

    @staticmethod
    def _research_concepts(lesson: Lesson, topic_map: TopicMap, concept_ids: Sequence[str]) -> list[ConceptPoint]:
        """Concept points taken only from the research (no new facts)."""
        points = []
        for cid in concept_ids:
            c = topic_map.concept(cid)
            points.append(ConceptPoint(heading=c.name, explanation=prose(c.summary) or f"{c.name}."))
        if not points:
            text = prose(lesson.summary)
            if not text:
                raise ScriptwriterError(f"{lesson.id}: no concept points and no research to build them from")
            points.append(ConceptPoint(heading=lesson.title, explanation=text))
        return points

    @staticmethod
    def _fallback_narration(section: str, ctx: LessonScriptContext) -> str:
        if section == "title_card":
            parts = [f"{ctx.lesson_title}."]
            if ctx.hook:
                parts.append(ctx.hook)
        elif section == "concept":
            parts = [f"{p.heading}. {p.explanation}" for p in ctx.concepts]
        elif section == "demo":
            parts = [ctx.demo_guidance, *ctx.demo.steps]
        elif section == "exercise":
            parts = [ctx.practice_guidance]
            if ctx.practice is not None and ctx.practice.task:
                parts.append(ctx.practice.task)
            if ctx.supervised_practice_note:
                parts.append(ctx.supervised_practice_note)
        else:
            parts = list(ctx.takeaways) or [p.heading for p in ctx.concepts]
            if ctx.next_lesson_title:
                parts.append(f"Next: {ctx.next_lesson_title}.")
        return prose(" ".join(p for p in parts if p), MAX_NARRATION_CHARS) or ctx.lesson_title

    # ----------------------------------------------------------- revision

    async def revise(
        self,
        document: LessonScriptDocument,
        findings: Sequence[Any],
        research_snippets: Sequence[ResearchSnippet | str] = (),
        *,
        max_cost_usd: Decimal | float | str | None = None,
    ) -> RevisionResult:
        """Rewrite only the shots flagged by the QA accuracy review.

        ``findings`` are accuracy :class:`~ddi_ai.qa.findings.Finding` items
        (``item`` = ``<lesson_id>/<shot id>``, ``message`` = ``<kind>: "<quote>" - <why>``);
        findings of other lessons or without a shot are ignored. One LLM call
        receives the flagged shots, their issues, the research snippets and the
        document's citations. Each returned shot is validated (known flagged id,
        non-empty narration, word count within +-20 %, no code unless the original
        had code in a technical lesson); a failing or missing shot keeps its text
        and is listed in ``kept_original``. Commands, shot ids, ordering, timing
        and unflagged shots never change. ``revision`` is incremented when at
        least one shot was rewritten.

        If ``max_cost_usd`` (or the run budget) is below the pre-call estimate
        no call is made and the document is returned unchanged (``reason="budget"``).

        Raises:
            LLMConfigError / BudgetExceededError / LLMError: from the LLM client
                (an unusable structured reply keeps every shot: ``reason="invalid_json"``).
        """
        flagged = group_findings(document, findings)
        if not flagged:
            return RevisionResult(document=document.model_copy(deep=True), reason="no_findings")

        messages = self.build_revision_messages(document, flagged, research_snippets)
        estimate = self.estimate_call_cost(messages, RevisionDraft)
        remaining = self.llm.usage.remaining_usd
        limits = [Decimal(str(x)) for x in (max_cost_usd, remaining) if x is not None]
        if any(estimate > limit for limit in limits):
            logger.info("%s: revision skipped, estimated $%.5f over budget", document.lesson_id, estimate)
            return RevisionResult(
                document=document.model_copy(deep=True),
                kept_original={sid: "budget" for sid in flagged},
                reason="budget",
            )

        usage = self.llm.usage
        cost_before = Decimal(str(usage.cost_usd))
        tokens_before = int(usage.total_tokens)
        try:
            draft, _ = await self.llm.complete_json(messages, RevisionDraft, role=self.role)
        except LLMStructuredOutputError as exc:
            logger.warning("%s: revision reply unusable, shots kept: %s", document.lesson_id, exc)
            draft, reason = None, "invalid_json"
        else:
            reason = None

        revisions: list[ShotRevision] = []
        kept: dict[str, str] = {}
        if draft is None:
            kept = {sid: "invalid_json" for sid in flagged}
        else:
            revisions, kept = self._apply_revision_draft(document, flagged, draft)

        result_doc = self._revised_document(document, revisions)
        return RevisionResult(
            document=result_doc,
            revisions=revisions,
            kept_original=kept,
            cost_usd=Decimal(str(usage.cost_usd)) - cost_before,
            tokens=int(usage.total_tokens) - tokens_before,
            reason=reason,
        )

    def estimate_call_cost(self, messages: Sequence[Mapping[str, Any]], schema: type[BaseModel]) -> Decimal:
        """Worst-case cost of one ``complete_json`` call (the client's own pre-call budget estimate)."""
        llm = self.llm
        resolved = llm.resolve_route(self.role)
        helpers = llm._helpers()
        # complete_json adds the JSON Schema as a system instruction.
        msgs = [*messages, {"role": "system", "content": json.dumps(schema.model_json_schema())}]
        prompt_tokens = llm._count_prompt_tokens(resolved.litellm_model, msgs, helpers)
        cost, _ = estimate_cost(
            resolved.litellm_model, prompt_tokens, int(resolved.max_tokens),
            litellm_module=helpers, pricing=getattr(llm, "_pricing", None),
        )
        return Decimal(str(cost))

    def build_revision_messages(
        self,
        document: LessonScriptDocument,
        flagged: Mapping[str, Sequence[ShotIssue]],
        research_snippets: Sequence[ResearchSnippet | str],
    ) -> list[dict[str, Any]]:
        by_id = {s.id: s for s in document.sections}
        shots = []
        for sid, issues in flagged.items():
            section = by_id[sid]
            lo, hi = word_bounds(section.narration)
            shots.append(
                {
                    "shot_id": sid,
                    "section": section.section,
                    "narration": section.narration,
                    "words": section.word_count,
                    "min_words": lo,
                    "max_words": hi,
                    "commands": [c for sample in section.samples for c in sample.commands],
                    "code": [sample.code for sample in section.samples if sample.kind == "code"],
                    "issues": [
                        {"kind": i.kind, "quote": i.quote, "explanation": i.explanation} for i in issues
                    ],
                }
            )
        research = [_snippet_line(s) for s in list(research_snippets)[:MAX_REVISION_SNIPPETS]]
        sources = [{"id": c.id, "title": c.title, "url": c.url} for c in document.citations]
        if document.technical:
            code_rule = (
                "Narration is spoken text: do not put code blocks in it unless the original narration had them. "
                "You may name the shot's commands exactly as given."
            )
        else:
            code_rule = "NOT ALLOWED. Not a technical subject: never write code, commands or code fences."
        messages = self.new_conversation()
        messages.append(
            {
                "role": "user",
                "content": self.prompt(
                    "revise",
                    course_title=document.course_title,
                    lesson_id=document.lesson_id,
                    lesson_title=document.lesson_title,
                    code_rule=code_rule,
                    shots=_minify(shots),
                    research=_minify(research) if research else "(no research snippets)",
                    sources=_minify(sources) if sources else "(none)",
                ),
            }
        )
        return messages

    @staticmethod
    def _apply_revision_draft(
        document: LessonScriptDocument,
        flagged: Mapping[str, Sequence[ShotIssue]],
        draft: RevisionDraft,
    ) -> tuple[list[ShotRevision], dict[str, str]]:
        by_id = {s.id: s for s in document.sections}
        accepted: dict[str, ShotRevision] = {}
        kept: dict[str, str] = {}
        for item in draft.shots:
            sid = item.shot_id.strip()
            if sid not in flagged:
                logger.info("%s: revision for unflagged/unknown shot %r ignored", document.lesson_id, item.shot_id)
                continue
            if sid in accepted or sid in kept:
                continue  # first entry per shot wins
            original = by_id[sid].narration
            allow_code = document.technical and bool(_FENCED.search(original))
            text = " ".join(item.narration.split()) if allow_code else prose(item.narration, MAX_NARRATION_CHARS)
            if not text:
                kept[sid] = "empty narration"
                continue
            lo, hi = word_bounds(original)
            n = word_count(text)
            if not lo <= n <= hi:
                kept[sid] = f"length {n} words outside {lo}-{hi}"
                continue
            accepted[sid] = ShotRevision(
                shot_id=sid,
                narration_before=original,
                narration_after=text,
                on_screen_text=prose(item.on_screen_text, MAX_SHORT_CHARS),
                issues=tuple(flagged[sid]),
            )
        for sid in flagged:
            if sid not in accepted and sid not in kept:
                kept[sid] = "missing from reply"
        order = [s.id for s in document.sections]
        return [accepted[sid] for sid in order if sid in accepted], kept

    @staticmethod
    def _revised_document(document: LessonScriptDocument, revisions: Sequence[ShotRevision]) -> LessonScriptDocument:
        """A validated copy with the rewritten narration (timing, samples, ids untouched)."""
        if not revisions:
            return document.model_copy(deep=True)
        new_text = {r.shot_id: r.narration_after for r in revisions}
        data = document.model_dump(mode="json")
        for section in data["sections"]:
            if section["id"] in new_text:
                section["narration"] = new_text[section["id"]]
                section["word_count"] = word_count(new_text[section["id"]])
        data["revision"] = document.revision + 1
        return LessonScriptDocument.model_validate(data)


# ================================================================ markdown


def annotate_markdown(markdown: str, sections: Sequence[ScriptSection]) -> str:
    """Add ``start`` / ``end`` to every section marker and the narration under each section."""
    lines = markdown.splitlines()
    markers = parse_section_markers(markdown)
    if len(markers) != len(sections):  # pragma: no cover - sections are built from these markers
        raise ScriptwriterError("section markers changed while annotating the script")
    for i in range(len(markers) - 1, -1, -1):
        marker, section = markers[i], sections[i]
        end_line = markers[i + 1].line if i + 1 < len(markers) else len(lines)
        block = [
            "",
            f"**Narration** [{clock(section.start_seconds)} - {clock(section.end_seconds)}]",
            "",
            f"> {section.narration}",
            "",
        ]
        lines[end_line:end_line] = block
        line = lines[marker.line].rstrip()
        if line.endswith("-->"):
            lines[marker.line] = (
                line[:-3].rstrip()
                + f" | start: {section.start_seconds:.1f} | end: {section.end_seconds:.1f} -->"
            )
    return tidy_markdown("\n".join(lines))


def revise_markdown(markdown: str, revisions: Sequence[ShotRevision]) -> tuple[str, list[str]]:
    """Swap each revised shot's ``> narration`` line (written by :func:`annotate_markdown`).

    Returns ``(markdown, shot ids whose narration line was not found)``; those
    shots keep their old text in the markdown (the JSON document is authoritative).
    """
    lines = markdown.splitlines()
    missing: list[str] = []
    start = 0
    for rev in revisions:
        old = f"> {rev.narration_before}"
        index = next((i for i in range(start, len(lines)) if lines[i].rstrip() == old), None)
        if index is None:
            index = next((i for i in range(len(lines)) if lines[i].rstrip() == old), None)
        if index is None:
            missing.append(rev.shot_id)
            continue
        lines[index] = f"> {rev.narration_after}"
        start = index + 1
    text = "\n".join(lines)
    return (text + "\n" if markdown.endswith("\n") else text), missing


# ================================================================ CLI


def _course_slug_candidates(slug: str, topic_map: TopicMap) -> list[str]:
    from ddi_ai.curriculum.engine import _course_slug

    return list(dict.fromkeys([_course_slug(slug), _course_slug(topic_map.resolved_name)]))


def load_course(storage: FileStorage, slug: str, topic_map: TopicMap) -> tuple[Course, str]:
    """The SPEC phase's ``courses/<slug>/spec/course.json``, else an engine baseline."""
    from ddi_ai.spec.documents import spec_prefix

    for course_slug in _course_slug_candidates(slug, topic_map):
        key = f"{spec_prefix(course_slug)}/course.json"
        if storage.exists(key):
            return Course.from_json(storage.read_bytes(key)), key
    from ddi_ai.curriculum.engine import CurriculumEngine

    plan = CurriculumEngine().generate_curriculum(topic_map)
    return plan.course, "curriculum engine baseline (no saved course.json)"


def _render(script: LessonScript, course_source: str, research_key: str, saved: Sequence[str]) -> str:
    doc = script.document
    out = [
        f"{doc.lesson_id} {doc.lesson_title}  ({doc.lesson_type}, template {doc.template}, "
        f"{'technical' if doc.technical else 'non-technical'}{', physical skill' if doc.physical_skill else ''})",
        f"course: {course_source}",
        f"research: {research_key}",
        f"estimated {clock(doc.estimated_seconds)} at {doc.words_per_minute:g} wpm "
        f"(planned {doc.planned_seconds // 60} min)",
        f"demo share {doc.demo_ratio:.0%}"
        + (f" (target {doc.demo_ratio_target:.0%})" if doc.demo_ratio_target is not None else ""),
        "",
    ]
    for s in doc.sections:
        extra = f", {len(s.samples)} sample(s)" if s.samples else ""
        cites = f" [{', '.join(s.citations)}]" if s.citations else ""
        out.append(
            f"  {s.id} {clock(s.start_seconds):>5}-{clock(s.end_seconds):<5} {s.section:<10} {s.shot:<15}"
            f" {s.word_count} words{extra}{cites}"
        )
    if doc.warnings:
        out += ["", "Warnings:"] + [f"  - {w}" for w in doc.warnings]
    if saved:
        out += ["", "Saved:"] + [f"  {k}" for k in saved]
    out.append(f"\nCost: ${script.cost_usd:.4f}  tokens: {script.tokens}")
    return "\n".join(out)


async def _run(args: argparse.Namespace) -> tuple[LessonScript, str, str, list[str]]:
    from ddi_ai.config.loader import load_config
    from ddi_ai.storage.files import get_storage

    storage = get_storage()
    retriever, topic_map, research_key = LexicalResearchRetriever.from_storage(storage, args.latest)
    course, course_source = load_course(storage, args.latest, topic_map)
    llm = LLMClient(load_config(args.profile))
    writer = Scriptwriter(llm, retriever, words_per_minute=args.wpm)
    script = await writer.write(course, args.lesson, topic_map)
    saved = [] if args.no_save else script.save(storage)
    return script, course_source, research_key, saved


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write one lesson script (research + LLM + templates).")
    parser.add_argument("--latest", metavar="SLUG", required=True, help="newest research/<slug>/*/topic_map.json")
    parser.add_argument("--lesson", required=True, help="lesson id, e.g. s01e01")
    parser.add_argument("--profile", choices=["dev", "test", "prod"], default=None)
    parser.add_argument("--wpm", type=float, default=None, help="narration words per minute (default: config)")
    parser.add_argument("--no-save", action="store_true", help="do not write courses/<slug>/scripts/*")
    parser.add_argument("--json", action="store_true", help="print the script JSON")
    parser.add_argument("--markdown", action="store_true", help="print the script markdown")
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    if args.wpm is not None and args.wpm <= 0:
        print("error: --wpm must be positive", file=sys.stderr)
        return 2

    from ddi_ai.curriculum.engine import CurriculumError

    try:
        script, course_source, research_key, saved = asyncio.run(_run(args))
    except LLMConfigError as exc:
        print(f"LLM configuration error: {exc}", file=sys.stderr)
        return 2
    except (ScriptwriterError, CurriculumError, ValidationError, OSError, LLMError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(script.document.to_json())
    elif args.markdown:
        print(script.markdown)
    else:
        print(_render(script, course_source, research_key, saved))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "DEFAULT_DEMO_RATIO_TARGET",
    "DEFAULT_WORDS_PER_MINUTE",
    "DEMO_EMPHASIS",
    "ConceptPointDraft",
    "DemoSegmentDraft",
    "demo_issues",
    "demo_policy",
    "demo_ratio",
    "demo_ratio_for",
    "LessonScript",
    "LessonScriptDocument",
    "LexicalResearchRetriever",
    "NarrationDraft",
    "ResearchRetriever",
    "ResearchSnippet",
    "RevisionDraft",
    "RevisionResult",
    "SampleDraft",
    "ShotIssue",
    "ShotRevision",
    "ShotRevisionDraft",
    "ScriptCitation",
    "ScriptDraft",
    "ScriptSample",
    "ScriptSection",
    "Scriptwriter",
    "ScriptwriterError",
    "annotate_markdown",
    "build_timeline",
    "clock",
    "estimate_seconds",
    "expected_sections",
    "group_findings",
    "is_technical",
    "lesson_concept_ids",
    "load_course",
    "notes_lines",
    "parse_finding",
    "prose",
    "revise_markdown",
    "save_script_files",
    "script_keys",
    "script_prefix",
    "tokenize",
    "word_bounds",
]
