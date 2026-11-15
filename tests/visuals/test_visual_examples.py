"""Visual pipeline example tests (task 18.19; Req 31.19, 31.20, 32.4, 32.9, 32.10, 32.15).

* Golden render hash per Visual type. Keyframe PNG bytes are deterministic on
  one machine (checked here by rendering twice), but text is rasterised by the
  installed FreeType / Pillow build, so the bytes are not portable across
  platforms. The golden hash is therefore taken over the layout and QA data
  (layout kind, element ids / categories / cells / glyphs / labels,
  connections, legend, guides, per-keyframe Build_Step state and the
  renderer's QA data), not over pixels or pixel coordinates. Golden values
  live in ``tests/visuals/golden/visual_render_hashes.json``; a missing entry
  is recorded and the test is skipped once (commit the file), and
  ``LUIM_UPDATE_GOLDEN=1`` (or the deprecated ``DDI_UPDATE_GOLDEN=1``) re-records
  after an intended change.
* Missing-icon fallback, Brand_Kit failure, frame-diff on a 3-second synthetic
  MP4 (skipped when ffmpeg is not on PATH), an offline visual re-render over
  fixture scripts, and declining the ``--force-scripts`` cost confirmation.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
from collections.abc import Sequence
from dataclasses import asdict
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from ddi_ai.brand.kit import load_brand_kit
from ddi_ai.config.env_names import read
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.video_pipeline.ffmpeg import FFmpegRunner
from ddi_ai.video_pipeline.slides import SlideStyle
from ddi_ai.visuals import rerender as rr
from ddi_ai.visuals.beats import Beat
from ddi_ai.visuals.framecheck import check_video
from ddi_ai.visuals.gate import VisualGateResult
from ddi_ai.visuals.layout import LayoutSettings, TextMeasurer
from ddi_ai.visuals.palette import BrandKitError, lesson_palette
from ddi_ai.visuals.planner import PlanBeat, PlanVisual, RecordedDemo, VisualPlan
from ddi_ai.visuals.renderer import MissingIconNote, RenderedVisual, render_visual
from ddi_ai.visuals.spec.model import VISUAL_TYPES, BuildStep, Category, CodeBlock, Connection, DiagramModel, Element
from ddi_ai.voice_engine import quality_gate
from ddi_ai.voice_engine.providers.base import VoiceProvider

KIT = load_brand_kit()
STYLE = SlideStyle.from_kit(KIT)
MEASURER = TextMeasurer(STYLE.fonts)
SETTINGS = LayoutSettings()  # 1920x1080
GOLDEN = Path(__file__).resolve().parent / "golden" / "visual_render_hashes.json"


@pytest.fixture(scope="module")
def empty_icons(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("icons_empty")


# ================================================================ golden render hash per Visual type


def _model(vtype: str) -> tuple[DiagramModel, dict[str, list[str]]]:
    cats = (Category("c0", "Service"), Category("c1", "Store"))
    if vtype == "code_highlight":
        return (
            DiagramModel(
                visual_type="code_highlight", visual_id="v1", title="Run it", categories=cats,
                elements=(Element("n0", "c0", "Starts app"), Element("n1", "c1", "Mounts data")),
                code_blocks=(CodeBlock("k0", 1, 2),),
                steps=(BuildStep("highlight", "k0", "b1", 1), BuildStep("show", "n1", "b1", 3)),
            ),
            {"k0": ["docker run app", "docker volume ls"]},
        )  # fmt: skip
    return (
        DiagramModel(
            visual_type=vtype,  # type: ignore[arg-type]
            visual_id="v1", title="Request path", categories=cats,
            elements=(Element("n0", "c0", "Client"), Element("n1", "c1", "Server"), Element("n2", "c0", "Cache")),
            connections=(Connection("n0", "->", "n1", "calls"), Connection("n1", "->", "n2")),
            steps=(BuildStep("show", "n2", "b1", 2), BuildStep("highlight", "n0", "b1", 4)),
        ),
        {},
    )  # fmt: skip


@lru_cache(maxsize=None)
def _render(vtype: str, icons_dir: str) -> RenderedVisual:
    model, code = _model(vtype)
    palette = lesson_palette(KIT, None, {model.visual_id: model.categories})
    return render_visual(model, palette, KIT, style=STYLE, settings=SETTINGS, measurer=MEASURER, code=code,
                         icons_dir=icons_dir)  # fmt: skip


def _structure(out: RenderedVisual) -> dict[str, Any]:
    """Platform-independent render data: no pixels, no pixel coordinates, no font sizes."""
    lay = out.layout
    return {
        "visual_type": lay.visual_type,
        "kind": lay.kind,
        "size": [out.width, out.height],
        "title": lay.title.text if lay.title is not None else None,
        "elements": [
            [e.id, e.category, list(e.cell), asdict(e.glyph), e.label.text, e.icon is not None, e.marker is not None]
            for e in lay.elements
        ],
        "connections": [[c.name, c.label.text if c.label is not None else None] for c in lay.connections],
        "legend": [[entry.category, entry.name, asdict(entry.glyph)] for entry in lay.legend],
        "code_blocks": [b.id for b in lay.code_blocks],
        "guides": [g.name for g in lay.guides],
        "keyframes": [[k.index, list(k.state.visible), k.state.highlight, k.state.focus] for k in out.keyframes],
        "qa": out.qa_data(),
    }


def _digest(out: RenderedVisual) -> str:
    payload = json.dumps(_structure(out), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("vtype", VISUAL_TYPES)
def test_golden_render_hash_per_visual_type(vtype: str, empty_icons: Path) -> None:
    out = _render(vtype, str(empty_icons))
    model, _ = _model(vtype)
    assert len(out.keyframes) == len(model.steps) + 1

    # Byte-identical keyframes on this machine (fresh render, no cache).
    _render.cache_clear()
    again = _render(vtype, str(empty_icons))
    assert again.pngs == out.pngs
    digest = _digest(out)
    assert _digest(again) == digest

    golden = json.loads(GOLDEN.read_text(encoding="utf-8")) if GOLDEN.exists() else {}
    if vtype not in golden or read(os.environ, "UPDATE_GOLDEN") == "1":
        golden[vtype] = digest
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(golden, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        pytest.skip(f"recorded golden render hash for {vtype} in {GOLDEN.name}; commit it")
    assert digest == golden[vtype], f"render of {vtype} changed; re-record with LUIM_UPDATE_GOLDEN=1 if intended"


def test_each_visual_type_has_its_own_render_hash(empty_icons: Path) -> None:
    digests = {vtype: _digest(_render(vtype, str(empty_icons))) for vtype in VISUAL_TYPES}
    assert len(set(digests.values())) == len(VISUAL_TYPES), digests


# ================================================================ missing-icon fallback (Req 31.19)

ICON_MODEL = DiagramModel(
    visual_type="architecture", visual_id="v7", title="Tools",
    categories=(Category("svc", "Service"), Category("tool", "Tool")),
    elements=(Element("api", "svc", "API"), Element("dk", "tool", "Docker", icon="docker"),
              Element("zz", "tool", "Zorblat", icon="zorblat-tool")),
    connections=(Connection("dk", "->", "api"), Connection("zz", "->", "api")),
)  # fmt: skip


def test_missing_icon_draws_labelled_generic_shape_and_records_note(empty_icons: Path) -> None:
    palette = lesson_palette(KIT, None, {ICON_MODEL.visual_id: ICON_MODEL.categories})
    out = render_visual(ICON_MODEL, palette, KIT, style=STYLE, settings=SETTINGS, measurer=MEASURER,
                        icons_dir=empty_icons)  # fmt: skip

    # No icon file for either tool: no icon (and no substitute logo) is recorded or drawn.
    assert out.icons == ()
    assert out.qa_notes == (MissingIconNote("v7", "dk", "docker"), MissingIconNote("v7", "zz", "zorblat-tool"))
    for note, tool in zip(out.qa_notes, ("docker", "zorblat-tool"), strict=True):
        row = note.to_dict()
        assert row["kind"] == "missing_icon" and tool in row["message"] and "v7" in row["message"]
    assert [n["tool"] for n in out.qa_data()["notes"]] == ["docker", "zorblat-tool"]
    # The tool stays named by a visible text label next to the generic shape.
    assert out.layout.element("dk").label.text == "Docker"
    assert out.layout.element("zz").label.text == "Zorblat"
    assert len(out.keyframes) == 1 and out.keyframes[0].png[:8] == b"\x89PNG\r\n\x1a\n"


# ================================================================ Brand_Kit failure (Req 31.20)

GREY = "#808080"


def _no_accent_kit() -> dict[str, Any]:
    """The Brand_Kit with every accent candidate equal to the background: no accent reaches 3:1."""
    data = KIT.model_dump(mode="json")
    data["colors"]["accent"] = GREY
    data["logo_colors"]["gold"] = data["logo_colors"]["blue"] = GREY
    for theme in data["subject_themes"].values():
        theme.update(accent=GREY, accent_2=GREY, background_dark=GREY, background_light=GREY)
    return data


def _without_colors() -> dict[str, Any]:
    data = KIT.model_dump(mode="json")
    del data["colors"]
    return data


def _render_lesson(kit: Any, out_dir: Path) -> None:
    palette = lesson_palette(kit, None, {ICON_MODEL.visual_id: ICON_MODEL.categories})
    render_visual(ICON_MODEL, palette, KIT, style=STYLE, settings=SETTINGS, measurer=MEASURER).save(out_dir)


@pytest.mark.parametrize("case", ["missing_file", "unreadable_file", "no_colors", "no_accent"])
def test_brand_kit_failure_refuses_to_render_and_names_the_data(case: str, tmp_path: Path) -> None:
    out_dir = tmp_path / "visuals"
    out_dir.mkdir()
    (out_dir / "v7.k000.png").write_bytes(b"previous render")
    before = {p.name: p.read_bytes() for p in out_dir.iterdir()}

    kit: Any
    if case == "missing_file":
        kit, named = tmp_path / "missing_kit.json", "missing_kit.json"
    elif case == "unreadable_file":
        kit = tmp_path / "broken_kit.json"
        kit.write_text("{not json", encoding="utf-8")
        named = "broken_kit.json"
    elif case == "no_colors":
        kit, named = _without_colors(), "colors"
    else:
        kit, named = _no_accent_kit(), "accent colours"

    with pytest.raises(BrandKitError) as exc:
        _render_lesson(kit, out_dir)

    assert any(named in m for m in exc.value.missing), exc.value.missing
    assert named in str(exc.value)
    assert {p.name: p.read_bytes() for p in out_dir.iterdir()} == before  # previous outputs unchanged


# ================================================================ frame-diff on a synthetic MP4 (Req 32.4)

LEFT = {"x": 0, "y": 0, "w": 56, "h": 72}
RIGHT = {"x": 72, "y": 0, "w": 56, "h": 72}


def _event(t: float, kind: str, area: dict[str, int] | None) -> dict[str, Any]:
    return {"t": t, "kind": kind, "visual_id": "v1", "beat_id": "b1", "area": area, "target": "a"}


def test_frame_diff_on_a_three_second_synthetic_mp4(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg is not on PATH")
    video = tmp_path / "synthetic.mp4"
    # 3 s, 30 fps, black; a red box fills the left half from t = 1.5 s.
    subprocess.run(
        [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
         "-f", "lavfi", "-i", "color=c=black:s=128x72:r=30:d=3",
         "-vf", "drawbox=x=0:y=0:w=64:h=72:color=red:t=fill:enable='gte(t,1.5)'",
         "-c:v", "mpeg4", "-q:v", "2", "-pix_fmt", "yuv420p", str(video)],
        check=True, capture_output=True, timeout=60,
    )  # fmt: skip

    events = [
        _event(0.75, "build_step", LEFT),  # nothing changes at 0.75 s
        _event(1.5, "build_step", LEFT),  # the box appears here
        _event(1.5, "build_step", RIGHT),  # ... but not in this element's area
        _event(2.5, "visual_appear", None),  # nothing changes at 2.5 s
        _event(2.0, "zoom", None),  # presentation-only motion: not checked
    ]
    results = check_video(video, events, runner=FFmpegRunner.create(ffmpeg), fps=30)

    assert [(r.t, r.passed) for r in results] == [(0.75, False), (1.5, True), (1.5, False), (2.5, False)]
    assert results[1].area == LEFT and results[1].diff is not None and results[1].diff > 1.0
    assert all("±100 ms" in r.reason for r in results if not r.passed)


# ================================================================ visual re-render (Req 32.9, 32.10, 32.15)

SLUG = "docker"
FIXTURE_SCRIPTS = {
    "s01e01": "Docker runs containers on your machine. Images are read-only templates.",
    "s01e02": "Run docker ps to list running containers. Each container has an id.",
}
CONFIG = SimpleNamespace(
    visuals=SimpleNamespace(max_sentences_per_beat=3),
    video=SimpleNamespace(demo_ratio_target=0.7),
)


def _wav(seconds: float = 0.1, rate: int = 8000) -> bytes:
    frames = b"\x00\x00" * int(seconds * rate)
    header = b"RIFF" + struct.pack("<I", 36 + len(frames)) + b"WAVE"
    fmt = b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
    return header + fmt + b"data" + struct.pack("<I", len(frames)) + frames


def _save_json(storage: LocalFileStorage, key: str, data: Any) -> None:
    storage.save(key, json.dumps(data).encode("utf-8"))


def _fixture_course(storage: LocalFileStorage) -> None:
    _save_json(storage, f"courses/{SLUG}/spec/course.json", {
        "slug": SLUG, "seasons": [{"number": 1, "lessons": [{"id": lid} for lid in FIXTURE_SCRIPTS]}],
    })  # fmt: skip
    for lid, narration in FIXTURE_SCRIPTS.items():
        _save_json(storage, rr.script_key(SLUG, lid), {
            "lesson_id": lid, "technical": True,
            "demo_policy": "",  # written before the narrate-over-demo policy: stale for --force-scripts
            "sections": [{"id": "concept", "narration": narration}],
        })  # fmt: skip
        storage.save(rr.audio_key(SLUG, lid), _wav())
        _save_json(storage, rr.narration_timing_key(SLUG, lid), {"sections": []})


def _passing_gate(lesson_id: str, beats: int = 1) -> VisualGateResult:
    return VisualGateResult(lesson_id, beats=beats, beats_on_screen=beats, coverage_pct=100.0,
                            longest_static_s=2.0, label_mismatches=0)  # fmt: skip


class FakePipeline:
    """Offline lesson pipeline: records every stage call; renders by writing a placeholder MP4."""

    def __init__(self, storage: LocalFileStorage) -> None:
        self.storage = storage
        self.calls: list[tuple[str, str]] = []

    async def record_demos(self, inputs: rr.LessonInputs, beats: Sequence[Beat]) -> list[RecordedDemo]:
        self.calls.append(("record_demos", inputs.lesson_id))
        return [RecordedDemo(segment_id=f"{inputs.lesson_id}-seg1", command="docker ps", duration_s=4.0)]

    async def plan(self, inputs: rr.LessonInputs, beats: Sequence[Beat], demos: Sequence[RecordedDemo]) -> VisualPlan:
        self.calls.append(("plan", inputs.lesson_id))
        return VisualPlan(
            lesson_id=inputs.lesson_id, cache_key=f"plan-{inputs.lesson_id}", cache="reused",
            beats=[PlanBeat(beat_id=b.id, sentences=list(b.sentences), demoable=False, reason="A concept beat.",
                            visual=PlanVisual(visual_id=f"v{i}", type="architecture", spec="spec"))
                   for i, b in enumerate(beats)],
        )  # fmt: skip

    def render_fingerprint(self, inputs: rr.LessonInputs, plan: VisualPlan, demos: Sequence[RecordedDemo]) -> str:
        return hashlib.sha256(f"{plan.cache_key}|{inputs.audio_sha256}".encode()).hexdigest()

    def stored_gate(self, inputs: rr.LessonInputs) -> VisualGateResult:
        return _passing_gate(inputs.lesson_id)

    async def render(
        self, inputs: rr.LessonInputs, beats: Sequence[Beat], plan: VisualPlan, demos: Sequence[RecordedDemo]
    ) -> rr.LessonRender:
        self.calls.append(("render", inputs.lesson_id))
        self.storage.save(rr.video_key(inputs.slug, inputs.lesson_id), b"mp4")
        return rr.LessonRender(gate=_passing_gate(inputs.lesson_id, len(beats)), rendered=("v0",))

    def called(self, stage: str) -> list[str]:
        return [lid for s, lid in self.calls if s == stage]


@pytest.fixture
def storage(tmp_path: Path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


def _snapshot(storage: LocalFileStorage) -> dict[str, bytes]:
    return {key: storage.read_bytes(key) for key in storage.list("")}


def _inputs(storage: LocalFileStorage) -> dict[str, bytes]:
    keys = [rr.script_key(SLUG, lid) for lid in FIXTURE_SCRIPTS] + [rr.audio_key(SLUG, lid) for lid in FIXTURE_SCRIPTS]
    return {key: storage.read_bytes(key) for key in keys}


async def test_rerender_dry_run_with_fixture_scripts(storage: LocalFileStorage) -> None:
    _fixture_course(storage)
    inputs_before = _inputs(storage)
    pipeline = FakePipeline(storage)
    synth: list[str] = []

    async def no_synthesis(*_a, **_k):
        synth.append("synthesize")
        raise AssertionError("the visual re-render must not synthesize narration")

    with patch.object(VoiceProvider, "synthesize", no_synthesis), \
            patch.object(VoiceProvider, "synthesize_stock", no_synthesis), \
            patch.object(quality_gate, "synthesize_with_quality", no_synthesis):  # fmt: skip
        first = await rr.rerender_course(storage, SLUG, pipeline)
        second = await rr.rerender_course(storage, SLUG, pipeline)

    lessons = list(FIXTURE_SCRIPTS)
    assert synth == []
    # First run: no previous render, so both lessons are re-rendered; scripts and narration are reused as they are.
    assert first.rerendered == lessons and first.reused == [] and first.skipped == []
    assert all(o.reasons == (rr.NO_PREVIOUS_RENDER,) for o in first.lessons)
    assert pipeline.called("record_demos") == lessons * 2  # demos re-recorded on every run
    assert pipeline.called("render") == lessons  # second run: unchanged inputs, nothing re-rendered
    assert second.rerendered == [] and second.reused == lessons
    assert _inputs(storage) == inputs_before
    report = json.loads(storage.read_bytes(rr.report_key(SLUG)))
    assert report["reused"] == lessons and report["rerendered"] == []
    assert any(line.startswith(f"{SLUG}: re-rendered 2, reused 0") for line in first.lines())
    assert [line.strip() for line in second.lines()[1:]] == [f"reused: {lid}" for lid in lessons]


def test_declining_the_cost_confirmation_changes_nothing(
    storage: LocalFileStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("typer")
    from typer.testing import CliRunner

    from ddi_ai.cli import main as cli

    _fixture_course(storage)
    pipeline = FakePipeline(storage)
    rewrites: list[tuple[str, list[str]]] = []

    def rewrite(slug: str, lesson_ids: Sequence[str], *, profile: Any, state: Any) -> int:
        rewrites.append((slug, list(lesson_ids)))
        return cli.EXIT_OK

    monkeypatch.setattr(cli, "_load_config", lambda profile: CONFIG)
    monkeypatch.setattr(cli, "_get_storage", lambda: storage)
    monkeypatch.setattr(cli, "_rerender_pipeline", lambda config, s: pipeline)
    monkeypatch.setattr(cli, "_rerender_price", lambda config: lambda role, p, c: Decimal("0.0105"))
    monkeypatch.setattr(cli, "_rewrite_scripts", rewrite)
    before = _snapshot(storage)

    result = CliRunner().invoke(cli.app, ["visuals", "rerender", "--course", SLUG, "--force-scripts"], input="no\n")

    assert result.exit_code == cli.EXIT_ABORTED, result.output
    # The estimate is shown first: USD to two decimal places, ElevenLabs credits as a whole number.
    assert re.search(r"Estimated LLM cost: \$\d+\.\d{2}(?!\d)", result.output), result.output
    chars = sum(len(t) for t in FIXTURE_SCRIPTS.values())
    assert re.search(rf"Estimated ElevenLabs credits: {chars}(?![\d.])", result.output), result.output
    # Declined: no scripts, audio or rendered outputs change, and no stage runs.
    assert "no scripts, audio or videos were changed" in result.output
    assert rewrites == [] and pipeline.calls == []
    assert _snapshot(storage) == before
