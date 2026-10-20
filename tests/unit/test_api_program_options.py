"""New-program options, course metadata edits and password change (web UI redesign).

Offline: in-memory users and runs, local file storage, fake launcher (tests/unit/api_helpers.py).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")
pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required for API auth")

from ddi_ai.api.routers.courses import PROGRAM_OPTION_KEYS  # noqa: E402
from ddi_ai.models.course import Course  # noqa: E402
from tests.unit.api_helpers import PASSWORD, build_env, make_config  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"


@pytest.fixture
def env(tmp_path):
    return build_env(tmp_path)


def generate(env, user_id, **body):
    return env.client.post("/api/courses/generate", json={"program": "Docker", **body}, headers=env.auth(user_id))


# ------------------------------------------------------------------ generate options


def test_program_options_are_stored_in_run_params(env):
    a = env.add_user("a@example.com", "lecturer")
    r = generate(
        env, a, mode="plan",
        audience="  Junior sysadmins  ",
        goals=["Ship a container", "ship a container", "Write a Dockerfile"],
        prerequisites="Basic Linux shell",
        focus_topics=["Compose", "Networking"],
        exclude_topics=["Swarm"],
        include_quizzes=False, include_labs=True,
        demo_emphasis="balanced", visual_style="photo",
    )
    assert r.status_code == 202, r.text
    (req,) = env.launcher.launched
    params = req.extra_params()
    assert params["owner_id"] == a
    assert params["audience"] == "Junior sysadmins"
    assert params["goals"] == ["Ship a container", "Write a Dockerfile"]  # case-insensitive dedupe
    assert params["focus_topics"] == ["Compose", "Networking"] and params["exclude_topics"] == ["Swarm"]
    assert params["include_quizzes"] is False and params["include_labs"] is True
    assert params["demo_emphasis"] == "balanced" and params["visual_style"] == "photo"

    run = env.client.get(f"/api/runs/{r.json()['run_id']}", headers=env.auth(a)).json()
    assert run["params"]["prerequisites"] == "Basic Linux shell"
    assert run["params"]["focus_topics"] == ["Compose", "Networking"]


def test_program_option_defaults(env):
    a = env.add_user("a@example.com", "lecturer")
    assert generate(env, a, mode="plan").status_code == 202
    params = env.launcher.launched[0].extra_params()
    assert {k: params[k] for k in PROGRAM_OPTION_KEYS} == {
        "audience": None, "goals": [], "prerequisites": None, "focus_topics": [], "exclude_topics": [],
        "include_quizzes": True, "include_labs": True, "demo_emphasis": "demo_heavy",
        "visual_style": "brand_gradient",
    }


@pytest.mark.parametrize(
    "body",
    [
        {"audience": "x" * 201},
        {"prerequisites": "x" * 501},
        {"goals": [f"goal {i}" for i in range(11)]},
        {"goals": ["   "]},
        {"focus_topics": [f"t{i}" for i in range(21)]},
        {"exclude_topics": [f"t{i}" for i in range(21)]},
        {"focus_topics": ["Swarm"], "exclude_topics": ["swarm"]},
        {"demo_emphasis": "lecture_only"},
        {"visual_style": "neon"},
        {"include_labs": "maybe"},
        {"unknown_option": 1},
    ],
)
def test_program_options_are_validated(env, body):
    a = env.add_user("a@example.com", "lecturer")
    assert generate(env, a, **body).status_code == 422
    assert env.launcher.launched == []


# ------------------------------------------------------------------ course metadata


def _store_course(env) -> Course:
    from ddi_ai.agents.research_models import TopicMap
    from ddi_ai.curriculum.engine import CurriculumEngine

    course = CurriculumEngine().generate_curriculum(TopicMap.from_json(FIXTURE.read_bytes())).course
    env.storage.save(f"courses/{course.slug}/spec/course.json", course.to_json().encode())
    return course


def test_patch_course_updates_metadata_and_keeps_the_rest(env):
    course = _store_course(env)
    a = env.add_user("a@example.com", "lecturer")
    before = json.loads(env.storage.read_bytes(f"courses/{course.slug}/spec/course.json"))

    r = env.client.patch(
        f"/api/courses/{course.slug}",
        json={"title": "  Docker in Practice ", "subtitle": "Containers end to end",
              "description": "A hands-on program.", "level": "advanced", "language": "pt-BR"},
        headers=env.auth(a),
    )
    assert r.status_code == 200, r.text
    assert r.json()["title"] == "Docker in Practice" and r.json()["subtitle"] == "Containers end to end"

    after = json.loads(env.storage.read_bytes(f"courses/{course.slug}/spec/course.json"))
    assert after["title"] == "Docker in Practice" and after["level"] == "advanced" and after["language"] == "pt-BR"
    untouched = {k for k in before if k not in ("title", "level", "language", "updated_at")}
    assert {k: after[k] for k in untouched} == {k: before[k] for k in untouched}
    Course.model_validate(after)  # still a valid course.json
    assert "subtitle" not in after  # strict schema: display fields live in the sidecar

    meta = env.client.get(f"/api/courses/{course.slug}/meta", headers=env.auth(a)).json()
    assert meta["description"] == "A hands-on program." and meta["level"] == "advanced"
    # The catalogue still reads the edited course.
    listed = env.client.get("/api/courses", headers=env.auth(a)).json()
    assert listed[0]["title"] == "Docker in Practice"

    # Partial update: only the subtitle is cleared.
    r = env.client.patch(f"/api/courses/{course.slug}", json={"subtitle": ""}, headers=env.auth(a))
    assert r.status_code == 200 and r.json()["subtitle"] is None and r.json()["title"] == "Docker in Practice"


def test_patch_course_validation_and_access(env):
    course = _store_course(env)
    lecturer = env.add_user("l@example.com", "lecturer")
    student = env.add_user("s@example.com", "student")
    url = f"/api/courses/{course.slug}"
    h = env.auth(lecturer)

    assert env.client.patch(url, json={"title": "x"}).status_code == 401
    assert env.client.patch(url, json={"title": "x"}, headers=env.auth(student, "student")).status_code == 403
    assert env.client.patch(url, json={}, headers=h).status_code == 422
    assert env.client.patch(url, json={"title": "   "}, headers=h).status_code == 422
    assert env.client.patch(url, json={"title": "x" * 501}, headers=h).status_code == 422
    assert env.client.patch(url, json={"level": "expert"}, headers=h).status_code == 422
    assert env.client.patch(url, json={"level": None}, headers=h).status_code == 422
    assert env.client.patch(url, json={"language": "English"}, headers=h).status_code == 422
    assert env.client.patch(url, json={"seasons": []}, headers=h).status_code == 422
    assert env.client.patch("/api/courses/Bad..Slug", json={"title": "x"}, headers=h).status_code == 422
    assert env.client.patch("/api/courses/missing", json={"title": "x"}, headers=h).status_code == 404
    # Nothing was written by the rejected requests.
    assert json.loads(env.storage.read_bytes(f"courses/{course.slug}/spec/course.json"))["title"] == course.title


# ------------------------------------------------------------------ change password


def _password_is(env, user_id, password):
    """Whether the stored hash accepts ``password`` (``POST /api/auth/login`` was replaced by task 7.16)."""
    import asyncio

    record = asyncio.run(env.users.get(user_id))
    return record is not None and env.hasher.verify(record.password_hash, password)


def test_change_password(env):
    uid = env.add_user("a@example.com", "lecturer")
    url = "/api/auth/change-password"
    new = "a brand new passphrase"

    assert env.client.post(url, json={"current_password": PASSWORD, "new_password": new}).status_code == 401
    r = env.client.post(url, json={"current_password": "wrong password!", "new_password": new}, headers=env.auth(uid))
    assert r.status_code == 400
    r = env.client.post(url, json={"current_password": PASSWORD, "new_password": "short"}, headers=env.auth(uid))
    assert r.status_code == 422
    r = env.client.post(url, json={"current_password": PASSWORD, "new_password": PASSWORD}, headers=env.auth(uid))
    assert r.status_code == 422

    r = env.client.post(url, json={"current_password": PASSWORD, "new_password": new}, headers=env.auth(uid))
    assert r.status_code == 204, r.text
    assert not _password_is(env, uid, PASSWORD)
    assert _password_is(env, uid, new)


def test_change_password_without_stored_account(tmp_path):
    env = build_env(tmp_path, make_config(auth={"disabled": True}))
    r = env.client.post(
        "/api/auth/change-password", json={"current_password": PASSWORD, "new_password": "another passphrase"}
    )
    assert r.status_code == 400
