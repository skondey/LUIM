"""Voice consent + microphone enrollment API (task 11.4). Offline: fake provider, file + in-memory stores."""

from __future__ import annotations

import base64
import json
import uuid
from datetime import date, timedelta

import pytest

pytest.importorskip("python_multipart", reason="python-multipart (requirements.txt) is required for uploads")

from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.api.auth import AuthUser  # noqa: E402
from ddi_ai.api.deps import VoiceRepos, get_provider, get_repos, get_storage  # noqa: E402
from ddi_ai.api.main import create_app  # noqa: E402
from ddi_ai.config.loader import load_config  # noqa: E402
from ddi_ai.security.audit import InMemoryAuditStore  # noqa: E402
from ddi_ai.storage.files import LocalFileStorage  # noqa: E402
from ddi_ai.storage.voice_stores import FileConsentStore, InMemoryVoiceProfileStore  # noqa: E402
from ddi_ai.voice_engine.providers.fake import FakeVoiceProvider, wav_bytes  # noqa: E402
from tests.unit.api_helpers import act_as  # noqa: E402
from tests.unit.voice_helpers import make_consent, voice_envelope  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64  # header is all the API checks


@pytest.fixture
def env(tmp_path):
    config = load_config(
        "test",
        env={},
        overrides={"voice": {"enrollment": {"min_total_seconds": 1, "max_file_mb": 0.5, "max_total_mb": 1}}},
    )
    storage = LocalFileStorage(tmp_path)
    repos = VoiceRepos(consents=FileConsentStore(storage), profiles=InMemoryVoiceProfileStore())
    provider = FakeVoiceProvider()
    app = create_app(config)
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_repos] = lambda: repos
    app.dependency_overrides[get_provider] = lambda: provider
    app.state.voice_envelope = voice_envelope()  # recordings are stored encrypted (Req 16.3)
    # Authenticated as the speaker of voice_helpers.make_consent() (speaker_id "user-1").
    act_as(app, AuthUser(id="user-1", email="jane@example.com", role="lecturer"))
    return TestClient(app), storage, repos, provider


def consent_body(**overrides):
    body = {
        "full_name": "Jane Lecturer",
        "uses": ["course_narration", "previews"],
        "course_scope": "all_my_courses",
        "course_ids": [],
        "expires_on": (date.today() + timedelta(days=365)).isoformat(),
        "revocation_acknowledged": True,
        "agreed": True,
        "signature_png": "data:image/png;base64," + base64.b64encode(PNG).decode(),
        "signature_method": "drawn",
        "signed_at": "2020-01-01T00:00:00Z",  # client clock: stored, not trusted
        "consent_text_version": "voice-consent-v1",
    }
    body.update(overrides)
    return body


def enroll(client, consent_id, seconds=(0.6, 0.6), name="Jane teaching", attest=None):
    files = [("files", (f"p{i:02d}.wav", wav_bytes(s, sample_rate=16_000), "audio/wav")) for i, s in enumerate(seconds)]
    data = {
        "profile_name": name,
        "consent_id": consent_id,
        "prompt_ids": [f"p{i:02d}" for i in range(len(seconds))],
        "durations": [f"{s:.2f}" for s in seconds],
    }
    if attest is not None:
        data["attest_own_voice"] = "true" if attest else "false"
    return client.post("/api/voice/enroll/microphone", data=data, files=files)


def test_consent_then_enroll_stores_pending_profile_without_cloning(env):
    client, storage, repos, provider = env
    r = client.post("/api/voice/consent", json=consent_body())
    assert r.status_code == 201, r.text
    consent_id = r.json()["consent_id"]
    assert r.json()["verification_required"] is True

    stored = repos.consents.get(consent_id)
    assert stored is not None and stored.record.speaker_name == "Jane Lecturer"
    assert storage.read_bytes(f"voice/consents/{consent_id}/signature.png") == PNG
    assert stored.record.signed_at.year >= 2025  # server time, not the client's 2020 timestamp
    assert stored.form["client_signed_at"].startswith("2020-01-01")
    assert set(stored.record.scope.uses) == {"narration", "preview"}

    r = enroll(client, consent_id)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "pending_verification" and body["cloned"] is False
    assert body["files"] == 2 and body["duration_seconds"] == pytest.approx(1.2, abs=0.01)
    assert any("live verification" in w for w in body["warnings"])
    assert not [c for c in provider.calls if c.method == "clone_voice"]  # unverified consent never clones
    samples = storage.list(f"voice/profiles/{body['profile_id']}/enrollment")
    assert len(samples) == 2 and all(k.endswith(".wav.enc") for k in samples)
    assert str(repos.consents.get(consent_id).record.voice_profile_id) == body["profile_id"]

    voices = client.get("/api/voices").json()
    assert [v["id"] for v in voices] == [body["profile_id"]]


