"""Pace profile resolution examples (task 16.1; Req 1.1, 1.2, 1.9, 2.1, 2.3, 2.5)."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from types import SimpleNamespace

import pytest

from ddi_ai.config.schema import PacingSection, VideoDemo
from ddi_ai.pacing import PACING_KEYS, PRESETS, ResolvedPace, resolve_pace


def test_default_is_slow_preset():
    pace = resolve_pace(PacingSection())
    assert pace.name == "slow"
    assert resolve_pace() == pace  # None -> defaults
    assert (pace.speaking_rate_wpm, pace.elevenlabs_speed, pace.elevenlabs_stability) == (130, 0.90, 0.60)
    assert (pace.piper_length_scale, pace.piper_sentence_silence) == (1.15, 0.2)
    assert (pace.sentence_pause_s, pace.section_pause_s) == (0.4, 1.2)
    assert (pace.min_slide_dwell_s, pace.reading_s_per_word, pace.rate_tolerance_pct) == (4.0, 0.3, 10.0)
    assert (pace.demo.typing_cps, pace.demo.pause_after_output_s) == (10.0, 2.0)
    assert isinstance(pace.speaking_rate_wpm, int)


def test_standard_preset_values():
    pace = resolve_pace(PacingSection(profile="standard"))
    assert pace.name == "standard"
    assert (pace.speaking_rate_wpm, pace.elevenlabs_speed, pace.elevenlabs_stability) == (150, 1.00, 0.50)
    assert (pace.piper_length_scale, pace.piper_sentence_silence) == (1.00, 0.2)
    assert (pace.sentence_pause_s, pace.section_pause_s) == (0.25, 0.8)
    assert (pace.min_slide_dwell_s, pace.reading_s_per_word, pace.rate_tolerance_pct) == (3.0, 0.25, 10.0)
    # Standard demo values match the existing video.demo defaults.
    default_demo = VideoDemo()
    assert pace.demo.typing_cps == default_demo.typing_cps == 14.0
    assert pace.demo.pause_after_output_s == default_demo.pause_after_output_s == 1.5


def test_presets_cover_every_pacing_key():
    for name in ("slow", "standard"):
        assert set(PRESETS[name]) == set(PACING_KEYS) | {"demo"}


def test_presets_are_read_only():
    with pytest.raises(TypeError):
        PRESETS["slow"]["speaking_rate_wpm"] = 200  # type: ignore[index]


def test_override_replaces_only_that_key():
    cfg = PacingSection(profile="standard", overrides={"speaking_rate_wpm": 125, "section_pause_s": 2.0})
    pace = resolve_pace(cfg)
    base = resolve_pace(PacingSection(profile="standard"))
    assert pace.speaking_rate_wpm == 125
    assert pace.section_pause_s == 2.0
    for key in PACING_KEYS:
        if key not in ("speaking_rate_wpm", "section_pause_s"):
            assert getattr(pace, key) == getattr(base, key), key
    assert pace.demo == base.demo


def test_demo_layers_video_demo_then_preset_then_overrides():
    video_demo = VideoDemo(typing_cps=20, pause_before_command_s=1.0, min_pace_scale=0.7)
    cfg = PacingSection(profile="slow", overrides={"demo": {"pause_after_command_s": 0.3}})
    demo = resolve_pace(cfg, video_demo).demo
    assert demo.typing_cps == 10.0  # preset key beats video.demo
    assert demo.pause_after_output_s == 2.0  # preset key
    assert demo.pause_before_command_s == 1.0  # not a preset key: video.demo value kept
    assert demo.pause_after_command_s == 0.3  # override beats everything
    assert demo.min_pace_scale == 0.7  # not a pacing key: copied from video.demo

    cfg = PacingSection(profile="slow", overrides={"demo": {"typing_cps": 9}})
    assert resolve_pace(cfg, video_demo).demo.typing_cps == 9.0


def test_accepts_app_config_shape():
    app_cfg = SimpleNamespace(
        pacing=PacingSection(profile="standard"),
        video=SimpleNamespace(demo=VideoDemo(pause_before_command_s=2.0)),
    )
    pace = resolve_pace(app_cfg)
    assert pace.name == "standard"
    assert pace.demo.pause_before_command_s == 2.0


def test_rejects_unknown_config_type():
    with pytest.raises(TypeError):
        resolve_pace(42)


def test_fingerprint_engine_specific_inputs():
    pace = resolve_pace()
    assert pace.fingerprint("elevenlabs") == {
        "engine": "elevenlabs",
        "speaking_rate_wpm": 130,
        "elevenlabs_speed": 0.90,
        "elevenlabs_stability": 0.60,
    }
    assert pace.fingerprint("Piper") == {
        "engine": "piper",
        "speaking_rate_wpm": 130,
        "piper_length_scale": 1.15,
        "piper_sentence_silence": 0.2,
    }
    assert pace.fingerprint("xtts") == {"engine": "xtts", "speaking_rate_wpm": 130}


def test_fingerprint_ignores_profile_name_and_other_engine_keys():
    slow = resolve_pace(PacingSection(profile="slow"))
    # A standard profile overridden to the slow values has the same pacing inputs.
    as_slow = resolve_pace(
        PacingSection(
            profile="standard",
            overrides={"speaking_rate_wpm": 130, "elevenlabs_speed": 0.90, "elevenlabs_stability": 0.60},
        )
    )
    assert slow.fingerprint("elevenlabs") == as_slow.fingerprint("elevenlabs")
    assert slow.fingerprint("piper") != as_slow.fingerprint("piper")  # Piper values still differ

    # Changing a Piper value leaves the ElevenLabs fingerprint unchanged.
    piper_changed = resolve_pace(PacingSection(overrides={"piper_length_scale": 1.5}))
    assert piper_changed.fingerprint("elevenlabs") == slow.fingerprint("elevenlabs")
    assert piper_changed.fingerprint("piper") != slow.fingerprint("piper")


def test_resolved_pace_is_frozen_and_serialisable():
    pace = resolve_pace()
    with pytest.raises(FrozenInstanceError):
        pace.speaking_rate_wpm = 100  # type: ignore[misc]
    snapshot = json.loads(json.dumps(pace.to_dict()))
    assert snapshot["name"] == "slow"
    assert snapshot["demo"]["typing_cps"] == 10.0
    assert isinstance(pace, ResolvedPace)
