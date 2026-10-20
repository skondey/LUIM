"""Voice upload enrollment (task 31.2): format sniffing, clip planning, speaker check, API flow.

Offline: synthetic WAV, fake provider, energy VAD, no denoise/diarization (deterministic).
"""

from __future__ import annotations

import json

import pytest

np = pytest.importorskip("numpy", reason="numpy (requirements-voice.txt) is required for upload processing")
pytest.importorskip("python_multipart", reason="python-multipart (requirements.txt) is required for uploads")

from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.api.auth import AuthUser  # noqa: E402
from ddi_ai.api.deps import VoiceRepos, get_current_user, get_provider, get_repos, get_storage  # noqa: E402
from ddi_ai.api.main import create_app  # noqa: E402
from ddi_ai.config.loader import load_config  # noqa: E402
from ddi_ai.storage.files import LocalFileStorage  # noqa: E402
from ddi_ai.storage.voice_stores import FileConsentStore, InMemoryVoiceProfileStore  # noqa: E402
from ddi_ai.voice_engine import upload as up  # noqa: E402
from ddi_ai.voice_engine.encryption import VoiceVault  # noqa: E402
from ddi_ai.voice_engine.errors import VoiceProviderRequestError  # noqa: E402
from ddi_ai.voice_engine.preprocessing import encode_wav  # noqa: E402
from ddi_ai.voice_engine.providers.fake import FakeVoiceProvider  # noqa: E402
from tests.unit.voice_helpers import make_consent, voice_envelope  # noqa: E402

RATE = 24_000


def voiced(seconds: float, f0: float = 140.0) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    tone = sum(np.sin(2 * np.pi * f0 * k * t) / k for k in range(1, 6))
    return (0.15 * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t)) * tone).astype(np.float32)


def recording() -> bytes:
    """0.5 s pause, then three 7 s speech-like stretches separated by 1.5 s pauses."""
    silence = lambda s: np.zeros(int(s * RATE), dtype=np.float32)  # noqa: E731
    x = np.concatenate([silence(0.5), voiced(7), silence(1.5), voiced(7), silence(1.5), voiced(7), silence(0.5)])
    x = x + np.random.default_rng(0).normal(0, 0.001, len(x)).astype(np.float32)
    return encode_wav(x, RATE)


# ------------------------------------------------------------------ units


@pytest.mark.parametrize(
    ("head", "fmt"),
    [
        (b"RIFF\x00\x00\x00\x00WAVEfmt ", "wav"),
        (b"fLaC\x00\x00\x00\x22", "flac"),
        (b"OggS\x00\x02", "ogg"),
        (b"ID3\x04\x00\x00", "mp3"),
        (b"\xff\xfb\x90\x64", "mp3"),
        (b"\x00\x00\x00\x20ftypM4A \x00\x00", "m4a"),
        (b"\x00\x00\x00\x20ftypisom\x00\x00", "mp4"),
        (b"\xff\xf1\x50\x80", None),  # AAC/ADTS, not MP3
        (b"<html>hello", None),
    ],
)
def test_sniff_format_uses_magic_bytes(head, fmt):
    assert up.sniff_format(head + b"\x00" * 32) == fmt


def test_plan_clips_joins_close_spans_splits_long_and_drops_short():
    spans = [(0.0, 3.0), (3.5, 8.0), (20.0, 40.0), (45.0, 46.0)]
    assert up.plan_clips(spans, 50.0) == [(0.0, 8.0), (20.0, 35.0), (35.0, 40.0)]


def test_flag_outliers_marks_the_odd_speaker():
    result = up.flag_outliers([[1, 0, 0], [1, 0.05, 0], [0.98, 0, 0.02], [0, 1, 0]], threshold=0.75)
    assert [flag for _, flag in result] == [False, False, False, True]


