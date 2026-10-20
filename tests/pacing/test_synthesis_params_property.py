"""Property 3: pacing values reach every synthesis call (task 16.9; Req 1.3, 1.4).

Offline: the real ElevenLabsProvider against ``httpx.MockTransport`` (request
bodies are inspected) and the real PiperVoiceProvider with a fake model loader
(piper-tts 1.2.x ``synthesize`` signature), both driven through ``narrate``.
"""

from __future__ import annotations

import asyncio
import base64
import json
from array import array
from pathlib import Path

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.config.schema import PACE_PROFILES, PacingSection
from ddi_ai.pacing.profile import PRESETS, resolve_pace
from ddi_ai.visuals.beats import narrated_sentences
from ddi_ai.voice_engine.narration import narrate
from ddi_ai.voice_engine.providers.base import StockVoice, SynthesisOptions
from ddi_ai.voice_engine.providers.elevenlabs import ElevenLabsProvider
from ddi_ai.voice_engine.providers.piper import PiperVoiceProvider

PIPER_VOICE = "en_US-lessac-medium"
RATE = 16_000
TONE = array("h", [6000, -6000] * 400)  # 50 ms of sound per clip

# ------------------------------------------------------------- strategies


def _maybe(lo: float, hi: float) -> st.SearchStrategy[float | None]:
    return st.none() | st.floats(min_value=lo, max_value=hi, allow_nan=False, allow_infinity=False)


@st.composite
def pacing_sections(draw) -> PacingSection:
    """Any valid profile plus any subset of in-range overrides (bounds from PacingOverrides)."""
    candidates = {
        "elevenlabs_speed": draw(_maybe(0.70, 1.20)),
        "elevenlabs_stability": draw(_maybe(0.0, 1.0)),
        "piper_length_scale": draw(_maybe(0.50, 2.00)),
        "piper_sentence_silence": draw(_maybe(0.0, 3.0)),
        "sentence_pause_s": draw(_maybe(0.0, 0.5)),
        "section_pause_s": draw(_maybe(0.0, 1.0)),
        "speaking_rate_wpm": draw(st.none() | st.integers(min_value=90, max_value=180)),
    }
    overrides = {k: v for k, v in candidates.items() if v is not None}
    return PacingSection(profile=draw(st.sampled_from(PACE_PROFILES)), overrides=overrides)


_word = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=2, max_size=8)
_sentence = st.lists(_word, min_size=1, max_size=5).map(lambda ws: " ".join(ws).capitalize() + ".")
_narration = st.lists(_sentence, min_size=0, max_size=3).map(" ".join)


@st.composite
def scripts(draw) -> dict:
    narrations = draw(st.lists(_narration, min_size=1, max_size=3))
    script = {"sections": [{"id": f"s{i}", "narration": n} for i, n in enumerate(narrations)]}
    if not narrated_sentences(script):  # at least one synthesis call
        script["sections"][0]["narration"] = "Containers run images."
    return script


def _expected(section: PacingSection, key: str) -> float:
    value = getattr(section.overrides, key)
    return float(PRESETS[section.profile][key] if value is None else value)


# ------------------------------------------------------------- ElevenLabs


async def _narrate_elevenlabs(script: dict, pace, options: SynthesisOptions | None) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        text = json.loads(request.content)["text"]
        n = len(text)
        return httpx.Response(
            200,
            json={
                "audio_base64": base64.b64encode(TONE.tobytes()).decode(),
                "alignment": {
                    "characters": list(text),
                    "character_start_times_seconds": [0.05 * i / n for i in range(n)],
                    "character_end_times_seconds": [0.05 * (i + 1) / n for i in range(n)],
                },
            },
        )

    provider = ElevenLabsProvider(
        "el-secret-key-0123456789abcdef", transport=httpx.MockTransport(handler), output_format=f"pcm_{RATE}"
    )
    try:
        await narrate(provider, StockVoice(provider="elevenlabs", voice_id="stock-1"), script, pace, options=options)
    finally:
        await provider.aclose()
    return requests


# Caller options with stale ElevenLabs values: the Pace_Profile must win.
_caller_options = st.none() | st.builds(
    SynthesisOptions,
    speed=st.floats(min_value=0.5, max_value=2.0),
    stability=st.floats(min_value=0.0, max_value=1.0),
)


# Feature: paid-access-security-and-assistant, Property 3: Pacing values reach every synthesis call
@settings(max_examples=50, deadline=None)
@given(section=pacing_sections(), script=scripts(), options=_caller_options)
def test_every_elevenlabs_request_carries_resolved_speed_and_stability(section, script, options):
    """**Validates: Requirements 1.3**"""
    pace = resolve_pace(section)
    speed, stability = _expected(section, "elevenlabs_speed"), _expected(section, "elevenlabs_stability")
    assert (pace.elevenlabs_speed, pace.elevenlabs_stability) == (speed, stability)

    requests = asyncio.run(_narrate_elevenlabs(script, pace, options))

    assert len(requests) == len(narrated_sentences(script))
    for request in requests:
        assert request.url.path == "/v1/text-to-speech/stock-1/with-timestamps"
        settings_sent = json.loads(request.content)["voice_settings"]
        assert settings_sent["speed"] == speed
        assert settings_sent["stability"] == stability


# ------------------------------------------------------------------ Piper


@pytest.fixture(scope="module")
def piper_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    model_dir = tmp_path_factory.mktemp("piper-models")
    (model_dir / f"{PIPER_VOICE}.onnx").write_bytes(b"fake-onnx-model")
    (model_dir / f"{PIPER_VOICE}.onnx.json").write_text(
        json.dumps({"audio": {"sample_rate": RATE}}), encoding="utf-8"
    )
    return model_dir


async def _narrate_piper(model_dir: Path, script: dict, pace) -> list[dict]:
    calls: list[dict] = []

    class FakePiperVoice:  # piper-tts 1.2.x API
        def synthesize(self, text, wav_file, length_scale=None, sentence_silence=None):
            calls.append({"length_scale": length_scale, "sentence_silence": sentence_silence})
            wav_file.writeframes(TONE.tobytes())

    # Constructor defaults differ from every preset so a dropped value would show.
    provider = PiperVoiceProvider(
        voice=PIPER_VOICE,
        model_dir=model_dir,
        length_scale=0.77,
        sentence_silence=2.9,
        loader=lambda m, c: FakePiperVoice(),
    )
    try:
        await narrate(provider, StockVoice(provider="piper", voice_id=PIPER_VOICE), script, pace)
    finally:
        await provider.aclose()
    return calls


# Feature: paid-access-security-and-assistant, Property 3: Pacing values reach every synthesis call
@settings(max_examples=50, deadline=None)
@given(section=pacing_sections(), script=scripts())
def test_every_piper_call_gets_resolved_length_scale_and_sentence_silence(piper_dir, section, script):
    """**Validates: Requirements 1.4**"""
    pace = resolve_pace(section)
    expected = {
        "length_scale": _expected(section, "piper_length_scale"),
        "sentence_silence": _expected(section, "piper_sentence_silence"),
    }
    assert (pace.piper_length_scale, pace.piper_sentence_silence) == tuple(expected.values())

    calls = asyncio.run(_narrate_piper(piper_dir, script, pace))

    assert calls == [expected] * len(narrated_sentences(script))
