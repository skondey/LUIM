"""CPU / memory sampling for run logs (task 31.6, Req 17.6).

Uses ``psutil`` when installed (optional dependency); otherwise sampling is a
no-op and returns ``None``.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("ddi_ai.cache.resources")

try:  # optional
    import psutil  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover - depends on the environment
    psutil = None  # type: ignore[assignment]


def sample_resources() -> dict[str, float] | None:
    """``{cpu_percent, memory_percent, rss_mb, available_mb}`` or ``None`` without psutil."""
    if psutil is None:
        return None
    try:
        proc = psutil.Process()
        vm = psutil.virtual_memory()
        return {
            "cpu_percent": float(psutil.cpu_percent(interval=None)),
            "memory_percent": float(vm.percent),
            "rss_mb": round(proc.memory_info().rss / 2**20, 1),
            "available_mb": round(vm.available / 2**20, 1),
        }
    except Exception as exc:  # sampling must never break a run
        logger.debug("resource sampling failed: %s", exc)
        return None


def log_resources(run: Any, stage: str, sampler=sample_resources) -> dict[str, float] | None:
    """Append a ``resource sample`` entry to ``run.logs`` (GenerationRun.log). No-op without data."""
    sample = sampler()
    if sample is None:
        return None
    run.log("resource sample", level="DEBUG", stage=stage, **sample)
    return sample


__all__ = ["log_resources", "sample_resources"]
