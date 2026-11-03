"""``ddi visuals rerender`` (paid-access task 18.18; Req 32.9, 32.10, 32.15).

Runs offline: the lesson pipeline (demo recording, planning, rendering) is a
recording fake, the price function and the script rewrite are stubs, and the
course lives in a temporary :class:`LocalFileStorage`.
"""

from __future__ import annotations

import hashlib
import json
import struct
from collections.abc import Sequence
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

typer = pytest.importorskip("typer")
from typer.testing import CliRunner  # noqa: E402

from ddi_ai.cli import main as cli  # noqa: E402
from ddi_ai.storage.files import LocalFileStorage  # noqa: E402
from ddi_ai.visuals import rerender as rr  # noqa: E402
from ddi_ai.visuals.beats import Beat  # noqa: E402
from ddi_ai.visuals.gate import BeatFailure, VisualGateResult  # noqa: E402
from ddi_ai.visuals.planner import PlanBeat, PlanVisual, RecordedDemo, VisualPlan  # noqa: E402

runner = CliRunner()

SLUG = "docker"
NARRATION = {
    "s01e01": "Docker runs containers on your machine. Images are read-only templates.",
    "s01e02": "Run docker ps to list running containers. Each container has an id.",
    "s01e03": "Volumes keep data after a container stops.",
    "s01e04": "Networks connect containers.",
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


def _script(lesson_id: str) -> dict[str, Any]:
    return {
        "lesson_id": lesson_id,
        "technical": True,
        "demo_policy": "",  # written before the narrate-over-demo policy: stale for --force-scripts
        "sections": [{"id": "concept", "narration": NARRATION[lesson_id]}],
    }


def _save_json(storage: LocalFileStorage, key: str, data: Any) -> None:
    storage.save(key, json.dumps(data).encode("utf-8"))


def _course(storage: LocalFileStorage, lessons: Sequence[str]) -> None:
    _save_json(storage, f"courses/{SLUG}/spec/course.json", {
        "slug": SLUG, "seasons": [{"number": 1, "lessons": [{"id": lid} for lid in lessons]}],
    })  # fmt: skip


def _complete_lesson(storage: LocalFileStorage, lesson_id: str) -> None:
    _save_json(storage, rr.script_key(SLUG, lesson_id), _script(lesson_id))
    storage.save(rr.audio_key(SLUG, lesson_id), _wav())
    _save_json(storage, rr.narration_timing_key(SLUG, lesson_id), {"sections": []})


def _passing_gate(lesson_id: str, beats: int = 1) -> VisualGateResult:
    return VisualGateResult(lesson_id, beats=beats, beats_on_screen=beats, coverage_pct=100.0,
                            longest_static_s=2.0, label_mismatches=0)  # fmt: skip


def _failing_gate(lesson_id: str) -> VisualGateResult:
    failure = BeatFailure("concept.b1", 0.0, 3.0, "visual_on_screen", "no Visual on screen")
    return VisualGateResult(lesson_id, beats=1, beats_on_screen=0, coverage_pct=0.0, longest_static_s=3.0,
                            label_mismatches=0, failures=(failure,))  # fmt: skip


class FakePipeline:
    """Records every stage call; renders by writing a placeholder MP4."""

    def __init__(self, storage: LocalFileStorage) -> None:
        self.storage = storage
        self.calls: list[tuple[str, str]] = []
        self.render_version: dict[str, str] = {}  # lesson -> render-input version
        self.stored_fails: set[str] = set()  # lessons whose stored render fails the Visual_Gate

    async def record_demos(self, inputs: rr.LessonInputs, beats: Sequence[Beat]) -> list[RecordedDemo]:
        self.calls.append(("record_demos", inputs.lesson_id))
        return [RecordedDemo(segment_id=f"{inputs.lesson_id}-seg1", command="docker ps", duration_s=4.0)]

    async def plan(self, inputs: rr.LessonInputs, beats: Sequence[Beat], demos: Sequence[RecordedDemo]) -> VisualPlan:
        self.calls.append(("plan", inputs.lesson_id))
        return VisualPlan(
            lesson_id=inputs.lesson_id,
            cache_key=f"plan-{inputs.lesson_id}",
            cache="reused",
            beats=[
                PlanBeat(beat_id=b.id, sentences=list(b.sentences), demoable=False, reason="A concept beat.",
                         visual=PlanVisual(visual_id=f"v{i}", type="architecture", spec="spec"))
                for i, b in enumerate(beats)
            ],
        )  # fmt: skip

    def render_fingerprint(self, inputs: rr.LessonInputs, plan: VisualPlan, demos: Sequence[RecordedDemo]) -> str:
        version = self.render_version.get(inputs.lesson_id, "v1")
        return hashlib.sha256(f"{plan.cache_key}|{inputs.audio_sha256}|{version}".encode()).hexdigest()

    def stored_gate(self, inputs: rr.LessonInputs) -> VisualGateResult:
        lid = inputs.lesson_id
        return _failing_gate(lid) if lid in self.stored_fails else _passing_gate(lid)

    async def render(
        self, inputs: rr.LessonInputs, beats: Sequence[Beat], plan: VisualPlan, demos: Sequence[RecordedDemo]
    ) -> rr.LessonRender:
        self.calls.append(("render", inputs.lesson_id))
        self.storage.save(rr.video_key(inputs.slug, inputs.lesson_id), b"mp4")
        return rr.LessonRender(gate=_passing_gate(inputs.lesson_id, len(beats)), rendered=("v0",))

    def called(self, stage: str) -> list[str]:
        return [lid for s, lid in self.calls if s == stage]


@pytest.fixture
def storage(tmp_path: Any) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "storage")


