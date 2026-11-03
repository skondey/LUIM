"""Targeted revision loop for the Visual_Gate (paid-access task 18.15; Req 32.5, 32.6).

When a lesson fails the Visual_Gate, :func:`revise_lesson` re-plans and
re-renders only the Visuals of the failing Explanation_Beats:

* the passing beats' plan entries are *pinned*: they are given to the
  re-planner as fixed context, copied unchanged into the revised plan, and
  their rendered Visuals (storage keys) are reused as they are, so their bytes
  never change;
* narration is reused. The loop has no voice synthesis dependency at all;
  the re-gate step re-composes the lesson against the existing narration audio;
* each attempt re-runs the Visual_Gate (the injected ``regate``) and the loop
  stops at the first pass, or after ``visuals.max_revise_attempts`` attempts
  (0-5, default 2).

Every attempt is gated by :class:`CostGate` before anything billable runs:

1. the run budget (:class:`~ddi_ai.llm.usage.UsageTracker`, ``budget.per_run_ceiling_usd``);
2. the Program_Builder reservation through
   :meth:`~ddi_ai.billing.metering.BillingMeter.before_billable_step` (Req 11.5),
   which also checks the monthly caps (Req 11.6, 11.11);
3. for runs with no Credit reservation (Catalogue courses), the monthly caps
   directly through :meth:`~ddi_ai.billing.caps.CapService.check_generation`.

A refused check stops the loop with ``cost_limit:<name>``: the cap's config key
(e.g. ``cost_limit:billing.monthly_caps_usd.per_user``),
``cost_limit:budget.per_run_ceiling_usd`` or
``cost_limit:program_builder_reservation``. A lesson that still fails ends
with ``attempts_exhausted``. A failed gate with no failing beat to re-plan (only
missing QA data or spans outside any beat) ends with ``no_revisable_beats``.
Any outcome other than ``passed`` keeps the lesson unpublished and flags it for
human review (:meth:`RevisionResult.findings`). For a Custom_Course,
:func:`apply_outcome` marks the lesson ``quality_failed`` in the course
manifest (:func:`ddi_ai.publisher.packager.mark_lesson_quality_failed`), which
the course detail page shows as unavailable (Req 32.6).

Dependencies are injected so the loop runs without an LLM or ffmpeg:
a :class:`BeatReplanner` (:class:`PlannerReplanner` adapts the
:class:`~ddi_ai.visuals.planner.VisualPlanner`), a sync ``render`` callable
returning the stored output key (wrapped by a ``render_or_reuse`` cache such as
:class:`~ddi_ai.cache.render_cache.RenderCache`, keyed by
:class:`RenderKey` over :func:`~ddi_ai.cache.render_cache.visual_render_cache_key`),
and a ``regate`` callable (timeline -> MP4 -> framecheck -> ``gate.evaluate``).
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Protocol

from ddi_ai.cache.render_cache import mark_cache_status, visual_plan_cache_key, visual_render_cache_key
from ddi_ai.llm.errors import BudgetExceededError, LLMAccountError, LLMConfigError, LLMError
from ddi_ai.publisher.packager import clear_lesson_status, mark_lesson_quality_failed
from ddi_ai.qa.findings import Finding
from ddi_ai.visuals.beats import Beat
from ddi_ai.visuals.gate import VISUAL_GATE, BeatFailure, VisualGateResult
from ddi_ai.visuals.planner import (
    FAILURE_REASONS,
    PLANNER_PROMPT_VERSION,
    BeatDraft,
    BeatVisual,
    DemoFallback,
    LabelMismatchRecord,
    PlanBeat,
    PlanFailure,
    PlanVisual,
    RecordedDemo,
    ResearchFact,
    VisualPlan,
    VisualPlanDraft,
    VisualPlanner,
    _resolve,
    _unique,
    differs,
)
from ddi_ai.visuals.spec.model import DiagramSpecError, is_ident
from ddi_ai.visuals.spec.parser import parse
from ddi_ai.visuals.timeline import DEMO_TYPE

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

PASSED = "passed"
ATTEMPTS_EXHAUSTED = "attempts_exhausted"
NO_REVISABLE_BEATS = "no_revisable_beats"
COST_LIMIT_PREFIX = "cost_limit:"
RUN_BUDGET_LIMIT = "budget.per_run_ceiling_usd"
RESERVATION_LIMIT = "program_builder_reservation"
MAX_REVISE_ATTEMPTS_RANGE = (0, 5)
REVISE_PROMPT_SUFFIX = "+revise"


class RevisionError(ValueError):
    """The revision inputs or a re-planner reply break the loop's contract."""


