"""Real phase handlers for the orchestrator (task 6.3, Req 2.1).

UNDERSTAND delegates to the Researcher sub-agent and stores the resulting
topic map in the run state. Everything it stores is plain JSON so it survives
checkpoints; on resume the handler is not re-run (the state already has
``understand``) unless the caller resumes from ``understand``.

SPEC (task 7.3, Req 2.6 / 2.7) turns that topic map into a curriculum (the
deterministic engine, optionally refined by the Curriculum Architect) and
writes ``requirements.md``, ``design.md``, ``tasks.md`` and ``course.json``
under ``courses/<slug>/spec/`` in the configured file storage (not
``.kiro/specs/``, which holds DDI-Ai's own development spec).

EXECUTE (tasks 9.2 / 9.3, Req 2.8 / 5.3 / 5.14) starts with :class:`ScriptHandler`:
one Scriptwriter job per lesson, fanned out through Celery or the local asyncio
executor, saved under ``courses/<slug>/scripts/``. :class:`VoiceHandler`
(task 13.3) then narrates each script in the run's voice profile into
``courses/<slug>/narration/``; without a profile it uses the configured premade
stock voice (``voice.stock_voice``), and skips with a warning when neither is
usable, unless ``voice.required``. :class:`~ddi_ai.orchestrator.stages.LessonStageRunner`
(task 24.4 integration) then runs the optional stages in ``execute.stages``
(sandboxes, demos, videos, thumbnails, assessments, widgets). Plan-only runs
never get here (the orchestrator stops after SPEC).

VERIFY (:class:`VerifyHandler`, task 24.4, Req 2.9 / 5.12) runs the QA Critic
and writes ``courses/<slug>/qa/report.json``. DELIVER (:class:`DeliverHandler`,
Req 2.10) publishes through the Publisher only when the report has
``publish_allowed: true`` (a marked draft instead when ``publish.auto_draft``).

The orchestrator loop is synchronous, so the handlers drive async sub-agents
with :func:`asyncio.run`. Calling them from inside a running event loop raises
:class:`RuntimeError` instead of nesting loops.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any, NoReturn, Protocol

from pydantic import ValidationError

from ddi_ai.agents.research_models import TopicMap
from ddi_ai.config.schema import AppConfig
from ddi_ai.curriculum.engine import CurriculumConstraints, CurriculumEngine, CurriculumError
from ddi_ai.llm.errors import LLMAccountError
from ddi_ai.models.course import Course
from ddi_ai.models.run import RunPhase
from ddi_ai.orchestrator.agent import (
    DEFAULT_HANDLERS,
    PhaseContext,
    PhaseHandler,
    deliver_placeholder,
    execute_placeholder,
    spec_placeholder,
)
from ddi_ai.orchestrator.stages import LessonStageRunner, StagePhaseError, live_stage_factories, run_lesson_filter
from ddi_ai.spec.documents import write_spec
from ddi_ai.storage.files import FileStorage, get_storage

logger = logging.getLogger("ddi_ai.orchestrator")

DEFAULT_MAX_PAGES = 8
MAX_LOGGED_TITLE = 80
_CENT = Decimal("0.0001")


class ResearcherLike(Protocol):
    async def research(self, program_name: str, *, level: str | None = None, language: str = "en") -> Any: ...


ResearcherFactory = Callable[[PhaseContext], ResearcherLike]


class CostCapExceededError(RuntimeError):
    """The run spent more than its ``cost_cap_usd``."""


def _money(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(_CENT)


def _truncate(text: str, limit: int = MAX_LOGGED_TITLE) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _spent_by(researcher: Any) -> Decimal | None:
    """LLM spend recorded on the researcher's client, if it has one."""
    cost = getattr(getattr(getattr(researcher, "llm", None), "usage", None), "cost_usd", None)
    return None if cost is None else Decimal(str(cost))


def _add_cost(ctx: PhaseContext, amount: Decimal) -> None:
    run = ctx.run
    run.cost_usd = _money(run.cost_usd + max(amount, Decimal(0)))
    if run.cost_cap_usd is not None and run.cost_usd > run.cost_cap_usd:
        raise CostCapExceededError(
            f"run cost ${run.cost_usd:.4f} exceeds the cost cap of ${run.cost_cap_usd:.4f}"
        )


def _meter_step(ctx: PhaseContext, estimate_usd: Any) -> None:
    """Program_Builder runs: may the next billable step (``estimate_usd``) run? Raises a BillingHalt if not."""
    meter = getattr(ctx, "meter", None)
    if meter is not None:
        meter.before_step(ctx.run.id, estimate_usd)


def _meter_record(ctx: PhaseContext, usd: Any) -> None:
    """Program_Builder runs: record a finished billable step's actual cost."""
    meter = getattr(ctx, "meter", None)
    if meter is not None:
        meter.record(ctx.run.id, usd)


def _resynthesis_plan(
    storage: FileStorage, slug: str, lesson_id: str, producer: Any, price: Any, spent_usd: Any, cap_usd: Any
) -> Any:
    """:func:`ddi_ai.cache.reuse.plan_resynthesis` for a lesson with saved narration (Req 1.7, bugfix 2.19).

    ``None`` without a Pace_Profile or a readable saved timing file (first narration).
    Raises :class:`~ddi_ai.cache.reuse.CreditCapExceeded` when re-synthesising the
    sections whose pacing inputs changed would pass the run's cost cap; nothing is
    synthesised then and the existing audio stays as it is.
    """
    import json

    from ddi_ai.agents.voice_producer import narration_keys
    from ddi_ai.cache.reuse import narrated_sections, plan_resynthesis

    pace = getattr(producer, "pace", None)
    if pace is None:
        return None
    _, timing_key = narration_keys(slug, lesson_id)
    try:
        if not storage.exists(timing_key):
            return None
        timing = json.loads(storage.read_bytes(timing_key))
    except (OSError, ValueError):
        return None
    if not isinstance(timing, dict):
        return None
    return plan_resynthesis(
        narrated_sections(timing), pace, usd_per_1k_chars=price, spent_usd=spent_usd, cap_usd=cap_usd
    )


def _require_no_running_loop(name: str) -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise RuntimeError(f"{name} is synchronous and cannot run inside a running event loop")


class ResearchUnderstandHandler:
    """UNDERSTAND phase: research the program and store the topic map.

    ``researcher_factory(ctx)`` is called on every invocation and returns an
    object with an async ``research(program, level=, language=)`` method that
    returns a ``ResearchResult``. Tests pass fakes; :func:`live_researcher_factory`
    builds the real Researcher.
    """

    def __init__(self, researcher_factory: ResearcherFactory) -> None:
        self.researcher_factory = researcher_factory

    def __call__(self, ctx: PhaseContext) -> None:
        _require_no_running_loop("ResearchUnderstandHandler")

        run = ctx.run
        level = run.params.get("level")
        language = run.params.get("language") or "en"
        researcher = self.researcher_factory(ctx)
        run.log("research started", level_param=level, language=language)
        try:
            result = asyncio.run(self._research(researcher, run.program_name, level, language))
        except Exception:
            # Record what was spent before failing so the CLI can report it.
            spent = _spent_by(researcher)
            if spent:
                try:
                    _add_cost(ctx, spent)
                except CostCapExceededError:
                    pass  # the original error is the one to report
            raise
        self._store(ctx, result)

    @staticmethod
    async def _research(researcher: Any, program: str, level: Any, language: str) -> Any:
        try:
            return await researcher.research(program, level=level, language=language)
        finally:
            web = getattr(researcher, "web", None)
            closer = getattr(web, "aclose", None)
            if callable(closer):
                await closer()

    def _store(self, ctx: PhaseContext, result: Any) -> None:
        run = ctx.run
        tm = result.topic_map
        cost = _money(result.cost_usd)
        sources = [
            {"id": s.id, "title": s.citation.title, "url": s.citation.url} for s in tm.sources
        ]
        out_of_scope = [c for c in tm.concepts if c.out_of_scope]
        ctx.state["understand"] = {
            "placeholder": False,
            "program_name": run.program_name,
            "resolved_name": tm.resolved_name,
            "domain": tm.domain,
            "topic_map": tm.to_dict(),
            "artifacts": [str(a) for a in result.artifacts],
            "fixes": [str(f) for f in result.fixes],
            "sources": sources,
            "out_of_scope": [c.id for c in out_of_scope],
            "cost_usd": str(cost),
            "tokens": int(result.tokens),
        }

        run.log(f"research found {len(sources)} sources", source_count=len(sources))
        for s in sources:
            title = _truncate(s["title"]) or "(untitled)"
            run.log(f"source {s['id']}: {title} <{s['url']}>", source_id=s["id"], title=title, url=s["url"])
        run.log(
            f"topic map: {len(tm.concepts)} concepts in {len(tm.categories)} categories",
            concept_count=len(tm.concepts),
            category_count=len(tm.categories),
            categories=list(tm.categories),
        )
        if out_of_scope:
            listed = ", ".join(f"{c.name} -> {c.suggested_home or '?'}" for c in out_of_scope)
            run.log(
                f"out-of-scope concepts: {listed}",
                level="WARNING",
                out_of_scope=[
                    {"id": c.id, "name": c.name, "suggested_home": c.suggested_home} for c in out_of_scope
                ],
            )
        run.log(f"topic map repairs applied: {len(result.fixes)}", fix_count=len(result.fixes))
        run.log(f"research cost ${cost:.4f} ({int(result.tokens)} tokens)", cost_usd=str(cost), tokens=int(result.tokens))
        logger.info(
            "[run %s] research done: %s (%s), %d concepts, %d sources, %d out of scope, $%.4f",
            str(run.id)[:8], tm.resolved_name, tm.domain, len(tm.concepts), len(sources),
            len(out_of_scope), cost,
        )
        _add_cost(ctx, cost)


