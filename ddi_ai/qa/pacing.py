"""Pacing QA for the QA_Critic (Req 1.6, 1.10, 2.8, 3.1-3.7).

Two gates, evaluated per lesson from the lesson's pacing QA data
``courses/<slug>/qa/<lesson_id>.pacing.json`` (:func:`pacing_qa_key`):

* **pacing**: Speaking_Rate warnings (Req 1.6) and not-measurable warnings
  (Req 1.10) are *minor* findings and never fail the gate. Slides on screen
  more than 100 ms short of their required Slide_Dwell are pacing failures
  (*major*, Req 2.8), naming the slide and the shortfall in seconds.
* **duration**: measured video length against the pace-adjusted target
  (±15 %, both bounds inclusive, Req 3.3). The target is computed from the
  ``ResolvedPace`` snapshot stored with the lesson at render time, never from
  the current config (Req 3.1). A missing or invalid input fails the lesson's
  duration gate and is named (Req 3.6); other gates keep running. A target
  above the maximum lesson length is flagged for human review with the
  overrun in minutes (Req 3.4) without changing the gate result.

Lesson pacing QA data (JSON object; written by the narration / render steps)::

    {
      "pace": {...},                  # ResolvedPace.to_dict() used to synthesise + render (Req 3.1)
      "narration": {...},             # NarrationTimeline.to_dict(): sections, sentences, pauses, pace
      "slides": [{"slide_id": "s1", "words": 12, "required_dwell_s": 5.2,
                  "measured_s": 5.25, "narration_s": 4.2}],   # narration_s optional, see below
      "demos": [{"demo_id": "d1", "paced_s": 41.5}],
      "measured_duration_s": 612.4,   # playback length of the rendered lesson video
      "rendered_at": "2025-01-01T00:00:00Z"   # optional
    }

``pace`` falls back to ``narration.pace``. A slide's narration duration (for
the extra-slide-time component, Req 3.2) is ``narration_s`` when recorded,
otherwise the span of the narration sentences whose ``section_id`` equals the
slide id; with neither the input is missing (Req 3.6). The flat layout (the
``NarrationTimeline`` keys at top level instead of under ``narration``) is
accepted too.

Nothing is cached: every QA run, and :func:`refresh_report` after a re-render,
recomputes the target and gate from the stored data and replaces the earlier
values in the QA report (Req 3.7).
"""

from __future__ import annotations

import json
import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ddi_ai.pacing.formulas import (
    DURATION_GATE_TOLERANCE,
    DemoTiming,
    LessonInputs,
    PacingWarning,
    SlideTiming,
    TargetResult,
    deviation_pct,
    duration_gate,
    dwell_shortfall,
    format_mmss,
    overrun_minutes,
    pace_adjusted_target,
    rate_warning,
    speaking_rate,
)
from ddi_ai.qa.findings import Finding, GateResult

if TYPE_CHECKING:  # pragma: no cover
    from ddi_ai.agents.qa_critic import QAReport
    from ddi_ai.storage.files import FileStorage

__all__ = [
    "DEFAULT_MAX_LESSON_MINUTES",
    "DURATION_GATE",
    "MAX_LESSON_MINUTES_RANGE",
    "OVERRUN_ITEM_PREFIX",
    "PACING_GATE",
    "PACING_GATES",
    "PACING_QA_SUFFIX",
    "DwellFailure",
    "LessonPacing",
    "PacingQA",
    "apply_to_report",
    "check_pacing",
    "evaluate_lesson",
    "lesson_inputs_from_qa",
    "pacing_qa_key",
    "refresh_report",
    "validate_max_lesson_minutes",
]

PACING_GATE = "pacing"
DURATION_GATE = "duration"
PACING_GATES: tuple[str, ...] = (PACING_GATE, DURATION_GATE)
OVERRUN_ITEM_PREFIX = "pacing_overrun:"
PACING_QA_SUFFIX = ".pacing.json"
# Req 3.4: maximum lesson length, default 15 min, configurable from 5 to 60 min.
DEFAULT_MAX_LESSON_MINUTES = 15
MAX_LESSON_MINUTES_RANGE: tuple[int, int] = (5, 60)
# Req 1.6 default when the snapshot has no tolerance.
DEFAULT_RATE_TOLERANCE_PCT = 10.0
_GATE_PCT = float(DURATION_GATE_TOLERANCE * 100)


