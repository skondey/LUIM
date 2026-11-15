"""Stable_Legacy_Name registry (Req 34.12 to 34.14, 34.18; design I.3).

Every value here is a name from before the LUIM rename that is stored in data,
carried in queued messages or matched by systems outside the Platform. The values
are pinned. Changing one breaks queued Celery tasks, saved run checkpoints, cached
LLM responses, alert rules, Grafana dashboards, webhook receivers or log routing.
"""

from __future__ import annotations

__all__ = [
    "AUDIT_LOGGER",
    "AUTH_KEY_PREFIX",
    "CELERY_TASK_NAMES",
    "CURRENT_PACKAGE",
    "EXPORT_ARCHIVE_FORMAT",
    "GENERATE_LESSON_SCRIPT_TASK",
    "LEGACY_PACKAGE",
    "METRIC_APP_HTTP_LATENCY",
    "METRIC_APP_HTTP_REQUESTS",
    "METRIC_HTTP_LATENCY",
    "METRIC_HTTP_REQUESTS",
    "METRIC_LLM_COST",
    "METRIC_NAMES",
    "METRIC_RUN_FAILURES",
    "METRIC_RUN_PHASE",
    "PROMETHEUS_JOB",
    "RUN_KEY_PREFIX",
    "WEBHOOK_SIGNATURE_HEADER",
    "WEBHOOK_TIMESTAMP_HEADER",
    "from_legacy_path",
    "to_legacy_path",
]

# "ddi_ai" before the package move, "luim" after it.
CURRENT_PACKAGE = __name__.split(".", 1)[0]
LEGACY_PACKAGE = "ddi_ai"

# Celery (Req 34.12).
GENERATE_LESSON_SCRIPT_TASK = "ddi_ai.scripts.generate_lesson_script"
CELERY_TASK_NAMES: frozenset[str] = frozenset(
    {
        GENERATE_LESSON_SCRIPT_TASK,
        "security.alerts_tick",
        "privacy.run_deletions",
        "privacy.purge_exports",
        "privacy.retention_purge",
        "privacy.build_export",
        "privacy.export_notice",
        "branding.gc_assets",
        "billing.process_event",
        "billing.expire_entitlements",
        "billing.purge_webhook_events",
        "billing.monthly_cost_report",
        "billing.cancel_expired_approvals",
        "auth.registration_mail",
        "auth.verification_mail",
        "auth.reset_mail",
        "auth.password_changed_mail",
        "auth.lockout_mail",
    }
)

# Audit logger (Req 34.18).
AUDIT_LOGGER = "ddi_ai.access.audit"

# Privacy export archive format, written into the export manifest.
EXPORT_ARCHIVE_FORMAT = "ddi-ai-export"

# Redis key prefixes (Req 34.13).
RUN_KEY_PREFIX = "ddi:run:"
AUTH_KEY_PREFIX = "ddi:auth:"

# Publish webhook headers (Req 34.18).
WEBHOOK_SIGNATURE_HEADER = "X-DDI-Signature"
WEBHOOK_TIMESTAMP_HEADER = "X-DDI-Timestamp"

# Prometheus metrics (Req 34.18). ``METRIC_HTTP_*`` are registered in api/metrics.py;
# ``METRIC_APP_HTTP_*`` are registered by ``_Metrics`` in api/app.py.
METRIC_HTTP_REQUESTS = "ddi_http_requests_total"
METRIC_HTTP_LATENCY = "ddi_http_request_duration_seconds"
METRIC_RUN_PHASE = "ddi_run_phase_duration_seconds"
METRIC_RUN_FAILURES = "ddi_run_failures_total"
METRIC_LLM_COST = "ddi_llm_cost_usd_total"
METRIC_APP_HTTP_REQUESTS = "http_requests_total"
METRIC_APP_HTTP_LATENCY = "http_request_duration_seconds"
METRIC_NAMES: tuple[str, ...] = (
    METRIC_HTTP_REQUESTS,
    METRIC_HTTP_LATENCY,
    METRIC_RUN_PHASE,
    METRIC_RUN_FAILURES,
    METRIC_LLM_COST,
    METRIC_APP_HTTP_REQUESTS,
    METRIC_APP_HTTP_LATENCY,
)
PROMETHEUS_JOB = "ddi-api"


def _swap_package(path: str, old: str, new: str) -> str:
    """Replace the leading package segment ``old`` of ``path`` with ``new``; other paths are unchanged."""
    if path == old:
        return new
    if path.startswith(old + "."):
        return new + path[len(old) :]
    return path


def to_legacy_path(path: str) -> str:
    """Return the pre-rename form of a module or type path: ``luim.x.Y`` becomes ``ddi_ai.x.Y``."""
    return _swap_package(path, CURRENT_PACKAGE, LEGACY_PACKAGE)


def from_legacy_path(path: str) -> str:
    """Return the current form of a stored module or type path: ``ddi_ai.x.Y`` becomes ``<CURRENT_PACKAGE>.x.Y``."""
    return _swap_package(path, LEGACY_PACKAGE, CURRENT_PACKAGE)
