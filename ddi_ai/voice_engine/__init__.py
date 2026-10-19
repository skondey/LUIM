"""Voice engine: consented voice cloning, enrollment, and narration synthesis.

* :mod:`.providers` - pluggable TTS adapters (fake, ElevenLabs) behind a registry.
* :mod:`.preprocessing` - enrollment audio cleanup (optional deps, requirements-voice.txt).
* :mod:`.pronunciation` - term -> spoken form dictionary applied before synthesis.
"""

from ddi_ai.voice_engine.errors import (
    ConsentRequiredError,
    MissingDependencyError,
    ProviderNotFoundError,
    VoiceEngineError,
    VoiceNotFoundError,
    VoiceProviderAuthError,
    VoiceProviderConfigError,
    VoiceProviderError,
    VoiceProviderRateLimitError,
    VoiceProviderRequestError,
)
from ddi_ai.voice_engine.providers import (
    FAKE_STOCK_VOICE_ID,
    AudioResult,
    AudioSample,
    FakeVoiceProvider,
    SynthesisOptions,
    VoiceProvider,
    VoiceProviderRegistry,
    default_registry,
    get_provider,
    register_provider,
    require_consent,
)
from ddi_ai.voice_engine.pronunciation import PronunciationDictionary
from ddi_ai.voice_engine.quality import (
    Artifact,
    QualityMetrics,
    QualityThresholds,
    SpeakerEncoder,
    Transcriber,
    VoiceQualityChecker,
    word_error_rate,
)
from ddi_ai.voice_engine.quality_gate import GateResult, synthesize_with_quality
from ddi_ai.voice_engine.quality_gate import QualityReport as NarrationQualityReport

__all__ = [
    "FAKE_STOCK_VOICE_ID",
    "Artifact",
    "AudioResult",
    "AudioSample",
    "ConsentRequiredError",
    "FakeVoiceProvider",
    "GateResult",
    "MissingDependencyError",
    "NarrationQualityReport",
    "PronunciationDictionary",
    "ProviderNotFoundError",
    "QualityMetrics",
    "QualityThresholds",
    "SpeakerEncoder",
    "SynthesisOptions",
    "Transcriber",
    "VoiceQualityChecker",
    "VoiceEngineError",
    "VoiceNotFoundError",
    "VoiceProvider",
    "VoiceProviderAuthError",
    "VoiceProviderConfigError",
    "VoiceProviderError",
    "VoiceProviderRateLimitError",
    "VoiceProviderRegistry",
    "VoiceProviderRequestError",
    "default_registry",
    "get_provider",
    "register_provider",
    "require_consent",
    "synthesize_with_quality",
    "word_error_rate",
]