def live_researcher_factory(config: AppConfig, *, max_pages: int = DEFAULT_MAX_PAGES) -> ResearcherFactory:
    """Factory building the real Researcher on each call (imports are lazy).

    The LLM tracker's ceiling is ``budget.per_run_ceiling_usd`` minus what the
    run has already spent, so a re-run of UNDERSTAND cannot exceed the budget.
    """

    def factory(ctx: PhaseContext) -> ResearcherLike:
        from ddi_ai.agents.researcher import Researcher, _make_web_tool
        from ddi_ai.llm.client import LLMClient

        tracker = _remaining_budget_tracker(config, ctx, "research")
        storage = get_storage()
        llm = LLMClient(config, tracker=tracker)
        return Researcher(llm, _make_web_tool(storage), storage, max_pages=max_pages)

    return factory


def _remaining_budget_tracker(config: AppConfig, ctx: PhaseContext, purpose: str) -> Any:
    """Usage tracker whose ceiling is the per-run ceiling minus what the run already spent.

    For a metered Program_Builder run (``ctx.meter`` set, paid-access task 10.7) the
    tracker also asks the meter before each LLM call and records each call's cost.
    """
    from ddi_ai.llm.usage import UsageTracker

    tracker: UsageTracker
    meter = getattr(ctx, "meter", None)
    if meter is not None:
        from ddi_ai.billing.run_meter import MeteredUsageTracker

        metered = MeteredUsageTracker.from_config(config)
        metered.meter, metered.run_id = meter, ctx.run.id
        tracker = metered
    else:
        tracker = UsageTracker.from_config(config)
    if tracker.ceiling_usd is not None:
        remaining = tracker.ceiling_usd - Decimal(str(ctx.run.cost_usd))
        if remaining <= 0:
            raise CostCapExceededError(
                f"run already spent ${ctx.run.cost_usd:.4f}; "
                f"the per-run ceiling of ${tracker.ceiling_usd:.2f} leaves nothing for {purpose}"
            )
        tracker.ceiling_usd = remaining
    return tracker


# ------------------------------------------------------------------- SPEC


class ArchitectLike(Protocol):
    async def design(
        self, topic_map: TopicMap, constraints: CurriculumConstraints | None = None, *, research_more: Any = None
    ) -> Any: ...


ArchitectFactory = Callable[[PhaseContext], ArchitectLike]
StorageFactory = Callable[[], FileStorage]
_LEVELS = ("beginner", "intermediate", "advanced")


class SpecPhaseError(RuntimeError):
    """The SPEC phase could not plan a curriculum from the topic map."""


class CurriculumSpecHandler:
    """SPEC phase: plan the curriculum and write the course spec documents.

    * Needs ``state["understand"]`` with a real topic map. After placeholder
      research it falls back to :func:`spec_placeholder` so free runs keep working.
    * ``architect_factory(ctx)`` returns an object with an async
      ``design(topic_map, constraints)`` returning an ``ArchitectResult``;
      without it the deterministic :class:`CurriculumEngine` plans alone.
    * Documents go to ``courses/<slug>/spec/`` in ``storage_factory()``.
    * Architect spend is added to ``run.cost_usd`` with the cost-cap check.
    """

    def __init__(
        self,
        architect_factory: ArchitectFactory | None = None,
        *,
        storage_factory: StorageFactory = get_storage,
        hours: float | None = None,
    ) -> None:
        self.architect_factory = architect_factory
        self.storage_factory = storage_factory
        self.hours = hours

    def __call__(self, ctx: PhaseContext) -> None:
        understand = ctx.state.get("understand") or {}
        raw_map = understand.get("topic_map") or {}
        if understand.get("placeholder") is not False or not raw_map:
            ctx.run.log("no researched topic map; spec falls back to the placeholder outline")
            spec_placeholder(ctx)
            return

        run = ctx.run
        topic_map = TopicMap.from_dict(raw_map)
        level = run.params.get("level")
        constraints = CurriculumConstraints(
            level=level if level in _LEVELS else None,
            target_total_hours=self.hours,
        )
        run.log(
            "curriculum design started",
            architect=self.architect_factory is not None,
            target_hours=self.hours,
        )

        architect_result: Any = None
        cost = Decimal(0)
        if self.architect_factory is None:
            try:
                plan = CurriculumEngine().generate_curriculum(topic_map, constraints)
            except CurriculumError as exc:
                raise SpecPhaseError(
                    f"cannot plan a curriculum for {topic_map.resolved_name!r}: {exc}"
                ) from exc
        else:
            _require_no_running_loop("CurriculumSpecHandler")
            from ddi_ai.agents.curriculum_architect import ArchitectError

            architect = self.architect_factory(ctx)
            try:
                architect_result = asyncio.run(architect.design(topic_map, constraints))
            except ArchitectError as exc:
                self._record_partial_spend(ctx, architect)
                raise SpecPhaseError(f"curriculum design failed: {exc}") from exc
            except Exception:
                self._record_partial_spend(ctx, architect)
                raise
            plan = architect_result.plan
            cost = _money(getattr(architect_result, "cost_usd", 0) or 0)

        course = self._with_language(ctx, plan.course, run.params.get("language") or "en")
        storage = self.storage_factory()
        keys = write_spec(storage, course, topic_map, plan, architect=architect_result)
        self._store(ctx, course, plan, keys, architect_result, cost)
        _add_cost(ctx, cost)

    @staticmethod
    def _record_partial_spend(ctx: PhaseContext, architect: Any) -> None:
        spent = _spent_by(architect)
        if spent:
            try:
                _add_cost(ctx, spent)
            except CostCapExceededError:
                pass  # the original error is the one to report

    @staticmethod
    def _with_language(ctx: PhaseContext, course: Course, language: str) -> Course:
        if course.language == language:
            return course
        try:
            return Course.model_validate({**course.model_dump(), "language": language})
        except ValidationError:
            ctx.run.log(
                f"language {language!r} is not a valid course language; keeping {course.language!r}",
                level="WARNING",
            )
            return course

    @staticmethod
    def _store(
        ctx: PhaseContext,
        course: Course,
        plan: Any,
        keys: list[str],
        architect_result: Any,
        cost: Decimal,
    ) -> None:
        run = ctx.run
        warnings = [str(w) for w in getattr(architect_result, "warnings", None) or []]
        changes = [str(c) for c in getattr(architect_result, "changes", None) or []]
        gaps = [
            {
                "name": str(getattr(g, "name", g)),
                "why": str(getattr(g, "why", "") or ""),
                "season": getattr(g, "season", None),
            }
            for g in getattr(architect_result, "gaps", None) or []
        ]
        seasons = [
            {"number": s.number, "title": s.title, "lessons": [x.id for x in s.lessons]}
            for s in course.seasons
        ]
        ctx.state["spec"] = {
            "placeholder": False,
            "course_slug": course.slug,
            "outline": {
                "seasons": seasons,
                "capstone": {"number": course.capstone.season_number, "title": course.capstone.title},
            },
            "lesson_count": len(course.lessons),
            "total_minutes": course.total_minutes,
            "documents": list(keys),
            "warnings": warnings,
            "changes": changes,
            "gaps": gaps,
            "notes": [str(n) for n in plan.notes],
            "excluded": [e.id for e in plan.excluded],
            "cost_usd": str(cost),
        }

        for s in course.seasons:
            run.log(
                f"season {s.number}: {_truncate(s.title)} ({len(s.lessons)} lessons, {s.duration_minutes} min)",
                season=s.number,
                lesson_count=len(s.lessons),
                minutes=s.duration_minutes,
            )
        run.log(
            f"season {course.capstone.season_number}: {_truncate(course.capstone.title)} (capstone)",
            season=course.capstone.season_number,
        )
        run.log(
            f"curriculum: {len(course.seasons)} seasons + capstone, {len(course.lessons)} lessons, "
            f"{course.total_minutes} min",
            lesson_count=len(course.lessons),
            total_minutes=course.total_minutes,
        )
        for w in warnings:
            run.log(f"architect warning: {w}", level="WARNING")
        run.log(f"spec documents: {', '.join(keys)}", documents=list(keys))
        if architect_result is not None:
            run.log(f"curriculum design cost ${cost:.4f}", cost_usd=str(cost))
        logger.info(
            "[run %s] spec written: %s, %d seasons, %d lessons, %d min -> %s",
            str(run.id)[:8], course.slug, len(course.seasons), len(course.lessons),
            course.total_minutes, ", ".join(keys),
        )


def live_architect_factory(config: AppConfig) -> ArchitectFactory:
    """Factory building the real Curriculum Architect (budget = what the run has left)."""

    def factory(ctx: PhaseContext) -> ArchitectLike:
        from ddi_ai.agents.curriculum_architect import CurriculumArchitect
        from ddi_ai.llm.client import LLMClient

        tracker = _remaining_budget_tracker(config, ctx, "curriculum design")
        return CurriculumArchitect(LLMClient(config, tracker=tracker))

    return factory


# ---------------------------------------------------------------- EXECUTE

# (executor, notes): an object with ``name`` and ``execute(payloads) -> results``
# (see ddi_ai.workers.scripts.ScriptExecutor) plus log notes such as a fallback reason.
ExecutorFactory = Callable[[PhaseContext], tuple[Any, list[str]]]


class ScriptPhaseError(RuntimeError):
    """Some lesson scripts could not be generated (after retries) or were skipped."""


def script_task_id(lesson_id: str) -> str:
    """``s01e03`` -> ``S01.L03.script`` (the task id used in the course tasks.md)."""
    return f"S{lesson_id[1:3]}.L{lesson_id[4:6]}.script"