def test_process_upload_cuts_scored_clips_and_warns_without_diarization():
    analysis = up.process_upload(recording(), "wav", vad="energy", denoise=False, diarizer=False)
    assert analysis.speaker_check == "heuristic" and analysis.vad == "energy"
    assert any("manual review" in w for w in analysis.warnings)
    assert len(analysis.clips) == 3
    for clip in analysis.clips:
        assert up.MIN_CLIP_SECONDS <= clip.duration_s <= up.MAX_CLIP_SECONDS
        assert 0.0 <= clip.quality_score <= 1.0
        assert not clip.flagged
        assert analysis.clip_wavs[clip.id][:4] == b"RIFF"


def test_diarized_other_speaker_is_flagged_never_recommended():
    def diarizer(_samples, _rate):  # speaker B talks over the middle stretch
        return [(0.0, 25.5, "A"), (10.0, 12.0, "B")]

    analysis = up.process_upload(recording(), "wav", vad="energy", denoise=False, diarizer=diarizer)
    assert analysis.speaker_check == "diarization"
    assert [c.flagged for c in analysis.clips] == [False, True, False]
    assert not analysis.clips[1].recommended


# -------------------------------------------------------------------- API


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(up, "DEFAULT_VAD", "energy")
    monkeypatch.setattr(up, "DEFAULT_DENOISE", False)
    monkeypatch.setattr(up, "pyannote_diarizer", lambda: None)
    config = load_config(
        "test", env={}, overrides={"voice": {"enrollment": {"min_total_seconds": 1, "max_total_mb": 5}}}
    )
    storage = LocalFileStorage(tmp_path)
    repos = VoiceRepos(consents=FileConsentStore(storage), profiles=InMemoryVoiceProfileStore())
    provider = FakeVoiceProvider()
    app = create_app(config)
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_repos] = lambda: repos
    app.dependency_overrides[get_provider] = lambda: provider
    app.dependency_overrides[get_current_user] = lambda: AuthUser(id="user-1", email="jane@example.com", role="lecturer")
    app.state.voice_envelope = voice_envelope()  # clips are stored encrypted (Req 16.3)
    return app, TestClient(app), storage, repos, provider


def vault_of(app, storage) -> VoiceVault:
    """The app's view of the encrypted clips (same storage and voice key)."""
    return VoiceVault(storage, app.state.voice_envelope)


def post_upload(client, consent_id, data=None, name="talk.mp4"):
    return client.post(
        "/api/voice/enroll/upload",
        data={"consent_id": consent_id, "profile_name": "Jane lectures"},
        files={"file": (name, data if data is not None else recording(), "application/octet-stream")},
    )


def test_upload_review_and_approve_clones_with_consent(env):
    _, client, storage, repos, provider = env
    stored = repos.consents.save(make_consent())
    r = post_upload(client, str(stored.id))
    assert r.status_code == 201, r.text
    body = r.json()
    uid = body["upload_id"]
    assert body["status"] == "pending_review" and body["format"] == "wav"  # sniffed, not the .mp4 name
    assert len(body["clips"]) == 3
    stored_clips = storage.list(f"voice/uploads/{uid}/clips")
    assert len(stored_clips) == 3 and all(k.endswith(".wav.enc") for k in stored_clips)
    assert all(storage.read_bytes(k)[:4] != b"RIFF" for k in stored_clips)  # no plaintext WAV at rest
    assert not [c for c in provider.calls if c.method == "clone_voice"]  # nothing cloned before approval

    listed = client.get(f"/api/voice/uploads/{uid}/clips").json()
    assert [c["id"] for c in listed["clips"]] == [c["id"] for c in body["clips"]]
    audio = client.get(body["clips"][0]["audio_url"])
    assert audio.status_code == 200 and audio.content[:4] == b"RIFF"

    ids = [c["id"] for c in body["clips"][:2]]
    r = client.post(f"/api/voice/uploads/{uid}/approve", json={"clip_ids": ids})
    assert r.status_code == 201, r.text
    result = r.json()
    assert result["cloned"] is True and result["status"] == "active" and result["files"] == 2
    assert [c.method for c in provider.calls] == ["clone_voice"]
    samples = storage.list(f"voice/profiles/{result['profile_id']}/enrollment")
    assert len(samples) == 2 and all(k.endswith(".wav.enc") for k in samples)
    assert storage.list(f"voice/uploads/{uid}/clips") == []  # upload clips purged
    assert str(repos.consents.get(str(stored.id)).record.voice_profile_id) == result["profile_id"]
    assert client.post(f"/api/voice/uploads/{uid}/approve", json={"clip_ids": ids}).status_code == 409


