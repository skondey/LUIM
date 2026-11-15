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
* ``GET /api/me/shell`` - what the Dashboard_Shell needs at start (luim task 4.1;
  Req 7.10, 7.11, 8.3, 8.5, 20.3): ``{display_name, display_name_stored,
  environment, nav: {allowed: [item ids]}, latest_run_id}``. ``environment`` is
  ``app.environment`` unchanged, or ``null`` when it is exactly ``production``.
  ``nav.allowed`` lists the Studio and Admin Sidebar items the caller may open:
  the section's role policy (Studio: Authors and Admins, Req 8.3; Admin: Admins,
  Req 8.4) and the item's :data:`~ddi_ai.api.routers.access.SPA_ROUTES` entry,
  both through the pure ``decide()`` that ``/api/access/check`` uses, so no
  refusal is audited. ``latest_run_id`` is the caller's newest run (``null``
  when there is none, the Runs item is hidden, or the run store fails).
  Without a stored Display_Name, ``display_name`` is the email local part
  truncated to 80 code points and is not stored.
* ``PUT /api/me/display-name`` - ``{display_name}`` (Req 6.7, 20.2, 20.8): trimmed,
  NFC-normalised, 1-80 code points, no control characters, stored in
  ``users.display_name_ct``; 422 ``invalid_input`` naming the rule otherwise, and
  the stored name is unchanged. The store is ``app.state.display_name_store``
  (:mod:`ddi_ai.accounts.display_name`, wired at startup); without one, or when it
  fails, the answer is 503 ``profile_data_unavailable``.

Task 7.17 includes this router in the app.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import AllowInfNan, BaseModel, Strict
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection

from ddi_ai.access.decide import NOT_FOUND, decide
from ddi_ai.access.gate import AccessClaims, AccessDenied, Gate, get_gate, require
from ddi_ai.access.model import Deny, Policy, ResourceFacts, Subject
from ddi_ai.accounts.display_name import MESSAGES as DISPLAY_NAME_MESSAGES
from ddi_ai.accounts.display_name import (
    DisplayNameStore,
    DisplayNameUnavailable,
    display_name_problem,
    normalise_display_name,
)
from ddi_ai.accounts.preferences import PLAYBACK_SPEEDS, PreferenceStore, is_allowed_speed
from ddi_ai.accounts.sessions import SessionAccessDenied, SessionManager
from ddi_ai.api.deps import get_config, get_state_manager
from ddi_ai.api.routers.access import (
    ADMIN_PAGE,
    STUDIO_PAGE,
    AccessCatalogue,
    check_route,
    get_access_catalogue,
)
from ddi_ai.api.routers.auth import (
    clear_session_cookies,
    client_ip,
    get_access_claims,
    get_session_manager,
    safe_ip,
    session_manager_from_state,
)
from ddi_ai.config.schema import AppConfig
from ddi_ai.learning.notifications import MAX_NOTIFICATIONS, Notification, run_owner, select_notifications
from ddi_ai.models.run import GenerationRun
from ddi_ai.orchestrator.state_manager import StateManager
from ddi_ai.security.errors import ApiError, FieldError, InputValidationError
from ddi_ai.security.validation import StrictModel, bounded_str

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


# ------------------------------------------------------------------ Dashboard_Shell (luim task 4.1)

DISPLAY_NAME_STORE_STATE_ATTR = "display_name_store"
# Signed-in callers only, each reading and writing just their own row (keyed by the Subject).
SHELL = Policy()
DISPLAY_NAME = Policy()
PRODUCTION_ENVIRONMENT = "production"  # exact, case-sensitive (Req 7.10, 7.11)
PROFILE_DATA_UNAVAILABLE = "profile_data_unavailable"
PROFILE_DATA_UNAVAILABLE_MESSAGE = "Your profile is temporarily unavailable. Try again shortly."
_NO_STORE = {"Cache-Control": "no-store"}

# Sidebar items whose visibility the server reports (Req 8.3-8.5): item id -> a dashboard path
# matching the item's SPA_ROUTES entry. Each section also needs its role policy.
STUDIO_NAV_ITEMS: tuple[tuple[str, str], ...] = (
    ("runs", "/runs/latest"),  # "/runs/:id"; Runs opens the newest run or /courses
    ("consent", "/consent"),
    ("upload-recording", "/enroll/upload"),
    ("record-microphone", "/enroll/microphone"),
    ("voice-profiles", "/profiles"),
    ("edit-program", "/programs/edit"),
)
ADMIN_NAV_ITEMS: tuple[tuple[str, str], ...] = (
    ("admin-console", "/admin/users"),
    ("org-branding", "/organisation/branding"),
)
NAV_SECTIONS: tuple[tuple[Policy, tuple[tuple[str, str], ...]], ...] = (
    (STUDIO_PAGE, STUDIO_NAV_ITEMS),
    (ADMIN_PAGE, ADMIN_NAV_ITEMS),
)


