"""Timeline scheduling and Static_Intervals (task 18.8; Req 29.4-29.8, 29.10).

:func:`schedule` turns a lesson's Visual_Plan and its assembled narration
(:class:`~ddi_ai.voice_engine.narration.NarrationTimeline`) into the video
timeline of the Visual_Region:

* **Sync (Req 29.4, 29.7).** Each Visual appears exactly at the start of its
  first beat's first narrated word. Each Build_Step starts exactly at its
  anchor word ``(beat_id, word_index)``; ``word_index`` is 0-based within the
  beat's narration, i.e. across the beat's sentences in order. When the
  narration has only sentence timings (``timing_source == "sentence"``), or the
  word alignment has no entry for that word, the step starts at the start of
  the sentence containing the word.
* **Dwell (Req 29.8, 2.4).** Consecutive beats mapped to the same Visual form
  one *run*. A non-demo run must stay on screen for
  :func:`~ddi_ai.pacing.formulas.required_dwell` of its narration (first word
  of the first beat to the end of the last word of the last beat, inserted
  pauses included) and its final-state text labels. Any shortfall becomes a
  :class:`Hold` inserted right after the run's last word: the narration that
  follows is delayed by that many seconds (the compositor inserts the same
  silence into the audio at ``Hold.narration_at_s``). Hold time is ordinary
  timeline time, so it counts toward Static_Interval length. Demo segments are
  never held (they follow Req 2.5).
* **Static limit (Req 29.5).** Wherever two consecutive changes of a run
  (appear, Build_Steps, the next Visual's appearance) are more than
  ``max_static_interval_s - MOTION_MARGIN_S`` apart, evenly spaced
  presentation-only motion events are inserted: a highlight move to another
  element that is already on screen, otherwise a zoom or pan of the current
  diagram or demo. They use only the Visual's own elements, so no content is
  invented. With ``reduced_motion`` the compositor renders them as cuts or
  short cross-fades (the event kinds are the same).
* **Records (Req 29.6, 29.10).** Every change in the Visual_Region is a
  :class:`RenderEvent`; what the Visual_Region shows over time is a list of
  :class:`Span` segments (:data:`SpanKind`); every beat gets a
  :class:`BeatRecord`. All times are seconds of video time from lesson start.

:func:`static_intervals` is pure: it splits the Narrated_Span at every event
whose kind is not in :data:`EXCLUDED_KINDS` (background motion, caption cues,
the progress indicator). :func:`long_card_spans` applies Req 29.6 to the
title / section card / background / blank spans.

Visual_Plan input
-----------------
The Visual_Planner (task 18.4) produces a :class:`TimelinePlan`:

* ``beats``: one :class:`PlannedBeat` per Explanation_Beat in narration order,
  with the lesson sentence indices of the beat (the same indices as
  :class:`ddi_ai.visuals.beats.Beat` and ``NarrationTimeline.sentences``) and
  the id of the one Visual mapped to it (Req 29.2);
* ``visuals``: one :class:`PlannedVisual` per distinct Visual, with its type
  (a Diagram_Spec Visual type or ``"demo"``), its Build_Steps in Diagram_Spec
  order, its final-state text labels (on-screen words for the dwell) and the
  element / code block ids it can highlight or zoom to.
  :meth:`PlannedVisual.from_model` builds one from a parsed
  :class:`~ddi_ai.visuals.spec.model.DiagramModel`.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise
from typing import Any, Literal

from ddi_ai.pacing.formulas import required_dwell
from ddi_ai.visuals.beats import Beat
from ddi_ai.visuals.labels import AnchorClock, diagram_labels
from ddi_ai.visuals.layout import Rect
from ddi_ai.visuals.renderer import FlashLimitError, RenderedVisual, Transition, plan_transitions
from ddi_ai.visuals.spec.model import BuildStep, DiagramModel
from ddi_ai.voice_engine.narration import NarrationTimeline, SentenceTiming, TimingSource

#: Req 29.4 / 29.7 tolerance; the scheduler places changes exactly, this is for checks.
SYNC_TOLERANCE_S = 0.25
#: Motion events keep every gap at most ``max_static_interval_s`` minus this margin.
MOTION_MARGIN_S = 0.5
DEFAULT_MAX_STATIC_INTERVAL_S = 6.0
MAX_STATIC_RANGE_S = (2.0, 20.0)
DEMO_TYPE = "demo"

EventKind = Literal[
    "visual_appear",
    "visual_leave",
    "build_step",
    "highlight_move",
    "zoom",
    "pan",
    "demo_frame",
    "background_motion",
    "caption_cue",
    "progress",
]
#: Event kinds that never end a Static_Interval (glossary: Static_Interval).
EXCLUDED_KINDS: frozenset[str] = frozenset({"background_motion", "caption_cue", "progress"})
#: Presentation-only motion kinds inserted by the scheduler.
MOTION_KINDS: tuple[str, ...] = ("highlight_move", "zoom", "pan")

SpanKind = Literal["visual", "demo", "title", "section_card", "background", "blank"]
#: Spans limited to the Max_Static_Interval inside the Narrated_Span (Req 29.6).
CARD_KINDS: frozenset[str] = frozenset({"title", "section_card", "background", "blank"})

_EPS = 1e-9


class TimelineError(ValueError):
    """The plan cannot be scheduled on the narration (unknown beat, Visual, sentence or word)."""


# ================================================================ plan input


@dataclass(frozen=True)
class PlannedVisual:
    """One Visual of the plan, as the timeline needs it."""

    visual_id: str
    visual_type: str  # a Diagram_Spec Visual type, or "demo" for a recorded demo segment
    steps: tuple[BuildStep, ...] = ()  # Diagram_Spec order (= renderer keyframes 1..n)
    labels: tuple[str, ...] = ()  # final-state text labels (on-screen words, Req 29.8)
    targets: tuple[str, ...] = ()  # element / code block ids, model order (motion targets)

    @property
    def is_demo(self) -> bool:
        return self.visual_type == DEMO_TYPE

    @property
    def words(self) -> int:
        return sum(len(label.split()) for label in self.labels)

    @classmethod
    def from_model(cls, model: DiagramModel) -> PlannedVisual:
        """A diagram Visual: labels from :func:`diagram_labels`, targets = elements then code blocks."""
        return cls(
            visual_id=model.visual_id,
            visual_type=model.visual_type,
            steps=tuple(model.steps),
            labels=tuple(site.text for site in diagram_labels(model)),
            targets=tuple(e.id for e in model.elements) + tuple(b.id for b in model.code_blocks),
        )

    @classmethod
    def demo(cls, visual_id: str) -> PlannedVisual:
        """A recorded demo segment (no Build_Steps, no dwell hold)."""
        return cls(visual_id=visual_id, visual_type=DEMO_TYPE)


@dataclass(frozen=True)
class PlannedBeat:
    """An Explanation_Beat and the id of the Visual mapped to it."""

    beat_id: str
    sentences: tuple[int, ...]  # lesson sentence indices, narration order
    visual_id: str

    @classmethod
    def from_beat(cls, beat: Beat, visual_id: str) -> PlannedBeat:
        return cls(beat.id, tuple(beat.sentences), visual_id)


@dataclass(frozen=True)
class TimelinePlan:
    """The scheduling view of a Visual_Plan (see module docstring)."""

    beats: tuple[PlannedBeat, ...]
    visuals: tuple[PlannedVisual, ...]


# ================================================================ output records


def _r3(x: float) -> float:
    return round(float(x), 3)


def round_tenth(seconds: float) -> float:
    """``seconds`` rounded half up to 0.1 s (Static_Interval length, Req 29.5)."""
    return float(Decimal(repr(float(seconds))).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _rect_dict(rect: Rect | None) -> dict[str, int] | None:
    return None if rect is None else {"x": rect.x, "y": rect.y, "w": rect.w, "h": rect.h}


@dataclass(frozen=True)
class RenderEvent:
    """A change in the Visual_Region at ``t`` seconds; ``area`` None means the whole Visual_Region."""

    t: float
    kind: EventKind
    visual_id: str | None = None
    beat_id: str | None = None
    area: Rect | None = None
    target: str | None = None  # element / code block id the change applies to
    action: str | None = None  # Build_Step action for "build_step"
    presentation_only: bool = False  # scheduler-inserted motion (no new content)

    def to_dict(self) -> dict[str, Any]:
        return {
            "t": _r3(self.t),
            "kind": self.kind,
            "visual_id": self.visual_id,
            "beat_id": self.beat_id,
            "area": _rect_dict(self.area),
            "target": self.target,
            "action": self.action,
            "presentation_only": self.presentation_only,
        }


@dataclass(frozen=True)
class Span:
    """What the Visual_Region shows from ``start`` to ``end``."""

    kind: SpanKind
    start: float
    end: float
    visual_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "start": _r3(self.start), "end": _r3(self.end), "visual_id": self.visual_id}


@dataclass(frozen=True)
class Hold:
    """Extra on-screen time after a run's last word (Req 29.8); later narration is delayed by ``seconds``."""

    visual_id: str
    beat_id: str  # last beat of the run
    narration_at_s: float  # where to insert the silence in the assembled narration audio
    at_s: float  # video time the hold starts
    seconds: float

    def to_dict(self) -> dict[str, Any]:
        return {"visual_id": self.visual_id, "beat_id": self.beat_id, "narration_at_s": _r3(self.narration_at_s),
                "at_s": _r3(self.at_s), "seconds": _r3(self.seconds)}  # fmt: skip


