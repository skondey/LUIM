"""Pace profile resolution (Req 1.1, 1.2, 1.9, 2.1, 2.3, 2.5).

A Pace_Profile is a named preset (``slow`` or ``standard``, see :data:`PRESETS`)
plus individual keys from ``pacing.overrides``. A set override key replaces the
preset value for that key only; every other key keeps the preset value.

Demo pacing (``ResolvedPace.demo``) is resolved in three layers, later wins:

1. ``video.demo.*`` (all keys, including ``min_pace_scale`` / ``max_pace_stretch``)
2. the active preset's demo keys (``typing_cps``, ``pause_after_output_s``)
3. ``pacing.overrides.demo.*``

Range validation lives in ``ddi_ai.config.schema.PacingSection``. This module
only combines already validated values.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from types import MappingProxyType
from typing import Any

from ddi_ai.config.schema import (
    DEFAULT_PACE_PROFILE,
    PaceProfileName,
    PacingSection,
    VideoDemo,
)

__all__ = [
    "PRESETS",
    "PACING_KEYS",
    "DEMO_PACING_KEYS",
    "ResolvedPace",
    "VideoDemoPacing",
    "resolve_pace",
]


@dataclass(frozen=True)
class VideoDemoPacing:
    """Resolved ``video.demo.*`` typing and hold values for the active Pace_Profile (Req 2.5).

    Field names match ``ddi_ai.video_pipeline.demo_render.DemoPacing`` so
    ``DemoPacing.from_config(pace.demo)`` works unchanged.
    """

    typing_cps: float
    pause_before_command_s: float
    pause_after_command_s: float
    pause_after_output_s: float
    pause_per_output_line_s: float
    max_pause_after_output_s: float
    # Not part of a Pace_Profile: copied from video.demo as configured.
    min_pace_scale: float
    max_pace_stretch: float


# Demo keys a Pace_Profile may set (preset or pacing.overrides.demo).
DEMO_PACING_KEYS: tuple[str, ...] = (
    "typing_cps",
    "pause_before_command_s",
    "pause_after_command_s",
    "pause_after_output_s",
    "pause_per_output_line_s",
    "max_pause_after_output_s",
)


@dataclass(frozen=True)
class ResolvedPace:
    """Effective pacing values: preset ⊕ overrides."""

    name: PaceProfileName
    speaking_rate_wpm: int  # 90..180
    elevenlabs_speed: float  # 0.70..1.20
    elevenlabs_stability: float  # 0.00..1.00
    piper_length_scale: float  # 0.50..2.00
    piper_sentence_silence: float  # 0.0..3.0 s
    sentence_pause_s: float  # 0.0..2.0
    section_pause_s: float  # 0.0..5.0
    min_slide_dwell_s: float  # 1..15
    reading_s_per_word: float  # 0.0..1.0
    rate_tolerance_pct: float  # 1..30
    demo: VideoDemoPacing

    def fingerprint(self, engine: str) -> dict[str, Any]:
        """Pacing inputs of narration synthesised with ``engine`` (Req 1.7).

        The resolved target Speaking_Rate plus the engine's own values:
        ElevenLabs speed and stability, or Piper ``length_scale`` and
        ``sentence_silence``. Other engines take only the rate. The profile
        name is deliberately excluded: two profiles with equal values produce
        equal audio, so switching between them re-synthesises nothing.
        """
        key = (engine or "").strip().lower()
        fp: dict[str, Any] = {"engine": key, "speaking_rate_wpm": self.speaking_rate_wpm}
        if key == "elevenlabs":
            fp["elevenlabs_speed"] = self.elevenlabs_speed
            fp["elevenlabs_stability"] = self.elevenlabs_stability
        elif key == "piper":
            fp["piper_length_scale"] = self.piper_length_scale
            fp["piper_sentence_silence"] = self.piper_sentence_silence
        return fp

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready snapshot (stored in lesson QA data, Req 3.1)."""
        return asdict(self)


