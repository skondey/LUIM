"""Voice Producer sub-agent (task 13.1; Req 5.6, 9.6, 9.7, 11.1).

Turns one lesson script (:class:`~ddi_ai.agents.scriptwriter.LessonScriptDocument`)
into a narration WAV in the lecturer's cloned voice. No LLM involved.

1. **Consent first.** The voice profile must be active, have a provider voice
   id, and its consent must be in force and cover ``narration`` for this course
   (:func:`require_consent`). This runs before any text is sent anywhere; the
   provider base class checks it again on every call. A premade **stock voice**
   (:class:`~ddi_ai.voice_engine.providers.base.StockVoice`) needs no consent
   (it is nobody's cloned likeness), but the provider must first confirm the
   id is a premade voice; a cloned id is refused.
2. **Chunk.** One chunk per shot section. Narration longer than
   ``max_chunk_chars`` is split at sentence boundaries (then clause
   boundaries, then whitespace for a single over-long sentence).
3. **Pronounce.** The course pronunciation dictionary
   (``PronunciationDictionary.for_course``) rewrites terms before synthesis.
4. **Synthesize** every chunk, at most ``concurrency`` calls in flight.
5. **Decode** to 16-bit mono PCM: WAV and raw PCM with the stdlib; MP3 and
   other compressed formats only with the optional audio dependencies
   (requirements-voice.txt). Without them PCM output is requested from the
   provider (``pcm_<rate>``).
6. **Stitch.** With numpy: a short linear crossfade between chunks. Without
   numpy: a short silence gap between chunks (pure stdlib).
7. **Save** ``courses/<slug>/narration/<lesson_id>.wav`` and
   ``<lesson_id>.timing.json``: real per-section start/end seconds measured from
   the decoded audio (to resync the video later), plus the script fingerprint
   used to reuse narration on resumed runs.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import inspect
import json
import logging
import re
import sys
from array import array
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from ddi_ai.agents.scriptwriter import LessonScriptDocument
from ddi_ai.cache.reuse import pace_fingerprint, pace_inputs, paced_narration_fingerprint
from ddi_ai.models.base import utc_now
from ddi_ai.models.voice import ConsentRecord, VoiceProfile
from ddi_ai.storage.files import FileStorage
from ddi_ai.voice_engine.errors import ConsentRequiredError, MissingDependencyError, VoiceEngineError
from ddi_ai.voice_engine.providers.base import (
    AudioResult,
    StockVoice,
    SynthesisOptions,
    VoiceProvider,
    require_consent,
)
from ddi_ai.voice_engine.providers.fake import FAKE_STOCK_VOICE_ID
from ddi_ai.voice_engine.pronunciation import PronunciationDictionary
from ddi_ai.voice_engine.wav import pcm16_from_bytes, read_wav_mono, write_wav_mono

logger = logging.getLogger(__name__)

NARRATION_DIR = "narration"
TIMING_SCHEMA_VERSION = 1
DEFAULT_MAX_CHUNK_CHARS = 800
DEFAULT_CONCURRENCY = 3
DEFAULT_CROSSFADE_MS = 40
DEFAULT_GAP_MS = 120
DEFAULT_PCM_RATE = 24_000

# Sentence end: terminal punctuation, optional closing quotes/brackets, then whitespace or end.
_SENTENCE_END = re.compile(r"[.!?\u2026]+[\"'\u201d\u2019)\]]*(?=\s|$)")
_CLAUSE_END = re.compile(r"(?<=[,;:\u2014])\s+")


class VoiceProducerError(VoiceEngineError):
    """Narration could not be produced (no usable profile, undecodable audio, ...)."""


# A cloned voice (profile + consent) or a premade stock voice (no consent needed).
NarrationVoice = VoiceProfile | StockVoice


def voice_identity(voice: NarrationVoice) -> str:
    """Voice part of the narration fingerprint (profile id, or ``stock:<provider>:<voice id>``)."""
    if isinstance(voice, StockVoice):
        return voice.fingerprint_id
    return str(voice.id)


def voice_descriptor(voice: NarrationVoice) -> dict[str, Any]:
    """JSON description of the narrator (run state, timing files, package credits)."""
    if isinstance(voice, StockVoice):
        return dict(voice.describe())
    return {
        "kind": "profile",
        "voice_profile_id": str(voice.id),
        "name": voice.name,
        "version": voice.version,
        "synthetic": True,
    }


def resolve_stock_voice(config: Any, provider: VoiceProvider) -> StockVoice:
    """The configured stock voice for ``provider`` (``voice.stock_voice``).

    The offline fake provider always uses its built-in stock voice. Real
    providers need ``voice.stock_voice.voice_id``: no voice id is guessed.
    """
    sv = config.voice.stock_voice
    if provider.name == "fake":
        return StockVoice(provider="fake", voice_id=FAKE_STOCK_VOICE_ID, label="Fake stock voice (offline)")
    if sv.provider != provider.name:
        raise VoiceProducerError(
            f"voice.stock_voice.provider is {sv.provider!r} but the narration provider is {provider.name!r}"
        )
    if provider.name == "piper" and not sv.voice_id.strip():
        return StockVoice(provider="piper", voice_id=config.voice.piper.voice, label=sv.label)
    if not sv.voice_id.strip():
        raise VoiceProducerError(
            f"voice.stock_voice.voice_id is empty; set it to a premade {sv.provider} voice id "
            "(see docs/VOICE_ENROLLMENT.md)"
        )
    model_id = sv.model_id
    if model_id is None and sv.provider == "elevenlabs":
        model_id = config.voice.elevenlabs.model
    return StockVoice(provider=sv.provider, voice_id=sv.voice_id.strip(), label=sv.label, model_id=model_id)


# ================================================================ chunking


def split_sentences(text: str) -> list[str]:
    """Sentences of ``text`` (split after ``. ! ? …`` followed by whitespace)."""
    text = " ".join(text.split())
    sentences: list[str] = []
    start = 0
    for match in _SENTENCE_END.finditer(text):
        piece = text[start : match.end()].strip()
        if piece:
            sentences.append(piece)
        start = match.end()
    tail = text[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences


def _split_long(sentence: str, max_chars: int) -> list[str]:
    """A sentence over ``max_chars``: pack clauses, then hard-wrap at whitespace."""
    parts: list[str] = []
    for clause in (c for c in _CLAUSE_END.split(sentence) if c):
        if len(clause) <= max_chars:
            parts.append(clause)
            continue
        line = ""
        for word in clause.split(" "):
            while len(word) > max_chars:  # a single "word" longer than the limit
                if line:
                    parts.append(line)
                    line = ""
                parts.append(word[:max_chars])
                word = word[max_chars:]
            if not word:
                continue
            candidate = f"{line} {word}" if line else word
            if len(candidate) > max_chars:
                parts.append(line)
                line = word
            else:
                line = candidate
        if line:
            parts.append(line)
    return _pack(parts, max_chars)


def _pack(pieces: Sequence[str], max_chars: int) -> list[str]:
    chunks: list[str] = []
    current = ""
    for piece in pieces:
        candidate = f"{current} {piece}" if current else piece
        if current and len(candidate) > max_chars:
            chunks.append(current)
            current = piece
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def chunk_text(text: str, max_chars: int = DEFAULT_MAX_CHUNK_CHARS) -> list[str]:
    """Split ``text`` into chunks of at most ``max_chars``, at sentence boundaries where possible."""
    if max_chars < 20:
        raise ValueError("max_chars must be at least 20")
    pieces: list[str] = []
    for sentence in split_sentences(text):
        pieces.extend([sentence] if len(sentence) <= max_chars else _split_long(sentence, max_chars))
    return _pack(pieces, max_chars)


@dataclass(frozen=True)
class NarrationChunk:
    index: int  # global, in playback order
    section_index: int
    section_id: str
    text: str  # spoken text (pronunciation applied)


def chunk_script(
    document: LessonScriptDocument,
    *,
    max_chars: int = DEFAULT_MAX_CHUNK_CHARS,
    dictionary: PronunciationDictionary | None = None,
) -> list[NarrationChunk]:
    """One or more chunks per shot section (sections without narration get none)."""
    chunks: list[NarrationChunk] = []
    for s_index, section in enumerate(document.sections):
        spoken = dictionary.apply(section.narration) if dictionary is not None else section.narration
        for text in chunk_text(spoken, max_chars):
            chunks.append(NarrationChunk(len(chunks), s_index, section.id, text))
    return chunks


# ================================================================ decoding


def has_numpy() -> bool:
    return importlib.util.find_spec("numpy") is not None


def can_decode_compressed() -> bool:
    """MP3/Opus decoding needs numpy + soundfile (requirements-voice.txt)."""
    return has_numpy() and importlib.util.find_spec("soundfile") is not None


def _float_to_pcm16(samples: Any) -> array:
    import numpy as np

    pcm = (np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0) * 32767.0).astype("<i2")
    out = array("h")
    out.frombytes(pcm.tobytes())
    if sys.byteorder == "big":
        out.byteswap()
    return out


def decode_result(result: AudioResult) -> tuple[array, int]:
    """Decode provider audio to mono 16-bit samples and their sample rate."""
    if result.format == "wav":
        return read_wav_mono(result.audio)
    if result.format == "pcm":
        return pcm16_from_bytes(result.audio), result.sample_rate
    try:
        from ddi_ai.voice_engine.preprocessing import decode_audio

        buffer = decode_audio(result.audio)
    except MissingDependencyError as exc:
        raise VoiceProducerError(
            f"provider returned {result.format!r} audio, which needs the optional audio dependencies "
            "(pip install -r requirements-voice.txt) or set voice.narration.output_format to pcm_24000"
        ) from exc
    return _float_to_pcm16(buffer.samples), buffer.sample_rate


def resample_linear(samples: array, rate: int, target: int) -> array:
    """Pure-Python linear resampling (only used when chunks come back at different rates)."""
    if rate == target or not samples:
        return array("h", samples)
    n_out = max(1, round(len(samples) * target / rate))
    step = (len(samples) - 1) / max(1, n_out - 1)
    out = array("h", bytes(2 * n_out))
    last = len(samples) - 1
    for i in range(n_out):
        pos = i * step
        j = int(pos)
        frac = pos - j
        a = samples[j]
        b = samples[min(j + 1, last)]
        out[i] = int(round(a + (b - a) * frac))
    return out


# ================================================================ stitching


@dataclass(frozen=True)
class StitchResult:
    samples: array
    sample_rate: int
    spans: list[tuple[int, int]]  # per input chunk: (start, end) sample in the output
    method: str  # "crossfade" | "gap" | "single"


def stitch(
    chunks: Sequence[array],
    sample_rate: int,
    *,
    crossfade_ms: int = DEFAULT_CROSSFADE_MS,
    gap_ms: int = DEFAULT_GAP_MS,
    crossfade: bool | None = None,
) -> StitchResult:
    """Join chunks: linear crossfade (numpy) or silence gaps (stdlib).

    Span boundaries at a crossfade sit in the middle of the overlap, so spans
    are contiguous; with gaps the silence belongs to no chunk.
    """
    if not chunks:
        return StitchResult(array("h"), sample_rate, [], "single")
    if len(chunks) == 1:
        return StitchResult(array("h", chunks[0]), sample_rate, [(0, len(chunks[0]))], "single")
    use_crossfade = (has_numpy() if crossfade is None else crossfade) and crossfade_ms > 0
    if use_crossfade:
        return _stitch_crossfade(chunks, sample_rate, crossfade_ms)
    return _stitch_gap(chunks, sample_rate, gap_ms)


def _stitch_gap(chunks: Sequence[array], sample_rate: int, gap_ms: int) -> StitchResult:
    gap = array("h", bytes(2 * (sample_rate * gap_ms // 1000)))
    out = array("h")
    spans: list[tuple[int, int]] = []
    for i, chunk in enumerate(chunks):
        if i:
            out.extend(gap)
        start = len(out)
        out.extend(chunk)
        spans.append((start, len(out)))
    return StitchResult(out, sample_rate, spans, "gap")


def _stitch_crossfade(chunks: Sequence[array], sample_rate: int, crossfade_ms: int) -> StitchResult:
    import numpy as np

    want = sample_rate * crossfade_ms // 1000
    out = np.asarray(chunks[0], dtype=np.float32)
    raw: list[list[int]] = [[0, len(out)]]
    for chunk in chunks[1:]:
        b = np.asarray(chunk, dtype=np.float32)
        n = min(want, len(out) // 2, len(b) // 2)
        start = len(out) - n
        if n > 0:
            ramp = np.linspace(0.0, 1.0, n, dtype=np.float32)
            out[-n:] = out[-n:] * (1.0 - ramp) + b[:n] * ramp
            out = np.concatenate([out, b[n:]])
            # Boundary in the middle of the overlap keeps spans contiguous.
            mid = start + n // 2
            raw[-1][1] = mid
            raw.append([mid, len(out)])
        else:
            out = np.concatenate([out, b])
            raw.append([start, len(out)])
    pcm = np.clip(np.rint(out), -32768, 32767).astype("<i2")
    samples = array("h")
    samples.frombytes(pcm.tobytes())
    if sys.byteorder == "big":
        samples.byteswap()
    return StitchResult(samples, sample_rate, [(a, b) for a, b in raw], "crossfade")


# ================================================================ producer


def narration_keys(course_slug: str, lesson_id: str) -> tuple[str, str]:
    """``(wav key, timing json key)`` for a lesson's narration."""
    prefix = f"courses/{course_slug}/{NARRATION_DIR}"
    return f"{prefix}/{lesson_id}.wav", f"{prefix}/{lesson_id}.timing.json"


