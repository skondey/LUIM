"""ElevenLabs adapter against httpx.MockTransport (task 11.2). No network."""

from __future__ import annotations

import email.utils
import json
import logging
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from ddi_ai.llm import RetryPolicy
from ddi_ai.voice_engine import (
    AudioSample,
    ConsentRequiredError,
    SynthesisOptions,
    VoiceNotFoundError,
    VoiceProviderAuthError,
    VoiceProviderConfigError,
    VoiceProviderError,
    VoiceProviderRateLimitError,
    VoiceProviderRequestError,
)
from ddi_ai.voice_engine.providers.elevenlabs import (
    ElevenLabsVoiceSummary,
    ElevenLabsProvider,
    parse_retry_after,
    sanitize_ssml,
)
from tests.unit.voice_helpers import make_consent

KEY = "el-secret-key-0123456789abcdef"
MP3 = b"ID3" + b"\x00" * 1997  # 2000 bytes of "mp3"


def make_provider(handler, **kwargs):
    requests: list[httpx.Request] = []
    sleeps: list[float] = []

    def recording(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request, len(requests))

    async def sleep(delay: float) -> None:
        sleeps.append(delay)

    provider = ElevenLabsProvider(
        KEY,
        transport=httpx.MockTransport(recording),
        sleep=sleep,
        retry_policy=RetryPolicy(jitter=False),
        **kwargs,
    )
    return provider, requests, sleeps


# ------------------------------------------------------------------ clone


async def test_clone_sends_multipart_with_all_samples():
    def handler(request, n):
        return httpx.Response(200, json={"voice_id": "voice-123", "requires_verification": False})

    provider, requests, _ = make_provider(handler)
    samples = [
        AudioSample(b"RIFF-one", "take1.wav", "audio/wav"),
        AudioSample(b"RIFF-two", "take2.wav", "audio/wav"),
    ]
    voice_id = await provider.clone_voice(samples, "Jane Teaching", make_consent(), description="lecture voice")
    await provider.aclose()

    assert voice_id == "voice-123"
    (req,) = requests
    assert req.method == "POST" and req.url.path == "/v1/voices/add"
    assert req.headers["xi-api-key"] == KEY
    assert req.headers["content-type"].startswith("multipart/form-data")
    body = req.content
    assert b'name="name"' in body and b"Jane Teaching" in body
    assert b'name="description"' in body and b"lecture voice" in body
    assert body.count(b'name="files"') == 2
    assert b'filename="take1.wav"' in body and b"RIFF-two" in body


async def test_clone_refused_without_consent_makes_no_request():
    provider, requests, _ = make_provider(lambda r, n: httpx.Response(200, json={"voice_id": "x"}))
    with pytest.raises(ConsentRequiredError):
        await provider.clone_voice([b"RIFF"], "Jane", None)
    with pytest.raises(ConsentRequiredError):
        await provider.synthesize("Hello", "voice-123", consent=make_consent(verification=None))
    await provider.aclose()
    assert requests == []


# -------------------------------------------------------------------- TTS


async def test_tts_returns_audio_bytes_and_sends_settings():
    def handler(request, n):
        return httpx.Response(200, content=MP3, headers={"content-type": "audio/mpeg"})

    provider, requests, _ = make_provider(handler, stability=0.4)
    result = await provider.synthesize(
        '<speak>Hello <prosody rate="slow">world</prosody><break time="700ms"/></speak>',
        "voice-123",
        SynthesisOptions(similarity_boost=0.9, speed=1.1),
        consent=make_consent(),
    )
    await provider.aclose()

    assert result.audio == MP3
    assert (result.format, result.sample_rate, result.mime_type) == ("mp3", 44100, "audio/mpeg")
    assert result.duration_seconds == pytest.approx(2000 * 8 / 128_000)
    (req,) = requests
    assert req.url.path == "/v1/text-to-speech/voice-123"
    assert req.url.params["output_format"] == "mp3_44100_128"
    body = json.loads(req.content)
    assert body["text"] == 'Hello world<break time="0.7s" />'
    assert body["model_id"] == "eleven_turbo_v2_5"
    assert body["voice_settings"] == {"stability": 0.4, "similarity_boost": 0.9, "style": 0.0, "speed": 1.1}


