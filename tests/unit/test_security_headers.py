"""SecurityHeadersMiddleware (Req 16.1, 19.1). Offline: tiny FastAPI app + TestClient."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from ddi_ai.security.headers import (
    CONTENT_SECURITY_POLICY,
    SECURITY_HEADERS,
    SecurityHeadersMiddleware,
    with_security_headers,
)

EXPECTED = dict(SECURITY_HEADERS)


def build_app(static_dir: Path) -> SecurityHeadersMiddleware:
    app = FastAPI()

    @app.get("/json")
    def json_route() -> dict[str, str]:
        return {"ok": "yes"}

    @app.post("/json")
    def json_post() -> dict[str, str]:
        return {"ok": "posted"}

    @app.get("/redirect")
    def redirect() -> RedirectResponse:
        return RedirectResponse("/json", status_code=307)

    @app.get("/forbidden")
    def forbidden() -> None:
        raise HTTPException(status_code=403, detail="nope")

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("unhandled")

    @app.get("/stream")
    def stream() -> StreamingResponse:
        def chunks():
            yield b"one,"
            yield b"two"

        return StreamingResponse(chunks(), media_type="text/plain")

    @app.get("/own-headers")
    def own_headers() -> PlainTextResponse:
        return PlainTextResponse(
            "x",
            headers={
                "Referrer-Policy": "no-referrer",
                "x-content-type-options": "sniff-me",
                "Content-Security-Policy": "default-src *",
                "Cache-Control": "no-store",
            },
        )

    @app.get("/teapot")
    def teapot() -> JSONResponse:
        return JSONResponse({"error": "teapot"}, status_code=418)

    app.mount("/assets", StaticFiles(directory=static_dir), name="assets")
    # Wrapped outside ServerErrorMiddleware so unhandled 500s pass through it too.
    return SecurityHeadersMiddleware(app)


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    (tmp_path / "app.js").write_text("console.log('hi');", encoding="utf-8")
    return TestClient(build_app(tmp_path), raise_server_exceptions=False)


def assert_security_headers(response) -> None:
    for name, value in EXPECTED.items():
        assert response.headers.get_list(name) == [value], name


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/json", 200),
        ("POST", "/json", 200),
        ("GET", "/redirect", 307),
        ("GET", "/forbidden", 403),
        ("GET", "/missing", 404),
        ("DELETE", "/json", 405),
        ("GET", "/teapot", 418),
        ("GET", "/boom", 500),
        ("GET", "/stream", 200),
        ("GET", "/assets/app.js", 200),
        ("GET", "/assets/missing.js", 404),
    ],
)
def test_headers_on_every_response(client: TestClient, method: str, path: str, status: int) -> None:
    response = client.request(method, path, follow_redirects=False)
    assert response.status_code == status
    assert_security_headers(response)


def test_streaming_body_is_untouched(client: TestClient) -> None:
    response = client.get("/stream")
    assert response.text == "one,two"
    assert_security_headers(response)


def test_route_values_are_replaced_without_duplicates(client: TestClient) -> None:
    response = client.get("/own-headers")
    assert_security_headers(response)
    assert response.headers["Cache-Control"] == "no-store"  # unmanaged headers are kept


def test_hsts_on_https(tmp_path: Path) -> None:
    https = TestClient(build_app(tmp_path), base_url="https://testserver")
    response = https.get("/json")
    assert response.headers["Strict-Transport-Security"] == "max-age=31536000; includeSubDomains"


def test_csp_meets_requirement_19_1() -> None:
    directives = {d.split()[0]: d.split()[1:] for d in (p.strip() for p in CONTENT_SECURITY_POLICY.split(";")) if d}
    assert directives["script-src"] == ["'self'"]
    assert "'unsafe-inline'" not in CONTENT_SECURITY_POLICY
    assert "'unsafe-eval'" not in CONTENT_SECURITY_POLICY
    assert directives["object-src"] == ["'none'"]
    assert directives["base-uri"] == ["'self'"]
    assert directives["frame-ancestors"] == ["'none'"]
    assert EXPECTED["Permissions-Policy"] == "microphone=(self), camera=(), geolocation=()"
    assert EXPECTED["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert EXPECTED["X-Content-Type-Options"] == "nosniff"


def test_raw_app_failing_before_start_gets_500_with_headers() -> None:
    async def broken(scope, receive, send):
        raise RuntimeError("before start")

    response = TestClient(SecurityHeadersMiddleware(broken), raise_server_exceptions=False).get("/")
    assert response.status_code == 500
    assert response.json() == {"error": "internal_error"}
    assert_security_headers(response)


def test_exception_still_propagates() -> None:
    async def broken(scope, receive, send):
        raise RuntimeError("before start")

    with pytest.raises(RuntimeError, match="before start"):
        TestClient(SecurityHeadersMiddleware(broken)).get("/")


def test_lifespan_passes_through(tmp_path: Path) -> None:
    with TestClient(build_app(tmp_path)) as lifespan_client:
        assert lifespan_client.get("/json").status_code == 200


def test_with_security_headers_drops_case_insensitive_duplicates() -> None:
    raw = [(b"Referrer-Policy", b"no-referrer"), (b"content-type", b"text/plain")]
    out = with_security_headers(raw)
    names = [k for k, _ in out]
    assert names.count(b"referrer-policy") == 1
    assert b"Referrer-Policy" not in names
    assert (b"content-type", b"text/plain") in out
