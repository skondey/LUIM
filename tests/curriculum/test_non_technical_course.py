"""Example tests for a non-technical course, sourdough baking (Requirements 5.2 and 5.3).

The course comes from a topic map of the sourdough discipline and the real curriculum engine.
The Scriptwriter and the Assessment Designer run on the fake LLM clients of
``tests/unit/test_scriptwriter.py`` and ``tests/unit/test_assessment_designer.py``, so no provider
is called. The run uses the fake SPEC, scripts, narration and EXECUTE stages in the same way as
``tests/orchestrator/test_labs_off_run.py``.
"""

from __future__ import annotations

import json
import re

import pytest

from ddi_ai.agents.assessment_designer import build_practice_exam
from ddi_ai.agents.research_models import TopicMap
from ddi_ai.agents.scriptwriter import ConceptPointDraft, NarrationDraft, ScriptDraft
from ddi_ai.agents.voice_producer import narration_keys
from ddi_ai.assessment.models import QuestionBank
from ddi_ai.config.loader import load_config
from ddi_ai.config.schema import EXECUTE_STAGES
from ddi_ai.curriculum.engine import CODE_MODALITIES, CurriculumEngine
from ddi_ai.models.course import Course
from ddi_ai.orchestrator.agent import OrchestratorAgent, PhaseContext
from ddi_ai.orchestrator.phases import ExecuteHandler
from ddi_ai.orchestrator.stages import LAB_STAGES, LABS_OFF_REASON, LessonStageRunner, run_stage_names
from ddi_ai.storage.files import LocalFileStorage
from tests.unit.test_assessment_designer import make_designer, outcomes_in
from tests.unit.test_scriptwriter import make_map, make_writer

PROGRAM = "Sourdough Baking"
SECTIONS = ("title_card", "concept", "demo", "exercise", "summary")
# Vocabulary of the sourdough discipline. Each script and question must use at least one term.
SOURDOUGH_TERMS = (
    "sourdough", "starter", "dough", "loaf", "flour", "hydration", "fermentation", "autolyse", "crumb", "oven",
)
# Code and terminal words that a non-technical course must never use.
FORBIDDEN = re.compile(
    r"\b(code|coding|terminal|shell|bash|docker|python|sandbox|commands?|syntax|compile)\b", re.IGNORECASE
)

# (id, name, category, difficulty, prerequisites), the shape of the knife-skills fixture.
SOURDOUGH_CONCEPTS = [
    ("starter-basics", "Keeping a sourdough starter", "Preparation", "beginner", []),
    ("starter-feeding", "Feeding the starter", "Preparation", "beginner", ["starter-basics"]),
    ("starter-ripeness", "Judging starter ripeness", "Preparation", "intermediate", ["starter-feeding"]),
    ("flour-choice", "Choosing bread flour", "Preparation", "beginner", []),
    ("hydration", "Dough hydration", "Preparation", "intermediate", ["flour-choice"]),
    ("autolyse", "Autolyse rest", "Preparation", "intermediate", ["hydration"]),
    ("mixing-dough", "Mixing the dough", "Fermentation", "beginner", ["autolyse", "starter-ripeness"]),
    ("bulk-fermentation", "Bulk fermentation", "Fermentation", "intermediate", ["mixing-dough"]),
    ("stretch-and-fold", "Stretch and fold", "Fermentation", "intermediate", ["bulk-fermentation"]),
    ("shaping-loaves", "Shaping the loaf", "Shaping and baking", "beginner", ["stretch-and-fold"]),
    ("final-proof", "Final proof", "Shaping and baking", "intermediate", ["shaping-loaves"]),
    ("scoring-and-baking", "Scoring and baking", "Shaping and baking", "intermediate", ["final-proof"]),
]

SOURDOUGH_NARRATION = {
    "title_card": "Welcome to sourdough baking. Today we see how a starter, flour and water become a loaf.",
    "concept": "A starter is a living mix of flour and water. Wild yeast and bacteria in it raise the dough, "
    "so you feed it regularly to keep it active.",
    "demo": "Weigh the starter, add the flour and the water, and mix until no dry flour is left in the bowl.",
    "exercise": "Bake a small loaf, then describe how the dough felt after bulk fermentation and how open the crumb is.",
    "summary": "A ripe starter, the right hydration and a patient bulk fermentation give a good loaf.",
}

