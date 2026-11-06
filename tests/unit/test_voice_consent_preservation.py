"""Preservation tests, spec ``author-voice-and-video-quality-fix``, Property 2 (bugfix.md 3.1-3.5).

Consent is never weakened by the fix. For a consent that is missing, revoked, expired, not
yet in force, not verified, or "verified" by an attestation from a different account, in
both verification modes (``attestation`` and ``live``):

* cloning is refused (provider layer: ``ConsentRequiredError``; API clone path: 403) and
  no provider voice is created (3.1);
* narration is refused: ``check_voice_ready`` raises, the provider refuses synthesis, and the
  narration phase synthesises nothing, writes nothing and never falls back to the stock voice (3.1, 3.5);
* self-attestation is accepted only in ``attestation`` mode and only for the caller's own
  voice; an admin enrolling someone else's voice gets 403, and ``live`` mode answers 409 (3.2);
* a revoked profile is disabled and its audio purged at once (3.4).

Observed on the unfixed code (read, not run):

* ``require_consent`` (``ddi_ai/voice_engine/providers/base.py``) raises for revoked, expired,
  not-yet-in-force and unverified consents; ``VoiceProvider.clone_voice``/``synthesize`` call it first.
* ``clone_verified_voice`` (``ddi_ai/api/routers/voice.py``) maps ``ConsentRequiredError`` to 403
  after running ``on_error``.
* ``require_self_attestation``: 409 when ``mode != "attestation"``; 403 unless
  ``user.id == owner_id == consent.speaker_id`` (admins included).
* ``VoiceHandler`` (``ddi_ai/orchestrator/phases.py``) skips narration for an unusable
  profile (the C5 fix turns that skip into ``VoicePhaseError``). Either way nothing is
  synthesised and the stock voice is never used, which is what these tests pin. They do
  NOT pin the skip itself: ``tests/unit/test_voice_producer.py::
  test_profile_with_failed_consent_is_skipped_not_replaced_by_stock`` encodes that defect.

Offline: fake voice provider, in-memory stores, tmp storage. No database, no network.
"""

from __future__ import annotations

import asyncio
import functools
import tempfile
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.agents.scriptwriter import LessonScriptDocument, ScriptSection
from ddi_ai.agents.voice_producer import check_voice_ready
from ddi_ai.api.auth import AuthUser
from ddi_ai.api.routers.voice import clone_verified_voice, require_self_attestation
from ddi_ai.config.loader import load_config
from ddi_ai.models.base import utc_now
from ddi_ai.models.run import GenerationRun
from ddi_ai.models.voice import (
    ATTESTATION_TEXT,
    ConsentRecord,
    ConsentScope,
    LiveVerification,
    SelfAttestation,
    VoiceProfile,
)
from ddi_ai.orchestrator.agent import PhaseContext
from ddi_ai.orchestrator.phases import VoiceHandler, VoicePhaseError
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.storage.voice_stores import (
    InMemoryVerificationChallengeStore,
    InMemoryVoiceProfileStore,
    profile_audio_prefix,
    revoke_voice_profile,
)
from ddi_ai.voice_engine.errors import ConsentRequiredError
from ddi_ai.voice_engine.providers.base import SynthesisOptions
from ddi_ai.voice_engine.providers.fake import FAKE_STOCK_VOICE_ID, FakeVoiceProvider
from tests.unit.voice_helpers import make_consent

SLUG = "docker"
SPEAKER = "user-1"
OTHER = "user-2"
DEFECTS = ("missing", "revoked", "expired", "not_yet_in_force", "unverified", "attested_by_other")
MODES = ("attestation", "live")
SYNTH = ("synthesize", "synthesize_streaming")


# ------------------------------------------------------------------ builders


def defective_consent(defect: str, mode: str, now: datetime, hours: int, pid: uuid.UUID) -> ConsentRecord | None:
    """A consent that must not allow cloning or synthesis; otherwise verified the ``mode`` way."""
    if defect == "missing":
        return None
    signed = now - timedelta(days=10)
    if defect == "not_yet_in_force":
        signed = now + timedelta(hours=hours)
    verification = attestation = None
    if mode == "live":
        verification = LiveVerification(phrase="seven purple lanterns", passed=defect != "unverified",
                                        similarity=0.91, verified_at=signed + timedelta(minutes=5))  # fmt: skip
    else:
        attestation = SelfAttestation(text=ATTESTATION_TEXT, attested_by=SPEAKER,
                                      attested_at=signed + timedelta(minutes=5))  # fmt: skip
    if defect == "unverified":
        attestation = None
    if defect == "attested_by_other":  # someone else ticked the box: never counts as verification
        verification = None
        attestation = SelfAttestation(text=ATTESTATION_TEXT, attested_by=OTHER,
                                      attested_at=signed + timedelta(minutes=5))  # fmt: skip
    return ConsentRecord(
        voice_profile_id=pid,
        speaker_name="Kondey",
        speaker_id=SPEAKER,
        signed_at=signed,
        expires_at=(now - timedelta(hours=hours)) if defect == "expired" else signed + timedelta(days=365),
        scope=ConsentScope(all_courses=True, uses=["narration", "preview"]),
        verification=verification,
        attestation=attestation,
        signature="sig-abc",
        revoked_at=(now - timedelta(hours=hours)) if defect == "revoked" else None,
    )


