"""Orchestrator agent skeleton (task 4.1, Req 2.1 / 2.2 / 2.6).

Runs the agentic loop as an ordered list of phases::

    UNDERSTAND -> SCOPE CHECK -> VOICE CHECK -> SPEC -> EXECUTE -> VERIFY -> DELIVER

Only UNDERSTAND, SPEC, EXECUTE and DELIVER are enabled in this skeleton, and
their handlers are placeholders: they never call an LLM or external API and
never fabricate course content. Every output they record carries
``"placeholder": True``. The other phases are logged as skipped.

Extension points for later tasks:

* ``handlers``: a mapping ``RunPhase -> PhaseHandler``. Researcher (6.x),
  curriculum (7.x) and LLM-backed handlers (4.3) replace the defaults.
* ``enabled_phases``: which phases run; the order always follows
  :data:`PHASE_ORDER`.
* ``approval``: callback invoked after SPEC in ``review`` mode (Req 2.7).
* ``state_manager``: checkpoint store (task 4.2). Defaults to an
  :class:`InMemoryStateManager`; the CLI uses Redis.

Error handling choice: a failing handler does **not** propagate out of
:meth:`OrchestratorAgent.generate_course`. The run is marked ``failed`` with
``error`` set, ``phase`` left on the failing phase and ``finished_at`` set; the
original exception is available as ``CourseGenerationResult.exception``.

Checkpoints and resume (task 4.2, Req 1.4 / 2.9): the run is saved once at
start, after every completed phase, on pause, on failure and on completion.
:meth:`OrchestratorAgent.resume` reloads a checkpoint and continues after the
last completed phase, or restarts from an explicit ``resume_from`` phase.
``BaseException``s that are not ``Exception`` (``KeyboardInterrupt``,
:class:`SimulatedCrash`) are *not* caught: like a killed process, they leave
the last per-phase checkpoint in the store.

CLI::

    python -m ddi_ai.orchestrator.agent --program "Hello World" [--mode auto|review|plan-only]
        [--profile dev|test|prod] [--json] [--state redis|memory]
        [--research live|placeholder] [--max-pages N] [--hours H] [--cost-cap USD]
    python -m ddi_ai.orchestrator.agent --resume RUN_ID [--resume-from PHASE] [--force-scripts]

The user-facing ``ddi`` CLI (:mod:`ddi_ai.cli.main`, task 27) wraps :func:`main`
and passes ``approval`` (review gates after SPEC and VERIFY) and ``progress``
callbacks.

Since task 6.3 the CLI runs real research in UNDERSTAND by default
(:mod:`ddi_ai.orchestrator.phases`); ``--research placeholder`` keeps the
free skeleton behaviour. ``OrchestratorAgent(config)`` without handlers and
``main(config=...)`` still default to placeholders.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Protocol, get_args
from uuid import UUID, uuid4

from ddi_ai.billing.run_meter import (
    PAUSE_PARAM,
    SETTLEMENT_PARAM,
    BillingPaused,
    find_billing_halt,
    is_metered_params,
    settlement_view,
)
from ddi_ai.config.schema import AppConfig
from ddi_ai.llm.errors import find_account_error
from ddi_ai.models.base import utc_now
from ddi_ai.models.run import GenerationRun, LogEntry, RunMode, RunPhase
from ddi_ai.orchestrator.state_manager import (
    STATE_STORE_HINT,
    InMemoryStateManager,
    RedisStateManager,
    StateManager,
    StateStoreError,
)

logger = logging.getLogger("ddi_ai.orchestrator")

PHASE_ORDER: tuple[RunPhase, ...] = get_args(RunPhase)
DEFAULT_ENABLED_PHASES: tuple[RunPhase, ...] = ("understand", "spec", "execute", "deliver")
# Phase after which review mode asks for approval and plan-only mode stops.
SPEC_GATE_PHASE: RunPhase = "spec"
# Phases after which review mode asks for approval (Req 2.7). VERIFY only
# gates when it is enabled (live CLI runs register the QA Critic, task 24.4).
REVIEW_GATE_PHASES: tuple[RunPhase, ...] = (SPEC_GATE_PHASE, "verify")
# Enabled in addition to the defaults when a handler is registered
# (task 24.4: QA Critic; task 31.1: SCOPE CHECK, registered by build_default_handlers(live=True)).
OPTIONAL_PHASES: tuple[RunPhase, ...] = ("scope_check", "verify")


def enabled_phases_for(handlers: Mapping[RunPhase, Any]) -> tuple[RunPhase, ...]:
    """Default phases plus every optional phase that has a handler, in run order.

    Plan-only runs still stop after SPEC; review runs also ask for approval after VERIFY.
    """
    extra = {p for p in OPTIONAL_PHASES if p in handlers}
    return tuple(p for p in PHASE_ORDER if p in DEFAULT_ENABLED_PHASES or p in extra)

MAX_PROGRAM_LENGTH = 200
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_WHITESPACE = re.compile(r"\s+")

Level = Literal["beginner", "intermediate", "advanced"]


class OrchestratorError(Exception):
    """Invalid request to the orchestrator (bad program name, mode, ...)."""


class SimulatedCrash(BaseException):
    """Raised by :func:`crash_handler` to mimic a process dying mid-phase.

    It derives from ``BaseException`` so the agent does not record it as a
    phase failure: the run is not marked failed and the store keeps the
    checkpoint of the previous phase, exactly as after a real kill.
    """


@dataclass
class PhaseContext:
    """What a phase handler can see and change.

    ``state`` must stay JSON-serializable (it is what 4.2 will checkpoint).
    """

    run: GenerationRun
    state: dict[str, Any]
    config: AppConfig
    # Program_Builder meter (:class:`ddi_ai.billing.run_meter.RunMeter`) for metered runs only;
    # None for Catalogue / Admin runs (paid-access task 10.7).
    meter: Any = None
    # The Brand_Kit the run renders with (Req 27.2): built from its Render_Branding_Snapshot by
    # :func:`run_brand_kit`. None only when the committed Brand_Kit cannot be loaded.
    brand_kit: Any = None


def run_brand_kit(run: GenerationRun) -> Any:
    """The run's Brand_Kit: its Render_Branding_Snapshot, else the Default_Branding (Req 27.2, 32.4).

    A snapshot that cannot be turned into a kit falls back to the committed Brand_Kit with a
    warning, so the run still renders. Returns None when the committed Brand_Kit cannot be loaded.
    """
    from ddi_ai.brand.kit import load_brand_kit

    try:
        base = load_brand_kit()
    except Exception as exc:  # noqa: BLE001 - media falls back to no kit, as before
        logger.warning("brand kit unavailable: %s", exc)
        return None
    from ddi_ai.branding.render import kit_for_run  # lazy: Pillow and the renderer

    try:
        return kit_for_run(run, base)
    except Exception as exc:  # noqa: BLE001 - a broken snapshot must not stop the run
        logger.warning("render branding of run %s unusable (%s); the committed Brand_Kit is used", run.id, exc)
        return base


class PhaseHandler(Protocol):
    def __call__(self, ctx: PhaseContext) -> None: ...


ApprovalCallback = Callable[[GenerationRun, Mapping[str, Any]], bool]
# Optional observer (e.g. the Rich CLI): ``(run, phase, event)`` with event in
# "started" | "completed" | "skipped". Errors raised by it are logged and ignored.
ProgressCallback = Callable[[GenerationRun, RunPhase, str], None]


@dataclass
class CourseGenerationResult:
    run: GenerationRun
    state: dict[str, Any] = field(default_factory=dict)
    exception: BaseException | None = None

    @property
    def succeeded(self) -> bool:
        return self.run.status == "completed"

    def to_dict(self) -> dict[str, Any]:
        return {"run": self.run.to_dict(), "state": self.state}


# ------------------------------------------------------------ validation


def normalize_program_name(program: str) -> str:
    """Strip and collapse whitespace; reject empty, too long, or control characters."""
    if not isinstance(program, str):
        raise OrchestratorError("program name must be a string")
    name = _WHITESPACE.sub(" ", program).strip()
    if _CONTROL_CHARS.search(name):
        raise OrchestratorError("program name must not contain control characters")
    if not name:
        raise OrchestratorError("program name must not be empty")
    if len(name) > MAX_PROGRAM_LENGTH:
        raise OrchestratorError(f"program name must be at most {MAX_PROGRAM_LENGTH} characters")
    return name


# ``--voice-profile stock``: narrate with the stock voice (no profile, ignores voice.default_profile_id).
STOCK_VOICE = "stock"


def is_stock_voice(value: str | None) -> bool:
    """True for an explicit request for the stock voice (``"stock"`` or empty)."""
    return value is not None and value.strip().lower() in ("", STOCK_VOICE)


def _cost_cap(config: AppConfig) -> Decimal | None:
    """The run's cost cap: ``budget.per_run_ceiling_usd`` rounded to 4 decimals."""
    cap = Decimal(str(config.budget.per_run_ceiling_usd)).quantize(Decimal("0.0001"))
    return cap if cap > 0 else None


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "program"


