"""Live random-phrase verification (Req 11.2).

Before a cloned voice goes active, the speaker reads a freshly generated phrase
into the microphone. Two independent checks must both pass:

* **Transcript** - faster-whisper ASR of the clip vs the phrase, normalized
  word error rate (:func:`phrase_wer`) at most ``voice.verification.max_wer``.
  The 4-digit number may be read as "four thousand eight hundred twenty seven",
  "forty eight twenty seven", "forty eight hundred twenty seven" or digit by
  digit; the best-matching reading is used.
* **Speaker** - resemblyzer cosine similarity between the clip and the mean
  embedding of the profile's enrollment samples, at least
  ``voice.verification.min_similarity`` (0-1, same scale as
  ``voice.quality.min_speaker_similarity``).

Both models are optional dependencies (requirements-voice.txt). Verification
fails closed: :func:`missing_dependencies` lists what is absent and the API
answers 503; a check is never skipped.

:func:`transcribe` and :func:`speaker_similarity` are module-level so tests can
replace them (``monkeypatch.setattr``); :func:`evaluate` looks them up at call time.
"""

from __future__ import annotations

import hashlib
import importlib.util
import itertools
import random
import secrets
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ddi_ai.voice_engine import upload as upload_engine
from ddi_ai.voice_engine.preprocessing import AudioBuffer
from ddi_ai.voice_engine.quality import (
    FasterWhisperTranscriber,
    ResemblyzerEncoder,
    compute_wer,
    cosine_similarity,
    normalize_words,
    number_to_words,
)

ASR_RATE = 16_000
MIN_WORDS = 8
MAX_WORDS = 10
MAX_CLIP_SECONDS = 30.0
MIN_CLIP_SECONDS = 1.5
MAX_REFERENCE_SAMPLES = 20  # enrollment samples embedded for the speaker reference
EBML_MAGIC = b"\x1a\x45\xdf\xa3"  # WebM / Matroska (MediaRecorder's audio/webm;codecs=opus)

REQUIRED_PACKAGES: tuple[tuple[str, str], ...] = (
    ("faster_whisper", "faster-whisper"),
    ("resemblyzer", "resemblyzer"),
    ("numpy", "numpy"),
)
DEPENDENCY_MESSAGE = "verification requires requirements-voice.txt (faster-whisper, resemblyzer)"

# Common, easy-to-say English words. No homophones (to/two, write/right, ...),
# no number words (they would collide with the number), no near-duplicates.
WORD_LIST: tuple[str, ...] = (
    "apple", "anchor", "basket", "banana", "blanket", "bottle", "bridge", "button", "butter", "camera",
    "candle", "carpet", "castle", "cherry", "circle", "cloud", "coffee", "copper", "cotton", "dragon",
    "beacon", "doctor", "engine", "feather", "forest", "garden", "glass", "guitar", "hammer", "harbor",
    "helmet", "honey", "island", "jacket", "jungle", "kettle", "kitchen", "ladder", "lemon", "letter",
    "lizard", "magnet", "marble", "market", "meadow", "mirror", "monkey", "blossom", "mountain", "napkin",
    "needle", "orange", "oven", "paddle", "palace", "panda", "paper", "parrot", "pencil", "pepper",
    "pillow", "planet", "pocket", "potato", "puzzle", "rabbit", "ribbon", "river", "rocket", "saddle",
    "salad", "silver", "spider", "spring", "square", "summer", "sunset", "table", "tiger", "tomato",
    "tunnel", "turtle", "umbrella", "valley", "velvet", "violin", "wagon", "walnut", "window", "winter",
    "wizard", "yellow", "zebra", "orchard", "lantern", "compass", "falcon", "pebble", "thunder", "village",
    "bamboo", "cabin", "canyon", "chimney", "crystal", "diamond", "elbow", "fabric", "glacier", "jelly",
    "ocean", "olive", "piano", "pumpkin", "kitten", "rainbow", "shadow", "signal", "sugar", "walrus",
)


# ------------------------------------------------------------------ phrases


def generate_phrase(rng: random.Random | None = None) -> str:
    """8-10 distinct words from :data:`WORD_LIST` plus a 4-digit number (digits 1-9).

    Zeros are left out because "oh", "zero" and "hundred" readings make ASR
    comparisons ambiguous. Uses the OS CSPRNG by default.
    """
    rng = rng or secrets.SystemRandom()
    words = rng.sample(WORD_LIST, rng.randint(MIN_WORDS, MAX_WORDS))
    number = "".join(str(rng.randint(1, 9)) for _ in range(4))
    return " ".join([*words, number])


def phrase_sha256(phrase: str) -> str:
    return hashlib.sha256(phrase.encode("utf-8")).hexdigest()


def _number_readings(digits: str) -> list[list[str]]:
    """Ways a speaker may read a digit string, as normalized word lists."""
    n = int(digits)
    readings = [number_to_words(n).split(), [w for d in digits for w in number_to_words(int(d)).split()]]
    if len(digits) == 4:
        head, tail = int(digits[:2]), int(digits[2:])
        readings.append(number_to_words(head).split() + number_to_words(tail).split())
        readings.append(number_to_words(head).split() + ["hundred"] + number_to_words(tail).split())
    unique: list[list[str]] = []
    for r in readings:
        if r not in unique:
            unique.append(r)
    return unique


