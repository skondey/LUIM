"""Pluggable voice provider interface (Req 9.1) with consent enforcement (Req 11.1).

Every adapter subclasses :class:`VoiceProvider` and implements the protected
hooks ``_clone_voice``, ``_synthesize``, ``_synthesize_streaming`` and
``_delete_voice``. The public methods are template methods: they check the
consent record *first* and only then call the hook, so no adapter can skip
the check.

Consent rules (checked by :func:`require_consent`):

* a :class:`~ddi_ai.models.voice.ConsentRecord` must be passed,
* it must be valid now: signed, verified (live verification passed or the speaker's
  own self-attestation, :attr:`ConsentRecord.verified`), not expired, not revoked,
* for synthesis, its scope must cover ``options.use`` (and ``options.course`` when set).

``delete_voice`` needs no consent: revoking and purging must always work (Req 11.14).

Stock voices (:class:`StockVoice`, the provider's premade voices) are not anyone's
cloned likeness: :meth:`VoiceProvider.synthesize_stock` needs no consent record,
but :meth:`VoiceProvider.verify_stock_voice` must first confirm with the provider
that the id is a premade voice (a cloned id is refused).
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import ClassVar

from ddi_ai.models.base import utc_now
from ddi_ai.models.voice import ConsentRecord, ConsentUse
from ddi_ai.voice_engine.errors import ConsentRequiredError, MissingDependencyError, VoiceProviderRequestError

logger = logging.getLogger(__name__)

AUDIO_MIME_TYPES: dict[str, str] = {
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "pcm": "audio/L16",
    "ulaw": "audio/basic",
    "opus": "audio/ogg",
    "flac": "audio/flac",
    "ogg": "audio/ogg",
}


# ----------------------------------------------------------------- data types


@dataclass(frozen=True)
class AudioSample:
    """One enrollment recording sent to a provider for cloning."""

    data: bytes
    filename: str = "sample.wav"
    content_type: str = "audio/wav"

    def __post_init__(self) -> None:
        if not self.data:
            raise ValueError(f"audio sample {self.filename!r} is empty")

    @classmethod
    def from_path(cls, path: str | Path) -> AudioSample:
        p = Path(path)
        content_type = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        return cls(data=p.read_bytes(), filename=p.name, content_type=content_type)


SampleInput = AudioSample | bytes | str | Path


def to_samples(samples: Sequence[SampleInput]) -> list[AudioSample]:
    """Normalize mixed inputs (AudioSample, raw WAV bytes, file paths) to AudioSample."""
    if isinstance(samples, (bytes, str, Path, AudioSample)):
        samples = [samples]
    out: list[AudioSample] = []
    for i, s in enumerate(samples, start=1):
        if isinstance(s, AudioSample):
            out.append(s)
        elif isinstance(s, (bytes, bytearray, memoryview)):
            out.append(AudioSample(data=bytes(s), filename=f"sample-{i}.wav"))
        elif isinstance(s, (str, Path)):
            out.append(AudioSample.from_path(s))
        else:
            raise TypeError(f"unsupported audio sample type: {type(s).__name__}")
    if not out:
        raise ValueError("at least one audio sample is required to clone a voice")
    return out


@dataclass(frozen=True)
class WordTiming:
    """One spoken word inside a clip: seconds from the start of that clip (Req 29.7)."""

    text: str
    start: float
    end: float


@dataclass(frozen=True)
class AudioResult:
    """Synthesized audio.

    ``duration_seconds`` is exact for WAV/PCM and an estimate from the bitrate
    for compressed formats (MP3/Opus); ``None`` when it cannot be estimated.
    ``word_timings`` is set only by providers that return alignment
    (ElevenLabs ``/with-timestamps``); ``None`` means "no word timings".
    """

    audio: bytes
    format: str  # wav | mp3 | pcm | ulaw | opus
    sample_rate: int
    duration_seconds: float | None
    word_timings: tuple[WordTiming, ...] | None = None

    @property
    def mime_type(self) -> str:
        return AUDIO_MIME_TYPES.get(self.format, "application/octet-stream")


@dataclass(frozen=True)
class SynthesisOptions:
    """Provider-neutral synthesis settings. ``None`` means "provider default".

    ``course`` and ``use`` are checked against the consent scope (Req 11.5).
    """

    model_id: str | None = None
    output_format: str | None = None  # provider-specific, e.g. "mp3_44100_128"
    stability: float | None = None
    similarity_boost: float | None = None
    style: float | None = None
    speed: float | None = None
    use_speaker_boost: bool | None = None
    language: str | None = None
    seed: int | None = None
    course: str | None = None
    use: ConsentUse = "narration"
    # Pacing (Req 1.3, 1.4). Piper only: per-call length_scale / sentence_silence.
    length_scale: float | None = None
    sentence_silence: float | None = None
    # ElevenLabs only: call ``/with-timestamps`` and return word timings (Req 29.7).
    with_timestamps: bool = False

    def __post_init__(self) -> None:
        for name in ("stability", "similarity_boost", "style"):
            value = getattr(self, name)
            if value is not None and not 0.0 <= value <= 1.0:
                raise ValueError(f"{name} must be between 0 and 1, got {value}")
        if self.speed is not None and not 0.0 < self.speed <= 4.0:
            raise ValueError(f"speed must be in (0, 4], got {self.speed}")
        if self.length_scale is not None and not self.length_scale > 0:
            raise ValueError(f"length_scale must be positive, got {self.length_scale}")
        if self.sentence_silence is not None and not self.sentence_silence >= 0:
            raise ValueError(f"sentence_silence must not be negative, got {self.sentence_silence}")


STOCK_VOICE_CATEGORIES: frozenset[str] = frozenset({"premade"})


@dataclass(frozen=True)
class StockVoice:
    """A provider's premade (non-cloned) synthetic voice.

    Not anyone's cloned likeness, so synthesis needs no consent record. The
    provider must confirm the voice really is premade
    (:meth:`VoiceProvider.verify_stock_voice`) before it is used: a cloned
    voice id passed as a "stock" voice is refused.
    """

    provider: str
    voice_id: str
    label: str | None = None
    model_id: str | None = None
    is_stock: bool = True

    def __post_init__(self) -> None:
        if not self.provider or not self.provider.strip():
            raise ValueError("stock voice provider must not be empty")
        if not self.voice_id or not self.voice_id.strip():
            raise ValueError("stock voice id must not be empty")
        if self.is_stock is not True:
            raise ValueError("StockVoice must have is_stock=True")

    @property
    def display_name(self) -> str:
        return self.label or self.voice_id

    @property
    def fingerprint_id(self) -> str:
        """Identity used in narration fingerprints (switching voices re-renders)."""
        return f"stock:{self.provider}:{self.voice_id}"

    def describe(self) -> dict[str, object]:
        return {
            "kind": "stock",
            "provider": self.provider,
            "voice_id": self.voice_id,
            "label": self.display_name,
            "synthetic": True,
        }


# -------------------------------------------------------------------- consent


def require_consent(
    consent: ConsentRecord | None,
    *,
    at: datetime | None = None,
    course: str | None = None,
    use: ConsentUse | None = None,
) -> ConsentRecord:
    """Return ``consent`` if it is in force at ``at`` and covers ``course``/``use``.

    Raises:
        ConsentRequiredError: with the specific reason (never silently passes).
    """
    if consent is None:
        raise ConsentRequiredError("no consent record supplied; voice cloning and synthesis require signed consent")
    if not isinstance(consent, ConsentRecord):
        raise TypeError(f"consent must be a ConsentRecord, got {type(consent).__name__}")
    at = at or utc_now()
    if consent.revoked_at is not None and at >= consent.revoked_at:
        raise ConsentRequiredError("consent has been revoked")
    if consent.expires_at is not None and at >= consent.expires_at:
        raise ConsentRequiredError("consent has expired")
    if at < consent.signed_at:
        raise ConsentRequiredError("consent is not yet in force (signed_at is in the future)")
    if not consent.verified:
        raise ConsentRequiredError("consent requires passed live verification or the speaker's own attestation")
    if not consent.is_valid(at):  # defensive: keep in lockstep with the model's own rule
        raise ConsentRequiredError("consent is not valid")
    if use is not None:
        if use not in consent.scope.uses:
            raise ConsentRequiredError(f"consent does not cover use {use!r}")
        if course is not None and not consent.scope.permits(course, use):
            raise ConsentRequiredError(f"consent does not cover course {course!r}")
    return consent


# ------------------------------------------------------------------- provider


class VoiceProvider(ABC):
    """Abstract TTS / voice-cloning adapter.

    Subclasses set :attr:`name` and implement the four ``_`` hooks. They must
    not override the public methods (that would bypass consent checks).
    """

    name: ClassVar[str] = "base"
    #: Most audio files one clone request may carry (None: no limit). Extra clips
    #: are concatenated by :meth:`clone_voice` (see :mod:`ddi_ai.voice_engine.sample_merge`).
    max_clone_samples: int | None = None
    #: Largest file the provider accepts per clone sample (None: no limit); merged files stay under it.
    max_clone_sample_bytes: int | None = None

    # -- public API (consent enforced) ----------------------------------------

    async def clone_voice(
        self,
        samples: Sequence[SampleInput],
        name: str,
        consent: ConsentRecord | None,
        *,
        description: str | None = None,
    ) -> str:
        """Create a provider voice from enrollment samples; return the provider voice id."""
        require_consent(consent)
        if not name or not name.strip():
            raise ValueError("voice name must not be empty")
        items = await self._fit_clone_limits(to_samples(samples))
        return await self._clone_voice(items, name.strip(), description=description)

    async def _fit_clone_limits(self, samples: list[AudioSample]) -> list[AudioSample]:
        """Merge consecutive clips when there are more than :attr:`max_clone_samples` (no audio is dropped)."""
        limit = self.max_clone_samples
        if limit is None or len(samples) <= limit:
            return samples
        from ddi_ai.voice_engine.sample_merge import merge_samples  # lazy: it imports this module

        try:
            merged = await asyncio.to_thread(
                merge_samples, samples, max_samples=limit, max_bytes=self.max_clone_sample_bytes, provider=self.name
            )
        except MissingDependencyError as exc:
            raise VoiceProviderRequestError(
                f"{len(samples)} audio samples exceed the {self.name} limit of {limit} and cannot be merged: {exc}"
            ) from exc
        logger.info("merged %d clips into %d samples for %s", len(samples), len(merged), self.name)
        return merged

    async def synthesize(
        self,
        text: str,
        voice_id: str,
        options: SynthesisOptions | None = None,
        *,
        consent: ConsentRecord | None,
    ) -> AudioResult:
        """Synthesize ``text`` in ``voice_id`` (batch narration, Req 9.11)."""
        options = options or SynthesisOptions()
        require_consent(consent, course=options.course, use=options.use)
        self._check_request(text, voice_id)
        return await self._synthesize(text, voice_id, options)

    def synthesize_streaming(
        self,
        text: str,
        voice_id: str,
        options: SynthesisOptions | None = None,
        *,
        consent: ConsentRecord | None,
    ) -> AsyncIterator[bytes]:
        """Stream audio chunks (AI tutor, Req 9.10).

        Consent is checked eagerly, when this method is called, so a refused
        request fails before anything is iterated.
        """
        options = options or SynthesisOptions()
        require_consent(consent, course=options.course, use=options.use)
        self._check_request(text, voice_id)
        return self._synthesize_streaming(text, voice_id, options)

    async def verify_stock_voice(self, voice: StockVoice) -> None:
        """Raise unless ``voice`` is a premade voice of this provider.

        Raises:
            ConsentRequiredError: the id belongs to a cloned / generated / shared
                voice (someone's likeness needs a voice profile with consent), or
                the provider cannot confirm it is premade.
        """
        if not isinstance(voice, StockVoice) or voice.is_stock is not True:
            raise TypeError("verify_stock_voice needs a StockVoice")
        if voice.provider != self.name:
            raise ValueError(f"stock voice belongs to provider {voice.provider!r}, not {self.name!r}")
        category = await self._voice_category(voice.voice_id)
        if category is None:
            raise ConsentRequiredError(
                f"provider {self.name!r} cannot confirm that voice {voice.voice_id!r} is a premade stock voice; "
                "use a voice profile with consent instead"
            )
        if category not in STOCK_VOICE_CATEGORIES:
            raise ConsentRequiredError(
                f"voice {voice.voice_id!r} is a {category!r} voice, not a premade stock voice; "
                "cloned voices need a voice profile with signed consent (--voice-profile)"
            )

    async def synthesize_stock(
        self,
        text: str,
        voice: StockVoice,
        options: SynthesisOptions | None = None,
    ) -> AudioResult:
        """Synthesize ``text`` in a premade stock voice. No consent record: not a cloned likeness.

        Callers must have run :meth:`verify_stock_voice` for ``voice`` first
        (the Voice Producer does, once per voice).
        """
        if not isinstance(voice, StockVoice) or voice.is_stock is not True:
            raise TypeError("synthesize_stock needs a StockVoice")
        if voice.provider != self.name:
            raise ValueError(f"stock voice belongs to provider {voice.provider!r}, not {self.name!r}")
        options = options or SynthesisOptions()
        self._check_request(text, voice.voice_id)
        return await self._synthesize(text, voice.voice_id, options)

    async def _voice_category(self, voice_id: str) -> str | None:
        """Provider category of ``voice_id`` ("premade", "cloned", ...). None: unknown (refused)."""
        return None

    async def delete_voice(self, voice_id: str) -> None:
        """Delete the provider voice (revocation / profile deletion). No consent needed."""
        if not voice_id or not voice_id.strip():
            raise ValueError("voice_id must not be empty")
        await self._delete_voice(voice_id)

    async def aclose(self) -> None:
        """Release network resources. Default: nothing to release."""

    async def __aenter__(self) -> VoiceProvider:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    @staticmethod
    def _check_request(text: str, voice_id: str) -> None:
        if not text or not text.strip():
            raise ValueError("text to synthesize must not be empty")
        if not voice_id or not voice_id.strip():
            raise ValueError("voice_id must not be empty")

    # -- adapter hooks -------------------------------------------------------

    @abstractmethod
    async def _clone_voice(
        self, samples: list[AudioSample], name: str, *, description: str | None
    ) -> str: ...

    @abstractmethod
    async def _synthesize(self, text: str, voice_id: str, options: SynthesisOptions) -> AudioResult: ...

    @abstractmethod
    def _synthesize_streaming(
        self, text: str, voice_id: str, options: SynthesisOptions
    ) -> AsyncIterator[bytes]:
        """Implement as an ``async def`` generator."""

    @abstractmethod
    async def _delete_voice(self, voice_id: str) -> None: ...