@dataclass(frozen=True)
class BeatRecord:
    """Per-beat render record (Req 29.10)."""

    beat_id: str
    narration_start_s: float
    narration_end_s: float
    visual_id: str
    visual_type: str
    appear_s: float
    leave_s: float
    build_steps_s: tuple[float, ...]
    timing_source: TimingSource

    def to_dict(self) -> dict[str, Any]:
        return {
            "beat_id": self.beat_id,
            "narration_start_s": _r3(self.narration_start_s),
            "narration_end_s": _r3(self.narration_end_s),
            "visual_id": self.visual_id,
            "visual_type": self.visual_type,
            "appear_s": _r3(self.appear_s),
            "leave_s": _r3(self.leave_s),
            "build_steps_s": [_r3(t) for t in self.build_steps_s],
            "timing_source": self.timing_source,
        }


@dataclass(frozen=True)
class SlideRecord:
    """Slide_Dwell QA record of one non-demo run (``qa/pacing.py`` slide format, Req 2.7, 29.8)."""

    slide_id: str
    visual_id: str
    words: int
    narration_s: float
    required_dwell_s: float
    measured_s: float

    def to_dict(self) -> dict[str, Any]:
        return {"slide_id": self.slide_id, "words": self.words, "required_dwell_s": round(self.required_dwell_s, 6),
                "measured_s": round(self.measured_s, 6), "narration_s": round(self.narration_s, 6)}  # fmt: skip