class ScriptHandler:
    """EXECUTE phase, part 1 (tasks 9.2 / 9.3): one lesson script per lesson, in parallel.

    * Needs the SPEC phase's ``courses/<slug>/spec/course.json`` and the
      researched topic map; after placeholder phases it falls back to
      :func:`execute_placeholder`.
    * ``executor_factory(ctx)`` returns ``(executor, notes)``: Celery or the
      local asyncio executor (:func:`ddi_ai.workers.scripts.select_executor`).
    * The :class:`~ddi_ai.workers.scripts.ScriptDispatcher` sends batches of
      ``scripts.concurrency`` (default ``orchestrator.parallel_tasks``) lessons,
      retries failures ``scripts.max_retries`` times and gives each batch at
      most what is left of the run's cost cap.
    * Scripts are saved as they arrive at ``courses/<slug>/scripts/<lesson_id>.md|.json``.
      With ``skip_existing`` a lesson whose saved script has the same lesson
      fingerprint is reused, so a resumed run only writes what is missing.
    * Failed or skipped lessons raise :class:`ScriptPhaseError` after the state
      and the spend are recorded (the run fails and can be resumed).
    """

    def __init__(
        self,
        executor_factory: ExecutorFactory,
        *,
        storage_factory: StorageFactory = get_storage,
        skip_existing: bool = True,
        lesson_ids: list[str] | None = None,
    ) -> None:
        self.executor_factory = executor_factory
        self.storage_factory = storage_factory
        self.skip_existing = skip_existing
        self.lesson_ids = lesson_ids

    def __call__(self, ctx: PhaseContext) -> None:
        spec = ctx.state.get("spec") or {}
        understand = ctx.state.get("understand") or {}
        if (
            spec.get("placeholder") is not False
            or understand.get("placeholder") is not False
            or not understand.get("topic_map")
        ):
            ctx.run.log("no planned course; execute falls back to the placeholder")
            execute_placeholder(ctx)
            return
        _require_no_running_loop("ScriptHandler")

        from ddi_ai.spec.documents import spec_prefix
        from ddi_ai.workers.scripts import DispatchReport, ScriptDispatcher, build_payloads, concurrency_for

        run = ctx.run
        storage = self.storage_factory()
        slug = spec["course_slug"]
        course = Course.from_json(storage.read_bytes(f"{spec_prefix(slug)}/course.json"))
        topic_map = TopicMap.from_dict(understand["topic_map"])
        selected = self.lesson_ids if self.lesson_ids is not None else run_lesson_filter(ctx)
        lessons = [x.id for x in course.lessons if selected is None or x.id in selected]
        # Narrate-over-demo target: run param demo_emphasis (none: demo_heavy), demo_heavy being
        # video.demo_ratio_target. Validated before any script is written (Req 30.11): an invalid
        # demo_emphasis, demo_ratio_target or demo_step_timeout_s raises DemoEmphasisError here.
        from ddi_ai.visuals.demo_share import validate_demo_settings

        params = run.params if isinstance(run.params, dict) else {}
        demo_target = validate_demo_settings(params.get("demo_emphasis"), ctx.config.video)
        # force_scripts: rewrite technical scripts not yet written under this demo policy
        # (even when the fingerprint matches); ones already rewritten are kept (no double spend).
        force_scripts = bool(params.get("force_scripts")) or bool(ctx.config.scripts.force_scripts)
        reused = [
            lid for lid in lessons
            if self.skip_existing and _script_is_current(storage, course, topic_map, lid)
            and not (force_scripts and _demo_policy_stale(storage, slug, lid, demo_target))
        ]  # fmt: skip
        todo = [lid for lid in lessons if lid not in reused]
        if force_scripts:
            run.log(f"force_scripts: {len(todo)} script(s) to (re)write for demo target {demo_target:.0%}")

        remaining: Decimal | None = None
        if run.cost_cap_usd is not None:
            remaining = run.cost_cap_usd - run.cost_usd
            if todo and remaining <= 0:
                raise CostCapExceededError(
                    f"run already spent ${run.cost_usd:.4f} of its ${run.cost_cap_usd:.4f} cap; "
                    "nothing is left for lesson scripts"
                )

        executor, notes = self.executor_factory(ctx)
        for note in notes:
            run.log(note, level="WARNING")
        batch = concurrency_for(ctx.config)
        run.log(
            f"script generation started: {len(todo)} lesson(s), {len(reused)} reused, "
            f"executor {executor.name}, {batch} in parallel",
            lesson_count=len(todo),
            reused=reused,
            executor=executor.name,
        )

        saved: dict[str, dict[str, str]] = {}
        warnings: dict[str, list[str]] = {}

        def on_result(result: dict[str, Any]) -> None:
            from ddi_ai.agents.scriptwriter import save_script_files

            lesson_id = result["lesson_id"]
            md_key, json_key = save_script_files(storage, slug, lesson_id, result["markdown"], result["script"])
            saved[lesson_id] = {"markdown": md_key, "json": json_key}
            if result.get("warnings"):
                warnings[lesson_id] = [str(w) for w in result["warnings"]]
            seconds = float((result.get("script") or {}).get("estimated_seconds") or 0)
            run.log(
                f"script {lesson_id} written ({len((result.get('script') or {}).get('sections') or [])} shots, "
                f"~{seconds / 60:.1f} min, attempt {result.get('attempt', 1)})",
                lesson_id=lesson_id,
                keys=[md_key, json_key],
                cost_usd=str(result.get("cost_usd") or "0"),
            )

        payloads = build_payloads(
            course, topic_map, lesson_ids=todo, profile=ctx.config.profile, settings=ctx.config.scripts
        )
        for payload in payloads:
            payload["demo_ratio_target"] = demo_target
        if payloads:
            # Program_Builder: the batch may spend up to what is left of the run's cap.
            _meter_step(ctx, remaining if remaining is not None else Decimal(0))
            dispatcher = ScriptDispatcher(
                executor,
                batch_size=batch,
                max_retries=ctx.config.scripts.max_retries,
                budget_usd=remaining,
                on_result=on_result,
            )
            report = dispatcher.dispatch(payloads)
            _meter_record(ctx, report.cost_usd)
        else:
            report = DispatchReport(executor=executor.name)

        for lid in reused:
            md_key, json_key = _script_keys(slug, lid)
            saved[lid] = {"markdown": md_key, "json": json_key}
        cost = _money(report.cost_usd)
        done = [lid for lid in lessons if lid in saved]
        ctx.state["execute"] = {
            "placeholder": False,
            "course_slug": slug,
            "executor": report.executor,
            "executor_notes": list(notes),
            "tasks": [script_task_id(lid) for lid in lessons],
            "completed_task_ids": [script_task_id(lid) for lid in done],
            "scripts": {lid: saved[lid] for lid in done},
            "reused": reused,
            "failed": dict(report.failed),
            "skipped": list(report.skipped),
            "attempts": dict(report.attempts),
            "warnings": warnings,
            "budget_exhausted": report.budget_exhausted,
            "cost_usd": str(cost),
            "tokens": report.tokens,
            "elapsed_seconds": report.elapsed_seconds,
        }
        for lid, error in report.failed.items():
            run.log(f"script {lid} failed: {error}", level="ERROR", lesson_id=lid)
        if report.skipped:
            run.log(
                f"scripts skipped (budget exhausted): {', '.join(report.skipped)}",
                level="WARNING",
                skipped=list(report.skipped),
            )
        run.log(
            f"scripts: {len(done)}/{len(lessons)} done in {report.elapsed_seconds:.1f}s, cost ${cost:.4f}",
            done=len(done),
            total=len(lessons),
            cost_usd=str(cost),
        )
        logger.info(
            "[run %s] scripts %d/%d (%s executor), %d failed, %d skipped, $%.4f",
            str(run.id)[:8], len(done), len(lessons), report.executor, len(report.failed),
            len(report.skipped), cost,
        )
        _add_cost(ctx, cost)
        report.raise_for_account_error()  # no credit / bad key: fail the run with that message
        if report.failed or report.skipped:
            missing = [*report.failed, *report.skipped]
            raise ScriptPhaseError(
                f"{len(missing)} lesson script(s) not generated: {', '.join(missing)}; "
                "resume the run to retry only the missing ones"
            )


def _script_keys(slug: str, lesson_id: str) -> tuple[str, str]:
    from ddi_ai.agents.scriptwriter import script_keys

    return script_keys(slug, lesson_id)


def _script_is_current(storage: FileStorage, course: Course, topic_map: TopicMap, lesson_id: str) -> bool:
    """A saved script exists for this exact lesson (same fingerprint)."""
    import json

    from ddi_ai.agents.scriptwriter import lesson_fingerprint

    md_key, json_key = _script_keys(course.slug, lesson_id)
    if not (storage.exists(md_key) and storage.exists(json_key)):
        return False
    try:
        doc = json.loads(storage.read_bytes(json_key))
    except ValueError:
        return False
    lesson = course.lesson(lesson_id)
    if lesson is None or not isinstance(doc, dict):
        return False
    version = str(doc.get("prompt_version") or "v1")
    return doc.get("lesson_fingerprint") == lesson_fingerprint(course, lesson, topic_map, version)


def _demo_policy_stale(storage: FileStorage, slug: str, lesson_id: str, target: float) -> bool:
    """A saved technical script written under another narrate-over-demo policy (force_scripts)."""
    import json

    from ddi_ai.agents.scriptwriter import demo_policy

    try:
        doc = json.loads(storage.read_bytes(_script_keys(slug, lesson_id)[1]))
    except (OSError, ValueError):
        return True
    if not isinstance(doc, dict) or not doc.get("technical") or doc.get("physical_skill"):
        return False  # non-technical lessons keep slides / illustrations: nothing to rewrite
    return str(doc.get("demo_policy") or "") != demo_policy(target)


