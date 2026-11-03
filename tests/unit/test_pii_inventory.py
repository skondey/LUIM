"""Unit tests for docs/privacy/pii_inventory.yaml against the code (Req 15.1, 15.3, 15.4).

The inventory must cover every Glossary category, every column declared with
``info={"pii": ...}``, every storage location and egress client registered in
``ddi_ai.security``, and point at retention keys that exist in the config schema.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from ddi_ai.config.schema import RetentionSection
from ddi_ai.db.base import Base
from ddi_ai.db.tables import USER_ROLES  # importing tables registers them on Base.metadata
from ddi_ai.security.egress import PII_CATEGORIES, clients_by_id, recipients_by_category
from ddi_ai.security.locations import locations_by_category

REPO_ROOT = Path(__file__).resolve().parents[2]
INVENTORY_PATH = REPO_ROOT / "docs" / "privacy" / "pii_inventory.yaml"

REQUIRED_TEXT = ("label", "purpose", "legal_basis", "encryption", "retention")
NEUTRAL_LEGAL_BASES = {"contract", "legitimate interests", "consent", "legal obligation"}


@pytest.fixture(scope="module")
def categories() -> dict[str, dict[str, Any]]:
    data = yaml.safe_load(INVENTORY_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict) and isinstance(data.get("categories"), dict)
    return data["categories"]


def _declared_pii_columns() -> dict[str, str]:
    """``table.column`` -> category for every column declared with info={"pii": ...}."""
    return {
        f"{table.name}.{column.name}": column.info["pii"]
        for table in Base.metadata.tables.values()
        for column in table.columns
        if column.info.get("pii")
    }


def test_every_glossary_category_has_exactly_one_entry(categories: dict[str, dict[str, Any]]) -> None:
    assert set(categories) == set(PII_CATEGORIES), {
        "missing": sorted(set(PII_CATEGORIES) - set(categories)),
        "unknown": sorted(set(categories) - set(PII_CATEGORIES)),
    }


def test_no_entry_has_an_empty_attribute(categories: dict[str, dict[str, Any]]) -> None:
    problems = []
    for cat, entry in categories.items():
        for attr in REQUIRED_TEXT:
            if not str(entry.get(attr) or "").strip():
                problems.append(f"{cat}: {attr}")
        if not entry.get("locations"):
            problems.append(f"{cat}: locations")
        if not entry.get("roles"):
            problems.append(f"{cat}: roles")
        if not isinstance(entry.get("required"), bool):
            problems.append(f"{cat}: required")
        if not isinstance(entry.get("recipients"), list):
            problems.append(f"{cat}: recipients")
        if entry.get("legal_basis") not in NEUTRAL_LEGAL_BASES:
            problems.append(f"{cat}: legal_basis {entry.get('legal_basis')!r}")
    assert not problems, problems


def test_every_declared_pii_column_is_listed_under_its_category(
    categories: dict[str, dict[str, Any]],
) -> None:
    columns = _declared_pii_columns()
    assert columns, "no column declares info={'pii': ...}"
    unlisted = sorted(
        f"{col} ({cat})" for col, cat in columns.items() if col not in categories.get(cat, {}).get("locations", [])
    )
    assert not unlisted, f"PII columns missing from the inventory: {unlisted}"


def test_listed_columns_exist() -> None:
    tables = {t.name: {c.name for c in t.columns} for t in Base.metadata.tables.values()}
    data = yaml.safe_load(INVENTORY_PATH.read_text(encoding="utf-8"))
    missing = sorted(
        loc
        for entry in data["categories"].values()
        for loc in entry["locations"]
        if "." in loc and loc.split(".", 1)[1] not in tables.get(loc.split(".", 1)[0], set())
    )
    assert not missing, f"inventory lists columns that do not exist: {missing}"


def test_every_registered_storage_location_is_listed(categories: dict[str, dict[str, Any]]) -> None:
    unlisted = sorted(
        f"{loc} ({cat})"
        for cat, locs in locations_by_category().items()
        for loc in locs
        if loc not in categories[cat]["locations"]
    )
    assert not unlisted, f"storage locations missing from the inventory: {unlisted}"


def test_recipients_match_the_egress_registry(categories: dict[str, dict[str, Any]]) -> None:
    clients = clients_by_id()
    problems = []
    for cat, entry in categories.items():
        for rid in entry["recipients"]:
            if rid not in clients:
                problems.append(f"{cat}: unknown recipient {rid}")
            elif cat not in clients[rid].categories:
                problems.append(f"{cat}: {rid} does not send this category in egress.py")
    for cat, rids in recipients_by_category().items():
        problems += [f"{cat}: unlisted recipient {rid}" for rid in rids if rid not in categories[cat]["recipients"]]
    assert not problems, problems


def test_retention_keys_exist_in_config(categories: dict[str, dict[str, Any]]) -> None:
    valid = {f"retention.{name}" for name in RetentionSection.model_fields}
    problems = []
    for cat, entry in categories.items():
        key = entry.get("retention_key", "absent")
        if key is None:
            # No configured key yet: the operator has to confirm the period.
            if entry.get("operator_confirm") is not True:
                problems.append(f"{cat}: retention_key null without operator_confirm")
        elif key not in valid:
            problems.append(f"{cat}: unknown retention_key {key!r}")
        problems += [
            f"{cat}: unknown additional_retention_key {extra!r}"
            for extra in entry.get("additional_retention_keys", [])
            if extra not in valid
        ]
    assert not problems, problems


def test_ip_addresses_use_audit_and_ratelimit_retention(categories: dict[str, dict[str, Any]]) -> None:
    # Req 15.4: full IPs are bounded by the Audit_Log and rate-limit Retention_Policy periods.
    entry = categories["ip_addresses"]
    keys = {entry["retention_key"], *entry.get("additional_retention_keys", [])}
    assert keys == {"retention.audit_log", "retention.ratelimit_ip"}
    assert "audit_log.source_ip" in entry["locations"] and "redis" in entry["locations"]


def test_roles_are_platform_roles(categories: dict[str, dict[str, Any]]) -> None:
    unknown = sorted(f"{cat}: {role}" for cat, e in categories.items() for role in e["roles"] if role not in USER_ROLES)
    assert not unknown, unknown


def test_only_email_is_required_at_sign_up(categories: dict[str, dict[str, Any]]) -> None:
    # Req 15.3 / 5.6: sign-up needs the email address; the display name is optional.
    assert categories["email_addresses"]["required"] is True
    assert categories["names"]["required"] is False
