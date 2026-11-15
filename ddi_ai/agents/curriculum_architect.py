"""Curriculum Architect sub-agent (task 7.2; Req 3.1, 5.2, 13, 16).

The deterministic :class:`~ddi_ai.curriculum.engine.CurriculumEngine` owns the
structure of a course (lesson ids, concept assignment, order, prerequisites).
The architect asks the LLM, in one fresh conversation, for *edits* on top of
that baseline and applies them in code with validation:

1. **Baseline.** ``engine.generate_curriculum(topic_map, constraints)``. A map
   too small for a course raises :class:`ArchitectError` (research deeper).
2. **Draft.** One ``complete_json`` call returning :class:`ArchitectDraft`:
   season/lesson wording, lesson type and duration, a per-lesson ``demo`` and
   ``practice`` decision, coverage ``gaps`` and non-skill ``issues``. If the
   model output is unusable the baseline is returned with a warning.
3. **Drops** (``issues``): a lesson is dropped by re-running the engine with its
   concept excluded, and only when the concept has a single lesson and the
   course keeps exactly one lesson fewer (no padding by extra splitting).
4. **Edits**, per lesson, with these decision rules:

   * unknown lesson / season ids are ignored (warning);
   * concept ids, order and prerequisites are never changed;
   * ``practical`` follows ``type`` (hands-on / demo / lab);
   * ``screen_capture`` is kept only when the lesson practices in a
     terminal/code sandbox or the subject is software/cloud/data/security, else
     it becomes ``worked_example``; it always requires sandbox execution;
   * an install / setup lesson for the course's tool (:func:`is_install_lesson`) on a
     sandbox-capable subject becomes ``screen_capture`` with ``sandbox_kind: install``:
     the real install is recorded in a clean Linux sandbox (never for physical skills);
     a rationale like "installers cannot be run in a sandbox" is replaced;
   * ``generated_video`` stays a suggestion: the lesson gets ``animation``
     unless ``video.generative_enabled`` is configured and true;
   * physical-skill subjects only get physical-safe online practice
     (simulation / scenario_chat / document_task / quiz_only) and every
     practical lesson carries a ``physical_practice_note``;
   * duration edits are ignored when a total-hours target is set;
   * each lesson is re-validated through :class:`~ddi_ai.models.course.Lesson`
     (e.g. a practical lesson must have hands-on practice); an invalid edit is
     reverted for that lesson and recorded as a warning.

   The course is rebuilt through :class:`~ddi_ai.models.course.Course`, so an
   invalid course is never returned.
5. **Season titles.** When drops re-partition the seasons, one small ``cheap``
   call (prompt ``season_titles.md``) names the final seasons (title <= 8 words,
   short_title <= 6, summary <= 40), validated per season. Every season without a
   model title gets a deterministic title from its lesson concept categories:
   a category spread over several seasons gets "I"/"II" instead of "(Part N)",
   at most two categories are joined with " and " (three or more: "<first> and
   more"). Titles are kept unique per course.
6. **Gaps.** With a ``research_more`` callback the gap names are researched and,
   if a richer topic map comes back, steps 1-5 run once more. Remaining gaps go
   into ``plan.notes`` as ``coverage gap: <name> (<why>)``. The CLI wires
   :class:`~ddi_ai.agents.gap_research.GapResearcher` (``--no-research-gaps`` to skip).

CLI::

    python -m ddi_ai.agents.curriculum_architect --latest docker --hours 10 [--no-research-gaps]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, get_args

from pydantic import BaseModel, Field, ValidationError, field_validator

from ddi_ai.agents.base import SubAgent
from ddi_ai.agents.research_models import TopicMap
from ddi_ai.curriculum.engine import (
    CODE_DOMAINS,
    CODE_MODALITIES,
    FALLBACK_HANDS_ON_MODALITY,
    PHYSICAL_PRACTICE_NOTE,
    PHYSICAL_SAFE_MODALITIES,
    PRACTICAL_TYPES,
    SCREEN_DOMAINS,
    CurriculumConstraints,
    CurriculumEngine,
    CurriculumError,
    CurriculumPlan,
)
from ddi_ai.llm.client import LLMClient
from ddi_ai.llm.errors import (
    BudgetExceededError,
    LLMAccountError,
    LLMConfigError,
    LLMError,
    LLMStructuredOutputError,
)
from ddi_ai.models.course import (
    MAX_DEMO_STEPS,
    MAX_LESSON_MINUTES,
    MAX_THUMBNAIL_TITLE_WORDS,
    MIN_LESSON_MINUTES,
    Course,
    Lesson,
    LessonType,
    Season,
)
from ddi_ai.models.practice import DEMO_KINDS, PRACTICE_MODALITIES

logger = logging.getLogger(__name__)

LESSON_TYPES: tuple[str, ...] = get_args(LessonType)
MAX_SUMMARY_WORDS = 30
MAX_TITLE_CHARS = 120
MAX_TEXT_CHARS = 600
MAX_CONCEPT_SUMMARY_CHARS = 200
REVIEW_WARNING = "requires qualified human review"
RETITLE_ROLE = "cheap"
MAX_SEASON_TITLE_WORDS = 8
MAX_SEASON_SUMMARY_WORDS = 40
UNREACHABLE_NOTE = "not reachable"
_ROMAN = ("I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII")

ResearchMore = Callable[[list[str]], Awaitable[TopicMap | None]]


class ArchitectError(Exception):
    """The topic map cannot be turned into a curriculum."""


# ------------------------------------------------------- LLM-facing draft
# Lenient on purpose (strings, not literals): values are checked when applied,
# so one bad field costs one edit, not the whole draft.


class DemoDraft(BaseModel):
    kind: str = "none"
    rationale: str = ""
    steps: list[str] = Field(default_factory=list)


class PracticeDraft(BaseModel):
    modality: str = "quiz_only"
    rationale: str = ""
    task: str | None = None
    auto_validatable: bool = False
    validator_hint: str | None = None
    rubric: list[str] = Field(default_factory=list)
    physical_practice_note: str | None = None


class LessonEdit(BaseModel):
    id: str
    title: str | None = None
    short_title: str | None = None
    summary: str | None = None
    type: str | None = None
    duration_minutes: int | None = None
    demo: DemoDraft | None = None
    practice: PracticeDraft | None = None


class SeasonEdit(BaseModel):
    number: int
    title: str | None = None
    short_title: str | None = None
    summary: str | None = None


class GapDraft(BaseModel):
    name: str
    why: str = ""
    season: int | None = None


class IssueDraft(BaseModel):
    lesson_id: str
    action: str = "drop"  # "drop" | "merge"
    reason: str = ""
    merge_into: str | None = None

    @field_validator("action", mode="before")
    @classmethod
    def _lower(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value


class ArchitectDraft(BaseModel):
    """What the model returns: edits on top of the baseline, never a whole course."""

    seasons: list[SeasonEdit] = Field(default_factory=list)
    lessons: list[LessonEdit] = Field(default_factory=list)
    gaps: list[GapDraft] = Field(default_factory=list)
    issues: list[IssueDraft] = Field(default_factory=list)


class SeasonTitlesDraft(BaseModel):
    """Reply of the small follow-up call that names re-partitioned seasons."""

    seasons: list[SeasonEdit] = Field(default_factory=list)


# ---------------------------------------------------------------- result


@dataclass
class ArchitectResult:
    plan: CurriculumPlan
    changes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    cost_usd: Decimal = Decimal("0")
    tokens: int = 0
    gaps: list[GapDraft] = field(default_factory=list)  # unresolved coverage gaps
    draft_applied: bool = False  # False -> the plan is the engine baseline


@dataclass
class _Round:
    plan: CurriculumPlan
    changes: list[str]
    warnings: list[str]
    gaps: list[GapDraft]
    draft_applied: bool


# --------------------------------------------------------------- helpers


def _words(text: str, n: int) -> str:
    return " ".join(text.split()[:n])


def _clean(text: str | None, limit: int = MAX_TEXT_CHARS) -> str | None:
    if text is None:
        return None
    text = " ".join(text.split())
    return text[:limit].rstrip() or None


def _lesson_concepts(plan: CurriculumPlan) -> dict[str, tuple[str, int]]:
    """lesson id -> (concept id, part index)."""
    return {
        lesson_id: (cid, k)
        for cid, ids in plan.concept_to_lessons.items()
        for k, lesson_id in enumerate(ids)
    }


def _flags(topic_map: TopicMap, generative: bool) -> dict[str, Any]:
    return {
        "review_required": bool(getattr(topic_map, "review_required", False)),
        "review_reason": getattr(topic_map, "review_reason", None),
        "physical_skill": bool(getattr(topic_map, "physical_skill", False)),
        "safety_notes": list(getattr(topic_map, "safety_notes", None) or []),
        "practice_style": getattr(topic_map, "practice_style", None),
        "generative_video_enabled": generative,
    }


def _minify(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _roman(n: int) -> str:
    return _ROMAN[n - 1] if 1 <= n <= len(_ROMAN) else str(n)


def refine_modalities(modalities: Sequence[str], domain: str, *, practical: bool) -> list[str]:
    """Drop code and terminal modalities for a domain outside ``CODE_DOMAINS`` (Requirement 5.4).

    A practical lesson left with no modality gets ``FALLBACK_HANDS_ON_MODALITY``.
    """
    if domain in CODE_DOMAINS:
        return list(modalities)
    kept = [m for m in modalities if m not in CODE_MODALITIES]
    if not kept and practical:
        return [FALLBACK_HANDS_ON_MODALITY]
    return kept


def _season_categories(topic_map: TopicMap, plan: CurriculumPlan) -> dict[int, list[str]]:
    """season number -> the categories of its lessons' concepts, in lesson order.

    A concept counts under its *effective* category, as in the engine: the latest
    of its own category and its prerequisites' effective categories.
    """
    index = {name: i for i, name in enumerate(topic_map.categories)}
    in_course = set(plan.concept_to_lessons)
    effective: dict[str, int] = {}
    for concept in topic_map.ordered_concepts():
        if concept.id not in in_course:
            continue
        eff = index.get(concept.category, 0)
        for p in concept.prerequisites:
            if p in effective:
                eff = max(eff, effective[p])
        effective[concept.id] = eff
    concept_of = _lesson_concepts(plan)
    out: dict[int, list[str]] = {}
    for season in plan.course.seasons:
        cats: list[str] = []
        for lesson in season.lessons:
            cid = concept_of.get(lesson.id, (None, 0))[0]
            if cid in effective:
                name = topic_map.categories[effective[cid]]
                if name not in cats:
                    cats.append(name)
        out[season.number] = cats
    return out


def deterministic_season_titles(topic_map: TopicMap, plan: CurriculumPlan) -> dict[int, tuple[str, str]]:
    """season number -> (title, short_title) built from lesson concept categories.

    A category spread over several seasons gets a roman numeral ("Building
    images II") instead of "(Part 2)"; at most two categories are joined with
    " and ", three or more become "<first> and more".
    """
    groups = _season_categories(topic_map, plan)
    seasons_of: dict[str, list[int]] = {}
    for number, cats in groups.items():
        for cat in cats:
            seasons_of.setdefault(cat, []).append(number)

    out: dict[int, tuple[str, str]] = {}
    for season in plan.course.seasons:
        cats = groups.get(season.number) or []
        if not cats:
            out[season.number] = (season.title, season.short_title or _words(season.title, MAX_THUMBNAIL_TITLE_WORDS))
            continue
        labels = [
            f"{cat} {_roman(seasons_of[cat].index(season.number) + 1)}" if len(seasons_of[cat]) > 1 else cat
            for cat in cats
        ]
        if len(labels) == 1:
            title = labels[0]
        elif len(labels) == 2:
            title = f"{labels[0]} and {labels[1]}"
        else:
            title = f"{labels[0]} and more"
        if len(title.split()) <= MAX_THUMBNAIL_TITLE_WORDS:
            short = title
        elif len(labels) > 1 and len(f"{labels[0]} and more".split()) <= MAX_THUMBNAIL_TITLE_WORDS:
            short = f"{labels[0]} and more"
        else:
            short = _words(labels[0], MAX_THUMBNAIL_TITLE_WORDS)
        out[season.number] = (title[:MAX_TITLE_CHARS].rstrip(), short)
    return out


def _retitled(season: Season, fields: dict[str, Any]) -> Season:
    """``season`` with new title fields; an engine-style project title follows the new title."""
    data = season.model_dump()
    project = data.get("project")
    if "title" in fields and isinstance(project, dict):
        if project.get("title") == f"Season {season.number} project: {season.title}":
            project["title"] = f"Season {season.number} project: {fields['title']}"
    return Season.model_validate({**data, **fields})


def _with_seasons(plan: CurriculumPlan, seasons: list[Season]) -> CurriculumPlan:
    course = plan.course
    if seasons == list(course.seasons):
        return plan
    new_course = Course.model_validate({**course.model_dump(), "seasons": [s.model_dump() for s in seasons]})
    return plan.model_copy(update={"course": new_course})


def _unique(value: str, used: set[str], number: int, max_words: int | None = None) -> str:
    """``value`` if unused (case-insensitive), else a variant with the season number."""
    if value.lower() not in used:
        return value
    base = _words(value, max_words - 2) if max_words else value
    candidate = f"{base} (Season {number})" if not max_words else f"{base} Season {number}"
    return candidate


# ------------------------------------------------------- install lessons

INSTALL_RATIONALE = (
    "the install is recorded for real in a clean Linux sandbox where the tool is not preinstalled; "
    "steps that cannot be recorded (e.g. desktop installers on Windows or macOS) are marked 'not recorded'"
)
_INSTALL_WORD = re.compile(r"\b(install|installs|installing|installation|installer)\b", re.I)
_SETUP_WORD = re.compile(r"\b(set(?:ting)?\s+up|setup)\b", re.I)
_DESKTOP_OS = re.compile(r"\b(windows|macos|mac\s*os|os\s*x|mac)\b", re.I)
_LINUX_OS = re.compile(r"\b(linux|ubuntu|debian|fedora|centos|rhel|alpine)\b", re.I)
# Rationales that exclude a sandbox recording ("installers ... cannot be run in a sandbox").
_NO_SANDBOX_RATIONALE = re.compile(r"\b(cannot|can't|can not|not)\b[^.;]*\bsandbox\b", re.I)


def _mentions(text: str, names: Sequence[str]) -> bool:
    return any(re.search(rf"\b{re.escape(n.strip())}\b", text, re.I) for n in names if n and n.strip())


def is_install_lesson(title: str, steps: Sequence[str], *, summary: str = "", tools: Sequence[str] = ()) -> bool:
    """An install / setup lesson for the course's own tool that a Linux sandbox can record.

    Conservative on purpose: the title installs the tool ("Installing Docker") or sets it up
    ("Setting up Docker"), or a step installs it by name. A lesson about desktop installers
    only (Windows / macOS, no Linux) is not one: those steps cannot be recorded in a sandbox.
    """
    title = title or ""
    by_title = bool(_INSTALL_WORD.search(title) or _SETUP_WORD.search(title)) and _mentions(title, tools)
    by_step = any(_INSTALL_WORD.search(s) and _mentions(s, tools) for s in steps)
    if not (by_title or by_step):
        return False
    text = " ".join([title, summary, *steps])
    return not (_DESKTOP_OS.search(text) and not _LINUX_OS.search(text))


# ----------------------------------------------------------------- agent


class CurriculumArchitect(SubAgent):
    name = "curriculum_architect"
    role = "architect"

    def __init__(
        self,
        llm: LLMClient,
        engine: CurriculumEngine | None = None,
        *,
        prompt_version: str = "v1",
        generative_video_enabled: bool | None = None,
    ) -> None:
        super().__init__(llm, prompt_version=prompt_version)
        self.engine = engine or CurriculumEngine()
        if generative_video_enabled is None:
            video = getattr(getattr(llm, "_config", None), "video", None)
            generative_video_enabled = bool(getattr(video, "generative_enabled", False))
        self.generative_video_enabled = generative_video_enabled

    # ------------------------------------------------------------ public

    async def design(
        self,
        topic_map: TopicMap,
        constraints: CurriculumConstraints | None = None,
        *,
        research_more: ResearchMore | None = None,
    ) -> ArchitectResult:
        """Baseline curriculum + validated LLM edits (see module docstring).

        Raises:
            ArchitectError: the topic map is too small / too large for a course.
            LLMConfigError / BudgetExceededError / LLMError: from the LLM client
                (an unusable structured reply falls back to the baseline instead).
        """
        c = constraints or CurriculumConstraints()
        usage = self.llm.usage
        cost_before = Decimal(str(usage.cost_usd))
        tokens_before = int(usage.total_tokens)

        rnd = await self._round(topic_map, c)
        changes, warnings = list(rnd.changes), list(rnd.warnings)
        if rnd.gaps and research_more is not None:
            names = [g.name for g in rnd.gaps]
            richer = await research_more(names)
            if richer is not None:
                changes.append(f"re-planned after researching {len(names)} gap(s): {', '.join(names)}")
                rnd = await self._round(richer, c)  # at most one extra iteration
                changes += rnd.changes
                warnings += [w for w in rnd.warnings if w not in warnings]

        plan = rnd.plan
        if rnd.gaps:
            plan = plan.model_copy(
                update={
                    "notes": [
                        *plan.notes,
                        *(f"coverage gap: {g.name} ({g.why or 'no reason given'})" for g in rnd.gaps),
                    ]
                }
            )
        return ArchitectResult(
            plan=plan,
            changes=changes,
            warnings=warnings,
            cost_usd=Decimal(str(usage.cost_usd)) - cost_before,
            tokens=int(usage.total_tokens) - tokens_before,
            gaps=rnd.gaps,
            draft_applied=rnd.draft_applied,
        )

    # ------------------------------------------------------------- steps

    def baseline(self, topic_map: TopicMap, constraints: CurriculumConstraints) -> CurriculumPlan:
        try:
            return self.engine.generate_curriculum(topic_map, constraints)
        except CurriculumError as exc:
            raise ArchitectError(
                f"cannot build a curriculum for {topic_map.resolved_name!r}: {exc}. "
                "Run deeper research to get more concepts."
            ) from exc

    def build_messages(self, topic_map: TopicMap, plan: CurriculumPlan) -> list[dict[str, Any]]:
        concept_of = _lesson_concepts(plan)
        baseline = [
            {
                "n": s.number,
                "title": s.title,
                "lessons": [
                    {
                        "id": x.id,
                        "title": x.title,
                        "concept": concept_of.get(x.id, ("?", 0))[0],
                        "type": x.type,
                        "min": x.duration_minutes,
                        "pre": x.prerequisites,
                        "demo": x.demo.kind,
                        "practice": x.practice.modality if x.practice else None,
                    }
                    for x in s.lessons
                ],
            }
            for s in plan.course.seasons
        ]
        in_course = set(plan.concept_to_lessons)
        concepts = [
            {
                "id": x.id,
                "name": x.name,
                "category": x.category,
                "difficulty": x.difficulty,
                "summary": x.summary[:MAX_CONCEPT_SUMMARY_CHARS],
            }
            for x in topic_map.concepts
            if x.id in in_course
        ]
        modalities = list(getattr(topic_map, "practice_modalities", None) or [])
        messages = self.new_conversation()
        messages.append(
            {
                "role": "user",
                "content": self.prompt(
                    "plan",
                    subject=topic_map.resolved_name,
                    domain=topic_map.domain,
                    flags=_minify(_flags(topic_map, self.generative_video_enabled)),
                    modalities=", ".join(modalities) if modalities else "not specified",
                    baseline=_minify(baseline),
                    concepts=_minify(concepts),
                    demo_kinds=", ".join(DEMO_KINDS),
                    practice_modalities=", ".join(PRACTICE_MODALITIES),
                ),
            }
        )
        return messages

    async def _round(self, topic_map: TopicMap, c: CurriculumConstraints) -> _Round:
        warnings: list[str] = []
        if getattr(topic_map, "review_required", False):
            reason = getattr(topic_map, "review_reason", None)
            warnings.append(f"{REVIEW_WARNING}" + (f": {reason}" if reason else ""))

        plan = self.baseline(topic_map, c)
        changes: list[str] = []
        try:
            draft, _ = await self.llm.complete_json(
                self.build_messages(topic_map, plan), ArchitectDraft, role=self.role
            )
        except LLMStructuredOutputError as exc:
            warnings.append(f"architect draft unusable, returning the engine baseline: {exc}")
            plan = self.tidy_season_titles(topic_map, plan, set(), changes)
            return _Round(plan, changes, warnings, [], False)

        plan, lesson_edits, season_edits, repartitioned = self._apply_drops(
            topic_map, c, plan, draft, changes, warnings
        )
        plan = self._apply_edits(topic_map, c, plan, lesson_edits, season_edits, changes, warnings)
        titled = {
            s.number
            for s in plan.course.seasons
            if s.number in season_edits and s.title == _clean(season_edits[s.number].title, MAX_TITLE_CHARS)
        }
        if repartitioned:
            plan, titled = await self._retitle_seasons(topic_map, plan, changes, warnings)
        plan = self.tidy_season_titles(topic_map, plan, titled, changes)
        gaps = [g for g in draft.gaps if g.name.strip()]
        return _Round(plan, changes, warnings, gaps, True)

    # ----------------------------------------------------- season titles

    def build_retitle_messages(self, topic_map: TopicMap, plan: CurriculumPlan) -> list[dict[str, Any]]:
        seasons = [
            {"number": s.number, "current_title": s.title, "lessons": [x.title for x in s.lessons]}
            for s in plan.course.seasons
        ]
        return [
            {"role": "system", "content": self.prompt("season_titles_system")},
            {
                "role": "user",
                "content": self.prompt(
                    "season_titles",
                    subject=topic_map.resolved_name,
                    seasons=_minify(seasons),
                    max_title_words=MAX_SEASON_TITLE_WORDS,
                    max_short_words=MAX_THUMBNAIL_TITLE_WORDS,
                    max_summary_words=MAX_SEASON_SUMMARY_WORDS,
                ),
            },
        ]

    async def _retitle_seasons(
        self, topic_map: TopicMap, plan: CurriculumPlan, changes: list[str], warnings: list[str]
    ) -> tuple[CurriculumPlan, set[int]]:
        """One small ``cheap`` call naming the final seasons; returns the plan and the retitled numbers.

        Titles over the word limits or duplicated are rejected (the season keeps a
        deterministic title, see :meth:`tidy_season_titles`); a failed call
        retitles nothing.
        """
        try:
            reply, _ = await self.llm.complete_json(
                self.build_retitle_messages(topic_map, plan), SeasonTitlesDraft, role=RETITLE_ROLE
            )
        except (BudgetExceededError, LLMConfigError, LLMAccountError):
            raise
        except LLMError as exc:
            warnings.append(f"season retitle failed, using titles from lesson categories: {exc}")
            return plan, set()

        known = {s.number: s for s in plan.course.seasons}
        used: set[str] = set()
        update: dict[int, dict[str, Any]] = {}
        for edit in reply.seasons:
            season = known.get(edit.number)
            title = _clean(edit.title, MAX_TITLE_CHARS)
            if season is None or edit.number in update:
                warnings.append(f"season retitle: unknown or repeated season {edit.number} ignored")
                continue
            if not title or len(title.split()) > MAX_SEASON_TITLE_WORDS or title.lower() in used:
                warnings.append(f"season retitle: title for season {edit.number} rejected ({title!r})")
                continue
            short = _clean(edit.short_title, MAX_TITLE_CHARS)
            if not short or len(short.split()) > MAX_THUMBNAIL_TITLE_WORDS:
                short = title if len(title.split()) <= MAX_THUMBNAIL_TITLE_WORDS else _words(
                    title, MAX_THUMBNAIL_TITLE_WORDS
                )
            fields: dict[str, Any] = {"title": title, "short_title": short}
            if summary := _clean(edit.summary):
                fields["summary"] = _words(summary, MAX_SEASON_SUMMARY_WORDS)
            used.add(title.lower())
            update[edit.number] = fields

        seasons = [
            _retitled(s, update[s.number]) if s.number in update else s for s in plan.course.seasons
        ]
        if update:
            changes.append(
                "seasons re-partitioned after drops; retitled season(s) "
                + ", ".join(str(n) for n in sorted(update))
            )
        return _with_seasons(plan, seasons), set(update)

    def tidy_season_titles(
        self, topic_map: TopicMap, plan: CurriculumPlan, titled: set[int], changes: list[str]
    ) -> CurriculumPlan:
        """Deterministic titles for seasons not named by the model; then make titles unique.

        Seasons in ``titled`` keep their (model) title unless it duplicates an
        earlier one; the others get :func:`deterministic_season_titles` (no
        "(Part N)" noise, at most two categories joined).
        """
        fallback = deterministic_season_titles(topic_map, plan)
        used_titles: set[str] = set()
        used_shorts: set[str] = set()
        seasons: list[Season] = []
        tidied: list[int] = []
        for season in plan.course.seasons:
            title, short = season.title, season.short_title or _words(season.title, MAX_THUMBNAIL_TITLE_WORDS)
            if season.number not in titled or title.lower() in used_titles:
                title, short = fallback[season.number]
            title = _unique(title, used_titles, season.number)
            short = _unique(short, used_shorts, season.number, MAX_THUMBNAIL_TITLE_WORDS)
            used_titles.add(title.lower())
            used_shorts.add(short.lower())
            if (title, short) != (season.title, season.short_title):
                tidied.append(season.number)
                season = _retitled(season, {"title": title, "short_title": short})
            seasons.append(season)
        if tidied:
            changes.append("season titles tidied from lesson categories: " + ", ".join(map(str, tidied)))
        return _with_seasons(plan, seasons)

    # ------------------------------------------------------------- drops

    def _apply_drops(
        self,
        topic_map: TopicMap,
        c: CurriculumConstraints,
        plan: CurriculumPlan,
        draft: ArchitectDraft,
        changes: list[str],
        warnings: list[str],
    ) -> tuple[CurriculumPlan, dict[str, LessonEdit], dict[int, SeasonEdit], bool]:
        """Apply drop/merge issues; return the plan, edits re-keyed to its ids, and
        whether the seasons were re-partitioned (season titles changed)."""
        lesson_edits = {e.id.strip(): e for e in draft.lessons}
        season_edits = {e.number: e for e in draft.seasons}
        concept_of = _lesson_concepts(plan)
        excluded = list(c.exclude_concept_ids)
        current = plan
        for issue in draft.issues:
            lesson_id = issue.lesson_id.strip()
            if issue.action not in ("drop", "merge"):
                warnings.append(f"issue on {lesson_id}: unknown action {issue.action!r} ignored")
                continue
            if lesson_id not in concept_of:
                warnings.append(f"issue on unknown lesson {lesson_id!r} ignored")
                continue
            cid, _ = concept_of[lesson_id]
            if len(plan.concept_to_lessons[cid]) > 1:
                warnings.append(
                    f"not dropping {lesson_id}: concept {cid!r} spans "
                    f"{len(plan.concept_to_lessons[cid])} lessons"
                )
                continue
            if cid in excluded:
                continue
            try:
                candidate = self.engine.generate_curriculum(
                    topic_map, c.model_copy(update={"exclude_concept_ids": [*excluded, cid]})
                )
            except (CurriculumError, ValidationError) as exc:
                warnings.append(f"not dropping {lesson_id}: the course would no longer be valid ({exc})")
                continue
            if len(candidate.course.lessons) != len(current.course.lessons) - 1:
                warnings.append(
                    f"not dropping {lesson_id}: the course would need padding lessons to stay valid"
                )
                continue
            excluded.append(cid)
            current = candidate
            verb = "merged into " + issue.merge_into if issue.action == "merge" and issue.merge_into else "dropped"
            changes.append(f"{lesson_id} ({cid}) {verb}: {issue.reason or 'not a teachable skill'}")

        if current is plan:
            return plan, lesson_edits, season_edits, False

        # Re-key edits to the new lesson ids via (concept, part); seasons by unchanged title.
        new_ids = {key: lid for lid, key in _lesson_concepts(current).items()}
        rekeyed: dict[str, LessonEdit] = {}
        for old_id, edit in lesson_edits.items():
            key = concept_of.get(old_id)
            if key is None:
                rekeyed[old_id] = edit  # unknown; reported when edits are applied
            elif key in new_ids:
                rekeyed[new_ids[key]] = edit.model_copy(update={"id": new_ids[key]})
        # A season edit still fits when the engine gave that season the same title
        # (same categories); re-partitioned seasons are renamed by _retitle_seasons.
        old_titles = {s.number: s.title for s in plan.course.seasons}
        new_titles = {s.number: s.title for s in current.course.seasons}
        repartitioned = old_titles != new_titles
        kept_seasons = {}
        for number, edit in season_edits.items():
            if number not in old_titles or new_titles.get(number) == old_titles[number]:
                kept_seasons[number] = edit  # unknown numbers are reported later
        return current, rekeyed, kept_seasons, repartitioned

    # ------------------------------------------------------------- edits

    def _apply_edits(
        self,
        topic_map: TopicMap,
        c: CurriculumConstraints,
        plan: CurriculumPlan,
        lesson_edits: dict[str, LessonEdit],
        season_edits: dict[int, SeasonEdit],
        changes: list[str],
        warnings: list[str],
    ) -> CurriculumPlan:
        course = plan.course
        known_lessons = {x.id for x in course.lessons}
        for lesson_id in lesson_edits:
            if lesson_id not in known_lessons:
                warnings.append(f"edit for unknown lesson {lesson_id!r} ignored")
        known_seasons = {s.number for s in course.seasons}
        for number in season_edits:
            if number not in known_seasons:
                warnings.append(f"edit for unknown season {number} ignored")
        if c.target_total_hours is not None and any(
            e.duration_minutes is not None for e in lesson_edits.values()
        ):
            warnings.append(
                f"lesson duration edits ignored to keep the {c.target_total_hours:g} h target"
            )

        physical = bool(getattr(topic_map, "physical_skill", False))
        seasons: list[Season] = []
        for season in course.seasons:
            lessons = []
            for lesson in season.lessons:
                edit = lesson_edits.get(lesson.id)
                new = self._edit_lesson(topic_map, c, lesson, edit, warnings) if edit else lesson
                if physical:
                    new = self._enforce_physical(new, warnings)
                if new != lesson:
                    changed = [
                        name
                        for name in ("title", "short_title", "summary", "type", "duration_minutes", "demo", "practice")
                        if getattr(new, name) != getattr(lesson, name)
                    ]
                    changes.append(f"{lesson.id}: updated {', '.join(changed)}")
                lessons.append(new)
            seasons.append(self._edit_season(season, lessons, season_edits.get(season.number), changes, warnings))

        try:
            new_course = Course.model_validate({**course.model_dump(), "seasons": [s.model_dump() for s in seasons]})
        except ValidationError as exc:  # pragma: no cover - structure is engine-owned
            warnings.append(f"edited course failed validation, returning the engine baseline: {exc}")
            return plan
        return plan.model_copy(update={"course": new_course})

    def _edit_season(
        self,
        season: Season,
        lessons: list[Lesson],
        edit: SeasonEdit | None,
        changes: list[str],
        warnings: list[str],
    ) -> Season:
        base = {**season.model_dump(), "lessons": [x.model_dump() for x in lessons]}
        if edit is None:
            return Season.model_validate(base)
        base_season = Season.model_validate(base)
        update: dict[str, Any] = {}
        if title := _clean(edit.title, MAX_TITLE_CHARS):
            update["title"] = title
        short = _clean(edit.short_title, MAX_TITLE_CHARS) or (_words(title, MAX_THUMBNAIL_TITLE_WORDS) if title else None)
        if short:
            update["short_title"] = _words(short, MAX_THUMBNAIL_TITLE_WORDS)
        if summary := _clean(edit.summary):
            update["summary"] = _words(summary, MAX_SUMMARY_WORDS * 2)
        if not update:
            return base_season
        try:
            new = _retitled(base_season, update)
        except ValidationError as exc:
            warnings.append(f"season {season.number} edit reverted: {exc.errors()[0]['msg']}")
            return base_season
        changes.append(f"season {season.number}: updated {', '.join(update)}")
        return new

    def _edit_lesson(
        self,
        topic_map: TopicMap,
        c: CurriculumConstraints,
        lesson: Lesson,
        edit: LessonEdit,
        warnings: list[str],
    ) -> Lesson:
        lid = lesson.id
        update: dict[str, Any] = {}
        if title := _clean(edit.title, MAX_TITLE_CHARS):
            update["title"] = title
        short = _clean(edit.short_title, MAX_TITLE_CHARS)
        if short:
            if len(short.split()) > MAX_THUMBNAIL_TITLE_WORDS:
                warnings.append(f"{lid}: short_title trimmed to {MAX_THUMBNAIL_TITLE_WORDS} words")
            update["short_title"] = _words(short, MAX_THUMBNAIL_TITLE_WORDS)
        elif title:
            update["short_title"] = _words(title, MAX_THUMBNAIL_TITLE_WORDS)
        if summary := _clean(edit.summary):
            if len(summary.split()) > MAX_SUMMARY_WORDS:
                warnings.append(f"{lid}: summary trimmed to {MAX_SUMMARY_WORDS} words")
            update["summary"] = _words(summary, MAX_SUMMARY_WORDS)
        if edit.type is not None:
            ltype = edit.type.strip().lower()
            if ltype in LESSON_TYPES:
                update["type"] = ltype
                update["practical"] = ltype in PRACTICAL_TYPES
            else:
                warnings.append(f"{lid}: unknown lesson type {edit.type!r} ignored")
        if edit.duration_minutes is not None and c.target_total_hours is None:
            lo = max(MIN_LESSON_MINUTES, c.min_lesson_minutes)
            hi = min(MAX_LESSON_MINUTES, c.max_lesson_minutes)
            if lo <= edit.duration_minutes <= hi:
                update["duration_minutes"] = edit.duration_minutes
            else:
                warnings.append(f"{lid}: duration {edit.duration_minutes} min outside {lo}-{hi} ignored")

        practice = lesson.practice.model_dump() if lesson.practice else None
        if edit.practice is not None:
            modality = edit.practice.modality.strip().lower()
            if modality in PRACTICE_MODALITIES:
                kept = refine_modalities(
                    [modality], topic_map.domain, practical=update.get("practical", lesson.practical)
                )
                if not kept:
                    warnings.append(
                        f"{lid}: code modality {modality!r} not used for a {topic_map.domain} topic; practice kept"
                    )
                else:
                    if kept[0] != modality:
                        warnings.append(
                            f"{lid}: code modality {modality!r} not used for a {topic_map.domain} topic; "
                            f"{kept[0]!r} used instead"
                        )
                    practice = {
                        "modality": kept[0],
                        "rationale": _clean(edit.practice.rationale) or "",
                        "task": _clean(edit.practice.task),
                        "auto_validatable": edit.practice.auto_validatable,
                        "validator_hint": _clean(edit.practice.validator_hint),
                        "rubric": [r for r in (_clean(x, 300) for x in edit.practice.rubric) if r],
                        "physical_practice_note": _clean(edit.practice.physical_practice_note),
                    }
                    update["practice"] = practice
            else:
                warnings.append(f"{lid}: unknown practice modality {edit.practice.modality!r} ignored")

        if edit.demo is not None:
            demo = self._demo(
                topic_map, lid, edit.demo, practice, warnings,
                title=update.get("title", lesson.title), summary=update.get("summary", lesson.summary) or "",
            )  # fmt: skip
            if demo is not None:
                update["demo"] = demo

        if not update:
            return lesson
        try:
            return Lesson.model_validate({**lesson.model_dump(), **update})
        except ValidationError as exc:
            msg = "; ".join(e["msg"] for e in exc.errors())
            warnings.append(f"{lid}: edit reverted ({msg})")
            return lesson

    def _demo(
        self,
        topic_map: TopicMap,
        lid: str,
        draft: DemoDraft,
        practice: dict[str, Any] | None,
        warnings: list[str],
        *,
        title: str = "",
        summary: str = "",
    ) -> dict[str, Any] | None:
        kind = draft.kind.strip().lower()
        if kind not in DEMO_KINDS:
            warnings.append(f"{lid}: unknown demo kind {draft.kind!r} ignored")
            return None
        rationale = _clean(draft.rationale) or ""
        steps = [s for s in (_clean(x, 300) for x in draft.steps) if s][:MAX_DEMO_STEPS]
        modality = (practice or {}).get("modality")
        sandbox_capable = modality in CODE_MODALITIES or topic_map.domain in SCREEN_DOMAINS
        if kind == "screen_capture" and not sandbox_capable:
            warnings.append(
                f"{lid}: screen_capture needs software a sandbox can run; downgraded to worked_example"
            )
            kind = "worked_example"
        install = (
            sandbox_capable
            and not getattr(topic_map, "physical_skill", False)
            and kind != "generated_video"
            and is_install_lesson(
                title, steps, summary=summary,
                tools=(getattr(topic_map, "resolved_name", ""), getattr(topic_map, "program_name", "")),
            )
        )
        if install:
            if kind != "screen_capture" or _NO_SANDBOX_RATIONALE.search(rationale):
                warnings.append(
                    f"{lid}: install/setup lesson planned as {kind}; recorded as screen_capture in a clean "
                    "install sandbox (sandbox_kind install)"
                )
                rationale = INSTALL_RATIONALE
            kind = "screen_capture"
        if kind == "generated_video" and not self.generative_video_enabled:
            warnings.append(
                f"{lid}: generated_video suggested; using animation (video.generative_enabled is off)"
            )
            kind = "animation"
            rationale = f"[generated_video suggested] {rationale}".strip()
        out: dict[str, Any] = {
            "kind": kind,
            "rationale": rationale,
            "steps": steps,
            "requires_sandbox_execution": kind == "screen_capture",
        }
        if install:
            out["sandbox_kind"] = "install"
        return out

    @staticmethod
    def _enforce_physical(lesson: Lesson, warnings: list[str]) -> Lesson:
        """Physical skills: physical-safe online practice + a supervised-practice note."""
        practice = lesson.practice
        if practice is None:
            return lesson
        data = practice.model_dump()
        modality = practice.modality
        if modality not in PHYSICAL_SAFE_MODALITIES:
            if modality in ("case_analysis", "design_task"):
                target = "document_task"
            elif modality == "none" and not lesson.practical:
                target = "quiz_only"
            else:
                target = "simulation"
            data["modality"] = target
            if target == "simulation" and data["auto_validatable"] and not data["validator_hint"]:
                data["auto_validatable"] = False
            warnings.append(f"{lesson.id}: physical skill, practice {modality} replaced by {target}")
        if lesson.practical and not (data["physical_practice_note"] or "").strip():
            data["physical_practice_note"] = PHYSICAL_PRACTICE_NOTE
        if lesson.demo.kind == "screen_capture":  # nothing to record for a physical technique
            demo = {**lesson.demo.model_dump(), "kind": "worked_example", "requires_sandbox_execution": False,
                    "sandbox_kind": None}  # fmt: skip
        else:
            demo = lesson.demo.model_dump()
        if data == practice.model_dump() and demo == lesson.demo.model_dump():
            return lesson
        try:
            return Lesson.model_validate({**lesson.model_dump(), "practice": data, "demo": demo})
        except ValidationError as exc:
            warnings.append(f"{lesson.id}: physical-skill adjustment reverted ({exc.errors()[0]['msg']})")
            return lesson


# ------------------------------------------------------------------- CLI


def _render(result: ArchitectResult, source: str) -> str:
    course = result.plan.course
    out = [
        f"{course.title}  (slug {course.slug}, from {source})",
        f"{course.total_seasons} seasons incl. capstone, {len(course.lessons)} lessons, "
        f"{course.total_minutes} min ({course.total_minutes / 60:.2f} h)",
        "",
    ]
    for season in course.seasons:
        out.append(f"S{season.number:02d} {season.title}  ({len(season.lessons)} lessons, {season.duration_minutes} min)")
        for x in season.lessons:
            practice = x.practice.modality if x.practice else "-"
            out.append(f"  {x.id}  {x.duration_minutes:>2}m  [{x.demo.kind} | {practice}] {x.title}")
    out.append(f"S{course.capstone.season_number:02d} {course.capstone.title}")
    if not result.draft_applied:
        out += ["", "(architect edits not applied: engine baseline)"]
    for heading, items in (
        ("Changes", result.changes),
        ("Coverage gaps", [f"{g.name}: {g.why}" for g in result.gaps]),
        ("Warnings", result.warnings),
    ):
        if items:
            out += ["", f"{heading}:"] + [f"  - {i}" for i in items]
    out.append(f"\nCost: ${result.cost_usd:.4f}  tokens: {result.tokens}")
    return "\n".join(out)


def _load_topic_map(args: argparse.Namespace) -> tuple[TopicMap, str]:
    if args.topic_map is not None:
        path: Path = args.topic_map
        return TopicMap.from_json(path.read_bytes()), str(path)
    from ddi_ai.curriculum.engine import _load_latest

    return _load_latest(args.latest)


def hours_note(plan: CurriculumPlan, constraints: CurriculumConstraints) -> str | None:
    """Plain note when the hours target is still unreachable, with the achievable maximum."""
    target = constraints.target_total_hours
    if target is None or not any(UNREACHABLE_NOTE in n for n in plan.notes):
        return None
    lessons = len(plan.course.lessons)
    most = lessons * constraints.max_lesson_minutes / 60
    least = lessons * constraints.min_lesson_minutes / 60
    if target > most:
        return (
            f"the {target:g} h target is not reachable: {lessons} lessons x {constraints.max_lesson_minutes} min "
            f"= {most:.2f} h at most. Research more concepts (more lessons) to get closer."
        )
    return (
        f"the {target:g} h target is not reachable: {lessons} lessons x {constraints.min_lesson_minutes} min "
        f"= {least:.2f} h at least."
    )


def _render_gap_research(results: Sequence[Any]) -> list[str]:
    out: list[str] = []
    for r in results:
        out += ["", "Gap research:"]
        out.append(f"  researched: {', '.join(r.researched) or '-'}")
        out.append(f"  added concepts: {', '.join(r.added_concepts) or 'none'}  (new sources: {r.sources_added})")
        if r.failed:
            out.append(f"  not covered by sources: {', '.join(r.failed)}")
        if r.skipped:
            out.append(f"  skipped (over the gap limit): {', '.join(r.skipped)}")
        out += [f"  warning: {w}" for w in r.warnings]
        if r.artifacts:
            out.append(f"  artifacts: {', '.join(r.artifacts)}")
        out.append(f"  gap-research cost: ${r.cost_usd:.4f} (included in the total cost above)")
    return out


async def _run(
    args: argparse.Namespace, topic_map: TopicMap, gap_results: list[Any] | None = None
) -> ArchitectResult:
    from ddi_ai.config.loader import load_config

    llm = LLMClient(load_config())  # one client: its budget tracker covers gap research too
    constraints = CurriculumConstraints(level=args.level, target_total_hours=args.hours)
    architect = CurriculumArchitect(llm)
    if not getattr(args, "research_gaps", True):
        return await architect.design(topic_map, constraints)

    from ddi_ai.agents.gap_research import GapResearcher, make_research_more
    from ddi_ai.agents.researcher import Researcher, _make_web_tool
    from ddi_ai.agents.subject_profiler import SubjectProfiler
    from ddi_ai.storage.files import get_storage

    storage = get_storage()
    web = _make_web_tool(storage)  # WebResearchTool with FileSearchCache
    try:
        researcher = Researcher(llm, web, storage, profiler=SubjectProfiler(llm, storage))
        research_more = make_research_more(GapResearcher(researcher), topic_map, results=gap_results)
        return await architect.design(topic_map, constraints, research_more=research_more)
    finally:
        closer = getattr(web, "aclose", None)
        if callable(closer):
            await closer()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Design a curriculum (engine baseline + LLM edits).")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--topic-map", type=Path, help="path to a topic_map.json file")
    src.add_argument("--latest", metavar="SLUG", help="newest research/<slug>/*/topic_map.json in storage")
    parser.add_argument("--level", choices=["beginner", "intermediate", "advanced"], default=None)
    parser.add_argument("--hours", type=float, default=None, help="target total hours")
    parser.add_argument("--json", action="store_true", help="print the full plan as JSON")
    parser.add_argument(
        "--research-gaps",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="research coverage gaps on the web and re-plan once (default: on)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    gap_results: list[Any] = []
    try:
        topic_map, source = _load_topic_map(args)
        result = asyncio.run(_run(args, topic_map, gap_results))
    except LLMConfigError as exc:
        print(f"LLM configuration error: {exc}", file=sys.stderr)
        return 2
    except (ArchitectError, CurriculumError, ValidationError, OSError, LLMError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(result.plan.to_json())
        return 0
    lines = [_render(result, source), *_render_gap_research(gap_results)]
    constraints = CurriculumConstraints(level=args.level, target_total_hours=args.hours)
    if note := hours_note(result.plan, constraints):
        lines += ["", f"Note: {note}"]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "ArchitectDraft",
    "ArchitectError",
    "ArchitectResult",
    "CurriculumArchitect",
    "DemoDraft",
    "GapDraft",
    "IssueDraft",
    "LessonEdit",
    "PracticeDraft",
    "SeasonEdit",
    "SeasonTitlesDraft",
    "deterministic_season_titles",
    "hours_note",
]
