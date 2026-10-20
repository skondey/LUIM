"""Property test for the security headers middleware (Req 19.1).

A tiny raw ASGI app answers with an arbitrary status, header list (which may
already contain the managed headers in any letter case, with hostile values)
and streamed body, or fails before / after starting the response. The
middleware is driven directly with ``asyncio`` so each example is cheap.

The expected header values are checked against literals taken from the
requirement, not just against ``SECURITY_HEADERS``, so a weakened policy fails.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.security.headers import SECURITY_HEADERS, SecurityHeadersMiddleware

MANAGED = {name.lower(): value for name, value in SECURITY_HEADERS}
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
FAIL_MODES = ("none", "before_start", "after_start")


class _Boom(RuntimeError):
    """Raised by the inner app to simulate an unhandled error."""


@dataclass(frozen=True)
class Exchange:
    method: str
    scheme: str
    path: str
    status: int
    headers: tuple[tuple[bytes, bytes], ...]
    chunks: tuple[bytes, ...]
    fail: str


def _random_case(name: str) -> st.SearchStrategy[str]:
    return st.lists(st.booleans(), min_size=len(name), max_size=len(name)).map(
        lambda flips: "".join(c.upper() if up else c.lower() for c, up in zip(name, flips))
    )


header_values = st.text(
    alphabet=st.characters(min_codepoint=0x20, max_codepoint=0x7E), max_size=40
).map(lambda v: v.encode("latin-1"))

# A managed header set by the route, in any case, with an arbitrary value.
managed_header = st.tuples(
    st.sampled_from(sorted(MANAGED)).flatmap(_random_case).map(lambda n: n.encode("latin-1")),
    header_values,
)

# Any other header; it must pass through untouched and in order.
other_header = st.tuples(
    st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-", min_size=1, max_size=20)
    .filter(lambda n: n.lower() not in MANAGED)
    .map(lambda n: n.encode("latin-1")),
    header_values,
)

exchanges = st.builds(
    Exchange,
    method=st.sampled_from(METHODS),
    scheme=st.sampled_from(("http", "https")),
    path=st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_./", max_size=30).map(lambda p: "/" + p),
    status=st.integers(min_value=200, max_value=599),
    headers=st.lists(st.one_of(managed_header, other_header), max_size=8).map(tuple),
    chunks=st.lists(st.binary(max_size=32), min_size=1, max_size=4).map(tuple),
    fail=st.sampled_from(FAIL_MODES),
)


def _inner_app(ex: Exchange):
    async def app(scope: Any, receive: Any, send: Any) -> None:
        if ex.fail == "before_start":
            raise _Boom("before start")
        await send({"type": "http.response.start", "status": ex.status, "headers": list(ex.headers)})
        for i, chunk in enumerate(ex.chunks):
            await send({"type": "http.response.body", "body": chunk, "more_body": i < len(ex.chunks) - 1})
        if ex.fail == "after_start":
            raise _Boom("after start")

    return app


def _run(ex: Exchange) -> tuple[list[dict[str, Any]], BaseException | None]:
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": ex.method,
        "scheme": ex.scheme,
        "path": ex.path,
        "raw_path": ex.path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 443 if ex.scheme == "https" else 80),
    }
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    async def main() -> BaseException | None:
        try:
            await SecurityHeadersMiddleware(_inner_app(ex))(scope, receive, send)
        except _Boom as exc:
            return exc
        return None

    return sent, asyncio.run(main())


def _assert_policy(headers: list[tuple[bytes, bytes]]) -> dict[str, str]:
    """Each managed header exactly once with its value; values meet Req 19.1."""
    lowered = [(bytes(k).decode("latin-1").lower(), bytes(v).decode("latin-1")) for k, v in headers]
    got: dict[str, str] = {}
    for name, expected in MANAGED.items():
        values = [v for k, v in lowered if k == name]
        assert values == [expected], name
        got[name] = values[0]

    csp = {
        parts[0]: parts[1:]
        for parts in (d.split() for d in got["content-security-policy"].split(";"))
        if parts
    }
    script_src = csp.get("script-src", csp.get("default-src"))
    assert script_src is not None
    assert "'unsafe-inline'" not in script_src and "'unsafe-eval'" not in script_src
    assert csp["object-src"] == ["'none'"]
    assert csp["base-uri"] == ["'self'"]
    assert csp["frame-ancestors"] == ["'none'"]
    assert got["x-content-type-options"] == "nosniff"
    assert got["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "microphone=(self)" in [p.strip() for p in got["permissions-policy"].split(",")]
    return got


# Feature: paid-access-security-and-assistant, Property 59: Security headers on every response
@settings(max_examples=150, deadline=None)
@given(ex=exchanges)
def test_security_headers_on_every_response(ex: Exchange) -> None:
    """Every response, whatever its route, method, status, headers or failure mode,
    carries the platform security headers exactly once.

    **Validates: Requirements 19.1**
    """
    sent, error = _run(ex)

    starts = [m for m in sent if m["type"] == "http.response.start"]
    assert len(starts) == 1
    start = starts[0]
    _assert_policy(start["headers"])

    if ex.fail == "before_start":
        # Unhandled error before any response: a 500 with the headers, and the
        # exception still propagates for the server to log.
        assert isinstance(error, _Boom)
        assert start["status"] == 500
        return

    assert start["status"] == ex.status
    assert (error is not None) == (ex.fail == "after_start")

    # Unmanaged headers are kept, in order; the body is forwarded untouched.
    kept = [(bytes(k), bytes(v)) for k, v in start["headers"] if bytes(k).lower().decode("latin-1") not in MANAGED]
    assert kept == [h for h in ex.headers if h[0].lower().decode("latin-1") not in MANAGED]
    bodies = [m["body"] for m in sent if m["type"] == "http.response.body"]
    assert bodies == list(ex.chunks)