# Top-level pacing keys every preset defines (everything except name and demo).
PACING_KEYS: tuple[str, ...] = tuple(f.name for f in fields(ResolvedPace) if f.name not in ("name", "demo"))


def _preset(values: dict[str, Any]) -> Mapping[str, Any]:
    out = dict(values)
    out["demo"] = MappingProxyType(dict(values["demo"]))
    return MappingProxyType(out)


# Built-in values (design "Part A — Pacing" table). Read-only.
PRESETS: Mapping[PaceProfileName, Mapping[str, Any]] = MappingProxyType(
    {
        "slow": _preset(
            {
                "speaking_rate_wpm": 130,
                "elevenlabs_speed": 0.90,
                "elevenlabs_stability": 0.60,
                "piper_length_scale": 1.15,
                "piper_sentence_silence": 0.2,
                "sentence_pause_s": 0.4,
                "section_pause_s": 1.2,
                "min_slide_dwell_s": 4.0,
                "reading_s_per_word": 0.3,
                "rate_tolerance_pct": 10.0,
                "demo": {"typing_cps": 10.0, "pause_after_output_s": 2.0},
            }
        ),
        "standard": _preset(
            {
                "speaking_rate_wpm": 150,
                "elevenlabs_speed": 1.00,
                "elevenlabs_stability": 0.50,
                "piper_length_scale": 1.00,
                "piper_sentence_silence": 0.2,
                "sentence_pause_s": 0.25,
                "section_pause_s": 0.8,
                "min_slide_dwell_s": 3.0,
                "reading_s_per_word": 0.25,
                "rate_tolerance_pct": 10.0,
                # Matches the current video.demo defaults.
                "demo": {"typing_cps": 14.0, "pause_after_output_s": 1.5},
            }
        ),
    }
)


def _split(cfg: Any, video_demo: Any | None) -> tuple[PacingSection, Any]:
    """Accept a ``PacingSection`` or a whole ``AppConfig`` (``.pacing`` + ``.video.demo``)."""
    if cfg is None:
        pacing = PacingSection()
    elif isinstance(cfg, PacingSection):
        pacing = cfg
    elif hasattr(cfg, "pacing"):
        pacing = cfg.pacing
        if video_demo is None:
            video_demo = getattr(getattr(cfg, "video", None), "demo", None)
    else:
        raise TypeError(f"resolve_pace expects a PacingSection or AppConfig, got {type(cfg).__name__}")
    return pacing, (video_demo if video_demo is not None else VideoDemo())


def resolve_pace(cfg: Any = None, video_demo: VideoDemo | None = None) -> ResolvedPace:
    """Active preset ⊕ ``pacing.overrides`` (Req 1.9, 2.1, 2.5).

    ``cfg`` is a ``PacingSection`` or an ``AppConfig``; ``None`` resolves the
    defaults (``slow``, Req 1.1). ``video_demo`` is the base ``video.demo``
    section; with an ``AppConfig`` it defaults to ``cfg.video.demo``.
    """
    pacing, demo_cfg = _split(cfg, video_demo)
    name: PaceProfileName = pacing.profile or DEFAULT_PACE_PROFILE
    preset = PRESETS[name]
    overrides = pacing.overrides

    values: dict[str, Any] = {}
    for key in PACING_KEYS:
        value = getattr(overrides, key, None)
        values[key] = preset[key] if value is None else value
    values["speaking_rate_wpm"] = int(values["speaking_rate_wpm"])
    for key in PACING_KEYS:
        if key != "speaking_rate_wpm":
            values[key] = float(values[key])

    demo: dict[str, float] = {f.name: float(getattr(demo_cfg, f.name)) for f in fields(VideoDemoPacing)}
    demo.update({k: float(v) for k, v in preset["demo"].items()})
    for key in DEMO_PACING_KEYS:
        value = getattr(overrides.demo, key, None)
        if value is not None:
            demo[key] = float(value)

    return ResolvedPace(name=name, demo=VideoDemoPacing(**demo), **values)
