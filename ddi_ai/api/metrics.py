"""Prometheus metrics (task 33.2).

``prometheus-client`` is optional (listed in requirements-prod.txt). Without it
every recorder is a no-op and ``/metrics`` answers 503, so dev and tests work
unchanged.

Metric names:

* ``ddi_http_requests_total{method,route,status}``
* ``ddi_http_request_duration_seconds{method,route}`` (histogram)
* ``ddi_run_phase_duration_seconds{phase}`` (histogram; course runs take minutes to hours)
* ``ddi_run_failures_total{phase}``
* ``ddi_llm_cost_usd_total{model}``

``observe_phase`` / ``record_run_failure`` / ``add_llm_cost`` are the hooks for
the orchestrator and workers; they are not wired into ``ddi_ai/orchestrator``
yet (that package is owned by another task).
"""

from __future__ import annotations

import logging
from typing import Any

from ddi_ai.compat.legacy_names import (
    METRIC_HTTP_LATENCY,
    METRIC_HTTP_REQUESTS,
    METRIC_LLM_COST,
    METRIC_RUN_FAILURES,
    METRIC_RUN_PHASE,
)

logger = logging.getLogger(__name__)

try:  # optional dependency
    from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

    AVAILABLE = True
except ImportError:  # pragma: no cover - depends on the environment
    AVAILABLE = False
    CONTENT_TYPE_LATEST = "text/plain; version=0.0.4; charset=utf-8"

_HTTP_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300)
_PHASE_BUCKETS = (1, 5, 15, 60, 300, 900, 1800, 3600, 7200, 14400)

if AVAILABLE:
    # Module-level: one registration per process even if several apps are built (tests).
    HTTP_REQUESTS: Any = Counter(
        METRIC_HTTP_REQUESTS, "HTTP requests", ["method", "route", "status"]
    )
    HTTP_LATENCY: Any = Histogram(
        METRIC_HTTP_LATENCY, "HTTP request latency", ["method", "route"], buckets=_HTTP_BUCKETS
    )
    RUN_PHASE: Any = Histogram(
        METRIC_RUN_PHASE, "Course run phase duration", ["phase"], buckets=_PHASE_BUCKETS
    )
    RUN_FAILURES: Any = Counter(METRIC_RUN_FAILURES, "Failed course runs", ["phase"])
    LLM_COST: Any = Counter(METRIC_LLM_COST, "LLM spend in USD", ["model"])


def observe_http(method: str, route: str, status: int, seconds: float) -> None:
    if not AVAILABLE:
        return
    HTTP_REQUESTS.labels(method, route, str(status)).inc()
    HTTP_LATENCY.labels(method, route).observe(seconds)


def observe_phase(phase: str, seconds: float) -> None:
    if AVAILABLE:
        RUN_PHASE.labels(phase).observe(seconds)


def record_run_failure(phase: str) -> None:
    if AVAILABLE:
        RUN_FAILURES.labels(phase).inc()


def add_llm_cost(model: str, usd: float) -> None:
    if AVAILABLE and usd > 0:
        LLM_COST.labels(model).inc(usd)


def render() -> tuple[bytes, str]:
    """Return (body, content type) for ``/metrics``."""
    if not AVAILABLE:
        return b"prometheus-client not installed\n", "text/plain; charset=utf-8"
    return generate_latest(), CONTENT_TYPE_LATEST