def live_script_executor_factory(config: AppConfig) -> ExecutorFactory:
    """Celery or local executor per ``scripts.executor`` (Celery falls back to local if unreachable)."""

    def factory(ctx: PhaseContext) -> tuple[Any, list[str]]:
        from ddi_ai.workers.scripts import select_executor

        return select_executor(config)

    return factory


# ------------------------------------------------------------------ narration

ProfileLoader = Callable[[str], Awaitable[Any]]  # profile id -> VoiceProfile | None
VoiceProviderFactory = Callable[[PhaseContext], Any]  # -> VoiceProvider


class VoicePhaseError(RuntimeError):
    """Narration could not be produced: a named voice is unusable, or lessons failed.

    Raised before the videos stage, so no lesson is rendered (or published) silently.
    """


def voice_fix_hint(profile_id: str) -> str:
    """How to fix an unusable voice profile (appended to the narration refusal message)."""
    return f"verify the voice at /profiles/{profile_id}/verify or run with --voice-profile stock"


def is_fake_voice(profile: Any, provider: Any) -> bool:
    """True when narration in ``profile`` would come from the offline ``fake`` provider (a test tone).

    Fake clones are stored with ``provider="other"`` and a ``fake-`` provider voice id;
    the provider in use is the fake one under the ``dev`` profile (``voice.engine_provider: fake``).
    """
    from ddi_ai.voice_engine.providers.fake import FakeVoiceProvider

    return (
        isinstance(provider, FakeVoiceProvider)
        or str(getattr(provider, "name", "") or "").lower() == "fake"
        or str(getattr(profile, "provider", "") or "").lower() == "fake"
        or str(getattr(profile, "provider_voice_id", "") or "").startswith("fake-")
    )


def elevenlabs_credit_check(ctx: PhaseContext, provider: Any, used: dict[str, int]) -> Callable[[int], None] | None:
    """``credit_check`` for :meth:`VoiceProducer.produce`: refuse synthesis past ``voice.elevenlabs.credit_cap``.

    ElevenLabs bills one credit per character. ``used["credits"]`` holds the credits
    this narration run already spent. None (no check) for other providers or no cap.
    """
    from ddi_ai.cache.reuse import ElevenLabsCreditCapExceeded

    cap = ctx.config.voice.elevenlabs.credit_cap
    if cap is None or str(getattr(provider, "name", "")) != "elevenlabs":
        return None

    def check(characters: int) -> None:
        if used["credits"] + characters > cap:
            raise ElevenLabsCreditCapExceeded(
                credits_needed=characters, credits_used=used["credits"], credit_cap=cap
            )

    return check


def narration_task_id(lesson_id: str) -> str:
    """``s01e03`` -> ``S01.L03.narration``."""
    return f"S{lesson_id[1:3]}.L{lesson_id[4:6]}.narration"


async def sql_profile_loader(profile_id: str) -> Any:
    """Load a voice profile from Postgres (``None`` for an unknown or malformed id)."""
    from uuid import UUID

    from ddi_ai.storage.voice_stores import SqlVoiceProfileStore

    try:
        pid = UUID(str(profile_id))
    except ValueError:
        return None
    return await SqlVoiceProfileStore().get(pid)


class ConfigVoiceProviderFactory:
    """Voice-profile narration provider from the config.

    Called with a context only: the ``voice.engine`` provider. :meth:`for_profile`
    picks it by the profile instead (:func:`~ddi_ai.voice_engine.providers.registry.narration_provider_name`):
    a profile linked to an ElevenLabs voice narrates through ElevenLabs even when
    ``voice.engine_provider`` is ``fake`` (dev).
    """

    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def __call__(self, ctx: PhaseContext) -> Any:
        from ddi_ai.voice_engine.providers.registry import provider_from_config

        return provider_from_config(self.config)

    def for_profile(self, ctx: PhaseContext, profile: Any) -> Any:
        from ddi_ai.voice_engine.providers.registry import narration_provider_from_config

        return narration_provider_from_config(self.config, profile)


def config_voice_provider_factory(config: AppConfig) -> VoiceProviderFactory:
    return ConfigVoiceProviderFactory(config)


def build_profile_provider(factory: VoiceProviderFactory, ctx: PhaseContext, profile: Any) -> Any:
    """``factory.for_profile(ctx, profile)`` when the factory chooses by profile, else ``factory(ctx)``."""
    for_profile = getattr(factory, "for_profile", None)
    if callable(for_profile):
        return for_profile(ctx, profile)
    return factory(ctx)


def config_stock_voice_provider_factory(config: AppConfig) -> VoiceProviderFactory:
    """Provider for stock narration (``voice.stock_voice.provider``; fake when ``voice.engine`` is fake)."""

    def factory(ctx: PhaseContext) -> Any:
        from ddi_ai.voice_engine.providers.registry import stock_provider_from_config

        return stock_provider_from_config(config)

    return factory


