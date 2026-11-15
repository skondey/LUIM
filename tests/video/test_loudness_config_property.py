# Feature: luim-advisor-and-course-creation, Property 18: Configured loudness reaches the audio stages
"""Property 18: configured loudness reaches the audio stages (Requirement 9.2).

For any Loudness_Target in [-70, 0] set in ``video.audio.target_lufs`` and in
``voice.quality.target_lufs``:

- the loudnorm filter built from the video settings contains ``I`` equal to the video target, and
- the enrolment preprocessing config holds the voice target.

The two targets are drawn independently, so a swapped key in either stage would fail the test.
The config is built from an in-memory copy of the test-profile config dict. Only the two
loudness values change per example.

**Validates: Requirements 9.2**
"""

from __future__ import annotations

import copy
import math
import re
from typing import Any

import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.config.loader import DEFAULT_CONFIG_DIR, deep_merge
from ddi_ai.config.schema import AppConfig
from ddi_ai.video_pipeline.ffmpeg import EncodeSettings, final_command
from ddi_ai.voice_engine.preprocessing import PreprocessConfig

LOUDNESS_MIN = -70.0
LOUDNESS_MAX = 0.0
# The filter writes I with `:g` (six significant digits), so a target can come back
# rounded by up to half a unit in the sixth digit. 1e-4 LU is far below any audible change.
FORMAT_TOLERANCE = 1e-4

_LOUDNORM_I = re.compile(r"loudnorm=I=([-+]?[0-9.]+(?:e[-+]?[0-9]+)?)")


def _base_config_dict() -> dict[str, Any]:
    """The test-profile config as a plain dict: base.yaml overlaid with profiles/test.yaml."""
    base = yaml.safe_load((DEFAULT_CONFIG_DIR / "base.yaml").read_text(encoding="utf-8"))
    overlay = yaml.safe_load((DEFAULT_CONFIG_DIR / "profiles" / "test.yaml").read_text(encoding="utf-8"))
    merged = deep_merge(base, overlay)
    merged["profile"] = "test"
    return merged


BASE_CONFIG = _base_config_dict()

targets = st.floats(min_value=LOUDNESS_MIN, max_value=LOUDNESS_MAX, allow_nan=False, allow_infinity=False)


def _config_with(video_target: float, voice_target: float) -> AppConfig:
    data = copy.deepcopy(BASE_CONFIG)
    data["video"]["audio"]["target_lufs"] = video_target
    data["voice"]["quality"]["target_lufs"] = voice_target
    return AppConfig.model_validate(data)


@settings(max_examples=100, deadline=None)
@given(video_target=targets, voice_target=targets)
def test_configured_loudness_reaches_audio_stages(video_target: float, voice_target: float) -> None:
    config = _config_with(video_target, voice_target)

    # Video stage: the audio graph of the final render, built from the video settings.
    encode = EncodeSettings.from_config(config.video)
    argv = final_command(
        "ffmpeg",
        "segments.txt",
        "out.mp4",
        total_seconds=10.0,
        s=encode,
        narration="narration.wav",
    )
    graph = argv[argv.index("-filter_complex") + 1]
    found = _LOUDNORM_I.findall(graph)
    assert len(found) == 1, graph
    assert math.isclose(float(found[0]), video_target, rel_tol=0.0, abs_tol=FORMAT_TOLERANCE)

    # Voice stage: the enrolment preprocessing config holds the voice target.
    assert PreprocessConfig.from_config(config).target_lufs == voice_target
