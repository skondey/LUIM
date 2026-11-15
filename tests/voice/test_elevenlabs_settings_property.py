# Feature: luim-advisor-and-course-creation, Property 17: Configured voice settings reach the ElevenLabs request
"""Property 17: the configured Voice_Settings reach every ElevenLabs TTS request body.

For any stability, similarity_boost and style in [0, 1] set in ``voice.elevenlabs``, and with
no Pace_Profile applied (plain ``SynthesisOptions()``, so the per-request overrides are unset),
the ``voice_settings`` object in the body that ``_tts_payload`` builds equals those three values.

The provider is built through ``ElevenLabsProvider.from_config`` from a config loaded with
``load_config("test", env={}, overrides=...)``. The key comes in through the ``secrets`` override,
so no environment variable is read. ``_tts_payload`` only builds the body, so no HTTP request is sent.

**Validates: Requirements 9.1**
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.config.loader import load_config
from ddi_ai.voice_engine.providers.base import SynthesisOptions
from ddi_ai.voice_engine.providers.elevenlabs import ElevenLabsProvider
from tests.unit.test_elevenlabs_provider import KEY  # reuse the provider test key

TEXT = "Welcome to the lesson."
UNIT = st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False)


@settings(max_examples=100, deadline=None)
@given(stability=UNIT, similarity_boost=UNIT, style=UNIT)
def test_configured_voice_settings_reach_tts_body(stability, similarity_boost, style):
    config = load_config(
        "test",
        env={},
        overrides={
            "secrets": {"elevenlabs_api_key": KEY},
            "voice": {
                "elevenlabs": {
                    "stability": stability,
                    "similarity_boost": similarity_boost,
                    "style": style,
                }
            },
        },
    )
    provider = ElevenLabsProvider.from_config(config)

    body, _params = provider._tts_payload(TEXT, SynthesisOptions())

    assert body["voice_settings"] == {
        "stability": stability,
        "similarity_boost": similarity_boost,
        "style": style,
    }
