"""Voice consent and microphone enrollment endpoints (task 11.4; Req 6.1, 6.8, 8.2, 11.1, 11.4, 11.5).

Access (paid-access task 7.17; Req 7.8, 7.9, 12.1): every route here and in
``voice_upload`` / ``voice_verification`` is the voice studio, so it declares
:data:`~luim.api.policies.STUDIO` through :data:`studio_user` (Authors and
Admins; the role comes from the DB row via the Access_Gate). Consents and profiles are scoped to their
owner (``speaker_id`` / ``owner_id`` = the user id): a user can only enroll
with their own consent and only sees their own profiles. Admins may use any
consent (the profile then belongs to the consent's speaker) and list any
owner's profiles with ``?owner_id=``.

* ``POST /api/voice/consent`` (JSON, see frontend/src/consent/validation.ts):
  stores a :class:`ConsentRecord` (server-side ``signed_at``; the client's
  timestamp is kept in the form data) and the decoded, size-capped signature PNG
  at ``voice/consents/<id>/signature.png``.
* ``GET /api/voice/consents``: the caller's consents, newest first (admins: all,
  or ``?speaker_id=``) with ``status`` (in_force | expired | revoked) and
  ``linked_profile_id``, so the enrollment pages can offer an unused consent.
* ``POST /api/voice/enroll/microphone`` (multipart: ``profile_name``,
  ``consent_id``, repeated ``files`` / ``prompt_ids`` / ``durations``):
  validates the consent, caps file count and size, accepts 16-bit PCM WAV only,
  runs the preprocessing pipeline when its optional dependencies are installed
  (else stores the raw audio with a warning). Samples are stored encrypted as
  ``voice/profiles/<id>/enrollment/<nn>-<prompt>.wav.enc`` (Req 16.3); without
  the voice key the request is refused with 503 ``voice_data_unavailable``
  before anything is stored (Req 16.9). Then

  - consent with passed live verification -> ``provider.clone_voice`` and an
    ``active`` profile;
  - optional form field ``attest_own_voice=true`` (``voice.verification.mode =
    attestation``, caller = owner = speaker; else 409 / 403) -> the fixed
    self-attestation is recorded on the consent and the voice is cloned and
    ``active`` right away;
  - otherwise (every new consent) -> no cloning, profile ``pending_verification``.
    It is activated by ``POST /api/voice/profiles/{id}/attest`` (own voice,
    attestation mode) or live verification (``POST /api/voice/profiles/{id}/verification``);
    the provider layer refuses to clone without one of them.

  Returns ``profile_id``, ``status``, ``quality_score`` (None without the
  preprocessing dependencies) and ``warnings``.
* ``GET /api/voices``: the caller's profiles (array).
* ``GET /api/voices/{id}``: one profile plus ``consent`` (status, dates, the
  live-verification result: passed, similarity, verified_at, and the speaker's
  ``attestation``: attested_at), ``verification_required`` and ``verification_mode``.
* ``DELETE /api/voices/{id}`` (admin / lecturer; owner or admin, else 403; 404 unknown):
  deletes the cloned voice at the provider (best effort, failures become
  ``warnings``), purges samples, verification clips and challenges, revokes the
  linked consent and deletes the profile row. Returns ``{deleted,
  provider_voice_deleted, warnings}``.

Live verification itself is in :mod:`luim.api.routers.voice_verification`;
every clone goes through :func:`clone_verified_voice`.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import re
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Path, Query, Request, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from luim.api.auth import AuthUser
from luim.api.deps import (
    VoiceRepos,
    get_config,
    get_optional_provider,
    get_provider,
    get_repos,
    get_storage,
    get_voice_vault,
    require_user,
)
from luim.api.policies import STUDIO
from luim.config.schema import AppConfig
from luim.models.base import utc_now
from luim.models.voice import (
    ATTESTATION_TEXT,
    ConsentRecord,
    ConsentScope,
    ConsentUse,
    SelfAttestation,
    VoiceProfile,
    VoiceProviderName,
)
from luim.storage.errors import ConflictError, NotFoundError
from luim.storage.files import FileStorage
from luim.storage.voice_stores import FileConsentStore, revoke_voice_profile
from luim.voice_engine.encryption import VoiceVault, plain_key
from luim.voice_engine.errors import (
    ConsentRequiredError,
    MissingDependencyError,
    VoiceNotFoundError,
    VoiceProviderConfigError,
    VoiceProviderError,
)
from luim.voice_engine.providers.base import AudioSample, VoiceProvider, require_consent
from luim.voice_engine.wav import WavFormatError, wav_info

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["voice"])

# Voice studio caller: declares and enforces STUDIO (shared by the voice routers).
studio_user = require_user(STUDIO)

MB = 1024 * 1024
# Plain ints: Starlette renamed the 413/422 constants and deprecated the old names.
HTTP_413 = 413
HTTP_422 = 422
PNG_DATA_URL_PREFIX = "data:image/png;base64,"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_CONSENT_YEARS = 5  # mirrors frontend MAX_CONSENT_YEARS
MAX_COURSE_IDS = 200
DURATION_TOLERANCE_SECONDS = 0.5
CONSENT_TEXT_VERSION_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"
# Wording version of the current consent form (Req 1.8). Matches CONSENT_TEXT_VERSION in
# frontend/src/consent/validation.ts. The route stores the version the client sends; it does not reject others.
CONSENT_TEXT_VERSION = "voice-consent-v2"

# Frontend use names -> ConsentRecord uses (Req 11.5).
USE_MAP: dict[str, ConsentUse] = {
    "course_narration": "narration",
    "previews": "preview",
    "corrections": "overdub",
}
_PROVIDER_NAMES: frozenset[str] = frozenset(VoiceProviderName.__args__)  # type: ignore[attr-defined]
_SAFE = re.compile(r"[^A-Za-z0-9_-]+")


# ================================================================ consent


class ConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(min_length=2, max_length=120)
    uses: list[Literal["course_narration", "previews", "corrections"]] = Field(min_length=1, max_length=3)
    course_scope: Literal["all_my_courses", "specific_courses"]
    course_ids: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(
        default_factory=list, max_length=MAX_COURSE_IDS
    )
    expires_on: Annotated[date, Field(json_schema_extra={"maxLength": 10})]
    revocation_acknowledged: bool
    agreed: bool
    # Hard cap on the encoded string; the decoded size is checked against config.
    signature_png: str = Field(min_length=len(PNG_DATA_URL_PREFIX) + 1, max_length=8 * MB)
    signature_method: Literal["drawn", "typed"]
    signed_at: Annotated[datetime, Field(json_schema_extra={"maxLength": 64})] | None = None  # client clock; informational only
    consent_text_version: str = Field(pattern=CONSENT_TEXT_VERSION_PATTERN, max_length=64)


class ConsentResponse(BaseModel):
    consent_id: str
    expires_on: str
    signed_at: str
    status: Literal["pending_verification", "verified"]
    verification_required: bool


def _decode_signature(data_url: str, max_bytes: int) -> bytes:
    if not data_url.startswith(PNG_DATA_URL_PREFIX):
        raise HTTPException(HTTP_422, "signature_png must be a PNG data URL")
    encoded = data_url[len(PNG_DATA_URL_PREFIX):]
    # base64 expands 3 bytes to 4 chars: reject before decoding anything large.
    if len(encoded) > (max_bytes * 4) // 3 + 4:
        raise HTTPException(HTTP_413, f"signature image exceeds {max_bytes // 1024} KB")
    try:
        png = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(HTTP_422, "signature_png is not valid base64") from exc
    if len(png) > max_bytes:
        raise HTTPException(HTTP_413, f"signature image exceeds {max_bytes // 1024} KB")
    if not png.startswith(PNG_MAGIC):
        raise HTTPException(HTTP_422, "signature_png is not a PNG image")
    return png


def _expiry(expires_on: date, now: datetime) -> datetime:
    """Consent is in force until the start (00:00 UTC) of ``expires_on`` (frontend: expiresOn > today)."""
    expires_at = datetime.combine(expires_on, time(0), tzinfo=UTC)
    if expires_at <= now:
        raise HTTPException(HTTP_422, "expires_on must be in the future")
    if expires_at > now + timedelta(days=366 * MAX_CONSENT_YEARS):
        raise HTTPException(
            HTTP_422, f"expires_on can be at most {MAX_CONSENT_YEARS} years from today"
        )
    return expires_at


async def org_product_name(request: Request, config: AppConfig) -> str:
    """The Org-resolved Product_Name: Org_Branding, else the Default_Branding (Req 1.7, 5.3).

    Without a Branding_Service (no platform database) no Org value exists, so the
    Default_Branding name applies.
    """
    from luim.api.routers.branding import branding_service_from_state
    from luim.branding.defaults import load_configured_default_branding

    service = branding_service_from_state(request.app.state)
    if service is not None:
        return (await service.org_names()).product_name
    default = getattr(request.app.state, "default_branding", None)
    if default is None:
        default = load_configured_default_branding(config)
    return str(default.value("product_name"))


@router.post("/voice/consent", status_code=status.HTTP_201_CREATED, response_model=ConsentResponse)
async def create_consent(
    body: ConsentRequest,
    request: Request,
    config: AppConfig = Depends(get_config),
    repos: VoiceRepos = Depends(get_repos),
    user: AuthUser = Depends(studio_user),
) -> ConsentResponse:
    owner_id = user.id
    if not body.agreed or not body.revocation_acknowledged:
        raise HTTPException(
            HTTP_422, "consent requires agreed and revocation_acknowledged to be true"
        )
    full_name = " ".join(body.full_name.split())
    if not any(c.isalpha() for c in full_name):
        raise HTTPException(HTTP_422, "full_name must contain letters")
    png = _decode_signature(body.signature_png, config.voice.enrollment.max_signature_kb * 1024)

    now = utc_now()  # server-side signing time (the client clock is not trusted)
    expires_at = _expiry(body.expires_on, now)
    uses = list(dict.fromkeys(USE_MAP[u] for u in body.uses))
    if body.course_scope == "specific_courses":
        course_ids = list(dict.fromkeys(c.strip() for c in body.course_ids if c.strip()))
        if not course_ids:
            raise HTTPException(HTTP_422, "specific_courses needs at least one course id")
        scope = ConsentScope(course_ids=course_ids, uses=uses)
    else:
        scope = ConsentScope(all_courses=True, uses=uses)

    try:
        record = ConsentRecord(
            id=uuid.uuid4(),
            speaker_name=full_name,
            speaker_id=owner_id,
            signed_at=now,
            expires_at=expires_at,
            scope=scope,
            verification=None,  # live verification (Req 11.2) is a separate step
            signature=f"png-sha256:{hashlib.sha256(png).hexdigest()}",
        )
    except ValidationError as exc:
        raise HTTPException(HTTP_422, str(exc)) from exc

    form: dict[str, Any] = {
        "consent_text_version": body.consent_text_version,
        "signature_method": body.signature_method,
        "client_signed_at": body.signed_at.isoformat() if body.signed_at else None,
        "server_signed_at": now.isoformat(),
        "uses_requested": list(body.uses),
        "course_scope": body.course_scope,
        "revocation_acknowledged": True,
        "agreed": True,
        "payload_sha256": record.payload_digest(),
        # The Org-resolved name shown on the form, so the signed wording can be reproduced (Req 1.8).
        "product_name": await org_product_name(request, config),
    }
    stored = await run_in_threadpool(repos.consents.save, record, signature_png=png, form=form)
    logger.info("consent %s stored (scope=%s, uses=%s)", stored.id, body.course_scope, uses)
    return ConsentResponse(
        consent_id=str(stored.id),
        expires_on=body.expires_on.isoformat(),
        signed_at=now.isoformat(),
        status="verified" if record.verified else "pending_verification",
        verification_required=not record.verified,
    )


class ConsentListItem(BaseModel):
    consent_id: str
    speaker_name: str
    signed_at: str
    expires_at: str | None
    status: Literal["in_force", "expired", "revoked"]
    linked_profile_id: str | None


def _in_force_status(record: ConsentRecord, now: datetime) -> Literal["in_force", "expired", "revoked"]:
    if record.revoked_at is not None and now >= record.revoked_at:
        return "revoked"
    if record.expires_at is not None and now >= record.expires_at:
        return "expired"
    return "in_force"


@router.get("/voice/consents", response_model=list[ConsentListItem])
def list_consents(
    speaker_id: Annotated[str | None, Query(min_length=1, max_length=255)] = None,
    repos: VoiceRepos = Depends(get_repos),
    user: AuthUser = Depends(studio_user),
) -> list[ConsentListItem]:
    """The caller's consents, newest first. Admins see everyone's, or one speaker's with ``speaker_id``."""
    if speaker_id is not None and speaker_id != user.id and not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only admins can list other users' consents")
    scope = speaker_id if (speaker_id is not None or user.is_admin) else user.id
    now = utc_now()
    return [
        ConsentListItem(
            consent_id=str(s.id),
            speaker_name=s.record.speaker_name,
            signed_at=s.record.signed_at.isoformat(),
            expires_at=None if s.record.expires_at is None else s.record.expires_at.isoformat(),
            status=_in_force_status(s.record, now),
            linked_profile_id=None if s.record.voice_profile_id is None else str(s.record.voice_profile_id),
        )
        for s in repos.consents.list_consents(scope)
    ]


