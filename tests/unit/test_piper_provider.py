"""PiperVoiceProvider tests: no real piper package, no network."""

from __future__ import annotations

import builtins
import io
import json
import wave
from pathlib import Path

import httpx
import pytest

from ddi_ai.voice_engine.errors import VoiceEngineError, VoiceNotFoundError
from ddi_ai.voice_engine.providers.base import StockVoice
from ddi_ai.voice_engine.providers.piper import PiperVoiceProvider, model_urls, parse_voice_name

VOICE = "en_US-lessac-medium"
SAMPLE_RATE = 16_000
FRAMES = 1_600


class FakePiperVoice:
    """Mimics piper-tts 1.2.x: synthesize() writes frames into a wave.Wave_write."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def synthesize(self, text, wav_file, length_scale=None, sentence_silence=None):
        self.calls.append({"text": text, "length_scale": length_scale, "sentence_silence": sentence_silence})
        wav_file.writeframes(bytes(2 * FRAMES))


class FakeLoader:
    def __init__(self) -> None:
        self.voice = FakePiperVoice()
        self.loaded: list[tuple[Path, Path]] = []

    def __call__(self, model_path: Path, config_path: Path) -> FakePiperVoice:
        self.loaded.append((model_path, config_path))
        return self.voice


def _mock_http(requests: list[str]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requests.append(url)
        if url.endswith(".onnx.json"):
            return httpx.Response(200, content=json.dumps({"audio": {"sample_rate": SAMPLE_RATE}}).encode())
        return httpx.Response(200, content=b"fake-onnx-model")

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_parse_voice_name_and_urls() -> None:
    assert parse_voice_name(VOICE) == ("en", "en_US", "lessac", "medium")
    onnx, cfg = model_urls(VOICE)
    assert onnx == (
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium.onnx"
    )
    assert cfg == onnx + ".json"


async def test_downloads_model_and_synthesizes_wav(tmp_path: Path) -> None:
    requests: list[str] = []
    http = _mock_http(requests)
    loader = FakeLoader()
    provider = PiperVoiceProvider(model_dir=tmp_path, http=http, loader=loader, length_scale=1.2)

    result = await provider.synthesize_stock("Hello there.", StockVoice(provider="piper", voice_id=VOICE))

    assert requests == list(model_urls(VOICE))
    assert (tmp_path / f"{VOICE}.onnx").read_bytes() == b"fake-onnx-model"
    assert not list(tmp_path.glob("*.tmp"))
    assert result.format == "wav"
    assert result.sample_rate == SAMPLE_RATE
    assert result.duration_seconds == pytest.approx(FRAMES / SAMPLE_RATE)
    assert result.audio[:4] == b"RIFF" and result.audio[8:12] == b"WAVE"
    with wave.open(io.BytesIO(result.audio), "rb") as r:
        assert (r.getnchannels(), r.getsampwidth(), r.getframerate(), r.getnframes()) == (1, 2, SAMPLE_RATE, FRAMES)
    assert loader.voice.calls == [{"text": "Hello there.", "length_scale": 1.2, "sentence_silence": 0.2}]

    # Second call reuses the loaded model: no new downloads or loads.
    await provider.synthesize_stock("Again.", StockVoice(provider="piper", voice_id=VOICE))
    assert len(requests) == 2 and len(loader.loaded) == 1
    await provider.aclose()
    await http.aclose()


async def test_voice_category_premade_and_unknown(tmp_path: Path) -> None:
    provider = PiperVoiceProvider(model_dir=tmp_path, loader=FakeLoader())
    assert await provider._voice_category(VOICE) == "premade"
    await provider.verify_stock_voice(StockVoice(provider="piper", voice_id=VOICE))
    with pytest.raises(VoiceNotFoundError):
        await provider._voice_category("en_GB-alan-low")


async def test_clone_refused(tmp_path: Path) -> None:
    provider = PiperVoiceProvider(model_dir=tmp_path, loader=FakeLoader())
    with pytest.raises(VoiceEngineError, match="Piper does not clone voices; use a stock voice"):
        await provider._clone_voice([], "me", description=None)
    with pytest.raises(VoiceEngineError):  # public API refuses too (consent check first)
        await provider.clone_voice([b"RIFF"], "me", consent=None)


async def test_missing_piper_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "piper" or name.startswith("piper."):
            raise ImportError("No module named 'piper'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    provider = PiperVoiceProvider(model_dir=tmp_path)  # loader=None -> real piper import
    with pytest.raises(VoiceEngineError, match=r"Piper is not installed: pip install -r requirements-voice.txt"):
        await provider.synthesize_stock("Hi.", StockVoice(provider="piper", voice_id=VOICE))
    assert not any(tmp_path.iterdir())  # failed before any download
    await provider.aclose()
