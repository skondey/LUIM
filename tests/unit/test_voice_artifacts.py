"""Artifact detection on synthetic signals (Req 10.5). Needs numpy (requirements-voice.txt)."""

from __future__ import annotations

import pytest

np = pytest.importorskip("numpy")

from ddi_ai.voice_engine.preprocessing import AudioBuffer  # noqa: E402
from ddi_ai.voice_engine.quality import VoiceQualityChecker, detect_artifacts  # noqa: E402

SR = 16_000


def tone(seconds: float, *, amp: float = 0.3, freq: float = 220.0, fade_out: bool = True):
    """Sine with a 50 ms fade-in (and fade-out unless disabled)."""
    t = np.arange(int(SR * seconds)) / SR
    x = amp * np.sin(2 * np.pi * freq * t)
    n = int(SR * 0.05)
    x[:n] *= np.linspace(0.0, 1.0, n)
    if fade_out:
        x[-n:] *= np.linspace(1.0, 0.0, n)
    return x.astype(np.float32)


def kinds(artifacts) -> list[str]:
    return [a.kind for a in artifacts]


def test_clean_tone_has_no_artifacts() -> None:
    assert detect_artifacts(tone(2.0), SR) == []


def test_injected_click_detected() -> None:
    x = tone(2.0)
    x[SR] = np.clip(x[SR] + 0.8, -1.0, 1.0)
    found = detect_artifacts(x, SR)
    assert kinds(found) == ["click"]
    assert found[0].start_s == pytest.approx(1.0, abs=0.005)
    assert found[0].severity > 0.5


def test_four_second_silence_detected() -> None:
    x = np.concatenate([tone(1.0), np.zeros(4 * SR, dtype=np.float32), tone(1.0)])
    found = detect_artifacts(x, SR)
    assert kinds(found) == ["long_silence"]
    assert found[0].start_s == pytest.approx(1.0, abs=0.06)
    assert found[0].end_s == pytest.approx(5.0, abs=0.06)


def test_two_second_pause_is_not_flagged() -> None:
    x = np.concatenate([tone(1.0), np.zeros(2 * SR, dtype=np.float32), tone(1.0)])
    assert detect_artifacts(x, SR) == []


def test_volume_jump_detected() -> None:
    t = np.arange(2 * SR) / SR
    envelope = np.where(t < 1.0, 0.05, 0.5)  # +20 dB step at 1.0 s (sine crosses zero there)
    x = envelope * np.sin(2 * np.pi * 220.0 * t)
    n = int(SR * 0.05)
    x[:n] *= np.linspace(0.0, 1.0, n)
    x[-n:] *= np.linspace(1.0, 0.0, n)
    found = detect_artifacts(x, SR)
    assert kinds(found) == ["volume_jump"]
    assert found[0].start_s <= 1.0 <= found[0].end_s


def test_truncated_tone_detected() -> None:
    found = detect_artifacts(tone(2.0, fade_out=False), SR)
    assert kinds(found) == ["truncated_ending"]
    assert found[0].end_s == pytest.approx(2.0, abs=0.001)


def test_checker_fails_on_artifacts() -> None:
    x = np.concatenate([tone(1.0), np.zeros(4 * SR, dtype=np.float32), tone(1.0)])
    metrics = VoiceQualityChecker().check(AudioBuffer(x, SR))
    assert not metrics.passed
    assert any(f.startswith("long_silence") for f in metrics.failures)
    assert metrics.skipped == ("similarity", "transcript")
