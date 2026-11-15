"""ElevenLabs adapter (Req 9.2): instant voice clone, TTS, streaming TTS, delete.

Endpoints (``xi-api-key`` header auth):

* ``POST   /v1/voices/add``                       multipart: ``name``, ``files`` (repeated, at most
  ``max_clone_samples`` = 25 of <= 10 MB; :meth:`VoiceProvider.clone_voice` merges extra clips)
* ``POST   /v1/text-to-speech/{voice_id}``        JSON body, ``?output_format=``; returns audio bytes
* ``POST   /v1/text-to-speech/{voice_id}/stream`` same, chunked audio
* ``POST   /v1/text-to-speech/{voice_id}/with-timestamps`` (``SynthesisOptions.with_timestamps``):
  JSON ``{audio_base64, alignment: {characters, character_start_times_seconds, ...}}``;
  word start times are derived from the character alignment (Req 29.7)
* ``DELETE /v1/voices/{voice_id}``

Pacing (Req 1.3): :func:`apply_pace` copies the Pace_Profile's ``elevenlabs_speed``
and ``elevenlabs_stability`` into ``SynthesisOptions``; the payload sends them as
``voice_settings.speed`` / ``voice_settings.stability``.

Errors and retries:

* 401/403 -> :class:`VoiceProviderAuthError` (no retry)
* 400/422 -> :class:`VoiceProviderRequestError` (no retry), 404 -> :class:`VoiceNotFoundError`
* 429 -> retry after ``Retry-After`` (seconds or HTTP date, capped) or exponential
  backoff; :class:`VoiceProviderRateLimitError` when retries run out
* 5xx, timeouts, connection errors -> exponential backoff, then :class:`VoiceProviderError`

The API key is held as ``SecretStr``, only unwrapped into the request header,
never logged, and redacted from any provider text placed in exceptions.

SSML: ElevenLabs understands only ``<break time="..."/>`` (max 3 s) and, on some
models, ``<phoneme>``. :func:`sanitize_ssml` keeps those, turns ``<sub alias>``
into its alias, and strips other known SSML tags while keeping their text.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import dataclasses
import email.utils
import json
import logging
import random
import re
import time
import urllib.parse
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import SecretStr

from ddi_ai.config.schema import ElevenLabsSection
from ddi_ai.llm.client import RetryPolicy, redact
from ddi_ai.voice_engine.errors import (
    VoiceNotFoundError,
    VoiceProviderAuthError,
    VoiceProviderConfigError,
    VoiceProviderError,
    VoiceProviderRateLimitError,
    VoiceProviderRequestError,
)
from ddi_ai.voice_engine.providers.base import (
    AudioResult,
    AudioSample,
    SynthesisOptions,
    VoiceProvider,
    WordTiming,
)

if TYPE_CHECKING:
    from ddi_ai.config.schema import AppConfig

logger = logging.getLogger(__name__)

SleepFn = Callable[[float], Awaitable[Any]]

# Voice_Settings defaults (Req 9.1, 9.4) come from the configuration schema, not from literals here.
_EL_DEFAULTS = ElevenLabsSection()

DEFAULT_BASE_URL = "https://api.elevenlabs.io"
DEFAULT_MODEL = "eleven_turbo_v2_5"
DEFAULT_OUTPUT_FORMAT = "mp3_44100_128"
MAX_RETRY_AFTER_SECONDS = 120.0
MAX_BREAK_SECONDS = 3.0
STREAM_CHUNK_BYTES = 4096
# Instant voice cloning: at most 25 files per request, each up to 10 MB (decimal, to stay safely under).
MAX_CLONE_SAMPLES = 25
MAX_CLONE_SAMPLE_BYTES = 10 * 1000 * 1000
# Models documented as honouring <phoneme> tags. Unverified against the live API;
# other models get the tag replaced by its inner text.
PHONEME_MODELS = frozenset({"eleven_flash_v2", "eleven_turbo_v2", "eleven_monolingual_v1"})


# ----------------------------------------------------------------------- SSML

_KNOWN_SSML_TAGS = (
    "speak", "prosody", "emphasis", "say-as", "sub", "p", "s", "voice", "lang",
    "mark", "audio", "w", "phoneme", "break", "amazon:[a-z-]+",
)
_XML_DECL = re.compile(r"<\?xml[^>]*\?>", re.I)
_BREAK = re.compile(r"<break\b([^<>]*?)/?>(?:\s*</break>)?", re.I)
_PHONEME = re.compile(r"<phoneme\b([^<>]*)>(.*?)</phoneme>", re.I | re.S)
_SUB = re.compile(r"<sub\b([^<>]*)>(.*?)</sub>", re.I | re.S)
_OTHER_TAG = re.compile(r"</?(?:" + "|".join(_KNOWN_SSML_TAGS) + r")\b[^<>]*>", re.I)
_ATTR = re.compile(r"""([A-Za-z_:][\w:.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_TIME = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s)?\s*$", re.I)
_STRENGTH_SECONDS = {"none": 0.0, "x-weak": 0.2, "weak": 0.35, "medium": 0.5, "strong": 0.8, "x-strong": 1.2}
_PLACEHOLDER = "\x00{}\x00"
_PLACEHOLDER_RE = re.compile(r"\x00(\d+)\x00")


def _attrs(raw: str) -> dict[str, str]:
    return {m.group(1).lower(): (m.group(2) if m.group(2) is not None else m.group(3)) for m in _ATTR.finditer(raw)}


def _break_seconds(attrs: Mapping[str, str]) -> float | None:
    if "time" in attrs:
        m = _TIME.match(attrs["time"])
        if not m:
            return None
        value = float(m.group(1))
        return value / 1000 if (m.group(2) or "s").lower() == "ms" else value
    if "strength" in attrs:
        return _STRENGTH_SECONDS.get(attrs["strength"].lower())
    return _STRENGTH_SECONDS["medium"]


def sanitize_ssml(text: str, *, allow_phonemes: bool = False) -> str:
    """Reduce SSML to what ElevenLabs accepts; plain text passes through unchanged.

    * ``<break time="..."/>`` / ``strength`` -> ``<break time="X.Xs" />`` clamped to 3 s
    * ``<phoneme alphabet="ipa|cmu-arpabet" ph="...">w</phoneme>`` kept when
      ``allow_phonemes``, else replaced by ``w``
    * ``<sub alias="A">x</sub>`` -> ``A``
    * other SSML tags (speak, prosody, emphasis, say-as, ...) removed, text kept.
      Non-SSML angle brackets (``List<String>``) are left alone.
    """
    kept: list[str] = []

    def keep(tag: str) -> str:
        kept.append(tag)
        return _PLACEHOLDER.format(len(kept) - 1)

    def on_break(m: re.Match[str]) -> str:
        seconds = _break_seconds(_attrs(m.group(1)))
        if seconds is None or seconds <= 0:
            return " "
        return keep(f'<break time="{min(seconds, MAX_BREAK_SECONDS):.1f}s" />')

    def on_phoneme(m: re.Match[str]) -> str:
        attrs, inner = _attrs(m.group(1)), m.group(2)
        alphabet, ph = attrs.get("alphabet", "").lower(), attrs.get("ph", "")
        if allow_phonemes and alphabet in {"ipa", "cmu-arpabet"} and ph and '"' not in ph:
            return keep(f'<phoneme alphabet="{alphabet}" ph="{ph}">{inner}</phoneme>')
        return inner

    def on_sub(m: re.Match[str]) -> str:
        alias = _attrs(m.group(1)).get("alias")
        return alias if alias else m.group(2)

    out = _XML_DECL.sub("", text)
    out = _PHONEME.sub(on_phoneme, out)
    out = _SUB.sub(on_sub, out)
    out = _BREAK.sub(on_break, out)
    out = _OTHER_TAG.sub("", out)
    out = _PLACEHOLDER_RE.sub(lambda m: kept[int(m.group(1))], out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out.strip()


# ------------------------------------------------------------- audio formats


def parse_output_format(output_format: str) -> tuple[str, int, int | None]:
    """``"mp3_44100_128"`` -> ``("mp3", 44100, 128)``; ``"pcm_24000"`` -> ``("pcm", 24000, None)``."""
    parts = output_format.split("_")
    try:
        codec, rate = parts[0], int(parts[1])
        kbps = int(parts[2]) if len(parts) > 2 else None
    except (IndexError, ValueError):
        raise ValueError(f"unrecognized ElevenLabs output_format {output_format!r}") from None
    return codec, rate, kbps


def estimate_duration(size: int, codec: str, sample_rate: int, kbps: int | None) -> float | None:
    if codec == "pcm":
        return size / 2 / sample_rate  # 16-bit mono
    if codec == "ulaw":
        return size / sample_rate
    if kbps:
        return size * 8 / (kbps * 1000)
    return None


# ------------------------------------------------------- pacing and timings


def apply_pace(options: SynthesisOptions | None, pace: Any, *, with_timestamps: bool = True) -> SynthesisOptions:
    """``options`` with the Pace_Profile's ElevenLabs speed and stability (Req 1.3).

    ``pace`` is a :class:`ddi_ai.pacing.profile.ResolvedPace` (or anything with
    ``elevenlabs_speed`` / ``elevenlabs_stability``). Every request built from
    the returned options sends ``voice_settings.speed`` and ``voice_settings.stability``.
    """
    return dataclasses.replace(
        options or SynthesisOptions(),
        speed=float(pace.elevenlabs_speed),
        stability=float(pace.elevenlabs_stability),
        with_timestamps=with_timestamps,
    )


def words_from_alignment(alignment: Mapping[str, Any] | None) -> tuple[WordTiming, ...] | None:
    """Word timings from ElevenLabs character alignment; ``None`` when unusable.

    A word is a run of non-whitespace characters; its start is the first
    character's start time and its end the last character's end time.
    Characters inside ``<...>`` (a ``<break/>`` tag echoed back) are skipped.
    """
    if not isinstance(alignment, Mapping):
        return None
    chars = alignment.get("characters")
    starts = alignment.get("character_start_times_seconds")
    ends = alignment.get("character_end_times_seconds")
    if not isinstance(chars, list) or not isinstance(starts, list) or not chars:
        return None
    if not isinstance(ends, list) or len(ends) != len(chars):
        ends = starts
    if len(starts) != len(chars):
        return None
    words: list[WordTiming] = []
    buf: list[str] = []
    w_start = w_end = 0.0
    in_tag = False

    def flush() -> None:
        if buf:
            words.append(WordTiming("".join(buf), w_start, max(w_start, w_end)))
            buf.clear()

    try:
        for ch, s, e in zip(chars, starts, ends):
            ch = str(ch)
            if in_tag:
                in_tag = ch != ">"
                continue
            if ch == "<":
                flush()
                in_tag = True
                continue
            if not ch.strip():
                flush()
                continue
            if not buf:
                w_start = float(s)
            buf.append(ch)
            w_end = float(e)
        flush()
    except (TypeError, ValueError):
        return None
    return tuple(words)


# -------------------------------------------------------------------- helpers


def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    """Seconds to wait from a ``Retry-After`` header (delta-seconds or HTTP date)."""
    if not value:
        return None
    value = value.strip()
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - (now or datetime.now(UTC))).total_seconds()
    return max(0.0, min(MAX_RETRY_AFTER_SECONDS, seconds))


def _quote(voice_id: str) -> str:
    """Voice ids go into the URL path; encode so they cannot alter it."""
    return urllib.parse.quote(voice_id.strip(), safe="")


def _error_detail(response: httpx.Response, limit: int = 500) -> str:
    """Human-readable message from an ElevenLabs error body ({"detail": ...})."""
    try:
        body = response.json()
    except (ValueError, json.JSONDecodeError):
        text = response.text if response.content else ""
        return text[:limit]
    detail = body.get("detail", body) if isinstance(body, dict) else body
    if isinstance(detail, dict):
        text = str(detail.get("message") or detail.get("status") or detail)
    elif isinstance(detail, list):  # FastAPI-style validation errors
        text = "; ".join(
            f"{'.'.join(str(x) for x in d.get('loc', []))}: {d.get('msg', d)}" if isinstance(d, dict) else str(d)
            for d in detail
        )
    else:
        text = str(detail)
    return text[:limit]


# ------------------------------------------------------------------- provider


@dataclasses.dataclass(frozen=True)
class ElevenLabsVoiceInfo:
    """What ``GET /v1/voices/{voice_id}`` says about a voice (:meth:`ElevenLabsProvider.describe_voice`).

    ``category``: "premade", "cloned", "generated", "professional", ... (lower case; None when absent).
    ``is_owner``: whether the API key's account owns the voice (None when the API does not say).
    ``original_voice_id``: set for voices copied from the Voice Library (someone else's voice).
    """

    voice_id: str
    name: str | None
    category: str | None
    is_owner: bool | None
    original_voice_id: str | None
    description: str | None


@dataclasses.dataclass(frozen=True)
class ElevenLabsVoiceSummary:
    """One voice from ``GET /v1/voices`` (what the voice library picker shows)."""

    id: str
    name: str
    category: str | None
    preview_url: str | None


def _category(value: Any) -> str | None:
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


class ElevenLabsProvider(VoiceProvider):
    name = "elevenlabs"
    max_clone_samples: int | None = MAX_CLONE_SAMPLES
    max_clone_sample_bytes: int | None = MAX_CLONE_SAMPLE_BYTES

    def __init__(
        self,
        api_key: SecretStr | str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        model_id: str = DEFAULT_MODEL,
        stability: float = _EL_DEFAULTS.stability,
        similarity_boost: float = _EL_DEFAULTS.similarity_boost,
        style: float = _EL_DEFAULTS.style,
        output_format: str = DEFAULT_OUTPUT_FORMAT,
        timeout_seconds: float = 60.0,
        max_retries: int = 3,
        max_clone_samples: int = MAX_CLONE_SAMPLES,
        retry_policy: RetryPolicy | None = None,
        sleep: SleepFn = asyncio.sleep,
        rng: random.Random | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """
        Args:
            api_key: ElevenLabs key (``ELEVENLABS_API_KEY``).
            transport: custom httpx transport (tests pass ``httpx.MockTransport``).
            sleep: async sleep used between retries (tests pass a recorder).
        """
        key = api_key if isinstance(api_key, SecretStr) else SecretStr(api_key or "")
        if not key.get_secret_value().strip():
            raise VoiceProviderConfigError("ELEVENLABS_API_KEY is not set; it is required for the ElevenLabs provider (add it to .env)")
        parse_output_format(output_format)  # fail fast on typos
        if not 1 <= max_clone_samples <= MAX_CLONE_SAMPLES:
            raise VoiceProviderConfigError(f"max_clone_samples must be between 1 and {MAX_CLONE_SAMPLES}")
        self.max_clone_samples = max_clone_samples
        self._api_key = key
        self.base_url = base_url.rstrip("/")
        self.model_id = model_id
        self.stability = stability
        self.similarity_boost = similarity_boost
        self.style = style
        self.output_format = output_format
        self.max_retries = max_retries
        self._retry = retry_policy or RetryPolicy()
        self._sleep = sleep
        self._rng = rng
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
            headers={"accept": "application/json, audio/*"},
        )

    @classmethod
    def from_config(cls, config: AppConfig, **overrides: Any) -> ElevenLabsProvider:
        el = config.voice.elevenlabs
        secret = config.secrets.elevenlabs_api_key
        kwargs: dict[str, Any] = dict(
            base_url=el.base_url,
            model_id=el.model,
            stability=el.stability,
            similarity_boost=el.similarity_boost,
            style=el.style,
            output_format=el.output_format,
            timeout_seconds=el.timeout_seconds,
            max_retries=el.max_retries,
            max_clone_samples=el.max_clone_samples,
        )
        kwargs.update(overrides)
        return cls(secret if secret is not None else "", **kwargs)

    def __repr__(self) -> str:  # never shows the key
        return f"ElevenLabsProvider(base_url={self.base_url!r}, model_id={self.model_id!r})"

    async def aclose(self) -> None:
        await self._client.aclose()

    # -- request plumbing -----------------------------------------------------

    def _headers(self) -> dict[str, str]:
        return {"xi-api-key": self._api_key.get_secret_value()}

    def _redact(self, text: str) -> str:
        return redact(text, [self._api_key.get_secret_value()])

    def _raise_for(self, response: httpx.Response, what: str) -> None:
        """Raise the matching non-retryable error for a final failed response."""
        status = response.status_code
        detail = self._redact(_error_detail(response))
        suffix = f": {detail}" if detail else ""
        if status in (401, 403):
            raise VoiceProviderAuthError(
                f"ElevenLabs rejected the API key for {what} (HTTP {status}); check ELEVENLABS_API_KEY{suffix}",
                status_code=status,
            )
        if status == 404:
            raise VoiceNotFoundError(f"ElevenLabs {what}: not found (HTTP 404){suffix}", status_code=404)
        if status in (400, 422):
            raise VoiceProviderRequestError(f"ElevenLabs rejected {what} (HTTP {status}){suffix}", status_code=status)
        if status == 429:
            raise VoiceProviderRateLimitError(
                f"ElevenLabs rate limit for {what} persisted after {self.max_retries + 1} attempt(s){suffix}",
                retry_after=parse_retry_after(response.headers.get("retry-after")),
            )
        raise VoiceProviderError(
            f"ElevenLabs {what} failed (HTTP {status}){suffix}", status_code=status, retryable=status >= 500
        )

    @staticmethod
    def _retryable(status: int) -> bool:
        return status == 429 or status >= 500

    def _delay(self, attempt: int, response: httpx.Response | None) -> float:
        if response is not None and response.status_code == 429:
            retry_after = parse_retry_after(response.headers.get("retry-after"))
            if retry_after is not None:
                return retry_after
        return self._retry.delay(attempt - 1, self._rng)

    async def _wait(self, what: str, attempt: int, attempts: int, reason: str, response: httpx.Response | None) -> None:
        delay = self._delay(attempt, response)
        logger.warning(
            "ElevenLabs %s: %s (attempt %d/%d); retrying in %.2fs", what, reason, attempt, attempts, delay
        )
        await self._sleep(delay)

    async def _request(self, method: str, path: str, what: str, **kwargs: Any) -> httpx.Response:
        attempts = self.max_retries + 1
        for attempt in range(1, attempts + 1):
            start = time.perf_counter()
            try:
                response = await self._client.request(method, path, headers=self._headers(), **kwargs)
            except httpx.TransportError as exc:  # timeouts, connection errors
                if attempt == attempts:
                    raise VoiceProviderError(
                        f"ElevenLabs {what} failed after {attempt} attempt(s): {type(exc).__name__}: "
                        f"{self._redact(str(exc))}",
                        retryable=True,
                    ) from exc
                await self._wait(what, attempt, attempts, type(exc).__name__, None)
                continue
            logger.debug(
                "ElevenLabs %s %s -> %d in %.2fs", method, path, response.status_code, time.perf_counter() - start
            )
            if response.is_success:
                return response
            if not self._retryable(response.status_code) or attempt == attempts:
                self._raise_for(response, what)
            await self._wait(what, attempt, attempts, f"HTTP {response.status_code}", response)
        raise AssertionError("unreachable")  # pragma: no cover

    # -- payloads -------------------------------------------------------------

    def _tts_payload(self, text: str, options: SynthesisOptions) -> tuple[dict[str, Any], dict[str, str]]:
        model_id = options.model_id or self.model_id
        settings: dict[str, Any] = {
            "stability": self.stability if options.stability is None else options.stability,
            "similarity_boost": self.similarity_boost if options.similarity_boost is None else options.similarity_boost,
        }
        settings["style"] = self.style if options.style is None else options.style
        if options.use_speaker_boost is not None:
            settings["use_speaker_boost"] = options.use_speaker_boost
        if options.speed is not None:
            settings["speed"] = options.speed
        body: dict[str, Any] = {
            "text": sanitize_ssml(text, allow_phonemes=model_id in PHONEME_MODELS),
            "model_id": model_id,
            "voice_settings": settings,
        }
        if options.language:
            body["language_code"] = options.language
        if options.seed is not None:
            body["seed"] = options.seed
        if not body["text"]:
            raise ValueError("text is empty after removing unsupported SSML")
        return body, {"output_format": options.output_format or self.output_format}

    # -- hooks ----------------------------------------------------------------

    async def _clone_voice(self, samples: list[AudioSample], name: str, *, description: str | None) -> str:
        data: dict[str, str] = {"name": name}
        if description:
            data["description"] = description
        files = [("files", (s.filename, s.data, s.content_type)) for s in samples]
        response = await self._request("POST", "/v1/voices/add", "voice clone", data=data, files=files)
        try:
            voice_id = response.json()["voice_id"]
        except (ValueError, KeyError, TypeError) as exc:
            raise VoiceProviderError("ElevenLabs voice clone returned no voice_id") from exc
        if not isinstance(voice_id, str) or not voice_id:
            raise VoiceProviderError("ElevenLabs voice clone returned an empty voice_id")
        return voice_id

    async def _synthesize(self, text: str, voice_id: str, options: SynthesisOptions) -> AudioResult:
        body, params = self._tts_payload(text, options)
        if options.with_timestamps:
            return await self._synthesize_with_timestamps(voice_id, body, params)
        response = await self._request(
            "POST", f"/v1/text-to-speech/{_quote(voice_id)}", "text-to-speech", json=body, params=params
        )
        codec, rate, kbps = parse_output_format(params["output_format"])
        audio = response.content
        return AudioResult(
            audio=audio, format=codec, sample_rate=rate, duration_seconds=estimate_duration(len(audio), codec, rate, kbps)
        )

    async def _synthesize_with_timestamps(
        self, voice_id: str, body: dict[str, Any], params: dict[str, str]
    ) -> AudioResult:
        """``/with-timestamps``: base64 audio plus character alignment -> word timings."""
        what = "text-to-speech with timestamps"
        response = await self._request(
            "POST", f"/v1/text-to-speech/{_quote(voice_id)}/with-timestamps", what, json=body, params=params
        )
        try:
            payload = response.json()
            audio = base64.b64decode(payload["audio_base64"], validate=True)
        except (ValueError, KeyError, TypeError, binascii.Error) as exc:
            raise VoiceProviderError(f"ElevenLabs {what} returned no decodable audio_base64") from exc
        if not audio:
            raise VoiceProviderError(f"ElevenLabs {what} returned empty audio")
        # ``alignment`` follows the text we sent; ``normalized_alignment`` the provider's normalised text.
        words = words_from_alignment(payload.get("alignment"))
        if words is None:
            words = words_from_alignment(payload.get("normalized_alignment"))
        codec, rate, kbps = parse_output_format(params["output_format"])
        return AudioResult(
            audio=audio,
            format=codec,
            sample_rate=rate,
            duration_seconds=estimate_duration(len(audio), codec, rate, kbps),
            word_timings=words,
        )

    async def _synthesize_streaming(
        self, text: str, voice_id: str, options: SynthesisOptions
    ) -> AsyncIterator[bytes]:
        """Retries happen only before the first byte; a failure mid-stream propagates."""
        body, params = self._tts_payload(text, options)
        path = f"/v1/text-to-speech/{_quote(voice_id)}/stream"
        what = "streaming text-to-speech"
        attempts = self.max_retries + 1
        started = False
        for attempt in range(1, attempts + 1):
            try:
                async with self._client.stream(
                    "POST", path, headers=self._headers(), json=body, params=params
                ) as response:
                    if response.is_success:
                        async for chunk in response.aiter_bytes(STREAM_CHUNK_BYTES):
                            if chunk:
                                started = True
                                yield chunk
                        return
                    await response.aread()
                    if not self._retryable(response.status_code) or attempt == attempts:
                        self._raise_for(response, what)
                    retry_response = response
            except httpx.TransportError as exc:
                if started or attempt == attempts:
                    raise VoiceProviderError(
                        f"ElevenLabs {what} failed after {attempt} attempt(s): {type(exc).__name__}: "
                        f"{self._redact(str(exc))}",
                        retryable=True,
                    ) from exc
                await self._wait(what, attempt, attempts, type(exc).__name__, None)
                continue
            await self._wait(what, attempt, attempts, f"HTTP {retry_response.status_code}", retry_response)

    async def describe_voice(self, voice_id: str) -> ElevenLabsVoiceInfo:
        """``GET /v1/voices/{voice_id}`` -> the voice's category, ownership and sharing origin.

        Used to check a voice before it is linked to a voice profile. Raises
        :class:`VoiceNotFoundError` (404), :class:`VoiceProviderAuthError` (bad key),
        :class:`VoiceProviderRequestError` (400/422, e.g. a malformed id) or
        :class:`VoiceProviderError` (anything else, or no JSON object in the reply).
        """
        response = await self._request("GET", f"/v1/voices/{_quote(voice_id)}", "voice lookup")
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise VoiceProviderError("ElevenLabs voice lookup returned no voice details")
        sharing = body.get("sharing") if isinstance(body.get("sharing"), dict) else {}
        original = sharing.get("original_voice_id")
        is_owner = body.get("is_owner")
        return ElevenLabsVoiceInfo(
            voice_id=str(body.get("voice_id") or voice_id),
            name=body.get("name") if isinstance(body.get("name"), str) else None,
            category=_category(body.get("category")),
            is_owner=is_owner if isinstance(is_owner, bool) else None,
            original_voice_id=original if isinstance(original, str) and original.strip() else None,
            description=body.get("description") if isinstance(body.get("description"), str) else None,
        )

    async def list_voices(self) -> list[ElevenLabsVoiceSummary]:
        """``GET /v1/voices``: the voices this API key can use, premade ones included."""
        response = await self._request("GET", "/v1/voices", "voice list")
        try:
            body = response.json()
        except ValueError:
            body = None
        voices = body.get("voices") if isinstance(body, dict) else None
        if not isinstance(voices, list):
            raise VoiceProviderError("ElevenLabs voice list returned no voices")
        out: list[ElevenLabsVoiceSummary] = []
        for item in voices:
            if not isinstance(item, dict) or not isinstance(item.get("voice_id"), str) or not item["voice_id"]:
                continue
            preview = item.get("preview_url")
            out.append(
                ElevenLabsVoiceSummary(
                    id=item["voice_id"],
                    name=item["name"] if isinstance(item.get("name"), str) else "",
                    category=_category(item.get("category")),
                    preview_url=preview if isinstance(preview, str) and preview.strip() else None,
                )
            )
        return out

    async def _voice_category(self, voice_id: str) -> str | None:
        """``GET /v1/voices/{voice_id}`` -> its ``category`` ("premade", "cloned", "generated", ...)."""
        response = await self._request("GET", f"/v1/voices/{_quote(voice_id)}", "voice lookup")
        try:
            category = response.json().get("category")
        except (ValueError, AttributeError):
            return None
        return category.strip().lower() if isinstance(category, str) and category.strip() else None

    async def _delete_voice(self, voice_id: str) -> None:
        await self._request("DELETE", f"/v1/voices/{_quote(voice_id)}", "voice delete")