# ================================================================ ports


@dataclass(frozen=True)
class ReplanRequest:
    """What the re-planner gets for one attempt."""

    lesson_id: str
    attempt: int
    beats: tuple[Beat, ...]  # every beat of the lesson, narration order
    failing: tuple[str, ...]  # ids of the beats to re-plan
    pinned: tuple[PlanBeat, ...]  # the passing beats' entries; must stay as they are
    gate_failures: tuple[BeatFailure, ...] = ()  # why the failing beats failed

    @property
    def pinned_visual_ids(self) -> frozenset[str]:
        return frozenset(pb.visual.visual_id for pb in self.pinned if pb.visual is not None)


@dataclass(frozen=True)
class ReplanResult:
    """New plan entries for the failing beats only."""

    beats: tuple[PlanBeat, ...]
    failures: tuple[PlanFailure, ...] = ()
    label_mismatches: tuple[LabelMismatchRecord, ...] = ()
    demo_fallbacks: tuple[DemoFallback, ...] = ()
    cost_usd: Decimal = Decimal(0)
    llm_calls: int = 0


class BeatReplanner(Protocol):
    async def replan(self, request: ReplanRequest) -> ReplanResult: ...


class RenderOrReuse(Protocol):
    """:meth:`~ddi_ai.cache.render_cache.RenderCache.render_or_reuse`."""

    def render_or_reuse(self, key: str, render: Callable[[], str]) -> tuple[str, bool]: ...


RenderFn = Callable[[PlanVisual], str]
"""Render one Visual and return the stored output key (sync, like the Diagram_Renderer)."""

RenderKeyFn = Callable[[PlanVisual], str | None]
"""Rendered-Visual cache key, or ``None`` to render without the cache."""

RegateFn = Callable[[VisualPlan, Mapping[str, str]], VisualGateResult | Awaitable[VisualGateResult]]
"""Re-compose the lesson from the plan + rendered Visuals (existing narration) and evaluate the gate."""


class RunBudget(Protocol):
    def check(self, estimated_usd: Decimal) -> None:
        """Raise :class:`BudgetExceededError` when ``estimated_usd`` more would pass the ceiling."""
        ...


class ProgramMeter(Protocol):
    """:class:`~ddi_ai.billing.metering.BillingMeter` hooks used here."""

    async def before_billable_step(self, run_id: object, step_estimate: object) -> Any: ...

    async def record_cost(self, run_id: object, usd: object) -> Any: ...


class GenerationCaps(Protocol):
    """:meth:`~ddi_ai.billing.caps.CapService.check_generation`."""

    async def check_generation(self, user_id: object, now: Any = None) -> Any: ...


@dataclass
class CostGate:
    """Cost limits checked before every revise attempt (Req 32.5: parent Req 29, 11.5, 11.6, 11.11)."""

    budget: RunBudget | None = None
    meter: ProgramMeter | None = None
    run_id: object | None = None
    caps: GenerationCaps | None = None
    user_id: object | None = None

    @property
    def metered(self) -> bool:
        return self.meter is not None and self.run_id is not None

    async def check(self, estimate_usd: Decimal) -> str | None:
        """Name of the limit that refuses the next attempt, or ``None`` when it may run."""
        if self.budget is not None:
            try:
                self.budget.check(estimate_usd)
            except BudgetExceededError:
                return RUN_BUDGET_LIMIT
        if self.metered:
            assert self.meter is not None
            decision = await self.meter.before_billable_step(self.run_id, estimate_usd)
            if not decision.proceed:
                cap = getattr(decision, "cap", None)
                return cap.name if cap is not None else RESERVATION_LIMIT
        elif self.caps is not None and self.user_id is not None:
            blocking = (await self.caps.check_generation(self.user_id)).blocking
            if blocking is not None:
                return blocking.name
        return None

    async def record(self, usd: Decimal) -> None:
        """Add an attempt's planner cost to the run and the monthly caps (Req 32.11)."""
        if self.metered and usd > 0:
            assert self.meter is not None
            await self.meter.record_cost(self.run_id, usd)


