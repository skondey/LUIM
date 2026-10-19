"""Voice provider adapters (Req 9.1, 9.2). ElevenLabs is imported lazily via the registry."""

from ddi_ai.voice_engine.providers.base import (
    AudioResult,
    AudioSample,
    StockVoice,
    SynthesisOptions,
    VoiceProvider,
    require_consent,
)
from ddi_ai.voice_engine.providers.fake import FAKE_STOCK_VOICE_ID, FakeVoiceProvider
from ddi_ai.voice_engine.providers.registry import (
    VoiceProviderRegistry,
    default_registry,
    get_provider,
    register_provider,
)

__all__ = [
    "FAKE_STOCK_VOICE_ID",
    "AudioResult",
    "AudioSample",
    "FakeVoiceProvider",
    "StockVoice",
    "SynthesisOptions",
    "VoiceProvider",
    "VoiceProviderRegistry",
    "default_registry",
    "get_provider",
    "register_provider",
    "require_consent",
]
