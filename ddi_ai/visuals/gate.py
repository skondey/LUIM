"""Visual_Gate (task 18.11; Req 32.1-32.4, 32.7, 32.13).

:func:`evaluate` is pure over one lesson's visual QA data:

* ``timeline``: :meth:`ddi_ai.visuals.timeline.Schedule.qa_data` (per-beat
  render records, render events, Visual_Region spans, Narrated_Span and
  ``max_static_interval_s``), stored as ``qa/<lesson>.timeline.json``;
* ``plan``: the :class:`~ddi_ai.visuals.planner.VisualPlan` (or its JSON),
  stored as ``qa/<lesson>.visual_plan.json`` (``beats``, ``failures``,
  ``demo_fallbacks``, ``label_mismatches``);
* ``frame_checks``: the frame-diff results of
  :mod:`ddi_ai.visuals.framecheck`, stored as ``qa/<lesson>.framecheck.json``
  (a list, or ``{"checks": [...]}``).

Coverage numbers (Req 32.1): the number of Explanation_Beats, the beats whose
mapped Visual is on screen during their narration (shown from no later than
250 ms after the first word until the end of the last word, with no gap), the
Visual_Coverage as a percentage to one decimal place, the longest
Static_Interval to 0.1 s and the number of label mismatches. Visual_Coverage
is the share of the Narrated_Span during which the current beat's mapped
Visual is on screen, outside Static_Intervals longer than the
Max_Static_Interval. A beat is *current* from its first word until the next
beat's first word (the last beat until the end of the Narrated_Span).

The gate passes only when the six conditions of Req 32.2 hold
(:data:`CONDITIONS`) and every checked change is visible in the rendered
video (Req 32.4, ``frame_diff``). Each violation is a :class:`BeatFailure`
naming the beat, the failing span as ``mm:ss.s``, the condition and the
reason (Req 32.3). Planner failures recorded in the Visual_Plan (Req 29.13,
31.2) fail their beats: ``spec_invalid_after_regeneration`` under
``diagram_spec_invalid``, every other reason under ``visual_on_screen``.
Demo fallbacks (Req 30.6) are counted for the report and never fail the gate.

Missing or unreadable QA data fails the gate with the missing item named
(Req 32.13). :func:`check_visuals` evaluates every lesson of a course for the
QA_Critic; the ``visual`` gate is reported only when some lesson has visual
QA data (like the pacing gates), and the QA_Critic keeps running its other
gates either way (Req 32.7).
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ddi_ai.qa.findings import Finding, GateResult
from ddi_ai.visuals.framecheck import CHECKED_KINDS, FRAMECHECK_SUFFIX, WINDOW_S, framecheck_key
from ddi_ai.visuals.labels import format_timestamp
from ddi_ai.visuals.timeline import (
    DEMO_TYPE,
    MAX_STATIC_RANGE_S,
    RenderEvent,
    Span,
    StaticInterval,
    long_card_spans,
    round_tenth,
    static_intervals,
)

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.storage.files import FileStorage

logger = logging.getLogger(__name__)

VISUAL_GATE = "visual"
#: Req 32.1 / 29.4: the Visual must be shown no later than this after the beat's first word.
ON_SCREEN_TOLERANCE_S = 0.25

VISUAL_ON_SCREEN = "visual_on_screen"
STATIC_INTERVAL = "static_interval"
CARD_SPAN = "card_span"
LABEL_MISMATCH = "label_mismatch"
SPEC_INVALID = "diagram_spec_invalid"
DESCRIPTION = "description"
FRAME_DIFF = "frame_diff"
#: The six conditions of Req 32.2, in report order.
CONDITIONS: tuple[str, ...] = (VISUAL_ON_SCREEN, STATIC_INTERVAL, CARD_SPAN, LABEL_MISMATCH, SPEC_INVALID, DESCRIPTION)
#: Req 32.4 condition.
FRAME_CONDITIONS: tuple[str, ...] = (FRAME_DIFF,)
_CONDITION_ORDER = {c: i for i, c in enumerate(CONDITIONS + FRAME_CONDITIONS)}

SPEC_INVALID_REASON = "spec_invalid_after_regeneration"
PLAN_SUFFIX = ".visual_plan.json"
TIMELINE_SUFFIX = ".timeline.json"
VISUAL_QA_SUFFIXES: tuple[str, ...] = (PLAN_SUFFIX, TIMELINE_SUFFIX, FRAMECHECK_SUFFIX)

MISSING_TIMELINE = "timeline QA data (per-beat render records)"
MISSING_PLAN = "Visual_Plan"
MISSING_FRAME_CHECKS = "frame-diff results"

_EPS = 1e-6


def plan_key(slug: str, lesson_id: str) -> str:
    """``courses/<slug>/qa/<lesson_id>.visual_plan.json`` (written by the Visual_Planner)."""
    return f"courses/{slug}/qa/{lesson_id}{PLAN_SUFFIX}"


def timeline_key(slug: str, lesson_id: str) -> str:
    """``courses/<slug>/qa/<lesson_id>.timeline.json``: ``Schedule.qa_data()`` of the render."""
    return f"courses/{slug}/qa/{lesson_id}{TIMELINE_SUFFIX}"


# ================================================================ results


def _ts(seconds: float | None) -> str:
    return "--:--.-" if seconds is None else format_timestamp(max(0.0, seconds))


@dataclass(frozen=True)
class BeatFailure:
    """One failing Explanation_Beat: id, failing span, condition and reason (Req 32.3)."""

    beat_id: str | None
    start_s: float | None
    end_s: float | None
    condition: str
    reason: str

    @property
    def start(self) -> str:
        return _ts(self.start_s)

    @property
    def end(self) -> str:
        return _ts(self.end_s)

    @property
    def message(self) -> str:
        beat = f"beat {self.beat_id}" if self.beat_id is not None else "no beat"
        return f"{beat} {self.start}-{self.end} [{self.condition}]: {self.reason}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "beat_id": self.beat_id,
            "start": self.start,
            "end": self.end,
            "start_s": None if self.start_s is None else round(self.start_s, 3),
            "end_s": None if self.end_s is None else round(self.end_s, 3),
            "condition": self.condition,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class VisualGateResult:
    """One lesson's Visual_Gate result and coverage numbers (Req 32.1-32.3, 32.13)."""

    lesson_id: str
    beats: int
    beats_on_screen: int
    coverage_pct: float | None
    longest_static_s: float | None
    label_mismatches: int
    demo_fallbacks: int = 0
    frame_checks: int = 0
    missing: tuple[str, ...] = ()
    failures: tuple[BeatFailure, ...] = ()

    @property
    def passed(self) -> bool:
        return not self.missing and not self.failures

    @property
    def result(self) -> str:
        return "pass" if self.passed else "fail"

    @property
    def failing_beats(self) -> list[str]:
        """Ids of the failing beats, in report order, each once."""
        return list(dict.fromkeys(f.beat_id for f in self.failures if f.beat_id is not None))

    @property
    def summary(self) -> str:
        cov = f"{self.coverage_pct:.1f}%" if self.coverage_pct is not None else "n/a"
        longest = f"{self.longest_static_s:.1f} s" if self.longest_static_s is not None else "n/a"
        return (
            f"{self.beats_on_screen} of {self.beats} beats with their Visual on screen, "
            f"Visual_Coverage {cov}, longest Static_Interval {longest}, "
            f"{self.label_mismatches} label mismatch(es), {self.demo_fallbacks} demo fallback(s)"
        )

    def findings(self) -> list[Finding]:
        lid = self.lesson_id
        out = [Finding(gate=VISUAL_GATE, severity="minor", item=lid, message=f"visual coverage: {self.summary}")]
        out += [
            Finding(gate=VISUAL_GATE, severity="major", item=lid,
                    message=f"Visual_Gate failed: missing or unreadable QA data: {m}")
            for m in self.missing
        ]  # fmt: skip
        out += [
            Finding(gate=VISUAL_GATE, severity="major", item=lid, message=f"Visual_Gate failed: {f.message}")
            for f in self.failures
        ]
        return out

    def to_dict(self) -> dict[str, Any]:
        """QA report row (Req 32.1, 32.3)."""
        return {
            "lesson_id": self.lesson_id,
            "beats": self.beats,
            "beats_on_screen": self.beats_on_screen,
            "visual_coverage_pct": self.coverage_pct,
            "longest_static_interval_s": self.longest_static_s,
            "label_mismatches": self.label_mismatches,
            "demo_fallbacks": self.demo_fallbacks,
            "frame_checks": self.frame_checks,
            "result": self.result,
            "missing": list(self.missing),
            "failing_beats": [f.to_dict() for f in self.failures],
        }