@dataclass(frozen=True)
class RenderKey:
    """Rendered-Visual cache key (Req 32.8) for the Visuals of one lesson."""

    brand_kit_sha256: str
    visual_identity: str
    resolution: str | tuple[int, int]
    reduced_motion: bool
    pacing_fingerprint: str
    render_version: int
    demo_casts: Mapping[str, str] = field(default_factory=dict)  # segment id -> cast sha256

    def __call__(self, visual: PlanVisual) -> str | None:
        common: dict[str, Any] = {
            "brand_kit_sha256": self.brand_kit_sha256,
            "visual_identity": self.visual_identity,
            "resolution": self.resolution,
            "reduced_motion": self.reduced_motion,
            "pacing_fingerprint": self.pacing_fingerprint,
            "render_version": self.render_version,
        }
        if visual.type == DEMO_TYPE:
            seg = visual.demo_ref.segment_id if visual.demo_ref is not None else None
            cast = self.demo_casts.get(seg) if seg else None
            if not cast:
                return None  # no cast hash: render without the cache rather than risk a wrong hit
            return visual_render_cache_key(demo_segment_id=seg, cast_sha256=cast, **common)
        if not visual.spec:
            return None
        return visual_render_cache_key(printed_spec=visual.spec, **common)


# ================================================================ results


@dataclass(frozen=True)
class RevisionAttempt:
    attempt: int
    beats: tuple[str, ...]  # re-planned beats
    rendered: tuple[str, ...]  # Visuals rendered anew
    reused: tuple[str, ...]  # re-planned Visuals taken from the render cache
    render_errors: Mapping[str, str]
    cost_usd: Decimal
    llm_calls: int
    plan_key: str
    gate: str  # pass | fail
    failing_after: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt": self.attempt,
            "beats": list(self.beats),
            "rendered": list(self.rendered),
            "reused": list(self.reused),
            "render_errors": dict(self.render_errors),
            "cost_usd": str(self.cost_usd),
            "llm_calls": self.llm_calls,
            "plan_key": self.plan_key,
            "gate": self.gate,
            "failing_after": list(self.failing_after),
        }


@dataclass(frozen=True)
class RevisionResult:
    lesson_id: str
    outcome: str  # passed | attempts_exhausted | cost_limit:<name> | no_revisable_beats
    plan: VisualPlan
    rendered: Mapping[str, str]  # visual id -> stored output key
    gate: VisualGateResult
    attempts: tuple[RevisionAttempt, ...] = ()
    max_attempts: int = 0
    qa: Mapping[str, Any] = field(default_factory=dict)  # cache: reused|new per item

    @property
    def passed(self) -> bool:
        return self.outcome == PASSED

    @property
    def publishable(self) -> bool:
        return self.passed

    @property
    def needs_human_review(self) -> bool:
        return not self.passed

    @property
    def cost_limit(self) -> str | None:
        return self.outcome[len(COST_LIMIT_PREFIX):] if self.outcome.startswith(COST_LIMIT_PREFIX) else None

    @property
    def cost_usd(self) -> Decimal:
        return sum((a.cost_usd for a in self.attempts), Decimal(0))

    @property
    def reason(self) -> str:
        n = len(self.attempts)
        if self.passed:
            return f"Visual_Gate passed after {n} revise attempt(s)"
        if self.outcome == ATTEMPTS_EXHAUSTED:
            return f"revise attempts ran out ({n} of {self.max_attempts} used)"
        if self.cost_limit is not None:
            return f"a cost limit stopped the revision after {n} attempt(s): {self.cost_limit}"
        return "no failing beat can be re-planned (missing QA data or spans outside any beat)"

    def findings(self) -> list[Finding]:
        """QA report lines: the human-review flag when the lesson stays unpublished (Req 32.6)."""
        if self.passed:
            if not self.attempts:
                return []
            return [Finding(gate=VISUAL_GATE, severity="minor", item=self.lesson_id, message=self.reason)]
        failing = ", ".join(self.gate.failing_beats) or "none"
        message = (
            f"needs human review, lesson kept unpublished: Visual_Gate still fails "
            f"(failing beats: {failing}); {self.reason}"
        )
        return [Finding(gate=VISUAL_GATE, severity="major", item=self.lesson_id, message=message)]

    def to_dict(self) -> dict[str, Any]:
        return {
            "lesson_id": self.lesson_id,
            "outcome": self.outcome,
            "passed": self.passed,
            "human_review": self.needs_human_review,
            "reason": self.reason,
            "max_attempts": self.max_attempts,
            "cost_usd": str(self.cost_usd),
            "attempts": [a.to_dict() for a in self.attempts],
            "gate": self.gate.to_dict(),
            "cache": dict(self.qa.get("cache") or {}),
        }