class VoiceHandler:
    """EXECUTE phase, part 2 (task 13.3): narrate every scripted lesson in the run's voice.

    * Runs after :class:`ScriptHandler` (see :class:`ExecuteHandler`) and reads
      ``state["execute"]["scripts"]``.
    * The voice profile id comes from the run request (``run.params["voice_profile_id"]``,
      CLI ``--voice-profile``). When the profile cannot be used (unknown, not
      active, consent not covering narration for this course, provider
      unavailable, or the offline ``fake`` provider outside the ``test`` profile)
      the phase raises :class:`VoicePhaseError` naming the reason and the fix,
      before the videos stage, so no lesson is rendered silently (bugfix 2.20,
      2.21). It is never replaced by the stock voice: that voice was asked for
      explicitly. Consent is never bypassed: an unusable consent always means no
      synthesis.
    * Without a profile id the configured **stock voice** (``voice.stock_voice``,
      a premade provider voice, nobody's cloned likeness, so no consent) narrates
      when enabled; otherwise narration is skipped with a warning (the phase
      fails instead with ``voice.required: true``).
    * A lesson whose saved narration has the same fingerprint (script
      narration + voice + provider + pronunciations + chunking) is reused.
    * Progress is logged per lesson; ``state["execute"]["narration"]`` records
      outputs, the voice (``{"kind": "stock" | "profile", ...}``), reused / failed
      lessons, characters and cost. Provider spend is priced with
      ``voice.stock_voice.usd_per_1k_chars`` and counted against the run's cost
      cap. Failed lessons raise :class:`VoicePhaseError` after the state is recorded.
    """

    def __init__(
        self,
        provider_factory: VoiceProviderFactory,
        *,
        stock_provider_factory: VoiceProviderFactory | None = None,
        profile_loader: ProfileLoader = sql_profile_loader,
        storage_factory: StorageFactory = get_storage,
        skip_existing: bool = True,
        lesson_ids: list[str] | None = None,
    ) -> None:
        self.provider_factory = provider_factory
        # None: stock narration uses the same provider as cloned voices.
        self.stock_provider_factory = stock_provider_factory or provider_factory
        self.profile_loader = profile_loader
        self.storage_factory = storage_factory
        self.skip_existing = skip_existing
        self.lesson_ids = lesson_ids

    def _skip(self, ctx: PhaseContext, execute: dict[str, Any], reason: str, **extra: Any) -> None:
        if ctx.config.voice.required:
            raise VoicePhaseError(f"{reason} (voice.required is true)")
        ctx.run.log(f"narration skipped: {reason}", level="WARNING")
        execute["narration"] = {"skipped": True, "reason": reason, **extra}

    @staticmethod
    def _refuse(ctx: PhaseContext, reason: str, **extra: Any) -> NoReturn:
        """A named voice profile cannot narrate: stop before any lesson video (bugfix 2.21).

        Nothing is synthesised and existing narration and videos are left as they are.
        """
        ctx.run.log(f"narration refused: {reason}", level="ERROR", **extra)
        raise VoicePhaseError(f"{reason}; no lesson video was rendered")

    def __call__(self, ctx: PhaseContext) -> None:
        execute = ctx.state.get("execute")
        if not isinstance(execute, dict) or execute.get("placeholder") is not False:
            ctx.run.log("no lesson scripts; narration not run")
            return
        profile_id = ctx.run.params.get("voice_profile_id")
        if not profile_id:
            if not ctx.config.voice.stock_voice.enabled:
                self._skip(
                    ctx,
                    execute,
                    "the run request has no voice_profile_id and voice.stock_voice.enabled is false; "
                    "enroll a voice and pass --voice-profile, or enable the stock voice",
                )
                return
            _require_no_running_loop("VoiceHandler")
            asyncio.run(self._narrate_stock(ctx, execute))
            return
        _require_no_running_loop("VoiceHandler")
        asyncio.run(self._narrate(ctx, execute, str(profile_id)))

    async def _narrate_stock(self, ctx: PhaseContext, execute: dict[str, Any]) -> None:
        """No voice profile: narrate with the configured premade stock voice (no consent needed)."""
        from ddi_ai.agents.voice_producer import VoiceProducer, resolve_stock_voice
        from ddi_ai.voice_engine.errors import VoiceEngineError

        try:
            provider = self.stock_provider_factory(ctx)
        except (VoiceEngineError, ValueError) as exc:  # e.g. ELEVENLABS_API_KEY not set
            self._skip(ctx, execute, f"stock voice unavailable: {exc}", voice={"kind": "stock"})
            return
        try:
            voice = resolve_stock_voice(ctx.config, provider)
            producer = VoiceProducer.from_config(ctx.config, provider, self.storage_factory())
            # One lookup: the provider must confirm the id is premade (a cloned id is refused).
            await producer.verify_stock(voice)
        except (VoiceEngineError, ValueError) as exc:
            await provider.aclose()
            self._skip(ctx, execute, f"stock voice unavailable: {exc}", voice={"kind": "stock"})
            return
        ctx.run.log(
            f"narrating with stock voice {voice.display_name} ({voice.provider}:{voice.voice_id}) "
            "(no voice profile given)",
            voice=voice.describe(),  # type: ignore[arg-type]
        )
        await self._run_lessons(ctx, execute, voice, provider, producer)

    async def _narrate(self, ctx: PhaseContext, execute: dict[str, Any], profile_id: str) -> None:
        from ddi_ai.agents.voice_producer import VoiceProducer, check_voice_ready
        from ddi_ai.voice_engine.errors import ConsentRequiredError, VoiceEngineError
        from ddi_ai.voice_engine.providers.fake import FakeVoiceProvider

        slug = execute["course_slug"]
        # A profile was asked for explicitly: if it cannot be used, the run stops here,
        # before the videos stage (bugfix 2.21). It never falls back to the stock voice
        # and never renders silent lessons.
        extra: dict[str, Any] = {"voice_profile_id": profile_id}
        try:
            profile = await self.profile_loader(profile_id)
        except Exception as exc:  # noqa: BLE001 - DB unreachable etc.: same rule as a missing profile
            self._refuse(
                ctx,
                f"voice profile {profile_id} could not be loaded ({type(exc).__name__}: {exc}); "
                "check the database, then resume the run, or run with --voice-profile stock",
                **extra,
            )
        if profile is None:
            self._refuse(ctx, f"voice profile {profile_id} not found; {voice_fix_hint(profile_id)}", **extra)
        try:
            check_voice_ready(profile, None, slug)
        except (ConsentRequiredError, VoiceEngineError) as exc:
            self._refuse(
                ctx,
                f"voice profile {profile_id} (status {profile.status}) cannot narrate {slug}: {exc}; "
                f"{voice_fix_hint(profile_id)}",
                **extra,
            )

        try:
            # Chosen by the profile: an ElevenLabs-linked profile uses ElevenLabs even under a fake engine.
            provider = build_profile_provider(self.provider_factory, ctx, profile)
        except (VoiceEngineError, ValueError) as exc:  # e.g. ELEVENLABS_API_KEY not set
            self._refuse(
                ctx,
                f"voice provider for voice profile {profile_id} unavailable: {exc}; "
                "configure the provider and resume the run, or run with --voice-profile stock",
                **extra,
            )
        if ctx.config.profile != "test" and is_fake_voice(profile, provider):
            # The fake provider renders a test tone, not the author's voice (bugfix 2.20).
            await provider.aclose()
            self._refuse(
                ctx,
                f"voice profile {profile_id} ('{profile.name}' v{getattr(profile, 'version', '?')}) is backed by "
                f"the offline fake voice provider (config profile '{ctx.config.profile}'), which renders a test "
                "tone, not a real voice; re-enrol with ElevenLabs/XTTS (voice.engine_provider) or run with "
                "--voice-profile stock",
                **extra,
            )
        if isinstance(provider, FakeVoiceProvider) and profile.provider_voice_id:
            # The fake provider keeps voices in memory only; a profile cloned by another
            # process (the API) is registered again so dev/test runs work offline.
            provider.voices.setdefault(profile.provider_voice_id, profile.name)
        producer = VoiceProducer.from_config(ctx.config, provider, self.storage_factory())
        await self._run_lessons(ctx, execute, profile, provider, producer)

    def _tts_price(self, ctx: PhaseContext, provider: Any) -> tuple[Decimal | None, bool, str]:
        """``(USD per 1k characters or None, cost_known, note)`` for ``provider``."""
        sv = ctx.config.voice.stock_voice
        if provider.name == "fake":
            return Decimal(0), True, "offline fake provider: no spend"
        if provider.name == "piper":
            return Decimal(0), True, "piper: free local TTS"
        if provider.name == sv.provider:
            if sv.usd_per_1k_chars is None:
                return None, False, (
                    f"no TTS price configured for {provider.name} (voice.stock_voice.usd_per_1k_chars); "
                    "narration cost recorded as $0"
                )
            return Decimal(str(sv.usd_per_1k_chars)), True, f"{provider.name} at ${sv.usd_per_1k_chars}/1k characters"
        return None, False, f"{provider.name} spend is not metered"

    async def _run_lessons(
        self, ctx: PhaseContext, execute: dict[str, Any], voice: Any, provider: Any, producer: Any
    ) -> None:
        """Narrate every scripted lesson in ``voice`` (a VoiceProfile or a StockVoice)."""
        from ddi_ai.agents.scriptwriter import LessonScriptDocument
        from ddi_ai.agents.voice_producer import (
            narration_is_current,
            narration_keys,
            voice_descriptor,
            write_narrator,
        )
        from ddi_ai.cache.reuse import CreditCapExceeded
        from ddi_ai.voice_engine.errors import VoiceEngineError

        run = ctx.run
        slug = execute["course_slug"]
        storage = producer.storage
        descriptor = voice_descriptor(voice)
        scripts: dict[str, dict[str, str]] = execute.get("scripts") or {}
        selected = self.lesson_ids if self.lesson_ids is not None else run_lesson_filter(ctx)
        lessons = [lid for lid in scripts if selected is None or lid in selected]
        price, cost_known, cost_note = self._tts_price(ctx, provider)
        if price is None and provider.name == ctx.config.voice.stock_voice.provider:
            run.log(cost_note, level="WARNING", provider=provider.name)  # once per narration run
        voice_name = (
            f"stock voice {descriptor['label']}" if descriptor["kind"] == "stock"
            else f"voice {voice.name!r} v{voice.version}"
        )
        run.log(
            f"narration started: {len(lessons)} lesson(s), {voice_name}, provider {provider.name}",
            voice_profile_id=descriptor.get("voice_profile_id"),
            voice=descriptor,
            provider=provider.name,
            lesson_count=len(lessons),
        )

        outputs: dict[str, dict[str, Any]] = {}
        reused: list[str] = []
        failed: dict[str, str] = {}
        warnings: dict[str, list[str]] = {}
        characters = 0
        audio_seconds = 0.0
        spent = Decimal(0)
        cap = run.cost_cap_usd
        # Bugfix 2.19: ElevenLabs credits used by this narration run, checked against
        # voice.elevenlabs.credit_cap before each lesson is sent (None: no cap, no check).
        credits = {"credits": 0}
        credit_check = elevenlabs_credit_check(ctx, provider, credits)
        produce_kwargs: dict[str, Any] = {"credit_check": credit_check} if credit_check is not None else {}
        try:
            for n, lid in enumerate(lessons, start=1):
                if cap is not None and price and run.cost_usd + spent >= cap:
                    # Paid per character: stop before spending past the run's cost cap.
                    for rest in lessons[n - 1:]:
                        failed[rest] = "not narrated: run cost cap reached"
                    run.log(
                        f"narration stopped: run cost cap ${cap} reached; {len(lessons) - n + 1} lesson(s) left",
                        level="ERROR",
                    )
                    break
                try:
                    document = LessonScriptDocument.from_json(storage.read_bytes(scripts[lid]["json"]))
                    fingerprint = producer.fingerprint(document, voice)
                    if self.skip_existing and narration_is_current(storage, slug, lid, fingerprint):
                        wav_key, timing_key = narration_keys(slug, lid)
                        outputs[lid] = {"wav": wav_key, "timing": timing_key, "reused": True}
                        reused.append(lid)
                        run.log(f"narration {lid} reused ({n}/{len(lessons)})", lesson_id=lid)
                        continue
                    # Req 1.7 / bugfix 2.19: which sections' pacing inputs changed, and the credit
                    # cap check on their re-synthesis before anything is sent to the engine.
                    resynthesis = _resynthesis_plan(storage, slug, lid, producer, price, run.cost_usd + spent, cap)
                    if resynthesis is not None and resynthesis.resynthesize:
                        run.log(
                            f"narration {lid}: pacing inputs changed in {len(resynthesis.resynthesize)} "
                            f"section(s); re-synthesising",
                            lesson_id=lid, sections=list(resynthesis.resynthesize),
                        )  # fmt: skip
                    if price:  # Program_Builder: check the reservation before paid synthesis
                        chars = sum(len(section.narration or "") for section in document.sections)
                        _meter_step(ctx, Decimal(chars) / 1000 * price)
                    result = await producer.produce(document, voice, **produce_kwargs)
                except CreditCapExceeded as exc:  # existing audio untouched; needs approval
                    failed[lid] = f"{type(exc).__name__}: {exc}"
                    run.log(f"narration {lid} not re-synthesised: {exc}", level="ERROR", lesson_id=lid)
                    continue
                except (VoiceEngineError, ValueError, KeyError, OSError) as exc:
                    failed[lid] = f"{type(exc).__name__}: {exc}"
                    run.log(f"narration {lid} failed: {failed[lid]}", level="ERROR", lesson_id=lid)
                    continue
                lesson_cost = (Decimal(result.characters) / 1000 * price) if price else Decimal(0)
                spent += lesson_cost
                if provider.name == "elevenlabs":
                    credits["credits"] += result.characters  # one credit per character
                _meter_record(ctx, lesson_cost)
                characters += result.characters
                audio_seconds += result.duration_seconds
                outputs[lid] = {
                    "wav": result.wav_key,
                    "timing": result.timing_key,
                    "duration_seconds": result.duration_seconds,
                    "chunks": result.chunk_count,
                    "characters": result.characters,
                    "cost_usd": str(_money(lesson_cost)),
                    "reused": False,
                }
                if result.warnings:
                    warnings[lid] = list(result.warnings)
                run.log(
                    f"narration {lid} synthesized ({n}/{len(lessons)}): {result.chunk_count} chunks, "
                    f"{result.duration_seconds:.1f}s",
                    lesson_id=lid,
                    keys=[result.wav_key, result.timing_key],
                )
        except LLMAccountError:
            # Billing pause/stop (or an account error) mid-narration: keep the spend on the run.
            if spent:
                try:
                    _add_cost(ctx, _money(spent))
                except CostCapExceededError:
                    pass  # the original error is the one to report
            raise
        finally:
            await provider.aclose()

        if outputs:
            write_narrator(storage, slug, voice)
        cost = _money(spent)
        execute["tasks"] = list(
            dict.fromkeys([*execute.get("tasks", []), *(narration_task_id(lid) for lid in lessons)])
        )
        execute["completed_task_ids"] = list(
            dict.fromkeys(
                [
                    *execute.get("completed_task_ids", []),
                    *(narration_task_id(lid) for lid in lessons if lid in outputs),
                ]
            )
        )
        execute["narration"] = {
            "skipped": False,
            "voice_profile_id": descriptor.get("voice_profile_id"),
            "voice": descriptor,
            "provider": provider.name,
            "lessons": outputs,
            "reused": reused,
            "failed": failed,
            "warnings": warnings,
            "characters": characters,
            "audio_seconds": round(audio_seconds, 3),
            "cost_usd": str(cost),
            "cost_known": cost_known,
            "usd_per_1k_chars": None if price is None else str(price),
            "cost_note": cost_note,
        }
        if provider.name == "elevenlabs":  # bugfix 2.19: actual credit usage against the cap
            execute["narration"]["elevenlabs_credits"] = {
                "used": credits["credits"],
                "cap": ctx.config.voice.elevenlabs.credit_cap,
            }
            run.log(
                f"ElevenLabs credits used: {credits['credits']}"
                + (f" of the {ctx.config.voice.elevenlabs.credit_cap} cap"
                   if ctx.config.voice.elevenlabs.credit_cap is not None else " (no credit cap)"),
                credits=credits["credits"],
            )
        run.log(
            f"narration: {len(outputs)}/{len(lessons)} done ({len(reused)} reused), {characters} characters",
            done=len(outputs),
            total=len(lessons),
            characters=characters,
        )
        _add_cost(ctx, cost)
        if failed:
            raise VoicePhaseError(
                f"{len(failed)} lesson narration(s) failed: {', '.join(failed)}; resume the run to retry them"
            )