def pacing_qa_key(slug: str, lesson_id: str) -> str:
    """``courses/<slug>/qa/<lesson_id>.pacing.json``: a lesson's pacing QA data."""
    return f"courses/{slug}/qa/{lesson_id}{PACING_QA_SUFFIX}"


def validate_max_lesson_minutes(value: Any) -> float:
    """The maximum lesson length in minutes, refused outside 5..60 (Req 3.4)."""
    lo, hi = MAX_LESSON_MINUTES_RANGE
    if not _num(value) or not lo <= value <= hi:
        raise ValueError(f"maximum lesson length must be a number from {lo} to {hi} minutes, got {value!r}")
    return float(value)


# ------------------------------------------------------------------ helpers


def _num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _count(value: Any) -> bool:
    return _num(value) and value >= 0 and float(value).is_integer()


def _seq(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))


def _first(data: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if data.get(key) is not None:
            return data[key]
    return None


def _as_mapping(value: Any) -> Mapping[str, Any] | None:
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict) and not isinstance(value, Mapping):
        value = to_dict()
    return value if isinstance(value, Mapping) else None


def _seconds(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".") if value else "0"


# ----------------------------------------------------------------- results


@dataclass(frozen=True)
class DwellFailure:
    """A slide shown more than 100 ms short of its required Slide_Dwell (Req 2.8)."""

    slide_id: str
    required_dwell_s: float
    measured_s: float
    shortfall_s: float
    words: int | None = None

    @property
    def message(self) -> str:
        return (
            f"slide {self.slide_id}: {_seconds(self.shortfall_s)} s short of its required dwell "
            f"(on screen {_seconds(self.measured_s)} s, required {_seconds(self.required_dwell_s)} s)"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "slide_id": self.slide_id,
            "words": self.words,
            "required_dwell_s": self.required_dwell_s,
            "measured_s": self.measured_s,
            "shortfall_s": self.shortfall_s,
            "message": self.message,
        }


@dataclass(frozen=True)
class LessonPacing:
    """One lesson's pacing QA result and its QA report row (Req 3.5)."""

    lesson_id: str
    profile: str | None
    target_s: int | None
    measured_s: float | None
    deviation_pct: float | None
    gate_passed: bool
    max_length_min: float = DEFAULT_MAX_LESSON_MINUTES
    overrun_min: float | None = None
    errors: tuple[str, ...] = ()
    warnings: tuple[PacingWarning, ...] = ()
    dwell_failures: tuple[DwellFailure, ...] = ()
    invalid_slides: tuple[str, ...] = ()
    target: TargetResult | None = None
    rendered_at: str | None = None

    @property
    def result(self) -> str:
        """Duration gate result: ``"pass"`` or ``"fail"`` (Req 3.3, 3.5)."""
        return "pass" if self.gate_passed else "fail"

    @property
    def target_mmss(self) -> str | None:
        return format_mmss(self.target_s) if self.target_s is not None else None

    @property
    def measured_mmss(self) -> str | None:
        return format_mmss(self.measured_s) if _num(self.measured_s) and self.measured_s >= 0 else None

    @property
    def human_review(self) -> bool:
        return self.overrun_min is not None

    @property
    def review_item(self) -> str:
        return f"{OVERRUN_ITEM_PREFIX}{self.lesson_id}"

    @property
    def review_reason(self) -> str:
        return (
            f"pace-adjusted target {self.target_mmss} exceeds the {self.max_length_min:g} min maximum "
            f"lesson length by {self.overrun_min:.1f} min"
        )

    def findings(self) -> list[Finding]:
        lid = self.lesson_id
        out = [
            Finding(gate=PACING_GATE, severity="minor", item=lid, message=f"pacing warning: {w.message}")
            for w in self.warnings
        ]
        out += [
            Finding(gate=PACING_GATE, severity="major", item=lid, message=f"pacing failure: {f.message}")
            for f in self.dwell_failures
        ]
        out += [
            Finding(gate=PACING_GATE, severity="major", item=lid, message=f"invalid slide dwell record: {m}")
            for m in self.invalid_slides
        ]
        profile = self.profile or "unknown"
        if self.errors:
            out.append(Finding(
                gate=DURATION_GATE, severity="major", item=lid,
                message=f"duration gate failed: missing or invalid input: {'; '.join(self.errors)}",
            ))
        else:
            dev = f"{self.deviation_pct:+.1f}%" if self.deviation_pct is not None else "n/a"
            text = (
                f"measured {self.measured_mmss} vs pace-adjusted target {self.target_mmss} "
                f"({dev}, allowed ±{_GATE_PCT:g}%; Pace_Profile {profile})"
            )
            if self.gate_passed:
                out.append(Finding(gate=DURATION_GATE, severity="minor", item=lid, message=f"duration ok: {text}"))
            else:
                out.append(Finding(gate=DURATION_GATE, severity="major", item=lid,
                                   message=f"duration gate failed: {text}"))
        if self.human_review:
            # Reported next to the gate result; minor, so it never changes it (Req 3.4).
            out.append(Finding(gate=DURATION_GATE, severity="minor", item=lid,
                               message=f"flagged for human review: {self.review_reason}"))
        return out

    def to_dict(self) -> dict[str, Any]:
        """QA report row: profile, target, measured, deviation, result, mm:ss (Req 3.5)."""
        return {
            "lesson_id": self.lesson_id,
            "profile": self.profile,
            "target_s": self.target_s,
            "target": self.target_mmss,
            "measured_s": self.measured_s,
            "measured": self.measured_mmss,
            "deviation_pct": self.deviation_pct,
            "result": self.result,
            "errors": list(self.errors),
            "human_review": self.human_review,
            "overrun_min": self.overrun_min,
            "max_length_min": self.max_length_min,
            "warnings": [w.to_dict() for w in self.warnings],
            "dwell_failures": [f.to_dict() for f in self.dwell_failures],
            "rendered_at": self.rendered_at,
        }


