"""Generation run endpoints (task 28.1, Req 1.1).

Runs are read from the orchestrator's checkpoint store
(:func:`luim.api.deps.get_state_manager`, Redis by default). A run belongs to
``run.params["owner_id"]``; users see their own runs, admins see all.

* ``GET /api/runs`` - the caller's runs, newest first (``limit`` <= 200).
* ``GET /api/runs/{run_id}`` - one run with the log tail. Every run summary
  (list, detail, WS status) carries ``completed_phases``.
* ``POST /api/runs/{run_id}/approve`` - review-mode gate: resumes a run paused
  after SPEC. 409 if the run is not awaiting approval.
* ``WS /api/runs/{run_id}/events`` - progress stream. Auth: ``?token=<access
  token>`` or a first message ``{"token": "..."}`` within 10 s. Messages:
  ``{"type": "status", "run": {...}}`` on phase/status changes,
  ``{"type": "log", "entry": {...}}`` per new log entry, finally
  ``{"type": "end", "status": ...}`` and a normal close once the run is
  completed, failed or cancelled. Errors: ``{"type": "error"}`` then close
  code 4401 (auth), 4404 (unknown/foreign run) or 1011 (store unavailable).
  The server polls the checkpoint store every ``api.ws_poll_interval_seconds``.

Access (paid-access task 7.17): list, detail and the WebSocket are
:data:`RUN_VIEW` (signed in, verified; runs are owner-filtered here, Admins
see all); approval is :data:`~luim.api.policies.STUDIO`. The WebSocket
cannot use the HTTP dependency, so it authenticates the token with the
Access_Gate itself and runs the same ``decide()``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, WebSocket, WebSocketDisconnect, status
from starlette.concurrency import run_in_threadpool

from luim.access.decide import decide
from luim.access.gate import Gate, GateUnavailable, TokenInvalid, get_gate
from luim.access.model import Deny, ResourceFacts
from luim.access.registry import policy
from luim.api.auth import AuthUser
from luim.api.deps import (
    get_config,
    get_run_launcher,
    get_state_manager,
    require_user,
    user_from_subject,
)
from luim.api.launcher import RunLauncher
from luim.api.policies import SIGNED_IN, STUDIO
from luim.config.schema import AppConfig
from luim.models.base import utc_now
from luim.models.run import GenerationRun
from luim.orchestrator.state_manager import StateManager, StateStoreError
from luim.security.origins import OriginAllowlist, header_values

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["runs"])

TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
MAX_RUNS = 200
LOG_TAIL = 200
WS_AUTH_TIMEOUT_SECONDS = 10.0
WS_BACKLOG = 500

RUN_VIEW = SIGNED_IN


# ================================================================ helpers


def run_owner(run: GenerationRun) -> str | None:
    owner = run.params.get("owner_id")
    return owner if isinstance(owner, str) else None


def can_view(user: AuthUser, run: GenerationRun) -> bool:
    return user.is_admin or run_owner(run) == user.id


def course_slug_of(run: GenerationRun) -> str | None:
    state: dict[str, Any] = dict(run.checkpoint.state) if run.checkpoint else {}
    for phase, key in (("execute", "course_slug"), ("spec", "course_slug"), ("understand", "program_slug")):
        section = state.get(phase)
        if isinstance(section, dict) and isinstance(section.get(key), str):
            return section[key]
    return None


def completed_phases(run: GenerationRun) -> list[str]:
    return list(run.checkpoint.completed_task_ids) if run.checkpoint else []


def awaiting_approval(run: GenerationRun) -> bool:
    return run.mode == "review" and run.status == "paused" and "spec" in completed_phases(run)


def run_summary(run: GenerationRun) -> dict[str, Any]:
    return {
        "id": str(run.id),
        "program_name": run.program_name,
        "mode": run.mode,
        "phase": run.phase,
        "status": run.status,
        "error": run.error,
        "course_slug": course_slug_of(run),
        "awaiting_approval": awaiting_approval(run),
        # Included so WS status messages keep the phase stepper accurate.
        "completed_phases": completed_phases(run),
        "cost_usd": str(run.cost_usd),
        "cost_cap_usd": str(run.cost_cap_usd) if run.cost_cap_usd is not None else None,
        "created_at": run.created_at.isoformat(),
        "updated_at": run.updated_at.isoformat(),
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
    }


def _store_unavailable(exc: StateStoreError) -> HTTPException:
    logger.error("run store unavailable: %s", exc)
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "run store unavailable")


async def load_run(state_manager: StateManager, run_id: UUID) -> GenerationRun | None:
    try:
        loaded = await run_in_threadpool(state_manager.load, run_id)
    except StateStoreError as exc:
        raise _store_unavailable(exc) from exc
    return loaded[0] if loaded else None


async def visible_run(state_manager: StateManager, run_id: UUID, user: AuthUser) -> GenerationRun:
    run = await load_run(state_manager, run_id)
    if run is None or not can_view(user, run):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")  # same answer for foreign runs
    return run


def _all_visible(state_manager: StateManager, user: AuthUser) -> list[GenerationRun]:
    runs: list[GenerationRun] = []
    for rid in state_manager.list_run_ids():
        loaded = state_manager.load(rid)
        if loaded is not None and can_view(user, loaded[0]):
            runs.append(loaded[0])
    runs.sort(key=lambda r: r.created_at, reverse=True)
    return runs


async def visible_runs(state_manager: StateManager, user: AuthUser) -> list[GenerationRun]:
    try:
        return await run_in_threadpool(_all_visible, state_manager, user)
    except StateStoreError as exc:
        raise _store_unavailable(exc) from exc


# ============================================================== endpoints


@router.get("/runs")
async def list_runs(
    limit: int = Query(50, ge=1, le=MAX_RUNS),
    user: AuthUser = Depends(require_user(RUN_VIEW)),
    state_manager: StateManager = Depends(get_state_manager),
) -> list[dict[str, Any]]:
    return [run_summary(r) for r in (await visible_runs(state_manager, user))[:limit]]


@router.get("/runs/{run_id}")
async def get_run(
    run_id: Annotated[UUID, Path(json_schema_extra={"maxLength": 36})],
    user: AuthUser = Depends(require_user(RUN_VIEW)),
    state_manager: StateManager = Depends(get_state_manager),
) -> dict[str, Any]:
    run = await visible_run(state_manager, run_id, user)
    return {
        **run_summary(run),
        "params": {k: v for k, v in run.params.items() if k != "owner_id"},
        "log_count": len(run.logs),
        "logs": [e.to_dict() for e in run.logs[-LOG_TAIL:]],
    }


@router.post("/runs/{run_id}/approve", status_code=status.HTTP_202_ACCEPTED)
async def approve_run(
    run_id: Annotated[UUID, Path(json_schema_extra={"maxLength": 36})],
    user: AuthUser = Depends(require_user(STUDIO)),
    state_manager: StateManager = Depends(get_state_manager),
    launcher: RunLauncher = Depends(get_run_launcher),
) -> dict[str, Any]:
    run = await visible_run(state_manager, run_id, user)
    if run.mode != "review":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"run is in {run.mode} mode; only review-mode runs pause for spec approval",
        )
    if not awaiting_approval(run):
        raise HTTPException(status.HTTP_409_CONFLICT, f"run is {run.status}, not awaiting spec approval")

    # Claim the approval before launching so a second request gets 409.
    try:
        loaded = await run_in_threadpool(state_manager.load, run_id)
        if loaded is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
        claimed, state = loaded
        if not awaiting_approval(claimed):
            raise HTTPException(status.HTTP_409_CONFLICT, f"run is {claimed.status}, not awaiting spec approval")
        claimed.status = "running"
        claimed.updated_at = max(utc_now(), claimed.updated_at)
        claimed.log("spec approved via API", approved_by=user.id)
        await run_in_threadpool(
            lambda: state_manager.save(claimed, state, completed=completed_phases(claimed))
        )
    except StateStoreError as exc:
        raise _store_unavailable(exc) from exc
    launcher.approve(run_id)
    logger.info("run %s approved by %s", run_id, user.id)
    return {"run_id": str(run_id), "status": "running", "events_url": f"/api/runs/{run_id}/events"}


# ============================================================== websocket


def _ws_origin_allowed(websocket: WebSocket, config: AppConfig) -> bool:
    """Allow exact browser origins, or no Origin for native token-authenticated clients."""
    origins = config.security.cors_origins
    configured = origins if origins is not None else config.api.cors_origins
    request_origins = header_values(websocket.scope, b"origin")
    if not request_origins:
        # Native clients do not have a browser Origin. They still must authenticate
        # with the first short-lived access-token message after the upgrade.
        return True
    return len(request_origins) == 1 and OriginAllowlist(configured).allows(request_origins[0])


async def _ws_user(websocket: WebSocket, gate: Gate | None) -> AuthUser | None:
    """Authenticate the first WebSocket message with a short-lived access token."""
    if gate is None:
        logger.error("no access gate configured; refusing run events")
        return None
    try:
        message = await asyncio.wait_for(websocket.receive_json(), timeout=WS_AUTH_TIMEOUT_SECONDS)
    except (TimeoutError, ValueError, KeyError):
        return None
    token = message.get("token") if isinstance(message, dict) else None
    if not isinstance(token, str) or not token:
        return None
    try:
        subject = await gate.authenticate(token)
    except (TokenInvalid, GateUnavailable):
        return None
    if isinstance(decide(subject, RUN_VIEW, ResourceFacts(now=gate.clock())), Deny):
        return None
    return user_from_subject(subject)


async def _close(websocket: WebSocket, code: int, detail: str) -> None:
    await websocket.send_json({"type": "error", "detail": detail})
    await websocket.close(code=code)


@router.websocket("/runs/{run_id}/events")
@policy(RUN_VIEW)  # declared for the registry; enforced in _ws_user (no HTTP dependency here)
async def run_events(
    websocket: WebSocket,
    run_id: str,
    config: AppConfig = Depends(get_config),
    state_manager: StateManager = Depends(get_state_manager),
    gate: Gate | None = Depends(get_gate),
) -> None:
    # Validate the browser Origin before accepting the upgrade. A query token is
    # never an authentication channel, so reject it without exposing its value.
    query_keys = {key.casefold() for key in websocket.query_params.keys()}
    query_token = bool(query_keys & {"token", "access_token", "refresh_token"})
    if not _ws_origin_allowed(websocket, config):
        await websocket.close(code=4403)
        return
    if query_token:
        await websocket.close(code=4401)
        return
    await websocket.accept()
    try:
        user = await _ws_user(websocket, gate)
        if user is None:
            await _close(websocket, 4401, "not authenticated")
            return
        try:
            rid = UUID(run_id)
        except ValueError:
            await _close(websocket, 4404, "run not found")
            return

        interval = config.api.ws_poll_interval_seconds
        sent = 0
        last: tuple[str, str] | None = None
        first = True
        while True:
            try:
                loaded = await run_in_threadpool(state_manager.load, rid)
            except StateStoreError:
                await _close(websocket, 1011, "run store unavailable")
                return
            run = loaded[0] if loaded else None
            if run is None or not can_view(user, run):
                await _close(websocket, 4404, "run not found")
                return
            if first:
                sent = max(0, len(run.logs) - WS_BACKLOG)
                first = False
            if len(run.logs) < sent:  # store was rewritten; never re-send everything
                sent = len(run.logs)
            current = (run.phase, run.status)
            if current != last:
                await websocket.send_json({"type": "status", "run": run_summary(run)})
                last = current
            for entry in run.logs[sent:]:
                await websocket.send_json({"type": "log", "entry": entry.to_dict()})
            sent = len(run.logs)
            if run.status in TERMINAL_STATUSES:
                await websocket.send_json({"type": "end", "status": run.status, "error": run.error})
                await websocket.close(code=1000)
                return
            await asyncio.sleep(interval)
    except WebSocketDisconnect:
        return
