"""Live random-phrase verification (Req 11.2). Offline: ASR and speaker similarity are replaced
with fakes, fake provider, file + in-memory stores. faster-whisper / resemblyzer are never loaded."""

from __future__ import annotations

import asyncio
import random
import re
import uuid
from dataclasses import dataclass
from datetime import timedelta

import pytest

pytest.importorskip("python_multipart", reason="python-multipart (requirements.txt) is required for uploads")
pytest.importorskip("numpy", reason="numpy (requirements-voice.txt) decodes the verification clip")

from fastapi.testclient import TestClient  # noqa: E402
from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from ddi_ai.api.auth import AuthUser  # noqa: E402
from ddi_ai.api.deps import VoiceRepos, get_provider, get_repos, get_storage  # noqa: E402
from ddi_ai.api.main import create_app  # noqa: E402
from ddi_ai.config.loader import load_config  # noqa: E402
from ddi_ai.models.base import utc_now  # noqa: E402
from ddi_ai.models.voice import VerificationChallenge, VoiceProfile  # noqa: E402
from ddi_ai.storage.files import LocalFileStorage  # noqa: E402
from ddi_ai.storage.voice_stores import (  # noqa: E402
    FileConsentStore,
    InMemoryVoiceProfileStore,
    revoke_voice_profile,
)
from ddi_ai.voice_engine import verification as live  # noqa: E402
from ddi_ai.voice_engine.encryption import VoiceVault  # noqa: E402
from ddi_ai.voice_engine.providers.fake import FakeVoiceProvider, wav_bytes  # noqa: E402
from tests.unit.api_helpers import act_as  # noqa: E402
from tests.unit.voice_helpers import make_consent, voice_envelope  # noqa: E402

OWNER = AuthUser(id="user-1", email="jane@example.com", role="lecturer")  # speaker of make_consent()
OTHER = AuthUser(id="user-2", email="joe@example.com", role="lecturer")
ADMIN = AuthUser(id="admin-1", email="admin@example.com", role="admin")
PHRASE_RE = re.compile(r"^(?:[a-z]+ ){8,10}[1-9]{4}$")


@dataclass
class Fakes:
    """What the fake ASR hears and the fake speaker encoder scores. ``None`` transcript: the phrase."""

    transcript: str | None = None
    similarity: float = 0.9
    phrase: str = ""
    asr_calls: int = 0


@dataclass
class Env:
    client: TestClient
    storage: LocalFileStorage
    repos: VoiceRepos
    provider: FakeVoiceProvider
    fakes: Fakes
    profile_id: uuid.UUID
    caller: dict

    def as_user(self, user: AuthUser) -> None:
        self.caller["user"] = user

    def challenge(self):
        r = self.client.post(f"/api/voice/profiles/{self.profile_id}/verification/challenge")
        if r.status_code == 201:
            self.fakes.phrase = r.json()["phrase"]
        return r

    def verify(self, challenge_id: str, audio: bytes | None = None, filename: str = "clip.wav"):
        audio = wav_bytes(3.0, sample_rate=16_000) if audio is None else audio
        return self.client.post(
            f"/api/voice/profiles/{self.profile_id}/verification",
            data={"challenge_id": challenge_id},
            files={"audio": (filename, audio, "audio/wav")},
        )

    def profile(self) -> VoiceProfile:
        return self.repos.profiles.profiles[self.profile_id]  # type: ignore[attr-defined]

    def clones(self) -> int:
        return sum(1 for c in self.provider.calls if c.method == "clone_voice")


@pytest.fixture
def env(tmp_path, monkeypatch) -> Env:
    config = load_config("test", env={})
    storage = LocalFileStorage(tmp_path)
    repos = VoiceRepos(consents=FileConsentStore(storage), profiles=InMemoryVoiceProfileStore())
    provider = FakeVoiceProvider()
    fakes = Fakes()
    caller = {"user": OWNER}

    def fake_transcribe(audio):
        fakes.asr_calls += 1
        return fakes.phrase if fakes.transcript is None else fakes.transcript

    monkeypatch.setattr(live, "missing_dependencies", lambda: [])
    monkeypatch.setattr(live, "transcribe", fake_transcribe)
    monkeypatch.setattr(live, "speaker_similarity", lambda clip, refs: fakes.similarity)

    # A profile as enrollment leaves it: unverified consent, samples stored, not cloned.
    profile_id = uuid.uuid4()
    stored = repos.consents.save(make_consent(verification=None))
    repos.consents.link_profile(stored.id, profile_id)
    consent = repos.consents.get(stored.id).record
    asyncio.run(
        repos.profiles.create(
            VoiceProfile(
                id=profile_id, owner_id="user-1", name="Jane teaching", provider="other",
                status="pending_verification", consent=consent,
            )
        )
    )
    envelope = voice_envelope()
    vault = VoiceVault(storage, envelope)  # samples are stored encrypted (``.wav.enc``)
    for i in range(2):
        vault.save(f"voice/profiles/{profile_id}/enrollment/{i + 1:02d}-p{i:02d}.wav", wav_bytes(1.0, sample_rate=16_000))

    app = create_app(config)
    app.state.voice_envelope = envelope
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_repos] = lambda: repos
    app.dependency_overrides[get_provider] = lambda: provider
    act_as(app, lambda: caller["user"])
    return Env(TestClient(app), storage, repos, provider, fakes, profile_id, caller)


