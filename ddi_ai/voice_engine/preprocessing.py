"""Enrollment audio preprocessing (Req 7.2, 7.3, 7.4).

Default pipeline (each step is a small callable, see :class:`PreprocessingPipeline`):

1. mono       - downmix to one channel, float32
2. resample   - to 24 kHz (librosa)
3. high_pass  - 80 Hz zero-phase Butterworth-magnitude high-pass: rumble, hum, DC (numpy)
4. denoise    - spectral gating (noisereduce)
5. de_click   - repair short impulses (<= 4 samples) by interpolating across them (numpy)
6. trim       - leading/trailing silence (librosa.effects.trim)
7. vad        - keep only voiced regions (webrtcvad, from the ``webrtcvad-wheels`` package)
8. normalize  - integrated loudness to -16 LUFS with a peak ceiling (pyloudnorm)

followed by a quality report (SNR estimate, clipping ratio, duration -> 0-1 score).

Every step only filters, attenuates or removes parts of the lecturer's real recording
(bugfix 2.9): the high-pass gain is <= 1 at every frequency, and de-click only replaces
a detected click of a few samples with a straight line between its two real neighbours.
Nothing is synthesised, spliced in or generated.

All heavy dependencies are optional (``requirements-voice.txt``) and imported
lazily; a missing one raises :class:`MissingDependencyError` naming the package.
Core functions take and return numpy arrays (float32 in [-1, 1], mono) so
they can be tested without files. :func:`quality_report`,
:func:`speech_segments` and :func:`encode_wav` need only numpy.

Not covered here (later tasks): de-reverb, diarization, clip splitting, ASR.
"""

from __future__ import annotations

import importlib
import io
import wave
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from ddi_ai.config.schema import VoiceQuality
from ddi_ai.voice_engine.errors import MissingDependencyError

if TYPE_CHECKING:
    import numpy as np

    from ddi_ai.config.schema import AppConfig

TARGET_SAMPLE_RATE = 24_000
TARGET_LUFS: float = VoiceQuality.model_fields["target_lufs"].default
MAX_PEAK_DB = -1.0
VAD_SAMPLE_RATES = (8_000, 16_000, 32_000, 48_000)  # rates webrtcvad accepts
WEBRTCVAD_REINSTALL_HINT = (
    "the `webrtcvad` module was overwritten by the old `webrtcvad` package (pulled in by "
    "resemblyzer), which imports pkg_resources; fix it with: "
    r".\.venv\Scripts\python.exe -m pip install --force-reinstall --no-deps webrtcvad-wheels==2.0.14"
)
VAD_FRAME_MS = (10, 20, 30)
CLIP_LEVEL = 0.999
MIN_LOUDNESS_SECONDS = 0.4  # pyloudnorm's gating block length
# Enrollment length at which the duration part of the score saturates.
TARGET_ENROLLMENT_SECONDS = 60.0
# High-pass (bugfix 2.8): just below the lowest speaking fundamentals (~85 Hz), so rumble,
# handling noise and 50/60 Hz mains hum are attenuated. Order 4 rolls off at 24 dB/octave.
HIGH_PASS_HZ = 80.0
HIGH_PASS_ORDER = 4
# De-click (bugfix 2.8, 2.9): a click is a run of at most DE_CLICK_MAX_SAMPLES samples that
# departs from the running median by more than DE_CLICK_THRESHOLD x the local sample-to-sample
# RMS step / sqrt(2) (~10 ms; equals the noise std for white noise) and by more than
# DE_CLICK_MIN_LEVEL full scale. If more than DE_CLICK_MAX_RATIO of
# the samples would be repaired, the audio is left unchanged (it is signal, not clicks).
DE_CLICK_MAX_SAMPLES = 4
DE_CLICK_THRESHOLD = 6.0
DE_CLICK_MIN_LEVEL = 0.005
DE_CLICK_MAX_RATIO = 0.005
_DE_CLICK_CONTEXT_S = 0.01
_MEDIAN_CHUNK = 1 << 18  # samples per sliding-window block (bounds memory on long uploads)


