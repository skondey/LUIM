"""Optional per-course EXECUTE stages after scripts + narration (task 24.4 integration; Req 2.8).

:class:`LessonStageRunner` runs, in this fixed order, the stages enabled in
``execute.stages`` (default all of them):

``sandboxes`` (Sandbox Builder, sandbox lessons; install sandbox specs of
install lessons) -> ``demos`` (Demo Engineer; skipped when Docker is
unavailable, with every Hands_On_Lesson marked ``demo_missing: <reason>``,
which is blocking) -> ``videos`` (Video Producer; skipped when
ffmpeg is missing; with ``visuals.enabled`` the visual pipeline of
:mod:`ddi_ai.visuals.pipeline` instead: Visual_Planner, Diagram_Renderer,
timeline, Visual_Gate and revision, see :func:`visual_rerender_hooks`)
-> ``thumbnails`` (Thumbnail Designer; branded placeholder
art without an image token) -> ``assessments`` (Assessment Designer, every
season + capstone) -> ``practice_exam`` (question banks + timed exam, only for
runs with ``certification.enabled``) -> ``widgets`` (Interactive Designer).

Run params change the list for that run only (:func:`run_stage_names`):
``labs`` false skips ``sandboxes`` and ``demos``, and a false ``lab_options`` key skips its
lab stage while labs are on; each skip is recorded in the stage log. ``children_animation`` is
recorded as ``state["execute"]["animation"]`` for the videos stage, with no lab gate.

Every stage is built by an injectable :data:`StageFactory` (tests use fakes)
and wrapped: a crash, a missing dependency (:class:`StageSkipped`) or failed
lessons are recorded in ``ctx.state["execute"]["stages"][name]`` as
``{"status": "ok" | "failed" | "error" | "skipped", ...}``. They fail the
EXECUTE phase only with ``execute.fail_on_stage_error: true``; the QA Critic
(VERIFY) still sees what is missing and blocks publishing. An
:class:`~ddi_ai.llm.errors.LLMAccountError` (no credit, bad key) is never
recorded: it always fails the phase so the run can be resumed after the fix.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from ddi_ai.agents.research_models import TopicMap
from ddi_ai.config.schema import EXECUTE_STAGES, AppConfig
from ddi_ai.llm.errors import LLMAccountError
from ddi_ai.models.course import Course
from ddi_ai.orchestrator.agent import PhaseContext
from ddi_ai.storage.files import FileStorage, get_storage

logger = logging.getLogger("ddi_ai.orchestrator")

StorageFactory = Callable[[], FileStorage]


class StageSkipped(Exception):  # noqa: N818 - a signal, not an error
    """A stage cannot run here (missing Docker, ffmpeg, ...); recorded with a warning.

    ``details`` go into the stage result. ``details["demo_missing"]`` (lesson id -> reason) marks
    Hands_On_Lessons whose demos could not be recorded: that skip is blocking (it counts as a
    stage problem for ``execute.fail_on_stage_error``, and the QA demo-presence gate fails them).
    """

    def __init__(self, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.details: dict[str, Any] = dict(details or {})


class StagePhaseError(RuntimeError):
    """A stage failed and ``execute.fail_on_stage_error`` is true."""


@dataclass
class StageContext:
    """What a stage sees: the course, its topic map and the saved lesson scripts."""

    phase: PhaseContext
    storage: FileStorage
    slug: str
    course: Course
    topic_map: TopicMap | None
    scripts: dict[str, dict[str, str]] = field(default_factory=dict)  # lesson id -> {"json": key, ...}
    costs: list[Decimal] = field(default_factory=list)

    @property
    def config(self) -> AppConfig:
        return self.phase.config

    @property
    def lesson_ids(self) -> list[str]:
        return [lesson.id for lesson in self.course.lessons if lesson.id in self.scripts]

    def log(self, message: str, *, level: str = "INFO", **extra: Any) -> None:
        self.phase.run.log(message, level=level, **extra)  # type: ignore[arg-type]

    def script(self, lesson_id: str) -> dict[str, Any] | None:
        """Raw ``scripts/<lesson_id>.json`` document (None when missing or unreadable)."""
        key = (self.scripts.get(lesson_id) or {}).get("json")
        if not key:
            return None
        try:
            data = json.loads(self.storage.read_bytes(key).decode("utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def add_cost(self, amount: Any) -> None:
        try:
            self.costs.append(Decimal(str(amount or 0)))
        except ArithmeticError:
            pass


Stage = Callable[[StageContext], "dict[str, Any] | None"]
StageFactory = Callable[[PhaseContext], Stage]

LESSON_FILTER_PARAM = "lesson_ids"


def run_lesson_filter(ctx: PhaseContext) -> list[str] | None:
    """``run.params["lesson_ids"]`` (``ddi make/resume --lessons``); None = every lesson."""
    params = getattr(ctx.run, "params", None) or {}
    value = params.get(LESSON_FILTER_PARAM) if isinstance(params, Mapping) else None
    if not value:
        return None
    return [str(v) for v in value]


PRACTICE_EXAM_STAGE = "practice_exam"
# Stages that need sandboxes and recorded demos: skipped for a run with labs turned off.
LAB_STAGES: tuple[str, ...] = ("sandboxes", "demos")
LABS_OFF_REASON = "labs turned off for this run"
CHILDREN_ANIMATION = "children"


def run_params(ctx: PhaseContext) -> dict[str, Any]:
    """The run's params as a plain dict (empty when the run has none)."""
    params = getattr(ctx.run, "params", None)
    return dict(params) if isinstance(params, Mapping) else {}


