"""Linking a voice the speaker cloned on ElevenLabs themself (POST .../link-provider-voice, ``ddi voice link``).

Offline: ElevenLabs is an ``httpx.MockTransport``; stores are file + in-memory. The
voice id below is a made-up test id.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from types import SimpleNamespace

import pytest

pytest.importorskip("python_multipart", reason="python-multipart (requirements.txt) is required by the API")

import httpx  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from luim.api.auth import AuthUser  # noqa: E402
from luim.api.deps import VoiceRepos, get_elevenlabs_builder, get_repos, get_storage  # noqa: E402
from luim.api.main import create_app  # noqa: E402
from luim.api.routers.voice_verification import LEGACY_CLONE_PREFIX  # noqa: E402
from luim.config.loader import load_config  # noqa: E402
from luim.models.base import utc_now  # noqa: E402
from luim.models.voice import ATTESTATION_TEXT, ConsentScope, SelfAttestation, VoiceProfile  # noqa: E402
from luim.orchestrator.phases import (  # noqa: E402
    ConfigVoiceProviderFactory,
    build_profile_provider,
    is_fake_voice,
)
from luim.storage.files import LocalFileStorage  # noqa: E402
from luim.storage.voice_stores import FileConsentStore, InMemoryVoiceProfileStore  # noqa: E402
from luim.voice_engine.providers.elevenlabs import ElevenLabsProvider  # noqa: E402
from luim.voice_engine.providers.fake import FakeVoiceProvider  # noqa: E402
from luim.voice_engine.providers.registry import (  # noqa: E402
    narration_provider_from_config,
    narration_provider_name,
)
from tests.unit.api_helpers import act_as  # noqa: E402
from tests.unit.voice_helpers import make_consent  # noqa: E402

OWNER = AuthUser(id="user-1", email="jane@example.com", role="lecturer")  # speaker of make_consent()
OTHER = AuthUser(id="user-2", email="sam@example.com", role="lecturer")
ADMIN = AuthUser(id="admin-1", email="admin@example.com", role="admin")
VOICE_ID = "TestVoice0123456789x"  # made-up id
API_KEY = "el-test-key-not-real-0001"


def _voice(category: str | None, **extra) -> dict:
    return {"voice_id": VOICE_ID, "name": "Jane", "category": category, **extra}


@dataclass
class ElevenLabsStub:
    """``GET /v1/voices/{id}`` answers from ``voices``; unknown ids get 404."""

    voices: dict[str, tuple[int, dict]] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method == "GET" and request.url.path.startswith("/v1/voices/"):
            vid = request.url.path.rsplit("/", 1)[-1]
            code, body = self.voices.get(vid, (404, {"detail": {"status": "voice_not_found", "message": "not found"}}))
            return httpx.Response(code, json=body)
        return httpx.Response(500, json={"detail": "unexpected request"})

    def build(self, config) -> ElevenLabsProvider:
        return ElevenLabsProvider(API_KEY, transport=httpx.MockTransport(self.handler), max_retries=0)


@dataclass
class Env:
    client: TestClient
    repos: VoiceRepos
    stub: ElevenLabsStub
    profile_id: uuid.UUID
    consent_id: uuid.UUID | None
    caller: dict

    def link(self, **body):
        payload = {"provider": "elevenlabs", "provider_voice_id": VOICE_ID, "attest_own_voice": True, **body}
        return self.client.post(f"/api/voice/profiles/{self.profile_id}/link-provider-voice", json=payload)

    def profile(self) -> VoiceProfile:
        return self.repos.profiles.profiles[self.profile_id]  # type: ignore[attr-defined]


@pytest.fixture
def make_env(tmp_path):
    def build(
        *, mode: str = "attestation", kind: str = "pending", category: str | None = "cloned",
        voice_extra: dict | None = None, stub_builder: bool = True, **consent_overrides,
    ) -> Env:
        config = load_config("test", env={}, overrides={"voice": {"verification": {"mode": mode}}})
        storage = LocalFileStorage(tmp_path)
        repos = VoiceRepos(consents=FileConsentStore(storage), profiles=InMemoryVoiceProfileStore())
        stub = ElevenLabsStub({VOICE_ID: (200, _voice(category, **(voice_extra or {})))})
        profile_id = uuid.uuid4()
        consent_id = None
        if kind == "no_consent":
            profile = VoiceProfile(
                id=profile_id, owner_id="user-1", name="kondeysvoice", provider="other", status="pending_verification"
            )
        else:
            if kind == "fake_active":  # an earlier dev enrolment: self-attested, cloned by the fake provider
                consent_overrides.setdefault(
                    "attestation",
                    SelfAttestation(text=ATTESTATION_TEXT, attested_by="user-1", attested_at=utc_now() - timedelta(hours=2)),
                )
            stored = repos.consents.save(make_consent(verification=None, **consent_overrides))
            repos.consents.link_profile(stored.id, profile_id)
            consent_id = stored.id
            fake_active = kind == "fake_active"
            profile = VoiceProfile(
                id=profile_id, owner_id="user-1", name="kondeysvoice", provider="other",
                provider_voice_id="fake-0123abcd" if fake_active else None,
                status="active" if fake_active else "pending_verification",
                consent=repos.consents.get(stored.id).record,
            )
        asyncio.run(repos.profiles.create(profile))

        app = create_app(config)
        app.dependency_overrides[get_storage] = lambda: storage
        app.dependency_overrides[get_repos] = lambda: repos
        if stub_builder:
            app.dependency_overrides[get_elevenlabs_builder] = lambda: stub.build
        caller = {"user": OWNER}
        act_as(app, lambda: caller["user"])
        return Env(TestClient(app), repos, stub, profile_id, consent_id, caller)

    return build


def _message(r) -> str:
    body = r.json()
    return str(body.get("message") or body)


def _assert_unchanged(env: Env, before: VoiceProfile) -> None:
    after = env.profile()
    assert (after.status, after.provider, after.provider_voice_id) == (
        before.status, before.provider, before.provider_voice_id,
    )
    assert (after.consent and after.consent.attestation) == (before.consent and before.consent.attestation)
    if env.consent_id is not None:
        assert "audit" not in env.repos.consents.get(env.consent_id).form


# -------------------------------------------------------------------- success


def test_link_own_cloned_voice_activates_records_attestation_and_audits(make_env, caplog):
    caplog.set_level(logging.INFO)
    env = make_env()
    before = utc_now()
    r = env.link()
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "active" and body["provider"] == "elevenlabs"
    assert body["provider_voice_id"] == VOICE_ID and body["voice_category"] == "cloned"
    assert body["name"] == "kondeysvoice" and body["version"] == 1

    profile = env.profile()
    assert profile.status == "active" and profile.provider == "elevenlabs" and profile.provider_voice_id == VOICE_ID
    a = profile.consent.attestation
    assert a is not None and a.text == ATTESTATION_TEXT and a.attested_by == "user-1"
    assert a.attested_at >= before and a.attested_at.utcoffset() == timedelta(0)
    assert body["attested_at"] == a.attested_at.isoformat()

    stored = env.repos.consents.get(env.consent_id)
    assert stored.record.attestation == a
    assert stored.form["audit"] == [
        {
            "event": "self_attestation", "user_id": "user-1", "profile_id": str(env.profile_id),
            "consent_id": str(env.consent_id), "text": ATTESTATION_TEXT, "at": a.attested_at.isoformat(),
        }
    ]
    assert "AUDIT voice provider voice linked" in caplog.text
    assert "AUDIT voice self-attestation accepted" in caplog.text

    # Exactly one lookup, authenticated with the key, which is never logged.
    assert [(q.method, q.url.path) for q in env.stub.requests] == [("GET", f"/v1/voices/{VOICE_ID}")]
    assert env.stub.requests[0].headers["xi-api-key"] == API_KEY
    assert API_KEY not in caplog.text

    # Linking the same voice again is refused, not repeated.
    again = env.link()
    assert again.status_code == 409 and "already linked to this voice profile" in _message(again)


def test_link_replaces_a_fake_voice_on_an_active_profile_keeping_name_and_version(make_env):
    env = make_env(kind="fake_active", category="professional")
    r = env.link()
    assert r.status_code == 200, r.text
    profile = env.profile()
    assert (profile.name, profile.version, profile.status) == ("kondeysvoice", 1, "active")
    assert profile.provider == "elevenlabs" and profile.provider_voice_id == VOICE_ID
    assert not is_fake_voice(profile, SimpleNamespace(name="elevenlabs"))


# ------------------------------------------------------------- refused voices


@pytest.mark.parametrize(
    ("category", "extra", "needle"),
    [
        ("premade", {}, "'premade' voice"),
        ("generated", {}, "'generated' voice"),
        (None, {}, "'unknown' voice"),
        ("professional", {"is_owner": False}, "Voice Library"),
        ("cloned", {"sharing": {"original_voice_id": "SomeoneElse0123456789"}}, "Voice Library"),
    ],
)
def test_voice_not_cloned_in_own_account_is_refused_unchanged(make_env, category, extra, needle):
    env = make_env(category=category, voice_extra=extra)
    before = env.profile()
    r = env.link()
    assert r.status_code == 422 and needle in _message(r)
    _assert_unchanged(env, before)


def test_unknown_voice_is_refused(make_env):
    env = make_env()
    env.stub.voices.clear()  # ElevenLabs answers 404
    before = env.profile()
    r = env.link()
    assert r.status_code == 422 and "has no voice" in _message(r)
    _assert_unchanged(env, before)


def test_voice_cloned_by_ddi_for_another_profile_is_refused(make_env):
    env = make_env(voice_extra={"description": f"{LEGACY_CLONE_PREFIX}{uuid.uuid4()}"})
    before = env.profile()
    r = env.link()
    assert r.status_code == 409 and "another voice profile" in _message(r)
    _assert_unchanged(env, before)


def test_voice_linked_to_another_profile_is_refused(make_env):
    env = make_env()
    other = VoiceProfile(
        id=uuid.uuid4(), owner_id="user-2", name="Sam", provider="elevenlabs", provider_voice_id=VOICE_ID,
        status="active", consent=make_consent(speaker_id="user-2"),
    )
    asyncio.run(env.repos.profiles.create(other))
    before = env.profile()
    r = env.link()
    assert r.status_code == 409 and "already linked to another voice profile" in _message(r)
    _assert_unchanged(env, before)
    assert env.stub.requests == []  # refused before calling ElevenLabs


# ------------------------------------------------------------ refused callers


@pytest.mark.parametrize("caller", [OTHER, ADMIN], ids=["another-user", "admin-on-behalf"])
def test_only_the_speaker_can_link(make_env, caller):
    env = make_env()
    env.caller["user"] = caller
    before = env.profile()
    r = env.link()
    assert r.status_code == 403
    _assert_unchanged(env, before)
    assert env.stub.requests == []


@pytest.mark.parametrize(
    ("kind", "overrides", "needle"),
    [
        ("no_consent", {}, "no signed consent"),
        ("pending", {"revoked_at": utc_now() - timedelta(hours=1)}, "revoked"),
        ("pending", {"expires_at": utc_now() - timedelta(hours=1)}, "expired"),
        ("pending", {"scope": ConsentScope(all_courses=True, uses=["preview"])}, "narration"),
    ],
)
def test_consent_must_be_signed_in_force_and_cover_narration(make_env, kind, overrides, needle):
    env = make_env(kind=kind, **overrides)
    before = env.profile()
    r = env.link()
    assert r.status_code == 403 and needle in _message(r)
    _assert_unchanged(env, before)
    assert env.stub.requests == []


def test_attestation_must_be_ticked(make_env):
    env = make_env()
    before = env.profile()
    r = env.link(attest_own_voice=False)
    assert r.status_code == 422 and ATTESTATION_TEXT in _message(r)
    _assert_unchanged(env, before)
    assert env.stub.requests == []


@pytest.mark.parametrize(
    "body",
    [{"provider_voice_id": "short"}, {"provider_voice_id": "has spaces 0123456"}, {"provider": "fake"}],
)
def test_request_is_validated(make_env, body):
    env = make_env()
    r = env.link(**body)
    assert r.status_code == 422
    assert env.stub.requests == []


def test_live_mode_refuses(make_env):
    env = make_env(mode="live")
    before = env.profile()
    r = env.link()
    assert r.status_code == 409 and "attestation disabled" in _message(r)
    _assert_unchanged(env, before)


def test_missing_api_key_is_503(make_env):
    env = make_env(stub_builder=False)  # the real builder; the test config has no ELEVENLABS_API_KEY
    before = env.profile()
    r = env.link()
    assert r.status_code == 503 and "ELEVENLABS_API_KEY" in _message(r)
    _assert_unchanged(env, before)


# ------------------------------------------------------ narration provider


def _dev_config():
    return load_config("dev", env={"ELEVENLABS_API_KEY": API_KEY})


def _linked_profile(provider: str = "elevenlabs", voice_id: str = VOICE_ID) -> SimpleNamespace:
    return SimpleNamespace(provider=provider, provider_voice_id=voice_id, name="kondeysvoice", version=1)


def test_elevenlabs_profile_narrates_through_elevenlabs_under_the_dev_fake_engine():
    config = _dev_config()
    assert config.voice.engine == "fake"
    profile = _linked_profile()
    assert narration_provider_name(config, profile) == "elevenlabs"
    provider = narration_provider_from_config(config, profile)
    try:
        assert isinstance(provider, ElevenLabsProvider)
        assert not is_fake_voice(profile, provider)
    finally:
        asyncio.run(provider.aclose())

    via_factory = build_profile_provider(ConfigVoiceProviderFactory(config), None, profile)  # type: ignore[arg-type]
    try:
        assert isinstance(via_factory, ElevenLabsProvider)
    finally:
        asyncio.run(via_factory.aclose())


@pytest.mark.parametrize(
    "profile",
    [_linked_profile("other", "fake-0123abcd"), _linked_profile("elevenlabs", "fake-0123abcd"), _linked_profile("xtts")],
)
def test_other_profiles_keep_the_configured_engine(profile):
    config = _dev_config()
    assert narration_provider_name(config, profile) == "fake"
    provider = narration_provider_from_config(config, profile)
    assert isinstance(provider, FakeVoiceProvider)
    assert is_fake_voice(profile, provider)  # still refused outside tests


def test_plain_factories_are_still_called_with_the_context_only():
    calls = []
    provider = FakeVoiceProvider()
    assert build_profile_provider(lambda ctx: calls.append(ctx) or provider, "ctx", _linked_profile()) is provider
    assert calls == ["ctx"]


# ------------------------------------------------------------------- CLI


@pytest.fixture
def cli(monkeypatch):
    from luim.cli import main

    config = load_config("test", env={})
    monkeypatch.setattr(main, "_load_config", lambda profile: config)
    calls: list[tuple] = []
    result = SimpleNamespace(main=main, calls=calls, config=config, outcome=None)

    def link(cfg, ref, voice_id):
        calls.append((cfg, ref, voice_id))
        if isinstance(result.outcome, Exception):
            raise result.outcome
        return SimpleNamespace(id=uuid.uuid4(), name="kondeysvoice", version=1, status="active"), "cloned"

    monkeypatch.setattr(main, "_link_voice", link)
    return result


def _invoke(cli, *extra: str):
    args = ["voice", "link", "--profile", "kondeysvoice@1", "--elevenlabs-voice-id", VOICE_ID, *extra]
    return CliRunner().invoke(cli.main.app, args)


def test_cli_refuses_without_the_attestation_flag(cli):
    r = _invoke(cli)
    assert r.exit_code == cli.main.EXIT_USAGE
    assert "--i-attest-own-voice" in r.output and cli.calls == []


def test_cli_links_with_the_attestation_flag(cli):
    r = _invoke(cli, "--i-attest-own-voice")
    assert r.exit_code == 0, r.output
    assert cli.calls == [(cli.config, "kondeysvoice@1", VOICE_ID)]
    assert "status active" in r.output and "voice-apply --voice kondeysvoice@1" in r.output


def test_cli_reports_a_refusal(cli):
    cli.outcome = HTTPException(403, "the consent does not cover course narration")
    r = _invoke(cli, "--i-attest-own-voice")
    assert r.exit_code == cli.main.EXIT_FAILURE
    assert "refused (403)" in r.output and "narration" in r.output


def test_cli_profile_matching_accepts_pending_and_refuses_revoked_or_ambiguous():
    from luim.cli.main import VoiceSelectionError, match_link_profile

    def p(version, status):
        return SimpleNamespace(id=uuid.uuid4(), name="kondeysvoice", version=version, status=status)

    pending, revoked = p(1, "pending_verification"), p(2, "revoked")
    assert match_link_profile([pending, revoked], "KondeysVoice@1") is pending
    assert match_link_profile([pending, revoked], str(pending.id)) is pending
    with pytest.raises(VoiceSelectionError, match="revoked"):
        match_link_profile([pending, revoked], "kondeysvoice@2")
    with pytest.raises(VoiceSelectionError, match="several"):
        match_link_profile([pending, p(3, "active")], "kondeysvoice")
    with pytest.raises(VoiceSelectionError, match="no voice profile"):
        match_link_profile([pending], "someone@1")



# ------------------------------------------------------- voice library picker


def _library_client(tmp_path, builder=None) -> TestClient:
    config = load_config("test", env={})  # no ELEVENLABS_API_KEY unless a builder is given
    storage = LocalFileStorage(tmp_path)
    repos = VoiceRepos(consents=FileConsentStore(storage), profiles=InMemoryVoiceProfileStore())
    app = create_app(config)
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_repos] = lambda: repos
    if builder is not None:
        app.dependency_overrides[get_elevenlabs_builder] = lambda: builder
    act_as(app, OWNER)
    return TestClient(app)


def _builder_for(handler):
    return lambda config: ElevenLabsProvider(API_KEY, transport=httpx.MockTransport(handler), max_retries=0)


def test_provider_voices_lists_only_id_name_category_and_preview(tmp_path):
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"voices": [
            {"voice_id": "PremadeVoice0001", "name": "Rachel", "category": "premade",
             "preview_url": "https://example.test/rachel.mp3", "labels": {"accent": "american"}},
            {"voice_id": "ClonedVoice00002", "name": "Jane", "category": "cloned", "preview_url": None},
        ]})

    client = _library_client(tmp_path, _builder_for(handler))
    r = client.get("/api/voice/provider-voices")
    assert r.status_code == 200, r.text
    assert r.json() == [
        {"id": "PremadeVoice0001", "name": "Rachel", "category": "premade",
         "preview_url": "https://example.test/rachel.mp3"},
        {"id": "ClonedVoice00002", "name": "Jane", "category": "cloned", "preview_url": None},
    ]
    assert [(q.method, q.url.path) for q in seen] == [("GET", "/v1/voices")]
    assert seen[0].headers["xi-api-key"] == API_KEY and API_KEY not in r.text


def test_provider_voices_without_a_key_is_503_naming_the_key(tmp_path):
    client = _library_client(tmp_path)  # the real builder, with no key configured
    r = client.get("/api/voice/provider-voices")
    assert r.status_code == 503
    assert "ELEVENLABS_API_KEY" in _message(r)


def test_provider_voices_rejected_key_is_503_without_leaking_it(tmp_path):
    def handler(request):
        return httpx.Response(401, json={"detail": {"message": f"invalid key {API_KEY}"}})

    client = _library_client(tmp_path, _builder_for(handler))
    r = client.get("/api/voice/provider-voices")
    assert r.status_code == 503 and "ELEVENLABS_API_KEY" in _message(r)
    assert API_KEY not in r.text


def test_provider_voices_is_for_the_studio_role_only(tmp_path):
    client = _library_client(tmp_path)
    student = AuthUser(id="student-1", email="sam@example.com", role="student")
    act_as(client.app, student)
    assert client.get("/api/voice/provider-voices").status_code == 403
