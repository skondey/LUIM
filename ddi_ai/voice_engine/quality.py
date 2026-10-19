"""Narration quality verification (Req 10.1-10.5, 22.1-22.3).

Three independent checks, combined by :class:`VoiceQualityChecker`:

* **Speaker similarity** (Req 10.1/10.2) - cosine similarity between the
  enrollment embedding and the embedding of the synthesized audio, through a
  pluggable :class:`SpeakerEncoder`. Default: :class:`ResemblyzerEncoder`
  (optional dependency). :class:`AutocorrelationSpeakerEncoder` is a
  deterministic, dependency-free encoder for tests and offline runs; it is
  *not* a real speaker-verification model.
* **Transcript check** (Req 10.3) - ASR through a pluggable
  :class:`Transcriber` (default :class:`FasterWhisperTranscriber`, optional
  dependency) and Word Error Rate computed in pure Python
  (:func:`compute_wer`). The reference is the text actually sent to TTS (after
  the pronunciation dictionary rewrote terms into spoken forms); when the
  original script is also given the lower WER of the two is used, because ASR
  may write either "Kubernetes" or "koo ber net eez".
* **Artifact detection** (Req 10.5) - clicks, long silences, volume jumps and
  truncated endings on numpy arrays (:func:`detect_artifacts`, numpy only).

Optional packages are imported lazily; a missing one raises
:class:`~ddi_ai.voice_engine.errors.MissingDependencyError`.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from ddi_ai.voice_engine.preprocessing import AudioBuffer, _require

if TYPE_CHECKING:
    import numpy as np

    from ddi_ai.config.schema import AppConfig

ArtifactKind = Literal["click", "long_silence", "volume_jump", "truncated_ending"]
ASR_SAMPLE_RATE = 16_000


def _numpy(purpose: str) -> Any:
    return _require("numpy", "numpy", purpose)


# ---------------------------------------------------------------- thresholds


@dataclass(frozen=True)
class QualityThresholds:
    """Pass/fail limits. Defaults match ``voice.quality`` in config/base.yaml."""

    min_similarity: float = 0.80
    max_wer: float = 0.03
    max_silence_seconds: float = 3.0
    max_volume_jump_db: float = 15.0
    max_retries: int = 3  # retries after the first attempt (total attempts = 1 + max_retries)
    # Artifacts at or above this severity fail the check. Every detected
    # artifact exceeds its detection threshold, so it scores > 0.5.
    artifact_fail_severity: float = 0.5

    @classmethod
    def from_config(cls, config: AppConfig, **overrides: Any) -> QualityThresholds:
        q = config.voice.quality
        values: dict[str, Any] = {
            "min_similarity": q.min_speaker_similarity,
            "max_wer": q.max_wer,
            "max_silence_seconds": q.max_silence_seconds,
            "max_volume_jump_db": q.max_volume_jump_db,
            "max_retries": q.max_retries if q.auto_retry else 0,
        }
        values.update(overrides)
        return cls(**values)


# --------------------------------------------------------------------- WER

_ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen"
).split()
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_SCALES = ((10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (1000, "thousand"))

_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u02bc": "'"})
_THOUSANDS_SEP = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_DECIMAL = re.compile(r"(\d+)\.(\d+)")
_INTEGER = re.compile(r"\d+")
_NON_WORD = re.compile(r"[^\w\s']|_")


def number_to_words(n: int) -> str:
    """Spell a non-negative integer in English words (no "and"): 125 -> "one hundred twenty five"."""
    if n < 0:
        return "minus " + number_to_words(-n)
    if n < 20:
        return _ONES[n]
    if n < 100:
        tens, rest = divmod(n, 10)
        return _TENS[tens] + (f" {_ONES[rest]}" if rest else "")
    if n < 1000:
        hundreds, rest = divmod(n, 100)
        return f"{_ONES[hundreds]} hundred" + (f" {number_to_words(rest)}" if rest else "")
    for scale, name in _SCALES:
        if n >= scale:
            head, rest = divmod(n, scale)
            return f"{number_to_words(head)} {name}" + (f" {number_to_words(rest)}" if rest else "")
    raise AssertionError("unreachable")  # pragma: no cover


def _decimal_words(m: re.Match[str]) -> str:
    digits = " ".join(_ONES[int(d)] for d in m.group(2))
    return f" {number_to_words(int(m.group(1)))} point {digits} "


def normalize_words(text: str) -> list[str]:
    """Words used for WER: casefolded, punctuation stripped, numbers spelled out.

    ``"It's 3.5% of 1,000!"`` -> ``["its", "three", "point", "five", "percent", "of", "one", "thousand"]``.
    Hyphens and slashes split words, so "koo-ber-net-eez" and "koo ber net eez" compare equal.
    """
    t = unicodedata.normalize("NFKC", text).casefold().translate(_QUOTES)
    t = t.replace("%", " percent ").replace("&", " and ")
    t = _THOUSANDS_SEP.sub("", t)
    t = _DECIMAL.sub(_decimal_words, t)
    t = _INTEGER.sub(lambda m: f" {number_to_words(int(m.group(0)))} ", t)
    t = _NON_WORD.sub(" ", t).replace("'", "")
    return t.split()


@dataclass(frozen=True)
class WordError:
    op: Literal["substitution", "deletion", "insertion"]
    reference: str | None
    hypothesis: str | None


@dataclass(frozen=True)
class WERResult:
    wer: float
    substitutions: int
    deletions: int
    insertions: int
    reference_words: int
    errors: tuple[WordError, ...] = ()

    @property
    def mismatched_reference_words(self) -> tuple[str, ...]:
        """Script words the ASR did not hear correctly (candidates for pronunciation fixes, Req 10.4)."""
        return tuple(e.reference for e in self.errors if e.reference is not None)


def compute_wer(reference: str | Sequence[str], hypothesis: str | Sequence[str]) -> WERResult:
    """Word Error Rate = (S + D + I) / N via word-level Levenshtein alignment.

    Strings are normalized with :func:`normalize_words`; word sequences are used as-is.
    An empty reference gives 0.0 for an empty hypothesis and 1.0 otherwise.
    """
    ref = normalize_words(reference) if isinstance(reference, str) else list(reference)
    hyp = normalize_words(hypothesis) if isinstance(hypothesis, str) else list(hypothesis)
    n, m = len(ref), len(hyp)

    dist = [[0] * (m + 1) for _ in range(n + 1)]
    for j in range(m + 1):
        dist[0][j] = j
    for i in range(1, n + 1):
        row, prev, word = dist[i], dist[i - 1], ref[i - 1]
        row[0] = i
        for j in range(1, m + 1):
            cost = 0 if word == hyp[j - 1] else 1
            row[j] = min(prev[j - 1] + cost, prev[j] + 1, row[j - 1] + 1)

    errors: list[WordError] = []
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and dist[i][j] == dist[i - 1][j - 1] + (ref[i - 1] != hyp[j - 1]):
            if ref[i - 1] != hyp[j - 1]:
                errors.append(WordError("substitution", ref[i - 1], hyp[j - 1]))
            i, j = i - 1, j - 1
        elif i > 0 and dist[i][j] == dist[i - 1][j] + 1:
            errors.append(WordError("deletion", ref[i - 1], None))
            i -= 1
        else:
            errors.append(WordError("insertion", None, hyp[j - 1]))
            j -= 1
    errors.reverse()

    subs = sum(e.op == "substitution" for e in errors)
    dels = sum(e.op == "deletion" for e in errors)
    ins = sum(e.op == "insertion" for e in errors)
    wer = (subs + dels + ins) / n if n else (0.0 if m == 0 else 1.0)
    return WERResult(wer, subs, dels, ins, n, tuple(errors))


def word_error_rate(reference: str | Sequence[str], hypothesis: str | Sequence[str]) -> float:
    return compute_wer(reference, hypothesis).wer


# -------------------------------------------------------------- similarity


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity in [-1, 1]; 0.0 when either vector is all zeros."""
    va = [float(x) for x in a]
    vb = [float(x) for x in b]
    if len(va) != len(vb):
        raise ValueError(f"embedding sizes differ: {len(va)} != {len(vb)}")
    na = math.sqrt(sum(x * x for x in va))
    nb = math.sqrt(sum(x * x for x in vb))
    if na == 0.0 or nb == 0.0:
        return 0.0
    dot = sum(x * y for x, y in zip(va, vb, strict=True))
    return max(-1.0, min(1.0, dot / (na * nb)))


