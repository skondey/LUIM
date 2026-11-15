"""Rename compatibility examples (luim-rebrand-and-custom-branding, task 12.4).

Covers the pinned Stable_Legacy_Names of design I.3 and Table I-2, the legacy path helpers, the
profile order of ``resolve_profile`` and the console scripts in ``pyproject.toml``.
"""

from __future__ import annotations

import importlib
import tomllib
from pathlib import Path

import pytest

from ddi_ai.compat import legacy_names
from ddi_ai.compat.legacy_names import (
    AUDIT_LOGGER,
    AUTH_KEY_PREFIX,
    CELERY_TASK_NAMES,
    CURRENT_PACKAGE,
    EXPORT_ARCHIVE_FORMAT,
    GENERATE_LESSON_SCRIPT_TASK,
    LEGACY_PACKAGE,
    METRIC_APP_HTTP_LATENCY,
    METRIC_APP_HTTP_REQUESTS,
    METRIC_HTTP_LATENCY,
    METRIC_HTTP_REQUESTS,
    METRIC_LLM_COST,
    METRIC_NAMES,
    METRIC_RUN_FAILURES,
    METRIC_RUN_PHASE,
    PROMETHEUS_JOB,
    RUN_KEY_PREFIX,
    WEBHOOK_SIGNATURE_HEADER,
    WEBHOOK_TIMESTAMP_HEADER,
    from_legacy_path,
    to_legacy_path,
)
from ddi_ai.config.loader import resolve_profile

REPO_ROOT = Path(__file__).resolve().parents[2]

PINNED_METRIC_NAMES = frozenset(
    {
        "ddi_http_requests_total",
        "ddi_http_request_duration_seconds",
        "ddi_run_phase_duration_seconds",
        "ddi_run_failures_total",
        "ddi_llm_cost_usd_total",
        "http_requests_total",
        "http_request_duration_seconds",
    }
)


def test_table_i2_registry_constants_equal_their_pinned_values() -> None:
    assert LEGACY_PACKAGE == "ddi_ai"
    assert GENERATE_LESSON_SCRIPT_TASK == "ddi_ai.scripts.generate_lesson_script"
    assert AUDIT_LOGGER == "ddi_ai.access.audit"
    assert EXPORT_ARCHIVE_FORMAT == "ddi-ai-export"
    assert RUN_KEY_PREFIX == "ddi:run:"
    assert AUTH_KEY_PREFIX == "ddi:auth:"
    assert WEBHOOK_SIGNATURE_HEADER == "X-DDI-Signature"
    assert WEBHOOK_TIMESTAMP_HEADER == "X-DDI-Timestamp"
    assert METRIC_HTTP_REQUESTS == "ddi_http_requests_total"
    assert METRIC_HTTP_LATENCY == "ddi_http_request_duration_seconds"
    assert METRIC_RUN_PHASE == "ddi_run_phase_duration_seconds"
    assert METRIC_RUN_FAILURES == "ddi_run_failures_total"
    assert METRIC_LLM_COST == "ddi_llm_cost_usd_total"
    assert METRIC_APP_HTTP_REQUESTS == "http_requests_total"
    assert METRIC_APP_HTTP_LATENCY == "http_request_duration_seconds"
    assert PROMETHEUS_JOB == "ddi-api"


def test_lesson_script_task_is_in_the_pinned_celery_registry() -> None:
    assert GENERATE_LESSON_SCRIPT_TASK in CELERY_TASK_NAMES


def test_metric_names_are_the_seven_pinned_names_without_duplicates() -> None:
    assert len(METRIC_NAMES) == 7
    assert set(METRIC_NAMES) == PINNED_METRIC_NAMES


@pytest.mark.skipif(CURRENT_PACKAGE != LEGACY_PACKAGE, reason="identity holds while the package is ddi_ai")
@pytest.mark.parametrize("path", ["ddi_ai", "ddi_ai.access.audit", "ddi_ai.llm.Plan", "ddi_aix.module", "other.pkg.Type"])
def test_legacy_path_helpers_are_identities_while_the_package_is_ddi_ai(path: str) -> None:
    assert to_legacy_path(path) == path
    assert from_legacy_path(path) == path


def test_legacy_path_helpers_swap_the_package_once_it_is_luim(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(legacy_names, "CURRENT_PACKAGE", "luim")
    assert to_legacy_path("luim.llm.Plan") == "ddi_ai.llm.Plan"
    assert to_legacy_path("luim") == "ddi_ai"
    assert to_legacy_path("luimx.module") == "luimx.module"
    assert from_legacy_path("ddi_ai.llm.Plan") == "luim.llm.Plan"
    assert from_legacy_path("ddi_ai") == "luim"
    assert from_legacy_path("ddi_aix.module") == "ddi_aix.module"


@pytest.mark.parametrize(
    ("profile", "env", "expected"),
    [
        # The profile argument wins over every variable.
        ("prod", {"LUIM_PROFILE": "test", "LUIM_DEFAULT_PROFILE": "dev", "ENVIRONMENT": "test"}, "prod"),
        # LUIM_PROFILE comes next, then LUIM_DEFAULT_PROFILE, then ENVIRONMENT.
        (None, {"LUIM_PROFILE": "test", "LUIM_DEFAULT_PROFILE": "prod", "ENVIRONMENT": "production"}, "test"),
        (None, {"LUIM_DEFAULT_PROFILE": "prod", "ENVIRONMENT": "testing"}, "prod"),
        (None, {"ENVIRONMENT": "production"}, "prod"),
        (None, {"ENVIRONMENT": "development"}, "dev"),
        # A blank variable counts as unset.
        (None, {"LUIM_PROFILE": " ", "LUIM_DEFAULT_PROFILE": "test"}, "test"),
        (None, {}, "dev"),
    ],
)
def test_resolve_profile_order_uses_luim_default_profile(
    profile: str | None, env: dict[str, str], expected: str
) -> None:
    assert resolve_profile(profile, env) == expected


def _script_targets() -> dict[str, str]:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return data["project"]["scripts"]


def test_pyproject_declares_the_luim_and_ddi_scripts() -> None:
    assert {"luim", "ddi"} <= set(_script_targets())


@pytest.mark.parametrize("name", ["luim", "ddi"])
def test_script_target_is_a_callable_inside_the_package(name: str) -> None:
    module_name, _, attribute = _script_targets()[name].partition(":")
    assert module_name.split(".")[0] == CURRENT_PACKAGE
    assert attribute == "main"
    assert callable(getattr(importlib.import_module(module_name), attribute))
