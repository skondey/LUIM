"""Server-side quiz-grading API examples (luim task 7.6).

**Validates: Requirements 13.1, 13.2**

The quiz is stored in the test file storage and graded through the real route. The response
contains score and review data, including a short-answer reference answer, but never the rubric.
"""

from __future__ import annotations

from datetime import datetime

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")

from ddi_ai.access.model import Entitlement, Scope  # noqa: E402
from ddi_ai.assessment.models import (  # noqa: E402
    AssessmentQuiz,
    Option,
    Question,
    RubricCriterion,
    SourceCitation,
)
from ddi_ai.assessment.quiz_generator import save_quiz  # noqa: E402
from tests.unit.api_helpers import build_env  # noqa: E402
from tests.unit.author_fix_helpers import SLUG  # noqa: E402

QUIZ_ID = "s01e01-quiz"
REFERENCE_ANSWER = "A server stores application data."


class CourseEntitlements:
    """Open the course only for the learner under the real Access_Gate."""

    def __init__(self, *user_ids: str) -> None:
        self.user_ids = {str(user_id) for user_id in user_ids}

    async def active(self, user_id: str, now: datetime) -> frozenset[Entitlement]:
        if str(user_id) in self.user_ids:
            return frozenset({Entitlement(Scope.course(SLUG))})
        return frozenset()


def choice_question(number: int) -> Question:
    return Question(
        id=f"choice-{number}",
        type="multiple_choice",
        stem=f"Which option is correct for question {number}?",
        options=[Option(id="a", text="Correct"), Option(id="b", text="Wrong"), Option(id="c", text="Other")],
        correct_option_ids=["a"],
        explanation=f"Option A explains question {number}.",
        learning_outcome_id="lo-quiz",
        source=SourceCitation(lesson_id="s01e01"),
    )


def short_answer_question() -> Question:
    return Question(
        id="short-answer",
        type="short_answer",
        stem="What does a server store?",
        rubric=[RubricCriterion(criterion="mentions application data", keywords=["application data"])],
        reference_answer=REFERENCE_ANSWER,
        explanation="The reference answer names application data.",
        learning_outcome_id="lo-quiz",
        source=SourceCitation(lesson_id="s01e01"),
    )


@pytest.fixture
def quiz_env(tmp_path):
    env = build_env(tmp_path)
    learner = env.add_user("learner@example.com", "student")
    env.client.app.state.access_gate.entitlements = CourseEntitlements(learner)
    quiz = AssessmentQuiz(
        id=QUIZ_ID,
        kind="lesson",
        course_slug=SLUG,
        scope_id="s01e01",
        title="Docker lesson quiz",
        questions=[choice_question(i) for i in range(1, 5)] + [short_answer_question()],
        pass_threshold=0.7,
        seed=1,
    )
    save_quiz(env.storage, quiz)
    return env, learner, quiz


def test_quiz_submission_returns_score_and_review_without_rubrics(quiz_env) -> None:
    env, learner, quiz = quiz_env
    answers = {f"choice-{number}": "a" for number in range(1, 5)}
    answers["short-answer"] = "The server stores application data."

    response = env.client.post(
        f"/api/courses/{SLUG}/quizzes/{QUIZ_ID}/submissions",
        json={"answers": answers},
        headers=env.auth(learner, "student"),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["quiz_id"] == quiz.id
    assert body["score"] == 1.0
    assert body["passed"] is True
    assert len(body["results"]) == len(quiz.questions)

    choice = next(item for item in body["results"] if item["question_id"] == "choice-1")
    assert choice["correct"] is True
    assert choice["correct_answer"] == ["a"]
    assert choice["explanation"] == "Option A explains question 1."
    assert "rubric" not in choice

    short = next(item for item in body["results"] if item["question_id"] == "short-answer")
    assert short["correct"] is True
    assert short["correct_answer"] == [REFERENCE_ANSWER]
    assert short["explanation"] == "The reference answer names application data."
    assert "rubric" not in short
