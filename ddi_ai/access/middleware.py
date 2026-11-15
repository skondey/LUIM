"""Access_Gate default-deny middleware (Req 7.8, 7.11, 12.3, 13.6).

``DefaultDenyMiddleware`` is a pure ASGI middleware. Before the router runs, it
finds the route the router will select (:func:`ddi_ai.access.registry.match_route`):

* no route matches: pass through (the router answers 404 or a slash redirect,
  neither carries resource data);
* the route has no policy, or conflicting ones: refuse for every caller,
  Admins included, before any handler or dependency runs. HTTP gets 403
  ``{"error": "forbidden"}``; a WebSocket is closed before accept (code 1008,
  which servers turn into a 403 handshake response). The refusal is audited
  with reason ``no_policy`` and no actor (the middleware runs before auth);
* otherwise: pass through. Enforcing the policy itself is the gate's job (6.5).

This runs in every profile. The startup check
(:func:`~ddi_ai.access.registry.enforce_route_policies`) already fails fast in
dev/test, so in practice only prod reaches the 403 path.

Role refusals (Req 12.3, 13.6): when ``decide()`` returns a ``Deny`` with
``audit=True``, the gate calls :func:`record_refusal`. The middleware writes the
queued refusals to its audit sink once the response is done, with the user id,
method, route template and a UTC timestamp (ms). Without the middleware,
:func:`record_refusal` logs the refusal directly so it is never lost.

The audit sink is any callable taking an :class:`AccessRefusal`, sync or async.
The default, :func:`log_refusal`, writes to the ``ddi_ai.access.audit`` logger.
The Audit_Log (task 3.5) plugs in through ``audit=`` in task 7.17. A failing
sink is logged and never turns a refusal into an allow or a 500.

Install with ``app.add_middleware(DefaultDenyMiddleware, audit=...)``. The
route table comes from ``scope["app"]`` (set by Starlette before the middleware
stack), or from ``routes=`` when wrapping an app from outside.
"""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from ddi_ai.access.decide import FORBIDDEN
from ddi_ai.access.model import Deny
from ddi_ai.access.registry import match_route
from ddi_ai.compat.legacy_names import AUDIT_LOGGER

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

logger = logging.getLogger(__name__)
audit_logger = logging.getLogger(AUDIT_LOGGER)

DEFAULT_DENY = Deny(403, FORBIDDEN)
WS_POLICY_VIOLATION = 1008
# Scope key holding refusals queued by the gate for this request.
PENDING_REFUSALS_KEY = "ddi_ai.access.pending_refusals"

RefusalReason = Literal["role", "no_policy"]


@dataclass(frozen=True)
class AccessRefusal:
    """One refused request, as handed to the audit sink.

    ``route`` is the route template (``/api/admin/users/{user_id}``), never the
    raw path, so identifiers in URLs do not reach the log. ``user_id`` is
    ``None`` when no actor is known (anonymous actor marker in the Audit_Log).
    """

    reason: RefusalReason
    status: int
    code: str
    method: str
    route: str
    user_id: str | None
    at: datetime


class AuditSink(Protocol):
    def __call__(self, refusal: AccessRefusal, /) -> Awaitable[None] | None: ...


def utc_now_ms() -> datetime:
    """Current UTC time truncated to milliseconds (Audit_Log timestamp precision)."""
    now = datetime.now(UTC)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def log_refusal(refusal: AccessRefusal) -> None:
    """Default audit sink: one WARNING line on ``ddi_ai.access.audit``."""
    audit_logger.warning(
        "access refused reason=%s status=%d code=%s method=%s route=%s user_id=%s at=%s",
        refusal.reason,
        refusal.status,
        refusal.code,
        refusal.method,
        refusal.route,
        refusal.user_id or "-",
        refusal.at.isoformat(timespec="milliseconds"),
    )


def _method(scope: Scope) -> str:
    return str(scope.get("method") or scope.get("type", "")).upper()


def record_refusal(target: Any, deny: Deny, *, user_id: str | None) -> bool:
    """Queue an audited refusal for the middleware (called by the gate, task 6.5).

    ``target`` is a Starlette ``Request``/``WebSocket`` or the raw ASGI scope.
    Only denials with ``audit=True`` (role refusals) are recorded; returns
    whether this one was.
    """
    if deny.allowed or not deny.audit:
        return False
    scope = getattr(target, "scope", target)
    pending = scope.get(PENDING_REFUSALS_KEY)
    if isinstance(pending, list):
        pending.append((deny, user_id))
        return True
    # No middleware on this app: log now rather than lose the refusal.
    route = getattr(scope.get("route"), "path", None) or "unknown"
    log_refusal(AccessRefusal("role", deny.status, deny.code, _method(scope), route, user_id, utc_now_ms()))
    return True


async def _send_refusal(scope: Scope, send: Send) -> None:
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": WS_POLICY_VIOLATION})
        return
    body = json.dumps(DEFAULT_DENY.body()).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": DEFAULT_DENY.status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("latin-1")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class DefaultDenyMiddleware:
    """Refuse matched routes without a policy (403); audit role refusals."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        routes: Any = None,
        audit: AuditSink | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.app = app
        self.routes = routes
        self.audit: AuditSink = audit or log_refusal
        self.clock = clock or utc_now_ms

    def _route_source(self, scope: Scope) -> Any:
        if self.routes is not None:
            return self.routes
        for candidate in (scope.get("app"), self.app):
            if candidate is not None and hasattr(candidate, "routes"):
                return candidate
        return None

    async def _write(self, refusal: AccessRefusal) -> None:
        try:
            result = self.audit(refusal)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:  # noqa: BLE001 - the refusal stands even if auditing fails
            logger.error(
                "access refusal could not be audited (%s): reason=%s method=%s route=%s",
                type(exc).__name__,
                refusal.reason,
                refusal.method,
                refusal.route,
            )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        source = self._route_source(scope)
        if source is None:
            # Misconfigured: cannot tell which route is targeted, so fail closed.
            logger.error("access middleware has no route table; refusing request")
            await _send_refusal(scope, send)
            return

        entry = match_route(source, scope)
        if entry is None:
            await self.app(scope, receive, send)
            return

        method = _method(scope)
        if entry.policy is None:
            logger.error("refused %s %s: route has %s", method, entry.path, entry.problem)
            await self._write(
                AccessRefusal("no_policy", DEFAULT_DENY.status, DEFAULT_DENY.code, method, entry.path, None, self.clock())
            )
            await _send_refusal(scope, send)
            return

        pending: list[tuple[Deny, str | None]] = []
        scope[PENDING_REFUSALS_KEY] = pending
        try:
            await self.app(scope, receive, send)
        finally:
            for deny, user_id in pending:
                await self._write(
                    AccessRefusal("role", deny.status, deny.code, method, entry.path, user_id, self.clock())
                )


__all__ = [
    "AUDIT_LOGGER",
    "DEFAULT_DENY",
    "PENDING_REFUSALS_KEY",
    "WS_POLICY_VIOLATION",
    "AccessRefusal",
    "AuditSink",
    "DefaultDenyMiddleware",
    "log_refusal",
    "record_refusal",
    "utc_now_ms",
]