def narration_fingerprint(
    document: LessonScriptDocument | dict[str, Any],
    *,
    profile_id: str,
    provider: str,
    dictionary: PronunciationDictionary,
    max_chunk_chars: int,
) -> str:
    """Changes when the narration text, voice, provider, pronunciations or chunking change."""
    doc = document.to_dict() if isinstance(document, LessonScriptDocument) else document
    payload = {
        "lesson_fingerprint": doc.get("lesson_fingerprint") or "",
        "sections": [[s.get("id"), s.get("narration")] for s in doc.get("sections") or []],
        "profile_id": profile_id,
        "provider": provider,
        "pronunciation": dictionary.to_dict(),
        "max_chunk_chars": max_chunk_chars,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class NarrationResult:
    course_slug: str
    lesson_id: str
    wav_key: str
    timing_key: str
    duration_seconds: float
    sample_rate: int
    chunk_count: int
    characters: int
    fingerprint: str
    timing: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


def check_voice_ready(
    profile: VoiceProfile, consent: ConsentRecord | None, course_slug: str
) -> ConsentRecord:
    """Raise unless ``profile`` may narrate ``course_slug`` right now. Returns the consent used."""
    consent = consent or profile.consent
    require_consent(consent, course=course_slug, use="narration")
    assert consent is not None
    if profile.id is not None and consent.voice_profile_id is not None and consent.voice_profile_id != profile.id:
        raise ConsentRequiredError("consent record belongs to a different voice profile")
    if profile.status != "active":
        raise ConsentRequiredError(f"voice profile {profile.id} is {profile.status}, not active")
    if not profile.provider_voice_id:
        raise VoiceProducerError(f"voice profile {profile.id} has no provider voice id (not cloned)")
    return consent


def _config_pace(config: Any) -> Any | None:
    """``resolve_pace(config)`` when ``config`` has a real ``pacing`` section, else None."""
    from ddi_ai.config.schema import PacingSection
    from ddi_ai.pacing.profile import resolve_pace

    if not isinstance(getattr(config, "pacing", None), PacingSection):
        return None
    return resolve_pace(config)


class VoiceProducer:
    """Synthesize, stitch and save lesson narration."""

    def __init__(
        self,
        provider: VoiceProvider,
        storage: FileStorage,
        *,
        max_chunk_chars: int = DEFAULT_MAX_CHUNK_CHARS,
        concurrency: int = DEFAULT_CONCURRENCY,
        crossfade_ms: int = DEFAULT_CROSSFADE_MS,
        gap_ms: int = DEFAULT_GAP_MS,
        output_format: str | None = None,
        crossfade: bool | None = None,
        language: str | None = None,
        pace: Any | None = None,
        paced_assembly: bool = False,
    ) -> None:
        """``paced_assembly`` (with a ``pace``): synthesise sentence by sentence through
        :func:`ddi_ai.voice_engine.narration.assemble_narration` (exact paced pauses, word
        timings) and store its ``NarrationTimeline`` in the timing file, for the visual
        timeline (task 18.17). Off: the chunked narration below, unchanged."""
        if concurrency < 1:
            raise ValueError("concurrency must be at least 1")
        self.provider = provider
        self.storage = storage
        self.max_chunk_chars = max_chunk_chars
        self.concurrency = concurrency
        self.crossfade_ms = crossfade_ms
        self.gap_ms = gap_ms
        self.output_format = output_format
        self.crossfade = crossfade
        self.language = language
        # ResolvedPace (Req 1.7): its fingerprint for this engine is part of the narration
        # fingerprint. None keeps the pre-pacing fingerprint.
        self.pace = pace
        self.paced_assembly = bool(paced_assembly) and pace is not None
        self._verified_stock: set[str] = set()

    @classmethod
    def from_config(cls, config: Any, provider: VoiceProvider, storage: FileStorage, **overrides: Any) -> VoiceProducer:
        n = config.voice.narration
        values: dict[str, Any] = {
            "max_chunk_chars": n.max_chunk_chars,
            "concurrency": n.concurrency,
            "crossfade_ms": n.crossfade_ms,
            "gap_ms": n.gap_ms,
            "output_format": n.output_format,
            "pace": _config_pace(config),
            # Visual-rich lectures need sentence / word timings (Req 29.4, 29.7).
            "paced_assembly": bool(getattr(getattr(config, "visuals", None), "enabled", False)),
        }
        values.update(overrides)
        return cls(provider, storage, **values)

    def requested_format(self) -> str | None:
        """Provider output format to ask for (None = provider default)."""
        if self.output_format:
            return self.output_format
        if self.provider.name == "fake" or can_decode_compressed():
            return None
        return f"pcm_{DEFAULT_PCM_RATE}"

    def dictionary(self, course_slug: str) -> PronunciationDictionary:
        return PronunciationDictionary.for_course(self.storage, course_slug)

    def fingerprint(self, document: LessonScriptDocument, voice: NarrationVoice) -> str:
        return self._fingerprint(document, voice, self.dictionary(document.course_slug))

    def _fingerprint(
        self, document: LessonScriptDocument, voice: NarrationVoice, dictionary: PronunciationDictionary
    ) -> str:
        """Text / voice / provider / pronunciation / chunking, plus the engine's pacing inputs (Req 1.7)."""
        base = narration_fingerprint(
            document,
            profile_id=voice_identity(voice),
            provider=self.provider.name,
            dictionary=dictionary,
            max_chunk_chars=self.max_chunk_chars,
        )
        return paced_narration_fingerprint(base, self.pace, self.provider.name)

    async def verify_stock(self, voice: StockVoice) -> None:
        """Confirm with the provider that ``voice`` is premade (once per voice id)."""
        if voice.voice_id in self._verified_stock:
            return
        await self.provider.verify_stock_voice(voice)
        self._verified_stock.add(voice.voice_id)

    async def produce(
        self,
        document: LessonScriptDocument,
        profile: NarrationVoice,
        consent: ConsentRecord | None = None,
        *,
        credit_check: Callable[[int], Any] | None = None,
    ) -> NarrationResult:
        """Narrate ``document`` in a voice profile (consent checked) or a verified stock voice.

        ``credit_check`` (bugfix 2.19) is called once with the characters to synthesise,
        after the consent check and before any synthesis request; it raises to refuse
        (ElevenLabs credit cap), so nothing is sent and no file is written.
        """
        slug, lesson_id = document.course_slug, document.lesson_id
        stock = profile if isinstance(profile, StockVoice) else None
        if stock is not None:
            # Premade voice: no consent record, but the provider must confirm it is not a clone.
            await self.verify_stock(stock)
            voice_id = stock.voice_id
        else:
            # Consent before anything else: no text leaves the process without it.
            consent = check_voice_ready(profile, consent, slug)
            voice_id = str(profile.provider_voice_id)
        if not document.sections:
            raise VoiceProducerError(f"script {slug}/{lesson_id} has no sections to narrate")

        dictionary = self.dictionary(slug)
        chunks = chunk_script(document, max_chars=self.max_chunk_chars, dictionary=dictionary)
        warnings: list[str] = []
        options = SynthesisOptions(
            course=slug,
            use="narration",
            output_format=self.requested_format(),
            language=self.language,
            model_id=stock.model_id if stock is not None else None,
        )
        if self.paced_assembly:
            return await self._produce_paced(
                document, profile, consent, stock, voice_id, options, dictionary, credit_check=credit_check
            )
        if credit_check is not None:
            outcome = credit_check(sum(len(c.text) for c in chunks))
            if inspect.isawaitable(outcome):
                await outcome
        semaphore = asyncio.Semaphore(self.concurrency)

        async def one(chunk: NarrationChunk) -> tuple[array, int]:
            async with semaphore:
                if stock is not None:
                    result = await self.provider.synthesize_stock(chunk.text, stock, options)
                else:
                    result = await self.provider.synthesize(chunk.text, voice_id, options, consent=consent)
            return decode_result(result)

        decoded = list(await asyncio.gather(*(one(c) for c in chunks)))
        rate = decoded[0][1] if decoded else DEFAULT_PCM_RATE
        audio: list[array] = []
        for chunk, (samples, chunk_rate) in zip(chunks, decoded):
            if chunk_rate != rate:
                warnings.append(f"chunk {chunk.index} came back at {chunk_rate} Hz; resampled to {rate} Hz")
                samples = resample_linear(samples, chunk_rate, rate)
            audio.append(samples)

        # Sections without narration keep their planned length as silence, so the video still lines up.
        pieces: list[array] = []
        piece_section: list[int] = []
        piece_chunk: list[int | None] = []
        by_section: dict[int, list[int]] = {}
        for c in chunks:
            by_section.setdefault(c.section_index, []).append(c.index)
        for s_index, section in enumerate(document.sections):
            if s_index in by_section:
                for ci in by_section[s_index]:
                    pieces.append(audio[ci])
                    piece_section.append(s_index)
                    piece_chunk.append(ci)
            else:
                seconds = max(0.0, section.end_seconds - section.start_seconds)
                pieces.append(array("h", bytes(2 * round(seconds * rate))))
                piece_section.append(s_index)
                piece_chunk.append(None)
                warnings.append(f"section {section.id} has no narration; {seconds:.1f}s of silence inserted")

        stitched = stitch(pieces, rate, crossfade_ms=self.crossfade_ms, gap_ms=self.gap_ms, crossfade=self.crossfade)
        timing = self._timing(document, profile, stitched, piece_section, piece_chunk, chunks, dictionary)
        wav_key, timing_key = narration_keys(slug, lesson_id)
        self.storage.save(wav_key, write_wav_mono(stitched.samples, rate))
        timing["warnings"] = list(warnings)
        self.storage.save(timing_key, (json.dumps(timing, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        logger.info("narration %s/%s: %d chunks, %.1fs (%s)", slug, lesson_id, len(chunks), timing["duration_seconds"], stitched.method)
        return NarrationResult(
            course_slug=slug,
            lesson_id=lesson_id,
            wav_key=wav_key,
            timing_key=timing_key,
            duration_seconds=timing["duration_seconds"],
            sample_rate=rate,
            chunk_count=len(chunks),
            characters=sum(len(c.text) for c in chunks),
            fingerprint=timing["script_fingerprint"],
            timing=timing,
            warnings=warnings,
        )

    async def _produce_paced(
        self,
        document: LessonScriptDocument,
        profile: NarrationVoice,
        consent: ConsentRecord | None,
        stock: StockVoice | None,
        voice_id: str,
        options: SynthesisOptions,
        dictionary: PronunciationDictionary,
        *,
        credit_check: Callable[[int], Any] | None = None,
    ) -> NarrationResult:
        """Sentence-by-sentence paced narration (Req 1.3-1.5, 2.2, 29.7) with the classic timing file.

        The timing file keeps the chunked layout (``sections`` with audio spans, one
        ``chunks`` row per sentence), so the Video Producer, reuse and selective
        re-synthesis (``cache.reuse.narrated_sections``) read it as before, and adds
        ``narration_timeline`` (:meth:`NarrationTimeline.to_dict`).
        """
        from ddi_ai.visuals.beats import narrated_sentences
        from ddi_ai.voice_engine.narration import assemble_narration

        slug, lesson_id = document.course_slug, document.lesson_id

        async def synth(text: str, opts: SynthesisOptions) -> AudioResult:
            if stock is not None:
                return await self.provider.synthesize_stock(text, stock, opts)
            return await self.provider.synthesize(text, voice_id, opts, consent=consent)

        audio = await assemble_narration(
            document, synth, self.pace, engine=self.provider.name, options=options,
            transform=dictionary.apply, concurrency=self.concurrency, credit_check=credit_check,
        )  # fmt: skip
        tl = audio.timeline
        rate = audio.sample_rate

        def sec(n: int) -> float:
            return round(n / rate, 3)

        engine = self.provider.name
        pace_fp = pace_fingerprint(self.pace, engine)
        warnings: list[str] = []
        by_section = {s.section_id: s for s in tl.sections}
        sections: list[dict[str, Any]] = []
        for section in document.sections:
            st = by_section.get(section.id)
            start, end = (st.start_sample, st.end_sample) if st is not None else (0, 0)
            if st is None or st.words == 0:
                warnings.append(f"section {section.id} has no narration")
            sections.append({
                "id": section.id, "section": section.section, "shot": section.shot,
                "planned_start_seconds": section.start_seconds, "planned_end_seconds": section.end_seconds,
                "start_seconds": sec(start), "end_seconds": sec(end), "duration_seconds": sec(end - start),
                "chunks": sum(1 for s in tl.sentences if s.section_id == section.id),
                "silent": st is None or st.words == 0,
                "pace_fingerprint": pace_fp,
            })  # fmt: skip
        spoken = {s.index: dictionary.apply(s.text) for s in narrated_sentences(document)}
        chunk_rows = [
            {"index": i, "section_id": s.section_id, "characters": len(spoken.get(s.index, s.text)),
             "start_seconds": sec(s.start_sample), "end_seconds": sec(s.end_sample)}
            for i, s in enumerate(tl.sentences)
        ]  # fmt: skip
        timing: dict[str, Any] = {
            "schema_version": TIMING_SCHEMA_VERSION,
            "course_slug": slug,
            "lesson_id": lesson_id,
            "voice_profile_id": None if isinstance(profile, StockVoice) else str(profile.id),
            "voice": voice_descriptor(profile),
            "provider": engine,
            "sample_rate": rate,
            "duration_seconds": sec(tl.total_samples),
            "planned_seconds": document.estimated_seconds,
            "join": "paced",
            "crossfade_ms": 0,
            "gap_ms": 0,
            "script_fingerprint": self._fingerprint(document, profile, dictionary),
            "pace": pace_inputs(self.pace, engine),
            "pace_fingerprint": pace_fp,
            "lesson_fingerprint": document.lesson_fingerprint,
            "sections": sections,
            "chunks": chunk_rows,
            "narration_timeline": tl.to_dict(),
            "generated_at": utc_now().isoformat(),
            "warnings": warnings,
        }
        wav_key, timing_key = narration_keys(slug, lesson_id)
        self.storage.save(wav_key, audio.wav_bytes())
        self.storage.save(timing_key, (json.dumps(timing, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        logger.info("narration %s/%s: %d sentences, %.1fs (paced)", slug, lesson_id, len(tl.sentences), tl.duration_s)
        return NarrationResult(
            course_slug=slug,
            lesson_id=lesson_id,
            wav_key=wav_key,
            timing_key=timing_key,
            duration_seconds=timing["duration_seconds"],
            sample_rate=rate,
            chunk_count=len(tl.sentences),
            characters=sum(len(t) for t in spoken.values()),
            fingerprint=timing["script_fingerprint"],
            timing=timing,
            warnings=warnings,
        )

    def _timing(
        self,
        document: LessonScriptDocument,
        profile: NarrationVoice,
        stitched: StitchResult,
        piece_section: list[int],
        piece_chunk: list[int | None],
        chunks: list[NarrationChunk],
        dictionary: PronunciationDictionary,
    ) -> dict[str, Any]:
        rate = stitched.sample_rate

        def sec(n: int) -> float:
            return round(n / rate, 3)

        engine = self.provider.name
        pace_fp = pace_fingerprint(self.pace, engine)
        sections: list[dict[str, Any]] = []
        for s_index, section in enumerate(document.sections):
            spans = [stitched.spans[i] for i, s in enumerate(piece_section) if s == s_index]
            start, end = spans[0][0], spans[-1][1]
            sections.append(
                {
                    "id": section.id,
                    "section": section.section,
                    "shot": section.shot,
                    "planned_start_seconds": section.start_seconds,
                    "planned_end_seconds": section.end_seconds,
                    "start_seconds": sec(start),
                    "end_seconds": sec(end),
                    "duration_seconds": sec(end - start),
                    "chunks": sum(1 for i, s in enumerate(piece_section) if s == s_index and piece_chunk[i] is not None),
                    "silent": all(piece_chunk[i] is None for i, s in enumerate(piece_section) if s == s_index),
                    # Pacing inputs this section was synthesised with (selective re-synthesis, Req 1.7).
                    "pace_fingerprint": pace_fp,
                }
            )
        chunk_rows = []
        for i, ci in enumerate(piece_chunk):
            if ci is None:
                continue
            a, b = stitched.spans[i]
            chunk_rows.append(
                {
                    "index": ci,
                    "section_id": chunks[ci].section_id,
                    "characters": len(chunks[ci].text),
                    "start_seconds": sec(a),
                    "end_seconds": sec(b),
                }
            )
        return {
            "schema_version": TIMING_SCHEMA_VERSION,
            "course_slug": document.course_slug,
            "lesson_id": document.lesson_id,
            "voice_profile_id": None if isinstance(profile, StockVoice) else str(profile.id),
            "voice": voice_descriptor(profile),
            "provider": self.provider.name,
            "sample_rate": rate,
            "duration_seconds": sec(len(stitched.samples)),
            "planned_seconds": document.estimated_seconds,
            "join": stitched.method,
            "crossfade_ms": self.crossfade_ms if stitched.method == "crossfade" else 0,
            "gap_ms": self.gap_ms if stitched.method == "gap" else 0,
            "script_fingerprint": self._fingerprint(document, profile, dictionary),
            "pace": pace_inputs(self.pace, engine),
            "pace_fingerprint": pace_fp,
            "lesson_fingerprint": document.lesson_fingerprint,
            "sections": sections,
            "chunks": chunk_rows,
            "generated_at": utc_now().isoformat(),
        }


def narration_is_current(storage: FileStorage, course_slug: str, lesson_id: str, fingerprint: str) -> bool:
    """A saved narration exists whose timing file has ``fingerprint``."""
    wav_key, timing_key = narration_keys(course_slug, lesson_id)
    if not (storage.exists(wav_key) and storage.exists(timing_key)):
        return False
    try:
        doc = json.loads(storage.read_bytes(timing_key))
    except ValueError:
        return False
    return isinstance(doc, dict) and doc.get("script_fingerprint") == fingerprint


NARRATOR_KEY = "narrator.json"


def narrator_key(course_slug: str) -> str:
    """``courses/<slug>/narration/narrator.json``: who narrated the course (AI disclosure, credits)."""
    return f"courses/{course_slug}/{NARRATION_DIR}/{NARRATOR_KEY}"


def write_narrator(storage: FileStorage, course_slug: str, voice: NarrationVoice) -> str:
    doc = {"schema_version": 1, **voice_descriptor(voice), "updated_at": utc_now().isoformat()}
    if isinstance(voice, StockVoice) and voice.provider == "piper":
        from ddi_ai.voice_engine.providers.piper import PiperVoiceProvider

        doc["licence"] = PiperVoiceProvider.LICENCE_NOTE
    return storage.save(narrator_key(course_slug), (json.dumps(doc, indent=2) + "\n").encode("utf-8"))


def read_narrator(storage: FileStorage, course_slug: str) -> dict[str, Any] | None:
    key = narrator_key(course_slug)
    if not storage.exists(key):
        return None
    try:
        doc = json.loads(storage.read_bytes(key))
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


__all__ = [
    "NARRATOR_KEY",
    "NarrationChunk",
    "NarrationResult",
    "NarrationVoice",
    "narrator_key",
    "read_narrator",
    "resolve_stock_voice",
    "voice_descriptor",
    "voice_identity",
    "write_narrator",
    "StitchResult",
    "VoiceProducer",
    "VoiceProducerError",
    "check_voice_ready",
    "chunk_script",
    "chunk_text",
    "decode_result",
    "narration_fingerprint",
    "narration_is_current",
    "narration_keys",
    "resample_linear",
    "split_sentences",
    "stitch",
]
