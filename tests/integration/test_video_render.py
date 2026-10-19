"""Real FFmpeg render of a 3-second lesson (task 19). Skipped without ffmpeg on PATH.

    pytest tests/integration/test_video_render.py -m integration -v
"""

from __future__ import annotations

import io
import json
import math
import shutil
import struct
import subprocess
import wave

import pytest

from ddi_ai.agents.scriptwriter import LessonScriptDocument
from ddi_ai.agents.video_producer import VideoProducer, video_keys
from ddi_ai.config.schema import VideoSection
from ddi_ai.storage.files import LocalFileStorage

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH"),
]

SLUG, LESSON = "demo-course", "s01e01"


def _tone(seconds: float, rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(6000 * math.sin(2 * math.pi * 220 * i / rate))) for i in range(int(seconds * rate))
        )
        w.writeframes(frames)
    return buf.getvalue()


def _section(i: int, name: str, shot: str, samples=None) -> dict:
    return {
        "id": f"shot_{i:02d}",
        "section": name,
        "shot": shot,
        "attrs": {"demo": shot} if name == "demo" else {},
        "start_seconds": float(i - 1),
        "end_seconds": float(i),
        "narration": f"This is part {i}. It is short.",
        "word_count": 6,
        "samples": samples or [],
    }


@pytest.fixture()
def storage(tmp_path):
    st = LocalFileStorage(tmp_path)
    script = LessonScriptDocument.model_validate(
        {
            "course_slug": SLUG,
            "course_title": "Demo Course",
            "lesson_id": LESSON,
            "lesson_title": "A three second lesson",
            "lesson_type": "hands_on",
            "template": "hands_on",
            "domain": "software",
            "technical": True,
            "physical_skill": False,
            "words_per_minute": 150,
            "planned_seconds": 3,
            "estimated_seconds": 3.0,
            "sections": [
                _section(1, "title_card", "slide"),
                _section(2, "concept", "animation"),
                _section(3, "demo", "screen_capture"),
            ],
        }
    )
    st.save(f"courses/{SLUG}/scripts/{LESSON}.json", script.to_json().encode())
    st.save(f"courses/{SLUG}/narration/{LESSON}.wav", _tone(3.0))
    timing = {
        "duration_seconds": 3.0,
        "sections": [
            {"id": s.id, "start_seconds": s.start_seconds, "end_seconds": s.end_seconds, "silent": False}
            for s in script.sections
        ],
    }
    st.save(f"courses/{SLUG}/narration/{LESSON}.timing.json", json.dumps(timing).encode())
    cast = "\n".join(
        [
            json.dumps({"version": 2, "width": 80, "height": 20, "timestamp": 0}),
            json.dumps([0.0, "o", "$ "]),
            json.dumps([0.2, "o", "echo hello"]),
            json.dumps([0.5, "o", "\r\nhello\r\n$ "]),
        ]
    )
    prefix = f"courses/{SLUG}/demos/{LESSON}"
    st.save(f"{prefix}/terminal.cast", cast.encode())
    shotlist = {
        "course_slug": SLUG,
        "lesson_id": LESSON,
        "section_id": "shot_03",
        "shots": [
            {"id": "t1", "order": 1, "kind": "terminal", "source": "terminal.cast", "section_id": "shot_03",
             "label": "echo hello", "media_start_seconds": 0.0, "media_end_seconds": 0.6, "failed": False},
        ],
    }  # fmt: skip
    st.save(f"{prefix}/shotlist.json", json.dumps(shotlist).encode())
    return st


def _probe(path) -> dict | None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    out = subprocess.run(
        [ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, check=True, timeout=60,
    )  # fmt: skip
    return json.loads(out.stdout)


def test_renders_three_second_lesson(storage, tmp_path):
    result = VideoProducer(storage, VideoSection(preset="ultrafast"), outro_seconds=0).produce(SLUG, LESSON)
    mp4, vtt, edl = video_keys(SLUG, LESSON)
    assert set(result.keys) == {mp4, vtt, edl}
    assert storage.read_bytes(vtt).decode().startswith("WEBVTT")
    assert [e.render for e in result.edl.entries] == ["slide", "animation", "screen_capture"]
    path = tmp_path / mp4
    assert path.stat().st_size > 1000
    info = _probe(path)
    if info is not None:
        video = next(s for s in info["streams"] if s["codec_type"] == "video")
        assert (video["width"], video["height"]) == (1920, 1080)
        assert video["codec_name"] == "h264" and video["pix_fmt"] == "yuv420p"
        assert any(s["codec_type"] == "audio" for s in info["streams"])
        assert float(info["format"]["duration"]) == pytest.approx(3.0, abs=0.15)


def _has_subtitles_filter() -> bool:
    out = subprocess.run([shutil.which("ffmpeg"), "-hide_banner", "-filters"], capture_output=True, timeout=60)
    return b" subtitles " in out.stdout


def test_burned_in_captions(storage, tmp_path):
    if not _has_subtitles_filter():
        pytest.skip("ffmpeg built without libass (no subtitles filter)")
    result = VideoProducer(storage, VideoSection(preset="ultrafast"), outro_seconds=0, burn_captions=True).produce(SLUG, LESSON)
    assert (tmp_path / video_keys(SLUG, LESSON)[0]).stat().st_size > 1000
    assert any("subtitles=filename=" in " ".join(c) for c in result.commands)