def labs_enabled(params: Mapping[str, Any]) -> bool:
    """``labs`` run param (default true): false skips the sandbox and demo stages for this run."""
    return params.get("labs", True) is not False


def lab_option_enabled(params: Mapping[str, Any], stage: str) -> bool:
    """``lab_options[stage]`` (default true): false skips that Lab_Stage while labs are on."""
    options = params.get("lab_options")
    if not isinstance(options, Mapping):
        return True
    return options.get(stage, True) is not False


def lab_skip_reasons(configured: Sequence[str], params: Mapping[str, Any]) -> dict[str, str]:
    """Each configured Lab_Stage this run skips, with the reason to record in the stage log.

    Labs off skips every Lab_Stage with :data:`LABS_OFF_REASON`. Labs on skips a Lab_Stage whose
    ``lab_options`` key is false, and the reason names that key.
    """
    if not labs_enabled(params):
        return {name: LABS_OFF_REASON for name in LAB_STAGES if name in configured}
    return {
        name: f"lab_options.{name} is false"
        for name in LAB_STAGES
        if name in configured and not lab_option_enabled(params, name)
    }


def certification_enabled(params: Mapping[str, Any]) -> bool:
    cert = params.get("certification")
    return isinstance(cert, Mapping) and cert.get("enabled") is True


def certification_exam_name(params: Mapping[str, Any]) -> str | None:
    cert = params.get("certification")
    name = cert.get("exam_name") if isinstance(cert, Mapping) else None
    return name.strip() if isinstance(name, str) and name.strip() else None


def children_animation_requested(params: Mapping[str, Any]) -> bool:
    return params.get("children_animation") is True


def run_stage_names(configured: Sequence[str], params: Mapping[str, Any]) -> list[str]:
    """The EXECUTE stages this run runs, in :data:`EXECUTE_STAGES` order.

    ``configured`` is ``execute.stages`` (or the runner's override). Run params change the list
    for this run only: ``labs`` false drops the lab stages, a false ``lab_options`` key drops its
    lab stage while labs are on (see :func:`lab_skip_reasons`), and ``certification.enabled`` adds
    ``practice_exam`` right after ``assessments``. ``children_animation`` is not a lab and never
    changes the list.
    """
    skipped = lab_skip_reasons(configured, params)
    certify = certification_enabled(params)
    names: list[str] = []
    for name in EXECUTE_STAGES:
        if name == PRACTICE_EXAM_STAGE:
            if certify:
                names.append(name)
        elif name in configured and name not in skipped:
            names.append(name)
    return names


def run_items(items: Iterable[str], fn: Callable[[str], Any]) -> dict[str, Any]:
    """Run ``fn(item)`` (sync or async) for each item; one failure never stops the others.

    Returns ``{"items": {item: result}, "failed": {item: "Type: message"}}``. Results
    must be JSON-serializable (they go into the run state).
    """

    async def _all() -> dict[str, Any]:
        done: dict[str, Any] = {}
        failed: dict[str, str] = {}
        for item in items:
            try:
                result = fn(item)
                if inspect.isawaitable(result):
                    result = await result
            except LLMAccountError:
                raise  # no credit / bad key: every other item would fail too
            except Exception as exc:  # noqa: BLE001 - recorded per item
                failed[item] = f"{type(exc).__name__}: {exc}"
                continue
            done[item] = result
        return {"items": done, "failed": failed}

    return asyncio.run(_all())


