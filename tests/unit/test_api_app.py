"""Production entrypoint edge layer (ddi_ai.api.app, tasks 35.1 / 35.4)."""

from __future__ import annotations

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")
pytest.importorskip("argon2", reason="argon2-cffi (requirements.txt) is required for API auth")

from fastapi.testclient import TestClient  # noqa: E402

from ddi_ai.access.registry import check_route_policies  # noqa: E402
from ddi_ai.api.app import build_app, hash_api_key, parse_api_key_hashes  # noqa: E402
from ddi_ai.api.auth import InMemoryUserStore  # noqa: E402
from ddi_ai.api.deps import get_user_store  # noqa: E402
from ddi_ai.api.main import DOCS_CONTENT_SECURITY_POLICY, secure_asgi  # noqa: E402
from ddi_ai.security.headers import CONTENT_SECURITY_POLICY  # noqa: E402
from tests.unit.api_helpers import make_config  # noqa: E402

GOOD_KEY = "test-api-key-0123456789"


def _boom() -> None:
    raise RuntimeError("db unreachable at secret-host:5432")


def app_for(*, checks=None, **kwargs):
    app = build_app(
        make_config(),
        environ={},
        readiness_checks=checks if checks is not None else [("fake", lambda: "ok")],
        **kwargs,
    )
    users = InMemoryUserStore()
    app.dependency_overrides[get_user_store] = lambda: users
    return app


def client(*, base_url: str = "http://testserver", checks=None, **kwargs) -> TestClient:
    # Served like ddi_ai.api.app:app: the security headers wrap the whole app.
    return TestClient(secure_asgi(app_for(checks=checks, **kwargs)), base_url=base_url)


def test_health_ok() -> None:
    response = client().get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_reports_failures_without_leaking_details() -> None:
    ok = client().get("/ready")
    assert ok.status_code == 200 and ok.json()["checks"] == {"fake": "ok"}

    bad = client(checks=[("fake", lambda: "ok"), ("postgres", _boom)]).get("/ready")
    assert bad.status_code == 503
    assert bad.json() == {"status": "not_ready", "checks": {"fake": "ok", "postgres": "fail"}}
    assert "secret-host" not in bad.text


def test_security_headers_on_every_response() -> None:
    # Req 19.1: the platform headers on success, router 404 and Access_Gate 401 alike.
    c = client()
    for response in (c.get("/health"), c.get("/nope"), c.get("/api/voices")):
        assert response.headers["Content-Security-Policy"] == CONTENT_SECURITY_POLICY
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
        assert response.headers["Permissions-Policy"] == "microphone=(self), camera=(), geolocation=()"
        # Browsers ignore HSTS over plain HTTP, so it is sent on every response.
        assert response.headers["Strict-Transport-Security"].startswith("max-age=31536000")

    https = client(base_url="https://testserver").get("/health")
    assert https.headers["Strict-Transport-Security"] == "max-age=31536000; includeSubDomains"


def test_docs_get_a_relaxed_csp_outside_prod_only_on_docs_paths() -> None:
    c = client()
    docs = c.get("/docs")
    assert docs.status_code == 200
    assert docs.headers["Content-Security-Policy"] == DOCS_CONTENT_SECURITY_POLICY
    assert c.get("/api/health").headers["Content-Security-Policy"] == CONTENT_SECURITY_POLICY


def test_every_route_declares_an_access_policy() -> None:
    assert check_route_policies(app_for()) == []


def test_request_id_generated_and_safe_incoming_id_echoed() -> None:
    c = client()
    generated = c.get("/health").headers["X-Request-ID"]
    assert len(generated) == 32
    assert c.get("/health", headers={"X-Request-ID": "abc-123"}).headers["X-Request-ID"] == "abc-123"
    # Unsafe ids (header injection, oversized) are replaced, not echoed.
    replaced = c.get("/health", headers={"X-Request-ID": "x" * 200}).headers["X-Request-ID"]
    assert replaced != "x" * 200


def test_rate_limit_returns_429_with_retry_after() -> None:
    c = client(rate_limit_per_minute=3)
    statuses = [c.get("/nope").status_code for _ in range(4)]
    assert statuses[:3] == [404, 404, 404]
    assert statuses[3] == 429
    limited = c.get("/nope")
    assert limited.json()["error"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) >= 1
    # Probes stay reachable while the client is limited.
    assert c.get("/health").status_code == 200


def test_invalid_api_key_401_and_valid_key_passes() -> None:
    c = client(api_key_hashes=[hash_api_key(GOOD_KEY)])
    bad = c.get("/api/health", headers={"X-API-Key": "wrong"})
    assert bad.status_code == 401
    assert bad.json()["error"] == "invalid_api_key"
    assert bad.headers["X-Request-ID"]
    assert c.get("/api/health", headers={"X-API-Key": GOOD_KEY}).status_code == 200
    assert c.get("/api/health").status_code == 200  # key optional by default


def test_api_key_required_mode() -> None:
    c = client(api_key_hashes=[hash_api_key(GOOD_KEY)], api_key_required=True)
    assert c.get("/api/voices").status_code == 401
    assert c.get("/api/voices").json()["error"] == "missing_credentials"
    # A valid key passes the edge; the Access_Gate still demands a signed-in caller.
    routed = c.get("/api/voices", headers={"X-API-Key": GOOD_KEY})
    assert routed.status_code == 401 and routed.json() == {"error": "authentication_required"}


def test_parse_api_key_hashes_drops_malformed() -> None:
    digest = hash_api_key(GOOD_KEY)
    assert parse_api_key_hashes(f" {digest.upper()} , not-a-hash,,") == [digest]


def test_metrics_endpoint_when_prometheus_installed() -> None:
    pytest.importorskip("prometheus_client")
    c = client()
    c.get("/health")
    body = c.get("/metrics")
    assert body.status_code == 200
    assert 'http_requests_total{method="GET",route="/health",status="200"}' in body.text
