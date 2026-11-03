"""Self-attestation of one's own voice (bugfix C1: Req 2.1-2.4, 3.1, 3.2).

Offline: fake provider, file + in-memory stores. Live verification (ASR / speaker
similarity) is never involved.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import timedelta

import pytest

pytest.importorskip("python_multipart", reason="python-multipart (requirements.txt) is required by the API")

from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.api.auth import AuthUser  # noqa: E402
from ddi_ai.api.deps import VoiceRepos, get_provider, get_repos, get_storage  # noqa: E402
from ddi_ai.api.main import create_app  # noqa: E402
from ddi_ai.config.loader import load_config  # noqa: E402
from ddi_ai.models.base import utc_now  # noqa: E402
from ddi_ai.models.voice import ATTESTATION_TEXT, ConsentRecord, SelfAttestation, VoiceProfile  # noqa: E402
from ddi_ai.storage.files import LocalFileStorage  # noqa: E402
from ddi_ai.storage.voice_stores import FileConsentStore, InMemoryVoiceProfileStore  # noqa: E402
from ddi_ai.voice_engine.encryption import VoiceVault  # noqa: E402
from ddi_ai.voice_engine.errors import ConsentRequiredError  # noqa: E402
from ddi_ai.voice_engine.providers.base import require_consent  # noqa: E402
from ddi_ai.voice_engine.providers.fake import FakeVoiceProvider, wav_bytes  # noqa: E402
from tests.unit.api_helpers import act_as  # noqa: E402
from tests.unit.voice_helpers import make_consent, voice_envelope  # noqa: E402

OWNER = AuthUser(id="user-1", email="jane@example.com", role="lecturer")  # speaker of make_consent()
ADMIN = AuthUser(id="admin-1", email="admin@example.com", role="admin")


@dataclass
class Env:
    client: TestClient
    storage: LocalFileStorage
    repos: VoiceRepos
    provider: FakeVoiceProvider
    profile_id: uuid.UUID
    consent_id: uuid.UUID
    caller: dict

    def attest(self, body: dict | None = None):
        return self.client.post(f"/api/voice/profiles/{self.profile_id}/attest", json=body or {"confirm": True})

    def profile(self) -> VoiceProfile:
        return self.repos.profiles.profiles[self.profile_id]  # type: ignore[attr-defined]

    def clones(self) -> int:
        return sum(1 for c in self.provider.calls if c.method == "clone_voice")


@pytest.fixture
def make_env(tmp_path):
    def build(*, mode: str = "attestation", **consent_overrides) -> Env:
        config = load_config("test", env={}, overrides={"voice": {"verification": {"mode": mode}}})
        storage = LocalFileStorage(tmp_path)
        repos = VoiceRepos(consents=FileConsentStore(storage), profiles=InMemoryVoiceProfileStore())
        provider = FakeVoiceProvider()
        caller = {"user": OWNER}

        # A profile as upload approval leaves it without attestation: unverified consent, samples stored.
        profile_id = uuid.uuid4()
        stored = repos.consents.save(make_consent(verification=None, **consent_overrides))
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
            vault.save(
                f"voice/profiles/{profile_id}/enrollment/{i + 1:02d}-upload-c{i:03d}.wav",
                wav_bytes(1.0, sample_rate=16_000),
            )

        app = create_app(config)
        app.state.voice_envelope = envelope
        app.dependency_overrides[get_storage] = lambda: storage
        app.dependency_overrides[get_repos] = lambda: repos
        app.dependency_overrides[get_provider] = lambda: provider
        act_as(app, lambda: caller["user"])
        return Env(TestClient(app), storage, repos, provider, profile_id, stored.id, caller)

    return build


# ------------------------------------------------------------------ endpoint


def test_attest_own_voice_activates_clones_once_and_records_attestation(make_env):
    env = make_env()
    detail = env.client.get(f"/api/voices/{env.profile_id}").json()
    assert detail["verification_mode"] == "attestation" and detail["verification_required"] is True
    assert detail["consent"]["status"] == "pending_verification" and detail["consent"]["attestation"] is None

    before = utc_now()
    r = env.attest()
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "active" and body["provider_voice_id"].startswith("fake-")
    assert env.clones() == 1

    profile = env.profile()
    assert profile.status == "active" and profile.provider_voice_id == body["provider_voice_id"]
    a = profile.consent.attestation
    assert a is not None and a.text == ATTESTATION_TEXT and a.attested_by == "user-1"
    assert a.attested_at >= before and a.attested_at.utcoffset() == timedelta(0)
    assert body["attested_at"] == a.attested_at.isoformat()
    assert profile.consent.verified and profile.consent.verification is None  # no live check involved

    stored = env.repos.consents.get(env.consent_id)
    assert stored.record.attestation == a and stored.record.verified
    audit = stored.form["audit"]
    assert audit == [
        {
            "event": "self_attestation", "user_id": "user-1", "profile_id": str(env.profile_id),
            "consent_id": str(env.consent_id), "text": ATTESTATION_TEXT, "at": a.attested_at.isoformat(),
        }
    ]

    detail = env.client.get(f"/api/voices/{env.profile_id}").json()
    assert detail["status"] == "active" and detail["verification_required"] is False
    assert detail["consent"]["status"] == "verified"
    assert detail["consent"]["attestation"] == {"attested_at": body["attested_at"]}

    # Already active: refused, never cloned twice.
    assert env.attest().status_code == 409
    assert env.clones() == 1


def test_attest_requires_confirm_true(make_env):
    env = make_env()
    r = env.attest({"confirm": False})
    assert r.status_code == 422 and r.json()["error"] == "invalid_input"  # error envelope (Req 19.4)
    assert ATTESTATION_TEXT in r.json()["message"]
    assert env.client.post(f"/api/voice/profiles/{env.profile_id}/attest", json={}).status_code == 422
    assert env.clones() == 0 and env.profile().status == "pending_verification"
    assert env.profile().consent.attestation is None


def test_admin_cannot_attest_for_another_speaker(make_env):
    env = make_env()
    env.caller["user"] = ADMIN
    r = env.attest()
    assert r.status_code == 403
    assert r.json() == {
        "error": "forbidden", "message": "enrolling another person's voice requires live verification",
    }
    assert env.clones() == 0 and env.profile().status == "pending_verification"
    assert env.repos.consents.get(env.consent_id).record.attestation is None


def test_live_mode_refuses_attestation(make_env):
    env = make_env(mode="live")
    r = env.attest()
    assert r.status_code == 409
    assert r.json() == {"error": "conflict", "message": "attestation disabled; use live verification"}
    assert env.client.get(f"/api/voices/{env.profile_id}").json()["verification_mode"] == "live"
    assert env.clones() == 0 and env.profile().status == "pending_verification"


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"revoked_at": utc_now() - timedelta(hours=1)}, "revoked"),
        ({"expires_at": utc_now() - timedelta(hours=1)}, "expired"),
    ],
)
def test_revoked_or_expired_consent_is_refused_without_cloning(make_env, overrides, reason):
    env = make_env(**overrides)
    r = env.attest()
    assert r.status_code == 403 and r.json()["error"] == "forbidden" and reason in r.json()["message"]
    assert env.clones() == 0 and env.profile().status == "pending_verification"


# --------------------------------------------------------------------- model


def _attested(by: str, **overrides) -> ConsentRecord:
    now = utc_now()
    attestation = SelfAttestation(text=ATTESTATION_TEXT, attested_by=by, attested_at=now - timedelta(hours=1))
    return make_consent(verification=None, attestation=attestation, **overrides)


def test_consent_verified_only_by_the_speakers_own_attestation():
    own = _attested("user-1")
    assert own.self_attested and own.verified and not own.live_verified and own.is_valid()
    assert require_consent(own).speaker_id == "user-1"

    other = _attested("admin-1")
    assert not other.self_attested and not other.verified and not other.is_valid()
    with pytest.raises(ConsentRequiredError, match="live verification"):
        require_consent(other)


def test_attestation_does_not_override_revocation_or_expiry():
    revoked = _attested("user-1", revoked_at=utc_now() - timedelta(minutes=30))
    with pytest.raises(ConsentRequiredError, match="revoked"):
        require_consent(revoked)
    assert not revoked.is_valid()


def test_consent_without_attestation_field_still_loads():
    data = make_consent().to_dict()
    data.pop("attestation")  # records stored before self-attestation existed
    record = ConsentRecord.from_dict(data)
    assert record.attestation is None and record.verified  # live-verified as before