class LessonStageRunner:
    """EXECUTE phase, part 3: the optional per-course stages (see module docstring)."""

    def __init__(
        self,
        factories: Mapping[str, StageFactory],
        *,
        storage_factory: StorageFactory = get_storage,
        stages: Sequence[str] | None = None,
        lesson_ids: Sequence[str] | None = None,
    ) -> None:
        self.factories = dict(factories)
        self.storage_factory = storage_factory
        self.stages = list(stages) if stages is not None else None
        # Only these lessons' scripts are visible to the stages (VERIFY auto-revision);
        # their per-item results are merged into the previous stage results.
        self.lesson_ids = list(lesson_ids) if lesson_ids is not None else None

    def _context(self, ctx: PhaseContext, execute: dict[str, Any]) -> StageContext:
        storage = self.storage_factory()
        slug = execute["course_slug"]
        course = Course.from_json(storage.read_bytes(f"courses/{slug}/spec/course.json"))
        raw_map = (ctx.state.get("understand") or {}).get("topic_map")
        topic_map = TopicMap.from_dict(raw_map) if raw_map else None
        scripts = dict(execute.get("scripts") or {})
        selected = self.lesson_ids if self.lesson_ids is not None else run_lesson_filter(ctx)
        if selected is not None:
            scripts = {lid: keys for lid, keys in scripts.items() if lid in selected}
        return StageContext(ctx, storage, slug, course, topic_map, scripts)

    def _merge(self, previous: Any, summary: dict[str, Any], selected: Sequence[str] | None = None) -> dict[str, Any]:
        """Partial run (``lesson_ids``): keep the other lessons' earlier items and failures."""
        selected = self.lesson_ids if selected is None else selected
        if selected is None or not isinstance(previous, dict):
            return summary
        rerun = set(selected)
        old_items = previous.get("items") if isinstance(previous.get("items"), dict) else {}
        old_failed = previous.get("failed") if isinstance(previous.get("failed"), dict) else {}
        items = {k: v for k, v in old_items.items() if k not in rerun}
        failed = {k: v for k, v in old_failed.items() if k not in rerun}
        return {
            **summary,
            "items": {**items, **(summary.get("items") or {})},
            "failed": {**failed, **(summary.get("failed") or {})},
        }

    def __call__(self, ctx: PhaseContext) -> None:
        execute = ctx.state.get("execute")
        if not isinstance(execute, dict) or execute.get("placeholder") is not False:
            ctx.run.log("no lesson scripts; execute stages not run")
            return
        configured = self.stages if self.stages is not None else list(ctx.config.execute.stages)
        params = run_params(ctx)
        names = run_stage_names(configured, params)
        results: dict[str, Any] = execute.setdefault("stages", {})
        for name, reason in lab_skip_reasons(configured, params).items():
            results[name] = {"status": "skipped", "reason": reason}
            ctx.run.log(f"stage {name} skipped: {reason}", stage=name)
        # The children animation is a video style flag: read as-is, never gated on labs or lab_options.
        if children_animation_requested(params):
            execute["animation"] = CHILDREN_ANIMATION  # read by the videos stage
        sctx = self._context(ctx, execute)
        problems: list[str] = []
        for name in names:
            factory = self.factories.get(name)
            if factory is None:
                results[name] = {"status": "skipped", "reason": "no stage registered"}
                continue
            ctx.run.log(f"stage {name} started", stage=name)
            before = len(sctx.costs)
            try:
                summary = dict(factory(ctx)(sctx) or {})
            except StageSkipped as exc:
                results[name] = {"status": "skipped", "reason": str(exc), **exc.details}
                ctx.run.log(f"stage {name} skipped: {exc}", level="WARNING", stage=name)
                missing = exc.details.get("demo_missing") or {}
                if missing:  # hands-on lessons without their demos: blocking, not a silent skip
                    problems.append(name)
                    ctx.run.log(f"stage {name}: demo_missing for hands-on lesson(s) {', '.join(missing)}",
                                level="ERROR", stage=name)  # fmt: skip
                continue
            except LLMAccountError as exc:
                # Not a stage error: the LLM account is unusable (no credit, bad key), so
                # the phase fails regardless of execute.fail_on_stage_error and the run
                # can be resumed once the account is fixed.
                ctx.run.log(f"stage {name} stopped: {exc}", level="ERROR", stage=name)
                raise
            except Exception as exc:  # noqa: BLE001 - recorded, fatal only when configured
                results[name] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
                ctx.run.log(f"stage {name} failed: {results[name]['error']}", level="ERROR", stage=name)
                problems.append(name)
                continue
            finally:
                self._record_cost(ctx, sctx.costs[before:])
            summary = self._merge(results.get(name), summary,
                                  self.lesson_ids if self.lesson_ids is not None else run_lesson_filter(ctx))
            failed = summary.get("failed") or {}
            status = "failed" if failed else "ok"
            results[name] = {"status": status, **summary}
            if failed:
                problems.append(name)
                ctx.run.log(f"stage {name}: {len(failed)} item(s) failed: {', '.join(failed)}",
                            level="ERROR", stage=name)
            else:
                ctx.run.log(f"stage {name} done", stage=name)
        if problems and ctx.config.execute.fail_on_stage_error:
            raise StagePhaseError(f"execute stage(s) failed: {', '.join(problems)} (execute.fail_on_stage_error)")

    @staticmethod
    def _record_cost(ctx: PhaseContext, amounts: Sequence[Decimal]) -> None:
        total = sum(amounts, Decimal(0))
        if total:
            from ddi_ai.orchestrator.phases import _add_cost

            _add_cost(ctx, total)


