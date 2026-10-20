"""FastAPI application factory (tasks 11.4, 28.1, 28.2).

Routers: auth (``/api/auth``), courses (``/api/courses``), runs (``/api/runs``
+ WebSocket progress), voice (``/api/voice``, ``/api/voices``). Every endpoint
except ``/api/health``, register (first user) and login/refresh needs a Bearer
access token (``ddi_ai.api.auth``). ``create_app`` refuses to start the prod
profile without ``JWT_SECRET`` or with ``api.auth.disabled``; elsewhere a
missing secret gives an ephemeral key and disabled auth is logged loudly.
CORS allows ``api.cors_origins`` (default ``http://localhost:5173``).
TLS is not handled here: terminate HTTPS in front of the API before exposing it.

Run (needs ``python-multipart`` and ``uvicorn`` from requirements.txt)::

    python -m ddi_ai.api.main --profile dev            # http://127.0.0.1:8000
    uvicorn --factory ddi_ai.api.main:create_app --host 127.0.0.1 --port 8000   # not on Windows

On Windows use ``python -m ddi_ai.api.main``: it serves on a SelectorEventLoop,
which psycopg async needs (raw uvicorn picks the ProactorEventLoop there).

Request bodies are capped per path by :class:`BodySizeLimitMiddleware`
(enrollment: ``voice.enrollment.max_total_mb`` + 1 MB of form overhead;
consent: twice the signature cap + 64 KB; live verification clip: 8 MB + 64 KB;
everything else 1 MB). A declared
``Content-Length`` over the cap gets 413 before anything is read; a chunked body
is cut off once it passes the cap.
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import logging
import sys
from collections.abc import Awaitable, Callable, MutableMapping, Sequence
from typing import Any

from datetime import timedelta

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from ddi_ai.api import deps
from ddi_ai.api.auth import SlidingWindowRateLimiter, TokenService, check_auth_config, resolve_jwt_secret
from ddi_ai.api.routers import auth as auth_router
from ddi_ai.api.routers import courses, runs, voice, voice_upload, voice_verification
from ddi_ai.api.voice_data import install_voice_data_handler
from ddi_ai.config.schema import AppConfig

logger = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
MB = 1024 * 1024
DEFAULT_BODY_LIMIT = 1 * MB

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


class _BodyTooLarge(Exception):
    pass


class BodySizeLimitMiddleware:
    """Pure ASGI middleware: reject request bodies larger than ``limit_for(path)`` with 413."""

    def __init__(self, app: ASGIApp, limit_for: Callable[[str], int]) -> None:
        self.app = app
        self.limit_for = limit_for

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self.limit_for(scope.get("path") or "")
        declared = dict(scope.get("headers") or []).get(b"content-length")
        if declared is not None:
            try:
                too_big = int(declared) > limit
            except ValueError:
                too_big = False  # let the server/framework reject a malformed header
            if too_big:
                await _send_413(send, limit)
                return

        received = 0
        started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body") or b"")
                if received > limit:
                    raise _BodyTooLarge()
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if not started:
                await _send_413(send, limit)


async def _send_413(send: Send, limit: int) -> None:
    body = json.dumps({"detail": f"request body exceeds {limit // 1024} KB"}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": body})


def body_limits(config: AppConfig) -> Callable[[str], int]:
    enrollment = int(config.voice.enrollment.max_total_mb * MB) + MB
    consent = 2 * config.voice.enrollment.max_signature_kb * 1024 + 64 * 1024

    verification = voice_verification.MAX_CLIP_BYTES + 64 * 1024

    def limit_for(path: str) -> int:
        if path.startswith("/api/voice/enroll/"):
            return enrollment
        if path.startswith("/api/voice/profiles/") and path.endswith("/verification"):
            return verification
        if path == "/api/voice/consent":
            return consent
        return DEFAULT_BODY_LIMIT

    return limit_for


def create_app(config: AppConfig | None = None) -> FastAPI:
    """Build the API. ``config`` (tests) also overrides the :func:`deps.get_config` dependency."""
    if config is None:
        config = deps.get_config()
    check_auth_config(config)  # raises AuthConfigError for disabled auth in prod
    auth_cfg = config.api.auth
    app = FastAPI(
        title="DDI-Ai API",
        version="0.2.0",
        description="DDI-Ai course generation, runs and voice enrollment (JWT Bearer auth).",
    )
    app.state.tokens = TokenService(
        resolve_jwt_secret(config),  # raises AuthConfigError in prod without JWT_SECRET
        access_ttl=timedelta(minutes=auth_cfg.access_token_minutes),
        refresh_ttl=timedelta(days=auth_cfg.refresh_token_days),
    )
    app.state.login_limiter = SlidingWindowRateLimiter(
        auth_cfg.login_rate_limit, auth_cfg.login_rate_window_seconds
    )
    app.dependency_overrides[deps.get_config] = lambda: config
    app.include_router(auth_router.router)
    app.include_router(courses.router)
    app.include_router(runs.router)
    app.include_router(voice.router)
    app.include_router(voice_upload.router)  # task 31.2
    app.include_router(voice_verification.router)  # live verification, Req 11.2
    install_voice_data_handler(app)  # 503 voice_data_unavailable + Audit_Log entry (Req 16.9)

    @app.get("/api/health", tags=["meta"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    origins = list(config.api.cors_origins)
    if "*" in origins:
        logger.warning("api.cors_origins contains '*': any website can call this API from a browser")
    app.add_middleware(BodySizeLimitMiddleware, limit_for=body_limits(config))
    # Added last = outermost, so even 413 responses carry CORS headers. Bearer tokens, no cookies.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )
    return app


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ddi_ai.api.main", description="Run the DDI-Ai API (uvicorn).")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"bind address (default {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--profile", choices=["dev", "test", "prod"], help="config profile")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    if not _is_loopback(args.host):
        logger.warning(
            "binding the API to %s exposes it to the network; serve it behind HTTPS (no TLS here)", args.host
        )

    import uvicorn

    from ddi_ai.config.loader import load_config

    app = create_app(load_config(args.profile))
    if sys.platform == "win32":
        _serve_on_selector_loop(uvicorn, app, args.host, args.port)
    else:
        uvicorn.run(app, host=args.host, port=args.port)
    return 0


def _serve_on_selector_loop(uvicorn: Any, app: FastAPI, host: str, port: int) -> None:
    """Windows: serve on a SelectorEventLoop, because psycopg async rejects the default ProactorEventLoop.

    The policy also covers ``asyncio.run`` in background threads (``ThreadRunLauncher``
    runs the orchestrator there). Subprocess users (Playwright) go through
    :mod:`ddi_ai.utils.proactor`, which moves them onto a Proactor loop in a worker thread.
    """
    # Only called on win32 (main() checks), so install unconditionally.
    from ddi_ai.utils.proactor import install_selector_event_loop_policy

    install_selector_event_loop_policy()
    # loop="none": uvicorn must not install its own loop policy; we pick the loop below.
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, loop="none"))
    asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)


if __name__ == "__main__":
    raise SystemExit(main())
