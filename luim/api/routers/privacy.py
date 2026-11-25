"""Privacy routes (paid-access tasks 13.1, 13.7; Req 21.1, 21.2, 21.6, 21.7, 21.9, 22.5, 22.6, 23.2).

Routes (prefix ``/api/privacy``)
    ``POST /reauth``  signed in (full Session): password, plus an MFA code where
    MFA is enrolled. 200 with a 5-minute claim bound to this Session; 400
    ``reauth_failed`` / ``mfa_code_required``; 429 ``account_locked``; 503 when
    the claim or lockout store is down. Logic: :mod:`luim.privacy.reauth`.

    ``GET /categories``  signed in: every PII_Inventory category with purpose,
    retention text and configured hours (:func:`luim.privacy.legal.privacy_categories`).

    ``POST /exports``  signed in + re-authenticated within 5 minutes in this
    Session (:func:`~luim.privacy.reauth.require_recent_reauth`, else 403
    ``reauth_required`` and no request is created, Req 21.9). 202 with the new
    request; 409 ``export_in_progress`` while one is pending or in progress
    (Req 21.6). ``GET /exports`` lists the caller's exports (status, expiry,
    ``downloadable``) and ``export_allowed``. ``GET /exports/{id}/download``
    streams the ZIP to its owner within the 7-day window (Req 21.7); another
    user's id is 404 like a missing one. Logic: :class:`~luim.privacy.export.ExportService`.

    ``POST /deletions``  signed in + re-authenticated; ``confirm_irreversible``
    must be ``true`` (422 otherwise, Req 21.6). 202 with the request; the account
    becomes deletion-pending and every Session is revoked (Req 21.8), so the
    caller is signed out. ``GET /deletions`` lists the caller's deletion requests.
    Logic: :class:`~luim.privacy.deletion.DeletionService`.

    ``POST /cookie-consent``  public (signed-in callers are recorded by user id):
    ``{"choice": "accept" | "reject"}``; a withdrawal is ``reject``. Recorded in the
    Audit_Log only where ``analytics.enabled`` (Req 22.5, 22.6); 404 otherwise,
    since no non-essential cookie exists (Req 22.4). At most
    :data:`COOKIE_CONSENT_PER_HOUR` per client IP when ``app.state.auth_rate_limiter``
    is set.

Dependencies: ``app.state.reauth_service`` / ``reauth_checker``,
``export_service``, ``deletion_service`` (wired by
:func:`luim.api.wiring.startup`) and the legal service of
:func:`luim.api.routers.legal.legal_service_from_state`. A missing service or a
store failure answers 503 ``service_unavailable``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Request, Response
from fastapi.responses import JSONResponse

from luim.access.gate import AccessClaims, require
from luim.access.model import Policy, Subject
from luim.access.registry import PUBLIC
from luim.accounts.mfa import MfaUnavailable
from luim.api.routers.legal import legal_service_from_state
from luim.privacy.deletion import DeletionRejected, DeletionService
from luim.privacy.export import ExportError, ExportService
from luim.privacy.legal import privacy_categories
from luim.privacy.reauth import (
    ReauthClaim,
    ReauthError,
    ReauthService,
    ReauthUnavailable,
    get_reauth_service,
    require_recent_reauth,
    session_claims,
)
from luim.security.errors import FieldError, InputValidationError, error_response
from luim.security.ratelimit import RateLimiterUnavailable
from luim.security.validation import StrictModel, bounded_str

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/privacy", tags=["privacy"])

NO_STORE = {"Cache-Control": "no-store"}
UNAVAILABLE_MESSAGE = "Re-authentication is temporarily unavailable. Try again shortly."
PRIVACY_UNAVAILABLE_MESSAGE = "Privacy requests are temporarily unavailable. Try again shortly."
EXPORT_SERVICE_STATE_ATTR = "export_service"
DELETION_SERVICE_STATE_ATTR = "deletion_service"
COOKIE_CONSENT_PER_HOUR = 30

# Privacy rights stay reachable with unverified email or pending terms; a full Session is required.
PRIVACY_SIGNED_IN = Policy(allow_unverified=True, allow_terms_pending=True)
COOKIE_CONSENT_POLICY = PUBLIC  # visitors choose too; signed-in callers are recorded by user id


PasswordField = bounded_str(1024, min_length=1)
CodeField = bounded_str(64)


class ReauthRequest(StrictModel):
    password: PasswordField
    code: CodeField | None = None


class DeletionCreateRequest(StrictModel):
    confirm_irreversible: bool


class CookieConsentRequest(StrictModel):
    choice: Literal["accept", "reject"]


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _privacy_unavailable() -> Response:
    return error_response(503, "service_unavailable", PRIVACY_UNAVAILABLE_MESSAGE, headers=NO_STORE)


def _state_service(request: Request, attr: str, kind: type) -> Any:
    service = getattr(request.app.state, attr, None)
    if not isinstance(service, kind):
        logger.error("no %s configured; refusing %s", attr, request.url.path)
        return None
    return service


# ==================================================================== re-authentication


@router.post("/reauth")
async def reauthenticate(
    body: ReauthRequest,
    request: Request,
    subject: Subject = Depends(require(PRIVACY_SIGNED_IN)),
    claims: AccessClaims = Depends(session_claims),
    service: ReauthService = Depends(get_reauth_service),
) -> Response:
    """Re-authenticate this Session for 5 minutes (export, deletion, Admin security actions)."""
    try:
        claim = await service.reauthenticate(
            subject.user_id, claims.session_id, body.password, body.code, ip=_client_ip(request)
        )
    except ReauthError as exc:
        return error_response(exc.status, exc.code, str(exc), retry_after_s=exc.retry_after_s)
    except (ReauthUnavailable, RateLimiterUnavailable, MfaUnavailable) as exc:
        logger.error("re-authentication unavailable (%s)", type(exc).__name__)
        return error_response(503, "service_unavailable", UNAVAILABLE_MESSAGE)
    return JSONResponse(
        {
            "status": "reauthenticated",
            "method": claim.method,
            "expires_in": max(1, int(claim.expires_at - claim.issued_at)),
            "expires_at": claim.expires_at_dt.isoformat(),
        },
        headers=NO_STORE,
    )


# ==================================================================== PII categories


@router.get("/categories")
async def list_categories(request: Request, subject: Subject = Depends(require(PRIVACY_SIGNED_IN))) -> Response:
    """PII_Inventory categories with purpose and retention period (Req 21.6)."""
    config = getattr(request.app.state, "config", None)
    retention = getattr(config, "retention", None)
    return JSONResponse({"categories": privacy_categories(retention=retention)}, headers=NO_STORE)


# ==================================================================== exports


@router.post("/exports", status_code=202)
async def create_export(
    request: Request,
    subject: Subject = Depends(require(PRIVACY_SIGNED_IN)),
    _reauth: ReauthClaim = Depends(require_recent_reauth),
) -> Response:
    """Start a data export after a fresh re-authentication (Req 21.1, 21.6)."""
    service = _state_service(request, EXPORT_SERVICE_STATE_ATTR, ExportService)
    if service is None:
        return _privacy_unavailable()
    try:
        created = await service.request(subject.user_id, ip=_client_ip(request))
    except ExportError as exc:
        return error_response(exc.status, exc.code, str(exc), headers=NO_STORE)
    except Exception as exc:  # noqa: BLE001 - store or audit failure: reveal nothing
        logger.error("export request failed (%s)", type(exc).__name__)
        return _privacy_unavailable()
    return JSONResponse(
        {"export": created.public(service.clock(), service.download_window)}, status_code=202, headers=NO_STORE
    )


@router.get("/exports")
async def list_exports(request: Request, subject: Subject = Depends(require(PRIVACY_SIGNED_IN))) -> Response:
    """The caller's exports, newest first; ``export_allowed`` is false while one is open (Req 21.6)."""
    service = _state_service(request, EXPORT_SERVICE_STATE_ATTR, ExportService)
    if service is None:
        return _privacy_unavailable()
    try:
        exports = await service.status(subject.user_id)
    except Exception as exc:  # noqa: BLE001
        logger.error("export status failed (%s)", type(exc).__name__)
        return _privacy_unavailable()
    allowed = not any(e["status"] in ("pending", "in_progress") for e in exports)
    return JSONResponse({"exports": exports, "export_allowed": allowed}, headers=NO_STORE)