# ------------------------------------------------------------- live stages


def docker_available() -> bool:
    """True when the Docker daemon answers a ping."""
    try:
        import docker  # type: ignore[import-untyped]

        client = docker.from_env(timeout=5)
        try:
            return bool(client.ping())
        finally:
            client.close()
    except Exception:  # noqa: BLE001 - SDK missing, daemon down, ...
        return False


def ffmpeg_available(config: AppConfig) -> str | None:
    """Why ffmpeg cannot be used (None = found)."""
    from ddi_ai.video_pipeline.ffmpeg import find_ffmpeg

    try:
        find_ffmpeg(config.video.ffmpeg_path)
    except Exception as exc:  # noqa: BLE001
        return str(exc) or "ffmpeg not found"
    return None


def _llm(config: AppConfig, ctx: PhaseContext, purpose: str) -> Any:
    """Stage LLM client. For Program_Builder runs (``ctx.meter``) its tracker asks the meter
    before every call and records every call's cost (paid-access task 10.7)."""
    from ddi_ai.llm.client import LLMClient
    from ddi_ai.orchestrator.phases import _remaining_budget_tracker

    return LLMClient(config, tracker=_remaining_budget_tracker(config, ctx, purpose))


def _llm_cost(llm: Any) -> Any:
    return getattr(getattr(llm, "usage", None), "cost_usd", 0)


def _force(config: AppConfig) -> bool:
    """``execute.force_regenerate``: bypass every fingerprint cache."""
    return bool(getattr(config.execute, "force_regenerate", False))


def _log_reuse(s: StageContext, stage: str, out: dict[str, Any]) -> dict[str, Any]:
    """Log ``<stage>: reused N/M (no changes)`` and add ``reused`` / ``total`` to the summary."""
    from ddi_ai.cache.reuse import reuse_line

    items = out.get("items") or {}
    total = len(items) + len(out.get("failed") or {})
    reused = sum(1 for r in items.values() if isinstance(r, dict) and r.get("reused"))
    s.log(reuse_line(stage, reused, total), stage=stage, reused=reused, total=total)
    return {**out, "reused": reused, "total": total}


def _kit(ctx: PhaseContext) -> Any:
    """The run's Brand_Kit (``PhaseContext.brand_kit``, Req 27.2); None when none could be built."""
    return ctx.brand_kit


def _product_name(ctx: PhaseContext) -> str | None:
    """The run's Product_Name for media text such as the demo truncation notice (Req 1.9, 27.2)."""
    kit = _kit(ctx)
    return kit.name if kit is not None else None