@dataclass(frozen=True)
class SyncIssue:
    """A beat with no Visual change within :data:`SYNC_TOLERANCE_S` of its first word (Req 29.4)."""

    beat_id: str
    at_s: float
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {"beat_id": self.beat_id, "at_s": _r3(self.at_s), "reason": self.reason}


@dataclass(frozen=True)
class StaticInterval:
    """A span with no counted change; ``length_s`` is measured to the nearest 0.1 s."""

    start: float
    end: float

    @property
    def length_s(self) -> float:
        return round_tenth(self.end - self.start)

    def exceeds(self, max_s: float) -> bool:
        return self.length_s > max_s

    def to_dict(self) -> dict[str, Any]:
        return {"start": _r3(self.start), "end": _r3(self.end), "length_s": self.length_s}


def _no_clock(beat_id: str, word_index: int) -> float:  # pragma: no cover - placeholder default
    raise TimelineError("no anchor clock")


@dataclass(frozen=True)
class Schedule:
    """Result of :func:`schedule`. ``clock`` resolves a Build_Step anchor to video seconds (labels.py)."""

    events: tuple[RenderEvent, ...]  # sorted by time
    spans: tuple[Span, ...]
    holds: tuple[Hold, ...]
    records: tuple[BeatRecord, ...]
    slides: tuple[SlideRecord, ...]
    issues: tuple[SyncIssue, ...]
    transitions: Mapping[str, tuple[Transition, ...]]  # per rendered Visual (times from its first appearance)
    narrated_span: tuple[float, float]
    duration_s: float
    timing_source: TimingSource
    max_static_interval_s: float
    clock: AnchorClock = field(default=_no_clock, compare=False, repr=False)

    def static_intervals(self) -> tuple[StaticInterval, ...]:
        return static_intervals(self.events, self.narrated_span)

    def static_violations(self) -> tuple[StaticInterval, ...]:
        return tuple(i for i in self.static_intervals() if i.exceeds(self.max_static_interval_s))

    def qa_data(self) -> dict[str, Any]:
        intervals = self.static_intervals()
        return {
            "timing_source": self.timing_source,
            "max_static_interval_s": self.max_static_interval_s,
            "narrated_span": [_r3(self.narrated_span[0]), _r3(self.narrated_span[1])],
            "duration_s": _r3(self.duration_s),
            "beats": [r.to_dict() for r in self.records],
            "events": [e.to_dict() for e in self.events],
            "spans": [s.to_dict() for s in self.spans],
            "holds": [h.to_dict() for h in self.holds],
            "slides": [s.to_dict() for s in self.slides],
            "issues": [i.to_dict() for i in self.issues],
            "longest_static_interval_s": max((i.length_s for i in intervals), default=0.0),
        }