def test_approve_without_attestation_leaves_unverified_profile_pending(env):
    _, client, _, repos, provider = env
    stored = repos.consents.save(make_consent(verification=None))
    body = post_upload(client, str(stored.id)).json()
    ids = [c["id"] for c in body["clips"][:2]]
    r = client.post(f"/api/voice/uploads/{body['upload_id']}/approve", json={"clip_ids": ids})
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "pending_verification" and r.json()["cloned"] is False
    assert not [c for c in provider.calls if c.method == "clone_voice"]


def test_approve_with_own_voice_attestation_clones_and_activates(env):
    app, client, storage, repos, provider = env
    stored = repos.consents.save(make_consent(verification=None))  # self-enrollment, no live verification
    body = post_upload(client, str(stored.id)).json()
    uid, ids = body["upload_id"], [c["id"] for c in body["clips"][:2]]

    # An admin cannot attest for the speaker (user-1): live verification only.
    app.dependency_overrides[get_current_user] = lambda: AuthUser(id="admin-1", email="a@example.com", role="admin")
    r = client.post(f"/api/voice/uploads/{uid}/approve", json={"clip_ids": ids, "attest_own_voice": True})
    assert r.status_code == 403 and "requires live verification" in r.json()["detail"]
    assert storage.list("voice/profiles") == [] and provider.calls == []
    app.dependency_overrides[get_current_user] = lambda: AuthUser(id="user-1", email="jane@example.com", role="lecturer")

    r = client.post(f"/api/voice/uploads/{uid}/approve", json={"clip_ids": ids, "attest_own_voice": True})
    assert r.status_code == 201, r.text
    result = r.json()
    assert result["status"] == "active" and result["cloned"] is True
    assert [c.method for c in provider.calls] == ["clone_voice"]
    record = repos.consents.get(str(stored.id)).record
    assert record.attestation is not None and record.attestation.attested_by == "user-1"
    assert str(record.voice_profile_id) == result["profile_id"]


def test_upload_refused_without_consent_or_with_unknown_format(env):
    _, client, storage, repos, _ = env
    assert post_upload(client, "missing").status_code == 403
    stored = repos.consents.save(make_consent())
    assert post_upload(client, str(stored.id), data=b"<html>not audio</html>" * 10).status_code == 415
    assert storage.list("voice/uploads") == []


def test_flagged_clip_needs_explicit_inclusion_and_others_cannot_see_upload(env):
    app, client, storage, repos, _ = env
    stored = repos.consents.save(make_consent())
    uid = post_upload(client, str(stored.id)).json()["upload_id"]
    key = f"voice/uploads/{uid}/upload.json"
    meta = json.loads(storage.read_bytes(key))
    meta["clips"][0]["flagged"] = True
    storage.save(key, json.dumps(meta).encode())
    first = meta["clips"][0]["id"]

    r = client.post(f"/api/voice/uploads/{uid}/approve", json={"clip_ids": [first]})
    assert r.status_code == 422 and "another speaker" in r.text

    app.dependency_overrides[get_current_user] = lambda: AuthUser(id="user-2", email="o@example.com", role="lecturer")
    assert client.get(f"/api/voice/uploads/{uid}/clips").status_code == 404
    app.dependency_overrides[get_current_user] = lambda: AuthUser(id="user-1", email="jane@example.com", role="lecturer")

    r = client.post(f"/api/voice/uploads/{uid}/approve", json={"clip_ids": [first], "include_flagged": True})
    assert r.status_code == 201, r.text
    assert any("flagged" in w for w in r.json()["warnings"])