def profile_with(consent: ConsentRecord | None, pid: uuid.UUID, defect: str) -> VoiceProfile:
    """The stored profile: ``active`` when its consent was valid at activation (revoked / expired later)."""
    common = dict(id=pid, owner_id=SPEAKER, name="kondeysvoice", version=1, provider="elevenlabs",
                  provider_voice_id="el-kondeysvoice-1", consent=consent)  # fmt: skip
    if consent is None:
        return VoiceProfile(status="pending_consent", **common)
    if defect in ("revoked", "expired"):
        activated = consent.signed_at + timedelta(days=1)
        return VoiceProfile(status="active", created_at=consent.signed_at + timedelta(hours=1), updated_at=activated,
                            **common)  # fmt: skip
    return VoiceProfile(status="pending_verification", **common)


cases = st.tuples(st.sampled_from(DEFECTS), st.sampled_from(MODES), st.integers(min_value=1, max_value=200))


def script_document(lesson_id: str) -> LessonScriptDocument:
    texts = ["Welcome to the lesson.", "Containers package an application.", "See you next time!"]
    sections = [
        ScriptSection(id=f"shot_{i:02d}", section=name, shot="slide", start_seconds=5.0 * (i - 1),
                      end_seconds=5.0 * i, narration=text, word_count=len(text.split()))  # fmt: skip
        for i, (name, text) in enumerate(zip(("title_card", "concept", "summary"), texts), start=1)
    ]
    return LessonScriptDocument(
        course_slug=SLUG, course_title="Docker", lesson_id=lesson_id, lesson_title="Intro", lesson_type="theory",
        template="theory.md", domain="software", technical=True, physical_skill=False, words_per_minute=150,
        planned_seconds=15, estimated_seconds=15, sections=sections, lesson_fingerprint="fp-1",
    )  # fmt: skip


@functools.cache
def config_for(mode: str):
    return load_config("test", env={}, overrides={"voice": {"verification": {"mode": mode}}})


# ------------------------------------------------------------------ 3.1 clone refused


@settings(max_examples=60, deadline=None)
@given(case=cases)
def test_no_clone_without_signed_in_force_verified_consent(case):
    """**Validates: Requirements 3.1** (Property 2): same refusal in every verification mode."""
    defect, mode, hours = case
    now = utc_now()
    pid = uuid.uuid4()
    consent = defective_consent(defect, mode, now, hours, pid)
    provider = FakeVoiceProvider()
    discarded: list[int] = []

    with pytest.raises(ConsentRequiredError):
        asyncio.run(provider.clone_voice([b"RIFF....WAVEfmt sample"], "kondeysvoice", consent))
    with pytest.raises(HTTPException) as refused:
        asyncio.run(clone_verified_voice(
            provider, datas=[b"RIFF....WAVEfmt sample"], keys=[f"voice/profiles/{pid}/enrollment/01-a.wav.enc"],
            name="kondeysvoice", consent=consent, now=now, description="test", on_error=lambda: discarded.append(1),
        ))  # fmt: skip

    assert refused.value.status_code == 403 and str(refused.value.detail)
    assert discarded == [1]  # freshly stored audio is discarded
    assert set(provider.voices) == {FAKE_STOCK_VOICE_ID}  # no provider voice was created
    assert not [c for c in provider.calls if c.method == "clone_voice"]