async def test_streaming_yields_chunks():
    audio = bytes(range(256)) * 40

    def handler(request, n):
        return httpx.Response(200, content=audio)

    provider, requests, _ = make_provider(handler)
    chunks = [c async for c in provider.synthesize_streaming("Hi there", "voice-9", consent=make_consent())]
    await provider.aclose()
    assert b"".join(chunks) == audio
    assert requests[0].url.path == "/v1/text-to-speech/voice-9/stream"


async def test_delete_voice():
    provider, requests, _ = make_provider(lambda r, n: httpx.Response(200, json={"status": "ok"}))
    await provider.delete_voice("voice-123")
    await provider.aclose()
    assert (requests[0].method, requests[0].url.path) == ("DELETE", "/v1/voices/voice-123")


async def test_voice_id_cannot_alter_path():
    provider, requests, _ = make_provider(lambda r, n: httpx.Response(200, content=MP3))
    await provider.synthesize("Hi", "../voices/evil", consent=make_consent())
    await provider.aclose()
    assert requests[0].url.raw_path.startswith(b"/v1/text-to-speech/..%2Fvoices%2Fevil")


# ------------------------------------------------------------- retries


async def test_429_retries_honouring_retry_after():
    def handler(request, n):
        if n <= 2:
            return httpx.Response(429, headers={"retry-after": "2"}, json={"detail": {"message": "too many"}})
        return httpx.Response(200, content=MP3)

    provider, requests, sleeps = make_provider(handler)
    result = await provider.synthesize("Hello", "voice-123", consent=make_consent())
    await provider.aclose()
    assert result.audio == MP3
    assert len(requests) == 3
    assert sleeps == [2.0, 2.0]


async def test_429_without_retry_after_uses_backoff_then_gives_up():
    provider, requests, sleeps = make_provider(lambda r, n: httpx.Response(429), max_retries=2)
    with pytest.raises(VoiceProviderRateLimitError) as info:
        await provider.synthesize("Hello", "voice-123", consent=make_consent())
    await provider.aclose()
    assert len(requests) == 3
    assert sleeps == [1.0, 2.0]  # base 1s, x2, no jitter
    assert info.value.status_code == 429


async def test_5xx_is_retried():
    def handler(request, n):
        return httpx.Response(503) if n == 1 else httpx.Response(200, content=MP3)

    provider, requests, sleeps = make_provider(handler)
    assert (await provider.synthesize("Hello", "v", consent=make_consent())).audio == MP3
    await provider.aclose()
    assert len(requests) == 2 and sleeps == [1.0]


async def test_401_fails_fast_without_leaking_key(caplog):
    def handler(request, n):
        return httpx.Response(401, json={"detail": {"status": "invalid_api_key", "message": f"Invalid key {KEY}"}})

    provider, requests, sleeps = make_provider(handler)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(VoiceProviderAuthError) as info:
            await provider.synthesize("Hello", "voice-123", consent=make_consent())
    await provider.aclose()
    assert len(requests) == 1 and sleeps == []
    assert info.value.status_code == 401
    assert "ELEVENLABS_API_KEY" in str(info.value)
    assert KEY not in str(info.value)
    assert KEY not in caplog.text
    assert KEY not in repr(provider)


