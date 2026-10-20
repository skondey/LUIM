"""API authentication and authorization (task 28.2, Req 11.4). Offline: in-memory users, fast argon2."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")
pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required for API auth")

from ddi_ai.api.auth import (  # noqa: E402
    AuthConfigError,
    AuthError,
    SlidingWindowRateLimiter,
    TokenService,
)
from ddi_ai.api.main import create_app  # noqa: E402
from ddi_ai.api.routers.courses import safe_slug  # noqa: E402
from ddi_ai.models.voice import VoiceProfile  # noqa: E402
from tests.unit.api_helpers import PASSWORD, SECRET, build_env, make_config  # noqa: E402
from tests.unit.voice_helpers import make_consent  # noqa: E402


@pytest.fixture
def env(tmp_path):
    return build_env(tmp_path)


def register(client, email, password=PASSWORD, headers=None, **extra):
    return client.post("/api/auth/register", json={"email": email, "password": password, **extra}, headers=headers)


def login(client, email, password=PASSWORD):
    return client.post("/api/auth/login", json={"email": email, "password": password})


# ---------------------------------------------------------- register / login


def test_first_user_is_a_learner_then_login_refresh_me(env):
    """Self sign-up never creates an Admin, even for the very first account (Req 5.2, 5.3)."""
    c = env.client
    r = register(c, "Admin@Example.com", role="admin")
    assert r.status_code == 201, r.text
    assert r.json()["role"] == "student"  # the requested role is ignored
    assert r.json()["email"] == "admin@example.com"

    r = login(c, "admin@example.com")
    assert r.status_code == 200, r.text
    tokens = r.json()
    assert tokens["token_type"] == "bearer" and tokens["expires_in"] == 15 * 60
    me = c.get("/api/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert me.status_code == 200 and me.json()["role"] == "student"

    r = c.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert r.status_code == 200, r.text
    assert c.get("/api/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).status_code == 200
    # An access token is not a refresh token and vice versa.
    assert c.post("/api/auth/refresh", json={"refresh_token": tokens["access_token"]}).status_code == 401
    assert c.get("/api/auth/me", headers={"Authorization": f"Bearer {tokens['refresh_token']}"}).status_code == 401

    assert login(c, "admin@example.com", "wrong password!").status_code == 401
    assert login(c, "nobody@example.com").status_code == 401


def test_registration_is_public_and_always_assigns_the_learner_role(env):
    c = env.client
    assert register(c, "first@example.com").status_code == 201
    # No token needed after the first account either, and no caller can pick a role.
    r = register(c, "x@example.com")
    assert r.status_code == 201 and r.json()["role"] == "student"
    admin = env.add_user("admin@example.com", "admin")
    r = register(c, "lect@example.com", headers=env.auth(admin, "admin"), role="lecturer")
    assert r.status_code == 201 and r.json()["role"] == "student"
    assert register(c, "short@example.com", password="short").status_code == 422
    stored = [u.role for u in env.users.users.values() if u.email != "admin@example.com"]
    assert stored == ["student", "student", "student"]


def test_expired_tampered_and_foreign_tokens_rejected(env):
    uid = env.add_user("lect@example.com", "lecturer")
    c = env.client
    assert c.get("/api/auth/me", headers=env.auth(uid)).status_code == 200

    past = TokenService(SECRET, clock=lambda: datetime.now(UTC) - timedelta(hours=1))
    expired = past.issue(uid, "lecturer", "access")
    r = c.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"})
    assert r.status_code == 401 and "expired" in r.json()["detail"]

    good = env.token(uid)
    header, payload, sig = good.split(".")
    flipped = "A" if sig[10] != "A" else "B"  # a middle character: every bit is significant
    tampered = f"{header}.{payload}.{sig[:10]}{flipped}{sig[11:]}"
    assert c.get("/api/auth/me", headers={"Authorization": f"Bearer {tampered}"}).status_code == 401

    other = TokenService("another-secret-0123456789-abcdefghijklmnop").issue(uid, "admin", "access")
    assert c.get("/api/auth/me", headers={"Authorization": f"Bearer {other}"}).status_code == 401
    assert c.get("/api/auth/me").status_code == 401
    assert c.get("/api/auth/me", headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401

    with pytest.raises(AuthError):
        env.tokens.decode(tampered, "access")


def test_login_is_rate_limited_per_ip(tmp_path):
    env = build_env(tmp_path, make_config(auth={"login_rate_limit": 3, "login_rate_window_seconds": 60}))
    env.add_user("a@example.com", "student")
    for _ in range(3):
        assert login(env.client, "a@example.com", "wrong password!").status_code == 401
    r = login(env.client, "a@example.com")
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1


def test_sliding_window_limiter_expires_old_hits():
    now = [0.0]
    limiter = SlidingWindowRateLimiter(2, 10, clock=lambda: now[0])
    assert limiter.hit("ip") is None and limiter.hit("ip") is None
    assert limiter.hit("ip") == pytest.approx(10)
    assert limiter.hit("other") is None
    now[0] = 10.0
    assert limiter.hit("ip") is None


def test_prod_refuses_missing_secret_and_disabled_auth():
    base = make_config()
    no_secret = base.model_copy(update={
        "profile": "prod", "secrets": base.secrets.model_copy(update={"jwt_secret": None}),
    })
    with pytest.raises(AuthConfigError, match="JWT_SECRET"):
        create_app(no_secret)
    disabled = base.model_copy(update={
        "profile": "prod",
        "api": base.api.model_copy(update={"auth": base.api.auth.model_copy(update={"disabled": True})}),
    })
    with pytest.raises(AuthConfigError, match="disabled"):
        create_app(disabled)
    # Outside prod a missing secret gives a working ephemeral key.
    dev = base.model_copy(update={"secrets": base.secrets.model_copy(update={"jwt_secret": None})})
    assert create_app(dev).state.tokens is not None


# ------------------------------------------------------------------ roles


def test_role_checks(env):
    student = env.add_user("s@example.com", "student")
    lecturer = env.add_user("l@example.com", "lecturer")
    c = env.client
    body = {"program": "Docker", "mode": "auto"}
    assert c.post("/api/courses/generate", json=body).status_code == 401
    assert c.post("/api/courses/generate", json=body, headers=env.auth(student, "student")).status_code == 403
    assert c.post("/api/courses/generate", json=body, headers=env.auth(lecturer)).status_code == 202
    # Role comes from the store, not the token claim.
    assert c.post("/api/courses/generate", json=body, headers=env.auth(student, "admin")).status_code == 403
    assert c.get("/api/courses", headers=env.auth(student, "student")).status_code == 200


def test_auth_disabled_flag_acts_as_dev_admin(tmp_path):
    env = build_env(tmp_path, make_config(auth={"disabled": True}))
    r = env.client.get("/api/auth/me")
    assert r.status_code == 200 and r.json()["role"] == "admin"


# ------------------------------------------------------------- voice scoping


def _profile(owner: str, name: str) -> VoiceProfile:
    return VoiceProfile(owner_id=owner, name=name, provider="other")


def test_voice_endpoints_require_auth_and_scope_to_owner(env):
    import asyncio

    a = env.add_user("a@example.com", "lecturer")
    b = env.add_user("b@example.com", "lecturer")
    admin = env.add_user("admin@example.com", "admin")
    pa = asyncio.run(env.repos.profiles.create(_profile(a, "A voice")))
    pb = asyncio.run(env.repos.profiles.create(_profile(b, "B voice")))
    c = env.client

    assert c.get("/api/voices").status_code == 401
    assert c.post("/api/voice/consent", json={}).status_code == 401

    r = c.get("/api/voices", headers=env.auth(a))
    assert [v["id"] for v in r.json()] == [str(pa.id)]
    assert c.get(f"/api/voices/{pa.id}", headers=env.auth(a)).status_code == 200
    assert c.get(f"/api/voices/{pb.id}", headers=env.auth(a)).status_code == 404
    assert c.get("/api/voices", params={"owner_id": b}, headers=env.auth(a)).status_code == 403

    r = c.get("/api/voices", params={"owner_id": b}, headers=env.auth(admin, "admin"))
    assert [v["id"] for v in r.json()] == [str(pb.id)]
    assert c.get(f"/api/voices/{pa.id}", headers=env.auth(admin, "admin")).status_code == 200


def test_enrollment_refuses_another_users_consent(env):
    pytest.importorskip("python_multipart", reason="python-multipart is required for uploads")
    from ddi_ai.api.deps import get_provider
    from ddi_ai.voice_engine.providers.fake import FakeVoiceProvider, wav_bytes

    a = env.add_user("a@example.com", "lecturer")
    b = env.add_user("b@example.com", "lecturer")
    stored = env.repos.consents.save(make_consent(speaker_id=b))
    env.client.app.dependency_overrides[get_provider] = lambda: FakeVoiceProvider()
    files = [("files", ("p00.wav", wav_bytes(0.6, sample_rate=16_000), "audio/wav"))]
    data = {"profile_name": "Mine", "consent_id": str(stored.id), "prompt_ids": ["p00"], "durations": ["0.6"]}
    r = env.client.post("/api/voice/enroll/microphone", data=data, files=files, headers=env.auth(a))
    assert r.status_code == 403
    assert "no signed consent" in r.json()["detail"]


def test_slug_validation_rejects_traversal():
    from fastapi import HTTPException

    for bad in ["..", "../etc", "a/b", "a\\b", "A", "a--b", "-a", "a-", "a.b", "", "%2e%2e"]:
        with pytest.raises(HTTPException):
            safe_slug(bad)
    assert safe_slug("docker-fundamentals") == "docker-fundamentals"