# ============================================================= enrollment


class EnrollmentResponse(BaseModel):
    profile_id: str
    status: str
    version: int
    provider: str
    quality_score: float | None  # overall score of the cleaned audio, 0-1
    duration_seconds: float
    files: int
    preprocessed: bool
    cloned: bool
    warnings: list[str]
    # bugfix 2.8: score (0-1) of each cleaned file / clip in request order; None when not scored.
    clip_scores: list[float | None] = Field(default_factory=list)


# Per-clip scores use the upload clip length as the duration target, so a short prompt is not
# marked down for being shorter than the whole enrollment.
_CLIP_TARGET_SECONDS = 5.0


def _check_consent_for_enrollment(record: ConsentRecord, now: datetime) -> None:
    """Signed, not revoked, not expired. Live verification is checked separately (it gates cloning)."""
    if record.revoked_at is not None and now >= record.revoked_at:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "consent has been revoked")
    if record.expires_at is not None and now >= record.expires_at:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "consent has expired")
    if now < record.signed_at:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "consent is not yet in force")


async def _read_capped(upload: UploadFile, max_bytes: int) -> bytes:
    data = await upload.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(
            HTTP_413,
            f"file {upload.filename!r} exceeds {max_bytes / MB:.1f} MB",
        )
    return data


def _preprocess(
    datas: list[bytes], config: AppConfig
) -> tuple[list[bytes], float | None, list[str], bool, list[float | None]]:
    """Run the pipeline per file.

    Returns ``(wav bytes, overall quality score, warnings, preprocessed, per-file scores)``.
    Missing optional dependencies -> raw audio, no scores, one warning.
    """
    from luim.voice_engine.preprocessing import PreprocessConfig, PreprocessingPipeline, quality_report

    target = config.voice.enrollment.min_total_seconds or 60.0
    pipeline = PreprocessingPipeline(config=PreprocessConfig.from_config(config, target_duration=target))
    out: list[bytes] = []
    buffers = []
    clip_scores: list[float | None] = []
    warnings: list[str] = []
    try:
        for i, data in enumerate(datas, start=1):
            try:
                result = pipeline.process_bytes(data)
            except ValueError as exc:  # decode failure on a file that passed the header check
                warnings.append(f"file {i}: preprocessing failed ({exc}); raw audio kept")
                out.append(data)
                clip_scores.append(None)
                continue
            if result.audio.duration_seconds <= 0:
                warnings.append(f"file {i}: no speech detected after preprocessing; raw audio kept")
                out.append(data)
                clip_scores.append(None)
                continue
            out.append(result.wav_bytes())
            buffers.append(result.audio)
            clip = quality_report(result.audio.samples, result.audio.sample_rate, target_duration=_CLIP_TARGET_SECONDS)
            clip_scores.append(float(clip.score))
    except MissingDependencyError as exc:
        return list(datas), None, [f"preprocessing skipped, raw audio stored: {exc}"], False, [None] * len(datas)

    score: float | None = None
    if buffers:
        import numpy as np  # present: the pipeline just ran

        rate = buffers[0].sample_rate
        joined = np.concatenate([b.samples for b in buffers if b.sample_rate == rate])
        report = quality_report(joined, rate, target_duration=target)
        score = float(report.score)
        warnings.extend(report.warnings)
    return out, score, warnings, True, clip_scores