class ExecuteHandler:
    """Runs EXECUTE sub-handlers in order (scripts, then narration)."""

    def __init__(self, *handlers: PhaseHandler) -> None:
        self.handlers = handlers

    def __call__(self, ctx: PhaseContext) -> None:
        for handler in self.handlers:
            handler(ctx)


# ------------------------------------------------------------------ VERIFY

# (ctx, storage) -> object with ``async run(slug) -> QAReport`` (ddi_ai.agents.qa_critic.QACritic).
CriticFactory = Callable[[PhaseContext, FileStorage], Any]
# (ctx, storage) -> object with ``async publish(slug, *, force_draft) -> PublishResult``.
PublisherFactory = Callable[[PhaseContext, FileStorage], Any]


def _planned_slug(ctx: PhaseContext) -> str | None:
    spec = ctx.state.get("spec") or {}
    return spec.get("course_slug") if spec.get("placeholder") is False else None


# ctx -> Scriptwriter-like object: ``async revise(document, findings, snippets, *, max_cost_usd)``
# and optionally ``async prepare(course, lesson_id, topic_map)`` (its ``.snippets`` feed the revision).
ReviserFactory = Callable[[PhaseContext], Any]
# (ctx, lesson ids) -> handler regenerating narration + video for those lessons only.
MediaFactory = Callable[[PhaseContext, list[str]], PhaseHandler]


def script_revision_key(slug: str, lesson_id: str, revision: int, ext: str = "json") -> str:
    """Previous version of a revised script. Kept outside ``scripts/`` so QA never loads it as a lesson."""
    return f"courses/{slug}/script_revisions/{lesson_id}.r{revision}.{ext}"


def _accuracy_findings(report: Any) -> list[Any]:
    gate = report.gate("accuracy") if hasattr(report, "gate") else None
    return list(gate.findings) if gate is not None else []


