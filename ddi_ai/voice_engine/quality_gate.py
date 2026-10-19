"""Quality gate around narration synthesis (Req 10.1-10.5, 22.1-22.5).

:func:`synthesize_with_quality` synthesizes a narration, runs
:class:`~ddi_ai.voice_engine.quality.VoiceQualityChecker` on the result and
retries (with a different seed when the synthesis function accepts one) up to
``max_retries`` times. When every attempt fails it does **not** raise: it
returns the best attempt with ``needs_review=True`` so the lesson can be
flagged for human review and publication blocked (Req 22.5).

:class:`QualityReport` aggregates per-lesson results for a course and writes
``courses/<slug>/narration/quality_report.json`` plus a Markdown summary.

Usage from the voice producer::

    result = await synthesize_with_quality(
        lambda text, seed: provider.synthesize(text, voice_id, replace(options, seed=seed), consent=consent),
        spoken_text,
        reference_embedding,
        checker=checker,
        original_text=script_text,
        lesson_id=lesson.id,
    )
    report.add(lesson.id, result, title=lesson.title)
"""

from __future__ import annotations

import inspect
import json
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ddi_ai.models.base import utc_now
from ddi_ai.storage.files import FileStorage
from ddi_ai.voice_engine.preprocessing import AudioBuffer, _require, decode_audio
from ddi_ai.voice_engine.providers.base import AudioResult
from ddi_ai.voice_engine.quality import QualityMetrics, QualityThresholds, VoiceQualityChecker

logger = logging.getLogger(__name__)

SynthOutput = AudioResult | AudioBuffer | bytes
SynthesizeFn = Callable[..., SynthOutput | Awaitable[SynthOutput]]
Decoder = Callable[[Any], AudioBuffer]

_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
REPORT_JSON = "quality_report.json"
REPORT_MD = "quality_report.md"


# ------------------------------------------------------------------ decoding


def to_audio_buffer(output: Any) -> AudioBuffer:
    """Decode a synthesis result (AudioBuffer, AudioResult or encoded bytes) to mono float samples."""
    if isinstance(output, AudioBuffer):
        return output
    if isinstance(output, AudioResult):
        if output.format == "pcm":  # raw 16-bit little-endian mono
            np = _require("numpy", "numpy", "decoding PCM narration")
            samples = np.frombuffer(output.audio, dtype="<i2").astype(np.float32) / 32768.0
            return AudioBuffer(samples, output.sample_rate)
        if output.format == "ulaw":
            raise ValueError("u-law audio is not supported by the quality checks; request wav, pcm or mp3")
        return decode_audio(output.audio)
    if isinstance(output, (bytes, bytearray, memoryview)):
        return decode_audio(bytes(output))
    raise TypeError(f"unsupported synthesis output type: {type(output).__name__}")


def _accepts_seed(fn: Callable[..., Any]) -> bool:
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == "seed" or p.kind is inspect.Parameter.VAR_KEYWORD for p in params)


# ------------------------------------------------------------------- results


@dataclass(frozen=True)
class AttemptRecord:
    attempt: int
    seed: int | None
    metrics: QualityMetrics

    def to_dict(self) -> dict[str, Any]:
        return {"attempt": self.attempt, "seed": self.seed, **self.metrics.to_dict()}


@dataclass(frozen=True)
class GateResult:
    """Chosen attempt: the first that passed, otherwise the best failing one."""

    audio: AudioBuffer
    output: Any  # what synthesize_fn returned for the chosen attempt (e.g. AudioResult to store)
    metrics: QualityMetrics
    attempts: int  # synthesis calls made
    seed: int | None
    history: tuple[AttemptRecord, ...]
    lesson_id: str | None = None

    @property
    def passed(self) -> bool:
        return self.metrics.passed

    @property
    def needs_review(self) -> bool:
        return not self.metrics.passed

    def to_dict(self) -> dict[str, Any]:
        return {
            "lesson_id": self.lesson_id,
            "passed": self.passed,
            "needs_review": self.needs_review,
            "attempts": self.attempts,
            "seed": self.seed,
            "metrics": self.metrics.to_dict(),
            "history": [h.to_dict() for h in self.history],
        }


def _rank(metrics: QualityMetrics) -> tuple[float, ...]:
    """Lower is better: fewest failures, then similarity, WER, worst artifact."""
    worst = max((a.severity for a in metrics.artifacts), default=0.0)
    return (
        len(metrics.failures),
        -(metrics.similarity if metrics.similarity is not None else 0.0),
        metrics.wer if metrics.wer is not None else 0.0,
        worst,
    )