# ================================================================ input parsing


def _num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _list(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))


def _as_mapping(value: Any) -> Mapping[str, Any] | None:
    """A mapping view of QA data: a dict, ``Schedule.qa_data()``, a pydantic model or ``to_dict()``."""
    if isinstance(value, Mapping):
        return value
    for name in ("qa_data", "model_dump", "to_dict"):
        fn = getattr(value, name, None)
        if callable(fn):
            out = fn()
            return out if isinstance(out, Mapping) else None
    return None


def _row(value: Any) -> Mapping[str, Any] | None:
    return _as_mapping(value) if value is not None else None


@dataclass
class _Record:
    beat_id: str
    start: float
    end: float
    visual_id: str
    appear: float
    leave: float


@dataclass
class _PlanBeat:
    beat_id: str
    visual_id: str | None
    visual_type: str | None
    description: str | None


@dataclass
class _Inputs:
    missing: list[str] = field(default_factory=list)
    records: list[_Record] | None = None
    events: list[RenderEvent] | None = None
    event_rows: list[Mapping[str, Any]] | None = None
    spans: list[Span] | None = None
    narrated: tuple[float, float] | None = None
    max_s: float | None = None
    plan_beats: list[_PlanBeat] | None = None
    plan_failures: list[Mapping[str, Any]] | None = None
    mismatches: list[Mapping[str, Any]] | None = None
    fallbacks: int = 0
    checks: list[Mapping[str, Any]] | None = None