# ------------------------------------------------------------------ inputs


def _narration(data: Mapping[str, Any]) -> Mapping[str, Any] | None:
    narration = _as_mapping(data.get("narration"))
    if narration is not None:
        return narration
    return data if "sections" in data else None  # flat layout


def _pace(data: Mapping[str, Any], narration: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    for candidate in (data.get("pace"), narration.get("pace") if narration is not None else None):
        pace = _as_mapping(candidate)
        if pace:
            return pace
    return None


def _section_id(section: Any, index: int) -> str:
    if isinstance(section, Mapping):
        sid = _first(section, "section_id", "id")
        if sid is not None and str(sid).strip():
            return str(sid)
    return f"#{index + 1}"


def _slide_id(record: Any, index: int) -> str:
    if isinstance(record, Mapping):
        sid = _first(record, "slide_id", "id")
        if sid is not None and str(sid).strip():
            return str(sid)
    return f"#{index + 1}"


def _section_spans(narration: Mapping[str, Any]) -> dict[str, float]:
    """``section_id -> last sentence end - first sentence start`` (pauses inside included)."""
    starts: dict[str, float] = {}
    ends: dict[str, float] = {}
    for row in narration.get("sentences") or ():
        if not isinstance(row, Mapping) or not _num(row.get("start")) or not _num(row.get("end")):
            continue
        sid = str(row.get("section_id"))
        starts[sid] = min(starts.get(sid, math.inf), float(row["start"]))
        ends[sid] = max(ends.get(sid, -math.inf), float(row["end"]))
    return {sid: max(0.0, ends[sid] - starts[sid]) for sid in starts}


def lesson_inputs_from_qa(data: Mapping[str, Any]) -> tuple[LessonInputs | None, list[str]]:
    """:class:`LessonInputs` from lesson pacing QA data, or the missing inputs by name (Req 3.2, 3.6).

    Values that are present but invalid are passed through, so
    :func:`pace_adjusted_target` names them.
    """
    narration = _narration(data)
    if narration is None:
        return None, ["narration: no recorded narration timeline"]
    errors: list[str] = []

    sections = narration.get("sections")
    words: Any = 0
    if not _seq(sections):
        errors.append("narration.sections: missing")
    else:
        for i, section in enumerate(sections):
            value = section.get("words") if isinstance(section, Mapping) else None
            if not _count(value):
                errors.append(f"section {_section_id(section, i)}: narrated words {value!r} is not a whole number >= 0")
            else:
                words += int(value)

    sentences = narration.get("sentence_count")
    if sentences is None and _seq(narration.get("sentences")):
        sentences = len(narration["sentences"])
    if sentences is None:
        errors.append("narration.sentences: missing")

    boundaries = narration.get("section_boundaries")
    if boundaries is None and _seq(narration.get("pauses")):
        boundaries = sum(1 for p in narration["pauses"] if isinstance(p, Mapping) and p.get("kind") == "section")
    if boundaries is None:
        errors.append("narration.pauses: missing (section boundaries unknown)")

    slides: list[SlideTiming] = []
    raw_slides = data.get("slides")
    if raw_slides is not None and not _seq(raw_slides):
        errors.append("slides: not a list of slide records")
    spans = _section_spans(narration) if raw_slides else {}
    for i, record in enumerate(raw_slides if _seq(raw_slides) else ()):
        sid = _slide_id(record, i)
        if not isinstance(record, Mapping):
            errors.append(f"slide {sid}: not a slide record")
            continue
        narration_s = _first(record, "narration_s", "narration_duration_s")
        if narration_s is None:
            narration_s = spans.get(sid)
        if narration_s is None:
            errors.append(f"slide {sid}: narration duration (narration_s) missing")
            continue
        slides.append(SlideTiming(words=record.get("words"), narration_s=narration_s, slide_id=sid))

    demos: list[DemoTiming] = []
    raw_demos = data.get("demos")
    if raw_demos is not None and not _seq(raw_demos):
        errors.append("demos: not a list of demo records")
    for i, record in enumerate(raw_demos if _seq(raw_demos) else ()):
        if not isinstance(record, Mapping):
            demos.append(DemoTiming(f"#{i + 1}", None))
            continue
        did = _first(record, "demo_id", "id")
        demos.append(DemoTiming(str(did) if did is not None else f"#{i + 1}", record.get("paced_s")))

    if errors:
        return None, errors
    return LessonInputs(
        narrated_words=words, sentences=sentences, section_boundaries=boundaries,
        slides=tuple(slides), demos=tuple(demos),
    ), []


# --------------------------------------------------------------- the checks


def _section_rate(section: Any) -> float | None:
    if not isinstance(section, Mapping) or section.get("measurable") is False:
        return None
    if "rate" in section:
        rate = section.get("rate")
        return float(rate) if _num(rate) and rate > 0 else None
    try:
        return speaking_rate(section.get("words"), section.get("spoken_s"))
    except ValueError:
        return None


def _rate_warnings(narration: Mapping[str, Any] | None, pace: Mapping[str, Any] | None) -> list[PacingWarning]:
    """Req 1.6 / 1.10 warnings per section. Without a valid target rate there is nothing to compare."""
    if narration is None or pace is None or not _seq(narration.get("sections")):
        return []
    target = pace.get("speaking_rate_wpm")
    if not _num(target) or target <= 0:
        return []  # the duration gate names the missing / invalid rate
    tol = pace.get("rate_tolerance_pct")
    tol = float(tol) if _num(tol) and tol >= 0 else DEFAULT_RATE_TOLERANCE_PCT
    out = []
    for i, section in enumerate(narration["sections"]):
        warning = rate_warning(_section_rate(section), int(target), tol, section_id=_section_id(section, i))
        if warning is not None:
            out.append(warning)
    return out


def _dwell_checks(raw: Any) -> tuple[list[DwellFailure], list[str]]:
    """Req 2.8 failures from ``{slide_id, words, required_dwell_s, measured_s}`` records."""
    failures: list[DwellFailure] = []
    invalid: list[str] = []
    if raw is None:
        return failures, invalid
    if not _seq(raw):
        return failures, ["slides: not a list of slide records"]
    for i, record in enumerate(raw):
        sid = _slide_id(record, i)
        if not isinstance(record, Mapping):
            invalid.append(f"slide {sid}: not a slide record")
            continue
        required, measured = record.get("required_dwell_s"), record.get("measured_s")
        bad = [
            f"{name} {value!r} is not a number >= 0"
            for name, value in (("required_dwell_s", required), ("measured_s", measured))
            if not _num(value) or value < 0
        ]
        if bad:
            invalid.append(f"slide {sid}: {'; '.join(bad)}")
            continue
        short = dwell_shortfall(required, measured)
        if short is not None:
            words = record.get("words")
            failures.append(DwellFailure(
                slide_id=sid, required_dwell_s=float(required), measured_s=float(measured),
                shortfall_s=round(short, 3), words=int(words) if _count(words) else None,
            ))
    return failures, invalid


def evaluate_lesson(
    lesson_id: str, data: Any, *, max_length_min: float = DEFAULT_MAX_LESSON_MINUTES
) -> LessonPacing:
    """Pacing warnings, dwell failures, pace-adjusted duration gate and overrun flag of one lesson.

    ``data`` is the lesson's pacing QA data (module docstring); ``None`` or a
    non-object means it is missing, which fails the duration gate (Req 3.6).
    """
    max_min = validate_max_lesson_minutes(max_length_min)
    if not isinstance(data, Mapping):
        return LessonPacing(
            lesson_id=lesson_id, profile=None, target_s=None, measured_s=None, deviation_pct=None,
            gate_passed=False, max_length_min=max_min,
            errors=("pacing QA data: missing or not a JSON object",),
        )
    narration = _narration(data)
    pace = _pace(data, narration)
    warnings = _rate_warnings(narration, pace)
    failures, invalid = _dwell_checks(data.get("slides"))

    inputs, input_errors = lesson_inputs_from_qa(data)
    target = pace_adjusted_target(inputs, pace)
    errors = [e for e in target.errors if not (inputs is None and e == "lesson_inputs: missing")]
    errors += [e for e in input_errors if e not in errors]

    measured = _first(data, "measured_duration_s", "video_duration_s")
    if measured is None:
        errors.append("measured_duration_s: missing (no rendered video length)")
    elif not _num(measured) or measured < 0:
        errors.append(f"measured_duration_s: {measured!r} is not a number >= 0")
    measured_s = float(measured) if _num(measured) and measured >= 0 else None

    target_s = target.target_s
    dev = deviation_pct(measured_s, target_s) if measured_s is not None and target_s else None
    passed = not errors and target_s is not None and measured_s is not None and duration_gate(measured_s, target_s)
    overrun = overrun_minutes(target_s, max_min) if target_s is not None else None
    rendered_at = data.get("rendered_at")
    return LessonPacing(
        lesson_id=lesson_id,
        profile=target.profile,
        target_s=target_s,
        measured_s=measured_s,
        deviation_pct=dev,
        gate_passed=passed,
        max_length_min=max_min,
        overrun_min=overrun,
        errors=tuple(errors),
        warnings=tuple(warnings),
        dwell_failures=tuple(failures),
        invalid_slides=tuple(invalid),
        target=target,
        rendered_at=str(rendered_at) if rendered_at is not None else None,
    )


# --------------------------------------------------------------- the course


@dataclass(frozen=True)
class PacingQA:
    """Pacing QA of every lesson with pacing data (or a rendered video) in a course."""

    lessons: tuple[LessonPacing, ...] = field(default=())

    @property
    def present(self) -> bool:
        return bool(self.lessons)

    def gates(self) -> list[GateResult]:
        """``pacing`` then ``duration`` gate results."""
        findings = [f for lesson in self.lessons for f in lesson.findings()]
        return [GateResult.from_findings(g, [f for f in findings if f.gate == g]) for g in PACING_GATES]

    def overruns(self) -> list[LessonPacing]:
        return [lesson for lesson in self.lessons if lesson.human_review]

    def rows(self) -> list[dict[str, Any]]:
        return [lesson.to_dict() for lesson in self.lessons]


def _lesson_ids_under(storage: FileStorage, prefix: str, suffix: str) -> set[str]:
    out = set()
    for key in storage.list(prefix):
        rest = key[len(prefix) + 1:] if key.startswith(prefix + "/") else ""
        if rest.endswith(suffix) and "/" not in rest and len(rest) > len(suffix):
            out.add(rest[: -len(suffix)])
    return out


def _load(storage: FileStorage, key: str) -> Any:
    try:
        return json.loads(storage.read_bytes(key).decode("utf-8"))
    except (OSError, ValueError, KeyError):
        return None


def check_pacing(
    storage: FileStorage,
    slug: str,
    *,
    lesson_ids: Collection[str] | None = None,
    max_length_min: float = DEFAULT_MAX_LESSON_MINUTES,
) -> PacingQA:
    """Evaluate every lesson's pacing QA data in ``courses/<slug>/qa/``.

    A course without any pacing QA data gives an empty result (the gates are
    not reported). Once some lesson has pacing data, a lesson with a rendered
    video (``videos/<id>.mp4``) but none fails its duration gate (Req 3.6).
    ``lesson_ids`` limits a partial run to those lessons.
    """
    max_min = validate_max_lesson_minutes(max_length_min)
    with_data = _lesson_ids_under(storage, f"courses/{slug}/qa", PACING_QA_SUFFIX)
    if not with_data:
        return PacingQA()
    ids = with_data | _lesson_ids_under(storage, f"courses/{slug}/videos", ".mp4")
    if lesson_ids is not None:
        ids &= set(lesson_ids)
    lessons = []
    for lid in sorted(ids):
        data = _load(storage, pacing_qa_key(slug, lid)) if lid in with_data else None
        lessons.append(evaluate_lesson(lid, data, max_length_min=max_min))
    return PacingQA(tuple(lessons))


# ---------------------------------------------------------- re-render (3.7)


def refresh_report(
    storage: FileStorage,
    slug: str,
    *,
    max_length_min: float = DEFAULT_MAX_LESSON_MINUTES,
    lesson_ids: Collection[str] | None = None,
    write: bool = True,
) -> QAReport | None:
    """Recompute pacing in an existing QA report after a re-synthesis / re-render (Req 3.7).

    Replaces the ``pacing`` / ``duration`` gates, the per-lesson pacing rows and
    the overrun review items of ``courses/<slug>/qa/report.json``, then
    recomputes ``blocking_reasons`` / ``publish_allowed``. Other gates are kept.
    Returns ``None`` when there is no readable report yet (the next QA run
    computes everything).
    """
    from ddi_ai.agents import qa_critic as qc  # lazy: qa_critic imports this module

    key = qc.report_keys(slug)[0]
    if not storage.exists(key):
        return None
    try:
        report = qc.QAReport.model_validate_json(storage.read_bytes(key))
    except (OSError, ValueError):
        return None
    pacing = check_pacing(storage, slug, lesson_ids=lesson_ids, max_length_min=max_length_min)
    apply_to_report(report, pacing, approvals=qc.load_approvals(storage, slug))
    if write:
        qc.write_report(storage, report)
    return report


def apply_to_report(report: QAReport, pacing: PacingQA, *, approvals: Mapping[str, Mapping[str, Any]]) -> QAReport:
    """Put ``pacing`` into ``report``, replacing any earlier pacing values (Req 3.7)."""
    from ddi_ai.agents import qa_critic as qc

    gates = [g for g in report.gates if g.gate not in PACING_GATES]
    new_gates = pacing.gates() if pacing.present else []
    review_at = next((i for i, g in enumerate(gates) if g.gate == qc.REVIEW_GATE), len(gates))
    gates[review_at:review_at] = new_gates

    items = [it for it in report.review_items if not it.item.startswith(OVERRUN_ITEM_PREFIX)]
    overrun_items = qc.apply_approvals(
        [qc.ReviewItem(item=lp.review_item, reason=lp.review_reason) for lp in pacing.overruns()],
        dict(approvals),
    )
    items += overrun_items
    for i, g in enumerate(gates):
        if g.gate == qc.REVIEW_GATE:
            kept = [f for f in g.findings if not f.item.startswith(OVERRUN_ITEM_PREFIX)]
            gates[i] = qc.review_gate(overrun_items, kept)
    report.gates = gates
    report.review_items = items
    report.pacing = pacing.rows()
    partial = report.partial_run
    report.blocking_reasons = qc.blocking_reasons(report)
    if partial:
        report.blocking_reasons.append(f"{partial} (a partial course is never published)")
    report.publish_allowed = not report.blocking_reasons
    return report
