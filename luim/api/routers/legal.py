"""Legal document and acceptance routes (paid-access task 13.7; Req 5.4, 22.7, 22.8, 22.10).

Routes (prefix ``/api/legal``)
    ==============================  ==========  ===============================================
    ``GET  /api/legal``             public      documents in effect: type, version, effective
                                                date and page link (footer links, Req 22.10)
    ``GET  /api/legal/pending``     signed in   versions the caller must (re-)accept (Req 22.7)
    ``GET  /api/legal/{doc_type}``  public      text of the version in effect with version and
                                                effective date (``terms``, ``privacy``,
                                                ``cookies``); 404 when none is in effect
    ``POST /api/legal/accept``      signed in   ``{"documents": [{"type", "version"}]}``; records
                                                ``legal_acceptances`` + Audit_Log (Req 22.8);
                                                409 ``legal_version_not_current`` for a stale
                                                version
    ==============================  ==========  ===============================================

The SPA pages ``/legal/{type}`` and ``/legal/accept`` (Caddy sends every non-API
path to the SPA) read these routes. The signed-in routes stay reachable while
re-acceptance is pending or the email is unverified, so a user can always get
unblocked. Access is restored from the next request after acceptance: the
Access_Gate reads :meth:`luim.privacy.legal.LegalService.needs_terms` on every
request.

Dependency: ``app.state.legal_service``, else the Gate's ``terms`` source when it
is a :class:`~luim.privacy.legal.LegalService` (:func:`luim.api.wiring.build_gate`),
else one built from ``app.state.config`` (SQL store only where the profile uses
the platform database). Without a store, acceptance answers 503.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import JSONResponse, Response

from luim.access.gate import require
from luim.access.model import Policy, Subject
from luim.access.registry import PUBLIC, policy
from luim.privacy.legal import LegalError, LegalService, SqlLegalAcceptanceStore, document_view
from luim.security.errors import error_response
from luim.security.validation import StrictModel, bounded_list, bounded_str

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/legal", tags=["legal"])

SERVICE_STATE_ATTR = "legal_service"
NO_STORE = {"Cache-Control": "no-store"}
UNAVAILABLE_MESSAGE = "Legal acceptance is temporarily unavailable. Try again shortly."

# Re-acceptance must be possible while it is pending, also before email verification.
LEGAL_SIGNED_IN = Policy(allow_unverified=True, allow_terms_pending=True)


class AcceptItem(StrictModel):
    type: Literal["terms", "privacy", "cookies"]
    version: bounded_str(64, min_length=1)  # type: ignore[valid-type]


class AcceptRequest(StrictModel):
    documents: bounded_list(AcceptItem, max_items=3, min_items=1)  # type: ignore[valid-type]


def legal_service_from_state(state: Any) -> LegalService | None:
    """The app's :class:`LegalService` (see the module docstring); ``None`` without config."""
    service = getattr(state, SERVICE_STATE_ATTR, None)
    if isinstance(service, LegalService):
        return service
    terms = getattr(getattr(state, "access_gate", None), "terms", None)
    if isinstance(terms, LegalService):
        setattr(state, SERVICE_STATE_ATTR, terms)
        return terms
    config = getattr(state, "config", None)
    if config is None:
        return None
    from luim.api.wiring import uses_platform_sql

    store = SqlLegalAcceptanceStore() if uses_platform_sql(config) else None
    service = LegalService.from_config(config, store)
    setattr(state, SERVICE_STATE_ATTR, service)
    return service


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _unavailable() -> Response:
    return error_response(503, "service_unavailable", UNAVAILABLE_MESSAGE, headers=NO_STORE)


def _service(request: Request) -> LegalService | None:
    service = legal_service_from_state(request.app.state)
    if service is None:
        logger.error("no legal service configured; refusing %s", request.url.path)
    return service


@router.get("")
@policy(PUBLIC)
async def list_documents(request: Request) -> Response:
    """Documents in effect with version and effective date (Req 22.10)."""
    service = _service(request)
    docs = service.current_documents() if service is not None else []
    return JSONResponse({"documents": [document_view(d) for d in docs]}, headers=NO_STORE)


@router.get("/pending")
async def pending_documents(request: Request, subject: Subject = Depends(require(LEGAL_SIGNED_IN))) -> Response:
    """Versions the caller must accept before the Platform opens again (Req 22.7)."""
    service = _service(request)
    if service is None:
        return _unavailable()
    try:
        pending = await service.pending(subject.user_id)
    except Exception as exc:  # noqa: BLE001 - store failure: reveal nothing
        logger.error("legal pending check failed (%s)", type(exc).__name__)
        return _unavailable()
    return JSONResponse(
        {"needs_terms": bool(pending), "pending": [document_view(d) for d in pending]}, headers=NO_STORE
    )


@router.get("/{doc_type}")
@policy(PUBLIC)
async def read_document(doc_type: Annotated[str, Path(max_length=32)], request: Request) -> Response:
    """The version in effect of one document with its text (Req 22.10)."""
    service = _service(request)
    if service is None:
        return error_response(404, "legal_document_not_found", "No such legal document is in effect.")
    try:
        text = service.read(doc_type)
    except LegalError as exc:
        return error_response(exc.status, exc.code, str(exc), headers=NO_STORE)
    return JSONResponse(text.public(), headers=NO_STORE)


@router.post("/accept")
async def accept_documents(
    body: AcceptRequest,
    request: Request,
    subject: Subject = Depends(require(LEGAL_SIGNED_IN)),
) -> Response:
    """Record acceptance of the versions in effect (Req 5.4, 22.8)."""
    service = _service(request)
    if service is None or service.store is None:
        return _unavailable()
    try:
        outcome = await service.accept(
            subject.user_id, [(d.type, d.version) for d in body.documents], ip=_client_ip(request)
        )
    except LegalError as exc:
        return error_response(exc.status, exc.code, str(exc), headers=NO_STORE)
    except Exception as exc:  # noqa: BLE001 - store or audit failure: nothing was recorded
        logger.error("legal acceptance failed (%s)", type(exc).__name__)
        return _unavailable()
    return JSONResponse(outcome.public(), headers=NO_STORE)


__all__ = [
    "LEGAL_SIGNED_IN",
    "SERVICE_STATE_ATTR",
    "AcceptItem",
    "AcceptRequest",
    "accept_documents",
    "legal_service_from_state",
    "list_documents",
    "pending_documents",
    "read_document",
    "router",
]