def _discard(storage: FileStorage, keys: list[str]) -> None:
    """Remove enrollment audio of a failed enrollment (biometric data is not kept without a profile)."""
    for key in keys:
        try:
            storage.delete(key)
        except Exception:  # noqa: BLE001 - best effort cleanup
            logger.warning("could not delete enrollment audio %s", key)


def _provider_label(registry_name: str) -> VoiceProviderName:
    return registry_name if registry_name in _PROVIDER_NAMES else "other"  # type: ignore[return-value]


async def clone_verified_voice(
    provider: VoiceProvider,
    *,
    datas: list[bytes],
    keys: list[str],
    name: str,
    consent: ConsentRecord,
    now: datetime,
    description: str,
    on_error: Callable[[], None] | None = None,
) -> str:
    """Clone a voice from enrollment samples with a live-verified consent; return the provider voice id.

    The one clone path for every enrollment route and live verification. Provider
    and consent errors become HTTP errors (403 consent, 503 provider unavailable,
    502 cloning failed); ``on_error`` runs first (e.g. discard freshly stored audio).
    """
    try:
        require_consent(consent, at=now)
        # ``datas`` are decrypted WAV bytes; name them after the logical key (no ``.enc``).
        samples = [
            AudioSample(data=d, filename=plain_key(k).rsplit("/", 1)[-1]) for d, k in zip(datas, keys, strict=True)
        ]
        return await provider.clone_voice(samples, name, consent, description=description)
    except ConsentRequiredError as exc:
        if on_error is not None:
            on_error()
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    except VoiceProviderConfigError as exc:
        if on_error is not None:
            on_error()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"voice provider unavailable: {exc}") from exc
    except VoiceProviderError as exc:
        if on_error is not None:
            on_error()
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"voice cloning failed: {exc}") from exc


