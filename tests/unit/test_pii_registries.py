"""Unit tests for the egress and storage-location registries (Req 15.1, 15.2).

The registries feed the PII inventory checker (task 25.3), so these tests pin
their shape: only Glossary categories, unique ids, no empty fields, and every
outbound client module in ``ddi_ai/`` registered.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from ddi_ai.security import egress, locations
from ddi_ai.security.egress import (
    EGRESS_CLIENTS,
    IP_ADDRESSES,
    PII_CATEGORIES,
    PII_CATEGORY_LABELS,
    VOICE_RECORDINGS,
    clients_by_id,
    recipients_by_category,
)
from ddi_ai.security.locations import (
    LOCATION_KINDS,
    STORAGE_LOCATIONS,
    locations_by_category,
    locations_by_id,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

# Requirements Glossary, "PII": email addresses, names, IP addresses, Payment_Provider
# customer and subscription ids, voice recordings, voice embeddings, consent records,
# assistant conversations and support messages; plus the categories of the
# luim-rebrand-and-custom-branding feature (design Data Models, Req 24.12): user branding
# overrides, user Brand_Assets and learning records.
GLOSSARY_CATEGORIES = {
    "email_addresses",
    "names",
    "ip_addresses",
    "payment_provider_ids",
    "voice_recordings",
    "voice_embeddings",
    "consent_records",
    "assistant_conversations",
    "support_messages",
    "branding_overrides",
    "user_brand_assets",
    "learning_records",
}

# Libraries that open connections to other hosts.
_OUTBOUND_IMPORT = re.compile(
    r"^\s*(?:import|from)\s+(httpx|litellm|stripe|smtplib|aiosmtplib|requests|aiohttp|"
    r"playwright|urllib\.request|boto3|aioboto3|sentry_sdk)\b",
    re.MULTILINE,
)


def test_categories_are_exactly_the_glossary_list() -> None:
    assert set(PII_CATEGORIES) == GLOSSARY_CATEGORIES
    assert len(PII_CATEGORIES) == len(GLOSSARY_CATEGORIES)  # no duplicates
    assert set(PII_CATEGORY_LABELS) == GLOSSARY_CATEGORIES
    assert all(label.strip() for label in PII_CATEGORY_LABELS.values())


def test_locations_reexports_the_same_categories() -> None:
    assert locations.PII_CATEGORIES is egress.PII_CATEGORIES
    assert locations.ALL_CATEGORIES == frozenset(GLOSSARY_CATEGORIES)


@pytest.mark.parametrize("client", EGRESS_CLIENTS, ids=lambda c: c.id)
def test_egress_client_uses_known_categories_and_has_no_empty_fields(client: egress.EgressClient) -> None:
    assert client.categories <= GLOSSARY_CATEGORIES, client.categories - GLOSSARY_CATEGORIES
    for field in ("id", "recipient", "destination", "purpose"):
        assert getattr(client, field).strip(), f"{client.id}: empty {field}"
    assert client.modules and all(m.startswith("ddi_ai.") for m in client.modules)


@pytest.mark.parametrize("location", STORAGE_LOCATIONS, ids=lambda loc: loc.id)
def test_location_uses_known_categories_and_has_no_empty_fields(location: locations.StorageLocation) -> None:
    assert location.categories, f"{location.id}: a registered location must hold at least one category"
    assert location.categories <= GLOSSARY_CATEGORIES, location.categories - GLOSSARY_CATEGORIES
    assert location.kind in LOCATION_KINDS
    for field in ("id", "where", "description"):
        assert getattr(location, field).strip(), f"{location.id}: empty {field}"


def test_ids_are_unique_within_and_across_registries() -> None:
    client_ids = [c.id for c in EGRESS_CLIENTS]
    location_ids = [loc.id for loc in STORAGE_LOCATIONS]
    assert len(client_ids) == len(set(client_ids)) == len(clients_by_id())
    assert len(location_ids) == len(set(location_ids)) == len(locations_by_id())
    assert not set(client_ids) & set(location_ids)
    assert all(re.fullmatch(r"[a-z][a-z0-9_]*", i) for i in client_ids + location_ids)


def test_by_category_maps_cover_every_category() -> None:
    recipients, stores = recipients_by_category(), locations_by_category()
    assert set(recipients) == set(stores) == GLOSSARY_CATEGORIES
    assert recipients[VOICE_RECORDINGS] == tuple(
        c.id for c in EGRESS_CLIENTS if VOICE_RECORDINGS in c.categories
    )


def test_known_transfers() -> None:
    clients = clients_by_id()
    assert VOICE_RECORDINGS in clients["elevenlabs"].categories
    assert "payment_provider_ids" in clients["stripe"].categories
    assert {"email_addresses", "support_messages"} <= clients["smtp"].categories
    assert clients["llm_assistant"].categories == {"assistant_conversations"}
    assert clients["hibp"].categories == frozenset()  # k-anonymity range query
    assert clients["llm_generation"].categories == frozenset()


def test_no_client_sends_ip_addresses() -> None:
    # Req 15.4 / 15.7: full IPs stay in the Audit_Log and rate-limit state only.
    assert not [c.id for c in EGRESS_CLIENTS if IP_ADDRESSES in c.categories]


def test_backups_and_exports_hold_every_category() -> None:
    by_id = locations_by_id()
    for loc_id in ("backup_staging", "backup_restic", "store_privacy_exports"):
        assert by_id[loc_id].categories == frozenset(GLOSSARY_CATEGORIES)


def test_every_outbound_client_module_is_registered() -> None:
    registered = {m for c in EGRESS_CLIENTS for m in c.modules}
    package = REPO_ROOT / "ddi_ai"
    unregistered = []
    for path in sorted(package.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        if not _OUTBOUND_IMPORT.search(path.read_text(encoding="utf-8")):
            continue
        module = ".".join(path.relative_to(REPO_ROOT).with_suffix("").parts)
        if module not in registered:
            unregistered.append(module)
    assert not unregistered, f"outbound client modules missing from security/egress.py: {unregistered}"
