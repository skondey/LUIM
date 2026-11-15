"""Video Producer sub-agent (task 19.4; Req 5.8, 13.1-13.14).

Renders one lesson MP4 from what earlier agents stored. No LLM is used, so
this is not a :class:`~ddi_ai.agents.base.SubAgent`.

Inputs:

* ``courses/<slug>/scripts/<id>.json`` - :class:`LessonScriptDocument` (shots);
* ``courses/<slug>/narration/<id>.wav`` + ``<id>.timing.json`` - real
  per-section audio spans (optional: without them a silent video is rendered
  on the script's estimated timeline, with a warning);
* ``courses/<slug>/demos/<id>/shotlist.json`` + ``terminal.cast`` /
  ``browser.webm`` - real screen recordings (optional).

Steps:

1. **Shot list (EDL).** :func:`build_edl` gives every script section a frame
   span taken from the narration timing (section *i* runs from its audio start
   to the next section's start, so pauses stay with the section that precedes
   them) and a list of clips:

   * ``slide`` shots - a branded slide (title card, code highlight for code /
     terminal samples, else concept bullets from the narration sentences);
   * ``animation`` shots - the bullet slide with a progressive reveal;
   * ``screen_capture`` shots - the recorded terminal / browser clips of the
     section from the demo shot list (each demo-heavy section has its own
     ``<section_id>.cast``). Terminal casts are paced with ``video.demo``
     (:mod:`ddi_ai.video_pipeline.demo_render`: typing speed, pauses, window
     chrome, zoom to >= ``min_font_px``, split layout with the narrated concept,
     tool icon) and scaled so the demo covers the narration, then the last
     frame is held; narration is never cut. Browser clips keep their timing and
     zoom to the element of each step with a callout. Without recorded media
     the section falls back to a slide (warning); footage is never faked;
   * ``generated_video`` shots - slides, unless ``video.generative_enabled``;
     no generative provider is integrated yet, so even then slides are used
     with a warning (Req 13.6);
   * a short branded outro (``outro_seconds``).
2. **Render** slides with Pillow (:mod:`ddi_ai.video_pipeline.slides`) and
   terminal casts with :mod:`ddi_ai.video_pipeline.compositor`.
3. **Compose / encode** with FFmpeg (:mod:`ddi_ai.video_pipeline.ffmpeg`):
   narration, optional ducked music, -16 LUFS, H.264 1080p30 CRF 23,
   chapters, WebVTT captions (sidecar; burned in when ``video.captions.burn_in``).
4. **Store** ``courses/<slug>/videos/<id>.mp4``, ``<id>.vtt`` and
   ``<id>.edl.json``.

Resumed runs reuse a lesson's stored MP4 / VTT / EDL when nothing that goes into
it changed (:meth:`VideoProducer.input_fingerprint`: script, narration timing +
WAV byte length, demo shot list, video config, brand kit + logo hashes, fonts,
background settings + background image names / sizes; record under
``courses/<slug>/cache/videos/``). ``produce(force=True)``
(``execute.force_regenerate``) always re-renders.

CLI::

    python -m ddi_ai.agents.video_producer --slug docker --lesson s01e01 [--dry-run]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError, model_serializer

from ddi_ai.agents.scriptwriter import LessonScriptDocument, ScriptSection, script_keys
from ddi_ai.brand.kit import REPO_ROOT, BrandKit
from ddi_ai.cache.reuse import fingerprint, remember, reusable_outputs
from ddi_ai.models.base import DomainModel, utc_now
from ddi_ai.storage.files import FileStorage
from ddi_ai.templates.lesson_scripts import DEMO_HEADINGS
from ddi_ai.video_pipeline.captions import CaptionSpan, spans_from_timing, split_sentences, webvtt_for
from ddi_ai.video_pipeline.compositor import (
    CastError,
    Compositor,
    DemoSegment,
    VisualPiece,
    compose_visual_timeline,
    fit_clips,
    held_time,
    insert_holds,
)
from ddi_ai.voice_engine.wav import write_wav_mono
from ddi_ai.video_pipeline.demo_render import (
    DEFAULT_MIN_FONT_PX,
    DEFAULT_PROMPT,
    DemoClipOptions,
    DemoPacing,
    RetimedCast,
    panel_for,
    retime_cast,
)
from ddi_ai.video_pipeline.animation import (
    ANIMATION_STYLES,
    ANIMATION_VERSION,
    AnimationPlan,
    SlideAnimation,
    build_plan,
    default_logo_gif,
)
from ddi_ai.video_pipeline.icons import detect_tool, tool_icon
from ddi_ai.video_pipeline.ffmpeg import (
    EncodeSettings,
    FFmpegError,
    FFmpegRunner,
    ffmetadata_chapters,
    final_command,
    find_binary,
)
from ddi_ai.video_pipeline.slides import (
    SLIDE_RENDER_VERSION,
    BackgroundSettings,
    SlideRender,
    SlideStyle,
    background_inventory,
    ensure_contrast,
    render_code,
    render_concept,
    render_outro,
    render_title_card,
    write_frame,
)
from ddi_ai.visuals.demo_share import DEMO_MISSING, NOT_RECORDED_LABEL, is_hands_on_lesson

logger = logging.getLogger(__name__)

VIDEOS_DIR = "videos"
EDL_SCHEMA_VERSION = 1
DEFAULT_OUTRO_SECONDS = 3.0
MAX_BULLETS = 5
MAX_BULLET_CHARS = 140
MAX_CODE_SLIDES = 3

_SECTION_HEADINGS = {"exercise": "Your turn", "summary": "Key takeaways"}
_CHAPTER_TITLES = {
    "title_card": "Introduction",
    "concept": "Concepts",
    "demo": "Demo",
    "exercise": "Exercise",
    "summary": "Summary",
    "outro": "Outro",
}

Render = Literal["slide", "animation", "screen_capture", "outro"]


class VideoProducerError(RuntimeError):
    """The lesson cannot be rendered (no script, unreadable inputs)."""


# ================================================================ EDL


class EDLClip(DomainModel):
    kind: Literal["slide", "terminal", "browser"]
    template: Literal["title_card", "concept", "code", "outro"] | None = None
    source: str | None = None  # storage key of the recorded media (terminal / browser)
    media_start_seconds: float = Field(default=0.0, ge=0)
    media_end_seconds: float = Field(default=0.0, ge=0)
    frames: int = Field(ge=0)  # media frames shown
    freeze_frames: int = Field(default=0, ge=0)  # last frame held for sync
    reveal: int | None = None  # concept slides: bullets shown
    sample_index: int | None = None  # code slides: script sample shown
    label: str = ""
    failed: bool = False  # the recorded command / step failed (shown as it happened)
    # Paced terminal clip (video.demo): media times are in the paced timeline at this scale
    # of the configured pacing. None: drawn with the recorded timing.
    pace_scale: float | None = None
    zoom_box: list[float] | None = None  # browser clips: element zoomed to, with a callout

    @property
    def total_frames(self) -> int:
        return self.frames + self.freeze_frames


class EDLEntry(DomainModel):
    id: str
    section: str
    shot: str  # shot kind from the script
    render: Render
    fallback: str | None = None  # why the shot kind was not rendered as asked
    # "demo_missing": a Hands_On_Lesson's screen_capture section has no recording. Blocking: the
    # QA demo-presence gate fails the lesson when no real demo is left. None: nothing missing.
    fallback_kind: Literal["demo_missing"] | None = None
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(ge=0)
    start_frame: int = Field(ge=0)
    frames: int = Field(ge=0)
    heading: str = ""
    bullets: list[str] = Field(default_factory=list)
    clips: list[EDLClip] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # Demo shots: side-panel keyword (script marker concept / keyword) and the tool shown
    # with its icon; the icon's source file and licence are recorded at render time.
    demo_keyword: str = ""
    tool: str | None = None
    icon_source: str | None = None
    icon_licence: str | None = None

    @model_serializer(mode="wrap")
    def _omit_default_fallback_kind(self, handler):  # type: ignore[no-untyped-def]
        """Leave ``fallback_kind`` out while it is None: EDLs without a missing demo stay byte-identical."""
        data = handler(self)
        if isinstance(data, dict) and data.get("fallback_kind") is None:
            data.pop("fallback_kind", None)
        return data

    @property
    def duration_seconds(self) -> float:
        return round(self.end_seconds - self.start_seconds, 3)


class EditDecisionList(DomainModel):
    """``courses/<slug>/videos/<lesson_id>.edl.json``."""

    schema_version: int = EDL_SCHEMA_VERSION
    course_slug: str
    lesson_id: str
    lesson_title: str
    fps: int
    width: int
    height: int
    timing_source: Literal["narration", "script"]
    narration: bool
    total_frames: int
    duration_seconds: float
    entries: list[EDLEntry]
    warnings: list[str] = Field(default_factory=list)
    generated_at: str = Field(default_factory=lambda: utc_now().isoformat())


def video_keys(slug: str, lesson_id: str) -> tuple[str, str, str]:
    """``(mp4, vtt, edl)`` storage keys."""
    prefix = f"courses/{slug}/{VIDEOS_DIR}"
    return f"{prefix}/{lesson_id}.mp4", f"{prefix}/{lesson_id}.vtt", f"{prefix}/{lesson_id}.edl.json"


def _bullets(narration: str) -> list[str]:
    out = []
    for sentence in split_sentences(narration)[:MAX_BULLETS]:
        if len(sentence) > MAX_BULLET_CHARS:
            sentence = sentence[: MAX_BULLET_CHARS - 1].rsplit(" ", 1)[0] + "…"
        out.append(sentence)
    return out


def _heading(script: LessonScriptDocument, section: ScriptSection) -> str:
    if section.section == "demo":
        return DEMO_HEADINGS.get(section.attrs.get("demo", ""), "") or "Walkthrough"
    return _SECTION_HEADINGS.get(section.section, script.lesson_title)


def _frame_sink(workdir: Path, name: str) -> Callable[[int, Any], Path]:
    """Writes animated frame ``i`` of slide ``name`` into ``workdir`` (frames are not held in memory)."""

    def sink(index: int, image: Any) -> Path:
        return write_frame(image, workdir / f"{name}_{index:04d}.png")

    return sink


def _split(frames: int, parts: int) -> list[int]:
    parts = max(1, min(parts, frames)) if frames > 0 else 1
    base, extra = divmod(frames, parts)
    return [base] * (parts - 1) + [base + extra]


def _spans(
    script: LessonScriptDocument, timing: Mapping[str, Any] | None, fps: int, warnings: list[str]
) -> tuple[list[tuple[float, float]], Literal["narration", "script"]]:
    sections = script.sections
    rows = list((timing or {}).get("sections") or [])
    if timing is not None and [str(r.get("id")) for r in rows] == [s.id for s in sections]:
        starts = [float(r["start_seconds"]) for r in rows]
        starts[0] = 0.0
        end = max(float(timing.get("duration_seconds") or 0.0), float(rows[-1]["end_seconds"]))
        bounds = [*starts, end]
        return [(bounds[i], bounds[i + 1]) for i in range(len(sections))], "narration"
    if timing is not None:
        warnings.append("narration timing does not match the script sections; using the script timeline")
    return [(s.start_seconds, s.end_seconds) for s in sections], "script"


def _demo_shots(shotlist: Mapping[str, Any] | None, section_id: str, prefix: str) -> list[dict[str, Any]]:
    if not shotlist:
        return []
    shots = []
    for shot in shotlist.get("shots") or []:
        if shot.get("section_id") != section_id or not shot.get("source"):
            continue
        if shot.get("kind") not in ("terminal", "browser"):
            continue
        shots.append({**shot, "key": f"{prefix}/{shot['source']}"})
    return sorted(shots, key=lambda s: s.get("order", 0))


def _media_frames(shot: Mapping[str, Any], fps: int) -> int:
    return max(
        0, int(round(float(shot["media_end_seconds"]) * fps)) - int(round(float(shot["media_start_seconds"]) * fps))
    )


def _clip_for(shot: Mapping[str, Any], frames: int, freeze: int, zoom: bool = False) -> EDLClip:
    bbox = shot.get("bbox") if zoom and shot.get("kind") == "browser" else None
    return EDLClip(
        kind=shot["kind"],
        source=shot["key"],
        media_start_seconds=float(shot["media_start_seconds"]),
        media_end_seconds=float(shot["media_end_seconds"]),
        frames=frames,
        freeze_frames=freeze,
        label=str(shot.get("label") or shot.get("id") or ""),
        failed=bool(shot.get("failed")),
        zoom_box=[float(v) for v in bbox] if bbox and len(bbox) == 4 else None,
    )


def _recorded_clips(shots: Sequence[Mapping[str, Any]], frames: int, fps: int, warnings: list[str]) -> list[EDLClip]:
    """Clips with their recorded timing: last frame frozen when short, end trimmed when long."""
    media = [_media_frames(s, fps) for s in shots]
    fits = fit_clips(media, frames)
    trimmed = sum(media) - sum(f.used_frames for f in fits)
    if trimmed > 0:
        warnings.append(f"recording is {trimmed / fps:.1f}s longer than the narration; end trimmed")
    return [
        _clip_for(shot, fit.used_frames, fit.freeze_frames)
        for shot, fit in zip(shots, fits, strict=True)
        if fit.used_frames or fit.freeze_frames
    ]


def _paced_clips(
    shots: Sequence[Mapping[str, Any]],
    frames: int,
    fps: int,
    casts: Mapping[str, RetimedCast],
    pacing: DemoPacing,
    zoom: bool,
    warnings: list[str],
) -> list[EDLClip]:
    """Narrate-over-demo timing for one shot.

    Consecutive terminal shots of one cast become one clip in the cast's paced
    timeline (:class:`DemoPacing`). All paced clips share one scale chosen so the
    demo covers the narration: ``frames`` (what is left after browser clips,
    which keep their real timing) / paced length, clamped to
    ``[min_pace_scale, max_pace_stretch]``. Shorter: the last frame is held;
    longer even at the fastest pace: the end is trimmed with a warning. The
    narration is never cut and the recorded output is never changed.
    """
    groups: list[list[Mapping[str, Any]]] = []
    for shot in shots:
        if groups and shot["kind"] == "terminal" and groups[-1][0]["kind"] == "terminal" and groups[-1][0]["key"] == shot["key"]:
            groups[-1].append(shot)
        else:
            groups.append([shot])
    items: list[tuple[list[Mapping[str, Any]], RetimedCast | None, float, float]] = []
    for group in groups:
        rc = casts.get(group[0]["key"]) if group[0]["kind"] == "terminal" else None
        if rc is not None and rc.paced:
            a, b = rc.span(float(group[0]["media_start_seconds"]), float(group[-1]["media_end_seconds"]))
            items.append((group, rc, a, b))
        else:
            items += [([s], None, float(s["media_start_seconds"]), float(s["media_end_seconds"])) for s in group]
    flexible = sum((b - a) * fps for _, rc, a, b in items if rc is not None)
    fixed = sum(_media_frames(g[0], fps) for g, rc, _, _ in items if rc is None)
    scale = 1.0
    if flexible > 0:
        room = frames - fixed
        scale = pacing.clamp_scale(room / flexible if room > 0 else 0.0)
    media = [
        max(1, int(round((b - a) * scale * fps))) if rc is not None else _media_frames(g[0], fps)
        for g, rc, a, b in items
    ]
    fits = fit_clips(media, frames)
    trimmed = sum(media) - sum(f.used_frames for f in fits)
    if trimmed > 0:
        warnings.append(
            f"demo is {trimmed / fps:.1f}s longer than the narration even at the fastest pacing; end trimmed"
        )
    clips: list[EDLClip] = []
    for (group, rc, a, b), fit in zip(items, fits, strict=True):
        if fit.used_frames == 0 and fit.freeze_frames == 0:
            continue
        if rc is None:
            clips.append(_clip_for(group[0], fit.used_frames, fit.freeze_frames, zoom))
            continue
        labels = [str(s.get("label") or "") for s in group]
        clips.append(
            EDLClip(
                kind="terminal",
                source=group[0]["key"],
                media_start_seconds=round(a * scale, 6),
                media_end_seconds=round(b * scale, 6),
                frames=fit.used_frames,
                freeze_frames=fit.freeze_frames,
                label=labels[0] + (f" (+{len(labels) - 1} more)" if len(labels) > 1 else ""),
                failed=any(bool(s.get("failed")) for s in group),
                pace_scale=round(scale, 6),
            )
        )
    return clips


def _slide_clips(
    script: LessonScriptDocument, section: ScriptSection, frames: int, bullets: list[str], animate: bool
) -> list[EDLClip]:
    if section.section == "title_card":
        return [EDLClip(kind="slide", template="title_card", frames=frames, label="title card")]
    if section.samples and not animate:
        n = min(len(section.samples), MAX_CODE_SLIDES)
        return [
            EDLClip(kind="slide", template="code", frames=f, sample_index=i, label=f"code sample {i + 1}")
            for i, f in enumerate(_split(frames, n))
        ]
    if animate and bullets:
        counts = _split(frames, len(bullets))
        return [
            EDLClip(kind="slide", template="concept", frames=f, reveal=i + 1, label=f"reveal {i + 1}/{len(counts)}")
            for i, f in enumerate(counts)
        ]
    if section.samples:  # animation of a code-only section
        return [EDLClip(kind="slide", template="code", frames=frames, sample_index=0, label="code sample 1")]
    return [EDLClip(kind="slide", template="concept", frames=frames, reveal=len(bullets), label="concept")]


def build_edl(
    script: LessonScriptDocument,
    timing: Mapping[str, Any] | None = None,
    shotlist: Mapping[str, Any] | None = None,
    *,
    fps: int = 30,
    width: int = 1920,
    height: int = 1080,
    generative_enabled: bool = False,
    outro_seconds: float = DEFAULT_OUTRO_SECONDS,
    available: set[str] | None = None,
    casts: Mapping[str, RetimedCast] | None = None,
    pacing: DemoPacing | None = None,
    zoom: bool = False,
) -> EditDecisionList:
    """Shot list with frame-exact spans. ``available``: storage keys of recorded media that exist (None = trust).

    ``casts`` (storage key -> :func:`~ddi_ai.video_pipeline.demo_render.retime_cast` of that
    cast) with ``pacing``: terminal shots are paced and scaled to cover the narration
    (:func:`_paced_clips`); without them clips keep their recorded timing. ``zoom``:
    browser clips zoom to the element of the step (shot ``bbox``).
    """
    warnings: list[str] = []
    spans, source = _spans(script, timing, fps, warnings)
    demo_prefix = f"courses/{script.course_slug}/demos/{script.lesson_id}"
    if shotlist and shotlist.get("review_required"):
        for reason in shotlist.get("review_reasons") or []:
            warnings.append(f"demo review required: {reason}")

    entries: list[EDLEntry] = []
    hands_on = is_hands_on_lesson(None, script)
    frame_bounds = [int(round(a * fps)) for a, _ in spans] + [int(round(spans[-1][1] * fps))] if spans else [0]
    for i, section in enumerate(script.sections):
        start_frame, end_frame = frame_bounds[i], max(frame_bounds[i], frame_bounds[i + 1])
        frames = end_frame - start_frame
        entry_warnings: list[str] = []
        if frames == 0:
            warnings.append(f"{section.id}: zero-length span; section skipped in the video")
            continue
        bullets = _bullets(section.narration)
        render: Render = "slide"
        fallback: str | None = None
        fallback_kind: Literal["demo_missing"] | None = None
        clips: list[EDLClip] = []
        if section.shot == "screen_capture":
            shots = [
                s for s in _demo_shots(shotlist, section.id, demo_prefix) if available is None or s["key"] in available
            ]
            if shots:
                render = "screen_capture"
                if casts is not None and pacing is not None:
                    clips = _paced_clips(shots, frames, fps, casts, pacing, zoom, entry_warnings)
                else:
                    clips = _recorded_clips(shots, frames, fps, entry_warnings)
            else:
                fallback = "no recorded screen capture for this section; slide shown (footage is never faked)"
                if hands_on:
                    fallback_kind = DEMO_MISSING
        elif section.shot == "animation":
            render = "animation"
        elif section.shot == "generated_video":
            fallback = (
                "video.generative_enabled is on but no generative video provider is integrated; slide shown"
                if generative_enabled
                else "generative video disabled (video.generative_enabled=false); slide shown"
            )
        elif section.shot != "slide":
            fallback = f"unknown shot kind {section.shot!r}; slide shown"
        if not clips:
            if render == "screen_capture":
                render = "slide"
            clips = _slide_clips(script, section, frames, bullets, animate=render == "animation")
        if fallback:
            entry_warnings.append(fallback)
        demo_keyword, tool = "", None
        if section.section == "demo" or render == "screen_capture":
            demo_keyword = str(section.attrs.get("keyword") or section.attrs.get("concept") or "")
            commands = [c for sample in section.samples for c in sample.commands]
            tool = detect_tool(commands, " ".join([demo_keyword, section.attrs.get("concept", "")]))
        heading = script.lesson_title if section.section == "title_card" else _heading(script, section)
        if fallback_kind == DEMO_MISSING:
            heading = f"{heading} ({NOT_RECORDED_LABEL})"  # never presented as a recording
        entries.append(
            EDLEntry(
                demo_keyword=demo_keyword,
                tool=tool,
                id=section.id,
                section=section.section,
                shot=section.shot,
                render=render,
                fallback=fallback,
                fallback_kind=fallback_kind,
                start_seconds=round(spans[i][0], 3),
                end_seconds=round(spans[i][1], 3),
                start_frame=start_frame,
                frames=frames,
                heading=heading,
                bullets=bullets,
                clips=clips,
                warnings=entry_warnings,
            )
        )
        warnings += [f"{section.id}: {w}" for w in entry_warnings]

    total = frame_bounds[-1] if entries else 0
    outro_frames = int(round(max(0.0, outro_seconds) * fps))
    if outro_frames:
        entries.append(
            EDLEntry(
                id="outro",
                section="outro",
                shot="slide",
                render="outro",
                start_seconds=round(total / fps, 3),
                end_seconds=round((total + outro_frames) / fps, 3),
                start_frame=total,
                frames=outro_frames,
                heading=script.course_title,
                clips=[EDLClip(kind="slide", template="outro", frames=outro_frames, label="outro")],
            )
        )
        total += outro_frames
    return EditDecisionList(
        course_slug=script.course_slug,
        lesson_id=script.lesson_id,
        lesson_title=script.lesson_title,
        fps=fps,
        width=width,
        height=height,
        timing_source=source,
        narration=source == "narration",
        total_frames=total,
        duration_seconds=round(total / fps, 3),
        entries=entries,
        warnings=warnings,
    )


def chapters_for(edl: EditDecisionList) -> list[tuple[float, float, str]]:
    chapters: list[tuple[float, float, str]] = []
    for entry in edl.entries:
        title = _CHAPTER_TITLES.get(entry.section, entry.section.title())
        start, end = entry.start_frame / edl.fps, (entry.start_frame + entry.frames) / edl.fps
        if chapters and chapters[-1][2] == title:
            chapters[-1] = (chapters[-1][0], end, title)
        else:
            chapters.append((start, end, title))
    return chapters


# ================================================================ producer


@dataclass
class VideoResult:
    edl: EditDecisionList
    keys: list[str] = field(default_factory=list)  # storage keys written (empty on dry run)
    commands: list[list[str]] = field(default_factory=list)
    webvtt: str = ""
    warnings: list[str] = field(default_factory=list)
    dry_run: bool = False
    reused: bool = False  # inputs unchanged: the stored MP4 / VTT / EDL were kept, nothing rendered


REUSE_STAGE = "videos"
# Bump when the rendering code changes in a way that should invalidate stored videos.
# 2: image / gradient slide backgrounds with effective-background contrast.
# 3: narrate-over-demo: paced / framed / zoomed terminal demos, split layout, tool icons,
#    browser zoom + callouts (recordings are reused: pacing is render-time only).
# 4: Visual_Planner beat plans and rendered Visuals (diagrams, demos, cards) replace slides.
RENDER_VERSION = 4


class VideoProducer:
    """Script + narration + demo recordings -> lesson MP4 / VTT / EDL."""

    def __init__(
        self,
        storage: FileStorage,
        video_config: Any | None = None,
        *,
        kit: BrandKit | None = None,
        dry_run: bool = False,
        use_agg: bool = False,
        outro_seconds: float = DEFAULT_OUTRO_SECONDS,
        burn_captions: bool | None = None,
        runner: FFmpegRunner | None = None,
        pace: Any | None = None,
        branding: Any | None = None,
    ) -> None:
        """``pace``: the active Pace_Profile (``ResolvedPace``). When given, demos use its
        ``ResolvedPace.demo`` typing and hold values instead of ``video.demo`` (Req 2.5)
        and its values are re-checked before each render (Req 2.6).
        ``branding``: the ``branding`` config section (or the app config) that names the
        Default_Branding logo; the children animation reads its GIF (None: repository default)."""
        self.storage = storage
        self.pace = pace
        self.config = video_config
        self.branding = branding
        self._default_logo_cache: tuple[bytes | None, str | None] | None = None
        self.settings = EncodeSettings.from_config(video_config)
        self.kit = kit
        self.dry_run = dry_run
        self.outro_seconds = outro_seconds
        ffmpeg_path = getattr(video_config, "ffmpeg_path", None)
        self.runner = runner or FFmpegRunner.create(ffmpeg_path, dry_run=dry_run)
        self.agg = find_binary("agg") if use_agg else None
        captions = getattr(video_config, "captions", None)
        self.captions_enabled = bool(getattr(captions, "enabled", True))
        self.burn_captions = burn_captions if burn_captions is not None else bool(getattr(captions, "burn_in", False))
        self.generative_enabled = bool(getattr(video_config, "generative_enabled", False))
        # Demo presentation (video.demo): render-time only, recordings are never changed.
        demo = getattr(video_config, "demo", None)
        self.pacing = DemoPacing.from_pace(pace) if pace is not None else DemoPacing.from_config(demo)
        layout = getattr(demo, "layout", "split")
        self.demo_layout = layout if layout in ("split", "full") else "split"
        self.min_font_px = int(getattr(demo, "min_font_px", DEFAULT_MIN_FONT_PX) or DEFAULT_MIN_FONT_PX)
        self.prompt = str(getattr(demo, "prompt", DEFAULT_PROMPT) or DEFAULT_PROMPT)
        self.zoom = bool(getattr(demo, "zoom", True))

    # -------------------------------------------------------------- inputs

    def _json(self, key: str) -> dict[str, Any] | None:
        if not self.storage.exists(key):
            return None
        try:
            data = json.loads(self.storage.read_bytes(key))
        except ValueError as exc:
            raise VideoProducerError(f"{key} is not valid JSON: {exc}") from exc
        return data if isinstance(data, dict) else None

    def load_script(self, slug: str, lesson_id: str) -> LessonScriptDocument:
        _, key = script_keys(slug, lesson_id)
        if not self.storage.exists(key):
            raise VideoProducerError(f"no lesson script at {key}; run the scriptwriter first")
        try:
            return LessonScriptDocument.model_validate_json(self.storage.read_bytes(key))
        except ValidationError as exc:
            raise VideoProducerError(f"{key} is not a valid lesson script: {exc}") from exc

    def plan(self, slug: str, lesson_id: str) -> tuple[LessonScriptDocument, EditDecisionList, dict[str, Any] | None, list[str]]:
        script = self.load_script(slug, lesson_id)
        warnings: list[str] = []
        wav_key = f"courses/{slug}/narration/{lesson_id}.wav"
        timing = self._json(f"courses/{slug}/narration/{lesson_id}.timing.json")
        if timing is None or not self.storage.exists(wav_key):
            warnings.append("narration missing; rendering a silent video on the script timeline")
            timing = None
        shotlist = self._json(f"courses/{slug}/demos/{lesson_id}/shotlist.json")
        prefix = f"courses/{slug}/demos/{lesson_id}"
        available = set(self.storage.list(prefix)) if shotlist else set()
        casts = self._retimed_casts(shotlist, prefix, available, warnings) if not self.agg else None
        edl = build_edl(
            script,
            timing,
            shotlist,
            fps=self.settings.fps,
            width=self.settings.width,
            height=self.settings.height,
            generative_enabled=self.generative_enabled,
            outro_seconds=self.outro_seconds,
            available=available,
            casts=casts,
            pacing=self.pacing if casts is not None else None,
            zoom=self.zoom,
        )
        edl.warnings[:0] = warnings
        return script, edl, timing, warnings

    def _retimed_casts(
        self, shotlist: Mapping[str, Any] | None, prefix: str, available: set[str], warnings: list[str]
    ) -> dict[str, RetimedCast]:
        """Paced timeline of every recorded terminal cast the shot list uses (read-only)."""
        out: dict[str, RetimedCast] = {}
        for shot in (shotlist or {}).get("shots") or []:
            if shot.get("kind") != "terminal" or not shot.get("source"):
                continue
            key = f"{prefix}/{shot['source']}"
            if key in out or key not in available:
                continue
            try:
                out[key] = retime_cast(self.storage.read_bytes(key).decode("utf-8"), self.pacing)
            except (CastError, OSError, UnicodeDecodeError) as exc:
                warnings.append(f"{shot['source']}: cannot pace the recording ({exc}); recorded timing kept")
        return out

    def _demo_options(self, script: LessonScriptDocument, entry: EDLEntry, clip: EDLClip) -> DemoClipOptions:
        return DemoClipOptions(
            pacing=self.pacing,
            scale=float(clip.pace_scale or 1.0),
            layout=self.demo_layout,  # type: ignore[arg-type]
            min_font=self.min_font_px,
            prompt=self.prompt,
            title=f"bash — {script.lesson_title}",
            tool=entry.tool,
        )

    # -------------------------------------------------------------- rendering

    def _slide(
        self,
        style: SlideStyle,
        script: LessonScriptDocument,
        section: ScriptSection | None,
        entry: EDLEntry,
        clip: EDLClip,
        index: int = 0,
        total: int = 0,
        animation: SlideAnimation | None = None,
    ) -> SlideRender:
        # Background is chosen per lesson + EDL entry, so the reveals of one
        # animated section keep the same background. ``total`` EDL entries > 0
        # adds the lesson progress bar (entry ``index`` of ``total``, bugfix 2.10).
        # ``animation`` (children style) makes the render a frame sequence.
        bg: dict[str, Any] = {
            "lesson": f"{script.course_slug}/{script.lesson_id}",
            "slide_index": index,
            "progress": (index, total) if 0 <= index < total else None,
            "animation": animation,
        }
        if clip.template == "title_card":
            return render_title_card(style, title=script.lesson_title, subtitle=script.course_title, label=f"Lesson {script.lesson_id}", **bg)
        if clip.template == "outro":
            return render_outro(style, course_title=script.course_title, **bg)
        if clip.template == "code" and section is not None and section.samples:
            sample = section.samples[clip.sample_index or 0]
            return render_code(style, heading=entry.heading, code=sample.code, caption=sample.caption or "", language=sample.language, **bg)
        return render_concept(style, heading=entry.heading, bullets=entry.bullets, reveal=clip.reveal, **bg)

    def _local(self, key: str, workdir: Path, cache: dict[str, Path]) -> Path:
        if key not in cache:
            path = workdir / "inputs" / key.replace("/", "_")
            path.parent.mkdir(parents=True, exist_ok=True)
            with self.storage.open(key) as src, open(path, "wb") as dst:
                while chunk := src.read(1 << 20):
                    dst.write(chunk)
            cache[key] = path
        return cache[key]

    def _music(self, warnings: list[str]) -> Path | None:
        configured = getattr(self.config, "music_path", None)
        if not configured:
            return None
        path = Path(configured)
        path = path if path.is_absolute() else REPO_ROOT / path
        if not path.is_file():
            warnings.append(f"background music {configured} not found; rendering without music")
            return None
        return path

    # -------------------------------------------------------------- reuse

    def _byte_length(self, key: str) -> int | None:
        if not self.storage.exists(key):
            return None
        with self.storage.open(key) as fh:
            fh.seek(0, 2)
            return fh.tell()

    def _brand_part(self) -> Any:
        """Brand kit content + sha256 of the prepared logo files (small PNGs)."""
        if self.kit is None:
            return None
        logos: dict[str, str | None] = {}
        for name, logo in self.kit.logos.items():
            try:
                path = self.kit.resolve(logo.prepared)
                logos[name] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
            except (OSError, ValueError, AttributeError):
                logos[name] = None
        return {"kit": self.kit.model_dump(mode="json"), "logos": logos}

    def _backgrounds_part(self, style: SlideStyle | None) -> dict[str, Any]:
        """Background settings + every background image name and byte size (adding / replacing a photo re-renders)."""
        settings = getattr(style, "backgrounds", None)
        if not isinstance(settings, BackgroundSettings):
            settings = BackgroundSettings.from_config(getattr(self.config, "backgrounds", None))
        return {"settings": settings.fingerprint(), "images": background_inventory(settings.dir)}

    def _default_logo(self) -> tuple[bytes | None, str | None]:
        """``(GIF bytes, None)`` when the Default_Branding logo is an animated GIF, else ``(None, reason)``; cached."""
        if self._default_logo_cache is None:
            self._default_logo_cache = default_logo_gif(self.branding)
        return self._default_logo_cache

    def _animation_settings(self) -> Any:
        """``video.animation`` (the frame budget); the schema defaults when the config has none."""
        from ddi_ai.config.schema import VideoAnimation

        configured = getattr(self.config, "animation", None)
        return configured if configured is not None else VideoAnimation()

    def _animation_part(self, animation: str) -> dict[str, Any]:
        """What an animated run's rendering depends on beyond the static inputs (animated runs only)."""
        gif, _ = self._default_logo()
        return {
            "style": animation,
            "version": ANIMATION_VERSION,
            "settings": self._animation_settings().model_dump(mode="json"),
            "logo": hashlib.sha256(gif).hexdigest() if gif is not None else None,
        }

    def input_fingerprint(
        self, slug: str, lesson_id: str, style: SlideStyle | None = None, *, animation: str | None = None
    ) -> str:
        """Fingerprint of everything that goes into the lesson video (see ddi_ai.cache.reuse).

        ``animation`` (a style from :data:`ANIMATION_STYLES`) adds the animation inputs. Without it the
        fingerprint is the same as before animation existed, so stored videos of ordinary runs stay valid.
        """
        _, script_key = script_keys(slug, lesson_id)
        narration = f"courses/{slug}/narration/{lesson_id}"
        demos = f"courses/{slug}/demos/{lesson_id}"
        shotlist = self._json(f"{demos}/shotlist.json")
        fonts = getattr(style, "fonts", None)
        # ``animation`` is excluded: it enters below, and only for animated runs.
        config = self.config.model_dump(mode="json", exclude={"animation"}) if hasattr(self.config, "model_dump") else self.config
        return fingerprint(
            {"render_version": RENDER_VERSION, "slide_render_version": SLIDE_RENDER_VERSION},
            self._json(script_key),
            self._json(f"{narration}.timing.json"),
            self._byte_length(f"{narration}.wav"),
            shotlist,
            sorted(self.storage.list(demos)) if shotlist else [],
            {
                "config": config,
                "settings": asdict(self.settings),
                "outro_seconds": self.outro_seconds,
                "burn_captions": self.burn_captions,
                "captions_enabled": self.captions_enabled,
                "generative_enabled": self.generative_enabled,
                "agg": bool(self.agg),
            },
            self._brand_part(),
            {role: getattr(getattr(fonts, role, None), "name", None) for role in ("heading", "body", "mono")},
            self._backgrounds_part(style),
            # Only with an explicit Pace_Profile, so fingerprints without one are unchanged.
            *([{"pace": self._pace_part()}] if self.pace is not None else []),
            # Only for an animated run (children style), so ordinary fingerprints are unchanged.
            *([{"animation": self._animation_part(animation)}] if animation else []),
        )

    def _pace_part(self) -> Any:
        pace = self.pace
        return pace.to_dict() if hasattr(pace, "to_dict") else dict(pace)  # type: ignore[union-attr]

    def _reused(self, slug: str, lesson_id: str, fp: str) -> VideoResult | None:
        keys = reusable_outputs(self.storage, slug, REUSE_STAGE, lesson_id, fp)
        mp4_key, vtt_key, edl_key = video_keys(slug, lesson_id)
        if keys is None or not all(k in keys and self.storage.exists(k) for k in (mp4_key, vtt_key, edl_key)):
            return None
        try:
            edl = EditDecisionList.model_validate_json(self.storage.read_bytes(edl_key))
            vtt = self.storage.read_bytes(vtt_key).decode("utf-8")
        except (OSError, ValueError):
            return None
        logger.info("video %s/%s: inputs unchanged; reusing %s", slug, lesson_id, mp4_key)
        return VideoResult(edl, [mp4_key, vtt_key, edl_key], [], vtt, list(edl.warnings), False, reused=True)

    def produce(self, slug: str, lesson_id: str, *, force: bool = False, animation: str | None = None) -> VideoResult:
        """Render the lesson; reuse the stored outputs when no input changed (unless ``force``).

        ``animation``: ``"children"`` renders the slides as animated frame sequences (animated GIF
        logo on title cards and the outro, background motion, text fade-in) within the frame budget
        of ``video.animation``. None renders the static slides exactly as before.
        """
        if animation is not None and animation not in ANIMATION_STYLES:
            raise VideoProducerError(f"unknown animation style {animation!r}")
        if self.pace is not None:
            # Req 2.6: refuse before anything is rendered; stored outputs stay as they are.
            from ddi_ai.pacing.preflight import assert_render_inputs

            assert_render_inputs(self.pace, step="render")
        script, edl, timing, _ = self.plan(slug, lesson_id)
        warnings = list(edl.warnings)
        style = SlideStyle.from_kit(
            self.kit,
            domain=script.domain,
            program_name=script.course_title,
            backgrounds=getattr(self.config, "backgrounds", None),
        )
        fp = "" if self.dry_run else self.input_fingerprint(slug, lesson_id, style, animation=animation)
        if fp and not force:
            reused = self._reused(slug, lesson_id, fp)
            if reused is not None:
                return reused
        # Font fallbacks are process-wide and already logged once by slides.find_fonts;
        # repeating them in every lesson's warnings is noise.
        font_warnings = set(style.fonts.warnings)
        warnings += [w for w in style.warnings if w not in warnings and w not in font_warnings]
        sections = {s.id: s for s in script.sections}
        s = self.settings
        mp4_key, vtt_key, edl_key = video_keys(slug, lesson_id)
        start_cmd = len(self.runner.commands)
        anim_plan: AnimationPlan | None = None
        if animation is not None:
            # The frame budget is per lesson: every slide's length is known from the EDL.
            slide_frames = [c.total_frames for e in edl.entries for c in e.clips if c.kind == "slide"]
            logo_gif, logo_warning = self._default_logo()
            anim_plan = build_plan(
                slide_frames, style=animation, video_fps=s.fps, settings=self._animation_settings(),
                logo_gif=logo_gif, logo_warning=logo_warning,
            )  # fmt: skip
            warnings += [w for w in anim_plan.warnings if w not in warnings]

        with tempfile.TemporaryDirectory(prefix="ddi_video_") as tmp:
            work = Path(tmp)
            comp = Compositor(self.runner, s, style, work, agg=self.agg)
            cache: dict[str, Path] = {}
            # ident -> (PNG path of a static slide, or frame paths of an animated one, and each frame's video frames)
            slide_cache: dict[tuple, tuple[list[Path], list[int] | None]] = {}
            theme_text, _ = ensure_contrast(style.code_panel or style.background, style.accent)
            for index, entry in enumerate(edl.entries):
                section = sections.get(entry.id)
                if entry.tool and entry.render == "screen_capture":
                    icon = tool_icon(entry.tool, 88, fill=style.accent, text_color=theme_text)
                    if icon is not None:
                        entry.icon_source, entry.icon_licence = icon.source, icon.licence
                offset = 0  # frames of this entry before the current clip (side panel timing)
                for clip in entry.clips:
                    clip_offset, offset = offset, offset + clip.total_frames
                    if clip.kind == "slide":
                        ident = (entry.id, clip.template, clip.reveal, clip.sample_index)
                        if ident not in slide_cache:
                            n = len(slide_cache)
                            slide_anim = None
                            if anim_plan is not None:
                                slide_anim = anim_plan.slide(clip.total_frames, sink=_frame_sink(work, f"slide_{n:04d}"))
                            anim_kw = {"animation": slide_anim} if slide_anim is not None else {}
                            render = self._slide(style, script, section, entry, clip, index, len(edl.entries), **anim_kw)
                            warnings += [w for w in render.warnings if w not in warnings]
                            if not render.contrast_ok:  # ensure_contrast makes this unreachable; keep the guard
                                warnings.append(f"{entry.id}: slide text below WCAG AA contrast")
                            if slide_anim is None:
                                slide_cache[ident] = ([render.save(work / f"slide_{n:04d}.png")], None)
                            else:
                                slide_cache[ident] = (list(render.frame_paths), list(render.frame_counts))
                        paths, counts = slide_cache[ident]
                        if counts is None:
                            comp.slide(paths[0], clip.total_frames)
                        else:
                            comp.slide_frames(paths, counts, clip.total_frames)
                        continue
                    local = self._local(clip.source or "", work, cache)
                    try:
                        if clip.kind == "terminal" and clip.pace_scale is not None:
                            panel = panel_for(
                                entry.demo_keyword or entry.heading, entry.bullets,
                                entry_frames=entry.frames, offset_frames=clip_offset,
                            )  # fmt: skip
                            comp.terminal(local, media_start=clip.media_start_seconds, frames=clip.frames,
                                          freeze_frames=clip.freeze_frames, title=clip.label,
                                          demo=self._demo_options(script, entry, clip), panel=panel)  # fmt: skip
                        elif clip.kind == "terminal":
                            comp.terminal(local, media_start=clip.media_start_seconds, frames=clip.frames,
                                          freeze_frames=clip.freeze_frames, title=clip.label)  # fmt: skip
                        else:
                            comp.media(local, media_start=clip.media_start_seconds, frames=clip.frames,
                                       freeze_frames=clip.freeze_frames, zoom_box=clip.zoom_box)  # fmt: skip
                    except (CastError, OSError, UnicodeDecodeError) as exc:
                        raise VideoProducerError(f"{entry.id}: cannot use recording {clip.source}: {exc}") from exc

            # captions follow the real audio; a silent video gets an empty caption file
            vtt = "WEBVTT\n"
            if timing is not None and self.captions_enabled:
                spans = spans_from_timing(timing, {sec.id: sec.narration for sec in script.sections})
                vtt = webvtt_for(spans)
            elif timing is None:
                warnings.append("no narration audio, so no captions were generated")
            vtt_path = work / "captions.vtt"
            vtt_path.write_text(vtt, encoding="utf-8")
            chapters_path = work / "chapters.txt"
            chapters_path.write_text(ffmetadata_chapters(chapters_for(edl), title=script.lesson_title), encoding="utf-8")

            narration = self._local(f"courses/{slug}/narration/{lesson_id}.wav", work, cache) if timing is not None else None
            music = self._music(warnings) if narration is not None else None
            out = work / "lesson.mp4"
            self.runner.run(
                final_command(
                    self.runner.ffmpeg,
                    comp.segments_list(),
                    out,
                    total_seconds=edl.total_frames / s.fps,
                    s=s,
                    narration=narration,
                    music=music,
                    music_volume=float(getattr(self.config, "music_volume", 0.25)),
                    burn_captions=vtt_path if (self.burn_captions and timing is not None and self.captions_enabled) else None,
                    chapters=chapters_path,
                )
            )
            edl.warnings = warnings
            keys: list[str] = []
            if not self.dry_run:
                with open(out, "rb") as fh:
                    keys.append(self.storage.save(mp4_key, fh))
                keys.append(self.storage.save(vtt_key, vtt.encode("utf-8")))
                keys.append(self.storage.save(edl_key, (edl.to_json() + "\n").encode("utf-8")))
                remember(self.storage, slug, REUSE_STAGE, lesson_id, fp, keys)
        for w in warnings:
            logger.warning("video %s/%s: %s", slug, lesson_id, w)
        return VideoResult(edl, keys, self.runner.commands[start_cmd:], vtt, warnings, self.dry_run)

    # -------------------------------------------------------------- visual timeline (task 18.17)

    def _visual_edl(
        self, script: LessonScriptDocument, pieces: Sequence[VisualPiece], kinds: Mapping[str, str]
    ) -> EditDecisionList:
        """EDL of a visual render: one entry per encoded piece (demo pieces are ``screen_capture``,
        so :func:`ddi_ai.visuals.demo_share.measured_demo_share` and the chapters keep working)."""
        fps = self.settings.fps
        entries: list[EDLEntry] = []
        for i, p in enumerate(pieces):
            is_demo = p.kind == "demo"
            section = kinds.get(p.visual_id or "", "concept") if p.kind != "blank" else "title_card"
            entries.append(
                EDLEntry(
                    id=f"{p.visual_id or 'blank'}#{i + 1}",
                    section=section,
                    shot="screen_capture" if is_demo else "slide",
                    render="screen_capture" if is_demo else "slide",
                    start_seconds=round(p.start_frame / fps, 3),
                    end_seconds=round((p.start_frame + p.frames) / fps, 3),
                    start_frame=p.start_frame,
                    frames=p.frames,
                    heading=script.lesson_title,
                    clips=[EDLClip(kind="terminal" if is_demo else "slide", frames=p.frames,
                                   label=p.motion or (f"keyframe {p.keyframe}" if p.keyframe is not None else p.kind))],
                )  # fmt: skip
            )
        total = sum(p.frames for p in pieces)
        return EditDecisionList(
            course_slug=script.course_slug, lesson_id=script.lesson_id, lesson_title=script.lesson_title,
            fps=fps, width=self.settings.width, height=self.settings.height, timing_source="narration",
            narration=True, total_frames=total, duration_seconds=round(total / fps, 3), entries=entries,
        )  # fmt: skip

    def produce_visual(
        self,
        slug: str,
        lesson_id: str,
        schedule: Any,
        *,
        keyframes: Mapping[str, Sequence[str]],
        demos: Mapping[str, Mapping[str, Any]] | None = None,
        captions: Sequence[tuple[float, float, str]] = (),
        section_kinds: Mapping[str, str] | None = None,
    ) -> VideoResult:
        """Compose a visual-rich lesson MP4 under its *existing* narration (no synthesis).

        ``schedule`` is the :class:`~ddi_ai.visuals.timeline.Schedule`;
        ``keyframes`` maps each diagram Visual id to its keyframe PNG storage keys
        (Build_Step order); ``demos`` maps each demo Visual id to ``{kind, source,
        start_s, end_s, label, bbox}`` (``source`` = recording storage key);
        ``captions`` are ``(start, end, text)`` narration-time sentence spans;
        ``section_kinds`` maps Visual ids to the script section kind (chapters).
        The schedule's dwell holds are inserted as silence into the narration, and
        the captions are shifted by the same amounts. Stores MP4 / VTT / EDL at
        :func:`video_keys` (nothing on a dry run).
        """
        if self.pace is not None:
            from ddi_ai.pacing.preflight import assert_render_inputs

            assert_render_inputs(self.pace, step="render")
        from PIL import Image

        from ddi_ai.voice_engine.wav import read_wav_mono

        script = self.load_script(slug, lesson_id)
        warnings: list[str] = []
        style = SlideStyle.from_kit(
            self.kit, domain=script.domain, program_name=script.course_title,
            backgrounds=getattr(self.config, "backgrounds", None),
        )  # fmt: skip
        s = self.settings
        mp4_key, vtt_key, edl_key = video_keys(slug, lesson_id)
        wav_key = f"courses/{slug}/narration/{lesson_id}.wav"
        holds = list(getattr(schedule, "holds", ()) or ())
        start_cmd = len(self.runner.commands)
        with tempfile.TemporaryDirectory(prefix="ddi_visual_") as tmp:
            work = Path(tmp)
            comp = Compositor(self.runner, s, style, work, agg=None)
            cache: dict[str, Path] = {}
            frames = {vid: [self._local(k, work, cache) for k in keys] for vid, keys in keyframes.items()}
            segments: dict[str, DemoSegment] = {}
            for vid, d in (demos or {}).items():
                source = str(d.get("source") or "")
                if not source or not self.storage.exists(source):
                    warnings.append(f"demo Visual {vid}: recording {source or '(none)'} missing")
                    continue
                bbox = d.get("bbox")
                segments[vid] = DemoSegment(
                    kind=str(d.get("kind") or "terminal"), path=self._local(source, work, cache),
                    start_s=float(d.get("start_s") or 0.0), end_s=float(d.get("end_s") or 0.0),
                    label=str(d.get("label") or ""),
                    zoom_box=[float(v) for v in bbox] if self.zoom and bbox and len(bbox) == 4 else None,
                )  # fmt: skip
            background = work / "background.png"
            Image.new("RGB", (s.width, s.height), style.background).save(background, format="PNG")
            pieces = compose_visual_timeline(comp, schedule, frames, segments, background=background, warnings=warnings)

            narration: Path | None = None
            if self.storage.exists(wav_key):
                samples, rate = read_wav_mono(self.storage.read_bytes(wav_key))
                narration = work / "narration_held.wav"
                narration.write_bytes(write_wav_mono(insert_holds(samples, rate, holds), rate))
            else:
                warnings.append("narration missing; rendering a silent video")
            vtt = "WEBVTT\n"
            if narration is not None and self.captions_enabled and captions:
                spans = [CaptionSpan(held_time(a, holds), held_time(b, holds, end=True), text)
                         for a, b, text in captions if text]  # fmt: skip
                vtt = webvtt_for(spans)
            vtt_path = work / "captions.vtt"
            vtt_path.write_text(vtt, encoding="utf-8")
            edl = self._visual_edl(script, pieces, section_kinds or {})
            chapters_path = work / "chapters.txt"
            chapters_path.write_text(ffmetadata_chapters(chapters_for(edl), title=script.lesson_title), encoding="utf-8")
            out = work / "lesson.mp4"
            self.runner.run(
                final_command(
                    self.runner.ffmpeg, comp.segments_list(), out, total_seconds=edl.total_frames / s.fps, s=s,
                    narration=narration, music=self._music(warnings) if narration is not None else None,
                    music_volume=float(getattr(self.config, "music_volume", 0.25)),
                    burn_captions=vtt_path if (self.burn_captions and narration is not None and self.captions_enabled) else None,
                    chapters=chapters_path,
                )
            )  # fmt: skip
            edl.warnings = warnings
            keys: list[str] = []
            if not self.dry_run:
                if not out.is_file():
                    raise VideoProducerError(f"{slug}/{lesson_id}: ffmpeg wrote no video")
                with open(out, "rb") as fh:
                    keys.append(self.storage.save(mp4_key, fh))
                keys.append(self.storage.save(vtt_key, vtt.encode("utf-8")))
                keys.append(self.storage.save(edl_key, (edl.to_json() + "\n").encode("utf-8")))
        for w in warnings:
            logger.warning("visual video %s/%s: %s", slug, lesson_id, w)
        return VideoResult(edl, keys, self.runner.commands[start_cmd:], vtt, warnings, self.dry_run)


