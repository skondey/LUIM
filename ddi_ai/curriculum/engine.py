"""Deterministic backward-design curriculum engine (Req 3.1, 3.2, 3.3, 3.5).

:class:`CurriculumEngine` turns a validated :class:`~ddi_ai.agents.research_models.TopicMap`
into a :class:`~ddi_ai.models.course.Course` without calling an LLM. The LLM
Curriculum Architect (task 7.2) builds on top of it; this engine is the
validated backbone that always produces a structurally correct course.

Backward design, in order:

1. **Outcomes first.** One course-level outcome per in-scope category
   (``co-<category-slug>``) and one lesson-level outcome per concept
   (``lo-<concept-id>``). Text is built only from map data: a verb chosen by
   difficulty + the concept / category name. Nothing is invented.
2. **Lessons that teach them**, ordered by the prerequisite DAG.
3. **Assessments**: a season quiz (questions come from task 22), a season
   project and the capstone, all referencing the outcomes they assess.

Rules (all deterministic, no randomness, no clock):

* **Scope.** Out-of-scope concepts are excluded by default and returned in
  :attr:`CurriculumPlan.excluded` with their ``suggested_home`` (input for the
  scope check, task 31.1). Edges from in-scope concepts to excluded ones are
  dropped and noted. ``include_out_of_scope=True`` keeps them as normal concepts.
* **Global order.** ``graphlib.TopologicalSorter`` over the concept DAG; among
  ready concepts the smallest ``(category index, difficulty rank, original
  index)`` goes first.
* **Cross-category prerequisites.** Each concept gets an *effective category*
  = max(own category index, effective category of every prerequisite). A concept
  that depends on a later category's concept is therefore moved into that later
  category's seasons (noted in ``plan.notes``). Lessons are then sorted by
  ``(effective category, topological position)``, which is still a valid
  topological order, so no lesson can precede its prerequisites.
* **Lesson splitting.** Only when there are too few concepts to fill the
  minimum structure (7 content seasons x 4 lessons by default): concepts are
  split into 2, then 3 lessons (advanced first, then practical, then earlier in
  the order). Practical concepts become "<name>: concepts" / "<name>: hands-on"
  / "<name>: lab"; others "<name>: overview" / "<name>: deep dive" /
  "<name>: review". If even 3 lessons per concept is not enough,
  :class:`CurriculumError` is raised (ask the researcher for more depth).
* **Seasons.** The ordered lesson list is partitioned into contiguous seasons
  of 4-8 lessons and 7-11 content seasons with a small dynamic program whose
  cost prefers one category per season: cutting inside a category costs
  ``SPLIT_COST`` (oversized categories become "<category> (Part 1)" /
  "(Part 2)"), putting several categories in one season costs ``MERGE_COST``
  per extra category (undersized neighbours are merged, titles joined with
  " & "), cutting between the parts of one split concept costs
  ``CONCEPT_CUT_COST``, and a light quadratic term keeps sizes balanced.
* **Hands-on heuristic.** A concept is practical when its name or category
  contains a generic practice word (:data:`PRACTICE_WORDS`: run, build, deploy,
  configure, create, use, manage, compose, install, practice, ...). The words
  are domain-agnostic, so "Using a loupe" is as practical as "Running a container".
* **Demo / practice defaults** (refined by the Curriculum Architect, task 7.2).
  Theory lessons: slides + ``quiz_only``. Practical lessons: a worked example +
  a rubric-graded task in the subject's hands-on modality (topic map
  ``practice_modalities``, else ``practice_style``, else domain; physical skills
  get physical-safe online practice and a supervised-practice note). Never
  screen capture: the engine cannot know a sandbox can run the lesson.
* **Durations.** beginner 8, intermediate 10, advanced 12 minutes (split lessons
  6/7/8), then scaled to ``target_total_hours`` if given and clamped to the
  lesson bounds (5-15).

Run ``python -m ddi_ai.curriculum.engine --help`` for the CLI.
"""

from __future__ import annotations

import argparse
import heapq
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError, model_validator

from ddi_ai.agents.research_models import Concept, TopicMap, slugify
from ddi_ai.models.base import DomainModel, Identifier
from ddi_ai.models.course import (
    MAX_LESSON_MINUTES,
    MAX_LESSONS_PER_SEASON,
    MAX_THUMBNAIL_TITLE_WORDS,
    MAX_TOTAL_SEASONS,
    MIN_LESSON_MINUTES,
    MIN_LESSONS_PER_SEASON,
    MIN_TOTAL_SEASONS,
    NO_HANDS_ON_MODALITIES,
    Capstone,
    Course,
    CourseLevel,
    DemoPlan,
    LearningOutcome,
    Lesson,
    LessonType,
    PracticePlan,
    Project,
    Quiz,
    Season,
)
from ddi_ai.models.practice import PRACTICE_MODALITIES