def _require(module: str, package: str, purpose: str) -> Any:
    """Import an optional dependency or raise MissingDependencyError naming ``package``."""
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        if module == "webrtcvad" and "pkg_resources" in str(exc):
            # resemblyzer's old `webrtcvad` dependency overwrote the module from
            # webrtcvad-wheels; that version imports pkg_resources (gone in setuptools 84).
            raise MissingDependencyError(package, f"{purpose}; {WEBRTCVAD_REINSTALL_HINT}") from exc
        raise MissingDependencyError(package, purpose) from exc


def _np() -> Any:
    return _require("numpy", "numpy", "audio preprocessing")


# ---------------------------------------------------------------- data types


@dataclass(frozen=True)
class AudioBuffer:
    """Mono float32 samples in [-1, 1] plus their sample rate."""

    samples: np.ndarray
    sample_rate: int

    @property
    def duration_seconds(self) -> float:
        return len(self.samples) / self.sample_rate if self.sample_rate else 0.0


@dataclass(frozen=True)
class QualityReport:
    duration_seconds: float
    snr_db: float
    clipping_ratio: float
    score: float  # 0-1, same scale as VoiceProfile.quality_score
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class StepRecord:
    name: str
    duration_before: float
    duration_after: float
    info: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PreprocessResult:
    audio: AudioBuffer
    input_quality: QualityReport
    quality: QualityReport
    steps: tuple[StepRecord, ...]

    def wav_bytes(self) -> bytes:
        return encode_wav(self.audio.samples, self.audio.sample_rate)


# ------------------------------------------------------------ core functions


def to_mono(samples: np.ndarray) -> np.ndarray:
    """Downmix to mono float32.

    2-D input may be ``(frames, channels)`` (soundfile) or ``(channels, frames)``
    (librosa); the shorter axis is taken as channels.
    """
    np = _np()
    y = np.asarray(samples, dtype=np.float32)
    if y.ndim == 1:
        return y
    if y.ndim != 2:
        raise ValueError(f"expected 1-D or 2-D audio, got shape {y.shape}")
    axis = 1 if y.shape[0] >= y.shape[1] else 0
    return y.mean(axis=axis).astype(np.float32)


def resample(samples: np.ndarray, sample_rate: int, target_rate: int = TARGET_SAMPLE_RATE) -> np.ndarray:
    np = _np()
    if sample_rate == target_rate:
        return np.asarray(samples, dtype=np.float32)
    librosa = _require("librosa", "librosa", "resampling")
    return librosa.resample(np.asarray(samples, dtype=np.float32), orig_sr=sample_rate, target_sr=target_rate).astype(np.float32)


def denoise(samples: np.ndarray, sample_rate: int, *, prop_decrease: float = 0.9, stationary: bool = False) -> np.ndarray:
    """Spectral-gating noise reduction. ``prop_decrease`` 0..1 is how much noise to remove."""
    np = _np()
    if len(samples) == 0:
        return np.asarray(samples, dtype=np.float32)
    nr = _require("noisereduce", "noisereduce", "denoising")
    out = nr.reduce_noise(y=np.asarray(samples, dtype=np.float32), sr=sample_rate, prop_decrease=prop_decrease, stationary=stationary)
    return np.asarray(out, dtype=np.float32)


def high_pass(
    samples: np.ndarray, sample_rate: int, *, cutoff_hz: float = HIGH_PASS_HZ, order: int = HIGH_PASS_ORDER
) -> np.ndarray:
    """Zero-phase high-pass with a Butterworth magnitude response (numpy only).

    Applied in the frequency domain: gain ``1 / sqrt(1 + (fc / f) ** (2 * order))`` and 0 at DC,
    so no frequency is boosted and the phase is unchanged. The ends are reflect-padded for
    the filter and the padding is cut off again.
    """
    np = _np()
    y = np.asarray(samples, dtype=np.float32)
    n = len(y)
    if n == 0:
        return y
    if not 0 < cutoff_hz < sample_rate / 2:
        raise ValueError(f"cutoff_hz must be between 0 and {sample_rate / 2:g} Hz")
    if order < 1:
        raise ValueError("order must be >= 1")
    pad = min(n - 1, int(round(4 * sample_rate / cutoff_hz)))  # ~4 cycles of the cutoff
    x = np.pad(y.astype(np.float64), (pad, pad), mode="reflect") if pad > 0 else y.astype(np.float64)
    freqs = np.fft.rfftfreq(len(x), d=1.0 / sample_rate)
    gain = np.zeros_like(freqs)
    nonzero = freqs > 0
    with np.errstate(over="ignore"):
        gain[nonzero] = 1.0 / np.sqrt(1.0 + (cutoff_hz / freqs[nonzero]) ** (2 * order))
    out = np.fft.irfft(np.fft.rfft(x) * gain, n=len(x))[pad : pad + n]
    return out.astype(np.float32)


