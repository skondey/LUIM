"""FastAPI application factory (tasks 11.4, 28.1, 28.2; paid-access task 7.17).

Routers: auth (``/api/auth``), me (``/api/me``), access (``/api/access``),
billing (``/api/billing``), media (``/api/media``), courses (``/api/courses``), runs (``/api/runs`` +
WebSocket progress), voice (``/api/voice``, ``/api/voices``); the list is
:data:`ddi_ai.api.routers.ROUTERS`. Every route declares exactly one access
Policy (Req 7.8); :func:`~ddi_ai.access.registry.enforce_route_policies` fails
the build in dev/test when one is missing, and the default-deny middleware
refuses such routes with 403 in prod.

Security layers, outermost first (Req 16.1, 19.1-19.4, 19.7, 7.8):

1. :func:`secure_asgi` - :class:`~ddi_ai.security.headers.SecurityHeadersMiddleware`
   around the whole app, so even Starlette's 500 page carries CSP, nosniff,
   Referrer-Policy, Permissions-Policy and HSTS. Entry points (``ddi_ai.api.app:app``,
   :func:`main`) apply it; ``create_app`` returns the bare FastAPI app for tests.
2. CORS (:class:`ddi_ai.security.origins.CORSMiddleware`): exact origins from
   ``security.cors_origins`` (else ``api.cors_origins``), credentials allowed,
   never a wildcard.
3. Body size (:class:`PlatformBodyLimits`): 1 MB (``security.max_body_mb``);
   enrollment ``voice.enrollment.max_total_mb`` + 1 MB, consent twice the
   signature cap + 64 KB, live verification clip 8 MB + 64 KB, Brand_Asset
   uploads ``branding.asset_max_bytes`` + 1 MB.
4. CSRF (:class:`~ddi_ai.security.csrf.CSRFMiddleware`) for requests carrying the
   ``__Host-ddi_rt`` Session cookie.
5. Default deny (:class:`~ddi_ai.access.middleware.DefaultDenyMiddleware`),
   auditing refusals to the Audit_Log.

Errors use one envelope ``{error, message, ...}``
(:func:`~ddi_ai.security.errors.install_error_handlers`); Access_Gate refusals
are their bare body (``access_denied_handler``). Logs pass the
:class:`~ddi_ai.security.redactor.RedactingFilter`. In the prod profile the
production secret check runs first (``enforce_or_exit``) and the OpenAPI docs
are off; elsewhere ``/docs`` gets a CSP that allows the Swagger UI assets.

Before any route is built, ``create_app`` loads the Default_Branding and checks the
Allowed_Font_List font files (:func:`ddi_ai.branding.startup.check_branding_startup`,
file-only); a failure stops the app with the file, field and reason (Req 3.5, 31.9). The
loaded defaults are ``app.state.default_branding``.

Database and Redis wiring (JWT keyring, AuthService, bootstrap Admin, Branding_Service) runs
at startup (:func:`ddi_ai.api.wiring.startup`), never at import or build time, so
``create_app`` works offline. TLS is not handled here: terminate HTTPS in front.

Run (needs ``python-multipart`` and ``uvicorn`` from requirements.txt)::

    python -m ddi_ai.api.main --profile dev            # http://127.0.0.1:8000
    uvicorn ddi_ai.api.app:app --host 127.0.0.1 --port 8000   # not on Windows

On Windows use ``python -m ddi_ai.api.main``: it serves on a SelectorEventLoop,
which psycopg async needs (raw uvicorn picks the ProactorEventLoop there).
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import logging
import re
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, MutableMapping, Sequence
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

from fastapi import Depends, FastAPI
from starlette.requests import HTTPConnection

from ddi_ai.access.gate import (
    AccessDenied,
    Gate,
    GateUnavailable,
    TokenInvalid,
    access_denied_handler,
    get_gate,
)
from ddi_ai.access.middleware import DefaultDenyMiddleware
from ddi_ai.access.registry import PUBLIC, attach_policy, enforce_route_policies, policy
from ddi_ai.api import deps, wiring
from ddi_ai.api.auth import SlidingWindowRateLimiter, TokenService, check_auth_config, resolve_jwt_secret
from ddi_ai.api.catalogue import ConfigCatalogue
from ddi_ai.api.routers import ROUTERS, access, billing, branding, media, voice_verification
from ddi_ai.api.routers.auth import AuthRateLimits
from ddi_ai.api.voice_data import install_voice_data_handler
from ddi_ai.branding.startup import check_branding_startup
from ddi_ai.config.schema import AppConfig
from ddi_ai.security.csrf import CSRFMiddleware
from ddi_ai.security.errors import install_error_handlers, secret_values_from_config
from ddi_ai.security.headers import SecurityHeadersMiddleware
from ddi_ai.security.origins import CORSMiddleware, parse_origin
from ddi_ai.security.redactor import install_redacting_filter
from ddi_ai.security.validation import BodySizeLimitMiddleware, body_limits_from_config

logger = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
MB = 1024 * 1024

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

DOCS_URL = "/docs"
REDOC_URL = "/redoc"
OPENAPI_URL = "/openapi.json"
# Development only: the Swagger UI / ReDoc pages load their assets from a CDN and use
# inline scripts, which the platform CSP blocks. Only these paths get this policy.
DOCS_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data: https://fastapi.tiangolo.com https://cdn.redoc.ly; "
    "worker-src 'self' blob:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)


# ================================================================ body limits


class PlatformBodyLimits(BodySizeLimitMiddleware):
    """:class:`~ddi_ai.security.validation.BodySizeLimitMiddleware` with per-route caps.

    ``overrides`` are ``(regex, limit)`` pairs matched in full against the path,
    checked before the default limit and the upload exemptions.
    """

    def __init__(self, app: ASGIApp, *, overrides: Iterable[tuple[str, int]] = (), **kwargs: Any) -> None:
        super().__init__(app, **kwargs)
        self.overrides = tuple((re.compile(pattern), int(limit)) for pattern, limit in overrides)

    def limit_for(self, path: str) -> int | None:
        for pattern, limit in self.overrides:
            if pattern.fullmatch(path):
                return limit
        return super().limit_for(path)


def body_limits(config: AppConfig) -> dict[str, Any]:
    """``PlatformBodyLimits`` kwargs: default and upload caps plus the voice route caps."""
    enrollment = int(config.voice.enrollment.max_total_mb * MB) + MB
    consent = 2 * config.voice.enrollment.max_signature_kb * 1024 + 64 * 1024
    verification = voice_verification.MAX_CLIP_BYTES + 64 * 1024
    # Brand_Asset uploads: a file just over the cap reaches the handler and gets 422
    # asset_too_large; larger bodies keep the 413 (luim design Part D, Req 23.2).
    brand_asset = int(config.branding.asset_max_bytes) + MB
    return {
        **body_limits_from_config(config),
        "overrides": (
            (r"/api/voice/enroll/.+", enrollment),
            (r"/api/voice/profiles/[^/]+/verification", verification),
            (r"/api/voice/consent", consent),
            (re.escape(billing.WEBHOOK_PATH), billing.WEBHOOK_MAX_BODY_BYTES),
            *((pattern, brand_asset) for pattern in branding.ASSET_UPLOAD_PATTERNS),
        ),
    }


# ================================================================ security headers


class SecureASGI:
    """Outermost ASGI wrapper: security headers on every response (Req 16.1, 19.1).

    ``docs_paths`` (development only) get :data:`DOCS_CONTENT_SECURITY_POLICY`
    instead of the platform CSP. Attribute access falls through to the wrapped
    app (``state``, ``dependency_overrides``, ``routes``).
    """

    def __init__(self, app: ASGIApp, *, docs_paths: Iterable[str] = ()) -> None:
        self.app = app
        self._secured = SecurityHeadersMiddleware(app)
        self._docs = frozenset(docs_paths)

    def __getattr__(self, name: str) -> Any:
        if name in ("app", "_secured", "_docs"):  # not set yet (e.g. during copy): no recursion
            raise AttributeError(name)
        return getattr(self.app, name)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") not in self._docs:
            await self._secured(scope, receive, send)
            return
        relaxed = DOCS_CONTENT_SECURITY_POLICY.encode("latin-1")

        async def docs_send(message: Message) -> None:
            if message.get("type") == "http.response.start":
                message["headers"] = [
                    (k, relaxed if bytes(k).lower() == b"content-security-policy" else v)
                    for k, v in message.get("headers") or ()
                ]
            await send(message)

        await self._secured(scope, receive, docs_send)


def _docs_paths(app: FastAPI) -> list[str]:
    paths = [app.docs_url, app.redoc_url, app.openapi_url, app.swagger_ui_oauth2_redirect_url]
    return [p for p in paths if p and app.docs_url is not None]


def secure_asgi(app: FastAPI) -> SecureASGI:
    """Wrap ``app`` with the security headers (use for every served app)."""
    return SecureASGI(app, docs_paths=_docs_paths(app))


# ================================================================ helpers


def cors_origins(config: AppConfig) -> list[str]:
    """Exact allowed origins: ``security.cors_origins``, else ``api.cors_origins``; wildcards dropped."""
    configured = config.security.cors_origins
    origins = list(configured) if configured is not None else list(config.api.cors_origins)
    allowed: list[str] = []
    for origin in origins:
        if "*" in origin or parse_origin(origin) is None:
            logger.warning("ignoring CORS origin %r: only exact scheme://host[:port] origins are allowed", origin)
            continue
        if origin not in allowed:
            allowed.append(origin)
    return allowed


def _mark_docs_public(app: FastAPI) -> None:
    """FastAPI's docs routes have no decoratable endpoint: declare them public on the route."""
    docs = {app.docs_url, app.redoc_url, app.openapi_url, app.swagger_ui_oauth2_redirect_url} - {None}
    for route in app.routes:
        if getattr(route, "path", None) in docs:
            attach_policy(route, PUBLIC)


