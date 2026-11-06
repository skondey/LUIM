"""Preservation tests, spec ``author-voice-and-video-quality-fix``, Property 2 (bugfix.md 3.17).

Lessons that are not Hands_On_Lessons, and lessons that teach a physical skill, keep:

* no Demo_Share target and no demo-share warning (parent Req 30.8);
* no demo-presence check (the gate the fix adds must not fail them);
* the same EDL: every section rendered as its slide / animation shot, no fallback, no demo clip;
* never a ``screen_capture`` demo for a physical skill.

Observed on the unfixed code (read, not run):

* ``build_edl`` (``ddi_ai/agents/video_producer.py``) renders ``slide`` and ``animation``
  shots as ``render = slide | animation`` with ``fallback = None``, frame spans
  ``round(end * fps) - round(start * fps)`` on the script timeline, then an ``outro``.
* ``demo_issues`` returns ``[]`` for non-technical or physical-skill scripts.
* ``screen_capture_sections`` (``ddi_ai/agents/demo_engineer.py``) returns ``[]`` for
  non-technical or physical-skill scripts, so the Demo_Engineer records nothing for them.
* ``is_demo_policy_stale`` (``ddi_ai/visuals/rerender.py``) is False for them (never rewritten).
* ``safe_demo`` (``ddi_ai/agents/scriptwriter.py``) replaces a physical skill's
  ``screen_capture`` demo with ``worked_example`` and keeps every other demo unchanged.

Offline: tmp_path storage, no Docker, no LLM, no network.
"""

from __future__ import annotations

import functools
from collections.abc import Mapping
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.agents.demo_engineer import screen_capture_sections
from ddi_ai.agents.scriptwriter import (
    LessonScriptDocument,
    ScriptSection,
    demo_issues,
    is_technical,
    safe_demo,
)
from ddi_ai.agents.video_producer import build_edl
from ddi_ai.curriculum.engine import CurriculumEngine
from ddi_ai.models.course import DemoPlan, Lesson
from ddi_ai.models.practice import DEMO_KINDS
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.visuals import demo_share
from ddi_ai.visuals.demo_share import demo_share_warning, measured_demo_share
from ddi_ai.visuals.rerender import is_demo_policy_stale
from tests.unit.author_fix_helpers import SLUG, make_course
from tests.unit.test_scriptwriter import KNIFE_CONCEPTS, make_map

FPS = 30
# Lesson types that are not Hands_On_Lessons (design glossary: type hands-on, or technical script).
CONCEPT_TYPES = ("intro", "theory", "review", "summary")
ALL_TYPES = ("intro", "theory", "hands-on", "demo", "lab", "review", "summary")
NON_SCREEN_DEMOS = ("worked_example", "slides", "animation", "none")
WORDS = ("contract", "offer", "grip", "blade", "board", "accept", "rule", "cut", "slow", "steady", "notice")
targets = st.floats(min_value=0.0, max_value=0.95, allow_nan=False, allow_infinity=False)


def gate_passed(result: Any) -> Any:
    if result is None:
        return None
    if isinstance(result, Mapping):
        return result.get("passed")
    return getattr(result, "passed", None)


# ------------------------------------------------------------------ builders


def script_doc(
    lesson_id: str,
    spec: list[tuple[str, str, str, float]],
    *,
    lesson_type: str,
    physical: bool,
    demo_kind: str = "worked_example",
) -> LessonScriptDocument:
    """A non-technical script; ``spec`` is ``(section, shot, narration, seconds)`` per shot."""
    sections, t = [], 0.0
    for i, (name, shot, text, seconds) in enumerate(spec, start=1):
        start, end = round(t, 1), round(t + seconds, 1)
        attrs = {"section": name, "shot": shot, **({"demo": demo_kind} if name == "demo" else {})}
        sections.append(ScriptSection(
            id=f"shot_{i:02d}", section=name, shot=shot, attrs=attrs, start_seconds=start, end_seconds=end,
            narration=text, word_count=len(text.split()),
        ))  # fmt: skip
        t = end
    return LessonScriptDocument(
        course_slug=SLUG, course_title="Course", lesson_id=lesson_id, lesson_title="A lesson", lesson_type=lesson_type,
        template="theory.md", domain="trades" if physical else "law", technical=False, physical_skill=physical,
        words_per_minute=150, planned_seconds=int(t), estimated_seconds=t, sections=sections,
    )  # fmt: skip


