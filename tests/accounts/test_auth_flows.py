"""End-to-end auth flows over the HTTP routes (paid-access task 7.19).

Each test drives ``/api/auth/*`` through ``TestClient`` against the in-memory
Auth_Service stack (``tests/api/auth_stack.py``): real argon2, envelope, tokens,
MFA, lockout and mail jobs into a FakeMailer. Finer-grained service and route
behaviour lives in ``tests/accounts/test_auth_service.py`` and
``tests/api/test_auth_routes.py``; these are the user-visible journeys.

Requirements: 5.1, 5.3, 6.1, 6.4, 17.5, 17.6, 18.6.
"""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pyotp = pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.accounts.bootstrap import (  # noqa: E402
    ACTION_BOOTSTRAP_ADMIN,
    BootstrapRefused,
    InMemoryBootstrapStore,
    bootstrap_admin,
)
from ddi_ai.api.routers.auth import REFRESH_COOKIE  # noqa: E402
from tests.api.auth_stack import INDEX_KEY, LEGAL, PASSWORD, AuthStack, build_auth_app, build_auth_stack  # noqa: E402

BASE_URL = "https://testserver"
EMAIL = "ada@example.com"
NEW_PASSWORD = "a brand new passphrase"
LEGAL_BODY = {"terms_version": LEGAL.terms, "privacy_version": LEGAL.privacy}


@pytest.fixture
def stack() -> AuthStack:
    return build_auth_stack()


@pytest.fixture
def client(stack: AuthStack):
    with TestClient(build_auth_app(stack), base_url=BASE_URL) as c:
        yield c


def sign_in(client: TestClient, email: str = EMAIL, password: str = PASSWORD):
    return client.post("/api/auth/sign-in", json={"email": email, "password": password})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def totp_now(stack: AuthStack, secret: str) -> str:
    return pyotp.TOTP(secret).at(stack.clock.ts())


def enrol_mfa(client: TestClient, stack: AuthStack) -> tuple[str, list[str]]:
    """Sign in as a verified Learner, enrol and confirm TOTP; returns (secret, recovery codes)."""
    stack.add_account(EMAIL, "student")
    access = sign_in(client).json()["access_token"]
    begun = client.post("/api/auth/mfa/enrol", headers=bearer(access))
    assert begun.status_code == 200, begun.text
    secret = begun.json()["secret"]
    confirmed = client.post("/api/auth/mfa/enrol/confirm", json={"code": totp_now(stack, secret)}, headers=bearer(access))
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "mfa_enabled"
    stack.clock.advance(60)  # the next accepted code must be for a newer time step
    return secret, confirmed.json()["recovery_codes"]


def challenge_id(client: TestClient) -> str:
    r = sign_in(client)
    assert r.status_code == 200 and r.json()["status"] == "mfa_required", r.text
    assert not [h for h in r.headers.get_list("set-cookie") if h.startswith(f"{REFRESH_COOKIE}=")]
    return r.json()["challenge_id"]


# ------------------------------------------------------------------ sign-up and verification (Req 5.1, 6.1)


def test_sign_up_verify_then_sign_in(client: TestClient, stack: AuthStack) -> None:
    r = client.post("/api/auth/register", json={"email": EMAIL, "password": PASSWORD, **LEGAL_BODY})
    assert r.status_code == 202, r.text
    assert stack.account(EMAIL).email_verified_at is None

    token = stack.link_token("/verify", EMAIL)
    assert client.post("/api/auth/verify", json={"token": token}).status_code == 204
    assert stack.account(EMAIL).email_verified_at is not None
    assert client.post("/api/auth/verify", json={"token": token}).status_code == 400  # single use

    signed_in = sign_in(client)
    assert signed_in.status_code == 200, signed_in.text
    assert signed_in.json()["status"] == "signed_in" and signed_in.json()["access_token"]


def test_resend_verification_mails_a_new_working_link(client: TestClient, stack: AuthStack) -> None:
    client.post("/api/auth/register", json={"email": EMAIL, "password": PASSWORD, **LEGAL_BODY})
    assert len(stack.mailer.to(EMAIL)) == 1

    r = client.post("/api/auth/verify/resend", json={"email": EMAIL})
    assert r.status_code == 202, r.text
    assert len(stack.mailer.to(EMAIL)) == 2

    token = stack.link_token("/verify", EMAIL)  # from the resent mail
    assert client.post("/api/auth/verify", json={"token": token}).status_code == 204
    assert stack.account(EMAIL).email_verified_at is not None