def sandboxes_stage(config: AppConfig) -> StageFactory:
    def factory(ctx: PhaseContext) -> Stage:
        def stage(s: StageContext) -> dict[str, Any]:
            from ddi_ai.agents.sandbox_builder import SandboxBuilder, install_sandbox_spec, install_spec_key
            from ddi_ai.agents.sandbox_builder import needs_sandbox, uses_install_sandbox

            # Install lessons: the clean install sandbox spec (no LLM); a blocked one names its reason.
            installs: dict[str, dict[str, Any]] = {}
            for les in s.course.lessons:
                if les.id in s.scripts and uses_install_sandbox(les):
                    spec = install_sandbox_spec(les, s.script(les.id), config.sandbox, tool=s.course.program_name)
                    s.storage.save(install_spec_key(s.slug, les.id), (spec.to_json() + "\n").encode("utf-8"))
                    installs[les.id] = {"status": spec.status, "reason": spec.blocked_reason,
                                        "not_recorded": list(spec.not_recorded)}  # fmt: skip
                    if spec.blocked_reason:
                        s.log(f"{les.id}: {spec.blocked_reason}", level="WARNING", stage="sandboxes")
            extra = {"install": installs} if installs else {}
            lessons = {les.id: les for les in s.course.lessons if needs_sandbox(les)}
            if not lessons:
                return {"items": {}, "failed": {}, "note": "no sandbox lessons", **extra}
            llm = _llm(config, ctx, "sandbox specs")
            builder = SandboxBuilder(llm, storage=s.storage, sandbox_config=config.sandbox)
            subject = getattr(s.topic_map, "subject", "") or s.course.title

            async def one(lid: str) -> dict[str, Any]:
                res = await builder.build(lessons[lid], s.script(lid), course_title=s.course.title,
                                          subject=str(subject), slug=s.slug, force=_force(config))
                return {"built": res is not None, "source": getattr(res, "source", None),
                        "reused": bool(getattr(res, "reused", False))}

            out = run_items(lessons, one)
            s.add_cost(_llm_cost(llm))
            return {**_log_reuse(s, "sandboxes", out), **extra}

        return stage

    return factory


DOCKER_MISSING = "Docker is unavailable; demos not recorded"


def hands_on_demo_lessons(s: StageContext) -> list[str]:
    """The run's Hands_On_Lessons with demoable content (demo steps or screen_capture sections)."""
    from ddi_ai.visuals.demo_share import demoable_count

    out: list[str] = []
    for lid in s.lesson_ids:
        if demoable_count(s.course.lesson(lid), s.script(lid)) > 0:
            out.append(lid)
    return out


def demos_stage(config: AppConfig, *, docker_check: Callable[[], bool] = docker_available) -> StageFactory:
    def factory(ctx: PhaseContext) -> Stage:
        def stage(s: StageContext) -> dict[str, Any]:
            if not docker_check():
                # Not a silent skip for hands-on lessons: each is marked demo_missing with the cause.
                missing = {lid: f"demo_missing: {DOCKER_MISSING}" for lid in hands_on_demo_lessons(s)}
                raise StageSkipped(DOCKER_MISSING, details={"demo_missing": missing} if missing else None)
            from ddi_ai.agents.demo_engineer import DemoEngineer

            # The LLM drives the off-camera setup planner (ddi_ai/agents/demo_setup.py).
            engineer = DemoEngineer(s.storage, sandbox_config=config.sandbox,
                                    llm=_llm(config, ctx, "demo setup"), product_name=_product_name(ctx))

            async def one(lid: str) -> dict[str, Any]:
                res = await engineer.build(s.slug, lid)
                if res is not None:
                    s.add_cost(getattr(res, "llm_cost_usd", 0))
                return {"recorded": res is not None, "review_required": bool(res and res.review_required)}

            return run_items(s.lesson_ids, one)

        return stage

    return factory


def visual_rerender_hooks(
    config: AppConfig,
    storage: FileStorage,
    *,
    demo_recorder: Any = "auto",
    kit: Any = None,
    producer: Any = None,
    frame_checker: Callable[..., Any] | None = None,
    llm: Any = None,
) -> Any:
    """:class:`~ddi_ai.visuals.rerender.LessonHooks` of the generation pipeline (task 18.17).

    Used by ``ddi visuals rerender`` (through ``build_default_pipeline``) and by the
    videos stage when ``visuals.enabled``: render a Visual (Diagram_Renderer or demo
    segment), record demos, compose the MP4 under the existing narration, the
    frame-diff checker and the rendered-Visual cache key
    (:class:`ddi_ai.visuals.pipeline.VisualLessonHooks`).

    ``demo_recorder``: ``"auto"`` re-records demos with the Demo Engineer when Docker
    is available (re-render of existing courses, Req 32.9); its off-camera setup planner
    uses ``llm`` (the stage / CLI LLM client). Without Docker, a Hands_On_Lesson with
    demoable content fails with a clear error instead of silently re-reading the old shot
    list (other lessons read it as before). ``None`` only reads it; or a
    ``(slug, lesson_id) -> awaitable`` recorder.
    """
    from ddi_ai.visuals.pipeline import VisualLessonHooks

    recorder = demo_recorder
    unavailable: str | None = None
    if recorder == "auto":
        recorder = None
        if docker_available():
            from ddi_ai.agents.demo_engineer import DemoEngineer

            product = getattr(kit, "name", None)
            recorder = DemoEngineer(
                storage, sandbox_config=config.sandbox, llm=llm, product_name=product,
            ).build
        else:
            unavailable = "Docker is unavailable; the hands-on lesson's demos cannot be (re)recorded"
    return VisualLessonHooks(
        config, storage, kit=kit, producer=producer, frame_check=frame_checker, demo_recorder=recorder,
        demo_unavailable=unavailable,
    ).hooks()  # fmt: skip


