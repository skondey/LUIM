"""Voice enrollment from an uploaded recording (task 31.2, Req 7.1-7.8).

Pipeline for one uploaded file (lecture recording, podcast, video)::

    sniff format (magic bytes) -> decode (soundfile, stdlib wave, else ffmpeg -> 24 kHz mono)
    -> resample 24 kHz -> high-pass -> denoise -> de-click -> speaker check (diarization when available)
    -> VAD -> 5-15 s clips -> per-clip quality score + speaker similarity

Speaker check (Req 7.4): with a diarizer (pyannote.audio, optional) clips that
overlap a non-dominant speaker are flagged. Without one, an energy/VAD +
autocorrelation-embedding heuristic flags clips that sound unlike the rest and
the result always carries a warning that multi-speaker audio needs manual
review. Flagged clips are never recommended and the API refuses to clone from
them unless the user explicitly includes them.

numpy is required (requirements-voice.txt); soundfile, noisereduce, webrtcvad,
pyannote.audio and ffmpeg are optional and degrade with a warning.

This module never writes to storage: ``UploadAnalysis.clip_wavs`` are plaintext
WAV bytes in memory. Callers persist them only through
:class:`ddi_ai.voice_engine.encryption.VoiceVault` (``<key>.enc``, Req 16.3).
The ffmpeg path uses a short-lived temp file of the upload, deleted in ``finally``.
"""

from __future__ import annotations

import io
import logging
import os
import shutil
import subprocess
import tempfile
import wave
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ddi_ai.voice_engine.errors import MissingDependencyError

logger = logging.getLogger(__name__)

SUPPORTED_FORMATS: tuple[str, ...] = ("wav", "mp3", "m4a", "flac", "ogg", "mp4")
TARGET_RATE = 24_000
MIN_CLIP_SECONDS = 5.0
MAX_CLIP_SECONDS = 15.0
MAX_JOIN_GAP_SECONDS = 1.0  # speech spans closer than this may share a clip
FRAME_MS = 30
DEFAULT_SIMILARITY_THRESHOLD = 0.75
DEFAULT_MIN_QUALITY = 0.35
FFMPEG_TIMEOUT_SECONDS = 300.0

# Overridable at runtime (tests pin a deterministic pipeline): None -> auto.
DEFAULT_VAD: str = "auto"  # auto | webrtc | energy
DEFAULT_DENOISE: bool = True  # the cleanup filters: high-pass, spectral denoise, de-click

# (start_s, end_s, speaker_label) turns from a diarizer.
Diarizer = Callable[[Any, int], Sequence[tuple[float, float, str]]]


class UploadDecodeError(ValueError):
    """The upload could not be decoded into audio."""


# ------------------------------------------------------------------ format


def sniff_format(data: bytes) -> str | None:
    """Container format from magic bytes (never trusts the file name or MIME type)."""
    head = bytes(data[:16])
    if len(head) < 4:
        return None
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"fLaC":
        return "flac"
    if head[:4] == b"OggS":
        return "ogg"
    if head[:3] == b"ID3":
        return "mp3"
    # MPEG audio frame sync: 11 set bits, layer bits != 00 (00 is AAC/ADTS).
    if head[0] == 0xFF and (head[1] & 0xE0) == 0xE0 and (head[1] & 0x06) != 0:
        return "mp3"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        return "m4a" if brand in (b"M4A ", b"M4B ", b"M4P ", b"F4A ") else "mp4"
    return None


# ------------------------------------------------------------------ decode


def _np() -> Any:
    try:
        import numpy as np
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise MissingDependencyError("numpy", "upload enrollment") from exc
    return np


