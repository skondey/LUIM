"""Measured loudness acceptance check (Requirement 9.7).

Renders a 30-second ``anoisesrc`` signal through the loudnorm audio step that the
Video_Stage uses (``audio_graph`` in ``ddi_ai/video_pipeline/ffmpeg.py``), with
``I`` taken from ``video.audio.target_lufs`` in the configuration. The integrated
loudness of the output is then measured with the ``ebur128`` filter. The check
passes when the measured value is within 1.0 LU of the target.

Requires an ``ffmpeg`` executable on PATH. Without one the module is skipped.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from ddi_ai.config.loader import load_config
from ddi_ai.video_pipeline.ffmpeg import EncodeSettings, audio_graph

SAMPLE_SECONDS = 30
NOISE_SEED = 20260201
NOISE_AMPLITUDE = 0.25  # below full scale so the source does not clip before loudnorm
TOLERANCE_LU = 1.0
COMMAND_TIMEOUT_SECONDS = 300

# The summary block printed by ebur128 at the end of the run, for example:
#   Integrated loudness:
#     I:         -16.0 LUFS
_INTEGRATED = re.compile(r"Integrated loudness:\s*I:\s*(-?\d+(?:\.\d+)?|-inf)\s*LUFS")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.ffmpeg,
    pytest.mark.skipif(
        shutil.which("ffmpeg") is None,
        reason="ffmpeg is not on PATH; install FFmpeg to run the measured loudness check",
    ),
]


def _render_command(ffmpeg: str, out: Path, settings: EncodeSettings) -> list[str]:
    """Build the argv that renders the noise sample through the Video_Stage loudnorm step."""
    graph = audio_graph(has_narration=True, has_music=False, total_seconds=SAMPLE_SECONDS, s=settings)
    return [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
        # Input 0 is a placeholder video input. final_command puts video first and narration
        # second, and audio_graph reads the narration as [1:a], so the order is kept here.
        "-f", "lavfi", "-i", f"color=c=black:s=320x240:r={settings.fps}:d={SAMPLE_SECONDS}",
        # Input 1 is the test signal, read as the narration by the loudnorm graph.
        "-f", "lavfi", "-i",
        (
            f"anoisesrc=color=white:amplitude={NOISE_AMPLITUDE}:sample_rate=48000"
            f":duration={SAMPLE_SECONDS}:seed={NOISE_SEED}"
        ),
        "-filter_complex", graph,
        "-map", "[aout]",
        "-t", f"{SAMPLE_SECONDS}",
        "-c:a", "pcm_s16le",
        str(out),
    ]  # fmt: skip


def _measure_command(ffmpeg: str, wav: Path) -> list[str]:
    return [
        ffmpeg, "-hide_banner", "-nostats", "-i", str(wav),
        "-af", "ebur128=peak=none", "-f", "null", "-",
    ]  # fmt: skip


def _integrated_lufs(ffmpeg: str, wav: Path) -> float:
    proc = subprocess.run(  # noqa: S603
        _measure_command(ffmpeg, wav),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=COMMAND_TIMEOUT_SECONDS,
        check=False,
    )
    assert proc.returncode == 0, f"ebur128 measurement failed: {proc.stderr[-2000:]}"
    match = _INTEGRATED.search(proc.stderr)
    assert match is not None, f"no 'Integrated loudness' I value in ffmpeg output: {proc.stderr[-2000:]}"
    return float(match.group(1))


def test_loudnorm_output_measures_video_target_within_one_lu(tmp_path: Path) -> None:
    """Requirement 9.7: the rendered sample measures within 1 LU of video.audio.target_lufs."""
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None  # guaranteed by the skipif marker

    config = load_config("test", env={})
    settings = EncodeSettings.from_config(config.video)
    target = config.video.audio.target_lufs
    assert settings.target_lufs == target

    wav = tmp_path / "loudness-sample.wav"
    proc = subprocess.run(  # noqa: S603
        _render_command(ffmpeg, wav, settings),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=COMMAND_TIMEOUT_SECONDS,
        check=False,
    )
    assert proc.returncode == 0, f"loudnorm render failed: {proc.stderr[-2000:]}"
    assert wav.is_file()

    measured = _integrated_lufs(ffmpeg, wav)
    assert abs(measured - target) <= TOLERANCE_LU, (
        f"measured integrated loudness {measured} LUFS is not within {TOLERANCE_LU} LU "
        f"of video.audio.target_lufs {target}"
    )
