"""Security response headers on every HTTP response (Req 16.1, 19.1).

``SecurityHeadersMiddleware`` is a pure ASGI middleware: it rewrites the
``http.response.start`` message, so it works for JSON, redirects, static files
and streaming responses alike and never buffers a body.

The five managed headers *replace* any value set further down the stack (a
route, ``StaticFiles``, an exception handler), so every response carries the
same policy and no header is sent twice.

Coverage of unhandled errors depends on placement. Starlette's
``add_middleware`` puts user middleware *inside* ``ServerErrorMiddleware``, so
the 500 page it renders would bypass this middleware. Wrap the whole
application instead (``app = SecurityHeadersMiddleware(fastapi_app)``) so the
500 response passes through here. If the wrapped app raises before starting a
response, this middleware sends a minimal 500 with the headers and re-raises
so the server still logs the exception.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

# Design "CSP": no inline/eval script sources; Stripe Checkout and the billing
# portal are reached by redirect/form post only, so no Stripe.js origin.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "media-src 'self' blob:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self' https://checkout.stripe.com https://billing.stripe.com"
)
PERMISSIONS_POLICY = "microphone=(self), camera=(), geolocation=()"
REFERRER_POLICY = "strict-origin-when-cross-origin"
STRICT_TRANSPORT_SECURITY = "max-age=31536000; includeSubDomains"

SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("Content-Security-Policy", CONTENT_SECURITY_POLICY),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", REFERRER_POLICY),
    ("Permissions-Policy", PERMISSIONS_POLICY),
    # Browsers ignore HSTS over plain HTTP (RFC 6797 §8.1), so sending it on
    # every response is harmless behind the TLS-terminating proxy.
    ("Strict-Transport-Security", STRICT_TRANSPORT_SECURITY),
)

_ENCODED: tuple[tuple[bytes, bytes], ...] = tuple(
    (name.lower().encode("latin-1"), value.encode("latin-1")) for name, value in SECURITY_HEADERS
)
_MANAGED_NAMES = frozenset(name for name, _ in _ENCODED)


def with_security_headers(headers: Any) -> list[tuple[bytes, bytes]]:
    """Return ``headers`` (ASGI raw pairs) with the managed headers set exactly once."""
    kept = [(bytes(k), bytes(v)) for k, v in (headers or []) if bytes(k).lower() not in _MANAGED_NAMES]
    kept.extend(_ENCODED)
    return kept


class SecurityHeadersMiddleware:
    """Pure ASGI middleware adding the platform security headers to every HTTP response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
                message["headers"] = with_security_headers(message.get("headers"))
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:
            if not started:
                await _send_500(send_with_headers)
            raise


async def _send_500(send: Send) -> None:
    body = json.dumps({"error": "internal_error"}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 500,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": body})