# ------------------------------------------------- placeholder handlers


def understand_placeholder(ctx: PhaseContext) -> None:
    """Resolve the program name. No research yet (Researcher arrives in 6.x)."""
    name = ctx.run.program_name
    ctx.state["understand"] = {
        "placeholder": True,
        "program_name": name,
        "program_slug": slugify(name),
        "topic_map": {},  # filled by the Researcher; empty on purpose
        "sources": [],
    }
    ctx.run.log("program resolved (placeholder, no research performed)", program_slug=slugify(name))


def spec_placeholder(ctx: PhaseContext) -> None:
    """Record an empty outline. Real curriculum/spec generation arrives in 7.x.

    After real research (``understand.placeholder is False``) the outline notes
    how many concepts the topic map has, but still invents no content.
    """
    outline: dict[str, Any] = {"seasons": []}
    understand = ctx.state.get("understand") or {}
    if understand.get("placeholder") is False:
        outline["concept_count"] = len((understand.get("topic_map") or {}).get("concepts") or [])
    ctx.state["spec"] = {
        "placeholder": True,
        "outline": outline,
        "documents": [],  # requirements.md / design.md / tasks.md later
    }
    ctx.run.log("spec outline recorded (placeholder, no content generated)")


def execute_placeholder(ctx: PhaseContext) -> None:
    """No tasks to run in the skeleton."""
    ctx.state["execute"] = {"placeholder": True, "tasks": [], "completed_task_ids": []}
    ctx.run.log("no tasks to execute (placeholder)")


