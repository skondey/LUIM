"""Visual re-render of existing courses (paid-access task 18.18; Req 32.9, 32.10, 32.12, 32.15).

``ddi visuals rerender --course docker --course devops [--force-scripts]``
(:mod:`ddi_ai.cli.main`) runs :func:`rerender_course` once per course:

1. **Inputs.** Every lesson of the course (``spec/course.json`` plus any
   script on disk) needs its existing script (``scripts/<id>.json``), narration
   audio (``narration/<id>.wav``) and narration timing
   (``narration/<id>.timing.json``). A missing or unreadable input skips the
   lesson with no voice synthesis and no write, flags it for human review with
   the input named, and the run continues (Req 32.15).
2. **Beats.** Explanation_Beats come from :func:`ddi_ai.visuals.beats.delimit`
   (narration text unchanged apart from beat delimiters). Invalid beats fail
   the lesson before planning (Req 29.12).
3. **Demos.** The pipeline re-records real demos for the Demoable_Beats so
   they play under the existing narration. A failed recording is not fatal:
   the Visual_Planner falls back to a diagram and records ``demo_fallback``
   (Req 30.6).
4. **Plan.** The Visual_Planner is cached (Req 32.8): unchanged inputs give the
   stored Visual_Plan with no LLM call.
5. **Render only what changed.** A lesson is re-rendered when its Visual_Plan
   or render inputs changed (a fingerprint over the plan cache key, every
   Visual's rendered-Visual cache key from
   :func:`~ddi_ai.cache.render_cache.visual_render_cache_key` and the narration
   audio/timing hashes, compared with ``qa/<id>.rerender.json``), when it has no
   rendered video, or when its stored QA data fails the Visual_Gate
   (:func:`ddi_ai.visuals.gate.evaluate`). Every other lesson is reused.
6. **QA.** The Visual_Gate is re-run for the whole course
   (:func:`~ddi_ai.visuals.gate.check_visuals`) and the report
   ``qa/visual_rerender.json`` lists re-rendered, reused, skipped and failed
   lessons with the human-review flags.

``--force-scripts`` (Req 32.10) first shows :func:`estimate_force_scripts`
(LLM USD to 2 dp, ElevenLabs credits as a whole number) and starts only after
the operator types the confirmation phrase; the CLI has no ``--yes`` for it.
Declining changes nothing. Only scripts not yet written under the current
demo policy are rewritten (:func:`stale_script_ids`). The talk-only hands-on
lessons among them (:func:`stale_hands_on_ids`) are listed separately; when
the rewrite is declined they stay unpublished (QA demo-presence gate) with the
reason :data:`TALK_ONLY_DECLINED`.

A Hands_On_Lesson whose demos cannot be (re)recorded (no Docker) fails with
``demo_missing`` (:class:`DemoUnavailableError`) instead of silently reusing the
old shot list. Each lesson reports its recorded, reused and fallback demos.

Heavy dependencies sit behind :class:`LessonPipeline` so tests run offline.
:class:`DefaultLessonPipeline` composes the real pieces: the
:class:`~ddi_ai.visuals.planner.VisualPlanner`, a
:class:`~ddi_ai.cache.render_cache.RenderCache` keyed by
:class:`~ddi_ai.visuals.revise.RenderKey`, the gate, the frame-diff check and
:func:`~ddi_ai.visuals.revise.revise_lesson`. The lesson-specific stages
(Diagram_Renderer call, demo recording, MP4 composition under the existing
narration with :func:`ddi_ai.visuals.timeline.schedule`) come in as
:class:`LessonHooks` from the generation pipeline (task 18.17).
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import math
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, Literal, Protocol

from ddi_ai.cache.render_cache import RenderCache, mark_cache_status
from ddi_ai.llm.errors import LLMAccountError
from ddi_ai.models.base import utc_now
from ddi_ai.visuals.beats import Beat, delimit, narrated_sentences, validate
from ddi_ai.visuals.framecheck import framecheck_key
from ddi_ai.visuals.gate import VisualGateResult, check_visuals, evaluate, plan_key, timeline_key
from ddi_ai.visuals.planner import PlanVisual, RecordedDemo, VisualPlan

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.storage.files import FileStorage
    from ddi_ai.visuals.planner import VisualPlanner
    from ddi_ai.visuals.revise import CostGate

logger = logging.getLogger(__name__)

RERENDERED = "rerendered"
REUSED = "reused"
SKIPPED = "skipped"
FAILED = "failed"
LessonStatus = Literal["rerendered", "reused", "skipped", "failed"]

# Why a lesson is re-rendered.
NO_PREVIOUS_RENDER = "no_previous_render"
PLAN_CHANGED = "visual_plan_changed"
RENDER_INPUTS_CHANGED = "render_inputs_changed"
VIDEO_MISSING = "video_missing"
GATE_FAILED = "visual_gate_failed"

REPORT_NAME = "visual_rerender.json"
MANIFEST_SUFFIX = ".rerender.json"
BASE_PLAN_SUFFIX = ".visual_plan_base.json"

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,99}$")
_LESSON_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class RerenderError(RuntimeError):
    """The re-render cannot start (unknown course, pipeline not available)."""


class DemoUnavailableError(RerenderError):
    """A Hands_On_Lesson's demos cannot be (re)recorded here (e.g. Docker is unavailable).

    Not a per-beat fallback: :func:`rerender_lesson` fails the lesson with this reason instead of
    silently re-reading the old shot list (bugfix 2.27).
    """


# Reason a talk-only Hands_On_Lesson stays unpublished when the operator declines its script rewrite.
TALK_ONLY_DECLINED = "talk-only hands-on lesson; script rewrite declined"


# ================================================================ storage keys


def script_key(slug: str, lesson_id: str) -> str:
    return f"courses/{slug}/scripts/{lesson_id}.json"


def audio_key(slug: str, lesson_id: str) -> str:
    return f"courses/{slug}/narration/{lesson_id}.wav"


def narration_timing_key(slug: str, lesson_id: str) -> str:
    return f"courses/{slug}/narration/{lesson_id}.timing.json"


def video_key(slug: str, lesson_id: str) -> str:
    return f"courses/{slug}/videos/{lesson_id}.mp4"


def manifest_key(slug: str, lesson_id: str) -> str:
    """``qa/<id>.rerender.json``: the render-input fingerprint of the last visual render."""
    return f"courses/{slug}/qa/{lesson_id}{MANIFEST_SUFFIX}"


def base_plan_key(slug: str, lesson_id: str) -> str:
    """The planner's (pre-revision) Visual_Plan, kept so a revised plan does not cost a new LLM call."""
    return f"courses/{slug}/qa/{lesson_id}{BASE_PLAN_SUFFIX}"