def decode_pcm_wav(data: bytes) -> tuple[Any, int]:
    """Stdlib decoder for PCM WAV (8/16/32-bit). Returns mono float32 and the rate."""
    np = _np()
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            channels, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            frames = w.readframes(w.getnframes())
    except (wave.Error, EOFError) as exc:
        raise UploadDecodeError(f"not a PCM WAV file: {exc}") from exc
    if width == 1:
        x = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 2:
        x = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 4:
        x = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise UploadDecodeError(f"unsupported WAV sample width: {width * 8} bits")
    if channels > 1:
        x = x[: len(x) // channels * channels].reshape(-1, channels).mean(axis=1)
    return x.astype(np.float32), int(rate)


def _ffmpeg_binary(configured: str | None) -> str:
    try:
        from ddi_ai.video_pipeline.ffmpeg import find_ffmpeg

        return find_ffmpeg(configured)
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001 - not found / not executable
        raise UploadDecodeError(f"ffmpeg is required to decode this file: {exc}") from exc
    found = shutil.which(configured or "ffmpeg")
    if not found:
        raise UploadDecodeError("ffmpeg is required to decode this file (install ffmpeg or set video.ffmpeg_path)")
    return found


def ffmpeg_decode(
    data: bytes, *, ffmpeg_path: str | None = None, timeout: float = FFMPEG_TIMEOUT_SECONDS
) -> Any:
    """Decode any ffmpeg-readable container to 24 kHz mono float32 (argv list, no shell).

    The input goes through a temp file: MP4/M4A often keep their index at the
    end of the file, which ffmpeg cannot seek to on a pipe.
    """
    np = _np()
    binary = _ffmpeg_binary(ffmpeg_path)
    fd, tmp = tempfile.mkstemp(prefix="ddi-upload-", suffix=".bin")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        argv = [
            binary, "-nostdin", "-hide_banner", "-loglevel", "error",
            "-i", tmp, "-vn", "-ac", "1", "-ar", str(TARGET_RATE),
            "-acodec", "pcm_s16le", "-f", "s16le", "pipe:1",
        ]
        try:
            proc = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)  # noqa: S603
        except subprocess.TimeoutExpired as exc:
            raise UploadDecodeError(f"ffmpeg timed out after {timeout:.0f}s") from exc
        except OSError as exc:
            raise UploadDecodeError(f"could not run ffmpeg: {exc}") from exc
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["unknown error"]
            raise UploadDecodeError(f"ffmpeg could not decode the file: {err[0][:300]}")
        pcm = proc.stdout[: len(proc.stdout) // 2 * 2]
        return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    finally:
        Path(tmp).unlink(missing_ok=True)


def decode_upload(data: bytes, fmt: str, *, ffmpeg_path: str | None = None) -> tuple[Any, int, str]:
    """``(mono float32 samples, sample rate, decoder name)``. soundfile -> wave -> ffmpeg."""
    if fmt not in SUPPORTED_FORMATS:
        raise UploadDecodeError(f"unsupported format {fmt!r}")
    if fmt in ("wav", "flac", "ogg", "mp3"):
        try:
            from ddi_ai.voice_engine.preprocessing import decode_audio

            buf = decode_audio(data)
            if len(buf.samples):
                return buf.samples, buf.sample_rate, "soundfile"
        except (MissingDependencyError, ValueError):
            pass
    if fmt == "wav":
        try:
            samples, rate = decode_pcm_wav(data)
            return samples, rate, "wave"
        except UploadDecodeError:
            pass  # e.g. float or ADPCM WAV: let ffmpeg try
    return ffmpeg_decode(data, ffmpeg_path=ffmpeg_path), TARGET_RATE, "ffmpeg"


def resample_to(samples: Any, rate: int, target: int = TARGET_RATE) -> Any:
    np = _np()
    if rate == target or len(samples) == 0:
        return np.asarray(samples, dtype=np.float32)
    try:
        from ddi_ai.voice_engine.preprocessing import resample

        return np.asarray(resample(samples, rate, target), dtype=np.float32)
    except MissingDependencyError:
        n = int(round(len(samples) * target / rate))
        t_old = np.arange(len(samples)) / rate
        return np.interp(np.arange(n) / target, t_old, samples).astype(np.float32)


# --------------------------------------------------------------------- VAD


def energy_speech_mask(samples: Any, rate: int, *, frame_ms: int = FRAME_MS) -> Any:
    """Per-frame "voiced" flags from frame energy (fallback when webrtcvad is missing).

    Threshold: 10 dB above the 10th-percentile frame level, at least 40 dB
    below the loudest frame, never below -60 dBFS.
    """
    np = _np()
    frame = max(1, rate * frame_ms // 1000)
    n = len(samples) // frame
    if n == 0:
        return np.zeros(0, dtype=bool)
    frames = np.asarray(samples[: n * frame], dtype=np.float64).reshape(n, frame)
    db = 10 * np.log10((frames**2).mean(axis=1) + 1e-12)
    threshold = max(float(np.percentile(db, 10)) + 10.0, float(db.max()) - 40.0, -60.0)
    return db > threshold


def speech_spans(samples: Any, rate: int, *, vad: str = "auto") -> tuple[list[tuple[float, float]], str]:
    """Voiced ``(start_s, end_s)`` spans and the VAD that produced them."""
    from ddi_ai.voice_engine.preprocessing import speech_mask, speech_segments

    method = "energy"
    mask = None
    if vad in ("auto", "webrtc"):
        try:
            mask = speech_mask(samples, rate, aggressiveness=2, frame_ms=FRAME_MS)
            method = "webrtcvad"
        except MissingDependencyError:
            if vad == "webrtc":
                raise
    if mask is None:
        mask = energy_speech_mask(samples, rate, frame_ms=FRAME_MS)
    return speech_segments(mask, frame_ms=FRAME_MS, padding_ms=200), method


def plan_clips(
    spans: Sequence[tuple[float, float]],
    total_seconds: float,
    *,
    min_s: float = MIN_CLIP_SECONDS,
    max_s: float = MAX_CLIP_SECONDS,
    max_gap: float = MAX_JOIN_GAP_SECONDS,
) -> list[tuple[float, float]]:
    """Group speech spans into clips of ``min_s``..``max_s`` seconds.

    Adjacent spans with a pause of at most ``max_gap`` share a clip; spans
    longer than ``max_s`` are cut into ``max_s`` pieces; pieces shorter than
    ``min_s`` are dropped.
    """
    clips: list[tuple[float, float]] = []
    cur: tuple[float, float] | None = None
    for start, end in sorted(spans):
        start, end = max(0.0, start), min(end, total_seconds)
        if end <= start:
            continue
        if cur is not None and start - cur[1] <= max_gap and end - cur[0] <= max_s:
            cur = (cur[0], end)
            continue
        if cur is not None:
            clips.append(cur)
        cur = (start, end)
        while cur[1] - cur[0] > max_s:
            clips.append((cur[0], cur[0] + max_s))
            cur = (cur[0] + max_s, cur[1])
    if cur is not None:
        clips.append(cur)
    return [(round(a, 3), round(b, 3)) for a, b in clips if b - a >= min_s - 1e-9]


# ----------------------------------------------------------- speaker check


def flag_outliers(embeddings: Sequence[Sequence[float]], threshold: float = DEFAULT_SIMILARITY_THRESHOLD) -> list[tuple[float, bool]]:
    """``(similarity to the element-wise median embedding, flagged)`` per clip."""
    from ddi_ai.voice_engine.quality import cosine_similarity

    if not embeddings:
        return []
    dims = len(embeddings[0])
    centroid = []
    for d in range(dims):
        col = sorted(float(e[d]) for e in embeddings)
        mid = len(col) // 2
        centroid.append(col[mid] if len(col) % 2 else (col[mid - 1] + col[mid]) / 2)
    out = []
    for e in embeddings:
        sim = round(cosine_similarity(e, centroid), 4)
        out.append((sim, sim < threshold))
    return out


def pyannote_diarizer() -> Diarizer | None:
    """A pyannote.audio diarizer when installed and a Hugging Face token is set, else None."""
    import importlib.util

    if importlib.util.find_spec("pyannote") is None or importlib.util.find_spec("pyannote.audio") is None:
        return None
    token = os.environ.get("HF_TOKEN") or os.environ.get("HUGGINGFACE_TOKEN")
    if not token:
        return None
    try:
        from pyannote.audio import Pipeline  # type: ignore[import-not-found]

        pipeline = Pipeline.from_pretrained("pyannote/speaker-diarization-3.1", use_auth_token=token)
    except Exception as exc:  # noqa: BLE001 - model download / auth failures
        logger.warning("pyannote diarization unavailable: %s", exc)
        return None

    def diarize(samples: Any, rate: int) -> list[tuple[float, float, str]]:
        import torch  # type: ignore[import-not-found]

        waveform = torch.from_numpy(_np().asarray(samples, dtype="float32")).unsqueeze(0)
        result = pipeline({"waveform": waveform, "sample_rate": rate})
        return [(t.start, t.end, str(label)) for t, _, label in result.itertracks(yield_label=True)]

    return diarize


def _other_speaker_seconds(turns: Sequence[tuple[float, float, str]], dominant: str, start: float, end: float) -> float:
    return sum(max(0.0, min(e, end) - max(s, start)) for s, e, label in turns if label != dominant)


# -------------------------------------------------------------------- main


@dataclass
class UploadClip:
    id: str
    start_s: float
    end_s: float
    quality_score: float
    snr_db: float
    speaker_similarity: float | None
    flagged: bool
    recommended: bool
    warnings: list[str] = field(default_factory=list)

    @property
    def duration_s(self) -> float:
        return round(self.end_s - self.start_s, 3)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "start_s": self.start_s, "end_s": self.end_s, "duration_s": self.duration_s,
            "quality_score": self.quality_score, "snr_db": self.snr_db,
            "speaker_similarity": self.speaker_similarity, "flagged": self.flagged,
            "recommended": self.recommended, "warnings": list(self.warnings),
        }


@dataclass
class UploadAnalysis:
    format: str
    decoder: str
    duration_seconds: float
    vad: str
    speaker_check: str  # diarization | heuristic
    clips: list[UploadClip]
    clip_wavs: dict[str, bytes]
    warnings: list[str]


def process_upload(
    data: bytes,
    fmt: str,
    *,
    ffmpeg_path: str | None = None,
    vad: str | None = None,
    denoise: bool | None = None,
    diarizer: Diarizer | None | bool = None,
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    min_quality: float = DEFAULT_MIN_QUALITY,
) -> UploadAnalysis:
    """Decode, clean and cut an upload into scored 5-15 s clips (24 kHz mono WAV).

    ``diarizer``: a callable, ``False`` to force the heuristic, ``None`` to try pyannote.
    """
    from ddi_ai.voice_engine.preprocessing import AudioBuffer, encode_wav, quality_report
    from ddi_ai.voice_engine.quality import AutocorrelationSpeakerEncoder

    np = _np()
    vad = vad or DEFAULT_VAD
    denoise = DEFAULT_DENOISE if denoise is None else denoise
    warnings: list[str] = []

    samples, rate, decoder = decode_upload(data, fmt, ffmpeg_path=ffmpeg_path)
    x = resample_to(samples, rate, TARGET_RATE)
    rate = TARGET_RATE
    total = len(x) / rate
    if total < MIN_CLIP_SECONDS:
        raise UploadDecodeError(f"the upload has only {total:.1f}s of audio; at least {MIN_CLIP_SECONDS:.0f}s is needed")

    # 1. cleanup (bugfix 2.8): high-pass -> spectral denoise -> de-click. Each only filters or
    # removes parts of the real recording (2.9); high-pass and de-click need numpy only.
    if denoise:
        from ddi_ai.voice_engine.preprocessing import de_click, high_pass

        x = high_pass(x, rate)
        try:
            from ddi_ai.voice_engine.preprocessing import denoise as _denoise

            x = np.asarray(_denoise(x, rate), dtype=np.float32)
        except MissingDependencyError as exc:
            warnings.append(f"noise reduction skipped: {exc}")
        x, _, _ = de_click(x, rate)

    # 2. speaker check, diarization on the whole recording when available
    turns: list[tuple[float, float, str]] | None = None
    dominant: str | None = None
    fn = None if diarizer is False else (diarizer if callable(diarizer) else pyannote_diarizer())
    if fn is not None:
        try:
            turns = list(fn(x, rate))
        except Exception as exc:  # noqa: BLE001 - optional model failed at runtime
            warnings.append(f"speaker diarization failed ({exc}); using the heuristic speaker check")
            turns = None
    if turns:
        talk: dict[str, float] = {}
        for s, e, label in turns:
            talk[label] = talk.get(label, 0.0) + max(0.0, e - s)
        dominant = max(talk, key=talk.__getitem__)
        if len(talk) > 1:
            warnings.append(
                f"{len(talk)} speakers detected; clips with other speakers are flagged and excluded by default"
            )
    speaker_method = "diarization" if turns else "heuristic"
    if not turns:
        warnings.append(
            "speaker check is heuristic (no diarization available): listen to every clip; "
            "audio with more than one speaker needs manual review before approval"
        )

    # 3. VAD, 4. clips
    spans, vad_method = speech_spans(x, rate, vad=vad)
    planned = plan_clips(spans, total)
    if not planned:
        warnings.append("no 5-15 s stretches of speech were found")

    clips: list[UploadClip] = []
    wavs: dict[str, bytes] = {}
    pieces = []
    for i, (start, end) in enumerate(planned, start=1):
        piece = x[int(start * rate) : int(end * rate)]
        report = quality_report(piece, rate, target_duration=MIN_CLIP_SECONDS)
        clip_warnings = [w for w in report.warnings if not w.startswith("only ")]
        flagged = False
        if turns and dominant is not None:
            other = _other_speaker_seconds(turns, dominant, start, end)
            if other > 0.25:
                flagged = True
                clip_warnings.append(f"{other:.1f}s of another speaker")
        clips.append(
            UploadClip(
                id=f"c{i:03d}", start_s=start, end_s=end, quality_score=float(report.score),
                snr_db=float(report.snr_db), speaker_similarity=None, flagged=flagged,
                recommended=False, warnings=clip_warnings,
            )
        )
        pieces.append(piece)

    if not turns and len(pieces) >= 2:
        encoder = AutocorrelationSpeakerEncoder()
        embeddings = [encoder.embed(AudioBuffer(p, rate)) for p in pieces]
        for clip, (sim, outlier) in zip(clips, flag_outliers(embeddings, similarity_threshold), strict=True):
            clip.speaker_similarity = sim
            if outlier:
                clip.flagged = True
                clip.warnings.append(f"may be a different speaker (similarity {sim:.2f})")
    flagged_count = sum(c.flagged for c in clips)
    if flagged_count:
        warnings.append(f"{flagged_count} clip(s) flagged as possibly another speaker; they are not pre-selected")

    for clip, piece in zip(clips, pieces, strict=True):
        clip.recommended = not clip.flagged and clip.quality_score >= min_quality
        wavs[clip.id] = encode_wav(piece, rate)

    return UploadAnalysis(
        format=fmt, decoder=decoder, duration_seconds=round(total, 3), vad=vad_method,
        speaker_check=speaker_method, clips=clips, clip_wavs=wavs, warnings=warnings,
    )