def deliver_placeholder(ctx: PhaseContext) -> None:
    """Summarize what was (not) built. No packaging or publishing yet."""
    ran = [p for p in PHASE_ORDER if p in ctx.state]
    ctx.state["deliver"] = {
        "placeholder": True,
        "summary": (
            f"Skeleton run for '{ctx.run.program_name}': phases {', '.join(ran)} completed "
            "with placeholder outputs; no course content was generated."
        ),
        "artifacts": [],
        "needs_human_review": ["all content (skeleton run produced none)"],
    }
    ctx.run.log("delivery summary recorded (placeholder)")


DEFAULT_HANDLERS: dict[RunPhase, PhaseHandler] = {
    "understand": understand_placeholder,
    "spec": spec_placeholder,
    "execute": execute_placeholder,
    "deliver": deliver_placeholder,
}


def auto_approve(run: GenerationRun, state: Mapping[str, Any]) -> bool:
    """Default approval hook for the skeleton: always approves."""
    return True


def crash_handler(message: str = "simulated crash") -> PhaseHandler:
    """Handler that raises :class:`SimulatedCrash` (crash-recovery tests/demos)."""

    def handler(ctx: PhaseContext) -> None:
        raise SimulatedCrash(f"{message} in phase {ctx.run.phase}")

    return handler


def delayed_handler(handler: PhaseHandler, seconds: float) -> PhaseHandler:
    """Wrap ``handler`` so it sleeps first (gives time to kill the process)."""

    def wrapped(ctx: PhaseContext) -> None:
        time.sleep(seconds)
        handler(ctx)

    return wrapped


# ------------------------------------------------------------ the agent


