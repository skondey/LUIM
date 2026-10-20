"""Pure pacing formulas (Req 1.5, 1.6, 1.10, 2.3, 2.4, 3.2, 3.3, 3.5, 3.6).

No I/O and no config loading: every function takes already resolved values.
``pace`` arguments accept a :class:`ddi_ai.pacing.profile.ResolvedPace` or its
JSON snapshot (``ResolvedPace.to_dict()``, as stored in lesson QA data, Req 3.1).

Boundary comparisons that the requirements state as "exactly equal" (rate
tolerance, ±15 % duration gate) are made on the exact decimal value of each
number, so ``143.0`` against ``130 ± 10 %`` is on the bound, not one float ulp
past it.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from typing import Any, Literal

from ddi_ai.config.schema import PACE_PROFILES

__all__ = [
    "DURATION_GATE_TOLERANCE",
    "DWELL_TOLERANCE_S",
    "MAX_MMSS_SECONDS",
    "DemoTiming",
    "LessonInputs",
    "PacingWarning",
    "SlideText",
    "SlideTiming",
    "TargetResult",
    "deviation_pct",
    "duration_gate",
    "dwell_shortfall",
    "format_mmss",
    "onscreen_words",
    "overrun_minutes",
    "pace_adjusted_target",
    "parse_mmss",
    "rate_warning",
    "required_dwell",
    "speaking_rate",
]

# Req 3.3: measured duration within ±15 % of the target, both bounds inclusive.
DURATION_GATE_TOLERANCE = Fraction(15, 100)
# Req 2.4 / 2.8: slide dwell tolerance.
DWELL_TOLERANCE_S = 0.1
# Property 9: whole seconds 0..359,999 (99:59:59) round-trip through mm:ss.
MAX_MMSS_SECONDS = 359_999

# Ranges of the pace values the target formula reads (mirror config.schema.PacingOverrides).
_TARGET_RANGES: dict[str, tuple[float, float, str]] = {
    "sentence_pause_s": (0.0, 2.0, " s"),
    "section_pause_s": (0.0, 5.0, " s"),
    "min_slide_dwell_s": (1.0, 15.0, " s"),
    "reading_s_per_word": (0.0, 1.0, " s"),
}
_RATE_MIN, _RATE_MAX = 90, 180

_MMSS = re.compile(r"(\d+):([0-5]\d)", re.ASCII)


# ------------------------------------------------------------------ helpers


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_count(value: Any) -> bool:
    """A whole number >= 0 (``3`` or ``3.0``; never ``True``)."""
    return _is_number(value) and value >= 0 and float(value).is_integer()


def _exact(value: int | float) -> Fraction:
    """Exact decimal value of ``value`` (``0.1`` -> 1/10, not the binary approximation)."""
    if isinstance(value, int):
        return Fraction(value)
    return Fraction(repr(float(value)))


def _round_half_up(value: float) -> int:
    return math.floor(_exact(value) + Fraction(1, 2))


def _pace_value(pace: Any, key: str) -> Any:
    if isinstance(pace, Mapping):
        return pace.get(key)
    return getattr(pace, key, None)


def _require_number(name: str, value: Any, *, minimum: float = 0.0) -> float:
    if not _is_number(value) or value < minimum:
        raise ValueError(f"{name} must be a finite number >= {minimum:g}, got {value!r}")
    return float(value)


def _require_count(name: str, value: Any) -> int:
    if not _is_count(value):
        raise ValueError(f"{name} must be a whole number >= 0, got {value!r}")
    return int(value)


# ------------------------------------------------------------ speaking rate


@dataclass(frozen=True)
class PacingWarning:
    """A pacing warning for one section (Req 1.6, 1.10). Never fails a Quality_Gate."""

    kind: Literal["rate_deviation", "not_measurable"]
    section_id: str | None
    measured_wpm: float | None
    target_wpm: int
    tolerance_pct: float
    deviation_pct: float | None  # signed, one decimal; None when not measurable

    @property
    def message(self) -> str:
        where = f"section {self.section_id}" if self.section_id else "section"
        if self.kind == "not_measurable":
            return f"{where}: speaking rate not measurable (no narrated words or no spoken audio)"
        return (
            f"{where}: measured {self.measured_wpm:.1f} wpm vs target {self.target_wpm} wpm "
            f"({self.deviation_pct:+.1f}%, tolerance ±{self.tolerance_pct:g}%)"
        )

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["message"] = self.message
        return out


def speaking_rate(words: int, spoken_s: float) -> float | None:
    """Words per minute rounded to one decimal, or ``None`` = not measurable (Req 1.5, 1.10).

    ``spoken_s`` is the section's spoken audio duration excluding inserted pauses.
    Zero words or zero duration is not measurable; so is a non-finite duration.
    """
    w = _require_count("words", words)
    if isinstance(spoken_s, bool) or not isinstance(spoken_s, (int, float)):
        raise ValueError(f"spoken_s must be a number >= 0, got {spoken_s!r}")
    if not math.isfinite(spoken_s):
        return None
    if spoken_s < 0:
        raise ValueError(f"spoken_s must be a number >= 0, got {spoken_s!r}")
    if w == 0 or spoken_s == 0:
        return None
    return round(w / (spoken_s / 60), 1)


def deviation_pct(measured: float, target: float) -> float:
    """Signed deviation of ``measured`` from ``target`` in percent, one decimal (Req 1.6, 3.5)."""
    m = _require_number("measured", measured)
    t = _require_number("target", target)
    if t <= 0:
        raise ValueError(f"target must be > 0, got {target!r}")
    return round((m - t) / t * 100, 1)


def rate_warning(
    measured: float | None,
    target: int,
    tol_pct: float,
    *,
    section_id: str | None = None,
) -> PacingWarning | None:
    """Warning when ``|measured - target| / target`` is strictly above ``tol_pct`` % (Req 1.6).

    A deviation exactly equal to the tolerance gives no warning. ``measured is None``
    (not measurable, Req 1.10) always gives a ``not_measurable`` warning.
    """
    if not _is_number(target) or target <= 0:
        raise ValueError(f"target must be a number > 0, got {target!r}")
    tol = _require_number("tol_pct", tol_pct)
    if measured is None:
        return PacingWarning("not_measurable", section_id, None, int(target), tol, None)
    m = _require_number("measured", measured)
    # |m - t| / t * 100 > tol  <=>  |m - t| * 100 > tol * t   (t > 0), compared exactly.
    if abs(_exact(m) - _exact(target)) * 100 <= _exact(tol) * _exact(target):
        return None
    return PacingWarning("rate_deviation", section_id, m, int(target), tol, deviation_pct(m, target))


# -------------------------------------------------------------- slide dwell


@dataclass(frozen=True)
class SlideText:
    """Text of one slide. Only visible text counts toward on-screen words (Req 2.3)."""

    title: str = ""
    bullets: Sequence[str] = ()
    labels: Sequence[str] = ()
    captions: Sequence[str] = ()  # captions burned into the slide
    other: Sequence[str] = ()  # any other visible text (subtitle, code lines, ...)
    # Not visible: excluded from the word count.
    notes: str = ""
    narration: str = ""

    def visible_texts(self) -> Iterable[str]:
        yield self.title
        for group in (self.bullets, self.labels, self.captions, self.other):
            yield from group


def onscreen_words(slide: SlideText) -> int:
    """Whitespace-separated words in all visible slide text (Req 2.3)."""
    return sum(len(str(text).split()) for text in slide.visible_texts() if text)


def required_dwell(pace: Any, words: int, narration_s: float) -> float:
    """``max(min_slide_dwell_s, reading_s_per_word * words, narration_s + 1)`` (Req 2.4).

    ``narration_s`` is the slide's narration duration including inserted pauses.
    """
    min_dwell = _require_number("min_slide_dwell_s", _pace_value(pace, "min_slide_dwell_s"))
    reading = _require_number("reading_s_per_word", _pace_value(pace, "reading_s_per_word"))
    n = _require_count("words", words)
    s = _require_number("narration_s", narration_s)
    return max(min_dwell, reading * n, s + 1.0)


def dwell_shortfall(required_s: float, measured_s: float) -> float | None:
    """Seconds a slide was short of its dwell, or ``None`` within the 100 ms tolerance (Req 2.8).

    Compared on exact decimal values, so a slide exactly 100 ms short (e.g. 1.3 s
    required, 1.2 s measured) is within tolerance despite float subtraction error.
    """
    req = _require_number("required_s", required_s)
    meas = _require_number("measured_s", measured_s)
    short = _exact(req) - _exact(meas)
    return float(short) if short > _exact(DWELL_TOLERANCE_S) else None


# ----------------------------------------------------- pace-adjusted target


@dataclass(frozen=True)
class SlideTiming:
    """One slide's inputs to the extra-slide-time component (Req 3.2)."""

    words: int  # on-screen words (onscreen_words)
    narration_s: float  # the slide's narration incl. inserted pauses
    slide_id: str = ""


