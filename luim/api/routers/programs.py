"""Program_Builder endpoints: estimate, confirmed start, paused-run approval (paid-access task 10.7).

Requirements 7.3, 11.1-11.5, 11.10, 11.11. Billing logic is in
:class:`luim.billing.program_runs.ProgramRunService` (``app.state.program_runs``);
the orchestrator meters the run through ``app.state.program_meter``
(:class:`~luim.billing.run_meter.RunMeter`), handed to the launcher by
:func:`luim.api.deps.get_run_launcher`. ``POST /api/courses/generate`` (Catalogue
production by Authors and Admins) is unchanged and never metered.

=======================================  ===========================================================
route                                    behaviour
=======================================  ===========================================================
``POST /api/programs/estimate``          price the request: ``{estimate_id, usd, credits, balance,
                                         sufficient, shortfall, credit_packs, expires_at}``. Nothing
                                         is reserved and no run starts (Req 11.1).
``POST /api/programs``                   same body plus ``confirm_estimate_id`` (required: 422
                                         without it). Unknown/used id 409 ``estimate_missing``;
                                         expired, other request or other rate 409 ``estimate_stale``.
                                         Caps checked (409 ``cap_reached`` naming the cap and its
                                         reset), then Credits reserved atomically (402
                                         ``insufficient_credits`` with the shortfall and the Credit
                                         packs; nothing reserved). 202 with the run id (Req 11.2-11.3).
``GET /api/programs/{run_id}``           the run summary and its billing: state, reserved Credits,
                                         actual USD, additional Credits needed and approval deadline
                                         while paused, the settlement once ended.
``POST /api/programs/{run_id}/approve``  paused run: reserve the additional Credits and resume (202).
                                         Not enough Credits: the run is cancelled and settled (402
                                         ``insufficient_credits`` with ``run.status="cancelled"``).
``POST /api/programs/{run_id}/decline``  paused run: cancel and settle (Req 11.10).
=======================================  ===========================================================

Access: verified, account-eligible users may create customized courses through
this router. Credit balance, metering, caps, and the server-side creation policy
remain authoritative. Reading and declining are :data:`~luim.api.policies.SIGNED_IN`,
so a user whose creation eligibility lapses can still see and stop a paused run.
Runs are owner filtered: another user's run answers the same 404 as an unknown one
(Req 11.7).
Program_Builder runs run in ``auto`` mode and narrate with the stock voice.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from fastapi.responses import JSONResponse
from pydantic import Field
from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection

from luim.access.gate import RequiredScope
from luim.access.model import Policy, Scope
from luim.api.auth import AuthUser
from luim.api.deps import get_config, get_run_launcher, get_state_manager, require_user
from luim.api.launcher import RunLauncher
from luim.api.policies import COURSE_CREATION, SIGNED_IN
from luim.api.routers.courses import HTTP_422, GenerateRequest, ProgramRunRequest
from luim.api.routers.runs import completed_phases, run_summary, visible_run
from luim.billing.caps import CapRefused
from luim.billing.ledger import InsufficientCredits
from luim.billing.metering import MeteringConfigError, MeteringError, RunBilling, RunSettled
from luim.billing.program_runs import (
    CANCEL_DECLINED,
    CANCEL_INSUFFICIENT,
    EstimateRejected,
    ProgramRunService,
    mark_run_cancelled,
)
from luim.billing.run_meter import PAUSE_PARAM, SETTLEMENT_PARAM, settlement_view
from luim.config.schema import AppConfig
from luim.models.base import utc_now
from luim.models.run import GenerationRun
from luim.orchestrator.agent import OrchestratorError, normalize_program_name
from luim.orchestrator.state_manager import StateManager, StateStoreError
from luim.security.errors import error_response

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/programs", tags=["programs"])

SERVICE_STATE_ATTR = "program_runs"
METER_STATE_ATTR = "program_meter"
NO_STORE = {"Cache-Control": "no-store"}
PROGRAM_MODE = "auto"  # Learners cannot approve review gates (POST /api/runs/{id}/approve is studio-only)
STOCK_VOICE = "stock"
UNAVAILABLE_MESSAGE = "Program generation billing is temporarily unavailable. Try again shortly."


def program_builder_requirement(conn: HTTPConnection) -> RequiredScope:
    """Entitlement resolver: the Program_Builder scope, with the catalogue's Plan ref when known."""
    catalogue = getattr(conn.app.state, "catalogue", None)
    resolver = getattr(catalogue, "program_builder", None)
    if callable(resolver):
        required = resolver()
        if isinstance(required, RequiredScope):
            return required
    return RequiredScope(Scope.program_builder())