def _median_filter(y: np.ndarray, window: int) -> np.ndarray:
    """Running median (odd ``window``, edge-padded), in blocks to bound memory."""
    np = _np()
    half = window // 2
    padded = np.pad(y, half, mode="edge")
    out = np.empty_like(y)
    for start in range(0, len(y), _MEDIAN_CHUNK):
        stop = min(len(y), start + _MEDIAN_CHUNK)
        view = np.lib.stride_tricks.sliding_window_view(padded[start : stop + 2 * half], window)
        out[start:stop] = np.median(view, axis=1)
    return out


def de_click(
    samples: np.ndarray,
    sample_rate: int,
    *,
    threshold: float = DE_CLICK_THRESHOLD,
    max_click_samples: int = DE_CLICK_MAX_SAMPLES,
    min_level: float = DE_CLICK_MIN_LEVEL,
    max_repair_ratio: float = DE_CLICK_MAX_RATIO,
) -> tuple[np.ndarray, int, int]:
    """Repair short impulsive clicks (numpy only). Returns ``(samples, clicks, samples_repaired)``.

    Detection: residual against a running median of ``2 * max_click_samples + 1`` samples,
    compared with ``threshold`` x the local scale over ~10 ms around each sample (and an
    absolute ``min_level``). The scale is the RMS of the sample-to-sample step divided by
    sqrt(2), i.e. the noise std for white noise. (The RMS of the median residual itself is
    no scale: it is exactly 0 wherever the signal is monotone over the window, so it
    understates the noise and flags ordinary noise peaks as clicks.) Only runs of at most ``max_click_samples`` with real samples on
    both sides are repaired, by linear interpolation between those two neighbours; every
    other sample is returned bit-identical. When more than ``max_repair_ratio`` of the
    samples would change, nothing is changed (the "clicks" are part of the signal).
    """
    np = _np()
    if max_click_samples < 1:
        raise ValueError("max_click_samples must be >= 1")
    y = np.asarray(samples, dtype=np.float32)
    n = len(y)
    window = 2 * max_click_samples + 1
    if n <= window:
        return y, 0, 0
    residual = (y - _median_filter(y, window)).astype(np.float64)
    span = max(window, int(sample_rate * _DE_CLICK_CONTEXT_S))
    half = span // 2
    step_sq = np.zeros(n, dtype=np.float64)
    step_sq[1:] = np.diff(y.astype(np.float64)) ** 2 / 2.0  # E = sigma^2 for white noise
    csum = np.concatenate(([0.0], np.cumsum(step_sq)))
    idx = np.arange(n)
    lo, hi = np.clip(idx - half, 0, n), np.clip(idx + half + 1, 0, n)
    local_scale = np.sqrt((csum[hi] - csum[lo]) / (hi - lo))
    magnitude = np.abs(residual)
    mask = (magnitude > threshold * local_scale) & (magnitude > min_level)
    if not mask.any():
        return y, 0, 0
    edges = np.diff(np.concatenate(([0], mask.astype(np.int8), [0])))
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
    keep = ((ends - starts) <= max_click_samples) & (starts > 0) & (ends < n)
    starts, ends = starts[keep], ends[keep]
    if starts.size == 0:
        return y, 0, 0
    delta = np.zeros(n + 1, dtype=np.int64)
    np.add.at(delta, starts, 1)
    np.add.at(delta, ends, -1)
    repair = np.cumsum(delta[:n]) > 0
    repaired = int(repair.sum())
    if repaired > max_repair_ratio * n:
        return y, 0, 0
    out = y.copy()
    out[repair] = np.interp(idx[repair], idx[~repair], y[~repair]).astype(np.float32)
    return out, int(starts.size), repaired


