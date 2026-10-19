"""Quality gate retries and the per-course quality report (Req 10.1-10.5, 22.5)."""

from __future__ import annotations

import asyncio
import json
import math

import pytest

from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.voice_engine.preprocessing import AudioBuffer
from ddi_ai.voice_engine.quality import AutocorrelationSpeakerEncoder, QualityThresholds, VoiceQualityChecker
from ddi_ai.voice_engine.quality_gate import QualityReport, synthesize_with_quality

SR = 16_000


def voiced(f0: float, *, amp: float = 0.3, seconds: float = 0.5) -> AudioBuffer:
    n = int(SR * seconds)
    samples = [
        amp * (math.sin(2 * math.pi * f0 * i / SR) + 0.5 * math.sin(4 * math.pi * f0 * i / SR)) for i in range(n)
    ]
    return AudioBuffer(samples, SR)  # type: ignore[arg-type]


ENROLLED = voiced(200)
IMPOSTOR = voiced(330)  # "wrong speaker" output: similarity well below 0.80


def make_checker(max_retries: int = 3) -> VoiceQualityChecker:
    return VoiceQualityChecker(
        encoder=AutocorrelationSpeakerEncoder(),
        thresholds=QualityThresholds(max_retries=max_retries),
        check_artifacts=False,
    )


class ScriptedSynth:
    """Returns the given outputs in order and records the seeds it was called with."""

    def __init__(self, *outputs: AudioBuffer) -> None:
        self.outputs = list(outputs)
        self.seeds: list[int | None] = []

    async def __call__(self, text: str, seed: int | None = None) -> AudioBuffer:
        self.seeds.append(seed)
        return self.outputs[min(len(self.seeds), len(self.outputs)) - 1]


def test_retries_until_checks_pass() -> None:
    checker = make_checker()
    reference = checker.enrollment_embedding(ENROLLED)
    synth = ScriptedSynth(IMPOSTOR, IMPOSTOR, voiced(200, amp=0.5))

    result = asyncio.run(synthesize_with_quality(synth, "Hello there", reference, checker=checker, lesson_id="l1"))

    assert result.attempts == 3
    assert result.passed and not result.needs_review
    assert synth.seeds == [1, 2, 3]  # a new seed on every retry
    assert result.seed == 3
    assert [h.metrics.passed for h in result.history] == [False, False, True]


def test_exceeding_max_retries_returns_flagged_result() -> None:
    checker = make_checker(max_retries=2)
    reference = checker.enrollment_embedding(ENROLLED)
    synth = ScriptedSynth(IMPOSTOR)

    result = asyncio.run(synthesize_with_quality(synth, "Hello there", reference, checker=checker))

    assert result.attempts == 3  # first attempt + 2 retries
    assert not result.passed and result.needs_review
    assert result.audio is IMPOSTOR
    assert any("speaker similarity" in f for f in result.metrics.failures)


def test_sync_function_without_seed_parameter() -> None:
    checker = make_checker()
    reference = checker.enrollment_embedding(ENROLLED)
    calls: list[str] = []

    def synth(text: str) -> AudioBuffer:
        calls.append(text)
        return ENROLLED

    result = asyncio.run(synthesize_with_quality(synth, "Hi", reference, checker=checker))
    assert result.attempts == 1 and result.passed and result.seed is None
    assert calls == ["Hi"]


def test_negative_retries_rejected() -> None:
    with pytest.raises(ValueError):
        asyncio.run(synthesize_with_quality(lambda t: ENROLLED, "Hi", None, checker=make_checker(), max_retries=-1))


def test_quality_report_saved_as_json_and_markdown(tmp_path) -> None:
    checker = make_checker(max_retries=0)
    reference = checker.enrollment_embedding(ENROLLED)
    good = asyncio.run(synthesize_with_quality(lambda t: ENROLLED, "One", reference, checker=checker))
    bad = asyncio.run(synthesize_with_quality(lambda t: IMPOSTOR, "Two", reference, checker=checker))

    report = QualityReport("intro-course", thresholds=checker.thresholds)
    report.add("s01e01", good, title="Welcome")
    report.add("s01e02", bad, title="Setup")
    storage = LocalFileStorage(tmp_path)
    json_key, md_key = report.save(storage)

    assert json_key == "courses/intro-course/narration/quality_report.json"
    assert md_key == "courses/intro-course/narration/quality_report.md"
    data = json.loads(storage.read_bytes(json_key))
    assert data["passed"] is False
    assert data["summary"]["lessons"] == 2 and data["summary"]["flagged"] == 1
    assert [lesson["needs_review"] for lesson in data["lessons"]] == [False, True]
    md = storage.read_bytes(md_key).decode("utf-8")
    assert "NEEDS REVIEW" in md and "Setup" in md and "speaker similarity" in md


def test_report_rejects_unsafe_slug() -> None:
    with pytest.raises(ValueError):
        QualityReport("../escape")