def _log_attempt(lesson_id: str | None, record: AttemptRecord, total: int) -> None:
    m = record.metrics
    logger.info(
        "voice quality lesson=%s attempt=%d/%d seed=%s passed=%s similarity=%s wer=%s artifacts=%d",
        lesson_id or "-",
        record.attempt,
        total,
        record.seed,
        m.passed,
        "n/a" if m.similarity is None else f"{m.similarity:.3f}",
        "n/a" if m.wer is None else f"{m.wer:.3f}",
        len(m.artifacts),
        extra={"voice_quality": {"lesson_id": lesson_id, **record.to_dict()}},
    )


# ---------------------------------------------------------------------- gate


async def synthesize_with_quality(
    synthesize_fn: SynthesizeFn,
    text: str,
    reference_embedding: Sequence[float] | None,
    *,
    checker: VoiceQualityChecker,
    original_text: str | None = None,
    max_retries: int | None = None,
    vary_seed: bool | None = None,
    base_seed: int = 1,
    decoder: Decoder = to_audio_buffer,
    lesson_id: str | None = None,
) -> GateResult:
    """Synthesize ``text`` and retry until the quality checks pass.

    Args:
        synthesize_fn: ``fn(text)`` or ``fn(text, seed=...)``, sync or async,
            returning an AudioResult, AudioBuffer or encoded audio bytes.
        text: the text sent to TTS (pronunciation dictionary already applied);
            it is the WER reference.
        reference_embedding: enrollment speaker embedding; ``None`` skips the
            similarity check.
        original_text: the script before pronunciation rewriting, also accepted
            as a WER reference.
        max_retries: retries after the first attempt; default from the
            checker's thresholds (``voice.quality.max_retries``).
        vary_seed: pass ``seed=base_seed + attempt - 1`` to ``synthesize_fn``.
            ``None`` auto-detects a ``seed`` parameter.

    Synthesis errors propagate (the caller's provider fallback handles them);
    failing quality never raises - see :attr:`GateResult.needs_review`.
    """
    retries = checker.thresholds.max_retries if max_retries is None else max_retries
    if retries < 0:
        raise ValueError("max_retries must be >= 0")
    use_seed = _accepts_seed(synthesize_fn) if vary_seed is None else vary_seed
    total = retries + 1

    tried: list[tuple[AttemptRecord, AudioBuffer, Any]] = []
    for attempt in range(1, total + 1):
        seed = base_seed + attempt - 1 if use_seed else None
        output = synthesize_fn(text, seed=seed) if use_seed else synthesize_fn(text)
        if inspect.isawaitable(output):
            output = await output
        audio = decoder(output)
        metrics = checker.check(
            audio, expected_text=text, original_text=original_text, reference_embedding=reference_embedding
        )
        record = AttemptRecord(attempt, seed, metrics)
        _log_attempt(lesson_id, record, total)
        tried.append((record, audio, output))
        if metrics.passed:
            break

    history = tuple(r for r, _, _ in tried)
    best, audio, output = tried[-1] if tried[-1][0].metrics.passed else min(tried, key=lambda t: _rank(t[0].metrics))
    if not best.metrics.passed:
        logger.warning(
            "voice quality lesson=%s failed after %d attempts, flagged for human review: %s",
            lesson_id or "-",
            len(tried),
            "; ".join(best.metrics.failures),
            extra={"voice_quality": {"lesson_id": lesson_id, "needs_review": True, **best.to_dict()}},
        )
    return GateResult(
        audio=audio,
        output=output,
        metrics=best.metrics,
        attempts=len(tried),
        seed=best.seed,
        history=history,
        lesson_id=lesson_id,
    )


# -------------------------------------------------------------------- report


@dataclass(frozen=True)
class LessonQualityEntry:
    lesson_id: str
    title: str | None
    passed: bool
    attempts: int
    seed: int | None
    metrics: QualityMetrics
    audio_key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "lesson_id": self.lesson_id,
            "title": self.title,
            "passed": self.passed,
            "needs_review": not self.passed,
            "attempts": self.attempts,
            "seed": self.seed,
            "audio_key": self.audio_key,
            "metrics": self.metrics.to_dict(),
        }


