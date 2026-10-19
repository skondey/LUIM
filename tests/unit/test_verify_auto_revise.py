"""VERIFY auto-revision round: revise flagged shots, regenerate media for those lessons, re-run QA.

Fake LLM (real Scriptwriter), fake QA critic over real local storage, no network.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from ddi_ai.agents.qa_critic import QAReport, blocking_reasons, report_keys, write_report
from ddi_ai.agents.scriptwriter import LessonScriptDocument
from ddi_ai.orchestrator.phases import (
    VerifyHandler,
    VoiceHandler,
    live_media_factory,
    script_revision_key,
)
from ddi_ai.orchestrator.stages import LessonStageRunner
from ddi_ai.qa.accuracy import load_scripts
from ddi_ai.qa.findings import Finding, GateResult
from ddi_ai.storage.files import LocalFileStorage
from tests.unit.test_execute_stages import SLUG, make_course, make_ctx, recorder
from tests.unit.test_scriptwriter import make_writer
from tests.unit.test_scriptwriter_revise import FIXED_2, ORIGINAL_2, make_doc, reply, section

BAD = "always smaller than ten megabytes"


def bad_doc() -> LessonScriptDocument:
    return make_doc(lesson_id="s01e01", course_slug=SLUG)


def clean_doc() -> LessonScriptDocument:
    return make_doc(
        lesson_id="s01e02",
        course_slug=SLUG,
        sections=[section(1, "title_card", "Images."), section(2, "concept", "Image size depends on the base image.")],
    )


@pytest.fixture
def storage(tmp_path) -> LocalFileStorage:
    s = LocalFileStorage(tmp_path / "storage")
    s.save(f"courses/{SLUG}/spec/course.json", make_course().model_dump_json().encode())
    s.save(f"courses/{SLUG}/scripts/s01e01.json", bad_doc().to_json().encode())
    s.save(f"courses/{SLUG}/scripts/s01e01.md", f"# Images\n\n> {ORIGINAL_2}\n".encode())
    s.save(f"courses/{SLUG}/scripts/s01e02.json", clean_doc().to_json().encode())
    return s


class FakeCritic:
    """Flags every shot whose narration still contains BAD; writes the report like QACritic."""

    def __init__(self, storage: LocalFileStorage, calls: list[str]) -> None:
        self.storage = storage
        self.calls = calls

    async def run(self, slug: str) -> QAReport:
        self.calls.append(slug)
        findings = [
            Finding(gate="accuracy", severity="major", item=f"{lid}/{s['id']}",
                    message=f'factual_error: "{BAD}" - image sizes vary widely')
            for lid, doc in load_scripts(self.storage, slug).items()
            for s in doc.get("sections") or []
            if BAD in str(s.get("narration") or "")
        ]
        report = QAReport(slug=slug, gates=[GateResult.from_findings("accuracy", findings)])
        report.blocking_reasons = blocking_reasons(report)
        report.publish_allowed = not report.blocking_reasons
        write_report(self.storage, report)
        return report


def make_handler(storage, critic_calls, media_calls, writer):
    def media(ctx, lesson_ids):
        return lambda c: media_calls.append(list(lesson_ids))

    return VerifyHandler(
        lambda c, st: FakeCritic(st, critic_calls),
        storage_factory=lambda: storage,
        reviser_factory=lambda c: writer,
        media_factory=media,
    )


def saved_report(storage) -> tuple[dict, str]:
    json_key, md_key = report_keys(SLUG)
    return json.loads(storage.read_bytes(json_key)), storage.read_bytes(md_key).decode("utf-8")


def test_revises_once_regenerates_revised_lessons_and_updates_report(storage):
    writer, fake = make_writer(reply({"shot_id": "shot_02", "narration": FIXED_2}))
    critic_calls: list[str] = []
    media_calls: list[list[str]] = []
    ctx = make_ctx()
    make_handler(storage, critic_calls, media_calls, writer)(ctx)

    assert critic_calls == [SLUG, SLUG]  # first pass + re-run after revision
    assert len(fake.calls) == 1  # one revise call: only s01e01 had findings
    assert media_calls == [["s01e01"]]  # narration + video only for the revised lesson

    doc = LessonScriptDocument.from_json(storage.read_bytes(f"courses/{SLUG}/scripts/s01e01.json"))
    assert doc.sections[1].narration == FIXED_2 and doc.revision == 1
    backup = LessonScriptDocument.from_json(storage.read_bytes(script_revision_key(SLUG, "s01e01", 0)))
    assert backup.sections[1].narration == ORIGINAL_2 and backup.revision == 0
    md = storage.read_bytes(f"courses/{SLUG}/scripts/s01e01.md").decode("utf-8")
    assert f"> {FIXED_2}" in md and ORIGINAL_2 not in md

    data, md_report = saved_report(storage)
    auto = data["auto_revise"]
    assert auto["shot_count"] == 1 and auto["lesson_count"] == 1
    assert auto["accuracy_findings_remaining"] == 0
    assert auto["revised_shots"] == {"s01e01": ["shot_02"]}
    assert auto["snippet_source"] == {"s01e01": "citations"}  # no topic map in this run state
    assert "Auto-revision: revised 1 shots in 1 lessons ($" in md_report
    assert "0 accuracy findings remain" in md_report

    verify = ctx.state["verify"]
    assert verify["auto_revise"]["rounds"] == 1 and verify["publish_allowed"] is True
    assert ctx.run.cost_usd > 0
    json.dumps(ctx.state)  # checkpointable


def test_resumed_run_does_not_revise_again(storage):
    writer, fake = make_writer(reply({"shot_id": "shot_02", "narration": FIXED_2}))
    critic_calls: list[str] = []
    media_calls: list[list[str]] = []
    ctx = make_ctx()
    handler = make_handler(storage, critic_calls, media_calls, writer)
    handler(ctx)

    # Same state (rounds = 1) and an unrevised script again: the round is not repeated.
    storage.save(f"courses/{SLUG}/scripts/s01e01.json", bad_doc().to_json().encode())
    handler(ctx)

    assert len(fake.calls) == 1 and media_calls == [["s01e01"]]
    assert critic_calls == [SLUG, SLUG, SLUG]
    auto = ctx.state["verify"]["auto_revise"]
    assert auto["rounds"] == 1 and "max_rounds" in auto["reason"]
    data, _ = saved_report(storage)
    assert data["auto_revise"]["accuracy_findings_remaining"] == 1


def test_disabled_config_does_not_revise(storage):
    writer, fake = make_writer(reply({"shot_id": "shot_02", "narration": FIXED_2}))
    critic_calls: list[str] = []
    media_calls: list[list[str]] = []
    ctx = make_ctx(qa={"auto_revise": {"enabled": False}})
    make_handler(storage, critic_calls, media_calls, writer)(ctx)

    assert fake.calls == [] and media_calls == [] and critic_calls == [SLUG]
    assert ctx.state["verify"]["auto_revise"]["enabled"] is False
    data, md_report = saved_report(storage)
    assert data["auto_revise"] is None and "Auto-revision" not in md_report
    doc = LessonScriptDocument.from_json(storage.read_bytes(f"courses/{SLUG}/scripts/s01e01.json"))
    assert doc.revision == 0


def test_budget_exhausted_skips_with_reason(storage):
    writer, fake = make_writer(reply({"shot_id": "shot_02", "narration": FIXED_2}))
    critic_calls: list[str] = []
    media_calls: list[list[str]] = []
    ctx = make_ctx()
    ctx.run.cost_cap_usd = Decimal("1")
    ctx.run.cost_usd = Decimal("1")
    make_handler(storage, critic_calls, media_calls, writer)(ctx)

    assert fake.calls == [] and media_calls == [] and critic_calls == [SLUG]
    auto = ctx.state["verify"]["auto_revise"]
    assert auto["skipped"] is True and auto["reason"].startswith("budget exhausted")
    assert auto["rounds"] == 0
    data, md_report = saved_report(storage)
    assert data["auto_revise"]["reason"].startswith("budget exhausted")
    assert "1 accuracy findings remain (budget exhausted" in md_report


def test_live_media_factory_targets_only_revised_lessons():
    ctx = make_ctx()
    handler = live_media_factory(ctx.config)(ctx, ["s01e01"])
    voice, runner = handler.handlers
    assert isinstance(voice, VoiceHandler) and voice.lesson_ids == ["s01e01"]
    assert isinstance(runner, LessonStageRunner) and runner.lesson_ids == ["s01e01"]
    assert runner.stages == [s for s in ("videos",) if s in ctx.config.execute.stages]


def test_stage_runner_lesson_filter_merges_previous_items(tmp_path):
    s = LocalFileStorage(tmp_path / "storage")
    s.save(f"courses/{SLUG}/spec/course.json", make_course().model_dump_json().encode())
    ctx = make_ctx()
    ctx.state["execute"]["stages"] = {
        "videos": {"status": "ok", "items": {"s01e01": {"old": True}, "s01e02": {"old": True}}, "failed": {}}
    }
    calls: list[str] = []
    LessonStageRunner(
        {"videos": recorder(calls, "videos")}, storage_factory=lambda: s, stages=["videos"], lesson_ids=["s01e01"]
    )(ctx)
    videos = ctx.state["execute"]["stages"]["videos"]
    assert calls == ["videos"] and videos["status"] == "ok"
    assert videos["items"] == {"s01e01": {"ok": True}, "s01e02": {"old": True}}