def phrase_wer(phrase: str, transcript: str) -> float:
    """Lowest normalized WER of ``transcript`` over the accepted readings of ``phrase``."""
    parts: list[list[list[str]]] = []
    for token in phrase.split():
        parts.append(_number_readings(token) if token.isdigit() else [normalize_words(token)])
    hypothesis = normalize_words(transcript)
    best = 1.0
    for combo in itertools.product(*parts):
        reference = [w for chunk in combo for w in chunk]
        best = min(best, compute_wer(reference, hypothesis).wer)
    return best


# -------------------------------------------------------------- dependencies


def missing_dependencies() -> list[str]:
    """pip names of the verification dependencies that are not importable."""
    missing = []
    for module, package in REQUIRED_PACKAGES:
        try:
            found = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            missing.append(package)
    return missing


# ------------------------------------------------------------------ models

_lock = threading.Lock()
_transcriber: FasterWhisperTranscriber | None = None
_encoder: ResemblyzerEncoder | None = None


def _get_transcriber() -> FasterWhisperTranscriber:
    global _transcriber
    with _lock:
        if _transcriber is None:
            _transcriber = FasterWhisperTranscriber(language="en")
        return _transcriber


def _get_encoder() -> ResemblyzerEncoder:
    global _encoder
    with _lock:
        if _encoder is None:
            _encoder = ResemblyzerEncoder()
        return _encoder


def transcribe(audio: AudioBuffer) -> str:
    """ASR transcript (faster-whisper; the word list is English)."""
    return _get_transcriber().transcribe(audio, language="en")


def speaker_similarity(clip: AudioBuffer, references: Sequence[AudioBuffer]) -> float:
    """Cosine similarity (0-1) of ``clip`` to the mean resemblyzer embedding of ``references``."""
    if not references:
        raise ValueError("no enrollment samples to compare against")
    encoder = _get_encoder()
    embeddings = [encoder.embed(ref) for ref in references[:MAX_REFERENCE_SAMPLES]]
    dim = len(embeddings[0])
    mean = [sum(e[i] for e in embeddings) / len(embeddings) for i in range(dim)]
    return max(0.0, min(1.0, cosine_similarity(mean, encoder.embed(clip))))


# ------------------------------------------------------------------ audio


class ClipFormatError(ValueError):
    """The verification clip is not WebM, Ogg or WAV audio."""


def clip_format(data: bytes) -> str | None:
    """``webm``, ``ogg`` or ``wav`` from magic bytes (never trusts the MIME type)."""
    if data[:4] == EBML_MAGIC:
        return "webm"
    fmt = upload_engine.sniff_format(data)
    return fmt if fmt in ("ogg", "wav") else None


def decode_clip(data: bytes, *, ffmpeg_path: str | None = None) -> AudioBuffer:
    """Browser recording (WebM/Opus, Ogg/Opus or WAV) -> 16 kHz mono buffer.

    Raises :class:`ClipFormatError` for other formats,
    :class:`~ddi_ai.voice_engine.upload.UploadDecodeError` when decoding fails
    (WebM always needs ffmpeg) and ``MissingDependencyError`` without numpy.
    """
    fmt = clip_format(data)
    if fmt is None:
        raise ClipFormatError("verification audio must be WebM/Opus, Ogg/Opus or WAV")
    if fmt == "webm":
        samples, rate = upload_engine.ffmpeg_decode(data, ffmpeg_path=ffmpeg_path), upload_engine.TARGET_RATE
    else:
        samples, rate, _decoder = upload_engine.decode_upload(data, fmt, ffmpeg_path=ffmpeg_path)
    return AudioBuffer(upload_engine.resample_to(samples, rate, ASR_RATE), ASR_RATE)


def load_sample(data: bytes) -> AudioBuffer:
    """A stored enrollment sample (PCM WAV) as a mono buffer."""
    samples, rate = upload_engine.decode_pcm_wav(data)
    return AudioBuffer(samples, rate)


# ----------------------------------------------------------------- checks


@dataclass(frozen=True)
class VerificationResult:
    passed: bool
    similarity: float
    wer: float
    transcript: str
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "similarity": round(self.similarity, 4),
            "wer": round(self.wer, 4),
            "reasons": list(self.reasons),
        }


def evaluate(
    clip: AudioBuffer,
    references: Sequence[AudioBuffer],
    phrase: str,
    *,
    max_wer: float,
    min_similarity: float,
) -> VerificationResult:
    """Run both checks. Both always run (no short-circuit), so every failure reason is reported."""
    transcript = transcribe(clip)
    wer = phrase_wer(phrase, transcript)
    similarity = float(speaker_similarity(clip, references))
    reasons: list[str] = []
    if wer > max_wer:
        reasons.append(f"the recording did not match the phrase (word error rate {wer:.0%} > {max_wer:.0%})")
    if similarity < min_similarity:
        reasons.append(
            f"the voice did not match the enrollment samples (similarity {similarity:.2f} < {min_similarity:.2f})"
        )
    return VerificationResult(not reasons, similarity, wer, transcript, reasons)


__all__ = [
    "DEPENDENCY_MESSAGE",
    "MAX_CLIP_SECONDS",
    "MIN_CLIP_SECONDS",
    "WORD_LIST",
    "ClipFormatError",
    "VerificationResult",
    "clip_format",
    "decode_clip",
    "evaluate",
    "generate_phrase",
    "load_sample",
    "missing_dependencies",
    "phrase_sha256",
    "phrase_wer",
    "speaker_similarity",
    "transcribe",
]