# Twelve exam questions in the sourdough discipline: stem, correct answer, three wrong answers, explanation.
SOURDOUGH_QUESTIONS = [
    (
        "Why does a healthy starter double in size before you use it in the dough?",
        "Wild yeast and bacteria are active, so the starter is ready to raise the dough.",
        "The flour has turned into sugar and needs no more feeding.",
        "The water has evaporated and the starter is too dry to use.",
        "The jar has been sealed and the starter is under pressure.",
        "A starter that doubles after a feed shows the yeast and bacteria are active.",
    ),
    (
        "What does a higher hydration level do to the dough's texture?",
        "It makes the dough wetter and gives a more open crumb.",
        "It makes the dough dry and tight with no holes.",
        "It stops the dough from rising during bulk fermentation.",
        "It turns the flour into a firm paste before mixing.",
        "More water in the dough usually gives a more open, airy crumb.",
    ),
    (
        "When should you stop bulk fermentation before shaping the dough?",
        "When the dough has grown by about a third and feels airy and jiggly.",
        "When the dough has no air at all and lies flat on the bench.",
        "When the flour has been fully absorbed in the first minute.",
        "When the dough is cold from the fridge straight after mixing.",
        "Bulk fermentation ends when the dough has risen and shows signs of strength.",
    ),
    (
        "What is the purpose of the autolyse rest after flour meets water?",
        "It lets the flour absorb water and starts gluten development before salt is added.",
        "It kills the wild yeast so the loaf stays small.",
        "It cools the dough so the starter can be fed again.",
        "It dries the surface so the loaf can be scored.",
        "Autolyse is a short rest that softens the flour before the rest of the mix goes in.",
    ),
    (
        "Why do bakers stretch and fold the dough during bulk fermentation?",
        "To build strength in the gluten while the dough keeps its gas.",
        "To knock out all the air so the loaf stays flat.",
        "To warm the dough so the starter can be fed.",
        "To add salt to the flour evenly.",
        "Stretch and fold builds structure during bulk fermentation without deflating the dough.",
    ),
    (
        "How does the final proof change the loaf before it goes into the oven?",
        "It lets the shaped loaf rise again so it springs in the oven.",
        "It removes the flour from the loaf so the crust is thinner.",
        "It cooks the loaf slowly so it skips the oven.",
        "It turns the starter into a dry powder.",
        "The final proof is the last rise after shaping, before baking.",
    ),
    (
        "Why score the loaf just before it goes into the hot oven?",
        "A score lets the loaf expand in a controlled place as it bakes.",
        "A score stops the crust from browning in the oven.",
        "A score removes the extra flour from the top.",
        "A score makes the dough cool faster before baking.",
        "Scoring gives the loaf a planned opening for oven spring.",
    ),
    (
        "Which flour gives a sourdough loaf the strength to hold its shape?",
        "A strong bread flour with enough protein to build gluten.",
        "A soft cake flour with very little protein.",
        "A rice flour with no gluten at all.",
        "A self-raising flour with extra baking powder.",
        "Bread flour has the protein that builds the structure a sourdough loaf needs.",
    ),
    (
        "What does the crumb of a well-proofed loaf usually look like?",
        "Open and airy, with irregular holes of different sizes.",
        "Dense and wet, with no holes at all.",
        "Thin and crisp, like a cracker.",
        "Sticky and grey, like uncooked dough.",
        "A good crumb shows the dough held its gas through bulk fermentation and proof.",
    ),
    (
        "How often should you feed a starter kept at room temperature?",
        "Once a day, or more often when the kitchen is warm.",
        "Once a year, when the jar looks empty.",
        "Never, once the starter has been mixed into dough.",
        "Only after the loaf has cooled on the rack.",
        "A starter kept at room temperature needs regular feeding to stay active.",
    ),
    (
        "What signs show that a starter is ripe enough to use in a dough?",
        "It has doubled, is full of bubbles and smells tangy and slightly sweet.",
        "It is flat, grey and smells of raw flour only.",
        "It is cold and hard, straight from the fridge.",
        "It has a crust on top and no bubbles inside.",
        "A ripe starter has risen, is bubbly and has a pleasant sour smell.",
    ),
    (
        "Why should a loaf cool fully before you slice it?",
        "The crumb keeps setting as it cools, so a hot loaf can turn gummy when cut.",
        "The crust softens and loses its colour while it cools.",
        "The yeast only starts working once the loaf is cold.",
        "Cooling adds more flour to the crumb.",
        "Slicing too early can make the crumb gummy because it has not set.",
    ),
]


