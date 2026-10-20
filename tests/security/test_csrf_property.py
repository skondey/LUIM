"""Property test for Session-bound CSRF enforcement (Req 19.3).

Requests are generated from structured choices so the expected outcome can be
computed from a small model instead of by calling the code under test:

* method (state-changing or safe) and path (normal route or the exempt webhook);
* Session cookie: absent, empty, a live Session, or a revoked/unknown one;
* ``__Host-ddi_csrf`` cookie and ``X-CSRF-Token`` header, each absent, a token
  bound to some Session id, a token minted with the wrong key, or garbage
  (the header may also be sent twice);
* Origin: absent, an allowlisted origin in any equivalent spelling, a
  near-miss origin, or a duplicated allowlisted origin; Referer likewise;
* the Session resolver: sync, async, or raising.

Tokens are tracked symbolically (``("sid", s)``, ``("wrong_key", s)``,
``("garbage", g)``), so "the header carries the token bound to this Session"
is decided by the model. The middleware is driven over raw ASGI so headers
reach it exactly as generated; the downstream app counts invocations, which
is the state a rejected request must not change.
"""

from __future__ import annotations

import asyncio
import json

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.security.csrf import (
    CSRF_COOKIE,
    CSRF_ERROR_CODE,
    SESSION_COOKIE,
    STATE_CHANGING_METHODS,
    CSRFMiddleware,
    csrf_token_for,
    verify_csrf_token,
)

KEY = "property-csrf-key-0123456789abcdef-0123456789"
OTHER_KEY = "another-csrf-key-0123456789abcdef-0123456789"
ALLOWLIST = ["https://app.example.com", "http://localhost:5173"]
SESSIONS = {"rt-alice": "sid-alice", "rt-bob": "sid-bob"}  # rt-ghost: revoked / unknown
SESSION_VALUES = ("rt-alice", "rt-bob", "rt-ghost")
SIDS = ("sid-alice", "sid-bob", "sid-ghost")

THING = "/api/thing"
WEBHOOK = "/api/billing/webhook"
METHODS = ("POST", "PUT", "PATCH", "DELETE", "GET", "HEAD", "OPTIONS")

ALLOWED_ORIGINS = (
    "https://app.example.com",
    "https://app.example.com:443",
    "https://APP.example.com",
    "http://localhost:5173",
)
OTHER_ORIGINS = (
    "http://app.example.com",
    "https://app.example.com:8443",
    "http://localhost:5174",
    "https://evil.app.example.com",
    "https://app.example.com.evil.test",
    "https://example.com",
    "https://app.example.com/",
    "null",
    "*",
    "",
)
ALLOWED_REFERERS = (
    "https://app.example.com/courses/1?x=2#t",
    "https://app.example.com:443/",
    "http://localhost:5173/settings",
)
OTHER_REFERERS = (
    "http://app.example.com/x",
    "https://app.example.com:8443/x",
    "https://evil.app.example.com/x",
    "https://app.example.com.evil.test/",
    "https://example.com/a",
    "https://user@app.example.com/x",
    "not a url",
)

# Garbage tokens are shorter than a real 43-char token, so they never collide with one.
TOKEN_ALPHABET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
garbage = st.text(alphabet=TOKEN_ALPHABET, min_size=1, max_size=20)
token_specs = st.one_of(
    st.none(),
    st.tuples(st.just("sid"), st.sampled_from(SIDS)),
    st.tuples(st.just("wrong_key"), st.sampled_from(SIDS)),
    st.tuples(st.just("garbage"), garbage),
)


def render_token(spec: tuple[str, str]) -> str:
    kind, value = spec
    if kind == "sid":
        return csrf_token_for(value, KEY)
    if kind == "wrong_key":
        return csrf_token_for(value, OTHER_KEY)
    return value


def header_check(kind: str, allowed: tuple[str, ...], other: tuple[str, ...]) -> st.SearchStrategy:
    """(values sent, expected 'matches the allowlist') for an Origin or Referer header."""
    if kind == "absent":
        return st.just(([], False))
    if kind == "allowed":
        return st.sampled_from(allowed).map(lambda v: ([v], True))
    if kind == "other":
        return st.sampled_from(other).map(lambda v: ([v], False))
    # Duplicated header (even of an allowlisted value) is ambiguous and fails.
    return st.sampled_from(allowed).map(lambda v: ([v, v], False))


