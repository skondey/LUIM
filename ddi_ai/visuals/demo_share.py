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


__all__ = [
    "BALANCED",
    "BALANCED_DEMO_RATIO",
    "DEFAULT_DEMO_RATIO_TARGET",
    "DEFAULT_DEMO_STEP_TIMEOUT_S",
    "DEMO_EMPHASIS_NAMES",
    "DEMO_HEAVY",
    "DEMO_RATIO_MAX",
    "DEMO_RATIO_MIN",
    "DEMO_STEP_TIMEOUT_MAX_S",
    "DEMO_STEP_TIMEOUT_MIN_S",
    "OFF",
    "DemoEmphasisError",
    "DemoShareWarning",
    "demo_emphasis_problem",
    "demo_ratio_target_problem",
    "demo_share_warning",
    "demo_step_timeout_problem",
    "measured_demo_share",
    "planned_demo_share",
    "resolve_demo_emphasis",
    "validate_demo_settings",
    "whole_percent",
]
