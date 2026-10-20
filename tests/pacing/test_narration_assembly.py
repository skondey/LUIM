"""Narration assembly with pacing (task 16.8; Req 1.3, 1.4, 1.5, 2.2, 29.7).

Offline: fake providers only (the deterministic FakeVoiceProvider, a fake
"elevenlabs" provider returning word timings, Piper with a fake model loader and
ElevenLabs against httpx.MockTransport).
"""

from __future__ import annotations

import base64
import json
from array import array
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from ddi_ai.config.schema import PacingSection
from ddi_ai.pacing.formulas import speaking_rate
from ddi_ai.pacing.profile import resolve_pace
from ddi_ai.voice_engine.narration import narrate, pause_samples, trim_silence
from ddi_ai.voice_engine.providers.base import (
    AudioResult,
    AudioSample,
    StockVoice,
    SynthesisOptions,
    VoiceProvider,
    WordTiming,
)
from ddi_ai.voice_engine.providers.elevenlabs import ElevenLabsProvider, apply_pace, words_from_alignment
from ddi_ai.voice_engine.providers.fake import FAKE_STOCK_VOICE_ID, FakeVoiceProvider
from ddi_ai.voice_engine.providers.piper import PiperVoiceProvider
from ddi_ai.voice_engine.wav import write_wav_mono

# s1: 2 sentences, s2: no narration, s3: 3 sentences -> pauses: sentence, section, sentence, sentence.
SCRIPT = {
    "sections": [
        {"id": "s1", "narration": "Docker packs apps. Images are layers."},
        {"id": "s2", "narration": ""},
        {"id": "s3", "narration": "Containers run images. They are isolated! Done?"},
    ]
}
SENTENCE_WORDS = [3, 3, 3, 3, 1]
EXPECTED_PAUSES = ["sentence", "section", "sentence", "sentence"]


class TimestampedProvider(VoiceProvider):
    """Fake ElevenLabs: 0.25 s silence, 0.3 s of tone per word, 0.4 s silence, word timings."""

    name = "elevenlabs"
    RATE = 16_000
    LEAD_S, WORD_S, TAIL_S = 0.25, 0.3, 0.4

    def __init__(self, *, with_words: bool = True, events: list | None = None) -> None:
        self.with_words = with_words
        self.calls: list[tuple[str, SynthesisOptions]] = []
        self.events = events if events is not None else []

    async def _synthesize(self, text: str, voice_id: str, options: SynthesisOptions) -> AudioResult:
        self.calls.append((text, options))
        self.events.append("synthesize")
        words = text.split()
        body = round(self.WORD_S * self.RATE) * len(words)
        samples = (
            array("h", bytes(2 * round(self.LEAD_S * self.RATE)))
            + array("h", (8000 if i % 2 else -8000 for i in range(body)))
            + array("h", bytes(2 * round(self.TAIL_S * self.RATE)))
        )
        timings = tuple(
            WordTiming(w, self.LEAD_S + i * self.WORD_S, self.LEAD_S + (i + 1) * self.WORD_S)
            for i, w in enumerate(words)
        )
        return AudioResult(
            write_wav_mono(samples, self.RATE),
            "wav",
            self.RATE,
            len(samples) / self.RATE,
            timings if self.with_words else None,
        )

    async def _clone_voice(self, samples: list[AudioSample], name: str, *, description: str | None) -> str:
        raise NotImplementedError

    async def _synthesize_streaming(self, text: str, voice_id: str, options: SynthesisOptions) -> AsyncIterator[bytes]:
        raise NotImplementedError
        yield b""  # pragma: no cover

    async def _voice_category(self, voice_id: str) -> str | None:
        return "premade"

    async def _delete_voice(self, voice_id: str) -> None:
        raise NotImplementedError


EL_VOICE = StockVoice(provider="elevenlabs", voice_id="stock-1")


# ------------------------------------------------------------------ pauses