def run_request(
    method: str,
    path: str,
    headers: list[tuple[bytes, bytes]],
    resolver_mode: str,
) -> tuple[int, bytes, int]:
    """Send one request through ``CSRFMiddleware``; return (status, body, downstream calls)."""
    state = {"writes": 0}

    async def downstream(scope, receive, send) -> None:
        state["writes"] += 1  # the state a rejected request must not change
        await send(
            {"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]}
        )
        await send({"type": "http.response.body", "body": b'{"ok": true}'})

    def resolve_sync(value: str) -> str | None:
        return SESSIONS.get(value)

    async def resolve_async(value: str) -> str | None:
        return SESSIONS.get(value)

    def resolve_broken(value: str) -> str | None:
        raise RuntimeError("session store down")

    resolver = {"sync": resolve_sync, "async": resolve_async, "raises": resolve_broken}[resolver_mode]
    middleware = CSRFMiddleware(downstream, key=KEY, allowlist=ALLOWLIST, resolve_session_id=resolver)

    scope = {"type": "http", "method": method, "path": path, "headers": headers}
    sent: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message) -> None:
        sent.append(message)

    asyncio.run(middleware(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], body, state["writes"]


# Feature: paid-access-security-and-assistant, Property 61: CSRF enforcement
@settings(max_examples=300, deadline=None)
@given(data=st.data())
def test_csrf_request_processed_iff_bound_token_or_allowlisted_origin(data: st.DataObject) -> None:
    """A state-changing Session-cookie request is processed iff it carries the CSRF
    token bound to that Session or an Origin (else Referer) exactly matching the
    allowlist; the webhook route is exempt and rejected requests change no state.

    **Validates: Requirements 19.3**
    """
    method = data.draw(st.sampled_from(METHODS), label="method")
    path = data.draw(st.sampled_from((THING, THING, THING, WEBHOOK)), label="path")
    session_kind = data.draw(
        st.sampled_from(("absent", "empty", "present", "present", "present")), label="session_kind"
    )
    session_value = data.draw(st.sampled_from(SESSION_VALUES), label="session_value")
    resolver_mode = data.draw(st.sampled_from(("sync", "async", "async", "raises")), label="resolver")

    cookie_spec = data.draw(token_specs, label="csrf_cookie")
    header_mode = data.draw(
        st.sampled_from(("absent", "same_as_cookie", "same_as_cookie", "independent", "duplicated")),
        label="header_mode",
    )
    if header_mode == "absent":
        header_spec, header_count = None, 0
    elif header_mode == "independent":
        header_spec = data.draw(token_specs, label="csrf_header")
        header_count = 0 if header_spec is None else 1
    else:
        header_spec = cookie_spec if cookie_spec is not None else data.draw(token_specs, label="csrf_header")
        header_count = 0 if header_spec is None else (2 if header_mode == "duplicated" else 1)

    origin_kind = data.draw(
        st.sampled_from(("absent", "absent", "allowed", "other", "duplicated")), label="origin_kind"
    )
    origins, origin_allowed = data.draw(
        header_check(origin_kind, ALLOWED_ORIGINS, OTHER_ORIGINS), label="origins"
    )
    referer_kind = data.draw(st.sampled_from(("absent", "allowed", "other", "duplicated")), label="referer_kind")
    referers, referer_allowed = data.draw(
        header_check(referer_kind, ALLOWED_REFERERS, OTHER_REFERERS), label="referers"
    )

    # ---- build the raw request
    cookie_pairs: list[str] = []
    if session_kind == "present":
        cookie_pairs.append(f"{SESSION_COOKIE}={session_value}")
    elif session_kind == "empty":
        cookie_pairs.append(f"{SESSION_COOKIE}=")
    if cookie_spec is not None:
        cookie_pairs.append(f"{CSRF_COOKIE}={render_token(cookie_spec)}")
    if data.draw(st.booleans(), label="noise_cookie"):
        cookie_pairs.append("theme=dark")
    cookie_pairs = data.draw(st.permutations(cookie_pairs), label="cookie_order")

    headers: list[tuple[bytes, bytes]] = []
    if cookie_pairs:
        headers.append((b"cookie", "; ".join(cookie_pairs).encode("latin-1")))
    if header_spec is not None:
        headers += [(b"x-csrf-token", render_token(header_spec).encode("latin-1"))] * header_count
    headers += [(b"origin", v.encode("latin-1")) for v in origins]
    headers += [(b"referer", v.encode("latin-1")) for v in referers]
    headers = data.draw(st.permutations(headers), label="header_order")

    # ---- model
    checked = method in STATE_CHANGING_METHODS and path != WEBHOOK and session_kind == "present"
    resolved_sid = None if resolver_mode == "raises" else SESSIONS.get(session_value)
    token_ok = (
        header_count == 1
        and cookie_spec is not None
        and header_spec == cookie_spec
        and resolved_sid is not None
        and header_spec == ("sid", resolved_sid)
    )
    origin_ok = origin_allowed if origins else referer_allowed
    expected_processed = (not checked) or token_ok or origin_ok

    status, body, writes = run_request(method, path, headers, resolver_mode)

    if expected_processed:
        assert status == 200, (method, path, headers)
        assert writes == 1
    else:
        assert status == 403, (method, path, headers)
        assert json.loads(body)["error"] == CSRF_ERROR_CODE
        # Rejected before the application ran: no state change.
        assert writes == 0


# Feature: paid-access-security-and-assistant, Property 61: CSRF enforcement
@settings(max_examples=100, deadline=None)
@given(
    sid=st.text(min_size=1, max_size=40),
    other=st.text(min_size=1, max_size=40),
)
def test_csrf_token_is_bound_to_exactly_one_session(sid: str, other: str) -> None:
    """The token minted for a Session verifies for that Session only, and only under
    the key it was minted with.

    **Validates: Requirements 19.3**
    """
    token = csrf_token_for(sid, KEY)
    assert verify_csrf_token(token, sid, KEY)
    assert verify_csrf_token(token, other, KEY) == (other == sid)
    assert not verify_csrf_token(token, sid, OTHER_KEY)
    assert not verify_csrf_token(csrf_token_for(sid, OTHER_KEY), sid, KEY)