# Verified, account-eligible users may start customized courses. Credit balance,
# metering, caps and the configured run policy remain authoritative below.
PROGRAM_BUILDER = COURSE_CREATION
PROGRAM_VIEW = SIGNED_IN  # owner-filtered in the route


class ProgramRequest(GenerateRequest):
    """The "New program" form for Learners: always ``auto`` mode, no voice profile choice."""

    mode: Literal["auto"] = PROGRAM_MODE  # type: ignore[assignment]
    voice_profile_id: None = None  # type: ignore[assignment]


class ProgramConfirm(ProgramRequest):
    confirm_estimate_id: str = Field(min_length=1, max_length=128)


def _request_doc(body: ProgramRequest) -> dict[str, Any]:
    """What an estimate is bound to: the request without the confirmation id."""
    return body.model_dump(mode="json", exclude={"confirm_estimate_id"})


def _service(request: Request) -> ProgramRunService | None:
    service = getattr(request.app.state, SERVICE_STATE_ATTR, None)
    return service if isinstance(service, ProgramRunService) else None


def _unavailable() -> JSONResponse:
    return error_response(503, "billing_unavailable", UNAVAILABLE_MESSAGE, headers=NO_STORE)  # type: ignore[return-value]


def _validate(body: ProgramRequest, config: AppConfig) -> str:
    try:
        program = normalize_program_name(body.program)
    except OrchestratorError as exc:
        raise HTTPException(HTTP_422, str(exc)) from exc
    if PROGRAM_MODE not in config.modes.allowed:
        raise HTTPException(HTTP_422, f"mode {PROGRAM_MODE!r} is not allowed; expected one of {config.modes.allowed}")
    ceiling = config.budget.per_run_ceiling_usd
    if body.cost_cap is not None and body.cost_cap > ceiling:
        raise HTTPException(HTTP_422, f"cost_cap exceeds the configured per-run ceiling ({ceiling:g} USD)")
    return program


def credit_packs(config: AppConfig) -> list[dict[str, Any]]:
    """The Credit packs a Learner can buy (Req 11.3), public fields only."""
    from luim.billing.plans import load_plans

    try:
        plans, _ = load_plans(config)
    except Exception:  # noqa: BLE001 - no packs to offer rather than an error
        return []
    return [
        {"id": p.id, "name": p.name, "credits": p.credits, "price": p.price_text, "currency": p.currency}
        for p in plans
        if p.type == "credit_pack"
    ]


def _insufficient(exc: InsufficientCredits, config: AppConfig, **extra: Any) -> JSONResponse:
    if exc.negative_balance:
        message = f"Your Credit balance is negative ({exc.available}). Buy a Credit pack to continue."
    else:
        message = f"You need {exc.shortfall} more Credit(s). Buy a Credit pack to continue."
    return JSONResponse(
        {
            "error": "insufficient_credits",
            "message": message,
            "balance": exc.available,
            "required": exc.requested,
            "shortfall": exc.shortfall,
            "negative_balance": exc.negative_balance,
            "credit_packs": credit_packs(config),
            **extra,
        },
        status_code=status.HTTP_402_PAYMENT_REQUIRED,
        headers=NO_STORE,
    )


def _cap_refused(exc: CapRefused) -> JSONResponse:
    cap = exc.status
    resets = cap.resets_at.date().isoformat()
    return JSONResponse(
        {
            "error": "cap_reached",
            "message": f"Program generation is paused by the {cap.name} limit until {resets} (UTC).",
            "cap": cap.name,
            "cap_state": cap.state,
            "resets_at": cap.resets_at.isoformat(),
        },
        status_code=status.HTTP_409_CONFLICT,
        headers=NO_STORE,
    )


def _pause_info(run: GenerationRun) -> dict[str, Any] | None:
    pause = (run.params or {}).get(PAUSE_PARAM)
    return pause if isinstance(pause, dict) else None


def billing_view(service: ProgramRunService, billing: RunBilling, run: GenerationRun) -> dict[str, Any]:
    view: dict[str, Any] = {
        "state": billing.state,
        "estimate_usd": str(billing.estimate_usd),
        "actual_usd": str(billing.actual_usd),
        "reserved_credits": billing.reserved_credits,
        "additional_credits": None,
        "approval_deadline": None,
        "settlement": (run.params or {}).get(SETTLEMENT_PARAM),
    }
    if billing.state == "paused":
        pause = _pause_info(run) or {}
        view["additional_credits"] = max(int(pause.get("additional_credits") or 0), 1)
        deadline = service.approval_deadline(billing)
        view["approval_deadline"] = None if deadline is None else deadline.isoformat()
    return view