@dataclass(frozen=True)
class DemoTiming:
    """One terminal or browser demo; ``paced_s=None`` means no paced duration (Req 3.6)."""

    demo_id: str
    paced_s: float | None


@dataclass(frozen=True)
class LessonInputs:
    """Everything the pace-adjusted target needs besides the pace (Req 3.2)."""

    narrated_words: int
    sentences: int
    section_boundaries: int
    slides: Sequence[SlideTiming] = ()
    demos: Sequence[DemoTiming] = ()


@dataclass(frozen=True)
class TargetResult:
    """Pace-adjusted target duration, or the missing / invalid inputs (Req 3.2, 3.6)."""

    profile: str | None
    target_s: int | None  # rounded to the nearest whole second (Req 3.1)
    exact_target_s: float | None
    narration_s: float = 0.0
    pause_s: float = 0.0
    extra_slide_s: float = 0.0
    demo_s: float = 0.0
    errors: tuple[str, ...] = field(default=())

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["errors"] = list(self.errors)
        out["ok"] = self.ok
        return out


def _check_pace(pace: Any) -> tuple[str | None, list[str]]:
    if pace is None:
        return None, ["pace_profile: no recorded Pace_Profile"]
    errors: list[str] = []
    name = _pace_value(pace, "name")
    if not name:
        errors.append("pace_profile: no recorded Pace_Profile")
        name = None
    elif name not in PACE_PROFILES:
        errors.append(f"pace_profile: unknown Pace_Profile {name!r} (expected one of: {', '.join(PACE_PROFILES)})")

    rate = _pace_value(pace, "speaking_rate_wpm")
    if rate is None:
        errors.append("speaking_rate_wpm: missing")
    elif not _is_count(rate) or not _RATE_MIN <= rate <= _RATE_MAX:
        errors.append(
            f"speaking_rate_wpm: {rate!r} is not a whole number from {_RATE_MIN} to {_RATE_MAX} words per minute"
        )

    for key, (lo, hi, unit) in _TARGET_RANGES.items():
        value = _pace_value(pace, key)
        if value is None:
            errors.append(f"{key}: missing")
        elif not _is_number(value) or not lo <= value <= hi:
            errors.append(f"{key}: {value!r} is not a number from {lo:g}{unit} to {hi:g}{unit}")
    return name, errors