def cache_status_key(slug: str, lesson_id: str) -> str:
    """``qa/<id>.visual_cache.json``: ``cache: reused|new`` of the plan and each rendered Visual."""
    return f"courses/{slug}/qa/{lesson_id}.visual_cache.json"


def report_key(slug: str) -> str:
    return f"courses/{slug}/qa/{REPORT_NAME}"


def check_slug(slug: str) -> str:
    if not isinstance(slug, str) or not _SLUG_RE.fullmatch(slug):
        raise RerenderError(f"invalid course slug {slug!r}")
    return slug


# ================================================================ inputs


@dataclass(frozen=True)
class MissingInput:
    """A lesson input that is missing or unreadable (Req 32.15)."""

    name: str  # "lesson script" | "narration audio" | "narration timing"
    key: str
    problem: Literal["missing", "unreadable"]

    @property
    def message(self) -> str:
        return f"{self.name} {self.problem} ({self.key})"


@dataclass(frozen=True)
class LessonInputs:
    """The existing script and narration of one lesson; nothing here is regenerated."""

    slug: str
    lesson_id: str
    script: Mapping[str, Any]
    timing: Mapping[str, Any]
    audio_sha256: str
    timing_sha256: str

    @property
    def script_key(self) -> str:
        return script_key(self.slug, self.lesson_id)

    @property
    def audio_key(self) -> str:
        return audio_key(self.slug, self.lesson_id)

    @property
    def timing_key(self) -> str:
        return narration_timing_key(self.slug, self.lesson_id)


def _read_json(storage: FileStorage, key: str) -> tuple[Any, bytes | None, str | None]:
    """``(data, raw, problem)``; ``problem`` is ``missing`` / ``unreadable`` or ``None``."""
    try:
        if not storage.exists(key):
            return None, None, "missing"
        raw = storage.read_bytes(key)
        return json.loads(raw.decode("utf-8")), raw, None
    except (OSError, ValueError, UnicodeDecodeError):
        return None, None, "unreadable"


def _audio_sha256(storage: FileStorage, key: str) -> tuple[str | None, str | None]:
    """``(sha256, problem)`` of a WAV file; a non-RIFF or header-only file is unreadable."""
    try:
        if not storage.exists(key):
            return None, "missing"
        digest = hashlib.sha256()
        size = 0
        head = b""
        with storage.open(key) as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                if not head:
                    head = chunk[:12]
                size += len(chunk)
                digest.update(chunk)
    except OSError:
        return None, "unreadable"
    if size <= 44 or not head.startswith(b"RIFF") or head[8:12] != b"WAVE":
        return None, "unreadable"
    return digest.hexdigest(), None


def load_inputs(storage: FileStorage, slug: str, lesson_id: str) -> tuple[LessonInputs | None, list[MissingInput]]:
    """The lesson's existing inputs, or every missing/unreadable one named (Req 32.15). Reads only."""
    missing: list[MissingInput] = []
    skey = script_key(slug, lesson_id)
    script, _, problem = _read_json(storage, skey)
    if problem is None and not (isinstance(script, Mapping) and isinstance(script.get("sections"), list)):
        problem = "unreadable"
    if problem is not None:
        missing.append(MissingInput("lesson script", skey, problem))  # type: ignore[arg-type]

    akey = audio_key(slug, lesson_id)
    audio_sha, problem = _audio_sha256(storage, akey)
    if problem is not None:
        missing.append(MissingInput("narration audio", akey, problem))  # type: ignore[arg-type]

    tkey = narration_timing_key(slug, lesson_id)
    timing, raw, problem = _read_json(storage, tkey)
    if problem is None and not isinstance(timing, Mapping):
        problem = "unreadable"
    if problem is not None:
        missing.append(MissingInput("narration timing", tkey, problem))  # type: ignore[arg-type]

    if missing:
        return None, missing
    assert raw is not None and audio_sha is not None
    return (
        LessonInputs(
            slug=slug, lesson_id=lesson_id, script=script, timing=timing,
            audio_sha256=audio_sha, timing_sha256=hashlib.sha256(raw).hexdigest(),
        ),
        [],
    )  # fmt: skip


