"""Preservation tests, spec ``author-voice-and-video-quality-fix``, Property 2 (bugfix.md 3.7, 3.8).

Demos keep showing only real recorded output. The C4 fix may change pacing, framing, zoom
and styling, but never what is shown:

* 3.7: for generated casts and the demo presentation settings the Video_Producer reads from
  config (``video.demo``), ``unrecorded_lines(clip, cast) == []`` on every emulator state
  and on every frame shown. ``tests/visuals/test_demo_real_output_property.py`` covers
  arbitrary overlay settings; this file ties the check to the configured settings, so a
  changed default (typing rate, ``min_font_px``, prompt, layout) is checked too.
* 3.7 / 3.8: in the EDL, every clip of a ``screen_capture`` entry is a recorded terminal or
  browser shot from the lesson's shot list, with its recorded media span unchanged. A
  browser zoom box is an overlay only.

Observed on the unfixed code (read, not run): ``build_edl`` without paced casts uses
``_recorded_clips``, whose clips copy ``kind``, ``source`` (``courses/<slug>/demos/<id>/<file>``),
``media_start_seconds``, ``media_end_seconds`` and ``failed`` from the shot; ``zoom_box`` is the
shot's ``bbox`` only for browser shots with ``zoom=True``.

Offline: no Docker, no ffmpeg, no network.
"""

from __future__ import annotations

import functools
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.agents.scriptwriter import LessonScriptDocument, ScriptSection
from ddi_ai.agents.video_producer import build_edl
from ddi_ai.brand.kit import load_brand_kit
from ddi_ai.config.loader import load_config
from ddi_ai.video_pipeline.demo_render import (
    DEFAULT_MIN_FONT_PX,
    DEFAULT_PROMPT,
    DemoClipOptions,
    DemoPacing,
    frame_plan,
    prepare_clip,
    unrecorded_lines,
)
from ddi_ai.video_pipeline.slides import SlideStyle
from tests.visuals.test_demo_real_output_property import sessions

SLUG = "docker"
LESSON_ID = "s02e01"
FPS = 30
PREFIX = f"courses/{SLUG}/demos/{LESSON_ID}"


@functools.cache
def _style() -> SlideStyle:
    return SlideStyle.from_kit(load_brand_kit(), domain="software")


@functools.cache
def configured_options() -> tuple[DemoPacing, str, int, str]:
    """``(pacing, layout, min_font, prompt)`` exactly as ``VideoProducer.__init__`` reads ``video.demo``."""
    demo = getattr(load_config("test", env={}).video, "demo", None)
    layout = getattr(demo, "layout", "split")
    return (
        DemoPacing.from_config(demo),
        layout if layout in ("split", "full") else "split",
        int(getattr(demo, "min_font_px", DEFAULT_MIN_FONT_PX) or DEFAULT_MIN_FONT_PX),
        str(getattr(demo, "prompt", DEFAULT_PROMPT) or DEFAULT_PROMPT),
    )


# ------------------------------------------------------------------ 3.7 cast frames


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    session=sessions(),
    scale=st.floats(min_value=0.5, max_value=1.5),
    start=st.integers(0, 90),
    frames=st.integers(1, 240),
    freeze=st.integers(0, 60),
)
def test_configured_demo_presentation_shows_only_recorded_text(session, scale, start, frames, freeze):
    """**Validates: Requirements 3.7** (Property 2)."""
    cast, _recorded = session
    pacing, layout, min_font, prompt = configured_options()
    options = DemoClipOptions(pacing=pacing, scale=scale, layout=layout, min_font=min_font, prompt=prompt,  # type: ignore[arg-type]
                              title="bash — Demo", tool="docker")  # fmt: skip
    clip = prepare_clip(cast, _style(), options)
    plan = frame_plan(clip.states, clip.layout, start_frame=start, frames=frames, freeze_frames=freeze)
    keys = list(dict.fromkeys(k for k, _ in plan))

    assert unrecorded_lines(clip, cast) == []
    assert unrecorded_lines(clip, cast, keys) == []


# ------------------------------------------------------------------ 3.7 / 3.8 EDL clips


