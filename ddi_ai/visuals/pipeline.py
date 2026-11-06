"""Visual-rich lectures in the generation pipeline (task 18.17; Req 29.2, 29.9, 31.17, 32.5, 32.7, 32.12).

Per lesson, behind ``visuals.enabled`` (off: the slide-based Video Producer
runs exactly as before)::

    beats -> narration -> demos -> Visual_Planner -> Diagram_Renderer / demo segments
          -> timeline.schedule -> MP4 + render events -> QA data -> Visual_Gate -> revise

The orchestration itself is :func:`ddi_ai.visuals.rerender.rerender_lesson`
over :class:`~ddi_ai.visuals.rerender.DefaultLessonPipeline` (plan cache,
render cache, gate and the targeted revision loop). This module supplies the
lesson-specific stages as :class:`~ddi_ai.visuals.rerender.LessonHooks`
(:class:`VisualLessonHooks`):

* ``record_demos``: optionally (re-)records the sandbox demos, then turns the
  Demo Engineer's ``demos/<id>/shotlist.json`` into
  :class:`~ddi_ai.visuals.planner.RecordedDemo` segments (real recordings only;
  the terminal output text comes from the recorded cast).
* ``render_visual``: diagram Visuals go through the Diagram_Renderer with the
  lesson palette and are stored content-addressed under
  ``courses/<slug>/visuals/<id>/<visual>.<sha12>/`` (keyframe PNGs +
  ``manifest.json``); demo Visuals store a manifest naming the recorded segment.
* ``compose``: rebuilds the lesson's ``NarrationTimeline`` from the narration
  timing file (exact when the narration was assembled with pacing, estimated
  per sentence for older narration), schedules the plan on it
  (:func:`ddi_ai.visuals.timeline.schedule`), composes the MP4 under the
  existing narration with the dwell holds inserted
  (:meth:`ddi_ai.agents.video_producer.VideoProducer.produce_visual`), writes
  the pacing QA data ``qa/<id>.pacing.json`` (non-demo Visuals are the slides
  of the pace-adjusted target duration, Req 29.9) and the lesson transcript,
  notes and alt text with each Visual's description at its beat (Req 31.17),
  and returns ``Schedule.qa_data()`` (stored as ``qa/<id>.timeline.json``).
* ``frame_checker``: the ffmpeg frame-diff check of the recorded changes
  against the stored MP4 (stored as ``qa/<id>.framecheck.json``, Req 32.4).
* ``render_key``: the rendered-Visual cache key (:class:`~ddi_ai.visuals.revise.RenderKey`).

Cost: planner and re-planner LLM calls use the stage's LLM client, whose
tracker is the run's (metered for Program_Builder runs); :func:`visual_cost_gate`
gives the revision loop the same run ceiling and billing meter (Req 32.5, 32.11).
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from ddi_ai.llm.errors import LLMAccountError
from ddi_ai.models.base import utc_now
from ddi_ai.video_pipeline.captions import split_sentences
from ddi_ai.visuals.beats import Beat, narrated_sentences
from ddi_ai.visuals.gate import plan_key
from ddi_ai.visuals.layout import Rect
from ddi_ai.visuals.planner import PlanVisual, RecordedDemo, VisualPlan
from ddi_ai.visuals.revise import CostGate, RenderKey
from ddi_ai.visuals.timeline import DEMO_TYPE, TimelinePlan

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.storage.files import FileStorage
    from ddi_ai.visuals.rerender import LessonHooks, LessonInputs
    from ddi_ai.voice_engine.narration import NarrationTimeline

logger = logging.getLogger(__name__)

VISUALS_DIR = "visuals"
MANIFEST_NAME = "manifest.json"
_OUTPUT_CHARS = 2000
_DIGEST_CHARS = 12


class VisualPipelineError(RuntimeError):
    """A lesson stage of the visual pipeline cannot run (missing recording, nothing rendered, ...)."""


def visuals_enabled(config: Any) -> bool:
    """``visuals.enabled``; configs without a ``visuals`` section keep the slide pipeline."""
    return bool(getattr(getattr(config, "visuals", None), "enabled", False))


# ================================================================ storage keys


def visuals_prefix(slug: str, lesson_id: str) -> str:
    return f"courses/{slug}/{VISUALS_DIR}/{lesson_id}"


def transcript_key(slug: str, lesson_id: str) -> str:
    """``courses/<slug>/transcripts/<id>.md``: narration by beat with each Visual's description."""
    return f"courses/{slug}/transcripts/{lesson_id}.md"


