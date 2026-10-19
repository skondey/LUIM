"""Voice provider interface: consent enforcement, registry, fake provider (tasks 11.1)."""

from __future__ import annotations

import io
import wave
from datetime import timedelta

import pytest

from ddi_ai.config.loader import load_config
from ddi_ai.models.base import utc_now
from ddi_ai.models.voice import ConsentRecord, ConsentScope, LiveVerification
from ddi_ai.voice_engine import (
    FAKE_STOCK_VOICE_ID,
    AudioSample,
    ConsentRequiredError,
    FakeVoiceProvider,
    ProviderNotFoundError,
    SynthesisOptions,
    VoiceNotFoundError,
    VoiceProvider,
    VoiceProviderConfigError,
    VoiceProviderRegistry,
    default_registry,
    require_consent,
)
from ddi_ai.voice_engine.providers.elevenlabs import ElevenLabsProvider
from tests.unit.voice_helpers import make_consent

WAV = AudioSample(data=b"RIFF....WAVEfmt fake-sample", filename="a.wav")


def expired_consent() -> ConsentRecord:
    now = utc_now()
    return make_consent(signed_at=now - timedelta(days=10), expires_at=now - timedelta(days=1))


def revoked_consent() -> ConsentRecord:
    return make_consent(revoked_at=utc_now() - timedelta(hours=1))


def unverified_consent() -> ConsentRecord:
    return make_consent(verification=None)


def failed_verification_consent() -> ConsentRecord:
    now = utc_now()
    return make_consent(
        verification=LiveVerification(phrase="x y z", passed=False, similarity=0.4, verified_at=now)
    )


BAD_CONSENTS = {
    "missing": lambda: None,
    "expired": expired_consent,
    "revoked": revoked_consent,
    "unverified": unverified_consent,
    "verification failed": failed_verification_consent,
}


# ------------------------------------------------------------- interface


def test_base_provider_is_abstract():
    with pytest.raises(TypeError):
        VoiceProvider()  # type: ignore[abstract]
    for method in ("clone_voice", "synthesize", "synthesize_streaming", "delete_voice"):
        assert callable(getattr(VoiceProvider, method))


# --------------------------------------------------------------- consent


@pytest.mark.parametrize("kind", sorted(BAD_CONSENTS))
async def test_clone_refused_without_valid_consent(kind):
    provider = FakeVoiceProvider()
    with pytest.raises(ConsentRequiredError):
        await provider.clone_voice([WAV], "Jane", BAD_CONSENTS[kind]())
    assert provider.calls == []  # the adapter hook never ran


@pytest.mark.parametrize("kind", sorted(BAD_CONSENTS))
async def test_synthesize_refused_without_valid_consent(kind):
    provider = FakeVoiceProvider()
    with pytest.raises(ConsentRequiredError):
        await provider.synthesize("Hello", FAKE_STOCK_VOICE_ID, consent=BAD_CONSENTS[kind]())
    with pytest.raises(ConsentRequiredError):
        provider.synthesize_streaming("Hello", FAKE_STOCK_VOICE_ID, consent=BAD_CONSENTS[kind]())
    assert provider.calls == []


async def test_synthesize_refused_outside_consent_scope():
    provider = FakeVoiceProvider()
    consent = make_consent(scope=ConsentScope(course_ids=["docker"], uses=["narration"]))
    ok = await provider.synthesize(
        "Hi", FAKE_STOCK_VOICE_ID, SynthesisOptions(course="docker"), consent=consent
    )
    assert ok.format == "wav"
    with pytest.raises(ConsentRequiredError, match="course 'kubernetes'"):
        await provider.synthesize("Hi", FAKE_STOCK_VOICE_ID, SynthesisOptions(course="kubernetes"), consent=consent)
    with pytest.raises(ConsentRequiredError, match="use 'marketing'"):
        await provider.synthesize("Hi", FAKE_STOCK_VOICE_ID, SynthesisOptions(use="marketing"), consent=consent)


def test_require_consent_reports_reason():
    with pytest.raises(ConsentRequiredError, match="revoked"):
        require_consent(revoked_consent())
    with pytest.raises(ConsentRequiredError, match="expired"):
        require_consent(expired_consent())
    with pytest.raises(ConsentRequiredError, match="live verification"):
        require_consent(unverified_consent())
    assert require_consent(make_consent()).speaker_id == "user-1"