@runtime_checkable
class SpeakerEncoder(Protocol):
    """Maps audio to a fixed-size speaker embedding."""

    def embed(self, audio: AudioBuffer) -> Sequence[float]: ...


@runtime_checkable
class Transcriber(Protocol):
    """Speech-to-text for the WER check."""

    def transcribe(self, audio: AudioBuffer, *, language: str | None = None) -> str: ...


class AutocorrelationSpeakerEncoder:
    """Deterministic, dependency-free "speaker" embedding for tests and offline runs.

    The embedding is the normalized autocorrelation at fixed lags, averaged over
    a few non-silent blocks. It captures pitch/timbre periodicity: the same
    voiced signal at a different loudness or length embeds (almost) identically,
    a different pitch embeds far away. It is not a speaker-verification model.
    """

    def __init__(self, *, lags: Sequence[int] | None = None, block: int = 2048, blocks: int = 4) -> None:
        self.lags = tuple(lags) if lags is not None else tuple(range(8, 520, 8))
        self.block = block
        self.blocks = blocks

    def embed(self, audio: AudioBuffer) -> list[float]:
        raw = audio.samples
        x = [float(v) for v in (raw.tolist() if hasattr(raw, "tolist") else raw)]
        span = self.block + max(self.lags)
        if len(x) < span:
            x = x + [0.0] * (span - len(x))
        starts = (
            [0]
            if self.blocks <= 1
            else [round(k * (len(x) - span) / (self.blocks - 1)) for k in range(self.blocks)]
        )
        acc = [0.0] * len(self.lags)
        used = 0
        for s in starts:
            seg = x[s : s + span]
            energy = sum(v * v for v in seg[: self.block])
            if energy <= 1e-9:
                continue
            for k, lag in enumerate(self.lags):
                acc[k] += sum(seg[n] * seg[n + lag] for n in range(self.block)) / energy
            used += 1
        return [v / used for v in acc] if used else acc


