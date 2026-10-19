"""Video pipeline (task 19): slides, captions, cast rendering, FFmpeg argv, EDL."""

from __future__ import annotations

import io
import json
import re
import wave
from pathlib import Path

import pytest

from ddi_ai.agents.scriptwriter import LessonScriptDocument
from ddi_ai.agents.video_producer import VideoProducer, build_edl, video_keys
from ddi_ai.brand.kit import contrast_ratio, load_brand_kit
from ddi_ai.config.schema import VideoSection
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.video_pipeline.captions import CaptionSpan, webvtt_for
from ddi_ai.video_pipeline.compositor import cast_timeline, fit_clips, render_terminal, snapshot_lines
from ddi_ai.video_pipeline.ffmpeg import EncodeSettings, FFmpegRunner, escape_filter_path, final_command
from ddi_ai.video_pipeline.slides import (
    SlideStyle,
    code_tokens,
    ensure_contrast,
    render_code,
    render_concept,
    render_outro,
    render_title_card,
)

SLUG, LESSON = "docker", "s01e01"


@pytest.fixture(scope="module")
def kit():
    return load_brand_kit()


def make_script(shots=("slide", "slide", "screen_capture", "slide"), durations=(2.0, 3.0, 3.0, 2.0)) -> LessonScriptDocument:
    names = ["title_card", "concept", "demo", "summary"]
    sections, t = [], 0.0
    for i, (shot, d) in enumerate(zip(shots, durations, strict=True)):
        samples = []
        if names[i] == "demo":
            samples = [{"kind": "terminal", "language": "bash", "code": "$ echo hi", "commands": ["echo hi"]}]
        sections.append(
            {
                "id": f"shot_{i + 1:02d}",
                "section": names[i],
                "shot": shot,
                "attrs": {"demo": shot} if names[i] == "demo" else {},
                "start_seconds": t,
                "end_seconds": t + d,
                "narration": f"Sentence one of part {i}. Here is a second, slightly longer sentence for part {i}.",
                "word_count": 16,
                "samples": samples,
            }
        )
        t += d
    return LessonScriptDocument.model_validate(
        {
            "course_slug": SLUG,
            "course_title": "Docker Fundamentals",
            "lesson_id": LESSON,
            "lesson_title": "Running your first container",
            "lesson_type": "hands_on",
            "template": "hands_on",
            "domain": "software",
            "technical": True,
            "physical_skill": False,
            "words_per_minute": 150,
            "planned_seconds": 10,
            "estimated_seconds": t,
            "sections": sections,
        }
    )


def make_timing(script: LessonScriptDocument, starts, ends, duration) -> dict:
    return {
        "lesson_id": script.lesson_id,
        "duration_seconds": duration,
        "sections": [
            {"id": s.id, "section": s.section, "shot": s.shot, "start_seconds": a, "end_seconds": b, "silent": False}
            for s, a, b in zip(script.sections, starts, ends, strict=True)
        ],
    }


def wav_bytes(seconds: float, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(seconds * rate))
    return buf.getvalue()


# ---------------------------------------------------------------- slides


def test_title_card_is_1080p_and_text_meets_wcag_aa(kit):
    style = SlideStyle.from_kit(kit, domain="software")
    render = render_title_card(style, title="Running your first container", subtitle="Docker Fundamentals", label="Lesson s01e01")
    assert render.image.size == (1920, 1080)
    assert {c.element for c in render.checks} >= {"title", "subtitle", "label"}
    for check in render.checks:
        assert contrast_ratio(check.foreground, check.background) >= 4.5, check
    assert render.contrast_ok


@pytest.mark.parametrize("theme", ["default", "technology", "health", "business", "arts", "other"])
def test_all_templates_pass_contrast_on_themes(kit, theme):
    style = SlideStyle.from_kit(kit, theme=kit.subject_themes[theme])
    renders = [
        render_concept(style, heading="Key ideas", bullets=["One idea", "Another idea"], reveal=1),
        render_code(style, heading="Demo", code='$ docker run "hello" # comment\nprint(42)', caption="cap", language="bash"),
        render_outro(style, course_title="Docker Fundamentals"),
    ]
    for r in renders:
        assert r.image.size == (1920, 1080)
        assert r.checks and r.contrast_ok, [c for c in r.checks if not c.passes]