HooksFactory = Callable[[AppConfig, FileStorage], Any]


def _visual_videos(
    config: AppConfig,
    ctx: PhaseContext,
    s: StageContext,
    hooks_factory: HooksFactory | None,
    llm_factory: Callable[[AppConfig, PhaseContext, str], Any] | None,
) -> dict[str, Any]:
    """``visuals.enabled``: plan, render, compose, gate and revise every lesson (Req 29-32).

    The Visual_Planner and its revisions use one stage LLM client whose tracker is the
    run's (metered for Program_Builder runs, task 10.7); the revision loop gets the same
    ceiling and meter through a :class:`~ddi_ai.visuals.revise.CostGate`. A Custom_Course
    lesson that still fails is marked ``quality_failed`` in the course manifest (Req 32.6).
    """
    from ddi_ai.visuals.pipeline import visual_cost_gate
    from ddi_ai.visuals.rerender import FAILED, REUSED, SKIPPED, build_default_pipeline, rerender_lesson

    llm = (llm_factory or _llm)(config, ctx, "visual planning")
    hooks = hooks_factory(config, s.storage) if hooks_factory is not None else visual_rerender_hooks(
        config, s.storage, demo_recorder=None,  # the demos stage has recorded them already
        kit=ctx.brand_kit,
    )
    pipeline = build_default_pipeline(config, s.storage, hooks, llm=llm)
    meter = getattr(ctx, "meter", None)
    pipeline.cost_gate = visual_cost_gate(llm, meter=meter, run_id=ctx.run.id if meter is not None else None)
    custom_course = meter is not None  # Program_Builder runs build the owner's Custom_Course
    max_per_beat = int(config.visuals.max_sentences_per_beat)

    async def one(lid: str) -> dict[str, Any]:
        outcome = await rerender_lesson(s.storage, s.slug, lid, pipeline, max_per_beat=max_per_beat)
        if outcome.status in (SKIPPED, FAILED):
            raise RuntimeError(outcome.review_message or outcome.error or outcome.status)
        render = outcome.render
        if custom_course and render is not None:
            from ddi_ai.publisher.packager import clear_lesson_status, mark_lesson_quality_failed

            if render.passed:
                clear_lesson_status(s.storage, s.slug, lid)
            else:
                mark_lesson_quality_failed(
                    s.storage, s.slug, lid, outcome=render.outcome, failing_beats=render.gate.failing_beats
                )
        return {
            "rendered": True,
            "reused": outcome.status == REUSED,
            "visual_gate": render.gate.result if render is not None else "reused",
            "revise_outcome": render.outcome if render is not None else None,
            "cost_usd": str(render.cost_usd) if render is not None else "0",
            "human_review": outcome.needs_human_review,
            "review_message": outcome.review_message,
        }

    out = run_items(s.lesson_ids, one)
    s.add_cost(_llm_cost(llm))
    return {**_log_reuse(s, "videos", out), "visuals": True}