# ------------------------------------------------------------------ password reset (Req 6.4)


def test_password_reset_replaces_the_old_password(client: TestClient, stack: AuthStack) -> None:
    stack.add_account(EMAIL, "student")
    assert client.post("/api/auth/password-reset", json={"email": EMAIL}).status_code == 202

    token = stack.link_token("/reset", EMAIL)
    done = client.post("/api/auth/password-reset/complete", json={"token": token, "password": NEW_PASSWORD})
    assert done.status_code == 204, done.text

    old = sign_in(client)
    assert old.status_code == 401 and old.json()["error"] == "invalid_credentials"
    assert sign_in(client, password=NEW_PASSWORD).status_code == 200


# ------------------------------------------------------------------ MFA (Req 17.5, 17.6)


def test_mfa_enrol_then_sign_in_needs_the_challenge(client: TestClient, stack: AuthStack) -> None:
    secret, codes = enrol_mfa(client, stack)
    assert len(codes) == 10

    cid = challenge_id(client)
    r = client.post("/api/auth/mfa/challenge", json={"challenge_id": cid, "code": totp_now(stack, secret)})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "signed_in" and r.json()["access_token"]
    assert [h for h in r.headers.get_list("set-cookie") if h.startswith(f"{REFRESH_COOKIE}=")]


def test_recovery_code_works_only_once(client: TestClient, stack: AuthStack) -> None:
    _, codes = enrol_mfa(client, stack)

    first = client.post("/api/auth/mfa/challenge", json={"challenge_id": challenge_id(client), "code": codes[0]})
    assert first.status_code == 200, first.text

    again = client.post("/api/auth/mfa/challenge", json={"challenge_id": challenge_id(client), "code": codes[0]})
    assert again.status_code == 401
    assert "access_token" not in again.json()


# ------------------------------------------------------------------ lockout notice (Req 17.6)


def test_lockout_sends_one_notice_and_refuses_the_right_password(client: TestClient, stack: AuthStack) -> None:
    stack.add_account(EMAIL, "student")
    threshold = stack.service.lockout.threshold

    for _ in range(threshold):
        assert sign_in(client, password="not the right passphrase").status_code == 401

    notices = [m for m in stack.mailer.to(EMAIL) if "locked" in m.subject.lower()]
    assert len(notices) == 1
    assert sign_in(client).status_code == 401  # locked: the correct password fails the same way


# ------------------------------------------------------------------ bootstrap Admin (Req 5.3)


def test_bootstrap_admin_creates_one_verified_admin(client: TestClient, stack: AuthStack) -> None:
    async def bootstrap(email: str):
        return await bootstrap_admin(
            email, PASSWORD, store=InMemoryBootstrapStore(stack.accounts), hasher=stack.service.hasher,
            envelope=stack.service.envelope, index_key=INDEX_KEY, clock=stack.clock,
        )

    result = asyncio.run(bootstrap("root@example.com"))
    account = stack.account("root@example.com")
    assert account.id == result.user_id and account.role == "admin" and account.email_verified_at is not None
    assert [r.target_id for r in stack.audit.records if r.action == ACTION_BOOTSTRAP_ADMIN] == [str(result.user_id)]

    with pytest.raises(BootstrapRefused) as refused:
        asyncio.run(bootstrap("second@example.com"))
    assert refused.value.code == "admin_exists"

    stack.mfa_ready("root@example.com")
    r = sign_in(client, "root@example.com")
    assert r.status_code == 200 and r.json()["status"] == "mfa_enrolment_required"  # Admin must enrol MFA


# ------------------------------------------------------------------ refresh cookie (Req 18.6)


def test_sign_in_refresh_cookie_is_a_host_prefixed_strict_cookie(client: TestClient, stack: AuthStack) -> None:
    stack.add_account(EMAIL, "student")
    r = sign_in(client)
    (header,) = [h for h in r.headers.get_list("set-cookie") if h.startswith(f"{REFRESH_COOKIE}=")]
    assert REFRESH_COOKIE.startswith("__Host-")

    attrs = {k.strip().lower(): v.strip().lower() for k, _, v in (p.partition("=") for p in header.split(";")[1:])}
    assert "httponly" in attrs and "secure" in attrs
    assert attrs["samesite"] == "strict" and attrs["path"] == "/" and "domain" not in attrs