class ResemblyzerEncoder:
    """Speaker embeddings with resemblyzer's GE2E ``VoiceEncoder`` (optional dependency)."""

    def __init__(self, *, device: str | None = None) -> None:
        self.device = device
        self._encoder: Any = None

    def _module(self) -> Any:
        return _require("resemblyzer", "resemblyzer", "speaker similarity checks")

    def embed(self, audio: AudioBuffer) -> list[float]:
        mod = self._module()
        np = _numpy("speaker similarity checks")
        if self._encoder is None:
            self._encoder = mod.VoiceEncoder(device=self.device) if self.device else mod.VoiceEncoder()
        wav = mod.preprocess_wav(np.asarray(audio.samples, dtype=np.float32), source_sr=audio.sample_rate)
        return [float(v) for v in self._encoder.embed_utterance(wav)]


class FasterWhisperTranscriber:
    """Local ASR with faster-whisper (optional dependency; model downloaded on first use)."""

    def __init__(
        self,
        model_size: str = "small",
        *,
        device: str = "cpu",
        compute_type: str = "int8",
        beam_size: int = 5,
        language: str | None = "en",
    ) -> None:
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.beam_size = beam_size
        self.language = language
        self._model: Any = None

    def transcribe(self, audio: AudioBuffer, *, language: str | None = None) -> str:
        fw = _require("faster_whisper", "faster-whisper", "ASR transcription checks")
        np = _numpy("ASR transcription checks")
        if self._model is None:
            self._model = fw.WhisperModel(self.model_size, device=self.device, compute_type=self.compute_type)
        samples = np.asarray(audio.samples, dtype=np.float32)
        if audio.sample_rate != ASR_SAMPLE_RATE:
            from ddi_ai.voice_engine.preprocessing import resample  # librosa

            samples = resample(samples, audio.sample_rate, ASR_SAMPLE_RATE)
        segments, _info = self._model.transcribe(
            samples, language=language or self.language, beam_size=self.beam_size
        )
        return " ".join(seg.text.strip() for seg in segments).strip()


# --------------------------------------------------------------- artifacts


@dataclass(frozen=True)
class Artifact:
    kind: ArtifactKind
    start_s: float
    end_s: float
    severity: float  # 0-1; > 0.5 means the detection threshold was exceeded
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "start_s": round(self.start_s, 3),
            "end_s": round(self.end_s, 3),
            "severity": round(self.severity, 3),
            "detail": self.detail,
        }


