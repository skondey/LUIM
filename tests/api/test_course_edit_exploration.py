"""Bug-condition exploration tests, spec ``author-voice-and-video-quality-fix``, defect C8.

Property 1 (Bug Condition): the course owner can change an existing course's narration
voice and add lessons from the API; other Authors are refused; every course edit is
written to the Audit_Log (bugfix.md 1.24, 1.25, 2.31-2.34).

These tests encode the EXPECTED behaviour. On the unfixed code they FAIL; the failure is
the counterexample that confirms the defect. Do not weaken them to make them pass.

Interfaces under test (design.md, "Fix Implementation", C8):

* ``POST /api/courses/{slug}/voice`` ``{voice_profile_id}``: owner or Admin; returns an
  estimate first and queues nothing until confirmed.
* ``POST /api/courses/{slug}/lessons`` ``{section_id, title, summary, type}``: 202, the
  lesson is appended to ``spec/course.json`` and a run limited to the new lesson id is started.
* Audit sink: ``app.state.course_audit``, an async ``append(AuditEntry)`` (the same
  convention as ``app.state.voice_audit`` in ddi_ai/api/voice_data.py). Actions
  ``course.edited`` / ``course.voice_changed`` / ``course.content_added``.

Course ownership is what the API already uses for runs: ``run.params["owner_id"]`` of the
course's generation run (ddi_ai/api/routers/runs.py).

Offline: in-memory users, runs and voice profiles, local file storage, a recording run
launcher (tests/unit/api_helpers.py), InMemoryAuditStore. No database, no network.

Counterexamples on unfixed code: ``POST /api/courses/docker/voice`` and
``POST /api/courses/docker/lessons`` answer 404 (no route); ``PATCH /api/courses/docker``
with ``voice_profile_id`` answers 422 (``CourseUpdateRequest`` has ``extra="forbid"``);
``update_course`` only calls ``logger.info``, so the Audit_Log stays empty.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")
pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required for API auth")

from ddi_ai.models.base import utc_now  # noqa: E402
from ddi_ai.models.course import Course  # noqa: E402
from ddi_ai.models.run import GenerationRun  # noqa: E402
from ddi_ai.models.voice import VoiceProfile  # noqa: E402
from ddi_ai.security.audit import InMemoryAuditStore  # noqa: E402
from tests.unit.api_helpers import ApiEnv, build_env  # noqa: E402
from tests.unit.author_fix_helpers import (  # noqa: E402
    INSTALL_LESSON_ID,
    SLUG,
    fixture_bytes,
    install_lesson,
    make_course,
)
from tests.unit.voice_helpers import make_consent  # noqa: E402

COURSE_KEY = f"courses/{SLUG}/spec/course.json"
ESTIMATE_KEYS = {"estimate", "estimate_id", "credits", "elevenlabs_credits", "characters", "estimated_credits"}
NEW_LESSON = {
    "title": "Installing Docker Engine on Ubuntu",
    "summary": "Install Docker Engine from the official repository in a clean Ubuntu sandbox and verify it.",
    "type": "hands-on",
}


class World:
    def __init__(self, env: ApiEnv, audit: InMemoryAuditStore, owner: str, other: str, profile_id: uuid.UUID,
                 owner_run_id: uuid.UUID) -> None:  # fmt: skip
        self.env, self.audit, self.owner, self.other = env, audit, owner, other
        self.profile_id, self.owner_run_id = profile_id, owner_run_id

    def course(self) -> dict[str, Any]:
        return json.loads(self.env.storage.read_bytes(COURSE_KEY))

    def started_lesson_filters(self) -> list[list[str]]:
        """``lesson_ids`` of every run started since setup (launcher requests and stored runs)."""
        out = [list(r.extra_params().get("lesson_ids") or []) for r in self.env.launcher.launched]
        for run_id in self.env.state.list_run_ids():
            if run_id == self.owner_run_id:
                continue
            loaded = self.env.state.load(run_id)
            if loaded is not None:
                out.append(list(loaded[0].params.get("lesson_ids") or []))
        return out


@pytest.fixture
def world(tmp_path) -> World:
    env = build_env(tmp_path, inline=False)  # the launcher records runs; nothing is generated
    audit = InMemoryAuditStore()
    env.client.app.state.course_audit = audit.append

    course = make_course(lessons={INSTALL_LESSON_ID: install_lesson()})
    env.storage.save(COURSE_KEY, course.to_json().encode())
    env.storage.save(f"courses/{SLUG}/scripts/{INSTALL_LESSON_ID}.json", fixture_bytes("docker_s01e03.script.json"))
    env.storage.save(
        f"courses/{SLUG}/narration/narrator.json",
        json.dumps({"kind": "stock", "provider": "piper", "voice_id": "en_US-lessac-medium"}).encode(),
    )

    owner = env.add_user("owner@example.com", "lecturer")
    other = env.add_user("other@example.com", "lecturer")

    # The owner's generation run of the course (how the API knows who owns it).
    now = utc_now()
    run = GenerationRun(
        id=uuid.uuid4(), program_name="Docker", mode="auto", phase="deliver", status="completed",
        params={"owner_id": owner}, started_at=now, finished_at=now, created_at=now, updated_at=now,
    )  # fmt: skip
    env.state.save(run, {"spec": {"placeholder": False, "course_slug": SLUG},
                         "execute": {"placeholder": False, "course_slug": SLUG}})  # fmt: skip

    # kondeysvoice v1: active, consent signed by the owner, covering narration of every course.
    pid = uuid.uuid4()
    stored = env.repos.consents.save(make_consent(speaker_id=owner))
    env.repos.consents.link_profile(stored.id, pid)
    consent = env.repos.consents.get(stored.id).record
    asyncio.run(env.repos.profiles.create(VoiceProfile(
        id=pid, owner_id=owner, name="kondeysvoice", version=1, provider="elevenlabs",
        provider_voice_id="el-kondeysvoice-1", status="active", consent=consent,
    )))  # fmt: skip
    return World(env, audit, owner, other, pid, run.id)


def _season_with_room(course: dict[str, Any]) -> int:
    return next(s["number"] for s in course["seasons"] if len(s["lessons"]) < 8)


# ------------------------------------------------------------------ 2.31 voice change


def test_owner_voice_change_on_docker_returns_an_estimate(world):
    env = world.env
    r = env.client.post(f"/api/courses/{SLUG}/voice", json={"voice_profile_id": str(world.profile_id)},
                        headers=env.auth(world.owner))  # fmt: skip
    if r.status_code in (404, 405):
        patch = env.client.patch(f"/api/courses/{SLUG}", json={"voice_profile_id": str(world.profile_id)},
                                 headers=env.auth(world.owner))  # fmt: skip
        pytest.fail(
            "no API path changes a course's narration voice: "
            f"POST /api/courses/{SLUG}/voice -> {r.status_code} {r.text}; "
            f"PATCH /api/courses/{SLUG} {{voice_profile_id}} -> {patch.status_code} {patch.text}"
        )
    assert r.status_code in (200, 202), r.text
    body = r.json()
    assert ESTIMATE_KEYS & set(body), f"no estimate in the voice-change answer: {body}"
    assert env.launcher.launched == []  # nothing is queued before the estimate is confirmed


# ------------------------------------------------------------------ 2.32 add a lesson


def test_owner_adds_a_lesson_and_only_that_lesson_is_generated(world):
    env = world.env
    before = world.course()
    season = _season_with_room(before)
    r = env.client.post(f"/api/courses/{SLUG}/lessons", json={"section_id": season, **NEW_LESSON},
                        headers=env.auth(world.owner))  # fmt: skip

    assert r.status_code == 202, f"POST /api/courses/{SLUG}/lessons -> {r.status_code} {r.text}"
    body = r.json()
    new_ids = body.get("lesson_ids") or [body.get("lesson_id")]
    assert new_ids and all(isinstance(x, str) for x in new_ids), body
    after = world.course()
    Course.model_validate(after)  # course.json stays valid
    added = [lesson for s in after["seasons"] for lesson in s["lessons"] if lesson["id"] in new_ids]
    assert [lesson["title"] for lesson in added] == [NEW_LESSON["title"]]
    old_ids = {lesson["id"] for s in before["seasons"] for lesson in s["lessons"]}
    assert old_ids.isdisjoint(new_ids)
    assert world.started_lesson_filters() == [new_ids], "the run must be limited to the new lesson id"
    actions = [rec.action for rec in world.audit.records()]
    assert "course.content_added" in actions, f"no Audit_Log entry for the content addition: {actions}"


# ------------------------------------------------------------------ 2.34 RBAC


@pytest.mark.parametrize(
    ("path", "payload"),
    [("voice", "voice"), ("lessons", "lesson")],
    ids=["voice-change", "add-lesson"],
)
def test_non_owner_author_is_refused_with_403_and_nothing_changes(world, path, payload):
    env = world.env
    before = env.storage.read_bytes(COURSE_KEY)
    json_body = (
        {"voice_profile_id": str(world.profile_id)} if payload == "voice"
        else {"section_id": _season_with_room(world.course()), **NEW_LESSON}
    )  # fmt: skip

    r = env.client.post(f"/api/courses/{SLUG}/{path}", json=json_body, headers=env.auth(world.other))

    assert r.status_code == 403, f"non-owner Author: POST /api/courses/{SLUG}/{path} -> {r.status_code} {r.text}"
    assert env.storage.read_bytes(COURSE_KEY) == before
    assert world.started_lesson_filters() == []


# ------------------------------------------------------------------ 2.33 audit


def test_metadata_edit_writes_an_audit_log_entry(world):
    env = world.env
    r = env.client.patch(f"/api/courses/{SLUG}", json={"title": "Docker: The Complete Course"},
                         headers=env.auth(world.owner))  # fmt: skip
    assert r.status_code == 200, r.text  # the existing metadata edit works today

    records = world.audit.records()
    assert records, "PATCH /api/courses/{slug} changed course.json but wrote no Audit_Log entry"
    rec = records[-1]
    assert rec.action == "course.edited"
    assert rec.actor_id == world.owner
    assert SLUG in json.dumps({"target": rec.target_id, "details": rec.details})
    assert "title" in json.dumps(rec.details)
    assert rec.ts.utcoffset() is not None and rec.ts.utcoffset().total_seconds() == 0