def videos_stage(
    config: AppConfig,
    *,
    ffmpeg_check: Callable[[AppConfig], str | None] = ffmpeg_available,
    visual_hooks: HooksFactory | None = None,
    visual_llm: Callable[[AppConfig, PhaseContext, str], Any] | None = None,
) -> StageFactory:
    """Video Producer stage. With ``visuals.enabled`` the visual pipeline renders each lesson
    (``visual_hooks`` / ``visual_llm`` replace the lesson hooks / planner LLM, for tests);
    otherwise the slide-based Video Producer runs unchanged."""

    def factory(ctx: PhaseContext) -> Stage:
        animation = _animation_of(ctx)

        def stage(s: StageContext) -> dict[str, Any]:
            missing = ffmpeg_check(config)
            if missing:
                raise StageSkipped(f"ffmpeg unavailable ({missing}); videos not rendered")
            from ddi_ai.visuals.pipeline import visuals_enabled

            visual = visuals_enabled(config)
            note = _animation_note(s, animation, applied=not visual)
            if visual:
                return {**_visual_videos(config, ctx, s, visual_hooks, visual_llm), **note}
            from ddi_ai.agents.video_producer import VideoProducer

            producer = VideoProducer(s.storage, config.video, kit=_kit(ctx), branding=config.branding)

            anim_kw = {"animation": animation} if animation else {}

            def one(lid: str) -> dict[str, Any]:
                res = producer.produce(s.slug, lid, force=_force(config), **anim_kw)
                return {"rendered": True, "reused": bool(getattr(res, "reused", False)),
                        "warnings": [str(w) for w in getattr(res, "warnings", []) or []]}

            return {**_log_reuse(s, "videos", run_items(s.lesson_ids, one)), **note}

        return stage

    return factory


def _animation_of(ctx: PhaseContext) -> str | None:
    """``state["execute"]["animation"]`` recorded by the stage runner (None = no animation style)."""
    execute = ctx.state.get("execute") if isinstance(ctx.state, Mapping) else None
    value = execute.get("animation") if isinstance(execute, Mapping) else None
    return value if isinstance(value, str) and value else None


ANIMATION_DESCRIPTION = "animated GIF logo on title cards and outro, slow background motion, text fade-in"


def _animation_note(s: StageContext, animation: str | None, *, applied: bool = True) -> dict[str, Any]:
    """Videos summary entry for the run's animation style (``state["execute"]["animation"]``).

    ``applied`` is False for visual-pipeline lessons, which the slide renderer does not draw.
    """
    if not animation:
        return {}
    if not applied:
        msg = f"animation style {animation!r} applies to slide lessons only; visual lessons render unanimated"
        s.log(msg, level="WARNING", stage="videos")
        return {"animation": animation, "animation_applied": False}
    s.log(f"animation style {animation!r}: {ANIMATION_DESCRIPTION}", stage="videos")
    return {"animation": animation, "animation_style": ANIMATION_DESCRIPTION, "animation_applied": True}


def practice_exam_stage(config: AppConfig) -> StageFactory:
    """Certification prep (run param ``certification.enabled``): a question bank per season, then one
    timed practice exam drawn from the banks (``courses/<slug>/assessments/``)."""

    def factory(ctx: PhaseContext) -> Stage:
        def stage(s: StageContext) -> dict[str, Any]:
            from ddi_ai.agents.assessment_designer import AssessmentDesigner, build_practice_exam, save_practice_exam

            settings = config.execute.practice_exam
            exam_name = certification_exam_name(run_params(ctx)) or s.course.title
            llm = _llm(config, ctx, "practice exam")
            designer = AssessmentDesigner(llm)
            scripts = {lid: s.script(lid) for lid in s.lesson_ids}
            seasons = {season.id: season.number for season in s.course.seasons}
            banks: dict[str, Any] = {}

            async def one(season_id: str) -> dict[str, Any]:
                res = await designer.design_question_bank(
                    s.course, seasons[season_id], count=settings.bank_questions_per_season,
                    topic_map=s.topic_map, scripts=scripts, storage=s.storage, force=_force(config),
                )  # fmt: skip
                banks[season_id] = res.bank
                for w in res.warnings:
                    s.log(w, level="WARNING", stage=PRACTICE_EXAM_STAGE)
                return {"questions": len(res.bank.questions), "reused": res.reused}

            out = run_items(list(seasons), one)
            s.add_cost(_llm_cost(llm))
            summary = _log_reuse(s, PRACTICE_EXAM_STAGE, out)
            ordered = [banks[sid] for sid in seasons if sid in banks]
            if not ordered:
                return summary
            exam = build_practice_exam(
                s.course, ordered, exam_name=exam_name, question_count=settings.question_count,
                pass_mark=settings.pass_mark,
            )  # fmt: skip
            key = save_practice_exam(s.storage, exam)
            s.log(f"practice exam: {len(exam.questions)} questions, "
                  f"pass mark {exam.pass_mark:g}", stage=PRACTICE_EXAM_STAGE)  # fmt: skip
            return {**summary, "exam": key, "questions": len(exam.questions), "warnings": exam.warnings}

        return stage

    return factory


