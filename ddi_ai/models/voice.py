"""Voice profile and consent models (Req 8, Req 11).

``VoiceProfile`` mirrors the ``voice_profiles`` table. ``quality_score`` is a
0-1 fraction (same scale as the speaker-similarity threshold in config).

Activation rule: a profile may only be ``active`` when its consent record was
valid at the moment of the last status change (``updated_at``): signed,
verified (live verification passed, Req 11.2/11.3, or the speaker's own
self-attestation, see :class:`SelfAttestation`), not revoked and not expired.
This check is deterministic so stored profiles always reload. Whether a profile
may be used *right now* is :meth:`VoiceProfile.is_usable`, which re-checks expiry.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from ddi_ai.models.base import DomainModel, NonEmptyStr, utc_now

# Must equal ddi_ai.db.tables.VOICE_PROFILE_STATUSES / VOICE_PROVIDERS (asserted in tests).
VoiceProfileStatus = Literal["pending_consent", "pending_verification", "active", "revoked"]
VoiceProviderName = Literal["elevenlabs", "cartesia", "xtts", "openvoice", "other"]
ConsentUse = Literal["narration", "preview", "overdub", "marketing"]

SPEAKER_EMBEDDING_DIM = 256  # matches ddi_ai.db.tables.SPEAKER_EMBEDDING_DIM


def _require_aware(at: datetime) -> None:
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")


class ConsentScope(DomainModel):
    """Which courses and uses the voice may serve (Req 11.5)."""

    all_courses: bool = False
    course_ids: list[NonEmptyStr] = Field(default_factory=list)  # course slugs or ids
    uses: list[ConsentUse] = Field(min_length=1)

    @model_validator(mode="after")
    def _explicit(self) -> ConsentScope:
        if not self.all_courses and not self.course_ids:
            raise ValueError("consent scope must list course_ids or set all_courses")
        if self.all_courses and self.course_ids:
            raise ValueError("set either all_courses or course_ids, not both")
        if len(set(self.uses)) != len(self.uses):
            raise ValueError("consent uses must be unique")
        return self

    def permits(self, course: str, use: ConsentUse) -> bool:
        return use in self.uses and (self.all_courses or course in self.course_ids)


class LiveVerification(DomainModel):
    """Result of reading a random phrase live into the microphone (Req 11.2)."""

    phrase: NonEmptyStr
    passed: bool
    similarity: float = Field(ge=0.0, le=1.0)
    verified_at: AwareDatetime


# Shown next to an unticked checkbox; the speaker must tick it themself (bugfix Req 2.3).
ATTESTATION_TEXT = "This is my own voice and I have the right to clone it."


class SelfAttestation(DomainModel):
    """The speaker's own statement that the enrolled voice is theirs (bugfix Req 2.1-2.4).

    Only counts as verification when ``attested_by`` is the consent's ``speaker_id``:
    nobody can attest for another person's voice (that needs live verification, Req 3.2).
    """

    text: NonEmptyStr
    attested_by: NonEmptyStr = Field(max_length=255)  # account id of the attesting user
    attested_at: AwareDatetime


class ConsentRecord(DomainModel):
    """Signed record of who consented, when, for what, until when (Req 11.4)."""

    id: UUID | None = None
    voice_profile_id: UUID | None = None
    speaker_name: NonEmptyStr
    speaker_id: NonEmptyStr  # account id of the speaker
    signed_at: AwareDatetime
    expires_at: AwareDatetime | None = None  # None = until revoked
    scope: ConsentScope
    verification: LiveVerification | None = None
    attestation: SelfAttestation | None = None  # absent in records stored before self-attestation
    signature: NonEmptyStr  # opaque signature over payload_digest()
    revoked_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _dates(self) -> ConsentRecord:
        if self.expires_at is not None and self.expires_at <= self.signed_at:
            raise ValueError("consent expires_at must be after signed_at")
        if self.revoked_at is not None and self.revoked_at < self.signed_at:
            raise ValueError("consent revoked_at must not be before signed_at")
        if self.attestation is not None and self.attestation.attested_at < self.signed_at:
            raise ValueError("consent attestation must not be before signed_at")
        return self

    def payload_digest(self) -> str:
        """SHA-256 over the canonical consent content (everything but the signature)."""
        payload = self.model_dump(mode="json", exclude={"signature"})
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @property
    def live_verified(self) -> bool:
        return self.verification is not None and self.verification.passed

    @property
    def self_attested(self) -> bool:
        """The speaker attested to their own voice (an attestation by anyone else does not count)."""
        return self.attestation is not None and self.attestation.attested_by == self.speaker_id

    @property
    def verified(self) -> bool:
        """Live verification passed, or the speaker attested to their own voice."""
        return self.live_verified or self.self_attested

    def is_valid(self, at: datetime | None = None) -> bool:
        """True when consent is in force at ``at`` (default: now).

        Requires: signed at or before ``at``, not expired, not revoked, and
        verified (live verification passed or the speaker's own attestation).
        """
        at = at or utc_now()
        _require_aware(at)
        if at < self.signed_at:
            return False
        if self.expires_at is not None and at >= self.expires_at:
            return False
        if self.revoked_at is not None and at >= self.revoked_at:
            return False
        return self.verified

    def permits(self, course: str, use: ConsentUse, at: datetime | None = None) -> bool:
        return self.is_valid(at) and self.scope.permits(course, use)


class VoiceProfile(DomainModel):
    """A lecturer voice (Req 8). Mirrors the ``voice_profiles`` table."""

    id: UUID | None = None
    owner_id: NonEmptyStr = Field(max_length=255)
    name: NonEmptyStr = Field(max_length=255)
    language: str = Field(default="en", pattern=r"^[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$", max_length=16)
    style: str | None = Field(default=None, max_length=64)  # teaching / casual / formal (Req 8.2)
    provider: VoiceProviderName
    provider_voice_id: str | None = Field(default=None, max_length=255)
    status: VoiceProfileStatus = "pending_consent"
    version: int = Field(default=1, ge=1)
    quality_score: float | None = Field(default=None, ge=0.0, le=1.0)
    consent: ConsentRecord | None = None
    embedding: list[float] | None = None
    revoked_at: AwareDatetime | None = None
    created_at: AwareDatetime = Field(default_factory=utc_now)
    updated_at: AwareDatetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _rules(self) -> VoiceProfile:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must not be before created_at")
        if self.embedding is not None and len(self.embedding) != SPEAKER_EMBEDDING_DIM:
            raise ValueError(
                f"embedding must have {SPEAKER_EMBEDDING_DIM} dimensions, got {len(self.embedding)}"
            )
        if (
            self.consent is not None
            and self.id is not None
            and self.consent.voice_profile_id is not None
            and self.consent.voice_profile_id != self.id
        ):
            raise ValueError("consent record belongs to a different voice profile")
        if self.status == "active":
            if self.consent is None:
                raise ValueError("an active voice profile requires a consent record")
            if not self.consent.verified:
                raise ValueError(
                    "an active voice profile requires passed live verification or the speaker's own attestation"
                )
            if not self.consent.is_valid(self.updated_at):
                raise ValueError("an active voice profile requires consent valid at activation")
        if self.status == "revoked" and self.revoked_at is None:
            raise ValueError("a revoked voice profile must have revoked_at")
        if self.status != "revoked" and self.revoked_at is not None:
            raise ValueError("revoked_at is only allowed when status is 'revoked'")
        return self

    def is_usable(self, at: datetime | None = None) -> bool:
        """Active and backed by consent that is still valid at ``at`` (default: now)."""
        return self.status == "active" and self.consent is not None and self.consent.is_valid(at)

    def can_serve(self, course: str, use: ConsentUse = "narration", at: datetime | None = None) -> bool:
        return self.is_usable(at) and self.consent is not None and self.consent.scope.permits(course, use)


class VerificationChallenge(DomainModel):
    """A random phrase the speaker must read live (Req 11.2). Mirrors ``voice_verification_challenges``.

    The phrase is kept in plain text because it is the reference for the ASR
    word-error-rate check; it is not a secret (it is shown to the speaker).
    Protection comes from unpredictability at issue time, the short TTL, the
    attempt limit and single use. ``phrase_sha256`` lets audits match a
    consent's recorded phrase to the challenge without reading the phrase.
    """

    id: UUID
    profile_id: UUID
    phrase: NonEmptyStr
    phrase_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    attempts: int = Field(default=0, ge=0)
    expires_at: AwareDatetime
    used_at: AwareDatetime | None = None
    created_by: NonEmptyStr = Field(max_length=255)
    created_at: AwareDatetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _times(self) -> VerificationChallenge:
        if self.expires_at <= self.created_at:
            raise ValueError("challenge expires_at must be after created_at")
        return self

    def is_expired(self, at: datetime | None = None) -> bool:
        return (at or utc_now()) >= self.expires_at
