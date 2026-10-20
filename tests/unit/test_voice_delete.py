"""DELETE /api/voices/{id}: provider voice, biometric files, challenges, consent and the profile row.

Offline: fake provider, file consent store, in-memory profile and challenge stores.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("python_multipart", reason="python-multipart (requirements.txt) is required by the API app")

from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.api.auth import AuthUser  # noqa: E402
from ddi_ai.api.deps import VoiceRepos, get_current_user, get_optional_provider, get_repos, get_storage  # noqa: E402
from ddi_ai.api.main import create_app  # noqa: E402
from ddi_ai.config.loader import load_config  # noqa: E402
from ddi_ai.models.base import utc_now  # noqa: E402
from ddi_ai.models.voice import ConsentRecord, VerificationChallenge, VoiceProfile  # noqa: E402
from ddi_ai.storage.errors import NotFoundError  # noqa: E402
from ddi_ai.storage.files import LocalFileStorage  # noqa: E402
from ddi_ai.storage.voice_stores import FileConsentStore, InMemoryVoiceProfileStore  # noqa: E402
from ddi_ai.voice_engine.errors import VoiceProviderError  # noqa: E402
from ddi_ai.voice_engine.providers.fake import FakeVoiceProvider, wav_bytes  # noqa: E402
from tests.unit.voice_helpers import make_consent  # noqa: E402

JANE = AuthUser(id="user-1", email="jane@example.com", role="lecturer")
OTHER = AuthUser(id="user-2", email="o@example.com", role="lecturer")
ADMIN = AuthUser(id="admin-1", email="a@example.com", role="admin")


@pytest.fixture
def env(tmp_path):
    config = load_config("test", env={})
    storage = LocalFileStorage(tmp_path)
    repos = VoiceRepos(consents=FileConsentStore(storage), profiles=InMemoryVoiceProfileStore())
    provider = FakeVoiceProvider()
    app = create_app(config)
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_repos] = lambda: repos
    app.dependency_overrides[get_optional_provider] = lambda: provider
    app.dependency_overrides[get_current_user] = lambda: JANE
    return app, TestClient(app), storage, repos, provider


def make_profile(repos, storage, provider, *, active: bool) -> tuple[VoiceProfile, uuid.UUID]:
    """A profile with a linked consent file, enrollment + verification audio and a challenge."""
    profile_id = uuid.uuid4()
    stored = repos.consents.save(make_consent() if active else make_consent(verification=None))
    repos.consents.link_profile(stored.id, profile_id)
    consent = ConsentRecord.model_validate({**stored.record.model_dump(), "voice_profile_id": profile_id})
    voice_id = None
    if active:
        voice_id = asyncio.run(provider.clone_voice([wav_bytes(1.0)], "Jane", consent))
    profile = asyncio.run(
        repos.profiles.create(
            VoiceProfile(
                id=profile_id, owner_id="user-1", name="Jane", provider="other", provider_voice_id=voice_id,
                status="active" if active else "pending_verification", consent=consent,
            )
        )
    )
    storage.save(f"voice/profiles/{profile_id}/enrollment/01-p00.wav", wav_bytes(1.0))
    storage.save(f"voice/profiles/{profile_id}/verification/c1.wav", wav_bytes(1.0))
    phrase = "seven purple lanterns"
    asyncio.run(
        repos.challenges.create(
            VerificationChallenge(
                id=uuid.uuid4(), profile_id=profile_id, phrase=phrase,
                phrase_sha256=hashlib.sha256(phrase.encode()).hexdigest(),
                expires_at=utc_now() + timedelta(minutes=5), created_by="user-1",
            )
        )
    )
    return profile, stored.id


def challenge_count(repos, profile_id) -> int:
    return asyncio.run(repos.challenges.count_since(profile_id, datetime(2000, 1, 1, tzinfo=UTC)))


def test_delete_pending_profile_purges_everything_and_revokes_consent(env):
    _, client, storage, repos, provider = env
    profile, consent_id = make_profile(repos, storage, provider, active=False)

    r = client.delete(f"/api/voices/{profile.id}")

    assert r.status_code == 200, r.text
    assert r.json() == {"deleted": True, "provider_voice_deleted": False, "warnings": []}
    assert asyncio.run(repos.profiles.get(profile.id)) is None
    assert storage.list(f"voice/profiles/{profile.id}") == []
    assert challenge_count(repos, profile.id) == 0
    assert repos.consents.get(consent_id).record.revoked_at is not None
    assert not [c for c in provider.calls if c.method == "delete_voice"]  # nothing was cloned
    assert client.get(f"/api/voices/{profile.id}").status_code == 404


def test_delete_active_profile_deletes_the_provider_voice(env):
    _, client, storage, repos, provider = env
    profile, consent_id = make_profile(repos, storage, provider, active=True)

    r = client.delete(f"/api/voices/{profile.id}")

    assert r.status_code == 200, r.text
    assert r.json()["provider_voice_deleted"] is True and r.json()["warnings"] == []
    assert [c.voice_id for c in provider.calls if c.method == "delete_voice"] == [profile.provider_voice_id]
    assert profile.provider_voice_id not in provider.voices
    assert asyncio.run(repos.profiles.get(profile.id)) is None
    assert repos.consents.get(consent_id).record.revoked_at is not None


def test_provider_failure_is_a_warning_and_local_data_is_still_deleted(env):
    app, client, storage, repos, provider = env
    profile, _ = make_profile(repos, storage, provider, active=True)

    class Broken(FakeVoiceProvider):
        async def _delete_voice(self, voice_id: str) -> None:
            raise VoiceProviderError("provider down", status_code=503)

    app.dependency_overrides[get_optional_provider] = lambda: Broken()
    r = client.delete(f"/api/voices/{profile.id}")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["deleted"] is True and body["provider_voice_deleted"] is False
    assert len(body["warnings"]) == 1 and profile.provider_voice_id in body["warnings"][0]
    assert asyncio.run(repos.profiles.get(profile.id)) is None
    assert storage.list(f"voice/profiles/{profile.id}") == []


def test_delete_works_for_revoked_profiles_and_admins(env):
    app, client, storage, repos, provider = env
    profile, _ = make_profile(repos, storage, provider, active=False)
    asyncio.run(repos.profiles.revoke(profile.id))

    app.dependency_overrides[get_current_user] = lambda: ADMIN
    r = client.delete(f"/api/voices/{profile.id}")
    assert r.status_code == 200, r.text
    with pytest.raises(NotFoundError):
        asyncio.run(repos.profiles.delete(profile.id))


def test_non_owner_gets_403_and_unknown_gets_404(env):
    app, client, storage, repos, provider = env
    profile, consent_id = make_profile(repos, storage, provider, active=False)

    app.dependency_overrides[get_current_user] = lambda: OTHER
    r = client.delete(f"/api/voices/{profile.id}")
    assert r.status_code == 403
    assert asyncio.run(repos.profiles.get(profile.id)) is not None  # untouched
    assert storage.list(f"voice/profiles/{profile.id}")
    assert repos.consents.get(consent_id).record.revoked_at is None

    app.dependency_overrides[get_current_user] = lambda: JANE
    assert client.delete(f"/api/voices/{uuid.uuid4()}").status_code == 404
