"""Compose and upgrade-section examples (luim-rebrand-and-custom-branding, task 12.9).

Covers Requirement 34.9 (image, container, network and interpolation names), Requirement 34.10 (named volumes and
bind-mount sources) and Requirement 34.11 (the upgrade section of DEPLOYMENT_GUIDE.md). The compose files are
parsed with PyYAML. Legacy names are assembled at run time.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
OLD_HY = "ddi" + "-ai"
UPGRADE_HEADING = f"## Upgrading from the {OLD_HY} names"
SECURE_ROOT = "${LUIM_SECURE_ROOT:-${DDI_SECURE_ROOT:-/srv/ddi-secure}}"
IMAGE_TAG = "${LUIM_IMAGE_TAG:-${DDI_IMAGE_TAG:-latest}}"


def _text(name: str) -> str:
    return (REPO_ROOT / name).read_text(encoding="utf-8")


def _load(name: str) -> dict:
    return yaml.safe_load(_text(name))


def test_local_compose_renames_service_images_and_container_names():
    doc = _load("docker-compose.yml")

    assert doc["services"]["postgres"]["image"] == "pgvector/pgvector:pg16"
    assert doc["services"]["redis"]["image"] == "redis:7-alpine"
    assert doc["services"]["postgres"]["container_name"] == "luim-postgres"
    assert doc["services"]["redis"]["container_name"] == "luim-redis"
    assert set(doc["volumes"]) == {"postgres_data", "redis_data"}
    assert doc["services"]["postgres"]["volumes"] == ["postgres_data:/var/lib/postgresql/data"]
    assert doc["services"]["redis"]["volumes"] == ["redis_data:/data"]


def test_prod_compose_images_networks_and_named_volumes():
    doc = _load("docker-compose.prod.yml")

    assert doc["x-app"]["image"] == f"luim:{IMAGE_TAG}"
    assert doc["services"]["frontend"]["image"] == f"luim-frontend:{IMAGE_TAG}"
    assert doc["networks"]["edge"]["name"] == "luim-edge"
    assert doc["networks"]["backend"]["name"] == "luim-backend"
    assert set(doc["volumes"]) == {"caddy_data", "caddy_config"}


def test_prod_bind_mounts_stay_under_the_secure_root_with_unchanged_folders():
    text = _text("docker-compose.prod.yml")

    folders = set(re.findall(re.escape(SECURE_ROOT) + r"/(\w+)", text))

    assert folders == {"postgres", "redis", "storage", "backups"}


def test_prod_interpolation_reads_luim_names_before_ddi_names():
    text = _text("docker-compose.prod.yml")

    assert SECURE_ROOT in text
    assert f"${{LUIM_IMAGE_TAG:-${{DDI_IMAGE_TAG:-latest}}}}" in text
    assert "${LUIM_DOMAIN:-${DDI_DOMAIN:?set LUIM_DOMAIN}}" in text


@pytest.mark.parametrize(
    "name", ["docker-compose.yml", "docker-compose.prod.yml", "docker-compose.monitoring.yml"]
)
def test_no_interpolation_reads_a_ddi_name_without_a_luim_name_first(name: str):
    assert not re.search(r"(?<!:-)\$\{DDI_", _text(name))


def test_monitoring_compose_joins_the_renamed_edge_network_and_keeps_its_volumes():
    doc = _load("docker-compose.monitoring.yml")

    assert doc["services"]["prometheus"]["image"] == "prom/prometheus:v2.55.1"
    assert doc["services"]["alertmanager"]["image"] == "prom/alertmanager:v0.27.0"
    assert doc["services"]["grafana"]["image"] == "grafana/grafana:11.3.0"
    assert doc["networks"]["monitoring"]["name"] == "luim-monitoring"
    assert doc["networks"]["luim-edge"]["external"] is True
    assert doc["services"]["prometheus"]["networks"] == ["luim-edge", "monitoring"]
    assert set(doc["volumes"]) == {"prometheus_data", "grafana_data"}
    assert (
        "./monitoring/grafana-dashboard.json:/var/lib/grafana/dashboards/luim.json:ro"
        in doc["services"]["grafana"]["volumes"]
    )


def _upgrade_section() -> str:
    text = _text("DEPLOYMENT_GUIDE.md")
    start = text.index(UPGRADE_HEADING)
    end = text.find("\n## ", start + 1)
    return text[start:] if end == -1 else text[start:end]


@pytest.mark.parametrize(
    "phrase",
    [
        "Existing env files work without edits.",
        "they are deprecated",
        "logs a warning",
        "### The `luim` command and the `ddi` alias",
        "The `ddi` command still runs.",
        "COMPOSE_PROJECT_NAME",
        "`LUIM_SECURE_ROOT`",
        "`/srv/ddi-secure`",
        "Take the backup",
        "row count",
        "DBSIZE",
        "Copy each named volume",
        "Compare the copies with the originals",
        "Start the renamed stack only when every count matches.",
    ],
)
def test_upgrade_section_contains_the_req_34_11_item(phrase: str):
    assert phrase in _upgrade_section()


@pytest.mark.parametrize(
    ("previous", "current"),
    [
        ("`DDI__<SECTION>__<KEY>`", "`LUIM__<SECTION>__<KEY>`"),
        ("`DDI_PROFILE`", "`LUIM_PROFILE`"),
        ("`DDI_CONFIG_DIR`", "`LUIM_CONFIG_DIR`"),
        ("`DDI_DATA_KEK`", "`LUIM_DATA_KEK`"),
        ("`DDI_INDEX_KEY`", "`LUIM_INDEX_KEY`"),
        ("`DDI_SIGNING_KEY`", "`LUIM_SIGNING_KEY`"),
        ("`DDI_WEBHOOK_SECRET`", "`LUIM_WEBHOOK_SECRET`"),
        ("`DDI_API_KEYS`", "`LUIM_API_KEYS`"),
        ("`DDI_API_KEY_REQUIRED`", "`LUIM_API_KEY_REQUIRED`"),
        ("`DDI_RATE_LIMIT_PER_MINUTE`", "`LUIM_RATE_LIMIT_PER_MINUTE`"),
        ("`DDI_GEOIP_CITY_DB`", "`LUIM_GEOIP_CITY_DB`"),
        ("`DDI_E2E`", "`LUIM_E2E`"),
        ("`DDI_E2E_UI_URL`", "`LUIM_E2E_UI_URL`"),
        ("`DDI_UPDATE_SNAPSHOT`", "`LUIM_UPDATE_SNAPSHOT`"),
        ("`DDI_UPDATE_GOLDEN`", "`LUIM_UPDATE_GOLDEN`"),
        ("`DDI_TEST_DIND`", "`LUIM_TEST_DIND`"),
        ("`DDI_SECURE_ROOT`", "`LUIM_SECURE_ROOT`"),
        ("`DDI_DOMAIN`", "`LUIM_DOMAIN`"),
        ("`DDI_IMAGE_TAG`", "`LUIM_IMAGE_TAG`"),
    ],
)
def test_upgrade_section_lists_renamed_variables_with_previous_names(previous: str, current: str):
    section = _upgrade_section()
    assert previous in section
    assert current in section