# ======================================================== self-attestation

ATTESTATION_DISABLED = "attestation disabled; use live verification"
ATTESTATION_ON_BEHALF = "enrolling another person's voice requires live verification"


def require_self_attestation(config: AppConfig, *, user: AuthUser, owner_id: str, consent: ConsentRecord) -> None:
    """Self-attestation is allowed only in ``attestation`` mode and only for the caller's own voice.

    409 when ``voice.verification.mode`` is ``live``; 403 unless the caller is the
    profile owner and the consent's speaker (an admin enrolling for someone else
    must use live verification, bugfix Req 3.2).
    """
    if config.voice.verification.mode != "attestation":
        raise HTTPException(status.HTTP_409_CONFLICT, ATTESTATION_DISABLED)
    if not (user.id == owner_id == consent.speaker_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, ATTESTATION_ON_BEHALF)


def pending_warning(config: AppConfig) -> str:
    """Enrollment warning for a stored but not yet cloned profile, naming the next step."""
    text = (
        "consent has no passed live verification or self-attestation yet (Req 11.2); audio stored, voice not cloned. "
    )
    if config.voice.verification.mode == "attestation":
        return text + (
            "If this is your own voice, activate it (POST /api/voice/profiles/{id}/attest); "
            "otherwise run live verification (POST /api/voice/profiles/{id}/verification/challenge)."
        )
    return text + "Run live verification (POST /api/voice/profiles/{id}/verification/challenge) to activate it."