def _media_access_dependency() -> Callable[..., Awaitable[media.MediaAccess]]:
    async def gate_media_access(conn: HTTPConnection, gate: Gate | None = Depends(get_gate)) -> media.MediaAccess:
        """The media routes' caller from the Access_Gate (anonymous on a bad token; 503 if the Gate fails)."""
        if gate is None:
            return media.MediaAccess(subject=None)
        try:
            subject = await gate.subject_for(conn)
        except TokenInvalid:
            return media.MediaAccess(subject=None)
        except GateUnavailable:
            raise AccessDenied.unavailable() from None
        return media.MediaAccess(subject=subject if subject.authenticated else None)

    return gate_media_access


def _lifespan(config: AppConfig) -> Callable[[FastAPI], Any]:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await wiring.startup(app, config)
        # Routes added after create_app (build_app's probes) are covered too.
        enforce_route_policies(app, profile=config.profile)
        yield

    return lifespan


# ================================================================ factory


def _warn_without_research_contact(config: AppConfig) -> None:
    """Startup warning when the research User-Agent has neither a contact nor a public URL (Req 4.8)."""
    from ddi_ai.research.search import research_contact

    if research_contact(config) is None:
        logger.warning(
            "research.user_agent_contact and app.public_base_url are both unset: the research "
            "User-Agent carries no contact address"
        )


