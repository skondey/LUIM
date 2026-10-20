"""Narration assembly with pacing (Req 1.3, 1.4, 1.5, 2.2, 29.7).

Lesson narration is synthesised one sentence at a time, then assembled:

1. Sentences come from :func:`ddi_ai.visuals.beats.narrated_sentences`, so the
   sentence indices here are the ones Explanation_Beats refer to.
2. Every request carries the active Pace_Profile values for its engine:
   ElevenLabs ``voice_settings.speed`` / ``stability`` (and ``/with-timestamps``
   for word timings), Piper ``length_scale`` / ``sentence_silence``
   (:func:`apply_pace`).
3. Each clip's leading and trailing silence is trimmed (energy threshold,
   :func:`trim_silence`).
4. Exactly ``round(sentence_pause_s * rate)`` zero samples go after each
   sentence that is not the last of its section, and ``round(section_pause_s *
   rate)`` at each section boundary instead. Nothing goes after the lesson's
   last sentence. Pauses are generated sample-exact, so they are within half a
   sample of the configured value (well inside the ±50 ms of Req 2.2).
5. The result carries a :class:`NarrationTimeline`: per section the narrated
   words, spoken seconds excluding pauses and measured Speaking_Rate (Req 1.5),
   per sentence its start/end, per word its start (only when every clip came
   with word timings, i.e. ElevenLabs), and ``timing_source`` (``"word"`` or
   ``"sentence"``) for Build_Step placement (Req 29.7).

An optional ``credit_check`` runs once with the total character count *before*
any synthesis request, so an ElevenLabs credit cap can refuse the whole
narration up front (bugfix 2.19).
"""

from __future__ import annotations

import asyncio
import inspect
import math
from array import array
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from ddi_ai.pacing.formulas import speaking_rate
from ddi_ai.visuals.beats import narrated_sentences
from ddi_ai.voice_engine.providers import elevenlabs as _elevenlabs
from ddi_ai.voice_engine.providers import piper as _piper
from ddi_ai.voice_engine.providers.base import AudioResult, StockVoice, SynthesisOptions, VoiceProvider
from ddi_ai.voice_engine.wav import pcm16_from_bytes, read_wav_mono, write_wav_mono

__all__ = [
    "DEFAULT_TRIM_THRESHOLD",
    "NarrationAudio",
    "NarrationTimeline",
    "PauseTiming",
    "SectionTiming",
    "SentenceTiming",
    "TimingSource",
    "WordStart",
    "apply_pace",
    "assemble_narration",
    "narrate",
    "pause_samples",
    "trim_silence",
]

TimingSource = Literal["word", "sentence"]
PauseKind = Literal["sentence", "section"]

# |sample| at or above ~-40 dBFS counts as sound.
DEFAULT_TRIM_THRESHOLD = 328
TRIM_FRAME_MS = 10
DEFAULT_CONCURRENCY = 4

SynthesizeFn = Callable[[str, SynthesisOptions], Awaitable[AudioResult]]
CreditCheck = Callable[[int], Awaitable[None] | None]


# ================================================================ timeline


@dataclass(frozen=True)
class SentenceTiming:
    """One narrated sentence in the assembled audio (``end`` excludes the pause after it)."""

    index: int  # lesson sentence index (same as Explanation_Beat sentence indices)
    section_id: str
    text: str
    words: int
    start_sample: int
    end_sample: int
    sample_rate: int

    @property
    def start(self) -> float:
        return self.start_sample / self.sample_rate

    @property
    def end(self) -> float:
        return self.end_sample / self.sample_rate

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "section_id": self.section_id,
            "words": self.words,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
        }


@dataclass(frozen=True)
class WordStart:
    """Start of one spoken word (ElevenLabs alignment), in lesson time."""

    sentence_index: int
    index: int  # 0-based word position inside its sentence clip
    text: str
    start_sample: int
    sample_rate: int

    @property
    def start(self) -> float:
        return self.start_sample / self.sample_rate

    def to_dict(self) -> dict[str, Any]:
        return {"sentence_index": self.sentence_index, "index": self.index, "text": self.text, "start": round(self.start, 3)}


@dataclass(frozen=True)
class PauseTiming:
    """An inserted silence: ``samples`` zeros starting at ``start_sample``."""

    kind: PauseKind
    after_sentence: int
    start_sample: int
    samples: int
    sample_rate: int

    @property
    def seconds(self) -> float:
        return self.samples / self.sample_rate

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "after_sentence": self.after_sentence, "seconds": round(self.seconds, 3)}


@dataclass(frozen=True)
class SectionTiming:
    """Req 1.5 record: words, spoken seconds excluding inserted pauses, measured rate."""

    section_id: str
    words: int
    spoken_samples: int
    start_sample: int
    end_sample: int
    sample_rate: int

    @property
    def spoken_s(self) -> float:
        return self.spoken_samples / self.sample_rate

    @property
    def rate(self) -> float | None:
        """Words per minute (one decimal); ``None`` = not measurable (Req 1.10)."""
        return speaking_rate(self.words, self.spoken_s)

    def to_dict(self) -> dict[str, Any]:
        rate = self.rate
        return {
            "section_id": self.section_id,
            "words": self.words,
            "spoken_s": round(self.spoken_s, 3),
            "rate": rate,
            "measurable": rate is not None,
        }