@dataclass(frozen=True)
class ArtifactOptions:
    max_silence_seconds: float = 3.0
    silence_db: float = -50.0  # frame RMS below this (dBFS) is silence
    silence_frame_seconds: float = 0.05
    click_ratio: float = 10.0  # sample jump vs local RMS of sample differences
    click_min_jump: float = 0.1  # absolute sample-to-sample jump (full scale = 1.0)
    click_window_seconds: float = 0.05
    volume_window_seconds: float = 0.2
    volume_context_windows: int = 2  # windows averaged on each side of a boundary
    max_volume_jump_db: float = 15.0
    tail_seconds: float = 0.02
    truncation_margin_db: float = 6.0  # tail within this many dB of the preceding speech level
    truncation_context_seconds: float = 0.5  # audio before the tail used as the speech level

    @classmethod
    def from_thresholds(cls, t: QualityThresholds, **overrides: Any) -> ArtifactOptions:
        values: dict[str, Any] = {
            "max_silence_seconds": t.max_silence_seconds,
            "max_volume_jump_db": t.max_volume_jump_db,
        }
        values.update(overrides)
        return cls(**values)


def _severity(measured: float, threshold: float) -> float:
    return min(1.0, measured / threshold / 2.0) if threshold > 0 else 1.0


def _frame_db(np: Any, x: np.ndarray, frame: int) -> np.ndarray:
    count = len(x) // frame
    if count == 0:
        return np.empty(0)
    frames = x[: count * frame].reshape(count, frame)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    return 20.0 * np.log10(np.maximum(rms, 1e-10))


def _detect_silences(np: Any, x: np.ndarray, sr: int, o: ArtifactOptions) -> list[Artifact]:
    frame = max(1, round(sr * o.silence_frame_seconds))
    silent = _frame_db(np, x, frame) < o.silence_db
    edges = np.diff(np.concatenate(([0], silent.astype(np.int8), [0])))
    out = []
    for start, end in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1), strict=True):
        duration = (end - start) * frame / sr
        if duration > o.max_silence_seconds:
            out.append(
                Artifact(
                    "long_silence",
                    start * frame / sr,
                    end * frame / sr,
                    _severity(duration, o.max_silence_seconds),
                    f"{duration:.2f}s below {o.silence_db:.0f} dBFS",
                )
            )
    return out


def _detect_clicks(np: Any, x: np.ndarray, sr: int, o: ArtifactOptions) -> list[Artifact]:
    if len(x) < 3:
        return []
    d = np.abs(np.diff(x))
    window = max(1, round(sr * o.click_window_seconds))
    local = np.sqrt(np.convolve(d * d, np.ones(window) / window, mode="same"))
    ratio = d / np.maximum(local, 1e-12)
    hits = np.flatnonzero((d > o.click_min_jump) & (ratio > o.click_ratio))
    out: list[Artifact] = []
    if hits.size == 0:
        return out
    groups = np.split(hits, np.flatnonzero(np.diff(hits) > window) + 1)
    for g in groups:
        peak = float(ratio[g].max())
        out.append(
            Artifact(
                "click",
                float(g[0]) / sr,
                float(g[-1] + 1) / sr,
                _severity(peak, o.click_ratio),
                f"sample jump {float(d[g].max()):.2f} ({peak:.0f}x local level)",
            )
        )
    return out


def _detect_volume_jumps(np: Any, x: np.ndarray, sr: int, o: ArtifactOptions) -> list[Artifact]:
    win = max(1, round(sr * o.volume_window_seconds))
    db = _frame_db(np, x, win)
    k = max(1, o.volume_context_windows)
    out: list[Artifact] = []
    b = k
    while b <= len(db) - k:
        before, after = db[b - k : b], db[b : b + k]
        # Only compare speech with speech: onsets after silence are not jumps.
        if before.min() >= o.silence_db and after.min() >= o.silence_db:
            jump = float(after.mean() - before.mean())
            if abs(jump) > o.max_volume_jump_db:
                out.append(
                    Artifact(
                        "volume_jump",
                        (b - 1) * win / sr,
                        (b + 1) * win / sr,
                        _severity(abs(jump), o.max_volume_jump_db),
                        f"level changed {jump:+.1f} dB",
                    )
                )
                b += k
                continue
        b += 1
    return out