class OrchestratorAgent:
    """Runs the phase loop over an in-memory :class:`GenerationRun`."""

    def __init__(
        self,
        config: AppConfig,
        *,
        handlers: Mapping[RunPhase, PhaseHandler] | None = None,
        enabled_phases: Iterable[RunPhase] = DEFAULT_ENABLED_PHASES,
        approval: ApprovalCallback | None = None,
        clock: Callable[[], datetime] = utc_now,
        state_manager: StateManager | None = None,
        progress: ProgressCallback | None = None,
        meter: Any | None = None,
    ) -> None:
        self.config = config
        self.progress = progress
        # Program_Builder metering (paid-access task 10.7): used only for runs whose
        # params mark them as metered (run_meter.is_metered_params); None changes nothing.
        self.meter = meter
        self.state_manager: StateManager = (
            state_manager if state_manager is not None else InMemoryStateManager()
        )
        self.handlers: dict[RunPhase, PhaseHandler] = dict(DEFAULT_HANDLERS)
        if handlers:
            self.handlers.update(handlers)
        enabled = set(enabled_phases)
        unknown = enabled - set(PHASE_ORDER)
        if unknown:
            raise OrchestratorError(f"unknown phases: {sorted(unknown)}")
        missing = sorted(p for p in enabled if p not in self.handlers)
        if missing:
            raise OrchestratorError(f"enabled phases without a handler: {missing}")
        self.enabled_phases: tuple[RunPhase, ...] = tuple(p for p in PHASE_ORDER if p in enabled)
        self.approval: ApprovalCallback = approval or auto_approve
        self._approval_is_default = approval is None
        self.clock = clock

    # -- public API ------------------------------------------------------

    def generate_course(
        self,
        program: str,
        level: Level = "beginner",
        language: str = "en",
        voice_profile_id: str | None = None,
        mode: RunMode | None = None,
        *,
        run_id: UUID | None = None,
        extra_params: Mapping[str, Any] | None = None,
        render_branding_snapshot: Mapping[str, Any] | None = None,
    ) -> CourseGenerationResult:
        """Execute the (simplified) agentic loop and return the in-memory result.

        Raises :class:`OrchestratorError` only for invalid input; phase failures
        are reported through ``result.run.status == "failed"``. ``run_id`` lets
        a caller choose (and print) the id before the run starts.
        ``extra_params`` (JSON-safe) are stored in ``run.params`` next to
        level/language/voice_profile_id, which they cannot override (the web
        API records ``owner_id`` this way, task 28).
        ``render_branding_snapshot`` is the Render_Branding_Snapshot captured for a new run
        (``ddi_ai.branding.render.capture_render_snapshot``); it is stored on the run and its QA
        notes go to the run log. Resumes never pass one.

        ``voice_profile_id=None`` uses ``voice.default_profile_id`` (None: stock voice);
        ``"stock"`` forces the stock voice.
        """
        name = normalize_program_name(program)
        run_mode = mode or self.config.modes.default
        if run_mode not in self.config.modes.allowed:
            raise OrchestratorError(
                f"mode {run_mode!r} is not allowed; expected one of {self.config.modes.allowed}"
            )
        default_voice: str | None = None
        if voice_profile_id is None:
            default_voice = self.config.voice.default_profile_id
            voice_profile_id = default_voice
        elif is_stock_voice(voice_profile_id):
            voice_profile_id = None

        now = self.clock()
        run = GenerationRun(
            id=run_id or uuid4(),
            program_name=name,
            mode=run_mode,
            phase=PHASE_ORDER[0],
            status="queued",
            params={
                **dict(extra_params or {}),
                "level": level, "language": language, "voice_profile_id": voice_profile_id,
            },
            cost_cap_usd=_cost_cap(self.config),
            render_branding_snapshot=None if render_branding_snapshot is None else dict(render_branding_snapshot),
            created_at=now,
            updated_at=now,
        )
        for note in (render_branding_snapshot or {}).get("notes", []):
            run.log(f"render branding: {note}", level="WARNING")
        if default_voice:
            run.log(f"using default voice profile {default_voice}", voice_profile_id=default_voice)
        self._start(run)
        return self._run_phases(run, {}, start_index=0, completed=[], save_first=True)

    def resume(
        self,
        run_id: UUID | str,
        resume_from: RunPhase | None = None,
        *,
        lesson_ids: Sequence[str] | None = None,
        voice_profile_id: str | None = None,
        cost_cap_usd: Decimal | float | None = None,
        force_scripts: bool = False,
    ) -> CourseGenerationResult:
        """Continue a checkpointed run.

        * ``resume_from=None``: continue after the last completed phase.
          Completed and cancelled runs are refused.
        * ``resume_from=<phase>``: restart from that phase; its state and the
          state of every later phase is dropped. Every enabled phase before it
          must already be completed.

        Failed and paused runs become ``running`` again (``error`` and
        ``finished_at`` cleared). A run paused at the spec gate asks for
        approval again before continuing.

        ``lesson_ids`` replaces the run's lesson filter (``run.params["lesson_ids"]``);
        an empty sequence clears it; None keeps whatever the run was started with.

        ``voice_profile_id`` replaces ``run.params["voice_profile_id"]`` the same way;
        ``"stock"`` clears it (stock voice); None keeps it. Narration fingerprints include
        the voice, so resuming from ``execute`` re-narrates and re-renders the videos.

        ``cost_cap_usd`` replaces ``run.cost_cap_usd`` (rounded to 4 decimals, must be > 0);
        None keeps the cap the run was created with. The budget trackers read the run's
        cap, so this is how a run blocked by its cap continues with a higher ceiling.

        ``force_scripts=True`` sets ``run.params["force_scripts"]`` so SCRIPTS rewrites technical
        scripts not yet written under the current demo policy. It stays set afterwards; scripts
        already rewritten under the policy are skipped, so later resumes don't pay twice.
        """
        new_cap: Decimal | None = None
        if cost_cap_usd is not None:
            new_cap = Decimal(str(cost_cap_usd)).quantize(Decimal("0.0001"))
            if not new_cap > 0:
                raise OrchestratorError("cost_cap_usd must be greater than 0")
        try:
            loaded = self.state_manager.load(run_id)
        except StateStoreError as exc:
            raise OrchestratorError(str(exc)) from exc
        if loaded is None:
            raise OrchestratorError(f"no checkpoint found for run {run_id}")
        run, state = loaded
        # A run paused for Credits (not at a review gate) continues where it stopped once approved.
        billing_pause = isinstance(run.params, dict) and PAUSE_PARAM in run.params
        if billing_pause:
            run.params = {k: v for k, v in run.params.items() if k != PAUSE_PARAM}
        if lesson_ids is not None:
            params = dict(run.params or {})
            if lesson_ids:
                params["lesson_ids"] = [str(lid) for lid in lesson_ids]
            else:
                params.pop("lesson_ids", None)
            run.params = params
        if voice_profile_id is not None:
            params = dict(run.params or {})
            voice = None if is_stock_voice(voice_profile_id) else voice_profile_id.strip()
            params["voice_profile_id"] = voice
            run.params = params
            run.log(
                f"voice profile set to {voice}" if voice else "voice profile cleared (stock voice)",
                voice_profile_id=voice,
            )
        if force_scripts:
            run.params = {**(run.params or {}), "force_scripts": True}
            run.log("scripts will be regenerated (force_scripts)", force_scripts=True)
            logger.info("%s scripts will be regenerated (force_scripts)", self._tag(run))
        if new_cap is not None:
            old_cap = run.cost_cap_usd
            run.cost_cap_usd = new_cap
            was = f"${old_cap}" if old_cap is not None else "none"
            run.log(
                f"cost cap set to ${new_cap} (was {was})",
                cost_cap_usd=str(new_cap), previous_cost_cap_usd=str(old_cap) if old_cap is not None else None,
            )
            logger.info("%s cost cap set to $%s (was %s)", self._tag(run), new_cap, was)
        previous = run.status
        saved = run.checkpoint.completed_task_ids if run.checkpoint else []
        completed: list[RunPhase] = [p for p in PHASE_ORDER if p in saved]

        if resume_from is None:
            if previous in ("completed", "cancelled"):
                raise OrchestratorError(
                    f"run {run.id} is {previous}; pass resume_from to re-run from a phase"
                )
            start_index = max((PHASE_ORDER.index(p) for p in completed), default=-1) + 1
        else:
            if resume_from not in PHASE_ORDER:
                raise OrchestratorError(
                    f"unknown phase {resume_from!r}; expected one of {list(PHASE_ORDER)}"
                )
            start_index = PHASE_ORDER.index(resume_from)
            missing = [
                p for p in self.enabled_phases
                if PHASE_ORDER.index(p) < start_index and p not in completed
            ]
            if missing:
                raise OrchestratorError(
                    f"cannot resume from {resume_from}: earlier phases not completed: {missing}"
                )
            for phase in PHASE_ORDER[start_index:]:
                state.pop(phase, None)
            completed = [p for p in completed if PHASE_ORDER.index(p) < start_index]

        remaining = PHASE_ORDER[start_index:]
        label = resume_from or next((p for p in remaining if p in self.enabled_phases), None)

        run.status = "running"
        run.error = None
        run.finished_at = None
        if run.started_at is None:
            run.started_at = max(self.clock(), run.created_at)
        self._touch(run)
        message = f"run resumed from {label}" if label else "run resumed (no phases left)"
        run.log(message, resumed_from=label, previous_status=previous)
        GenerationRun.model_validate(run.model_dump())
        logger.info("%s %s (was %s)", self._tag(run), message, previous)

        awaiting_approval = (
            not billing_pause and previous == "paused" and run.mode == "review" and SPEC_GATE_PHASE in completed
        )
        return self._run_phases(
            run, state, start_index=start_index, completed=completed,
            awaiting_approval=awaiting_approval,
        )

    # -- the phase loop --------------------------------------------------

    def _run_phases(
        self,
        run: GenerationRun,
        state: dict[str, Any],
        *,
        start_index: int,
        completed: list[RunPhase],
        awaiting_approval: bool = False,
        save_first: bool = False,
    ) -> CourseGenerationResult:
        result = CourseGenerationResult(run=run, state=state)
        meter = self.meter if self.meter is not None and is_metered_params(run.params) else None
        ctx = PhaseContext(
            run=run, state=state, config=self.config, meter=meter, brand_kit=run_brand_kit(run),
        )
        current: RunPhase | None = completed[-1] if completed else None
        stop_reason: str | None = None
        if run.mode == "plan-only" and SPEC_GATE_PHASE in completed:
            stop_reason = "plan-only mode"
        try:
            if save_first:
                # Lets a run that dies in its first phase be resumed.
                self._save(run, state, completed)
            if awaiting_approval and not self._request_approval(run, state):
                self._pause(run)
                self._save(run, state, completed)
                return result
            for phase in PHASE_ORDER[start_index:]:
                if stop_reason is not None:
                    self._skip(run, phase, stop_reason)
                    continue
                if phase not in self.enabled_phases:
                    self._skip(run, phase, "not implemented yet")
                    continue
                self._transition(run, current, phase)
                current = phase
                self._emit(run, phase, "started")
                self.handlers[phase](ctx)
                self._touch(run)

                if phase == SPEC_GATE_PHASE and run.mode == "plan-only":
                    stop_reason = "plan-only mode"
                elif (
                    phase in REVIEW_GATE_PHASES
                    and run.mode == "review"
                    and not self._request_approval(run, state)
                ):
                    # The phase is done; the pause means "awaiting approval".
                    completed.append(phase)
                    self._pause(run)
                    self._save(run, state, completed)
                    self._emit(run, phase, "completed")
                    return result
                # Marked completed only after the gate, so a crash or error
                # inside the approval hook re-runs the phase on resume.
                completed.append(phase)
                self._save(run, state, completed)
                self._emit(run, phase, "completed")
        except Exception as exc:  # noqa: BLE001 - recorded on the run by design
            halt = find_billing_halt(exc) if meter is not None else None
            if isinstance(halt, BillingPaused):
                # Reserved Credits used up: wait for the Learner's approval (Req 11.5).
                self._billing_pause(run, halt)
                self._save(run, state, completed, best_effort=True)
                result.exception = halt
                return result
            self._fail(run, exc)  # a BillingStopped names the cap (Req 11.11)
            self._settle(run, "failed", meter)
            self._save(run, state, completed, best_effort=True)
            result.exception = exc
            return result

        self._complete(run)
        self._register_custom_course(run, state, meter)
        self._settle(run, "completed", meter)
        self._save(run, state, completed, best_effort=True)
        return result

    def _save(
        self,
        run: GenerationRun,
        state: dict[str, Any],
        completed: list[RunPhase],
        *,
        best_effort: bool = False,
    ) -> None:
        try:
            self.state_manager.save(run, state, completed=completed, now=self.clock())
        except StateStoreError as exc:
            if not best_effort:
                raise
            logger.error("%s checkpoint not saved: %s", self._tag(run), exc)
            return
        logger.debug(
            "%s checkpoint saved (phase=%s status=%s completed=%s)",
            self._tag(run), run.phase, run.status, completed,
        )

    # -- state transitions -----------------------------------------------

    def _tag(self, run: GenerationRun) -> str:
        return f"[run {str(run.id)[:8]}]"

    def _touch(self, run: GenerationRun) -> None:
        run.updated_at = max(self.clock(), run.updated_at)

    def _start(self, run: GenerationRun) -> None:
        run.started_at = max(self.clock(), run.created_at)
        run.status = "running"
        self._touch(run)
        run.log("run started", mode=run.mode)
        logger.info("%s started program=%r mode=%s", self._tag(run), run.program_name, run.mode)

    def _transition(self, run: GenerationRun, src: RunPhase | None, dst: RunPhase) -> None:
        run.phase = dst
        self._touch(run)
        run.log(f"phase {src or 'start'} -> {dst}", from_phase=src, to_phase=dst)
        logger.info("%s phase %s -> %s", self._tag(run), src or "start", dst)

    def _skip(self, run: GenerationRun, phase: RunPhase, reason: str) -> None:
        # Tagged with the skipped phase itself, not the current one.
        run.logs.append(
            LogEntry(phase=phase, message=f"phase {phase} skipped ({reason})", data={"skipped": True})
        )
        logger.info("%s phase %s skipped (%s)", self._tag(run), phase, reason)
        self._emit(run, phase, "skipped")

    def _emit(self, run: GenerationRun, phase: RunPhase, event: str) -> None:
        if self.progress is None:
            return
        try:
            self.progress(run, phase, event)
        except Exception as exc:  # noqa: BLE001 - an observer must never break a run
            logger.warning("%s progress callback failed: %s", self._tag(run), type(exc).__name__)

    def _request_approval(self, run: GenerationRun, state: Mapping[str, Any]) -> bool:
        approved = bool(self.approval(run, state))
        how = "auto-approved (skeleton default)" if self._approval_is_default else (
            "approved" if approved else "rejected"
        )
        # run.phase is the gate phase (spec or verify).
        run.log(f"{run.phase} {how}", approved=approved)
        logger.info("%s %s %s", self._tag(run), run.phase, how)
        return approved

    def _finish(self, run: GenerationRun, status: Literal["completed", "failed"]) -> None:
        run.finished_at = max(self.clock(), run.started_at or run.created_at)
        run.status = status
        self._touch(run)
        run.updated_at = max(run.updated_at, run.finished_at)
        # Domain models don't validate on assignment; re-check the invariants once.
        GenerationRun.model_validate(run.model_dump())

    def _complete(self, run: GenerationRun) -> None:
        run.log("run completed")
        self._finish(run, "completed")
        logger.info("%s completed (last phase: %s)", self._tag(run), run.phase)

    def _pause(self, run: GenerationRun) -> None:
        run.status = "paused"
        self._touch(run)
        run.log(f"run paused awaiting {run.phase} approval", level="WARNING", echo=False)  # logged below
        GenerationRun.model_validate(run.model_dump())
        logger.warning("%s paused at phase %s awaiting approval", self._tag(run), run.phase)

    def _fail(self, run: GenerationRun, exc: BaseException) -> None:
        # An LLM account problem (no credit, bad key) may be wrapped by a phase
        # error; surface the account message itself so the fix is obvious.
        account = find_account_error(exc)
        if account is not None:
            exc = account
        run.error = f"{type(exc).__name__}: {exc}"
        run.log(f"phase {run.phase} failed", level="ERROR", echo=False, error=run.error)  # logged below
        self._finish(run, "failed")
        logger.error("%s failed in phase %s: %s", self._tag(run), run.phase, run.error)

    # -- Program_Builder metering (paid-access task 10.7) ------------------

    def _billing_pause(self, run: GenerationRun, halt: BillingPaused) -> None:
        """Pause before the next billable step; the phase re-runs (cached work reused) once approved."""
        now = self.clock()
        run.status = "paused"
        run.params = {
            **dict(run.params or {}),
            PAUSE_PARAM: {
                "reason": halt.reason,
                "additional_credits": halt.additional_credits,
                "paused_at": now.isoformat(),
                "phase": run.phase,
            },
        }
        self._touch(run)
        run.log(
            f"run paused in {run.phase}: reserved Credits used up; approve {halt.additional_credits} "
            "more Credit(s) to continue",
            level="WARNING", echo=False, reason=halt.reason, additional_credits=halt.additional_credits,
        )
        GenerationRun.model_validate(run.model_dump())
        logger.warning(
            "%s paused in %s awaiting approval of %d Credit(s)", self._tag(run), run.phase, halt.additional_credits
        )

    def _settle(self, run: GenerationRun, outcome: str, meter: Any) -> None:
        """Debit the actual cost and release the rest of the reservation (Req 11.4)."""
        if meter is None:
            return
        try:
            settlement = meter.settle(run.id, outcome)
        except Exception as exc:  # noqa: BLE001 - the run's own outcome stands; logged for follow-up
            logger.error("%s Credit settlement (%s) failed: %s", self._tag(run), outcome, type(exc).__name__)
            run.log(f"Credit settlement ({outcome}) failed: {type(exc).__name__}", level="ERROR", echo=False)
            return
        view = settlement_view(settlement)
        run.params = {**dict(run.params or {}), SETTLEMENT_PARAM: view}
        run.log(
            f"Credits settled ({outcome}): {view['debited_credits']} debited, "
            f"{view['released_credits']} released",
            **view,
        )

    def _register_custom_course(self, run: GenerationRun, state: Mapping[str, Any], meter: Any) -> None:
        """Record the completed run's course as its owner's private Custom_Course (Req 11.7)."""
        if meter is None:
            return
        owner = (run.params or {}).get("owner_id")
        slug = None
        for phase, key in (("execute", "course_slug"), ("spec", "course_slug")):
            section = state.get(phase)
            if isinstance(section, Mapping) and isinstance(section.get(key), str):
                slug = section[key]
                break
        if not isinstance(owner, str) or not slug:
            return
        try:
            meter.register_course(slug, owner)
        except Exception as exc:  # noqa: BLE001 - e.g. ListingConflict: the slug is listed for someone else
            logger.error("%s custom course %s not registered: %s", self._tag(run), slug, type(exc).__name__)
            run.log(
                f"custom course {slug} not registered: {type(exc).__name__}", level="ERROR", echo=False
            )
            return
        run.log(f"custom course {slug} registered for its owner", course_slug=slug)


