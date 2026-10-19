"""Gunicorn settings for the API container (task 35.3).

Run: gunicorn -c gunicorn.conf.py ddi_ai.api.app:app
Everything is overridable through environment variables; no secrets live here.
"""

from __future__ import annotations

import os


def _env(name: str, default: str) -> str:
    # Empty values (e.g. "KEY=" in an env file) fall back to the default.
    return os.environ.get(name) or default


bind = _env("GUNICORN_BIND", "0.0.0.0:8080")
workers = int(_env("GUNICORN_WORKERS", "4"))
worker_class = "uvicorn.workers.UvicornWorker"
# Course generation endpoints can block for minutes; long jobs belong in Celery.
timeout = int(_env("GUNICORN_TIMEOUT", "300"))
graceful_timeout = int(_env("GUNICORN_GRACEFUL_TIMEOUT", "30"))
keepalive = int(_env("GUNICORN_KEEPALIVE", "5"))
# Recycle workers periodically to cap memory growth.
max_requests = int(_env("GUNICORN_MAX_REQUESTS", "1000"))
max_requests_jitter = int(_env("GUNICORN_MAX_REQUESTS_JITTER", "100"))

# Trust X-Forwarded-For/Proto only from these proxy IPs (client IP for rate limiting, https for HSTS).
# docker-compose.prod.yml sets "*" because the API port is only reachable on the internal network.
forwarded_allow_ips = _env("FORWARDED_ALLOW_IPS", "127.0.0.1")

accesslog = "-"
errorlog = "-"
loglevel = _env("LOG_LEVEL", "info").lower()
# Do not log query strings (may carry tokens): method, path, status, size, duration, request id.
access_log_format = '%(h)s "%(m)s %(U)s" %(s)s %(B)s %(M)sms rid=%({x-request-id}o)s'


def on_starting(server):  # noqa: ANN001 - gunicorn hook signature
    # Prometheus multiprocess mode: clear stale metric files from a previous run.
    path = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
    if path:
        os.makedirs(path, exist_ok=True)
        for name in os.listdir(path):
            if name.endswith(".db"):
                os.remove(os.path.join(path, name))


def child_exit(server, worker):  # noqa: ANN001 - gunicorn hook signature
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        try:
            from prometheus_client import multiprocess

            multiprocess.mark_process_dead(worker.pid)
        except ImportError:
            pass
