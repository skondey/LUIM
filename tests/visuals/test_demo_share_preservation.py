"""Preservation tests, spec ``author-voice-and-video-quality-fix``, Property 2 (bugfix.md 3.16).

A Hands_On_Lesson that has at least one real recorded ``screen_capture`` segment but whose
measured Demo_Share is below the resolved target keeps getting only a ``DemoShareWarning``.
The warning never fails a Quality_Gate (parent Req 30.10).

Observed on the unfixed code (read, not run):

* ``measured_demo_share(edl)`` is the ``screen_capture`` frames over ``total_frames``,
  unrounded (``ddi_ai/visuals/demo_share.py``).
* ``demo_share_warning(lesson_id, measured, target)`` returns a ``DemoShareWarning`` iff
  ``measured < target`` (unrounded); its message names the lesson and both whole percentages.
* Neither ``QACritic`` nor the Visual_Gate calls ``demo_share_warning`` today, and no QA gate
  name contains "demo". So the QA-level check asserts that no gate attributable to demos
  fails for such a lesson; it does not assert that the warning appears in the QA report.

The fix adds ``demo_presence_gate`` (design.md, C6.4). Where it exists, these tests also
require it to pass for lessons with a real demo. On the unfixed code the symbol does not
exist and that check is skipped.

Offline: tmp_path storage, no Docker, no LLM, no network.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from ddi_ai.agents.scriptwriter import LessonScriptDocument
from ddi_ai.agents.video_producer import build_edl
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.visuals import demo_share
from ddi_ai.visuals.demo_share import (
    DemoShareWarning,
    demo_share_warning,
    measured_demo_share,
    whole_percent,
)
from tests.unit.author_fix_helpers import (
    INSTALL_LESSON_ID,
    SLUG,
    fixture_json,
    install_lesson,
    make_course,
)

FPS = 30
DEMO_PREFIX = f"courses/{SLUG}/demos/{INSTALL_LESSON_ID}"
CAST_KEY = f"{DEMO_PREFIX}/terminal.cast"
SHOTLIST_KEY = f"{DEMO_PREFIX}/shotlist.json"


# ------------------------------------------------------------------ helpers


def gate_passed(result: Any) -> Any:
    """``passed`` of a gate result (object or mapping); None when the gate does not apply."""
    if result is None:
        return None
    if isinstance(result, Mapping):
        return result.get("passed")
    return getattr(result, "passed", None)


def _split(total: int, parts: int) -> list[int]:
    parts = max(1, min(parts, total))
    base, extra = divmod(total, parts)
    return [base] * (parts - 1) + [base + extra]


def _clip(render: str, frames: int) -> dict[str, Any]:
    if render == "screen_capture":
        return {
            "kind": "terminal", "template": None, "source": CAST_KEY, "media_start_seconds": 0.5,
            "media_end_seconds": 1.51, "frames": frames, "freeze_frames": 0, "reveal": None,
            "sample_index": None, "label": "docker --version", "failed": False,
        }  # fmt: skip
    template = "outro" if render == "outro" else "concept"
    return {
        "kind": "slide", "template": template, "source": None, "media_start_seconds": 0.0,
        "media_end_seconds": 0.0, "frames": frames, "freeze_frames": 0, "reveal": None,
        "sample_index": None, "label": template, "failed": False,
    }  # fmt: skip


def make_edl(segments: list[tuple[str, int]]) -> dict[str, Any]:
    """An EDL (JSON shape of ``EditDecisionList``) from ``(render, frames)`` segments in order."""
    entries, start = [], 0
    for i, (render, frames) in enumerate(segments, start=1):
        entries.append({
            "id": "outro" if render == "outro" else f"shot_{i:02d}",
            "section": {"screen_capture": "demo", "outro": "outro"}.get(render, "concept"),
            "shot": "screen_capture" if render == "screen_capture" else "slide",
            "render": render, "fallback": None,
            "start_seconds": round(start / FPS, 3), "end_seconds": round((start + frames) / FPS, 3),
            "start_frame": start, "frames": frames, "heading": "", "bullets": [],
            "clips": [_clip(render, frames)], "warnings": [],
        })  # fmt: skip
        start += frames
    return {
        "schema_version": 1, "course_slug": SLUG, "lesson_id": INSTALL_LESSON_ID,
        "lesson_title": "Installing Docker", "fps": FPS, "width": 1920, "height": 1080,
        "timing_source": "narration", "narration": True, "total_frames": start,
        "duration_seconds": round(start / FPS, 3), "entries": entries, "warnings": [],
    }  # fmt: skip


@st.composite
def below_target_with_real_demo(draw) -> tuple[dict[str, Any], float, int, int]:
    """``(edl, target, demo frames, total frames)``: >= 1 real screen_capture entry, share in [0.01, target)."""
    target = draw(st.floats(min_value=0.02, max_value=0.95, allow_nan=False, allow_infinity=False))
    demo = draw(st.integers(min_value=3, max_value=6000))
    # demo / (demo + other) < target  <=>  other > demo * (1 - target) / target
    other_min = int(demo * (1 - target) / target) + 1
    other = draw(st.integers(min_value=other_min, max_value=99 * demo))
    total = demo + other
    assume(0.01 <= demo / total < target)

    outro = draw(st.integers(min_value=0, max_value=min(150, other - 1)))
    slides = other - outro
    demo_parts = _split(demo, draw(st.integers(1, 3)))
    slide_parts = _split(slides, draw(st.integers(1, 4)))
    body = [("screen_capture", f) for f in demo_parts] + [("slide", f) for f in slide_parts]
    order = draw(st.permutations(range(len(body))))
    segments = [body[k] for k in order] + ([("outro", outro)] if outro else [])
    return make_edl(segments), target, demo, total


# ------------------------------------------------------------------ 3.16 function level


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(case=below_target_with_real_demo())
def test_below_target_lesson_with_a_real_demo_gets_only_the_warning(case):
    """**Validates: Requirements 3.16** (Property 2): warning reported, no gate failed."""
    edl, target, demo, total = case
    lesson = install_lesson()
    assert lesson.type == "hands-on"
    assert any(e["render"] == "screen_capture" and e["clips"][0]["source"] for e in edl["entries"])

    measured = measured_demo_share(edl)
    assert measured == demo / total  # unrounded, screen_capture frames over playback length
    assert 0.01 <= measured < target

    warning = demo_share_warning(lesson.id, measured, target)
    assert isinstance(warning, DemoShareWarning)
    assert (warning.lesson_id, warning.measured, warning.target) == (lesson.id, measured, target)
    assert lesson.id in warning.message and "below the target" in warning.message
    assert f"{whole_percent(measured)}%" in warning.message and f"{whole_percent(target)}%" in warning.message
    assert set(warning.to_dict()) >= {"lesson_id", "measured", "target", "message"}

    # The demo-presence gate the fix adds must not fail a lesson that has a real demo.
    gate = getattr(demo_share, "demo_presence_gate", None)
    if callable(gate):
        assert gate_passed(gate(edl, None, lesson)) in (True, None)


# ------------------------------------------------------------------ 3.16 QA level

CAST = "\n".join(
    json.dumps(line)
    for line in [
        {"version": 2, "width": 100, "height": 30},
        [0.0, "o", "$ "],
        [0.1, "o", "docker --version"],
        [0.5, "o", "\r\n"],
        [0.6, "o", "Docker version 27.0.3, build 7d4bcd8\r\n"],
        [1.5, "o", "$ "],
        [1.6, "o", "docker info"],
        [2.01, "o", "\r\n"],
        [2.5, "o", "Client: Docker Engine - Community\r\n"],
        [3.0, "o", "$ "],
    ]
)


def _shot(n: int, label: str, start: float, end: float) -> dict[str, Any]:
    return {
        "id": f"demo_{n:02d}", "order": n, "kind": "terminal", "source": "terminal.cast", "section_id": "shot_03",
        "label": label, "media_start_seconds": start, "media_end_seconds": end, "status": "ok", "failed": False,
        "exit_code": 0, "error": None, "screenshot": None,
    }  # fmt: skip


SHOTLIST = {
    "schema_version": 1, "course_slug": SLUG, "lesson_id": INSTALL_LESSON_ID, "lesson_title": "Installing Docker",
    "section_id": "shot_03", "environment": "docker", "terminal": "terminal.cast", "browser_video": None,
    "screenshots": [], "shots": [_shot(1, "docker --version", 0.5, 1.51), _shot(2, "docker info", 2.01, 3.045)],
}  # fmt: skip


def recorded_script() -> LessonScriptDocument:
    """The stored ``s01e03`` script with its demo section recorded as ``screen_capture``."""
    data = fixture_json("docker_s01e03.script.json")
    demo = data["sections"][2]
    assert demo["section"] == "demo"
    demo["shot"] = "screen_capture"
    demo["attrs"] = {**demo["attrs"], "shot": "screen_capture", "demo": "screen_capture"}
    return LessonScriptDocument.model_validate(data)


async def test_qa_has_no_failing_demo_gate_for_a_below_target_lesson_with_a_real_demo(tmp_path):
    """**Validates: Requirements 3.16** (Property 2): QA never fails a demo gate for such a lesson."""
    from ddi_ai.agents.qa_critic import QACritic

    storage = LocalFileStorage(tmp_path / "storage")
    lesson = install_lesson()
    storage.save(f"courses/{SLUG}/spec/course.json", make_course(lessons={lesson.id: lesson}).to_json().encode())
    script = recorded_script()
    storage.save(f"courses/{SLUG}/scripts/{lesson.id}.json", script.to_json().encode())
    storage.save(CAST_KEY, CAST.encode())
    storage.save(SHOTLIST_KEY, json.dumps(SHOTLIST).encode())
    edl = build_edl(script, shotlist=SHOTLIST, available={CAST_KEY}, fps=FPS)
    storage.save(f"courses/{SLUG}/videos/{lesson.id}.edl.json", edl.to_json().encode())

    real = [e for e in edl.entries if e.render == "screen_capture"]
    assert real and all(c.source == CAST_KEY for e in real for c in e.clips)
    measured = measured_demo_share(edl)
    assert 0.01 <= measured < 0.7  # below the default demo_heavy target
    assert demo_share_warning(lesson.id, measured, 0.7) is not None

    report = await QACritic(storage, lesson_ids=[lesson.id]).run(SLUG, write=False)

    failing = [g.gate for g in report.gates if "demo" in g.gate.lower() and not g.passed]
    assert failing == [], f"a demo gate failed a lesson that has a real recorded demo: {failing}"
