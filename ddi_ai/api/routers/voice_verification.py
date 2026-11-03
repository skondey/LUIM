"""Live random-phrase verification of a voice profile (Req 11.2).

A profile enrolled with an unverified consent is ``pending_verification`` and
not cloned. The speaker activates it by reading a random phrase live:

* ``POST /api/voice/profiles/{profile_id}/verification/challenge`` -> 201
  ``{challenge_id, phrase, expires_at, max_attempts}``. The phrase is 8-10
  common words plus a 4-digit number (:func:`ddi_ai.voice_engine.verification.generate_phrase`),
  valid for ``voice.verification.challenge_ttl_seconds`` with
  ``voice.verification.max_attempts`` attempts. At most
  :data:`CHALLENGES_PER_HOUR` challenges per profile per hour (429), so the
  attempt limit cannot be sidestepped by asking for new phrases.
* ``POST /api/voice/profiles/{profile_id}/verification`` (multipart:
  ``challenge_id``, ``audio`` = WebM/Opus, Ogg/Opus or WAV, at most
  :data:`~ddi_ai.voice_engine.verification.MAX_CLIP_SECONDS` s) -> 200
  ``{passed, status, similarity, wer, reasons, attempts_remaining, provider_voice_id}``.
  ASR word error rate <= ``max_wer`` and speaker similarity to the enrollment
  samples >= ``min_similarity`` must both hold. On pass the challenge is used
  up, the consent gets ``verification = {phrase, passed, similarity, verified_at}``,
  the voice is cloned through :func:`ddi_ai.api.routers.voice.clone_verified_voice`
  (the same path enrollment uses) and the profile becomes ``active``. The clip
  is kept encrypted at ``voice/profiles/<id>/verification/<challenge_id>.wav.enc`` with the
  enrollment samples (purged on revoke, see
  :func:`ddi_ai.storage.voice_stores.revoke_voice_profile`). On fail the
  attempt counts and nothing is stored.

Fails closed: without faster-whisper and resemblyzer (requirements-voice.txt)
both endpoints answer 503 and nothing is ever verified.

Self-attestation (``voice.verification.mode = attestation``, the default):

* ``POST /api/voice/profiles/{profile_id}/attest`` ``{"confirm": true}`` -> 200
  ``{status, provider_voice_id, attested_at}``. Only for the speaker's own voice
  (caller = profile owner = consent speaker; 403 otherwise, admins included),
  409 in ``live`` mode or when the profile is not ``pending_verification``,
  422 unless ``confirm`` is true. Records ``attestation = {text, attested_by,
  attested_at}`` on the consent (profile and consent file, plus an audit entry),
  clones through :func:`ddi_ai.api.routers.voice.clone_verified_voice` with the
  enrollment samples and activates the profile. 502/503 on clone failure (the
  profile stays pending; nothing is recorded).

Access: every route declares :data:`~ddi_ai.api.policies.STUDIO` (Authors and
Admins, via :data:`ddi_ai.api.routers.voice.studio_user`); only the profile
owner or an admin (403 otherwise, 404 for an unknown profile).

Status codes for the verification call: 404 unknown challenge (or another
profile's), 409 already used / profile not pending / no enrollment samples,
410 expired, 429 attempts exhausted, 413/415/422 bad audio (bad audio never
costs an attempt), 503 missing dependencies or provider unavailable, 502
cloning failed (the challenge is used up; request a new one).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from ddi_ai.api.auth import AuthUser
from ddi_ai.api.deps import VoiceRepos, get_config, get_provider, get_repos, get_storage, get_voice_vault
from ddi_ai.api.routers.voice import (
    ATTESTATION_DISABLED,
    HTTP_422,
    MB,
    _check_consent_for_enrollment,
    _discard,
    _read_capped,
    clone_verified_voice,
    record_self_attestation,
    require_self_attestation,
    studio_user,
    with_self_attestation,
)
from ddi_ai.config.schema import AppConfig
from ddi_ai.models.base import utc_now
from ddi_ai.models.voice import (
    ATTESTATION_TEXT,
    ConsentRecord,
    LiveVerification,
    VerificationChallenge,
    VoiceProfile,
)
from ddi_ai.storage.errors import NotFoundError
from ddi_ai.storage.files import FileStorage
from ddi_ai.storage.voice_stores import profile_audio_prefix
from ddi_ai.voice_engine import verification as live
from ddi_ai.voice_engine.encryption import VoiceVault
from ddi_ai.voice_engine.errors import MissingDependencyError
from ddi_ai.voice_engine.preprocessing import AudioBuffer
from ddi_ai.voice_engine.providers.base import VoiceProvider
from ddi_ai.voice_engine.upload import UploadDecodeError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["voice"])

# 30 s of 48 kHz stereo 16-bit WAV is ~5.8 MB; WebM/Opus is far smaller.
MAX_CLIP_BYTES = 8 * MB
CHALLENGES_PER_HOUR = 5
HTTP_429 = 429
DURATION_TOLERANCE_SECONDS = 0.5


def enrollment_prefix(profile_id: uuid.UUID) -> str:
    return f"{profile_audio_prefix(profile_id)}/enrollment"


def verification_clip_key(profile_id: uuid.UUID, challenge_id: uuid.UUID) -> str:
    return f"{profile_audio_prefix(profile_id)}/verification/{challenge_id}.wav"


class ChallengeResponse(BaseModel):
    challenge_id: str
    phrase: str
    expires_at: str
    max_attempts: int


class VerificationResponse(BaseModel):
    passed: bool
    status: str
    similarity: float | None = None
    wer: float | None = None
    reasons: list[str] = []
    attempts_remaining: int
    provider_voice_id: str | None = None


class AttestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: bool  # the speaker ticked the (unticked by default) attestation checkbox


class AttestResponse(BaseModel):
    status: str
    provider_voice_id: str
    attested_at: str


# ------------------------------------------------------------------ checks


async def _owned_profile(repos: VoiceRepos, profile_id: uuid.UUID, user: AuthUser) -> VoiceProfile:
    profile = await repos.profiles.get(profile_id)
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "voice profile not found")
    if profile.owner_id != user.id and not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only the profile owner or an admin can verify this voice")
    return profile


def _check_verifiable(profile: VoiceProfile, now: datetime) -> ConsentRecord:
    if profile.status == "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "voice profile is already verified and active")
    if profile.status == "revoked":
        raise HTTPException(status.HTTP_409_CONFLICT, "voice profile is revoked; enroll a new version")
    if profile.status != "pending_verification" or profile.consent is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "voice profile has no signed consent to verify")
    _check_consent_for_enrollment(profile.consent, now)  # 403 revoked / expired / not yet in force
    return profile.consent


def _require_dependencies() -> None:
    missing = live.missing_dependencies()
    if missing:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, f"{live.DEPENDENCY_MESSAGE}; missing: {', '.join(missing)}"
        )


def _enrollment_keys(vault: VoiceVault, profile_id: uuid.UUID) -> list[str]:
    """Stored enrollment sample keys (``*.wav.enc``; legacy plaintext ``*.wav`` too)."""
    keys = vault.list(enrollment_prefix(profile_id), suffix=".wav")
    if not keys:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "voice profile has no enrollment samples to verify against; enroll again"
        )
    return keys


async def _activate(
    repos: VoiceRepos,
    storage: FileStorage,
    provider: VoiceProvider,
    profile: VoiceProfile,
    consent: ConsentRecord,
    provider_voice_id: str,
    *,
    on_error: Callable[[], None] | None = None,
) -> VoiceProfile:
    """Store the verified consent and the cloned voice and make the profile ``active``.

    If the profile was revoked or deleted meanwhile (or the consent is no longer
    valid), the fresh provider voice is deleted again and 409 is raised.
    """
    try:
        return await repos.profiles.update(
            VoiceProfile.model_validate(
                {**profile.model_dump(), "consent": consent, "provider_voice_id": provider_voice_id, "status": "active"}
            )
        )
    except (ValueError, NotFoundError) as exc:  # revoked / deleted meanwhile, or consent no longer valid
        if on_error is not None:
            on_error()
        try:
            await provider.delete_voice(provider_voice_id)
        except Exception:  # noqa: BLE001 - best effort; log for manual cleanup
            logger.warning("could not delete provider voice %s after a failed activation", provider_voice_id)
        raise HTTPException(status.HTTP_409_CONFLICT, f"voice profile could not be activated: {exc}") from exc


def _load_references(vault: VoiceVault, keys: list[str]) -> list[AudioBuffer]:
    """Decrypted enrollment samples; VoiceDataUnavailable propagates (503, audited)."""
    refs = []
    for key in keys[: live.MAX_REFERENCE_SAMPLES]:
        try:
            refs.append(live.load_sample(vault.read(key)))
        except UploadDecodeError:
            logger.warning("enrollment sample %s could not be decoded; skipped for verification", key)
    return refs


# --------------------------------------------------------------- endpoints


@router.post(
    "/voice/profiles/{profile_id}/verification/challenge",
    status_code=status.HTTP_201_CREATED,
    response_model=ChallengeResponse,
)
async def create_verification_challenge(
    profile_id: uuid.UUID,
    config: AppConfig = Depends(get_config),
    repos: VoiceRepos = Depends(get_repos),
    vault: VoiceVault = Depends(get_voice_vault),
    user: AuthUser = Depends(studio_user),
) -> ChallengeResponse:
    vault.bind(user.id)
    profile = await _owned_profile(repos, profile_id, user)
    now = utc_now()
    _check_verifiable(profile, now)
    _require_dependencies()  # no phrase that could never be verified
    _enrollment_keys(vault, profile_id)
    vault.require_key("read_recording")  # samples cannot be compared without the voice key
    if await repos.challenges.count_since(profile_id, now - timedelta(hours=1)) >= CHALLENGES_PER_HOUR:
        raise HTTPException(
            HTTP_429, f"at most {CHALLENGES_PER_HOUR} verification phrases per hour; try again later"
        )

    cfg = config.voice.verification
    phrase = live.generate_phrase()
    challenge = await repos.challenges.create(
        VerificationChallenge(
            id=uuid.uuid4(),
            profile_id=profile_id,
            phrase=phrase,
            phrase_sha256=live.phrase_sha256(phrase),
            attempts=0,
            expires_at=now + timedelta(seconds=cfg.challenge_ttl_seconds),
            created_by=user.id,
            created_at=now,
        )
    )
    logger.info("verification challenge %s issued for voice profile %s", challenge.id, profile_id)
    return ChallengeResponse(
        challenge_id=str(challenge.id),
        phrase=challenge.phrase,
        expires_at=challenge.expires_at.isoformat(),
        max_attempts=cfg.max_attempts,
    )


@router.post("/voice/profiles/{profile_id}/verification", response_model=VerificationResponse)
async def verify_profile(
    profile_id: uuid.UUID,
    challenge_id: Annotated[uuid.UUID, Form()],
    audio: Annotated[UploadFile, File()],
    config: AppConfig = Depends(get_config),
    repos: VoiceRepos = Depends(get_repos),
    storage: FileStorage = Depends(get_storage),
    provider: VoiceProvider = Depends(get_provider),
    vault: VoiceVault = Depends(get_voice_vault),
    user: AuthUser = Depends(studio_user),
) -> VerificationResponse:
    vault.bind(user.id)
    cfg = config.voice.verification
    profile = await _owned_profile(repos, profile_id, user)
    now = utc_now()
    signed = _check_verifiable(profile, now)
    _require_dependencies()
    vault.require_key("read_recording")  # 503 before an attempt is counted or anything stored

    # -- audio first: a bad upload never costs an attempt
    data = await _read_capped(audio, MAX_CLIP_BYTES)
    try:
        clip = await run_in_threadpool(live.decode_clip, data, ffmpeg_path=config.video.ffmpeg_path)
    except live.ClipFormatError as exc:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, str(exc)) from exc
    except UploadDecodeError as exc:
        raise HTTPException(HTTP_422, f"could not decode the recording: {exc}") from exc
    except MissingDependencyError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"{live.DEPENDENCY_MESSAGE}: {exc}") from exc
    del data
    seconds = clip.duration_seconds
    if seconds > live.MAX_CLIP_SECONDS + DURATION_TOLERANCE_SECONDS:
        raise HTTPException(HTTP_422, f"recording is {seconds:.1f}s; at most {live.MAX_CLIP_SECONDS:.0f}s")
    if seconds < live.MIN_CLIP_SECONDS:
        raise HTTPException(HTTP_422, f"recording is {seconds:.1f}s; read the whole phrase")

    # -- challenge: this profile's, unused, unexpired, attempts left
    challenge = await repos.challenges.get(challenge_id)
    if challenge is None or challenge.profile_id != profile_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "verification challenge not found")
    if challenge.used_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "verification challenge was already used")
    if challenge.is_expired(now):
        raise HTTPException(status.HTTP_410_GONE, "verification challenge expired; request a new phrase")
    if challenge.attempts >= cfg.max_attempts:
        raise HTTPException(HTTP_429, "no attempts left for this challenge; request a new phrase")

    keys = _enrollment_keys(vault, profile_id)
    references = await run_in_threadpool(_load_references, vault, keys)
    if not references:
        raise HTTPException(status.HTTP_409_CONFLICT, "enrollment samples could not be read; enroll again")

    # -- count the attempt atomically before scoring (no parallel brute force)
    claimed = await repos.challenges.claim_attempt(
        challenge_id, profile_id=profile_id, max_attempts=cfg.max_attempts, now=now
    )
    if claimed is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "verification challenge can no longer be used; request a new phrase")
    remaining = max(0, cfg.max_attempts - claimed.attempts)
    try:
        result = await run_in_threadpool(
            live.evaluate, clip, references, claimed.phrase,
            max_wer=cfg.max_wer, min_similarity=cfg.min_similarity,
        )
    except MissingDependencyError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"{live.DEPENDENCY_MESSAGE}: {exc}") from exc

    logger.info(
        "verification of voice profile %s, challenge %s attempt %d: passed=%s similarity=%.3f wer=%.3f",
        profile_id, challenge_id, claimed.attempts, result.passed, result.similarity, result.wer,
    )
    if not result.passed:
        return VerificationResponse(
            passed=False, status=profile.status, similarity=round(result.similarity, 4),
            wer=round(result.wer, 4), reasons=result.reasons, attempts_remaining=remaining,
        )

    # -- pass: single use, keep the clip, record verification, clone, activate
    if not await repos.challenges.mark_used(challenge_id, now=utc_now()):
        raise HTTPException(status.HTTP_409_CONFLICT, "verification challenge was already used")
    from ddi_ai.voice_engine.preprocessing import encode_wav  # numpy: present, the clip was decoded

    # Decrypt the samples for cloning first, then store the clip encrypted (``.wav.enc``).
    datas = [vault.read(k) for k in keys]
    clip_key = vault.save(verification_clip_key(profile_id, challenge_id), encode_wav(clip.samples, clip.sample_rate))
    verified_at = utc_now()
    verification = LiveVerification(
        phrase=claimed.phrase, passed=True, similarity=round(result.similarity, 4), verified_at=verified_at
    )
    consent = ConsentRecord.model_validate({**signed.model_dump(), "verification": verification})
    provider_voice_id = await clone_verified_voice(
        provider, datas=datas, keys=keys, name=profile.name, consent=consent, now=verified_at,
        description=f"DDI-Ai voice profile {profile_id}", on_error=lambda: _discard(storage, [clip_key]),
    )
    updated = await _activate(
        repos, storage, provider, profile, consent, provider_voice_id, on_error=lambda: _discard(storage, [clip_key])
    )

    if consent.id is not None:
        try:
            repos.consents.set_verification(consent.id, verification)
        except Exception:  # noqa: BLE001 - the profile's embedded consent is authoritative
            logger.warning("could not record verification on consent file %s", consent.id)
    logger.info("voice profile %s verified and active (provider voice cloned)", profile_id)
    return VerificationResponse(
        passed=True, status=updated.status, similarity=round(result.similarity, 4), wer=round(result.wer, 4),
        reasons=[], attempts_remaining=remaining, provider_voice_id=provider_voice_id,
    )


@router.post("/voice/profiles/{profile_id}/attest", response_model=AttestResponse)
async def attest_own_voice(
    profile_id: uuid.UUID,
    body: AttestRequest,
    config: AppConfig = Depends(get_config),
    repos: VoiceRepos = Depends(get_repos),
    storage: FileStorage = Depends(get_storage),
    provider: VoiceProvider = Depends(get_provider),
    vault: VoiceVault = Depends(get_voice_vault),
    user: AuthUser = Depends(studio_user),
) -> AttestResponse:
    vault.bind(user.id)
    """Activate a self-enrolled voice by the speaker's own attestation (bugfix Req 2.1-2.4).

    Needs ``voice.verification.mode = attestation`` (409 otherwise), a
    ``pending_verification`` profile with a signed, in-force consent (409 / 403),
    the caller to be the owner and the consent's speaker (403 for anyone else's
    voice, even an admin: that needs live verification) and ``confirm: true``
    (422). Clones through :func:`clone_verified_voice` with the enrollment samples
    (502/503 on provider errors, the profile stays pending).
    """
    profile = await _owned_profile(repos, profile_id, user)
    if config.voice.verification.mode != "attestation":
        raise HTTPException(status.HTTP_409_CONFLICT, ATTESTATION_DISABLED)
    now = utc_now()
    signed = _check_verifiable(profile, now)  # 409 active / revoked / no consent; 403 revoked / expired consent
    require_self_attestation(config, user=user, owner_id=profile.owner_id, consent=signed)
    if not body.confirm:
        raise HTTPException(HTTP_422, f"confirm must be true: tick '{ATTESTATION_TEXT}' to activate your voice")
    keys = _enrollment_keys(vault, profile_id)

    consent = with_self_attestation(signed, user_id=user.id, at=now)
    attestation = consent.attestation
    assert attestation is not None  # just set
    datas = [vault.read(k) for k in keys]  # decrypted; 503 (audited) without the key, nothing recorded
    provider_voice_id = await clone_verified_voice(
        provider, datas=datas, keys=keys, name=profile.name, consent=consent, now=now,
        description=f"DDI-Ai voice profile {profile_id}",
    )
    updated = await _activate(repos, storage, provider, profile, consent, provider_voice_id)
    record_self_attestation(repos.consents, consent, profile_id=profile_id)
    logger.info("voice profile %s self-attested and active (provider voice cloned)", profile_id)
    return AttestResponse(
        status=updated.status, provider_voice_id=provider_voice_id, attested_at=attestation.attested_at.isoformat()
    )