@st.composite
def non_hands_on_scripts(draw) -> LessonScriptDocument:
    physical = draw(st.booleans())
    lesson_type = draw(st.sampled_from(ALL_TYPES if physical else CONCEPT_TYPES))
    names = ["title_card", "concept"]
    if draw(st.booleans()):
        names.append("demo")
    if physical or draw(st.booleans()):
        names.append("exercise")
    names.append("summary")
    spec = []
    for name in names:
        shot = draw(st.sampled_from(("slide", "animation")))
        text = " ".join(draw(st.lists(st.sampled_from(WORDS), min_size=0, max_size=30)))
        text = (text.capitalize() + ".") if text else ""
        seconds = draw(st.integers(min_value=5, max_value=600)) / 10
        spec.append((name, shot, text, seconds))
    lesson_id = Lesson.make_id(draw(st.integers(1, 7)), draw(st.integers(1, 4)))
    return script_doc(lesson_id, spec, lesson_type=lesson_type, physical=physical,
                      demo_kind=draw(st.sampled_from(NON_SCREEN_DEMOS)))  # fmt: skip


# ------------------------------------------------------------------ 3.17 identical EDL, no target


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(doc=non_hands_on_scripts(), outro_seconds=st.integers(0, 5), target=targets)
def test_non_hands_on_lessons_keep_their_edl_and_have_no_demo_share_target(doc, outro_seconds, target):
    """**Validates: Requirements 3.17** (Property 2)."""
    edl = build_edl(doc, fps=FPS, outro_seconds=outro_seconds)

    body = [e for e in edl.entries if e.render != "outro"]
    assert [e.id for e in body] == [s.id for s in doc.sections]
    for entry, section in zip(body, doc.sections, strict=True):
        assert entry.render == ("animation" if section.shot == "animation" else "slide")
        assert entry.fallback is None and entry.warnings == []
        assert getattr(entry, "fallback_kind", None) is None  # nothing blocking, nothing "missing"
        assert entry.start_frame == round(section.start_seconds * FPS)
        assert entry.frames == round(section.end_seconds * FPS) - round(section.start_seconds * FPS)
        assert all(c.kind == "slide" and c.source is None for c in entry.clips)  # no recorded media
    outro = [e for e in edl.entries if e.render == "outro"]
    assert len(outro) == (1 if outro_seconds else 0)
    assert edl.total_frames == round(doc.sections[-1].end_seconds * FPS) + outro_seconds * FPS
    assert edl.timing_source == "script" and edl.narration is False
    assert not any("demo" in w.lower() or "screen capture" in w.lower() for w in edl.warnings)

    # No Demo_Share target, no warning, no demo rebalance, never rewritten as a demo script.
    share = measured_demo_share(edl)
    assert share == 0.0
    assert demo_share_warning(doc.lesson_id, share, target, hands_on=False) is None
    assert demo_issues(doc, target, expect_demo=True) == []
    data = doc.to_dict()
    assert screen_capture_sections(data) == []
    assert is_demo_policy_stale(data, target) is False

    # The demo-presence gate the fix adds must exempt them.
    gate = getattr(demo_share, "demo_presence_gate", None)
    if callable(gate) and not doc.physical_skill:
        lesson = Lesson(id=doc.lesson_id, title=doc.lesson_title, type=doc.lesson_type, duration_minutes=10)
        assert gate_passed(gate(edl.to_dict(), None, lesson)) in (True, None)