def course_lesson_ids(storage: FileStorage, slug: str) -> list[str]:
    """Lessons of the course: ``spec/course.json`` order, then scripts on disk not in the spec."""
    ids: list[str] = []
    course, _, _ = _read_json(storage, f"courses/{slug}/spec/course.json")
    if isinstance(course, Mapping):
        for season in course.get("seasons") or []:
            if not isinstance(season, Mapping):
                continue
            for lesson in season.get("lessons") or []:
                lid = lesson.get("id") if isinstance(lesson, Mapping) else None
                if isinstance(lid, str) and _LESSON_RE.fullmatch(lid) and lid not in ids:
                    ids.append(lid)
    prefix = f"courses/{slug}/scripts/"
    try:
        keys = storage.list(f"courses/{slug}/scripts")
    except OSError:
        keys = []
    extra: list[str] = []
    for key in keys:
        rest = key[len(prefix):] if key.startswith(prefix) else ""
        if "/" in rest or not rest.endswith(".json"):
            continue  # translations live in sub-directories
        lid = rest[: -len(".json")]
        if _LESSON_RE.fullmatch(lid) and lid not in ids and lid not in extra:
            extra.append(lid)
    return ids + sorted(extra)


def course_exists(storage: FileStorage, slug: str) -> bool:
    try:
        return storage.exists(f"courses/{slug}/spec/course.json") or bool(course_lesson_ids(storage, slug))
    except OSError:
        return False


# ================================================================ pipeline port


@dataclass(frozen=True)
class LessonRender:
    """What one lesson render produced (after the targeted revision loop)."""

    gate: VisualGateResult
    outcome: str = "passed"  # revise outcome: passed | attempts_exhausted | cost_limit:<name> | ...
    rendered: tuple[str, ...] = ()  # Visual ids rendered anew
    reused: tuple[str, ...] = ()  # Visual ids taken from the render cache
    cost_usd: Decimal = Decimal(0)
    reason: str = ""

    @property
    def passed(self) -> bool:
        return self.gate.passed


class LessonPipeline(Protocol):
    """Per-lesson stages of the visual re-render (no voice synthesis anywhere)."""

    async def record_demos(self, inputs: LessonInputs, beats: Sequence[Beat]) -> Sequence[RecordedDemo]:
        """Record real demos for the Demoable_Beats (reusing recordings whose commands are unchanged)."""
        ...

    async def plan(self, inputs: LessonInputs, beats: Sequence[Beat], demos: Sequence[RecordedDemo]) -> VisualPlan:
        """The lesson's Visual_Plan (cached: no LLM call when inputs are unchanged)."""
        ...

    def render_fingerprint(self, inputs: LessonInputs, plan: VisualPlan, demos: Sequence[RecordedDemo]) -> str:
        """Fingerprint of everything the render reads (plan, rendered-Visual keys, narration)."""
        ...

    def stored_gate(self, inputs: LessonInputs) -> VisualGateResult:
        """The Visual_Gate of the lesson's stored render (see :func:`stored_gate`)."""
        ...

    async def render(
        self, inputs: LessonInputs, beats: Sequence[Beat], plan: VisualPlan, demos: Sequence[RecordedDemo]
    ) -> LessonRender:
        """Render the Visuals, compose the MP4 under the existing narration, gate and revise."""
        ...


# ================================================================ results


@dataclass(frozen=True)
class LessonOutcome:
    lesson_id: str
    status: LessonStatus
    reasons: tuple[str, ...] = ()  # why re-rendered
    missing: tuple[MissingInput, ...] = ()
    error: str | None = None
    render: LessonRender | None = None
    plan_cache: str | None = None  # reused | new
    demos: int = 0
    notes: tuple[str, ...] = ()
    # Demo segments recorded now / reused from an unchanged earlier recording, and Demoable_Beats
    # that fell back to a diagram (Visual_Plan demo_fallbacks).
    demos_recorded: int = 0
    demos_reused: int = 0
    demo_fallbacks: int = 0

    @property
    def demo_counts(self) -> str:
        return f"demos: {self.demos_recorded} recorded, {self.demos_reused} reused, {self.demo_fallbacks} fallback"

    @property
    def needs_human_review(self) -> bool:
        if self.status in (SKIPPED, FAILED):
            return True
        return self.render is not None and not self.render.passed

    @property
    def review_message(self) -> str | None:
        if self.status == SKIPPED:
            return "needs human review: skipped, " + "; ".join(m.message for m in self.missing)
        if self.status == FAILED:
            return f"needs human review: re-render failed: {self.error}"
        if self.render is not None and not self.render.passed:
            failing = ", ".join(self.render.gate.failing_beats) or "none"
            why = f"; {self.render.reason}" if self.render.reason else ""
            return (
                f"needs human review, kept unpublished: Visual_Gate still fails "
                f"(outcome {self.render.outcome}, failing beats: {failing}){why}"
            )
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "lesson_id": self.lesson_id,
            "status": self.status,
            "reasons": list(self.reasons),
            "missing": [{"input": m.name, "key": m.key, "problem": m.problem} for m in self.missing],
            "error": self.error,
            "plan_cache": self.plan_cache,
            "demos": self.demos,
            "demos_recorded": self.demos_recorded,
            "demos_reused": self.demos_reused,
            "demo_fallbacks": self.demo_fallbacks,
            "notes": list(self.notes),
            "human_review": self.needs_human_review,
            "review_message": self.review_message,
            "render": None if self.render is None else {
                "outcome": self.render.outcome,
                "gate": self.render.gate.to_dict(),
                "rendered": list(self.render.rendered),
                "reused": list(self.render.reused),
                "cost_usd": str(self.render.cost_usd),
            },
        }