def create_app(config: AppConfig | None = None) -> FastAPI:
    """Build the API. ``config`` (tests) also overrides the :func:`deps.get_config` dependency.

    Opens no database or Redis connection (see :mod:`ddi_ai.api.wiring`).
    """
    if config is None:
        config = deps.get_config()
    check_auth_config(config)  # raises AuthConfigError for disabled auth in prod
    jwt_secret = resolve_jwt_secret(config)  # raises AuthConfigError in prod without JWT_SECRET
    if config.profile == "prod":
        from ddi_ai.security.secrets_check import enforce_or_exit

        enforce_or_exit(config)  # exits non-zero naming each failing secret (Req 16.5)
    install_redacting_filter()  # root, Celery, uvicorn and gunicorn loggers (Req 20.3)
    # Default_Branding file and images, Allowed_Font_List font files: file-only, before any
    # route is built. A failure is logged (path, field, reason) and raised (Req 3.5, 31.9).
    default_branding = check_branding_startup(config)

    _warn_without_research_contact(config)  # research User-Agent carries no contact (Req 4.8)

    docs = config.profile != "prod"
    auth_cfg = config.api.auth
    app = FastAPI(
        title=f"{config.app.name} API",
        version="0.3.0",
        description=f"{config.app.name} course generation, runs, voice studio and accounts.",
        docs_url=DOCS_URL if docs else None,
        redoc_url=REDOC_URL if docs else None,
        openapi_url=OPENAPI_URL if docs else None,
        lifespan=_lifespan(config),
    )
    _mark_docs_public(app)

    app.state.config = config
    app.state.default_branding = default_branding  # BrandingService is built at startup (wiring)
    app.state.tokens = TokenService(
        jwt_secret,
        access_ttl=timedelta(minutes=auth_cfg.access_token_minutes),
        refresh_ttl=timedelta(days=auth_cfg.refresh_token_days),
    )
    # Legacy change-password limit (task 28.2); the auth routes use auth_rate_limiter.
    app.state.login_limiter = SlidingWindowRateLimiter(auth_cfg.login_rate_limit, auth_cfg.login_rate_window_seconds)
    app.state.auth_limits = AuthRateLimits.from_config(config)
    app.state.csrf_key = wiring.csrf_key_from_config(config)
    app.state.access_gate = wiring.build_gate(config, app.state.tokens)
    catalogue = ConfigCatalogue.from_config(config)
    app.state.catalogue = catalogue

    app.dependency_overrides[deps.get_config] = lambda: config
    app.dependency_overrides[media.get_media_access] = _media_access_dependency()
    app.dependency_overrides[media.get_media_catalogue] = lambda: app.state.catalogue
    app.dependency_overrides[access.get_access_catalogue] = lambda: app.state.catalogue

    for router in ROUTERS:
        app.include_router(router)

    @app.get("/api/health", tags=["meta"])
    @policy(PUBLIC)
    def health() -> dict[str, str]:
        return {"status": "ok"}

    install_error_handlers(app, secret_values=lambda: secret_values_from_config(config))
    app.add_exception_handler(AccessDenied, access_denied_handler)  # bare {"error": ...} bodies
    install_voice_data_handler(app)  # 503 voice_data_unavailable + Audit_Log entry (Req 16.9)

    origins = cors_origins(config)
    # add_middleware puts the last one outermost: CORS -> body size -> CSRF -> default deny.
    app.add_middleware(DefaultDenyMiddleware, audit=wiring.access_audit_sink(app.state))
    app.add_middleware(
        CSRFMiddleware,
        key=app.state.csrf_key,
        allowlist=origins,
        resolve_session_id=wiring.session_resolver(app.state),
    )
    app.add_middleware(PlatformBodyLimits, **body_limits(config))
    app.add_middleware(CORSMiddleware, allowlist=origins)

    enforce_route_policies(app, profile=config.profile)  # fail fast in dev/test (Req 7.8)
    return app


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ddi_ai.api.main", description="Run the LUIM API (uvicorn).")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"bind address (default {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--profile", choices=["dev", "test", "prod"], help="config profile")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    install_redacting_filter()
    if not _is_loopback(args.host):
        logger.warning(
            "binding the API to %s exposes it to the network; serve it behind HTTPS (no TLS here)", args.host
        )

    import uvicorn

    from ddi_ai.config.loader import load_config

    app = secure_asgi(create_app(load_config(args.profile)))
    if sys.platform == "win32":
        _serve_on_selector_loop(uvicorn, app, args.host, args.port)
    else:
        uvicorn.run(app, host=args.host, port=args.port)
    return 0


def _serve_on_selector_loop(uvicorn: Any, app: Any, host: str, port: int) -> None:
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


__all__ = [
    "DOCS_CONTENT_SECURITY_POLICY",
    "PlatformBodyLimits",
    "SecureASGI",
    "body_limits",
    "cors_origins",
    "create_app",
    "main",
    "secure_asgi",
]


if __name__ == "__main__":
    raise SystemExit(main())
