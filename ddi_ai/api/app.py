"""Production ASGI entrypoint (tasks 35.1, 35.4, 33.2, 33.4).

Wraps :func:`ddi_ai.api.main.create_app` (routers, CORS, JWT auth, body limits)
with the edge concerns a public deployment needs:

* ``X-Request-ID`` on every response (a safe incoming id is reused, else a new one)
* JSON 500 body for unhandled errors (no traceback leaks; the request id is included)
* security headers: nosniff, ``X-Frame-Options: DENY``, ``Referrer-Policy``,
  ``Content-Security-Policy: default-src 'none'`` (not on ``/docs``/``/redoc``),
  HSTS only when the request arrived over HTTPS
* global rate limit per client IP (``DDI_RATE_LIMIT_PER_MINUTE``, default 100).
  In-memory per process, so with N gunicorn workers the effective ceiling is
  up to N x the limit. ``/health``, ``/ready`` and ``/metrics`` are exempt.
* optional API keys: ``DDI_API_KEYS`` = comma-separated **sha256 hex digests** of
  the keys (never the raw keys). A request that sends ``X-API-Key`` must match
  one, else 401. With ``DDI_API_KEY_REQUIRED=true`` every ``/api/*`` request
  needs a valid key or a Bearer token. API keys are a gateway credential layered
  on top of JWT; they do not log a user in.
* ``/health`` (liveness), ``/ready`` (Postgres, Redis, storage via
  :mod:`ddi_ai.utils.healthcheck`; 503 if any fails), ``/metrics`` (Prometheus,
  only if ``prometheus-client`` is installed; set ``PROMETHEUS_MULTIPROC_DIR``
  under gunicorn so all workers are aggregated). Block ``/metrics`` at the
  reverse proxy: it is unauthenticated.

Run::

    uvicorn ddi_ai.api.app:app --host 0.0.0.0 --port 8080
    gunicorn -c gunicorn.conf.py ddi_ai.api.app:app

``app`` is built lazily on first attribute access (PEP 562), so importing this
module (tests, tooling) does not load config or require secrets.

Generate a key and its hash::

    python -c "import secrets,hashlib;k=secrets.token_urlsafe(32);print(k, hashlib.sha256(k.encode()).hexdigest())"
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import math
import os
import re
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from starlette.concurrency import run_in_threadpool

from ddi_ai.api.auth import SlidingWindowRateLimiter
from ddi_ai.api.main import create_app
from ddi_ai.config.schema import AppConfig

logger = logging.getLogger(__name__)

REQUEST_ID_HEADER = "X-Request-ID"
API_KEY_HEADER = "X-API-Key"
DEFAULT_RATE_LIMIT_PER_MINUTE = 100
EXEMPT_PATHS = frozenset({"/health", "/ready", "/metrics", "/api/health"})
DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")

ReadinessCheck = tuple[str, Callable[[], Any]]


# ------------------------------------------------------------------ helpers


def hash_api_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def parse_api_key_hashes(value: str | None) -> list[str]:
    """``DDI_API_KEYS`` -> list of sha256 hex digests; malformed entries are dropped with a warning."""
    hashes: list[str] = []
    for item in (value or "").split(","):
        item = item.strip().lower()
        if not item:
            continue
        if _SHA256_HEX.match(item):
            hashes.append(item)
        else:
            logger.warning("Ignoring DDI_API_KEYS entry that is not a sha256 hex digest")
    return hashes


def api_key_valid(raw: str, hashes: Sequence[str]) -> bool:
    digest = hash_api_key(raw)
    # Compare against every hash so timing does not reveal which (if any) matched.
    matched = False
    for expected in hashes:
        matched |= hmac.compare_digest(digest, expected)
    return matched


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _request_id(request: Request) -> str:
    incoming = request.headers.get(REQUEST_ID_HEADER, "")
    return incoming if _SAFE_REQUEST_ID.match(incoming) else uuid.uuid4().hex


def _is_https(request: Request) -> bool:
    # uvicorn rewrites the scheme from X-Forwarded-Proto for trusted proxies (forwarded_allow_ips).
    return request.url.scheme == "https"


def apply_security_headers(request: Request, response: Response) -> None:
    headers = response.headers
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("X-Frame-Options", "DENY")
    headers.setdefault("Referrer-Policy", "no-referrer")
    if not request.url.path.startswith(DOCS_PATHS):
        headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
    if _is_https(request):
        headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")


def default_readiness_checks() -> list[ReadinessCheck]:
    from ddi_ai.config.settings import get_settings
    from ddi_ai.utils import healthcheck

    def bind(fn: Callable[[Any], str]) -> Callable[[], str]:
        return lambda: fn(get_settings())

    return [
        ("postgres", bind(healthcheck.check_postgres)),
        ("redis", bind(healthcheck.check_redis)),
        ("storage", bind(healthcheck.check_storage)),
    ]


class _Metrics:
    """HTTP counters/histogram; a no-op when prometheus-client is not installed."""

    def __init__(self) -> None:
        try:
            import prometheus_client as prom
        except ImportError:
            self.prom = None
            return
        self.prom = prom
        self.registry = prom.CollectorRegistry()
        self.requests = prom.Counter(
            "http_requests_total", "HTTP requests", ["method", "route", "status"], registry=self.registry
        )
        self.latency = prom.Histogram(
            "http_request_duration_seconds",
            "HTTP request latency",
            ["method", "route"],
            buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300),
            registry=self.registry,
        )

    @property
    def enabled(self) -> bool:
        return self.prom is not None

    def observe(self, method: str, route: str, status: int, seconds: float) -> None:
        if self.prom is None:
            return
        self.requests.labels(method, route, str(status)).inc()
        self.latency.labels(method, route).observe(seconds)

    def render(self) -> tuple[bytes, str]:
        prom = self.prom
        assert prom is not None
        if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
            from prometheus_client import multiprocess

            registry = prom.CollectorRegistry()
            multiprocess.MultiProcessCollector(registry)
        else:
            registry = self.registry
        return prom.generate_latest(registry), prom.CONTENT_TYPE_LATEST


def _route_label(request: Request) -> str:
    route = request.scope.get("route")
    # Templated path keeps label cardinality bounded (no raw ids in labels).
    return getattr(route, "path", None) or "unmatched"


# ------------------------------------------------------------------ factory


def build_app(
    config: AppConfig | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    rate_limit_per_minute: int | None = None,
    api_key_hashes: Iterable[str] | None = None,
    api_key_required: bool | None = None,
    readiness_checks: Sequence[ReadinessCheck] | None = None,
) -> FastAPI:
    """``create_app(config)`` plus the production edge layer. Keyword args override env (tests)."""
    env = os.environ if environ is None else environ
    app = create_app(config)

    limit = rate_limit_per_minute or int(env.get("DDI_RATE_LIMIT_PER_MINUTE") or DEFAULT_RATE_LIMIT_PER_MINUTE)
    app.state.global_limiter = SlidingWindowRateLimiter(limit, 60.0)
    hashes = list(api_key_hashes) if api_key_hashes is not None else parse_api_key_hashes(env.get("DDI_API_KEYS"))
    required = api_key_required if api_key_required is not None else _truthy(env.get("DDI_API_KEY_REQUIRED"))
    if required and not hashes:
        logger.warning("DDI_API_KEY_REQUIRED is set but DDI_API_KEYS is empty: only Bearer tokens will pass")
    app.state.readiness_checks = list(readiness_checks) if readiness_checks is not None else None
    metrics = _Metrics()

    def reject(request: Request, status: int, error: str, detail: str, **headers: str) -> JSONResponse:
        return JSONResponse(
            {"error": error, "detail": detail, "request_id": request.state.request_id},
            status_code=status,
            headers=headers or None,
        )

    @app.middleware("http")
    async def edge(request: Request, call_next: Callable[[Request], Any]) -> Response:
        request.state.request_id = rid = _request_id(request)
        path = request.url.path
        started = time.perf_counter()
        response: Response | None = None

        if path not in EXEMPT_PATHS:
            client = request.client.host if request.client else "unknown"
            retry = app.state.global_limiter.hit(f"ip:{client}")
            if retry is not None:
                response = reject(
                    request, 429, "rate_limited", "Too many requests", **{"Retry-After": str(max(1, math.ceil(retry)))}
                )

        if response is None and path.startswith("/api/"):
            raw_key = request.headers.get(API_KEY_HEADER)
            if raw_key is not None:
                if not hashes or not api_key_valid(raw_key, hashes):
                    response = reject(request, 401, "invalid_api_key", "Invalid API key")
            elif required and path != "/api/health" and not request.headers.get("Authorization"):
                response = reject(request, 401, "missing_credentials", "API key or Bearer token required")

        if response is None:
            try:
                response = await call_next(request)
            except Exception:  # noqa: BLE001 - last-resort handler, logged with the request id
                logger.exception("Unhandled error request_id=%s %s %s", rid, request.method, path)
                response = reject(request, 500, "internal_error", "Internal server error")

        response.headers[REQUEST_ID_HEADER] = rid
        apply_security_headers(request, response)
        if path != "/metrics":
            metrics.observe(request.method, _route_label(request), response.status_code, time.perf_counter() - started)
        return response

    @app.get("/health", tags=["meta"], include_in_schema=False)
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready", tags=["meta"], include_in_schema=False)
    async def ready() -> JSONResponse:
        checks = app.state.readiness_checks
        if checks is None:
            checks = app.state.readiness_checks = default_readiness_checks()
        results: dict[str, str] = {}
        for name, check in checks:
            try:
                await run_in_threadpool(check)
                results[name] = "ok"
            except Exception as exc:  # noqa: BLE001 - report, never raise
                logger.warning("Readiness check %s failed: %s", name, exc)
                results[name] = "fail"  # no exception text: it may contain hostnames
        ok = all(v == "ok" for v in results.values())
        return JSONResponse({"status": "ready" if ok else "not_ready", "checks": results}, status_code=200 if ok else 503)

    @app.get("/metrics", include_in_schema=False)
    def metrics_endpoint() -> Response:
        if not metrics.enabled:
            return PlainTextResponse("prometheus-client not installed\n", status_code=404)
        body, content_type = metrics.render()
        return Response(body, media_type=content_type)

    return app


_app: FastAPI | None = None


def __getattr__(name: str) -> Any:  # PEP 562: build `app` on first use (gunicorn/uvicorn getattr it)
    global _app
    if name == "app":
        if _app is None:
            _app = build_app()
        return _app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
