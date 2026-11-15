"""Property test: reloading an open practice exam preserves its learner view.

**Validates: Requirements 12.5**

The test starts each generated valid exam through the API, then reloads the stored
run through the API using an :class:`InMemoryExamStore`. The generated question ids
all remain in the stored season bank, so reload must preserve the questions and the
open status. Learner projections contain no answer fields.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required for API auth")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")

from ddi_ai.access.model import Entitlement, Scope  # noqa: E402
from ddi_ai.agents.assessment_designer import question_bank_key  # noqa: E402
from ddi_ai.api.routers.practice_exam import EXAM_STORE_STATE_ATTR  # noqa: E402
from ddi_ai.assessment.exam_store import InMemoryExamStore  # noqa: E402
from ddi_ai.assessment.learner_view import QUIZ_ANSWER_FIELDS  # noqa: E402
from ddi_ai.assessment.models import Option, Question, QuestionBank, SourceCitation  # noqa: E402
from ddi_ai.models.base import utc_now  # noqa: E402
from ddi_ai.models.run import GenerationRun  # noqa: E402
from tests.unit.api_helpers import build_env  # noqa: E402
from tests.unit.author_fix_helpers import make_course  # noqa: E402


# Feature: luim-advisor-and-course-creation, Property 11: Reloaded run shows the same questions

SLUG = "reload-course"


class CourseEntitlements:
    """Grant the generated course to the one learner used by the API fixture."""

    def __init__(self, user_id: str) -> None:
        self.user_id = user_id

    async def active(self, user_id: str, now: datetime) -> frozenset[Entitlement]:
        if str(user_id) == self.user_id:
            return frozenset({Entitlement(Scope.course(SLUG))})
        return frozenset()


def make_question(question_id: str, index: int) -> Question:
    return Question(
        id=question_id,
        type="multiple_choice",
        stem=f"Question {index}: which option is correct?",
        options=[
            Option(id="a", text="Alpha"),
            Option(id="b", text="Beta"),
            Option(id="c", text="Gamma"),
        ],
        correct_option_ids=["a"],
        explanation="Alpha is correct.",
        learning_outcome_id="lo-reload",
        source=SourceCitation(lesson_id="s01e01"),
    )


@st.composite
def question_bank_cases(draw: st.DrawFn) -> QuestionBank:
    """Generate a valid bank with unique ids for the configured one-question exam."""
    question_ids = draw(
        st.lists(
            st.from_regex(r"q[0-9a-z]{1,12}", fullmatch=True),
            min_size=1,
            max_size=20,
            unique=True,
        )
    )
    questions = [make_question(question_id, index) for index, question_id in enumerate(question_ids, start=1)]
    return QuestionBank(course_slug=SLUG, scope_id="s01", questions=questions)


def all_keys(value: Any) -> set[str]:
    """Return every mapping key in a learner response, including nested keys."""
    if isinstance(value, dict):
        return set(value) | {key for child in value.values() for key in all_keys(child)}
    if isinstance(value, list):
        return {key for child in value for key in all_keys(child)}
    return set()


@pytest.fixture
def exam_env(tmp_path: Any) -> Iterator[tuple[Any, str]]:
    """Build the normal API fixture with a certified course and an entitled learner."""
    from tests.unit.api_helpers import make_config

    config = make_config()
    config = config.model_copy(
        update={
            "auth": config.auth.model_copy(update={"endpoint_rate_limit": 100_000}),
            "learning": config.learning.model_copy(update={"write_rate_limit_per_minute": 100_000}),
        }
    )
    execute = config.execute.model_copy(
        update={
            "practice_exam": config.execute.practice_exam.model_copy(update={"question_count": 1}),
        }
    )
    env = build_env(tmp_path, config.model_copy(update={"execute": execute}))
    learner = env.add_user("reload-learner@example.com", "student")
    env.client.app.state.access_gate.entitlements = CourseEntitlements(learner)

    now = utc_now()
    env.storage.save(f"courses/{SLUG}/spec/course.json", make_course(slug=SLUG).to_json().encode())
    current_run = GenerationRun(
        id=uuid.uuid4(),
        program_name="Reload property",
        mode="auto",
        phase="deliver",
        status="completed",
        params={"certification": {"enabled": True}},
        started_at=now,
        finished_at=now,
        created_at=now,
        updated_at=now,
    )
    env.state.save(current_run, {"execute": {"course_slug": SLUG}})

    with env.client:
        yield env, learner


# Feature: luim-advisor-and-course-creation, Property 11: Reloaded run shows the same questions
@settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(bank=question_bank_cases())
def test_reloaded_open_run_preserves_questions_and_status(
    exam_env: tuple[Any, str], bank: QuestionBank
) -> None:
    """**Validates: Requirements 12.5**"""
    env, learner = exam_env
    env.storage.save(question_bank_key(SLUG, "s01"), bank.to_json().encode())
    env.client.app.state.__dict__[EXAM_STORE_STATE_ATTR] = InMemoryExamStore()

    started_response = env.client.post(
        f"/api/courses/{SLUG}/practice-exam/runs",
        headers=env.auth(learner, "student"),
    )
    assert started_response.status_code == 201, started_response.text
    started = started_response.json()

    assert started["status"] == "open"
    assert not (all_keys(started["questions"]) & QUIZ_ANSWER_FIELDS)

    reloaded_response = env.client.get(
        f"/api/courses/{SLUG}/practice-exam/runs/{started['run_id']}",
        headers=env.auth(learner, "student"),
    )
    assert reloaded_response.status_code == 200, reloaded_response.text
    reloaded = reloaded_response.json()

    assert reloaded["status"] == started["status"] == "open"
    assert reloaded["questions"] == started["questions"]
    assert not (all_keys(reloaded["questions"]) & QUIZ_ANSWER_FIELDS)
