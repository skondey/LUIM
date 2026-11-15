"""Property test: exam scoring and pass rule (task 4.5, Property 13).

**Validates: Requirements 12.7, 12.8**

* Score: for any drawn questions and any answers, ``score_exam`` returns the
  sum of the points of the questions answered correctly as ``earned``, and the
  sum of the points of every drawn question as ``total``. Unanswered questions
  score 0.
* Pass rule: for any pass_mark in [0, 1], ``pass_result`` is true exactly when
  ``earned / total >= pass_mark``.

Only choice (multiple choice, true/false) and ordering questions are drawn. A
short answer earns partial credit per rubric keyword, so it does not fit the
"points of the questions answered correctly" rule.
"""

# Feature: luim-advisor-and-course-creation, Property 13: Exam scoring and pass rule

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.assessment.exam import pass_result, score_exam
from ddi_ai.assessment.models import Option, Question, SourceCitation
from ddi_ai.assessment.quiz_generator import Answer

PBT_SETTINGS = settings(max_examples=100, deadline=None)

OPTION_IDS = "abcdefgh"  # valid Identifier values, at most 6 are used per question
LEARNING_OUTCOME_ID = "lo-exam-scoring"
SOURCE = SourceCitation(lesson_id="s01e01")


def expected_correct(question: Question, answer: Answer | None) -> bool:
    """Whether ``answer`` is correct for ``question``, from the stored key.

    Choice questions need exactly the correct option ids. Ordering questions need
    the items in the correct order. An unanswered question is never correct.
    """
    if answer is None:
        return False
    given = [answer] if isinstance(answer, str) else list(answer)
    if not given:
        return False
    if question.type == "ordering":
        return given == question.correct_order
    return set(given) == set(question.correct_option_ids)


@st.composite
def answered_question(draw, qid: str) -> tuple[Question, Answer | None]:
    """A valid choice or ordering question with its points, and one answer.

    The answer is correct, wrong, or unanswered (``None`` or an empty list). Wrong
    answers are drawn at random, so they may occasionally match the key. The
    expected score is worked out from the key, not from the answer mode.
    """
    kind = draw(st.sampled_from(["multiple_choice", "true_false", "ordering"]))
    points = draw(st.integers(min_value=1, max_value=10))
    common = {
        "id": qid,
        "stem": "Which statement applies?",
        "explanation": "The key explains the answer.",
        "learning_outcome_id": LEARNING_OUTCOME_ID,
        "source": SOURCE,
        "points": points,
    }

    if kind == "ordering":
        size = draw(st.integers(min_value=2, max_value=6))
        ids = list(OPTION_IDS[:size])
        options = [Option(id=item, text=f"Step {item}") for item in draw(st.permutations(ids))]
        correct_order = list(draw(st.permutations(ids)))
        question = Question(type="ordering", options=options, correct_order=correct_order, **common)
    else:
        if kind == "true_false":
            options = [Option(id="a", text="True"), Option(id="b", text="False")]
            ids = ["a", "b"]
            select = "single"
            correct_ids = [draw(st.sampled_from(ids))]
        else:
            size = draw(st.integers(min_value=3, max_value=6))
            ids = list(OPTION_IDS[:size])
            options = [Option(id=item, text=f"Choice {item}") for item in ids]
            select = draw(st.sampled_from(["single", "multiple"]))
            if select == "single":
                correct_ids = [draw(st.sampled_from(ids))]
            else:
                correct_ids = draw(st.lists(st.sampled_from(ids), min_size=1, max_size=size - 1, unique=True))
        question = Question(
            type=kind,
            select=select,
            options=options,
            correct_option_ids=correct_ids,
            **common,
        )

    mode = draw(st.sampled_from(["unanswered", "correct", "other"]))
    answer: Answer | None
    if mode == "unanswered":
        answer = draw(st.sampled_from([None, []]))
    elif mode == "correct":
        if kind == "ordering":
            answer = list(question.correct_order)
        elif question.select == "single" and draw(st.booleans()):
            answer = question.correct_option_ids[0]
        else:
            answer = list(question.correct_option_ids)
    elif kind == "ordering":
        answer = list(draw(st.permutations(ids)))
    else:
        answer = draw(st.lists(st.sampled_from(ids), max_size=len(ids), unique=True))
    return question, answer


@st.composite
def exam_case(draw) -> tuple[list[Question], dict[str, Answer]]:
    """1-12 drawn questions with unique ids, and the answers the learner gave.

    Unanswered questions have no entry in the answer map.
    """
    count = draw(st.integers(min_value=1, max_value=12))
    questions: list[Question] = []
    answers: dict[str, Answer] = {}
    for index in range(count):
        question, answer = draw(answered_question(f"q{index:02d}"))
        questions.append(question)
        if answer is not None:
            answers[question.id] = answer
    return questions, answers


def expected_totals(questions: list[Question], answers: dict[str, Answer]) -> tuple[int, int]:
    """``(earned, total)`` from the key: points of correct questions and points of all questions."""
    earned = sum(q.points for q in questions if expected_correct(q, answers.get(q.id)))
    total = sum(q.points for q in questions)
    return earned, total


@PBT_SETTINGS
@given(case=exam_case())
def test_score_is_sum_of_points_of_correctly_answered_questions(
    case: tuple[list[Question], dict[str, Answer]],
) -> None:
    """**Validates: Requirements 12.7**

    The score's ``earned`` equals the points of the correctly answered questions,
    and ``total`` equals the points of every drawn question.
    """
    questions, answers = case

    result = score_exam(questions, answers)

    expected_earned, expected_total = expected_totals(questions, answers)
    assert result.earned == expected_earned
    assert result.total == expected_total
    assert [r.question_id for r in result.results] == [q.id for q in questions]


@PBT_SETTINGS
@given(case=exam_case(), data=st.data())
def test_passed_exactly_when_earned_over_total_meets_pass_mark(
    case: tuple[list[Question], dict[str, Answer]],
    data: st.DataObject,
) -> None:
    """**Validates: Requirements 12.8**

    For any pass_mark in [0, 1], ``pass_result`` is true exactly when
    ``earned / total >= pass_mark``. The draw includes the exact ratio, so the
    boundary case where the score equals the pass mark is tested too.
    """
    questions, answers = case
    result = score_exam(questions, answers)
    earned, total = expected_totals(questions, answers)

    pass_mark = data.draw(
        st.one_of(
            st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
            st.just(earned / total),
        ),
        label="pass_mark",
    )

    passed = pass_result(result.earned, result.total, pass_mark)

    assert passed == (earned / total >= pass_mark)
