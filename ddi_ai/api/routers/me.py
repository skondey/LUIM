"""The caller's own account resources (paid-access task 7.16; Req 18.7-18.9).

* ``GET /api/me/sessions`` - the caller's non-revoked, non-expired Sessions:
  device (browser / OS family), approximate location (city at most), creation
  and last-used times and a ``current`` marker. No IP address is stored or shown
  (Req 15.7, 18.7).
* ``DELETE /api/me/sessions/{session_id}`` - revoke one of the caller's own
  Sessions (Req 18.8). The Access_Gate's owner check answers a missing, revoked,
  malformed or another user's Session id with the identical 404 body
  ``{"error": "not_found"}``, and the target stays unchanged (Req 18.9).
  Revoking the current Session also clears its cookies.

Task 16.15 adds ``/api/me/preferences`` here; task 7.17 includes this router in the app.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Path, Request, Response, status
from pydantic import BaseModel
from starlette.requests import HTTPConnection

from ddi_ai.access.decide import NOT_FOUND
from ddi_ai.access.gate import AccessClaims, AccessDenied, require
from ddi_ai.access.model import Deny, Policy, Subject
from ddi_ai.accounts.sessions import SessionAccessDenied, SessionManager
from ddi_ai.api.routers.auth import (
    clear_session_cookies,
    client_ip,
    get_access_claims,
    get_session_manager,
    safe_ip,
    session_manager_from_state,
)

router = APIRouter(prefix="/api/me", tags=["me"])

MAX_SESSION_ID_LENGTH = 64


async def session_owner(conn: HTTPConnection) -> str | None:
    """Owner resolver for ``{session_id}``: the owning user id, or ``None`` (treated as not found).

    Revoked Sessions count as missing: they are no longer in the caller's list.
    """
    manager = session_manager_from_state(conn.app.state)
    if manager is None:
        raise RuntimeError("no session manager configured")  # the Gate fails closed (503)
    try:
        sid = uuid.UUID(str(conn.path_params.get("session_id", "")))
    except ValueError:
        return None
    record = await manager.store.get(sid)
    if record is None or record.revoked_at is not None:
        return None
    return str(record.user_id)


# Session management stays available before email verification and terms re-acceptance,
# but not to restricted ``mfa_enrolment`` Sessions (Req 17.9).
LIST_SESSIONS = Policy(allow_unverified=True, allow_terms_pending=True)
REVOKE_SESSION = Policy(allow_unverified=True, allow_terms_pending=True, owner=session_owner)


class SessionOut(BaseModel):
    id: str
    device: str | None
    approx_location: str | None
    created_at: datetime
    last_used_at: datetime
    current: bool


class SessionList(BaseModel):
    sessions: list[SessionOut]


def _same(a: str, b: str) -> bool:
    try:
        return uuid.UUID(a) == uuid.UUID(b)
    except ValueError:
        return False


@router.get("/sessions", response_model=SessionList)
async def list_sessions(
    subject: Subject = Depends(require(LIST_SESSIONS)),
    claims: AccessClaims = Depends(get_access_claims),
    manager: SessionManager = Depends(get_session_manager),
) -> SessionList:
    """The caller's live Sessions, most recently used first, the current one marked (Req 18.7)."""
    views = await manager.list_sessions(subject.user_id, current_session_id=claims.session_id)
    return SessionList(
        sessions=[
            SessionOut(
                id=v.id, device=v.device, approx_location=v.approx_location,
                created_at=v.created_at, last_used_at=v.last_used_at, current=v.current,
            )
            for v in views
        ]
    )


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_session(
    request: Request,
    session_id: str = Path(min_length=1, max_length=MAX_SESSION_ID_LENGTH),
    subject: Subject = Depends(require(REVOKE_SESSION)),
    claims: AccessClaims = Depends(get_access_claims),
    manager: SessionManager = Depends(get_session_manager),
) -> Response:
    """Revoke one of the caller's own Sessions (Req 18.8); others' Sessions are a 404 (Req 18.9)."""
    try:
        await manager.revoke(subject.user_id, session_id, source_ip=safe_ip(client_ip(request)))
    except SessionAccessDenied:
        # e.g. an Admin (owner check bypassed) naming another user's Session: same 404 as missing.
        raise AccessDenied.from_deny(Deny(404, NOT_FOUND)) from None
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    if _same(session_id, claims.session_id):
        clear_session_cookies(response)
    return response


__all__ = ["LIST_SESSIONS", "REVOKE_SESSION", "SessionList", "SessionOut", "router", "session_owner"]
