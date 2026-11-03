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
* ``GET /api/me/preferences`` / ``PUT /api/me/preferences`` - the caller's own
  Video_Player preferences ``{"playback_speed": 0.75 | 1 | 1.25}`` (task 16.15;
  Req 4.3, 4.5-4.7). Nothing saved reads as 1x. Any other value is a 422 naming
  the allowed values; a failed save is a 503 and the earlier saved value stays.
  The store is ``app.state.preference_store`` (wired at startup).

Task 7.17 includes this router in the app.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response, status
from pydantic import AllowInfNan, BaseModel, Strict
from starlette.requests import HTTPConnection

from ddi_ai.access.decide import NOT_FOUND
from ddi_ai.access.gate import AccessClaims, AccessDenied, require
from ddi_ai.access.model import Deny, Policy, Subject
from ddi_ai.accounts.preferences import PLAYBACK_SPEEDS, PreferenceStore, is_allowed_speed
from ddi_ai.accounts.sessions import SessionAccessDenied, SessionManager
from ddi_ai.api.routers.auth import (
    clear_session_cookies,
    client_ip,
    get_access_claims,
    get_session_manager,
    safe_ip,
    session_manager_from_state,
)
from ddi_ai.security.errors import FieldError, InputValidationError
from ddi_ai.security.validation import StrictModel

logger = logging.getLogger(__name__)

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


# ------------------------------------------------------------------ preferences

PREFERENCE_STORE_STATE_ATTR = "preference_store"
# Signed-in callers only, each reading and writing just their own row (keyed by the Subject).
PREFERENCES = Policy()
ALLOWED_SPEEDS_TEXT = ", ".join(f"{s:g}" for s in PLAYBACK_SPEEDS)  # "0.75, 1, 1.25"
PREFERENCES_UNAVAILABLE_MESSAGE = "Preferences are temporarily unavailable. Try again shortly."

# JSON numbers only (no strings or booleans), finite; membership is checked in the route.
SpeedValue = Annotated[float, Strict(), AllowInfNan(False)]


class PreferencesIn(StrictModel):
    playback_speed: SpeedValue


class PreferencesOut(BaseModel):
    playback_speed: float


def preference_store_from_state(state: Any) -> PreferenceStore | None:
    return getattr(state, PREFERENCE_STORE_STATE_ATTR, None)


def get_preference_store(request: Request) -> PreferenceStore:
    store = preference_store_from_state(request.app.state)
    if store is None:
        logger.error("no preference store configured; refusing %s", request.url.path)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, PREFERENCES_UNAVAILABLE_MESSAGE)
    return store


@router.get("/preferences", response_model=PreferencesOut)
async def get_preferences(
    subject: Subject = Depends(require(PREFERENCES)),
    store: PreferenceStore = Depends(get_preference_store),
) -> PreferencesOut:
    """The caller's saved playback speed; 1 when nothing valid is saved (Req 4.1, 4.5)."""
    try:
        prefs = await store.get(subject.user_id)
    except Exception as exc:  # noqa: BLE001 - fail with a 503, never a stack trace
        logger.error("reading preferences failed (%s)", type(exc).__name__)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, PREFERENCES_UNAVAILABLE_MESSAGE) from None
    return PreferencesOut(playback_speed=prefs.playback_speed)


@router.put("/preferences", response_model=PreferencesOut)
async def put_preferences(
    body: PreferencesIn,
    subject: Subject = Depends(require(PREFERENCES)),
    store: PreferenceStore = Depends(get_preference_store),
) -> PreferencesOut:
    """Save the caller's playback speed, replacing any earlier one (Req 4.3).

    A failed save is a 503 and leaves the earlier saved value unchanged (Req 4.6).
    """
    if not is_allowed_speed(body.playback_speed):
        raise InputValidationError(
            [FieldError(name="playback_speed", rule="allowed_values")],
            f"playback_speed must be one of {ALLOWED_SPEEDS_TEXT}.",
        )
    try:
        prefs = await store.set_playback_speed(subject.user_id, body.playback_speed)
    except Exception as exc:  # noqa: BLE001
        logger.error("saving preferences failed (%s)", type(exc).__name__)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, PREFERENCES_UNAVAILABLE_MESSAGE) from None
    return PreferencesOut(playback_speed=prefs.playback_speed)


__all__ = [
    "LIST_SESSIONS",
    "PREFERENCES",
    "PREFERENCE_STORE_STATE_ATTR",
    "REVOKE_SESSION",
    "PreferencesIn",
    "PreferencesOut",
    "SessionList",
    "SessionOut",
    "get_preference_store",
    "preference_store_from_state",
    "router",
    "session_owner",
]