def with_self_attestation(consent: ConsentRecord, *, user_id: str, at: datetime) -> ConsentRecord:
    """``consent`` plus the fixed attestation statement by ``user_id`` at ``at``."""
    attestation = SelfAttestation(text=ATTESTATION_TEXT, attested_by=user_id, attested_at=at)
    return ConsentRecord.model_validate({**consent.model_dump(), "attestation": attestation})


def record_self_attestation(consents: FileConsentStore, consent: ConsentRecord, *, profile_id: uuid.UUID) -> None:
    """Persist the attestation on the consent file and write the audit line (bugfix Req 2.4).

    The profile's embedded consent is authoritative; a failed file write only logs.
    """
    attestation = consent.attestation
    if attestation is None:
        return
    if consent.id is not None:
        try:
            consents.set_attestation(consent.id, attestation, profile_id=profile_id)
        except Exception:  # noqa: BLE001 - the profile's embedded consent is authoritative
            logger.warning("could not record self-attestation on consent file %s", consent.id)
    logger.info(
        "AUDIT voice self-attestation accepted: user_id=%s profile_id=%s consent_id=%s attested_at=%s text=%r",
        attestation.attested_by, profile_id, consent.id, attestation.attested_at.isoformat(), attestation.text,
    )


@router.post("/voice/enroll/microphone", status_code=status.HTTP_201_CREATED, response_model=EnrollmentResponse)
async def enroll_microphone(
    profile_name: Annotated[str, Form(min_length=1, max_length=255)],
    consent_id: Annotated[str, Form(min_length=1, max_length=64)],
    files: Annotated[list[UploadFile], File(max_length=200)],
    prompt_ids: Annotated[list[Annotated[str, Field(max_length=64)]], Form(max_length=200)],
    durations: Annotated[list[Annotated[float, Field(ge=0, le=3600)]], Form(max_length=200)],
    attest_own_voice: Annotated[bool, Form()] = False,
    config: AppConfig = Depends(get_config),
    repos: VoiceRepos = Depends(get_repos),
    storage: FileStorage = Depends(get_storage),
    provider: VoiceProvider = Depends(get_provider),
    vault: VoiceVault = Depends(get_voice_vault),
    user: AuthUser = Depends(studio_user),
) -> EnrollmentResponse:
    vault.bind(user.id)
    limits = config.voice.enrollment
    name = " ".join(profile_name.split())
    if not name:
        raise HTTPException(HTTP_422, "profile_name must not be empty")
    if not files:
        raise HTTPException(HTTP_422, "at least one WAV file is required")
    if len(files) > limits.max_files:
        raise HTTPException(HTTP_413, f"at most {limits.max_files} files per enrollment")
    if not (len(files) == len(prompt_ids) == len(durations)):
        raise HTTPException(
            HTTP_422, "files, prompt_ids and durations must have the same length"
        )

    # -- consent first: nothing is stored without it (Req 11.1)
    stored = repos.consents.get(consent_id)
    # Someone else's consent gets the same answer as a missing one (no enumeration).
    if stored is None or (stored.record.speaker_id != user.id and not user.is_admin):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "no signed consent found for consent_id; sign the consent form first")
    owner_id = stored.record.speaker_id or user.id  # == user.id unless an admin enrolls for the speaker
    now = utc_now()
    _check_consent_for_enrollment(stored.record, now)
    if stored.record.voice_profile_id is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"consent is already linked to voice profile {stored.record.voice_profile_id}; sign a new consent",
        )
    if attest_own_voice:  # 409 in live mode, 403 for someone else's voice; before anything is stored
        require_self_attestation(config, user=user, owner_id=owner_id, consent=stored.record)
    # Recordings are stored encrypted only: without the voice key refuse now (503, audited, Req 16.9).
    vault.require_key("store_recording")

    # -- read uploads with per-file and total caps; WAV (16-bit PCM) only
    max_file = int(limits.max_file_mb * MB)
    max_total = int(limits.max_total_mb * MB)
    datas: list[bytes] = []
    total_bytes = 0
    total_seconds = 0.0
    warnings: list[str] = []
    for upload, prompt_id, claimed in zip(files, prompt_ids, durations):
        data = await _read_capped(upload, max_file)
        total_bytes += len(data)
        if total_bytes > max_total:
            raise HTTPException(HTTP_413, f"upload exceeds {limits.max_total_mb:g} MB in total")
        try:
            info = wav_info(data)
        except WavFormatError as exc:
            raise HTTPException(
                status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, f"file {upload.filename!r}: {exc} (16-bit PCM WAV only)"
            ) from exc
        total_seconds += info.duration_seconds
        if abs(info.duration_seconds - claimed) > DURATION_TOLERANCE_SECONDS:
            warnings.append(
                f"prompt {prompt_id}: reported {claimed:.2f}s but the file is {info.duration_seconds:.2f}s"
            )
        datas.append(data)
    if total_seconds < limits.min_total_seconds:
        raise HTTPException(
            HTTP_422,
            f"enrollment has {total_seconds:.1f}s of audio; at least {limits.min_total_seconds:.0f}s is required",
        )

    processed, quality, prep_warnings, preprocessed, clip_scores = await run_in_threadpool(_preprocess, datas, config)
    warnings.extend(prep_warnings)

    # -- profile id and version (owner, name, version) must be unique
    profile_id = uuid.uuid4()
    existing = await repos.profiles.list_by_owner(owner_id)
    version = 1 + max((p.version for p in existing if p.name == name), default=0)

    keys: list[str] = []
    for i, (data, prompt_id) in enumerate(zip(processed, prompt_ids), start=1):
        safe = _SAFE.sub("_", prompt_id)[:40] or "prompt"
        # Stored as ``<key>.enc`` (AES-256-GCM, voice key); the returned key has the suffix.
        keys.append(vault.save(f"voice/profiles/{profile_id}/enrollment/{i:02d}-{safe}.wav", data))
    # TODO(Req 11.15): delete raw/processed enrollment audio after the model is built unless the lecturer opts in.

    consent = ConsentRecord.model_validate({**stored.record.model_dump(), "voice_profile_id": profile_id})
    if attest_own_voice and not consent.verified:
        consent = with_self_attestation(consent, user_id=user.id, at=now)
    provider_voice_id: str | None = None
    profile_status = "pending_verification"
    if consent.verified:
        # Imported here: voice_verification imports this module, so a top-level import would be circular.
        from luim.api.routers.voice_verification import clone_description

        provider_voice_id = await clone_verified_voice(
            provider, datas=processed, keys=keys, name=name, consent=consent, now=now,
            description=clone_description(profile_id), on_error=lambda: _discard(storage, keys),
        )
        profile_status = "active"
    else:
        warnings.append(pending_warning(config))

    try:
        profile = await repos.profiles.create(
            VoiceProfile(
                id=profile_id,
                owner_id=owner_id,
                name=name,
                provider=_provider_label(provider.name),
                provider_voice_id=provider_voice_id,
                status=profile_status,  # type: ignore[arg-type]
                version=version,
                quality_score=quality,
                consent=consent,
            )
        )
    except ConflictError as exc:
        _discard(storage, keys)
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    try:
        repos.consents.link_profile(stored.id, profile_id)
    except ConflictError as exc:  # another enrollment won the race for this consent
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    if consent.attestation is not None and stored.record.attestation is None:
        record_self_attestation(repos.consents, consent, profile_id=profile_id)

    logger.info(
        "voice profile %s (%s v%d) enrolled: %d files, %.1fs, status %s",
        profile.id, name, version, len(datas), total_seconds, profile.status,
    )
    return EnrollmentResponse(
        profile_id=str(profile.id),
        status=profile.status,
        version=profile.version,
        provider=provider.name,
        quality_score=quality,
        duration_seconds=round(total_seconds, 3),
        files=len(datas),
        preprocessed=preprocessed,
        cloned=provider_voice_id is not None,
        warnings=warnings,
        clip_scores=clip_scores,
    )