def _detect_truncation(np: Any, x: np.ndarray, sr: int, o: ArtifactOptions) -> list[Artifact]:
    tail = max(1, round(sr * o.tail_seconds))
    if len(x) < 2 * tail:
        return []
    tail_db = float(_frame_db(np, x[-tail:], tail)[0])
    if tail_db < o.silence_db:
        return []
    # Speech level just before the tail: a natural ending decays well below it.
    context = max(1, round(sr * o.truncation_context_seconds))
    before = x[max(0, len(x) - tail - context) : len(x) - tail]
    frames = _frame_db(np, before, max(1, min(len(before), round(sr * o.silence_frame_seconds))))
    active = frames[frames >= o.silence_db]
    if active.size == 0:
        return []
    floor = float(np.median(active)) - o.truncation_margin_db
    if tail_db < floor:
        return []
    margin = o.truncation_margin_db
    severity = min(1.0, 0.5 + 0.5 * (tail_db - floor) / margin) if margin > 0 else 1.0
    return [
        Artifact(
            "truncated_ending",
            (len(x) - tail) / sr,
            len(x) / sr,
            max(severity, 0.51),
            f"audio ends at {tail_db:.1f} dBFS (speech level {floor + o.truncation_margin_db:.1f} dBFS)",
        )
    ]


def detect_artifacts(
    samples: np.ndarray | Sequence[float], sample_rate: int, options: ArtifactOptions | None = None
) -> list[Artifact]:
    """Clicks, long silences, volume jumps and truncated endings, sorted by start time.

    ``samples`` is mono float audio in [-1, 1]. Requires numpy.
    """
    np = _numpy("audio artifact detection")
    if sample_rate <= 0:
        raise ValueError("sample_rate must be positive")
    o = options or ArtifactOptions()
    x = np.asarray(samples, dtype=np.float64).reshape(-1)
    if x.size == 0:
        return []
    found = (
        _detect_clicks(np, x, sample_rate, o)
        + _detect_silences(np, x, sample_rate, o)
        + _detect_volume_jumps(np, x, sample_rate, o)
        + _detect_truncation(np, x, sample_rate, o)
    )
    return sorted(found, key=lambda a: (a.start_s, a.kind))


# ----------------------------------------------------------------- results


@dataclass(frozen=True)
class SimilarityResult:
    score: float
    threshold: float

    @property
    def passed(self) -> bool:
        return self.score >= self.threshold


@dataclass(frozen=True)
class TranscriptResult:
    transcript: str
    wer: float
    threshold: float
    details: WERResult
    compared_to: Literal["spoken", "original"] = "spoken"

    @property
    def passed(self) -> bool:
        return self.wer <= self.threshold


@dataclass(frozen=True)
class QualityMetrics:
    """Outcome of one quality check. ``failures`` empty means passed."""

    duration_seconds: float
    similarity: float | None = None
    wer: float | None = None
    transcript: str | None = None
    artifacts: tuple[Artifact, ...] = ()
    failures: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    mismatched_words: tuple[str, ...] = ()
    thresholds: QualityThresholds = field(default_factory=QualityThresholds)

    @property
    def passed(self) -> bool:
        return not self.failures

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "duration_seconds": round(self.duration_seconds, 3),
            "similarity": None if self.similarity is None else round(self.similarity, 4),
            "wer": None if self.wer is None else round(self.wer, 4),
            "transcript": self.transcript,
            "artifacts": [a.to_dict() for a in self.artifacts],
            "failures": list(self.failures),
            "skipped": list(self.skipped),
            "mismatched_words": list(self.mismatched_words),
        }


# ----------------------------------------------------------------- checker