# ------------------------------------------------------------------ 3.1 / 3.5 narration refused


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(case=cases)
def test_no_narration_and_no_stock_fallback_without_usable_consent(case):
    """**Validates: Requirements 3.1, 3.5** (Property 2)."""
    defect, mode, hours = case
    now = utc_now()
    pid = uuid.uuid4()
    consent = defective_consent(defect, mode, now, hours, pid)
    profile = profile_with(consent, pid, defect)

    with pytest.raises(ConsentRequiredError):
        check_voice_ready(profile, None, SLUG)
    provider = FakeVoiceProvider()
    provider.voices[profile.provider_voice_id] = profile.name
    with pytest.raises(ConsentRequiredError):
        asyncio.run(provider.synthesize("Hello.", profile.provider_voice_id,
                                        SynthesisOptions(course=SLUG, use="narration"), consent=consent))  # fmt: skip

    async def loader(profile_id: str):
        return profile if profile_id == str(pid) else None

    with tempfile.TemporaryDirectory() as tmp:
        storage = LocalFileStorage(Path(tmp) / "storage")
        key = storage.save(f"courses/{SLUG}/scripts/s01e01.json", script_document("s01e01").to_json().encode())
        execute = {"placeholder": False, "course_slug": SLUG, "scripts": {"s01e01": {"json": key}},
                   "tasks": [], "completed_task_ids": []}  # fmt: skip
        ctx = PhaseContext(run=GenerationRun(program_name="Docker", params={"voice_profile_id": str(pid)},
                                             phase="execute"),
                           state={"execute": execute}, config=config_for(mode))  # fmt: skip
        handler = VoiceHandler(lambda c: provider, profile_loader=loader, storage_factory=lambda: storage)
        try:
            handler(ctx)
        except VoicePhaseError:
            pass  # the C5 fix stops the run here; the unfixed code skips narration instead

        assert not [c for c in provider.calls if c.method in SYNTH]
        assert not [c for c in provider.calls if c.method == "voice_category"]  # no stock voice lookup
        assert list(storage.list(f"courses/{SLUG}/narration")) == []
        narration = ctx.state["execute"].get("narration") or {}
        assert (narration.get("voice") or {}).get("kind") != "stock"
        assert not narration.get("lessons")


def test_consent_of_another_profile_is_refused():
    """**Validates: Requirements 3.5**: a profile cannot narrate with another profile's consent."""
    pid = uuid.uuid4()
    own = make_consent(voice_profile_id=pid)
    profile = VoiceProfile(id=pid, owner_id=SPEAKER, name="kondeysvoice", provider="elevenlabs",
                           provider_voice_id="el-1", status="active", consent=own)  # fmt: skip
    check_voice_ready(profile, None, SLUG)  # control: usable with its own consent
    foreign = make_consent(voice_profile_id=uuid.uuid4(), speaker_id=OTHER)
    with pytest.raises(ConsentRequiredError, match="different voice profile"):
        check_voice_ready(profile, foreign, SLUG)


# ------------------------------------------------------------------ 3.2 attestation for own voice only

callers = st.sampled_from([
    AuthUser(id=SPEAKER, email="kondey@example.com", role="lecturer"),
    AuthUser(id=OTHER, email="other@example.com", role="lecturer"),
    AuthUser(id="admin-1", email="admin@example.com", role="admin"),
])  # fmt: skip


@settings(max_examples=60, deadline=None)
@given(user=callers, owner=st.sampled_from([SPEAKER, OTHER, "admin-1"]), mode=st.sampled_from(MODES))
def test_attestation_is_accepted_only_for_the_callers_own_voice(user, owner, mode):
    """**Validates: Requirements 3.2, 3.3** (Property 2): other speakers need live verification."""
    consent = make_consent(speaker_id=SPEAKER)
    own_voice = user.id == owner == consent.speaker_id
    if mode == "live":
        with pytest.raises(HTTPException) as refused:
            require_self_attestation(config_for(mode), user=user, owner_id=owner, consent=consent)
        assert refused.value.status_code == 409  # live mode: only the random-phrase check activates
    elif own_voice:
        require_self_attestation(config_for(mode), user=user, owner_id=owner, consent=consent)
    else:
        with pytest.raises(HTTPException) as refused:
            require_self_attestation(config_for(mode), user=user, owner_id=owner, consent=consent)
        assert refused.value.status_code == 403  # admins included


# ------------------------------------------------------------------ 3.4 revoke


def test_revoked_profile_is_disabled_and_purged_at_once(tmp_path):
    """**Validates: Requirements 3.4**: revocation disables the voice and deletes its audio."""
    storage = LocalFileStorage(tmp_path / "storage")
    profiles = InMemoryVoiceProfileStore()
    pid = uuid.uuid4()
    consent = make_consent(voice_profile_id=pid)
    asyncio.run(profiles.create(VoiceProfile(id=pid, owner_id=SPEAKER, name="kondeysvoice", provider="elevenlabs",
                                             provider_voice_id="el-1", status="active", consent=consent)))  # fmt: skip
    prefix = profile_audio_prefix(pid)
    for name in ("enrollment/01-a.wav.enc", "verification/clip.wav.enc"):
        storage.save(f"{prefix}/{name}", b"RIFF....")

    revoked = asyncio.run(revoke_voice_profile(profiles, InMemoryVerificationChallengeStore(), storage, pid))

    assert revoked.status == "revoked" and revoked.revoked_at is not None
    assert revoked.provider_voice_id is None and revoked.embedding is None
    assert list(storage.list(prefix)) == []
    with pytest.raises(ConsentRequiredError):
        check_voice_ready(revoked, None, SLUG)