async def _owned_billing(
    service: ProgramRunService, state_manager: StateManager, run_id: UUID, user: AuthUser
) -> tuple[GenerationRun, RunBilling]:
    run = await visible_run(state_manager, run_id, user)  # 404 for unknown and foreign runs alike
    billing = await service.billing(run_id)
    if billing is None or (str(billing.user_id) != user.id and not user.is_admin):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
    return run, billing


async def _cancel(
    service: ProgramRunService, state_manager: StateManager, run_id: UUID, reason: str
) -> dict[str, Any] | None:
    settlement = await service.cancel_paused(run_id)
    if settlement is None:
        return None
    try:
        await run_in_threadpool(mark_run_cancelled, state_manager, run_id, reason, settlement)
    except StateStoreError as exc:  # Credits are settled; the run view catches up on the next write
        logger.error("run %s settled but not marked cancelled: %s", run_id, exc)
    return {"run_id": str(run_id), "status": "cancelled", "reason": reason, **settlement_view(settlement)}


# ============================================================== endpoints


@router.post("/estimate")
async def estimate_program(
    body: ProgramRequest,
    request: Request,
    user: AuthUser = Depends(require_user(PROGRAM_BUILDER)),
    config: AppConfig = Depends(get_config),
) -> JSONResponse:
    _validate(body, config)
    service = _service(request)
    if service is None:
        return _unavailable()
    try:
        estimate, balance = await service.estimate(user.id, _request_doc(body))
    except MeteringConfigError:
        logger.error("billing.usd_per_credit is not configured; refusing program estimates")
        return _unavailable()
    except (MeteringError, ValueError) as exc:  # e.g. a non-account caller id (api.auth.disabled)
        logger.error("program estimate refused: %s", type(exc).__name__)
        return _unavailable()
    shortfall = max(estimate.credits - balance, 0) if balance >= 0 else estimate.credits - balance
    sufficient = balance >= 0 and balance >= estimate.credits
    return JSONResponse(
        {
            "estimate_id": estimate.id,
            "usd": str(estimate.usd),
            "credits": estimate.credits,
            "balance": balance,
            "sufficient": sufficient,
            "shortfall": 0 if sufficient else shortfall,
            "credit_packs": [] if sufficient else credit_packs(config),
            "expires_at": estimate.expires_at.isoformat(),
        },
        headers=NO_STORE,
    )


@router.post("", status_code=status.HTTP_202_ACCEPTED)
async def start_program(
    body: ProgramConfirm,
    request: Request,
    user: AuthUser = Depends(require_user(PROGRAM_BUILDER)),
    config: AppConfig = Depends(get_config),
    state_manager: StateManager = Depends(get_state_manager),
    launcher: RunLauncher = Depends(get_run_launcher),
) -> JSONResponse:
    program = _validate(body, config)
    service = _service(request)
    if service is None or getattr(request.app.state, METER_STATE_ATTR, None) is None:
        return _unavailable()
    try:
        estimate = service.confirm(user.id, body.confirm_estimate_id, _request_doc(body))
    except EstimateRejected as exc:
        return JSONResponse({"error": exc.code, "message": str(exc)}, status_code=409, headers=NO_STORE)

    run_id = uuid4()
    try:
        billing = await service.start(run_id, user.id, estimate)
    except CapRefused as exc:
        return _cap_refused(exc)
    except InsufficientCredits as exc:
        return _insufficient(exc, config)
    except MeteringError as exc:  # rate unset or a non-account caller id
        logger.error("program run refused: %s", type(exc).__name__)
        return _unavailable()

    run_request = ProgramRunRequest(
        run_id=run_id, program=program, owner_id=user.id, level=body.level, language=body.language,
        mode=PROGRAM_MODE, voice_profile_id=STOCK_VOICE, hours=body.hours, cost_cap_usd=body.cost_cap,
        options=body.program_options(), metered=True,
    )
    now = utc_now()
    queued = GenerationRun(
        id=run_id, program_name=program, mode=PROGRAM_MODE, phase="understand", status="queued",
        params={**run_request.extra_params(), "level": body.level, "language": body.language, "voice_profile_id": None},
        created_at=now, updated_at=now,
    )
    queued.log("Program_Builder run queued via API", requested_by=user.id, reserved_credits=billing.reserved_credits)
    # Req 11.8: cloned voices are not offered here, so Custom_Courses narrate with the stock voice.
    queued.log("narration uses the stock voice: no cloned voice is selectable for Custom_Courses")
    try:
        await run_in_threadpool(lambda: state_manager.save(queued, {}, completed=[], now=now))
    except StateStoreError as exc:
        logger.error("cannot queue program run: %s", exc)
        try:
            await service.meter.settle(run_id, "cancelled")  # give the reservation back
        except Exception as settle_exc:  # noqa: BLE001
            logger.error("run %s: reservation not released (%s)", run_id, type(settle_exc).__name__)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "run store unavailable") from exc
    launcher.launch(run_request)
    logger.info("program run %s queued by %s (%d Credits reserved)", run_id, user.id, billing.reserved_credits)
    rid = str(run_id)
    return JSONResponse(
        {
            "run_id": rid,
            "status": "queued",
            "mode": PROGRAM_MODE,
            "estimate": {"usd": str(estimate.usd), "credits": estimate.credits},
            "reserved_credits": billing.reserved_credits,
            "status_url": f"/api/programs/{rid}",
            "events_url": f"/api/runs/{rid}/events",
        },
        status_code=status.HTTP_202_ACCEPTED,
        headers=NO_STORE,
    )


