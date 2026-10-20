"""Billing table definitions (migration 0007) stay in step with the domain code."""

from __future__ import annotations

from ddi_ai.db.tables import ENTITLEMENT_SCOPE_KINDS, Base
from ddi_ai.security.egress import IP_ADDRESSES, PAYMENT_PROVIDER_IDS


def test_entitlement_scope_kinds_match_access_gate():
    from ddi_ai.access.model import SCOPE_KINDS

    assert frozenset(ENTITLEMENT_SCOPE_KINDS) == SCOPE_KINDS


def test_provider_ids_and_ip_keys_are_marked_pii():
    tables = Base.metadata.tables
    marked = {
        (table, column): tables[table].c[column].info.get("pii")
        for table, column in [
            ("purchases", "customer_ct"),
            ("purchases", "subscription_ct"),
            ("subscriptions", "stripe_sub_hmac"),
            ("webhook_events", "payload_ct"),
            ("cost_usage", "scope_id"),
        ]
    }
    assert marked == {
        ("purchases", "customer_ct"): PAYMENT_PROVIDER_IDS,
        ("purchases", "subscription_ct"): PAYMENT_PROVIDER_IDS,
        ("subscriptions", "stripe_sub_hmac"): PAYMENT_PROVIDER_IDS,
        ("webhook_events", "payload_ct"): PAYMENT_PROVIDER_IDS,
        ("cost_usage", "scope_id"): IP_ADDRESSES,
    }
