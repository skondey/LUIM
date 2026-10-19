"""Lesson script template system (task 9.1, Req 3.4)."""

from __future__ import annotations

from typing import get_args

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from ddi_ai.curriculum.engine import PHYSICAL_PRACTICE_NOTE, PRACTICAL_TYPES
from ddi_ai.models.course import DemoPlan, LearningOutcome, Lesson, LessonType, PracticePlan
from ddi_ai.models.practice import DEMO_KINDS, PRACTICE_MODALITIES
from ddi_ai.templates.lesson_scripts import (
    DEMO_GUIDANCE,
    DEMO_HEADINGS,
    DEMO_SHOT,
    FAMILY_TEMPLATES,
    ILLUSTRATION_NOTE,
    LESSON_TYPE_FAMILY,
    PRACTICE_GUIDANCE,
    SECTION_ORDER,
    SHOT_KINDS,
    TEMPLATE_DIR,
    CodeSample,
    ConceptPoint,
    LessonScriptContext,
    LessonTemplateError,
    MissingTemplateVariableError,
    parse_section_markers,
    render_lesson_script,
    render_template,
    select_template,
    template_family,
)

# ------------------------------------------------------------------ fixtures


def docker_ctx(**overrides) -> LessonScriptContext:
    """IT lesson: terminal sandbox, recorded screen demo, code samples."""
    data = {
        "course_title": "Docker from Zero",
        "lesson_id": "s02e03",
        "lesson_title": "Persisting Data with Volumes",
        "lesson_type": "hands-on",
        "practical": True,
        "duration_minutes": 10,
        "hook": "Containers forget everything when they stop. Volumes fix that.",
        "objectives": ["Create and mount a named volume"],
        "concepts": [
            ConceptPoint(
                heading="What a volume is",
                explanation="A volume is storage managed by Docker that outlives a container.",
            )
        ],
        "demo": DemoPlan(
            kind="screen_capture",
            requires_sandbox_execution=True,
            steps=["Create a volume", "Run a container with the volume mounted"],
        ),
        "demo_samples": [
            CodeSample(
                language="bash",
                code="docker volume create app-data\ndocker run -d -v app-data:/data alpine sleep 600",
                caption="Commands used in the demo",
            )
        ],
        "practice": PracticePlan(
            modality="terminal_sandbox",
            task="Create a volume named notes and mount it at /notes.",
            auto_validatable=True,
            validator_hint="docker volume inspect notes succeeds",
        ),
        "takeaways": ["Volumes outlive containers"],
        "next_lesson_title": "Bind Mounts",
    }
    data.update(overrides)
    return LessonScriptContext(**data)


def contract_law_ctx(**overrides) -> LessonScriptContext:
    """Non-IT lesson: case analysis, worked example, no code."""
    data = {
        "course_title": "Contract Law Essentials",
        "lesson_id": "s01e02",
        "lesson_title": "Offer and Acceptance",
        "lesson_type": "theory",
        "duration_minutes": 12,
        "objectives": ["Decide whether a contract was formed"],
        "concepts": [
            ConceptPoint(
                heading="Offer versus invitation to treat",
                explanation="An offer can be accepted to form a contract; an invitation to treat cannot.",
                example="A shop window display is usually an invitation to treat, not an offer.",
            ),
            ConceptPoint(heading="Acceptance", explanation="Acceptance must mirror the offer."),
        ],
        "demo": DemoPlan(
            kind="worked_example",
            steps=["Identify the offer", "Find the acceptance", "Check consideration"],
        ),
        "practice": PracticePlan(
            modality="case_analysis",
            task="Read Carlill v Carbolic Smoke Ball Co and decide whether a contract was formed.",
            rubric=["Identifies offer and acceptance", "Applies consideration correctly"],
        ),
    }
    data.update(overrides)
    return LessonScriptContext(**data)


def beekeeping_ctx(**overrides) -> LessonScriptContext:
    """Physical skill: animation demo, simulation practice."""
    data = {
        "course_title": "Beekeeping Basics",
        "lesson_id": "s03e01",
        "lesson_title": "Inspecting a Hive",
        "lesson_type": "hands-on",
        "practical": True,
        "duration_minutes": 8,
        "concepts": [ConceptPoint(heading="Calm handling", explanation="Move slowly and use smoke sparingly.")],
        "demo": DemoPlan(kind="animation", steps=["Smoke the entrance", "Lift the first frame"]),
        "practice": PracticePlan(modality="simulation", task="Inspect the simulated hive for the queen."),
        "physical_skill": True,
    }
    data.update(overrides)
    return LessonScriptContext(**data)


def sections(markdown: str) -> list[str]:
    return [m.section for m in parse_section_markers(markdown)]


# ------------------------------------------------------------------ selector


EXPECTED_TEMPLATE = {
    "intro": "intro.md",
    "theory": "theory.md",
    "review": "theory.md",
    "summary": "theory.md",
    "hands-on": "hands_on.md",
    "demo": "hands_on.md",
    "lab": "hands_on.md",
}