def test_enroll_with_verified_consent_clones_and_activates(env):
    client, _, repos, provider = env
    stored = repos.consents.save(make_consent())  # as a future live-verification step would leave it
    r = enroll(client, str(stored.id))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "active" and body["cloned"] is True
    assert [c.method for c in provider.calls] == ["clone_voice"]
    profile = repos.profiles.profiles[uuid.UUID(body["profile_id"])]
    assert profile.provider_voice_id.startswith("fake-")
    assert profile.consent is not None and str(profile.consent.voice_profile_id) == body["profile_id"]


def test_enroll_with_own_voice_attestation_clones_and_activates(env):
    client, _, repos, provider = env
    stored = repos.consents.save(make_consent(verification=None))
    r = enroll(client, str(stored.id), attest=True)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "active" and body["cloned"] is True
    assert [c.method for c in provider.calls] == ["clone_voice"]
    profile = repos.profiles.profiles[uuid.UUID(body["profile_id"])]
    assert profile.consent.attestation is not None and profile.consent.attestation.attested_by == "user-1"
    file_record = repos.consents.get(str(stored.id)).record
    assert file_record.attestation is not None and str(file_record.voice_profile_id) == body["profile_id"]


def test_enroll_attestation_for_another_speaker_is_refused(env):
    client, storage, repos, provider = env
    app = client.app
    stored = repos.consents.save(make_consent(verification=None))  # speaker user-1
    act_as(app, AuthUser(id="admin-1", email="a@example.com", role="admin"))
    r = enroll(client, str(stored.id), attest=True)
    assert r.status_code == 403 and r.json()["error"] == "forbidden"  # error envelope (Req 19.4)
    assert "requires live verification" in r.json()["message"]
    assert storage.list("voice/profiles") == [] and repos.profiles.profiles == {} and provider.calls == []


def test_enroll_without_voice_key_is_refused_and_stores_nothing(env):
    client, storage, repos, provider = env
    client.app.state.voice_envelope = None  # no KEK / voice data key
    audit = InMemoryAuditStore()
    client.app.state.voice_audit = audit.append
    stored = repos.consents.save(make_consent())
    r = enroll(client, str(stored.id))
    assert r.status_code == 503 and r.json()["error"] == "voice_data_unavailable"
    assert [(a.action, a.actor_id) for a in audit.records] == [("voice.data_unavailable", "user-1")]
    assert storage.list("voice/profiles") == [] and repos.profiles.profiles == {} and provider.calls == []
    assert repos.consents.get(str(stored.id)).record.voice_profile_id is None


def test_enroll_refused_without_consent(env):
    client, storage, repos, provider = env
    r = enroll(client, str(uuid.uuid4()))
    assert r.status_code == 403
    assert storage.list("voice/profiles") == [] and repos.profiles.profiles == {} and provider.calls == []
    revoked = repos.consents.save(make_consent(revoked_at=make_consent().signed_at + timedelta(hours=1)))
    assert enroll(client, str(revoked.id)).status_code == 403


def test_oversized_upload_rejected(env):
    client, storage, repos, _ = env
    stored = repos.consents.save(make_consent())
    r = enroll(client, str(stored.id), seconds=(20.0,))  # ~640 KB > max_file_mb 0.5
    assert r.status_code == 413
    assert repos.profiles.profiles == {} and storage.list("voice/profiles") == []
    # Declared body over voice.enrollment.max_total_mb + 1 MB: refused by the middleware before parsing.
    r = enroll(client, str(stored.id), seconds=(30.0, 30.0, 30.0))  # ~2.9 MB > 1 MB + 1 MB
    assert r.status_code == 413
    assert r.json()["error"] == "payload_too_large" and "request body exceeds" in r.json()["message"]


def test_consent_rejects_oversized_signature_and_missing_agreement(env):
    client, *_ = env
    big = "data:image/png;base64," + base64.b64encode(PNG + b"\x00" * 600 * 1024).decode()
    assert client.post("/api/voice/consent", json=consent_body(signature_png=big)).status_code == 413
    assert client.post("/api/voice/consent", json=consent_body(agreed=False)).status_code == 422
    assert json.loads(client.get("/api/health").text) == {"status": "ok"}