# ================================================================ loop


def check_max_attempts(value: object) -> int:
    lo, hi = MAX_REVISE_ATTEMPTS_RANGE
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise RevisionError(f"visuals.max_revise_attempts must be a whole number from {lo} to {hi}, got {value!r}")
    return value


def _usd(value: object) -> Decimal:
    try:
        amount = Decimal(str(value))
    except ArithmeticError as exc:
        raise RevisionError(f"invalid USD amount: {value!r}") from exc
    if not amount.is_finite() or amount < 0:
        raise RevisionError(f"invalid USD amount: {value!r}")
    return amount


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def revision_plan_key(plan: VisualPlan, beats: Sequence[Beat], failing: Sequence[str], attempt: int) -> str:
    """Cache key of a revised Visual_Plan: the base plan, the re-planned beats and the attempt."""
    pinned = [
        [pb.beat_id, pb.visual.visual_id if pb.visual is not None else None]
        for pb in plan.beats
        if pb.beat_id not in set(failing)
    ]
    return visual_plan_cache_key(
        beat_narrations=[b.text for b in beats],
        research_facts={},
        brand_kit_sha256="",
        planner_prompt_version=f"{PLANNER_PROMPT_VERSION}{REVISE_PROMPT_SUFFIX}",
        visuals_config={"base": plan.cache_key, "failing": list(failing), "pinned": pinned, "attempt": attempt},
    )


def _merge(plan: VisualPlan, replanned: ReplanResult, failing: frozenset[str], key: str) -> VisualPlan:
    """The revised plan: pinned entries unchanged, failing entries replaced by the re-planner's."""
    new = {pb.beat_id: pb for pb in replanned.beats if pb.beat_id in failing}
    pinned_vids = {pb.visual.visual_id for pb in plan.beats if pb.beat_id not in failing and pb.visual is not None}
    beats: list[PlanBeat] = []
    missing: list[PlanFailure] = []
    for pb in plan.beats:
        if pb.beat_id not in failing:
            beats.append(pb)
        elif pb.beat_id in new:
            beats.append(new[pb.beat_id])
        else:
            beats.append(PlanBeat(beat_id=pb.beat_id, sentences=list(pb.sentences), demoable=False,
                                  reason="The revision produced no Visual for this beat."))  # fmt: skip
            missing.append(PlanFailure(beat_id=pb.beat_id, reason=FAILURE_REASONS["missing_from_plan"],
                                       detail=f"beat {pb.beat_id} has no entry in the revised plan"))  # fmt: skip
    for pb in new.values():
        if pb.visual is not None and pb.visual.visual_id in pinned_vids:
            raise RevisionError(f"beat {pb.beat_id}: re-planned Visual reuses pinned visual id {pb.visual.visual_id!r}")
    return plan.model_copy(
        update={
            "cache_key": key,
            "cache": "new",
            "cost_usd": round(float(plan.cost_usd) + float(replanned.cost_usd), 6),
            "llm_calls": plan.llm_calls + replanned.llm_calls,
            "beats": beats,
            "failures": [f for f in plan.failures if f.beat_id not in failing]
            + [f for f in replanned.failures if f.beat_id in failing]
            + missing,
            "demo_fallbacks": [d for d in plan.demo_fallbacks if d.beat_id not in failing]
            + [d for d in replanned.demo_fallbacks if d.beat_id in failing],
            "label_mismatches": [m for m in plan.label_mismatches if m.visual_id in pinned_vids]
            + [m for m in replanned.label_mismatches if m.visual_id not in pinned_vids],
        }
    )