class QualityReport:
    """Per-course narration quality report (Req 22.1-22.5)."""

    def __init__(
        self,
        course_slug: str,
        *,
        thresholds: QualityThresholds | None = None,
        generated_at: datetime | None = None,
    ) -> None:
        if not isinstance(course_slug, str) or not _SLUG.match(course_slug) or ".." in course_slug:
            raise ValueError(f"invalid course slug: {course_slug!r}")
        self.course_slug = course_slug
        self.thresholds = thresholds or QualityThresholds()
        self.generated_at = generated_at
        self._entries: dict[str, LessonQualityEntry] = {}

    def add(
        self, lesson_id: str, result: GateResult, *, title: str | None = None, audio_key: str | None = None
    ) -> LessonQualityEntry:
        """Record a lesson's result; re-adding a lesson replaces its entry."""
        entry = LessonQualityEntry(
            lesson_id=lesson_id,
            title=title,
            passed=result.passed,
            attempts=result.attempts,
            seed=result.seed,
            metrics=result.metrics,
            audio_key=audio_key,
        )
        self._entries[lesson_id] = entry
        return entry

    @property
    def entries(self) -> list[LessonQualityEntry]:
        return list(self._entries.values())

    @property
    def flagged(self) -> list[LessonQualityEntry]:
        return [e for e in self._entries.values() if not e.passed]

    @property
    def passed(self) -> bool:
        """True when every recorded lesson passed (publication may proceed, Req 22.5)."""
        return all(e.passed for e in self._entries.values())

    def summary(self) -> dict[str, Any]:
        entries = self.entries
        sims = [e.metrics.similarity for e in entries if e.metrics.similarity is not None]
        wers = [e.metrics.wer for e in entries if e.metrics.wer is not None]
        return {
            "lessons": len(entries),
            "passed": sum(e.passed for e in entries),
            "flagged": len(self.flagged),
            "total_attempts": sum(e.attempts for e in entries),
            "min_similarity": round(min(sims), 4) if sims else None,
            "mean_similarity": round(sum(sims) / len(sims), 4) if sims else None,
            "max_wer": round(max(wers), 4) if wers else None,
            "mean_wer": round(sum(wers) / len(wers), 4) if wers else None,
            "artifacts": sum(len(e.metrics.artifacts) for e in entries),
        }

    def to_dict(self) -> dict[str, Any]:
        t = self.thresholds
        return {
            "version": 1,
            "course": self.course_slug,
            "generated_at": (self.generated_at or utc_now()).isoformat(),
            "passed": self.passed,
            "thresholds": {
                "min_similarity": t.min_similarity,
                "max_wer": t.max_wer,
                "max_silence_seconds": t.max_silence_seconds,
                "max_volume_jump_db": t.max_volume_jump_db,
                "max_retries": t.max_retries,
            },
            "summary": self.summary(),
            "lessons": [e.to_dict() for e in self.entries],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)

    def to_markdown(self) -> str:
        s = self.summary()
        t = self.thresholds
        status = "PASSED" if self.passed else "NEEDS REVIEW"
        lines = [
            f"# Narration quality report: {self.course_slug}",
            "",
            f"Status: {status} ({s['passed']}/{s['lessons']} lessons passed, {s['total_attempts']} synthesis attempts)",
            "",
            f"Thresholds: similarity >= {t.min_similarity:.2f}, WER <= {t.max_wer:.1%}, "
            f"silence <= {t.max_silence_seconds:g}s, volume jump <= {t.max_volume_jump_db:g} dB",
            "",
            "| Lesson | Result | Attempts | Similarity | WER | Artifacts |",
            "|---|---|---|---|---|---|",
        ]
        for e in self.entries:
            m = e.metrics
            name = (e.title or e.lesson_id).replace("|", "\\|")
            lines.append(
                f"| {name} | {'pass' if e.passed else 'REVIEW'} | {e.attempts} | "
                f"{'n/a' if m.similarity is None else f'{m.similarity:.3f}'} | "
                f"{'n/a' if m.wer is None else f'{m.wer:.1%}'} | {len(m.artifacts)} |"
            )
        if self.flagged:
            lines += ["", "## Flagged for human review", ""]
            for e in self.flagged:
                lines.append(f"- {e.title or e.lesson_id}: " + "; ".join(e.metrics.failures))
        return "\n".join(lines) + "\n"

    def keys(self) -> tuple[str, str]:
        base = f"courses/{self.course_slug}/narration"
        return f"{base}/{REPORT_JSON}", f"{base}/{REPORT_MD}"

    def save(self, storage: FileStorage) -> tuple[str, str]:
        """Write the JSON report and Markdown summary; return their storage keys."""
        json_key, md_key = self.keys()
        saved_json = storage.save(json_key, self.to_json().encode("utf-8"))
        saved_md = storage.save(md_key, self.to_markdown().encode("utf-8"))
        logger.info(
            "voice quality report course=%s passed=%s flagged=%d",
            self.course_slug,
            self.passed,
            len(self.flagged),
            extra={"voice_quality_report": self.summary()},
        )
        return saved_json, saved_md
