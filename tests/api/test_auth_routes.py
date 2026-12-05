"""Auth, MFA and Session API routes (task 7.16): example tests over the in-memory Auth_Service stack.

The app is built in the test (``tests/api/auth_stack.py``): the auth and me
routers, the error envelope, the Access_Gate and real in-memory stores. The
client talks HTTPS so the ``Secure`` refresh cookie behaves as in a browser.

Requirements: 5.1, 5.9, 6.5, 6.6, 17.7, 18.2, 18.6-18.9, 18.11.
"""

from __future__ import annotations

import uuid

import pytest

pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required")
pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required")
pytest.importorskip("pyotp", reason="pyotp (requirements.txt) is required")

from fastapi.testclient import TestClient  # noqa: E402

from luim.accounts.service import REGISTER_ACCEPTED  # noqa: E402
from luim.api.routers.auth import REFRESH_COOKIE, AuthRateLimits, address_limit_key  # noqa: E402
from luim.security.csrf import CSRF_COOKIE  # noqa: E402
from tests.api.auth_stack import INDEX_KEY, LEGAL, PASSWORD, AuthStack, build_auth_app, build_auth_stack  # noqa: E402

BASE_URL = "https://testserver"
LEGAL_BODY = {"terms_version": LEGAL.terms, "privacy_version": LEGAL.privacy}
EMAIL = "ada@example.com"
WRONG_PASSWORD = "not the right passphrase"


# ------------------------------------------------------------------ helpers


@pytest.fixture
def stack() -> AuthStack:
    return build_auth_stack()


@pytest.fixture
def client(stack: AuthStack):
    with TestClient(build_auth_app(stack), base_url=BASE_URL) as c:
        yield c


def sign_in(client: TestClient, email: str = EMAIL, password: str = PASSWORD):
    return client.post("/api/auth/sign-in", json={"email": email, "password": password})


def refresh(client: TestClient, token: str | None):
    """POST /refresh presenting exactly ``token`` (or no cookie at all)."""
    client.cookies.clear()
    headers = {"Cookie": f"{REFRESH_COOKIE}={token}"} if token is not None else {}
    return client.post("/api/auth/refresh", headers=headers)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def cookie_headers(response, name: str) -> list[str]:
    return [h for h in response.headers.get_list("set-cookie") if h.startswith(f"{name}=")]


def only_cookie(response, name: str) -> str:
    found = cookie_headers(response, name)
    assert len(found) == 1, f"expected one {name} Set-Cookie, got {found}"
    return found[0]


def cookie_value(header: str) -> str:
    return header.split(";", 1)[0].split("=", 1)[1].strip('"')


def cookie_attrs(header: str) -> dict[str, str]:
    """Lower-cased attribute names -> lower-cased values (``""`` for flags)."""
    attrs: dict[str, str] = {}
    for part in header.split(";")[1:]:
        key, _, value = part.strip().partition("=")
        attrs[key.lower()] = value.strip().lower()
    return attrs


def is_cleared(header: str) -> bool:
    return cookie_attrs(header).get("max-age") == "0" and cookie_value(header) == ""


# ------------------------------------------------------------------ registration


def test_register_answers_the_same_202_for_new_and_existing_addresses(client: TestClient, stack: AuthStack) -> None:
    body = {"email": "new@example.com", "password": PASSWORD, **LEGAL_BODY}
    first = client.post("/api/auth/register", json={**body, "role": "admin"})  # role key stripped, ignored
    second = client.post("/api/auth/register", json={**body, "password": "a different passphrase"})

    assert first.status_code == second.status_code == 202
    assert first.json() == second.json() == {"status": "check_email", "message": REGISTER_ACCEPTED.message}
    assert not first.headers.get_list("set-cookie") and not second.headers.get_list("set-cookie")
    assert len(stack.accounts.accounts) == 1
    assert stack.account("new@example.com").role == "student"

    # StrictModel: other unknown fields are a 422 in the shared envelope.
    r = client.post("/api/auth/register", json={**body, "is_admin": True})
    assert r.status_code == 422 and r.json()["error"] == "invalid_input"


# ------------------------------------------------------------------ sign-in cookie


def test_sign_in_sets_the_refresh_cookie_and_returns_only_the_access_token(client: TestClient, stack: AuthStack) -> None:
    stack.add_account(EMAIL, "student")
    r = sign_in(client)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "signed_in" and body["token_type"] == "bearer" and body["access_token"]
    assert "refresh_token" not in body
    assert r.headers["cache-control"] == "no-store"

    header = only_cookie(r, REFRESH_COOKIE)
    attrs = cookie_attrs(header)
    assert "httponly" in attrs and "secure" in attrs
    assert attrs["samesite"] == "strict" and attrs["path"] == "/" and "domain" not in attrs
    token = cookie_value(header)
    assert token and token not in r.text  # the refresh token never travels in a body (Req 18.6)
    assert cookie_headers(r, CSRF_COOKIE)  # Session-bound CSRF cookie next to it

    bad = sign_in(client, password=WRONG_PASSWORD)
    assert bad.status_code == 401 and bad.json()["error"] == "invalid_credentials"
    assert not cookie_headers(bad, REFRESH_COOKIE)


