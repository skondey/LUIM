"""Demo share and demo emphasis of Hands_On_Lessons (Req 30.1, 30.2, 30.8-30.11).

* :func:`resolve_demo_emphasis` (Req 30.1, 30.11) turns the run parameter
  ``demo_emphasis`` into a demo ratio target: ``demo_heavy`` (also the value
  when the run has none) -> ``video.demo_ratio_target`` (default 0.7),
  ``balanced`` -> 0.35, ``off`` -> 0.0, a number from 0.0 to 0.95 inclusive
  -> that number. Anything else raises :class:`DemoEmphasisError`.
* :func:`validate_demo_settings` is the run-start pre-flight (Req 30.11): it
  checks ``demo_emphasis``, ``video.demo_ratio_target`` and
  ``video.demo_step_timeout_s`` together and raises one error naming every
  invalid setting with its permitted values or range, before any script is
  written.
* :func:`planned_demo_share` (Req 30.2) is the share of the script timeline in
  ``screen_capture`` shots, two decimal places. With a Pace_Profile each
  narrated section is re-estimated at its speaking rate and pauses.
* :func:`measured_demo_share` (Req 30.9) is the share of the rendered video
  (EDL) in ``screen_capture`` shots, unrounded.
* :func:`demo_share_warning` (Req 30.8, 30.10) reports a warning only when a
  Hands_On_Lesson's unrounded measured share is strictly below its target.
  It never fails a Quality_Gate.
* :func:`demo_presence_gate` (bugfix 2.26) fails a Hands_On_Lesson with demoable
  content when its rendered video has no real recorded ``screen_capture``
  segment, or every Demoable_Beat fell back. It names the lesson, the demoable
  beats/steps, the real demos shown and the fallback reasons. Concept and
  physical-skill lessons are exempt (None); a lesson with at least one real demo
  passes, below target or not (the warning above still applies).

All helpers are pure: no I/O, no clock.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from ddi_ai.video_pipeline.captions import split_sentences

DEMO_HEAVY = "demo_heavy"
BALANCED = "balanced"
OFF = "off"
DEMO_EMPHASIS_NAMES: tuple[str, ...] = (DEMO_HEAVY, BALANCED, OFF)
BALANCED_DEMO_RATIO = 0.35
DEMO_RATIO_MIN, DEMO_RATIO_MAX = 0.0, 0.95
DEMO_STEP_TIMEOUT_MIN_S, DEMO_STEP_TIMEOUT_MAX_S = 5.0, 600.0
DEFAULT_DEMO_RATIO_TARGET = 0.7
DEFAULT_DEMO_STEP_TIMEOUT_S = 60.0
SCREEN_CAPTURE = "screen_capture"
HANDS_ON = "hands-on"
# EDLEntry.fallback_kind of a screen_capture section with no recording in a Hands_On_Lesson.
DEMO_MISSING = "demo_missing"
# Label of slides that stand in for a step or demo that was not recorded.
NOT_RECORDED_LABEL = "not recorded"


class DemoEmphasisError(ValueError):
    """Script writing was refused: a demo setting is invalid (Req 30.11)."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems: tuple[str, ...] = tuple(problems)
        super().__init__("; ".join(self.problems))


# ================================================================ validation


