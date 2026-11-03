"""Catalogue routes: public listing and the signed-in user's courses (paid-access task 10.1).

Routes
    ========================  =========  ==================================================
    ``GET /api/catalogue``    public     listed courses, Req 10.2 fields only (Req 7.1, 10.1)
    ``GET /api/me/courses``   signed in  entitled catalogue ∪ own custom courses, plus the
                                         Preview_Lessons of listed courses (Req 10.3-10.6)
    ========================  =========  ==================================================

Both lists are computed per request by
:class:`ddi_ai.billing.catalogue.CatalogueService` and sent with
``Cache-Control: no-store``, so listing, unlisting, activation, expiry and
revocation show on the next request (the 60 s windows of Req 10.3, 10.5, 10.6).
``/api/me/courses`` uses the Entitlements the Access_Gate loaded for the caller
(``Subject.entitlements``, from ``EntitlementStore.active_scopes``) and the
Gate's clock. It never takes a user id from the request, so no caller can list
another user's custom courses (Req 10.4, 11.7).

Dependency: ``app.state.catalogue_service``. When it is not set and the profile
uses the platform database (:func:`ddi_ai.api.wiring.uses_platform_sql`), one is
built over :class:`~ddi_ai.billing.catalogue.SqlCatalogueStore` on first use;
otherwise, and when the store fails, the routes answer 503
``catalogue_unavailable``.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from ddi_ai.access.gate import require
from ddi_ai.access.model import Subject
from ddi_ai.access.registry import PUBLIC, policy
from ddi_ai.api.policies import SIGNED_IN
from ddi_ai.billing.catalogue import CatalogueService, SqlCatalogueStore
from ddi_ai.security.errors import error_response

logger = logging.getLogger(__name__)

router = APIRouter(tags=["catalogue"])

CATALOGUE_PATH = "/api/catalogue"
MY_COURSES_PATH = "/api/me/courses"
SERVICE_STATE_ATTR = "catalogue_service"
NO_STORE = {"Cache-Control": "no-store"}
UNAVAILABLE_CODE = "catalogue_unavailable"
UNAVAILABLE_MESSAGE = "The course catalogue is temporarily unavailable. Try again shortly."

# Explicit Policies (Req 7.8).
CATALOGUE_POLICY = PUBLIC
MY_COURSES_POLICY = SIGNED_IN  # any role, verified email, no Entitlement needed to see one's own list


def catalogue_service_from_state(state: Any) -> CatalogueService | None:
    """``app.state.catalogue_service``, else a SQL-backed one built once (see module docstring)."""
    service = getattr(state, SERVICE_STATE_ATTR, None)
    if isinstance(service, CatalogueService):
        return service
    config = getattr(state, "config", None)
    if config is None:
        return None
    from ddi_ai.api.wiring import uses_platform_sql

    if not uses_platform_sql(config):
        return None
    service = CatalogueService.from_config(config, SqlCatalogueStore())
    setattr(state, SERVICE_STATE_ATTR, service)
    return service


def _now(request: Request) -> datetime:
    gate = getattr(request.app.state, "access_gate", None)
    clock = getattr(gate, "clock", None)
    return clock() if callable(clock) else datetime.now(UTC)


def _unavailable() -> Response:
    return error_response(503, UNAVAILABLE_CODE, UNAVAILABLE_MESSAGE, headers=NO_STORE)


@router.get(CATALOGUE_PATH)
@policy(CATALOGUE_POLICY)
async def list_catalogue(request: Request) -> Response:
    """Listed Catalogue courses with their public summary fields only (Req 7.1, 10.1, 10.2)."""
    service = catalogue_service_from_state(request.app.state)
    if service is None:
        logger.error("no catalogue service configured; refusing %s", request.url.path)
        return _unavailable()
    try:
        courses = await service.catalogue()
    except Exception as exc:  # noqa: BLE001 - store failure: fail closed, reveal nothing
        logger.error("catalogue listing failed (%s)", type(exc).__name__)
        return _unavailable()
    return JSONResponse({"courses": courses}, headers=NO_STORE)


@router.get(MY_COURSES_PATH)
async def list_my_courses(
    request: Request,
    subject: Subject = Depends(require(MY_COURSES_POLICY)),
) -> Response:
    """The caller's entitled catalogue courses and own custom courses (Req 10.3-10.6, 11.7)."""
    service = catalogue_service_from_state(request.app.state)
    if service is None:
        logger.error("no catalogue service configured; refusing %s", request.url.path)
        return _unavailable()
    try:
        mine = await service.my_courses(str(subject.user_id), subject.entitlements, now=_now(request))
    except Exception as exc:  # noqa: BLE001 - store failure: fail closed, reveal nothing
        logger.error("my-courses listing failed (%s)", type(exc).__name__)
        return _unavailable()
    return JSONResponse(mine.body(), headers=NO_STORE)


__all__ = [
    "CATALOGUE_PATH",
    "CATALOGUE_POLICY",
    "MY_COURSES_PATH",
    "MY_COURSES_POLICY",
    "SERVICE_STATE_ATTR",
    "UNAVAILABLE_CODE",
    "catalogue_service_from_state",
    "list_catalogue",
    "list_my_courses",
    "router",
]