def sourdough_map() -> TopicMap:
    """Topic map of the sourdough discipline. ``practice_style`` asks for a sandbox, which must be refused."""
    return make_map(
        ["Preparation", "Fermentation", "Shaping and baking"],
        SOURDOUGH_CONCEPTS,
        name=PROGRAM,
        domain="other",
        practice_style="sandbox",
    )


def sourdough_course() -> Course:
    return CurriculumEngine().generate_curriculum(sourdough_map()).course


def has_topic_term(text: str) -> bool:
    lowered = text.lower()
    return any(term in lowered for term in SOURDOUGH_TERMS)


def sourdough_draft_json() -> str:
    """Scriptwriter draft in the sourdough discipline (the fake LLM reply for every lesson)."""
    return ScriptDraft(
        hook="Your starter is alive, and it sets the pace for every loaf you bake.",
        concepts=[
            ConceptPointDraft(
                heading="Keeping a sourdough starter",
                explanation="A starter is a flour and water mix that wild yeast and bacteria live in.",
                example="A jar of starter that doubles in size after a feed.",
                code=None,
                citations=["S1"],
            )
        ],
        demo_steps=["Weigh the starter and the flour", "Mix until no dry flour shows"],
        demo_samples=[],
        exercise_samples=[],
        takeaways=["A healthy starter doubles in size after a feed."],
        narration=[
            NarrationDraft(section=section, narration=SOURDOUGH_NARRATION[section], citations=["S1"])
            for section in SECTIONS
        ],
    ).model_dump_json()


def sourdough_assessment_reply(kwargs) -> str:
    """Fake LLM for the Assessment Designer: sourdough questions for the season quiz, no usable project."""
    first = next(m["content"] for m in kwargs["messages"] if m["role"] == "user")
    if "specification:" in first:
        return "not json at all"  # the project falls back to the deterministic spec
    outcomes = outcomes_in(first)
    questions = [
        {
            "type": "multiple_choice",
            "stem": stem,
            "options": [right, *wrong],
            "correct": [right],
            "explanation": why,
            "learning_outcome_id": outcomes[n % len(outcomes)],
        }
        for n, (stem, right, *wrong, why) in enumerate(SOURDOUGH_QUESTIONS)
    ]
    return json.dumps({"questions": questions})


def run_course(storage: LocalFileStorage, course: Course, params: dict):
    """Run a generation for ``course`` with fake SPEC, scripts, narration and EXECUTE stages.

    Returns the run result and the names of the EXECUTE stages that were called, in call order.
    """
    slug = course.slug
    lesson_ids = [lesson.id for lesson in course.lessons]
    calls: list[str] = []

    def spec(ctx: PhaseContext) -> None:
        storage.save(f"courses/{slug}/spec/course.json", course.to_json().encode())
        ctx.state["spec"] = {"placeholder": False, "course_slug": slug}

    def scripts(ctx: PhaseContext) -> None:
        ctx.state["execute"] = {
            "placeholder": False,
            "course_slug": slug,
            "scripts": {lid: {"json": f"courses/{slug}/scripts/{lid}.json"} for lid in lesson_ids},
        }

    def narration(ctx: PhaseContext) -> None:
        for lid in lesson_ids:
            wav_key, timing_key = narration_keys(slug, lid)
            storage.save(wav_key, b"RIFF fake narration")
            storage.save(timing_key, json.dumps({"lesson_id": lid, "sections": []}).encode())
        ctx.state["execute"]["narration"] = {"narrated": lesson_ids}

    def recorder(name: str):
        def factory(ctx: PhaseContext):
            def stage(s):
                calls.append(name)
                return {"items": {lid: {"rendered": True} for lid in s.lesson_ids}, "failed": {}}

            return stage

        return factory

    factories = {name: recorder(name) for name in EXECUTE_STAGES}
    execute = ExecuteHandler(
        scripts,
        narration,
        LessonStageRunner(factories, storage_factory=lambda: storage, stages=list(EXECUTE_STAGES)),
    )
    agent = OrchestratorAgent(load_config("test", env={}), handlers={"spec": spec, "execute": execute})
    return agent.generate_course(PROGRAM, mode="auto", extra_params=params), calls


