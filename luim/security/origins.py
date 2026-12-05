"""Exact origin allowlist matching and a credentialed CORS middleware (Req 19.2).

An origin is the tuple ``(scheme, host, port)``. Two origins match only when all
three are equal; the default port is filled in, so ``https://app.example.com``
and ``https://app.example.com:443`` are the same origin, while a different
scheme, a subdomain, a suffix (``app.example.com.evil.test``) or another port
never match. There is no wildcard or pattern matching of any kind.

:class:`OriginAllowlist` refuses ``*`` entries at construction, and
:class:`CORSMiddleware` only ever echoes the request's own (allowlisted) Origin
in ``Access-Control-Allow-Origin``, so a wildcard allowed origin is never sent
together with ``Access-Control-Allow-Credentials: true``.

For a request whose Origin is not allowlisted the middleware removes every
``Access-Control-*`` header set further down the stack, so no cross-origin
allow header leaves the API for it. ``Vary: Origin`` is added whenever the
request carried an Origin so shared caches never replay one origin's answer to
another.

The middleware is pure ASGI. Wiring into the app happens in task 7.17.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Iterable, MutableMapping, Sequence
from typing import Any
from urllib.parse import urlsplit

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

Origin = tuple[str, str, int]

__all__ = [
    "CORSMiddleware",
    "DEFAULT_ALLOW_HEADERS",
    "DEFAULT_ALLOW_METHODS",
    "DEFAULT_EXPOSE_HEADERS",
    "OriginAllowlist",
    "allowlist_from_config",
    "header_values",
    "origin_of_url",
    "parse_origin",
]

DEFAULT_PORTS: dict[str, int] = {"http": 80, "https": 443}
DEFAULT_ALLOW_METHODS: tuple[str, ...] = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
DEFAULT_ALLOW_HEADERS: tuple[str, ...] = ("Authorization", "Content-Type", "X-CSRF-Token")
DEFAULT_EXPOSE_HEADERS: tuple[str, ...] = ("Retry-After",)
DEFAULT_MAX_AGE_S = 600

_ACA_PREFIX = b"access-control-"


def _split(value: object, *, allow_path: bool) -> Origin | None:
    """Parse ``value`` into ``(scheme, host, port)`` or ``None`` when it is not a usable origin."""
    if not isinstance(value, str) or not value or value == "null":
        return None
    # No wildcards, whitespace or control characters anywhere (header-injection safe).
    if "*" in value or not value.isprintable() or any(ch.isspace() for ch in value):
        return None
    try:
        parts = urlsplit(value)
        port = parts.port  # raises ValueError on a non-numeric / out-of-range port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        return None
    host = parts.hostname  # lowercased by urlsplit
    if not host or "@" in parts.netloc:
        return None
    if not allow_path and (parts.path or parts.query or parts.fragment or value.endswith(("?", "#"))):
        return None
    return (scheme, host, port if port is not None else DEFAULT_PORTS[scheme])


def parse_origin(value: object) -> Origin | None:
    """Parse a serialised origin (``scheme://host[:port]``, no path) as sent in an Origin header."""
    return _split(value, allow_path=False)


def origin_of_url(url: object) -> Origin | None:
    """Origin of a full URL such as a Referer header (path, query and fragment are ignored)."""
    return _split(url, allow_path=True)


class OriginAllowlist:
    """Exact ``(scheme, host, port)`` allowlist. Never contains a wildcard."""

    def __init__(self, origins: Iterable[str] | None) -> None:
        entries: set[Origin] = set()
        for raw in origins or ():
            if not isinstance(raw, str) or "*" in raw:
                raise ValueError("origin allowlist entries must be exact origins; '*' is not allowed")
            parsed = parse_origin(raw)
            if parsed is None:
                raise ValueError(f"not an exact origin (scheme://host[:port]): {raw!r}")
            entries.add(parsed)
        self._entries = frozenset(entries)

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, origin: object) -> bool:
        return self.allows(origin)

    def allows(self, origin: object) -> bool:
        """True iff ``origin`` (an Origin header value) exactly matches an entry."""
        parsed = parse_origin(origin)
        return parsed is not None and parsed in self._entries

    def allows_url(self, url: object) -> bool:
        """True iff the origin of ``url`` (e.g. a Referer) exactly matches an entry."""
        parsed = origin_of_url(url)
        return parsed is not None and parsed in self._entries

    def allows_origin_or_referer(self, origins: Sequence[str], referers: Sequence[str]) -> bool:
        """Validate the CSRF fallback: one exact Origin, or one exact Referer only when Origin is absent.

        A duplicated, malformed, ``null`` or unallowlisted Origin is decisive and
        cannot be rescued by Referer. This is deliberately stricter than ordinary
        CORS response handling because it runs before a cookie-authenticated
        state-changing handler.
        """
        if origins:
            return len(origins) == 1 and self.allows(origins[0])
        return len(referers) == 1 and self.allows_url(referers[0])


