"""Exact-origin CORS and Session-bound CSRF middleware (Req 19.2, 19.3, 22.4).

Offline: tiny FastAPI apps wrapped by the pure ASGI middleware + TestClient.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from ddi_ai.security.csrf import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    CSRFMiddleware,
    clear_csrf_cookie_header,
    csrf_cookie_header,
    csrf_token_for,
    verify_csrf_token,
)
from ddi_ai.security.origins import (
    CORSMiddleware,
    OriginAllowlist,
    allowlist_from_config,
    origin_of_url,
    parse_origin,
)

APP_ORIGIN = "https://app.example.com"
DEV_ORIGIN = "http://localhost:5173"
ALLOWLIST = [APP_ORIGIN, DEV_ORIGIN]
KEY = "test-csrf-key-0123456789abcdef-0123456789"
SESSIONS = {"rt-alice": "sid-alice", "rt-bob": "sid-bob"}

MISMATCHED_ORIGINS = [
    "http://app.example.com",  # scheme
    "https://app.example.com:8443",  # port
    "http://localhost:5174",  # port
    "https://evil.app.example.com",  # subdomain
    "https://app.example.com.evil.test",  # suffix
    "https://example.com",  # parent domain
    "https://app.example.com/",  # not a serialised origin
    "null",
    "*",
]


def aca_headers(response) -> dict[str, str]:
    return {k: v for k, v in response.headers.items() if k.lower().startswith("access-control-")}


# ------------------------------------------------------------------ origins


def test_parse_origin_fills_default_ports_and_lowercases_host() -> None:
    assert parse_origin("https://App.Example.com") == ("https", "app.example.com", 443)
    assert parse_origin("https://app.example.com:443") == ("https", "app.example.com", 443)
    assert parse_origin("http://localhost:5173") == ("http", "localhost", 5173)


@pytest.mark.parametrize(
    "value",
    ["", "null", "*", "https://*.example.com", "ftp://example.com", "https://a.com/path",
     "https://user@a.com", "https://a.com:99999", "https://a.com\r\nX: y", None, 42],
)
def test_parse_origin_rejects_non_origins(value: object) -> None:
    assert parse_origin(value) is None


def test_origin_of_url_ignores_path_for_referer() -> None:
    assert origin_of_url("https://app.example.com/courses/1?x=2#t") == ("https", "app.example.com", 443)
    assert origin_of_url("not a url") is None


@pytest.mark.parametrize("entries", [["*"], ["https://*.example.com"], ["https://a.com/path"], ["a.com"]])
def test_allowlist_refuses_wildcards_and_non_origins(entries: list[str]) -> None:
    with pytest.raises(ValueError):
        OriginAllowlist(entries)


def test_allowlist_exact_matching() -> None:
    allow = OriginAllowlist(ALLOWLIST)
    assert allow.allows(APP_ORIGIN)
    assert allow.allows("https://app.example.com:443")
    for origin in MISMATCHED_ORIGINS:
        assert not allow.allows(origin), origin


def test_allowlist_from_config_unset_means_empty() -> None:
    assert len(allowlist_from_config(SimpleNamespace(security=SimpleNamespace(cors_origins=None)))) == 0
    assert allowlist_from_config(SimpleNamespace(security=SimpleNamespace(cors_origins=ALLOWLIST))).allows(DEV_ORIGIN)


# --------------------------------------------------------------------- CORS


def cors_client() -> TestClient:
    app = FastAPI()

    @app.get("/api/x")
    def x() -> dict[str, str]:
        return {"ok": "yes"}

    @app.get("/api/leaky")
    def leaky() -> JSONResponse:
        # A downstream component trying to open CORS up must not get through.
        return JSONResponse(
            {"ok": "yes"},
            headers={"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Credentials": "true"},
        )

    return TestClient(CORSMiddleware(app, ALLOWLIST))


@pytest.mark.parametrize("origin", [APP_ORIGIN, DEV_ORIGIN])
def test_cors_allowed_origin_is_echoed_with_credentials(origin: str) -> None:
    response = cors_client().get("/api/x", headers={"Origin": origin})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers["access-control-allow-credentials"] == "true"
    assert "Origin" in response.headers["vary"]


@pytest.mark.parametrize("origin", MISMATCHED_ORIGINS)
def test_cors_other_origins_get_no_allow_headers(origin: str) -> None:
    response = cors_client().get("/api/x", headers={"Origin": origin})
    assert response.status_code == 200
    assert aca_headers(response) == {}
    assert "Origin" in response.headers["vary"]


def test_cors_no_origin_passes_through_without_allow_headers() -> None:
    response = cors_client().get("/api/x")
    assert response.status_code == 200
    assert aca_headers(response) == {}


def test_cors_downstream_wildcard_is_stripped_or_replaced() -> None:
    client = cors_client()
    denied = client.get("/api/leaky", headers={"Origin": "https://evil.test"})
    assert aca_headers(denied) == {}
    allowed = client.get("/api/leaky", headers={"Origin": APP_ORIGIN})
    assert allowed.headers["access-control-allow-origin"] == APP_ORIGIN
    assert allowed.headers.get_list("access-control-allow-origin") == [APP_ORIGIN]


def test_cors_preflight_allowed() -> None:
    response = cors_client().options(
        "/api/x",
        headers={"Origin": APP_ORIGIN, "Access-Control-Request-Method": "POST",
                 "Access-Control-Request-Headers": "x-csrf-token"},
    )
    assert response.status_code == 204
    assert response.headers["access-control-allow-origin"] == APP_ORIGIN
    assert response.headers["access-control-allow-credentials"] == "true"
    assert "POST" in response.headers["access-control-allow-methods"]
    assert "X-CSRF-Token" in response.headers["access-control-allow-headers"]
    assert response.headers["access-control-allow-origin"] != "*"


def test_cors_preflight_denied_has_no_allow_headers() -> None:
    response = cors_client().options(
        "/api/x", headers={"Origin": "https://evil.test", "Access-Control-Request-Method": "POST"}
    )
    assert response.status_code == 403
    assert response.json()["error"] == "forbidden"
    assert aca_headers(response) == {}


# --------------------------------------------------------------------- CSRF


def csrf_setup(resolver=SESSIONS.get) -> tuple[TestClient, dict[str, int]]:
    state = {"writes": 0}
    app = FastAPI()

    @app.api_route("/api/thing", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def thing() -> dict[str, int]:
        state["writes"] += 1
        return {"writes": state["writes"]}

    @app.post("/api/billing/webhook")
    def webhook() -> dict[str, str]:
        state["writes"] += 1
        return {"received": "yes"}

    wrapped = CSRFMiddleware(app, key=KEY, allowlist=ALLOWLIST, resolve_session_id=resolver)
    return TestClient(wrapped), state


def cookie(rt: str | None = "rt-alice", csrf: str | None = None) -> str:
    parts = []
    if rt is not None:
        parts.append(f"{SESSION_COOKIE}={rt}")
    if csrf is not None:
        parts.append(f"{CSRF_COOKIE}={csrf}")
    return "; ".join(parts)


ALICE = csrf_token_for("sid-alice", KEY)
BOB = csrf_token_for("sid-bob", KEY)


def assert_rejected(response, state: dict[str, int]) -> None:
    assert response.status_code == 403
    assert response.json()["error"] == "csrf_failed"
    assert state["writes"] == 0


def test_token_is_bound_to_session() -> None:
    assert ALICE != BOB
    assert verify_csrf_token(ALICE, "sid-alice", KEY)
    assert not verify_csrf_token(ALICE, "sid-bob", KEY)
    assert not verify_csrf_token(ALICE, "sid-alice", KEY + "x")
    assert not verify_csrf_token("", "sid-alice", KEY)
    assert not verify_csrf_token(ALICE, None, KEY)


def test_short_key_is_refused() -> None:
    with pytest.raises(ValueError):
        csrf_token_for("sid", "short")


def test_csrf_cookie_attributes() -> None:
    header = csrf_cookie_header(ALICE)
    assert header.startswith(f"{CSRF_COOKIE}={ALICE};")
    attrs = {a.strip().lower() for a in header.split(";")[1:]}
    assert {"path=/", "secure", "samesite=strict"} <= attrs
    assert not any(a.startswith("domain") for a in attrs)
    assert "httponly" not in attrs  # the SPA must read it into X-CSRF-Token
    assert "max-age=0" in clear_csrf_cookie_header().lower()


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_cookie_request_without_token_or_origin_is_rejected(method: str) -> None:
    client, state = csrf_setup()
    response = client.request(method, "/api/thing", headers={"Cookie": cookie()})
    assert_rejected(response, state)


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_valid_double_submit_token_is_accepted(method: str) -> None:
    client, state = csrf_setup()
    response = client.request(
        method, "/api/thing", headers={"Cookie": cookie(csrf=ALICE), "X-CSRF-Token": ALICE}
    )
    assert response.status_code == 200
    assert state["writes"] == 1


def test_token_for_another_session_is_rejected() -> None:
    client, state = csrf_setup()
    response = client.post("/api/thing", headers={"Cookie": cookie(csrf=BOB), "X-CSRF-Token": BOB})
    assert_rejected(response, state)


def test_header_must_match_cookie() -> None:
    client, state = csrf_setup()
    assert_rejected(client.post("/api/thing", headers={"Cookie": cookie(), "X-CSRF-Token": ALICE}), state)
    assert_rejected(
        client.post("/api/thing", headers={"Cookie": cookie(csrf=ALICE), "X-CSRF-Token": ALICE + "x"}), state
    )


def test_unknown_session_fails_token_check() -> None:
    client, state = csrf_setup()
    response = client.post(
        "/api/thing", headers={"Cookie": cookie(rt="rt-unknown", csrf=ALICE), "X-CSRF-Token": ALICE}
    )
    assert_rejected(response, state)


def test_async_resolver_is_supported() -> None:
    async def resolve(value: str) -> str | None:
        return SESSIONS.get(value)

    client, state = csrf_setup(resolve)
    response = client.post("/api/thing", headers={"Cookie": cookie(csrf=ALICE), "X-CSRF-Token": ALICE})
    assert response.status_code == 200
    assert state["writes"] == 1


def test_resolver_error_fails_closed() -> None:
    def broken(value: str) -> str:
        raise RuntimeError("db down")

    client, state = csrf_setup(broken)
    response = client.post("/api/thing", headers={"Cookie": cookie(csrf=ALICE), "X-CSRF-Token": ALICE})
    assert_rejected(response, state)


@pytest.mark.parametrize("origin", [APP_ORIGIN, DEV_ORIGIN, "https://app.example.com:443"])
def test_allowlisted_origin_is_accepted_without_token(origin: str) -> None:
    client, state = csrf_setup()
    response = client.post("/api/thing", headers={"Cookie": cookie(), "Origin": origin})
    assert response.status_code == 200
    assert state["writes"] == 1


@pytest.mark.parametrize("origin", MISMATCHED_ORIGINS)
def test_other_origin_without_token_is_rejected(origin: str) -> None:
    client, state = csrf_setup()
    assert_rejected(client.post("/api/thing", headers={"Cookie": cookie(), "Origin": origin}), state)


def test_referer_used_only_when_origin_absent() -> None:
    client, state = csrf_setup()
    ok = client.post("/api/thing", headers={"Cookie": cookie(), "Referer": f"{APP_ORIGIN}/courses/1"})
    assert ok.status_code == 200
    assert state["writes"] == 1

    client, state = csrf_setup()
    bad_referer = client.post("/api/thing", headers={"Cookie": cookie(), "Referer": "https://evil.test/x"})
    assert_rejected(bad_referer, state)

    # Origin present (even 'null') decides on its own; a good Referer does not rescue it.
    client, state = csrf_setup()
    null_origin = client.post(
        "/api/thing", headers={"Cookie": cookie(), "Origin": "null", "Referer": f"{APP_ORIGIN}/x"}
    )
    assert_rejected(null_origin, state)


def test_safe_methods_and_cookieless_requests_are_not_checked() -> None:
    client, state = csrf_setup()
    assert client.get("/api/thing", headers={"Cookie": cookie()}).status_code == 200
    # Bearer-only client: no ambient Session cookie, nothing to forge.
    assert client.post("/api/thing", headers={"Authorization": "Bearer abc"}).status_code == 200
    assert state["writes"] == 2


def test_webhook_route_is_exempt() -> None:
    client, state = csrf_setup()
    response = client.post(
        "/api/billing/webhook", headers={"Cookie": cookie(), "Origin": "https://evil.test"}
    )
    assert response.status_code == 200
    assert state["writes"] == 1