def _number(value: Any) -> float | None:
    """``value`` as a finite float; None for bools, non-numbers, NaN and infinities."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _in_range(value: Any, lo: float, hi: float) -> bool:
    number = _number(value)
    return number is not None and lo <= number <= hi


def demo_ratio_target_problem(value: Any) -> str | None:
    """Why ``video.demo_ratio_target`` is invalid (None: valid)."""
    if _in_range(value, DEMO_RATIO_MIN, DEMO_RATIO_MAX):
        return None
    return (
        f"video.demo_ratio_target: {value!r} is not a number from {DEMO_RATIO_MIN:g} to "
        f"{DEMO_RATIO_MAX:g} inclusive"
    )


def demo_step_timeout_problem(value: Any) -> str | None:
    """Why ``video.demo_step_timeout_s`` is invalid (None: valid)."""
    if _in_range(value, DEMO_STEP_TIMEOUT_MIN_S, DEMO_STEP_TIMEOUT_MAX_S):
        return None
    return (
        f"video.demo_step_timeout_s: {value!r} is not a number from {DEMO_STEP_TIMEOUT_MIN_S:g} s to "
        f"{DEMO_STEP_TIMEOUT_MAX_S:g} s inclusive"
    )


def _emphasis_name(value: Any) -> str | None:
    if isinstance(value, str):
        name = value.strip().lower()
        if name in DEMO_EMPHASIS_NAMES:
            return name
    return None


def demo_emphasis_problem(value: Any) -> str | None:
    """Why the run parameter ``demo_emphasis`` is invalid (None: valid; no value is valid)."""
    if value is None or _emphasis_name(value) is not None or _in_range(value, DEMO_RATIO_MIN, DEMO_RATIO_MAX):
        return None
    return (
        f"demo_emphasis: {value!r} is not one of {', '.join(DEMO_EMPHASIS_NAMES)} "
        f"or a number from {DEMO_RATIO_MIN:g} to {DEMO_RATIO_MAX:g} inclusive"
    )


def resolve_demo_emphasis(emphasis: Any = None, demo_ratio_target: Any = DEFAULT_DEMO_RATIO_TARGET) -> float:
    """Demo ratio target for the run parameter ``demo_emphasis`` (Req 30.1).

    ``None`` resolves as ``demo_heavy``. Raises :class:`DemoEmphasisError` naming
    each invalid input (``demo_emphasis`` and/or ``video.demo_ratio_target``).
    """
    problems = [p for p in (demo_emphasis_problem(emphasis), demo_ratio_target_problem(demo_ratio_target)) if p]
    if problems:
        raise DemoEmphasisError(problems)
    name = DEMO_HEAVY if emphasis is None else _emphasis_name(emphasis)
    if name == DEMO_HEAVY:
        return float(demo_ratio_target)
    if name == BALANCED:
        return BALANCED_DEMO_RATIO
    if name == OFF:
        return 0.0
    return float(emphasis)


def validate_demo_settings(emphasis: Any, video: Any = None) -> float:
    """Run-start pre-flight before script writing (Req 30.11); returns the resolved target.

    ``video`` is the ``video`` config section (model, object or mapping); missing
    values take their defaults. Every invalid setting is named in one
    :class:`DemoEmphasisError`; nothing is written when it is raised.
    """
    target = _setting(video, "demo_ratio_target", DEFAULT_DEMO_RATIO_TARGET)
    timeout = _setting(video, "demo_step_timeout_s", DEFAULT_DEMO_STEP_TIMEOUT_S)
    problems = [
        p
        for p in (
            demo_emphasis_problem(emphasis),
            demo_ratio_target_problem(target),
            demo_step_timeout_problem(timeout),
        )
        if p
    ]
    if problems:
        raise DemoEmphasisError(problems)
    return resolve_demo_emphasis(emphasis, target)


def _setting(section: Any, name: str, default: Any) -> Any:
    if section is None:
        return default
    if isinstance(section, Mapping):
        return section.get(name, default)
    return getattr(section, name, default)


# ================================================================ shares


def _get(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def _section_seconds(section: Any, pace: Any | None) -> float:
    start = _number(_get(section, "start_seconds", 0.0)) or 0.0
    end = _number(_get(section, "end_seconds", 0.0)) or 0.0
    span = max(0.0, end - start)
    if pace is None:
        return span
    narration = str(_get(section, "narration", "") or "")
    words = _number(_get(section, "word_count"))
    words = float(len(narration.split())) if words is None else words
    wpm = _number(_get(pace, "speaking_rate_wpm"))
    if words <= 0 or wpm is None or wpm <= 0:
        return span  # nothing narrated: the section keeps its timeline span
    sentence_pause = _number(_get(pace, "sentence_pause_s", 0.0)) or 0.0
    sentences = max(1, len(split_sentences(narration)))
    return words / wpm * 60.0 + max(0.0, sentence_pause) * sentences


def planned_demo_share(timeline: Sequence[Any], pace: Any | None = None) -> float:
    """Planned Demo_Share of a script timeline, 0.00..1.00 to two decimal places (Req 30.2).

    ``timeline`` is the script's sections (``ScriptSection`` or mappings with
    ``shot``, ``start_seconds``, ``end_seconds`` and optionally ``narration`` /
    ``word_count``). Without ``pace`` the durations are the timeline spans. With a
    Pace_Profile (``ResolvedPace`` or its snapshot) each narrated section lasts its
    words at ``speaking_rate_wpm`` plus ``sentence_pause_s`` per sentence, and
    ``section_pause_s`` is added between sections to the total only.
    """
    durations = [(_section_seconds(s, pace), _get(s, "shot") == SCREEN_CAPTURE) for s in timeline]
    total = sum(d for d, _ in durations)
    if pace is not None and len(durations) > 1:
        section_pause = _number(_get(pace, "section_pause_s", 0.0)) or 0.0
        total += max(0.0, section_pause) * (len(durations) - 1)
    if total <= 0:
        return 0.0
    demo = sum(d for d, is_demo in durations if is_demo)
    return round(min(1.0, max(0.0, demo / total)), 2)


def measured_demo_share(edl: Any) -> float:
    """Measured Demo_Share of a rendered lesson (Req 30.9), unrounded.

    Total duration of the EDL entries rendered as ``screen_capture`` divided by
    the video's playback length (``total_frames``, outro included). ``edl`` is an
    ``EditDecisionList`` or its JSON mapping. Frames are used when present, else
    the entries' seconds and ``duration_seconds``.
    """
    entries = list(_get(edl, "entries") or [])
    total_frames = _number(_get(edl, "total_frames"))
    if total_frames is not None and total_frames > 0:
        demo = sum(_number(_get(e, "frames")) or 0.0 for e in entries if _get(e, "render") == SCREEN_CAPTURE)
        return min(1.0, max(0.0, demo / total_frames))
    total = _number(_get(edl, "duration_seconds")) or 0.0
    if total <= 0:
        return 0.0
    demo = 0.0
    for e in entries:
        if _get(e, "render") == SCREEN_CAPTURE:
            start = _number(_get(e, "start_seconds", 0.0)) or 0.0
            end = _number(_get(e, "end_seconds", 0.0)) or 0.0
            demo += max(0.0, end - start)
    return min(1.0, max(0.0, demo / total))


def whole_percent(share: float) -> int:
    """``share`` (0..1) as a whole percentage, halves rounded up (Req 30.9)."""
    return int((Decimal(str(float(share))) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


# ================================================================ warning


@dataclass(frozen=True)
class DemoShareWarning:
    """A Hands_On_Lesson whose measured Demo_Share is below its target (Req 30.10).

    Reported in the QA report only; it never fails the lesson's Quality_Gates.
    """

    lesson_id: str
    measured: float  # unrounded
    target: float

    @property
    def message(self) -> str:
        return (
            f"{self.lesson_id}: demo share {whole_percent(self.measured)}% is below the target "
            f"{whole_percent(self.target)}% (measured {self.measured:.4f}, target {self.target:.2f})"
        )

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["message"] = self.message
        return out


def demo_share_warning(
    lesson_id: str, measured: float, target: float | None, *, hands_on: bool = True
) -> DemoShareWarning | None:
    """The demo-share warning, or None (Req 30.8, 30.10).

    A warning exists only for a Hands_On_Lesson with a target whose unrounded
    ``measured`` share is strictly less than ``target``; an equal share is fine.
    """
    if not hands_on or target is None:
        return None
    if float(measured) < float(target):
        return DemoShareWarning(lesson_id=lesson_id, measured=float(measured), target=float(target))
    return None


# ================================================================ demo presence (bugfix C6)


def is_physical_skill(lesson: Any = None, script: Any = None) -> bool:
    """A physical-skill lesson or script: never a screen demo, never a demo-presence check."""
    return bool(_get(script, "physical_skill")) or bool(_get(lesson, "physical_skill"))


def is_hands_on_lesson(lesson: Any = None, script: Any = None) -> bool:
    """Hands_On_Lesson: course type ``hands-on``, or a technical, non-physical-skill script."""
    if is_physical_skill(lesson, script):
        return False
    ltype = _get(lesson, "type") or _get(script, "lesson_type")
    if str(ltype or "") == HANDS_ON:
        return True
    return bool(_get(script, "technical"))


def _demoable_beats(plan: Any) -> list[Any]:
    return [b for b in _get(plan, "beats") or [] if _get(b, "demoable")]


def _screen_capture_count(items: Any) -> int:
    return sum(1 for item in items or [] if _get(item, "shot") == SCREEN_CAPTURE)


def demoable_count(lesson: Any = None, script: Any = None, plan: Any = None, edl: Any = None) -> int:
    """Demoable content of a Hands_On_Lesson (0: none, or not a Hands_On_Lesson).

    In order: the Visual_Plan's Demoable_Beats; for a lesson typed ``hands-on``, its planned demo
    steps; the ``screen_capture`` sections of the rendered EDL, else of the script. A technical
    lesson of another type (theory, intro, ...) counts only beats and planned recordings, so a
    theory lesson that never planned a recording is not held to one.
    """
    if not is_hands_on_lesson(lesson, script):
        return 0
    beats = _demoable_beats(plan)
    if beats:
        return len(beats)
    ltype = _get(lesson, "type") or _get(script, "lesson_type")
    if str(ltype or "") == HANDS_ON:
        steps = [s for s in _get(_get(lesson, "demo"), "steps") or [] if str(s).strip()]
        if steps:
            return len(steps)
    planned = _screen_capture_count(_get(edl, "entries"))
    return planned or _screen_capture_count(_get(script, "sections"))


@dataclass(frozen=True)
class DemoPresenceResult:
    """Demo-presence gate of one Hands_On_Lesson (bugfix 2.26).

    Fails when the rendered video has no real recorded ``screen_capture`` segment, or when every
    Demoable_Beat fell back. A lesson with at least one real demo below its Demo_Share target
    passes here and keeps only the :class:`DemoShareWarning` (3.16).
    """

    lesson_id: str
    passed: bool
    demoable: int  # Demoable_Beats, planned demo steps or screen_capture sections
    shown: int  # EDL entries rendered from a real recording
    fallbacks: tuple[str, ...] = ()
    not_recorded: tuple[str, ...] = ()  # install steps no sandbox can record (shown as "not recorded")
    blocked: str | None = None  # why the demo could not be recorded (install sandbox, Docker, ...)

    @property
    def reason(self) -> str:
        what = f"{self.demoable} demoable beat(s)/step(s), {self.shown} shown as real recorded demos"
        if self.passed:
            return f"{self.lesson_id}: hands-on lesson has {what}"
        parts = [f"{self.lesson_id}: talk-only hands-on lesson: {what}"]
        if self.blocked:
            parts.append(self.blocked)
        if self.fallbacks:
            parts.append("fallbacks: " + "; ".join(self.fallbacks))
        else:
            parts.append("fallbacks: no demo was recorded or planned as screen_capture")
        return "; ".join(parts)

    @property
    def message(self) -> str:
        return self.reason

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["fallbacks"] = list(self.fallbacks)
        out["not_recorded"] = list(self.not_recorded)
        out["reason"] = self.reason
        return out


def _real_demo_entries(edl: Any) -> list[Any]:
    return [
        e for e in _get(edl, "entries") or []
        if _get(e, "render") == SCREEN_CAPTURE and (_number(_get(e, "frames")) or 0) > 0
    ]  # fmt: skip


def _fallback_reasons(edl: Any, plan: Any) -> list[str]:
    out: list[str] = []
    for e in _get(edl, "entries") or []:
        if _get(e, "fallback_kind") == DEMO_MISSING or (
            _get(e, "shot") == SCREEN_CAPTURE and _get(e, "render") != SCREEN_CAPTURE
        ):
            out.append(f"{_get(e, 'id')}: {_get(e, 'fallback') or 'no recorded screen capture'}")
    for f in _get(plan, "demo_fallbacks") or []:
        out.append(f"{_get(f, 'beat_id')}: {_get(f, 'failure')} ({_get(f, 'command')})")
    return out


def _all_beats_fell_back(plan: Any) -> bool:
    beats = _demoable_beats(plan)
    if not beats:
        return False
    return all(_get(_get(b, "visual"), "type") != "demo" for b in beats)


def demo_presence_gate(
    edl: Any, plan: Any, lesson: Any, *, script: Any = None, install: Any = None
) -> DemoPresenceResult | None:
    """Demo-presence gate of a rendered lesson; None when it does not apply (bugfix 2.26, 3.16, 3.17).

    ``edl`` is the rendered ``EditDecisionList`` (or its JSON), ``plan`` the Visual_Plan (or None),
    ``lesson`` the course :class:`~ddi_ai.models.course.Lesson` (or mapping), ``script`` the lesson
    script and ``install`` the install sandbox spec when the lesson has one. Concept and
    physical-skill lessons, and Hands_On_Lessons without demoable content, are exempt.
    """
    demoable = demoable_count(lesson, script, plan, edl)
    if demoable <= 0:
        return None
    lesson_id = str(_get(lesson, "id") or _get(script, "lesson_id") or _get(edl, "lesson_id") or "?")
    shown = len(_real_demo_entries(edl))
    passed = shown > 0 and measured_demo_share(edl) > 0 and not _all_beats_fell_back(plan)
    fallbacks = tuple(dict.fromkeys(_fallback_reasons(edl, plan)))
    blocked = _get(install, "blocked_reason") if install is not None else None
    not_recorded = tuple(str(s) for s in _get(install, "not_recorded") or []) if install is not None else ()
    return DemoPresenceResult(
        lesson_id=lesson_id, passed=passed, demoable=demoable, shown=shown, fallbacks=fallbacks,
        not_recorded=not_recorded, blocked=str(blocked) if blocked and not passed else None,
    )  # fmt: skip


__all__ = [
    "BALANCED",
    "BALANCED_DEMO_RATIO",
    "DEFAULT_DEMO_RATIO_TARGET",
    "DEFAULT_DEMO_STEP_TIMEOUT_S",
    "DEMO_EMPHASIS_NAMES",
    "DEMO_HEAVY",
    "DEMO_MISSING",
    "DEMO_RATIO_MAX",
    "DEMO_RATIO_MIN",
    "DEMO_STEP_TIMEOUT_MAX_S",
    "DEMO_STEP_TIMEOUT_MIN_S",
    "HANDS_ON",
    "NOT_RECORDED_LABEL",
    "OFF",
    "DemoEmphasisError",
    "DemoPresenceResult",
    "DemoShareWarning",
    "demo_emphasis_problem",
    "demo_presence_gate",
    "demo_ratio_target_problem",
    "demo_share_warning",
    "demoable_count",
    "is_hands_on_lesson",
    "is_physical_skill",
    "demo_step_timeout_problem",
    "measured_demo_share",
    "planned_demo_share",
    "resolve_demo_emphasis",
    "validate_demo_settings",
    "whole_percent",
]
