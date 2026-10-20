"""Property test for preset override resolution (task 16.2; Req 1.9, 2.1).

A random preset is combined with a random subset of ``pacing.overrides`` keys
(top-level and ``demo.*``), each set to an in-range value, on top of a random
``video.demo`` section. The config is built through ``PacingSection`` validation
exactly as it would be loaded from YAML.

Expected values are derived independently of ``resolve_pace``: every overridden
key carries the configured value, every other key carries the preset value, and
demo keys the preset does not define fall back to ``video.demo``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.config.schema import PACE_PROFILES, PacingSection, VideoDemo
from ddi_ai.pacing.profile import DEMO_PACING_KEYS, PACING_KEYS, PRESETS, resolve_pace


def _float(lo: float, hi: float, *, exclude_min: bool = False) -> st.SearchStrategy[float]:
    return st.floats(min_value=lo, max_value=hi, exclude_min=exclude_min, allow_nan=False, allow_infinity=False)


# Permitted ranges from the design "Part A — Pacing" table / PacingOverrides.
TOP_LEVEL: dict[str, st.SearchStrategy[Any]] = {
    "speaking_rate_wpm": st.integers(min_value=90, max_value=180),
    "elevenlabs_speed": _float(0.70, 1.20),
    "elevenlabs_stability": _float(0.0, 1.0),
    "piper_length_scale": _float(0.50, 2.00),
    "piper_sentence_silence": _float(0.0, 3.0),
    "sentence_pause_s": _float(0.0, 2.0),
    "section_pause_s": _float(0.0, 5.0),
    "min_slide_dwell_s": _float(1.0, 15.0),
    "reading_s_per_word": _float(0.0, 1.0),
    "rate_tolerance_pct": _float(1.0, 30.0),
}

DEMO: dict[str, st.SearchStrategy[float]] = {
    "typing_cps": _float(0.0, 200.0, exclude_min=True),
    "pause_before_command_s": _float(0.0, 10.0),
    "pause_after_command_s": _float(0.0, 10.0),
    "pause_after_output_s": _float(0.0, 30.0),
    "pause_per_output_line_s": _float(0.0, 1.0),
    "max_pause_after_output_s": _float(0.0, 60.0),
}

# Base video.demo section (VideoDemo field bounds), including the non-profile keys.
VIDEO_DEMO: dict[str, st.SearchStrategy[float]] = {
    **DEMO,
    "min_pace_scale": _float(0.0, 1.0, exclude_min=True),
    "max_pace_stretch": _float(1.0, 4.0),
}


def _subset(strategies: dict[str, st.SearchStrategy[Any]]) -> st.SearchStrategy[dict[str, Any]]:
    """Any subset of the keys, each with an in-range value."""
    return st.fixed_dictionaries({}, optional=strategies)


@st.composite
def scenarios(draw: st.DrawFn) -> tuple[str, dict[str, Any], dict[str, float], dict[str, float]]:
    profile = draw(st.sampled_from(PACE_PROFILES))
    top = draw(_subset(TOP_LEVEL))
    demo = draw(_subset(DEMO))
    video_demo = draw(st.fixed_dictionaries(VIDEO_DEMO))
    return profile, top, demo, video_demo


def test_strategies_cover_every_pacing_key():
    # Guards the generators against drifting from the resolver's key set.
    assert set(TOP_LEVEL) == set(PACING_KEYS)
    assert set(DEMO) == set(DEMO_PACING_KEYS)


# Feature: paid-access-security-and-assistant, Property 2: Preset override resolution
@settings(max_examples=200, deadline=None)
@given(scenarios())
def test_preset_override_resolution(scenario):
    """**Validates: Requirements 1.9, 2.1**

    For any preset and any subset of individually configured pacing keys, the
    resolved pace equals the preset on every non-overridden key and equals the
    configured value on every overridden key.
    """
    profile, top, demo, video_demo_values = scenario
    overrides: dict[str, Any] = dict(top)
    if demo:
        overrides["demo"] = demo
    pacing = PacingSection.model_validate({"profile": profile, "overrides": overrides})
    video_demo = VideoDemo(**video_demo_values)
    preset = PRESETS[profile]

    pace = resolve_pace(pacing, video_demo)

    assert pace.name == profile
    for key in PACING_KEYS:
        expected = top[key] if key in top else preset[key]
        actual = getattr(pace, key)
        assert actual == expected, key
        if key == "speaking_rate_wpm":
            assert type(actual) is int
        else:
            assert type(actual) is float, key

    for key in DEMO_PACING_KEYS:
        if key in demo:
            expected = demo[key]
        elif key in preset["demo"]:
            expected = preset["demo"][key]
        else:
            expected = video_demo_values[key]
        assert getattr(pace.demo, key) == expected, f"demo.{key}"

    # Not Pace_Profile keys: always copied from video.demo.
    assert pace.demo.min_pace_scale == video_demo_values["min_pace_scale"]
    assert pace.demo.max_pace_stretch == video_demo_values["max_pace_stretch"]

    # Same result when resolved from the whole-config shape.
    app_cfg = SimpleNamespace(pacing=pacing, video=SimpleNamespace(demo=video_demo))
    assert resolve_pace(app_cfg) == pace
