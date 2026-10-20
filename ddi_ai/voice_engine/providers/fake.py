"""Deterministic offline provider for tests and local development.

Produces 16-bit mono WAV (stdlib :mod:`wave`): a sine tone whose pitch is
derived from the voice id and whose length is derived from the text, or
silence when ``tone=False``. Same input -> byte-identical output. No network.

Consent is enforced exactly like for real providers (base class).
"""

from __future__ import annotations

import hashlib
import io
import math
import sys
import wave
from array import array
from collections.abc import AsyncIterator
from dataclasses import dataclass

from ddi_ai.voice_engine.errors import VoiceNotFoundError
from ddi_ai.voice_engine.providers.base import AudioResult, AudioSample, SynthesisOptions, VoiceProvider

FAKE_STOCK_VOICE_ID = "fake-stock"
FAKE_SAMPLE_RATE = 24_000
# Realistic narration pace so offline dev videos (and their captions) have
# plausible durations. The old 0.06 s/char with a 30 s cap made 800-char chunks
# "speak" at ~27 chars/s (~300 wpm). 150 wpm ~= 2.5 words/s ~= 15 chars/s.
DEFAULT_WORDS_PER_MINUTE = 150.0
MIN_SECONDS = 0.25
MAX_SECONDS = 600.0  # safety cap only; far above any narration chunk
STREAM_CHUNK_BYTES = 4096


def _seed(*parts: bytes | str) -> int:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode("utf-8") if isinstance(p, str) else p)
        h.update(b"\x00")
    return int.from_bytes(h.digest()[:8], "big")


def wav_bytes(
    seconds: float,
    *,
    sample_rate: int = FAKE_SAMPLE_RATE,
    frequency: float | None = 220.0,
    amplitude: float = 0.3,
) -> bytes:
    """Mono 16-bit PCM WAV of a sine tone (``frequency=None`` -> silence)."""
    n = max(1, round(seconds * sample_rate))
    if frequency is None:
        samples = array("h", bytes(2 * n))
    else:
        peak = int(32767 * max(0.0, min(1.0, amplitude)))
        step = 2 * math.pi * frequency / sample_rate
        samples = array("h", (int(peak * math.sin(step * i)) for i in range(n)))
    if sys.byteorder == "big":  # WAV is little-endian
        samples.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(samples.tobytes())
    return buf.getvalue()


@dataclass(frozen=True)
class FakeCall:
    method: str
    voice_id: str | None
    text: str | None = None
    options: SynthesisOptions | None = None


class FakeVoiceProvider(VoiceProvider):
    """In-memory provider. ``calls`` records every hook call for assertions."""

    name = "fake"
    # Same clone limits as ElevenLabs, so tests exercise the clip merging.
    max_clone_samples: int | None = 25
    max_clone_sample_bytes: int | None = 10 * 1000 * 1000

    def __init__(
        self,
        *,
        tone: bool = True,
        sample_rate: int = FAKE_SAMPLE_RATE,
        words_per_minute: float = DEFAULT_WORDS_PER_MINUTE,
    ) -> None:
        if words_per_minute <= 0:
            raise ValueError("words_per_minute must be positive")
        self.tone = tone
        self.sample_rate = sample_rate
        self.words_per_minute = float(words_per_minute)
        self.voices: dict[str, str] = {FAKE_STOCK_VOICE_ID: "Fake stock voice"}
        # Premade voices (no consent needed); everything else in ``voices`` counts as cloned.
        self.stock_voices: set[str] = {FAKE_STOCK_VOICE_ID}
        self.calls: list[FakeCall] = []

    def add_stock_voice(self, voice_id: str, name: str = "Fake stock voice") -> None:
        """Register another premade voice (tests)."""
        self.voices[voice_id] = name
        self.stock_voices.add(voice_id)

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def duration_for(text: str, words_per_minute: float = DEFAULT_WORDS_PER_MINUTE) -> float:
        """Seconds of audio for ``text`` spoken at ``words_per_minute``."""
        words = len(text.split())
        return max(MIN_SECONDS, min(MAX_SECONDS, words * 60.0 / words_per_minute))

    def _frequency(self, voice_id: str) -> float | None:
        if not self.tone:
            return None
        return 110.0 + _seed(voice_id) % 330  # 110..439 Hz, stable per voice

    def _render(self, text: str, voice_id: str) -> AudioResult:
        if voice_id not in self.voices:
            raise VoiceNotFoundError(f"fake provider has no voice {voice_id!r}", status_code=404)
        seconds = self.duration_for(text, self.words_per_minute)
        audio = wav_bytes(seconds, sample_rate=self.sample_rate, frequency=self._frequency(voice_id))
        frames = max(1, round(seconds * self.sample_rate))
        return AudioResult(audio=audio, format="wav", sample_rate=self.sample_rate, duration_seconds=frames / self.sample_rate)

    # -- hooks ---------------------------------------------------------------

    async def _clone_voice(self, samples: list[AudioSample], name: str, *, description: str | None) -> str:
        voice_id = "fake-" + hashlib.sha256(
            name.encode("utf-8") + b"\x00" + b"".join(s.data for s in samples)
        ).hexdigest()[:16]
        self.voices[voice_id] = name
        self.calls.append(FakeCall("clone_voice", voice_id))
        return voice_id

    async def _synthesize(self, text: str, voice_id: str, options: SynthesisOptions) -> AudioResult:
        self.calls.append(FakeCall("synthesize", voice_id, text, options))
        return self._render(text, voice_id)

    async def _synthesize_streaming(
        self, text: str, voice_id: str, options: SynthesisOptions
    ) -> AsyncIterator[bytes]:
        self.calls.append(FakeCall("synthesize_streaming", voice_id, text, options))
        audio = self._render(text, voice_id).audio
        for start in range(0, len(audio), STREAM_CHUNK_BYTES):
            yield audio[start : start + STREAM_CHUNK_BYTES]

    async def _voice_category(self, voice_id: str) -> str | None:
        self.calls.append(FakeCall("voice_category", voice_id))
        if voice_id not in self.voices:
            raise VoiceNotFoundError(f"fake provider has no voice {voice_id!r}", status_code=404)
        return "premade" if voice_id in self.stock_voices else "cloned"

    async def _delete_voice(self, voice_id: str) -> None:
        self.calls.append(FakeCall("delete_voice", voice_id))
        if self.voices.pop(voice_id, None) is None:
            raise VoiceNotFoundError(f"fake provider has no voice {voice_id!r}", status_code=404)