async def revise_lesson(
    *,
    lesson_id: str,
    beats: Sequence[Beat],
    plan: VisualPlan,
    rendered: Mapping[str, str],
    gate: VisualGateResult,
    replanner: BeatReplanner,
    render: RenderFn,
    regate: RegateFn,
    max_attempts: int,
    cost_gate: CostGate | None = None,
    attempt_estimate_usd: object | None = None,
    render_key: RenderKeyFn | None = None,
    cache: RenderOrReuse | None = None,
    qa: dict[str, Any] | None = None,
) -> RevisionResult:
    """Revise a lesson's failing beats until the Visual_Gate passes or a limit stops it (Req 32.5, 32.6).

    ``rendered`` maps each Visual id of ``plan`` to its stored output key.
    ``attempt_estimate_usd`` is the per-attempt estimate given to the cost
    checks; by default the lesson's planning cost (re-planning a subset costs
    no more than planning the whole lesson).
    """
    limit = check_max_attempts(max_attempts)
    estimate = _usd(plan.cost_usd if attempt_estimate_usd is None else attempt_estimate_usd)
    beats = tuple(beats)
    known = {b.id for b in beats}
    qa = qa if qa is not None else {}

    current_plan, current_rendered, current_gate = plan, dict(rendered), gate
    attempts: list[RevisionAttempt] = []

    def done(outcome: str) -> RevisionResult:
        return RevisionResult(
            lesson_id=lesson_id, outcome=outcome, plan=current_plan, rendered=dict(current_rendered),
            gate=current_gate, attempts=tuple(attempts), max_attempts=limit, qa=qa,
        )  # fmt: skip

    if current_gate.passed:
        return done(PASSED)

    for n in range(1, limit + 1):
        failing = tuple(b for b in current_gate.failing_beats if b in known)
        if not failing:
            return done(NO_REVISABLE_BEATS)
        stop = await cost_gate.check(estimate) if cost_gate is not None else None
        if stop is not None:
            logger.info("revise %s: attempt %d refused by %s", lesson_id, n, stop)
            return done(COST_LIMIT_PREFIX + stop)

        failing_set = frozenset(failing)
        pinned = tuple(pb for pb in current_plan.beats if pb.beat_id not in failing_set)
        request = ReplanRequest(
            lesson_id=lesson_id, attempt=n, beats=beats, failing=failing, pinned=pinned,
            gate_failures=tuple(f for f in current_gate.failures if f.beat_id in failing_set),
        )  # fmt: skip
        try:
            replanned = await replanner.replan(request)
        except BudgetExceededError:
            logger.info("revise %s: attempt %d stopped by the run budget", lesson_id, n)
            return done(COST_LIMIT_PREFIX + RUN_BUDGET_LIMIT)
        cost = _usd(replanned.cost_usd)
        if cost_gate is not None:
            await cost_gate.record(cost)

        key = revision_plan_key(current_plan, beats, failing, n)
        new_plan = _merge(current_plan, replanned, failing_set, key)
        mark_cache_status(qa, f"{lesson_id}.visual_plan", reused=False)

        # Pinned Visuals: the same stored outputs, untouched.
        pinned_vids = {pb.visual.visual_id for pb in pinned if pb.visual is not None}
        new_rendered = {vid: out for vid, out in current_rendered.items() if vid in pinned_vids}
        for vid in sorted(new_rendered):
            mark_cache_status(qa, vid, reused=True)
        visuals: dict[str, PlanVisual] = {}
        for pb in new_plan.beats:
            if pb.beat_id in failing_set and pb.visual is not None:
                visuals.setdefault(pb.visual.visual_id, pb.visual)
        fresh: list[str] = []
        reused: list[str] = []
        errors: dict[str, str] = {}
        for vid, visual in visuals.items():
            ckey = render_key(visual) if render_key is not None else None
            try:
                if cache is not None and ckey:
                    output, hit = cache.render_or_reuse(ckey, lambda v=visual: render(v))
                else:
                    output, hit = render(visual), False
            except Exception as exc:  # noqa: BLE001 - one bad Visual fails its beats at the gate, not the run
                logger.warning("revise %s: rendering %s failed: %s", lesson_id, vid, exc)
                errors[vid] = f"{type(exc).__name__}: {exc}"[:300]
                continue
            new_rendered[vid] = output
            (reused if hit else fresh).append(vid)
            mark_cache_status(qa, vid, reused=hit)

        new_gate = await _maybe_await(regate(new_plan, dict(new_rendered)))
        attempts.append(
            RevisionAttempt(
                attempt=n, beats=failing, rendered=tuple(fresh), reused=tuple(reused), render_errors=errors,
                cost_usd=cost, llm_calls=replanned.llm_calls, plan_key=key, gate=new_gate.result,
                failing_after=tuple(new_gate.failing_beats),
            )
        )  # fmt: skip
        current_plan, current_rendered, current_gate = new_plan, new_rendered, new_gate
        if new_gate.passed:
            return done(PASSED)
    return done(ATTEMPTS_EXHAUSTED)