# ------------------------------------------------------------------ challenge


def test_challenge_issues_random_phrase_with_ttl(env):
    before = utc_now()
    r = env.challenge()
    assert r.status_code == 201, r.text
    body = r.json()
    assert PHRASE_RE.match(body["phrase"]), body["phrase"]
    assert body["max_attempts"] == 3
    stored = env.repos.challenges.challenges[uuid.UUID(body["challenge_id"])]  # type: ignore[attr-defined]
    assert stored.profile_id == env.profile_id and stored.attempts == 0 and stored.used_at is None
    assert stored.phrase_sha256 == live.phrase_sha256(body["phrase"])
    ttl = (stored.expires_at - before).total_seconds()
    assert 299 <= ttl <= 305
    assert env.challenge().json()["phrase"] != body["phrase"]  # fresh phrase every time


def test_challenge_rate_limited_per_profile(env):
    for _ in range(5):
        assert env.challenge().status_code == 201
    assert env.challenge().status_code == 429


def test_expired_challenge_is_rejected(env):
    cid = uuid.UUID(env.challenge().json()["challenge_id"])
    store = env.repos.challenges
    c = store.challenges[cid]  # type: ignore[attr-defined]
    now = utc_now()
    store.challenges[cid] = VerificationChallenge.model_validate(  # type: ignore[attr-defined]
        {**c.model_dump(), "created_at": now - timedelta(minutes=10), "expires_at": now - timedelta(minutes=5)}
    )
    r = env.verify(str(cid))
    assert r.status_code == 410
    assert env.fakes.asr_calls == 0 and env.clones() == 0


def test_attempt_limit_then_429(env):
    cid = env.challenge().json()["challenge_id"]
    env.fakes.similarity = 0.2
    remaining = [env.verify(cid).json()["attempts_remaining"] for _ in range(3)]
    assert remaining == [2, 1, 0]
    env.fakes.similarity = 0.95  # even a passing recording is refused now
    r = env.verify(cid)
    assert r.status_code == 429
    assert env.clones() == 0 and env.profile().status == "pending_verification"


def test_unknown_or_foreign_challenge_404(env):
    assert env.verify(str(uuid.uuid4())).status_code == 404


def test_bad_audio_does_not_cost_an_attempt(env):
    cid = env.challenge().json()["challenge_id"]
    r = env.verify(cid, audio=b"not audio at all, just bytes", filename="clip.bin")
    assert r.status_code == 415
    r = env.verify(cid, audio=wav_bytes(45.0, sample_rate=16_000))
    assert r.status_code == 422 and r.json()["error"] == "invalid_input"  # error envelope (Req 19.4)
    assert "at most 30s" in r.json()["message"]
    assert env.repos.challenges.challenges[uuid.UUID(cid)].attempts == 0  # type: ignore[attr-defined]


# ------------------------------------------------------------------- outcome


def test_pass_activates_profile_and_clones_once(env):
    r = env.client.get(f"/api/voices/{env.profile_id}").json()
    assert r["consent"]["status"] == "pending_verification" and r["consent"]["verification"] is None
    assert r["verification_required"] is True

    cid = env.challenge().json()["challenge_id"]
    r = env.verify(cid)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["passed"] is True and body["status"] == "active"
    assert body["similarity"] == pytest.approx(0.9) and body["wer"] == 0.0
    assert body["provider_voice_id"].startswith("fake-")
    assert env.clones() == 1

    profile = env.profile()
    assert profile.status == "active" and profile.provider_voice_id == body["provider_voice_id"]
    v = profile.consent.verification
    assert v is not None and v.passed and v.similarity == pytest.approx(0.9) and v.phrase == env.fakes.phrase
    file_consent = env.repos.consents.get(profile.consent.id).record
    assert file_consent.verified and file_consent.verification.similarity == pytest.approx(0.9)
    assert env.storage.exists(f"voice/profiles/{env.profile_id}/verification/{cid}.wav.enc")
    assert not env.storage.exists(f"voice/profiles/{env.profile_id}/verification/{cid}.wav")  # never plaintext

    detail = env.client.get(f"/api/voices/{env.profile_id}").json()
    assert detail["status"] == "active" and detail["verification_required"] is False
    assert detail["consent"]["status"] == "verified"
    assert detail["consent"]["verification"]["passed"] is True
    assert detail["consent"]["verification"]["similarity"] == pytest.approx(0.9)
    assert detail["consent"]["verification"]["verified_at"]

    # Single use, and an active profile is never re-verified or cloned again.
    assert env.verify(cid).status_code == 409
    assert env.challenge().status_code == 409
    assert env.clones() == 1