def allowlist_from_config(config: Any) -> OriginAllowlist:
    """Build the allowlist from ``security.cors_origins`` (unset means no cross-origin access)."""
    security = getattr(config, "security", None)
    return OriginAllowlist(getattr(security, "cors_origins", None) or ())


def header_values(scope: Scope, name: bytes) -> list[str]:
    """All values of header ``name`` (lowercase bytes) in an ASGI scope, latin-1 decoded."""
    return [bytes(v).decode("latin-1") for k, v in scope.get("headers") or () if bytes(k).lower() == name]


def _merge_vary(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    existing = [v for k, v in headers if k == b"vary"]
    tokens = {t.strip().lower() for v in existing for t in v.split(b",")}
    if b"origin" in tokens or b"*" in tokens:
        return headers
    if not existing:
        return [*headers, (b"vary", b"Origin")]
    others = [(k, v) for k, v in headers if k != b"vary"]
    return [*others, (b"vary", b", ".join([*existing, b"Origin"]))]


class CORSMiddleware:
    """Pure ASGI CORS middleware with exact origin matching and credentials.

    * Allowed Origin: actual responses get ``Access-Control-Allow-Origin: <that
      origin>``, ``Access-Control-Allow-Credentials: true`` and the expose list;
      preflights (``OPTIONS`` + ``Access-Control-Request-Method``) are answered
      here with 204 and the allowed methods / headers.
    * Any other Origin: no ``Access-Control-*`` header at all (downstream ones
      are stripped); a preflight is refused with 403 ``forbidden``.
    * No Origin: the request passes through untouched apart from stripping
      ``Access-Control-*`` headers.
    """

    def __init__(
        self,
        app: ASGIApp,
        allowlist: OriginAllowlist | Iterable[str] | None,
        *,
        allow_methods: Sequence[str] = DEFAULT_ALLOW_METHODS,
        allow_headers: Sequence[str] = DEFAULT_ALLOW_HEADERS,
        expose_headers: Sequence[str] = DEFAULT_EXPOSE_HEADERS,
        max_age_s: int = DEFAULT_MAX_AGE_S,
    ) -> None:
        self.app = app
        self.allowlist = allowlist if isinstance(allowlist, OriginAllowlist) else OriginAllowlist(allowlist)
        self._methods = ", ".join(m.upper() for m in allow_methods).encode("latin-1")
        self._headers = ", ".join(allow_headers).encode("latin-1")
        self._expose = ", ".join(expose_headers).encode("latin-1")
        self._max_age = str(int(max_age_s)).encode("latin-1")

    def _allow_headers(self, origin: str) -> list[tuple[bytes, bytes]]:
        # Always the request's own exact origin, never '*', so credentials are safe.
        out = [
            (b"access-control-allow-origin", origin.encode("latin-1")),
            (b"access-control-allow-credentials", b"true"),
        ]
        if self._expose:
            out.append((b"access-control-expose-headers", self._expose))
        return out

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        origin_values = header_values(scope, b"origin")
        has_origin = bool(origin_values)
        origin = origin_values[0] if len(origin_values) == 1 else None
        allowed = origin is not None and self.allowlist.allows(origin)
        is_preflight = scope.get("method", "").upper() == "OPTIONS" and bool(
            header_values(scope, b"access-control-request-method")
        )

        if is_preflight and has_origin:
            await self._preflight(send, origin if allowed else None)
            return

        async def send_with_cors(message: Message) -> None:
            if message.get("type") == "http.response.start":
                headers = [
                    (bytes(k).lower(), bytes(v))
                    for k, v in message.get("headers") or ()
                    if not bytes(k).lower().startswith(_ACA_PREFIX)
                ]
                if allowed and origin is not None:
                    headers.extend(self._allow_headers(origin))
                if has_origin:
                    headers = _merge_vary(headers)
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_cors)

    async def _preflight(self, send: Send, origin: str | None) -> None:
        if origin is None:
            body = json.dumps({"error": "forbidden", "message": "Origin not allowed."}).encode("utf-8")
            headers = [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("latin-1")),
                (b"vary", b"Origin"),
            ]
            await send({"type": "http.response.start", "status": 403, "headers": headers})
            await send({"type": "http.response.body", "body": body})
            return
        headers = [
            *self._allow_headers(origin),
            (b"access-control-allow-methods", self._methods),
            (b"access-control-allow-headers", self._headers),
            (b"access-control-max-age", self._max_age),
            (b"vary", b"Origin"),
            (b"content-length", b"0"),
        ]
        await send({"type": "http.response.start", "status": 204, "headers": headers})
        await send({"type": "http.response.body", "body": b""})
