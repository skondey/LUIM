"""Audio preprocessing (task 11.3). Tests needing optional deps skip when they are absent."""

from __future__ import annotations

import io
import wave

import pytest

from ddi_ai.voice_engine.errors import MissingDependencyError
from ddi_ai.voice_engine.preprocessing import _require


def test_missing_dependency_names_the_package():
    with pytest.raises(MissingDependencyError, match="'webrtcvad-wheels'") as info:
        _require("ddi_ai_module_that_does_not_exist", "webrtcvad-wheels", "voice activity detection")
    assert isinstance(info.value, ImportError)
    assert "requirements-voice.txt" in str(info.value)


# ------------------------------------------------------------ numpy only


def _numpy():
    return pytest.importorskip("numpy")


SR = 24_000


def bursts(np, *, sr=SR, noise=0.01, amp=0.3, seconds=4.0, freq=220.0, seed=0):
    """Alternating 0.5 s tone / 0.5 s pause plus white noise (stand-in for speech with pauses)."""
    t = np.arange(int(seconds * sr)) / sr
    gate = (np.floor(t * 2) % 2 == 0).astype(np.float64)
    tone = amp * np.sin(2 * np.pi * freq * t) * gate
    rng = np.random.default_rng(seed)
    return (tone + rng.normal(0, noise, t.size)).astype(np.float32)


def test_quality_report_scores_clean_above_noisy():
    np = _numpy()
    from ddi_ai.voice_engine.preprocessing import quality_report

    clean = quality_report(bursts(np, noise=0.001, seconds=60), SR)
    noisy = quality_report(bursts(np, noise=0.08, seconds=60), SR)
    assert clean.snr_db > noisy.snr_db
    assert clean.score > noisy.score
    assert 0.0 <= noisy.score <= clean.score <= 1.0
    assert clean.duration_seconds == pytest.approx(60.0)
    assert any("signal-to-noise" in w for w in noisy.warnings)


def test_quality_report_clipping_duration_and_silence():
    np = _numpy()
    from ddi_ai.voice_engine.preprocessing import quality_report

    clipped = np.clip(bursts(np, amp=3.0, seconds=10), -1.0, 1.0)
    report = quality_report(clipped, SR)
    assert report.clipping_ratio > 0.1
    assert any("clipping" in w for w in report.warnings)
    short = quality_report(bursts(np, seconds=5), SR)
    assert any("recommended" in w for w in short.warnings)
    assert quality_report(np.zeros(SR, dtype=np.float32), SR).warnings[0] == "audio is silent"
    assert quality_report(np.zeros(0, dtype=np.float32), SR).score == 0.0


def test_to_mono_and_encode_wav():
    np = _numpy()
    from ddi_ai.voice_engine.preprocessing import encode_wav, to_mono

    stereo = np.stack([np.ones(100), -np.ones(100) * 0.5], axis=1)  # (frames, channels)
    mono = to_mono(stereo)
    assert mono.shape == (100,) and mono[0] == pytest.approx(0.25)
    assert to_mono(stereo.T).shape == (100,)  # (channels, frames)

    data = encode_wav(bursts(np, seconds=1), SR)
    with wave.open(io.BytesIO(data), "rb") as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) == (1, 2, SR, SR)


def test_speech_segments_merges_padded_frames():
    _numpy()
    from ddi_ai.voice_engine.preprocessing import speech_segments

    mask = [False] * 10 + [True] * 5 + [False] * 3 + [True] * 2 + [False] * 20
    # 30 ms frames, 60 ms padding (2 frames) closes the 3-frame gap.
    assert speech_segments(mask, frame_ms=30, padding_ms=60) == [(pytest.approx(0.24), pytest.approx(0.66))]
    assert speech_segments(mask, frame_ms=30, padding_ms=0) == [
        (pytest.approx(0.30), pytest.approx(0.45)),
        (pytest.approx(0.54), pytest.approx(0.60)),
    ]
    assert speech_segments([False] * 5) == []


def _rms(np, x):
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))