def _parse_timeline(data: Any, inp: _Inputs) -> None:
    tl = _row(data)
    if tl is None:
        inp.missing.append(MISSING_TIMELINE)
        return
    raw = tl.get("beats")
    if not _list(raw) or not raw:
        inp.missing.append("timeline.beats (per-beat render records)")
    else:
        records: list[_Record] = []
        for i, row in enumerate(raw):
            r = _row(row)
            bid = r.get("beat_id") if r is not None else None
            label = f"render record #{i + 1}" + (f" (beat {bid})" if _text(bid) else "")
            if r is None or not _text(bid):
                inp.missing.append(f"{label}: beat_id")
                continue
            bad = [k for k in ("narration_start_s", "narration_end_s", "appear_s", "leave_s") if not _num(r.get(k))]
            if not _text(r.get("visual_id")):
                bad.append("visual_id")
            if bad:
                inp.missing.append(f"{label}: {', '.join(bad)}")
                continue
            records.append(_Record(str(bid), float(r["narration_start_s"]), float(r["narration_end_s"]),
                                   str(r["visual_id"]), float(r["appear_s"]), float(r["leave_s"])))  # fmt: skip
        inp.records = sorted(records, key=lambda rec: rec.start)

    span = tl.get("narrated_span")
    if _list(span) and len(span) == 2 and all(_num(x) for x in span) and span[1] >= span[0]:
        inp.narrated = (float(span[0]), float(span[1]))
    else:
        inp.missing.append("timeline.narrated_span")

    max_s = tl.get("max_static_interval_s")
    lo, hi = MAX_STATIC_RANGE_S
    if _num(max_s) and lo <= max_s <= hi:
        inp.max_s = float(max_s)
    else:
        inp.missing.append(f"timeline.max_static_interval_s (a number from {lo:g} to {hi:g} s)")

    raw_events = tl.get("events")
    if not _list(raw_events):
        inp.missing.append("timeline.events (render events)")
    else:
        events: list[RenderEvent] = []
        rows: list[Mapping[str, Any]] = []
        for i, row in enumerate(raw_events):
            e = _row(row)
            if e is None or not _num(e.get("t")) or not _text(e.get("kind")):
                inp.missing.append(f"timeline.events #{i + 1}: t / kind")
                continue
            events.append(RenderEvent(float(e["t"]), e["kind"]))
            rows.append(e)
        inp.events, inp.event_rows = events, rows

    raw_spans = tl.get("spans")
    if not _list(raw_spans):
        inp.missing.append("timeline.spans (Visual_Region spans)")
    else:
        spans: list[Span] = []
        for i, row in enumerate(raw_spans):
            s = _row(row)
            if s is None or not _text(s.get("kind")) or not _num(s.get("start")) or not _num(s.get("end")):
                inp.missing.append(f"timeline.spans #{i + 1}: kind / start / end")
                continue
            vid = s.get("visual_id")
            spans.append(Span(s["kind"], float(s["start"]), float(s["end"]), str(vid) if vid is not None else None))
        inp.spans = spans