async def test_delete_needs_no_consent():
    provider = FakeVoiceProvider()
    voice_id = await provider.clone_voice([WAV], "Jane", make_consent())
    await provider.delete_voice(voice_id)  # revocation must always work
    with pytest.raises(VoiceNotFoundError):
        await provider.synthesize("Hi", voice_id, consent=make_consent())


# --------------------------------------------------------- fake provider


def _read_wav(data: bytes) -> tuple[int, int, int, int]:
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()


async def test_fake_provider_produces_valid_wav():
    provider = FakeVoiceProvider()
    voice_id = await provider.clone_voice([WAV, b"second-sample"], "Jane", make_consent())
    result = await provider.synthesize("Hello world, this is a test.", voice_id, consent=make_consent())
    channels, width, rate, frames = _read_wav(result.audio)
    assert (channels, width, rate) == (1, 2, 24_000)
    assert result.sample_rate == 24_000 and result.format == "wav" and result.mime_type == "audio/wav"
    assert frames == round(FakeVoiceProvider.duration_for("Hello world, this is a test.") * 24_000)
    assert result.duration_seconds == pytest.approx(frames / 24_000)
    assert any(result.audio[44:])  # a tone, not silence


async def test_fake_provider_is_deterministic():
    consent = make_consent()
    a, b = FakeVoiceProvider(), FakeVoiceProvider()
    id_a = await a.clone_voice([WAV], "Jane", consent)
    id_b = await b.clone_voice([WAV], "Jane", consent)
    assert id_a == id_b and id_a.startswith("fake-")
    r1 = await a.synthesize("Same text", id_a, consent=consent)
    r2 = await b.synthesize("Same text", id_b, consent=consent)
    other = await a.synthesize("Same text", FAKE_STOCK_VOICE_ID, consent=consent)
    assert r1.audio == r2.audio
    assert r1.audio != other.audio  # pitch depends on the voice


async def test_fake_silence_and_streaming():
    provider = FakeVoiceProvider(tone=False)
    consent = make_consent()
    full = await provider.synthesize("Quiet please " * 20, FAKE_STOCK_VOICE_ID, consent=consent)
    assert not any(full.audio[44:])
    chunks = [c async for c in provider.synthesize_streaming("Quiet please " * 20, FAKE_STOCK_VOICE_ID, consent=consent)]
    assert len(chunks) > 1 and b"".join(chunks) == full.audio


async def test_rejects_empty_input():
    provider = FakeVoiceProvider()
    with pytest.raises(ValueError):
        await provider.clone_voice([], "Jane", make_consent())
    with pytest.raises(ValueError):
        await provider.synthesize("   ", FAKE_STOCK_VOICE_ID, consent=make_consent())


# --------------------------------------------------------------- registry


def test_registry_register_and_get():
    registry = VoiceProviderRegistry()
    registry.register("fake", FakeVoiceProvider)
    provider = registry.get("Fake", tone=False)
    assert isinstance(provider, FakeVoiceProvider) and provider.tone is False
    assert "fake" in registry and registry.names() == ["fake"]
    with pytest.raises(ValueError, match="already registered"):
        registry.register("fake", FakeVoiceProvider)
    registry.register("fake", lambda **kw: FakeVoiceProvider(sample_rate=16_000), replace=True)
    assert registry.get("fake").sample_rate == 16_000


def test_registry_unknown_and_bad_factory():
    registry = VoiceProviderRegistry()
    with pytest.raises(ProviderNotFoundError, match="no voice provider registered as 'nope'"):
        registry.get("nope")
    registry.register("broken", lambda: object())
    with pytest.raises(TypeError, match="not a VoiceProvider"):
        registry.get("broken")
    with pytest.raises(ValueError):
        registry.register("Bad Name!", FakeVoiceProvider)


async def test_default_registry_builds_elevenlabs_from_config():
    assert {"fake", "elevenlabs"} <= set(default_registry.names())
    config = load_config("test", env={"ELEVENLABS_API_KEY": "el-test-key-0123456789"})
    provider = default_registry.get("elevenlabs", config=config)
    assert isinstance(provider, ElevenLabsProvider)
    assert provider.model_id == config.voice.elevenlabs.model
    assert "el-test-key" not in repr(provider)
    await provider.aclose()
    with pytest.raises(VoiceProviderConfigError, match="ELEVENLABS_API_KEY is not set"):
        default_registry.get("elevenlabs", config=load_config("test", env={}))