async def test_pauses_are_sample_exact_and_none_after_last_sentence():
    pace = resolve_pace(PacingSection(overrides={"sentence_pause_s": 0.37, "section_pause_s": 1.13}))
    provider = FakeVoiceProvider(tone=True)
    audio = await narrate(provider, StockVoice(provider="fake", voice_id=FAKE_STOCK_VOICE_ID), SCRIPT, pace)
    tl, rate = audio.timeline, audio.sample_rate

    assert [s.words for s in tl.sentences] == SENTENCE_WORDS
    assert [p.kind for p in tl.pauses] == EXPECTED_PAUSES
    assert tl.section_boundaries == 1
    for pause, prev, nxt in zip(tl.pauses, tl.sentences, tl.sentences[1:]):
        configured = 0.37 if pause.kind == "sentence" else 1.13
        assert pause.samples == round(configured * rate) == pause_samples(configured, rate)
        assert pause.start_sample == prev.end_sample
        assert nxt.start_sample - prev.end_sample == pause.samples
        assert abs(pause.seconds - configured) <= 0.05
        assert not any(audio.samples[prev.end_sample : nxt.start_sample])  # real silence

    # Starts with speech, ends with the last sentence: no trailing pause.
    assert tl.sentences[0].start_sample == 0
    assert tl.total_samples == len(audio.samples) == tl.sentences[-1].end_sample
    # No word timings from this provider: Build_Steps fall back to sentences.
    assert tl.timing_source == "sentence" and tl.words == ()
    empty = next(s for s in tl.sections if s.section_id == "s2")
    assert (empty.words, empty.spoken_samples, empty.rate) == (0, 0, None)


async def test_single_sentence_lesson_has_no_pause():
    provider = FakeVoiceProvider(tone=True)
    script = {"sections": [{"id": "only", "narration": "Just one sentence here."}]}
    audio = await narrate(provider, StockVoice(provider="fake", voice_id=FAKE_STOCK_VOICE_ID), script, resolve_pace())
    assert audio.timeline.pauses == ()
    assert audio.timeline.total_samples == audio.timeline.sentences[0].end_sample


# --------------------------------------------- trimming, rate, word timings


async def test_trimmed_clips_rates_and_monotonic_word_timings():
    pace = resolve_pace()  # slow
    provider = TimestampedProvider()
    audio = await narrate(provider, EL_VOICE, SCRIPT, pace)
    tl = audio.timeline
    word_samples = round(TimestampedProvider.WORD_S * TimestampedProvider.RATE)

    # Leading/trailing clip silence is gone: each sentence is exactly its spoken tone.
    for s, n in zip(tl.sentences, SENTENCE_WORDS):
        assert s.end_sample - s.start_sample == n * word_samples
    # Req 1.5: spoken seconds exclude inserted pauses; rate from the shared formula.
    by_id = {s.section_id: s for s in tl.sections}
    assert by_id["s1"].words == 6 and by_id["s1"].spoken_s == pytest.approx(1.8)
    assert by_id["s3"].words == 7 and by_id["s3"].spoken_s == pytest.approx(2.1)
    assert by_id["s1"].rate == speaking_rate(6, by_id["s1"].spoken_s) == 200.0
    record = by_id["s3"].to_dict()
    assert set(record) >= {"section_id", "words", "spoken_s", "rate"}

    # Req 29.7: word starts from alignment, mapped into lesson time.
    assert tl.timing_source == "word"
    assert len(tl.words) == sum(SENTENCE_WORDS)
    starts = [w.start_sample for w in tl.words]
    assert starts == sorted(starts)
    sentences = {s.index: s for s in tl.sentences}
    for w in tl.words:
        s = sentences[w.sentence_index]
        assert s.start_sample <= w.start_sample < s.end_sample
        assert w.start_sample == s.start_sample + w.index * word_samples
    assert tl.to_dict()["timing_source"] == "word"


async def test_missing_word_timings_fall_back_to_sentence_source():
    audio = await narrate(TimestampedProvider(with_words=False), EL_VOICE, SCRIPT, resolve_pace())
    assert audio.timeline.timing_source == "sentence"
    assert audio.timeline.words == ()


def test_trim_silence_finds_sound_edges():
    samples = array("h", bytes(2 * 1000)) + array("h", [5000] * 300) + array("h", bytes(2 * 700))
    assert trim_silence(samples, 16_000) == (1000, 1300)
    assert trim_silence(array("h", bytes(200)), 16_000) == (0, 0)


# ---------------------------------------------------- pace sent to engines


async def test_every_elevenlabs_request_carries_pace_values():
    pace = resolve_pace(PacingSection(overrides={"elevenlabs_speed": 0.8, "elevenlabs_stability": 0.35}))
    provider = TimestampedProvider()
    await narrate(provider, EL_VOICE, SCRIPT, pace)
    assert len(provider.calls) == len(SENTENCE_WORDS)
    for _, options in provider.calls:
        assert (options.speed, options.stability, options.with_timestamps) == (0.8, 0.35, True)