@st.composite
def recorded_lessons(draw) -> tuple[LessonScriptDocument, dict[str, Any], set[str]]:
    """A hands-on script with 1-3 recorded ``screen_capture`` sections and their shot list."""
    n_demo = draw(st.integers(1, 3))
    names = ["title_card", *["demo"] * n_demo, "summary"]
    sections, shots, t = [], [], 0.0
    for i, name in enumerate(names, start=1):
        seconds = draw(st.integers(min_value=20, max_value=900)) / 10
        start, end = round(t, 1), round(t + seconds, 1)
        sid = f"shot_{i:02d}"
        shot = "screen_capture" if name == "demo" else "slide"
        attrs = {"section": name, "shot": shot, **({"demo": "screen_capture"} if name == "demo" else {})}
        sections.append(ScriptSection(id=sid, section=name, shot=shot, attrs=attrs, start_seconds=start,
                                      end_seconds=end, narration="We run it now.", word_count=4))  # fmt: skip
        t = end
        if name != "demo":
            continue
        for _ in range(draw(st.integers(1, 3))):
            kind = draw(st.sampled_from(("terminal", "browser")))
            media_start = draw(st.integers(0, 2000)) / 100
            media_end = media_start + draw(st.integers(20, 1000)) / 100
            shot_doc = {
                "id": f"demo_{len(shots) + 1:02d}", "order": len(shots) + 1, "kind": kind,
                "source": "terminal.cast" if kind == "terminal" else "browser.webm", "section_id": sid,
                "label": f"step {len(shots) + 1}", "media_start_seconds": media_start, "media_end_seconds": media_end,
                "failed": draw(st.booleans()), "status": "ok",
            }  # fmt: skip
            if kind == "browser" and draw(st.booleans()):
                shot_doc["bbox"] = [0.1, 0.2, 0.5, 0.4]
            shots.append(shot_doc)
    doc = LessonScriptDocument(
        course_slug=SLUG, course_title="Docker", lesson_id=LESSON_ID, lesson_title="Docker CLI basics",
        lesson_type="hands-on", template="hands_on.md", domain="software", technical=True, physical_skill=False,
        words_per_minute=150, planned_seconds=int(t), estimated_seconds=t, sections=sections,
    )  # fmt: skip
    shotlist = {"schema_version": 1, "course_slug": SLUG, "lesson_id": LESSON_ID, "shots": shots}
    available = {f"{PREFIX}/terminal.cast", f"{PREFIX}/browser.webm"}
    return doc, shotlist, available


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(lesson=recorded_lessons(), zoom=st.booleans())
def test_screen_capture_clips_are_the_recorded_shots_unchanged(lesson, zoom):
    """**Validates: Requirements 3.7, 3.8** (Property 2): recorded media only; zoom is an overlay."""
    doc, shotlist, available = lesson
    edl = build_edl(doc, shotlist=shotlist, available=available, fps=FPS, zoom=zoom)

    by_section: dict[str, list[dict[str, Any]]] = {}
    for shot in shotlist["shots"]:
        by_section.setdefault(shot["section_id"], []).append(shot)
    demo_entries = [e for e in edl.entries if e.shot == "screen_capture"]
    assert [e.id for e in demo_entries] == list(by_section)
    for entry in demo_entries:
        assert entry.render == "screen_capture" and entry.fallback is None
        recorded = [
            (s["kind"], f"{PREFIX}/{s['source']}", float(s["media_start_seconds"]), float(s["media_end_seconds"]),
             bool(s["failed"]))
            for s in sorted(by_section[entry.id], key=lambda s: s["order"])
        ]  # fmt: skip
        shown = [(c.kind, c.source, c.media_start_seconds, c.media_end_seconds, c.failed) for c in entry.clips]
        assert shown, "a recorded section rendered without its recording"
        # Every clip is a recorded shot, in recorded order, with its recorded span: nothing made up.
        assert all(clip in recorded for clip in shown)
        assert [recorded.index(clip) for clip in shown] == sorted(recorded.index(clip) for clip in shown)
        assert all(c.source in available for c in entry.clips)
        # A zoom box only frames a browser shot's recorded element (the shot's bbox); terminals never get one.
        for clip in entry.clips:
            if clip.zoom_box is None:
                continue
            assert zoom and clip.kind == "browser"
            boxes = [
                [float(v) for v in s["bbox"]]
                for s in by_section[entry.id]
                if s.get("bbox") and (float(s["media_start_seconds"]), float(s["media_end_seconds"]))
                == (clip.media_start_seconds, clip.media_end_seconds)
            ]  # fmt: skip
            assert clip.zoom_box in boxes
