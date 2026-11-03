"""GET /api/courses/{slug}/files/{path} (task 29.2, Req 1.3)."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")

from fastapi import HTTPException  # noqa: E402

from ddi_ai.api.routers.courses import is_restricted_asset, media_type_for, safe_asset_path  # noqa: E402
from tests.unit.api_helpers import build_env  # noqa: E402

SLUG = "intro-python"


@pytest.fixture()
def env(tmp_path):
    env = build_env(tmp_path)
    base = f"courses/{SLUG}"
    env.storage.save(f"{base}/videos/s01-l01.mp4", b"\x00\x00\x00\x18ftypmp42" + b"0123456789" * 10)
    env.storage.save(f"{base}/captions/s01-l01.vtt", b"WEBVTT\n\n00:00.000 --> 00:01.000\nHi\n")
    env.storage.save(f"{base}/quizzes/s01-quiz.json", b'{"questions": []}')
    env.storage.save(f"{base}/assessments/solutions/s01.json", b'{"answer": 42}')
    env.storage.save(f"{base}/qa/report.json", b'{"ok": true}')
    return env


def _url(path: str) -> str:
    return f"/api/courses/{SLUG}/files/{path}"


def test_requires_authentication(env) -> None:
    assert env.client.get(_url("quizzes/s01-quiz.json")).status_code == 401


def test_file_route_redirects_to_a_signed_media_url(env) -> None:
    """Stored bytes are no longer streamed by the course route: 307 to ``/api/media/f`` (Req 7.6)."""
    uid = env.add_user("lect@example.com", "lecturer")
    r = env.client.get(_url("quizzes/s01-quiz.json"), headers=env.auth(uid), follow_redirects=False)
    assert r.status_code == 307
    location = r.headers["location"]
    assert location.startswith(f"/api/media/f/courses/{SLUG}/quizzes/s01-quiz.json?")
    assert "u=" in location and "exp=" in location and "sig=" in location
    assert r.headers["cache-control"] == "no-store" and r.headers["referrer-policy"] == "no-referrer"
    # The signed URL works on its own, without the Bearer token.
    assert env.client.get(location).json() == {"questions": []}


def test_learner_without_entitlement_gets_402(env) -> None:
    """Course files need an Entitlement (Req 7.2); Authors and Admins bypass by role (Req 7.9)."""
    uid = env.add_user("s@example.com", "student")
    r = env.client.get(_url("quizzes/s01-quiz.json"), headers=env.auth(uid, "student"), follow_redirects=False)
    assert r.status_code == 402 and r.json()["error"] == "payment_required"


def test_serves_file_with_media_type(env) -> None:
    uid = env.add_user("lect@example.com", "lecturer")
    r = env.client.get(_url("quizzes/s01-quiz.json"), headers=env.auth(uid))  # follows the 307
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    assert r.json() == {"questions": []}
    vtt = env.client.get(_url("captions/s01-l01.vtt"), headers=env.auth(uid))
    assert vtt.headers["content-type"].startswith("text/vtt")


def test_video_supports_range_requests(env) -> None:
    uid = env.add_user("lect@example.com", "lecturer")
    r = env.client.get(_url("videos/s01-l01.mp4"), headers={**env.auth(uid), "Range": "bytes=0-3"})
    assert r.status_code == 206
    assert r.headers["content-type"] == "video/mp4"
    assert r.content == b"\x00\x00\x00\x18"


def test_missing_file_is_404(env) -> None:
    uid = env.add_user("lect@example.com", "lecturer")
    assert env.client.get(_url("videos/nope.mp4"), headers=env.auth(uid)).status_code == 404


@pytest.mark.parametrize("path", ["assessments/solutions/s01.json", "qa/report.json"])
def test_restricted_assets_hidden_from_non_admins(env, path: str) -> None:
    lect = env.add_user("lect@example.com", "lecturer")
    admin = env.add_user("admin@example.com", "admin")
    assert env.client.get(_url(path), headers=env.auth(lect)).status_code == 404
    assert env.client.get(_url(path), headers=env.auth(admin, "admin")).status_code == 200


@pytest.mark.parametrize("path", ["a%20b.json", "videos/%2e%2e/x.mp4", "videos//x.mp4", "a;b.json"])
def test_invalid_paths_rejected(env, path: str) -> None:
    uid = env.add_user("lect@example.com", "lecturer")
    assert env.client.get(_url(path), headers=env.auth(uid)).status_code in (404, 422)


@pytest.mark.parametrize("path", ["../secret", "/etc/passwd", "a/../b", "a/./b", "x\\y", "", "a b"])
def test_safe_asset_path_rejects(path: str) -> None:
    with pytest.raises(HTTPException):
        safe_asset_path(path)


SANDBOX_SPEC = {
    "lesson_id": "s01e01",
    "instructions": "Run a container named web.",
    "reference_solution": "docker run -d --name web nginx",
    "validators": [
        {
            "id": "v1",
            "filename": "check_web.sh",
            "timeout_seconds": 30,
            "content": (
                'check web.running true "container web is running"\n'
                'check web.running false "run: docker run -d --name web nginx"\n'
                'check port true "port 80 is exposed"\n'
            ),
        }
    ],
}


def test_sandbox_spec_redacted_for_non_admins(env) -> None:
    env.storage.save(f"courses/{SLUG}/sandboxes/s01e01.json", json.dumps(SANDBOX_SPEC).encode())
    lect = env.add_user("lect@example.com", "lecturer")
    r = env.client.get(_url("sandboxes/s01e01.json"), headers=env.auth(lect))
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    body = r.json()
    assert "reference_solution" not in body
    assert body["instructions"] == SANDBOX_SPEC["instructions"]
    assert body["validators"] == [{
        "id": "v1", "filename": "check_web.sh", "timeout_seconds": 30,
        "checks": ["container web is running", "port 80 is exposed"],
    }]
    assert "docker run" not in r.text  # neither the answer key nor the failure hint leaks


def test_sandbox_spec_unchanged_for_admins(env) -> None:
    raw = json.dumps(SANDBOX_SPEC).encode()
    env.storage.save(f"courses/{SLUG}/sandboxes/s01e01.json", raw)
    admin = env.add_user("admin@example.com", "admin")
    r = env.client.get(_url("sandboxes/s01e01.json"), headers=env.auth(admin, "admin"))
    assert r.status_code == 200 and r.content == raw


def test_helpers() -> None:
    assert safe_asset_path("videos/s01-l01.mp4") == "videos/s01-l01.mp4"
    assert is_restricted_asset("labs/solution.py") and is_restricted_asset("qa/x.json")
    assert not is_restricted_asset("quizzes/s01-quiz.json")
    assert media_type_for("x.wav") == "audio/wav" and media_type_for("x.md").startswith("text/markdown")
    assert media_type_for("noext") == "application/octet-stream"
