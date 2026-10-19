"""Pure-Python voice quality checks: WER, cosine similarity, test speaker encoder (Req 10.1-10.4)."""

from __future__ import annotations

import math

import pytest

from ddi_ai.config.schema import VoiceQuality
from ddi_ai.voice_engine.preprocessing import AudioBuffer
from ddi_ai.voice_engine.quality import (
    AutocorrelationSpeakerEncoder,
    QualityThresholds,
    VoiceQualityChecker,
    compute_wer,
    cosine_similarity,
    normalize_words,
    number_to_words,
    word_error_rate,
)

SR = 16_000


def voiced(f0: float, *, amp: float = 0.3, seconds: float = 0.5, phase: float = 0.0) -> AudioBuffer:
    """Pure-Python 'voice': fundamental plus one harmonic (no numpy needed)."""
    n = int(SR * seconds)
    samples = [
        amp * (math.sin(2 * math.pi * f0 * i / SR + phase) + 0.5 * math.sin(4 * math.pi * f0 * i / SR + phase))
        for i in range(n)
    ]
    return AudioBuffer(samples, SR)  # type: ignore[arg-type]  # list works for the pure-Python encoder


class StaticTranscriber:
    """ASR stand-in returning a fixed transcript (exercises the real WER logic)."""

    def __init__(self, text: str) -> None:
        self.text = text

    def transcribe(self, audio: AudioBuffer, *, language: str | None = None) -> str:
        return self.text


# ---------------------------------------------------------------------- WER


@pytest.mark.parametrize(
    ("ref", "hyp", "expected"),
    [
        ("the cat sat on the mat", "the cat sat on the mat", 0.0),
        ("the cat sat on the mat", "the cat sit on mat", 2 / 6),  # 1 substitution + 1 deletion
        ("a b c", "a b x c", 1 / 3),  # 1 insertion
        ("one two three four", "", 1.0),  # all deleted
        ("Hello, World!", "hello world", 0.0),  # case and punctuation ignored
        ("I have 3 apples", "i have three apples", 0.0),  # numbers spelled out
        ("It costs 1,000 dollars", "it costs one thousand dollars", 0.0),
        ("koo-ber-net-eez", "koo ber net eez", 0.0),  # hyphens split words
        ("", "", 0.0),
        ("", "noise", 1.0),
    ],
)
def test_wer_exact_values(ref: str, hyp: str, expected: float) -> None:
    assert word_error_rate(ref, hyp) == pytest.approx(expected)


def test_wer_counts_and_mismatched_words() -> None:
    result = compute_wer("deploy the kubectl manifest", "deploy the cube cuddle manifest")
    assert (result.substitutions, result.deletions, result.insertions) == (1, 0, 1)
    assert result.wer == pytest.approx(2 / 4)
    assert result.mismatched_reference_words == ("kubectl",)


def test_normalize_words_and_numbers() -> None:
    assert normalize_words("It's 3.5% of 1,000!") == [
        "its", "three", "point", "five", "percent", "of", "one", "thousand",
    ]
    assert number_to_words(0) == "zero"
    assert number_to_words(42) == "forty two"
    assert number_to_words(2024) == "two thousand twenty four"
    assert number_to_words(1_000_001) == "one million one"


def test_transcript_check_uses_spoken_or_original_text() -> None:
    spoken = "Deploy to koo-ber-net-eez today"  # what the pronunciation dictionary sent to TTS
    original = "Deploy to Kubernetes today"
    checker = VoiceQualityChecker(transcriber=StaticTranscriber("deploy to kubernetes today"), check_artifacts=False)
    audio = voiced(200)

    result = checker.check_transcript(audio, spoken, original_text=original)
    assert result.wer == 0.0 and result.passed and result.compared_to == "original"

    strict = checker.check_transcript(audio, spoken)  # spoken form only: 1 substitution + 3 deletions
    assert strict.wer == pytest.approx(4 / 7)
    assert not strict.passed


def test_wer_above_threshold_is_flagged() -> None:
    checker = VoiceQualityChecker(transcriber=StaticTranscriber("the cat sit on mat"), check_artifacts=False)
    metrics = checker.check(voiced(200), expected_text="the cat sat on the mat")
    assert metrics.wer == pytest.approx(2 / 6)
    assert not metrics.passed
    assert any(f.startswith("WER") for f in metrics.failures)
    assert metrics.skipped == ("similarity", "artifacts")


# --------------------------------------------------------------- similarity


def test_cosine_similarity_basic() -> None:
    assert cosine_similarity([1, 0], [2, 0]) == pytest.approx(1.0)
    assert cosine_similarity([1, 0], [0, 3]) == pytest.approx(0.0)
    assert cosine_similarity([1, 1], [-1, -1]) == pytest.approx(-1.0)
    assert cosine_similarity([0, 0], [1, 1]) == 0.0
    with pytest.raises(ValueError):
        cosine_similarity([1, 2], [1, 2, 3])


def test_test_encoder_same_vs_different_speaker() -> None:
    encoder = AutocorrelationSpeakerEncoder()
    enrollment = encoder.embed(voiced(200, amp=0.3))
    same = encoder.embed(voiced(200, amp=0.6, seconds=0.7, phase=1.0))
    other = encoder.embed(voiced(330, amp=0.3))

    assert encoder.embed(voiced(200, amp=0.3)) == enrollment  # deterministic
    assert cosine_similarity(enrollment, same) > 0.95
    assert cosine_similarity(enrollment, other) < 0.80


def test_checker_flags_low_similarity() -> None:
    checker = VoiceQualityChecker(encoder=AutocorrelationSpeakerEncoder(), check_artifacts=False)
    reference = checker.enrollment_embedding(voiced(200))

    assert checker.check_similarity(voiced(200, amp=0.5), reference).passed
    metrics = checker.check(voiced(330), reference_embedding=reference)
    assert metrics.similarity is not None and metrics.similarity < 0.80
    assert not metrics.passed
    assert any("speaker similarity" in f for f in metrics.failures)


def test_threshold_defaults_match_config_schema() -> None:
    q = VoiceQuality()
    t = QualityThresholds()
    assert (q.min_speaker_similarity, q.max_wer, q.max_silence_seconds, q.max_retries) == (0.80, 0.03, 3.0, 3)
    assert (t.min_similarity, t.max_wer, t.max_silence_seconds, t.max_retries) == (0.80, 0.03, 3.0, 3)
