"""CSRF protection for Session-cookie-authenticated requests (Req 19.3, 22.4).

Double-submit token bound to the Session
----------------------------------------
The token is ``base64url(HMAC-SHA256(key, "ddi-ai:csrf:v1:" + sid))`` where
``sid`` is the Session id. The auth routes set it in the ``__Host-ddi_csrf``
cookie (``Secure; Path=/; SameSite=Strict``, no ``Domain`` and deliberately
*not* HttpOnly so the SPA can copy it into the ``X-CSRF-Token`` header). The
``__Host-`` prefix stops a sibling subdomain from planting the cookie, and the
HMAC binding means a token for one Session is useless for any other.

Which requests are checked
--------------------------
A request is checked when its method is POST, PUT, PATCH or DELETE and it
carries the Session cookie (``__Host-ddi_rt`` by default). Requests without
the cookie (Bearer-only clients, anonymous sign-in) cannot ride on ambient
browser credentials and pass through. Exempt paths (the Stripe webhook by
default, which is authenticated by its signature, Req 9) are never checked.

A checked request is processed iff **either**

* the ``X-CSRF-Token`` header equals the ``__Host-ddi_csrf`` cookie **and**
  equals the token derived from the Session the cookie belongs to, **or**
* its Origin header exactly matches the origin allowlist, or, only when Origin
  is absent, the origin of its Referer header does (``null`` or a duplicated
  Origin fails and does not fall back to Referer).

Otherwise the middleware answers 403 ``{"error": "csrf_failed", ...}`` before
the application sees the request, so no handler runs and no state changes.

The middleware is pure ASGI. Wiring into the app happens in task 7.17.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import inspect
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, MutableMapping
from typing import Any

from luim.security.origins import OriginAllowlist, header_values

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

# Maps the Session cookie value to the Session id (or None when unknown/revoked).
SessionResolver = Callable[[str], Awaitable[str | None] | str | None]

__all__ = [
    "CSRF_COOKIE",
    "CSRF_ERROR_CODE",
    "CSRF_HEADER",
    "CSRFMiddleware",
    "DEFAULT_EXEMPT_PATHS",
    "HOST_COOKIE_PATH",
    "HOST_COOKIE_SAMESITE",
    "HOST_COOKIE_SECURE",
    "SESSION_COOKIE",
    "STATE_CHANGING_METHODS",
    "clear_csrf_cookie_header",
    "csrf_cookie_header",
    "csrf_token_for",
    "parse_cookies",
    "verify_csrf_token",
]

logger = logging.getLogger(__name__)

CSRF_COOKIE = "__Host-ddi_csrf"
CSRF_HEADER = "X-CSRF-Token"
SESSION_COOKIE = "__Host-ddi_rt"
# The __Host- prefix requires Secure, Path=/ and no Domain. Keep these values
# centralized so auth helpers cannot silently turn the default topology into a
# cross-site cookie deployment (including for *.vercel.app origins).
HOST_COOKIE_PATH = "/"
HOST_COOKIE_SECURE = True
HOST_COOKIE_SAMESITE = "strict"
CSRF_ERROR_CODE = "csrf_failed"
STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
DEFAULT_EXEMPT_PATHS = frozenset({"/api/billing/webhook"})

_MIN_KEY_BYTES = 32
_TOKEN_CONTEXT = b"ddi-ai:csrf:v1:"
_HEADER_NAME = CSRF_HEADER.lower().encode("latin-1")


def _key_bytes(key: object) -> bytes:
    if key is not None and hasattr(key, "get_secret_value"):
        key = key.get_secret_value()
    if isinstance(key, str):
        key = key.encode("utf-8")
    if not isinstance(key, bytes) or len(key) < _MIN_KEY_BYTES:
        raise ValueError(f"CSRF key must be at least {_MIN_KEY_BYTES} bytes")
    return key


def csrf_token_for(sid: str, key: bytes | str | object) -> str:
    """The CSRF token bound to Session ``sid``: base64url(HMAC-SHA256(key, sid)), unpadded."""
    if not isinstance(sid, str) or not sid:
        raise ValueError("sid must be a non-empty string")
    digest = hmac.new(_key_bytes(key), _TOKEN_CONTEXT + sid.encode("utf-8"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def verify_csrf_token(token: object, sid: object, key: bytes | str | object) -> bool:
    """Constant-time check that ``token`` is the token bound to ``sid``."""
    if not isinstance(token, str) or not token or not isinstance(sid, str) or not sid:
        return False
    expected = csrf_token_for(sid, key)
    return hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))


def _cookie_token(value: object) -> str:
    """Validate a value before placing it in a raw Set-Cookie header."""
    if not isinstance(value, str) or not value or any(ch in value for ch in ";,\r\n"):
        raise ValueError("CSRF cookie value must be a non-empty cookie-safe string")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError("CSRF cookie value must not contain control characters")
    return value


def csrf_cookie_header(token: str, *, max_age_s: int | None = None, samesite: str = HOST_COOKIE_SAMESITE) -> str:
    """Set the host-only, readable CSRF cookie using the configured SameSite policy."""
    token = _cookie_token(token)
    if samesite not in {"strict", "none"}:
        raise ValueError("SameSite must be strict or none")
    parts = [
        f"{CSRF_COOKIE}={token}",
        f"Path={HOST_COOKIE_PATH}",
        "Secure",
        f"SameSite={samesite.title()}",
    ]
    if max_age_s is not None:
        parts.append(f"Max-Age={int(max_age_s)}")
    return "; ".join(parts)


def clear_csrf_cookie_header(*, samesite: str = HOST_COOKIE_SAMESITE) -> str:
    """Delete the host-only, readable CSRF cookie."""
    if samesite not in {"strict", "none"}:
        raise ValueError("SameSite must be strict or none")
    return (
        f"{CSRF_COOKIE}=; Path={HOST_COOKIE_PATH}; Secure; "
        f"SameSite={samesite.title()}; Max-Age=0"
    )


def parse_cookies(scope: Scope) -> dict[str, str]:
    """Cookies from all ``Cookie`` headers; the first occurrence of a name wins."""
    cookies: dict[str, str] = {}
    for header in header_values(scope, b"cookie"):
        for pair in header.split(";"):
            name, sep, value = pair.strip().partition("=")
            if sep and name and name not in cookies:
                cookies[name] = value.strip().strip('"')
    return cookies


class CSRFMiddleware:
    """Pure ASGI middleware rejecting forged state-changing Session-cookie requests."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        key: bytes | str | object,
        allowlist: OriginAllowlist | Iterable[str] | None,
        resolve_session_id: SessionResolver,
        session_cookie: str = SESSION_COOKIE,
        exempt_paths: Iterable[str] = DEFAULT_EXEMPT_PATHS,
    ) -> None:
        self.app = app
        self._key = _key_bytes(key)
        self.allowlist = allowlist if isinstance(allowlist, OriginAllowlist) else OriginAllowlist(allowlist)
        self._resolve = resolve_session_id
        self.session_cookie = session_cookie
        self.exempt_paths = frozenset(exempt_paths)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method", "").upper() not in STATE_CHANGING_METHODS
            or scope.get("path") in self.exempt_paths
        ):
            await self.app(scope, receive, send)
            return

        cookies = parse_cookies(scope)
        session_value = cookies.get(self.session_cookie)
        if not session_value:
            # Not authenticated by the Session cookie: nothing ambient to forge.
            await self.app(scope, receive, send)
            return

        if await self._token_ok(scope, cookies, session_value) or self._origin_ok(scope):
            await self.app(scope, receive, send)
            return

        # Never log token, cookie or session values.
        logger.warning("CSRF validation failed: method=%s path=%s", scope.get("method"), scope.get("path"))
        await _send_csrf_failed(send)

    async def _token_ok(self, scope: Scope, cookies: dict[str, str], session_value: str) -> bool:
        headers = header_values(scope, _HEADER_NAME)
        cookie_token = cookies.get(CSRF_COOKIE)
        if len(headers) != 1 or not headers[0] or not cookie_token:
            return False
        header_token = headers[0].strip()
        if not hmac.compare_digest(header_token.encode("utf-8"), cookie_token.encode("utf-8")):
            return False
        try:
            sid = self._resolve(session_value)
            if inspect.isawaitable(sid):
                sid = await sid
        except Exception:  # noqa: BLE001 - a resolver failure must fail closed, not 500
            logger.warning("CSRF session lookup failed; falling back to the Origin check")
            return False
        return verify_csrf_token(header_token, sid, self._key)

    def _origin_ok(self, scope: Scope) -> bool:
        # The allowlist owns the exact Origin/Referer fallback policy. In
        # particular, a malformed or duplicated Origin must not fall through
        # to a trustworthy-looking Referer.
        return self.allowlist.allows_origin_or_referer(
            header_values(scope, b"origin"),
            header_values(scope, b"referer"),
        )


async def _send_csrf_failed(send: Send) -> None:
    body = json.dumps({"error": CSRF_ERROR_CODE, "message": "CSRF validation failed."}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 403,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("latin-1")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