class VoiceQualityChecker:
    """Runs similarity, transcript and artifact checks on synthesized narration.

    A check is skipped (and listed in ``QualityMetrics.skipped``) when its
    component is not configured or its input is missing: no encoder or no
    reference embedding, no transcriber or no expected text.
    """

    def __init__(
        self,
        *,
        encoder: SpeakerEncoder | None = None,
        transcriber: Transcriber | None = None,
        thresholds: QualityThresholds | None = None,
        artifact_options: ArtifactOptions | None = None,
        check_artifacts: bool = True,
        language: str | None = None,
    ) -> None:
        self.encoder = encoder
        self.transcriber = transcriber
        self.thresholds = thresholds or QualityThresholds()
        self.artifact_options = artifact_options or ArtifactOptions.from_thresholds(self.thresholds)
        self.check_artifacts = check_artifacts
        self.language = language

    @classmethod
    def from_config(
        cls,
        config: AppConfig,
        *,
        encoder: SpeakerEncoder | None = None,
        transcriber: Transcriber | None = None,
        **kwargs: Any,
    ) -> VoiceQualityChecker:
        """Checker with config thresholds and the default (lazy) resemblyzer / faster-whisper backends."""
        return cls(
            encoder=encoder or ResemblyzerEncoder(),
            transcriber=transcriber or FasterWhisperTranscriber(),
            thresholds=QualityThresholds.from_config(config),
            **kwargs,
        )

    # -- individual checks -----------------------------------------------------

    def enrollment_embedding(self, audio: AudioBuffer) -> list[float]:
        """Embedding of the enrollment audio, to pass as ``reference_embedding`` later."""
        if self.encoder is None:
            raise ValueError("no speaker encoder configured")
        return [float(v) for v in self.encoder.embed(audio)]

    def check_similarity(self, audio: AudioBuffer, reference_embedding: Sequence[float]) -> SimilarityResult:
        if self.encoder is None:
            raise ValueError("no speaker encoder configured")
        score = cosine_similarity(reference_embedding, self.encoder.embed(audio))
        return SimilarityResult(score, self.thresholds.min_similarity)

    def check_transcript(
        self, audio: AudioBuffer, expected_text: str, *, original_text: str | None = None
    ) -> TranscriptResult:
        """WER of the ASR transcript against the text sent to TTS (and the original script, if given)."""
        if self.transcriber is None:
            raise ValueError("no transcriber configured")
        transcript = self.transcriber.transcribe(audio, language=self.language)
        details = compute_wer(expected_text, transcript)
        compared: Literal["spoken", "original"] = "spoken"
        if original_text is not None and original_text != expected_text:
            alt = compute_wer(original_text, transcript)
            if alt.wer < details.wer:
                details, compared = alt, "original"
        return TranscriptResult(transcript, details.wer, self.thresholds.max_wer, details, compared)

    def detect_artifacts(self, audio: AudioBuffer) -> list[Artifact]:
        return detect_artifacts(audio.samples, audio.sample_rate, self.artifact_options)

    # -- combined ------------------------------------------------------------

    def check(
        self,
        audio: AudioBuffer,
        *,
        expected_text: str | None = None,
        original_text: str | None = None,
        reference_embedding: Sequence[float] | None = None,
    ) -> QualityMetrics:
        t = self.thresholds
        failures: list[str] = []
        skipped: list[str] = []
        similarity = wer = transcript = None
        mismatched: tuple[str, ...] = ()
        artifacts: tuple[Artifact, ...] = ()

        if self.encoder is not None and reference_embedding is not None:
            sim = self.check_similarity(audio, reference_embedding)
            similarity = sim.score
            if not sim.passed:
                failures.append(f"speaker similarity {sim.score:.3f} < {t.min_similarity:.2f}")
        else:
            skipped.append("similarity")

        if self.transcriber is not None and expected_text:
            tr = self.check_transcript(audio, expected_text, original_text=original_text)
            wer, transcript = tr.wer, tr.transcript
            mismatched = tr.details.mismatched_reference_words
            if not tr.passed:
                failures.append(f"WER {tr.wer:.1%} > {t.max_wer:.1%}")
        else:
            skipped.append("transcript")

        if self.check_artifacts:
            artifacts = tuple(self.detect_artifacts(audio))
            for a in artifacts:
                if a.severity >= t.artifact_fail_severity:
                    failures.append(f"{a.kind} at {a.start_s:.2f}-{a.end_s:.2f}s ({a.detail})")
        else:
            skipped.append("artifacts")

        return QualityMetrics(
            duration_seconds=audio.duration_seconds,
            similarity=similarity,
            wer=wer,
            transcript=transcript,
            artifacts=artifacts,
            failures=tuple(failures),
            skipped=tuple(skipped),
            mismatched_words=mismatched,
            thresholds=t,
        )