def _parse_plan(data: Any, inp: _Inputs) -> None:
    plan = _row(data)
    if plan is None:
        inp.missing.append(MISSING_PLAN)
        return
    raw = plan.get("beats")
    if not _list(raw) or not raw:
        inp.missing.append("Visual_Plan.beats")
    else:
        beats: list[_PlanBeat] = []
        for i, row in enumerate(raw):
            b = _row(row)
            if b is None or not _text(b.get("beat_id")):
                inp.missing.append(f"Visual_Plan.beats #{i + 1}: beat_id")
                continue
            visual = _row(b.get("visual"))
            vid = visual.get("visual_id") if visual is not None else None
            vtype = visual.get("type") if visual is not None else None
            desc = b.get("description")
            beats.append(_PlanBeat(str(b["beat_id"]), str(vid) if _text(vid) else None,
                                   str(vtype) if _text(vtype) else None, desc if isinstance(desc, str) else None))  # fmt: skip
        inp.plan_beats = beats
    for name in ("failures", "label_mismatches"):
        value = plan.get(name)
        if not _list(value):
            inp.missing.append(f"Visual_Plan.{name}")
            continue
        rows = []
        for i, row in enumerate(value):
            r = _row(row)
            if r is None:
                inp.missing.append(f"Visual_Plan.{name} #{i + 1}: not a record")
                continue
            rows.append(r)
        if name == "failures":
            inp.plan_failures = rows
        else:
            inp.mismatches = rows
    fallbacks = plan.get("demo_fallbacks")
    inp.fallbacks = len(fallbacks) if _list(fallbacks) else 0


def _parse_checks(data: Any, inp: _Inputs) -> None:
    if isinstance(data, Mapping) and "checks" in data:
        data = data["checks"]
    if data is None or not _list(data):
        inp.missing.append(MISSING_FRAME_CHECKS)
        return
    rows = []
    for i, row in enumerate(data):
        r = _row(row)
        if r is None or not _num(r.get("t")) or not isinstance(r.get("passed"), bool):
            inp.missing.append(f"frame-diff result #{i + 1}: t / passed")
            continue
        rows.append(r)
    inp.checks = rows


# ================================================================ interval helpers

Interval = tuple[float, float]


def _merge(pieces: Iterable[Interval]) -> list[Interval]:
    out: list[Interval] = []
    for a, b in sorted(p for p in pieces if p[1] > p[0]):
        if out and a <= out[-1][1] + _EPS:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _clip(merged: Sequence[Interval], a: float, b: float) -> list[Interval]:
    return [(max(x, a), min(y, b)) for x, y in merged if min(y, b) > max(x, a)]


def _measure(merged: Iterable[Interval]) -> float:
    return sum(b - a for a, b in merged)


def _gaps(merged: Sequence[Interval], a: float, b: float) -> list[Interval]:
    """Parts of ``[a, b]`` not covered by ``merged`` (longer than a microsecond)."""
    out: list[Interval] = []
    cur = a
    for x, y in _clip(merged, a, b):
        if x > cur + _EPS:
            out.append((cur, x))
        cur = max(cur, y)
    if b > cur + _EPS:
        out.append((cur, b))
    return out


# ================================================================ evaluation


class _Report:
    def __init__(self, records: Sequence[_Record]) -> None:
        self.records = list(records)
        self.by_id = {r.beat_id: r for r in self.records}
        self.failures: list[BeatFailure] = []

    def add(self, beat_id: str | None, start: float | None, end: float | None, condition: str, reason: str) -> None:
        self.failures.append(BeatFailure(beat_id, start, end, condition, reason))

    def beat_span(self, beat_id: str | None) -> tuple[float | None, float | None]:
        r = self.by_id.get(beat_id) if beat_id is not None else None
        return (r.start, r.end) if r is not None else (None, None)

    def beats_in(self, a: float, b: float) -> list[str | None]:
        """Beats whose narration overlaps ``(a, b)``; else the beat before ``a``; else the first beat."""
        hit = [r.beat_id for r in self.records if r.start < b - _EPS and r.end > a + _EPS]
        if hit:
            return list(hit)
        before = [r.beat_id for r in self.records if r.start <= a + _EPS]
        if before:
            return [before[-1]]
        return [self.records[0].beat_id] if self.records else [None]

    def sorted(self) -> tuple[BeatFailure, ...]:
        order = {r.beat_id: i for i, r in enumerate(self.records)}

        def key(f: BeatFailure) -> tuple[float, int, int]:
            start = f.start_s if f.start_s is not None else math.inf
            return (start, order.get(f.beat_id, len(order)), _CONDITION_ORDER.get(f.condition, 99))

        return tuple(sorted(self.failures, key=key))


