"""Free, offline stock-voice provider backed by Piper (``pip install piper-tts``).

Piper voices are premade synthetic voices, not anyone's cloned likeness, so the
configured voice reports category ``"premade"`` and can be used through
:meth:`VoiceProvider.synthesize_stock` without a consent record. Cloning is refused.

Model files (``<voice>.onnx`` + ``<voice>.onnx.json``) live in ``model_dir`` and are
downloaded from the rhasspy/piper-voices Hugging Face repo on first use.

Output: 16-bit mono WAV at the model's sample rate (``audio.sample_rate`` in the
``.onnx.json``). Supports piper-tts 1.2.x (``voice.synthesize(text, wav_file, ...)``)
and 1.3.x (``voice.synthesize_wav(text, wav_file, syn_config=...)``).

Pacing (Req 1.4): ``SynthesisOptions.length_scale`` / ``sentence_silence`` (set by
:func:`apply_pace` from the resolved Pace_Profile) override the constructor
defaults for that call.
"""

from __future__ import annotations

import asyncio
import dataclasses
import io
import json
import os
import wave
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, ClassVar

import httpx

from ddi_ai.voice_engine.errors import VoiceEngineError, VoiceNotFoundError, VoiceProviderError
from ddi_ai.voice_engine.providers.base import AudioResult, AudioSample, SynthesisOptions, VoiceProvider

PIPER_VOICES_BASE_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
DEFAULT_PIPER_VOICE = "en_US-lessac-medium"
DEFAULT_SAMPLE_RATE = 22_050
DOWNLOAD_TIMEOUT_SECONDS = 120.0
STREAM_CHUNK_BYTES = 4096

Loader = Callable[[Path, Path], Any]


def parse_voice_name(voice: str) -> tuple[str, str, str, str]:
    """``"en_US-lessac-medium"`` -> ``("en", "en_US", "lessac", "medium")``."""
    parts = voice.split("-")
    if len(parts) < 3 or not all(parts):
        raise ValueError(f"invalid Piper voice name {voice!r}; expected <lang_REGION>-<speaker>-<quality>")
    lang_region, quality = parts[0], parts[-1]
    speaker = "-".join(parts[1:-1])
    lang = lang_region.split("_", 1)[0]
    return lang, lang_region, speaker, quality


def model_urls(voice: str) -> tuple[str, str]:
    """Download URLs for the ``.onnx`` model and its ``.onnx.json`` config."""
    lang, lang_region, speaker, quality = parse_voice_name(voice)
    base = f"{PIPER_VOICES_BASE_URL}/{lang}/{lang_region}/{speaker}/{quality}/{voice}.onnx"
    return base, base + ".json"


def apply_pace(options: SynthesisOptions | None, pace: Any) -> SynthesisOptions:
    """``options`` with the Pace_Profile's Piper ``length_scale`` and ``sentence_silence`` (Req 1.4).

    ``pace`` is a :class:`ddi_ai.pacing.profile.ResolvedPace` (or anything with
    ``piper_length_scale`` / ``piper_sentence_silence``); every synthesis call
    made with the returned options passes both values to Piper.
    """
    return dataclasses.replace(
        options or SynthesisOptions(),
        length_scale=float(pace.piper_length_scale),
        sentence_silence=float(pace.piper_sentence_silence),
    )


def _default_loader(model_path: Path, config_path: Path) -> Any:
    from piper import PiperVoice  # type: ignore[import-not-found]

    return PiperVoice.load(str(model_path), config_path=str(config_path))