# ------------------------------------------------------------------ constants

DIFFICULTY_RANK = {"beginner": 0, "intermediate": 1, "advanced": 2}
BASE_MINUTES = {"beginner": 8, "intermediate": 10, "advanced": 12}
SPLIT_MINUTES = {"beginner": 6, "intermediate": 7, "advanced": 8}
MAX_PARTS_PER_CONCEPT = 3

# Generic practice words (domain-agnostic) used by the hands-on heuristic.
PRACTICE_WORDS = frozenset(
    {
        "run", "running", "build", "building", "deploy", "deploying", "deployment",
        "configure", "configuring", "create", "creating", "use", "using",
        "manage", "managing", "management", "compose", "practice", "practical",
        "install", "installing", "write", "writing", "debug", "debugging",
        "troubleshoot", "troubleshooting", "lab", "exercise", "exercises",
    }
)

# (theory verb, practical verb) per difficulty, with Bloom levels.
OUTCOME_VERBS = {
    "beginner": ("Explain", "Identify"),
    "intermediate": ("Apply", "Configure"),
    "advanced": ("Analyze", "Design"),
}
BLOOM = {
    "Explain": "understand",
    "Identify": "remember",
    "Apply": "apply",
    "Configure": "apply",
    "Analyze": "analyze",
    "Design": "create",
}

# (title suffix, lesson type) for each part of a split concept.
SPLIT_LABELS: dict[bool, dict[int, list[tuple[str, LessonType]]]] = {
    True: {
        2: [("concepts", "theory"), ("hands-on", "hands-on")],
        3: [("concepts", "theory"), ("hands-on", "hands-on"), ("lab", "lab")],
    },
    False: {
        2: [("overview", "theory"), ("deep dive", "theory")],
        3: [("overview", "theory"), ("deep dive", "theory"), ("review", "review")],
    },
}
PRACTICAL_TYPES = frozenset({"hands-on", "demo", "lab"})

# Season partition costs (see module docstring).
SPLIT_COST = 1.0
MERGE_COST = 0.8
CONCEPT_CUT_COST = 3.0
BALANCE_COST = 0.05

GUIDELINE_HOURS = (8.0, 12.0)  # tasks.md 7.1: "total 8-12 hours" (advisory)

_WORD = re.compile(r"[a-z]+(?:-[a-z]+)*")


class CurriculumError(Exception):
    """The topic map cannot be turned into a valid curriculum."""


# --------------------------------------------------------------------- models


class CurriculumConstraints(DomainModel):
    level: CourseLevel | None = None
    target_total_hours: float | None = Field(default=None, gt=0)
    min_lesson_minutes: int = Field(default=MIN_LESSON_MINUTES, ge=MIN_LESSON_MINUTES, le=MAX_LESSON_MINUTES)
    max_lesson_minutes: int = Field(default=MAX_LESSON_MINUTES, ge=MIN_LESSON_MINUTES, le=MAX_LESSON_MINUTES)
    min_lessons_per_season: int = Field(
        default=MIN_LESSONS_PER_SEASON, ge=MIN_LESSONS_PER_SEASON, le=MAX_LESSONS_PER_SEASON
    )
    max_lessons_per_season: int = Field(
        default=MAX_LESSONS_PER_SEASON, ge=MIN_LESSONS_PER_SEASON, le=MAX_LESSONS_PER_SEASON
    )
    min_seasons: int = Field(default=MIN_TOTAL_SEASONS, ge=MIN_TOTAL_SEASONS, le=MAX_TOTAL_SEASONS)
    max_seasons: int = Field(default=MAX_TOTAL_SEASONS, ge=MIN_TOTAL_SEASONS, le=MAX_TOTAL_SEASONS)
    include_out_of_scope: bool = False
    # Concepts to leave out regardless of scope (e.g. dropped by the Curriculum Architect).
    exclude_concept_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ranges(self) -> CurriculumConstraints:
        for lo, hi in (
            ("min_lesson_minutes", "max_lesson_minutes"),
            ("min_lessons_per_season", "max_lessons_per_season"),
            ("min_seasons", "max_seasons"),
        ):
            if getattr(self, lo) > getattr(self, hi):
                raise ValueError(f"{lo} must not exceed {hi}")
        return self

    @property
    def min_content_seasons(self) -> int:
        return self.min_seasons - 1  # the capstone is the final season

    @property
    def max_content_seasons(self) -> int:
        return self.max_seasons - 1


