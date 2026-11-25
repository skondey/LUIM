"""Voice enrollment from an uploaded recording (task 31.2, Req 7.1-7.8).

Endpoints:

* ``POST /api/voice/enroll/upload`` (multipart: ``file``, ``consent_id``, ``profile_name``):
  consent check first, size cap (the smaller of ``voice.enrollment.max_total_mb``
  and ``security.voice_upload_max_mb``, 413), then the content type is decided
  from the bytes by :func:`luim.security.uploads.check_type` (WAV/MP3/M4A/FLAC/
  OGG/MP4 family; the client file name and ``Content-Type`` are ignored, 415
  naming the allowed types; Req 19.6), then
  :func:`luim.voice_engine.upload.process_upload` cuts 5-15 s scored clips.
  Clips go to ``voice/uploads/<id>/clips/<clip_id>.wav.enc`` (encrypted with the
  voice key, :class:`~luim.voice_engine.encryption.VoiceVault`, Req 16.3),
  metadata to ``voice/uploads/<id>/upload.json``. The original upload is not stored.
  Without the voice key every endpoint that stores or reads clips answers 503
  ``voice_data_unavailable`` (audited) and changes nothing (Req 16.9).
* ``GET /api/voice/uploads/{id}/clips``: clip list with scores and flags.
* ``GET /api/voice/uploads/{id}/clips/{clip_id}/audio``: one clip (WAV) for review.
* ``POST /api/voice/uploads/{id}/approve`` ``{clip_ids, include_flagged, attest_own_voice}``:
  builds the voice profile from the approved clips with the same consent rules as
  microphone enrollment (signed, in force, unlinked; cloning only with passed
  live verification or the speaker's own attestation). ``attest_own_voice: true``
  (attestation mode, caller = speaker; else 409 / 403) records the attestation and
  clones right away, so the profile is ``active``; without it the profile is
  ``pending_verification``. Flagged clips (possible other speaker) need
  ``include_flagged: true``. All upload clips are deleted after a successful
  approval; when cloning fails nothing is kept (no profile, consent unlinked,
  upload clips untouched), so the same approval can be retried. More clips than
  the provider accepts per clone (ElevenLabs: 25) are merged, not dropped.

Uploads are visible to the speaker, the uploader and admins only; anyone else
gets 404 (no enumeration). Every route declares :data:`~luim.api.policies.STUDIO`
(:data:`luim.api.routers.voice.studio_user`).
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Path, Response, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from luim.api.auth import AuthUser
from luim.api.deps import VoiceRepos, get_config, get_provider, get_repos, get_storage, get_voice_vault
from luim.api.routers.voice import (
    HTTP_413,
    HTTP_422,
    MB,
    EnrollmentResponse,
    _check_consent_for_enrollment,
    _discard,
    _provider_label,
    clone_verified_voice,
    pending_warning,
    record_self_attestation,
    require_self_attestation,
    studio_user,
    with_self_attestation,
)
from luim.api.routers.voice_verification import clone_description
from luim.config.schema import AppConfig
from luim.models.base import utc_now
from luim.models.voice import ConsentRecord, VoiceProfile
from luim.security import uploads as secure_uploads
from luim.storage.errors import ConflictError
from luim.storage.files import FileStorage
from luim.voice_engine import upload as upload_engine
from luim.voice_engine.encryption import VoiceVault
from luim.voice_engine.errors import MissingDependencyError
from luim.voice_engine.providers.base import VoiceProvider

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["voice"])

UPLOAD_ID_PATTERN = r"^[0-9a-f]{32}$"
CLIP_ID_PATTERN = r"^c[0-9]{3}$"
_CLIP_ID = re.compile(CLIP_ID_PATTERN)

UploadId = Annotated[str, Path(pattern=UPLOAD_ID_PATTERN, max_length=32)]


RETRY_HINT = "Your clips and consent were kept; you can approve again"


async def _delete_provider_voice(provider: VoiceProvider, voice_id: str | None) -> None:
    """Undo a clone whose profile could not be stored (best effort)."""
    if not voice_id:
        return
    try:
        await provider.delete_voice(voice_id)
    except Exception:  # noqa: BLE001 - log for manual cleanup
        logger.warning("could not delete provider voice %s after a failed approval", voice_id)


async def _rollback_profile(
    repos: VoiceRepos,
    storage: FileStorage,
    provider: VoiceProvider,
    profile_id: uuid.UUID,
    voice_id: str | None,
    keys: list[str],
) -> None:
    """Remove a just-created profile (row, copied samples, cloned voice) so nothing half-created stays."""
    try:
        await repos.profiles.delete(profile_id)
    except Exception:  # noqa: BLE001 - best effort
        logger.warning("could not delete voice profile %s after a failed approval", profile_id)
    _discard(storage, keys)
    await _delete_provider_voice(provider, voice_id)


def _prefix(upload_id: str) -> str:
    return f"voice/uploads/{upload_id}"


def _meta_key(upload_id: str) -> str:
    return f"{_prefix(upload_id)}/upload.json"


def _clip_key(upload_id: str, clip_id: str) -> str:
    """Logical clip key; :class:`VoiceVault` stores it as ``<key>.enc``."""
    return f"{_prefix(upload_id)}/clips/{clip_id}.wav"


def _discard_clips(vault: VoiceVault, upload_id: str, clip_ids: Any) -> None:
    """Delete upload clips (encrypted and any legacy plaintext copy); best effort."""
    for clip_id in clip_ids:
        try:
            vault.delete(_clip_key(upload_id, clip_id))
        except Exception:  # noqa: BLE001 - best effort cleanup
            logger.warning("could not delete upload clip %s/%s", upload_id, clip_id)


class UploadClipOut(BaseModel):
    id: str
    start_s: float
    end_s: float
    duration_s: float
    quality_score: float
    snr_db: float
    speaker_similarity: float | None
    flagged: bool
    recommended: bool
    warnings: list[str]
    audio_url: str


class UploadResponse(BaseModel):
    upload_id: str
    profile_name: str
    status: str  # pending_review | approved
    format: str
    decoder: str
    duration_seconds: float
    vad: str
    speaker_check: str
    clips: list[UploadClipOut]
    warnings: list[str]
    profile_id: str | None = None


class ApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clip_ids: list[Annotated[str, Field(max_length=64)]] = Field(min_length=1, max_length=500)
    include_flagged: bool = False
    # The speaker ticked "This is my own voice and I have the right to clone it" (attestation mode only).
    attest_own_voice: bool = False


def _response(meta: dict[str, Any]) -> UploadResponse:
    uid = meta["upload_id"]
    clips = [
        UploadClipOut(**c, audio_url=f"/api/voice/uploads/{uid}/clips/{c['id']}/audio") for c in meta["clips"]
    ]
    return UploadResponse(
        upload_id=uid, profile_name=meta["profile_name"], status=meta["status"], format=meta["format"],
        decoder=meta["decoder"], duration_seconds=meta["duration_seconds"], vad=meta["vad"],
        speaker_check=meta["speaker_check"], clips=clips, warnings=meta["warnings"],
        profile_id=meta.get("profile_id"),
    )


def _load_meta(storage: FileStorage, upload_id: str, user: AuthUser) -> dict[str, Any]:
    key = _meta_key(upload_id)
    if not storage.exists(key):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "upload not found")
    meta = json.loads(storage.read_bytes(key))
    if not user.is_admin and user.id not in (meta.get("owner_id"), meta.get("uploaded_by")):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "upload not found")
    return meta


def _save_meta(storage: FileStorage, meta: dict[str, Any]) -> None:
    storage.save(_meta_key(meta["upload_id"]), json.dumps(meta, indent=2).encode("utf-8"))


def upload_limit(config: AppConfig) -> int:
    """Byte cap: the smaller of ``voice.enrollment.max_total_mb`` and ``security.voice_upload_max_mb``."""
    enrollment = int(config.voice.enrollment.max_total_mb * MB)
    return min(enrollment, secure_uploads.upload_limit_bytes("voice", config))


async def _read_checked_upload(file: UploadFile, config: AppConfig) -> tuple[bytes, str]:
    """Read at most the cap and decide the type from the bytes (Req 19.6).

    The original upload stays in memory only (it is never stored, data
    minimisation), so :func:`~luim.security.uploads.store_upload` is not used;
    the type and size rules are the same. Returns ``(data, decoder format)``.
    """
    limit = upload_limit(config)
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(HTTP_413, f"The file is larger than the {limit / MB:g} MB limit for voice uploads.")
    try:
        allowed = secure_uploads.check_type("voice", data)
    except secure_uploads.UploadRejected as exc:
        raise HTTPException(exc.status_code, exc.message) from exc
    except secure_uploads.UploadSniffUnavailable as exc:
        logger.error("voice upload refused: %s", exc)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "upload checks are unavailable") from exc
    return data, allowed.format


def _consent_for(repos: VoiceRepos, consent_id: str, user: AuthUser) -> Any:
    stored = repos.consents.get(consent_id)
    if stored is None or (stored.record.speaker_id != user.id and not user.is_admin):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "no signed consent found for consent_id; sign the consent form first")
    _check_consent_for_enrollment(stored.record, utc_now())
    if stored.record.voice_profile_id is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"consent is already linked to voice profile {stored.record.voice_profile_id}; sign a new consent",
        )
    return stored


@router.post("/voice/enroll/upload", status_code=status.HTTP_201_CREATED, response_model=UploadResponse)
async def enroll_upload(
    file: Annotated[UploadFile, File()],
    consent_id: Annotated[str, Form(min_length=1, max_length=64)],
    profile_name: Annotated[str, Form(min_length=1, max_length=255)],
    config: AppConfig = Depends(get_config),
    repos: VoiceRepos = Depends(get_repos),
    storage: FileStorage = Depends(get_storage),
    vault: VoiceVault = Depends(get_voice_vault),
    user: AuthUser = Depends(studio_user),
) -> UploadResponse:
    vault.bind(user.id)
    name = " ".join(profile_name.split())
    if not name:
        raise HTTPException(HTTP_422, "profile_name must not be empty")
    # Consent first: nothing is processed or stored without it (Req 11.1).
    stored = _consent_for(repos, consent_id, user)
    # Clips are stored encrypted only: without the voice key refuse before processing (Req 16.9).
    vault.require_key("store_recording")

    data, fmt = await _read_checked_upload(file, config)
    try:
        analysis = await run_in_threadpool(
            upload_engine.process_upload, data, fmt, ffmpeg_path=config.video.ffmpeg_path
        )
    except MissingDependencyError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except upload_engine.UploadDecodeError as exc:
        raise HTTPException(HTTP_422, str(exc)) from exc
    del data  # the original upload is never stored
    if not analysis.clips:
        raise HTTPException(HTTP_422, "no 5-15 s clips of clear speech were found in the upload")

    upload_id = uuid.uuid4().hex
    for clip_id, wav in analysis.clip_wavs.items():
        vault.save(_clip_key(upload_id, clip_id), wav)  # -> <key>.enc
    meta = {
        "upload_id": upload_id,
        "owner_id": stored.record.speaker_id or user.id,
        "uploaded_by": user.id,
        "consent_id": consent_id,
        "profile_name": name,
        "status": "pending_review",
        "created_at": utc_now().isoformat(),
        "format": analysis.format,
        "decoder": analysis.decoder,
        "duration_seconds": analysis.duration_seconds,
        "vad": analysis.vad,
        "speaker_check": analysis.speaker_check,
        "clips": [c.to_dict() for c in analysis.clips],
        "warnings": analysis.warnings,
        "profile_id": None,
    }
    _save_meta(storage, meta)
    logger.info("voice upload %s: %s, %.1fs, %d clips", upload_id, fmt, analysis.duration_seconds, len(analysis.clips))
    return _response(meta)


@router.get("/voice/uploads/{upload_id}/clips", response_model=UploadResponse)
async def list_upload_clips(
    upload_id: UploadId,
    storage: FileStorage = Depends(get_storage),
    user: AuthUser = Depends(studio_user),
) -> UploadResponse:
    return _response(_load_meta(storage, upload_id, user))


@router.get("/voice/uploads/{upload_id}/clips/{clip_id}/audio")
async def get_upload_clip_audio(
    upload_id: UploadId,
    clip_id: Annotated[str, Path(pattern=CLIP_ID_PATTERN, max_length=4)],
    storage: FileStorage = Depends(get_storage),
    vault: VoiceVault = Depends(get_voice_vault),
    user: AuthUser = Depends(studio_user),
) -> Response:
    vault.bind(user.id)
    _load_meta(storage, upload_id, user)
    key = _clip_key(upload_id, clip_id)
    if not vault.exists(key):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "clip not found")
    # Decrypted in memory; VoiceDataUnavailable (no key / tampered file) -> 503, audited.
    return Response(vault.read(key), media_type="audio/wav", headers={"Cache-Control": "private, no-store"})


@router.post(
    "/voice/uploads/{upload_id}/approve", status_code=status.HTTP_201_CREATED, response_model=EnrollmentResponse
)
async def approve_upload_clips(
    upload_id: UploadId,
    body: ApproveRequest,
    config: AppConfig = Depends(get_config),
    repos: VoiceRepos = Depends(get_repos),
    storage: FileStorage = Depends(get_storage),
    provider: VoiceProvider = Depends(get_provider),
    vault: VoiceVault = Depends(get_voice_vault),
    user: AuthUser = Depends(studio_user),
) -> EnrollmentResponse:
    vault.bind(user.id)
    meta = _load_meta(storage, upload_id, user)
    if meta["status"] != "pending_review":
        raise HTTPException(status.HTTP_409_CONFLICT, f"upload is already {meta['status']}")
    clips = {c["id"]: c for c in meta["clips"]}
    selected = list(dict.fromkeys(body.clip_ids))
    unknown = [c for c in selected if not _CLIP_ID.match(c) or c not in clips]
    if unknown:
        raise HTTPException(HTTP_422, f"unknown clip ids: {', '.join(unknown[:10])}")
    flagged = [c for c in selected if clips[c]["flagged"]]
    if flagged and not body.include_flagged:
        raise HTTPException(
            HTTP_422,
            f"clips {', '.join(flagged)} may contain another speaker; remove them or set include_flagged "
            "after listening to confirm only the consenting speaker is heard",
        )
    if len(selected) > config.voice.enrollment.max_files:
        raise HTTPException(HTTP_413, f"at most {config.voice.enrollment.max_files} clips per enrollment")
    total_seconds = sum(float(clips[c]["duration_s"]) for c in selected)
    limits = config.voice.enrollment
    if total_seconds < limits.min_total_seconds:
        raise HTTPException(
            HTTP_422,
            f"approved clips have {total_seconds:.1f}s of audio; at least {limits.min_total_seconds:.0f}s is required",
        )

    # Same consent rules as microphone enrollment, checked again at approval time.
    stored = _consent_for(repos, meta["consent_id"], user)
    owner_id = stored.record.speaker_id or meta["owner_id"]
    if body.attest_own_voice:  # 409 in live mode, 403 for someone else's voice; before anything is stored
        require_self_attestation(config, user=user, owner_id=owner_id, consent=stored.record)
    vault.require_key("read_recording")  # 503 before anything is read or stored (Req 16.9)
    now = utc_now()

    # Decrypt every selected clip before writing anything: a failure leaves storage unchanged.
    datas = [vault.read(_clip_key(upload_id, c)) for c in selected]
    name = meta["profile_name"]
    profile_id = uuid.uuid4()
    existing = await repos.profiles.list_by_owner(owner_id)
    version = 1 + max((p.version for p in existing if p.name == name), default=0)
    keys = [  # stored keys (``.wav.enc``), re-encrypted under the profile's own AAD
        vault.save(f"voice/profiles/{profile_id}/enrollment/{i:02d}-upload-{c}.wav", d)
        for i, (c, d) in enumerate(zip(selected, datas), start=1)
    ]
    quality = round(sum(float(clips[c]["quality_score"]) for c in selected) / len(selected), 4)
    warnings: list[str] = []
    if flagged:
        warnings.append(f"included {len(flagged)} clip(s) flagged as possibly another speaker (user confirmed)")

    consent = ConsentRecord.model_validate({**stored.record.model_dump(), "voice_profile_id": profile_id})
    if body.attest_own_voice and not consent.verified:
        consent = with_self_attestation(consent, user_id=user.id, at=now)
    # Nothing durable happens before the clone succeeds: no profile row, the consent stays
    # unlinked and the upload clips stay in place, so a failed approval can simply be retried.
    provider_voice_id: str | None = None
    profile_status = "pending_verification"
    if consent.verified:
        try:
            provider_voice_id = await clone_verified_voice(
                provider, datas=datas, keys=keys, name=name, consent=consent, now=now,
                description=clone_description(profile_id), on_error=lambda: _discard(storage, keys),
            )
        except HTTPException as exc:
            if exc.status_code in (status.HTTP_502_BAD_GATEWAY, status.HTTP_503_SERVICE_UNAVAILABLE):
                raise HTTPException(exc.status_code, f"{exc.detail}. {RETRY_HINT}") from exc
            raise
        profile_status = "active"
    else:
        warnings.append(pending_warning(config))

    try:
        profile = await repos.profiles.create(
            VoiceProfile(
                id=profile_id, owner_id=owner_id, name=name, provider=_provider_label(provider.name),
                provider_voice_id=provider_voice_id, status=profile_status,  # type: ignore[arg-type]
                version=version, quality_score=quality, consent=consent,
            )
        )
    except ConflictError as exc:
        _discard(storage, keys)
        await _delete_provider_voice(provider, provider_voice_id)
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    try:
        repos.consents.link_profile(stored.id, profile_id)
    except ConflictError as exc:  # another approval / enrollment won the race for this consent
        await _rollback_profile(repos, storage, provider, profile_id, provider_voice_id, keys)
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    if consent.attestation is not None and stored.record.attestation is None:
        record_self_attestation(repos.consents, consent, profile_id=profile_id)

    # Data minimization: upload clips are not kept once the profile has its copy.
    _discard_clips(vault, upload_id, clips)
    meta.update(status="approved", profile_id=str(profile.id), approved_clip_ids=selected)
    _save_meta(storage, meta)
    return EnrollmentResponse(
        profile_id=str(profile.id), status=profile.status, version=profile.version, provider=provider.name,
        quality_score=quality, duration_seconds=round(total_seconds, 3), files=len(selected),
        preprocessed=True, cloned=provider_voice_id is not None, warnings=warnings,
        clip_scores=[float(clips[c]["quality_score"]) for c in selected],
    )
