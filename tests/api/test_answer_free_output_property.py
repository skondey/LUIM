"""Property coverage for learner answer release at the exam and quiz routes.

The route projections keep answer keys out of open and void practice-exam responses. A
submitted exam releases review data only for that run, while submitted quiz grading releases
the answer and explanation for every question in that quiz. Short-answer reference answers are
carried in the released ``correct_answer`` value; rubrics remain private.

**Validates: Requirements 10.7, 12.6, 12.11, 12.13, 13.1, 13.2**
"""

# Feature: luim-advisor-and-course-creation, Property 12: Answer release before and after submission
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.api.routers.practice_exam import _open_body, _submitted_body, _void_body
from ddi_ai.api.routers.quiz_grading import _grade
from ddi_ai.assessment.learner_view import QUIZ_ANSWER_FIELDS, learner_question
from ddi_ai.assessment.models import (
    CHOICE_TYPES,
    AssessmentQuiz,
    CodeSnippet,
    Option,
    Question,
    RubricCriterion,
    SourceCitation,
)
from ddi_ai.assessment.quiz_generator import score_questions

PBT_SETTINGS = settings(max_examples=100, deadline=None)

QUESTION_TYPES = ("multiple_choice", "true_false", "code_output", "ordering", "short_answer")
TEXT = st.text(alphabet="abcdefghijklmnopqrstuvwxyz ", min_size=1, max_size=16).filter(
    lambda value: value.strip() != ""
)


@st.composite
def questions(draw: st.DrawFn) -> list[Question]:
    """Build a varied run/quiz and always include a short-answer question."""
    types = draw(st.lists(st.sampled_from(QUESTION_TYPES), min_size=5, max_size=7))
    if "short_answer" not in types:
        types.append("short_answer")

    result: list[Question] = []
    for index, question_type in enumerate(types):
        options: list[Option] = []
        correct_option_ids: list[str] = []
        correct_order: list[str] = []
        rubric: list[RubricCriterion] = []
        reference_answer: str | None = None
        code: CodeSnippet | None = None
        select = "single"

        if question_type == "true_false":
            options = [Option(id="a", text="True"), Option(id="b", text="False")]
            correct_option_ids = [draw(st.sampled_from(["a", "b"]))]
        elif question_type in ("multiple_choice", "code_output"):
            ids = ["a", "b", "c"]
            options = [Option(id=option_id, text=f"Choice {option_id}") for option_id in ids]
            if question_type == "code_output":
                code = CodeSnippet(code="print('answer')", language="python")
            if question_type == "multiple_choice" and draw(st.booleans()):
                select = "multiple"
                correct_option_ids = draw(st.lists(st.sampled_from(ids), min_size=1, max_size=2, unique=True))
            else:
                correct_option_ids = [draw(st.sampled_from(ids))]
        elif question_type == "ordering":
            ids = ["a", "b", "c"]
            options = [Option(id=option_id, text=f"Item {option_id}") for option_id in ids]
            correct_order = list(draw(st.permutations(ids)))
        else:
            rubric = [RubricCriterion(criterion=f"criterion-{index}", points=1)]
            reference_answer = f"reference answer {index}"

        result.append(
            Question(
                id=f"question-{index}",
                type=question_type,
                select=select,
                stem=f"Question {index} {draw(TEXT)}",
                code=code,
                options=options,
                correct_option_ids=correct_option_ids,
                correct_order=correct_order,
                rubric=rubric,
                reference_answer=reference_answer,
                explanation=f"Explanation {index} {draw(TEXT)}",
                learning_outcome_id=f"outcome-{index}",
                source=SourceCitation(lesson_id="s01e01"),
                points=draw(st.integers(min_value=1, max_value=3)),
            )
        )
    return result


def _answer_for(question: Question) -> str | list[str]:
    if question.type in CHOICE_TYPES:
        return list(question.correct_option_ids)
    if question.type == "ordering":
        return list(question.correct_order)
    assert question.reference_answer is not None
    return question.reference_answer


def _all_keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {key for child in value.values() for key in _all_keys(child)}
    if isinstance(value, list):
        return {key for child in value for key in _all_keys(child)}
    return set()


def _open_run(run_id: str, question_ids: list[str]) -> SimpleNamespace:
    return SimpleNamespace(
        id=run_id,
        status="open",
        count=len(question_ids),
        pass_mark=0.75,
        question_ids=tuple(question_ids),
    )