def test_native_sign_in_and_refresh_return_rotating_tokens_without_cookies(client: TestClient, stack: AuthStack) -> None:
    stack.add_account(EMAIL, "student")
    signed = client.post("/api/auth/native/sign-in", json={"email": EMAIL, "password": PASSWORD})
    assert signed.status_code == 200, signed.text
    body = signed.json()
    assert body["access_token"] and body["refresh_token"] and body["refresh_expires_at"]
    assert not signed.headers.get_list("set-cookie")

    first_refresh = body["refresh_token"]
    rotated = client.post("/api/auth/native/refresh", json={"refresh_token": first_refresh})
    assert rotated.status_code == 200, rotated.text
    second_refresh = rotated.json()["refresh_token"]
    assert second_refresh != first_refresh
    assert not rotated.headers.get_list("set-cookie")

    reused = client.post("/api/auth/native/refresh", json={"refresh_token": first_refresh})
    assert reused.status_code == 401 and reused.json()["error"] == "signin_required"


# ------------------------------------------------------------------ refresh


def test_refresh_rotates_the_cookie_and_clears_it_on_failure(client: TestClient, stack: AuthStack) -> None:
    stack.add_account(EMAIL, "student")
    first = cookie_value(only_cookie(sign_in(client), REFRESH_COOKIE))

    rotated = refresh(client, first)
    assert rotated.status_code == 200, rotated.text
    second = cookie_value(only_cookie(rotated, REFRESH_COOKIE))
    assert second and second != first
    assert rotated.json()["access_token"] and second not in rotated.text

    # Presenting the used token again: 401 signin_required and both cookies cleared (Req 18.3, 18.11).
    reused = refresh(client, first)
    assert reused.status_code == 401 and reused.json()["error"] == "signin_required"
    assert is_cleared(only_cookie(reused, REFRESH_COOKIE))
    assert cookie_attrs(only_cookie(reused, CSRF_COOKIE)).get("max-age") == "0"
    # Reuse revoked the whole family, so the newest token is dead too.
    assert refresh(client, second).status_code == 401

    for token in (None, "not-a-real-token"):
        r = refresh(client, token)
        assert r.status_code == 401 and r.json()["error"] == "signin_required"
        assert is_cleared(only_cookie(r, REFRESH_COOKIE))


# ------------------------------------------------------------------ rate limits


def test_sign_in_rate_limit_is_429_with_retry_after(stack: AuthStack) -> None:
    stack.add_account(EMAIL, "student")
    app = build_auth_app(stack, limits=AuthRateLimits(endpoint_per_minute=2, mail_per_hour=20))
    with TestClient(app, base_url=BASE_URL) as client:
        for _ in range(2):
            assert sign_in(client, password=WRONG_PASSWORD).status_code == 401
        limited = sign_in(client)  # right password: the limit is checked before credentials
        assert limited.status_code == 429
        retry = int(limited.headers["Retry-After"])
        assert 1 <= retry <= 60
        assert limited.json()["retry_after_s"] == retry
        assert not cookie_headers(limited, REFRESH_COOKIE)

        stack.clock.advance(61)  # the 60 s window has passed
        assert sign_in(client).status_code == 200


def test_per_address_mail_limit_still_answers_202_and_sends_nothing(stack: AuthStack) -> None:
    other = "grace@example.com"
    stack.add_account(EMAIL, "student")
    stack.add_account(other, "student")
    app = build_auth_app(stack, limits=AuthRateLimits(endpoint_per_minute=100, mail_per_hour=2))
    # Exhaust this address's hourly reset budget (as if requested from other IPs).
    key = address_limit_key("reset", EMAIL, INDEX_KEY)
    for _ in range(2):
        assert stack.limiter.hit(key, 2, 3600) is None

    with TestClient(app, base_url=BASE_URL) as client:
        limited = client.post("/api/auth/password-reset", json={"email": EMAIL})
        allowed = client.post("/api/auth/password-reset", json={"email": other})

    assert limited.status_code == allowed.status_code == 202
    assert limited.json() == allowed.json()
    assert stack.mailer.to(EMAIL) == []  # silently dropped: existence is not disclosed
    assert len(stack.mailer.to(other)) == 1


# ------------------------------------------------------------------ /api/me/sessions


def test_me_sessions_lists_own_sessions_and_foreign_delete_is_404(client: TestClient, stack: AuthStack) -> None:
    stack.add_account(EMAIL, "student")
    stack.add_account("bob@example.com", "student")
    mine = sign_in(client).json()["access_token"]
    sign_in(client)  # a second Session for the same user
    theirs = sign_in(client, "bob@example.com").json()["access_token"]
    client.cookies.clear()

    assert client.get("/api/me/sessions").status_code == 401

    r = client.get("/api/me/sessions", headers=bearer(mine))
    assert r.status_code == 200, r.text
    sessions = r.json()["sessions"]
    assert len(sessions) == 2 and sum(s["current"] for s in sessions) == 1
    assert all(set(s) == {"id", "device", "approx_location", "created_at", "last_used_at", "current"} for s in sessions)

    bobs = client.get("/api/me/sessions", headers=bearer(theirs)).json()["sessions"]
    assert len(bobs) == 1
    foreign = client.delete(f"/api/me/sessions/{bobs[0]['id']}", headers=bearer(mine))
    missing = client.delete(f"/api/me/sessions/{uuid.uuid4()}", headers=bearer(mine))
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json() == {"error": "not_found"}
    assert foreign.content == missing.content
    # The other user's Session is unchanged.
    assert [s["id"] for s in client.get("/api/me/sessions", headers=bearer(theirs)).json()["sessions"]] == [
        bobs[0]["id"]
    ]

    other = next(s for s in sessions if not s["current"])
    current = next(s for s in sessions if s["current"])
    r = client.delete(f"/api/me/sessions/{other['id']}", headers=bearer(mine))
    assert r.status_code == 204
    assert not cookie_headers(r, REFRESH_COOKIE)  # not the current Session: cookies untouched
    left = client.get("/api/me/sessions", headers=bearer(mine)).json()["sessions"]
    assert [s["id"] for s in left] == [current["id"]]
