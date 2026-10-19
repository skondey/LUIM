"""XTTS-v2 provider (task 31.3) against httpx.MockTransport. No network, no GPU."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from ddi_ai.config.loader import load_config
from ddi_ai.voice_engine.errors import ConsentRequiredError, VoiceNotFoundError, VoiceProviderError
from ddi_ai.voice_engine.providers.base import AudioSample, SynthesisOptions
from ddi_ai.voice_engine.providers.fake import wav_bytes
from ddi_ai.voice_engine.providers.registry import default_registry
from ddi_ai.voice_engine.providers.xtts import XTTSProvider, samples_digest
from tests.unit.voice_helpers import make_consent

LATENTS = {"gpt_cond_latent": [[0.1, 0.2]], "speaker_embedding": [0.3, 0.4]}
OUT_WAV = wav_bytes(0.5, sample_rate=24_000)


class Server:
    def __init__(self, *, fail_tts: bool = False):
        self.requests: list[httpx.Request] = []
        self.fail_tts = fail_tts

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()  # multipart bodies are streamed
        self.requests.append(request)
        path = request.url.path
        if path == "/clone_speaker":
            assert b'name="wav_file"' in request.content
            return httpx.Response(200, json=LATENTS)
        if path == "/tts":
            if self.fail_tts:
                return httpx.Response(503, text="model loading")
            body = json.loads(request.content)
            assert body["gpt_cond_latent"] == LATENTS["gpt_cond_latent"]
            return httpx.Response(200, json=base64.b64encode(OUT_WAV).decode())
        if path == "/tts_stream":
            body = json.loads(request.content)
            assert body["add_wav_header"] is True
            return httpx.Response(200, content=OUT_WAV)
        if path == "/languages":
            return httpx.Response(200, json=["en", "es"])
        return httpx.Response(404)


def make(tmp_path, server):
    return XTTSProvider(base_url="http://xtts.test", cache_dir=tmp_path / "cache", transport=httpx.MockTransport(server))


async def test_clone_caches_latents_and_synthesizes(tmp_path):
    server = Server()
    provider = make(tmp_path, server)
    samples = [AudioSample(wav_bytes(1.0, sample_rate=24_000)), AudioSample(wav_bytes(1.0, sample_rate=24_000))]
    voice_id = await provider.clone_voice(samples, "Jane", make_consent())
    assert voice_id == f"xtts-{samples_digest(samples)}"
    assert (tmp_path / "cache" / f"{samples_digest(samples)}.json").is_file()

    again = await provider.clone_voice(samples, "Jane", make_consent())  # cache hit: no second server call
    assert again == voice_id
    assert [r.url.path for r in server.requests] == ["/clone_speaker"]

    result = await provider.synthesize("Hola", voice_id, SynthesisOptions(language="es"), consent=make_consent())
    assert result.format == "wav" and result.audio == OUT_WAV and result.sample_rate == 24_000
    assert json.loads(server.requests[-1].content)["language"] == "es"

    chunks = [c async for c in provider.synthesize_streaming("Hi", voice_id, consent=make_consent())]
    assert b"".join(chunks) == OUT_WAV
    assert await provider.languages() == ["en", "es"]

    await provider.delete_voice(voice_id)
    with pytest.raises(VoiceNotFoundError):
        await provider.synthesize("Hi", voice_id, consent=make_consent())
    await provider.aclose()


async def test_consent_is_required_before_any_request(tmp_path):
    server = Server()
    provider = make(tmp_path, server)
    with pytest.raises(ConsentRequiredError):
        await provider.clone_voice([wav_bytes(1.0)], "Jane", None)
    assert server.requests == []


async def test_server_errors_are_provider_errors_and_fine_tune_is_a_stub(tmp_path):
    provider = make(tmp_path, Server(fail_tts=True))
    voice_id = await provider.clone_voice([wav_bytes(1.0)], "Jane", make_consent())
    with pytest.raises(VoiceProviderError) as info:
        await provider.synthesize("Hi", voice_id, consent=make_consent())
    assert info.value.status_code == 503 and info.value.retryable
    with pytest.raises(NotImplementedError):
        await provider.fine_tune([AudioSample(wav_bytes(1.0))])


def test_registry_builds_xtts_from_config(tmp_path):
    config = load_config(
        "test", env={}, overrides={"voice": {"xtts": {"base_url": "http://gpu-box:8020/", "cache_dir": str(tmp_path)}}}
    )
    provider = default_registry.get("xtts", config=config)
    assert isinstance(provider, XTTSProvider)
    assert provider.base_url == "http://gpu-box:8020" and provider.language == "en"
