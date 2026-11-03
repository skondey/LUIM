"""Demo share, demo emphasis and real-output demo overlays (Req 30.1, 30.2, 30.5, 30.8-30.11)."""

from __future__ import annotations

import json
import math

import pytest

from ddi_ai.agents.scriptwriter import DEFAULT_DEMO_RATIO_TARGET, demo_ratio_for
from ddi_ai.brand.kit import load_brand_kit
from ddi_ai.config.schema import VideoSection
from ddi_ai.video_pipeline.demo_render import (
    DemoClipOptions,
    DemoPacing,
    frame_plan,
    prepare_clip,
    recorded_lines,
    terminal_lines,
    unrecorded_lines,
)
from ddi_ai.video_pipeline.slides import SlideStyle
from ddi_ai.visuals.demo_share import (
    DemoEmphasisError,
    demo_share_warning,
    measured_demo_share,
    planned_demo_share,
    resolve_demo_emphasis,
    validate_demo_settings,
    whole_percent,
)

# ---------------------------------------------------------------- demo emphasis (Req 30.1, 30.11)


def test_demo_heavy_resolves_to_the_configured_target():
    assert DEFAULT_DEMO_RATIO_TARGET == VideoSection().demo_ratio_target == 0.7
    assert resolve_demo_emphasis() == 0.7  # no value: demo_heavy
    assert resolve_demo_emphasis("demo_heavy", 0.8) == 0.8
    assert resolve_demo_emphasis(None, 0.55) == 0.55
    assert demo_ratio_for("demo_heavy", VideoSection().demo_ratio_target) == 0.7  # scriptwriter agrees


@pytest.mark.parametrize(
    ("emphasis", "expected"),
    [("balanced", 0.35), ("off", 0.0), (" Balanced ", 0.35), (0, 0.0), (0.4, 0.4), (0.95, 0.95)],
)
def test_named_and_numeric_emphasis(emphasis, expected):
    assert resolve_demo_emphasis(emphasis, 0.7) == expected


@pytest.mark.parametrize("emphasis", ["louder", "", 0.96, -0.01, True, math.nan, "0.5", [0.5]])
def test_invalid_emphasis_is_refused_with_its_permitted_values(emphasis):
    with pytest.raises(DemoEmphasisError) as err:
        resolve_demo_emphasis(emphasis, 0.7)
    message = str(err.value)
    assert message.startswith("demo_emphasis:")
    assert "demo_heavy, balanced, off" in message and "0 to 0.95 inclusive" in message


def test_run_start_check_names_every_invalid_setting():
    assert validate_demo_settings(None, VideoSection()) == 0.7
    assert validate_demo_settings("balanced", {"demo_ratio_target": 0.9, "demo_step_timeout_s": 5}) == 0.35
    with pytest.raises(DemoEmphasisError) as err:
        validate_demo_settings("loud", {"demo_ratio_target": 1.0, "demo_step_timeout_s": 4})
    problems = err.value.problems
    assert [p.split(":")[0] for p in problems] == [
        "demo_emphasis", "video.demo_ratio_target", "video.demo_step_timeout_s",
    ]  # fmt: skip
    assert "0 to 0.95 inclusive" in problems[1] and "5 s to 600 s inclusive" in problems[2]
    with pytest.raises(DemoEmphasisError, match="video.demo_step_timeout_s"):
        validate_demo_settings("off", {"demo_step_timeout_s": "sixty"})


# ---------------------------------------------------------------- planned share (Req 30.2)


def section(shot: str, start: float, end: float, **extra) -> dict:
    return {"shot": shot, "start_seconds": start, "end_seconds": end, **extra}


def test_planned_share_from_the_script_timeline_to_two_decimals():
    assert planned_demo_share([section("slide", 0, 10), section("screen_capture", 10, 40)]) == 0.75
    assert planned_demo_share([section("slide", 0, 20), section("screen_capture", 20, 30)]) == 0.33
    assert planned_demo_share([section("slide", 0, 10)]) == 0.0
    assert planned_demo_share([]) == 0.0
    assert planned_demo_share([section("screen_capture", 0, 5)]) == 1.0


def test_planned_share_under_a_pace_profile():
    pace = {"speaking_rate_wpm": 120, "sentence_pause_s": 0.5, "section_pause_s": 1.0}
    timeline = [
        section("slide", 0, 99, word_count=60, narration="One idea. Another idea."),  # 30 s + 2 x 0.5 s
        section("screen_capture", 99, 100, word_count=60, narration="We run it."),  # 30 s + 0.5 s
    ]
    # 30.5 / (31 + 30.5 + 1 section pause) = 0.488
    assert planned_demo_share(timeline, pace) == 0.49
    # A section with no narration keeps its timeline span.
    silent = [section("slide", 0, 10, word_count=0, narration=""), section("screen_capture", 10, 20, word_count=0)]
    assert planned_demo_share(silent, pace) == pytest.approx(round(10 / 21, 2))


# ---------------------------------------------------------------- measured share and warning (Req 30.9, 30.10)