# ================================================================ static intervals (pure)


def _span(narrated_span: tuple[float, float]) -> tuple[float, float]:
    start, end = (float(x) for x in narrated_span)
    if not (math.isfinite(start) and math.isfinite(end)):
        raise ValueError(f"narrated span must be finite, got {narrated_span!r}")
    return start, end


def static_intervals(events: Iterable[RenderEvent], narrated_span: tuple[float, float]) -> tuple[StaticInterval, ...]:
    """The Static_Intervals of ``narrated_span``: the gaps between counted changes, in time order.

    Every event whose kind is not in :data:`EXCLUDED_KINDS` and whose time lies
    strictly inside the span splits it; the span's ends bound the first and
    last interval. Events at the same instant split once. Pure: no I/O, no clock.
    """
    start, end = _span(narrated_span)
    if end <= start:
        return ()
    cuts: set[float] = set()
    for e in events:
        t = float(e.t)
        if not math.isfinite(t):
            raise ValueError(f"render event time must be finite, got {e.t!r}")
        if e.kind not in EXCLUDED_KINDS and start < t < end:
            cuts.add(t)
    bounds = [start, *sorted(cuts), end]
    return tuple(StaticInterval(a, b) for a, b in pairwise(bounds) if b > a)


def static_violations(
    events: Iterable[RenderEvent], narrated_span: tuple[float, float], max_s: float
) -> tuple[StaticInterval, ...]:
    """Static_Intervals longer than ``max_s`` (to the nearest 0.1 s, Req 29.5)."""
    return tuple(i for i in static_intervals(events, narrated_span) if i.exceeds(max_s))


def long_card_spans(
    spans: Iterable[Span], narrated_span: tuple[float, float], max_s: float
) -> tuple[StaticInterval, ...]:
    """Continuous title / section card / background / blank stretches in the span longer than ``max_s``.

    Req 29.6: adjacent card-like spans merge into one stretch, and changes
    inside a stretch do not shorten it.
    """
    start, end = _span(narrated_span)
    pieces = sorted(
        (max(float(s.start), start), min(float(s.end), end)) for s in spans if s.kind in CARD_KINDS
    )
    merged: list[tuple[float, float]] = []
    for a, b in pieces:
        if b <= a:
            continue
        if merged and a <= merged[-1][1] + _EPS:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return tuple(i for i in (StaticInterval(a, b) for a, b in merged) if i.exceeds(max_s))