class ExcludedConcept(DomainModel):
    id: Identifier
    name: str
    category: str
    suggested_home: str | None = None
    reason: str = "out_of_scope"


class OutcomeCoverage(DomainModel):
    outcome_id: Identifier
    description: str
    level: Literal["course", "lesson"]
    lesson_ids: list[str] = Field(default_factory=list)
    quiz_question_ids: list[str] = Field(default_factory=list)
    project_seasons: list[int] = Field(default_factory=list)
    capstone: bool = False
    missing: list[str] = Field(default_factory=list)  # "lesson", "quiz item", "practice task"


class CurriculumPlan(DomainModel):
    course: Course
    excluded: list[ExcludedConcept] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    concept_to_lessons: dict[str, list[str]] = Field(default_factory=dict)
    # course-level outcome id -> lesson-level outcome ids it is made of
    outcome_links: dict[str, list[str]] = Field(default_factory=dict)

    def coverage(self) -> list[OutcomeCoverage]:
        """Lessons / quiz items / practice tasks per outcome (partial Req 3.5).

        Course outcomes come first. Quiz items are added by task 22, so they are
        reported in ``missing`` without failing.
        """
        course = self.course
        rows: list[OutcomeCoverage] = []
        for outcome in course.learning_outcomes:
            is_course = outcome.id in self.outcome_links
            refs = {outcome.id, *self.outcome_links.get(outcome.id, [])}
            lessons = [x.id for x in course.lessons if refs & set(x.learning_outcome_ids)]
            questions = [
                q.id
                for s in course.seasons
                for q in s.quiz.questions
                if refs & set(q.learning_outcome_ids)
            ]
            projects = [s.number for s in course.seasons if refs & set(s.project.learning_outcome_ids)]
            capstone = bool(refs & set(course.capstone.learning_outcome_ids))
            missing = []
            if not lessons:
                missing.append("lesson")
            if not questions:
                missing.append("quiz item")
            if not projects and not capstone:
                missing.append("practice task")
            rows.append(
                OutcomeCoverage(
                    outcome_id=outcome.id,
                    description=outcome.description,
                    level="course" if is_course else "lesson",
                    lesson_ids=lessons,
                    quiz_question_ids=questions,
                    project_seasons=projects,
                    capstone=capstone,
                    missing=missing,
                )
            )
        rows.sort(key=lambda r: r.level != "course")  # stable: course outcomes first
        return rows


# -------------------------------------------------------------------- helpers


@dataclass(frozen=True)
class _Unit:
    """One future lesson: a concept (or one part of a split concept)."""

    concept: Concept
    part: int  # 0-based
    parts: int
    group: int  # effective category index


def _is_practical(concept: Concept) -> bool:
    words = set(_WORD.findall(f"{concept.name} {concept.category}".lower()))
    words |= {w for word in list(words) for w in word.split("-")}
    return bool(words & PRACTICE_WORDS)


# ---------------------------------------------- default demo / practice plans

# Domains where a real, recorded screen session is something we can produce.
SCREEN_DOMAINS = frozenset({"software", "cloud", "data", "security"})
# Domains that use code and terminal practice (Requirement 5.4).
CODE_DOMAINS = {"software", "cloud", "data", "security"}
CODE_MODALITIES = frozenset({"terminal_sandbox", "code_sandbox"})
# Hands-on modality used when a domain has no code or listed non-code practice.
FALLBACK_HANDS_ON_MODALITY = "problem_set"
# TopicMap.practice_style (ddi_ai.agents.domains) -> default hands-on modality.
PRACTICE_STYLE_MODALITY = {
    "sandbox": "terminal_sandbox",
    "problem_sets": "problem_set",
    "lab_simulation": "lab_simulation",
    "case_analysis": "case_analysis",
    "scenario_roleplay": "scenario_chat",
    "essay_discussion": "document_task",
    "worked_exercises": "problem_set",
}
PHYSICAL_PRACTICE_NOTE = (
    "This is a physical skill: practice it in person, with proper equipment and qualified supervision. "
    "The online course cannot check physical technique."
)


# Online practice that never pretends to check a physical technique.
PHYSICAL_SAFE_MODALITIES = frozenset({"simulation", "scenario_chat", "quiz_only", "document_task"})


