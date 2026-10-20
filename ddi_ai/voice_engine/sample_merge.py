"""Fit enrollment clips into a provider's clone limits without dropping audio.

ElevenLabs instant cloning takes at most 25 files of up to 10 MB each per
request. An upload review can approve more clips than that, so
:func:`merge_samples` concatenates *consecutive* clips (PCM WAV, decoded with
:func:`ddi_ai.voice_engine.upload.decode_pcm_wav`) with a short silence between
them into the fewest files that stay under the per-file size limit. Every
second of approved audio reaches the provider.

Merged files are 16-bit mono PCM WAV at the first clip's sample rate (clips
at another rate are resampled linearly). Single-clip groups keep the original
bytes untouched.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ddi_ai.voice_engine.errors import MissingDependencyError, VoiceProviderRequestError
from ddi_ai.voice_engine.providers.base import AudioSample

GAP_SECONDS = 0.3
WAV_HEADER_BYTES = 44  # canonical PCM header written by the stdlib ``wave`` module
BYTES_PER_FRAME = 2  # 16-bit mono


def merged_wav_bytes(frames: int) -> int:
    """Size of a 16-bit mono PCM WAV holding ``frames`` frames."""
    return WAV_HEADER_BYTES + BYTES_PER_FRAME * frames


def plan_groups(lengths: Sequence[int], *, gap_frames: int, max_bytes: int | None) -> list[list[int]]:
    """Greedy packing of consecutive clips (by frame count) into the fewest groups under ``max_bytes``.

    Greedy is optimal for contiguous packing. A clip that alone exceeds the limit
    gets its own group (it is never split).
    """
    groups: list[list[int]] = []
    current: list[int] = []
    frames = 0
    for i, n in enumerate(lengths):
        if current:
            candidate = frames + gap_frames + n
            if max_bytes is None or merged_wav_bytes(candidate) <= max_bytes:
                current.append(i)
                frames = candidate
                continue
            groups.append(current)
        current, frames = [i], n
    if current:
        groups.append(current)
    return groups


def _decode(sample: AudioSample) -> tuple[Any, int]:
    from ddi_ai.voice_engine.upload import decode_pcm_wav

    try:
        return decode_pcm_wav(sample.data)
    except MissingDependencyError:
        raise
    except ValueError as exc:
        raise VoiceProviderRequestError(
            f"audio sample {sample.filename!r} is not a PCM WAV file, so it cannot be merged: {exc}"
        ) from exc


def merge_samples(
    samples: Sequence[AudioSample],
    *,
    max_samples: int,
    max_bytes: int | None = None,
    provider: str = "provider",
    gap_seconds: float = GAP_SECONDS,
) -> list[AudioSample]:
    """Return at most ``max_samples`` samples carrying all audio of ``samples``.

    ``samples`` within the limit are returned unchanged. Otherwise consecutive
    clips are concatenated with ``gap_seconds`` of silence in between into the
    fewest files of at most ``max_bytes`` each.

    Raises:
        VoiceProviderRequestError: a clip is not PCM WAV, or the audio does not
            fit into ``max_samples`` files under ``max_bytes`` (nothing is dropped).
        MissingDependencyError: numpy is not installed.
    """
    if max_samples < 1:
        raise ValueError("max_samples must be at least 1")
    items = list(samples)
    if len(items) <= max_samples:
        return items

    from ddi_ai.voice_engine.preprocessing import encode_wav
    from ddi_ai.voice_engine.upload import _np

    np = _np()
    decoded = [_decode(s) for s in items]
    rate = decoded[0][1]
    audio: list[Any] = []
    for x, r in decoded:
        if r != rate and len(x) > 0:  # resample to the common rate (keeps duration)
            n_out = max(1, round(len(x) * rate / r))
            x = np.interp(np.linspace(0.0, len(x) - 1, n_out), np.arange(len(x)), x).astype(np.float32)
        audio.append(x)

    gap_frames = max(0, round(gap_seconds * rate))
    groups = plan_groups([len(x) for x in audio], gap_frames=gap_frames, max_bytes=max_bytes)
    if len(groups) > max_samples:
        total_min = sum(len(x) for x in audio) / rate / 60.0
        limit = f"{max_samples} files" + (f" of at most {max_bytes / 1_000_000:g} MB" if max_bytes else "")
        raise VoiceProviderRequestError(
            f"the {len(items)} audio clips ({total_min:.1f} min) do not fit into one {provider} clone request "
            f"({limit}); approve fewer clips (3-5 minutes of speech is plenty)"
        )

    silence = np.zeros(gap_frames, dtype=np.float32)
    merged: list[AudioSample] = []
    for g, members in enumerate(groups, start=1):
        if len(members) == 1:
            merged.append(items[members[0]])
            continue
        parts: list[Any] = []
        for k, idx in enumerate(members):
            if k:
                parts.append(silence)
            parts.append(audio[idx])
        merged.append(
            AudioSample(
                data=encode_wav(np.concatenate(parts), rate),
                filename=f"merged-{g:02d}-of-{len(groups):02d}.wav",
                content_type="audio/wav",
            )
        )
    return merged


__all__ = ["GAP_SECONDS", "merge_samples", "merged_wav_bytes", "plan_groups"]