def test_ensure_contrast_repairs_low_contrast_colors():
    for fg, bg in [("#777777", "#808080"), ("#e8c547", "#ffffff"), ("#0f172a", "#081a45")]:
        color, ratio = ensure_contrast(fg, bg)
        assert ratio >= 4.5 and contrast_ratio(color, bg) >= 4.5


def test_code_tokens_colors_prompt_string_comment():
    kinds = {k for k, _ in code_tokens('$ echo "hi" # say hi')}
    assert {"prompt", "string", "comment"} <= kinds
    assert "".join(t for _, t in code_tokens('$ echo "hi" # say hi')) == '$ echo "hi" # say hi'


# ---------------------------------------------------------------- captions


def _cues(vtt: str):
    blocks = vtt.strip().split("\n\n")
    assert blocks[0] == "WEBVTT"
    cues = []
    for block in blocks[1:]:
        lines = block.split("\n")
        m = re.fullmatch(r"(\d\d):(\d\d):(\d\d)\.(\d{3}) --> (\d\d):(\d\d):(\d\d)\.(\d{3})", lines[1])
        assert m, lines[1]
        g = [int(x) for x in m.groups()]
        start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
        end = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
        cues.append((start, end, lines[2:]))
    return cues


def test_webvtt_format_line_limits_and_monotonic_cues():
    long = "This is a fairly long sentence that certainly needs wrapping across more than two caption lines to fit. Short one!"
    vtt = webvtt_for([CaptionSpan(0.0, 6.0, long), CaptionSpan(6.5, 9.0, "Next <section> & more. Done.")])
    cues = _cues(vtt)
    assert len(cues) >= 4
    prev_end = 0.0
    for start, end, lines in cues:
        assert start < end and start >= prev_end - 1e-9
        assert 1 <= len(lines) <= 2 and all(len(line) <= 42 for line in lines)
        prev_end = end
    assert cues[-1][1] == pytest.approx(9.0)
    assert "&lt;section&gt; &amp; more." in vtt


# ---------------------------------------------------------------- cast -> frames

CAST = "\n".join(
    [
        json.dumps({"version": 2, "width": 40, "height": 6, "timestamp": 0}),
        json.dumps([0.0, "o", "$ "]),
        json.dumps([0.5, "o", "echo hi"]),
        json.dumps([1.0, "o", "\r\n"]),
        json.dumps([1.2, "o", "\x1b[32mhi\x1b[0m\r\n"]),
        json.dumps([1.5, "o", "\x1b[2J\x1b[H$ "]),
    ]
)


def test_tiny_cast_to_frames(kit):
    tl = cast_timeline(CAST, fps=30)
    assert [f for f, _ in tl.states] == [0, 15, 36, 45]
    assert snapshot_lines(tl.states[2][1])[:2] == ["$ echo hi", "hi"]
    assert tl.states[2][1][1][0] == ("h", 2)  # green ANSI color kept
    assert snapshot_lines(tl.states[3][1])[0] == "$"  # cleared screen
    window = tl.window(0, 60)
    assert sum(n for _, n in window) == 60 and [i for i, _ in window] == [0, 1, 2, 3]
    image = render_terminal(SlideStyle.from_kit(kit, domain="software"), tl.states[2][1])
    assert image.size == (1920, 1080)


def test_fit_clips_freezes_or_trims():
    assert [(f.used_frames, f.freeze_frames) for f in fit_clips([30, 30], 90)] == [(30, 0), (30, 30)]
    assert [(f.used_frames, f.freeze_frames) for f in fit_clips([30, 30], 45)] == [(30, 0), (15, 0)]


