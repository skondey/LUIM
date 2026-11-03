"""API authentication and authorization (tasks 28.2, 7.16; Req 5, 11.4, 17.7, 18.2, 18.6).

Offline: in-memory users, fast argon2. Sign-up, sign-in and refresh run on the
paid-access routes (task 7.16) over the in-memory Auth_Service stack of
``tests/api/auth_stack.py``: ``POST /api/auth/login`` and refresh tokens in JSON
bodies are gone (refresh is cookie-only, sign-up answers 202). The other checks
use ``create_app`` with the Access_Gate (task 7.17): errors are the
``{"error", "message"}`` envelope, Gate refusals the bare ``{"error"}`` body.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")
pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required for API auth")

from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.api.auth import (  # noqa: E402
    AuthConfigError,
    AuthError,
    SlidingWindowRateLimiter,
    TokenService,
)
from ddi_ai.api.main import create_app  # noqa: E402
from ddi_ai.api.routers.auth import REFRESH_COOKIE, AuthRateLimits  # noqa: E402
from ddi_ai.api.routers.courses import safe_slug  # noqa: E402
from ddi_ai.models.voice import VoiceProfile  # noqa: E402
from tests.unit.api_helpers import PASSWORD, SECRET, build_env, make_config  # noqa: E402
from tests.unit.voice_helpers import make_consent  # noqa: E402


@pytest.fixture
def env(tmp_path):
    return build_env(tmp_path)


def new_auth(limits: AuthRateLimits | None = None):
    """(stack, HTTPS TestClient) for the task 7.16 routes over in-memory stores."""
    pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")
    from tests.api.auth_stack import build_auth_app, build_auth_stack

    stack = build_auth_stack()
    return stack, TestClient(build_auth_app(stack, limits=limits), base_url="https://testserver")


def register(client, email, password=PASSWORD, headers=None, **extra):
    from tests.api.auth_stack import LEGAL

    body = {"email": email, "password": password, "terms_version": LEGAL.terms, "privacy_version": LEGAL.privacy}
    return client.post("/api/auth/register", json={**body, **extra}, headers=headers)


def sign_in(client, email, password=PASSWORD):
    return client.post("/api/auth/sign-in", json={"email": email, "password": password})


# ---------------------------------------------------------- register / sign-in


def test_first_user_is_a_learner_then_sign_in_and_cookie_refresh():
    """Self sign-up never creates an Admin, even for the very first account (Req 5.2, 5.3)."""
    stack, c = new_auth()
    with c:
        r = register(c, "Admin@Example.com", role="admin")
        assert r.status_code == 202, r.text  # same answer as for an existing address (Req 5.5)
        assert r.json()["status"] == "check_email"
        assert stack.account("admin@example.com").role == "student"  # the requested role is ignored

        r = sign_in(c, "admin@example.com")
        assert r.status_code == 200, r.text
        tokens = r.json()
        assert tokens["token_type"] == "bearer" and tokens["expires_in"] == 15 * 60
        assert "refresh_token" not in tokens  # replaced: the refresh token is an HttpOnly cookie (Req 18.6)
        cookie = c.cookies.get(REFRESH_COOKIE)
        assert cookie

        # A refresh token in the JSON body (old API) is not accepted, nor is an access token as cookie.
        c.cookies.clear()
        assert c.post("/api/auth/refresh", json={"refresh_token": cookie}).status_code == 401
        bad = c.post("/api/auth/refresh", headers={"Cookie": f"{REFRESH_COOKIE}={tokens['access_token']}"})
        assert bad.status_code == 401
        r = c.post("/api/auth/refresh", headers={"Cookie": f"{REFRESH_COOKIE}={cookie}"})
        assert r.status_code == 200, r.text
        assert r.json()["access_token"]

        assert sign_in(c, "admin@example.com", "wrong password!").status_code == 401
        assert sign_in(c, "nobody@example.com").status_code == 401


def test_registration_is_public_and_always_assigns_the_learner_role(env):
    stack, c = new_auth()
    with c:
        assert register(c, "first@example.com").status_code == 202
        # No token needed after the first account either, and no caller can pick a role.
        assert register(c, "x@example.com").status_code == 202
        r = register(c, "lect@example.com", headers=env.auth(env.add_user("a@example.com", "admin"), "admin"),
                     role="lecturer")
        assert r.status_code == 202
        short = register(c, "short@example.com", password="short")
        assert short.status_code == 422
        assert {"name": "password", "rule": "password_policy"} in short.json()["fields"]
    assert sorted(a.role for a in stack.accounts.accounts.values()) == ["student", "student", "student"]


def test_expired_tampered_and_foreign_tokens_rejected(env):
    uid = env.add_user("lect@example.com", "lecturer")
    c = env.client
    assert c.get("/api/auth/me", headers=env.auth(uid)).status_code == 200

    past = TokenService(SECRET, clock=lambda: datetime.now(UTC) - timedelta(hours=1))
    expired = past.issue(uid, "lecturer", "access")
    r = c.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"})
    # Error envelope (Req 19.4) instead of FastAPI's {"detail": ...}.
    assert r.status_code == 401 and r.json()["error"] == "authentication_required"
    assert "expired" in r.json()["message"] and "detail" not in r.json()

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


def test_sign_in_is_rate_limited_per_ip():
    """Per-IP limit per 60 s on the shared rate limiter (Req 17.7), checked before credentials."""
    stack, c = new_auth(AuthRateLimits(endpoint_per_minute=3, mail_per_hour=20))
    stack.add_account("a@example.com", "student")
    with c:
        for _ in range(3):
            assert sign_in(c, "a@example.com", "wrong password!").status_code == 401
        r = sign_in(c, "a@example.com")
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
    # The course list is a studio page now (Authors/Admins, Req 7.9); Learners used to see it.
    r = c.get("/api/courses", headers=env.auth(student, "student"))
    assert r.status_code == 403 and r.json() == {"error": "forbidden"}
    assert c.get("/api/courses", headers=env.auth(lecturer)).status_code == 200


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
    assert r.status_code == 403 and r.json()["error"] == "forbidden"  # error envelope (Req 19.4)
    assert "no signed consent" in r.json()["message"]


def test_slug_validation_rejects_traversal():
    from fastapi import HTTPException

    for bad in ["..", "../etc", "a/b", "a\\b", "A", "a--b", "-a", "a-", "a.b", "", "%2e%2e"]:
        with pytest.raises(HTTPException):
            safe_slug(bad)
    assert safe_slug("docker-fundamentals") == "docker-fundamentals"