class RecordingProvider(FakeVoiceProvider):
    """Fake provider that records the samples it receives and can fail the next clone."""

    def __init__(self, fail_times: int = 0) -> None:
        super().__init__()
        self.fail_times = fail_times
        self.received: list = []

    async def _clone_voice(self, samples, name, *, description):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise VoiceProviderRequestError("ElevenLabs rejected voice clone (HTTP 400): try again", status_code=400)
        self.received = list(samples)
        return await super()._clone_voice(samples, name, description=description)


def expand_upload(storage, vault: VoiceVault, uid: str, count: int) -> list[str]:
    """Turn a reviewed upload into ``count`` clips (copies of the first one), like a long recording."""
    key = f"voice/uploads/{uid}/upload.json"
    meta = json.loads(storage.read_bytes(key))
    template = meta["clips"][0]
    wav = vault.read(f"voice/uploads/{uid}/clips/{template['id']}.wav")
    meta["clips"] = [{**template, "id": f"c{i:03d}"} for i in range(1, count + 1)]
    for clip in meta["clips"]:
        vault.save(f"voice/uploads/{uid}/clips/{clip['id']}.wav", wav)
    storage.save(key, json.dumps(meta).encode())
    return [c["id"] for c in meta["clips"]]


def test_approving_30_clips_sends_at_most_25_samples_with_all_audio(env):
    from ddi_ai.voice_engine.sample_merge import GAP_SECONDS
    from ddi_ai.voice_engine.wav import wav_info

    app, client, storage, repos, _ = env
    provider = RecordingProvider()
    app.dependency_overrides[get_provider] = lambda: provider
    stored = repos.consents.save(make_consent())
    uid = post_upload(client, str(stored.id)).json()["upload_id"]
    vault = vault_of(app, storage)
    ids = expand_upload(storage, vault, uid, 30)
    clip_frames = wav_info(vault.read(f"voice/uploads/{uid}/clips/c001.wav")).frames
    rate = wav_info(vault.read(f"voice/uploads/{uid}/clips/c001.wav")).sample_rate

    r = client.post(f"/api/voice/uploads/{uid}/approve", json={"clip_ids": ids})

    assert r.status_code == 201, r.text
    assert r.json()["files"] == 30 and r.json()["status"] == "active"
    received = provider.received
    assert 1 <= len(received) <= 25
    total = sum(wav_info(s.data).frames for s in received)
    assert total == 30 * clip_frames + round(GAP_SECONDS * rate) * (30 - len(received))


def test_failed_clone_on_approve_is_retryable(env):
    app, client, storage, repos, _ = env
    provider = RecordingProvider(fail_times=1)
    app.dependency_overrides[get_provider] = lambda: provider
    stored = repos.consents.save(make_consent())
    body = post_upload(client, str(stored.id)).json()
    uid, ids = body["upload_id"], [c["id"] for c in body["clips"]]

    r = client.post(f"/api/voice/uploads/{uid}/approve", json={"clip_ids": ids})
    assert r.status_code == 502
    detail = r.json()["detail"]
    assert detail.startswith("voice cloning failed: ElevenLabs rejected voice clone") and "approve again" in detail
    # Nothing half-created: no profile, no copied samples, consent unlinked, upload untouched.
    assert repos.profiles.profiles == {}
    assert storage.list("voice/profiles") == []
    assert repos.consents.get(str(stored.id)).record.voice_profile_id is None
    assert len(storage.list(f"voice/uploads/{uid}/clips")) == len(ids)
    assert client.get(f"/api/voice/uploads/{uid}/clips").json()["status"] == "pending_review"

    r = client.post(f"/api/voice/uploads/{uid}/approve", json={"clip_ids": ids})
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "active" and r.json()["cloned"] is True
    assert str(repos.consents.get(str(stored.id)).record.voice_profile_id) == r.json()["profile_id"]
    assert storage.list(f"voice/uploads/{uid}/clips") == []