def test_every_lesson_type_has_a_family():
    assert set(LESSON_TYPE_FAMILY) == set(get_args(LessonType))
    assert set(EXPECTED_TEMPLATE) == set(get_args(LessonType))
    assert {t for t, f in LESSON_TYPE_FAMILY.items() if f == "hands_on"} == set(PRACTICAL_TYPES)


@pytest.mark.parametrize(("lesson_type", "expected"), sorted(EXPECTED_TEMPLATE.items()))
def test_select_template_by_lesson_type(lesson_type, expected):
    assert select_template(lesson_type) == expected
    lesson = Lesson(id="s01e01", title="A lesson", type=lesson_type, duration_minutes=6)
    assert select_template(lesson) == expected


def test_practical_theory_lesson_uses_hands_on_template():
    lesson = Lesson(id="s01e01", title="A lesson", type="theory", practical=True, duration_minutes=6)
    assert select_template(lesson) == "hands_on.md"
    # intro stays intro even when practical
    intro = Lesson(id="s01e01", title="A lesson", type="intro", practical=True, duration_minutes=6)
    assert select_template(intro) == "intro.md"


def test_select_template_accepts_context():
    assert select_template(docker_ctx()) == "hands_on.md"
    assert select_template(contract_law_ctx()) == "theory.md"
    assert docker_ctx().family == "hands_on"


def test_unknown_lesson_type_raises():
    with pytest.raises(LessonTemplateError, match="unknown lesson type"):
        select_template("workshop")


def test_template_files_exist():
    for name in FAMILY_TEMPLATES.values():
        assert (TEMPLATE_DIR / name).is_file()
    for section in SECTION_ORDER:
        assert (TEMPLATE_DIR / "sections" / f"{section}.md").is_file()


def test_guidance_covers_every_demo_kind_and_modality():
    assert set(DEMO_GUIDANCE) == set(DEMO_KINDS)
    assert set(DEMO_HEADINGS) == set(DEMO_KINDS)
    assert set(DEMO_SHOT) == set(DEMO_KINDS)
    assert set(DEMO_SHOT.values()) <= set(SHOT_KINDS)
    assert set(PRACTICE_GUIDANCE) == set(PRACTICE_MODALITIES)


# ----------------------------------------------------------------- rendering


def test_render_it_lesson():
    out = render_lesson_script(docker_ctx())

    assert out.startswith("<!-- section: title_card | shot: slide | lesson: s02e03 | family: hands_on -->\n")
    assert "# Persisting Data with Volumes\n" in out
    assert "Docker from Zero - Season 2, Lesson 3 - 10 min" in out
    assert "> Containers forget everything when they stop. Volumes fix that." in out
    assert "- Create and mount a named volume" in out
    assert "### What a volume is" in out
    assert "<!-- section: demo | shot: screen_capture | demo: screen_capture -->" in out
    assert "1. Create a volume\n2. Run a container with the volume mounted" in out
    assert (
        "Commands used in the demo\n\n```bash\ndocker volume create app-data\n"
        "docker run -d -v app-data:/data alpine sleep 600\n```" in out
    )
    assert "<!-- section: exercise | shot: slide | practice: terminal_sandbox -->" in out
    assert PRACTICE_GUIDANCE["terminal_sandbox"] in out
    assert "Task: Create a volume named notes and mount it at /notes." in out
    assert "How it is checked: docker volume inspect notes succeeds" in out
    assert "- Volumes outlive containers" in out
    assert out.rstrip().endswith("Next: Bind Mounts")
    assert "Supervised practice" not in out
    assert "\n\n\n" not in out
    assert out.endswith("\n") and not out.endswith("\n\n")


def test_render_non_it_case_analysis_lesson():
    out = render_lesson_script(contract_law_ctx())

    assert "family: theory" in out
    assert "# Offer and Acceptance" in out
    assert "Example: A shop window display is usually an invitation to treat, not an offer." in out
    assert "<!-- section: demo | shot: slide | demo: worked_example -->" in out
    assert "## Worked example" in out
    assert "1. Identify the offer\n2. Find the acceptance\n3. Check consideration" in out
    assert "<!-- section: exercise | shot: slide | practice: case_analysis -->" in out
    assert PRACTICE_GUIDANCE["case_analysis"] in out
    assert "How it is graded:\n\n- Identifies offer and acceptance\n- Applies consideration correctly" in out
    # Not IT: no code blocks, no sandbox/terminal wording.
    assert "```" not in out
    assert "sandbox" not in out.lower()
    assert "terminal" not in out.lower()
    # Summary falls back to concept headings when no takeaways are given.
    assert "- Offer versus invitation to treat\n- Acceptance" in out


def test_section_markers_in_order():
    for ctx in (docker_ctx(), contract_law_ctx(), beekeeping_ctx()):
        markers = parse_section_markers(render_lesson_script(ctx))
        assert [m.section for m in markers] == list(SECTION_ORDER)
        assert all(m.shot in SHOT_KINDS for m in markers)
        assert markers[0].attrs["lesson"] == ctx.lesson_id