@pytest.mark.parametrize("labs", [True, False], ids=["labs-on", "labs-off"])
def test_non_technical_run_runs_spec_narration_and_video_stages(tmp_path, labs: bool) -> None:
    course = sourdough_course()
    storage = LocalFileStorage(tmp_path)
    lesson_ids = [lesson.id for lesson in course.lessons]

    stage_names = run_stage_names(list(EXECUTE_STAGES), {"labs": labs})
    assert "videos" in stage_names
    assert (set(LAB_STAGES) <= set(stage_names)) is labs

    result, calls = run_course(storage, course, {"labs": labs})

    assert result.run.status == "completed" and result.run.error is None
    # Spec output
    assert result.state["spec"]["placeholder"] is False
    assert storage.exists(f"courses/{course.slug}/spec/course.json")
    # Narration output
    assert result.state["execute"]["narration"] == {"narrated": lesson_ids}
    # Video output, and the EXECUTE stages that ran are the ones the run selects
    stages = result.state["execute"]["stages"]
    assert stages["videos"]["status"] == "ok"
    assert set(stages["videos"]["items"]) == set(lesson_ids)
    assert calls == stage_names
    if not labs:
        assert stages["sandboxes"] == {"status": "skipped", "reason": LABS_OFF_REASON}
        assert stages["demos"] == {"status": "skipped", "reason": LABS_OFF_REASON}


def test_non_technical_course_assigns_no_code_or_terminal_modality() -> None:
    course = sourdough_course()

    modalities = [lesson.practice.modality if lesson.practice is not None else None for lesson in course.lessons]

    assert modalities
    assert not set(modalities) & CODE_MODALITIES


async def test_sourdough_lesson_scripts_use_the_discipline_and_no_code_terms() -> None:
    course = sourdough_course()
    topic = sourdough_map()
    writer, fake = make_writer(sourdough_draft_json())

    for lesson in course.lessons:
        script = await writer.write(course, lesson.id, topic)
        doc = script.document
        narration = " ".join(section.narration for section in doc.sections)

        assert not doc.technical
        assert "```" not in script.markdown
        assert all(not section.samples for section in doc.sections)
        assert has_topic_term(script.markdown) and has_topic_term(narration)
        assert not FORBIDDEN.search(script.markdown)
        assert not FORBIDDEN.search(narration)

    assert "NOT ALLOWED" in fake.calls[-1]["messages"][-1]["content"]


async def test_sourdough_practice_exam_questions_come_from_the_discipline() -> None:
    course = sourdough_course()
    designer, _ = make_designer(sourdough_assessment_reply)

    result = await designer.design_season(course, 1, topic_map=sourdough_map())

    quiz = result.season_quiz
    assert quiz is not None and quiz.questions
    season = course.seasons[0]
    bank = QuestionBank(
        course_slug=course.slug,
        scope_id=f"s{season.number:02d}",
        questions=quiz.questions,
    )
    exam = build_practice_exam(
        course,
        [bank],
        exam_name="Sourdough practice exam",
        question_count=len(quiz.questions),
        pass_mark=0.75,
    )

    assert exam.questions
    for question in exam.questions:
        texts = [question.stem, question.explanation, *(option.text for option in question.options)]
        assert has_topic_term(question.stem)
        assert not any(FORBIDDEN.search(text) for text in texts)
