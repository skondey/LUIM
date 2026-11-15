"""Program_Builder runs: estimate, confirmation, approval and cancellation (paid-access task 10.7).

Requirements 7.3, 11.1-11.5, 11.10, 11.11. The routes are in
:mod:`ddi_ai.api.routers.programs`; the orchestrator hooks in
:mod:`ddi_ai.billing.run_meter`.

Estimate and confirmation (Req 11.1, 11.2)
    :meth:`ProgramRunService.estimate` prices a Program_Builder request in USD
    (``estimator``; the default :func:`ceiling_estimate` is the run's cost ceiling,
    the most it can spend on LLM and voice synthesis together, so the reservation
    covers the whole run and the debit is only the actual cost), converts it with
    ``ceil(usd / usd_per_credit)`` and stores it for :data:`ESTIMATE_TTL` under a
    random ``estimate_id``. Nothing is reserved. :meth:`ProgramRunService.confirm`
    consumes the estimate once: it must belong to the caller, be unexpired, have
    been made for the same request (SHA-256 of the canonical request JSON) and at
    the current conversion rate; otherwise :class:`EstimateRejected`
    (``estimate_missing`` / ``estimate_stale``). :meth:`ProgramRunService.start`
    then checks the monthly caps and reserves atomically
    (:meth:`~ddi_ai.billing.metering.BillingMeter.start_run`).

Pause, approval and cancellation (Req 11.5, 11.10)
    A run paused by the meter is resumed by :meth:`approve` (reserves the extra
    Credits). :meth:`cancel_paused` settles a paused run as ``cancelled`` (decline,
    approval refused for lack of Credits, or the approval window lapsed); the
    paused state is re-checked inside the store's settle transaction, so a run
    approved meanwhile is never cancelled. :meth:`cancel_expired` is the
    ``billing.cancel_expired_approvals`` beat job body; :func:`mark_run_cancelled`
    records the cancellation and the debited Credits on the run checkpoint.

Wiring
    :func:`wire_program_runs` puts ``program_runs`` (this service, for the API) and
    ``program_meter`` (:class:`~ddi_ai.billing.run_meter.RunMeter`, for the
    orchestrator threads, on its own ``NullPool`` engine) on ``app.state``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from ddi_ai.billing.metering import (
    BillingMeter,
    InMemoryRunBillingStore,
    RunBilling,
    RunNotFound,
    Settlement,
    SqlRunBillingStore,
    settlement_debit,
)
from ddi_ai.billing.run_meter import PAUSE_PARAM, SETTLEMENT_PARAM, settlement_view

logger = logging.getLogger(__name__)

ESTIMATE_TTL = timedelta(minutes=15)
ESTIMATE_ID_BYTES = 24
ESTIMATE_KEY_PREFIX = "program_estimate:"

ESTIMATE_MISSING = "estimate_missing"
ESTIMATE_STALE = "estimate_stale"

CANCEL_DECLINED = "declined"
CANCEL_EXPIRED = "approval_window_expired"
CANCEL_INSUFFICIENT = "insufficient_credits"
CANCEL_MESSAGES = {
    CANCEL_DECLINED: "the Learner declined the additional Credits",
    CANCEL_EXPIRED: "the additional Credits were not approved within the approval window",
    CANCEL_INSUFFICIENT: "the available Credits do not cover the additional estimate",
}

__all__ = [
    "CANCEL_DECLINED",
    "CANCEL_EXPIRED",
    "CANCEL_INSUFFICIENT",
    "ESTIMATE_MISSING",
    "ESTIMATE_STALE",
    "ESTIMATE_TTL",
    "EstimateRejected",
    "EstimateStore",
    "InMemoryEstimateStore",
    "ProgramEstimate",
    "ProgramRunService",
    "RedisEstimateStore",
    "ceiling_estimate",
    "mark_run_cancelled",
    "request_fingerprint",
    "wire_program_runs",
]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def request_fingerprint(request: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical JSON of a Program_Builder request (keys sorted)."""
    text = json.dumps(dict(request), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def ceiling_estimate(config: Any, request: Mapping[str, Any]) -> Decimal:
    """The run's cost ceiling: ``budget.per_run_ceiling_usd``, lowered by the request's ``cost_cap``."""
    ceiling = Decimal(str(config.budget.per_run_ceiling_usd))
    cap = request.get("cost_cap")
    if cap is not None:
        ceiling = min(ceiling, Decimal(str(cap)))
    return ceiling


Estimator = Callable[[Any, Mapping[str, Any]], Any]


# --- estimates ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ProgramEstimate:
    id: str
    user_id: str
    fingerprint: str
    usd: Decimal
    credits: int
    usd_per_credit: Decimal
    created_at: datetime
    expires_at: datetime

    def to_json(self) -> str:
        return json.dumps({
            "id": self.id,
            "user_id": self.user_id,
            "fingerprint": self.fingerprint,
            "usd": str(self.usd),
            "credits": self.credits,
            "usd_per_credit": str(self.usd_per_credit),
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
        })

    @classmethod
    def from_json(cls, text: str | bytes) -> ProgramEstimate:
        data = json.loads(text)
        return cls(
            id=str(data["id"]),
            user_id=str(data["user_id"]),
            fingerprint=str(data["fingerprint"]),
            usd=Decimal(data["usd"]),
            credits=int(data["credits"]),
            usd_per_credit=Decimal(data["usd_per_credit"]),
            created_at=datetime.fromisoformat(data["created_at"]),
            expires_at=datetime.fromisoformat(data["expires_at"]),
        )


class EstimateRejected(Exception):
    """``confirm_estimate_id`` is unknown or used (``estimate_missing``) or no longer valid (``estimate_stale``)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class EstimateStore(Protocol):
    def put(self, estimate: ProgramEstimate, ttl: timedelta) -> None: ...

    def take(self, estimate_id: str) -> ProgramEstimate | None:
        """Remove and return the estimate (each estimate confirms at most one run)."""
        ...


class InMemoryEstimateStore:
    """Process-local estimates (tests, single-process development)."""

    def __init__(self) -> None:
        self._items: dict[str, ProgramEstimate] = {}
        self._lock = threading.Lock()

    def put(self, estimate: ProgramEstimate, ttl: timedelta) -> None:
        with self._lock:
            self._items[estimate.id] = estimate

    def take(self, estimate_id: str) -> ProgramEstimate | None:
        with self._lock:
            return self._items.pop(estimate_id, None)


class RedisEstimateStore:
    """Estimates in Redis (``program_estimate:<id>``, expiring with the estimate), shared by API workers."""

    def __init__(self, *, url: str | None = None, client: Any = None) -> None:
        if client is None:
            import redis as redis_lib

            client = redis_lib.Redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5)
        self.client = client

    def put(self, estimate: ProgramEstimate, ttl: timedelta) -> None:
        seconds = max(int(ttl.total_seconds()), 1)
        self.client.set(ESTIMATE_KEY_PREFIX + estimate.id, estimate.to_json(), ex=seconds)

    def take(self, estimate_id: str) -> ProgramEstimate | None:
        key = ESTIMATE_KEY_PREFIX + estimate_id
        pipe = self.client.pipeline(transaction=True)
        pipe.get(key)
        pipe.delete(key)
        raw, _ = pipe.execute()
        return None if raw is None else ProgramEstimate.from_json(raw)


# --- service --------------------------------------------------------------------------------


class _NotCancellable(Exception):  # noqa: N818 - internal signal: abort the settle transaction
    pass


class ProgramRunService:
    """Billing side of Program_Builder runs for the API and the beat job (see module docstring)."""

    def __init__(
        self,
        meter: BillingMeter,
        *,
        estimates: EstimateStore | None = None,
        estimator: Estimator | None = None,
        config: Any = None,
        approval_window: timedelta = timedelta(hours=24),
        estimate_ttl: timedelta = ESTIMATE_TTL,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.meter = meter
        self.estimates = estimates if estimates is not None else InMemoryEstimateStore()
        self.estimator: Estimator = estimator or ceiling_estimate
        self.config = config
        self.approval_window = approval_window
        self.estimate_ttl = estimate_ttl
        self.clock = clock

    @classmethod
    def from_config(cls, config: Any, meter: BillingMeter, **kwargs: Any) -> ProgramRunService:
        window = timedelta(hours=int(config.billing.run_approval_window_hours))
        return cls(meter, config=config, approval_window=window, **kwargs)

    # Balance

    async def balance(self, user_id: object) -> int:
        """Available Credits of ``user_id`` (grants - debits - active reservations - reversals)."""
        uid = uuid.UUID(str(user_id))
        store = self.meter.store
        if isinstance(store, InMemoryRunBillingStore):
            return store.ledger.balance(uid)
        if isinstance(store, SqlRunBillingStore):
            async with store._maker()() as session:  # noqa: SLF001 - same sessionmaker as the store
                return await store.ledger.balance(session, uid)
        reader = getattr(store, "balance", None)
        if callable(reader):
            return int(await reader(uid))
        raise TypeError(f"cannot read Credit balances from {type(store).__name__}")

    # Estimate and confirmation

    async def estimate(self, user_id: object, request: Mapping[str, Any]) -> tuple[ProgramEstimate, int]:
        """Price ``request``, store the estimate and return it with the caller's balance. Reserves nothing."""
        usd = Decimal(str(self.estimator(self.config, request)))
        credits = self.meter.estimate_credits(usd)
        balance = await self.balance(user_id)
        now = self.clock()
        estimate = ProgramEstimate(
            id=secrets.token_urlsafe(ESTIMATE_ID_BYTES),
            user_id=str(user_id),
            fingerprint=request_fingerprint(request),
            usd=usd,
            credits=credits,
            usd_per_credit=self.meter.usd_per_credit,
            created_at=now,
            expires_at=now + self.estimate_ttl,
        )
        self.estimates.put(estimate, self.estimate_ttl)
        return estimate, balance

    def confirm(self, user_id: object, estimate_id: str, request: Mapping[str, Any]) -> ProgramEstimate:
        """Consume ``estimate_id`` for this caller and request, or raise :class:`EstimateRejected`."""
        estimate = self.estimates.take(estimate_id) if isinstance(estimate_id, str) and estimate_id else None
        if estimate is None or estimate.user_id != str(user_id):
            # A foreign estimate gets the same answer as an unknown one (and stays consumed).
            raise EstimateRejected(ESTIMATE_MISSING, "No estimate with this id. Request a new estimate.")
        if self.clock() >= estimate.expires_at:
            raise EstimateRejected(ESTIMATE_STALE, "The estimate has expired. Request a new estimate.")
        if estimate.fingerprint != request_fingerprint(request):
            raise EstimateRejected(
                ESTIMATE_STALE, "The request changed after the estimate. Request a new estimate."
            )
        if estimate.usd_per_credit != self.meter.usd_per_credit:
            raise EstimateRejected(ESTIMATE_STALE, "The Credit price changed. Request a new estimate.")
        return estimate

    async def start(self, run_id: object, user_id: object, estimate: ProgramEstimate) -> RunBilling:
        """Check the caps and reserve the confirmed estimate (CapRefused / InsufficientCredits on refusal).

        On a refusal nothing is reserved and the estimate is put back until it expires,
        so the Learner can buy Credits and confirm the same estimate again.
        """
        try:
            return await self.meter.start_run(run_id, user_id, estimate.usd)
        except Exception:
            left = estimate.expires_at - self.clock()
            if left.total_seconds() > 0:
                self.estimates.put(estimate, left)
            raise

    # Running runs

    async def billing(self, run_id: object) -> RunBilling | None:
        return await self.meter.store.get(uuid.UUID(str(run_id)))

    def approval_deadline(self, run: RunBilling) -> datetime | None:
        return None if run.paused_at is None else run.paused_at + self.approval_window

    async def approve(self, run_id: object, additional_credits: int) -> RunBilling:
        """Reserve the extra Credits and mark the run ``reserved`` again (Req 11.5)."""
        return await self.meter.approve(run_id, additional_credits)

    async def cancel_paused(self, run_id: object, *, cutoff: datetime | None = None) -> Settlement | None:
        """Settle a paused run as cancelled; ``None`` when it is not (or no longer) paused (before ``cutoff``)."""
        rid = uuid.UUID(str(run_id))
        rate = self.meter.usd_per_credit

        def debit_for(run: RunBilling) -> int:
            if run.state != "paused":
                raise _NotCancellable
            if cutoff is not None and (run.paused_at is None or run.paused_at > cutoff):
                raise _NotCancellable
            return settlement_debit(run, rate)

        try:
            settled, changes, newly = await self.meter.store.settle(rid, debit_for)
        except (_NotCancellable, RunNotFound):
            return None
        if not newly:
            return None
        return Settlement(run=settled, outcome="cancelled", changes=changes)

    async def cancel_expired(self, run_states: Any) -> int:
        """Cancel paused runs whose approval window has lapsed (Req 11.10); returns the count."""
        cutoff = self.clock() - self.approval_window
        count = 0
        for run in await self.meter.store.paused_before(cutoff):
            settlement = await self.cancel_paused(run.run_id, cutoff=cutoff)
            if settlement is None:
                continue
            count += 1
            logger.info(
                "run %s cancelled: approval window lapsed (%d Credit(s) debited)", run.run_id, settlement.debited
            )
            if run_states is not None:
                try:
                    mark_run_cancelled(run_states, run.run_id, CANCEL_EXPIRED, settlement)
                except Exception as exc:  # noqa: BLE001 - Credits are settled; the run view catches up later
                    logger.error("run %s settled but not marked cancelled (%s)", run.run_id, type(exc).__name__)
        return count


def mark_run_cancelled(run_states: Any, run_id: object, reason: str, settlement: Settlement | None) -> bool:
    """Set the checkpointed run to ``cancelled`` with the reason and settled Credits; False if absent or terminal."""
    from ddi_ai.models.base import utc_now

    loaded = run_states.load(uuid.UUID(str(run_id)))
    if loaded is None:
        return False
    run, state = loaded
    if run.status in ("completed", "failed", "cancelled"):
        return False
    now = utc_now()
    params = {k: v for k, v in dict(run.params or {}).items() if k != PAUSE_PARAM}
    view = settlement_view(settlement) if settlement is not None else None
    if view is not None:
        params[SETTLEMENT_PARAM] = view
    run.params = params
    message = CANCEL_MESSAGES.get(reason, reason)
    run.status = "cancelled"
    run.error = f"run cancelled: {message}"
    run.finished_at = max(now, run.started_at or run.created_at)
    run.updated_at = max(run.updated_at, run.finished_at)
    debited = 0 if view is None else view["debited_credits"]
    released = 0 if view is None else view["released_credits"]
    run.log(
        f"run cancelled ({message}): {debited} Credit(s) debited, {released} released",
        level="WARNING",
        reason=reason,
        debited_credits=debited,
        released_credits=released,
    )
    completed = list(run.checkpoint.completed_task_ids) if run.checkpoint else []
    run_states.save(run, state, completed=completed, now=now)
    return True


# --- wiring ---------------------------------------------------------------------------------


def _null_pool_sessionmaker() -> Callable[[], Any]:
    """A sessionmaker on its own ``NullPool`` engine: safe from any thread and event loop."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from ddi_ai.config.settings import get_settings
    from ddi_ai.db.session import to_sqlalchemy_url

    engine = create_async_engine(to_sqlalchemy_url(get_settings().database_url, async_=True), poolclass=NullPool)
    return async_sessionmaker(bind=engine, expire_on_commit=False)


def wire_program_runs(state: Any, config: Any, maker: Callable[[], Any]) -> None:
    """``app.state.program_runs`` and ``app.state.program_meter`` (values already set are kept)."""
    from ddi_ai.billing.caps import CapLimits, CapService, SqlCostUsageStore
    from ddi_ai.billing.catalogue import CatalogueService, SqlCatalogueStore
    from ddi_ai.billing.run_meter import RunMeter
    from ddi_ai.security.alerts import AlertDispatcher, RedisOutOfBandQueue, SqlAlertStore

    caps = getattr(state, "cap_service", None)
    if caps is None:
        caps = CapService(SqlCostUsageStore(maker), lambda: CapLimits.from_config(config))
        state.cap_service = caps
    rate = config.billing.usd_per_credit
    if getattr(state, "program_runs", None) is None:
        try:
            estimates: EstimateStore = RedisEstimateStore(url=config.redis.url)
        except Exception as exc:  # noqa: BLE001 - single-process fallback
            logger.warning("estimate store: Redis unavailable (%s); estimates are process-local", type(exc).__name__)
            estimates = InMemoryEstimateStore()
        state.program_runs = ProgramRunService.from_config(
            config, BillingMeter(SqlRunBillingStore(maker), caps, rate), estimates=estimates
        )
    if getattr(state, "program_meter", None) is None:
        # Orchestrator threads: own engine and alert dispatcher, limits shared with the API caps.
        worker_maker = _null_pool_sessionmaker()
        alerts = AlertDispatcher(
            SqlAlertStore(worker_maker),
            out_of_band=RedisOutOfBandQueue(url=config.redis.url),
            app_name=config.app.name,
        )
        worker_caps = CapService(SqlCostUsageStore(worker_maker), caps.limits, alerts=alerts)
        state.program_meter = RunMeter(
            BillingMeter(SqlRunBillingStore(worker_maker), worker_caps, rate),
            catalogue=CatalogueService.from_config(config, SqlCatalogueStore(worker_maker)),
        )