@pytest.mark.parametrize("template", sorted(FAMILY_TEMPLATES.values()))
def test_every_family_renders_all_sections(template):
    out = render_lesson_script(contract_law_ctx(), template=template)
    assert sections(out) == list(SECTION_ORDER)
    family = next(f for f, t in FAMILY_TEMPLATES.items() if t == template)
    assert f"family: {family}" in out


def test_no_code_block_without_code():
    out = render_lesson_script(docker_ctx(demo_samples=[]))
    assert "```" not in out
    assert "~~~" not in out


def test_demo_and_exercise_omitted_when_absent():
    out = render_lesson_script(
        contract_law_ctx(demo=DemoPlan(), practice=None)
    )
    assert sections(out) == ["title_card", "concept", "summary"]


def test_physical_skill_lesson_notes():
    out = render_lesson_script(beekeeping_ctx())
    assert "<!-- section: demo | shot: animation | demo: animation -->" in out
    assert f"> {ILLUSTRATION_NOTE}" in out
    assert f"> Supervised practice: {PHYSICAL_PRACTICE_NOTE}" in out
    assert "```" not in out

    custom = PracticePlan(modality="simulation", physical_practice_note="Practise with a mentor at an apiary.")
    out = render_lesson_script(beekeeping_ctx(practice=custom))
    assert "> Supervised practice: Practise with a mentor at an apiary." in out


def test_physical_skill_rejects_screen_capture():
    with pytest.raises(ValidationError, match="screen_capture"):
        beekeeping_ctx(demo=DemoPlan(kind="screen_capture", requires_sandbox_execution=True))


def test_brand_fields_are_optional_placeholders():
    assert "Brand:" not in render_lesson_script(docker_ctx())
    out = render_lesson_script(docker_ctx(brand_name="Example Academy", presenter_name="A. Presenter"))
    assert "Brand: Example Academy" in out
    assert "Presenter: A. Presenter" in out


def test_code_fence_longer_than_backticks_in_code():
    sample = CodeSample(code="echo ```nested```", language="bash")
    assert sample.fence == "````"
    out = render_lesson_script(docker_ctx(demo_samples=[sample]))
    assert "````bash\necho ```nested```\n````" in out


def test_markers_inside_code_are_ignored():
    sample = CodeSample(code="<!-- section: fake | shot: slide -->")
    out = render_lesson_script(docker_ctx(demo_samples=[sample]))
    assert "fake" not in sections(out)


def test_from_lesson():
    lesson = Lesson(
        id="s01e01",
        title="Welcome",
        type="intro",
        duration_minutes=6,
        summary="Why this course exists.",
        learning_outcome_ids=["lo-01"],
    )
    ctx = LessonScriptContext.from_lesson(
        lesson,
        course_title="Any Subject",
        concepts=[{"heading": "Big picture", "explanation": "What you will learn."}],
        outcomes=[LearningOutcome(id="lo-01", description="Describe the big picture")],
    )
    assert ctx.objectives == ["Describe the big picture"]
    assert ctx.hook == "Why this course exists."
    assert select_template(ctx) == select_template(lesson) == "intro.md"
    out = render_lesson_script(ctx)
    assert "## Why this matters" in out
    assert "- Describe the big picture" in out


# ------------------------------------------------------------------- errors


def test_missing_context_field_raises_clear_error():
    data = docker_ctx().model_dump()
    del data["course_title"]
    with pytest.raises(MissingTemplateVariableError) as info:
        render_lesson_script(data)
    assert "course_title" in info.value.names
    assert "course_title" in str(info.value)
    assert isinstance(info.value, LessonTemplateError)


def test_missing_template_variable_raises_clear_error():
    with pytest.raises(MissingTemplateVariableError) as info:
        render_template("intro.md", {})
    assert info.value.names == ("lesson",)
    assert info.value.template == "intro.md"
    assert "'intro.md'" in str(info.value)


def test_unknown_template_raises():
    with pytest.raises(LessonTemplateError, match="unknown lesson script template"):
        render_lesson_script(docker_ctx(), template="nope.md")


def test_invalid_context_value_raises_template_error():
    data = docker_ctx().model_dump()
    data["concepts"] = []
    with pytest.raises(LessonTemplateError):
        render_lesson_script(data)


# ------------------------------------------------------------------ property

_CODE_TEXT = st.text(alphabet=st.sampled_from(list("ab xy`~<>-!|:#{}%\n\t")), min_size=1, max_size=60).filter(
    lambda s: s.strip()
)


@settings(max_examples=60, deadline=None)
@given(code=_CODE_TEXT, lesson_type=st.sampled_from(sorted(get_args(LessonType))))
def test_any_code_renders_verbatim_and_markers_survive(code, lesson_type):
    """Code samples render verbatim inside a fence and never break section markers.

    **Validates: Requirements 3.4**
    """
    sample = CodeSample(code=code)
    ctx = docker_ctx(lesson_type=lesson_type, demo_samples=[sample])
    out = render_lesson_script(ctx)
    assert f"{sample.fence}\n{sample.code}\n{sample.fence}" in out
    assert sections(out) == list(SECTION_ORDER)
    assert f"family: {template_family(ctx)}" in out
