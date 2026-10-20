"""Privacy and assistant/ops table definitions (migrations 0008, 0009)."""

from __future__ import annotations

from ddi_ai.db.tables import Base
from ddi_ai.security.egress import (
    ASSISTANT_CONVERSATIONS,
    CONSENT_RECORDS,
    EMAIL_ADDRESSES,
    SUPPORT_MESSAGES,
)


def test_pii_columns_are_marked():
    tables = Base.metadata.tables
    expected = {
        ("assistant_conversations", "anon_key"): ASSISTANT_CONVERSATIONS,
        ("assistant_messages", "content_ct"): ASSISTANT_CONVERSATIONS,
        ("support_requests", "contact_email_ct"): EMAIL_ADDRESSES,
        ("support_requests", "message_ct"): SUPPORT_MESSAGES,
        ("support_requests", "transcript_ct"): ASSISTANT_CONVERSATIONS,
        ("support_requests", "transcript_consent"): CONSENT_RECORDS,
    }
    marked = {key: tables[key[0]].c[key[1]].info.get("pii") for key in expected}
    assert marked == expected


def test_pseudonym_financial_has_no_identifying_columns():
    # Req 21.3: kept payment records must not map back to the account.
    columns = set(Base.metadata.tables["pseudonym_financial"].c.keys())
    assert not columns & {"user_id", "purchase_id", "checkout_session_id", "customer_ct", "subscription_ct"}
    assert not any(c.info.get("pii") for c in Base.metadata.tables["pseudonym_financial"].c)
