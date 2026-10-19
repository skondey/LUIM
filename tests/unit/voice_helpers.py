"""Shared builders for voice engine tests (not collected: no test_ prefix)."""

from __future__ import annotations

from datetime import timedelta

from ddi_ai.models.base import utc_now
from ddi_ai.models.voice import ConsentRecord, ConsentScope, LiveVerification


def make_consent(**overrides) -> ConsentRecord:
    """Consent valid right now (signed yesterday, verified, expires in a year)."""
    now = utc_now()
    data = dict(
        speaker_name="Jane Lecturer",
        speaker_id="user-1",
        signed_at=now - timedelta(days=1),
        expires_at=now + timedelta(days=365),
        scope=ConsentScope(all_courses=True, uses=["narration", "preview"]),
        verification=LiveVerification(
            phrase="seven purple lanterns", passed=True, similarity=0.91, verified_at=now - timedelta(days=1)
        ),
        signature="sig-abc",
    )
    data.update(overrides)
    return ConsentRecord(**data)