# ================================================================ CLI


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render the MP4 of one lesson.")
    parser.add_argument("--slug", required=True, help="course slug")
    parser.add_argument("--lesson", required=True, help="lesson id, e.g. s01e01")
    parser.add_argument("--profile", choices=["dev", "test", "prod"], default=None)
    parser.add_argument("--dry-run", action="store_true", help="print the FFmpeg commands; write nothing")
    parser.add_argument("--agg", action="store_true", help="render terminal casts with agg when it is on PATH")
    parser.add_argument("--burn-captions", action="store_true", help="burn captions into the picture")
    args = parser.parse_args(list(argv) if argv is not None else None)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    from ddi_ai.config.loader import load_config
    from ddi_ai.storage.files import get_storage

    try:
        config = load_config(args.profile)
        producer = VideoProducer(
            get_storage(),
            config.video,
            dry_run=args.dry_run,
            use_agg=args.agg,
            burn_captions=True if args.burn_captions else None,
        )
        result = producer.produce(args.slug, args.lesson)
    except (VideoProducerError, FFmpegError, ValidationError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    edl = result.edl
    print(f"{edl.lesson_id}: {len(edl.entries)} shots, {edl.duration_seconds:.1f}s ({edl.timing_source} timing)")
    if result.dry_run:
        import shlex

        for cmd in result.commands:
            print("  " + shlex.join(cmd))
    for key in result.keys:
        print(f"  {key}")
    for w in result.warnings:
        print(f"  warning: {w}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "EDLClip",
    "EDLEntry",
    "EditDecisionList",
    "VideoProducer",
    "VideoProducerError",
    "VideoResult",
    "build_edl",
    "chapters_for",
    "video_keys",
]
