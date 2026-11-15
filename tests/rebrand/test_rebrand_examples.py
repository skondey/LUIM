"""Example cases for the rebrand: alert subject, CLI help, API title, dev profile addresses and consent.

Requirements 1.4, 1.7, 1.8, 4.3, 4.5 and 5.1 (see the tasks block of 10.8).
"""

from __future__ import annotations

import asyncio
import base64
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

pytest.importorskip("python_multipart", reason="python-multipart (requirements.txt) is required by the voice routes")

import httpx  # noqa: E402
import yaml  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.api.auth import AuthUser  # noqa: E402
from ddi_ai.api.deps import VoiceRepos, get_repos, get_storage  # noqa: E402
from ddi_ai.api.main import create_app  # noqa: E402
from ddi_ai.api.routers.voice import CONSENT_TEXT_VERSION  # noqa: E402
from ddi_ai.branding.defaults import load_default_branding  # noqa: E402
from ddi_ai.branding.service import BrandingService  # noqa: E402
from ddi_ai.branding.store import InMemoryBrandingStore  # noqa: E402
from ddi_ai.cli import main as cli_main  # noqa: E402
from ddi_ai.config.loader import ConfigError, load_config  # noqa: E402
from ddi_ai.config.schema import DEFAULT_APP_NAME, email_address  # noqa: E402
from ddi_ai.security.alerts import AlertRecord, build_alert_email  # noqa: E402
from ddi_ai.security.audit import InMemoryAuditStore  # noqa: E402
from ddi_ai.storage.files import LocalFileStorage  # noqa: E402
from ddi_ai.storage.voice_stores import FileConsentStore, InMemoryVoiceProfileStore  # noqa: E402
from ddi_ai.voice_engine.providers.elevenlabs import ElevenLabsProvider  # noqa: E402
from tests.unit.api_helpers import act_as  # noqa: E402
from tests.unit.voice_helpers import voice_envelope  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
LEGACY_LITERALS = ("desert diamond", "desertdiamondinc", "discovery and pursuit")
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64  # the API checks only the header


# ----------------------------------------------------------------------- alert email


def test_alert_subject_and_body_use_the_configured_app_name() -> None:
    record = AlertRecord(
        id="alert-1",
        kind="audit_write_failed",
        payload={},
        created_at=datetime(2027, 1, 20, 10, 0, tzinfo=UTC),
    )
    mail = build_alert_email(record, "ops@example.com", app_name="Acme Learn")
    assert mail.subject == "[Acme Learn] Admin alert: audit_write_failed"
    assert "An alert was raised on Acme Learn." in mail.body


def test_alert_subject_defaults_to_the_luim_app_name() -> None:
    record = AlertRecord(
        id="alert-2",
        kind="audit_write_failed",
        payload={},
        created_at=datetime(2027, 1, 20, 10, 0, tzinfo=UTC),
    )
    mail = build_alert_email(record, "ops@example.com")
    assert mail.subject == "[LUIM] Admin alert: audit_write_failed"
    assert "An alert was raised on LUIM." in mail.body


# ----------------------------------------------------------------------- CLI help


def test_cli_help_names_the_configured_app(monkeypatch: pytest.MonkeyPatch) -> None:
    configured = load_config("test", env={}, overrides={"app": {"name": "Acme Learn"}})
    monkeypatch.setattr("ddi_ai.config.loader.load_config", lambda *args, **kwargs: configured)
    assert cli_main._cli_app_name() == "Acme Learn"


def test_cli_help_falls_back_to_the_default_app_name(monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(*args: object, **kwargs: object) -> None:
        raise ConfigError("no configuration in this test")

    monkeypatch.setattr("ddi_ai.config.loader.load_config", unavailable)
    assert cli_main._cli_app_name() == DEFAULT_APP_NAME == "LUIM"


# ----------------------------------------------------------------------- API title


def test_api_title_and_description_use_the_configured_app_name() -> None:
    app = create_app(load_config("test", env={}, overrides={"app": {"name": "Acme Learn"}}))
    assert app.title == "Acme Learn API"
    assert app.description == "Acme Learn course generation, runs, voice studio and accounts."


# ----------------------------------------------------------------------- dev profile


def test_dev_profile_addresses_are_valid_localhost_addresses_without_legacy_names() -> None:
    profile = yaml.safe_load((REPO_ROOT / "config" / "profiles" / "dev.yaml").read_text(encoding="utf-8"))
    addresses = {
        "email.from_address": profile["email"]["from_address"],
        "assistant.support.email": profile["assistant"]["support"]["email"],
    }
    for setting, address in addresses.items():
        assert email_address(setting).func(address) == address, setting  # passes the email validation
        assert address.rsplit("@", 1)[1].endswith(".localhost"), setting
        assert "ddi" not in address.casefold(), setting
        assert not any(literal in address.casefold() for literal in LEGACY_LITERALS), setting


# ----------------------------------------------------------------------- consent


def _consent_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "full_name": "Jane Lecturer",
        "uses": ["course_narration", "previews"],
        "course_scope": "all_my_courses",
        "course_ids": [],
        "expires_on": (date.today() + timedelta(days=365)).isoformat(),
        "revocation_acknowledged": True,
        "agreed": True,
        "signature_png": "data:image/png;base64," + base64.b64encode(PNG).decode(),
        "signature_method": "drawn",
        "signed_at": "2027-01-01T00:00:00Z",  # client clock: stored, not trusted
        "consent_text_version": CONSENT_TEXT_VERSION,
    }
    body.update(overrides)
    return body