async def test_422_and_404_are_not_retried():
    provider, requests, _ = make_provider(
        lambda r, n: httpx.Response(422, json={"detail": [{"loc": ["body", "text"], "msg": "field required"}]})
    )
    with pytest.raises(VoiceProviderRequestError, match="body.text: field required"):
        await provider.synthesize("Hello", "v", consent=make_consent())
    await provider.aclose()
    assert len(requests) == 1

    provider, _, _ = make_provider(lambda r, n: httpx.Response(404, json={"detail": "voice not found"}))
    with pytest.raises(VoiceNotFoundError):
        await provider.delete_voice("missing")
    await provider.aclose()


async def test_transport_errors_are_retried_then_raised():
    def handler(request, n):
        raise httpx.ConnectError("connection refused")

    provider, requests, sleeps = make_provider(handler, max_retries=1)
    with pytest.raises(VoiceProviderError, match="ConnectError"):
        await provider.synthesize("Hello", "v", consent=make_consent())
    await provider.aclose()
    assert len(requests) == 2 and sleeps == [1.0]


def test_missing_key_is_a_config_error():
    with pytest.raises(VoiceProviderConfigError, match="ELEVENLABS_API_KEY"):
        ElevenLabsProvider("")


def test_parse_retry_after():
    now = datetime(2025, 1, 1, tzinfo=UTC)
    assert parse_retry_after("3") == 3.0
    assert parse_retry_after(None) is None and parse_retry_after("soon") is None
    http_date = "Wed, 01 Jan 2025 00:00:05 GMT"
    assert parse_retry_after(http_date, now=now) == pytest.approx(5.0)
    assert parse_retry_after("100000") == 120.0  # capped
    past = email.utils.format_datetime(now - timedelta(seconds=5), usegmt=True)
    assert parse_retry_after(past, now=now) == 0.0


# ------------------------------------------------------------------- SSML


def test_sanitize_ssml_keeps_breaks_and_strips_unsupported_tags():
    text = '<?xml version="1.0"?><speak>Hello <break time="500ms"/> <emphasis level="strong">world</emphasis></speak>'
    assert sanitize_ssml(text) == 'Hello <break time="0.5s" /> world'
    assert sanitize_ssml('Wait<break time="10s"/>now') == 'Wait<break time="3.0s" />now'
    assert sanitize_ssml('a<break strength="strong"/>b') == 'a<break time="0.8s" />b'
    assert sanitize_ssml('<sub alias="World Wide Web">WWW</sub> rocks') == "World Wide Web rocks"
    assert sanitize_ssml("Use List<String> here") == "Use List<String> here"
    assert sanitize_ssml("plain text") == "plain text"


def test_sanitize_ssml_phonemes_depend_on_model():
    tag = '<phoneme alphabet="ipa" ph="ˈæktʃuəli">actually</phoneme>'
    assert sanitize_ssml(f"I {tag} agree") == "I actually agree"
    assert sanitize_ssml(f"I {tag} agree", allow_phonemes=True) == f"I {tag} agree"


async def test_list_voices_returns_id_name_category_and_preview_only():
    voices = [
        {"voice_id": "v-premade-1", "name": "Rachel", "category": "premade",
         "preview_url": "https://example.test/rachel.mp3", "labels": {"accent": "american"}},
        {"voice_id": "", "name": "no id, skipped"},
        {"voice_id": "v-cloned-2", "category": " Cloned ", "preview_url": "  "},
    ]
    provider, requests, _ = make_provider(lambda r, n: httpx.Response(200, json={"voices": voices}))
    listed = await provider.list_voices()
    assert [(q.method, q.url.path) for q in requests] == [("GET", "/v1/voices")]
    assert listed == [
        ElevenLabsVoiceSummary("v-premade-1", "Rachel", "premade", "https://example.test/rachel.mp3"),
        ElevenLabsVoiceSummary("v-cloned-2", "", "cloned", None),
    ]


async def test_list_voices_without_a_voices_list_is_a_provider_error():
    provider, _, _ = make_provider(lambda r, n: httpx.Response(200, json={"detail": "odd"}))
    with pytest.raises(VoiceProviderError, match="no voices"):
        await provider.list_voices()