@dataclass(frozen=True)
class NarrationTimeline:
    """Timings of an assembled narration (design: ``NarrationTimeline``)."""

    sample_rate: int
    total_samples: int
    sections: tuple[SectionTiming, ...]
    sentences: tuple[SentenceTiming, ...]
    words: tuple[WordStart, ...]
    pauses: tuple[PauseTiming, ...]
    timing_source: TimingSource
    pace: Mapping[str, Any] = field(default_factory=dict)  # ResolvedPace snapshot used (Req 3.1)

    @property
    def duration_s(self) -> float:
        return self.total_samples / self.sample_rate if self.sample_rate else 0.0

    @property
    def section_boundaries(self) -> int:
        return sum(1 for p in self.pauses if p.kind == "section")

    def to_dict(self) -> dict[str, Any]:
        return {
            "sample_rate": self.sample_rate,
            "duration_s": round(self.duration_s, 3),
            "timing_source": self.timing_source,
            "sections": [s.to_dict() for s in self.sections],
            "sentences": [s.to_dict() for s in self.sentences],
            "words": [w.to_dict() for w in self.words],
            "pauses": [p.to_dict() for p in self.pauses],
            "pace": dict(self.pace),
        }


@dataclass(frozen=True)
class NarrationAudio:
    """Assembled mono 16-bit samples plus their timeline."""

    samples: array
    sample_rate: int
    timeline: NarrationTimeline

    def wav_bytes(self) -> bytes:
        return write_wav_mono(self.samples, self.sample_rate)


# ================================================================ helpers


def pause_samples(seconds: float, sample_rate: int) -> int:
    """Sample count of a pause: ``round(seconds * rate)`` (error <= half a sample)."""
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError(f"pause must be a finite number >= 0, got {seconds!r}")
    return int(round(seconds * sample_rate))