# ---------------------------------------------------------------- FFmpeg argv


def test_final_command_argv():
    s = EncodeSettings.from_config(VideoSection())
    argv = final_command("ffmpeg", "segs.txt", "out.mp4", total_seconds=10, s=s, narration="n.wav", music="m.mp3", burn_captions="C:\\a b\\c.vtt")
    assert isinstance(argv, list) and all(isinstance(a, str) for a in argv)
    joined = " ".join(argv)
    for needle in ("loudnorm=I=-16", "sidechaincompress", "libx264", "+faststart", "yuv420p"):
        assert needle in joined
    assert argv[argv.index("-crf") + 1] == "23"
    assert argv[argv.index("-r") + 1] == "30"
    assert argv[argv.index("-s") + 1] == "1920x1080"
    assert "subtitles=filename='C\\:/a b/c.vtt'" in joined
    assert escape_filter_path("C:\\x\\it's.vtt") == "'C\\:/x/it'\\''s.vtt'"


def _storage(tmp_path, script, timing=None, narration=True):
    storage = LocalFileStorage(tmp_path)
    storage.save(f"courses/{SLUG}/scripts/{LESSON}.json", script.to_json().encode())
    if timing is not None:
        storage.save(f"courses/{SLUG}/narration/{LESSON}.timing.json", json.dumps(timing).encode())
    if narration:
        storage.save(f"courses/{SLUG}/narration/{LESSON}.wav", wav_bytes(1.0))
    return storage


def test_producer_dry_run_builds_commands_and_writes_nothing(tmp_path, kit):
    script = make_script(shots=("slide", "animation", "slide", "slide"))
    timing = make_timing(script, [0.0, 2.0, 5.1, 8.0], [1.9, 5.0, 7.9, 10.0], 10.0)
    storage = _storage(tmp_path, script, timing)
    result = VideoProducer(storage, VideoSection(), kit=kit, dry_run=True, burn_captions=True).produce(SLUG, LESSON)
    final = result.commands[-1]
    joined = " ".join(final)
    for needle in ("loudnorm", "libx264", "1920x1080", "subtitles=filename="):
        assert needle in joined
    assert final[final.index("-crf") + 1] == "23" and final[final.index("-r") + 1] == "30"
    assert sum(1 for c in result.commands if "-loop" in c) >= 5  # slide segments (animation = several reveals)
    assert result.webvtt.startswith("WEBVTT") and "-->" in result.webvtt
    assert not any(storage.exists(k) for k in video_keys(SLUG, LESSON))


def test_missing_narration_renders_silent_video(tmp_path, kit):
    script = make_script()
    storage = _storage(tmp_path, script, timing=None, narration=False)
    result = VideoProducer(storage, VideoSection(), kit=kit, dry_run=True).produce(SLUG, LESSON)
    assert result.edl.timing_source == "script" and not result.edl.narration
    assert any("silent" in w for w in result.warnings)
    joined = " ".join(result.commands[-1])
    assert "anullsrc" in joined and "loudnorm" not in joined


# ---------------------------------------------------------------- EDL


def test_edl_timing_matches_narration_timing():
    script = make_script()
    starts, ends = [0.0, 2.2, 5.4, 8.31], [2.1, 5.3, 8.2, 10.4]
    edl = build_edl(script, make_timing(script, starts, ends, 10.5), fps=30, outro_seconds=2.0)
    body = [e for e in edl.entries if e.section != "outro"]
    assert [e.start_seconds for e in body] == starts
    assert [e.end_seconds for e in body] == [*starts[1:], 10.5]
    for e, nxt in zip(edl.entries, edl.entries[1:], strict=False):
        assert e.start_frame + e.frames == nxt.start_frame
        assert sum(c.total_frames for c in e.clips) == e.frames
    assert edl.total_frames == round(10.5 * 30) + 60 and edl.timing_source == "narration"