class VerifyHandler:
    """VERIFY phase (task 24.4): QA Critic over ``courses/<slug>/``.

    Records the gates and ``publish_allowed`` in ``state["verify"]``. A closed
    gate does not fail the run: review mode asks for approval next and DELIVER
    refuses to publish.

    Auto-revision (``qa.auto_revise``, needs ``reviser_factory``): after the
    first QA pass the shots flagged by the accuracy review are rewritten with
    :meth:`Scriptwriter.revise` (one call per lesson, within ``max_cost_usd``
    and what the run budget has left). Changed scripts are saved in place (the
    previous version under ``courses/<slug>/script_revisions/``), ``media_factory``
    re-narrates and re-renders only those lessons, QA runs again and the final
    report gets an ``auto_revise`` summary. Rounds are counted in
    ``state["verify"]["auto_revise"]["rounds"]`` so a resumed run does not repeat
    them; a script whose ``revision`` already reached ``max_rounds`` is not
    revised again either (that survives ``--from verify``, which drops the state).
    """

    def __init__(
        self,
        critic_factory: CriticFactory,
        *,
        storage_factory: StorageFactory = get_storage,
        reviser_factory: ReviserFactory | None = None,
        media_factory: MediaFactory | None = None,
    ) -> None:
        self.critic_factory = critic_factory
        self.storage_factory = storage_factory
        self.reviser_factory = reviser_factory
        self.media_factory = media_factory

    def __call__(self, ctx: PhaseContext) -> None:
        slug = _planned_slug(ctx)
        if slug is None:
            ctx.run.log("no planned course; QA not run")
            ctx.state["verify"] = {"placeholder": True, "publish_allowed": False}
            return
        _require_no_running_loop("VerifyHandler")

        storage = self.storage_factory()
        previous = dict((ctx.state.get("verify") or {}).get("auto_revise") or {})
        report = self._qa(ctx, storage, slug)
        auto = self._auto_revise(ctx, storage, slug, report, previous)
        if auto.get("revised_lessons") and auto.get("round_ran"):
            report = self._qa(ctx, storage, slug)
        auto.pop("round_ran", None)
        if auto.get("enabled"):
            auto["accuracy_findings_remaining"] = len(_accuracy_findings(report))
            report = self._annotate(storage, report, auto)
        self._store(ctx, slug, report, auto)

    def _qa(self, ctx: PhaseContext, storage: FileStorage, slug: str) -> Any:
        critic = self.critic_factory(ctx, storage)
        selected = run_lesson_filter(ctx)
        if selected is not None and hasattr(critic, "lesson_ids"):
            critic.lesson_ids = list(selected)  # partial run: coverage checks these lessons only
        report = asyncio.run(critic.run(slug))
        _add_cost(ctx, _spent_by(critic) or Decimal(0))
        if selected is not None:
            from ddi_ai.agents.qa_critic import QAReport, mark_partial, partial_counts, write_report

            if isinstance(report, QAReport) and not report.partial_run:
                write_report(storage, mark_partial(report, *partial_counts(storage, slug, selected)))
        stats = getattr(critic, "accuracy_stats", None)
        if isinstance(stats, dict) and stats.get("total"):
            from ddi_ai.cache.reuse import reuse_line

            ctx.run.log(reuse_line("QA accuracy review", int(stats.get("reused") or 0), int(stats["total"])),
                        reused=int(stats.get("reused") or 0), total=int(stats["total"]))
        return report

    @staticmethod
    def _annotate(storage: FileStorage, report: Any, auto: dict[str, Any]) -> Any:
        from ddi_ai.agents.qa_critic import QAReport, write_report

        if not isinstance(report, QAReport):
            return report
        report = report.model_copy(update={"auto_revise": dict(auto)})
        write_report(storage, report)
        return report

    def _store(self, ctx: PhaseContext, slug: str, report: Any, auto: dict[str, Any]) -> None:
        from ddi_ai.agents.qa_critic import report_keys

        pending = [it.item for it in report.review_items if not it.approved]
        selected = run_lesson_filter(ctx)
        partial = getattr(report, "partial_run", None) or (
            f"partial run: {len(selected)} lessons" if selected is not None else None
        )
        # A partial run (--lessons) never publishes, whatever the critic said.
        publish = bool(report.publish_allowed) and partial is None
        ctx.state["verify"] = {
            "placeholder": False,
            "course_slug": slug,
            "report": report_keys(slug)[0],
            "report_md": report_keys(slug)[1],
            "gates": {g.gate: g.passed for g in report.gates},
            "publish_allowed": publish,
            "blocking_reasons": list(report.blocking_reasons),
            "pending_review": pending,
            "auto_revise": auto,
            "partial_run": partial,
        }
        failed = [g.gate for g in report.gates if not g.passed]
        ctx.run.log(
            f"QA: publish_allowed={str(publish).lower()}"
            + (f"; {partial}" if partial else "")
            + (f"; failed gates: {', '.join(failed)}" if failed else "")
            + (f"; {len(pending)} item(s) awaiting human review" if pending else ""),
            level="INFO" if publish else "WARNING",
            publish_allowed=publish,
        )

    # ------------------------------------------------------- auto-revision

    @staticmethod
    def _skipped(ctx: PhaseContext, base: dict[str, Any], reason: str, *, level: str = "INFO") -> dict[str, Any]:
        ctx.run.log(f"auto-revision skipped: {reason}", level=level)  # type: ignore[arg-type]
        return {**base, "shot_count": 0, "lesson_count": 0, "cost_usd": "0", "skipped": True, "reason": reason}

    @staticmethod
    def _revision_budget(ctx: PhaseContext) -> Decimal:
        """min(qa.auto_revise.max_cost_usd, cost cap left, per-run ceiling left)."""
        run = ctx.run
        spent = Decimal(str(run.cost_usd))
        limits = [Decimal(str(ctx.config.budget.per_run_ceiling_usd)) - spent]
        if run.cost_cap_usd is not None:
            limits.append(Decimal(str(run.cost_cap_usd)) - spent)
        cap = ctx.config.qa.auto_revise.max_cost_usd
        if cap is not None:
            limits.append(Decimal(str(cap)))
        return min(limits)

    def _auto_revise(
        self, ctx: PhaseContext, storage: FileStorage, slug: str, report: Any, previous: dict[str, Any]
    ) -> dict[str, Any]:
        from ddi_ai.agents.scriptwriter import parse_finding

        cfg = ctx.config.qa.auto_revise
        rounds = int(previous.get("rounds") or 0)
        if self.reviser_factory is None or not cfg.enabled:
            why = "qa.auto_revise.enabled is false" if not cfg.enabled else "no reviser configured"
            return {"enabled": False, "rounds": rounds, "reason": why}
        base: dict[str, Any] = {"enabled": True, "max_rounds": cfg.max_rounds, "rounds": rounds}
        if rounds >= cfg.max_rounds:
            # Resumed run: keep the earlier round's figures, do not revise again.
            earlier = {k: v for k, v in previous.items() if k not in ("reason", "skipped", "accuracy_findings_remaining")}
            out = self._skipped(ctx, base, f"max_rounds reached ({rounds}/{cfg.max_rounds})")
            return {**out, **earlier, **base, "skipped": True, "reason": out["reason"]}

        scripts: dict[str, dict[str, str]] = (ctx.state.get("execute") or {}).get("scripts") or {}
        by_lesson: dict[str, list[Any]] = {}
        for finding in _accuracy_findings(report):
            parsed = parse_finding(finding)
            if parsed is not None and parsed[0] in scripts:
                by_lesson.setdefault(parsed[0], []).append(finding)
        if not by_lesson:
            return self._skipped(ctx, base, "no revisable accuracy findings")
        budget = self._revision_budget(ctx)
        if budget <= 0:
            return self._skipped(
                ctx, base, f"budget exhausted (run spent ${ctx.run.cost_usd:.4f})", level="WARNING"
            )
        try:
            writer = self.reviser_factory(ctx)
        except CostCapExceededError as exc:
            return self._skipped(ctx, base, f"budget exhausted: {exc}", level="WARNING")

        rounds += 1
        # Recorded before any spend so a run that fails mid-round does not repeat it on resume.
        ctx.state["verify"] = {
            "placeholder": False,
            "course_slug": slug,
            "publish_allowed": False,
            "auto_revise": {**base, "rounds": rounds, "in_progress": True},
        }
        ctx.run.log(
            f"auto-revision round {rounds}/{cfg.max_rounds}: {len(by_lesson)} lesson(s) with accuracy "
            f"findings, budget ${budget:.4f}",
            lessons=list(by_lesson),
        )
        try:
            outcome = asyncio.run(
                self._revise_lessons(ctx, storage, slug, writer, scripts, by_lesson, budget, cfg.max_rounds)
            )
        except Exception:
            CurriculumSpecHandler._record_partial_spend(ctx, writer)
            raise
        spent = _spent_by(writer)
        cost = _money(spent if spent is not None else outcome["cost"])
        _add_cost(ctx, cost)

        revised: dict[str, list[str]] = outcome["revised"]
        lessons = list(revised)
        media: dict[str, Any] = {"lessons": lessons, "regenerated": False}
        if lessons:
            if self.media_factory is None:
                media["note"] = (
                    f"{len(lessons)} lesson(s) revised; run `ddi resume {ctx.run.id} --from execute` to re-narrate"
                )
                ctx.run.log(media["note"], level="WARNING")
            else:
                media.update(self._regenerate(ctx, lessons))
        shot_count = sum(len(v) for v in revised.values())
        ctx.run.log(
            f"auto-revision: revised {shot_count} shot(s) in {len(lessons)} lesson(s), cost ${cost:.4f}",
            lessons=lessons,
            cost_usd=str(cost),
        )
        summary: dict[str, Any] = {
            **base,
            "rounds": rounds,
            "budget_usd": str(_money(budget)),
            "revised_lessons": lessons,
            "revised_shots": revised,
            "shot_count": shot_count,
            "lesson_count": len(lessons),
            "kept_original": outcome["kept_original"],
            "skipped_lessons": outcome["skipped"],
            "failed": outcome["failed"],
            "snippet_source": outcome["snippet_source"],
            "backups": outcome["backups"],
            "markdown_unchanged": outcome["markdown_unchanged"],
            "cost_usd": str(cost),
            "media": media,
            "round_ran": True,
        }
        if not lessons:
            summary["reason"] = "no shot was rewritten"
        return summary

    @staticmethod
    def _course_and_map(ctx: PhaseContext, storage: FileStorage, slug: str) -> tuple[Course | None, TopicMap | None]:
        from ddi_ai.spec.documents import spec_prefix

        try:
            course: Course | None = Course.from_json(storage.read_bytes(f"{spec_prefix(slug)}/course.json"))
        except Exception:  # noqa: BLE001 - snippets fall back to the citations
            course = None
        understand = ctx.state.get("understand") or {}
        topic_map: TopicMap | None = None
        if understand.get("placeholder") is False and understand.get("topic_map"):
            try:
                topic_map = TopicMap.from_dict(understand["topic_map"])
            except Exception:  # noqa: BLE001
                topic_map = None
        return course, topic_map

    @staticmethod
    async def _snippets(writer: Any, course: Course | None, topic_map: TopicMap | None, document: Any) -> tuple[list[Any], str]:
        """The lesson's research snippets, retrieved like the Scriptwriter does; else its citations only."""
        prepare = getattr(writer, "prepare", None)
        if course is not None and topic_map is not None and callable(prepare):
            try:
                prepared = await prepare(course, document.lesson_id, topic_map)
                return list(prepared.snippets), "research"
            except LLMAccountError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("%s: research snippets unavailable (%s); using citations", document.lesson_id, exc)
        return [f"[{c.id}] {c.title} <{c.url}>" for c in document.citations], "citations"

    async def _revise_lessons(
        self,
        ctx: PhaseContext,
        storage: FileStorage,
        slug: str,
        writer: Any,
        scripts: dict[str, dict[str, str]],
        by_lesson: dict[str, list[Any]],
        budget: Decimal,
        max_rounds: int,
    ) -> dict[str, Any]:
        import json

        from ddi_ai.agents.scriptwriter import LessonScriptDocument, revise_markdown, script_keys
        from ddi_ai.llm.errors import BudgetExceededError, LLMConfigError, LLMError

        course, topic_map = self._course_and_map(ctx, storage, slug)
        out: dict[str, Any] = {
            "revised": {}, "kept_original": {}, "skipped": {}, "failed": {}, "snippet_source": {},
            "backups": {}, "markdown_unchanged": {},
        }
        spent = Decimal(0)
        for lid, findings in by_lesson.items():
            md_default, json_default = script_keys(slug, lid)
            json_key = scripts[lid].get("json") or json_default
            md_key = scripts[lid].get("markdown") or md_default
            try:
                raw = storage.read_bytes(json_key)
                document = LessonScriptDocument.from_json(raw)
            except (OSError, ValueError, KeyError) as exc:
                out["failed"][lid] = f"{type(exc).__name__}: {exc}"
                continue
            if document.revision >= max_rounds:
                out["skipped"][lid] = f"already revised {document.revision} time(s)"
                continue
            left = budget - spent
            if left <= 0:
                out["skipped"][lid] = "budget exhausted"
                continue
            snippets, source = await self._snippets(writer, course, topic_map, document)
            try:
                result = await writer.revise(document, findings, snippets, max_cost_usd=left)
            except BudgetExceededError as exc:
                out["skipped"][lid] = f"budget exhausted: {exc}"
                continue
            except LLMAccountError:
                raise  # no credit / bad key: fail the run (resumable), do not record per lesson
            except (LLMConfigError, LLMError, ValueError) as exc:
                out["failed"][lid] = f"{type(exc).__name__}: {exc}"
                ctx.run.log(f"auto-revision {lid} failed: {out['failed'][lid]}", level="ERROR", lesson_id=lid)
                continue
            spent += Decimal(str(result.cost_usd))
            out["snippet_source"][lid] = source
            if result.kept_original:
                out["kept_original"][lid] = dict(result.kept_original)
            if result.reason == "budget":
                out["skipped"][lid] = "budget: estimated cost is over what is left"
            if not result.changed:
                continue
            backup = script_revision_key(slug, lid, document.revision)
            storage.save(backup, raw)
            if storage.exists(md_key):
                markdown = storage.read_bytes(md_key).decode("utf-8")
                storage.save(script_revision_key(slug, lid, document.revision, "md"), markdown.encode("utf-8"))
                new_md, missing = revise_markdown(markdown, result.revisions)
                storage.save(md_key, new_md.encode("utf-8"))
                if missing:
                    out["markdown_unchanged"][lid] = missing
            doc = result.document.to_dict()
            storage.save(json_key, (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
            out["revised"][lid] = list(result.revised_shot_ids)
            out["backups"][lid] = backup
            ctx.run.log(
                f"script {lid} revised (r{result.document.revision}): {', '.join(result.revised_shot_ids)}",
                lesson_id=lid,
                shots=list(result.revised_shot_ids),
                backup=backup,
            )
        out["cost"] = spent
        return out

    def _regenerate(self, ctx: PhaseContext, lessons: list[str]) -> dict[str, Any]:
        """Re-narrate + re-render only ``lessons``; a failure is recorded (QA then sees what is missing)."""
        assert self.media_factory is not None
        execute = ctx.state.get("execute")
        before = copy.deepcopy(execute.get("narration")) if isinstance(execute, dict) else None
        try:
            self.media_factory(ctx, list(lessons))(ctx)
        except (CostCapExceededError, LLMAccountError):
            raise
        except Exception as exc:  # noqa: BLE001 - recorded, QA runs anyway
            error = f"{type(exc).__name__}: {exc}"
            ctx.run.log(f"auto-revision media regeneration failed: {error}", level="ERROR")
            return {"regenerated": False, "error": error}
        finally:
            if isinstance(execute, dict):
                _merge_narration(execute, before, lessons)
        return {"regenerated": True}


def _merge_narration(execute: dict[str, Any], before: Any, lessons: list[str]) -> None:
    """A partial narration run replaces ``execute["narration"]``: keep the other lessons' entries."""
    after = execute.get("narration")
    if not isinstance(before, dict) or before.get("skipped") is not False or after is before:
        return
    merged = dict(before)
    if isinstance(after, dict) and after.get("skipped") is False:
        rerun = set(lessons)
        merged["lessons"] = {**(before.get("lessons") or {}), **(after.get("lessons") or {})}
        merged["failed"] = {
            **{k: v for k, v in (before.get("failed") or {}).items() if k not in rerun},
            **(after.get("failed") or {}),
        }
    execute["narration"] = merged


def live_reviser_factory(config: AppConfig) -> ReviserFactory:
    """Scriptwriter for VERIFY auto-revision, built like the EXECUTE script jobs
    (:func:`ddi_ai.workers.scripts.run_lesson_job`: lexical retriever over the topic
    map, ``scripts.*`` pacing), with an LLM budget of what the run has left."""

    def factory(ctx: PhaseContext) -> Any:
        from ddi_ai.agents.scriptwriter import LexicalResearchRetriever, Scriptwriter
        from ddi_ai.llm.client import LLMClient

        tracker = _remaining_budget_tracker(config, ctx, "script revision")
        raw_map = (ctx.state.get("understand") or {}).get("topic_map")
        retriever = LexicalResearchRetriever.from_topic_map(TopicMap.from_dict(raw_map)) if raw_map else None
        s = config.scripts
        return Scriptwriter(
            LLMClient(config, tracker=tracker),
            retriever,
            words_per_minute=s.words_per_minute,
            min_section_seconds=s.min_section_seconds,
            retrieval_k=s.retrieval_k,
        )

    return factory


def live_media_factory(config: AppConfig) -> MediaFactory:
    """Narration (VoiceHandler) + the ``videos`` stage for the given lessons only, as in EXECUTE."""

    def factory(ctx: PhaseContext, lesson_ids: list[str]) -> PhaseHandler:
        stages = [name for name in ("videos",) if name in ctx.config.execute.stages]
        return ExecuteHandler(
            VoiceHandler(
                config_voice_provider_factory(config),
                stock_provider_factory=config_stock_voice_provider_factory(config),
                lesson_ids=list(lesson_ids),
            ),
            LessonStageRunner(live_stage_factories(config), stages=stages, lesson_ids=list(lesson_ids)),
        )

    return factory


def live_critic_factory(config: AppConfig) -> CriticFactory:
    """QA Critic with the LLM accuracy review (budget = what the run has left).

    TODO(rag): pass the RAG retriever (ddi_ai.rag) when ``rag.enabled``; the accuracy
    gate currently falls back to lexical retrieval over the research artifacts.
    """

    def factory(ctx: PhaseContext, storage: FileStorage) -> Any:
        from ddi_ai.agents.qa_critic import QACritic
        from ddi_ai.llm.client import LLMClient

        llm = LLMClient(config, tracker=_remaining_budget_tracker(config, ctx, "QA review"))
        # Per-lesson accuracy reviews are cached by fingerprint (qa/accuracy_cache/);
        # execute.force_regenerate re-reviews every lesson.
        return QACritic(storage, llm=llm, force_review=bool(config.execute.force_regenerate))

    return factory


# ----------------------------------------------------------------- DELIVER


class DeliverHandler:
    """DELIVER phase (Req 2.10): publish only when the QA report allows it.

    ``publish_allowed`` is read from ``courses/<slug>/qa/report.json`` (not the
    run state, so approvals given after VERIFY count once QA is re-run). When it
    is not true the course is not published (``state["deliver"]["refused"]``),
    unless ``publish.auto_draft`` is true: then a marked draft is published.
    """

    def __init__(self, publisher_factory: PublisherFactory, *, storage_factory: StorageFactory = get_storage) -> None:
        self.publisher_factory = publisher_factory
        self.storage_factory = storage_factory

    def __call__(self, ctx: PhaseContext) -> None:
        slug = _planned_slug(ctx)
        if slug is None:
            deliver_placeholder(ctx)
            return
        _require_no_running_loop("DeliverHandler")
        from ddi_ai.agents.publisher import read_gate

        storage = self.storage_factory()
        gate = read_gate(storage, slug)
        draft = False
        if not gate.allowed:
            if not ctx.config.publish.auto_draft:
                ctx.state["deliver"] = {
                    "placeholder": False,
                    "course_slug": slug,
                    "published": False,
                    "refused": True,
                    "reason": gate.reason,
                    "summary": f"{slug}: not published ({gate.reason}); fix the QA findings or approve "
                               f"review items in courses/{slug}/qa/approvals.json, then resume from verify",
                }
                ctx.run.log(f"publish refused: {gate.reason}", level="WARNING")
                return
            draft = True
            ctx.run.log(f"QA gate closed ({gate.reason}); publishing a draft (publish.auto_draft)", level="WARNING")
        publisher = self.publisher_factory(ctx, storage)
        result = asyncio.run(publisher.publish(slug, force_draft=draft))
        upload = getattr(result, "upload", None)
        status = "draft" if result.draft else "published"
        ctx.state["deliver"] = {
            "placeholder": False,
            "course_slug": slug,
            "published": True,
            "refused": False,
            "draft": bool(result.draft),
            "version": str(result.version),
            "landing_url": getattr(upload, "landing_url", None),
            "summary_key": getattr(result, "summary_key", None),
            "notified": bool(getattr(result, "notified", False)),
            "warnings": [str(w) for w in getattr(result, "warnings", []) or []],
            "summary": f"{slug} {result.version}: {status}",
        }
        ctx.run.log(f"course {status}: {slug} {result.version}", draft=bool(result.draft))


def live_publisher_factory(config: AppConfig) -> PublisherFactory:
    def factory(ctx: PhaseContext, storage: FileStorage) -> Any:
        from ddi_ai.agents.publisher import Publisher, notifier_from_config
        from ddi_ai.publisher.uploader import signer_from_config

        try:
            from ddi_ai.brand.kit import load_brand_kit

            kit = load_brand_kit()
        except Exception:  # noqa: BLE001 - packaging works without the kit
            kit = None
        return Publisher(storage, signer_from_config(config), notifier=notifier_from_config(config),
                         kit=kit, prefix=config.publish.prefix)

    return factory


def build_default_handlers(
    config: AppConfig,
    *,
    live: bool,
    max_pages: int = DEFAULT_MAX_PAGES,
    hours: float | None = None,
) -> dict[RunPhase, PhaseHandler]:
    """Handlers for the CLI.

    ``live=True`` uses the real Researcher for UNDERSTAND, the Curriculum
    Architect + spec documents for SPEC (``hours`` = target course length) and
    for EXECUTE the Scriptwriter, the Voice Producer and the optional stages
    (``execute.stages``), then the QA Critic (VERIFY) and the Publisher
    (DELIVER). Plan-only runs stop before EXECUTE.
    """
    handlers: dict[RunPhase, PhaseHandler] = dict(DEFAULT_HANDLERS)
    if live:
        # Task 31.1: deterministic SCOPE CHECK (only runs when "scope_check" is enabled).
        from ddi_ai.orchestrator.scope_check import ScopeCheckHandler

        handlers["scope_check"] = ScopeCheckHandler()
        handlers["understand"] = ResearchUnderstandHandler(live_researcher_factory(config, max_pages=max_pages))
        handlers["spec"] = CurriculumSpecHandler(live_architect_factory(config), hours=hours)
        handlers["execute"] = ExecuteHandler(
            ScriptHandler(live_script_executor_factory(config)),
            VoiceHandler(
                config_voice_provider_factory(config),
                stock_provider_factory=config_stock_voice_provider_factory(config),
            ),
            LessonStageRunner(live_stage_factories(config)),
        )
        handlers["verify"] = VerifyHandler(
            live_critic_factory(config),
            reviser_factory=live_reviser_factory(config),
            media_factory=live_media_factory(config),
        )
        handlers["deliver"] = DeliverHandler(live_publisher_factory(config))
    return handlers


__all__ = [
    "CostCapExceededError",
    "CurriculumSpecHandler",
    "DeliverHandler",
    "ExecuteHandler",
    "LessonStageRunner",
    "StagePhaseError",
    "VerifyHandler",
    "live_critic_factory",
    "live_media_factory",
    "live_publisher_factory",
    "live_reviser_factory",
    "script_revision_key",
    "ResearchUnderstandHandler",
    "ScriptHandler",
    "ScriptPhaseError",
    "SpecPhaseError",
    "VoiceHandler",
    "VoicePhaseError",
    "build_default_handlers",
    "config_stock_voice_provider_factory",
    "config_voice_provider_factory",
    "build_profile_provider",
    "ConfigVoiceProviderFactory",
    "elevenlabs_credit_check",
    "is_fake_voice",
    "live_architect_factory",
    "live_researcher_factory",
    "live_script_executor_factory",
    "narration_task_id",
    "script_task_id",
    "sql_profile_loader",
]