def test_high_pass_removes_rumble_and_keeps_the_voice_band():
    """bugfix 2.8: 30 Hz rumble is removed, a 440 Hz tone passes; nothing is boosted (2.9)."""
    np = _numpy()
    from ddi_ai.voice_engine.preprocessing import high_pass

    t = np.arange(2 * SR) / SR
    voice = 0.3 * np.sin(2 * np.pi * 440 * t)
    rumble = 0.3 * np.sin(2 * np.pi * 30 * t)
    out = high_pass((voice + rumble).astype(np.float32), SR, cutoff_hz=80.0, order=4)

    inner = slice(SR // 4, -SR // 4)  # away from the ends
    assert out.dtype == np.float32 and out.shape == t.shape
    assert _rms(np, out[inner] - voice[inner]) < 0.01  # rumble down ~34 dB, tone intact
    assert _rms(np, out) <= _rms(np, voice + rumble)
    with pytest.raises(ValueError):
        high_pass(out, SR, cutoff_hz=SR)


def test_de_click_repairs_short_spikes_and_leaves_everything_else_untouched():
    """bugfix 2.8, 2.9: clicks become a line between real neighbours; other samples bit-identical."""
    np = _numpy()
    from ddi_ai.voice_engine.preprocessing import de_click

    t = np.arange(SR) / SR
    clean = (0.2 * np.sin(2 * np.pi * 220 * t) + np.random.default_rng(1).normal(0, 0.002, t.size)).astype(np.float32)
    unchanged, clicks, repaired = de_click(clean, SR)
    assert (clicks, repaired) == (0, 0) and np.array_equal(unchanged, clean)  # no false positives

    damaged = clean.copy()
    damaged[5000] += 0.8  # 1-sample click
    damaged[12000:12003] -= 0.7  # 3-sample click
    out, clicks, repaired = de_click(damaged, SR)
    assert (clicks, repaired) == (2, 4)
    hit = np.zeros(SR, dtype=bool)
    hit[[5000, 12000, 12001, 12002]] = True
    assert np.array_equal(out[~hit], damaged[~hit])
    assert float(np.max(np.abs(out[hit] - clean[hit]))) < 0.02


def test_cleanup_chain_order_and_switches():
    from ddi_ai.voice_engine.preprocessing import PreprocessConfig

    names = [s.name for s in PreprocessConfig().build_steps()]
    assert names == ["mono", "resample", "high_pass", "denoise", "de_click", "trim", "vad", "normalize"]
    off = [s.name for s in PreprocessConfig(high_pass=False, de_click=False).build_steps()]
    assert off == ["mono", "resample", "denoise", "trim", "vad", "normalize"]


# -------------------------------------------------------- optional deps


def test_resample_and_trim():
    np = _numpy()
    pytest.importorskip("librosa")
    from ddi_ai.voice_engine.preprocessing import resample, trim_silence

    y48 = bursts(np, sr=48_000, seconds=1.0, noise=0.0)
    y24 = resample(y48, 48_000, 24_000)
    assert abs(len(y24) - 24_000) <= 2

    padded = np.concatenate([np.zeros(SR), bursts(np, seconds=1.0, noise=0.0)[: SR // 2], np.zeros(SR)])
    trimmed = trim_silence(padded, top_db=35)
    assert len(trimmed) < len(padded) * 0.5


def test_denoise_lowers_noise_floor():
    np = _numpy()
    pytest.importorskip("noisereduce")
    from ddi_ai.voice_engine.preprocessing import denoise

    noisy = bursts(np, noise=0.03, seconds=4.0)
    cleaned = denoise(noisy, SR, prop_decrease=0.9, stationary=True)
    pause = slice(int(0.6 * SR), int(0.9 * SR))  # inside the first pause

    def rms(x):
        return float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))

    assert cleaned.shape == noisy.shape
    assert rms(cleaned[pause]) < 0.7 * rms(noisy[pause])


def test_normalize_loudness_hits_target_and_peak_ceiling():
    np = _numpy()
    pytest.importorskip("pyloudnorm")
    from ddi_ai.voice_engine.preprocessing import measure_loudness, normalize_loudness

    quiet = (0.05 * np.sin(2 * np.pi * 1000 * np.arange(3 * SR) / SR)).astype(np.float32)
    out, measured = normalize_loudness(quiet, SR, target_lufs=-16.0)
    assert measured < -20
    assert measure_loudness(out, SR) == pytest.approx(-16.0, abs=0.5)

    loud, _ = normalize_loudness(quiet, SR, target_lufs=-1.0, max_peak_db=-1.0)
    assert float(np.max(np.abs(loud))) <= 10 ** (-1.0 / 20) + 1e-4

    tiny = np.full(100, 0.1, dtype=np.float32)
    assert np.array_equal(normalize_loudness(tiny, SR)[0], tiny)  # too short: unchanged


def test_vad_drops_silence():
    np = _numpy()
    pytest.importorskip("webrtcvad")
    pytest.importorskip("librosa")  # 24 kHz is analysed on a 16 kHz copy
    from ddi_ai.voice_engine.preprocessing import apply_vad, speech_mask

    silence = np.zeros(SR, dtype=np.float32)
    assert speech_mask(silence, SR, frame_ms=30).shape == (33,)
    out, ratio = apply_vad(silence, SR)
    assert out.size == 0 and ratio == 0.0


def test_full_pipeline():
    np = _numpy()
    for module in ("librosa", "noisereduce", "pyloudnorm"):
        pytest.importorskip(module)
    from ddi_ai.voice_engine.preprocessing import PreprocessConfig, PreprocessingPipeline, measure_loudness

    stereo48 = np.stack([bursts(np, sr=48_000, noise=0.02)] * 2, axis=1)
    pipeline = PreprocessingPipeline(config=PreprocessConfig(vad=False, denoise_stationary=True))
    result = pipeline.run_array(stereo48, 48_000)

    # bugfix 2.8: high-pass before and de-click after the spectral denoise.
    assert [s.name for s in result.steps] == ["mono", "resample", "high_pass", "denoise", "de_click", "trim", "normalize"]
    assert result.audio.sample_rate == 24_000 and result.audio.samples.ndim == 1
    assert measure_loudness(result.audio.samples, 24_000) == pytest.approx(-16.0, abs=1.0)
    assert 0.0 <= result.quality.score <= 1.0
    with wave.open(io.BytesIO(result.wav_bytes()), "rb") as w:
        assert w.getframerate() == 24_000