def trim_silence(
    samples: Sequence[int], sample_rate: int, *, threshold: int = DEFAULT_TRIM_THRESHOLD
) -> tuple[int, int]:
    """``(start, end)`` of the sounding part of ``samples``; ``(0, 0)`` if all silent.

    Energy threshold: a 10 ms frame is sound when its RMS reaches ``threshold``.
    The cut is then refined to the first / last sample whose magnitude reaches
    ``threshold`` in the first / last sound frame or its quiet neighbour (so an
    onset that starts late in a frame is kept). Only the silent edges are scanned.
    """
    n = len(samples)
    if n == 0:
        return 0, 0
    frame = max(1, sample_rate * TRIM_FRAME_MS // 1000)
    limit = threshold * threshold

    def loud(a: int, b: int) -> bool:
        return sum(x * x for x in samples[a:b]) >= limit * (b - a)

    def peak(i: int) -> bool:
        return abs(samples[i]) >= threshold

    starts = range(0, n, frame)
    first = next((a for a in starts if loud(a, min(n, a + frame))), None)
    if first is None:
        return 0, 0
    last = next(a for a in reversed(starts) if a >= first and loud(a, min(n, a + frame)))
    lo, hi = max(0, first - frame), min(n, first + frame)
    start = next((i for i in range(lo, hi) if peak(i)), first)
    lo, hi = max(start, last - frame), min(n, last + 2 * frame)
    end = next((i + 1 for i in range(hi - 1, lo - 1, -1) if peak(i)), min(n, last + frame))
    return start, max(start + 1, end)


def apply_pace(options: SynthesisOptions | None, pace: Any, engine: str) -> SynthesisOptions:
    """Pace_Profile values for ``engine`` on top of ``options`` (Req 1.3, 1.4)."""
    key = (engine or "").strip().lower()
    if key == "elevenlabs":
        return _elevenlabs.apply_pace(options, pace, with_timestamps=True)
    if key == "piper":
        return _piper.apply_pace(options, pace)
    return options or SynthesisOptions()


def _decode(result: AudioResult) -> tuple[array, int]:
    if result.format == "wav":
        return read_wav_mono(result.audio)
    if result.format == "pcm":
        return pcm16_from_bytes(result.audio), result.sample_rate
    from ddi_ai.agents.voice_producer import decode_result  # lazy: compressed audio needs optional deps

    return decode_result(result)


def _resample(samples: array, rate: int, target: int) -> array:
    from ddi_ai.agents.voice_producer import resample_linear  # lazy: avoid importing agents at load time

    return resample_linear(samples, rate, target)


def _field(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, Mapping) else getattr(obj, name, None)


def _pace_snapshot(pace: Any) -> dict[str, Any]:
    to_dict = getattr(pace, "to_dict", None)
    if callable(to_dict):
        return dict(to_dict())
    return dict(pace) if isinstance(pace, Mapping) else {}


# ================================================================ assembly


async def assemble_narration(
    script: Any,
    synthesize: SynthesizeFn,
    pace: Any,
    *,
    engine: str,
    options: SynthesisOptions | None = None,
    transform: Callable[[str], str] | None = None,
    concurrency: int = DEFAULT_CONCURRENCY,
    credit_check: CreditCheck | None = None,
    trim_threshold: int = DEFAULT_TRIM_THRESHOLD,
) -> NarrationAudio:
    """Synthesise ``script`` sentence by sentence and assemble it with paced pauses.

    Args:
        script: ``.sections`` (or ``["sections"]``) with ``id`` and ``narration``.
        synthesize: ``(text, options) -> AudioResult`` for one sentence (consent
            handling is the caller's, see :func:`narrate`).
        pace: the resolved Pace_Profile (``ResolvedPace``).
        engine: provider name; selects the pacing values sent (Req 1.3, 1.4).
        transform: spoken-form rewrite (pronunciation dictionary) applied to the
            text sent; word counts use the script text.
        credit_check: called once with the total characters to synthesise before
            any request; raise to refuse (ElevenLabs credit cap).
    """
    sentence_pause = float(pace.sentence_pause_s)
    section_pause = float(pace.section_pause_s)
    sections = [str(_field(s, "id")) for s in (_field(script, "sections") or [])]
    sentences = narrated_sentences(script)
    spoken = [transform(s.text) if transform else s.text for s in sentences]

    if credit_check is not None:
        outcome = credit_check(sum(len(t) for t in spoken))
        if inspect.isawaitable(outcome):
            await outcome

    opts = apply_pace(options, pace, engine)
    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def one(text: str) -> AudioResult:
        async with semaphore:
            return await synthesize(text, opts)

    results = list(await asyncio.gather(*(one(t) for t in spoken)))
    decoded = [_decode(r) for r in results]
    rate = decoded[0][1] if decoded else 24_000

    out = array("h")
    sentence_rows: list[SentenceTiming] = []
    word_rows: list[WordStart] = []
    pause_rows: list[PauseTiming] = []
    with_words = bool(results) and all(r.word_timings is not None for r in results)

    for i, (sentence, result, (clip, clip_rate)) in enumerate(zip(sentences, results, decoded)):
        if clip_rate != rate:
            clip = _resample(clip, clip_rate, rate)
        lead, tail = trim_silence(clip, rate, threshold=trim_threshold)
        start = len(out)
        out.extend(clip[lead:tail])
        end = len(out)
        words = len(sentence.text.split())
        sentence_rows.append(
            SentenceTiming(sentence.index, sentence.section_id, sentence.text, words, start, end, rate)
        )
        if with_words:
            prev = word_rows[-1].start_sample if word_rows else 0
            for w_index, word in enumerate(result.word_timings or ()):
                offset = int(round(float(word.start) * rate)) - lead
                at = max(prev, start + min(max(0, offset), end - start))
                word_rows.append(WordStart(sentence.index, w_index, word.text, at, rate))
                prev = at
        if i + 1 < len(sentences):
            kind: PauseKind = "sentence" if sentences[i + 1].section_id == sentence.section_id else "section"
            n = pause_samples(sentence_pause if kind == "sentence" else section_pause, rate)
            pause_rows.append(PauseTiming(kind, sentence.index, len(out), n, rate))
            out.extend(array("h", bytes(2 * n)))

    # Per-section Req 1.5 records (sections without narration: zero words, not measurable).
    section_rows: list[SectionTiming] = []
    cursor = 0
    for section_id in sections:
        rows = [s for s in sentence_rows if s.section_id == section_id]
        if rows:
            cursor = rows[-1].end_sample
            section_rows.append(
                SectionTiming(
                    section_id,
                    sum(r.words for r in rows),
                    sum(r.end_sample - r.start_sample for r in rows),
                    rows[0].start_sample,
                    rows[-1].end_sample,
                    rate,
                )
            )
        else:
            section_rows.append(SectionTiming(section_id, 0, 0, cursor, cursor, rate))

    timeline = NarrationTimeline(
        sample_rate=rate,
        total_samples=len(out),
        sections=tuple(section_rows),
        sentences=tuple(sentence_rows),
        words=tuple(word_rows) if with_words else (),
        pauses=tuple(pause_rows),
        timing_source="word" if with_words else "sentence",
        pace=_pace_snapshot(pace),
    )
    return NarrationAudio(samples=out, sample_rate=rate, timeline=timeline)


async def narrate(
    provider: VoiceProvider,
    voice: StockVoice | str,
    script: Any,
    pace: Any,
    *,
    consent: Any = None,
    options: SynthesisOptions | None = None,
    **kwargs: Any,
) -> NarrationAudio:
    """:func:`assemble_narration` through ``provider``.

    A :class:`StockVoice` goes through ``synthesize_stock`` (the caller has run
    ``verify_stock_voice``); a voice id goes through ``synthesize`` with its
    consent record, which the provider checks on every request.
    """

    async def synth(text: str, opts: SynthesisOptions) -> AudioResult:
        if isinstance(voice, StockVoice):
            return await provider.synthesize_stock(text, voice, opts)
        return await provider.synthesize(text, voice, opts, consent=consent)

    return await assemble_narration(script, synth, pace, engine=provider.name, options=options, **kwargs)