class PiperVoiceProvider(VoiceProvider):
    """Offline Piper TTS. Only the configured ``voice`` is available, as a premade voice."""

    name = "piper"
    LICENCE_NOTE: ClassVar[str] = (
        "Piper voice models are distributed under their own licences; check the model card at "
        "huggingface.co/rhasspy/piper-voices before commercial use"
    )

    def __init__(
        self,
        voice: str = DEFAULT_PIPER_VOICE,
        model_dir: str | Path = "storage/models/piper",
        length_scale: float = 1.0,
        sentence_silence: float = 0.2,
        http: httpx.AsyncClient | None = None,
        loader: Loader | None = None,
    ) -> None:
        parse_voice_name(voice)  # validate early
        if length_scale <= 0:
            raise ValueError("length_scale must be positive")
        if sentence_silence < 0:
            raise ValueError("sentence_silence must not be negative")
        self.voice = voice
        self.model_dir = Path(model_dir)
        self.length_scale = float(length_scale)
        self.sentence_silence = float(sentence_silence)
        self._loader = loader
        self._http = http
        self._owns_http = http is None
        self._piper_voice: Any = None
        self._sample_rate: int | None = None
        self._lock = asyncio.Lock()

    @property
    def model_path(self) -> Path:
        return self.model_dir / f"{self.voice}.onnx"

    @property
    def config_path(self) -> Path:
        return self.model_dir / f"{self.voice}.onnx.json"

    # -- model management ----------------------------------------------------

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(follow_redirects=True, timeout=DOWNLOAD_TIMEOUT_SECONDS)
            self._owns_http = True
        return self._http

    async def _download(self, url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            resp = await self._client().get(url, follow_redirects=True, timeout=DOWNLOAD_TIMEOUT_SECONDS)
        except httpx.HTTPError as exc:
            raise VoiceProviderError(f"failed to download Piper model {url}: {exc}", retryable=True) from exc
        if resp.status_code != 200:
            raise VoiceProviderError(
                f"failed to download Piper model {url}: HTTP {resp.status_code}", status_code=resp.status_code
            )
        data = resp.content
        if not data:
            raise VoiceProviderError(f"downloaded Piper model {url} is empty")
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, dest)

    async def ensure_model(self) -> tuple[Path, Path]:
        """Download the model and config if missing (or empty); return their paths."""
        model_url, config_url = model_urls(self.voice)
        for url, path in ((model_url, self.model_path), (config_url, self.config_path)):
            if not path.is_file() or path.stat().st_size == 0:
                await self._download(url, path)
        return self.model_path, self.config_path

    def _read_sample_rate(self) -> int:
        try:
            config = json.loads(self.config_path.read_text(encoding="utf-8"))
            return int(config.get("audio", {}).get("sample_rate", DEFAULT_SAMPLE_RATE))
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            raise VoiceEngineError(f"invalid Piper model config {self.config_path}: {exc}") from exc

    async def _get_voice(self) -> Any:
        async with self._lock:
            if self._piper_voice is not None:
                return self._piper_voice
            loader = self._loader
            if loader is None:
                try:
                    import piper  # type: ignore[import-not-found]  # noqa: F401
                except ImportError as exc:
                    raise VoiceEngineError("Piper is not installed: pip install -r requirements-voice.txt") from exc
                loader = _default_loader
            model_path, config_path = await self.ensure_model()
            self._sample_rate = self._read_sample_rate()
            self._piper_voice = await asyncio.to_thread(loader, model_path, config_path)
            return self._piper_voice

    # -- synthesis -----------------------------------------------------------

    @staticmethod
    def _chunks_with_silence(piper_voice: Any, text: str, syn_config: Any, silence: float) -> list[bytes] | None:
        """piper-tts 1.3.x: per-sentence PCM chunks with ``silence`` seconds between them.

        1.3.x ``synthesize_wav`` has no ``sentence_silence``; its ``synthesize``
        yields one ``AudioChunk`` per sentence. ``None`` when that API is not
        available, so the caller falls back to ``synthesize_wav``.
        """
        try:
            chunks = list(piper_voice.synthesize(text, syn_config=syn_config))
            pieces: list[bytes] = []
            for i, chunk in enumerate(chunks):
                if i:
                    pieces.append(bytes(2 * round(silence * int(chunk.sample_rate))))
                pieces.append(bytes(chunk.audio_int16_bytes))
        except (AttributeError, TypeError):
            return None
        return pieces

    def _synth_blocking(
        self,
        piper_voice: Any,
        text: str,
        length_scale: float,
        sample_rate: int,
        sentence_silence: float | None = None,
    ) -> bytes:
        silence = self.sentence_silence if sentence_silence is None else float(sentence_silence)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav_file:
            # Piper sets these itself; set them first so the header is always valid.
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(sample_rate)
            if hasattr(piper_voice, "synthesize_wav"):  # piper-tts 1.3.x
                syn_config = None
                try:
                    from piper import SynthesisConfig  # type: ignore[import-not-found]

                    syn_config = SynthesisConfig(length_scale=length_scale)
                except (ImportError, TypeError):
                    pass
                pieces = (
                    self._chunks_with_silence(piper_voice, text, syn_config, silence)
                    if syn_config is not None and silence > 0
                    else None
                )
                if pieces is not None:
                    wav_file.writeframes(b"".join(pieces))
                elif syn_config is not None:
                    piper_voice.synthesize_wav(text, wav_file, syn_config=syn_config)
                else:
                    piper_voice.synthesize_wav(text, wav_file)
            elif hasattr(piper_voice, "synthesize"):  # piper-tts 1.2.x
                piper_voice.synthesize(text, wav_file, length_scale=length_scale, sentence_silence=silence)
            else:
                raise VoiceEngineError("unsupported Piper version: voice has no synthesize/synthesize_wav")
        return buf.getvalue()

    def _check_voice(self, voice_id: str) -> None:
        if voice_id != self.voice:
            raise VoiceNotFoundError(f"piper provider has no voice {voice_id!r} (configured: {self.voice!r})", status_code=404)

    async def _render(self, text: str, voice_id: str, options: SynthesisOptions) -> AudioResult:
        self._check_voice(voice_id)
        piper_voice = await self._get_voice()
        # Per-call Pace_Profile values (Req 1.4) win over the constructor defaults.
        base_scale = self.length_scale if options.length_scale is None else float(options.length_scale)
        length_scale = base_scale / options.speed if options.speed else base_scale
        silence = self.sentence_silence if options.sentence_silence is None else float(options.sentence_silence)
        sample_rate = self._sample_rate or DEFAULT_SAMPLE_RATE
        audio = await asyncio.to_thread(
            self._synth_blocking, piper_voice, text, length_scale, sample_rate, silence
        )
        with wave.open(io.BytesIO(audio), "rb") as r:
            rate = r.getframerate()
            frames = r.getnframes()
        return AudioResult(audio=audio, format="wav", sample_rate=rate, duration_seconds=frames / rate if rate else None)

    # -- hooks ---------------------------------------------------------------

    async def _clone_voice(self, samples: list[AudioSample], name: str, *, description: str | None) -> str:
        raise VoiceEngineError("Piper does not clone voices; use a stock voice")

    async def _synthesize(self, text: str, voice_id: str, options: SynthesisOptions) -> AudioResult:
        return await self._render(text, voice_id, options)

    async def _synthesize_streaming(
        self, text: str, voice_id: str, options: SynthesisOptions
    ) -> AsyncIterator[bytes]:
        audio = (await self._render(text, voice_id, options)).audio
        for start in range(0, len(audio), STREAM_CHUNK_BYTES):
            yield audio[start : start + STREAM_CHUNK_BYTES]

    async def _voice_category(self, voice_id: str) -> str | None:
        self._check_voice(voice_id)
        return "premade"

    async def _delete_voice(self, voice_id: str) -> None:
        raise VoiceEngineError("Piper stock voices cannot be deleted")

    async def aclose(self) -> None:
        if self._owns_http and self._http is not None:
            await self._http.aclose()
            self._http = None
