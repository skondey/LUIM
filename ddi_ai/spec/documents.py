"""SPEC phase documents for a course run (task 7.3, Req 2.6 / 2.7).

Deterministic Markdown renderers: no LLM, no clock, no randomness. Every
statement comes from the :class:`~ddi_ai.models.course.Course`, the
:class:`~ddi_ai.curriculum.engine.CurriculumPlan` or the
:class:`~ddi_ai.agents.research_models.TopicMap`; anything unknown is written
as "to be confirmed" instead of being invented.

* :func:`render_requirements`: introduction, audience, learning outcomes,
  one user story per season with EARS acceptance criteria, safety/review,
  sources and coverage gaps.
* :func:`render_design`: curriculum architecture, lesson matrix, media plan,
  voice plan, sandbox plan, brand theme and Curriculum Architect notes.
* :func:`render_tasks`: ordered ``- [ ]`` checklist with stable ids such as
  ``S01.L03.script``.
* :func:`write_spec`: saves the three documents plus ``course.json``.

Storage location (deviation from tasks.md 7.3, which says
``.kiro/specs/{course-id}/``): course specs are run artifacts, so they are
saved through the configured :class:`~ddi_ai.storage.files.FileStorage` under
``courses/<slug>/spec/``. ``.kiro/specs/`` stays reserved for LUIM's own
development spec.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import Any

from ddi_ai.agents.research_models import TopicMap
from ddi_ai.curriculum.engine import PHYSICAL_PRACTICE_NOTE, CurriculumPlan
from ddi_ai.models.course import NO_HANDS_ON_MODALITIES, Course, Lesson, Season
from ddi_ai.models.practice import DEMO_KINDS, PRACTICE_MODALITIES
from ddi_ai.storage.files import FileStorage

SPEC_DIR = "spec"
DOCUMENT_NAMES: tuple[str, ...] = ("requirements.md", "design.md", "tasks.md", "course.json")
# Practice that runs in an executable environment we provision and validate.
SANDBOX_MODALITIES = frozenset({"terminal_sandbox", "code_sandbox", "spreadsheet_task"})
TBC = "to be confirmed"
NO_FABRICATION = (
    "No fabricated footage: screen captures are recorded from real execution in a sandbox; "
    "slides, animations and worked examples are presented as what they are; generated video "
    "is optional, feature-flagged and never presented as real footage."
)

_TERM = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+#/-]*")
_BLANK_RUNS = re.compile(r"\n{3,}")


# --------------------------------------------------------------- helpers


def _inline(value: Any) -> str:
    """Single-line text (collapses whitespace and newlines)."""
    return " ".join(str(value).split()) if value is not None else ""


def cell(value: Any) -> str:
    """A Markdown table cell: single line, ``|`` escaped, ``-`` when empty."""
    text = _inline(value).replace("|", "\\|")
    return text or "-"


def _table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> list[str]:
    out = [
        "| " + " | ".join(cell(h) for h in headers) + " |",
        "|" + "|".join("---" for _ in headers) + "|",
    ]
    out += ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
    return out


def _finish(lines: Iterable[str]) -> str:
    """Join lines, strip trailing whitespace, collapse blank runs, end with one newline."""
    text = "\n".join(line.rstrip() for line in lines).strip("\n")
    return _BLANK_RUNS.sub("\n\n", text) + "\n"


def _ids(values: Iterable[str]) -> str:
    return ", ".join(values) or "-"


def _lower_first(text: str) -> str:
    text = _inline(text)
    return text[:1].lower() + text[1:] if text else text


def _hours(minutes: int) -> str:
    return f"{minutes / 60:.2f} h"


def _season_outcomes(season: Season) -> list[str]:
    return list(dict.fromkeys(oid for lesson in season.lessons for oid in lesson.learning_outcome_ids))


def _course_outcome_ids(course: Course, plan: CurriculumPlan) -> list[str]:
    linked = set(plan.outcome_links)
    if not linked:
        linked = {o.id for o in course.learning_outcomes if o.id.startswith("co-")}
    return [o.id for o in course.learning_outcomes if o.id in linked]


def _modality(lesson: Lesson) -> str:
    return lesson.practice.modality if lesson.practice is not None else "not planned"


def _is_sandbox(lesson: Lesson) -> bool:
    return lesson.practice is not None and lesson.practice.modality in SANDBOX_MODALITIES


def _is_hands_on(lesson: Lesson) -> bool:
    return lesson.practice is not None and lesson.practice.modality not in NO_HANDS_ON_MODALITIES


def _validated_by(lesson: Lesson) -> str:
    practice = lesson.practice
    if practice is None:
        return f"a check {TBC}"
    hint = _inline(practice.validator_hint).rstrip(".")
    if practice.auto_validatable and hint:
        return f"a validator that checks {hint}"
    if practice.rubric:
        return f"a rubric of {len(practice.rubric)} criteria"
    return f"a check {TBC}"


def _needs_review(topic_map: TopicMap | None) -> bool:
    if topic_map is None:
        return False
    return bool(getattr(topic_map, "review_required", False) or getattr(topic_map, "physical_skill", False))


def lesson_task_id(lesson: Lesson) -> str:
    """Stable task id prefix for a lesson, e.g. ``S01.L03``."""
    return f"S{lesson.season_number:02d}.L{lesson.number:02d}"


def pronunciation_candidates(names: Iterable[str]) -> list[str]:
    """Technical-looking terms in ``names``: tokens with digits or inner capitals (CLI, K8s, OAuth)."""
    found: list[str] = []
    for name in names:
        for token in _TERM.findall(name or ""):
            token = token.strip(".-/")
            if not token:
                continue
            if any(ch.isdigit() for ch in token) or any(ch.isupper() for ch in token[1:]):
                found.append(token)
    return sorted(dict.fromkeys(found), key=lambda t: (t.lower(), t))


def _in_scope_concept_names(topic_map: TopicMap, plan: CurriculumPlan) -> list[str]:
    excluded = {e.id for e in plan.excluded}
    return [c.name for c in topic_map.concepts if c.id not in excluded]


# ------------------------------------------------------- requirements.md


def render_requirements(
    course: Course, topic_map: TopicMap, plan: CurriculumPlan, *, audience: str | None = None
) -> str:
    outcomes = {o.id: o for o in course.learning_outcomes}
    course_ids = _course_outcome_ids(course, plan)
    lessons = course.lessons
    lines: list[str] = [f"# Requirements: {_inline(course.title)}", ""]

    # -- introduction
    lines += ["## Introduction", ""]
    if topic_map.summary.strip():
        lines += [_inline(topic_map.summary), ""]
    lines += [
        f"- Subject: {_inline(topic_map.resolved_name)}",
        f"- Program requested: {_inline(course.program_name)}",
        f"- Domain: {topic_map.domain}",
        f"- Level: {course.level or TBC}",
        f"- Language: {course.language}",
        f"- Structure: {len(course.seasons)} content seasons + capstone ({course.total_seasons} seasons), "
        f"{len(lessons)} lessons, {course.total_minutes} min ({_hours(course.total_minutes)})",
        f"- Synthetic voice disclosure: {_inline(course.synthetic_voice_disclosure)}",
        "",
    ]

    # -- audience
    excluded_ids = {e.id for e in plan.excluded}
    assumed = [
        e for e in plan.excluded
        if any(e.id in c.prerequisites for c in topic_map.concepts if c.id not in excluded_ids)
    ]
    lines += [
        "## Audience and prerequisites",
        "",
        f"- Audience: {_inline(audience or course.audience) or TBC}",
        f"- Learner prerequisites: {', '.join(_inline(p) for p in course.prerequisites) or TBC}",
    ]
    if assumed:
        lines.append(
            "- Assumed, not taught (out of scope): "
            + ", ".join(f"{_inline(e.name)} (`{e.id}`)" for e in assumed)
        )
    lines.append("")

    # -- learning outcomes
    lines += ["## Learning outcomes", "", "### Course-level outcomes", ""]
    for oid in course_ids:
        o = outcomes[oid]
        bloom = f" (Bloom: {o.bloom_level})" if o.bloom_level else ""
        lines.append(f"- `{oid}`: {_inline(o.description)}{bloom}")
    if not course_ids:
        lines.append(f"- {TBC}")
    lines += ["", "### Lesson-level outcomes", ""]
    for season in course.seasons:
        lines += [f"#### Season {season.number}: {_inline(season.title)}", ""]
        for oid in _season_outcomes(season):
            o = outcomes.get(oid)
            taught = [x.id for x in season.lessons if oid in x.learning_outcome_ids]
            text = _inline(o.description) if o else TBC
            lines.append(f"- `{oid}`: {text} (taught in {', '.join(taught)})")
        lines.append("")

    # -- requirements per season
    lines += ["## Requirements", ""]
    req = 0
    for season in course.seasons:
        req += 1
        season_ids = _season_outcomes(season)
        goals = "; ".join(_lower_first(outcomes[o].description) for o in season_ids if o in outcomes)
        lines += [
            f"### Requirement {req}: Season {season.number}, {_inline(season.title)}",
            "",
            f"**User story:** As a learner, I want to work through season {season.number} "
            f"({_inline(season.title)}) so that I can {goals or TBC}.",
            "",
            "#### Acceptance criteria",
            "",
        ]
        n = 0
        for lesson in season.lessons:
            if lesson.learning_outcome_ids:
                n += 1
                noun = "outcome" if len(lesson.learning_outcome_ids) == 1 else "outcomes"
                lines.append(
                    f"{n}. WHEN a learner completes lesson {lesson.id}, THE course SHALL have assessed "
                    f"{noun} {', '.join(lesson.learning_outcome_ids)} via the season {season.number} quiz or project."
                )
            if lesson.practical and _is_hands_on(lesson):
                n += 1
                lines.append(
                    f"{n}. WHERE lesson {lesson.id} is practical, THE lesson SHALL provide "
                    f"{_modality(lesson)} practice validated by {_validated_by(lesson)}."
                )
            if _is_sandbox(lesson):
                n += 1
                lines.append(
                    f"{n}. IF the sandbox validator for lesson {lesson.id} fails, "
                    "THEN the lesson SHALL NOT publish."
                )
            if lesson.demo.kind == "screen_capture":
                n += 1
                lines.append(
                    f"{n}. IF the screen capture for lesson {lesson.id} cannot be recorded from real "
                    "sandbox execution, THEN the lesson SHALL NOT publish."
                )
            if lesson.practice is not None and lesson.practice.physical_practice_note:
                n += 1
                lines.append(
                    f"{n}. WHERE lesson {lesson.id} involves a physical skill, THE lesson SHALL state that "
                    "the technique is practiced in person under qualified supervision."
                )
        n += 1
        project_ids = season.project.learning_outcome_ids or season_ids
        lines += [
            f"{n}. WHEN a learner completes season {season.number}, THE course SHALL assess outcomes "
            f"{_ids(project_ids)} through the season {season.number} quiz and project.",
            "",
        ]

    cap = course.capstone
    req += 1
    goals = "; ".join(_lower_first(outcomes[o].description) for o in course_ids if o in outcomes)
    lines += [
        f"### Requirement {req}: Capstone (season {cap.season_number})",
        "",
        f"**User story:** As a learner, I want to complete the capstone \"{_inline(cap.title)}\" "
        f"so that I can show I can {goals or TBC}.",
        "",
        "#### Acceptance criteria",
        "",
        f"1. WHEN a learner submits the capstone, THE course SHALL assess course outcomes "
        f"{_ids(cap.learning_outcome_ids)}.",
        f"2. THE course SHALL deliver the capstone as the final season (season {cap.season_number}).",
        "",
    ]

    req += 1
    lines += [
        f"### Requirement {req}: Course-wide quality",
        "",
        "**User story:** As a learner, I want every lesson to be accurate, accessible and honest "
        "about how it was made so that I can trust the course.",
        "",
        "#### Acceptance criteria",
        "",
        f"1. THE course SHALL show the synthetic voice disclosure: \"{_inline(course.synthetic_voice_disclosure)}\"",
        "2. WHEN a lesson is published, THE lesson SHALL have captions and a transcript.",
        "3. IF a learning outcome has no lesson, quiz item or practice task, THEN the course SHALL NOT publish.",
        "4. IF a sandbox validator fails, THEN the lesson SHALL NOT publish.",
        "5. IF a factual claim cannot be traced to a listed source, THEN the claim SHALL be flagged for review.",
    ]
    if _needs_review(topic_map):
        lines.append(
            "6. IF a qualified human reviewer has not approved the course, THEN the course SHALL NOT publish."
        )
    lines.append("")

    # -- safety / review
    if _needs_review(topic_map):
        notes = list(getattr(topic_map, "safety_notes", None) or [])
        lines += [
            "## Safety and human review",
            "",
            f"- Qualified human review required: {'yes' if topic_map.review_required else 'no'}",
            f"- Review reason: {_inline(topic_map.review_reason) or TBC}",
            f"- Physical skill: {'yes' if topic_map.physical_skill else 'no'}",
        ]
        if notes:
            lines.append("- Safety notes:")
            lines += [f"  - {_inline(n)}" for n in notes]
        else:
            lines.append(f"- Safety notes: {TBC}")
        if topic_map.physical_skill:
            lines.append(f"- Supervised practice: {PHYSICAL_PRACTICE_NOTE}")
        lines += ["- The course is flagged for qualified human review before publishing.", ""]

    # -- sources
    lines += ["## Sources", ""]
    if topic_map.sources:
        for s in topic_map.sources:
            lines.append(f"- {s.id}: {_inline(s.citation.title) or '(untitled)'} <{s.citation.url}>")
    else:
        lines.append(f"- No sources recorded in the topic map ({TBC}).")
    lines.append("")

    # -- gaps
    lines += ["## Coverage gaps and notes", ""]
    gap_lines: list[str] = []
    for e in plan.excluded:
        home = f"; suggested home: {_inline(e.suggested_home)}" if e.suggested_home else ""
        gap_lines.append(f"- Not covered ({e.reason}): {_inline(e.name)} (`{e.id}`){home}")
    gap_lines += [f"- Scope note: {_inline(n)}" for n in topic_map.scope_notes]
    gap_lines += [f"- Plan note: {_inline(n)}" for n in plan.notes]
    missing = Counter(kind for row in plan.coverage() for kind in row.missing)
    for kind in ("lesson", "quiz item", "practice task"):
        if missing[kind]:
            gap_lines.append(f"- {missing[kind]} outcome(s) have no {kind} yet.")
    lines += gap_lines or ["- None recorded."]
    return _finish(lines)


# -------------------------------------------------------------- design.md


def _brand_lines(course: Course, topic_map: TopicMap, theme: Any, kit: Any) -> list[str]:
    lines = ["## Brand and theme", ""]
    if kit is None:
        try:
            from ddi_ai.brand.kit import load_brand_kit

            kit = load_brand_kit()
        except Exception:  # noqa: BLE001 - the brand kit is optional here
            kit = None
    if theme is None and kit is not None:
        try:
            from ddi_ai.brand.kit import theme_for

            theme = theme_for(kit, topic_map.domain, course.program_name)
        except Exception:  # noqa: BLE001
            theme = None
    if theme is None:
        return lines + [f"- Brand kit not available; subject theme {TBC}.", ""]

    name = getattr(theme, "name", "") or "-"
    label = getattr(theme, "label", None)
    lines += [
        f"- Subject theme: {name}" + (f" ({_inline(label)})" if label else ""),
        f"- Accent colors: {getattr(theme, 'accent', '-')}, {getattr(theme, 'accent_2', '-')}",
        f"- Backgrounds: dark {getattr(theme, 'background_dark', '-')}, "
        f"light {getattr(theme, 'background_light', '-')} "
        f"(default: {getattr(theme, 'default_background', '-')})",
    ]
    if kit is not None:
        try:
            from ddi_ai.brand.kit import pick_logo

            for which in ("dark", "light"):
                background = getattr(theme, f"background_{which}")
                logo = pick_logo(kit, background, theme)
                contrast = f", contrast {logo.contrast:.2f}:1" if logo.contrast is not None else ""
                plate = ", on a light plate" if logo.needs_plate else ""
                lines.append(f"- Logo on the {which} background ({background}): {logo.name} variant{contrast}{plate}")
        except Exception:  # noqa: BLE001
            lines.append(f"- Logo variants: {TBC} (brand kit logos unavailable)")
    return lines + [""]


def render_design(
    course: Course,
    topic_map: TopicMap,
    plan: CurriculumPlan,
    *,
    theme: Any = None,
    architect: Any = None,
    kit: Any = None,
) -> str:
    lessons = course.lessons
    cap = course.capstone
    lines: list[str] = [f"# Design: {_inline(course.title)}", ""]

    lines += [
        "## Overview",
        "",
        f"- Subject: {_inline(topic_map.resolved_name)} (domain: {topic_map.domain})",
        f"- {len(course.seasons)} content seasons + capstone, {len(lessons)} lessons, "
        f"{course.total_minutes} min ({_hours(course.total_minutes)})",
        "- Data model: `course.json` (`ddi_ai.models.course.Course`): course -> seasons -> lessons, "
        "each lesson with a demo plan and a practice plan; one quiz and one project per season; the "
        "capstone is the final season. Learning-outcome ids link lessons, quiz items and projects.",
        "",
    ]

    # -- architecture
    lines += ["## Curriculum architecture", ""]
    rows: list[list[Any]] = [
        [s.number, s.title, len(s.lessons), s.duration_minutes, s.project.title] for s in course.seasons
    ]
    rows.append([cap.season_number, cap.title, "-", "-", "capstone"])
    lines += _table(["Season", "Title", "Lessons", "Minutes", "Project"], rows)
    lines += ["", f"Total: {course.total_minutes} min across {len(lessons)} lessons.", ""]

    # -- lesson matrix
    lines += ["## Lesson matrix", ""]
    lines += _table(
        ["Lesson", "Title", "Type", "Min", "Demo", "Practice", "Auto-validated", "Prerequisites"],
        [
            [
                x.id, x.title, x.type, x.duration_minutes, x.demo.kind, _modality(x),
                "yes" if x.practice is not None and x.practice.auto_validatable else "no",
                _ids(x.prerequisites),
            ]
            for x in lessons
        ],
    )
    lines.append("")

    # -- media plan
    demo_counts = Counter(x.demo.kind for x in lessons)
    screen = [x.id for x in lessons if x.demo.kind == "screen_capture"]
    sandbox_exec = [x.id for x in lessons if x.demo.requires_sandbox_execution]
    generated = [x for x in lessons if x.demo.kind == "generated_video"]
    lines += ["## Media plan", ""]
    lines += _table(["Demo kind", "Lessons"], [[k, demo_counts.get(k, 0)] for k in DEMO_KINDS])
    lines += [
        "",
        f"- Screen capture (real recorded execution): {_ids(screen) if screen else 'none'}",
        f"- Sandbox execution required: {_ids(sandbox_exec) if sandbox_exec else 'none'}",
    ]
    if generated:
        lines.append("- Generated video (optional, feature-flagged):")
        lines += [f"  - {x.id}: {_inline(x.demo.rationale)}" for x in generated]
    else:
        lines.append("- Generated video (optional, feature-flagged): none")
    lines += [f"- {NO_FABRICATION}", ""]

    # -- voice plan
    terms = pronunciation_candidates(_in_scope_concept_names(topic_map, plan))
    lines += [
        "## Voice plan",
        "",
        "- Every lesson is narrated in the enrolled lecturer's cloned voice.",
        "- Consent: an active voice profile with recorded consent is required before any narration "
        "is generated; without it the run stops at VOICE CHECK.",
        f"- Disclosure: {_inline(course.synthetic_voice_disclosure)}",
        "- Pronunciation dictionary: built from the concept names in the topic map.",
        f"  - Subject name: {_inline(topic_map.resolved_name)}",
        "  - Candidate technical terms: "
        + (", ".join(f"`{t}`" for t in terms) if terms else "none detected; add terms during script review"),
        "",
    ]

    # -- sandbox plan
    lines += ["## Sandbox plan", "", "### Lessons by practice modality", ""]
    by_modality: dict[str, list[str]] = {}
    for x in lessons:
        by_modality.setdefault(_modality(x), []).append(x.id)
    order = [*PRACTICE_MODALITIES, "not planned"]
    lines += _table(
        ["Modality", "Sandbox", "Count", "Lessons"],
        [
            [m, "yes" if m in SANDBOX_MODALITIES else "no", len(by_modality[m]), _ids(by_modality[m])]
            for m in order
            if m in by_modality
        ],
    )
    auto = [x for x in lessons if x.practice is not None and x.practice.auto_validatable]
    rubric = [x for x in lessons if x.practice is not None and not x.practice.auto_validatable and x.practice.rubric]
    lines += ["", "### Auto-validated practice", ""]
    if auto:
        lines += _table(
            ["Lesson", "Modality", "Validator checks"],
            [[x.id, _modality(x), x.practice.validator_hint or TBC] for x in auto],  # type: ignore[union-attr]
        )
    else:
        lines.append("- None yet; validators are added when practice is refined.")
    lines += ["", "### Rubric-graded practice", ""]
    if rubric:
        lines += _table(
            ["Lesson", "Modality", "Rubric"],
            [[x.id, _modality(x), "; ".join(x.practice.rubric)] for x in rubric],  # type: ignore[union-attr]
        )
    else:
        lines.append("- None.")
    physical = [x for x in lessons if x.practice is not None and x.practice.physical_practice_note]
    if physical:
        lines += ["", f"- Physical practice note ({_ids(x.id for x in physical)}): {PHYSICAL_PRACTICE_NOTE}"]
    lines.append("")

    # -- brand
    lines += _brand_lines(course, topic_map, theme, kit)

    # -- architect
    if architect is not None:
        changes = list(getattr(architect, "changes", None) or [])
        warnings = list(getattr(architect, "warnings", None) or [])
        gaps = list(getattr(architect, "gaps", None) or [])
        applied = bool(getattr(architect, "draft_applied", False))
        lines += [
            "## Curriculum Architect review",
            "",
            f"- Draft applied: {'yes' if applied else 'no (engine baseline)'}",
        ]
        lines += ["", "### Changes", ""] + ([f"- {_inline(c)}" for c in changes] or ["- None."])
        lines += ["", "### Warnings", ""] + ([f"- {_inline(w)}" for w in warnings] or ["- None."])
        if gaps:
            lines += ["", "### Unresolved coverage gaps", ""]
            for g in gaps:
                why = _inline(getattr(g, "why", "")) or "no reason given"
                lines.append(f"- {_inline(getattr(g, 'name', g))}: {why}")
        lines.append("")
    return _finish(lines)


# --------------------------------------------------------------- tasks.md


def _demo_task(lesson: Lesson) -> str:
    kind = lesson.demo.kind
    if kind == "screen_capture":
        return "Record real command output in the sandbox for the screen capture (no fabricated footage)"
    if kind == "generated_video":
        return f"Optional (feature-flagged): generated video demo ({_inline(lesson.demo.rationale)})"
    text = f"Prepare the {kind.replace('_', ' ')} demo"
    if lesson.demo.requires_sandbox_execution:
        text += " from real sandbox execution"
    return text


def render_tasks(course: Course, plan: CurriculumPlan, *, topic_map: TopicMap | None = None) -> str:
    lines: list[str] = [
        f"# Tasks: {_inline(course.title)}",
        "",
        "Ordered implementation checklist. Task ids are stable (`S01.L03.script`).",
        "",
    ]
    for season in course.seasons:
        sid = f"S{season.number:02d}"
        lines += [f"## Season {season.number}: {_inline(season.title)}", ""]
        for lesson in season.lessons:
            tid = lesson_task_id(lesson)
            practice = lesson.practice
            lines.append(f"- [ ] {tid}: {lesson.id} {_inline(lesson.title)}")
            sub = [
                ("script", f"Write the lesson script ({lesson.duration_minutes} min) grounded in the cited sources"),
                ("narration", "Narrate the script in the lecturer's cloned voice"),
            ]
            if lesson.demo.kind != "none":
                sub.append(("demo", _demo_task(lesson)))
            if _is_sandbox(lesson):
                hint = _inline(practice.validator_hint).rstrip(".") if practice else ""  # type: ignore[union-attr]
                sub += [
                    ("sandbox", f"Build the {practice.modality} environment for the practice task"),  # type: ignore[union-attr]
                    ("validator", f"Write the validator that checks {hint or 'the real end state of the task'}"),
                    ("reference", "Run the reference solution in the sandbox and confirm the validator passes"),
                ]
            elif _is_hands_on(lesson):
                assert practice is not None
                if practice.auto_validatable:
                    check = _inline(practice.validator_hint).rstrip(".") or TBC
                    sub.append(("practice", f"Write the {practice.modality} practice task and its answer check ({check})"))
                else:
                    sub.append(
                        ("practice", f"Write the {practice.modality} practice task and rubric ({len(practice.rubric)} criteria)")
                    )
            sub += [
                ("captions", "Generate captions (SRT and VTT) and the transcript"),
                ("thumbnail", f"Create the thumbnail \"{_inline(lesson.thumbnail_title)}\""),
            ]
            if lesson.learning_outcome_ids:
                sub.append(
                    ("quiz", f"Write quiz items for {', '.join(lesson.learning_outcome_ids)} in the season {season.number} quiz")
                )
            lines += [f"  - [ ] {tid}.{key}: {text}" for key, text in sub]
        lines += [
            f"- [ ] {sid}.quiz: Assemble the season {season.number} quiz "
            f"(outcomes {_ids(_season_outcomes(season))})",
            f"- [ ] {sid}.project: Build the season {season.number} project \"{_inline(season.project.title)}\"",
            "",
        ]

    cap = course.capstone
    lines += [
        f"## Capstone (season {cap.season_number})",
        "",
        f"- [ ] CAP.brief: Finalize the capstone brief \"{_inline(cap.title)}\"",
        f"- [ ] CAP.rubric: Write the capstone rubric for outcomes {_ids(cap.learning_outcome_ids)}",
        "- [ ] CAP.thumbnail: Create the capstone thumbnail",
        "",
        "## Course packaging",
        "",
        "- [ ] COURSE.trailer: Produce the course trailer from finished lessons",
        "- [ ] COURSE.landing: Build the landing page (outcomes, syllabus, voice disclosure)",
        "",
        "## Quality gates",
        "",
        "- [ ] QA.coverage: Every outcome has a lesson, a quiz item and a practice task",
        "- [ ] QA.accuracy: Every factual claim traces to a cited source",
        "- [ ] QA.voice: Narration uses the consented voice and the disclosure is shown",
        "- [ ] QA.video: Videos render, demos are real recordings, audio levels are normalized",
        "- [ ] QA.accessibility: Captions, transcripts, alt text and color contrast checked",
        "- [ ] QA.originality: Scripts and assets are original or properly attributed",
    ]
    if _needs_review(topic_map):
        assert topic_map is not None
        reason = _inline(topic_map.review_reason) or ("physical skill" if topic_map.physical_skill else TBC)
        lines += [
            "",
            "## Human review",
            "",
            f"- [ ] REVIEW.human: Qualified human review before publishing ({reason})",
        ]
    return _finish(lines)


# ---------------------------------------------------------------- writing


def spec_prefix(slug: str) -> str:
    return f"courses/{slug}/{SPEC_DIR}"


def write_spec(
    storage: FileStorage,
    course: Course,
    topic_map: TopicMap,
    plan: CurriculumPlan,
    *,
    theme: Any = None,
    architect: Any = None,
    audience: str | None = None,
    kit: Any = None,
) -> list[str]:
    """Save requirements.md, design.md, tasks.md and course.json; return their keys.

    ``kit`` is the run's Brand_Kit (``PhaseContext.brand_kit``) for the design brand section.
    """
    prefix = spec_prefix(course.slug)
    documents = {
        "requirements.md": render_requirements(course, topic_map, plan, audience=audience),
        "design.md": render_design(course, topic_map, plan, theme=theme, architect=architect, kit=kit),
        "tasks.md": render_tasks(course, plan, topic_map=topic_map),
        "course.json": course.to_json() + "\n",
    }
    return [storage.save(f"{prefix}/{name}", text.encode("utf-8")) for name, text in documents.items()]


__all__ = [
    "DOCUMENT_NAMES",
    "SANDBOX_MODALITIES",
    "cell",
    "lesson_task_id",
    "pronunciation_candidates",
    "render_design",
    "render_requirements",
    "render_tasks",
    "spec_prefix",
    "write_spec",
]