@dataclass(frozen=True)
class CourseRerender:
    slug: str
    lessons: tuple[LessonOutcome, ...]
    visual_gate: tuple[VisualGateResult, ...] = ()

    def ids(self, status: str) -> list[str]:
        return [o.lesson_id for o in self.lessons if o.status == status]

    @property
    def rerendered(self) -> list[str]:
        return self.ids(RERENDERED)

    @property
    def reused(self) -> list[str]:
        return self.ids(REUSED)

    @property
    def skipped(self) -> list[str]:
        return self.ids(SKIPPED)

    @property
    def failed(self) -> list[str]:
        return self.ids(FAILED)

    @property
    def needs_human_review(self) -> list[LessonOutcome]:
        return [o for o in self.lessons if o.needs_human_review]

    def to_dict(self) -> dict[str, Any]:
        return {
            "course": self.slug,
            "generated_at": utc_now().isoformat(),
            "rerendered": self.rerendered,
            "reused": self.reused,
            "skipped": self.skipped,
            "failed": self.failed,
            "human_review": [
                {"lesson_id": o.lesson_id, "message": o.review_message} for o in self.needs_human_review
            ],
            "lessons": [o.to_dict() for o in self.lessons],
            "visual_gate": [g.to_dict() for g in self.visual_gate],
        }

    def lines(self) -> list[str]:
        """Plain-text summary for the CLI: which lessons were re-rendered and which were reused."""
        out = [
            f"{self.slug}: re-rendered {len(self.rerendered)}, reused {len(self.reused)}, "
            f"skipped {len(self.skipped)}, failed {len(self.failed)}"
        ]
        for o in self.lessons:
            if o.status == RERENDERED:
                gate = o.render.gate.result if o.render is not None else "?"
                demos = f"; {o.demo_counts}" if (o.demos_recorded or o.demos_reused or o.demo_fallbacks) else ""
                out.append(f"  re-rendered: {o.lesson_id} ({', '.join(o.reasons)}; Visual_Gate {gate}{demos})")
            elif o.status == REUSED:
                out.append(f"  reused: {o.lesson_id}")
        for o in self.lessons:
            message = o.review_message
            if message is not None:
                out.append(f"  {o.status}: {o.lesson_id} - {message}")
        return out


# ================================================================ the re-render


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _load_json(storage: FileStorage, key: str) -> Any:
    data, _, _ = _read_json(storage, key)
    return data


