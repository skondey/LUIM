"""Unit and property tests for the accessibility gate (task 24.3; Req 2.9)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.agents.research_models import TopicMap
from ddi_ai.curriculum.engine import CurriculumEngine
from ddi_ai.models.course import Course
from ddi_ai.qa.accessibility import (
    Cue,
    VTTError,
    check_accessibility,
    check_color_pairs,
    check_cues,
    contrast_ratio,
    parse_vtt,
)
from ddi_ai.storage.files import LocalFileStorage

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "topic_map_docker.json"
NARRATION = ["Docker packages an application with its dependencies.", "A container runs that image in isolation."]


def _ts(t: float) -> str:
    ms = round(t * 1000)
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def make_vtt(cues: list[tuple[float, float, str]]) -> str:
    body = "\n\n".join(f"{i}\n{_ts(a)} --> {_ts(b)}\n{text}" for i, (a, b, text) in enumerate(cues, start=1))
    return f"WEBVTT\n\n{body}\n"


GOOD_VTT = make_vtt([(0.0, 3.0, "Docker packages an application\nwith its dependencies."), (3.2, 6.0, NARRATION[1])])


@pytest.fixture(scope="module")
def course() -> Course:
    return CurriculumEngine().generate_curriculum(TopicMap.from_json(FIXTURE.read_bytes())).course


def write_media(storage: LocalFileStorage, course: Course, vtt: str = GOOD_VTT) -> tuple[str, str]:
    root = f"courses/{course.slug}"
    lesson_id = course.seasons[0].lessons[0].id
    storage.save(f"{root}/videos/{lesson_id}.mp4", b"mp4")
    storage.save(f"{root}/videos/{lesson_id}.vtt", vtt.encode("utf-8"))
    script = {"sections": [{"narration": NARRATION[0]}, {"narration": NARRATION[1]}]}
    storage.save(f"{root}/scripts/{lesson_id}.json", json.dumps(script).encode("utf-8"))
    return root, lesson_id


# ------------------------------------------------------------------ parse_vtt


def test_parse_vtt_reads_cues_and_skips_notes() -> None:
    text = "\ufeffWEBVTT\n\nNOTE generated\n\nintro\n00:01.000 --> 00:03.500 align:start\n<v Narrator>Hello</v>\nworld\n"
    [cue] = parse_vtt(text)
    assert (cue.start, cue.end, cue.identifier) == (1.0, 3.5, "intro")
    assert cue.text == "Hello world"


def test_parse_vtt_rejects_missing_header() -> None:
    with pytest.raises(VTTError):
        parse_vtt("00:00:01.000 --> 00:00:02.000\nhi\n")


@settings(max_examples=50, deadline=None)
@given(st.lists(st.tuples(st.integers(0, 10_000), st.integers(1, 7_000)), min_size=1, max_size=8))
def test_parse_vtt_roundtrips_timings(spans: list[tuple[int, int]]) -> None:
    """Property: cues written as WebVTT parse back to the same millisecond timings.

    **Validates: Requirements 2.9**
    """
    cues, t = [], 0
    for gap, dur in spans:
        start = t + gap
        cues.append((start / 1000, (start + dur) / 1000, "caption text"))
        t = start + dur
    parsed = parse_vtt(make_vtt(cues))
    assert [(round(c.start, 3), round(c.end, 3)) for c in parsed] == [(round(a, 3), round(b, 3)) for a, b, _ in cues]


# ------------------------------------------------------------------ cue rules


def test_check_cues_flags_timing_and_readability() -> None:
    cues = [
        Cue(0.0, 3.0, ("ok",)),
        Cue(2.5, 3.0, ("overlapping and too short",)),
        Cue(4.0, 12.0, ("x" * 50, "two", "three")),
        Cue(13.0, 14.0, ("this line is read far too quickly",)),
    ]
    messages = " | ".join(f.message for f in check_cues(cues, "v.vtt"))
    for expected in ("overlaps", "2 of 4 cues outside 1.0-7.0s", "worst 8.00s at cue #3", "3 lines",
                     "50 characters", "chars/s"):
        assert expected in messages


def test_minor_cue_findings_are_aggregated_per_rule() -> None:
    # 10 cues, all too fast (30 chars in 1 s); cue #4 is the fastest.
    cues = [Cue(float(i), i + 1.0, ("a" * 30,)) for i in range(10)]
    cues[3] = Cue(3.0, 4.0, ("b" * 40,))
    findings = check_cues(cues, "courses/x/videos/s01e01.vtt")
    rate = [f for f in findings if "chars/s" in f.message]
    assert len(rate) == 1
    assert rate[0].severity == "minor" and rate[0].item == "courses/x/videos/s01e01.vtt"
    assert rate[0].message == "s01e01.vtt: 10 of 10 cues exceed 20.0 chars/s (worst 40.0 at cue #4)"
    assert len(findings) == 1


def test_clean_cues_produce_no_findings() -> None:
    assert check_cues([Cue(0.0, 3.0, ("hello there",)), Cue(3.0, 6.0, ("general",))], "v.vtt") == []


def test_check_cues_out_of_order() -> None:
    findings = check_cues([Cue(5.0, 7.0, ("b",)), Cue(1.0, 3.0, ("a",))], "v.vtt")
    assert any("out of order" in f.message and f.severity == "major" for f in findings)


# ------------------------------------------------------------------ storage gate


def test_good_captions_pass(tmp_path: Path, course: Course) -> None:
    storage = LocalFileStorage(tmp_path)
    write_media(storage, course)
    result = check_accessibility(storage, course.slug)
    assert result.passed, result.findings


def test_video_without_captions_blocks(tmp_path: Path, course: Course) -> None:
    storage = LocalFileStorage(tmp_path)
    root, lesson_id = write_media(storage, course)
    storage.delete(f"{root}/videos/{lesson_id}.vtt")
    result = check_accessibility(storage, course.slug)
    assert not result.passed
    assert result.findings[0].severity == "blocker" and result.findings[0].item == lesson_id


def test_inaccurate_captions_fail_wer(tmp_path: Path, course: Course) -> None:
    storage = LocalFileStorage(tmp_path)
    wrong = make_vtt([(0.0, 3.0, "Kubernetes schedules pods on nodes."), (3.2, 6.0, NARRATION[1])])
    write_media(storage, course, wrong)
    result = check_accessibility(storage, course.slug)
    assert any("WER" in f.message for f in result.findings)
    assert not result.passed
    assert check_accessibility(storage, course.slug, max_wer=1.0).passed


def test_thumbnail_manifest_and_widgets(tmp_path: Path, course: Course) -> None:
    storage = LocalFileStorage(tmp_path)
    root, lesson_id = write_media(storage, course)
    manifest = {"items": [{"id": lesson_id, "alt_text": "Thumbnail", "contrast": {"16x9": 6.1, "1x1": 3.2}}]}
    storage.save(f"{root}/thumbnails/manifest.json", json.dumps(manifest).encode("utf-8"))
    widgets = {"widgets": [
        {"id": "w1", "type": "drag_drop", "accessibility": {"aria_label": "Order the steps"}},
        {"id": "w2", "type": "code_editor", "accessibility": {"aria_label": ""}},
        {"id": "w3", "type": "fill_in_blank", "accessibility": {"aria_label": "Fill", "keyboard_alternative": None}},
    ]}
    storage.save(f"{root}/widgets/{lesson_id}.json", json.dumps(widgets).encode("utf-8"))
    result = check_accessibility(storage, course.slug)
    items = {f.item: f for f in result.findings}
    assert f"thumbnail:{lesson_id}:1x1" in items and f"thumbnail:{lesson_id}:16x9" not in items
    assert items[f"{root}/widgets/{lesson_id}.json:w1"].severity == "blocker"
    assert "aria_label" in items[f"{root}/widgets/{lesson_id}.json:w2"].message
    assert f"{root}/widgets/{lesson_id}.json:w3" not in items
    assert not result.passed


# ------------------------------------------------------------------ contrast


def test_contrast_ratio_reference_values() -> None:
    assert contrast_ratio("#000000", "#FFFFFF") == 21.0
    assert contrast_ratio("#777777", "#777777") == 1.0


def test_check_color_pairs() -> None:
    findings = check_color_pairs([("ok", "#FFFFFF", "#0B1F3A"), ("bad", "#999999", "#FFFFFF")])
    assert [f.item for f in findings] == ["bad"]