def test_generated_video_falls_back_to_slides():
    script = make_script(shots=("slide", "generated_video", "slide", "slide"))
    for enabled, phrase in [(False, "disabled"), (True, "no generative video provider")]:
        entry = build_edl(script, generative_enabled=enabled).entries[1]
        assert entry.render == "slide" and entry.clips and all(c.kind == "slide" for c in entry.clips)
        assert phrase in (entry.fallback or "")


def test_screen_capture_uses_recording_or_falls_back():
    script = make_script()
    shotlist = {
        "review_required": False,
        "shots": [
            {"id": "t1", "order": 1, "kind": "terminal", "source": "terminal.cast", "section_id": "shot_03",
             "label": "echo hi", "media_start_seconds": 0.0, "media_end_seconds": 1.0, "failed": False},
        ],
    }  # fmt: skip
    demo = build_edl(script, None, shotlist, outro_seconds=0).entries[2]
    assert demo.render == "screen_capture"
    (clip,) = demo.clips
    assert clip.kind == "terminal" and clip.frames == 30 and clip.freeze_frames == 60
    assert clip.source == f"courses/{SLUG}/demos/{LESSON}/terminal.cast"
    fallback = build_edl(script, None, None).entries[2]
    assert fallback.render == "slide" and "never faked" in (fallback.fallback or "")
    assert fallback.clips[0].template == "code"


# ---------------------------------------------------------------- reuse on resume


class _FakeFFmpeg(FFmpegRunner):
    """Records argv like a dry run, and writes a stub file at each command's output path."""

    def run(self, argv):
        super().run(argv)  # dry_run=True: recorded, nothing executed
        out = Path(str(argv[-1]))
        if out.is_absolute() and out.suffix and out.parent.is_dir():
            out.write_bytes(b"fake-media")


def _producer(storage, kit):
    runner = _FakeFFmpeg(ffmpeg="ffmpeg", dry_run=True)
    return VideoProducer(storage, VideoSection(), kit=kit, runner=runner), runner


def test_unchanged_inputs_reuse_video_changed_timing_or_force_rerenders(tmp_path, kit):
    script = make_script(shots=("slide", "slide", "slide", "slide"))
    timing = make_timing(script, [0.0, 2.0, 5.0, 8.0], [1.9, 4.9, 7.9, 10.0], 10.0)
    storage = _storage(tmp_path, script, timing)

    producer, runner = _producer(storage, kit)
    first = producer.produce(SLUG, LESSON)
    assert not first.reused and first.commands
    assert all(storage.exists(k) for k in video_keys(SLUG, LESSON))

    calls = len(runner.commands)
    again = producer.produce(SLUG, LESSON)
    assert again.reused and again.commands == [] and len(runner.commands) == calls
    assert again.edl.lesson_id == LESSON and again.webvtt.startswith("WEBVTT")

    forced = producer.produce(SLUG, LESSON, force=True)
    assert not forced.reused and len(runner.commands) > calls

    changed = make_timing(script, [0.0, 2.5, 5.5, 8.5], [2.4, 5.4, 8.4, 10.5], 10.5)
    storage.save(f"courses/{SLUG}/narration/{LESSON}.timing.json", json.dumps(changed).encode())
    calls = len(runner.commands)
    rerun = producer.produce(SLUG, LESSON)
    assert not rerun.reused and len(runner.commands) > calls

    # a fresh producer (new process on resume) reuses the latest render
    assert _producer(storage, kit)[0].produce(SLUG, LESSON).reused


def test_missing_output_forces_rerender(tmp_path, kit):
    script = make_script(shots=("slide", "slide", "slide", "slide"))
    storage = _storage(tmp_path, script, make_timing(script, [0.0, 2.0, 5.0, 8.0], [1.9, 4.9, 7.9, 10.0], 10.0))
    producer, _ = _producer(storage, kit)
    producer.produce(SLUG, LESSON)
    storage.delete(video_keys(SLUG, LESSON)[1])  # the .vtt
    assert not producer.produce(SLUG, LESSON).reused