def default_practice_modality(topic_map: TopicMap) -> str:
    """Hands-on modality for practical lessons.

    Physical-skill subjects always get ``simulation`` unless the topic map lists
    a physical-safe modality; otherwise see :func:`_hands_on_modality`.
    """
    modality = _hands_on_modality(topic_map)
    if getattr(topic_map, "physical_skill", False) and modality not in PHYSICAL_SAFE_MODALITIES:
        listed = getattr(topic_map, "practice_modalities", None) or []
        safe = [m for m in listed if m in PHYSICAL_SAFE_MODALITIES and m not in NO_HANDS_ON_MODALITIES]
        return safe[0] if safe else "simulation"
    return modality


def _allows_modality(modality: str, domain: str) -> bool:
    """Code and terminal modalities need a code domain (Requirement 5.4)."""
    return domain in CODE_DOMAINS or modality not in CODE_MODALITIES


def _hands_on_modality(topic_map: TopicMap) -> str:
    """Topic map modalities, else practice style, else domain.

    Code and terminal modalities are only returned for a :data:`CODE_DOMAINS` topic.
    """
    domain = topic_map.domain
    for modality in getattr(topic_map, "practice_modalities", None) or []:
        if (
            modality in PRACTICE_MODALITIES
            and modality not in NO_HANDS_ON_MODALITIES
            and _allows_modality(modality, domain)
        ):
            return modality
    style = getattr(topic_map, "practice_style", None)
    if style in PRACTICE_STYLE_MODALITY:
        modality = PRACTICE_STYLE_MODALITY[style]
        if modality == "terminal_sandbox" and domain == "data":
            modality = "code_sandbox"
        if _allows_modality(modality, domain):
            return modality
    if domain in SCREEN_DOMAINS:
        return "code_sandbox" if domain == "data" else "terminal_sandbox"
    return FALLBACK_HANDS_ON_MODALITY


def default_demo(practical: bool) -> DemoPlan:
    """Never claims footage: worked examples for practical lessons, slides otherwise."""
    if practical:
        return DemoPlan(kind="worked_example", rationale="engine default: step-by-step worked example")
    return DemoPlan(kind="slides", rationale="engine default: concept explained on slides")


def default_practice(
    practical: bool, modality: str, outcome: str, *, domain: str, physical: bool = False
) -> PracticePlan:
    """Rubric-graded hands-on task for practical lessons, the season quiz otherwise.

    A code or terminal ``modality`` outside :data:`CODE_DOMAINS` falls back to
    :data:`FALLBACK_HANDS_ON_MODALITY` (Requirement 5.4).
    """
    if not practical:
        return PracticePlan(modality="quiz_only", rationale="theory lesson: checked by the season quiz")
    if modality not in PRACTICE_MODALITIES or not _allows_modality(modality, domain):
        modality = FALLBACK_HANDS_ON_MODALITY
    return PracticePlan(
        modality=modality,
        rationale="engine default from the subject's practice style; the Curriculum Architect refines it",
        task=f"Practice: {outcome}.",
        auto_validatable=False,
        rubric=[f"Correctly does: {outcome}", "Explains each step and why it is needed"],
        physical_practice_note=PHYSICAL_PRACTICE_NOTE if physical else None,
    )


def _first_words(text: str, n: int = MAX_THUMBNAIL_TITLE_WORDS) -> str:
    return " ".join(text.split()[:n])


def _course_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:255].rstrip("-")
    return slug or "course"


def _unique_id(prefix: str, raw: str, used: set[str]) -> str:
    base = f"{prefix}-{raw}"[:64].rstrip("-._")
    candidate, n = base, 2
    while candidate in used:
        suffix = f"-{n}"
        candidate = base[: 64 - len(suffix)].rstrip("-._") + suffix
        n += 1
    used.add(candidate)
    return candidate


def _join_names(names: Sequence[str], limit: int = 4) -> str:
    shown = list(names[:limit])
    text = ", ".join(shown)
    if len(names) > limit:
        text += f" and {len(names) - limit} more"
    return text


def _segment_cost(units: Sequence[_Unit], a: int, b: int, mean: float) -> float:
    groups = {u.group for u in units[a:b]}
    cost = MERGE_COST * (len(groups) - 1)
    if a > 0:
        if units[a - 1].group == units[a].group:
            cost += SPLIT_COST
        if units[a - 1].concept.id == units[a].concept.id:
            cost += CONCEPT_CUT_COST
    return cost + BALANCE_COST * ((b - a) - mean) ** 2