async def test_credit_check_runs_once_before_any_synthesis():
    events: list = []
    provider = TimestampedProvider(events=events)

    def allow(chars: int) -> None:
        events.append(("credit_check", chars))

    await narrate(provider, EL_VOICE, SCRIPT, resolve_pace(), credit_check=allow)
    assert events[0] == ("credit_check", sum(len(t) for t, _ in provider.calls))
    assert events[1:] == ["synthesize"] * len(SENTENCE_WORDS)

    class CapReached(RuntimeError):
        pass

    def refuse(chars: int) -> None:
        raise CapReached("ElevenLabs credit cap reached")

    blocked = TimestampedProvider()
    with pytest.raises(CapReached):
        await narrate(blocked, EL_VOICE, SCRIPT, resolve_pace(), credit_check=refuse)
    assert blocked.calls == []


async def test_piper_calls_get_length_scale_and_sentence_silence(tmp_path: Path):
    voice = "en_US-lessac-medium"
    (tmp_path / f"{voice}.onnx").write_bytes(b"fake-onnx-model")
    (tmp_path / f"{voice}.onnx.json").write_text(json.dumps({"audio": {"sample_rate": 16_000}}), encoding="utf-8")
    calls: list[dict] = []

    class FakePiperVoice:  # piper-tts 1.2.x API
        def synthesize(self, text, wav_file, length_scale=None, sentence_silence=None):
            calls.append({"length_scale": length_scale, "sentence_silence": sentence_silence})
            wav_file.writeframes(array("h", [4000, -4000] * 800).tobytes())

    provider = PiperVoiceProvider(voice=voice, model_dir=tmp_path, loader=lambda m, c: FakePiperVoice())
    pace = resolve_pace(PacingSection(overrides={"piper_length_scale": 1.4, "piper_sentence_silence": 0.5}))
    audio = await narrate(provider, StockVoice(provider="piper", voice_id=voice), SCRIPT, pace)
    await provider.aclose()

    assert calls == [{"length_scale": 1.4, "sentence_silence": 0.5}] * len(SENTENCE_WORDS)
    assert audio.timeline.timing_source == "sentence"


# ------------------------------------------- ElevenLabs /with-timestamps


async def test_elevenlabs_with_timestamps_endpoint_and_word_starts():
    requests: list[httpx.Request] = []
    chars = list("Hi there")
    starts = [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7]
    ends = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "audio_base64": base64.b64encode(bytes(3200)).decode(),
                "alignment": {
                    "characters": chars,
                    "character_start_times_seconds": starts,
                    "character_end_times_seconds": ends,
                },
            },
        )

    provider = ElevenLabsProvider(
        "el-secret-key-0123456789abcdef", transport=httpx.MockTransport(handler), output_format="pcm_16000"
    )
    pace = resolve_pace()
    result = await provider.synthesize_stock(
        "Hi there", StockVoice(provider="elevenlabs", voice_id="v1"), apply_pace(None, pace)
    )
    await provider.aclose()

    (req,) = requests
    assert req.url.path == "/v1/text-to-speech/v1/with-timestamps"
    settings = json.loads(req.content)["voice_settings"]
    assert (settings["speed"], settings["stability"]) == (pace.elevenlabs_speed, pace.elevenlabs_stability)
    assert result.audio == bytes(3200) and result.duration_seconds == pytest.approx(0.1)
    assert result.word_timings == (WordTiming("Hi", 0.0, 0.2), WordTiming("there", 0.3, 0.8))


def test_words_from_alignment_skips_tags_and_rejects_bad_input():
    text = 'Go<break time="0.5s" /> now'
    alignment = {
        "characters": list(text),
        "character_start_times_seconds": [i / 10 for i in range(len(text))],
        "character_end_times_seconds": [(i + 1) / 10 for i in range(len(text))],
    }
    words = words_from_alignment(alignment)
    assert words is not None and [w.text for w in words] == ["Go", "now"]
    assert words[1].start == pytest.approx((len(text) - 3) / 10)
    assert words_from_alignment(None) is None
    assert words_from_alignment({"characters": ["a"], "character_start_times_seconds": []}) is None