@router.get("/{run_id}")
async def get_program(
    run_id: Annotated[UUID, Path(json_schema_extra={"maxLength": 36})],
    request: Request,
    user: AuthUser = Depends(require_user(PROGRAM_VIEW)),
    state_manager: StateManager = Depends(get_state_manager),
) -> JSONResponse:
    service = _service(request)
    if service is None:
        return _unavailable()
    run, billing = await _owned_billing(service, state_manager, run_id, user)
    return JSONResponse({"run": run_summary(run), "billing": billing_view(service, billing, run)}, headers=NO_STORE)


@router.post("/{run_id}/approve", status_code=status.HTTP_202_ACCEPTED)
async def approve_program(
    run_id: Annotated[UUID, Path(json_schema_extra={"maxLength": 36})],
    request: Request,
    user: AuthUser = Depends(require_user(PROGRAM_BUILDER)),
    config: AppConfig = Depends(get_config),
    state_manager: StateManager = Depends(get_state_manager),
    launcher: RunLauncher = Depends(get_run_launcher),
) -> JSONResponse:
    service = _service(request)
    if service is None:
        return _unavailable()
    run, billing = await _owned_billing(service, state_manager, run_id, user)
    pause = _pause_info(run)
    if billing.state != "paused" or run.status != "paused" or pause is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "run is not paused for additional Credits")
    credits = max(int(pause.get("additional_credits") or 0), 1)
    try:
        extended = await service.approve(run_id, credits)
    except InsufficientCredits as exc:
        cancelled = await _cancel(service, state_manager, run_id, CANCEL_INSUFFICIENT)
        return _insufficient(exc, config, run=cancelled)
    except RunSettled as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "run is already settled") from exc

    # Claim the resume before launching so pollers see it running (and a second approve gets 409).
    try:
        loaded = await run_in_threadpool(state_manager.load, run_id)
        if loaded is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
        claimed, state = loaded
        claimed.status = "running"
        claimed.updated_at = max(utc_now(), claimed.updated_at)
        claimed.log(f"{credits} additional Credit(s) approved via API", approved_by=user.id, additional_credits=credits)
        await run_in_threadpool(lambda: state_manager.save(claimed, state, completed=completed_phases(claimed)))
    except StateStoreError as exc:
        logger.error("run %s approved but not resumed: %s", run_id, exc)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "run store unavailable") from exc
    launcher.approve(run_id)
    logger.info("program run %s: %d Credit(s) approved by %s", run_id, credits, user.id)
    return JSONResponse(
        {
            "run_id": str(run_id),
            "status": "running",
            "additional_credits": credits,
            "reserved_credits": extended.reserved_credits,
            "events_url": f"/api/runs/{run_id}/events",
        },
        status_code=status.HTTP_202_ACCEPTED,
        headers=NO_STORE,
    )


@router.post("/{run_id}/decline")
async def decline_program(
    run_id: Annotated[UUID, Path(json_schema_extra={"maxLength": 36})],
    request: Request,
    user: AuthUser = Depends(require_user(PROGRAM_VIEW)),
    state_manager: StateManager = Depends(get_state_manager),
) -> JSONResponse:
    service = _service(request)
    if service is None:
        return _unavailable()
    run, billing = await _owned_billing(service, state_manager, run_id, user)
    if billing.state != "paused" or run.status != "paused":
        raise HTTPException(status.HTTP_409_CONFLICT, "run is not paused for additional Credits")
    cancelled = await _cancel(service, state_manager, run_id, CANCEL_DECLINED)
    if cancelled is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "run is not paused for additional Credits")
    logger.info("program run %s declined by %s", run_id, user.id)
    return JSONResponse(cancelled, headers=NO_STORE)


__all__ = [
    "PROGRAM_BUILDER",
    "PROGRAM_VIEW",
    "ProgramConfirm",
    "ProgramRequest",
    "billing_view",
    "credit_packs",
    "program_builder_requirement",
    "router",
]
