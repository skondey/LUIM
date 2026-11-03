"""Synchronous Program_Builder meter for the orchestrator (paid-access task 10.7; Req 11.4, 11.5, 11.11, 32.11).

The orchestrator is synchronous (each phase runs its own ``asyncio.run``) while
:class:`~ddi_ai.billing.metering.BillingMeter` is async. :class:`RunMeter` runs
every meter call on one private event loop in a daemon thread (:class:`LoopThread`),
so the meter's stores always see the same loop, whichever phase or thread calls.

Which runs are metered
    Runs whose ``run.params["billing"]`` is ``"program_builder"`` (set by
    ``POST /api/programs`` through :class:`~ddi_ai.api.launcher.RunRequest`).
    :class:`~ddi_ai.orchestrator.agent.OrchestratorAgent` hands its meter to the
    phases (``PhaseContext.meter``) only for those runs, so Catalogue / Admin runs
    and every orchestrator built without a meter behave exactly as before.

Hooks
    * before / after each LLM call: :class:`MeteredUsageTracker` (built by
      ``ddi_ai.orchestrator.phases._remaining_budget_tracker``, which every phase
      and EXECUTE stage LLM client uses) calls :meth:`RunMeter.before_step` from
      ``check`` and :meth:`RunMeter.record` from ``record``;
    * before / after each lesson's TTS synthesis (``VoiceHandler``) and the lesson
      script batch (``ScriptHandler``);
    * on a terminal state the agent calls :meth:`RunMeter.settle`; on completion
      :meth:`RunMeter.register_course` records the Custom_Course listing.

Signals
    ``before_step`` raises :class:`BillingPaused` (the reservation is used up; the
    Learner must approve ``additional_credits``) or :class:`BillingStopped` (a
    monthly cap refuses, the run is already settled, or the meter is unreachable:
    fail closed). Both derive from :class:`~ddi_ai.llm.errors.LLMAccountError`
    (kind ``billing``), which every agent re-raises instead of degrading, so the
    phase stops at the call. The agent turns a pause into ``status="paused"`` with
    ``run.params["billing_pause"]`` and a stop into a failed run that is settled.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, TypeVar

from ddi_ai.llm.errors import LLMAccountError
from ddi_ai.llm.usage import UsageRecord, UsageTracker

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.billing.catalogue import CatalogueService
    from ddi_ai.billing.metering import BillingMeter, Settlement

logger = logging.getLogger(__name__)

T = TypeVar("T")

PROGRAM_BUILDER = "program_builder"
BILLING_PARAM = "billing"  # run.params["billing"] == "program_builder" marks a metered run
PAUSE_PARAM = "billing_pause"  # {"reason", "additional_credits", "paused_at", "phase"} while paused for Credits
SETTLEMENT_PARAM = "billing_settlement"  # {"outcome", "debited_credits", "released_credits", "actual_usd"}
DEFAULT_TIMEOUT_S = 30.0

__all__ = [
    "BILLING_PARAM",
    "PAUSE_PARAM",
    "PROGRAM_BUILDER",
    "SETTLEMENT_PARAM",
    "BillingHalt",
    "BillingPaused",
    "BillingStopped",
    "LoopThread",
    "MeteredUsageTracker",
    "RunMeter",
    "find_billing_halt",
    "is_metered_params",
    "settlement_view",
]


def is_metered_params(params: object) -> bool:
    """True for the ``run.params`` of a metered Program_Builder run."""
    return isinstance(params, Mapping) and params.get(BILLING_PARAM) == PROGRAM_BUILDER


def _usd(value: object) -> Decimal:
    """Non-negative Decimal amount (negative or unreadable values count as 0)."""
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value or 0))
    except (InvalidOperation, ValueError):
        return Decimal(0)
    return amount if amount.is_finite() and amount > 0 else Decimal(0)


# --- signals ------------------------------------------------------------------------------


class BillingHalt(LLMAccountError):
    """The run may not make its next billable call (see module docstring)."""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message, kind="billing")
        self.reason = reason


class BillingPaused(BillingHalt):
    """Reserved Credits are used up: the run pauses until the Learner approves more (Req 11.5)."""

    def __init__(self, reason: str, additional_credits: int) -> None:
        self.additional_credits = max(int(additional_credits), 0)
        super().__init__(
            f"reserved Credits used up; {self.additional_credits} more Credit(s) needed to continue ({reason})",
            reason=reason,
        )


class BillingStopped(BillingHalt):
    """A monthly cap refuses, the run is settled, or the meter is unreachable (Req 11.11)."""

    def __init__(self, reason: str, *, cap_name: str | None = None, resets_at: str | None = None) -> None:
        self.cap_name = cap_name
        self.resets_at = resets_at
        detail = f"{cap_name} {reason}" if cap_name else reason
        if resets_at:
            detail += f", resets {resets_at}"
        super().__init__(f"run stopped before the next billable step: {detail}", reason=reason)


def find_billing_halt(exc: BaseException | None) -> BillingHalt | None:
    """The :class:`BillingHalt` in ``exc``'s cause/context chain, if any."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, BillingHalt):
            return exc
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return None