def apply_outcome(
    result: RevisionResult, storage: FileStorage, slug: str, *, custom_course: bool
) -> dict[str, Any] | None:
    """Custom_Course lessons that end failed are marked ``quality_failed``; a later pass clears the mark."""
    if not custom_course:
        return None
    if result.passed:
        clear_lesson_status(storage, slug, result.lesson_id)
        return None
    return mark_lesson_quality_failed(
        storage, slug, result.lesson_id, outcome=result.outcome, failing_beats=result.gate.failing_beats
    )


# ================================================================ Visual_Planner adapter


def _beat_visual(pb: PlanBeat) -> BeatVisual | None:
    v = pb.visual
    if v is None:
        return None
    if v.type == DEMO_TYPE:
        ref = v.demo_ref
        demo = (ref.segment_id, round(ref.start_s, 3), round(ref.end_s, 3)) if ref is not None else None
        return BeatVisual(pb.beat_id, v.visual_id, DEMO_TYPE, demo=demo)
    try:
        model = parse(v.spec or "")
    except DiagramSpecError:
        return None
    return BeatVisual(pb.beat_id, v.visual_id, v.type, model=model)


class PlannerReplanner:
    """:class:`BeatReplanner` over the :class:`VisualPlanner`: one LLM call for the failing beats only.

    The prompt is the planner's ``plan`` prompt for the failing beats, followed by
    the gate failures and the pinned Visuals of the passing beats. Visual ids
    that would collide with a pinned Visual are renamed before resolution, and
    the differs rule (Req 29.3) is checked against pinned neighbours too.
    """

    def __init__(
        self,
        planner: VisualPlanner,
        *,
        facts: Sequence[ResearchFact] = (),
        demos: Sequence[RecordedDemo] = (),
    ) -> None:
        self.planner = planner
        self.facts = tuple(facts)
        self.demos = tuple(demos)

    @staticmethod
    def pinned_prompt(request: ReplanRequest) -> str:
        lines = [
            f"Revision attempt {request.attempt}: re-plan only the beats above ({', '.join(request.failing)}).",
            "They failed the Visual_Gate:",
            *(f"- {f.message}" for f in request.gate_failures),
            "These Visuals of the passing beats are pinned. They stay exactly as they are; do not reuse their "
            "visual ids, and give each re-planned beat a Visual that differs from its neighbours:",
            *(
                f"- beat {pb.beat_id}: {pb.visual.type} Visual {pb.visual.visual_id}"
                for pb in request.pinned
                if pb.visual is not None
            ),
        ]
        return "\n".join(lines)

    async def replan(self, request: ReplanRequest) -> ReplanResult:
        p = self.planner
        failing = set(request.failing)
        beats = [b for b in request.beats if b.id in failing]
        messages = p._plan_messages(request.lesson_id, beats, self.facts, self.demos)
        messages.append({"role": "user", "content": self.pinned_prompt(request)})
        try:
            draft, response = await p.llm.complete_json(messages, VisualPlanDraft, p.role)
        except (LLMAccountError, LLMConfigError, BudgetExceededError):
            raise
        except LLMError as exc:
            logger.warning("revise %s: planner LLM failed (%s)", request.lesson_id, type(exc).__name__)
            detail = f"the Visual_Planner LLM call failed ({type(exc).__name__})"
            return ReplanResult(
                beats=(),
                failures=tuple(PlanFailure(beat_id=b.id, reason=FAILURE_REASONS["llm_error"], detail=detail)
                               for b in beats),  # fmt: skip
                llm_calls=1,
            )
        drafts = self._fresh_ids(p._by_beat(draft, beats), beats, request.pinned_visual_ids)
        result = _resolve(beats, drafts, self.demos, p.validate_options)
        sub = p._assemble(request.lesson_id, "", beats, drafts, result, self.facts, self.demos)
        failures = list(sub.failures) + self._neighbour_failures(request, sub.beats)
        return ReplanResult(
            beats=tuple(sub.beats),
            failures=tuple(failures),
            label_mismatches=tuple(sub.label_mismatches),
            demo_fallbacks=tuple(sub.demo_fallbacks),
            cost_usd=Decimal(str(response.cost_usd)),
            llm_calls=1,
        )

    @staticmethod
    def _fresh_ids(
        drafts: Mapping[str, BeatDraft], beats: Sequence[Beat], taken: frozenset[str]
    ) -> dict[str, BeatDraft]:
        """Give every draft a visual id no pinned Visual uses (runs keep sharing one id)."""
        used = set(taken)
        rename: dict[str, str] = {}
        out: dict[str, BeatDraft] = {}
        for i, b in enumerate(beats):
            d = drafts.get(b.id)
            if d is None:
                continue
            vid = d.visual_id if is_ident(d.visual_id) else f"v{i + 1}"
            if vid not in rename:
                rename[vid] = _unique(f"{vid}-r", used) if vid in used else vid
                used.add(rename[vid])
            out[b.id] = d.model_copy(update={"visual_id": rename[vid]})
        return out

    @staticmethod
    def _neighbour_failures(request: ReplanRequest, new_beats: Sequence[PlanBeat]) -> list[PlanFailure]:
        by_id = {pb.beat_id: pb for pb in request.pinned}
        by_id.update({pb.beat_id: pb for pb in new_beats})
        order = [b.id for b in request.beats]
        failing = set(request.failing)
        out: list[PlanFailure] = []
        for prev_id, cur_id in zip(order, order[1:]):
            if not ({prev_id, cur_id} & failing) or prev_id not in by_id or cur_id not in by_id:
                continue
            if prev_id in failing and cur_id in failing:
                continue  # checked by the planner's own resolution
            prev, cur = _beat_visual(by_id[prev_id]), _beat_visual(by_id[cur_id])
            if prev is None or cur is None or differs(prev, cur):
                continue
            target = cur_id if cur_id in failing else prev_id
            out.append(
                PlanFailure(
                    beat_id=target,
                    reason=FAILURE_REASONS["not_different"],
                    detail=f"beat {cur_id} shows the same Visual as beat {prev_id} with no new Build_Step",
                )
            )
        return out


__all__ = [
    "ATTEMPTS_EXHAUSTED",
    "COST_LIMIT_PREFIX",
    "NO_REVISABLE_BEATS",
    "PASSED",
    "RESERVATION_LIMIT",
    "RUN_BUDGET_LIMIT",
    "BeatReplanner",
    "CostGate",
    "PlannerReplanner",
    "RenderKey",
    "ReplanRequest",
    "ReplanResult",
    "RevisionAttempt",
    "RevisionError",
    "RevisionResult",
    "apply_outcome",
    "check_max_attempts",
    "revise_lesson",
    "revision_plan_key",
]