def _save_json(storage: FileStorage, key: str, data: Any) -> None:
    storage.save(key, (json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n").encode())


def _error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]


def stored_gate(storage: FileStorage, slug: str, lesson_id: str) -> VisualGateResult:
    """The Visual_Gate over the lesson's stored QA data (missing data fails, Req 32.13)."""
    return evaluate(
        lesson_id,
        _load_json(storage, timeline_key(slug, lesson_id)),
        _load_json(storage, plan_key(slug, lesson_id)),
        _load_json(storage, framecheck_key(slug, lesson_id)),
    )


def rerender_reasons(
    storage: FileStorage,
    slug: str,
    lesson_id: str,
    plan: VisualPlan,
    fingerprint: str,
    gate_check: Callable[[], VisualGateResult] | None = None,
) -> list[str]:
    """Why the lesson must be re-rendered; empty when the stored render can be reused.

    ``gate_check`` evaluates the Visual_Gate of the stored render (default :func:`stored_gate`);
    it only runs when nothing else already requires a re-render.
    """
    previous = _load_json(storage, manifest_key(slug, lesson_id))
    if not isinstance(previous, Mapping) or not isinstance(previous.get("fingerprint"), str):
        return [NO_PREVIOUS_RENDER]
    reasons: list[str] = []
    if previous["fingerprint"] != fingerprint:
        reasons.append(PLAN_CHANGED if previous.get("plan_cache_key") != plan.cache_key else RENDER_INPUTS_CHANGED)
    try:
        has_video = storage.exists(video_key(slug, lesson_id))
    except OSError:
        has_video = False
    if not has_video:
        reasons.append(VIDEO_MISSING)
    if not reasons:
        gate = gate_check() if gate_check is not None else stored_gate(storage, slug, lesson_id)
        if not gate.passed:
            reasons.append(GATE_FAILED)
    return reasons


async def rerender_lesson(
    storage: FileStorage,
    slug: str,
    lesson_id: str,
    pipeline: LessonPipeline,
    *,
    max_per_beat: int = 3,
) -> LessonOutcome:
    """Re-render one lesson if needed (see module docstring). Only :class:`LLMAccountError` propagates."""
    inputs, missing = load_inputs(storage, slug, lesson_id)
    if inputs is None:
        logger.warning("visual re-render %s/%s skipped: %s", slug, lesson_id, "; ".join(m.message for m in missing))
        return LessonOutcome(lesson_id, SKIPPED, missing=tuple(missing))

    try:
        beats = delimit(inputs.script, max_per_beat)
        violations = validate(beats, narrated_sentences(inputs.script), max_per_beat=max_per_beat)
    except ValueError as exc:
        return LessonOutcome(lesson_id, FAILED, error=f"invalid Explanation_Beats: {exc}")
    if violations:
        return LessonOutcome(
            lesson_id, FAILED, error="invalid Explanation_Beats: " + "; ".join(v.message for v in violations)
        )
    if not beats:
        return LessonOutcome(lesson_id, FAILED, error="the script has no narrated sentences")

    notes: list[str] = []
    try:
        demos = list(await pipeline.record_demos(inputs, beats))
    except LLMAccountError:
        raise
    except DemoUnavailableError as exc:  # hands-on lesson without its demos: a clear failure, no fallback
        logger.error("visual re-render %s/%s: %s", slug, lesson_id, exc)
        return LessonOutcome(lesson_id, FAILED, error=f"demo_missing: {exc}")
    except Exception as exc:  # noqa: BLE001 - Req 30.6: the planner falls back to diagrams
        logger.warning("visual re-render %s/%s: demo recording failed: %s", slug, lesson_id, exc)
        notes.append(f"demo recording failed ({_error(exc)}); Demoable_Beats fall back to diagrams")
        demos = []

    try:
        plan = await pipeline.plan(inputs, beats, demos)
        fingerprint = pipeline.render_fingerprint(inputs, plan, demos)
    except LLMAccountError:
        raise
    except Exception as exc:  # noqa: BLE001 - recorded per lesson; the course continues
        return LessonOutcome(lesson_id, FAILED, error=f"Visual planning failed: {_error(exc)}",
                             demos=len(demos), notes=tuple(notes))  # fmt: skip

    try:
        reasons = rerender_reasons(
            storage, slug, lesson_id, plan, fingerprint, gate_check=lambda: pipeline.stored_gate(inputs)
        )
    except Exception as exc:  # noqa: BLE001 - an unreadable stored render is re-rendered
        logger.warning("visual re-render %s/%s: stored Visual_Gate unreadable: %s", slug, lesson_id, exc)
        reasons = [GATE_FAILED]
    counts = _demo_counts(pipeline, lesson_id, demos, plan)
    if not reasons:
        return LessonOutcome(lesson_id, REUSED, plan_cache=plan.cache, demos=len(demos), notes=tuple(notes),
                             **counts)  # fmt: skip

    try:
        result = await pipeline.render(inputs, beats, plan, demos)
    except LLMAccountError:
        raise
    except Exception as exc:  # noqa: BLE001 - recorded per lesson; the course continues
        logger.error("visual re-render %s/%s failed: %s", slug, lesson_id, exc)
        return LessonOutcome(lesson_id, FAILED, reasons=tuple(reasons), error=_error(exc),
                             plan_cache=plan.cache, demos=len(demos), notes=tuple(notes), **counts)  # fmt: skip

    _save_json(storage, manifest_key(slug, lesson_id), {
        "fingerprint": fingerprint,
        "plan_cache_key": plan.cache_key,
        "gate": result.gate.result,
        "outcome": result.outcome,
        "rendered_at": utc_now().isoformat(),
    })  # fmt: skip
    return LessonOutcome(lesson_id, RERENDERED, reasons=tuple(reasons), render=result,
                         plan_cache=plan.cache, demos=len(demos), notes=tuple(notes), **counts)  # fmt: skip


def _demo_counts(pipeline: Any, lesson_id: str, demos: Sequence[RecordedDemo], plan: Any) -> dict[str, int]:
    """``demos_recorded`` / ``demos_reused`` / ``demo_fallbacks`` of a lesson for the report (2.27).

    The recorder's source comes from the pipeline's hooks when they report it (``demo_sources``:
    ``recorded`` now, ``reused`` unchanged, ``stored`` shot list read as is); segments of an
    unknown source count as reused.
    """
    hooks = getattr(pipeline, "hooks", None)
    owner = getattr(getattr(hooks, "record_demos", None), "__self__", None)
    sources = getattr(owner, "demo_sources", None)
    source = sources.get(lesson_id) if isinstance(sources, Mapping) else None
    usable = sum(1 for d in demos if getattr(d, "failure", None) is None)
    fallbacks = getattr(plan, "demo_fallbacks", None)
    return {
        "demos_recorded": usable if source == "recorded" else 0,
        "demos_reused": usable if source != "recorded" else 0,
        "demo_fallbacks": len(fallbacks) if isinstance(fallbacks, (list, tuple)) else 0,
    }


async def rerender_course(
    storage: FileStorage,
    slug: str,
    pipeline: LessonPipeline,
    *,
    max_per_beat: int = 3,
    lesson_ids: Sequence[str] | None = None,
    on_lesson: Callable[[LessonOutcome], None] | None = None,
) -> CourseRerender:
    """Re-render the Visuals of every lesson of ``slug`` that needs it; write the QA report."""
    check_slug(slug)
    ids = list(lesson_ids) if lesson_ids is not None else course_lesson_ids(storage, slug)
    outcomes: list[LessonOutcome] = []
    for lid in ids:
        outcome = await rerender_lesson(storage, slug, lid, pipeline, max_per_beat=max_per_beat)
        outcomes.append(outcome)
        if on_lesson is not None:
            on_lesson(outcome)
    try:
        gate_rows = check_visuals(storage, slug).lessons
    except Exception as exc:  # noqa: BLE001 - the per-lesson results above stand
        logger.error("Visual_Gate re-run for %s failed: %s", slug, exc)
        gate_rows = ()
    result = CourseRerender(slug, tuple(outcomes), tuple(gate_rows))
    _save_json(storage, report_key(slug), result.to_dict())
    return result


# ================================================================ --force-scripts


def _script_doc(storage: FileStorage, slug: str, lesson_id: str) -> Mapping[str, Any] | None:
    doc = _load_json(storage, script_key(slug, lesson_id))
    return doc if isinstance(doc, Mapping) else None


def is_demo_policy_stale(doc: Mapping[str, Any], target: float) -> bool:
    """A technical script written under another narrate-over-demo policy (same rule as SCRIPTS)."""
    from ddi_ai.agents.scriptwriter import demo_policy

    if not doc.get("technical") or doc.get("physical_skill"):
        return False  # non-technical lessons keep slides / illustrations: nothing to rewrite
    return str(doc.get("demo_policy") or "") != demo_policy(target)


def stale_script_ids(storage: FileStorage, slug: str, demo_target: float) -> list[str]:
    """Scripts of the course not yet written under the current demo policy (rewritten by --force-scripts)."""
    out: list[str] = []
    for lid in course_lesson_ids(storage, slug):
        doc = _script_doc(storage, slug, lid)
        if doc is not None and is_demo_policy_stale(doc, demo_target):
            out.append(lid)
    return out


def is_talk_only_hands_on(doc: Mapping[str, Any], target: float) -> bool:
    """A hands-on script to rewrite before its demos can be recorded (bugfix 2.24).

    A technical, non-physical-skill script of a ``hands-on`` lesson written under another demo
    policy (e.g. stored before narrate-over-demo, so its demo section is a slide). This is the
    rule SCRIPTS applies under ``force_scripts``, so a rewrite is never paid twice. A talk-only
    hands-on script already under the current policy is not rewritten again: it fails the QA
    demo-presence gate with its reason instead.
    """
    return str(doc.get("lesson_type") or "") == "hands-on" and is_demo_policy_stale(doc, target)


def stale_hands_on_ids(storage: FileStorage, slug: str, demo_target: float) -> list[str]:
    """Hands-on scripts of the course to rewrite so their demos are recorded (subset of :func:`stale_script_ids`)."""
    out: list[str] = []
    for lid in course_lesson_ids(storage, slug):
        doc = _script_doc(storage, slug, lid)
        if doc is not None and is_talk_only_hands_on(doc, demo_target):
            out.append(lid)
    return out


def narration_characters(doc: Mapping[str, Any]) -> int:
    return sum(
        len(str(s.get("narration") or "")) for s in doc.get("sections") or [] if isinstance(s, Mapping)
    )


#: ``(llm role, prompt tokens, completion tokens) -> USD`` for one call.
PriceFn = Callable[[str, int, int], Decimal]

#: Rough per-call sizes (upper-bound heuristics, ~4 characters per token).
SCRIPT_PROMPT_TOKENS = 8000
SCRIPT_CALLS = 2  # write + one demo rebalance
PLANNER_PROMPT_TOKENS = 4000
PLANNER_CALLS = 2  # plan + one regeneration
CHARS_PER_TOKEN = 4
#: ElevenLabs bills one credit per character for the standard models.
ELEVENLABS_CREDITS_PER_CHARACTER = 1.0


def _tokens(chars: int) -> int:
    return math.ceil(chars / CHARS_PER_TOKEN)


@dataclass(frozen=True)
class ForceScriptsEstimate:
    llm_usd: Decimal
    elevenlabs_credits: int
    scripts: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # slug -> lesson ids to rewrite

    @property
    def script_count(self) -> int:
        return sum(len(v) for v in self.scripts.values())

    @property
    def llm_usd_text(self) -> str:
        return format_usd(self.llm_usd)

    @property
    def credits_text(self) -> str:
        return format_credits(self.elevenlabs_credits)

    def lines(self) -> list[str]:
        out = [f"--force-scripts: {self.script_count} script(s) not written under the current demo policy"]
        for slug, ids in self.scripts.items():
            out.append(f"  {slug}: {', '.join(ids) if ids else 'none'}")
        out.append(f"Estimated LLM cost: {self.llm_usd_text}")
        out.append(f"Estimated ElevenLabs credits: {self.credits_text}")
        return out


def format_usd(amount: Decimal | float | int) -> str:
    """USD to two decimal places, e.g. ``$12.35``."""
    value = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"${value:.2f}"


def format_credits(credits: int | float | Decimal) -> str:
    """A whole number of credits (rounded up)."""
    return str(int(math.ceil(Decimal(str(credits)))))


def estimate_force_scripts(
    storage: FileStorage,
    slugs: Sequence[str],
    *,
    demo_target: float,
    price: PriceFn,
    credits_per_character: float = ELEVENLABS_CREDITS_PER_CHARACTER,
    hands_on_only: bool = False,
) -> ForceScriptsEstimate:
    """Cost of ``--force-scripts`` before anything runs (Req 32.10).

    For each stale script: the script rewrite calls, the Visual_Planner calls for
    the rewritten narration, and its narration characters re-synthesised.
    ``hands_on_only``: only the talk-only hands-on scripts (:func:`stale_hands_on_ids`).
    """
    usd = Decimal(0)
    chars = 0
    scripts: dict[str, tuple[str, ...]] = {}
    stale = stale_hands_on_ids if hands_on_only else stale_script_ids
    for slug in slugs:
        ids = stale(storage, slug, demo_target)
        scripts[slug] = tuple(ids)
        for lid in ids:
            doc = _script_doc(storage, slug, lid) or {}
            n = narration_characters(doc)
            doc_tokens = _tokens(len(json.dumps(doc, ensure_ascii=False)))
            usd += SCRIPT_CALLS * Decimal(str(price("scriptwriter", SCRIPT_PROMPT_TOKENS, doc_tokens)))
            usd += PLANNER_CALLS * Decimal(
                str(price("visual_planner", PLANNER_PROMPT_TOKENS + _tokens(n), 2 * _tokens(n)))
            )
            chars += n
    credits = int(math.ceil(chars * credits_per_character))
    return ForceScriptsEstimate(llm_usd=usd, elevenlabs_credits=credits, scripts=scripts)


def config_price_fn(config: Any) -> PriceFn:
    """:data:`PriceFn` from ``llm.router`` / ``llm.default_model`` and ``llm.pricing``."""
    from ddi_ai.llm.usage import estimate_cost, pricing_from_config

    pricing = pricing_from_config(config)
    llm = config.llm

    def price(role: str, prompt_tokens: int, completion_tokens: int) -> Decimal:
        route = (llm.router or {}).get(role)
        model = route.model if route is not None else llm.default_model
        cost, _ = estimate_cost(model, prompt_tokens, completion_tokens, pricing=pricing)
        return cost

    return price


def confirmation_phrase(slugs: Sequence[str]) -> str:
    """What the operator types to start ``--force-scripts``: the course slug(s), space-separated."""
    return " ".join(slugs)


def confirmed(typed: str | None, phrase: str) -> bool:
    return (typed or "").strip() == phrase


# ================================================================ default pipeline


RenderVisualFn = Callable[[LessonInputs, PlanVisual], str]
"""Render one Visual (Diagram_Renderer or demo segment) and return its stored output key."""

ComposeFn = Callable[[LessonInputs, VisualPlan, Mapping[str, str]], Mapping[str, Any] | Awaitable[Mapping[str, Any]]]
"""Compose the lesson MP4 from the rendered Visuals under the *existing* narration audio
(``timeline.schedule`` on the narration timing, no synthesis), store it and return the
timeline QA data (``Schedule.qa_data()``)."""

RecordDemosFn = Callable[[LessonInputs, Sequence[Beat]], Sequence[RecordedDemo] | Awaitable[Sequence[RecordedDemo]]]
"""Record (or reuse unchanged) sandbox demos for the lesson's Demoable_Beats."""

FrameCheckFn = Callable[[str, str, Sequence[Mapping[str, Any]]], Any]
"""``(slug, lesson_id, recorded events) -> frame-diff results`` (see :mod:`ddi_ai.visuals.framecheck`)."""

RenderKeyFactory = Callable[[LessonInputs, Sequence[RecordedDemo]], Callable[[PlanVisual], str | None]]
"""The lesson's rendered-Visual cache key (usually a :class:`~ddi_ai.visuals.revise.RenderKey`)."""


@dataclass(frozen=True)
class LessonHooks:
    """Lesson-specific stages supplied by the generation pipeline (task 18.17)."""

    render_visual: RenderVisualFn
    compose: ComposeFn
    record_demos: RecordDemosFn
    frame_checker: FrameCheckFn
    render_key: RenderKeyFactory


def lesson_render_fingerprint(
    inputs: LessonInputs, plan: VisualPlan, render_key: Callable[[PlanVisual], str | None]
) -> str:
    """sha256 over the plan cache key, each Visual's rendered-Visual key and the narration hashes."""
    visuals: dict[str, Any] = {}
    for pb in plan.beats:
        v = pb.visual
        if v is not None and v.visual_id not in visuals:
            visuals[v.visual_id] = render_key(v) or v.model_dump(mode="json")
    payload = {
        "plan": plan.cache_key,
        "beats": [[pb.beat_id, pb.visual.visual_id if pb.visual else None] for pb in plan.beats],
        "visuals": visuals,
        "audio": inputs.audio_sha256,
        "timing": inputs.timing_sha256,
    }
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


class DefaultLessonPipeline:
    """:class:`LessonPipeline` over the real Visual_Planner, render cache, gate and revision loop."""

    def __init__(
        self,
        *,
        storage: FileStorage,
        planner: VisualPlanner,
        hooks: LessonHooks,
        cache: RenderCache | None = None,
        max_revise_attempts: int = 2,
        cost_gate: CostGate | None = None,
    ) -> None:
        self.storage = storage
        self.planner = planner
        self.hooks = hooks
        self.cache = cache if cache is not None else RenderCache(storage)
        self.max_revise_attempts = max_revise_attempts
        self.cost_gate = cost_gate

    async def record_demos(self, inputs: LessonInputs, beats: Sequence[Beat]) -> Sequence[RecordedDemo]:
        return list(await _maybe_await(self.hooks.record_demos(inputs, beats)))

    def _stored_base(self, inputs: LessonInputs, key: str) -> VisualPlan | None:
        try:
            raw = self.storage.read_bytes(base_plan_key(inputs.slug, inputs.lesson_id))
            plan = VisualPlan.model_validate_json(raw)
        except (OSError, ValueError):
            return None
        if plan.cache_key != key or plan.failures:
            return None
        return plan.model_copy(update={"cache": "reused", "cost_usd": 0.0, "llm_calls": 0})

    async def plan(self, inputs: LessonInputs, beats: Sequence[Beat], demos: Sequence[RecordedDemo]) -> VisualPlan:
        key = self.planner.cache_key(inputs.lesson_id, beats, (), demos)
        base = self._stored_base(inputs, key)
        if base is not None:
            return base
        plan = await self.planner.plan(slug=inputs.slug, lesson_id=inputs.lesson_id, beats=beats, demos=demos)
        _save_json(self.storage, base_plan_key(inputs.slug, inputs.lesson_id), plan.model_dump(mode="json"))
        return plan

    def render_fingerprint(self, inputs: LessonInputs, plan: VisualPlan, demos: Sequence[RecordedDemo]) -> str:
        return lesson_render_fingerprint(inputs, plan, self.hooks.render_key(inputs, demos))

    def stored_gate(self, inputs: LessonInputs) -> VisualGateResult:
        return stored_gate(self.storage, inputs.slug, inputs.lesson_id)

    async def render(
        self, inputs: LessonInputs, beats: Sequence[Beat], plan: VisualPlan, demos: Sequence[RecordedDemo]
    ) -> LessonRender:
        from ddi_ai.visuals.revise import PlannerReplanner, revise_lesson

        slug, lid = inputs.slug, inputs.lesson_id
        key_fn = self.hooks.render_key(inputs, demos)
        qa: dict[str, Any] = {}
        mark_cache_status(qa, f"{lid}.visual_plan", reused=plan.cache == "reused")

        def render_one(visual: PlanVisual) -> str:
            return self.hooks.render_visual(inputs, visual)

        rendered: dict[str, str] = {}
        fresh: list[str] = []
        reused: list[str] = []
        for pb in plan.beats:
            visual = pb.visual
            if visual is None or visual.visual_id in rendered:
                continue
            ckey = key_fn(visual)
            try:
                if ckey:
                    output, hit = self.cache.render_or_reuse(ckey, lambda v=visual: render_one(v))
                else:
                    output, hit = render_one(visual), False
            except Exception as exc:  # noqa: BLE001 - its beats fail the gate and get revised
                logger.warning("visual re-render %s/%s: rendering %s failed: %s", slug, lid, visual.visual_id, exc)
                continue
            rendered[visual.visual_id] = output
            (reused if hit else fresh).append(visual.visual_id)
            mark_cache_status(qa, visual.visual_id, reused=hit)

        async def regate(current: VisualPlan, outputs: Mapping[str, str]) -> VisualGateResult:
            timeline = dict(await _maybe_await(self.hooks.compose(inputs, current, outputs)))
            _save_json(self.storage, timeline_key(slug, lid), timeline)
            _save_json(self.storage, plan_key(slug, lid), current.model_dump(mode="json"))
            events = timeline.get("events")
            checks = self.hooks.frame_checker(slug, lid, list(events) if isinstance(events, list) else [])
            rows = None if checks is None else [c.to_dict() if hasattr(c, "to_dict") else c for c in checks]
            if rows is not None:
                _save_json(self.storage, framecheck_key(slug, lid), rows)
            return evaluate(lid, timeline, current.model_dump(mode="json"), rows)

        gate = await regate(plan, rendered)
        result = await revise_lesson(
            lesson_id=lid, beats=beats, plan=plan, rendered=rendered, gate=gate,
            replanner=PlannerReplanner(self.planner, demos=demos), render=render_one, regate=regate,
            max_attempts=self.max_revise_attempts, cost_gate=self.cost_gate,
            render_key=key_fn, cache=self.cache, qa=qa,
        )  # fmt: skip
        for attempt in result.attempts:
            fresh += [v for v in attempt.rendered if v not in fresh]
            reused += [v for v in attempt.reused if v not in reused]
        # Req 32.8: cache: reused|new per Visual_Plan and rendered Visual, kept with the lesson's QA data.
        _save_json(self.storage, cache_status_key(slug, lid), qa)
        return LessonRender(
            gate=result.gate, outcome=result.outcome, rendered=tuple(fresh), reused=tuple(reused),
            cost_usd=Decimal(str(plan.cost_usd)) + result.cost_usd, reason=result.reason,
        )  # fmt: skip


def build_default_pipeline(config: Any, storage: FileStorage, hooks: LessonHooks, *, llm: Any = None) -> DefaultLessonPipeline:
    """The real pipeline: LLM Visual_Planner (Brand_Kit hash, ``visuals`` config) plus ``hooks``."""
    from ddi_ai.brand.kit import DEFAULT_KIT_PATH
    from ddi_ai.cache.render_cache import file_sha256
    from ddi_ai.visuals.planner import VisualPlanner

    if llm is None:
        from ddi_ai.llm.client import LLMClient

        llm = LLMClient(config)
    try:
        kit_sha = file_sha256(DEFAULT_KIT_PATH)
    except OSError as exc:
        raise RerenderError(f"Brand_Kit unreadable ({DEFAULT_KIT_PATH.name}): {type(exc).__name__}") from None
    visuals = getattr(config, "visuals", None)
    planner = VisualPlanner(
        llm, storage, brand_kit_sha256=kit_sha,
        visuals_config=visuals.model_dump(mode="json") if hasattr(visuals, "model_dump") else visuals,
    )  # fmt: skip
    return DefaultLessonPipeline(
        storage=storage, planner=planner, hooks=hooks,
        max_revise_attempts=int(getattr(visuals, "max_revise_attempts", 2)),
    )  # fmt: skip


__all__ = [
    "FAILED",
    "RERENDERED",
    "REUSED",
    "SKIPPED",
    "CourseRerender",
    "DefaultLessonPipeline",
    "ForceScriptsEstimate",
    "LessonHooks",
    "LessonInputs",
    "LessonOutcome",
    "LessonPipeline",
    "LessonRender",
    "MissingInput",
    "RerenderError",
    "build_default_pipeline",
    "TALK_ONLY_DECLINED",
    "DemoUnavailableError",
    "check_slug",
    "config_price_fn",
    "confirmation_phrase",
    "confirmed",
    "course_exists",
    "course_lesson_ids",
    "estimate_force_scripts",
    "format_credits",
    "format_usd",
    "lesson_render_fingerprint",
    "load_inputs",
    "rerender_course",
    "rerender_lesson",
    "rerender_reasons",
    "is_talk_only_hands_on",
    "stale_hands_on_ids",
    "stale_script_ids",
    "stored_gate",
]