def settlement_view(settlement: Settlement) -> dict[str, Any]:
    """JSON-safe settlement summary (stored in ``run.params`` and returned by the API)."""
    return {
        "outcome": settlement.outcome,
        "debited_credits": int(settlement.debited),
        "released_credits": int(settlement.released),
        "actual_usd": str(settlement.run.actual_usd),
    }


# --- event loop bridge ----------------------------------------------------------------------


class LoopThread:
    """One event loop in a daemon thread; :meth:`call` runs a coroutine on it and waits."""

    def __init__(self, name: str = "ddi-billing-meter") -> None:
        self.name = name
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    def _ensure(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and self._thread is not None and self._thread.is_alive():
                return self._loop
            loop = asyncio.new_event_loop()
            ready = threading.Event()

            def run() -> None:
                asyncio.set_event_loop(loop)
                ready.set()
                loop.run_forever()

            thread = threading.Thread(target=run, name=self.name, daemon=True)
            thread.start()
            ready.wait()
            self._loop, self._thread = loop, thread
            return loop

    def call(self, factory: Callable[[], Awaitable[T]], timeout: float = DEFAULT_TIMEOUT_S) -> T:
        loop = self._ensure()
        if self._thread is threading.current_thread():
            raise RuntimeError("LoopThread.call cannot be used from its own loop")

        async def run() -> T:
            return await factory()

        future = asyncio.run_coroutine_threadsafe(run(), loop)
        try:
            return future.result(timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise TimeoutError(f"billing meter call did not finish within {timeout:g} s") from None

    def close(self) -> None:
        with self._lock:
            loop, thread = self._loop, self._thread
            self._loop = self._thread = None
        if loop is not None:
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=5)
        if loop is not None and not loop.is_running():
            loop.close()


# --- the orchestrator's meter ---------------------------------------------------------------


class RunMeter:
    """Synchronous :class:`BillingMeter` hooks for metered runs (see module docstring)."""

    def __init__(
        self,
        meter: BillingMeter,
        *,
        catalogue: CatalogueService | None = None,
        runner: LoopThread | None = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self.billing_meter = meter
        self.catalogue = catalogue
        self.runner = runner if runner is not None else LoopThread()
        self.timeout_s = timeout_s

    def _call(self, factory: Callable[[], Awaitable[T]]) -> T:
        return self.runner.call(factory, self.timeout_s)

    def _guarded(self, factory: Callable[[], Awaitable[T]]) -> T:
        """Run a pre-/post-call hook; any meter failure stops the run (fail closed)."""
        try:
            return self._call(factory)
        except BillingHalt:
            raise
        except Exception as exc:
            logger.error("billing meter unavailable (%s); stopping the run", type(exc).__name__)
            raise BillingStopped("meter_unavailable") from exc

    def before_step(self, run_id: object, estimate_usd: object) -> None:
        """Allow the next LLM / TTS call or raise :class:`BillingPaused` / :class:`BillingStopped`."""
        step = _usd(estimate_usd)
        decision = self._guarded(lambda: self.billing_meter.before_billable_step(run_id, step))
        if decision.proceed:
            return
        if decision.action == "pause":
            raise BillingPaused(decision.reason, decision.additional_credits)
        cap = decision.cap
        raise BillingStopped(
            decision.reason,
            cap_name=None if cap is None else cap.name,
            resets_at=None if cap is None else cap.resets_at.isoformat(),
        )

    def record(self, run_id: object, usd: object) -> None:
        """Add a finished call's actual cost to the run and the monthly caps."""
        amount = _usd(usd)
        if amount > 0:
            self._guarded(lambda: self.billing_meter.record_cost(run_id, amount))

    def settle(self, run_id: object, outcome: str) -> Settlement:
        """Debit the actual cost and release the rest (Req 11.4). Errors propagate to the caller."""
        return self._call(lambda: self.billing_meter.settle(run_id, outcome))

    def register_course(self, slug: str, owner_user_id: object) -> None:
        """Record the run's course as the owner's private Custom_Course (Req 11.7)."""
        catalogue = self.catalogue
        if catalogue is None:
            return
        self._call(lambda: catalogue.register_custom_course(slug, owner_user_id))

    def close(self) -> None:
        self.runner.close()


@dataclass
class MeteredUsageTracker(UsageTracker):
    """:class:`UsageTracker` that also asks the run's :class:`RunMeter` before and after each call."""

    meter: Any = field(default=None, repr=False, compare=False)
    run_id: Any = None

    def check(self, estimated_usd: Decimal) -> None:
        super().check(estimated_usd)
        if self.meter is not None and self.run_id is not None:
            self.meter.before_step(self.run_id, estimated_usd)

    def record(self, record: UsageRecord) -> None:
        super().record(record)
        if self.meter is not None and self.run_id is not None:
            self.meter.record(self.run_id, record.cost_usd)