@router.get("/exports/{export_id}/download")
async def download_export(
    export_id: Annotated[str, Path(max_length=64)], request: Request, subject: Subject = Depends(require(PRIVACY_SIGNED_IN))
) -> Response:
    """The archive, for its owner only, within 7 days of completion (Req 21.7)."""
    service = _state_service(request, EXPORT_SERVICE_STATE_ATTR, ExportService)
    if service is None:
        return _privacy_unavailable()
    try:
        archive = await service.download(export_id[:64], subject.user_id, ip=_client_ip(request))
    except ExportError as exc:
        return error_response(exc.status, exc.code, str(exc), headers=NO_STORE)
    except Exception as exc:  # noqa: BLE001
        logger.error("export download failed (%s)", type(exc).__name__)
        return _privacy_unavailable()
    return Response(
        archive.content,
        media_type=archive.media_type,
        headers={**NO_STORE, "Content-Disposition": f'attachment; filename="{archive.filename}"'},
    )


# ==================================================================== deletions


@router.post("/deletions", status_code=202)
async def create_deletion(
    body: DeletionCreateRequest,
    request: Request,
    subject: Subject = Depends(require(PRIVACY_SIGNED_IN)),
    _reauth: ReauthClaim = Depends(require_recent_reauth),
) -> Response:
    """Start account deletion after re-authentication and the irreversible confirmation (Req 21.2, 21.6)."""
    if body.confirm_irreversible is not True:
        raise InputValidationError(
            [FieldError("confirm_irreversible", "must_be_true")],
            "Confirm that deleting your account cannot be undone.",
        )
    service = _state_service(request, DELETION_SERVICE_STATE_ATTR, DeletionService)
    if service is None:
        return _privacy_unavailable()
    try:
        created = await service.request_deletion(subject.user_id, ip=_client_ip(request))
    except (DeletionRejected, ValueError):
        return error_response(409, "deletion_unavailable", "This account cannot be deleted.", headers=NO_STORE)
    except Exception as exc:  # noqa: BLE001 - store, audit or Security_Event failure
        logger.error("deletion request failed (%s)", type(exc).__name__)
        return _privacy_unavailable()
    return JSONResponse({"deletion": created.public(), "signed_out": True}, status_code=202, headers=NO_STORE)