def _partition(
    units: Sequence[_Unit], k_min: int, k_max: int, size_min: int, size_max: int
) -> list[tuple[int, int]]:
    """Contiguous seasons ``[(start, end), ...]`` minimizing :func:`_segment_cost`."""
    n = len(units)
    n_groups = len({u.group for u in units})
    best: tuple[tuple[float, int, int], list[tuple[int, int]]] | None = None
    inf = float("inf")
    for k in range(k_min, k_max + 1):
        if not k * size_min <= n <= k * size_max:
            continue
        mean = n / k
        dp = [[inf] * (n + 1) for _ in range(k + 1)]
        back = [[-1] * (n + 1) for _ in range(k + 1)]
        dp[0][0] = 0.0
        for j in range(1, k + 1):
            for i in range(j * size_min, min(j * size_max, n) + 1):
                for size in range(size_min, size_max + 1):
                    a = i - size
                    if a < 0 or dp[j - 1][a] == inf:
                        continue
                    cost = dp[j - 1][a] + _segment_cost(units, a, i, mean)
                    if cost < dp[j][i] - 1e-9:
                        dp[j][i], back[j][i] = cost, a
        if dp[k][n] == inf:
            continue
        segments: list[tuple[int, int]] = []
        i = n
        for j in range(k, 0, -1):
            a = back[j][i]
            segments.append((a, i))
            i = a
        segments.reverse()
        key = (round(dp[k][n], 6), abs(k - n_groups), k)
        if best is None or key < best[0]:
            best = (key, segments)
    if best is None:  # pragma: no cover - callers check the unit count first
        raise CurriculumError(f"cannot partition {n} lessons into {k_min}-{k_max} seasons")
    return best[1]


# --------------------------------------------------------------------- engine