def _visual_spans(spans: Sequence[Span] | None, visual_id: str) -> list[Interval]:
    return _merge((s.start, s.end) for s in spans or () if s.visual_id == visual_id and s.kind in ("visual", DEMO_TYPE))


def _check_on_screen(rec: _Record, planned: str | None, spans: Sequence[Span] | None) -> list[str]:
    """Reasons why ``rec``'s mapped Visual is not on screen during its narration (empty: it is)."""
    reasons: list[str] = []
    vid = rec.visual_id
    if planned is not None and planned != vid:
        reasons.append(f"the render shows Visual {vid} but the Visual_Plan maps Visual {planned}")
    latest = rec.start + ON_SCREEN_TOLERANCE_S
    if rec.appear > latest + _EPS:
        reasons.append(
            f"Visual {vid} appears at {_ts(rec.appear)}, {rec.appear - rec.start:.2f} s after the beat's first word "
            f"(allowed {ON_SCREEN_TOLERANCE_S:g} s)"
        )
    if rec.leave < rec.end - _EPS:
        reasons.append(f"Visual {vid} leaves at {_ts(rec.leave)}, before the beat's last word ends at {_ts(rec.end)}")
    # Gaps between the (allowed) appearance and the (required) end; a late appearance or an
    # early leave is already reported above.
    lo, hi = max(latest, rec.appear), min(rec.end, rec.leave)
    if spans is not None and hi > lo + _EPS:
        for a, b in _gaps(_visual_spans(spans, vid), lo, hi):
            reasons.append(f"Visual {vid} is not on screen from {_ts(a)} to {_ts(b)}")
    return reasons


