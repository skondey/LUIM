"""Unit tests for the Assessment Designer sub-agent (task 22.3; Req 5.11). Fake LLM, no network."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ddi_ai.agents.assessment_designer import (
    AssessmentDesigner,
    AssessmentDesignError,
    build_practice_exam,
    project_key,
    question_bank_key,
    report_key,
    select_exam_questions,
    solution_key,
)
from ddi_ai.agents.research_models import Concept, SourceRef, TopicMap
from ddi_ai.assessment.models import (
    AssessmentQuiz,
    Milestone,
    Option,
    ProjectSpec,
    Question,
    QuestionBank,
    RubricCriterion,
    SourceCitation,
    coverage_report,
)
from ddi_ai.config.loader import load_config
from ddi_ai.curriculum.engine import CurriculumEngine
from ddi_ai.llm import LLMClient
from ddi_ai.research.types import Citation
from ddi_ai.storage.files import LocalFileStorage

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"
KEYS_ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef", "OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}
CREATED = datetime(2025, 1, 15, 10, 5, tzinfo=UTC)


class FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        text = self.reply(kwargs) if callable(self.reply) else self.reply
        return {
            "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }


async def _no_sleep(_delay: float) -> None:
    return None


def make_designer(reply, **kwargs) -> tuple[AssessmentDesigner, FakeLLM]:
    fake = FakeLLM(reply)
    llm = LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep)
    return AssessmentDesigner(llm, **kwargs), fake


def outcomes_in(text: str) -> list[str]:
    line = text.split("## Learning outcomes", 1)[1].split("\n", 2)[1]
    return [o["id"] for o in json.loads(line)]


def assessment_reply(*, omit: str | None = None, solution: bool = True):
    """Quiz prompts get 12 questions (2 code_output); project prompts get a spec rubric per outcome."""

    def reply(kwargs) -> str:
        msgs = kwargs["messages"]
        first = next(m["content"] for m in msgs if m["role"] == "user")
        outcomes = [o for o in outcomes_in(first) if o != omit]
        if "specification:" in first:
            return json.dumps({
                "title": "Season project", "brief": "Apply what you learned.",
                "milestones": [
                    {"title": "Start", "description": "Set up.", "learning_outcome_ids": outcomes[:1]},
                    {"title": "Finish", "description": "Complete it.", "learning_outcome_ids": ["lo-unknown"]},
                ],
                "deliverables": ["Your work"],
                "rubric": [{"criterion": f"Shows {o}", "points": 2, "keywords": ["x"], "learning_outcome_id": o}
                           for o in outcomes[:10]] + [{"criterion": "Clear write-up", "points": 1}],
                "reference_solution": {"language": "bash", "code": "docker build -t app .", "explanation": "Builds."}
                if solution else None,
            })
        prefix = "T" if "NEW questions" in msgs[-1]["content"] else "Q"
        qs = []
        for n in range(12):
            o = outcomes[n % len(outcomes)]
            if n < 2:
                qs.append({"type": "code_output", "stem": f"{prefix}{n} prints?", "code": "echo hi",
                           "code_language": "bash", "options": ["hi", "echo", "nothing"], "correct": ["hi"],
                           "explanation": "echo prints.", "learning_outcome_id": o})
            else:
                qs.append({"type": "multiple_choice", "stem": f"{prefix}{n} about {o}?",
                           "options": ["Right", "Wrong A", "Wrong B", "Wrong C"], "correct": ["Right"],
                           "explanation": "As taught.", "learning_outcome_id": o})
        return json.dumps({"questions": qs})

    return reply


DOCKER_SCRIPT = {
    "sections": [
        {"section": "concept", "narration": "An image is a template; a container runs it.", "samples": []},
        {"section": "demo", "narration": "We run hello-world.", "samples": [
            {"kind": "terminal", "language": "bash", "code": "$ docker run hello-world"}]},
    ],
    "citations": [{"id": "S1", "title": "Docker docs", "url": "https://docs.docker.com"}],
}


@pytest.fixture(scope="module")
def docker_map() -> TopicMap:
    return TopicMap.from_json(FIXTURE.read_bytes())


@pytest.fixture(scope="module")
def docker_course(docker_map: TopicMap):
    return CurriculumEngine().generate_curriculum(docker_map).course


LAW = [
    ("offer", "Offer", "Formation", "beginner", []),
    ("acceptance", "Acceptance", "Formation", "beginner", ["offer"]),
    ("consideration", "Consideration", "Formation", "beginner", ["acceptance"]),
    ("intention", "Intention to create legal relations", "Formation", "intermediate", ["consideration"]),
    ("capacity", "Capacity", "Validity", "beginner", ["offer"]),
    ("misrepresentation", "Misrepresentation", "Validity", "intermediate", ["capacity"]),
    ("mistake", "Mistake", "Validity", "intermediate", ["misrepresentation"]),
    ("duress", "Duress", "Validity", "intermediate", ["capacity"]),
    ("breach", "Breach of contract", "Remedies", "beginner", ["intention"]),
    ("damages", "Damages", "Remedies", "intermediate", ["breach"]),
    ("specific-performance", "Specific performance", "Remedies", "advanced", ["damages"]),
    ("termination", "Termination", "Remedies", "intermediate", ["breach"]),
]


def law_map() -> TopicMap:
    return TopicMap(
        program_name="Contract Law", resolved_name="Contract Law", domain="law",
        categories=["Formation", "Validity", "Remedies"],
        concepts=[Concept(id=c, name=n, category=cat, difficulty=d, prerequisites=p,
                          summary=f"What {n.lower()} means.", source_ids=["S1"]) for c, n, cat, d, p in LAW],
        sources=[SourceRef(id="S1", citation=Citation(title="Contract primer", url="https://example.org/1",
                                                     accessed_at=CREATED, publisher="example.org"))],
        created_at=CREATED, review_required=True, review_reason="legal subject: expert review required",
    )


# ------------------------------------------------------------------ coverage


def test_coverage_report_detects_a_missing_outcome() -> None:
    src = SourceCitation(lesson_id="s01e01")
    qs = [Question(id=f"q{i}", type="multiple_choice", stem=f"Q{i}?",
                   options=[Option(id="a", text="A"), Option(id="b", text="B"), Option(id="c", text="C")],
                   correct_option_ids=["a"], explanation="x", learning_outcome_id="lo-01", source=src)
          for i in range(5)]
    quiz = AssessmentQuiz(id="s01e01-quiz", kind="lesson", course_slug="x", scope_id="s01e01", title="Q",
                          questions=qs, pass_threshold=0.7, seed=0)
    project = ProjectSpec(
        id="s01-project", kind="season_project", course_slug="x", season_number=1, title="P", brief="B",
        milestones=[Milestone(id="m1", title="M", description="D", learning_outcome_ids=["lo-02"])],
        deliverables=["D"], rubric=[RubricCriterion(criterion="a"), RubricCriterion(criterion="b")],
        learning_outcome_ids=["lo-03"],  # a declaration alone does not count
    )
    report = coverage_report(["lo-01", "lo-02", "lo-03"], [quiz], [project])
    assert report.uncovered == ["lo-03"] and not report.complete
    rows = {r.outcome_id: r for r in report.rows}
    assert rows["lo-01"].question_ids[0] == "s01e01-quiz/q0" and rows["lo-02"].project_items == ["s01-project/m1"]


# ------------------------------------------------------------------ seasons


async def test_season_assessment_covers_outcomes_and_separates_solution(tmp_path, docker_course) -> None:
    storage = LocalFileStorage(tmp_path)
    season = docker_course.seasons[0]
    scripts = {les.id: DOCKER_SCRIPT for les in season.lessons}
    designer, fake = make_designer(assessment_reply())
    result = await designer.design_season(docker_course, 1, scripts=scripts, storage=storage)
    quiz = result.season_quiz
    assert quiz is not None and len(quiz.questions) == 10 and quiz.pass_threshold == 0.8
    assert any(q.type == "code_output" for q in quiz.questions)
    lesson_outcomes = {o for les in season.lessons for o in les.learning_outcome_ids}
    assert lesson_outcomes <= set(result.report.outcome_ids)
    assert result.coverage.complete
    assert result.report.project_source == "llm" and result.project.has_reference_solution
    assert any("lo-unknown" in w for w in result.report.warnings)

    slug = docker_course.slug
    learner = storage.read_bytes(project_key(slug, "s01-project")).decode()
    assert "docker build -t app ." not in learner
    assert solution_key(slug, "s01-project-solution").startswith(f"courses/{slug}/assessments/solutions/")
    assert "docker build -t app ." in storage.read_bytes(solution_key(slug, "s01-project-solution")).decode()
    assert storage.exists(f"courses/{slug}/quizzes/s01-quiz.json") and storage.exists(report_key(slug, "s01"))
    assert not result.report.review_required


async def test_uncovered_outcome_is_reported_then_filled(docker_course) -> None:
    season = docker_course.seasons[0]
    target = next(o for les in reversed(season.lessons) for o in reversed(les.learning_outcome_ids))
    designer, _ = make_designer(assessment_reply(omit=target), fill_coverage_gaps=False)
    result = await designer.design_season(docker_course, 1)
    assert target in result.coverage.uncovered and not result.coverage.complete
    assert any(target in w and "not assessed" in w for w in result.report.warnings)

    designer, _ = make_designer(assessment_reply(omit=target))
    filled = await designer.design_season(docker_course, 1)
    assert target in filled.report.uncovered_before_fill and filled.coverage.complete
    assert any(g.endswith(target) for g in filled.report.gaps_filled)


async def test_law_season_has_no_code_questions_no_solution_and_review_flag() -> None:
    law = law_map()
    course = CurriculumEngine().generate_curriculum(law).course
    designer, _ = make_designer(assessment_reply(solution=True))
    result = await designer.design_season(course, 1, topic_map=law)
    assert result.season_quiz is not None
    assert all(q.type != "code_output" for q in result.season_quiz.questions)
    assert not result.solutions and not result.project.has_reference_solution
    assert any("ignored a reference solution" in w for w in result.report.warnings)
    assert result.report.review_required and result.project.review_required and result.season_quiz.review_required
    assert result.report.review_reason == "legal subject: expert review required"


async def test_capstone_spec_and_unknown_season(docker_course) -> None:
    designer, _ = make_designer("not json at all")  # unusable drafts -> deterministic capstone
    result = await designer.design_capstone(docker_course)
    cap = result.project
    assert cap.kind == "capstone" and len(cap.milestones) >= 2 and cap.deliverables and len(cap.rubric) >= 2
    assert result.report.project_source == "fallback" and result.coverage.complete
    with pytest.raises(AssessmentDesignError):
        await designer.design_season(docker_course, 99)


# ------------------------------------------------------------ reuse on resume


async def test_unchanged_season_is_reused_and_changes_or_force_regenerate(tmp_path, docker_course) -> None:
    storage = LocalFileStorage(tmp_path)
    season = docker_course.seasons[0]
    scripts = {les.id: DOCKER_SCRIPT for les in season.lessons}
    designer, fake = make_designer(assessment_reply())
    first = await designer.design_season(docker_course, 1, scripts=scripts, storage=storage)
    calls = len(fake.calls)
    assert calls >= 2 and not first.reused

    again = await designer.design_season(docker_course, 1, scripts=scripts, storage=storage)
    assert len(fake.calls) == calls  # hit: no LLM call
    assert again.reused and again.project == first.project and again.season_quiz == first.season_quiz
    assert again.solutions == first.solutions and again.report.quiz_ids == first.report.quiz_ids

    changed = dict(scripts)
    lid = season.lessons[0].id
    changed[lid] = {**DOCKER_SCRIPT, "sections": [{"section": "concept", "narration": "Revised.", "samples": []}]}
    assert not (await designer.design_season(docker_course, 1, scripts=changed, storage=storage)).reused
    assert len(fake.calls) > calls  # a covered lesson's script changed: miss

    calls = len(fake.calls)
    forced = await designer.design_season(docker_course, 1, scripts=changed, storage=storage, force=True)
    assert not forced.reused and len(fake.calls) > calls  # force: miss


async def test_fallback_capstone_is_not_reused(tmp_path, docker_course) -> None:
    storage = LocalFileStorage(tmp_path)
    designer, fake = make_designer("not json at all")
    assert (await designer.design_capstone(docker_course, storage=storage)).report.project_source == "fallback"
    calls = len(fake.calls)
    again = await designer.design_capstone(docker_course, storage=storage)
    assert not again.reused and len(fake.calls) > calls


# ------------------------------------------------------------ certification prep


async def test_question_bank_tags_every_question_with_an_outcome_and_is_reused(tmp_path, docker_course) -> None:
    storage = LocalFileStorage(tmp_path)
    season = docker_course.seasons[0]
    scripts = {les.id: DOCKER_SCRIPT for les in season.lessons}
    designer, fake = make_designer(assessment_reply())
    result = await designer.design_question_bank(docker_course, 1, count=12, scripts=scripts, storage=storage)
    bank = result.bank
    season_outcomes = list(dict.fromkeys(o for les in season.lessons for o in les.learning_outcome_ids))
    assert bank.scope_id == "s01" and len(bank.questions) == 12
    assert {q.learning_outcome_id for q in bank.questions} <= set(season_outcomes)
    assert bank.learning_outcome_ids == season_outcomes
    assert [q.id for q in bank.questions] == [f"s01-bank-q{n:02d}" for n in range(1, 13)]
    assert result.saved == [question_bank_key(docker_course.slug, "s01")] and not result.reused

    calls = len(fake.calls)
    again = await designer.design_question_bank(docker_course, 1, count=12, scripts=scripts, storage=storage)
    assert again.reused and len(fake.calls) == calls  # same inputs: no LLM call
    assert [q.id for q in again.bank.questions] == [q.id for q in bank.questions]


def bank_question(qid: str, outcome: str) -> Question:
    return Question(
        id=qid, type="multiple_choice", stem=f"{qid}?",
        options=[Option(id="a", text="A"), Option(id="b", text="B"), Option(id="c", text="C")],
        correct_option_ids=["a"], explanation="x", learning_outcome_id=outcome,
        source=SourceCitation(lesson_id="s01e01"),
    )


def make_bank(season: str, *questions: tuple[str, str]) -> QuestionBank:
    return QuestionBank(
        course_slug="docker-fundamentals", scope_id=season,
        questions=[bank_question(qid, outcome) for qid, outcome in questions],
    )


def test_exam_draws_every_outcome_before_repeating_one() -> None:
    banks = [
        make_bank("s01", ("a1", "lo-a"), ("a2", "lo-a"), ("a3", "lo-a"), ("b1", "lo-b")),
        make_bank("s02", ("c1", "lo-c"), ("c2", "lo-c")),
    ]
    assert [q.id for q in select_exam_questions(banks, 4)] == ["a1", "b1", "c1", "a2"]
    assert [q.id for q in select_exam_questions(banks, 99)] == ["a1", "b1", "c1", "a2", "c2", "a3"]


def test_practice_exam_takes_its_settings_and_warns_when_banks_are_short(docker_course) -> None:
    banks = [make_bank("s01", ("a1", "lo-a"), ("b1", "lo-b"))]
    exam = build_practice_exam(
        docker_course, banks, exam_name="Docker Associate", question_count=5, pass_mark=0.8,
    )
    assert exam.id == "practice-exam" and exam.title == "Docker Associate"
    assert (exam.question_count, exam.pass_mark) == (5, 0.8)
    assert {q.id for q in exam.questions} == {"a1", "b1"}
    assert any("hold 2 questions; the exam asks 5" in w for w in exam.warnings)
    with pytest.raises(AssessmentDesignError):
        build_practice_exam(docker_course, [], exam_name="x", question_count=5, pass_mark=0.8)
