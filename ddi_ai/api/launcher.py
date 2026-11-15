"""Background execution of orchestrator runs for the web API (task 28.1, Req 1.1).

:class:`RunLauncher` is what ``POST /api/courses/generate`` and
``POST /api/runs/{id}/approve`` depend on (``ddi_ai.api.deps.get_run_launcher``;
tests inject a fake). The default :class:`ThreadRunLauncher` runs the
orchestrator in a daemon thread of the API process and checkpoints through the
shared :class:`StateManager` (Redis by default), which is also what the
progress endpoints read. Runs die with the API process; they can be resumed
from their last checkpoint (``python -m ddi_ai.orchestrator.agent --resume``).
A Celery-backed launcher can implement the same protocol later.

Review mode: the API launcher pauses every review run after SPEC (the approval
callback returns False). ``approve`` resumes it with approval granted.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from ddi_ai.billing.run_meter import BILLING_PARAM, PROGRAM_BUILDER, is_metered_params
from ddi_ai.config.schema import AppConfig
from ddi_ai.models.run import RunMode
from ddi_ai.orchestrator.state_manager import StateManager

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunRequest:
    run_id: UUID
    program: str
    owner_id: str
    level: str = "beginner"
    language: str = "en"
    mode: RunMode = "review"
    voice_profile_id: str | None = None
    hours: float | None = None
    cost_cap_usd: float | None = None
    # Program_Builder run billed in Credits (paid-access task 10.7; POST /api/programs).
    metered: bool = False

    def extra_params(self) -> dict[str, Any]:
        """Stored in ``run.params`` (JSON-safe)."""
        params: dict[str, Any] = {
            "owner_id": self.owner_id, "hours": self.hours, "requested_cost_cap_usd": self.cost_cap_usd,
        }
        if self.metered:
            params[BILLING_PARAM] = PROGRAM_BUILDER
        return params


@runtime_checkable
class RunLauncher(Protocol):
    def launch(self, request: RunRequest) -> None:
        """Start the run in the background and return immediately."""

    def approve(self, run_id: UUID) -> None:
        """Resume a review run paused at the spec gate, with approval granted."""


def config_for_request(config: AppConfig, cost_cap_usd: float | None) -> AppConfig:
    """Config with the run's cost cap lowered to ``cost_cap_usd`` (never raised)."""
    if cost_cap_usd is None or cost_cap_usd >= config.budget.per_run_ceiling_usd:
        return config
    budget = config.budget.model_copy(update={"per_run_ceiling_usd": float(cost_cap_usd)})
    return config.model_copy(update={"budget": budget})


def _deny(run: Any, state: Mapping[str, Any]) -> bool:
    return False  # review runs wait for POST /api/runs/{id}/approve


def _grant(run: Any, state: Mapping[str, Any]) -> bool:
    return True


class ThreadRunLauncher:
    """Runs the orchestrator in a daemon thread (default launcher)."""

    def __init__(
        self, config: AppConfig, state_manager: StateManager, *, live: bool = True, meter: Any = None
    ) -> None:
        self.config = config
        self.state_manager = state_manager
        self.live = live
        # RunMeter for Program_Builder runs (app.state.program_meter); unmetered runs never see it.
        self.meter = meter

    def _agent(self, config: AppConfig, hours: float | None, *, approved: bool, metered: bool = False) -> Any:
        from ddi_ai.orchestrator.agent import OrchestratorAgent
        from ddi_ai.orchestrator.phases import build_default_handlers

        if metered and self.meter is None:
            raise RuntimeError("Program_Builder run without a billing meter")
        handlers = build_default_handlers(config, live=self.live, hours=hours)
        return OrchestratorAgent(
            config, handlers=handlers, state_manager=self.state_manager,
            approval=_grant if approved else _deny,
            meter=self.meter if metered else None,
        )

    def _spawn(self, name: str, target: Any) -> None:
        thread = threading.Thread(target=target, name=name, daemon=True)
        thread.start()

    def launch(self, request: RunRequest) -> None:
        # Capture runs in the worker thread, not here: it reads Org_Branding and copies images,
        # and launch() must return at once. The run is still recorded before its first phase.
        def work() -> None:
            try:
                from ddi_ai.branding.render import capture_render_snapshot  # lazy: Pillow and the renderer

                config = config_for_request(self.config, request.cost_cap_usd)
                snapshot = capture_render_snapshot(request.run_id, config=config)
                result = self._agent(config, request.hours, approved=False, metered=request.metered).generate_course(
                    request.program, level=request.level, language=request.language,  # type: ignore[arg-type]
                    voice_profile_id=request.voice_profile_id, mode=request.mode,
                    run_id=request.run_id, extra_params=request.extra_params(),
                    render_branding_snapshot=snapshot,
                )
                logger.info("run %s finished with status %s", request.run_id, result.run.status)
            except BaseException:  # noqa: BLE001 - a background thread must not die silently
                logger.exception("run %s crashed in the background launcher", request.run_id)
                _mark_failed(self.state_manager, request.run_id, "background launcher crashed")

        self._spawn(f"ddi-run-{str(request.run_id)[:8]}", work)

    def approve(self, run_id: UUID) -> None:
        def work() -> None:
            try:
                loaded = self.state_manager.load(run_id)
                hours = None
                cap = None
                metered = False
                if loaded is not None:
                    params = loaded[0].params
                    hours = params.get("hours") if isinstance(params.get("hours"), (int, float)) else None
                    raw_cap = params.get("requested_cost_cap_usd")
                    cap = float(raw_cap) if isinstance(raw_cap, (int, float)) else None
                    metered = is_metered_params(params)
                config = config_for_request(self.config, cap)
                result = self._agent(config, hours, approved=True, metered=metered).resume(run_id)
                logger.info("run %s finished with status %s", run_id, result.run.status)
            except BaseException:  # noqa: BLE001
                logger.exception("run %s crashed after approval", run_id)
                _mark_failed(self.state_manager, run_id, "background launcher crashed after approval")

        self._spawn(f"ddi-approve-{str(run_id)[:8]}", work)


def _mark_failed(state_manager: StateManager, run_id: UUID, message: str) -> None:
    """Best effort: record a crash on the checkpoint so pollers see a terminal state."""
    from ddi_ai.models.base import utc_now

    try:
        loaded = state_manager.load(run_id)
        if loaded is None:
            return
        run, state = loaded
        if run.status in ("completed", "failed", "cancelled"):
            return
        completed = list(run.checkpoint.completed_task_ids) if run.checkpoint else []
        now = utc_now()
        run.status = "failed"
        run.error = message
        run.started_at = run.started_at or run.created_at
        run.finished_at = max(now, run.started_at)
        run.updated_at = max(run.updated_at, run.finished_at)
        run.log(message, level="ERROR")
        state_manager.save(run, state, completed=completed, now=now)
    except Exception:  # noqa: BLE001
        logger.exception("could not mark run %s failed", run_id)


__all__ = ["RunLauncher", "RunRequest", "ThreadRunLauncher", "config_for_request"]