# ================================================================= listing


class VoiceSummary(BaseModel):
    id: str
    name: str
    status: str
    version: int
    language: str
    provider: str
    quality_score: float | None
    created_at: str


def _summary(p: VoiceProfile) -> VoiceSummary:
    return VoiceSummary(
        id=str(p.id),
        name=p.name,
        status=p.status,
        version=p.version,
        language=p.language,
        provider=p.provider,
        quality_score=p.quality_score,
        created_at=p.created_at.isoformat(),
    )


@router.get("/voices", response_model=list[VoiceSummary])
async def list_voices(
    owner_id: Annotated[str | None, Query(min_length=1, max_length=255)] = None,
    repos: VoiceRepos = Depends(get_repos),
    user: AuthUser = Depends(studio_user),
) -> list[VoiceSummary]:
    """The caller's profiles. Admins may pass ``owner_id`` to list another user's."""
    if owner_id is not None and owner_id != user.id and not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only admins can list other users' voice profiles")
    profiles = await repos.profiles.list_by_owner(owner_id or user.id)
    return [_summary(p) for p in profiles]


class VerificationOut(BaseModel):
    passed: bool
    similarity: float
    verified_at: str


class AttestationOut(BaseModel):
    attested_at: str


class ConsentOut(BaseModel):
    consent_id: str | None
    # verified: in force and live-verified or self-attested; pending_verification: in force, not verified yet.
    status: Literal["verified", "pending_verification", "expired", "revoked", "not_yet_valid"]
    signed_at: str
    expires_at: str | None
    revoked_at: str | None
    verification: VerificationOut | None
    attestation: AttestationOut | None = None  # only the speaker's own attestation is shown