@router.get("/deletions")
async def list_deletions(request: Request, subject: Subject = Depends(require(PRIVACY_SIGNED_IN))) -> Response:
    """The caller's deletion requests, newest first (Req 21.6)."""
    service = _state_service(request, DELETION_SERVICE_STATE_ATTR, DeletionService)
    if service is None:
        return _privacy_unavailable()
    try:
        deletions = await service.status(subject.user_id)
    except Exception as exc:  # noqa: BLE001
        logger.error("deletion status failed (%s)", type(exc).__name__)
        return _privacy_unavailable()
    return JSONResponse({"deletions": deletions}, headers=NO_STORE)


# ==================================================================== cookie consent


@router.post("/cookie-consent")
async def record_cookie_consent(
    body: CookieConsentRequest,
    request: Request,
    subject: Subject = Depends(require(COOKIE_CONSENT_POLICY)),
) -> Response:
    """Audit a consent choice where analytics is enabled (Req 22.5, 22.6); 404 otherwise."""
    service = legal_service_from_state(request.app.state)
    if service is None or not service.analytics_enabled:
        return error_response(404, "not_found", "There is no consent to record.", headers=NO_STORE)
    if service.store is None:
        return _privacy_unavailable()
    ip = _client_ip(request)
    limiter = getattr(request.app.state, "auth_rate_limiter", None)
    if limiter is not None:
        key = f"cookie_consent:{ip or 'unknown'}"
        try:
            retry = await asyncio.to_thread(limiter.hit, key, COOKIE_CONSENT_PER_HOUR, 3600)
        except RateLimiterUnavailable:
            return _privacy_unavailable()
        if retry is not None:
            return error_response(
                429, "rate_limited", "Too many requests. Try again later.", retry_after_s=retry, headers=NO_STORE
            )
    try:
        recorded = await service.record_cookie_consent(subject.user_id, body.choice, ip=ip)
    except Exception as exc:  # noqa: BLE001 - audit failure: the choice is not recorded
        logger.error("cookie consent not recorded (%s)", type(exc).__name__)
        return _privacy_unavailable()
    return JSONResponse(recorded, headers=NO_STORE)
