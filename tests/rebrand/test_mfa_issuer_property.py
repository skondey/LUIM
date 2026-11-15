"""MFA issuer and legacy verification: Property 40 and its example cases (Requirements 4.1, 4.2)."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.accounts.mfa import (
    MFA_CATEGORY,
    Argon2Hasher,
    InMemoryMfaStore,
    MfaService,
    default_issuer,
    time_step,
    totp_code,
)
from ddi_ai.security.crypto import Envelope

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_KEK = "rebrand-mfa-test-kek-0123456789abcdef0123456789"
ACCOUNT = "jane@example.com"
NOW = 1_800_000_000.0  # fixed unix time, so every TOTP step in these tests is known
PASSWORD_HASH = "unused-by-enrolment"
# Real argon2id with the smallest parameters argon2-cffi accepts, so hashing the recovery codes stays fast.
HASHER = Argon2Hasher(time_cost=1, memory_cost=8, parallelism=1)

org_product_names = st.text(alphabet=st.characters(exclude_categories=("Cc", "Cs")), min_size=1, max_size=40)


async def _no_security_event(user_id: uuid.UUID, event: str) -> None:
    return None


def _service(issuer, store: InMemoryMfaStore) -> MfaService:
    envelope = Envelope(TEST_KEK)
    envelope.create_data_key(MFA_CATEGORY)
    return MfaService(
        store,
        envelope,
        on_security_event=_no_security_event,
        hasher=HASHER,
        clock=lambda: NOW,
        issuer=issuer,
    )


def _new_user(store: InMemoryMfaStore) -> uuid.UUID:
    user_id = uuid.uuid4()
    store.add_user(user_id, PASSWORD_HASH)
    return user_id


# Feature: luim-rebrand-and-custom-branding, Property 40: MFA issuer and legacy verification
@settings(max_examples=100)
@given(org_name=org_product_names)
def test_property_40_enrolment_uri_carries_the_org_product_name_as_issuer_and_label(org_name: str) -> None:
    """**Validates: Requirements 4.1**"""

    async def issuer() -> str:
        return org_name

    store = InMemoryMfaStore()
    enrolment = asyncio.run(_service(issuer, store).begin_enrolment(_new_user(store), ACCOUNT))

    parts = urlsplit(enrolment.uri)
    assert parse_qs(parts.query)["issuer"] == [org_name]
    assert unquote(parts.path[1:]) == f"{org_name}:{ACCOUNT}"  # pyotp puts the issuer before the colon


# Feature: luim-rebrand-and-custom-branding, Property 40: MFA issuer and legacy verification
@settings(max_examples=100)
@given(legacy_issuer=org_product_names, renamed_issuer=org_product_names)
def test_property_40_codes_valid_before_an_issuer_change_are_accepted_after_it(
    legacy_issuer: str, renamed_issuer: str
) -> None:
    """**Validates: Requirements 4.2**"""
    current = {"issuer": legacy_issuer}

    async def issuer() -> str:
        return current["issuer"]

    store = InMemoryMfaStore()
    service = _service(issuer, store)
    user_id = _new_user(store)
    enrolment = asyncio.run(service.begin_enrolment(user_id, ACCOUNT))
    step = time_step(NOW)
    recovery = asyncio.run(service.confirm_enrolment(user_id, totp_code(enrolment.secret, step)))

    # A code that is valid now, computed before the Org Product_Name changes.
    next_code = totp_code(enrolment.secret, step + 1)
    current["issuer"] = renamed_issuer

    assert asyncio.run(service.verify(user_id, next_code)) == "totp"
    assert asyncio.run(service.verify(user_id, recovery.codes[0])) == "recovery"


# --------------------------------------------------------------------------- example cases


def test_default_issuer_is_the_default_branding_product_name() -> None:
    document = json.loads((REPO_ROOT / "config" / "branding" / "default.json").read_text(encoding="utf-8"))
    assert asyncio.run(default_issuer()) == document["fields"]["product_name"]


def test_each_enrolment_reads_the_issuer_at_that_moment() -> None:
    current = {"issuer": "Acme Learn"}

    async def issuer() -> str:
        return current["issuer"]

    store = InMemoryMfaStore()
    service = _service(issuer, store)
    user_id = _new_user(store)

    first = asyncio.run(service.begin_enrolment(user_id, ACCOUNT))
    current["issuer"] = "Acme Renamed"
    second = asyncio.run(service.begin_enrolment(user_id, ACCOUNT))

    assert parse_qs(urlsplit(first.uri).query)["issuer"] == ["Acme Learn"]
    assert parse_qs(urlsplit(second.uri).query)["issuer"] == ["Acme Renamed"]
