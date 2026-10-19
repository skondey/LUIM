"""Unit tests for quiz models, validation, shuffling, scoring and generation (task 22.1). Fake LLM, no network."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from ddi_ai.agents.research_models import Concept, SourceRef, TopicMap
from ddi_ai.assessment.models import AssessmentQuiz, Option, Question, RubricCriterion, SourceCitation
from ddi_ai.assessment.quiz_generator import (
    QuizGenerationError,
    QuizGenerator,
    answer_position_issue,
    arrange_questions,
    load_quiz,
    material_from_script,
    save_quiz,
    score_quiz,
    validate_quiz,
)
from ddi_ai.config.loader import load_config
from ddi_ai.curriculum.engine import CurriculumEngine
from ddi_ai.llm import LLMClient
from ddi_ai.research.types import Citation
from ddi_ai.storage.files import LocalFileStorage

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"
KEYS_ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-0123456789abcdef", "OPENAI_API_KEY": "sk-openai-test-0123456789abcdef"}
CREATED = datetime(2025, 1, 15, 10, 5, tzinfo=UTC)
SRC = SourceCitation(lesson_id="s01e01")


# ------------------------------------------------------------------ fakes


class FakeLLM:
    """Async stand-in for litellm.acompletion; ``reply`` is a string or ``kwargs -> str``."""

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


def make_llm(reply) -> tuple[LLMClient, FakeLLM]:
    fake = FakeLLM(reply)
    return LLMClient(load_config("test", env=KEYS_ENV), fake, sleep=_no_sleep), fake


def mcq(stem: str, outcome: str, correct: str = "Right answer", wrong=("Wrong one", "Wrong two", "Wrong three")) -> dict:
    return {
        "type": "multiple_choice", "stem": stem, "options": [correct, *wrong], "correct": [correct],
        "explanation": "Because the lesson says so.", "learning_outcome_id": outcome, "difficulty": "medium",
    }


def code_q(stem: str, outcome: str) -> dict:
    return {
        "type": "code_output", "stem": stem, "code": "docker run --rm alpine echo hi", "code_language": "bash",
        "options": ["hi", "alpine", "nothing"], "correct": ["hi"], "explanation": "echo prints its argument.",
        "learning_outcome_id": outcome,
    }


# ------------------------------------------------------------------ data


@pytest.fixture(scope="module")
def docker_course():
    return CurriculumEngine().generate_curriculum(TopicMap.from_json(FIXTURE.read_bytes())).course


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


def law_map(**extra) -> TopicMap:
    return TopicMap(
        program_name="Contract Law",
        resolved_name="Contract Law",
        domain="law",
        categories=["Formation", "Validity", "Remedies"],
        concepts=[
            Concept(id=c, name=n, category=cat, difficulty=d, prerequisites=p,
                    summary=f"What {n.lower()} means and how it is applied.", source_ids=["S1"])
            for c, n, cat, d, p in LAW
        ],
        sources=[SourceRef(id="S1", citation=Citation(title="Contract primer", url="https://example.org/1",
                                                     accessed_at=CREATED, publisher="example.org"))],
        created_at=CREATED,
        **extra,
    )


DOCKER_SCRIPT = {
    "sections": [
        {"section": "concept", "narration": "An image is a template; a container is a running instance.", "samples": []},
        {"section": "demo", "narration": "We run hello-world.", "samples": [
            {"kind": "terminal", "language": "bash", "code": "$ docker run hello-world",
             "commands": ["docker run hello-world"]}]},
    ],
    "citations": [{"id": "S1", "title": "Docker docs", "url": "https://docs.docker.com"}],
    "physical_skill": False,
}
LAW_SCRIPT = {
    "sections": [
        {"section": "concept", "narration": "An offer is a definite promise; acceptance must mirror it.", "samples": []},
        {"section": "exercise", "narration": "Decide whether a contract formed.", "samples": []},
    ],
    "citations": [{"id": "S1", "title": "Contract primer", "url": "https://example.org/1"}],
}


def quiz_of(questions: list[Question], **kw) -> AssessmentQuiz:
    data = {"id": "s01e01-quiz", "kind": "lesson", "course_slug": "docker", "scope_id": "s01e01",
            "title": "Quiz", "questions": questions, "pass_threshold": 0.7, "seed": 1}
    data.update(kw)
    return AssessmentQuiz(**data)


def single(qid: str, n: int = 4, correct: int = 0, outcome: str = "lo-01") -> Question:
    return Question(
        id=qid, type="multiple_choice", stem=f"Stem {qid}",
        options=[Option(id="abcdef"[i], text=f"Option {i}") for i in range(n)],
        correct_option_ids=["abcdef"[correct]], explanation="x", learning_outcome_id=outcome, source=SRC,
    )


# ------------------------------------------------------------- validation


def test_single_choice_needs_exactly_one_correct_option() -> None:
    with pytest.raises(ValidationError, match="exactly one correct"):
        Question(id="q1", type="multiple_choice", stem="?", options=[Option(id="a", text="A"), Option(id="b", text="B"),
                 Option(id="c", text="C")], correct_option_ids=["a", "b"], explanation="x",
                 learning_outcome_id="lo-01", source=SRC)
    multi = Question(id="q1", type="multiple_choice", select="multiple", stem="?",
                     options=[Option(id="a", text="A"), Option(id="b", text="B"), Option(id="c", text="C")],
                     correct_option_ids=["a", "b"], explanation="x", learning_outcome_id="lo-01", source=SRC)
    assert multi.correct_positions == [0, 1]


def test_duplicate_options_rejected_case_insensitively() -> None:
    with pytest.raises(ValidationError, match="duplicate options"):
        Question(id="q1", type="multiple_choice", stem="?", options=[Option(id="a", text="Image"),
                 Option(id="b", text=" image "), Option(id="c", text="Container")], correct_option_ids=["a"],
                 explanation="x", learning_outcome_id="lo-01", source=SRC)


def test_season_quiz_needs_ten_questions_and_pass_080() -> None:
    qs = [single(f"q{i}") for i in range(10)]
    quiz = quiz_of(qs, id="s01-quiz", kind="season", scope_id="s01", pass_threshold=0.8)
    assert len(quiz.questions) == 10
    with pytest.raises(ValidationError, match="10 questions"):
        quiz_of(qs[:9], id="s01-quiz", kind="season", scope_id="s01", pass_threshold=0.8)
    with pytest.raises(ValidationError, match="pass threshold"):
        quiz_of(qs, id="s01-quiz", kind="season", scope_id="s01", pass_threshold=0.7)


def test_validate_quiz_reports_coverage_and_code_rules() -> None:
    qs = [single(f"q{i}", correct=i % 4) for i in range(4)]
    qs.append(Question(id="q9", type="code_output", stem="Output?", code={"code": "echo hi", "language": "bash"},
                       options=[Option(id="a", text="hi"), Option(id="b", text="echo"), Option(id="c", text="nothing")],
                       correct_option_ids=["a"], explanation="x", learning_outcome_id="lo-01", source=SRC))
    issues = validate_quiz(quiz_of(qs), required_outcome_ids=["lo-01", "lo-02"], lesson_has_code=False)
    codes = {i.code for i in issues}
    assert "outcome_not_covered" in codes and "code_question_not_allowed" in codes


# ------------------------------------------------------------------ scoring


def test_score_quiz_is_deterministic_with_partial_credit() -> None:
    qs = [
        single("q1", correct=2),
        Question(id="q2", type="multiple_choice", select="multiple", stem="Pick two",
                 options=[Option(id="a", text="A"), Option(id="b", text="B"), Option(id="c", text="C")],
                 correct_option_ids=["a", "c"], explanation="x", learning_outcome_id="lo-01", source=SRC),
        Question(id="q3", type="true_false", stem="True?", options=[Option(id="a", text="True"),
                 Option(id="b", text="False")], correct_option_ids=["b"], explanation="x",
                 learning_outcome_id="lo-01", source=SRC),
        Question(id="q4", type="ordering", stem="Order", options=[Option(id="a", text="1"), Option(id="b", text="2"),
                 Option(id="c", text="3")], correct_order=["a", "b", "c"], explanation="x",
                 learning_outcome_id="lo-01", source=SRC),
        Question(id="q5", type="short_answer", stem="Explain", rubric=[
            RubricCriterion(criterion="names consideration", keywords=["consideration"]),
            RubricCriterion(criterion="names offer", keywords=["offer"])], explanation="x",
            learning_outcome_id="lo-01", source=SRC),
    ]
    quiz = quiz_of(qs)
    answers = {"q1": "c", "q2": ["c", "a"], "q3": "a", "q4": ["a", "b", "c"], "q5": "There was no Consideration.",
               "zz": "a"}
    score = score_quiz(quiz, answers)
    assert score == score_quiz(quiz, answers)
    assert [r.earned for r in score.results] == [1.0, 1.0, 0.0, 1.0, 0.5]
    assert score.earned == 3.5 and score.total == 5 and score.score == 0.7 and score.passed
    assert score.needs_review and score.unknown_question_ids == ["zz"]
    empty = score_quiz(quiz, {})
    assert empty.score == 0 and not empty.passed and not any(r.answered for r in empty.results)


# ------------------------------------------------------------------ shuffle


@settings(max_examples=60, deadline=None)
@given(
    k=st.integers(min_value=3, max_value=6),
    corrects=st.lists(st.integers(min_value=0, max_value=5), min_size=3, max_size=10),
    seed=st.integers(min_value=0, max_value=2**32 - 1),
)
def test_shuffle_is_seeded_and_balances_positions(k: int, corrects: list[int], seed: int) -> None:
    qs = [single(f"q{i}", n=k, correct=c % k) for i, c in enumerate(corrects)]
    out = arrange_questions(qs, seed)
    assert out == arrange_questions(qs, seed)  # reproducible
    for before, after in zip(qs, out):
        assert sorted(o.id for o in after.options) == sorted(o.id for o in before.options)
        assert after.correct_option_ids == before.correct_option_ids
    counts = Counter(q.correct_positions[0] for q in out)
    assert max(counts.get(p, 0) for p in range(k)) - min(counts.get(p, 0) for p in range(k)) <= 1
    assert answer_position_issue(out) is None


# ---------------------------------------------------------------- generator


def outcomes_in(text: str) -> list[str]:
    line = text.split("## Learning outcomes", 1)[1].split("\n", 2)[1]
    return [o["id"] for o in json.loads(line)]


def quiz_reply(count: int, *, code: int = 2, bad: bool = False, start: int = 0):
    def reply(kwargs) -> str:
        msgs = kwargs["messages"]
        first = next(m["content"] for m in msgs if m["role"] == "user")
        outcomes = outcomes_in(first)
        topup = "NEW questions" in msgs[-1]["content"]
        prefix = "T" if topup else "Q"
        qs = [
            code_q(f"{prefix}{n} what prints?", outcomes[n % len(outcomes)]) if n < code
            else mcq(f"{prefix}{n} about {outcomes[n % len(outcomes)]}?", outcomes[n % len(outcomes)])
            for n in range(start, start + count)
        ]
        if bad and not topup:
            qs.append({**mcq("Two right?", outcomes[0]), "correct": ["Right answer", "Wrong one"]})
            qs.append(mcq("Dupes?", outcomes[0], wrong=("right answer", "Other", "More")))
            qs.append(mcq("Unknown outcome?", "lo-nope"))
        return json.dumps({"questions": qs})

    return reply


async def test_lesson_quiz_with_code_from_script(tmp_path, docker_course) -> None:
    lesson = next(les for les in docker_course.lessons if les.learning_outcome_ids)
    material = material_from_script(docker_course, lesson, DOCKER_SCRIPT)
    assert material.has_code and material.sources[0].source_id == "S1"
    llm, fake = make_llm(quiz_reply(7, bad=True))
    result = await QuizGenerator(llm).generate_lesson_quiz(material, course_slug="docker")
    quiz = result.quiz
    assert 5 <= len(quiz.questions) <= 8 and len(fake.calls) == 1
    assert 1 <= sum(q.type == "code_output" for q in quiz.questions) <= 2
    assert sum("dropped draft question" in w for w in result.warnings) >= 2  # two-correct + duplicate options
    assert not result.errors
    storage = LocalFileStorage(tmp_path)
    key = save_quiz(storage, quiz)
    assert key == f"courses/docker/quizzes/{quiz.id}.json"
    assert load_quiz(storage, "docker", quiz.id) == quiz


async def test_short_quiz_gets_one_topup_then_fails_if_still_short(docker_course) -> None:
    lesson = next(les for les in docker_course.lessons if les.learning_outcome_ids)
    material = material_from_script(docker_course, lesson, DOCKER_SCRIPT)
    llm, fake = make_llm(quiz_reply(3, code=1))
    result = await QuizGenerator(llm).generate_lesson_quiz(material, course_slug="docker")
    assert len(fake.calls) == 2 and len(result.quiz.questions) >= 5

    llm, fake = make_llm(json.dumps({"questions": []}))
    with pytest.raises(QuizGenerationError):
        await QuizGenerator(llm).generate_lesson_quiz(material, course_slug="docker")
    assert len(fake.calls) == 2  # exactly one re-ask


async def test_non_it_lesson_gets_no_code_output_questions() -> None:
    course = CurriculumEngine().generate_curriculum(law_map()).course
    lesson = next(les for les in course.lessons if les.learning_outcome_ids)
    material = material_from_script(course, lesson, LAW_SCRIPT)
    assert not material.has_code
    llm, fake = make_llm(quiz_reply(8, code=2))  # a misbehaving model sends code questions anyway
    result = await QuizGenerator(llm).generate_lesson_quiz(material, course_slug="contract-law")
    assert all(q.type != "code_output" for q in result.quiz.questions)
    assert any("no code or terminal samples" in w for w in result.warnings)
    prompt = fake.calls[0]["messages"][-1]["content"]
    assert "Do NOT write code_output" in prompt and "code_output," not in prompt.split("Allowed question types:")[1].split("\n")[0]