def trim_silence(samples: np.ndarray, *, top_db: float = 35.0) -> np.ndarray:
    """Drop leading/trailing audio quieter than ``top_db`` below the peak."""
    np = _np()
    if len(samples) == 0:
        return np.asarray(samples, dtype=np.float32)
    librosa = _require("librosa", "librosa", "silence trimming")
    trimmed, _ = librosa.effects.trim(np.asarray(samples, dtype=np.float32), top_db=top_db)
    return trimmed.astype(np.float32)


def _to_int16(samples: np.ndarray) -> np.ndarray:
    np = _np()
    return (np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0) * 32767.0).astype("<i2")


def speech_mask(
    samples: np.ndarray, sample_rate: int, *, aggressiveness: int = 2, frame_ms: int = 30
) -> np.ndarray:
    """Per-frame voiced flags from webrtcvad. Frame ``i`` covers ``[i*frame_ms, (i+1)*frame_ms)``.

    webrtcvad only accepts 8/16/32/48 kHz, so other rates (e.g. 24 kHz) are
    analysed on a 16 kHz copy; the mask is in time, so it maps back directly.
    """
    np = _np()
    if frame_ms not in VAD_FRAME_MS:
        raise ValueError(f"frame_ms must be one of {VAD_FRAME_MS}")
    if not 0 <= aggressiveness <= 3:
        raise ValueError("aggressiveness must be 0..3")
    webrtcvad = _require("webrtcvad", "webrtcvad-wheels", "voice activity detection")
    rate = sample_rate if sample_rate in VAD_SAMPLE_RATES else 16_000
    y = samples if rate == sample_rate else resample(samples, sample_rate, rate)
    pcm = _to_int16(y)
    frame_len = rate * frame_ms // 1000
    n = len(pcm) // frame_len
    vad = webrtcvad.Vad(aggressiveness)
    mask = np.zeros(n, dtype=bool)
    for i in range(n):
        mask[i] = vad.is_speech(pcm[i * frame_len : (i + 1) * frame_len].tobytes(), rate)
    return mask