# ================================================================ narration lookup


class _Narration:
    """Word and sentence times of a :class:`NarrationTimeline` (narration time, no holds)."""

    def __init__(self, narration: NarrationTimeline) -> None:
        self.source: TimingSource = narration.timing_source
        self.sentences: dict[int, SentenceTiming] = {s.index: s for s in narration.sentences}
        self.word_starts: dict[tuple[int, int], float] = {}
        if self.source == "word":
            for w in narration.words:
                self.word_starts.setdefault((w.sentence_index, w.index), w.start)

    def sentence(self, beat: PlannedBeat, index: int) -> SentenceTiming:
        s = self.sentences.get(index)
        if s is None:
            raise TimelineError(f"beat {beat.beat_id}: sentence {index} is not in the narration timeline")
        return s

    def word(self, beat: PlannedBeat, word_index: Any) -> tuple[float, TimingSource]:
        """Start of word ``word_index`` of ``beat`` and the timing it came from."""
        if isinstance(word_index, bool) or not isinstance(word_index, int) or word_index < 0:
            raise TimelineError(f"beat {beat.beat_id}: word index {word_index!r} is not a whole number >= 0")
        remaining = word_index
        for index in beat.sentences:
            s = self.sentence(beat, index)
            if remaining < s.words:
                if self.source == "word":
                    start = self.word_starts.get((index, remaining))
                    if start is not None:
                        return start, "word"
                return s.start, "sentence"
            remaining -= s.words
        total = word_index - remaining
        raise TimelineError(f"beat {beat.beat_id}: word {word_index} is past the beat's {total} narrated words")

    def start(self, beat: PlannedBeat) -> float:
        if not beat.sentences:
            raise TimelineError(f"beat {beat.beat_id} has no sentences")
        if any(self.sentence(beat, i).words > 0 for i in beat.sentences):
            return self.word(beat, 0)[0]
        return self.sentence(beat, beat.sentences[0]).start

    def end(self, beat: PlannedBeat) -> float:
        return self.sentence(beat, beat.sentences[-1]).end


# ================================================================ scheduling helpers


def _settings(visuals: Any) -> tuple[float, bool]:
    if visuals is None:
        return DEFAULT_MAX_STATIC_INTERVAL_S, False
    raw = getattr(visuals, "max_static_interval_s", DEFAULT_MAX_STATIC_INTERVAL_S)
    lo, hi = MAX_STATIC_RANGE_S
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw) or not lo <= raw <= hi:
        raise TimelineError(
            f"visuals.max_static_interval_s must be a number from {lo:g} s to {hi:g} s inclusive, got {raw!r}"
        )
    return float(raw), bool(getattr(visuals, "reduced_motion", False))


def _fill(points: Sequence[float], limit: float) -> list[float]:
    """Evenly spaced times splitting every gap of ``points`` longer than ``limit``."""
    out: list[float] = []
    for p, q in pairwise(points):
        gap = q - p
        if gap > limit:
            parts = math.ceil(gap / limit)
            out.extend(p + gap * k / parts for k in range(1, parts))
    return out


def _area(rendered: RenderedVisual | None, target: str | None) -> Rect | None:
    if rendered is None:
        return None
    lay = rendered.layout
    if target is not None:
        for el in lay.elements:
            if el.id == target:
                return el.rect
        for block in lay.code_blocks:
            if block.id == target:
                return block.rect
    return lay.region