class CurriculumEngine:
    """Deterministic topic map -> course planner (see module docstring)."""

    def generate_curriculum(
        self,
        topic_map: TopicMap,
        constraints: CurriculumConstraints | None = None,
        *,
        slug: str | None = None,
        title: str | None = None,
    ) -> CurriculumPlan:
        c = constraints or CurriculumConstraints()
        notes: list[str] = []
        cat_index = {name: i for i, name in enumerate(topic_map.categories)}

        # 1. scope ------------------------------------------------------------
        excluded = [
            ExcludedConcept(id=x.id, name=x.name, category=x.category, suggested_home=x.suggested_home)
            for x in topic_map.concepts
            if x.out_of_scope and not c.include_out_of_scope
        ]
        forced = set(c.exclude_concept_ids) - {e.id for e in excluded}
        excluded += [
            ExcludedConcept(
                id=x.id, name=x.name, category=x.category, suggested_home=x.suggested_home, reason="excluded"
            )
            for x in topic_map.concepts
            if x.id in forced
        ]
        excluded_ids = {x.id for x in excluded}
        concepts = [x for x in topic_map.concepts if x.id not in excluded_ids]
        if not concepts:
            raise CurriculumError("the topic map has no in-scope concepts")
        by_id = {x.id: x for x in concepts}
        original_index = {x.id: i for i, x in enumerate(topic_map.concepts)}
        prereqs: dict[str, list[str]] = {}
        for x in concepts:
            prereqs[x.id] = [p for p in x.prerequisites if p in by_id]
            for p in x.prerequisites:
                if p in excluded_ids:
                    home = topic_map.concept(p).suggested_home
                    kind = "excluded" if p in forced else "out-of-scope"
                    notes.append(
                        f"{x.id!r} depends on {kind} {p!r}"
                        + (f" (suggested home: {home})" if home else "")
                        + "; that prerequisite is assumed, not taught"
                    )

        # 2. global topological order (graphlib, deterministic tie-break) -----
        sorter = TopologicalSorter(prereqs)
        try:
            sorter.prepare()
        except CycleError as exc:  # pragma: no cover - TopicMap rejects cycles
            raise CurriculumError(f"prerequisite cycle: {exc.args[1]}") from exc

        def rank(cid: str) -> tuple[int, int, int]:
            x = by_id[cid]
            return (cat_index[x.category], DIFFICULTY_RANK[x.difficulty], original_index[cid])

        heap = [(rank(cid), cid) for cid in sorter.get_ready()]
        heapq.heapify(heap)
        topo: list[str] = []
        while heap:
            _, cid = heapq.heappop(heap)
            topo.append(cid)
            sorter.done(cid)
            for nxt in sorter.get_ready():
                heapq.heappush(heap, (rank(nxt), nxt))
        position = {cid: i for i, cid in enumerate(topo)}

        # 3. effective category: never before a prerequisite -------------------
        effective: dict[str, int] = {}
        for cid in topo:
            own = cat_index[by_id[cid].category]
            eff = max([own, *(effective[p] for p in prereqs[cid])])
            effective[cid] = eff
            if eff != own:
                blocker = max(prereqs[cid], key=lambda p: (effective[p], position[p]))
                notes.append(
                    f"moved {cid!r} from {by_id[cid].category!r} to {topic_map.categories[eff]!r} "
                    f"because it depends on {blocker!r}"
                )
        ordered = sorted(topo, key=lambda cid: (effective[cid], position[cid]))

        # 4. lesson splitting, only to reach the minimum structure --------------
        min_units = c.min_content_seasons * c.min_lessons_per_season
        max_units = c.max_content_seasons * c.max_lessons_per_season
        if len(ordered) > max_units:
            raise CurriculumError(
                f"{len(ordered)} in-scope concepts exceed the maximum of {max_units} lessons "
                f"({c.max_content_seasons} seasons x {c.max_lessons_per_season}); split the program "
                "into several courses or mark advanced concepts out of scope"
            )
        if len(ordered) * MAX_PARTS_PER_CONCEPT < min_units:
            raise CurriculumError(
                f"only {len(ordered)} in-scope concepts; at least "
                f"{-(-min_units // MAX_PARTS_PER_CONCEPT)} are needed to fill "
                f"{c.min_content_seasons} seasons x {c.min_lessons_per_season} lessons "
                "(ask the researcher for a deeper topic map)"
            )
        parts = {cid: 1 for cid in ordered}
        extra = min_units - len(ordered)
        if extra > 0:
            candidates = sorted(
                ordered,
                key=lambda cid: (
                    -DIFFICULTY_RANK[by_id[cid].difficulty],
                    not _is_practical(by_id[cid]),
                    position[cid],
                ),
            )
            for target_parts in range(2, MAX_PARTS_PER_CONCEPT + 1):
                for cid in candidates:
                    if extra == 0:
                        break
                    parts[cid] = target_parts
                    extra -= 1
            split = [cid for cid in ordered if parts[cid] > 1]
            notes.append(
                f"split {len(split)} concept(s) into multiple lessons to reach "
                f"{c.min_content_seasons} seasons x {c.min_lessons_per_season} lessons: {', '.join(split)}"
            )
        units = [
            _Unit(by_id[cid], part, parts[cid], effective[cid])
            for cid in ordered
            for part in range(parts[cid])
        ]

        # 5. outcomes (backward design: defined before lessons) ----------------
        used_ids: set[str] = set()
        course_outcomes: list[LearningOutcome] = []
        outcome_links: dict[str, list[str]] = {}
        lesson_outcome: dict[str, LearningOutcome] = {}
        for cid in ordered:
            x = by_id[cid]
            verb = OUTCOME_VERBS[x.difficulty][1 if _is_practical(x) else 0]
            lesson_outcome[cid] = LearningOutcome(
                id=_unique_id("lo", cid, used_ids),
                description=f"{verb} {x.name}",
                bloom_level=BLOOM[verb],
            )
        for category in topic_map.categories:
            members = [cid for cid in ordered if by_id[cid].category == category]
            if not members:
                continue
            top = max(DIFFICULTY_RANK[by_id[m].difficulty] for m in members)
            verb = OUTCOME_VERBS[("beginner", "intermediate", "advanced")[top]][0]
            outcome = LearningOutcome(
                id=_unique_id("co", slugify(category, fallback="category"), used_ids),
                description=(
                    f"{verb} {category} in {topic_map.resolved_name}: "
                    f"{_join_names([by_id[m].name for m in members])}"
                ),
                bloom_level=BLOOM[verb],
                component_ids=[lesson_outcome[m].id for m in members],
            )
            course_outcomes.append(outcome)
            outcome_links[outcome.id] = [lesson_outcome[m].id for m in members]

        # 6. durations ---------------------------------------------------------
        lo_min, lo_max = c.min_lesson_minutes, c.max_lesson_minutes
        base = [
            (SPLIT_MINUTES if u.parts > 1 else BASE_MINUTES)[u.concept.difficulty] for u in units
        ]
        durations = [min(max(d, lo_min), lo_max) for d in base]
        if c.target_total_hours is not None:
            target = round(c.target_total_hours * 60)
            factor = target / sum(base)
            durations = [min(max(round(d * factor), lo_min), lo_max) for d in base]
            diff = target - sum(durations)
            step = 1 if diff > 0 else -1
            changed = True
            while diff and changed:
                changed = False
                for i, d in enumerate(durations):
                    if not diff:
                        break
                    if lo_min <= d + step <= lo_max:
                        durations[i] = d + step
                        diff -= step
                        changed = True
            if diff:
                notes.append(
                    f"target of {c.target_total_hours:g} h is not reachable with {len(units)} lessons of "
                    f"{lo_min}-{lo_max} min; total is {sum(durations) / 60:.2f} h"
                )
        total_hours = sum(durations) / 60
        if c.target_total_hours is None and not GUIDELINE_HOURS[0] <= total_hours <= GUIDELINE_HOURS[1]:
            notes.append(
                f"total runtime {total_hours:.2f} h is outside the {GUIDELINE_HOURS[0]:g}-"
                f"{GUIDELINE_HOURS[1]:g} h guideline; pass target_total_hours to rescale"
            )

        # 7. seasons and lessons ----------------------------------------------
        segments = _partition(
            units,
            c.min_content_seasons,
            c.max_content_seasons,
            c.min_lessons_per_season,
            c.max_lessons_per_season,
        )
        group_seasons: dict[int, list[int]] = {}
        for s_index, (a, b) in enumerate(segments):
            for g in dict.fromkeys(u.group for u in units[a:b]):
                group_seasons.setdefault(g, []).append(s_index)

        hands_on_modality = default_practice_modality(topic_map)
        physical = bool(getattr(topic_map, "physical_skill", False))
        first_lesson: dict[str, str] = {}
        concept_to_lessons: dict[str, list[str]] = {}
        seasons: list[Season] = []
        for s_index, (a, b) in enumerate(segments):
            number = s_index + 1
            names = []
            for g in dict.fromkeys(u.group for u in units[a:b]):
                name = topic_map.categories[g]
                if len(group_seasons[g]) > 1:
                    name += f" (Part {group_seasons[g].index(s_index) + 1})"
                names.append(name)
            season_title = " & ".join(names)

            lessons: list[Lesson] = []
            for m, unit in enumerate(units[a:b], start=1):
                x = unit.concept
                lesson_id = Lesson.make_id(number, m)
                practical_concept = _is_practical(x)
                if unit.parts == 1:
                    lesson_title = x.name
                    ltype: LessonType = "hands-on" if practical_concept else "theory"
                else:
                    suffix, ltype = SPLIT_LABELS[practical_concept][unit.parts][unit.part]
                    lesson_title = f"{x.name}: {suffix}"
                if number == 1 and m == 1:
                    ltype = "intro"
                lesson_prereqs = [first_lesson[p] for p in prereqs[x.id]]
                if unit.part > 0:
                    lesson_prereqs.append(concept_to_lessons[x.id][-1])
                lessons.append(
                    Lesson(
                        id=lesson_id,
                        title=lesson_title,
                        short_title=_first_words(lesson_title),
                        type=ltype,
                        practical=ltype in PRACTICAL_TYPES,
                        duration_minutes=durations[a + m - 1],
                        summary=x.summary or None,
                        learning_outcome_ids=[lesson_outcome[x.id].id],
                        prerequisites=list(dict.fromkeys(lesson_prereqs)),
                        demo=default_demo(ltype in PRACTICAL_TYPES),
                        practice=default_practice(
                            ltype in PRACTICAL_TYPES,
                            hands_on_modality,
                            lesson_outcome[x.id].description,
                            domain=topic_map.domain,
                            physical=physical,
                        ),
                    )
                )
                first_lesson.setdefault(x.id, lesson_id)
                concept_to_lessons.setdefault(x.id, []).append(lesson_id)

            season_outcomes = list(dict.fromkeys(lesson_outcome[u.concept.id].id for u in units[a:b]))
            descriptions = list(
                dict.fromkeys(lesson_outcome[u.concept.id].description for u in units[a:b])
            )
            season_concepts = list(dict.fromkeys(u.concept.name for u in units[a:b]))
            seasons.append(
                Season(
                    number=number,
                    title=season_title,
                    short_title=_first_words(season_title),
                    summary=f"{len(lessons)} lessons: {', '.join(season_concepts)}",
                    lessons=lessons,
                    quiz=Quiz(title=f"Season {number} quiz"),
                    project=Project(
                        title=f"Season {number} project: {season_title}",
                        brief="Practice: " + "; ".join(descriptions) + ".",
                        learning_outcome_ids=season_outcomes,
                    ),
                )
            )

        capstone_title = f"Capstone: {topic_map.resolved_name}"
        capstone = Capstone(
            season_number=len(seasons) + 1,
            title=capstone_title,
            short_title=_first_words(capstone_title),
            brief="Build a final project that shows you can: "
            + "; ".join(o.description for o in course_outcomes)
            + ".",
            learning_outcome_ids=[o.id for o in course_outcomes],
        )
        notes.append(
            "season quizzes have no questions yet; the Assessment Designer (task 22) adds them"
        )
        notes.append(
            "season projects and the capstone are placeholders built from outcome texts; "
            "the Assessment Designer replaces them"
        )

        # 8. course (constructed via the model so every validator runs) --------
        lesson_outcomes_in_order = [lesson_outcome[cid] for cid in sorted(ordered, key=lambda i: first_lesson[i])]
        try:
            course = Course(
                slug=slug or _course_slug(topic_map.resolved_name),
                title=title or f"{topic_map.resolved_name}: Complete Course",
                program_name=topic_map.program_name[:255],
                level=c.level,
                status="planning",
                learning_outcomes=[*course_outcomes, *lesson_outcomes_in_order],
                seasons=seasons,
                capstone=capstone,
                created_at=topic_map.created_at,
                updated_at=topic_map.created_at,
            )
        except ValidationError as exc:  # pragma: no cover - indicates an engine bug
            raise CurriculumError(f"generated course failed validation: {exc}") from exc

        return CurriculumPlan(
            course=course,
            excluded=excluded,
            notes=notes,
            concept_to_lessons=concept_to_lessons,
            outcome_links=outcome_links,
        )


