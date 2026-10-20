"""Strict validation and sanitised error envelope (Req 15.5, 19.4, 19.5, 19.7).

Offline: a tiny FastAPI app with ``install_error_handlers`` and
``BodySizeLimitMiddleware``, driven through ``TestClient``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import column

from ddi_ai.security.errors import (
    DEFAULT_MESSAGES,
    ApiError,
    InputValidationError,
    install_error_handlers,
    sanitise_message,
)
from ddi_ai.security.validation import (
    MB,
    BodySizeLimitMiddleware,
    ShortStr,
    SortParam,
    StrictModel,
    body_limits_from_config,
    bounded_float,
    bounded_int,
    bounded_list,
    bounded_str,
    make_sort_allowlist,
    resolve_sort,
)

SECRET = "correct-horse-battery-staple-42"

Email = bounded_str(254, min_length=3)
Tag = bounded_str(10)
Tags = bounded_list(Tag, max_items=3)
Ratio = bounded_float(ge=0.0, le=1.0)
Limit = bounded_int(ge=1, le=100)

SORT_ALLOWLIST = make_sort_allowlist({"created_at": column("created_at"), "title": column("title")})


class SignUp(StrictModel):
    email: Email
    display_name: ShortStr | None = None
    tags: Tags = []
    ratio: Ratio = 0.5


def build_app(*, debug: bool = False) -> FastAPI:
    app = FastAPI(debug=debug)
    install_error_handlers(app, secret_values=[SECRET])
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=1024, exempt_paths=(r"/upload",))

    @app.post("/signup")
    def signup(body: SignUp) -> dict:
        return {"ok": True}

    @app.get("/items")
    def items(limit: Limit = 10, sort: SortParam | None = None) -> dict:
        spec = resolve_sort(SORT_ALLOWLIST, sort, default="-created_at")
        return {"limit": limit, "order": str(spec.order_by())}

    @app.post("/echo")
    async def echo(request: Request) -> dict:
        return {"size": len(await request.body())}

    @app.post("/upload")
    async def upload(request: Request) -> dict:
        return {"size": len(await request.body())}

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError(
            f'File "/srv/app/ddi_ai/api/app.py", line 12: SELECT * FROM users WHERE pw=\'{SECRET}\''
        )

    @app.get("/http-leak")
    def http_leak() -> None:
        raise HTTPException(
            503,
            f"voice provider unavailable: config at C:\\Users\\me\\.env and /etc/ddi/secrets.yaml "
            f"key {SECRET} contact alice@example.com",
        )

    @app.get("/sql-leak")
    def sql_leak() -> None:
        raise HTTPException(409, "[SQL: INSERT INTO users (email) VALUES (%(email)s)]")

    @app.get("/paywall")
    def paywall() -> None:
        raise ApiError(402, "payment_required", "Choose a plan to watch this lesson.", plan="pro_monthly")

    @app.get("/limited")
    def limited() -> None:
        raise ApiError(429, retry_after_s=30)

    return app


@pytest.fixture
def client() -> TestClient:
    return TestClient(build_app(), raise_server_exceptions=False)


# ------------------------------------------------------------ schema / 422


def test_unknown_field_is_rejected_by_name(client: TestClient) -> None:
    response = client.post("/signup", json={"email": "a@b.co", "phone": "5550001"})
    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "invalid_input"
    assert body["message"]
    assert {"name": "phone", "rule": "extra_forbidden"} in body["fields"]
    assert "5550001" not in response.text  # submitted values are never echoed


def test_string_and_list_bounds(client: TestClient) -> None:
    response = client.post("/signup", json={"email": "a" * 300, "tags": ["x"] * 5})
    assert response.status_code == 422
    fields = response.json()["fields"]
    assert {"name": "email", "rule": "string_too_long"} in fields
    assert {"name": "tags", "rule": "too_long"} in fields


def test_missing_field_named(client: TestClient) -> None:
    response = client.post("/signup", json={})
    assert response.status_code == 422
    assert {"name": "email", "rule": "missing"} in response.json()["fields"]


def test_query_number_bounds(client: TestClient) -> None:
    response = client.get("/items", params={"limit": 500})
    assert response.status_code == 422
    assert response.json()["fields"] == [{"name": "limit", "rule": "less_than_equal"}]
    assert client.get("/items", params={"limit": 100}).status_code == 200


def test_valid_request_passes(client: TestClient) -> None:
    response = client.post("/signup", json={"email": "a@b.co", "tags": ["a", "b"], "ratio": 1.0})
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_openapi_has_bounds() -> None:
    schema = build_app().openapi()
    props = schema["components"]["schemas"]["SignUp"]["properties"]
    assert props["email"]["maxLength"] == 254
    assert props["tags"]["maxItems"] == 3
    assert props["tags"]["items"]["maxLength"] == 10
    assert props["ratio"]["minimum"] == 0.0
    assert props["ratio"]["maximum"] == 1.0
    params = {p["name"]: p for p in schema["paths"]["/items"]["get"]["parameters"]}
    assert params["limit"]["schema"]["minimum"] == 1
    assert params["limit"]["schema"]["maximum"] == 100


@pytest.mark.parametrize(
    "factory",
    [
        lambda: bounded_str(0),
        lambda: bounded_str(5, min_length=6),
        lambda: bounded_int(ge=5, le=1),
        lambda: bounded_float(ge=0.0, le=float("inf")),
        lambda: bounded_list(str, max_items=0),
    ],
)
def test_helpers_reject_bad_bounds(factory) -> None:
    with pytest.raises(ValueError):
        factory()


# ------------------------------------------------------------ sort allowlist


def test_sort_allowlist_in_route(client: TestClient) -> None:
    assert client.get("/items").json()["order"] == "created_at DESC"
    assert client.get("/items", params={"sort": "title"}).json()["order"] == "title ASC"
    assert client.get("/items", params={"sort": "-title"}).json()["order"] == "title DESC"

    rejected = client.get("/items", params={"sort": "password_hash"})
    assert rejected.status_code == 422
    assert rejected.json()["fields"] == [{"name": "sort", "rule": "allowlist"}]


def test_sort_injection_is_rejected_before_sql(client: TestClient) -> None:
    response = client.get("/items", params={"sort": "title; DROP TABLE users"})
    assert response.status_code == 422
    assert response.json()["fields"] == [{"name": "sort", "rule": "string_pattern_mismatch"}]
    assert "DROP" not in response.text


def test_resolve_sort_unit() -> None:
    with pytest.raises(InputValidationError) as info:
        resolve_sort(SORT_ALLOWLIST, "' OR '1'='1", default="title")
    assert info.value.status_code == 422
    with pytest.raises(ValueError):
        resolve_sort(SORT_ALLOWLIST, None, default="nope")
    with pytest.raises(ValueError):
        make_sort_allowlist({"Bad Key": column("x")})
    with pytest.raises(TypeError):
        make_sort_allowlist({"title": "title"})


# ------------------------------------------------------------- body size


def test_body_over_limit_is_413(client: TestClient) -> None:
    response = client.post("/echo", content=b"x" * 2048)
    assert response.status_code == 413
    body = response.json()
    assert body["error"] == "payload_too_large"
    assert "1 KB" in body["message"]


def test_body_within_limit(client: TestClient) -> None:
    response = client.post("/echo", content=b"x" * 512)
    assert response.json() == {"size": 512}


def test_upload_route_is_exempt(client: TestClient) -> None:
    response = client.post("/upload", content=b"x" * 4096)
    assert response.status_code == 200
    assert response.json() == {"size": 4096}


def test_streamed_body_without_content_length_is_cut_off() -> None:
    reached_app_response = False

    async def reader(scope, receive, send) -> None:
        nonlocal reached_app_response
        while (await receive()).get("more_body"):
            pass
        reached_app_response = True
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    chunks = [
        {"type": "http.request", "body": b"x" * 6, "more_body": True},
        {"type": "http.request", "body": b"x" * 6, "more_body": False},
    ]
    sent: list[dict] = []

    async def receive() -> dict:
        return chunks.pop(0)

    async def send(message: dict) -> None:
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": "/echo", "headers": []}
    asyncio.run(BodySizeLimitMiddleware(reader, max_bytes=10)(scope, receive, send))
    assert not reached_app_response
    assert sent[0]["status"] == 413


def test_body_limits_from_config() -> None:
    config = SimpleNamespace(security=SimpleNamespace(max_body_mb=1.0, voice_upload_max_mb=200.0))
    assert body_limits_from_config(config) == {"max_bytes": MB, "upload_max_bytes": 200 * MB}


# --------------------------------------------------------- sanitised errors


def test_unhandled_error_is_generic(client: TestClient) -> None:
    response = client.get("/boom")
    assert response.status_code == 500
    assert response.json() == {"error": "internal_error", "message": DEFAULT_MESSAGES[500]}
    for leak in (SECRET, "SELECT", "/srv/app", "app.py", "Traceback", "RuntimeError"):
        assert leak not in response.text


def test_debug_mode_is_turned_off() -> None:
    app = build_app(debug=True)
    assert app.debug is False
    response = TestClient(app, raise_server_exceptions=False).get("/boom")
    assert response.status_code == 500
    assert "Traceback" not in response.text


def test_http_exception_message_is_sanitised(client: TestClient) -> None:
    response = client.get("/http-leak")
    assert response.status_code == 503
    body = response.json()
    assert body["error"] == "service_unavailable"
    assert body["message"].startswith("voice provider unavailable")
    for leak in (SECRET, "C:\\Users", "/etc/ddi", "secrets.yaml", "alice@example.com"):
        assert leak not in response.text
    assert "a***@example.com" in body["message"]


def test_sql_in_message_is_replaced(client: TestClient) -> None:
    response = client.get("/sql-leak")
    assert response.status_code == 409
    assert response.json() == {"error": "conflict", "message": DEFAULT_MESSAGES[409]}


def test_api_error_with_plan(client: TestClient) -> None:
    response = client.get("/paywall")
    assert response.status_code == 402
    assert response.json() == {
        "error": "payment_required",
        "message": "Choose a plan to watch this lesson.",
        "plan": "pro_monthly",
    }


def test_api_error_with_retry_after(client: TestClient) -> None:
    response = client.get("/limited")
    assert response.status_code == 429
    body = response.json()
    assert body["error"] == "too_many_requests"
    assert body["retry_after_s"] == 30
    assert response.headers["retry-after"] == "30"


def test_unknown_route_uses_envelope(client: TestClient) -> None:
    response = client.get("/nowhere")
    assert response.status_code == 404
    assert response.json() == {"error": "not_found", "message": DEFAULT_MESSAGES[404]}


def test_sanitise_message_unit() -> None:
    traceback_text = 'Traceback (most recent call last):\n  File "x.py", line 1, in <module>'
    assert sanitise_message(traceback_text, 400) == DEFAULT_MESSAGES[400]
    assert sanitise_message("see app/main.py for details", 400) == "see [path] for details"
    assert "https://example.com/docs/x" in sanitise_message("read https://example.com/docs/x", 400)
    assert sanitise_message("format must be text/plain", 415) == "format must be text/plain"
    assert sanitise_message(None, 404) == DEFAULT_MESSAGES[404]
    assert len(sanitise_message("y " * 1000, 400)) <= 500
