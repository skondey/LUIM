"""Example coverage for learner-visible Current_Run fields on course detail."""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")
pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required for API auth")

from ddi_ai.access.model import Entitlement, Scope  # noqa: E402
from ddi_ai.models.base import utc_now  # noqa: E402
from ddi_ai.models.run import GenerationRun  # noqa: E402
from tests.unit.api_helpers import build_env  # noqa: E402
from tests.unit.author_fix_helpers import SLUG, make_course  # noqa: E402


class CourseEntitlements:
    """Course Entitlement source used by the learner detail requests."""

    def __init__(self, *user_ids: str) -> None:
        self.user_ids = {str(user_id) for user_id in user_ids}

    async def active(self, user_id: str, now: datetime) -> frozenset[Entitlement]:
        if str(user_id) in self.user_ids:
            return frozenset({Entitlement(Scope.course(SLUG))})
        return frozenset()


@pytest.fixture
def detail_env(tmp_path):
    env = build_env(tmp_path)
    learner = env.add_user("learner@example.com", "student")
    env.client.app.state.access_gate.entitlements = CourseEntitlements(learner)
    env.storage.save(f"courses/{SLUG}/spec/course.json", make_course().to_json().encode())
    return env, learner


def save_current_run(env, params: dict[str, object]) -> None:
    now = utc_now()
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


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        pytest.param(
            {"labs": True, "lab_options": {"sandboxes": True, "demos": True}},
            True,
            id="labs-on-sandboxes-on",
        ),
        pytest.param(
            {"labs": True, "lab_options": {"sandboxes": False, "demos": True}},
            False,
            id="labs-on-sandboxes-off",
        ),
        pytest.param(
            {"labs": False, "lab_options": {"sandboxes": True, "demos": True}},
            False,
            id="labs-off",
        ),
    ],
)
def test_course_detail_reports_current_run_sandbox_labs(detail_env, params, expected) -> None:
    env, learner = detail_env
    save_current_run(env, params)

    response = env.client.get(f"/api/courses/{SLUG}", headers=env.auth(learner, "student"))

    assert response.status_code == 200
    body = response.json()
    assert body["current_run_sandbox_labs"] is expected


def test_course_detail_uses_legacy_default_when_lab_options_are_absent(detail_env) -> None:
    """Runs written before lab_options existed treat sandbox labs as enabled by default."""
    env, learner = detail_env
    save_current_run(env, {"labs": True})

    response = env.client.get(f"/api/courses/{SLUG}", headers=env.auth(learner, "student"))

    assert response.status_code == 200
    assert response.json()["current_run_sandbox_labs"] is True


def test_course_detail_without_current_run_returns_null_fields(detail_env) -> None:
    env, learner = detail_env

    response = env.client.get(f"/api/courses/{SLUG}", headers=env.auth(learner, "student"))

    assert response.status_code == 200
    body = response.json()
    assert body["current_run_sandbox_labs"] is None
    assert body["current_run_certification"] is None
    assert body["exam_settings"] is None


def test_certified_current_run_returns_configured_exam_settings(detail_env) -> None:
    env, learner = detail_env
    save_current_run(env, {"labs": True, "certification": {"enabled": True}})

    response = env.client.get(f"/api/courses/{SLUG}", headers=env.auth(learner, "student"))

    assert response.status_code == 200
    body = response.json()
    assert body["current_run_certification"] is True
    assert body["exam_settings"]["question_count"] == env.config.execute.practice_exam.question_count
    assert body["exam_settings"]["pass_mark"] == env.config.execute.practice_exam.pass_mark


def test_uncertified_current_run_hides_exam_settings(detail_env) -> None:
    env, learner = detail_env
    save_current_run(env, {"labs": True, "certification": {"enabled": False}})

    response = env.client.get(f"/api/courses/{SLUG}", headers=env.auth(learner, "student"))

    assert response.status_code == 200
    body = response.json()
    assert body["current_run_certification"] is False
    assert body["exam_settings"] is None