def evaluate(lesson_id: str, timeline: Any, plan: Any, frame_checks: Any) -> VisualGateResult:
    """Visual_Gate of one lesson (see module docstring). Pure: no I/O, no clock."""
    inp = _Inputs()
    _parse_timeline(timeline, inp)
    _parse_plan(plan, inp)
    _parse_checks(frame_checks, inp)
    records = inp.records or []
    rep = _Report(records)
    rec_by_id = rep.by_id
    plan_by_id = {b.beat_id: b for b in inp.plan_beats or ()}

    # Beats: the plan's (every Explanation_Beat, including failed ones), else the render records'.
    beat_ids = [b.beat_id for b in inp.plan_beats] if inp.plan_beats else [r.beat_id for r in records]
    beat_ids = list(dict.fromkeys(beat_ids))
    failed_beats: set[str] = set()

    # Planner failures (Req 29.13, 31.2).
    for f in inp.plan_failures or ():
        bid = str(f.get("beat_id")) if _text(f.get("beat_id")) else None
        reason = str(f.get("reason") or "planner failure")
        detail = str(f.get("detail") or "")
        condition = SPEC_INVALID if reason == SPEC_INVALID_REASON else VISUAL_ON_SCREEN
        start, end = rep.beat_span(bid)
        rep.add(bid, start, end, condition, f"{reason}: {detail}" if detail else reason)
        if bid is not None:
            failed_beats.add(bid)

    # 1. Mapped Visual on screen during the beat's narration (Req 32.1).
    on_screen: set[str] = set()
    for bid in beat_ids:
        pb = plan_by_id.get(bid)
        rec = rec_by_id.get(bid)
        if pb is not None and pb.visual_id is None:
            if bid not in failed_beats:
                rep.add(bid, *rep.beat_span(bid), VISUAL_ON_SCREEN, "no Visual is mapped to the beat in the Visual_Plan")
            continue
        if rec is None:
            if inp.records is not None:
                rep.add(bid, None, None, VISUAL_ON_SCREEN, "no render record for the beat")
            continue
        reasons = _check_on_screen(rec, pb.visual_id if pb is not None else None, inp.spans)
        for reason in reasons:
            rep.add(bid, rec.start, rec.end, VISUAL_ON_SCREEN, reason)
        if not reasons:
            on_screen.add(bid)

    # 2. Static_Intervals (Req 29.5) and 3. title / card / background / blank spans (Req 29.6).
    intervals: tuple[StaticInterval, ...] | None = None
    violations: list[StaticInterval] = []
    if inp.events is not None and inp.narrated is not None:
        intervals = static_intervals(inp.events, inp.narrated)
        if inp.max_s is not None:
            violations = [i for i in intervals if i.exceeds(inp.max_s)]
            for iv in violations:
                for bid in rep.beats_in(iv.start, iv.end):
                    rep.add(bid, iv.start, iv.end, STATIC_INTERVAL,
                            f"no change in the Visual_Region for {iv.length_s:.1f} s "
                            f"(Max_Static_Interval {inp.max_s:g} s)")  # fmt: skip
    if inp.spans is not None and inp.narrated is not None and inp.max_s is not None:
        for iv in long_card_spans(inp.spans, inp.narrated, inp.max_s):
            for bid in rep.beats_in(iv.start, iv.end):
                rep.add(bid, iv.start, iv.end, CARD_SPAN,
                        f"only a title, section card, background or blank frame for {iv.length_s:.1f} s "
                        f"(Max_Static_Interval {inp.max_s:g} s)")  # fmt: skip

    # 4. Label mismatches (Req 31.11).
    for m in inp.mismatches or ():
        vid = str(m.get("visual_id")) if m.get("visual_id") is not None else "?"
        bid = str(m.get("beat_id")) if _text(m.get("beat_id")) else None
        if bid is None:
            bid = next((b.beat_id for b in inp.plan_beats or () if b.visual_id == vid), None)
            bid = bid or next((r.beat_id for r in records if r.visual_id == vid), None)
        when = f" at {m['timestamp']}" if _text(m.get("timestamp")) else ""
        rep.add(bid, *rep.beat_span(bid), LABEL_MISMATCH,
                f"label {m.get('label')!r} in Visual {vid}{when} matches no source")  # fmt: skip

    # 6. Text description of every non-demo Visual (Req 31.17).
    for pb in inp.plan_beats or ():
        if pb.visual_id is not None and pb.visual_type != DEMO_TYPE and not (pb.description or "").strip():
            rep.add(pb.beat_id, *rep.beat_span(pb.beat_id), DESCRIPTION,
                    f"Visual {pb.visual_id} has no text description (alt text)")  # fmt: skip

    # Req 32.4: every checked change visible in the rendered video.
    if inp.checks is not None:
        if inp.event_rows is not None:
            have = {(round(float(c["t"]), 3), str(c.get("kind"))) for c in inp.checks}
            for e in inp.event_rows:
                if e["kind"] in CHECKED_KINDS and (round(float(e["t"]), 3), str(e["kind"])) not in have:
                    inp.missing.append(f"frame-diff result for {e['kind']} at {_ts(float(e['t']))}")
        for c in inp.checks:
            if c["passed"]:
                continue
            t = float(c["t"])
            bid = str(c.get("beat_id")) if _text(c.get("beat_id")) else (rep.beats_in(t, t)[0])
            reason = str(c.get("reason") or "no frame within ±100 ms differs from the frame before")
            target = f" ({c['target']})" if _text(c.get("target")) else ""
            rep.add(bid, max(0.0, t - WINDOW_S), t + WINDOW_S, FRAME_DIFF,
                    f"{c.get('kind')}{target} recorded at {_ts(t)} is not visible: {reason}")  # fmt: skip

    # Coverage numbers (Req 32.1).
    coverage: float | None = None
    if inp.narrated is not None and inp.spans is not None and inp.records is not None:
        n0, n1 = inp.narrated
        total = n1 - n0
        if total > _EPS:
            bad = _merge((v.start, v.end) for v in violations)
            covered = 0.0
            for i, rec in enumerate(records):
                pb = plan_by_id.get(rec.beat_id)
                if inp.plan_beats is not None and (pb is None or pb.visual_id != rec.visual_id):
                    continue
                cur_end = records[i + 1].start if i + 1 < len(records) else n1
                shown = _clip(_visual_spans(inp.spans, rec.visual_id), max(rec.start, n0), min(cur_end, n1))
                covered += _measure(shown) - sum(_measure(_clip(bad, a, b)) for a, b in shown)
            coverage = round_tenth(min(100.0, max(0.0, 100.0 * covered / total)))
        else:
            coverage = 0.0
    longest = max((i.length_s for i in intervals), default=0.0) if intervals is not None else None

    return VisualGateResult(
        lesson_id=lesson_id,
        beats=len(beat_ids),
        beats_on_screen=len(on_screen),
        coverage_pct=coverage,
        longest_static_s=longest,
        label_mismatches=len(inp.mismatches or ()),
        demo_fallbacks=inp.fallbacks,
        frame_checks=len(inp.checks or ()),
        missing=tuple(dict.fromkeys(inp.missing)),
        failures=rep.sorted(),
    )