@settings(max_examples=50, deadline=None)
@given(doc=non_hands_on_scripts(), shot_index=st.integers(0, 4))
def test_physical_skill_scripts_never_record_a_screen_capture(doc, shot_index):
    """**Validates: Requirements 3.17**: even a stray ``screen_capture`` shot is never recorded."""
    data = doc.to_dict()
    data["physical_skill"] = True
    section = data["sections"][min(shot_index, len(data["sections"]) - 1)]
    section["section"] = "demo"
    section["shot"] = "screen_capture"
    section["attrs"] = {**section["attrs"], "demo": "screen_capture"}
    assert screen_capture_sections(data) == []
    data["technical"] = True  # still a physical skill: no recording
    assert screen_capture_sections(data) == []
    assert is_demo_policy_stale(data, 0.7) is False


# ------------------------------------------------------------------ 3.17 physical skill demo plan


@functools.cache
def knife():
    topic_map = make_map(
        ["Knife basics", "Cuts", "Kitchen practice"], KNIFE_CONCEPTS, name="Knife Skills", domain="trades",
        physical_skill=True,
    )  # fmt: skip
    return topic_map, CurriculumEngine().generate_curriculum(topic_map).course


@st.composite
def demo_plans(draw) -> DemoPlan:
    kind = draw(st.sampled_from(DEMO_KINDS))
    steps = draw(st.lists(st.sampled_from(("Hold the knife", "Curl your fingers", "Rock the blade")), max_size=5))
    return DemoPlan(
        kind=kind, rationale="planned" if kind == "generated_video" else "", steps=steps,
        requires_sandbox_execution=kind == "screen_capture",
    )  # fmt: skip


@settings(max_examples=60, deadline=None)
@given(plan=demo_plans(), index=st.integers(min_value=0))
def test_physical_skill_lessons_never_get_a_screen_capture_demo(plan, index):
    """**Validates: Requirements 3.17**: ``safe_demo`` never returns ``screen_capture`` for a physical skill."""
    topic_map, course = knife()
    base = course.lessons[index % len(course.lessons)]
    lesson = base.model_copy(update={"demo": plan})
    warnings: list[str] = []

    demo = safe_demo(lesson, topic_map, warnings)

    assert demo.kind != "screen_capture"
    assert list(demo.steps) == list(plan.steps)
    if plan.kind == "screen_capture":
        assert demo.kind == "worked_example" and len(warnings) == 1 and lesson.id in warnings[0]
    else:
        assert demo == plan and warnings == []
    assert is_technical(topic_map, lesson) is False


# ------------------------------------------------------------------ 3.17 QA level


async def test_qa_has_no_failing_demo_gate_for_concept_and_physical_skill_lessons(tmp_path):
    """**Validates: Requirements 3.17** (Property 2): no demo-presence check for these lessons."""
    from ddi_ai.agents.qa_critic import QACritic

    concept_id, physical_id = "s01e01", "s01e02"
    physical_lesson = Lesson(
        id=physical_id, title="Knife grip", type="hands-on", duration_minutes=10, learning_outcome_ids=["lo-01"],
        demo=DemoPlan(kind="worked_example", steps=["Hold the knife", "Curl your fingers"]),
    )  # fmt: skip
    storage = LocalFileStorage(tmp_path / "storage")
    course = make_course(lessons={physical_id: physical_lesson})
    storage.save(f"courses/{SLUG}/spec/course.json", course.to_json().encode())
    spec = [("title_card", "slide", "Welcome.", 5.0), ("concept", "slide", "An offer is a promise.", 30.0),
            ("demo", "slide", "Watch the worked example.", 20.0), ("summary", "slide", "That is all.", 5.0)]  # fmt: skip
    docs = {
        concept_id: script_doc(concept_id, spec, lesson_type="theory", physical=False),
        physical_id: script_doc(physical_id, spec, lesson_type="hands-on", physical=True),
    }
    for lid, doc in docs.items():
        storage.save(f"courses/{SLUG}/scripts/{lid}.json", doc.to_json().encode())
        edl = build_edl(doc, fps=FPS)
        assert measured_demo_share(edl) == 0.0
        storage.save(f"courses/{SLUG}/videos/{lid}.edl.json", edl.to_json().encode())

    report = await QACritic(storage, lesson_ids=list(docs)).run(SLUG, write=False)

    failing = [g.gate for g in report.gates if "demo" in g.gate.lower() and not g.passed]
    assert failing == [], f"a demo gate failed a concept or physical-skill lesson: {failing}"