def notes_key(slug: str, lesson_id: str) -> str:
    """``courses/<slug>/notes/<id>.md``: lesson notes with a figure note per Visual."""
    return f"courses/{slug}/notes/{lesson_id}.md"


def alt_text_key(slug: str, lesson_id: str) -> str:
    """``courses/<slug>/visuals/<id>/alt_text.json``: the alt text of every Visual."""
    return f"{visuals_prefix(slug, lesson_id)}/alt_text.json"


def shotlist_key(slug: str, lesson_id: str) -> str:
    return f"courses/{slug}/demos/{lesson_id}/shotlist.json"


def _load_json(storage: FileStorage, key: str) -> Any:
    try:
        if not storage.exists(key):
            return None
        return json.loads(storage.read_bytes(key).decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _save_json(storage: FileStorage, key: str, data: Any) -> str:
    text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n"
    return storage.save(key, text.encode("utf-8"))


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


# ================================================================ narration


def lesson_narration(timing: Mapping[str, Any], script: Any, *, pace: Any = None) -> NarrationTimeline:
    """The lesson's ``NarrationTimeline``: stored by paced assembly, else estimated per sentence."""
    from ddi_ai.voice_engine.narration import estimate_timeline, timeline_from_dict

    stored = timing.get("narration_timeline")
    if isinstance(stored, Mapping):
        return timeline_from_dict(stored, script)
    return estimate_timeline(timing, script, pace=pace)


# ================================================================ recorded demos


def _cast_output(text: str, end_s: float) -> str:
    """Terminal text on screen at ``end_s`` of a recorded cast (real output only)."""
    from ddi_ai.video_pipeline.compositor import CastError, cast_timeline, snapshot_lines

    try:
        tl = cast_timeline(text)
    except CastError:
        return ""
    snap = tl.states[tl.state_at(int(round(end_s * tl.fps)))][1]
    lines = [ln for ln in snapshot_lines(snap) if ln.strip()]
    return "\n".join(lines)[-_OUTPUT_CHARS:]


def demo_shots(storage: FileStorage, slug: str, lesson_id: str) -> dict[str, dict[str, Any]]:
    """Shots of the lesson's demo shot list by shot id, with ``key`` (recording storage key)."""
    doc = _load_json(storage, shotlist_key(slug, lesson_id))
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(doc, Mapping):
        return out
    prefix = f"courses/{slug}/demos/{lesson_id}"
    for shot in doc.get("shots") or ():
        if not isinstance(shot, Mapping) or not shot.get("id"):
            continue
        source = shot.get("source")
        out[str(shot["id"])] = {**shot, "key": f"{prefix}/{source}" if source else None}
    return out


def recorded_demos(storage: FileStorage, slug: str, lesson_id: str) -> list[RecordedDemo]:
    """The lesson's recorded demo segments (Req 30.4, 30.6); a missing recording has zero duration."""
    demos: list[RecordedDemo] = []
    casts: dict[str, str] = {}
    for sid, shot in demo_shots(storage, slug, lesson_id).items():
        kind = "browser" if shot.get("kind") == "browser" else "terminal"
        key = shot.get("key")
        start = float(shot.get("media_start_seconds") or 0.0)
        end = float(shot.get("media_end_seconds") or start)
        try:
            present = bool(key) and storage.exists(key)
        except OSError:
            present = False
        failed = bool(shot.get("failed"))
        exit_code = shot.get("exit_code")
        output = ""
        if present and kind == "terminal":
            if key not in casts:
                try:
                    casts[key] = storage.read_bytes(key).decode("utf-8")
                except (OSError, UnicodeDecodeError):
                    casts[key] = ""
            output = _cast_output(casts[key], end) if casts[key] else ""
        demos.append(
            RecordedDemo(
                segment_id=sid,
                command=str(shot.get("label") or ""),
                kind=kind,  # type: ignore[arg-type]
                exit_status=int(exit_code) if isinstance(exit_code, int) else (1 if failed else 0),
                output=output,
                duration_s=max(0.0, end - start) if present else 0.0,
                start_s=start,
                timed_out=shot.get("status") == "timed_out",
                reached=not failed,
            )
        )
    return demos


# ================================================================ beats and descriptions


def plan_beats(plan: VisualPlan, script: Any) -> list[Beat]:
    """The Explanation_Beats of ``plan`` (ids and sentences from the plan, text from the script)."""
    sentences = {s.index: s for s in narrated_sentences(script)}
    out: list[Beat] = []
    for pb in plan.beats:
        idx = tuple(i for i in pb.sentences if i in sentences)
        if idx:
            out.append(Beat(pb.beat_id, sentences[idx[0]].section_id, idx, " ".join(sentences[i].text for i in idx)))
    return out


@dataclass(frozen=True)
class BeatText:
    beat_id: str
    section_id: str
    narration: str
    visual_id: str | None
    visual_type: str | None
    description: str | None  # set on the beat where a non-demo Visual first appears


def beat_texts(plan: VisualPlan, script: Any) -> list[BeatText]:
    """Each beat's narration and the description of the Visual that appears at it (Req 31.17)."""
    beats = {b.id: b for b in plan_beats(plan, script)}
    out: list[BeatText] = []
    prev: str | None = None
    for pb in plan.beats:
        beat = beats.get(pb.beat_id)
        if beat is None:
            continue
        v = pb.visual
        vid = v.visual_id if v is not None else None
        new = vid is not None and vid != prev
        desc = (pb.description or "").strip() or None
        out.append(
            BeatText(
                beat_id=pb.beat_id, section_id=beat.section_id, narration=beat.text, visual_id=vid,
                visual_type=v.type if v is not None else None,
                description=desc if new and v is not None and v.type != DEMO_TYPE else None,
            )
        )  # fmt: skip
        prev = vid
    return out


def alt_texts(plan: VisualPlan) -> list[dict[str, Any]]:
    """Alt text of every non-demo Visual: its description (Req 31.17), with the beats it spans."""
    rows: dict[str, dict[str, Any]] = {}
    for pb in plan.beats:
        v = pb.visual
        if v is None or v.type == DEMO_TYPE:
            continue
        row = rows.setdefault(v.visual_id, {"visual_id": v.visual_id, "type": v.type, "beat_ids": [], "alt_text": ""})
        row["beat_ids"].append(pb.beat_id)
        if not row["alt_text"] and (pb.description or "").strip():
            row["alt_text"] = pb.description.strip()  # type: ignore[union-attr]
    return list(rows.values())


def _section_titles(script: Any) -> dict[str, str]:
    titles: dict[str, str] = {}
    for s in _field(script, "sections") or ():
        sid = str(_field(s, "id"))
        kind = str(_field(s, "section") or "section").replace("_", " ")
        titles[sid] = kind[:1].upper() + kind[1:]
    return titles


def render_transcript(script: Any, plan: VisualPlan) -> str:
    """Markdown transcript: narration by beat, each Visual's description where it appears."""
    title = str(_field(script, "lesson_title") or _field(script, "lesson_id") or "Lesson")
    titles = _section_titles(script)
    lines = [f"# {title}: transcript", ""]
    section: str | None = None
    for bt in beat_texts(plan, script):
        if bt.section_id != section:
            section = bt.section_id
            lines += [f"## {titles.get(section, section)}", ""]
        if bt.description:
            lines += [f"[Visual: {bt.description}]", ""]
        lines += [bt.narration, ""]
    return "\n".join(lines).rstrip() + "\n"


def render_notes(script: Any, plan: VisualPlan) -> str:
    """Markdown lesson notes: one point per beat and a figure note per Visual at its beat."""
    title = str(_field(script, "lesson_title") or _field(script, "lesson_id") or "Lesson")
    titles = _section_titles(script)
    lines = [f"# {title}: lesson notes", ""]
    section: str | None = None
    for bt in beat_texts(plan, script):
        if bt.section_id != section:
            if section is not None:
                lines.append("")
            section = bt.section_id
            lines += [f"## {titles.get(section, section)}", ""]
        sentences = split_sentences(bt.narration)
        lines.append(f"- {sentences[0] if sentences else bt.narration}")
        if bt.description:
            lines.append(f"  - Figure ({bt.visual_type}): {bt.description}")
    return "\n".join(lines).rstrip() + "\n"


def write_lesson_texts(storage: FileStorage, slug: str, lesson_id: str, script: Any, plan: VisualPlan) -> list[str]:
    """Write the transcript, notes and alt text of the lesson; returns the keys written."""
    return [
        storage.save(transcript_key(slug, lesson_id), render_transcript(script, plan).encode("utf-8")),
        storage.save(notes_key(slug, lesson_id), render_notes(script, plan).encode("utf-8")),
        _save_json(storage, alt_text_key(slug, lesson_id), {"lesson_id": lesson_id, "visuals": alt_texts(plan)}),
    ]


# ================================================================ stored rendered Visuals


def _rect(r: Any) -> dict[str, int]:
    return {"x": int(r.x), "y": int(r.y), "w": int(r.w), "h": int(r.h)}


def _to_rect(d: Mapping[str, Any]) -> Rect:
    return Rect(int(d["x"]), int(d["y"]), int(d["w"]), int(d["h"]))


def save_rendered_visual(storage: FileStorage, slug: str, lesson_id: str, rendered: Any) -> str:
    """Store a :class:`~ddi_ai.visuals.renderer.RenderedVisual` content-addressed; returns its manifest key."""
    digest = hashlib.sha256()
    for png in rendered.pngs:
        digest.update(_digest(png).encode("ascii"))
    folder = f"{visuals_prefix(slug, lesson_id)}/{rendered.visual_id}.{digest.hexdigest()[:_DIGEST_CHARS]}"
    frames = []
    for kf in rendered.keyframes:
        key = storage.save(f"{folder}/k{kf.index:03d}.png", kf.png)
        step = kf.state.step
        frames.append({
            "key": key, "index": kf.index, "action": step.action if step is not None else None,
            "luminance_delta": kf.luminance_delta, "changed_area": kf.changed_area,
        })  # fmt: skip
    lay = rendered.layout
    manifest = {
        "kind": "diagram",
        "visual_id": rendered.visual_id,
        "width": rendered.width,
        "height": rendered.height,
        "keyframes": frames,
        "region": _rect(lay.region),
        "elements": [{"id": e.id, "rect": _rect(e.rect)} for e in lay.elements],
        "code_blocks": [{"id": b.id, "rect": _rect(b.rect)} for b in lay.code_blocks],
        "qa": rendered.qa_data(),
    }
    return _save_json(storage, f"{folder}/{MANIFEST_NAME}", manifest)


@dataclass(frozen=True)
class _Placed:
    id: str
    rect: Rect


@dataclass(frozen=True)
class _StoredLayout:
    region: Rect
    elements: tuple[_Placed, ...]
    code_blocks: tuple[_Placed, ...]


@dataclass(frozen=True)
class _StoredKeyframe:
    index: int
    state: Any
    luminance_delta: float
    changed_area: float


@dataclass(frozen=True)
class StoredVisual:
    """What :func:`~ddi_ai.visuals.timeline.schedule` reads of a rendered Visual, from its manifest."""

    visual_id: str
    layout: _StoredLayout
    keyframes: tuple[_StoredKeyframe, ...]
    keys: tuple[str, ...]  # keyframe PNG storage keys, keyframe order

    @classmethod
    def from_manifest(cls, data: Mapping[str, Any]) -> StoredVisual:
        frames = sorted(data["keyframes"], key=lambda k: int(k["index"]))
        return cls(
            visual_id=str(data["visual_id"]),
            layout=_StoredLayout(
                region=_to_rect(data["region"]),
                elements=tuple(_Placed(str(e["id"]), _to_rect(e["rect"])) for e in data.get("elements") or ()),
                code_blocks=tuple(_Placed(str(b["id"]), _to_rect(b["rect"])) for b in data.get("code_blocks") or ()),
            ),
            keyframes=tuple(
                _StoredKeyframe(
                    int(k["index"]),
                    SimpleNamespace(step=SimpleNamespace(action=k["action"]) if k.get("action") else None),
                    float(k.get("luminance_delta") or 0.0),
                    float(k.get("changed_area") or 0.0),
                )
                for k in frames
            ),
            keys=tuple(str(k["key"]) for k in frames),
        )


# ================================================================ cost gate


@dataclass
class CeilingBudget:
    """:class:`~ddi_ai.visuals.revise.RunBudget` over the run tracker's per-run ceiling only.

    The billing meter of a metered tracker is asked separately (:class:`MeterGate`), so a
    refusal is reported as ``cost_limit:<cap>`` instead of stopping the run.
    """

    tracker: Any

    def check(self, estimated_usd: Decimal) -> None:
        from ddi_ai.llm.usage import UsageTracker

        if isinstance(self.tracker, UsageTracker):
            UsageTracker.check(self.tracker, estimated_usd)  # the ceiling, not the meter hook
        elif self.tracker is not None and hasattr(self.tracker, "check"):
            self.tracker.check(estimated_usd)


@dataclass(frozen=True)
class _Decision:
    proceed: bool
    cap: Any = None
    reason: str = ""


class MeterGate:
    """:class:`~ddi_ai.visuals.revise.ProgramMeter` over the orchestrator's synchronous ``RunMeter``.

    ``record_cost`` is a no-op: every planner call is already recorded on the meter by the
    run's ``MeteredUsageTracker``, so recording the attempt again would count it twice.
    """

    def __init__(self, run_meter: Any) -> None:
        self.run_meter = run_meter

    async def before_billable_step(self, run_id: object, step_estimate: object) -> _Decision:
        from ddi_ai.billing.run_meter import BillingPaused, BillingStopped

        try:
            await asyncio.to_thread(self.run_meter.before_step, run_id, step_estimate)
        except BillingPaused as exc:  # reserved Credits used up (Req 11.5)
            return _Decision(False, None, exc.reason)
        except BillingStopped as exc:
            if exc.cap_name:  # a monthly cap refuses (Req 11.6, 11.11)
                return _Decision(False, SimpleNamespace(name=exc.cap_name), exc.reason)
            raise  # settled run or unreachable meter: fail closed
        return _Decision(True)

    async def record_cost(self, run_id: object, usd: object) -> None:
        return None


def visual_cost_gate(llm: Any, *, meter: Any = None, run_id: object = None) -> CostGate:
    """The revision loop's cost limits: the run ceiling of ``llm``'s tracker and the run's meter."""
    tracker = getattr(llm, "usage", None)
    metered = meter is not None and run_id is not None
    return CostGate(
        budget=CeilingBudget(tracker) if tracker is not None else None,
        meter=MeterGate(meter) if metered else None,
        run_id=run_id if metered else None,
    )


# ================================================================ lesson hooks


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


RecorderFn = Callable[[str, str], Any]
"""``(slug, lesson_id)`` -> (awaitable) demo recording, e.g. ``DemoEngineer.build``."""


@dataclass
class VisualLessonHooks:
    """The lesson stages of the visual pipeline (see module docstring)."""

    config: Any
    storage: FileStorage
    kit: Any = None  # BrandKit; None = discovery/brand_kit.json
    producer: Any = None  # VideoProducer; None = built on first compose
    runner: Any = None  # FFmpegRunner for the default producer
    pace: Any = None  # ResolvedPace; None = resolved from config
    frame_check: Callable[[str, str, Sequence[Mapping[str, Any]]], Any] | None = None
    demo_recorder: RecorderFn | None = None
    # Why demos cannot be (re)recorded here (e.g. Docker unavailable): a Hands_On_Lesson with
    # demoable content then fails with this reason instead of re-reading its old shot list.
    demo_unavailable: str | None = None
    # lesson id -> "recorded" | "reused" | "stored" (shot list read as is), for the re-render report.
    demo_sources: dict[str, str] = field(default_factory=dict, init=False, repr=False)
    _kit: Any = field(default=None, init=False, repr=False)
    _kit_sha: str | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.pace is None:
            from ddi_ai.config.schema import PacingSection

            if isinstance(getattr(self.config, "pacing", None), PacingSection):
                from ddi_ai.pacing.profile import resolve_pace

                self.pace = resolve_pace(self.config)

    # ------------------------------------------------------------ shared pieces

    @property
    def visuals(self) -> Any:
        return getattr(self.config, "visuals", None)

    def brand_kit(self) -> Any:
        """The Brand_Kit, or :class:`~ddi_ai.visuals.palette.BrandKitError` (Req 31.20)."""
        if self._kit is None:
            from ddi_ai.visuals.palette import load_kit

            self._kit = load_kit(self.kit)
        return self._kit

    def brand_kit_sha256(self) -> str:
        if self._kit_sha is None:
            if self.kit is None:
                from ddi_ai.brand.kit import DEFAULT_KIT_PATH
                from ddi_ai.cache.render_cache import file_sha256

                try:
                    self._kit_sha = file_sha256(DEFAULT_KIT_PATH)
                except OSError:
                    self._kit_sha = ""
            else:
                kit = self.brand_kit()
                self._kit_sha = _digest(json.dumps(kit.model_dump(mode="json"), sort_keys=True).encode("utf-8"))
        return self._kit_sha

    def video_producer(self) -> Any:
        if self.producer is None:
            from ddi_ai.agents.video_producer import VideoProducer

            video = getattr(self.config, "video", None)
            self.producer = VideoProducer(self.storage, video, kit=self.brand_kit(), runner=self.runner, pace=self.pace)
        return self.producer

    def _resolution(self) -> tuple[int, int]:
        settings = getattr(self.producer, "settings", None)  # no producer built here (ffmpeg not needed)
        if settings is not None:
            return int(settings.width), int(settings.height)
        from ddi_ai.video_pipeline.ffmpeg import EncodeSettings

        s = EncodeSettings.from_config(getattr(self.config, "video", None))
        return s.width, s.height

    def _theme(self, script: Any) -> str | None:
        domain = _field(script, "domain")
        themes = getattr(self.brand_kit(), "subject_themes", {}) or {}
        return str(domain) if domain and domain in themes else None

    def _lesson_categories(self, slug: str, lesson_id: str) -> dict[str, tuple[Any, ...]]:
        """Element categories per diagram Visual of the lesson's stored Visual_Plan, in lesson order.

        The palette is assigned over the whole lesson, so a category keeps one colour,
        shape and legend entry in every Visual (Req 31.5, 31.7).
        """
        from ddi_ai.visuals.spec.model import DiagramSpecError
        from ddi_ai.visuals.spec.parser import parse

        doc = _load_json(self.storage, plan_key(slug, lesson_id))
        out: dict[str, tuple[Any, ...]] = {}
        if not isinstance(doc, Mapping):
            return out
        for pb in doc.get("beats") or ():
            v = pb.get("visual") if isinstance(pb, Mapping) else None
            if not isinstance(v, Mapping) or v.get("type") == DEMO_TYPE or not v.get("spec"):
                continue
            vid = str(v.get("visual_id"))
            if vid in out:
                continue
            try:
                out[vid] = tuple(parse(str(v["spec"])).categories)
            except DiagramSpecError:
                continue
        return out

    # ------------------------------------------------------------ LessonHooks

    def render_key(self, inputs: LessonInputs, demos: Sequence[RecordedDemo]) -> Callable[[PlanVisual], str | None]:
        """:class:`RenderKey` of the lesson (Req 32.8): Brand_Kit, identity, resolution, motion, pacing."""
        from ddi_ai.agents.video_producer import RENDER_VERSION
        from ddi_ai.visuals.renderer import RENDERER_VERSION

        shots = demo_shots(self.storage, inputs.slug, inputs.lesson_id)
        casts: dict[str, str] = {}
        for d in demos:
            key = (shots.get(d.segment_id) or {}).get("key")
            try:
                if key and self.storage.exists(key):
                    casts[d.segment_id] = _digest(self.storage.read_bytes(key))
            except OSError:
                continue
        visuals = self.visuals
        identity = json.dumps({
            "domain": _field(inputs.script, "domain"),
            "course": _field(inputs.script, "course_title"),
            "renderer_version": RENDERER_VERSION,
            "caption_safe_area_pct": getattr(visuals, "caption_safe_area_pct", None),
            "palette": [[vid, [c.id for c in cats]]
                        for vid, cats in self._lesson_categories(inputs.slug, inputs.lesson_id).items()],
        }, sort_keys=True)  # fmt: skip
        pace = self.pace.to_dict() if hasattr(self.pace, "to_dict") else (self.pace or {})
        w, h = self._resolution()
        return RenderKey(
            brand_kit_sha256=self.brand_kit_sha256(),
            visual_identity=identity,
            resolution=f"{w}x{h}",
            reduced_motion=bool(getattr(visuals, "reduced_motion", False)),
            pacing_fingerprint=_digest(json.dumps(pace, sort_keys=True, default=str).encode("utf-8")),
            render_version=RENDER_VERSION,
            demo_casts=casts,
        )

    def render_visual(self, inputs: LessonInputs, visual: PlanVisual) -> str:
        """Render one Visual and return its stored manifest key."""
        slug, lid = inputs.slug, inputs.lesson_id
        if visual.type == DEMO_TYPE:
            ref = visual.demo_ref
            shot = demo_shots(self.storage, slug, lid).get(ref.segment_id) if ref is not None else None
            if ref is None or shot is None or not shot.get("key"):
                raise VisualPipelineError(f"demo Visual {visual.visual_id}: no recorded segment to show")
            doc = {
                "kind": "demo", "visual_id": visual.visual_id, "segment_id": ref.segment_id,
                "shot_kind": "browser" if shot.get("kind") == "browser" else "terminal",
                "source": shot["key"], "start_s": ref.start_s, "end_s": ref.end_s,
                "label": str(shot.get("label") or ""), "bbox": shot.get("bbox"),
            }  # fmt: skip
            sha = _digest(json.dumps(doc, sort_keys=True).encode("utf-8"))[:_DIGEST_CHARS]
            return _save_json(self.storage, f"{visuals_prefix(slug, lid)}/{visual.visual_id}.{sha}.demo.json", doc)

        from ddi_ai.video_pipeline.slides import SlideStyle
        from ddi_ai.visuals.layout import LayoutSettings, TextMeasurer
        from ddi_ai.visuals.palette import lesson_palette
        from ddi_ai.visuals.renderer import render_visual
        from ddi_ai.visuals.spec.parser import parse

        model = parse(visual.spec or "")
        kit = self.brand_kit()
        script = inputs.script
        lesson = self._lesson_categories(slug, lid)
        lesson[model.visual_id] = tuple(model.categories)  # a re-planned Visual replaces its stored entry
        palette = lesson_palette(kit, self._theme(script), lesson)
        style = SlideStyle.from_kit(kit, domain=_field(script, "domain"), program_name=_field(script, "course_title"))
        w, h = self._resolution()
        settings = LayoutSettings.from_config(self.config, width=w, height=h)
        rendered = render_visual(model, palette, kit, style=style, settings=settings, measurer=TextMeasurer(style.fonts))
        return save_rendered_visual(self.storage, slug, lid, rendered)

    async def record_demos(self, inputs: LessonInputs, beats: Sequence[Beat]) -> list[RecordedDemo]:
        """(Re-)record the sandbox demos when a recorder is set, then read the recorded segments.

        With ``demo_unavailable`` set (no recorder possible), a Hands_On_Lesson with demoable content
        raises :class:`~ddi_ai.visuals.rerender.DemoUnavailableError` naming the cause.
        """
        source = "stored"
        if self.demo_recorder is not None:
            try:
                result = await _maybe_await(self.demo_recorder(inputs.slug, inputs.lesson_id))
            except LLMAccountError:
                raise
            except Exception as exc:  # noqa: BLE001 - Req 30.6: the planner falls back to diagrams
                logger.warning("visuals %s/%s: demo recording failed: %s", inputs.slug, inputs.lesson_id, exc)
            else:
                if result is not None:
                    source = "reused" if getattr(result, "reused", False) else "recorded"
        elif self.demo_unavailable and self._needs_demo(inputs):
            from ddi_ai.visuals.rerender import DemoUnavailableError

            raise DemoUnavailableError(f"{inputs.slug}/{inputs.lesson_id}: {self.demo_unavailable}")
        self.demo_sources[inputs.lesson_id] = source
        return recorded_demos(self.storage, inputs.slug, inputs.lesson_id)

    def _needs_demo(self, inputs: LessonInputs) -> bool:
        """A Hands_On_Lesson with demoable content (course lesson read when available)."""
        from ddi_ai.visuals.demo_share import demoable_count

        lesson = None
        course = _load_json(self.storage, f"courses/{inputs.slug}/spec/course.json")
        if isinstance(course, Mapping):
            for season in course.get("seasons") or []:
                for item in (season.get("lessons") or []) if isinstance(season, Mapping) else []:
                    if isinstance(item, Mapping) and item.get("id") == inputs.lesson_id:
                        lesson = item
        return demoable_count(lesson, inputs.script) > 0

    def compose(self, inputs: LessonInputs, plan: VisualPlan, outputs: Mapping[str, str]) -> dict[str, Any]:
        """Schedule, compose the MP4 under the existing narration, write pacing QA data and lesson texts."""
        from ddi_ai.qa.pacing import pacing_qa_key
        from ddi_ai.visuals.timeline import schedule

        slug, lid, script = inputs.slug, inputs.lesson_id, inputs.script
        beats = plan_beats(plan, script)
        narration = lesson_narration(inputs.timing, script, pace=self.pace)
        manifests = {vid: _load_json(self.storage, key) for vid, key in outputs.items()}
        manifests = {vid: m for vid, m in manifests.items() if isinstance(m, Mapping)}
        stored = {vid: StoredVisual.from_manifest(m) for vid, m in manifests.items() if m.get("kind") == "diagram"}
        demos = {
            vid: {"kind": m.get("shot_kind"), "source": m.get("source"), "start_s": m.get("start_s"),
                  "end_s": m.get("end_s"), "label": m.get("label"), "bbox": m.get("bbox")}
            for vid, m in manifests.items() if m.get("kind") == "demo"
        }  # fmt: skip
        # Beats whose Visual was not rendered are left out: they fail the Visual_Gate and are revised.
        full = plan.to_timeline(beats)
        ready = set(stored) | set(demos)
        tplan = TimelinePlan(
            beats=tuple(b for b in full.beats if b.visual_id in ready),
            visuals=tuple(v for v in full.visuals if v.visual_id in ready),
        )
        if not tplan.beats:
            raise VisualPipelineError(f"{slug}/{lid}: no Visual of the lesson could be rendered")
        sched = schedule(tplan, narration, self.pace, visuals=self.visuals, rendered=stored)

        kinds = {str(_field(s, "id")): str(_field(s, "section") or "concept") for s in _field(script, "sections") or ()}
        section_of = {b.id: b.section_id for b in beats}
        section_kinds: dict[str, str] = {}
        for pb in tplan.beats:
            section_kinds.setdefault(pb.visual_id, kinds.get(section_of.get(pb.beat_id, ""), "concept"))
        captions = [(s.start, s.end, s.text) for s in narration.sentences]
        result = self.video_producer().produce_visual(
            slug, lid, sched, keyframes={vid: list(sv.keys) for vid, sv in stored.items()}, demos=demos,
            captions=captions, section_kinds=section_kinds,
        )  # fmt: skip
        measured = float(result.edl.duration_seconds)

        pace = self.pace.to_dict() if hasattr(self.pace, "to_dict") else dict(self.pace or {})
        _save_json(self.storage, pacing_qa_key(slug, lid), {
            "pace": pace,
            "narration": {**narration.to_dict(), "pace": pace},
            "timing_estimated": "narration_timeline" not in inputs.timing,
            "slides": [s.to_dict() for s in sched.slides],  # non-demo Visuals are slides (Req 29.9)
            "demos": [{"demo_id": s.visual_id, "paced_s": round(s.end - s.start, 3)}
                      for s in sched.spans if s.kind == "demo"],
            "measured_duration_s": measured,
            "rendered_at": utc_now().isoformat(),
        })  # fmt: skip
        write_lesson_texts(self.storage, slug, lid, script, plan)
        qa = sched.qa_data()
        qa["video"] = {"duration_s": measured, "dry_run": bool(result.dry_run), "warnings": list(result.warnings)}
        return qa

    def frame_checker(self, slug: str, lesson_id: str, events: Sequence[Mapping[str, Any]]) -> Any:
        """Frame-diff results of the recorded changes in the stored MP4; None without a video."""
        if self.frame_check is not None:
            return self.frame_check(slug, lesson_id, events)
        from ddi_ai.visuals.framecheck import check_video
        from ddi_ai.visuals.rerender import video_key

        producer = self.video_producer()
        key = video_key(slug, lesson_id)
        if getattr(producer, "dry_run", False) or not self.storage.exists(key):
            return None
        with tempfile.TemporaryDirectory(prefix="ddi-visual-check-") as tmp:
            path = Path(tmp) / "lesson.mp4"
            with self.storage.open(key) as src, open(path, "wb") as dst:
                while chunk := src.read(1 << 20):
                    dst.write(chunk)
            return check_video(path, events, runner=producer.runner, fps=float(producer.settings.fps))

    def hooks(self) -> LessonHooks:
        from ddi_ai.visuals.rerender import LessonHooks

        return LessonHooks(
            render_visual=self.render_visual,
            compose=self.compose,
            record_demos=self.record_demos,
            frame_checker=self.frame_checker,
            render_key=self.render_key,
        )


__all__ = [
    "MANIFEST_NAME",
    "VISUALS_DIR",
    "BeatText",
    "CeilingBudget",
    "MeterGate",
    "StoredVisual",
    "VisualLessonHooks",
    "VisualPipelineError",
    "alt_text_key",
    "alt_texts",
    "beat_texts",
    "demo_shots",
    "lesson_narration",
    "notes_key",
    "plan_beats",
    "recorded_demos",
    "render_notes",
    "render_transcript",
    "save_rendered_visual",
    "shotlist_key",
    "transcript_key",
    "visual_cost_gate",
    "visuals_enabled",
    "visuals_prefix",
    "write_lesson_texts",
]
