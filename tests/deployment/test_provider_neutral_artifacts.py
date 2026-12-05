"""Static checks for the provider-neutral deployment handoff.

These tests inspect committed text only.  They deliberately do not invoke Docker,
contact managed services, or require deployment credentials.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PATH = REPO_ROOT / "docker-compose.provider-neutral.yml"
CADDY_PATH = REPO_ROOT / "Caddyfile"
CONTRACT_PATH = REPO_ROOT / "docs" / "deployment" / "provider-neutral.md"

BACKEND_SERVICES = ("api", "worker", "beat")
SECRET_ENV_KEYS = (
    "DATABASE_URL",
    "REDIS_URL",
    "S3_ACCESS_KEY",
    "S3_SECRET_KEY",
    "JWT_SECRET",
    "SECRET_KEY",
    "LUIM_SIGNING_KEY",
    "LUIM_DATA_KEK",
    "LUIM_INDEX_KEY",
    "STRIPE_SECRET_KEY",
    "STRIPE_WEBHOOK_SECRET",
)


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    """Load the provider-neutral Compose document without interpolation."""

    return yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def caddyfile() -> str:
    return CADDY_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def contract() -> str:
    return CONTRACT_PATH.read_text(encoding="utf-8")


def _service_environment(compose: dict[str, Any], service: str) -> dict[str, Any]:
    """Return the service's resolved YAML environment, including anchor merges."""

    environment = compose["services"][service]["environment"]
    assert isinstance(environment, dict)
    return environment


def test_provider_neutral_stack_has_required_units(compose: dict[str, Any]) -> None:
    services = compose["services"]

    assert {"frontend", "api", "worker", "beat"} <= services.keys()
    assert "postgres" not in services
    assert "redis" not in services


def test_provider_neutral_stack_runs_one_beat(compose: dict[str, Any]) -> None:
    services = compose["services"]
    beat_services = [name for name in services if name == "beat"]

    assert beat_services == ["beat"]
    beat = services["beat"]
    assert beat["deploy"]["replicas"] == 1
    assert beat["command"][0:4] == ["celery", "-A", "luim.workers.celery_app", "beat"]


def test_backend_units_have_no_publicly_published_ports(compose: dict[str, Any]) -> None:
    services = compose["services"]

    for service in BACKEND_SERVICES:
        assert "ports" not in services[service], f"{service} must stay behind HTTPS ingress"

    assert services["caddy"]["ports"] == ["80:80", "443:443", "443:443/udp"]


def test_backend_uses_external_database_redis_and_durable_storage(
    compose: dict[str, Any],
) -> None:
    for service in BACKEND_SERVICES:
        environment = _service_environment(compose, service)
        assert environment["DATABASE_URL"].startswith("${DATABASE_URL:")
        assert environment["REDIS_URL"].startswith("${REDIS_URL:")
        assert environment["STORAGE_BACKEND"] == "s3"
        assert environment["S3_ENDPOINT"].startswith("${S3_ENDPOINT:")
        assert environment["S3_BUCKET"].startswith("${S3_BUCKET:")

    app = compose["x-app"]
    assert "postgres" not in compose["services"]
    assert "redis" not in compose["services"]
    assert any("/app/storage" in mount for mount in app["tmpfs"])
    assert any("/tmp/luim-storage" in mount for mount in app["tmpfs"])


def test_secret_values_are_injected_as_operator_variables(
    compose: dict[str, Any],
    caddyfile: str,
    contract: str,
) -> None:
    for service in BACKEND_SERVICES:
        environment = _service_environment(compose, service)
        for key in SECRET_ENV_KEYS:
            value = environment[key]
            assert isinstance(value, str)
            assert value.startswith(f"${{{key}:")
            assert not value.startswith(f"${{{key}:test")
            assert not value.startswith(f"${{{key}:change")

    artifacts = "\n".join((COMPOSE_PATH.read_text(encoding="utf-8"), caddyfile, contract))
    committed_secret_patterns = (
        r"(?i)\b(?:sk_live|sk_test|whsec)_[A-Za-z0-9]+",
        r"(?i)\bAKIA[0-9A-Z]{16}\b",
        r"(?i)\b(?:postgres(?:ql)?|rediss?)://[^\s\"']+:[^\s\"']+@",
    )
    for pattern in committed_secret_patterns:
        assert re.search(pattern, artifacts) is None, pattern

    assert "[OPERATOR_SECRET:" in contract
    assert "${JWT_SECRET:?set JWT_SECRET}" in artifacts


def test_ingress_represents_api_websocket_and_health_routes(
    caddyfile: str, contract: str
) -> None:
    assert re.search(r"@api\s+path\s+/api/\*\s+/health\s+/ready", caddyfile)
    assert "reverse_proxy api:8080" in caddyfile
    assert "/api/runs/{id}/events" in contract
    assert re.search(r"(?i)websocket.{0,120}(upgrade|wss)|upgrade.{0,120}websocket", contract)
    assert "/health" in contract
    assert "/ready" in contract