@pytest.fixture
def env(storage: LocalFileStorage, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    pipeline = FakePipeline(storage)
    rewrites: list[tuple[str, list[str]]] = []

    def rewrite(slug: str, lesson_ids: Sequence[str], *, profile: Any, state: Any) -> int:
        rewrites.append((slug, list(lesson_ids)))
        return cli.EXIT_OK

    monkeypatch.setattr(cli, "_load_config", lambda profile: CONFIG)
    monkeypatch.setattr(cli, "_get_storage", lambda: storage)
    monkeypatch.setattr(cli, "_rerender_pipeline", lambda config, s: pipeline)
    monkeypatch.setattr(cli, "_rerender_price", lambda config: lambda role, p, c: Decimal("0.123456"))
    monkeypatch.setattr(cli, "_rewrite_scripts", rewrite)
    return SimpleNamespace(storage=storage, pipeline=pipeline, rewrites=rewrites)


def _invoke(*args: str, input: str | None = None) -> Any:
    return runner.invoke(cli.app, ["visuals", "rerender", "--course", SLUG, *args], input=input)


def _snapshot(storage: LocalFileStorage) -> dict[str, bytes]:
    return {key: storage.read_bytes(key) for key in storage.list("")}


# ------------------------------------------------------------------ missing inputs (Req 32.15)


def test_missing_inputs_skip_and_flag_lesson(env: SimpleNamespace) -> None:
    storage = env.storage
    _course(storage, ["s01e01", "s01e03", "s01e04"])
    _complete_lesson(storage, "s01e01")
    _complete_lesson(storage, "s01e03")
    storage.delete(rr.audio_key(SLUG, "s01e03"))  # narration audio missing
    _complete_lesson(storage, "s01e04")
    storage.save(rr.script_key(SLUG, "s01e04"), b"{not json")  # script unreadable

    result = _invoke()

    assert result.exit_code == cli.EXIT_FAILURE, result.output
    assert "re-rendered: s01e01" in result.output
    assert "skipped: s01e03 - needs human review" in result.output
    assert f"narration audio missing (courses/{SLUG}/narration/s01e03.wav)" in result.output
    assert f"lesson script unreadable (courses/{SLUG}/scripts/s01e04.json)" in result.output
    # Skipped lessons get no pipeline call (no synthesis, no recording) and no new outputs.
    for stage in ("record_demos", "plan", "render"):
        assert env.pipeline.called(stage) == ["s01e01"]
    for lid in ("s01e03", "s01e04"):
        assert not storage.exists(rr.video_key(SLUG, lid))
        assert not storage.exists(rr.manifest_key(SLUG, lid))
    report = json.loads(storage.read_bytes(rr.report_key(SLUG)))
    assert report["skipped"] == ["s01e03", "s01e04"]
    assert {r["lesson_id"] for r in report["human_review"]} == {"s01e03", "s01e04"}


def test_load_inputs_names_every_missing_input(storage: LocalFileStorage) -> None:
    storage.save(rr.audio_key(SLUG, "s01e01"), b"RIFF")  # truncated: unreadable
    inputs, missing = rr.load_inputs(storage, SLUG, "s01e01")
    assert inputs is None
    assert [(m.name, m.problem) for m in missing] == [
        ("lesson script", "missing"), ("narration audio", "unreadable"), ("narration timing", "missing"),
    ]


# ------------------------------------------------------------------ reuse vs re-render (Req 32.9)


def test_rerenders_only_changed_or_failing_lessons(env: SimpleNamespace) -> None:
    storage, pipeline = env.storage, env.pipeline
    _course(storage, ["s01e01", "s01e02"])
    _complete_lesson(storage, "s01e01")
    _complete_lesson(storage, "s01e02")

    first = _invoke()
    assert first.exit_code == cli.EXIT_OK, first.output
    assert "re-rendered: s01e01 (no_previous_render" in first.output
    assert "re-rendered: s01e02 (no_previous_render" in first.output
    assert pipeline.called("render") == ["s01e01", "s01e02"]

    pipeline.calls.clear()
    second = _invoke()
    assert second.exit_code == cli.EXIT_OK, second.output
    assert "docker: re-rendered 0, reused 2" in second.output
    assert "reused: s01e01" in second.output and "reused: s01e02" in second.output
    assert pipeline.called("render") == []

    pipeline.calls.clear()
    pipeline.render_version["s01e02"] = "v2"  # e.g. a new resolution or Brand_Kit
    pipeline.stored_fails.add("s01e01")  # stored render fails the Visual_Gate
    third = _invoke()
    assert third.exit_code == cli.EXIT_OK, third.output
    assert "re-rendered: s01e01 (visual_gate_failed" in third.output
    assert "re-rendered: s01e02 (render_inputs_changed" in third.output
    assert pipeline.called("render") == ["s01e01", "s01e02"]
    report = json.loads(storage.read_bytes(rr.report_key(SLUG)))
    assert report["rerendered"] == ["s01e01", "s01e02"] and report["reused"] == []


def test_demos_are_rerecorded_for_every_lesson_with_inputs(env: SimpleNamespace) -> None:
    _course(env.storage, ["s01e01", "s01e02"])
    _complete_lesson(env.storage, "s01e01")
    _complete_lesson(env.storage, "s01e02")
    result = _invoke()
    assert result.exit_code == cli.EXIT_OK, result.output
    assert env.pipeline.called("record_demos") == ["s01e01", "s01e02"]


# ------------------------------------------------------------------ --force-scripts (Req 32.10)


def _stale_course(storage: LocalFileStorage) -> int:
    _course(storage, ["s01e01", "s01e02"])
    _complete_lesson(storage, "s01e01")
    _complete_lesson(storage, "s01e02")
    return len(NARRATION["s01e01"]) + len(NARRATION["s01e02"])


def test_force_scripts_prints_estimate_and_runs_after_typed_confirmation(env: SimpleNamespace) -> None:
    chars = _stale_course(env.storage)

    result = _invoke("--force-scripts", input=f"{SLUG}\n")

    assert result.exit_code == cli.EXIT_OK, result.output
    # 2 lessons x (2 script calls + 2 planner calls) x $0.123456 = $0.987648
    assert "Estimated LLM cost: $0.99" in result.output
    assert f"Estimated ElevenLabs credits: {chars}" in result.output
    assert env.rewrites == [(SLUG, ["s01e01", "s01e02"])]
    assert env.pipeline.called("render") == ["s01e01", "s01e02"]


@pytest.mark.parametrize("typed", ["devops\n", "\n", "yes\n"])
def test_force_scripts_without_matching_confirmation_changes_nothing(env: SimpleNamespace, typed: str) -> None:
    _stale_course(env.storage)
    before = _snapshot(env.storage)

    result = _invoke("--force-scripts", input=typed)

    assert result.exit_code == cli.EXIT_ABORTED, result.output
    assert "Estimated LLM cost: $" in result.output
    assert "no scripts, audio or videos were changed" in result.output
    assert env.rewrites == []
    assert env.pipeline.calls == []
    assert _snapshot(env.storage) == before


def test_force_scripts_has_no_yes_option(env: SimpleNamespace) -> None:
    _stale_course(env.storage)
    before = _snapshot(env.storage)

    result = _invoke("--force-scripts", "--yes")

    assert result.exit_code == cli.EXIT_USAGE
    assert "No such option" in result.output
    assert env.rewrites == [] and env.pipeline.calls == []
    assert _snapshot(env.storage) == before

    group = typer.main.get_command(cli.app)
    command = group.commands["visuals"].commands["rerender"]  # type: ignore[attr-defined]
    options = {opt for param in command.params for opt in (*param.opts, *param.secondary_opts)}
    assert "--force-scripts" in options
    assert not options & {"--yes", "-y"}


def test_estimate_formatting() -> None:
    assert rr.format_usd(Decimal("12.345")) == "$12.35"
    assert rr.format_usd(0) == "$0.00"
    assert rr.format_credits(Decimal("10.2")) == "11"
    assert rr.format_credits(7) == "7"
    est = rr.ForceScriptsEstimate(llm_usd=Decimal("3.14159"), elevenlabs_credits=1234, scripts={SLUG: ("s01e01",)})
    assert "Estimated LLM cost: $3.14" in est.lines()
    assert "Estimated ElevenLabs credits: 1234" in est.lines()


def test_only_scripts_under_another_demo_policy_are_stale(storage: LocalFileStorage) -> None:
    from ddi_ai.agents.scriptwriter import demo_policy

    _course(storage, ["s01e01", "s01e02", "s01e03"])
    _save_json(storage, rr.script_key(SLUG, "s01e01"), _script("s01e01"))
    _save_json(storage, rr.script_key(SLUG, "s01e02"), {**_script("s01e02"), "demo_policy": demo_policy(0.7)})
    _save_json(storage, rr.script_key(SLUG, "s01e03"), {**_script("s01e03"), "technical": False})
    assert rr.stale_script_ids(storage, SLUG, 0.7) == ["s01e01"]
