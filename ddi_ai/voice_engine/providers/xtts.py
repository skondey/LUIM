"""Self-hosted XTTS-v2 voice provider (task 31.3, Req 9.3, 9.4, 9.9).

Talks to an XTTS-v2 HTTP server such as coqui-ai/xtts-streaming-server
(see docs/voice_xtts.md and docker-compose.xtts.yml). Endpoints used:

* ``POST /clone_speaker`` (multipart ``wav_file``) -> ``{"gpt_cond_latent": [...], "speaker_embedding": [...]}``
* ``POST /tts`` (JSON: text, language, gpt_cond_latent, speaker_embedding) -> base64 WAV (JSON string)
* ``POST /tts_stream`` (same + ``add_wav_header``, ``stream_chunk_size``) -> chunked audio
* ``GET /languages`` -> list of language codes

"Cloning" computes speaker latents on the server and caches them locally,
keyed by the sha256 of the enrollment samples; the provider voice id is
``xtts-<sha256>``. Synthesis sends the cached latents with every request, so
the server stays stateless. Deleting a voice removes the cached latents.

Consent is enforced by :class:`VoiceProvider` (template methods) before any
hook here runs. The server has no authentication: run it on localhost or a
private network only.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import logging
import re
import wave
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import httpx

from ddi_ai.voice_engine.errors import (
    VoiceNotFoundError,
    VoiceProviderConfigError,
    VoiceProviderError,
    VoiceProviderRequestError,
)
from ddi_ai.voice_engine.providers.base import AudioResult, AudioSample, SynthesisOptions, VoiceProvider

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://localhost:8020"
DEFAULT_CACHE_DIR = "data/voice/xtts_cache"
XTTS_SAMPLE_RATE = 24_000
# Languages XTTS-v2 supports (coqui docs). The server's /languages is authoritative.
XTTS_LANGUAGES: tuple[str, ...] = (
    "en", "es", "fr", "de", "it", "pt", "pl", "tr", "ru", "nl", "cs", "ar", "zh-cn", "ja", "hu", "ko", "hi",
)
_VOICE_ID = re.compile(r"^xtts-([0-9a-f]{64})$")


def samples_digest(samples: Sequence[AudioSample]) -> str:
    """sha256 over every sample (length-prefixed so sample boundaries count)."""
    h = hashlib.sha256()
    for s in samples:
        h.update(len(s.data).to_bytes(8, "big"))
        h.update(s.data)
    return h.hexdigest()


def concat_wavs(samples: Sequence[AudioSample]) -> bytes | None:
    """One WAV from several PCM WAVs with identical format, else None."""
    params = None
    frames: list[bytes] = []
    try:
        for s in samples:
            with wave.open(io.BytesIO(s.data), "rb") as w:
                p = (w.getnchannels(), w.getsampwidth(), w.getframerate())
                if params is not None and p != params:
                    return None
                params = p
                frames.append(w.readframes(w.getnframes()))
    except (wave.Error, EOFError):
        return None
    if params is None:
        return None
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(params[0])
        w.setsampwidth(params[1])
        w.setframerate(params[2])
        w.writeframes(b"".join(frames))
    return out.getvalue()


def _wav_duration(data: bytes) -> tuple[int, float | None]:
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            rate = w.getframerate()
            return rate, w.getnframes() / rate if rate else None
    except (wave.Error, EOFError):
        return XTTS_SAMPLE_RATE, None


class XTTSProvider(VoiceProvider):
    """XTTS-v2 adapter over httpx. Tests pass ``transport=httpx.MockTransport(...)``."""

    name = "xtts"

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        language: str = "en",
        cache_dir: str | Path = DEFAULT_CACHE_DIR,
        timeout_seconds: float = 120.0,
        stream_chunk_size: int = 20,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not base_url or not re.match(r"^https?://", base_url):
            raise VoiceProviderConfigError("voice.xtts.base_url must be an http(s) URL of the XTTS server")
        self.base_url = base_url.rstrip("/")
        self.language = language
        self.cache_dir = Path(cache_dir)
        self.stream_chunk_size = stream_chunk_size
        self._client = httpx.AsyncClient(
            base_url=self.base_url, timeout=httpx.Timeout(timeout_seconds), transport=transport
        )

    @classmethod
    def from_config(cls, config: Any, **kwargs: Any) -> XTTSProvider:
        x = config.voice.xtts
        values: dict[str, Any] = {
            "base_url": x.base_url,
            "language": x.language,
            "cache_dir": x.cache_dir,
            "timeout_seconds": x.timeout_seconds,
            "stream_chunk_size": x.stream_chunk_size,
        }
        values.update(kwargs)
        return cls(**values)

    async def aclose(self) -> None:
        await self._client.aclose()

    # -- latent cache ------------------------------------------------------

    def _cache_path(self, digest: str) -> Path:
        return self.cache_dir / f"{digest}.json"

    def _latents(self, voice_id: str) -> dict[str, Any]:
        m = _VOICE_ID.match(voice_id)
        if not m:
            raise VoiceNotFoundError(f"not an XTTS voice id: {voice_id!r}", status_code=404)
        path = self._cache_path(m.group(1))
        if not path.is_file():
            raise VoiceNotFoundError(f"no cached speaker latents for {voice_id}; enroll the voice again", status_code=404)
        data = json.loads(path.read_text(encoding="utf-8"))
        return {"gpt_cond_latent": data["gpt_cond_latent"], "speaker_embedding": data["speaker_embedding"]}

    # -- HTTP --------------------------------------------------------------

    @staticmethod
    def _raise_for(resp: httpx.Response, what: str) -> None:
        if resp.is_success:
            return
        try:
            text = resp.text[:300]
        except httpx.ResponseNotRead:
            text = ""
        if resp.status_code in (400, 422):
            raise VoiceProviderRequestError(f"XTTS {what} rejected: {text}", status_code=resp.status_code)
        raise VoiceProviderError(
            f"XTTS {what} failed (HTTP {resp.status_code}): {text}",
            status_code=resp.status_code,
            retryable=resp.status_code >= 500,
        )

    async def _post(self, path: str, what: str, **kwargs: Any) -> httpx.Response:
        try:
            resp = await self._client.post(path, **kwargs)
        except httpx.HTTPError as exc:
            raise VoiceProviderError(f"XTTS server unreachable at {self.base_url}: {exc}", retryable=True) from exc
        self._raise_for(resp, what)
        return resp

    async def languages(self) -> list[str]:
        try:
            resp = await self._client.get("/languages")
        except httpx.HTTPError as exc:
            raise VoiceProviderError(f"XTTS server unreachable at {self.base_url}: {exc}", retryable=True) from exc
        self._raise_for(resp, "languages")
        return [str(x) for x in resp.json()]

    def _payload(self, text: str, voice_id: str, options: SynthesisOptions) -> dict[str, Any]:
        return {"text": text, "language": options.language or self.language, **self._latents(voice_id)}

    # -- hooks -------------------------------------------------------------

    async def _clone_voice(self, samples: list[AudioSample], name: str, *, description: str | None) -> str:
        digest = samples_digest(samples)
        voice_id = f"xtts-{digest}"
        if self._cache_path(digest).is_file():
            logger.info("XTTS latents for %s (%s) served from cache", name, voice_id[:17])
            return voice_id
        wav = concat_wavs(samples)
        if wav is None:
            logger.warning("XTTS: samples are not same-format PCM WAV; using the first sample only")
            wav = samples[0].data
        resp = await self._post("/clone_speaker", "speaker latent creation", files={"wav_file": ("reference.wav", wav, "audio/wav")})
        body = resp.json()
        if not isinstance(body, dict) or "gpt_cond_latent" not in body or "speaker_embedding" not in body:
            raise VoiceProviderError("XTTS /clone_speaker returned no speaker latents")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        record = {
            "name": name,
            "description": description,
            "gpt_cond_latent": body["gpt_cond_latent"],
            "speaker_embedding": body["speaker_embedding"],
        }
        tmp = self._cache_path(digest).with_suffix(".tmp")
        tmp.write_text(json.dumps(record), encoding="utf-8")
        tmp.replace(self._cache_path(digest))
        return voice_id

    async def _synthesize(self, text: str, voice_id: str, options: SynthesisOptions) -> AudioResult:
        resp = await self._post("/tts", "synthesis", json=self._payload(text, voice_id, options))
        try:
            encoded = resp.json()
            audio = base64.b64decode(encoded if isinstance(encoded, str) else "", validate=True)
        except (ValueError, binascii.Error) as exc:
            raise VoiceProviderError(f"XTTS /tts returned undecodable audio: {exc}") from exc
        if not audio:
            raise VoiceProviderError("XTTS /tts returned empty audio")
        rate, duration = _wav_duration(audio)
        return AudioResult(audio=audio, format="wav", sample_rate=rate, duration_seconds=duration)

    async def _synthesize_streaming(self, text: str, voice_id: str, options: SynthesisOptions) -> AsyncIterator[bytes]:
        payload = {
            **self._payload(text, voice_id, options),
            "add_wav_header": True,
            "stream_chunk_size": str(self.stream_chunk_size),
        }
        try:
            async with self._client.stream("POST", "/tts_stream", json=payload) as resp:
                if not resp.is_success:
                    await resp.aread()
                    self._raise_for(resp, "streaming synthesis")
                async for chunk in resp.aiter_bytes():
                    if chunk:
                        yield chunk
        except httpx.HTTPError as exc:
            raise VoiceProviderError(f"XTTS stream failed: {exc}", retryable=True) from exc

    async def _delete_voice(self, voice_id: str) -> None:
        m = _VOICE_ID.match(voice_id)
        if m:
            self._cache_path(m.group(1)).unlink(missing_ok=True)

    # -- fine-tuning -------------------------------------------------------

    async def fine_tune(self, samples: Sequence[AudioSample], *, base_voice_id: str | None = None, epochs: int = 10) -> str:
        """Hook for fine-tuning XTTS-v2 on a speaker (Req 9.4 "custom training").

        Not implemented: zero-shot latents (``clone_voice``) need no training.
        Fine-tuning needs the coqui TTS training recipe
        (``TTS/recipes/ljspeech/xtts_v2/train_gpt_xtts.py``) run on a GPU host
        with transcribed clips, then the server restarted with the new
        checkpoint. See docs/voice_xtts.md. A consent check must gate any
        implementation, exactly like ``clone_voice``.
        """
        raise NotImplementedError("XTTS fine-tuning is not implemented; see docs/voice_xtts.md (Fine-tuning)")
