"""GET /api/voice/consents and FileConsentStore.list_consents. Offline: file store + TestClient."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

pytest.importorskip("python_multipart", reason="python-multipart (requirements.txt) is required by the voice routers")

from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.api.auth import AuthUser  # noqa: E402
from ddi_ai.api.deps import VoiceRepos, get_repos, get_storage  # noqa: E402
from ddi_ai.api.main import create_app  # noqa: E402
from ddi_ai.config.loader import load_config  # noqa: E402
from ddi_ai.models.base import utc_now  # noqa: E402
from ddi_ai.storage.files import LocalFileStorage  # noqa: E402
from ddi_ai.storage.voice_stores import FileConsentStore, InMemoryVoiceProfileStore  # noqa: E402
from tests.unit.api_helpers import act_as  # noqa: E402
from tests.unit.voice_helpers import make_consent  # noqa: E402

LECTURER = AuthUser(id="user-1", email="jane@example.com", role="lecturer")
ADMIN = AuthUser(id="admin-1", email="admin@example.com", role="admin")


@pytest.fixture
def env(tmp_path):
    storage = LocalFileStorage(tmp_path)
    repos = VoiceRepos(consents=FileConsentStore(storage), profiles=InMemoryVoiceProfileStore())
    app = create_app(load_config("test", env={}))
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_repos] = lambda: repos
    current = {"user": LECTURER}
    act_as(app, lambda: current["user"])
    return TestClient(app), storage, repos, current


def seed(repos: VoiceRepos):
    now = utc_now()
    older = repos.consents.save(make_consent(signed_at=now - timedelta(days=3)))
    newer = repos.consents.save(make_consent(signed_at=now - timedelta(hours=1)))
    expired = repos.consents.save(
        make_consent(signed_at=now - timedelta(days=10), expires_at=now - timedelta(days=1))
    )
    revoked = repos.consents.save(
        make_consent(signed_at=now - timedelta(days=5), revoked_at=now - timedelta(days=4))
    )
    linked = repos.consents.save(make_consent(signed_at=now - timedelta(days=2)))
    profile_id = uuid.uuid4()
    repos.consents.link_profile(linked.id, profile_id)
    other = repos.consents.save(make_consent(speaker_id="user-2", speaker_name="Other Person"))
    return {
        "older": older, "newer": newer, "expired": expired, "revoked": revoked,
        "linked": linked, "other": other, "profile_id": profile_id,
    }


def test_store_lists_newest_first_and_filters_by_speaker(env):
    _, storage, repos, _ = env
    assert repos.consents.list_consents() == []
    s = seed(repos)
    storage.save(f"voice/consents/{uuid.uuid4()}/consent.json", b"{broken")  # corrupt: skipped, not fatal
    storage.save("voice/consents/not-a-uuid/consent.json", b"{}")
    mine = repos.consents.list_consents("user-1")
    assert [c.id for c in mine] == [
        s["newer"].id, s["linked"].id, s["older"].id, s["revoked"].id, s["expired"].id
    ]
    assert len(repos.consents.list_consents()) == 6
    assert [c.id for c in repos.consents.list_consents("user-2")] == [s["other"].id]


def test_lecturer_sees_only_own_consents_with_status_and_link(env):
    client, _, repos, _ = env
    s = seed(repos)
    r = client.get("/api/voice/consents")
    assert r.status_code == 200, r.text
    items = {i["consent_id"]: i for i in r.json()}
    assert str(s["other"].id) not in items and len(items) == 5
    assert r.json()[0]["consent_id"] == str(s["newer"].id)
    assert items[str(s["newer"].id)]["status"] == "in_force"
    assert items[str(s["newer"].id)]["linked_profile_id"] is None
    assert items[str(s["newer"].id)]["speaker_name"] == "Jane Lecturer"
    assert items[str(s["newer"].id)]["expires_at"] is not None
    assert items[str(s["expired"].id)]["status"] == "expired"
    assert items[str(s["revoked"].id)]["status"] == "revoked"
    assert items[str(s["linked"].id)]["linked_profile_id"] == str(s["profile_id"])

    assert client.get("/api/voice/consents", params={"speaker_id": "user-2"}).status_code == 403
    assert client.get("/api/voice/consents", params={"speaker_id": "user-1"}).status_code == 200


def test_admin_lists_all_or_one_speaker(env):
    client, _, repos, current = env
    s = seed(repos)
    current["user"] = ADMIN
    assert len(client.get("/api/voice/consents").json()) == 6
    only = client.get("/api/voice/consents", params={"speaker_id": "user-2"}).json()
    assert [i["consent_id"] for i in only] == [str(s["other"].id)]


def test_students_are_refused(env):
    client, _, repos, current = env
    seed(repos)
    current["user"] = AuthUser(id="student-1", email="s@example.com", role="student")
    assert client.get("/api/voice/consents").status_code == 403