def display_name_store_from_state(state: Any) -> DisplayNameStore | None:
    store = getattr(state, DISPLAY_NAME_STORE_STATE_ATTR, None)
    return store if isinstance(store, DisplayNameStore) else None


def _profile_unavailable() -> ApiError:
    return ApiError(503, PROFILE_DATA_UNAVAILABLE, PROFILE_DATA_UNAVAILABLE_MESSAGE, headers=_NO_STORE)


def get_display_name_store(request: Request) -> DisplayNameStore:
    store = display_name_store_from_state(request.app.state)
    if store is None:
        logger.error("no display name store configured; refusing %s", request.url.path)
        raise _profile_unavailable()
    return store


def environment_badge(environment: str) -> str | None:
    """``app.environment`` unchanged, or ``None`` when it is exactly ``production``."""
    return None if environment == PRODUCTION_ENVIRONMENT else environment


def nav_allowed(subject: Subject, catalogue: AccessCatalogue, now: datetime) -> list[str]:
    """Studio and Admin item ids the Subject may open (pure ``decide()``; nothing is audited)."""
    allowed: list[str] = []
    for section_policy, items in NAV_SECTIONS:
        if isinstance(decide(subject, section_policy, ResourceFacts(now=now)), Deny):
            continue
        for item_id, path in items:
            if check_route(subject, path, catalogue, now).allow:
                allowed.append(item_id)
    return allowed


def _same_owner(owner: object, user_id: object) -> bool:
    if not isinstance(owner, str) or user_id is None:
        return False
    try:
        return uuid.UUID(owner) == uuid.UUID(str(user_id))
    except ValueError:
        return owner == str(user_id)


def latest_run_id(state_manager: StateManager, user_id: object) -> str | None:
    """Id of the newest run whose ``params.owner_id`` is the caller (blocking; run in a thread)."""
    newest = None
    for run_id in state_manager.list_run_ids():
        loaded = state_manager.load(run_id)
        if loaded is None:
            continue
        run = loaded[0]
        if _same_owner(run.params.get("owner_id"), user_id) and (newest is None or run.created_at > newest.created_at):
            newest = run
    return None if newest is None else str(newest.id)


class NavOut(BaseModel):
    allowed: list[str]


class ShellOut(BaseModel):
    display_name: str
    display_name_stored: bool
    environment: str | None
    nav: NavOut
    latest_run_id: str | None


@router.get("/shell", response_model=ShellOut)
async def get_shell(
    subject: Subject = Depends(require(SHELL)),
    store: DisplayNameStore = Depends(get_display_name_store),
    config: AppConfig = Depends(get_config),
    catalogue: AccessCatalogue = Depends(get_access_catalogue),
    gate: Gate | None = Depends(get_gate),
    state_manager: StateManager = Depends(get_state_manager),
) -> JSONResponse:
    """The Dashboard_Shell start data (Req 7.10, 7.11, 8.3, 8.5, 20.3)."""
    try:
        record = await store.get(subject.user_id)
    except (DisplayNameUnavailable, LookupError) as exc:
        logger.error("reading the display name failed (%s)", type(exc).__name__)
        raise _profile_unavailable() from None
    except Exception as exc:  # noqa: BLE001 - fail with a 503, never a stack trace
        logger.error("reading the display name failed (%s)", type(exc).__name__)
        raise _profile_unavailable() from None

    now = gate.clock() if gate is not None else datetime.now(UTC)
    try:
        allowed = await run_in_threadpool(nav_allowed, subject, catalogue, now)
    except Exception as exc:  # noqa: BLE001 - fail closed: no Studio or Admin item
        logger.error("navigation check failed (%s); hiding Studio and Admin items", type(exc).__name__)
        allowed = []

    run_id: str | None = None
    if "runs" in allowed:
        try:
            run_id = await run_in_threadpool(latest_run_id, state_manager, subject.user_id)
        except Exception as exc:  # noqa: BLE001 - Runs then opens /courses (Req 8.3)
            logger.warning("latest run lookup failed (%s)", type(exc).__name__)

    body = ShellOut(
        display_name=record.display_name,
        display_name_stored=record.stored,
        environment=environment_badge(config.app.environment),
        nav=NavOut(allowed=allowed),
        latest_run_id=run_id,
    )
    return JSONResponse(body.model_dump(), headers=dict(_NO_STORE))


DisplayNameText = bounded_str(400)  # the 1-80 code point rule is checked after trim and NFC


class DisplayNameIn(StrictModel):
    display_name: DisplayNameText


class DisplayNameOut(BaseModel):
    display_name: str


