"""FFmpeg command building and execution (task 19.3; Req 13.10-13.14).

Every command is an argv list run with :func:`subprocess.run` (no shell), so
paths and text never pass through a shell parser. ``FFmpegRunner(dry_run=True)``
records the commands without running anything (used by unit tests and the
``--dry-run`` CLI flag).

Pipeline (one lesson):

1. One intermediate segment per clip, all with identical parameters
   (WxH, fps, yuv420p, codec / preset / CRF from config, no audio), sized in
   exact frame counts (``-frames:v``) so the concatenated picture stays in
   sync with the narration:
   * :func:`still_segment` - a slide PNG held for N frames;
   * :func:`concat_images_segment` - terminal states (PNG + duration list);
   * :func:`media_segment` - a recorded clip (browser .webm, agg .gif): trimmed
     with ``-ss``/``-t``, scaled and padded to WxH, the last frame frozen with
     ``tpad`` when the clip is shorter than its narration span.
2. :func:`final_command` concatenates the segments (concat demuxer), adds the
   narration (or a silent track), optional looped background music ducked under
   the narration with ``sidechaincompress``, single-pass ``loudnorm`` to the
   target (-16 LUFS), optional burned-in captions (``subtitles`` filter) and
   chapter markers, and encodes H.264 1080p30 CRF 23 yuv420p with
   ``+faststart``.

``ffmpeg`` is located from ``video.ffmpeg_path`` or ``PATH``, and on Windows
also in the winget install folders (:func:`find_ffmpeg`, :func:`winget_binary`),
with a clear error when missing. :func:`find_ffprobe` looks next to ffmpeg first.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ddi_ai.config.schema import VideoAudio

logger = logging.getLogger(__name__)

SAMPLE_RATE = 48_000
LOUDNORM_TP = -1.5
LOUDNORM_LRA = 11
DEFAULT_TIMEOUT = 1800


class FFmpegError(RuntimeError):
    """An FFmpeg (or agg) command failed."""


class FFmpegNotFoundError(FFmpegError):
    """No ffmpeg binary at the configured path or on PATH."""


def find_binary(name: str, configured: str | None = None) -> str | None:
    if configured:
        p = Path(configured)
        if p.is_file():
            return str(p)
        found = shutil.which(configured)
        if found:
            return found
        return None
    return shutil.which(name)


def _is_windows() -> bool:
    return sys.platform == "win32"


def winget_binary(name: str, env: Mapping[str, str] | None = None) -> str | None:
    """``name`` (ffmpeg / ffprobe) installed by ``winget install Gyan.FFmpeg``, else None.

    winget does not always put its Links folder on PATH (or a shell started
    before the install does not see it). Checks, under ``%LOCALAPPDATA%``:

    1. ``Microsoft\\WinGet\\Links\\<name>.exe``
    2. ``Microsoft\\WinGet\\Packages\\Gyan.FFmpeg*\\*\\bin\\<name>.exe`` (newest by mtime)
    """
    local = (os.environ if env is None else env).get("LOCALAPPDATA")
    if not local:
        return None
    base = Path(local) / "Microsoft" / "WinGet"
    exe = f"{name}.exe"
    link = base / "Links" / exe
    if link.is_file():
        return str(link)
    packages = base / "Packages"
    if not packages.is_dir():
        return None
    candidates = [p for p in packages.glob(f"Gyan.FFmpeg*/*/bin/{exe}") if p.is_file()]
    if not candidates:
        return None
    newest = max(candidates, key=lambda p: (p.stat().st_mtime, str(p)))
    return str(newest)


_logged_paths: set[tuple[str, str]] = set()


def _log_found(name: str, path: str, source: str) -> str:
    """Log (INFO, once per path) which binary is used and where it came from."""
    if (name, path) not in _logged_paths:
        _logged_paths.add((name, path))
        logger.info("using %s at %s (%s)", name, path, source)
    return path


def _locate(
    name: str, configured: str | None, *, windows: bool | None, env: Mapping[str, str] | None
) -> str | None:
    if configured:
        found = find_binary(name, configured)
        return _log_found(name, found, "video.ffmpeg_path") if found else None
    found = shutil.which(name)
    if found:
        return _log_found(name, found, "PATH")
    on_windows = _is_windows() if windows is None else windows
    if on_windows:
        found = winget_binary(name, env)
        if found:
            return _log_found(name, found, "winget install, not on PATH")
    return None


def find_ffmpeg(
    configured: str | None = None, *, windows: bool | None = None, env: Mapping[str, str] | None = None
) -> str:
    """The ffmpeg binary: ``video.ffmpeg_path``, else PATH, else (Windows) the winget install.

    ``windows`` / ``env`` override platform detection and ``os.environ`` (tests).
    """
    found = _locate("ffmpeg", configured, windows=windows, env=env)
    if found:
        return found
    where = f"video.ffmpeg_path={configured!r}" if configured else "PATH"
    raise FFmpegNotFoundError(
        f"ffmpeg not found ({where}). Install FFmpeg (https://ffmpeg.org/download.html; "
        "Windows: winget install Gyan.FFmpeg, macOS: brew install ffmpeg, Debian/Ubuntu: apt install ffmpeg) "
        "or set video.ffmpeg_path in config."
    )


def find_ffprobe(
    ffmpeg: str | None = None, *, windows: bool | None = None, env: Mapping[str, str] | None = None
) -> str:
    """The ffprobe binary: next to ``ffmpeg`` (a resolved ffmpeg path) first, else like :func:`find_ffmpeg`."""
    if ffmpeg:
        p = Path(ffmpeg)
        sibling = p.with_name("ffprobe" + p.suffix)
        if sibling.is_file():
            return _log_found("ffprobe", str(sibling), f"next to {p}")
    found = _locate("ffprobe", None, windows=windows, env=env)
    if found:
        return found
    raise FFmpegNotFoundError(
        "ffprobe not found (next to ffmpeg or on PATH). It ships with FFmpeg "
        "(Windows: winget install Gyan.FFmpeg, macOS: brew install ffmpeg, Debian/Ubuntu: apt install ffmpeg)."
    )


@dataclass(frozen=True)
class EncodeSettings:
    width: int = 1920
    height: int = 1080
    fps: int = 30
    codec: str = "libx264"
    preset: str = "medium"
    crf: int = 23
    audio_codec: str = "aac"
    audio_bitrate: str = "192k"
    target_lufs: float = VideoAudio.model_fields["target_lufs"].default
    caption_font: str = "Arial"
    caption_size: int = 24
    caption_position: str = "bottom"

    @classmethod
    def from_config(cls, video: Any | None) -> EncodeSettings:
        if video is None:
            return cls()
        return cls(
            width=video.width,
            height=video.height,
            fps=video.fps,
            codec=video.codec,
            preset=video.preset,
            crf=video.crf,
            audio_codec=video.audio.codec,
            audio_bitrate=video.audio.bitrate,
            target_lufs=video.audio.target_lufs,
            caption_font=video.captions.font,
            caption_size=video.captions.size,
            caption_position=video.captions.position,
        )

    @property
    def size(self) -> str:
        return f"{self.width}x{self.height}"

    def frames(self, seconds: float) -> int:
        return max(0, int(round(seconds * self.fps)))


# ================================================================ escaping


def ffmpeg_color(hex_color: str) -> str:
    return "0x" + hex_color.lstrip("#").lower()


def escape_filter_path(path: str | Path) -> str:
    """A path as a quoted filter option value (Windows drive colons and quotes escaped).

    ``C:\\a b\\x.vtt`` -> ``'C\\:/a b/x.vtt'``. Forward slashes work on Windows too.
    """
    p = str(path).replace("\\", "/").replace(":", "\\:")
    p = p.replace("'", "'\\''")
    return f"'{p}'"


def concat_path(path: str | Path) -> str:
    """A path as a quoted ``file`` entry of a concat list."""
    p = str(path).replace("\\", "/").replace("'", "'\\''")
    return f"'{p}'"


def concat_list(entries: Sequence[tuple[str | Path, float | None]]) -> str:
    """Concat-demuxer list. With durations, the last file is repeated (FFmpeg quirk)."""
    lines = ["ffconcat version 1.0"]
    for path, duration in entries:
        lines.append(f"file {concat_path(path)}")
        if duration is not None:
            lines.append(f"duration {duration:.6f}")
    if entries and entries[-1][1] is not None:
        lines.append(f"file {concat_path(entries[-1][0])}")
    return "\n".join(lines) + "\n"


def _meta_escape(text: str) -> str:
    out = []
    for ch in text:
        if ch in "=;#\\\n":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def ffmetadata_chapters(chapters: Sequence[tuple[float, float, str]], title: str = "") -> str:
    lines = [";FFMETADATA1"]
    if title:
        lines.append(f"title={_meta_escape(title)}")
    for start, end, name in chapters:
        lines += [
            "",
            "[CHAPTER]",
            "TIMEBASE=1/1000",
            f"START={int(round(start * 1000))}",
            f"END={int(round(end * 1000))}",
            f"title={_meta_escape(name)}",
        ]
    return "\n".join(lines) + "\n"


# ================================================================ commands


def _base(ffmpeg: str) -> list[str]:
    return [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostdin"]


def fit_filter(s: EncodeSettings, pad_color: str = "#000000") -> str:
    """Scale to fit WxH keeping aspect, pad the rest, fixed fps, yuv420p."""
    return (
        f"scale={s.width}:{s.height}:force_original_aspect_ratio=decrease,"
        f"pad={s.width}:{s.height}:(ow-iw)/2:(oh-ih)/2:color={ffmpeg_color(pad_color)},"
        f"setsar=1,fps={s.fps},format=yuv420p"
    )


def _video_out(s: EncodeSettings, frames: int, out: str | Path) -> list[str]:
    return [
        "-frames:v", str(frames),
        "-r", str(s.fps),
        "-c:v", s.codec,
        "-preset", s.preset,
        "-crf", str(s.crf),
        "-pix_fmt", "yuv420p",
        "-an",
        str(out),
    ]  # fmt: skip


def still_segment(ffmpeg: str, image: str | Path, out: str | Path, frames: int, s: EncodeSettings, pad_color: str = "#000000") -> list[str]:
    return [
        *_base(ffmpeg),
        "-loop", "1", "-framerate", str(s.fps), "-i", str(image),
        "-vf", fit_filter(s, pad_color),
        *_video_out(s, frames, out),
    ]  # fmt: skip


def concat_images_segment(ffmpeg: str, list_file: str | Path, out: str | Path, frames: int, s: EncodeSettings, pad_color: str = "#000000") -> list[str]:
    return [
        *_base(ffmpeg),
        "-f", "concat", "-safe", "0", "-i", str(list_file),
        "-vf", fit_filter(s, pad_color),
        *_video_out(s, frames, out),
    ]  # fmt: skip


def media_segment(
    ffmpeg: str,
    source: str | Path,
    out: str | Path,
    *,
    media_start: float,
    media_duration: float,
    frames: int,
    freeze_seconds: float,
    s: EncodeSettings,
    pad_color: str = "#000000",
    pre_filter: str | None = None,
) -> list[str]:
    vf = fit_filter(s, pad_color)
    if pre_filter:
        vf = f"{pre_filter},{vf}"
    if freeze_seconds > 0:
        vf += f",tpad=stop_mode=clone:stop_duration={freeze_seconds:.3f}"
    return [
        *_base(ffmpeg),
        "-ss", f"{max(0.0, media_start):.3f}",
        "-t", f"{max(0.001, media_duration):.3f}",
        "-i", str(source),
        "-vf", vf,
        *_video_out(s, frames, out),
    ]  # fmt: skip


MAX_ZOOM = 2.5
ZOOM_PAD = 0.6  # margin around the element, as a share of its size


def _even(value: float) -> int:
    return max(2, int(round(value / 2)) * 2)


def zoom_crop(
    box: Sequence[float],
    source: tuple[int, int],
    out: tuple[int, int],
    *,
    max_zoom: float = MAX_ZOOM,
    pad: float = ZOOM_PAD,
) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Crop ``(x, y, w, h)`` of the source around ``box`` (element x, y, w, h) with the output's
    aspect ratio, zoomed at most ``max_zoom``x, kept inside the source; plus the element's callout
    box in output pixels after scaling the crop to ``out``."""
    sw, sh = source
    ow, oh = out
    aspect = ow / oh
    bx, by, bw, bh = (float(v) for v in box)
    w = max(bw * (1 + 2 * pad), bh * (1 + 2 * pad) * aspect, sw / max_zoom)
    w = min(float(sw), w)
    h = w / aspect
    if h > sh:
        h = float(sh)
        w = h * aspect
    cx, cy = bx + bw / 2, by + bh / 2
    x = min(max(0.0, cx - w / 2), sw - w)
    y = min(max(0.0, cy - h / 2), sh - h)
    crop = (_even(w), _even(h), int(x) // 2 * 2, int(y) // 2 * 2)
    crop = (min(crop[0], sw - crop[2]), min(crop[1], sh - crop[3]), crop[2], crop[3])
    k = ow / crop[0]
    callout = (
        max(0, int((bx - crop[2]) * k)), max(0, int((by - crop[3]) * k)),
        max(2, int(bw * k)), max(2, int(bh * k)),
    )  # fmt: skip
    return crop, callout


def zoom_filter(
    crop: tuple[int, int, int, int], callout: tuple[int, int, int, int], out: tuple[int, int], accent: str
) -> str:
    """``crop`` -> scale to the output size -> callout rectangle around the element (brand accent)."""
    w, h, x, y = crop
    cx, cy, cw, ch = callout
    return (
        f"crop={w}:{h}:{x}:{y},scale={out[0]}:{out[1]},"
        f"drawbox=x={cx - 8}:y={cy - 8}:w={cw + 16}:h={ch + 16}:color={ffmpeg_color(accent)}@0.95:t=6"
    )


def agg_command(agg: str, cast: str | Path, out_gif: str | Path, *, font_size: int = 20, fps_cap: int = 30) -> list[str]:
    # A huge idle limit keeps real pauses: cast time must stay equal to video time for sync.
    return [
        agg, "--font-size", str(font_size), "--fps-cap", str(fps_cap),
        "--idle-time-limit", "86400",
        str(cast), str(out_gif),
    ]  # fmt: skip


def caption_filter(vtt: str | Path, s: EncodeSettings) -> str:
    alignment = 8 if s.caption_position == "top" else 2  # ASS numpad alignment
    style = f"FontName={s.caption_font},FontSize={s.caption_size},Alignment={alignment},BorderStyle=3,Outline=1,Shadow=0,MarginV=40"
    return f"subtitles=filename={escape_filter_path(vtt)}:force_style='{style}'"


def audio_graph(*, has_narration: bool, has_music: bool, total_seconds: float, s: EncodeSettings, music_volume: float = 0.25) -> str:
    """Audio filtergraph producing ``[aout]`` (input 1 = narration or silence, input 2 = music)."""
    fmt = f"aformat=sample_rates={SAMPLE_RATE}:channel_layouts=stereo"
    norm = f"loudnorm=I={s.target_lufs:g}:TP={LOUDNORM_TP:g}:LRA={LOUDNORM_LRA},{fmt}"
    if not has_narration:
        return f"[1:a]{fmt}[aout]"
    pad = f"apad=whole_dur={total_seconds:.3f}"
    if not has_music:
        return f"[1:a]{fmt},{pad},{norm}[aout]"
    return (
        f"[1:a]{fmt},{pad},asplit=2[narr][key];"
        f"[2:a]{fmt},volume={music_volume:g}[bg];"
        f"[bg][key]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[duck];"
        f"[narr][duck]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[mix];"
        f"[mix]{norm}[aout]"
    )


def final_command(
    ffmpeg: str,
    segments_list: str | Path,
    out: str | Path,
    *,
    total_seconds: float,
    s: EncodeSettings,
    narration: str | Path | None = None,
    music: str | Path | None = None,
    music_volume: float = 0.25,
    burn_captions: str | Path | None = None,
    chapters: str | Path | None = None,
) -> list[str]:
    argv = [*_base(ffmpeg), "-f", "concat", "-safe", "0", "-i", str(segments_list)]
    if narration is not None:
        argv += ["-i", str(narration)]
    else:
        argv += ["-f", "lavfi", "-t", f"{total_seconds:.3f}", "-i", f"anullsrc=channel_layout=stereo:sample_rate={SAMPLE_RATE}"]
    has_music = narration is not None and music is not None
    next_input = 2
    if has_music:
        argv += ["-stream_loop", "-1", "-i", str(music)]
        next_input += 1
    chapters_index = None
    if chapters is not None:
        argv += ["-f", "ffmetadata", "-i", str(chapters)]
        chapters_index = next_input
    video = f"[0:v]setsar=1,fps={s.fps},format=yuv420p"
    if burn_captions is not None:
        video += "," + caption_filter(burn_captions, s)
    graph = video + "[vout];" + audio_graph(
        has_narration=narration is not None, has_music=has_music, total_seconds=total_seconds, s=s, music_volume=music_volume
    )
    argv += ["-filter_complex", graph, "-map", "[vout]", "-map", "[aout]"]
    if chapters_index is not None:
        argv += ["-map_metadata", str(chapters_index), "-map_chapters", str(chapters_index)]
    argv += [
        "-c:v", s.codec,
        "-preset", s.preset,
        "-crf", str(s.crf),
        "-pix_fmt", "yuv420p",
        "-r", str(s.fps),
        "-s", s.size,
        "-c:a", s.audio_codec,
        "-b:a", s.audio_bitrate,
        "-ar", str(SAMPLE_RATE),
        "-movflags", "+faststart",
        "-t", f"{total_seconds:.3f}",
        str(out),
    ]  # fmt: skip
    return argv


# ================================================================ runner


@dataclass
class FFmpegRunner:
    """Runs argv commands (no shell). ``dry_run`` only records them."""

    ffmpeg: str = "ffmpeg"
    dry_run: bool = False
    timeout: float = DEFAULT_TIMEOUT
    retries: int = 1
    commands: list[list[str]] = field(default_factory=list)

    @classmethod
    def create(cls, configured: str | None = None, *, dry_run: bool = False, **kw: Any) -> FFmpegRunner:
        if dry_run:
            return cls(find_binary("ffmpeg", configured) or "ffmpeg", dry_run=True, **kw)
        return cls(find_ffmpeg(configured), **kw)

    def run(self, argv: Sequence[str]) -> None:
        argv = [str(a) for a in argv]
        self.commands.append(argv)
        if self.dry_run:
            return
        last = ""
        for attempt in range(self.retries + 1):
            try:
                proc = subprocess.run(argv, capture_output=True, timeout=self.timeout, check=False)  # noqa: S603
            except subprocess.TimeoutExpired as exc:
                last = f"timed out after {exc.timeout}s"
                continue
            except OSError as exc:
                raise FFmpegError(f"cannot run {argv[0]}: {exc}") from exc
            if proc.returncode == 0:
                return
            last = proc.stderr.decode("utf-8", "replace")[-2000:]
            logger.warning("%s failed (attempt %d): %s", Path(argv[0]).name, attempt + 1, last.strip()[-300:])
        raise FFmpegError(f"{Path(argv[0]).name} failed: {last.strip()}")


__all__ = [
    "EncodeSettings",
    "FFmpegError",
    "FFmpegNotFoundError",
    "FFmpegRunner",
    "agg_command",
    "audio_graph",
    "caption_filter",
    "concat_images_segment",
    "concat_list",
    "escape_filter_path",
    "ffmetadata_chapters",
    "final_command",
    "find_binary",
    "find_ffmpeg",
    "find_ffprobe",
    "winget_binary",
    "fit_filter",
    "media_segment",
    "still_segment",
    "zoom_crop",
    "zoom_filter",
]