# ------------------------------------------------------------------ CLI


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ddi_ai.orchestrator.agent",
        description="Run the LUIM orchestrator (live research in UNDERSTAND; later phases are placeholders).",
    )
    parser.add_argument("--program", help='program name, e.g. "Docker" (required unless --resume)')
    parser.add_argument("--mode", choices=list(get_args(RunMode)), help="default: modes.default from config")
    parser.add_argument("--profile", choices=["dev", "test", "prod"], help="config profile")
    parser.add_argument("--level", choices=list(get_args(Level)), default="beginner")
    parser.add_argument("--language", default="en")
    parser.add_argument(
        "--voice-profile", metavar="PROFILE_ID", default=None,
        help="EXECUTE: voice profile id for lesson narration ('stock' = the stock voice; default: "
        "voice.default_profile_id, else the stock voice). With --resume it replaces the run's voice "
        "(combine with --resume-from execute to re-narrate a finished run)",
    )
    parser.add_argument("--json", action="store_true", help="print the final run and state as JSON")
    parser.add_argument("--resume", metavar="RUN_ID", help="resume a checkpointed run")
    parser.add_argument(
        "--resume-from", choices=list(PHASE_ORDER), metavar="PHASE",
        help=f"with --resume: restart from this phase ({', '.join(PHASE_ORDER)})",
    )
    parser.add_argument(
        "--state", choices=["redis", "memory"],
        help="checkpoint store (default: redis at config redis.url)",
    )
    parser.add_argument(
        "--simulate-crash-at", choices=list(DEFAULT_ENABLED_PHASES), metavar="PHASE",
        help="demo: die inside this phase without marking the run failed",
    )
    parser.add_argument(
        "--phase-delay", type=float, default=0.0, metavar="SECONDS",
        help="demo: sleep before each phase so the process can be killed mid-run",
    )
    parser.add_argument(
        "--research", choices=["live", "placeholder"],
        help="UNDERSTAND phase: live web research + LLM (paid) or a free placeholder "
        "(default: live; placeholder when config is injected programmatically)",
    )
    parser.add_argument(
        "--max-pages", type=int, default=8, metavar="N",
        help="live research: maximum number of web pages to read (default: 8)",
    )
    parser.add_argument(
        "--hours", type=float, default=None, metavar="H",
        help="SPEC phase: target total course length in hours (default: engine durations)",
    )
    parser.add_argument(
        "--cost-cap", type=float, default=None, metavar="USD",
        help="per-run cost ceiling in USD (default: budget.per_run_ceiling_usd from config)",
    )
    parser.add_argument(
        "--lessons", default=None, metavar="IDS",
        help="partial run: only these lessons, comma-separated (e.g. s01e01,s01e02); "
        "QA checks only them and never allows publishing. With --resume, 'all' clears the filter",
    )
    parser.add_argument(
        "--force-scripts", action="store_true",
        help="with --resume: rewrite technical scripts not yet written under the current demo "
        "policy, even when their fingerprint matches (sets run param force_scripts)",
    )
    return parser