# ------------------------------------------------------------------------ CLI


def _load_latest(slug: str) -> tuple[TopicMap, str]:
    from ddi_ai.storage.files import get_storage

    storage = get_storage()
    prefix = f"research/{slugify(slug, fallback='program')}"
    keys = [k for k in storage.list(prefix) if k.endswith("/topic_map.json")]
    if not keys:
        raise CurriculumError(
            f"no topic_map.json under {prefix!r}; run "
            f'`python -m ddi_ai.agents.researcher --program "{slug}"` first'
        )
    key = max(keys)  # timestamp directories sort chronologically
    return TopicMap.from_json(storage.read_bytes(key)), key


def _render(plan: CurriculumPlan, source: str) -> str:
    course = plan.course
    out = [
        f"{course.title}  (slug {course.slug}, level {course.level or '-'}, from {source})",
        f"{course.total_seasons} seasons incl. capstone, {len(course.lessons)} lessons, "
        f"{course.total_minutes} min ({course.total_minutes / 60:.2f} h)",
        "",
    ]
    for season in course.seasons:
        out.append(f"S{season.number:02d} {season.title}  ({len(season.lessons)} lessons, {season.duration_minutes} min)")
        for lesson in season.lessons:
            prereq = f"  <- {', '.join(lesson.prerequisites)}" if lesson.prerequisites else ""
            out.append(
                f"  {lesson.id}  {lesson.duration_minutes:>2}m  [{lesson.type}] {lesson.title}{prereq}"
            )
    out.append(f"S{course.capstone.season_number:02d} {course.capstone.title}")
    if plan.excluded:
        out += ["", "Excluded (out of scope):"]
        out += [
            f"  - {x.id}: {x.name}" + (f" -> {x.suggested_home}" if x.suggested_home else "")
            for x in plan.excluded
        ]
    if plan.notes:
        out += ["", "Notes:"] + [f"  - {n}" for n in plan.notes]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Plan a course from a researcher topic map.")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--topic-map", type=Path, help="path to a topic_map.json file")
    src.add_argument("--latest", metavar="SLUG", help="newest research/<slug>/*/topic_map.json in storage")
    parser.add_argument("--level", choices=["beginner", "intermediate", "advanced"], default=None)
    parser.add_argument("--hours", type=float, default=None, help="target total hours")
    parser.add_argument("--include-out-of-scope", action="store_true")
    parser.add_argument("--json", action="store_true", help="print the full plan as JSON")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        if args.topic_map is not None:
            topic_map = TopicMap.from_json(args.topic_map.read_bytes())
            source = str(args.topic_map)
        else:
            topic_map, source = _load_latest(args.latest)
        constraints = CurriculumConstraints(
            level=args.level,
            target_total_hours=args.hours,
            include_out_of_scope=args.include_out_of_scope,
        )
        plan = CurriculumEngine().generate_curriculum(topic_map, constraints)
    except (CurriculumError, ValidationError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(plan.to_json() if args.json else _render(plan, source))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "CurriculumConstraints",
    "CurriculumEngine",
    "CurriculumError",
    "CODE_DOMAINS",
    "CurriculumPlan",
    "ExcludedConcept",
    "OutcomeCoverage",
    "PHYSICAL_PRACTICE_NOTE",
    "PHYSICAL_SAFE_MODALITIES",
    "SCREEN_DOMAINS",
    "default_demo",
    "default_practice",
    "default_practice_modality",
]
