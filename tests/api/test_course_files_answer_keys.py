"""Answer keys stay out of the learner's reach (course files, course document, media signing).

``assessments/practice_exam.json`` and ``assessments/question-bank-sNN.json`` hold the correct
options and explanations. Learners with an Entitlement must not read them through any route:

* ``GET /api/courses/{slug}/files/{path}`` answers 404 (no signed URL to follow);
* ``GET /api/courses/{slug}`` does not list them in ``assets``;
* ``GET /api/media/sign`` refuses them with the same 404 as a missing file.

Admins read them (200). Authors are not Admins, so the existing rule (answer keys and QA
artefacts are Admin-only) keeps them hidden from Authors too; see the note on that test.

Offline: in-memory users, local file storage, a test Entitlement source (tests/unit/api_helpers.py).
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")

from ddi_ai.access.model import Entitlement, Scope  # noqa: E402
from ddi_ai.api.routers.courses import is_restricted_asset  # noqa: E402
from tests.unit.api_helpers import build_env  # noqa: E402
from tests.unit.author_fix_helpers import SLUG, make_course  # noqa: E402

ANSWER_MARKER = "ANSWER-KEY-MARKER"
SANDBOX_MARKER = "SANDBOX-SOLUTION-MARKER"
PRACTICE_EXAM = f"courses/{SLUG}/assessments/practice_exam.json"
ANSWER_KEYS = (
    "assessments/practice_exam.json",
    "assessments/question-bank-s01.json",
    "assessments/question-bank-s02.json",
)
LESSON_FILE = "videos/s01e01.mp4"
LESSON_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"0123456789" * 10
SANDBOX_SPEC = {
    "lesson_id": "s01e01",
    "instructions": "Run a container named web.",
    "reference_solution": SANDBOX_MARKER,
    "validators": [{
        "id": "v1", "filename": "check.sh", "timeout_seconds": 30,
        "content": 'check web.running true "container web is running"\n',
    }],
}


class CourseEntitlements:
    """Access_Gate ``EntitlementSource``: an open-ended Entitlement for the course, for the listed users."""

    def __init__(self, *user_ids: str) -> None:
        self.user_ids = {str(u) for u in user_ids}

    async def active(self, user_id: str, now: datetime) -> frozenset[Entitlement]:
        return frozenset({Entitlement(Scope.course(SLUG))}) if str(user_id) in self.user_ids else frozenset()


def _answer_key(question_id: str) -> bytes:
    body = {"questions": [{"id": question_id, "correct_option_ids": ["b"], "explanation": ANSWER_MARKER}]}
    return json.dumps(body).encode()


@pytest.fixture()
def env(tmp_path):
    """A course with answer keys and a lesson file. Users are created per test by :func:`people`."""
    env = build_env(tmp_path)
    base = f"courses/{SLUG}"
    env.storage.save(f"{base}/spec/course.json", make_course().to_json().encode())
    env.storage.save(PRACTICE_EXAM, _answer_key("exam-q1"))
    for season in ("s01", "s02"):
        env.storage.save(f"{base}/assessments/question-bank-{season}.json", _answer_key(f"{season}-q1"))
    env.storage.save(f"{base}/{LESSON_FILE}", LESSON_BYTES)
    return env


def people(env) -> tuple[str, str, str]:
    """(learner, author, admin). Only the learner holds the course Entitlement."""
    learner = env.add_user("learner@example.com", "student")
    author = env.add_user("author@example.com", "lecturer")
    admin = env.add_user("admin@example.com", "admin")
    env.client.app.state.access_gate.entitlements = CourseEntitlements(learner)
    return learner, author, admin


def _url(path: str) -> str:
    return f"/api/courses/{SLUG}/files/{path}"


# ------------------------------------------------------------------ course files route


@pytest.mark.parametrize("path", ANSWER_KEYS)
def test_learner_with_entitlement_gets_404_for_answer_keys(env, path: str) -> None:
    learner, _author, _admin = people(env)
    r = env.client.get(_url(path), headers=env.auth(learner, "student"), follow_redirects=False)
    assert r.status_code == 404
    assert "location" not in r.headers and ANSWER_MARKER not in r.text


@pytest.mark.parametrize(
    "path",
    [
        "assessments/practice_exam.json.",  # Windows drops the trailing dot: same stored file
        "assessments./practice_exam.json",  # Windows drops a folder's trailing dot too
        "Assessments/Practice_Exam.JSON",  # case-insensitive file system
        "assessments/question-bank-s01.json..",  # refused by path validation (422), nothing is read
    ],
)
def test_learner_gets_no_answer_key_through_aliases(env, path: str) -> None:
    learner, _author, _admin = people(env)
    r = env.client.get(_url(path), headers=env.auth(learner, "student"), follow_redirects=False)
    assert r.status_code in (404, 422)
    assert "location" not in r.headers and ANSWER_MARKER not in r.text


def test_admin_reads_answer_keys(env) -> None:
    _learner, _author, admin = people(env)
    for path in ANSWER_KEYS:
        r = env.client.get(_url(path), headers=env.auth(admin, "admin"))  # follows the signed redirect
        assert r.status_code == 200, path
        assert ANSWER_MARKER.encode() in r.content


def test_author_is_not_an_admin_so_answer_keys_stay_hidden(env) -> None:
    """Existing rule: answer keys and QA artefacts are Admin-only (same as solutions/ and qa/).

    The request asked for Authors to read them too. That would change the Admin-only rule,
    so this test keeps the current behaviour until the owner decides otherwise.
    """
    _learner, author, _admin = people(env)
    for path in ANSWER_KEYS:
        r = env.client.get(_url(path), headers=env.auth(author, "lecturer"), follow_redirects=False)
        assert r.status_code == 404, path


def test_learner_with_entitlement_still_gets_lesson_files(env) -> None:
    learner, _author, _admin = people(env)
    r = env.client.get(_url(LESSON_FILE), headers=env.auth(learner, "student"), follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"].startswith(f"/api/media/f/courses/{SLUG}/{LESSON_FILE}?")
    served = env.client.get(_url(LESSON_FILE), headers=env.auth(learner, "student"))
    assert served.status_code == 200 and served.content == LESSON_BYTES


def test_sandbox_spec_alias_is_redacted_for_learners(env) -> None:
    """A trailing-dot alias of a sandbox spec must not serve the reference solution."""
    env.storage.save(f"courses/{SLUG}/sandboxes/s01e01.json", json.dumps(SANDBOX_SPEC).encode())
    learner, _author, _admin = people(env)
    r = env.client.get(_url("sandboxes/s01e01.json."), headers=env.auth(learner, "student"))
    assert SANDBOX_MARKER not in r.text


# ------------------------------------------------------------------ course document and media signing


def test_course_document_does_not_list_answer_keys_to_learners(env) -> None:
    learner, _author, admin = people(env)
    learner_view = env.client.get(f"/api/courses/{SLUG}", headers=env.auth(learner, "student")).json()
    paths = {a["path"] for a in learner_view["assets"]}
    assert LESSON_FILE in paths
    assert not any(is_restricted_asset(p) for p in paths)

    admin_view = env.client.get(f"/api/courses/{SLUG}", headers=env.auth(admin, "admin")).json()
    assert set(ANSWER_KEYS) <= {a["path"] for a in admin_view["assets"]}


def test_media_sign_refuses_answer_keys_to_learners(env) -> None:
    learner, _author, admin = people(env)
    for path in (PRACTICE_EXAM, f"courses/{SLUG}/assessments/question-bank-s01.json"):
        r = env.client.get("/api/media/sign", params={"path": path}, headers=env.auth(learner, "student"))
        assert r.status_code == 404 and "url" not in r.json(), path
    signed = env.client.get("/api/media/sign", params={"path": PRACTICE_EXAM}, headers=env.auth(admin, "admin"))
    assert signed.status_code == 200 and "url" in signed.json()


# ------------------------------------------------------------------ the rule itself


@pytest.mark.parametrize(
    "path",
    [
        "assessments/practice_exam.json",
        "assessments/question-bank-s01.json",
        "assessments/question-bank-s12.json",
        "assessments/practice_exam.json.",
        "assessments./practice_exam.json",
        "ASSESSMENTS/QUESTION-BANK-S01.JSON",
    ],
)
def test_answer_bank_files_are_restricted(path: str) -> None:
    assert is_restricted_asset(path)


@pytest.mark.parametrize("path", [LESSON_FILE, "captions/s01e01.vtt", "assessments/s01-project.json"])
def test_learner_files_are_not_restricted(path: str) -> None:
    assert not is_restricted_asset(path)


# ------------------------------------------------------------------ learner quiz answer stripping


def test_non_admin_quiz_documents_strip_answers_but_keep_non_quiz_rubrics(env) -> None:
    """Learner course-file and course-detail views redact only quiz answer fields."""
    learner, _author, admin = people(env)
    raw_quiz = {
        "title": "Season quiz",
        "questions": [{
            "id": "q1",
            "prompt": "Which option?",
            "options": [{"id": "a", "text": "Correct"}],
            "correct_option_ids": ["a"],
            "explanation": "Quiz explanation must stay server-side.",
            "rubric": ["Quiz rubric must stay server-side."],
        }],
        "project": {"rubric": ["Project rubric stays visible."], "explanation": "Project explanation stays visible."},
        "practice": {"rubric": ["Practice rubric stays visible."], "explanation": "Practice explanation stays visible."},
    }
    raw_bytes = json.dumps(raw_quiz).encode()
    env.storage.save(f"courses/{SLUG}/quizzes/s01-quiz.json", raw_bytes)

    learner_response = env.client.get(
        _url("quizzes/s01-quiz.json"), headers=env.auth(learner, "student"), follow_redirects=False
    )
    assert learner_response.status_code == 200
    learner_quiz = learner_response.json()
    question = learner_quiz["questions"][0]
    assert "correct_option_ids" not in question
    assert "explanation" not in question
    assert "rubric" not in question
    assert learner_quiz["project"] == raw_quiz["project"]
    assert learner_quiz["practice"] == raw_quiz["practice"]

    admin_response = env.client.get(_url("quizzes/s01-quiz.json"), headers=env.auth(admin, "admin"))
    assert admin_response.status_code == 200
    assert admin_response.content == raw_bytes


def test_non_admin_course_detail_strips_embedded_quiz_answers_only(env) -> None:
    from ddi_ai.models.course import PracticePlan, QuizQuestion

    learner, _author, admin = people(env)
    course = make_course()
    course.seasons[0].quiz.questions.append(
        QuizQuestion(
            id="q1",
            kind="multiple_choice",
            prompt="Which option?",
            options=["Correct", "Wrong"],
            answers=["Correct"],
            explanation="Quiz explanation must stay server-side.",
        )
    )
    course.seasons[0].lessons[0].practice = PracticePlan(
        modality="case_analysis", rubric=["Practice criterion one", "Practice criterion two"]
    )
    course.capstone.rubric = ["Capstone rubric stays visible."]
    env.storage.save(f"courses/{SLUG}/spec/course.json", course.to_json().encode())

    learner_response = env.client.get(f"/api/courses/{SLUG}", headers=env.auth(learner, "student"))
    assert learner_response.status_code == 200
    learner_course = learner_response.json()["course"]
    question = learner_course["seasons"][0]["quiz"]["questions"][0]
    assert "answers" not in question
    assert "explanation" not in question
    assert learner_course["seasons"][0]["lessons"][0]["practice"]["rubric"] == [
        "Practice criterion one", "Practice criterion two"
    ]
    assert learner_course["capstone"]["rubric"] == ["Capstone rubric stays visible."]

    admin_response = env.client.get(f"/api/courses/{SLUG}", headers=env.auth(admin, "admin"))
    assert admin_response.status_code == 200
    admin_question = admin_response.json()["course"]["seasons"][0]["quiz"]["questions"][0]
    assert admin_question["answers"] == ["Correct"]
    assert admin_question["explanation"] == "Quiz explanation must stay server-side."


@pytest.mark.parametrize(
    "path",
    [
        "assessments/practice_exam.json ",
        "assessments/question-bank-s01.json..",
    ],
)
def test_non_admin_invalid_answer_bank_paths_are_rejected_before_lookup(env, path: str) -> None:
    """Trailing spaces and doubled dots cannot probe or resolve an Answer_Bank."""
    learner, _author, _admin = people(env)
    response = env.client.get(_url(path), headers=env.auth(learner, "student"), follow_redirects=False)
    assert response.status_code == 422
    assert ANSWER_MARKER not in response.text


def test_non_admin_answer_bank_404_matches_missing_file_404(env) -> None:
    """Hiding an Answer_Bank does not reveal whether the restricted file exists."""
    learner, _author, _admin = people(env)
    headers = env.auth(learner, "student")
    answer_bank = env.client.get(_url("assessments/practice_exam.json"), headers=headers, follow_redirects=False)
    missing = env.client.get(_url("assessments/not-present.json"), headers=headers, follow_redirects=False)
    assert answer_bank.status_code == missing.status_code == 404
    assert answer_bank.json() == missing.json()


def test_quiz_file_redacts_every_answer_field_but_keeps_non_quiz_metadata(env) -> None:
    """Learner quiz questions lose all answer keys; sibling project/practice data remains."""
    learner, _author, admin = people(env)
    raw_quiz = {
        "title": "Season quiz",
        "questions": [{
            "id": "q-all-fields",
            "prompt": "Which option?",
            "options": [{"id": "a", "text": "Correct"}],
            "correct_option_ids": ["a"],
            "correct_option_id": "a",
            "correct_ids": ["a"],
            "correct_order": ["a"],
            "rubric": ["Quiz rubric is answer data."],
            "reference_answer": "a",
            "explanation": "Quiz explanation is answer data.",
            "accepted_answers": ["a"],
        }],
        "project": {"rubric": ["Project rubric stays visible."], "explanation": "Project explanation stays visible."},
        "practice": {"rubric": ["Practice rubric stays visible."], "explanation": "Practice explanation stays visible."},
    }
    raw_bytes = json.dumps(raw_quiz).encode()
    env.storage.save(f"courses/{SLUG}/quizzes/all-answer-fields.json", raw_bytes)

    learner_response = env.client.get(
        _url("quizzes/all-answer-fields.json"), headers=env.auth(learner, "student"), follow_redirects=False
    )
    assert learner_response.status_code == 200
    question = learner_response.json()["questions"][0]
    assert not {
        "correct_option_ids", "correct_option_id", "correct_ids", "correct_order", "rubric",
        "reference_answer", "explanation", "accepted_answers",
    } & question.keys()
    learner_document = learner_response.json()
    assert learner_document["project"] == raw_quiz["project"]
    assert learner_document["practice"] == raw_quiz["practice"]

    admin_response = env.client.get(_url("quizzes/all-answer-fields.json"), headers=env.auth(admin, "admin"))
    assert admin_response.status_code == 200
    assert admin_response.content == raw_bytes