class VoiceDetail(VoiceSummary):
    consent: ConsentOut | None
    verification_required: bool
    verification_mode: Literal["attestation", "live"]


def _consent_status(record: ConsentRecord, now: datetime) -> str:
    if record.revoked_at is not None and now >= record.revoked_at:
        return "revoked"
    if record.expires_at is not None and now >= record.expires_at:
        return "expired"
    if now < record.signed_at:
        return "not_yet_valid"
    return "verified" if record.verified else "pending_verification"


def _detail(p: VoiceProfile, mode: Literal["attestation", "live"]) -> VoiceDetail:
    consent: ConsentOut | None = None
    if p.consent is not None:
        c = p.consent
        v = c.verification
        a = c.attestation if c.self_attested else None
        consent = ConsentOut(
            consent_id=None if c.id is None else str(c.id),
            status=_consent_status(c, utc_now()),  # type: ignore[arg-type]
            signed_at=c.signed_at.isoformat(),
            expires_at=None if c.expires_at is None else c.expires_at.isoformat(),
            revoked_at=None if c.revoked_at is None else c.revoked_at.isoformat(),
            verification=None if v is None else VerificationOut(
                passed=v.passed, similarity=v.similarity, verified_at=v.verified_at.isoformat()
            ),
            attestation=None if a is None else AttestationOut(attested_at=a.attested_at.isoformat()),
        )
    return VoiceDetail(
        **_summary(p).model_dump(),
        consent=consent,
        verification_required=p.status == "pending_verification",
        verification_mode=mode,
    )