def edl(*renders: tuple[str, int], fps: int = 30) -> dict:
    entries, frame = [], 0
    for render, frames in renders:
        entries.append({
            "render": render, "frames": frames, "start_frame": frame,
            "start_seconds": frame / fps, "end_seconds": (frame + frames) / fps,
        })  # fmt: skip
        frame += frames
    return {"fps": fps, "total_frames": frame, "duration_seconds": frame / fps, "entries": entries}


def test_measured_share_is_screen_capture_time_over_playback_length():
    video = edl(("slide", 60), ("screen_capture", 210), ("outro", 30))
    assert measured_demo_share(video) == pytest.approx(0.7)
    assert measured_demo_share(edl(("slide", 90))) == 0.0
    assert measured_demo_share({"entries": [], "total_frames": 0}) == 0.0
    by_seconds = {k: v for k, v in video.items() if k != "total_frames"}
    assert measured_demo_share(by_seconds) == pytest.approx(0.7)


def test_warning_only_on_strict_shortfall():
    low = demo_share_warning("s01e01", 0.6949, 0.7)
    assert low is not None and low.lesson_id == "s01e01"
    assert "s01e01" in low.message and "69%" in low.message and "70%" in low.message
    assert low.to_dict()["measured"] == 0.6949
    assert demo_share_warning("s01e01", 0.7, 0.7) is None  # equal: no warning
    assert demo_share_warning("s01e01", 0.71, 0.7) is None
    assert demo_share_warning("s01e01", 0.1, 0.7, hands_on=False) is None  # Req 30.8
    assert demo_share_warning("s01e01", 0.1, None) is None


def test_whole_percent_rounds_half_up():
    assert [whole_percent(x) for x in (0.0, 0.694, 0.695, 0.705, 1.0)] == [0, 69, 70, 71, 100]


# ---------------------------------------------------------------- real-output overlays (Req 30.5)

PACING = DemoPacing(typing_cps=10)
EVENTS = [
    [0.0, "o", "$ "],
    [0.5, "o", "l"],
    [0.535, "o", "s"],
    [0.57, "o", "\r\n"],
    [0.8, "o", "\x1b[34ma.txt\x1b[0m\r\nb.txt\r\n"],
    [1.2, "o", "$ "],
]


def cast(events, width: int = 100) -> str:
    return "\n".join([json.dumps({"version": 2, "width": width, "height": 30}), *map(json.dumps, events)])


CAST = cast(EVENTS)


@pytest.fixture(scope="module")
def style():
    return SlideStyle.from_kit(load_brand_kit(), domain="software")


def test_recorded_lines_strip_ansi_and_split_lines():
    assert recorded_lines(CAST) == ["$ ls", "a.txt", "b.txt", "$"]


@pytest.mark.parametrize("layout", ["split", "full"])
def test_paced_frames_show_only_recorded_text(style, layout):
    clip = prepare_clip(CAST, style, DemoClipOptions(pacing=PACING, layout=layout))
    assert "user@sandbox:~/workspace$ ls" in terminal_lines(clip)  # configured prompt, recorded command
    assert unrecorded_lines(clip, CAST) == []
    plan = frame_plan(clip.states, clip.layout, start_frame=0, frames=60, freeze_frames=30)
    assert unrecorded_lines(clip, CAST, [key for key, _ in plan]) == []


def test_long_output_rewrapped_and_panned_stays_a_slice_of_the_recording(style):
    long_line = "x" * 40 + " " + "y" * 200
    events = [[0.0, "o", "$ "], *[[0.1 + i * 0.01, "o", c] for i, c in enumerate("cat f")],
              [0.2, "o", "\r\n"], [0.3, "o", "\r\n".join([long_line] + [f"line {i}" for i in range(80)]) + "\r\n"],
              [0.5, "o", "$ "]]  # fmt: skip
    text = cast(events, width=250)
    clip = prepare_clip(text, style, DemoClipOptions(pacing=PACING, layout="split"))
    assert clip.layout.emu_cols < 250  # re-wrapped at the visible width
    plan = frame_plan(clip.states, clip.layout, start_frame=0, frames=120, freeze_frames=0)
    assert len({key.top_px for key, _ in plan}) > 1  # panned
    assert unrecorded_lines(clip, text) == []
    assert unrecorded_lines(clip, text, [key for key, _ in plan]) == []


def test_text_missing_from_the_recording_is_reported(style):
    clip = prepare_clip(CAST, style, DemoClipOptions(pacing=PACING))
    other = cast([*EVENTS[:4], [0.8, "o", "c.txt\r\n"], EVENTS[5]])
    assert set(unrecorded_lines(clip, other)) == {"a.txt", "b.txt"}


def test_unpaced_cast_is_drawn_as_recorded(style):
    text = cast([[0.0, "o", "$ "], [0.2, "o", "echo hello"], [0.5, "o", "\r\nhello\r\n$ "]], width=80)
    clip = prepare_clip(text, style, DemoClipOptions(pacing=PACING))
    assert not clip.retimed.paced
    assert unrecorded_lines(clip, text) == []
