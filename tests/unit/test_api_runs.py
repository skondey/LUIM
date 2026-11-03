"""Course generation, runs and progress WebSocket (task 28.1, Req 1.1).

Offline: fake launcher running the placeholder orchestrator inline, in-memory
checkpoint store, local file storage.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")

from starlette.websockets import WebSocketDisconnect  # noqa: E402

from tests.unit.api_helpers import build_env  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"


@pytest.fixture
def env(tmp_path):
    return build_env(tmp_path)


def generate(env, user_id, **body):
    return env.client.post("/api/courses/generate", json={"program": "Docker", **body}, headers=env.auth(user_id))


def test_generate_starts_run_via_launcher_and_scopes_runs(env):
    a = env.add_user("a@example.com", "lecturer")
    b = env.add_user("b@example.com", "lecturer")
    r = generate(env, a, mode="auto", level="intermediate", hours=4, cost_cap=0.5)
    assert r.status_code == 202, r.text
    rid = r.json()["run_id"]
    assert r.json()["events_url"] == f"/api/runs/{rid}/events"

    (req,) = env.launcher.launched
    assert str(req.run_id) == rid and req.owner_id == a and req.mode == "auto"
    assert req.level == "intermediate" and req.hours == 4 and req.cost_cap_usd == 0.5

    run = env.client.get(f"/api/runs/{rid}", headers=env.auth(a)).json()
    assert run["status"] == "completed" and run["program_name"] == "Docker"
    assert "owner_id" not in run["params"] and run["logs"]
    assert [x["id"] for x in env.client.get("/api/runs", headers=env.auth(a)).json()] == [rid]

    # Other users neither see nor learn about the run.
    assert env.client.get(f"/api/runs/{rid}", headers=env.auth(b)).status_code == 404
    assert env.client.get("/api/runs", headers=env.auth(b)).json() == []
    assert env.client.get("/api/runs/not-a-uuid", headers=env.auth(a)).status_code == 422


def test_generate_validates_input(env):
    a = env.add_user("a@example.com", "lecturer")
    assert generate(env, a, program="   ").status_code == 422
    assert generate(env, a, mode="yolo").status_code == 422
    assert generate(env, a, cost_cap=10_000).status_code == 422  # above budget.per_run_ceiling_usd
    assert generate(env, a, voice_profile_id="00000000-0000-0000-0000-000000000001").status_code == 404
    assert generate(env, a, extra="x").status_code == 422
    assert env.launcher.launched == []


def test_queued_run_is_visible_before_the_worker_starts(tmp_path):
    env = build_env(tmp_path, inline=False)
    a = env.add_user("a@example.com", "lecturer")
    rid = generate(env, a, mode="plan").json()["run_id"]
    run = env.client.get(f"/api/runs/{rid}", headers=env.auth(a)).json()
    assert run["status"] == "queued" and run["mode"] == "plan-only"


def test_review_run_pauses_until_approved(env):
    a = env.add_user("a@example.com", "lecturer")
    rid = generate(env, a, mode="review").json()["run_id"]
    run = env.client.get(f"/api/runs/{rid}", headers=env.auth(a)).json()
    assert run["status"] == "paused" and run["awaiting_approval"] is True

    r = env.client.post(f"/api/runs/{rid}/approve", headers=env.auth(a))
    assert r.status_code == 202, r.text
    assert [str(x) for x in env.launcher.approved] == [rid]
    assert env.client.get(f"/api/runs/{rid}", headers=env.auth(a)).json()["status"] == "completed"
    assert env.client.post(f"/api/runs/{rid}/approve", headers=env.auth(a)).status_code == 409

    auto = generate(env, a, mode="auto").json()["run_id"]
    r = env.client.post(f"/api/runs/{auto}/approve", headers=env.auth(a))
    assert r.status_code == 409 and r.json()["error"] == "conflict"  # error envelope (Req 19.4)
    assert "review" in r.json()["message"]


def _drain(ws) -> list[dict]:
    messages = []
    while True:
        message = ws.receive_json()
        messages.append(message)
        if message["type"] in ("end", "error"):
            return messages


def test_websocket_streams_logs_then_closes(env):
    a = env.add_user("a@example.com", "lecturer")
    rid = generate(env, a, mode="auto").json()["run_id"]

    with env.client.websocket_connect(f"/api/runs/{rid}/events?token={env.token(a)}") as ws:
        messages = _drain(ws)
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1000
    kinds = [m["type"] for m in messages]
    assert kinds[0] == "status" and kinds[-1] == "end"
    assert isinstance(messages[0]["run"]["completed_phases"], list)
    assert isinstance(messages[0]["run"]["cost_usd"], str)
    assert messages[-1]["status"] == "completed"
    logs = [m["entry"]["message"] for m in messages if m["type"] == "log"]
    assert "run started" in logs and "run completed" in logs

    # Token as the first message works too.
    with env.client.websocket_connect(f"/api/runs/{rid}/events") as ws:
        ws.send_json({"token": env.token(a)})
        assert _drain(ws)[-1]["type"] == "end"


def test_websocket_rejects_bad_token_and_foreign_run(env):
    a = env.add_user("a@example.com", "lecturer")
    b = env.add_user("b@example.com", "lecturer")
    rid = generate(env, a, mode="auto").json()["run_id"]

    with env.client.websocket_connect(f"/api/runs/{rid}/events?token=garbage") as ws:
        assert ws.receive_json()["type"] == "error"
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 4401

    with env.client.websocket_connect(f"/api/runs/{rid}/events?token={env.token(b)}") as ws:
        assert ws.receive_json() == {"type": "error", "detail": "run not found"}
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 4404


def test_courses_list_detail_and_traversal(env, tmp_path):
    from ddi_ai.agents.research_models import TopicMap
    from ddi_ai.curriculum.engine import CurriculumEngine

    # The course list and status are studio pages (Authors/Admins, Req 7.9); the course
    # document needs an Entitlement, which Authors bypass by role. Students used to pass here.
    a = env.add_user("a@example.com", "lecturer")
    h = env.auth(a)
    learner = env.add_user("s@example.com", "student")
    hs = env.auth(learner, "student")
    course = CurriculumEngine().generate_curriculum(TopicMap.from_json(FIXTURE.read_bytes())).course
    env.storage.save(f"courses/{course.slug}/spec/course.json", course.to_json().encode())
    env.storage.save(f"courses/{course.slug}/thumbnails/s01e01.png", b"png")
    env.storage.save("courses/broken/spec/course.json", b"{not json")
    (tmp_path / "secret.txt").write_text("top secret")

    listed = env.client.get("/api/courses", headers=h).json()
    assert [c["slug"] for c in listed] == [course.slug]  # the broken file is skipped

    r = env.client.get(f"/api/courses/{course.slug}", headers=h)
    assert r.status_code == 200
    assert r.json()["course"]["slug"] == course.slug
    assert {x["path"] for x in r.json()["assets"]} == {"spec/course.json", "thumbnails/s01e01.png"}

    status = env.client.get(f"/api/courses/{course.slug}/status", headers=h).json()
    assert status["course_exists"] is True and status["run"] is None
    assert env.client.get("/api/courses/missing-course", headers=h).status_code == 404

    for bad in ["..", "..%2F..%2Fsecret.txt", "a..b", "Bad_Slug", "x-", "%2e%2e"]:
        r = env.client.get(f"/api/courses/{bad}", headers=h)
        assert r.status_code in (404, 422), bad
        assert "top secret" not in r.text
        r = env.client.get(f"/api/courses/{bad}/status", headers=h)
        assert r.status_code in (404, 422), bad
    assert env.client.get("/api/courses/a..b", headers=h).status_code == 422
    assert env.client.get("/api/courses", headers={}).status_code == 401

    # A Learner without an Entitlement: no studio list or status, 402 for the course document.
    r = env.client.get("/api/courses", headers=hs)
    assert r.status_code == 403 and r.json() == {"error": "forbidden"}
    assert env.client.get(f"/api/courses/{course.slug}/status", headers=hs).status_code == 403
    r = env.client.get(f"/api/courses/{course.slug}", headers=hs)
    assert r.status_code == 402 and r.json()["error"] == "payment_required"
    assert "assets" not in r.json()
    # An invalid slug resolves no scope, so the Gate refuses the Learner (fail closed).
    r = env.client.get("/api/courses/a..b", headers=hs)
    assert r.status_code == 403 and "top secret" not in r.text