class _VisualState:
    """Visible elements and highlight of one Visual, mirroring ``renderer.step_states``."""

    def __init__(self, visual: PlannedVisual) -> None:
        introduced = {s.target for s in visual.steps if s.action == "show"}
        self.order = visual.targets
        self.shown = {t for t in visual.targets if t not in introduced}
        self.highlight: str | None = None
        self.moves = 0

    def apply(self, step: BuildStep) -> None:
        if step.action == "show":
            self.shown.add(step.target)
        elif step.action == "highlight":
            self.highlight = step.target
            self.shown.add(step.target)

    def motion(self) -> tuple[EventKind, str | None]:
        """Next presentation-only change: move the highlight, else zoom / pan on what is shown."""
        visible = [t for t in self.order if t in self.shown]
        self.moves += 1
        if visible:
            nxt = visible[(visible.index(self.highlight) + 1) % len(visible)] if self.highlight in visible else visible[0]
            if nxt != self.highlight:
                self.highlight = nxt
                return "highlight_move", nxt
            return ("zoom" if self.moves % 2 else "pan"), nxt
        return ("zoom" if self.moves % 2 else "pan"), None


# ================================================================ schedule


def schedule(
    plan: TimelinePlan,
    narration: NarrationTimeline,
    pace: Any,
    *,
    visuals: Any = None,
    rendered: Mapping[str, RenderedVisual] | None = None,
) -> Schedule:
    """Schedule ``plan`` on ``narration`` (see module docstring).

    Args:
        plan: beats in narration order and their Visuals.
        narration: the assembled narration timeline (word or sentence timings).
        pace: the ``ResolvedPace`` (or its snapshot) used for the Slide_Dwell.
        visuals: the ``VisualsSection`` (``max_static_interval_s``,
            ``reduced_motion``); defaults when omitted.
        rendered: rendered diagram Visuals by id. When given, event areas are
            the changed element's rectangle (else the Visual_Region) and the
            Build_Step transitions are planned with
            :func:`~ddi_ai.visuals.renderer.plan_transitions` (flash limiter
            included).

    Raises:
        TimelineError: unknown Visual, beat, sentence or anchor word, beats out
            of narration order, or an invalid ``max_static_interval_s``.
        FlashLimitError: a rendered Visual's transitions flash too often.
    """
    max_s, reduced = _settings(visuals)
    limit = max_s - MOTION_MARGIN_S
    beats = tuple(plan.beats)
    if not beats:
        raise TimelineError("the Visual_Plan has no beats")
    vis: dict[str, PlannedVisual] = {}
    for v in plan.visuals:
        if v.visual_id in vis:
            raise TimelineError(f"Visual {v.visual_id} is defined more than once")
        vis[v.visual_id] = v
    beat_pos: dict[str, int] = {}
    for i, b in enumerate(beats):
        if b.beat_id in beat_pos:
            raise TimelineError(f"beat id {b.beat_id} is used more than once")
        if b.visual_id not in vis:
            raise TimelineError(f"beat {b.beat_id} maps to unknown Visual {b.visual_id}")
        beat_pos[b.beat_id] = i

    nar = _Narration(narration)
    starts = [nar.start(b) for b in beats]
    ends = [nar.end(b) for b in beats]
    for i in range(1, len(beats)):
        if starts[i] < ends[i - 1] - _EPS:
            raise TimelineError(f"beat {beats[i].beat_id} starts before beat {beats[i - 1].beat_id} ends")

    # Runs: consecutive beats showing the same Visual.
    runs: list[list[int]] = []
    for i, b in enumerate(beats):
        if runs and beats[runs[-1][0]].visual_id == b.visual_id:
            runs[-1].append(i)
        else:
            runs.append([i])
    run_of = [0] * len(beats)
    for r, run in enumerate(runs):
        for i in run:
            run_of[i] = r

    # Build_Step anchors (narration time), per Visual in Diagram_Spec order.
    used = list(dict.fromkeys(b.visual_id for b in beats))
    anchors: dict[str, list[tuple[BuildStep, int, float, TimingSource]]] = {}
    for vid in used:
        rows = []
        for step in vis[vid].steps:
            pos = beat_pos.get(step.beat_id)
            if pos is None:
                raise TimelineError(
                    f"Visual {vid}: Build_Step {step.action} {step.target} is anchored to unknown beat {step.beat_id}"
                )
            if beats[pos].visual_id != vid:
                raise TimelineError(
                    f"Visual {vid}: Build_Step {step.action} {step.target} is anchored to beat {step.beat_id}, "
                    f"which shows Visual {beats[pos].visual_id}"
                )
            t, src = nar.word(beats[pos], step.word_index)
            rows.append((step, pos, t, src))
        anchors[vid] = rows

    # Dwell holds and the narration -> video time offset of each run.
    offsets: list[float] = []
    holds: list[Hold] = []
    slides_raw: list[tuple[int, float, float]] = []  # (run, narration_s, required)
    offset = 0.0
    for r, run in enumerate(runs):
        v = vis[beats[run[0]].visual_id]
        offsets.append(offset)
        if v.is_demo:
            continue
        narration_s = max(0.0, ends[run[-1]] - starts[run[0]])
        required = required_dwell(pace, v.words, narration_s)
        slides_raw.append((r, narration_s, required))
        extra = max(0.0, required - narration_s)
        if extra > 0:
            last = beats[run[-1]]
            holds.append(Hold(v.visual_id, last.beat_id, ends[run[-1]], ends[run[-1]] + offset, extra))
            offset += extra
    total_extra = offset

    def vt(i: int, n: float) -> float:
        return n + offsets[run_of[i]]

    appear = [vt(run[0], starts[run[0]]) for run in runs]
    last_hold = {h.beat_id: h.seconds for h in holds}
    final = runs[-1][-1]
    end_of_visuals = vt(final, ends[final]) + last_hold.get(beats[final].beat_id, 0.0)
    leave = appear[1:] + [end_of_visuals]

    events: list[tuple[float, int, int, RenderEvent]] = []
    spans: list[Span] = []
    states = {vid: _VisualState(vis[vid]) for vid in used}
    step_times: dict[int, list[tuple[float, TimingSource]]] = {i: [] for i in range(len(beats))}
    seq = 0

    for r, run in enumerate(runs):
        vid = beats[run[0]].visual_id
        v = vis[vid]
        rv = rendered.get(vid) if rendered is not None and not v.is_demo else None
        state = states[vid]
        run_starts = [vt(i, starts[i]) for i in run]

        def beat_at(t: float, run: list[int] = run, run_starts: list[float] = run_starts) -> str:
            return beats[run[max(0, bisect_right(run_starts, t + _EPS) - 1)]].beat_id

        seq += 1
        events.append((appear[r], 0, seq, RenderEvent(appear[r], "visual_appear", vid, beats[run[0]].beat_id,
                                                      _area(rv, None))))  # fmt: skip
        spans.append(Span("demo" if v.is_demo else "visual", appear[r], leave[r], vid))

        items: list[tuple[float, int, int, BuildStep | None]] = []
        in_run = set(run)
        for k, (step, pos, t, src) in enumerate(anchors[vid]):
            if pos in in_run:
                tv = vt(pos, t)
                step_times[pos].append((tv, src))
                items.append((tv, 1, k, step))
        change_points = sorted([appear[r], leave[r], *(t for t, _, _, _ in items)])
        items.extend((t, 2, k, None) for k, t in enumerate(_fill(change_points, limit)))
        items.sort(key=lambda it: (it[0], it[1], it[2]))
        for t, _, _, step in items:
            seq += 1
            if step is not None:
                state.apply(step)
                ev = RenderEvent(t, "build_step", vid, step.beat_id, _area(rv, step.target), step.target, step.action)
            else:
                kind, target = state.motion()
                ev = RenderEvent(t, kind, vid, beat_at(t), _area(rv, target), target, presentation_only=True)
            events.append((t, 1, seq, ev))

    last_vid = beats[final].visual_id
    last_rv = rendered.get(last_vid) if rendered is not None and not vis[last_vid].is_demo else None
    seq += 1
    events.append((end_of_visuals, 3, seq, RenderEvent(end_of_visuals, "visual_leave", last_vid, beats[final].beat_id,
                                                       _area(last_rv, None))))  # fmt: skip
    events.sort(key=lambda e: (e[0], e[1], e[2]))

    # Per-beat records (Req 29.10) and Req 29.4 sync check.
    records: list[BeatRecord] = []
    issues: list[SyncIssue] = []
    for i, b in enumerate(beats):
        r = run_of[i]
        v = vis[b.visual_id]
        times = sorted(t for t, _ in step_times[i])
        fell_back = nar.source == "sentence" or any(src == "sentence" for _, src in step_times[i])
        bstart = vt(i, starts[i])
        records.append(BeatRecord(
            beat_id=b.beat_id, narration_start_s=bstart, narration_end_s=vt(i, ends[i]), visual_id=v.visual_id,
            visual_type=v.visual_type, appear_s=appear[r], leave_s=leave[r], build_steps_s=tuple(times),
            timing_source="sentence" if fell_back else "word",
        ))  # fmt: skip
        if runs[r][0] != i:
            if not times:
                issues.append(SyncIssue(b.beat_id, bstart, "reuses the previous Visual with no Build_Step"))
            elif abs(times[0] - bstart) > SYNC_TOLERANCE_S + _EPS:
                issues.append(SyncIssue(
                    b.beat_id, bstart,
                    f"first Build_Step is {times[0] - bstart:.3f} s after the beat's first word "
                    f"(tolerance {SYNC_TOLERANCE_S:g} s)",
                ))  # fmt: skip

    # Slide_Dwell records (one per non-demo run).
    slides: list[SlideRecord] = []
    seen: dict[str, int] = {}
    for r, narration_s, required in slides_raw:
        vid = beats[runs[r][0]].visual_id
        seen[vid] = seen.get(vid, 0) + 1
        slide_id = vid if seen[vid] == 1 else f"{vid}#{seen[vid]}"
        slides.append(SlideRecord(slide_id, vid, vis[vid].words, narration_s, required, leave[r] - appear[r]))

    # Build_Step transitions of rendered Visuals (times from the Visual's first appearance).
    transitions: dict[str, tuple[Transition, ...]] = {}
    if rendered is not None:
        for vid in used:
            v = vis[vid]
            if v.is_demo or vid not in rendered:
                continue
            first = appear[run_of[beat_pos[next(b.beat_id for b in beats if b.visual_id == vid)]]]
            rel = [max(0.0, vt(pos, t) - first) for _, pos, t, _ in anchors[vid]]
            try:
                transitions[vid] = plan_transitions(rendered[vid], rel, reduced_motion=reduced)
            except FlashLimitError:
                raise
            except ValueError as exc:
                raise TimelineError(f"Visual {vid}: {exc}") from exc

    def clock(beat_id: str, word_index: int) -> float:
        pos = beat_pos.get(beat_id)
        if pos is None:
            raise TimelineError(f"unknown beat {beat_id}")
        return vt(pos, nar.word(beats[pos], word_index)[0])

    narrated_span = (appear[0], vt(final, ends[final]))
    return Schedule(
        events=tuple(e for _, _, _, e in events),
        spans=tuple(spans),
        holds=tuple(holds),
        records=tuple(records),
        slides=tuple(slides),
        issues=tuple(issues),
        transitions=transitions,
        narrated_span=narrated_span,
        duration_s=max(narration.duration_s + total_extra, end_of_visuals),
        timing_source=nar.source,
        max_static_interval_s=max_s,
        clock=clock,
    )


__all__ = [
    "CARD_KINDS",
    "DEFAULT_MAX_STATIC_INTERVAL_S",
    "DEMO_TYPE",
    "EXCLUDED_KINDS",
    "MOTION_KINDS",
    "MOTION_MARGIN_S",
    "SYNC_TOLERANCE_S",
    "BeatRecord",
    "EventKind",
    "Hold",
    "PlannedBeat",
    "PlannedVisual",
    "RenderEvent",
    "Schedule",
    "SlideRecord",
    "Span",
    "SpanKind",
    "StaticInterval",
    "SyncIssue",
    "TimelineError",
    "TimelinePlan",
    "long_card_spans",
    "round_tenth",
    "schedule",
    "static_intervals",
    "static_violations",
]
