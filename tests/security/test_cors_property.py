"""Property test for exact-origin CORS (Req 19.2).

Origins are generated as structured ``(scheme, host, port)`` specs from small
pools so that collisions are common: same host with another scheme or port,
subdomains, suffix hosts and the default port written explicitly. Each spec is
rendered as an Origin header either in an equivalent form (plain, upper-case
host, explicit default port) or in a malformed form (path, query, userinfo,
wildcard, ``null``, ...). The expected outcome is computed from the spec, not
by calling ``parse_origin``, so the matching rules themselves are checked.

The middleware is driven directly over ASGI (no HTTP client), so header values
reach it exactly as generated. The downstream app may try to open CORS up with
``Access-Control-Allow-Origin: *`` plus credentials; that must never leak.
"""

from __future__ import annotations

import asyncio

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.security.origins import CORSMiddleware, OriginAllowlist

DEFAULT_PORTS = {"http": 80, "https": 443}
SCHEMES = ("http", "https")
HOSTS = (
    "app.example.com",
    "example.com",
    "evil.app.example.com",
    "app.example.com.evil.test",
    "localhost",
    "127.0.0.1",
)
PORTS = (None, 80, 443, 5173, 8443)

EQUIVALENT_STYLES = ("plain", "upper_host", "explicit_port")
MALFORMED_STYLES = ("trailing_slash", "path", "query", "fragment", "userinfo", "space", "wildcard", "null", "empty")
WILDCARD_ENTRIES = ("*", "https://*.example.com", "http://*:5173", "https://app.*.com", "*://app.example.com")

Spec = tuple[str, str, int | None]

origin_specs = st.tuples(st.sampled_from(SCHEMES), st.sampled_from(HOSTS), st.sampled_from(PORTS))


def effective(spec: Spec) -> tuple[str, str, int]:
    scheme, host, port = spec
    return (scheme, host, port if port is not None else DEFAULT_PORTS[scheme])


def render(spec: Spec, style: str) -> str:
    scheme, host, port = spec
    if style == "upper_host":
        host = host.upper()
    if style == "explicit_port" and port is None:
        port = DEFAULT_PORTS[scheme]
    base = f"{scheme}://{host}" + (f":{port}" if port is not None else "")
    if style in EQUIVALENT_STYLES:
        return base
    return {
        "trailing_slash": base + "/",
        "path": base + "/courses",
        "query": base + "?a=1",
        "fragment": base + "#f",
        "userinfo": base.replace("://", "://user@", 1),
        "space": " " + base,
        "wildcard": base.replace("://", "://*.", 1),
        "null": "null",
        "empty": "",
    }[style]


def run_middleware(
    allowlist: list[str],
    origins: list[str],
    *,
    preflight: bool,
    leaky: bool,
) -> tuple[int, list[tuple[bytes, bytes]]]:
    """Send one request through ``CORSMiddleware`` and return (status, response headers)."""

    async def downstream(scope, receive, send) -> None:
        headers = [(b"content-type", b"application/json")]
        if leaky:
            headers += [
                (b"access-control-allow-origin", b"*"),
                (b"access-control-allow-credentials", b"true"),
            ]
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": b"{}"})

    headers = [(b"origin", value.encode("latin-1")) for value in origins]
    if preflight:
        headers.append((b"access-control-request-method", b"POST"))
    scope = {
        "type": "http",
        "method": "OPTIONS" if preflight else "GET",
        "path": "/api/x",
        "headers": headers,
    }
    sent: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message) -> None:
        sent.append(message)

    asyncio.run(CORSMiddleware(downstream, allowlist)(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    return start["status"], [(bytes(k).lower(), bytes(v)) for k, v in start.get("headers") or ()]


# Feature: paid-access-security-and-assistant, Property 60: CORS exact matching
@settings(max_examples=200, deadline=None)
@given(data=st.data())
def test_cors_allow_headers_iff_exact_origin_match(data: st.DataObject) -> None:
    """Allow headers are present iff the Origin exactly matches an allowlist entry
    by scheme, host and port; a wildcard is never sent with credentials.

    **Validates: Requirements 19.2**
    """
    entries: list[Spec] = data.draw(st.lists(origin_specs, max_size=4), label="entries")
    # Allowlist entries may be configured in any equivalent spelling.
    allowlist = [render(e, data.draw(st.sampled_from(EQUIVALENT_STYLES), label="entry_style")) for e in entries]

    has_origin = data.draw(st.integers(0, 9), label="origin_roll") != 0
    candidate_pool = st.one_of(st.sampled_from(entries), origin_specs) if entries else origin_specs
    spec: Spec = data.draw(candidate_pool, label="candidate")
    malformed = data.draw(st.integers(0, 3), label="malformed_roll") == 0
    style = data.draw(st.sampled_from(MALFORMED_STYLES if malformed else EQUIVALENT_STYLES), label="style")
    origin = render(spec, style)
    duplicated = data.draw(st.integers(0, 9), label="dup_roll") == 0
    origins = ([origin, origin] if duplicated else [origin]) if has_origin else []

    preflight = data.draw(st.booleans(), label="preflight")
    leaky = data.draw(st.booleans(), label="leaky")

    expected = (
        has_origin
        and not duplicated
        and not malformed
        and effective(spec) in {effective(e) for e in entries}
    )

    status, headers = run_middleware(allowlist, origins, preflight=preflight, leaky=leaky)
    aca = [(k, v) for k, v in headers if k.startswith(b"access-control-")]
    acao = [v for k, v in headers if k == b"access-control-allow-origin"]
    acac = [v for k, v in headers if k == b"access-control-allow-credentials"]

    # A wildcard allowed origin is never combined with allowed credentials.
    assert not (any(b"*" in v for v in acao) and b"true" in acac)

    if expected:
        assert status == (204 if preflight else 200)
        # Exactly the request's own origin, once, never '*'.
        assert acao == [origin.encode("latin-1")]
        assert acac == [b"true"]
    else:
        assert aca == [], (allowlist, origins, aca)
        assert status == (403 if preflight and has_origin else 200)


# Feature: paid-access-security-and-assistant, Property 60: CORS exact matching
@settings(max_examples=100, deadline=None)
@given(
    entries=st.lists(origin_specs, max_size=3),
    wildcard=st.sampled_from(WILDCARD_ENTRIES),
    position=st.integers(min_value=0, max_value=3),
)
def test_wildcard_allowlist_entries_are_refused(entries: list[Spec], wildcard: str, position: int) -> None:
    """An allowlist containing any wildcard entry is refused, so the credentialed
    CORS middleware can never be configured to allow '*'.

    **Validates: Requirements 19.2**
    """
    configured = [render(e, "plain") for e in entries]
    configured.insert(min(position, len(configured)), wildcard)

    with pytest.raises(ValueError):
        OriginAllowlist(configured)

    async def downstream(scope, receive, send) -> None:  # pragma: no cover - never reached
        raise AssertionError("middleware must not be constructed")

    with pytest.raises(ValueError):
        CORSMiddleware(downstream, configured)