# ================================================================ the course


@dataclass(frozen=True)
class VisualQA:
    """Visual_Gate of every lesson with visual QA data (or a rendered video) in a course."""

    lessons: tuple[VisualGateResult, ...] = ()

    @property
    def present(self) -> bool:
        return bool(self.lessons)

    def gate(self) -> GateResult:
        return GateResult.from_findings(VISUAL_GATE, [f for lesson in self.lessons for f in lesson.findings()])

    def rows(self) -> list[dict[str, Any]]:
        return [lesson.to_dict() for lesson in self.lessons]


#: ``(slug, lesson_id, recorded events) -> frame-diff results`` (None: nothing to check against).
FrameChecker = Callable[[str, str, Sequence[Mapping[str, Any]]], Any]


def _lesson_ids_under(storage: FileStorage, prefix: str, suffixes: Sequence[str]) -> set[str]:
    out: set[str] = set()
    for key in storage.list(prefix):
        rest = key[len(prefix) + 1:] if key.startswith(prefix + "/") else ""
        if "/" in rest:
            continue
        for suffix in suffixes:
            if rest.endswith(suffix) and len(rest) > len(suffix):
                out.add(rest[: -len(suffix)])
    return out


def _load(storage: FileStorage, key: str) -> Any:
    try:
        if not storage.exists(key):
            return None
        return json.loads(storage.read_bytes(key).decode("utf-8"))
    except (OSError, ValueError, KeyError):
        return None


def check_visuals(
    storage: FileStorage,
    slug: str,
    *,
    lesson_ids: Collection[str] | None = None,
    frame_checker: FrameChecker | None = None,
) -> VisualQA:
    """Evaluate the Visual_Gate of every lesson in ``courses/<slug>/``.

    A course with no visual QA data gives an empty result (the gate is not
    reported). Once some lesson has visual QA data, a lesson with a rendered
    video but none fails with the missing data named (Req 32.13). Stored
    frame-diff results are used when present; otherwise ``frame_checker`` (if
    given) checks the recorded events against the rendered video now.
    """
    qa = f"courses/{slug}/qa"
    with_data = _lesson_ids_under(storage, qa, VISUAL_QA_SUFFIXES)
    if not with_data:
        return VisualQA()
    ids = with_data | _lesson_ids_under(storage, f"courses/{slug}/videos", (".mp4",))
    if lesson_ids is not None:
        ids &= set(lesson_ids)
    lessons = []
    for lid in sorted(ids):
        timeline = _load(storage, timeline_key(slug, lid))
        plan = _load(storage, plan_key(slug, lid))
        checks = _load(storage, framecheck_key(slug, lid))
        if checks is None and frame_checker is not None and isinstance(timeline, Mapping):
            events = timeline.get("events")
            if _list(events):
                try:
                    result = frame_checker(slug, lid, list(events))
                except Exception as exc:  # noqa: BLE001 - named as missing frame-diff results
                    logger.error("frame-diff check of %s/%s failed: %s", slug, lid, exc)
                    result = None
                if result is not None:
                    checks = [c.to_dict() if hasattr(c, "to_dict") else c for c in result]
        lessons.append(evaluate(lid, timeline, plan, checks))
    return VisualQA(tuple(lessons))


__all__ = [
    "CONDITIONS",
    "DESCRIPTION",
    "FRAME_CONDITIONS",
    "FRAME_DIFF",
    "LABEL_MISMATCH",
    "ON_SCREEN_TOLERANCE_S",
    "SPEC_INVALID",
    "STATIC_INTERVAL",
    "CARD_SPAN",
    "VISUAL_GATE",
    "VISUAL_ON_SCREEN",
    "BeatFailure",
    "FrameChecker",
    "VisualGateResult",
    "VisualQA",
    "check_visuals",
    "evaluate",
    "plan_key",
    "timeline_key",
]