def test_low_similarity_fails(env):
    cid = env.challenge().json()["challenge_id"]
    env.fakes.similarity = 0.5
    body = env.verify(cid).json()
    assert body["passed"] is False and body["status"] == "pending_verification"
    assert body["attempts_remaining"] == 2 and body["provider_voice_id"] is None
    assert len(body["reasons"]) == 1 and "voice did not match" in body["reasons"][0]
    assert env.clones() == 0 and env.profile().consent.verification is None
    assert env.storage.list(f"voice/profiles/{env.profile_id}/verification") == []


def test_high_wer_fails(env):
    cid = env.challenge().json()["challenge_id"]
    env.fakes.transcript = "hello this is not the phrase at all"
    body = env.verify(cid).json()
    assert body["passed"] is False and body["wer"] > 0.25
    assert len(body["reasons"]) == 1 and "did not match the phrase" in body["reasons"][0]
    assert env.clones() == 0 and env.profile().status == "pending_verification"


def test_missing_dependencies_fail_closed(env, monkeypatch):
    cid = env.challenge().json()["challenge_id"]
    monkeypatch.setattr(live, "missing_dependencies", lambda: ["faster-whisper", "resemblyzer"])
    for r in (env.challenge(), env.verify(cid)):
        assert r.status_code == 503
        assert r.json()["error"] == "service_unavailable"  # error envelope (Req 19.4)
        assert "verification requires requirements-voice.txt (faster-whisper, resemblyzer)" in r.json()["message"]
    assert env.fakes.asr_calls == 0 and env.clones() == 0
    assert env.profile().status == "pending_verification"


def test_only_owner_or_admin(env):
    cid = env.challenge().json()["challenge_id"]
    env.as_user(OTHER)
    assert env.challenge().status_code == 403
    assert env.verify(cid).status_code == 403
    assert env.fakes.asr_calls == 0
    env.as_user(ADMIN)
    assert env.challenge().status_code == 201


def test_revoke_purges_samples_clip_and_challenges(env):
    cid = env.challenge().json()["challenge_id"]
    assert env.verify(cid).json()["passed"] is True
    prefix = f"voice/profiles/{env.profile_id}"
    assert env.storage.list(prefix)

    revoked = asyncio.run(revoke_voice_profile(env.repos.profiles, env.repos.challenges, env.storage, env.profile_id))
    assert revoked.status == "revoked" and revoked.provider_voice_id is None and revoked.embedding is None
    assert revoked.consent.revoked_at is not None
    assert env.storage.list(prefix) == []
    assert env.repos.challenges.challenges == {}  # type: ignore[attr-defined]


# ------------------------------------------------------------- phrase / WER


def test_word_list_is_unique_and_free_of_number_words():
    assert len(set(live.WORD_LIST)) == len(live.WORD_LIST) >= 100
    numbers = {"one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "zero", "hundred"}
    assert not numbers & set(live.WORD_LIST)


@pytest.mark.parametrize(
    "spoken",
    [
        "amber river 4827",
        "Amber, river: four thousand eight hundred twenty-seven.",
        "amber river forty eight twenty seven",
        "amber river 48 27",
        "amber river forty-eight hundred twenty-seven",
        "amber river four eight two seven",
    ],
)
def test_phrase_wer_accepts_common_number_readings(spoken):
    assert live.phrase_wer("amber river 4827", spoken) == 0.0


def test_phrase_wer_counts_wrong_words():
    phrase = "apple basket candle doctor engine forest garden hammer 1234"
    assert live.phrase_wer(phrase, "apple basket candle doctor engine forest garden hammer 1234") == 0.0
    assert live.phrase_wer(phrase, "") == 1.0
    # One missing word out of 8 words + "one thousand two hundred thirty four" (best reading, 14 words).
    assert live.phrase_wer(phrase, "apple basket candle doctor engine forest garden 1234") == pytest.approx(1 / 14)


@settings(max_examples=50, deadline=None)
@given(seed=st.integers(min_value=0, max_value=2**32 - 1))
def test_generated_phrase_read_verbatim_has_zero_wer(seed):
    """Any generated phrase has the expected shape and scores 0 WER when read back exactly."""
    phrase = live.generate_phrase(random.Random(seed))
    assert PHRASE_RE.match(phrase)
    words = phrase.split()[:-1]
    assert len(set(words)) == len(words)
    assert live.phrase_wer(phrase, phrase) == 0.0
