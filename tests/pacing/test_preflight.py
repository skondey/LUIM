"""Render / narration pre-flight of pacing values (task 16.13; Req 2.6).

A pause, minimum Slide_Dwell or reading-allowance value that is non-numeric or out
of range refuses the step with an error naming the setting and its range, and
leaves earlier lesson outputs unchanged. No FFmpeg is needed.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from ddi_ai.config.schema import PacingSection
from ddi_ai.pacing.preflight import PacingConfigError, assert_render_inputs, render_input_problems
from ddi_ai.pacing.profile import resolve_pace
from ddi_ai.video_pipeline.compositor import atomic_render_dir


@pytest.fixture
def pace():
    return resolve_pace()  # slow preset (Req 1.1)


@pytest.mark.parametrize("profile", ["slow", "standard"])
@pytest.mark.parametrize("step", ["narration", "render"])
def test_presets_pass_and_pace_is_returned(profile, step):
    pace = resolve_pace(PacingSection(profile=profile))
    assert assert_render_inputs(pace, step=step) is pace
    assert render_input_problems(pace.to_dict(), step=step) == []  # stored QA snapshot


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("sentence_pause_s", 2.5, "pacing.overrides.sentence_pause_s must be a number from 0 s to 2 s inclusive"),
        ("section_pause_s", -0.1, "pacing.overrides.section_pause_s must be a number from 0 s to 5 s inclusive"),
        ("min_slide_dwell_s", 0.5, "pacing.overrides.min_slide_dwell_s must be a number from 1 s to 15 s inclusive"),
        ("reading_s_per_word", 1.01, "pacing.overrides.reading_s_per_word must be a number from 0 s to 1 s inclusive"),
        ("min_slide_dwell_s", "abc", "pacing.overrides.min_slide_dwell_s must be a number from 1 s to 15 s inclusive"),
        ("reading_s_per_word", True, "pacing.overrides.reading_s_per_word must be a number from 0 s to 1 s inclusive"),
        ("sentence_pause_s", float("nan"), "pacing.overrides.sentence_pause_s must be a number"),
    ],
)
@pytest.mark.parametrize("step", ["narration", "render"])
def test_invalid_value_refuses_step_naming_setting_and_range(pace, key, value, message, step):
    snapshot = pace.to_dict()
    snapshot[key] = value
    with pytest.raises(PacingConfigError) as info:
        assert_render_inputs(snapshot, step=step)
    err = info.value
    assert err.step == step
    assert any(p.startswith(message) for p in err.problems)
    assert f"refusing to start the {step} step" in str(err)
    if isinstance(value, str):
        assert value not in str(err)  # the offending value is never echoed


@pytest.mark.parametrize(
    ("key", "value"),
    [("min_slide_dwell_s", 1), ("min_slide_dwell_s", 15.0), ("reading_s_per_word", 0.0), ("reading_s_per_word", 1),
     ("sentence_pause_s", 0.0), ("sentence_pause_s", 2.0), ("section_pause_s", 5.0)],
)  # fmt: skip
def test_range_bounds_are_inclusive(pace, key, value):
    assert render_input_problems(replace(pace, **{key: value})) == []


def test_every_invalid_value_is_reported(pace):
    bad = replace(pace, sentence_pause_s=3.0, min_slide_dwell_s=20.0)
    problems = render_input_problems(bad)
    assert len(problems) == 2
    assert any("sentence_pause_s" in p for p in problems) and any("min_slide_dwell_s" in p for p in problems)


def test_demo_values_are_checked_for_render_only(pace):
    bad = replace(pace, demo=replace(pace.demo, typing_cps=0.0, max_pace_stretch=5.0))
    assert render_input_problems(bad, step="narration") == []
    problems = render_input_problems(bad, step="render")
    assert "pacing.overrides.demo.typing_cps (or video.demo.typing_cps) must be a number greater than 0 and at most 200" in problems
    assert "video.demo.max_pace_stretch must be a number from 1 to 4 inclusive" in problems


def test_missing_pace_or_unknown_profile_is_refused(pace):
    with pytest.raises(PacingConfigError, match="no resolved Pace_Profile"):
        assert_render_inputs(None)
    snapshot = pace.to_dict()
    snapshot["name"] = "fast"
    assert render_input_problems(snapshot) == ["pacing.profile must be one of: standard, slow"]
    with pytest.raises(ValueError, match="step must be one of"):
        render_input_problems(pace, step="upload")  # type: ignore[arg-type]


def test_env_overrides_set_at_run_time_are_rechecked(pace):
    env = {
        "DDI__PACING__OVERRIDES__SECTION_PAUSE_S": "9",
        "DDI__VIDEO__DEMO__TYPING_CPS": "0",
        "UNRELATED": "x",
    }
    with pytest.raises(PacingConfigError) as info:
        assert_render_inputs(pace, env=env)
    problems = info.value.problems
    assert "pacing.overrides.section_pause_s must be a number from 0 s to 5 s inclusive" in problems
    assert any(p.startswith("video.demo.typing_cps:") for p in problems)
    # Valid run-time overrides and unrelated variables pass.
    ok = {"DDI__PACING__OVERRIDES__SECTION_PAUSE_S": "1.5", "DDI__VIDEO__DEMO__LAYOUT": "full", "PATH": "/bin"}
    assert assert_render_inputs(pace, env=ok) is pace
    assert render_input_problems(pace, env={}) == []


def _render(dest, pace, payload: bytes) -> None:
    """A render step: pre-flight first, then write into a staging dir moved in on success."""
    assert_render_inputs(pace, step="render")
    with atomic_render_dir(dest) as stage:
        (stage / "lesson.mp4").write_bytes(payload)


def test_refused_render_leaves_previous_outputs_unchanged(tmp_path, pace):
    dest = tmp_path / "videos"
    _render(dest, pace, b"first render")
    before = sorted(p.name for p in tmp_path.iterdir())

    with pytest.raises(PacingConfigError):
        _render(dest, replace(pace, min_slide_dwell_s=0.0), b"second render")

    assert (dest / "lesson.mp4").read_bytes() == b"first render"
    assert sorted(p.name for p in tmp_path.iterdir()) == before  # no staging directory was created