@router.put("/display-name", response_model=DisplayNameOut)
async def put_display_name(
    body: DisplayNameIn,
    subject: Subject = Depends(require(DISPLAY_NAME)),
    store: DisplayNameStore = Depends(get_display_name_store),
) -> JSONResponse:
    """Store the caller's Display_Name (Req 6.7, 20.2); invalid input leaves it unchanged (Req 20.8)."""
    rule = display_name_problem(body.display_name)
    if rule is not None:
        raise InputValidationError([FieldError(name="display_name", rule=rule)], DISPLAY_NAME_MESSAGES[rule])
    name = normalise_display_name(body.display_name)
    try:
        await store.set(subject.user_id, name)
    except Exception as exc:  # noqa: BLE001 - DisplayNameUnavailable, LookupError, anything else
        logger.error("saving the display name failed (%s)", type(exc).__name__)
        raise _profile_unavailable() from None
    return JSONResponse(DisplayNameOut(display_name=name).model_dump(), headers=dict(_NO_STORE))


# ------------------------------------------------------------------ notifications (luim task 5.7)

# Signed-in callers only; the list holds just the caller's own runs (``params.owner_id``).
NOTIFICATIONS = Policy()
NOTIFICATIONS_UNAVAILABLE = "notifications_unavailable"
NOTIFICATIONS_UNAVAILABLE_MESSAGE = "Notifications could not be loaded. Try again shortly."


def owned_runs(state_manager: StateManager, user_id: object) -> list[GenerationRun]:
    """Every stored run whose ``params.owner_id`` is the caller (blocking; run in a thread)."""
    runs: list[GenerationRun] = []
    for run_id in state_manager.list_run_ids():
        loaded = state_manager.load(run_id)
        if loaded is not None and _same_owner(loaded[0].params.get("owner_id"), user_id):
            runs.append(loaded[0])
    return runs


def notification_items(runs: list[GenerationRun], now: datetime) -> list[Notification]:
    """Req 20.5 selection over runs already filtered to the caller.

    :func:`~ddi_ai.learning.notifications.select_notifications` compares owner ids as text;
    the runs here passed the UUID-aware owner check, so each stored owner spelling is
    selected on its own and the results merged in the same order and cap.
    """
    owners = {owner for run in runs if (owner := run_owner(run)) is not None}
    picked: dict[str, Notification] = {}
    for owner in owners:
        for item in select_notifications(runs, owner, now):
            current = picked.get(item.run_id)
            if current is None or item.changed_at > current.changed_at:
                picked[item.run_id] = item
    ordered = sorted(picked.values(), key=lambda n: n.run_id)
    ordered.sort(key=lambda n: n.changed_at, reverse=True)
    return ordered[:MAX_NOTIFICATIONS]


@router.get("/notifications")
async def get_notifications(
    subject: Subject = Depends(require(NOTIFICATIONS)),
    gate: Gate | None = Depends(get_gate),
    state_manager: StateManager = Depends(get_state_manager),
) -> JSONResponse:
    """Up to 20 of the caller's runs awaiting approval, completed or failed in the last 168 h (Req 20.5)."""
    now = gate.clock() if gate is not None else datetime.now(UTC)
    try:
        runs = await run_in_threadpool(owned_runs, state_manager, subject.user_id)
        items = notification_items(runs, now)
    except Exception as exc:  # noqa: BLE001 - the panel shows its error state (Req 20.9)
        logger.error("loading notifications failed (%s)", type(exc).__name__)
        raise ApiError(
            503, NOTIFICATIONS_UNAVAILABLE, NOTIFICATIONS_UNAVAILABLE_MESSAGE, headers=_NO_STORE
        ) from None
    body = {
        "runs": [
            {"id": item.run_id, "status": item.status, "changed_at": item.changed_at.isoformat()} for item in items
        ]
    }
    return JSONResponse(body, headers=dict(_NO_STORE))


__all__ = [
    "ADMIN_NAV_ITEMS",
    "DISPLAY_NAME",
    "DISPLAY_NAME_STORE_STATE_ATTR",
    "LIST_SESSIONS",
    "NOTIFICATIONS",
    "PREFERENCES",
    "PREFERENCE_STORE_STATE_ATTR",
    "REVOKE_SESSION",
    "SHELL",
    "STUDIO_NAV_ITEMS",
    "DisplayNameIn",
    "DisplayNameOut",
    "PreferencesIn",
    "PreferencesOut",
    "SessionList",
    "SessionOut",
    "ShellOut",
    "display_name_store_from_state",
    "environment_badge",
    "get_display_name_store",
    "get_preference_store",
    "latest_run_id",
    "nav_allowed",
    "notification_items",
    "owned_runs",
    "preference_store_from_state",
    "router",
    "session_owner",
]