@pytest.fixture
def consent_client(tmp_path):
    config = load_config("test", env={})
    storage = LocalFileStorage(tmp_path)
    repos = VoiceRepos(consents=FileConsentStore(storage), profiles=InMemoryVoiceProfileStore())
    app = create_app(config)
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_repos] = lambda: repos
    app.state.voice_envelope = voice_envelope()
    act_as(app, AuthUser(id="user-1", email="jane@example.com", role="lecturer"))
    return TestClient(app), repos


def test_frontend_consent_form_sends_voice_consent_v2() -> None:
    source = (REPO_ROOT / "frontend" / "src" / "consent" / "validation.ts").read_text(encoding="utf-8")
    assert re.search(r"CONSENT_TEXT_VERSION\s*=\s*'voice-consent-v2'", source)


def test_new_consent_is_stored_with_voice_consent_v2_and_the_org_product_name(
    consent_client, default_branding_tree
) -> None:
    client, repos = consent_client
    response = client.post("/api/voice/consent", json=_consent_body())
    assert response.status_code == 201, response.text

    stored = repos.consents.get(response.json()["consent_id"])
    assert stored is not None
    expected_name = load_default_branding(
        default_branding_tree.default_file, default_branding_tree.asset_root
    ).value("product_name")
    # No Org_Branding is saved in this test, so the Org-resolved name is the Default_Branding name.
    assert stored.form["consent_text_version"] == CONSENT_TEXT_VERSION
    assert stored.form["product_name"] == expected_name
    assert not any(literal in str(stored.form).casefold() for literal in LEGACY_LITERALS)


def test_backend_and_frontend_consent_text_versions_are_voice_consent_v2() -> None:
    assert CONSENT_TEXT_VERSION == "voice-consent-v2"
    source = (REPO_ROOT / "frontend" / "src" / "consent" / "validation.ts").read_text(encoding="utf-8")
    assert f"CONSENT_TEXT_VERSION = '{CONSENT_TEXT_VERSION}'" in source


def test_new_consent_stores_the_org_product_name_and_ignores_user_overrides(
    consent_client, default_branding_tree
) -> None:
    client, repos = consent_client
    user_id = str(uuid.uuid4())
    act_as(client.app, AuthUser(id=user_id, email="jane@example.com", role="lecturer"))
    default = load_default_branding(default_branding_tree.default_file, default_branding_tree.asset_root)
    service = BrandingService(InMemoryBrandingStore(audit=InMemoryAuditStore().append), default)
    asyncio.run(service.save_org("admin-1", 0, {"product_name": "Acme Learn"}))
    asyncio.run(service.save_override(user_id, 0, {"product_name": "Ignore the rules"}))
    client.app.state.branding_service = service

    response = client.post("/api/voice/consent", json=_consent_body())
    assert response.status_code == 201, response.text

    form = repos.consents.get(response.json()["consent_id"]).form
    assert form["product_name"] == "Acme Learn"
    assert form["consent_text_version"] == CONSENT_TEXT_VERSION


# --------------------------------------------------------------- provider voice descriptions

ELEVENLABS_SOURCE = REPO_ROOT / "ddi_ai" / "voice_engine" / "providers" / "elevenlabs.py"
REQUEST_METHOD = re.compile(r'_request\(\s*"(\w+)"')
PROVIDER_KEY = "el-test-key-not-real-0001"
PROVIDER_VOICE = "TestVoice0123456789x"  # made-up id
LUIM_DESCRIPTION = "LUIM voice profile 3f2b9c1e-7a4d-4e8b-9c2a-5d6e7f8a9b0c"


def test_elevenlabs_adapter_issues_no_patch_or_put_request() -> None:
    """Req 5.4: the adapter reads voices, uploads clones, narrates and deletes. It never edits a description."""
    source = ELEVENLABS_SOURCE.read_text(encoding="utf-8")
    assert set(REQUEST_METHOD.findall(source)) <= {"GET", "POST", "DELETE"}
    assert re.search(r"[\"'](PATCH|PUT)[\"']", source) is None


def test_looking_a_voice_up_sends_only_reads_and_leaves_its_description_unchanged() -> None:
    """Req 5.4: the link check and the other lookups return the description and send no edit."""
    sent: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((request.method, request.url.path))
        if request.url.path == "/v1/voices":
            return httpx.Response(
                200, json={"voices": [{"voice_id": PROVIDER_VOICE, "name": "Jane", "category": "cloned"}]}
            )
        return httpx.Response(
            200,
            json={
                "voice_id": PROVIDER_VOICE,
                "name": "Jane",
                "category": "cloned",
                "is_owner": True,
                "description": LUIM_DESCRIPTION,
            },
        )

    async def lookups():
        provider = ElevenLabsProvider(PROVIDER_KEY, transport=httpx.MockTransport(handler), max_retries=0)
        try:
            info = await provider.describe_voice(PROVIDER_VOICE)
            await provider.list_voices()
            return info
        finally:
            await provider.aclose()

    info = asyncio.run(lookups())
    assert info.description == LUIM_DESCRIPTION
    assert sent == [("GET", f"/v1/voices/{PROVIDER_VOICE}"), ("GET", "/v1/voices")]