def thumbnails_stage(config: AppConfig) -> StageFactory:
    def factory(ctx: PhaseContext) -> Stage:
        def stage(s: StageContext) -> dict[str, Any]:
            from ddi_ai.agents.thumbnail_designer import ThumbnailDesigner
            from ddi_ai.image.generator import get_image_provider

            provider = get_image_provider(config)  # branded placeholder without a token
            designer = ThumbnailDesigner(provider, s.storage, kit=_kit(ctx))

            counts: dict[str, int] = {}

            async def all_() -> dict[str, Any]:
                batch = await designer.design_course(s.course, force=_force(config))
                counts.update(total=len(batch.items), reused=int(batch.reused))
                return {"count": len(batch.items), "reused": int(batch.reused),
                        "provider": getattr(provider, "name", None)}

            out = run_items(["course"], lambda _: all_())
            s.add_cost(designer.spent_usd)
            if counts:
                from ddi_ai.cache.reuse import reuse_line

                s.log(reuse_line("thumbnails", counts["reused"], counts["total"]), stage="thumbnails", **counts)
            return {**out, "spent_usd": designer.spent_usd, **counts}

        return stage

    return factory


def assessments_stage(config: AppConfig) -> StageFactory:
    def factory(ctx: PhaseContext) -> Stage:
        def stage(s: StageContext) -> dict[str, Any]:
            from ddi_ai.agents.assessment_designer import AssessmentDesigner

            llm = _llm(config, ctx, "assessments")
            designer = AssessmentDesigner(llm)
            scripts = {lid: s.script(lid) for lid in s.lesson_ids}
            seasons = {season.id: season.number for season in s.course.seasons}

            async def one(item: str) -> dict[str, Any]:
                if item == "capstone":
                    res = await designer.design_capstone(s.course, topic_map=s.topic_map, scripts=scripts,
                                                         storage=s.storage, force=_force(config))
                else:
                    res = await designer.design_season(s.course, seasons[item], topic_map=s.topic_map,
                                                       scripts=scripts, storage=s.storage, force=_force(config))
                return {"designed": True, "reused": bool(getattr(res, "reused", False))}

            out = run_items([*seasons, "capstone"], one)
            s.add_cost(_llm_cost(llm))
            return _log_reuse(s, "assessments", out)

        return stage

    return factory


def widgets_stage(config: AppConfig) -> StageFactory:
    def factory(ctx: PhaseContext) -> Stage:
        def stage(s: StageContext) -> dict[str, Any]:
            from ddi_ai.interactive.widget_specs import WidgetDesigner

            llm = _llm(config, ctx, "widgets")
            designer = WidgetDesigner(llm)
            lessons = {les.id: les for les in s.course.lessons if les.id in s.scripts}

            async def one(lid: str) -> dict[str, Any]:
                res = await designer.build(lessons[lid], course_slug=s.slug, course_title=s.course.title,
                                           script=s.script(lid), storage=s.storage, force=_force(config))
                return {"widgets": len(res.widgets.widgets), "llm_used": res.llm_used,
                        "reused": bool(getattr(res, "reused", False))}

            out = run_items(lessons, one)
            s.add_cost(_llm_cost(llm))
            return _log_reuse(s, "widgets", out)

        return stage

    return factory


def live_stage_factories(config: AppConfig) -> dict[str, StageFactory]:
    return {
        "sandboxes": sandboxes_stage(config),
        "demos": demos_stage(config),
        "videos": videos_stage(config),
        "thumbnails": thumbnails_stage(config),
        "assessments": assessments_stage(config),
        "practice_exam": practice_exam_stage(config),
        "widgets": widgets_stage(config),
    }


__all__ = [
    "LessonStageRunner",
    "Stage",
    "StageContext",
    "StageFactory",
    "StagePhaseError",
    "StageSkipped",
    "assessments_stage",
    "practice_exam_stage",
    "run_stage_names",
    "demos_stage",
    "docker_available",
    "ffmpeg_available",
    "live_stage_factories",
    "run_items",
    "run_lesson_filter",
    "sandboxes_stage",
    "thumbnails_stage",
    "videos_stage",
    "visual_rerender_hooks",
    "widgets_stage",
]