def _check_lesson(lesson: LessonInputs | None) -> list[str]:
    if lesson is None:
        return ["lesson_inputs: missing"]
    errors: list[str] = []
    for key in ("narrated_words", "sentences", "section_boundaries"):
        value = getattr(lesson, key, None)
        if not _is_count(value):
            errors.append(f"{key}: {value!r} is not a whole number >= 0")
    for i, slide in enumerate(lesson.slides or ()):
        label = f"slide {slide.slide_id or i + 1}"
        if not _is_count(slide.words):
            errors.append(f"{label}: on-screen words {slide.words!r} is not a whole number >= 0")
        if not _is_number(slide.narration_s) or slide.narration_s < 0:
            errors.append(f"{label}: narration duration {slide.narration_s!r} is not a number >= 0")
    for i, demo in enumerate(lesson.demos or ()):
        label = f"demo {demo.demo_id or i + 1}"
        if demo.paced_s is None:
            errors.append(f"{label}: no paced duration")
        elif not _is_number(demo.paced_s) or demo.paced_s < 0:
            errors.append(f"{label}: paced duration {demo.paced_s!r} is not a number >= 0")
    return errors


def pace_adjusted_target(lesson_inputs: LessonInputs | None, pace: Any) -> TargetResult:
    """Target = narration + pauses + Σ max(0, dwell - narration) + demos (Req 3.2).

    ``pace`` is the Pace_Profile used to synthesise and render the lesson (a
    ``ResolvedPace`` or its stored snapshot, Req 3.1). Missing or invalid inputs
    give a result with ``ok == False`` whose ``errors`` name each input (Req 3.6).
    """
    name, errors = _check_pace(pace)
    errors += _check_lesson(lesson_inputs)
    if errors:
        return TargetResult(profile=name, target_s=None, exact_target_s=None, errors=tuple(errors))

    assert lesson_inputs is not None  # checked above
    wpm = int(_pace_value(pace, "speaking_rate_wpm"))
    narration = int(lesson_inputs.narrated_words) / wpm * 60
    pauses = float(_pace_value(pace, "sentence_pause_s")) * int(lesson_inputs.sentences) + float(
        _pace_value(pace, "section_pause_s")
    ) * int(lesson_inputs.section_boundaries)
    extra = sum(
        max(0.0, required_dwell(pace, int(s.words), float(s.narration_s)) - float(s.narration_s))
        for s in lesson_inputs.slides
    )
    demos = sum(float(d.paced_s) for d in lesson_inputs.demos)  # type: ignore[arg-type]
    exact = narration + pauses + extra + demos
    return TargetResult(
        profile=name,
        target_s=_round_half_up(exact),
        exact_target_s=exact,
        narration_s=narration,
        pause_s=pauses,
        extra_slide_s=extra,
        demo_s=demos,
    )


