"""Pre-flight check of pacing values before narration or render (Req 2.6).

Config load already range-checks every pacing key (``config.schema.PacingSection``).
:func:`assert_render_inputs` checks them again right before a narration or
render step starts, because a value can still reach the step without passing
config load: a ``ResolvedPace`` snapshot read back from lesson QA data, a pace
built in code, or a ``LUIM__PACING__*`` / ``LUIM__VIDEO__DEMO__*`` environment
override set at run time (the ``DDI__`` form is still read).

The check is pure. It reads nothing from disk and writes nothing, so a refused
step leaves every earlier lesson output unchanged. Call it before creating any
output or temp file. Every problem names the setting and its permitted range,
using the same wording as config load. The offending value is never echoed
(see ``ddi_ai.config.loader.ConfigError``).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from ddi_ai.config.env_names import canonicalise, log_notices
from ddi_ai.config.schema import PACE_PROFILES

logger = logging.getLogger(__name__)

__all__ = [
    "DEMO_RANGES",
    "PACE_RANGES",
    "PaceRange",
    "PacingConfigError",
    "Step",
    "assert_render_inputs",
    "render_input_problems",
]

Step = Literal["narration", "render"]
_STEPS: tuple[str, ...] = ("narration", "render")
_ENV_PREFIXES = ("LUIM__PACING__", "LUIM__VIDEO__DEMO__")


@dataclass(frozen=True)
class PaceRange:
    """Permitted range of one pacing value (mirrors ``config.schema.bounded``)."""

    lo: float
    hi: float
    unit: str = ""
    integer: bool = False
    lo_exclusive: bool = False

    def accepts(self, value: Any) -> bool:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return False
        above_lo = self.lo < value if self.lo_exclusive else self.lo <= value
        if not (above_lo and value <= self.hi):
            return False
        return not self.integer or float(value).is_integer()

    def message(self, setting: str) -> str:
        lower = f"greater than {self.lo:g}{self.unit}" if self.lo_exclusive else f"from {self.lo:g}{self.unit}"
        upper = f"and at most {self.hi:g}{self.unit}" if self.lo_exclusive else f"to {self.hi:g}{self.unit} inclusive"
        kind = "a whole number" if self.integer else "a number"
        return f"{setting} must be {kind} {lower} {upper}"


# Top-level ResolvedPace keys (same ranges as config.schema.PacingOverrides).
PACE_RANGES: Mapping[str, PaceRange] = {
    "speaking_rate_wpm": PaceRange(90, 180, " wpm", integer=True),
    "elevenlabs_speed": PaceRange(0.70, 1.20),
    "elevenlabs_stability": PaceRange(0.0, 1.0),
    "piper_length_scale": PaceRange(0.50, 2.00),
    "piper_sentence_silence": PaceRange(0.0, 3.0, " s"),
    "sentence_pause_s": PaceRange(0.0, 2.0, " s"),
    "section_pause_s": PaceRange(0.0, 5.0, " s"),
    "min_slide_dwell_s": PaceRange(1, 15, " s"),
    "reading_s_per_word": PaceRange(0.0, 1.0, " s"),
    "rate_tolerance_pct": PaceRange(1, 30, "%"),
}

# ResolvedPace.demo keys (same ranges as config.schema.VideoDemo / PacingDemoOverrides).
DEMO_RANGES: Mapping[str, PaceRange] = {
    "typing_cps": PaceRange(0, 200, lo_exclusive=True),
    "pause_before_command_s": PaceRange(0, 10, " s"),
    "pause_after_command_s": PaceRange(0, 10, " s"),
    "pause_after_output_s": PaceRange(0, 30, " s"),
    "pause_per_output_line_s": PaceRange(0, 1, " s"),
    "max_pause_after_output_s": PaceRange(0, 60, " s"),
    "min_pace_scale": PaceRange(0, 1, lo_exclusive=True),
    "max_pace_stretch": PaceRange(1, 4),
}

# Demo keys a Pace_Profile may set; the others come from video.demo only.
_PROFILE_DEMO_KEYS = frozenset(
    {
        "typing_cps",
        "pause_before_command_s",
        "pause_after_command_s",
        "pause_after_output_s",
        "pause_per_output_line_s",
        "max_pause_after_output_s",
    }
)


class PacingConfigError(ValueError):
    """A narration or render step was refused because a pacing value is invalid (Req 2.6)."""

    def __init__(self, step: str, problems: Sequence[str]) -> None:
        self.step = step
        self.problems: tuple[str, ...] = tuple(problems)
        super().__init__(
            f"refusing to start the {step} step; previous lesson outputs were left unchanged: "
            + "; ".join(self.problems)
        )


def _get(obj: Any, key: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key)
    return getattr(obj, key, None)


def _demo_setting(key: str) -> str:
    if key in _PROFILE_DEMO_KEYS:
        return f"pacing.overrides.demo.{key} (or video.demo.{key})"
    return f"video.demo.{key}"


def _pace_problems(pace: Any, step: str) -> list[str]:
    if pace is None:
        return ["pacing: no resolved Pace_Profile"]
    problems: list[str] = []
    name = _get(pace, "name")
    if name not in PACE_PROFILES:
        problems.append(f"pacing.profile must be one of: {', '.join(PACE_PROFILES)}")
    for key, rng in PACE_RANGES.items():
        if not rng.accepts(_get(pace, key)):
            problems.append(rng.message(f"pacing.overrides.{key}"))
    if step == "render":
        demo = _get(pace, "demo")
        if demo is None:
            problems.append("video.demo: no resolved demo pacing")
        else:
            for key, rng in DEMO_RANGES.items():
                if not rng.accepts(_get(demo, key)):
                    problems.append(rng.message(_demo_setting(key)))
    return problems


def _env_problems(env: Mapping[str, str]) -> list[str]:
    """Range errors of ``LUIM__PACING__*`` / ``LUIM__VIDEO__DEMO__*`` overrides set in ``env``."""
    from pydantic import ValidationError

    from ddi_ai.config.loader import ConfigError, env_layer
    from ddi_ai.config.schema import PacingSection, VideoDemo

    canonical, notices = canonicalise(env)
    log_notices(notices, logger)
    relevant = {k: v for k, v in canonical.items() if k.upper().startswith(_ENV_PREFIXES)}
    if not relevant:
        return []
    try:
        layer = env_layer(relevant)
    except ConfigError as exc:
        return [str(exc)]
    video = layer.get("video")
    checks = (
        ("pacing", PacingSection, layer.get("pacing")),
        ("video.demo", VideoDemo, video.get("demo") if isinstance(video, dict) else None),
    )
    problems: list[str] = []
    for prefix, model, data in checks:
        if data is None:
            continue
        try:
            model.model_validate(data)
        except ValidationError as exc:
            for err in exc.errors():
                if err.get("type") in ("config_range", "config_choice"):
                    problems.append(str(err["msg"]))  # already names the setting and range
                else:
                    loc = ".".join(str(p) for p in err.get("loc", ()))
                    problems.append(f"{prefix}.{loc}: {err['msg']}" if loc else f"{prefix}: {err['msg']}")
    return problems


def render_input_problems(
    pace: Any, *, step: Step = "render", env: Mapping[str, str] | None = None
) -> list[str]:
    """Every invalid pacing value for ``step``; an empty list means the step may start.

    ``pace`` is a ``ResolvedPace`` or its JSON snapshot (``ResolvedPace.to_dict()``).
    Both steps check every top-level pacing value (pauses, Slide_Dwell, reading
    allowance, speaking rate and engine values). ``render`` also checks the demo
    typing and hold values (``pace.demo``). ``env`` (e.g. ``os.environ``) adds the
    ``LUIM__PACING__*`` and ``LUIM__VIDEO__DEMO__*`` overrides set at run time; ``DDI__``
    names in ``env`` are read as their LUIM names.
    """
    if step not in _STEPS:
        raise ValueError(f"step must be one of: {', '.join(_STEPS)}")
    problems = _pace_problems(pace, step)
    if env is not None:
        problems += [p for p in _env_problems(env) if p not in problems]
    return problems


def assert_render_inputs(
    pace: Any, *, step: Step = "render", env: Mapping[str, str] | None = None
) -> Any:
    """Refuse ``step`` with :class:`PacingConfigError` if any pacing value is invalid (Req 2.6).

    Returns ``pace`` unchanged when every value is in range. Nothing is read or
    written, so call this before the step creates any output.
    """
    problems = render_input_problems(pace, step=step, env=env)
    if problems:
        raise PacingConfigError(step, problems)
    return pace