@router.get("/voices/{profile_id}", response_model=VoiceDetail)
async def get_voice(
    profile_id: Annotated[uuid.UUID, Path(json_schema_extra={"maxLength": 36})],
    config: AppConfig = Depends(get_config),
    repos: VoiceRepos = Depends(get_repos),
    user: AuthUser = Depends(studio_user),
) -> VoiceDetail:
    """One profile with its consent status, live-verification / attestation result and verification mode."""
    profile = await repos.profiles.get(profile_id)
    if profile is None or (profile.owner_id != user.id and not user.is_admin):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "voice profile not found")
    return _detail(profile, config.voice.verification.mode)


# ================================================================ deletion


class DeleteVoiceResponse(BaseModel):
    deleted: bool
    provider_voice_deleted: bool
    warnings: list[str]


async def _delete_provider_voice(
    provider: VoiceProvider | None, profile: VoiceProfile, voice_id: str
) -> tuple[bool, str | None]:
    """Best-effort delete of the cloned voice. Returns ``(deleted, warning)``; never raises."""
    manual = f"delete voice {voice_id!r} at {profile.provider} manually"
    if provider is None:
        return False, f"voice provider unavailable; {manual}"
    if _provider_label(provider.name) != profile.provider:
        return False, (
            f"the profile was cloned with {profile.provider!r} but the configured provider is "
            f"{provider.name!r}; {manual}"
        )
    try:
        await provider.delete_voice(voice_id)
    except VoiceNotFoundError:
        return True, None  # already gone at the provider
    except Exception as exc:  # noqa: BLE001 - deletion of local data must still go ahead
        logger.warning("could not delete provider voice %s of profile %s: %s", voice_id, profile.id, exc)
        return False, f"could not delete the cloned voice at {profile.provider} ({exc}); {manual}"
    return True, None


@router.delete("/voices/{profile_id}", response_model=DeleteVoiceResponse)
async def delete_voice(
    profile_id: Annotated[uuid.UUID, Path(json_schema_extra={"maxLength": 36})],
    repos: VoiceRepos = Depends(get_repos),
    storage: FileStorage = Depends(get_storage),
    provider: VoiceProvider | None = Depends(get_optional_provider),
    user: AuthUser = Depends(studio_user),
) -> DeleteVoiceResponse:
    """Delete a voice profile in any status (owner or admin).

    Order: cloned voice at the provider (best effort, a warning when it fails),
    then the biometric data via :func:`revoke_voice_profile` (enrollment samples,
    verification clips, challenges, embedding), the linked consent is revoked
    and finally the profile row is deleted (courses keep running without it).
    """
    profile = await repos.profiles.get(profile_id)
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "voice profile not found")
    if profile.owner_id != user.id and not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only the owner or an admin can delete this voice profile")

    warnings: list[str] = []
    provider_voice_deleted = False
    voice_id = profile.provider_voice_id  # read before revocation clears it
    if voice_id:
        provider_voice_deleted, warning = await _delete_provider_voice(provider, profile, voice_id)
        if warning:
            warnings.append(warning)

    try:
        await revoke_voice_profile(repos.profiles, repos.challenges, storage, profile_id)
    except NotFoundError as exc:  # deleted concurrently
        raise HTTPException(status.HTTP_404_NOT_FOUND, "voice profile not found") from exc

    consent_id = None if profile.consent is None else profile.consent.id
    if consent_id is not None:
        try:
            repos.consents.revoke(consent_id, by=user.id, reason="revoked_profile_deleted")
        except Exception as exc:  # noqa: BLE001 - the embedded consent is already revoked by the store
            logger.warning("could not revoke consent file %s of deleted profile %s: %s", consent_id, profile_id, exc)
            warnings.append(f"could not mark consent {consent_id} as revoked; revoke it manually")

    try:
        await repos.profiles.delete(profile_id)
    except NotFoundError:
        pass  # deleted concurrently; the data is gone either way

    logger.info(
        "AUDIT voice profile deleted: user_id=%s profile_id=%s owner_id=%s name=%r status=%s provider=%s "
        "provider_voice_id=%s provider_voice_deleted=%s consent_id=%s",
        user.id, profile_id, profile.owner_id, profile.name, profile.status, profile.provider,
        voice_id, provider_voice_deleted, consent_id,
    )
    return DeleteVoiceResponse(deleted=True, provider_voice_deleted=provider_voice_deleted, warnings=warnings)
