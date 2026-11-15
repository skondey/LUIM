"""Practice-exam API examples (luim task 7.6).

**Validates: Requirements 7.5, 12.4, 12.5, 12.11, 12.12, 14.5, 15.1, 15.2**

The fixtures use the real FastAPI routes, local file storage, an in-memory run store,
and deterministic question-bank documents. No time-limit or late-submission behaviour is
asserted because the practice exam has no time limit.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from uuid import uuid4

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")

from ddi_ai.access.model import Entitlement, Scope  # noqa: E402
from ddi_ai.assessment.exam_store import InMemoryExamStore  # noqa: E402
from ddi_ai.assessment.models import Option, Question, QuestionBank, RubricCriterion, SourceCitation  # noqa: E402
from ddi_ai.models.base import utc_now  # noqa: E402
from ddi_ai.models.run import GenerationRun  # noqa: E402
from tests.unit.api_helpers import build_env  # noqa: E402
from tests.unit.author_fix_helpers import SLUG, make_course  # noqa: E402

QUESTION_COUNT = 20
BANK_PATH = f"courses/{SLUG}/assessments/question-bank-s01.json"
ANSWER_BANK_PATH = f"courses/{SLUG}/assessments/practice_exam.json"
ANSWER_MARKER = "ANSWER-BANK-SECRET"


class CourseEntitlements:
    """Open a course entitlement for selected users while using the real Access_Gate."""

    def __init__(self, *user_ids: str) -> None:
        self.user_ids = {str(user_id) for user_id in user_ids}

    async def active(self, user_id: str, now: datetime) -> frozenset[Entitlement]:
        if str(user_id) in self.user_ids:
            return frozenset({Entitlement(Scope.course(SLUG))})
        return frozenset()


def make_question(number: int, *, short_answer: bool = False) -> Question:
    qid = f"q{number:02d}"
    if short_answer:
        return Question(
            id=qid,
            type="short_answer",
            stem="Explain what a server stores.",
            rubric=[RubricCriterion(criterion="names the server", keywords=["server"])],
            reference_answer="A server stores the application data.",
            explanation=ANSWER_MARKER,
            learning_outcome_id="lo-practice",
            source=SourceCitation(lesson_id="s01e01"),
        )
    return Question(
        id=qid,
        type="multiple_choice",
        stem=f"Which answer belongs to question {number}?",
        options=[Option(id="a", text="Alpha"), Option(id="b", text="Beta"), Option(id="c", text="Gamma")],
        correct_option_ids=["a"],
        explanation=ANSWER_MARKER,
        learning_outcome_id="lo-practice",
        source=SourceCitation(lesson_id="s01e01"),
    )


def install_course(env, *, certification: bool, question_total: int, owner_id: str | None = None) -> None:
    """Install a completed certified run and a deterministic bank in local storage."""
    env.storage.save(f"courses/{SLUG}/spec/course.json", make_course().to_json().encode())
    questions = [make_question(i, short_answer=i == question_total) for i in range(1, question_total + 1)]
    bank = QuestionBank(course_slug=SLUG, scope_id="s01", questions=questions)
    env.storage.save(BANK_PATH, bank.to_json().encode())
    env.storage.save(ANSWER_BANK_PATH, json.dumps({"secret": ANSWER_MARKER}).encode())

    now = utc_now()
    params: dict[str, object] = {"certification": {"enabled": certification}}
    if owner_id is not None:
        params["owner_id"] = owner_id
    run = GenerationRun(
        id=uuid4(),
        program_name="Docker",
        mode="auto",
        phase="deliver",
        status="completed",
        params=params,
        started_at=now,
        finished_at=now,
        created_at=now,
        updated_at=now,
    )
    env.state.save(run, {"execute": {"course_slug": SLUG}})
    env.client.app.state.exam_store = InMemoryExamStore()


@pytest.fixture
def exam_env(tmp_path):
    env = build_env(tmp_path)
    learner = env.add_user("learner@example.com", "student")
    other = env.add_user("other@example.com", "student")
    author = env.add_user("author@example.com", "lecturer")
    env.client.app.state.access_gate.entitlements = CourseEntitlements(learner, other)
    return env, learner, other, author


def start_url() -> str:
    return f"/api/courses/{SLUG}/practice-exam/runs"


def test_start_returns_404_when_certification_is_off(exam_env) -> None:
    env, learner, _other, _author = exam_env
    install_course(env, certification=False, question_total=20)

    response = env.client.post(start_url(), headers=env.auth(learner, "student"))

    assert response.status_code == 404
    assert response.json()["error"] == "not_found"


def test_start_returns_pool_too_small_conflict(exam_env) -> None:
    env, learner, _other, _author = exam_env
    install_course(env, certification=True, question_total=19)

    response = env.client.post(start_url(), headers=env.auth(learner, "student"))

    assert response.status_code == 409
    assert response.json()["error"] == "exam_pool_too_small"


def test_successful_start_returns_questions_without_answer_bank_content(exam_env) -> None:
    env, learner, _other, _author = exam_env
    install_course(env, certification=True, question_total=20)

    response = env.client.post(start_url(), headers=env.auth(learner, "student"))

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["question_count"] == QUESTION_COUNT
    assert len(body["questions"]) == QUESTION_COUNT
    assert ANSWER_MARKER not in response.text
    for question in body["questions"]:
        assert not {
            "correct_option_ids",
            "correct_order",
            "rubric",
            "reference_answer",
            "explanation",
            "accepted_answers",
        } & question.keys()


def test_repeat_start_keeps_ten_and_adds_ten_new_questions(exam_env) -> None:
    env, learner, _other, _author = exam_env
    install_course(env, certification=True, question_total=30)
    headers = env.auth(learner, "student")

    first = env.client.post(start_url(), headers=headers)
    second = env.client.post(start_url(), headers=headers)

    assert first.status_code == second.status_code == 201, (first.text, second.text)
    first_ids = {question["id"] for question in first.json()["questions"]}
    second_ids = [question["id"] for question in second.json()["questions"]]
    store = env.client.app.state.exam_store
    assert len(second_ids) == QUESTION_COUNT
    assert len(set(second_ids)) == QUESTION_COUNT
    assert len(set(second_ids) & first_ids) == 10
    assert len(set(second_ids) - first_ids) == 10
    record = asyncio.run(store.get(learner, second.json()["run_id"]))
    assert record is not None
    assert len(record.kept_question_ids) == 10
    assert len(record.new_question_ids) == 10
    assert list(record.question_ids) == list(record.kept_question_ids) + list(record.new_question_ids)


def test_foreign_learner_cannot_read_another_learners_run(exam_env) -> None:
    env, learner, other, _author = exam_env
    install_course(env, certification=True, question_total=20)
    started = env.client.post(start_url(), headers=env.auth(learner, "student"))
    run_id = started.json()["run_id"]

    response = env.client.get(
        f"{start_url()}/{run_id}",
        headers=env.auth(other, "student"),
    )

    assert response.status_code == 404
    assert response.json()["error"] == "not_found"


def test_course_owner_author_cannot_read_answer_banks(exam_env) -> None:
    env, learner, _other, author = exam_env
    install_course(env, certification=True, question_total=20, owner_id=author)

    response = env.client.get(
        f"/api/courses/{SLUG}/files/assessments/question-bank-s01.json",
        headers=env.auth(author, "lecturer"),
        follow_redirects=False,
    )

    assert response.status_code == 404
    assert ANSWER_MARKER not in response.text


def test_timely_submission_returns_review_answers_for_this_run_only(exam_env) -> None:
    env, learner, _other, _author = exam_env
    install_course(env, certification=True, question_total=20)
    headers = env.auth(learner, "student")
    started = env.client.post(start_url(), headers=headers)
    assert started.status_code == 201
    body = started.json()
    answers = {question["id"]: "a" for question in body["questions"] if question["type"] != "short_answer"}
    answers["q20"] = "The server stores application data."

    response = env.client.post(
        f"{start_url()}/{body['run_id']}/submission",
        json={"answers": answers},
        headers=headers,
    )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "submitted"
    assert {item["question_id"] for item in result["results"]} == {
        question["id"] for question in body["questions"]
    }
    short = next(item for item in result["results"] if item["question_id"] == "q20")
    assert short["reference_answer"] == "A server stores the application data."
    assert short["explanation"] == ANSWER_MARKER
    assert "rubric" not in short


def test_second_submission_is_refused_without_rescoring(exam_env) -> None:
    env, learner, _other, _author = exam_env
    install_course(env, certification=True, question_total=20)
    headers = env.auth(learner, "student")
    started = env.client.post(start_url(), headers=headers)
    run_id = started.json()["run_id"]

    first = env.client.post(f"{start_url()}/{run_id}/submission", json={"answers": {}}, headers=headers)
    second = env.client.post(f"{start_url()}/{run_id}/submission", json={"answers": {}}, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["error"] == "exam_already_submitted"