def parse_lesson_ids(value: str | None) -> list[str] | None:
    """``"s01e01, s01e02"`` -> ``["s01e01", "s01e02"]`` (deduplicated, order kept); None / "" -> None."""
    if value is None:
        return None
    ids = [part.strip() for part in value.split(",") if part.strip()]
    return list(dict.fromkeys(ids)) or None


def _open_state_manager(kind: str, config: AppConfig) -> StateManager:
    if kind == "memory":
        return InMemoryStateManager()
    try:
        manager = RedisStateManager(url=config.redis.url)
    except ValueError as exc:
        raise StateStoreError(f"invalid redis.url: {exc}") from exc
    manager.ping()
    return manager


def main(
    argv: list[str] | None = None,
    *,
    config: AppConfig | None = None,
    state_manager: StateManager | None = None,
    approval: ApprovalCallback | None = None,
    progress: ProgressCallback | None = None,
) -> int:
    """CLI entry point. Returns 0 when the run completes, non-zero otherwise.

    ``approval`` / ``progress`` are passed to :class:`OrchestratorAgent`
    (used by the ``ddi`` CLI in :mod:`ddi_ai.cli.main`).

    Exit codes: 0 completed, 1 failed, 2 invalid input/config/unreachable store,
    3 paused, 4 crashed (simulated), 130 interrupted.

    Store selection: an injected ``state_manager`` wins, then ``--state``.
    Without either, the store is Redis, except when ``config`` is injected
    (programmatic/test use), which defaults to memory.
    """
    args = _build_parser().parse_args(argv)
    # Phase handlers asyncio.run() psycopg async work (voice profiles); Proactor loops reject it.
    from ddi_ai.utils.proactor import use_selector_event_loop_on_windows

    use_selector_event_loop_on_windows()
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    if args.resume is None and not args.program:
        print("error: --program is required unless --resume is given", file=sys.stderr)
        return 2
    if args.resume is not None and args.program:
        print("error: use either --program or --resume, not both", file=sys.stderr)
        return 2
    if args.resume_from is not None and args.resume is None:
        print("error: --resume-from requires --resume RUN_ID", file=sys.stderr)
        return 2
    if args.phase_delay < 0:
        print("error: --phase-delay must not be negative", file=sys.stderr)
        return 2

    if args.max_pages < 1:
        print("error: --max-pages must be at least 1", file=sys.stderr)
        return 2
    if args.hours is not None and not args.hours > 0:
        print("error: --hours must be greater than 0", file=sys.stderr)
        return 2
    if args.cost_cap is not None and not args.cost_cap > 0:
        print("error: --cost-cap must be greater than 0", file=sys.stderr)
        return 2

    store_kind = args.state or ("memory" if config is not None else "redis")
    research_kind = args.research or ("placeholder" if config is not None else "live")
    if config is None:
        from ddi_ai.config.loader import ConfigError, load_config

        try:
            config = load_config(args.profile)
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    if args.cost_cap is not None:
        config = config.model_copy(
            update={"budget": config.budget.model_copy(update={"per_run_ceiling_usd": args.cost_cap})}
        )

    owns_store = state_manager is None
    if state_manager is None:
        try:
            state_manager = _open_state_manager(store_kind, config)
        except StateStoreError as exc:
            print(f"error: checkpoint store unavailable: {exc}. {STATE_STORE_HINT}", file=sys.stderr)
            return 2

    from ddi_ai.branding.render import RenderSnapshotError, capture_render_snapshot
    from ddi_ai.orchestrator.phases import build_default_handlers  # avoids a circular import

    handlers = build_default_handlers(
        config, live=research_kind == "live", max_pages=args.max_pages, hours=args.hours
    )
    if args.phase_delay > 0:
        handlers = {p: delayed_handler(h, args.phase_delay) for p, h in handlers.items()}
    if args.simulate_crash_at:
        handlers[args.simulate_crash_at] = crash_handler()

    run_id = args.resume or str(uuid4())
    hint = f"resume with: --resume {run_id}"
    try:
        agent = OrchestratorAgent(
            config, handlers=handlers, state_manager=state_manager,
            approval=approval, progress=progress,
            enabled_phases=enabled_phases_for(handlers),
        )
        clear_filter = args.lessons is not None and args.lessons.strip().lower() == "all"
        lesson_ids = None if clear_filter else parse_lesson_ids(args.lessons)
        if lesson_ids:
            print(f"partial run: lessons {', '.join(lesson_ids)} (publishing disabled)", file=sys.stderr)
        if args.resume is not None:
            print(f"resuming run {run_id} (store: {store_kind})", file=sys.stderr)
            result = agent.resume(
                run_id, resume_from=args.resume_from, lesson_ids=[] if clear_filter else lesson_ids,
                voice_profile_id=args.voice_profile, cost_cap_usd=args.cost_cap,
                force_scripts=args.force_scripts,
            )
        else:
            # Req 27.1: the run's branding is recorded before the run is first saved.
            snapshot = capture_render_snapshot(UUID(run_id), config=config)
            print(
                f"run id: {run_id} (store: {store_kind}; research: {research_kind}; {hint})",
                file=sys.stderr,
            )
            result = agent.generate_course(
                args.program, level=args.level, language=args.language, mode=args.mode,
                voice_profile_id=args.voice_profile, run_id=UUID(run_id),
                extra_params={"lesson_ids": lesson_ids} if lesson_ids else None,
                render_branding_snapshot=snapshot,
            )
    except RenderSnapshotError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OrchestratorError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except SimulatedCrash as exc:
        print(f"crashed: {exc}; last completed phase is checkpointed; {hint}", file=sys.stderr)
        return 4
    except KeyboardInterrupt:
        print(f"interrupted; last completed phase is checkpointed; {hint}", file=sys.stderr)
        return 130
    finally:
        if owns_store and isinstance(state_manager, RedisStateManager):
            state_manager.close()

    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
    elif result.state.get("deliver"):
        print(result.state["deliver"]["summary"])

    documents = (result.state.get("spec") or {}).get("documents") or []
    if documents and (result.run.status == "paused" or result.run.mode == "plan-only"):
        print("spec documents:", file=sys.stderr)
        for key in documents:
            print(f"  {key}", file=sys.stderr)
        if result.run.status == "paused":
            print(f"review the spec, then resume with --resume {result.run.id}", file=sys.stderr)
        else:
            print(
                "review the spec; plan-only runs stop after SPEC "
                "(start a run with --mode review or --mode auto to build the course)",
                file=sys.stderr,
            )

    if result.run.status == "completed":
        return 0
    if result.run.status == "paused":
        print(f"run paused awaiting approval; {hint}", file=sys.stderr)
        return 3
    print(
        f"run failed: {result.run.error}; cost spent: ${result.run.cost_usd:.4f}; {hint}",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
