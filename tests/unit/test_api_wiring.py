"""App security wiring helpers (ddi_ai.api.wiring, ddi_ai.api.main; paid-access task 7.17)."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")

from ddi_ai.accounts.jwt_keys import JwtKeyring  # noqa: E402
from ddi_ai.accounts.sessions import InMemorySessionStore, SessionManager  # noqa: E402
from ddi_ai.api.catalogue import ConfigCatalogue  # noqa: E402
from ddi_ai.api.main import PlatformBodyLimits, cors_origins  # noqa: E402
from ddi_ai.api.wiring import csrf_key_from_config, dev_subject, session_resolver  # noqa: E402
from tests.unit.api_helpers import SECRET, make_config  # noqa: E402


def test_csrf_key_is_derived_and_stable() -> None:
    config = make_config()
    first, second = csrf_key_from_config(config), csrf_key_from_config(config)
    assert first == second and len(first) == 32
    assert SECRET.encode() not in first  # derived, not the JWT secret itself


def test_session_resolver_maps_only_live_refresh_tokens() -> None:
    manager = SessionManager(InMemorySessionStore(), JwtKeyring.from_secret(SECRET))
    state = SimpleNamespace(session_manager=manager)
    resolve = session_resolver(state)

    async def scenario() -> None:
        pair = await manager.create(uuid.uuid4())
        assert await resolve(pair.refresh_token) == pair.session_id
        rotated = await manager.refresh(pair.refresh_token)
        assert await resolve(pair.refresh_token) is None  # used token
        assert await resolve(rotated.refresh_token) == pair.session_id  # same Session
        await manager.sign_out(pair.session_id)
        assert await resolve(rotated.refresh_token) is None  # revoked Session
        assert await resolve("unknown") is None and await resolve("x" * 1000) is None

    asyncio.run(scenario())


def test_dev_subject_only_when_auth_disabled() -> None:
    assert dev_subject(make_config()) is None
    subject = dev_subject(make_config(auth={"disabled": True}))
    assert subject is not None and subject.role == "admin" and subject.email_verified


def test_cors_origins_drop_wildcards() -> None:
    config = make_config(cors_origins=["http://localhost:5173", "*", "https://app.example.com/path"])
    assert cors_origins(config) == ["http://localhost:5173"]


def test_body_limit_overrides_win_over_the_default() -> None:
    limits = PlatformBodyLimits(lambda *_: None, max_bytes=10, overrides=[(r"/big/.+", 100)])
    assert limits.limit_for("/big/x") == 100
    assert limits.limit_for("/other") == 10


def test_catalogue_plan_refs_from_course_plans() -> None:
    catalogue = ConfigCatalogue({"docker": "docker-course"})
    assert catalogue.plan_ref("docker") == "docker-course" and catalogue.plan_ref("git") is None
    assert catalogue.course("docker").plan_ref == "docker-course"
    assert catalogue.is_preview("docker", "videos/s01e01.mp4") is False
