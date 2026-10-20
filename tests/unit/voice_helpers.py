"""Shared builders for voice engine tests (not collected: no test_ prefix)."""

from __future__ import annotations

from datetime import timedelta

from ddi_ai.models.base import utc_now
from ddi_ai.models.voice import ConsentRecord, ConsentScope, LiveVerification
from ddi_ai.security.crypto import Envelope
from ddi_ai.voice_engine.encryption import VOICE_CATEGORY

# Test-only KEK (>= 32 characters); never used outside tests.
TEST_KEK = "test-kek-0123456789abcdef0123456789abcdef"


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


def voice_envelope(kek: str = TEST_KEK) -> Envelope:
    """A real Envelope with a fresh ``voice`` data key (set as ``app.state.voice_envelope`` in API tests)."""
    envelope = Envelope(kek)
    envelope.create_data_key(VOICE_CATEGORY)
    return envelope
