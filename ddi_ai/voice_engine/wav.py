"""Stdlib-only 16-bit PCM WAV helpers (no numpy needed).

Used by the enrollment API (upload validation) and the Voice Producer
(decoding provider audio and writing the stitched narration).
"""

from __future__ import annotations

import io
import sys
import wave
from array import array
from dataclasses import dataclass

MIN_SAMPLE_RATE = 8_000
MAX_SAMPLE_RATE = 96_000


class WavFormatError(ValueError):
    """The bytes are not a supported WAV file (16-bit PCM, mono or stereo)."""


@dataclass(frozen=True)
class WavInfo:
    channels: int
    sample_width: int
    sample_rate: int
    frames: int

    @property
    def duration_seconds(self) -> float:
        return self.frames / self.sample_rate if self.sample_rate else 0.0


def looks_like_wav(data: bytes) -> bool:
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def wav_info(data: bytes) -> WavInfo:
    """Header of a 16-bit PCM WAV. Raises :class:`WavFormatError` for anything else."""
    if not looks_like_wav(data):
        raise WavFormatError("not a WAV file (missing RIFF/WAVE header)")
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            info = WavInfo(w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes())
    except (wave.Error, EOFError) as exc:
        raise WavFormatError(f"unreadable WAV: {exc}") from exc
    if info.sample_width != 2:
        raise WavFormatError(f"WAV must be 16-bit PCM, got {info.sample_width * 8}-bit")
    if info.channels not in (1, 2):
        raise WavFormatError(f"WAV must be mono or stereo, got {info.channels} channels")
    if not MIN_SAMPLE_RATE <= info.sample_rate <= MAX_SAMPLE_RATE:
        raise WavFormatError(f"unsupported sample rate {info.sample_rate} Hz")
    if info.frames <= 0:
        raise WavFormatError("WAV contains no audio frames")
    return info


def _from_le(raw: bytes) -> array:
    samples = array("h")
    samples.frombytes(raw[: len(raw) - len(raw) % 2])
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def pcm16_from_bytes(raw: bytes) -> array:
    """Raw little-endian 16-bit mono PCM (e.g. ElevenLabs ``pcm_24000``) -> samples."""
    return _from_le(raw)


def read_wav_mono(data: bytes) -> tuple[array, int]:
    """Decode a 16-bit WAV to mono ``array('h')`` samples (stereo is averaged) and its rate."""
    info = wav_info(data)
    with wave.open(io.BytesIO(data), "rb") as w:
        raw = w.readframes(info.frames)
    samples = _from_le(raw)
    if info.channels == 2:
        samples = array("h", ((samples[i] + samples[i + 1]) // 2 for i in range(0, len(samples) - 1, 2)))
    return samples, info.sample_rate


def write_wav_mono(samples: array, sample_rate: int) -> bytes:
    """Mono 16-bit PCM WAV from ``array('h')`` samples."""
    out = array("h", samples)
    if sys.byteorder == "big":
        out.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(out.tobytes())
    return buf.getvalue()


__all__ = [
    "WavFormatError",
    "WavInfo",
    "looks_like_wav",
    "pcm16_from_bytes",
    "read_wav_mono",
    "wav_info",
    "write_wav_mono",
]