def duration_gate(measured_s: float, target_s: float) -> bool:
    """``|measured - target| <= 0.15 * target``, both bounds inclusive (Req 3.3).

    Invalid inputs (non-finite, negative, ``None``) fail the gate.
    """
    if not _is_number(measured_s) or not _is_number(target_s) or measured_s < 0 or target_s < 0:
        return False
    return abs(_exact(measured_s) - _exact(target_s)) <= DURATION_GATE_TOLERANCE * _exact(target_s)


def overrun_minutes(target_s: float, max_length_min: float) -> float | None:
    """Overrun (target - maximum) in minutes to one decimal when target > maximum (Req 3.4).

    ``None`` when the target does not exceed the maximum. Never affects the gate.
    """
    t = _require_number("target_s", target_s)
    mx = _require_number("max_length_min", max_length_min)
    if _exact(t) <= _exact(mx) * 60:
        return None
    return round((t - mx * 60) / 60, 1)


# --------------------------------------------------------------- mm:ss


def format_mmss(seconds: float) -> str:
    """Whole seconds as ``mm:ss`` (Req 3.5); minutes grow past two digits (``5999:59``).

    Fractional input is rounded to the nearest second (half up).
    """
    if not _is_number(seconds) or seconds < 0:
        raise ValueError(f"seconds must be a finite number >= 0, got {seconds!r}")
    total = int(seconds) if isinstance(seconds, int) else _round_half_up(seconds)
    minutes, secs = divmod(total, 60)
    return f"{minutes:02d}:{secs:02d}"


def parse_mmss(text: str) -> int:
    """Parse ``mm:ss`` (seconds ``00``-``59``) back to whole seconds (Req 3.5)."""
    if not isinstance(text, str):
        raise ValueError(f"expected an mm:ss string, got {text!r}")
    match = _MMSS.fullmatch(text.strip())
    if not match:
        raise ValueError(f"invalid mm:ss duration: {text!r}")
    return int(match.group(1)) * 60 + int(match.group(2))
