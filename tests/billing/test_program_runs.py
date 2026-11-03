"""Program_Builder metering wired into runs (paid-access task 10.7).

Requirements 7.3, 11.1-11.5, 11.10, 11.11. The app is the API test app from
``tests/unit/api_helpers.py`` with an in-memory Credit_Ledger, run billing store,
cost caps and estimate store. Runs execute inline through the real
OrchestratorAgent; the test handlers make "LLM calls" through the metered usage
tracker the live phases use (``phases._remaining_budget_tracker``), so no LLM or
network is involved. Rate: 0.10 USD per Credit; the estimate is 0.50 USD = 5 Credits.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from typing import Any

import pytest

pytest.importorskip("jwt", reason="PyJWT (requirements.txt) is required for API auth")

from ddi_ai.access.gate import Gate, get_gate  # noqa: E402
from ddi_ai.access.model import Entitlement, Scope, Subject  # noqa: E402
from ddi_ai.api.deps import get_run_launcher  # noqa: E402
from ddi_ai.billing.caps import CapLimits, CapService, InMemoryCostUsageStore  # noqa: E402
from ddi_ai.billing.catalogue import CatalogueService, InMemoryCatalogueStore  # noqa: E402
from ddi_ai.billing.ledger import InMemoryCreditLedger  # noqa: E402
from ddi_ai.billing.metering import BillingMeter, InMemoryRunBillingStore  # noqa: E402
from ddi_ai.billing.program_runs import InMemoryEstimateStore, ProgramRunService  # noqa: E402
from ddi_ai.billing.run_meter import RunMeter  # noqa: E402
from ddi_ai.llm.usage import UsageRecord  # noqa: E402
from ddi_ai.orchestrator.agent import (  # noqa: E402
    OrchestratorAgent,
    PhaseContext,
    spec_placeholder,
    understand_placeholder,
)
from ddi_ai.orchestrator.phases import _add_cost, _remaining_budget_tracker  # noqa: E402
from tests.unit.api_helpers import EnvAccounts, EnvTokenVerifier, build_env  # noqa: E402

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
RATE = D("0.10")
ESTIMATE = D("0.50")  # 5 Credits
BODY = {"program": "Docker"}
SLUG = "my-docker"


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


Handler = Callable[[PhaseContext], None]


def billable(base: Handler, cost: str, *, slug: str | None = None, fail: bool = False) -> Handler:
    """A phase that makes one metered "LLM call" costing ``cost`` USD, then runs ``base``."""

    def handler(ctx: PhaseContext) -> None:
        amount = D(cost)
        tracker = _remaining_budget_tracker(ctx.config, ctx, "test step")
        tracker.check(amount)  # before the call: the meter may pause or stop the run
        tracker.record(UsageRecord("test", "fake-model", "fake", 100, 100, amount, True))
        _add_cost(ctx, amount)
        base(ctx)
        if slug is not None:
            ctx.state["spec"]["course_slug"] = slug
        if fail:
            raise RuntimeError("phase crashed")

    return handler


def handlers(understand: str = "0.30", spec: str = "0.10", *, fail: bool = False) -> dict[str, Handler]:
    return {
        "understand": billable(understand_placeholder, understand),
        "spec": billable(spec_placeholder, spec, slug=SLUG, fail=fail),
    }


class MeteredLauncher:
    """Runs the orchestrator inline, with the meter for metered requests (like ThreadRunLauncher)."""

    def __init__(self, config: Any, state: Any, meter: RunMeter, phase_handlers: dict[str, Handler]) -> None:
        self.config, self.state, self.meter, self.handlers = config, state, meter, phase_handlers
        self.launched: list[Any] = []
        self.approved: list[uuid.UUID] = []

    def _agent(self, metered: bool) -> OrchestratorAgent:
        return OrchestratorAgent(
            self.config, handlers=self.handlers, state_manager=self.state,  # type: ignore[arg-type]
            approval=lambda run, state: True, meter=self.meter if metered else None,
        )

    def launch(self, request: Any) -> None:
        self.launched.append(request)
        self._agent(request.metered).generate_course(
            request.program, level=request.level, language=request.language,
            voice_profile_id=request.voice_profile_id, mode=request.mode,
            run_id=request.run_id, extra_params=request.extra_params(),
        )

    def approve(self, run_id: uuid.UUID) -> None:
        self.approved.append(run_id)
        self._agent(True).resume(run_id)


@dataclass
class Billing:
    env: Any
    clock: Clock
    user: str
    ledger: InMemoryCreditLedger
    store: InMemoryRunBillingStore
    service: ProgramRunService
    meter: RunMeter
    catalogue: InMemoryCatalogueStore
    launcher: MeteredLauncher

    @property
    def headers(self) -> dict[str, str]:
        return self.env.auth(self.user, "student")

    def estimate(self, **body: Any) -> Any:
        return self.env.client.post("/api/programs/estimate", json={**BODY, **body}, headers=self.headers)

    def start(self, estimate_id: str | None, **body: Any) -> Any:
        payload = {**BODY, **body}
        if estimate_id is not None:
            payload["confirm_estimate_id"] = estimate_id
        return self.env.client.post("/api/programs", json=payload, headers=self.headers)

    def run(self, rid: str) -> dict[str, Any]:
        r = self.env.client.get(f"/api/programs/{rid}", headers=self.headers)
        assert r.status_code == 200, r.text
        return r.json()

    def launch(self) -> str:
        r = self.start(self.estimate().json()["estimate_id"])
        assert r.status_code == 202, r.text
        return r.json()["run_id"]

    def kinds(self) -> list[str]:
        return [e.kind for e in self.ledger.entries(self.user)]


@pytest.fixture
def make(tmp_path) -> Iterator[Callable[..., Billing]]:
    built: list[Billing] = []

    def build(
        *,
        grant: int = 100,
        gen_user: str = "100",
        phase_handlers: dict[str, Handler] | None = None,
        entitled: bool = True,
    ) -> Billing:
        env = build_env(tmp_path, inline=False)
        clock = Clock()
        user = str(uuid.uuid4())
        ledger = InMemoryCreditLedger(clock=clock)
        if grant:
            ledger.grant(user, grant)
        store = InMemoryRunBillingStore(ledger)
        caps = CapService(InMemoryCostUsageStore(), CapLimits(gen_user=D(gen_user), gen_platform=D("1000")), clock=clock)
        billing_meter = BillingMeter(store, caps, RATE, clock=clock)
        service = ProgramRunService(
            billing_meter, estimates=InMemoryEstimateStore(), estimator=lambda cfg, req: ESTIMATE,
            config=env.config, approval_window=timedelta(hours=24), clock=clock,
        )
        catalogue = InMemoryCatalogueStore()
        meter = RunMeter(billing_meter, catalogue=CatalogueService(catalogue))
        launcher = MeteredLauncher(env.config, env.state, meter, phase_handlers or handlers())
        app = env.client.app
        app.state.program_runs = service
        app.state.program_meter = meter
        app.dependency_overrides[get_run_launcher] = lambda: launcher
        scopes = frozenset({Entitlement(Scope.program_builder())}) if entitled else frozenset()
        subject = Subject(user_id=user, role="student", email_verified=True, entitlements=scopes)
        gate = Gate(verifier=EnvTokenVerifier(app.state.tokens), accounts=EnvAccounts(env.users), dev_subject=subject)
        app.dependency_overrides[get_gate] = lambda: gate
        b = Billing(env, clock, user, ledger, store, service, meter, catalogue, launcher)
        built.append(b)
        return b

    yield build
    for b in built:
        b.meter.close()


# --- estimate, confirmation, reservation ----------------------------------------------------


def test_estimate_reserves_nothing_and_confirmed_run_reserves_then_settles_on_completion(make) -> None:
    b = make()
    r = b.estimate()
    assert r.status_code == 200, r.text
    est = r.json()
    assert (est["usd"], est["credits"], est["balance"], est["sufficient"]) == ("0.50", 5, 100, True)
    assert b.kinds() == ["grant"] and b.launcher.launched == []  # Req 11.1: nothing before confirmation

    r = b.start(est["estimate_id"])
    assert r.status_code == 202, r.text
    assert r.json()["reserved_credits"] == 5
    (request,) = b.launcher.launched
    assert request.metered and request.mode == "auto" and request.voice_profile_id == "stock"

    view = b.run(r.json()["run_id"])
    assert view["run"]["status"] == "completed"
    assert view["billing"]["state"] == "settled" and view["billing"]["actual_usd"] == "0.400000"
    assert view["billing"]["settlement"] == {
        "outcome": "completed", "debited_credits": 4, "released_credits": 1, "actual_usd": "0.400000",
    }
    assert b.ledger.balance(b.user) == 96  # ceil(0.40 / 0.10) debited, the rest released (Req 11.4)
    assert b.catalogue._listings[SLUG].owned_by(b.user)  # registered as the owner's Custom_Course


def test_missing_or_stale_confirm_estimate_id_is_rejected(make) -> None:
    b = make()
    assert b.start(None).status_code == 422  # confirm_estimate_id is required
    r = b.start("no-such-estimate")
    assert r.status_code == 409 and r.json()["error"] == "estimate_missing"

    other = b.estimate()
    r = b.start(other.json()["estimate_id"], program="Kubernetes")  # not the estimated request
    assert r.status_code == 409 and r.json()["error"] == "estimate_stale"

    expired = b.estimate().json()["estimate_id"]
    b.clock.now = T0 + timedelta(minutes=16)
    r = b.start(expired)
    assert r.status_code == 409 and r.json()["error"] == "estimate_stale"
    assert b.kinds() == ["grant"] and b.launcher.launched == []  # nothing reserved, no run

    once = b.estimate().json()["estimate_id"]
    assert b.start(once).status_code == 202
    r = b.start(once)  # each estimate confirms one run
    assert r.status_code == 409 and r.json()["error"] == "estimate_missing"
    assert len(b.launcher.launched) == 1


def test_short_balance_is_refused_with_the_shortfall_and_no_reservation(make) -> None:
    b = make(grant=2)
    est = b.estimate().json()
    assert (est["sufficient"], est["shortfall"]) == (False, 3)
    r = b.start(est["estimate_id"])
    assert r.status_code == 402, r.text
    body = r.json()
    assert (body["error"], body["shortfall"], body["balance"]) == ("insufficient_credits", 3, 2)
    assert "credit_packs" in body
    assert b.kinds() == ["grant"] and b.launcher.launched == []  # Req 11.3

    b.ledger.grant(b.user, 10)  # after buying Credits the same estimate can be confirmed
    assert b.start(est["estimate_id"]).status_code == 202


def test_program_builder_requires_an_entitlement(make) -> None:
    b = make(entitled=False)
    r = b.estimate()
    assert r.status_code == 402  # Req 7.3
    assert b.kinds() == ["grant"]


# --- pause, approval, decline ---------------------------------------------------------------


def test_step_over_the_reservation_pauses_and_approval_resumes(make) -> None:
    b = make(phase_handlers=handlers("0.30", "0.30"))  # 0.60 > 0.50 reserved
    rid = b.launch()
    view = b.run(rid)
    assert view["run"]["status"] == "paused" and view["run"]["phase"] == "spec"
    assert view["billing"]["state"] == "paused"
    assert view["billing"]["additional_credits"] == 1
    assert view["billing"]["approval_deadline"] == (T0 + timedelta(hours=24)).isoformat()

    r = b.env.client.post(f"/api/programs/{rid}/approve", headers=b.headers)
    assert r.status_code == 202, r.text
    assert r.json()["reserved_credits"] == 6
    assert [str(x) for x in b.launcher.approved] == [rid]
    view = b.run(rid)
    assert view["run"]["status"] == "completed"
    assert view["billing"]["settlement"]["debited_credits"] == 6
    assert b.ledger.balance(b.user) == 94
    assert b.env.client.post(f"/api/programs/{rid}/approve", headers=b.headers).status_code == 409


def test_decline_cancels_the_paused_run_and_settles(make) -> None:
    b = make(phase_handlers=handlers("0.30", "0.30"))
    rid = b.launch()
    r = b.env.client.post(f"/api/programs/{rid}/decline", headers=b.headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["status"], body["debited_credits"], body["released_credits"]) == ("cancelled", 3, 2)
    view = b.run(rid)
    assert view["run"]["status"] == "cancelled"
    assert view["billing"]["settlement"]["outcome"] == "cancelled"
    assert b.ledger.balance(b.user) == 97
    assert b.env.client.post(f"/api/programs/{rid}/approve", headers=b.headers).status_code == 409


def test_approval_without_enough_credits_cancels_the_run(make) -> None:
    b = make(grant=5, phase_handlers=handlers("0.30", "0.30"))
    rid = b.launch()
    r = b.env.client.post(f"/api/programs/{rid}/approve", headers=b.headers)
    assert r.status_code == 402, r.text
    body = r.json()
    assert body["shortfall"] == 1
    assert (body["run"]["status"], body["run"]["debited_credits"]) == ("cancelled", 3)
    assert b.run(rid)["run"]["status"] == "cancelled"
    assert b.ledger.balance(b.user) == 2


def test_other_users_cannot_see_or_decide_a_run(make) -> None:
    b = make(phase_handlers=handlers("0.30", "0.30"))
    rid = b.launch()
    b.user = str(uuid.uuid4())  # another entitled Learner
    subject = Subject(
        user_id=b.user, role="student", email_verified=True,
        entitlements=frozenset({Entitlement(Scope.program_builder())}),
    )
    app = b.env.client.app
    gate = Gate(verifier=EnvTokenVerifier(app.state.tokens), accounts=EnvAccounts(b.env.users), dev_subject=subject)
    app.dependency_overrides[get_gate] = lambda: gate
    assert b.env.client.get(f"/api/programs/{rid}", headers=b.headers).status_code == 404
    assert b.env.client.post(f"/api/programs/{rid}/decline", headers=b.headers).status_code == 404


# --- settlement on failure and caps -----------------------------------------------------------


def test_failed_run_is_settled(make) -> None:
    b = make(phase_handlers=handlers("0.30", "0.10", fail=True))
    view = b.run(b.launch())
    assert view["run"]["status"] == "failed"
    assert view["billing"]["settlement"] == {
        "outcome": "failed", "debited_credits": 4, "released_credits": 1, "actual_usd": "0.400000",
    }
    assert b.ledger.balance(b.user) == 96


def test_reached_cap_stops_the_run_before_the_next_step_and_settles(make) -> None:
    b = make(gen_user="0.30", phase_handlers=handlers("0.30", "0.10"))
    view = b.run(b.launch())
    assert view["run"]["status"] == "failed"
    assert "billing.monthly_caps_usd.per_user" in view["run"]["error"]  # names the cap (Req 11.11)
    assert view["billing"]["settlement"]["debited_credits"] == 3
    assert b.ledger.balance(b.user) == 97


# --- approval window beat job ---------------------------------------------------------------


def test_beat_job_cancels_runs_past_the_approval_window(make) -> None:
    pytest.importorskip("celery")
    from ddi_ai.workers.billing import CANCEL_APPROVALS_TASK_NAME, InMemoryBillingJobs, set_billing_jobs
    from ddi_ai.workers.celery_app import celery_settings, make_celery_app

    schedule = {e["task"]: e for e in celery_settings("redis://localhost:6380/0")["beat_schedule"].values()}
    assert schedule[CANCEL_APPROVALS_TASK_NAME]["schedule"] == 60

    b = make(phase_handlers=handlers("0.30", "0.30"))
    rid = b.launch()
    task = make_celery_app(eager=True).tasks[CANCEL_APPROVALS_TASK_NAME]
    set_billing_jobs(InMemoryBillingJobs(program_runs=b.service, run_states=b.env.state))
    try:
        b.clock.now = T0 + timedelta(hours=23)
        assert task.apply().get() == {"cancelled": 0}
        assert b.run(rid)["run"]["status"] == "paused"

        b.clock.now = T0 + timedelta(hours=24)
        assert task.apply().get() == {"cancelled": 1}
        assert task.apply().get() == {"cancelled": 0}
    finally:
        set_billing_jobs(None)
    view = b.run(rid)
    assert view["run"]["status"] == "cancelled"
    assert view["billing"]["settlement"] == {
        "outcome": "cancelled", "debited_credits": 3, "released_credits": 2, "actual_usd": "0.300000",
    }
    assert b.ledger.balance(b.user) == 97


# --- unmetered runs ---------------------------------------------------------------------------


def test_runs_without_program_builder_billing_ignore_the_meter(make) -> None:
    b = make()
    agent = OrchestratorAgent(
        b.env.config, handlers=handlers(), state_manager=b.env.state, meter=b.meter,  # type: ignore[arg-type]
    )
    result = agent.generate_course("Docker", mode="auto")
    assert result.run.status == "completed", result.run.error
    assert asyncio.run(b.store.get(result.run.id)) is None  # never metered
    assert b.ledger.balance(b.user) == 100
