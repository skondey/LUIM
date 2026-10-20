"""Clone sample limits: more clips than the provider accepts are merged, never dropped."""

from __future__ import annotations

import asyncio

import pytest

np = pytest.importorskip("numpy", reason="numpy (requirements-voice.txt) is required for merging clips")

from ddi_ai.voice_engine.errors import VoiceProviderRequestError  # noqa: E402
from ddi_ai.voice_engine.preprocessing import encode_wav  # noqa: E402
from ddi_ai.voice_engine.providers.base import AudioSample  # noqa: E402
from ddi_ai.voice_engine.providers.elevenlabs import ElevenLabsProvider  # noqa: E402
from ddi_ai.voice_engine.providers.fake import FakeVoiceProvider  # noqa: E402
from ddi_ai.voice_engine.sample_merge import GAP_SECONDS, merge_samples, plan_groups  # noqa: E402
from ddi_ai.voice_engine.upload import decode_pcm_wav  # noqa: E402
from ddi_ai.voice_engine.wav import wav_info  # noqa: E402
from tests.unit.voice_helpers import make_consent  # noqa: E402

RATE = 16_000


def clips(n: int, seconds: float = 2.0) -> list[AudioSample]:
    rng = np.random.default_rng(7)
    return [
        AudioSample(data=encode_wav(rng.uniform(-0.5, 0.5, int(seconds * RATE)).astype(np.float32), RATE),
                    filename=f"{i:02d}.wav")
        for i in range(n)
    ]


def frames(samples: list[AudioSample]) -> int:
    return sum(wav_info(s.data).frames for s in samples)


class RecordingProvider(FakeVoiceProvider):
    def __init__(self) -> None:
        super().__init__()
        self.received: list[AudioSample] = []

    async def _clone_voice(self, samples, name, *, description):
        self.received = list(samples)
        return await super()._clone_voice(samples, name, description=description)


def test_provider_limits():
    assert FakeVoiceProvider.max_clone_samples == 25
    assert ElevenLabsProvider.max_clone_samples == 25
    assert ElevenLabsProvider.max_clone_sample_bytes == 10_000_000
    assert ElevenLabsProvider("key", max_clone_samples=10).max_clone_samples == 10


def test_30_clips_reach_the_provider_as_at_most_25_samples_with_all_audio():
    provider = RecordingProvider()
    originals = clips(30)
    asyncio.run(provider.clone_voice(originals, "Jane", make_consent()))

    received = provider.received
    assert 1 <= len(received) <= 25
    assert all(len(s.data) <= provider.max_clone_sample_bytes for s in received)
    gaps = round(GAP_SECONDS * RATE) * (len(originals) - len(received))
    assert frames(received) == frames(originals) + gaps  # every frame kept, plus the silence gaps


def test_merged_audio_keeps_clip_order_and_content():
    originals = clips(6, seconds=1.0)
    clip_bytes = len(originals[0].data)
    # Room for exactly two clips (plus the gap) per file -> 3 merged files.
    max_bytes = 44 + 2 * (2 * RATE + round(GAP_SECONDS * RATE))
    merged = merge_samples(originals, max_samples=4, max_bytes=max_bytes, provider="test")

    assert len(merged) == 3 and all(len(s.data) <= max_bytes for s in merged)
    assert clip_bytes < max_bytes
    gap = round(GAP_SECONDS * RATE)
    for g, sample in enumerate(merged):
        x, rate = decode_pcm_wav(sample.data)
        assert rate == RATE
        a, _ = decode_pcm_wav(originals[2 * g].data)
        b, _ = decode_pcm_wav(originals[2 * g + 1].data)
        expected = np.concatenate([a, np.zeros(gap, dtype=np.float32), b])
        np.testing.assert_allclose(x, expected, atol=1e-3)


def test_25_or_fewer_samples_are_passed_unchanged():
    provider = RecordingProvider()
    originals = clips(25, seconds=0.5)
    asyncio.run(provider.clone_voice(originals, "Jane", make_consent()))
    assert provider.received == originals


def test_audio_that_cannot_fit_is_refused_not_truncated():
    originals = clips(5, seconds=1.0)
    with pytest.raises(VoiceProviderRequestError, match="approve fewer clips"):
        merge_samples(originals, max_samples=2, max_bytes=len(originals[0].data) + 10, provider="test")


def test_plan_groups_is_greedy_and_never_splits_a_clip():
    assert plan_groups([10, 10, 10, 10], gap_frames=0, max_bytes=44 + 2 * 20) == [[0, 1], [2, 3]]
    assert plan_groups([50, 5, 5], gap_frames=0, max_bytes=44 + 2 * 20) == [[0], [1, 2]]
    assert plan_groups([1, 2, 3], gap_frames=5, max_bytes=None) == [[0, 1, 2]]