@PBT_SETTINGS
@given(question_list=questions())
def test_exam_views_withhold_answers_until_submission(question_list: list[Question]) -> None:
    """**Validates: Requirements 10.7, 12.6, 12.13**

    Open and void route responses never expose answer fields, correct options or references.
    """
    run = _open_run("run-open", [question.id for question in question_list])
    open_body = _open_body(run, question_list)
    void_body = _void_body(SimpleNamespace(id="run-void", status="void"))

    for body in (open_body, void_body):
        keys = _all_keys(body)
        assert QUIZ_ANSWER_FIELDS.isdisjoint(keys)
        assert "correct_answer" not in keys
        assert "reference_answer" not in keys


@PBT_SETTINGS
@given(question_list=questions())
def test_submitted_exam_releases_only_this_runs_answers(question_list: list[Question]) -> None:
    """**Validates: Requirements 10.7, 12.6, 12.11, 12.13**

    Before submission every question uses the learner projection. After submission, the review
    contains answers, explanations and short-answer references only for the run's question ids,
    never a rubric or a question from outside the run.
    """
    projected = [_all_keys(learner_question(question)) for question in question_list]
    assert all(QUIZ_ANSWER_FIELDS.isdisjoint(keys) for keys in projected)
    assert all("correct_option_ids" not in keys and "correct_order" not in keys for keys in projected)

    answers = {question.id: _answer_for(question) for question in question_list}
    scored = score_questions(question_list, answers)
    run = SimpleNamespace(
        id="run-submitted",
        status="submitted",
        count=len(question_list),
        pass_mark=0.75,
        submitted_at=datetime(2027, 1, 1, tzinfo=UTC),
        earned=sum(result.earned for result in scored),
        total=sum(result.points for result in scored),
        passed=True,
        results=tuple(
            {
                "question_id": result.question_id,
                "answered": result.answered,
                "correct": result.correct,
                "earned": result.earned,
                "points": result.points,
            }
            for result in scored
        ),
    )
    unrelated = Question(
        id="outside-this-run",
        type="short_answer",
        stem="Outside question",
        rubric=[RubricCriterion(criterion="outside", points=1)],
        reference_answer="outside reference",
        explanation="Outside explanation",
        learning_outcome_id="outside-outcome",
        source=SourceCitation(lesson_id="s01e01"),
    )

    body = _submitted_body(run, {question.id: question for question in [*question_list, unrelated]})
    results = body["results"]
    assert {result["question_id"] for result in results} == {question.id for question in question_list}
    assert "outside-this-run" not in {result["question_id"] for result in results}

    by_id = {question.id: question for question in question_list}
    for result in results:
        question = by_id[result["question_id"]]
        assert result["explanation"] == question.explanation
        assert "rubric" not in result
        if question.type in CHOICE_TYPES:
            assert result["correct_answer"] == list(question.correct_option_ids)
            assert "reference_answer" not in result
        elif question.type == "ordering":
            assert result["correct_answer"] == list(question.correct_order)
            assert "reference_answer" not in result
        else:
            assert result["correct_answer"] is None
            assert result["reference_answer"] == question.reference_answer


@PBT_SETTINGS
@given(question_list=questions())
def test_submitted_quiz_releases_answers_explanations_and_short_references(
    question_list: list[Question],
) -> None:
    """**Validates: Requirements 13.1, 13.2**

    Quiz grading releases each quiz question's correct answer and explanation. For short answers,
    the reference answer is represented by the one-item ``correct_answer`` list used by the route;
    the rubric and the raw ``reference_answer`` field never cross the response boundary.
    """
    quiz = AssessmentQuiz(
        id="lesson-quiz",
        kind="lesson",
        course_slug="answer-release-course",
        scope_id="s01e01",
        title="Answer release quiz",
        questions=question_list,
        pass_threshold=0.7,
        seed=1,
    )
    answers = {question.id: _answer_for(question) for question in question_list}

    body = _grade(quiz, answers)

    results = body["results"]
    assert [result["question_id"] for result in results] == [question.id for question in question_list]
    by_id = {question.id: question for question in question_list}
    for result in results:
        question = by_id[result["question_id"]]
        assert result["explanation"] == question.explanation
        assert "rubric" not in result
        assert "reference_answer" not in result
        if question.type in CHOICE_TYPES:
            assert result["correct_answer"] == list(question.correct_option_ids)
        elif question.type == "ordering":
            assert result["correct_answer"] == list(question.correct_order)
        else:
            assert result["correct_answer"] == [question.reference_answer]


__all__ = []