def speech_segments(mask: Sequence[bool] | np.ndarray, *, frame_ms: int = 30, padding_ms: int = 200) -> list[tuple[float, float]]:
    """Merge voiced frames (dilated by ``padding_ms`` on each side) into ``(start_s, end_s)`` spans."""
    np = _np()
    m = np.asarray(mask, dtype=bool)
    if m.size == 0 or not m.any():
        return []
    pad = max(0, padding_ms // frame_ms)
    if pad:
        m = np.convolve(m.astype(np.int32), np.ones(2 * pad + 1, dtype=np.int32), mode="same") > 0
    edges = np.diff(np.concatenate(([0], m.astype(np.int8), [0])))
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
    return [(s * frame_ms / 1000, e * frame_ms / 1000) for s, e in zip(starts, ends, strict=True)]


def apply_vad(
    samples: np.ndarray,
    sample_rate: int,
    *,
    aggressiveness: int = 2,
    frame_ms: int = 30,
    padding_ms: int = 200,
) -> tuple[np.ndarray, float]:
    """Keep only voiced regions. Returns ``(samples, speech_ratio)``; empty array if no speech."""
    np = _np()
    mask = speech_mask(samples, sample_rate, aggressiveness=aggressiveness, frame_ms=frame_ms)
    ratio = float(mask.mean()) if mask.size else 0.0
    spans = speech_segments(mask, frame_ms=frame_ms, padding_ms=padding_ms)
    pieces = [samples[int(s * sample_rate) : int(e * sample_rate)] for s, e in spans]
    if not pieces:
        return np.zeros(0, dtype=np.float32), ratio
    return np.concatenate(pieces).astype(np.float32), ratio


def measure_loudness(samples: np.ndarray, sample_rate: int) -> float:
    """Integrated loudness (LUFS, ITU-R BS.1770). ``-inf`` for silence."""
    pyln = _require("pyloudnorm", "pyloudnorm", "loudness measurement")
    return float(pyln.Meter(sample_rate).integrated_loudness(_np().asarray(samples, dtype=_np().float64)))


def normalize_loudness(
    samples: np.ndarray,
    sample_rate: int,
    *,
    target_lufs: float = TARGET_LUFS,
    max_peak_db: float = MAX_PEAK_DB,
) -> tuple[np.ndarray, float]:
    """Gain to ``target_lufs``, then scale down if the sample peak exceeds ``max_peak_db``.

    Returns ``(samples, measured_input_lufs)``. Audio shorter than 0.4 s or
    silent is returned unchanged. The ceiling is on the *sample* peak, a close
    but not exact stand-in for true peak (no oversampling).
    """
    np = _np()
    y = np.asarray(samples, dtype=np.float32)
    if len(y) < MIN_LOUDNESS_SECONDS * sample_rate:
        return y, float("-inf")
    pyln = _require("pyloudnorm", "pyloudnorm", "loudness normalization")
    loudness = measure_loudness(y, sample_rate)
    if not np.isfinite(loudness):
        return y, loudness
    out = np.asarray(pyln.normalize.loudness(y.astype(np.float64), loudness, target_lufs), dtype=np.float64)
    ceiling = 10 ** (max_peak_db / 20)
    peak = float(np.max(np.abs(out))) if out.size else 0.0
    if peak > ceiling:
        out = out * (ceiling / peak)
    return out.astype(np.float32), loudness


def quality_report(
    samples: np.ndarray,
    sample_rate: int,
    *,
    target_duration: float = TARGET_ENROLLMENT_SECONDS,
    frame_ms: int = 20,
) -> QualityReport:
    """Estimate enrollment quality (numpy only).

    * SNR: 90th vs 10th percentile of frame energy (speech frames vs pauses), capped at 60 dB.
    * Clipping: share of samples at or above 0.999 full scale.
    * Score: ``0.5*snr_part + 0.2*clip_part + 0.3*duration_part`` where
      SNR 10 dB -> 0 .. 30 dB -> 1, clipping 0 % -> 1 .. 1 % -> 0,
      duration 0 -> 0 .. ``target_duration`` -> 1.
    """
    np = _np()
    y = np.asarray(samples, dtype=np.float64)
    duration = len(y) / sample_rate if sample_rate else 0.0
    if y.size == 0:
        return QualityReport(0.0, 0.0, 0.0, 0.0, ("no audio",))
    frame = max(1, sample_rate * frame_ms // 1000)
    n = len(y) // frame
    frames = y[: n * frame].reshape(n, frame) if n else y.reshape(1, -1)
    energy = (frames**2).mean(axis=1)
    eps = 1e-12
    noise, signal = np.percentile(energy, 10), np.percentile(energy, 90)
    snr = float(np.clip(10 * np.log10((signal + eps) / (noise + eps)), 0.0, 60.0))
    clipping = float((np.abs(y) >= CLIP_LEVEL).mean())

    snr_part = float(np.clip((snr - 10.0) / 20.0, 0.0, 1.0))
    clip_part = 1.0 - float(np.clip(clipping / 0.01, 0.0, 1.0))
    dur_part = float(np.clip(duration / target_duration, 0.0, 1.0)) if target_duration > 0 else 1.0
    score = round(0.5 * snr_part + 0.2 * clip_part + 0.3 * dur_part, 4)

    warnings = []
    if signal <= eps:
        warnings.append("audio is silent")
    elif snr < 15:
        warnings.append(f"low signal-to-noise ratio ({snr:.1f} dB)")
    if clipping > 0.001:
        warnings.append(f"clipping in {clipping:.2%} of samples")
    if duration < target_duration:
        warnings.append(f"only {duration:.1f}s of audio; {target_duration:.0f}s recommended")
    return QualityReport(round(duration, 3), round(snr, 2), round(clipping, 6), score, tuple(warnings))


# -------------------------------------------------------------------- I/O


def decode_audio(source: bytes | str | Path) -> AudioBuffer:
    """Decode WAV/FLAC/OGG (and MP3 with libsndfile >= 1.1) into a mono buffer.

    M4A/MP4 need ffmpeg and are not handled here.
    """
    sf = _require("soundfile", "soundfile", "audio decoding")
    np = _np()
    target = io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else str(source)
    try:
        data, rate = sf.read(target, dtype="float32", always_2d=False)
    except Exception as exc:  # noqa: BLE001 - libsndfile raises its own error types
        raise ValueError(f"could not decode audio: {exc}") from exc
    return AudioBuffer(to_mono(np.asarray(data)), int(rate))


def encode_wav(samples: np.ndarray, sample_rate: int) -> bytes:
    """16-bit mono PCM WAV via stdlib :mod:`wave` (numpy only)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(_to_int16(samples).tobytes())
    return buf.getvalue()


# ------------------------------------------------------------------ steps


class Step(Protocol):
    name: str

    def __call__(self, audio: AudioBuffer) -> tuple[AudioBuffer, dict[str, Any]]: ...


@dataclass(frozen=True)
class MonoStep:
    name: str = "mono"

    def __call__(self, audio: AudioBuffer) -> tuple[AudioBuffer, dict[str, Any]]:
        return AudioBuffer(to_mono(audio.samples), audio.sample_rate), {}


@dataclass(frozen=True)
class ResampleStep:
    target_rate: int = TARGET_SAMPLE_RATE
    name: str = "resample"

    def __call__(self, audio: AudioBuffer) -> tuple[AudioBuffer, dict[str, Any]]:
        out = resample(audio.samples, audio.sample_rate, self.target_rate)
        return AudioBuffer(out, self.target_rate), {"from_rate": audio.sample_rate, "to_rate": self.target_rate}


@dataclass(frozen=True)
class DenoiseStep:
    prop_decrease: float = 0.9
    stationary: bool = False
    name: str = "denoise"

    def __call__(self, audio: AudioBuffer) -> tuple[AudioBuffer, dict[str, Any]]:
        out = denoise(audio.samples, audio.sample_rate, prop_decrease=self.prop_decrease, stationary=self.stationary)
        return AudioBuffer(out, audio.sample_rate), {"prop_decrease": self.prop_decrease}


@dataclass(frozen=True)
class HighPassStep:
    cutoff_hz: float = HIGH_PASS_HZ
    order: int = HIGH_PASS_ORDER
    name: str = "high_pass"

    def __call__(self, audio: AudioBuffer) -> tuple[AudioBuffer, dict[str, Any]]:
        out = high_pass(audio.samples, audio.sample_rate, cutoff_hz=self.cutoff_hz, order=self.order)
        return AudioBuffer(out, audio.sample_rate), {"cutoff_hz": self.cutoff_hz, "order": self.order}


@dataclass(frozen=True)
class DeClickStep:
    threshold: float = DE_CLICK_THRESHOLD
    max_click_samples: int = DE_CLICK_MAX_SAMPLES
    name: str = "de_click"

    def __call__(self, audio: AudioBuffer) -> tuple[AudioBuffer, dict[str, Any]]:
        out, clicks, repaired = de_click(
            audio.samples, audio.sample_rate, threshold=self.threshold, max_click_samples=self.max_click_samples
        )
        return AudioBuffer(out, audio.sample_rate), {"clicks": clicks, "samples_repaired": repaired}


@dataclass(frozen=True)
class TrimSilenceStep:
    top_db: float = 35.0
    name: str = "trim"

    def __call__(self, audio: AudioBuffer) -> tuple[AudioBuffer, dict[str, Any]]:
        return AudioBuffer(trim_silence(audio.samples, top_db=self.top_db), audio.sample_rate), {"top_db": self.top_db}


@dataclass(frozen=True)
class VADStep:
    aggressiveness: int = 2
    frame_ms: int = 30
    padding_ms: int = 200
    name: str = "vad"

    def __call__(self, audio: AudioBuffer) -> tuple[AudioBuffer, dict[str, Any]]:
        out, ratio = apply_vad(
            audio.samples,
            audio.sample_rate,
            aggressiveness=self.aggressiveness,
            frame_ms=self.frame_ms,
            padding_ms=self.padding_ms,
        )
        return AudioBuffer(out, audio.sample_rate), {"speech_ratio": round(ratio, 4)}


@dataclass(frozen=True)
class NormalizeLoudnessStep:
    target_lufs: float = TARGET_LUFS
    max_peak_db: float = MAX_PEAK_DB
    name: str = "normalize"

    def __call__(self, audio: AudioBuffer) -> tuple[AudioBuffer, dict[str, Any]]:
        out, measured = normalize_loudness(
            audio.samples, audio.sample_rate, target_lufs=self.target_lufs, max_peak_db=self.max_peak_db
        )
        return AudioBuffer(out, audio.sample_rate), {"input_lufs": measured, "target_lufs": self.target_lufs}


# --------------------------------------------------------------- pipeline


@dataclass(frozen=True)
class PreprocessConfig:
    target_sample_rate: int = TARGET_SAMPLE_RATE
    high_pass: bool = True
    high_pass_hz: float = HIGH_PASS_HZ
    high_pass_order: int = HIGH_PASS_ORDER
    denoise: bool = True
    prop_decrease: float = 0.9
    denoise_stationary: bool = False  # True: one noise profile for the whole file (steady hum/hiss)
    de_click: bool = True
    de_click_threshold: float = DE_CLICK_THRESHOLD
    de_click_max_samples: int = DE_CLICK_MAX_SAMPLES
    trim: bool = True
    top_db: float = 35.0
    vad: bool = True
    vad_aggressiveness: int = 2
    vad_padding_ms: int = 200
    normalize: bool = True
    target_lufs: float = TARGET_LUFS
    max_peak_db: float = MAX_PEAK_DB
    target_duration: float = TARGET_ENROLLMENT_SECONDS

    @classmethod
    def from_config(cls, config: AppConfig, **overrides: Any) -> PreprocessConfig:
        q = config.voice.quality
        values: dict[str, Any] = {"target_lufs": q.target_lufs, "max_peak_db": q.max_true_peak_db}
        values.update(overrides)
        return cls(**values)

    def build_steps(self) -> list[Step]:
        # Order (bugfix 2.8): mono -> resample -> high-pass -> denoise -> de-click -> trim -> VAD -> normalise.
        steps: list[Step] = [MonoStep(), ResampleStep(self.target_sample_rate)]
        if self.high_pass:
            steps.append(HighPassStep(self.high_pass_hz, self.high_pass_order))
        if self.denoise:
            steps.append(DenoiseStep(self.prop_decrease, self.denoise_stationary))
        if self.de_click:
            steps.append(DeClickStep(self.de_click_threshold, self.de_click_max_samples))
        if self.trim:
            steps.append(TrimSilenceStep(self.top_db))
        if self.vad:
            steps.append(VADStep(self.vad_aggressiveness, padding_ms=self.vad_padding_ms))
        if self.normalize:
            steps.append(NormalizeLoudnessStep(self.target_lufs, self.max_peak_db))
        return steps


class PreprocessingPipeline:
    """Run steps in order and score input and output quality."""

    def __init__(self, steps: Sequence[Step] | None = None, *, config: PreprocessConfig | None = None) -> None:
        self.config = config or PreprocessConfig()
        self.steps: list[Step] = list(steps) if steps is not None else self.config.build_steps()

    def run(self, audio: AudioBuffer) -> PreprocessResult:
        input_quality = quality_report(
            to_mono(audio.samples), audio.sample_rate, target_duration=self.config.target_duration
        )
        records: list[StepRecord] = []
        current = audio
        for step in self.steps:
            before = current.duration_seconds
            current, info = step(current)
            records.append(StepRecord(step.name, round(before, 3), round(current.duration_seconds, 3), info))
        quality = quality_report(current.samples, current.sample_rate, target_duration=self.config.target_duration)
        return PreprocessResult(current, input_quality, quality, tuple(records))

    def run_array(self, samples: np.ndarray, sample_rate: int) -> PreprocessResult:
        return self.run(AudioBuffer(samples, sample_rate))

    def process_bytes(self, data: bytes) -> PreprocessResult:
        """Decode an uploaded file (WAV/FLAC/OGG/MP3) and run the pipeline."""
        return self.run(decode_audio(data))
