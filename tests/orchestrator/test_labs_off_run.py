"""Example tests for labs-off and option-off generation runs (Requirements 6.2-6.6 and 11.9).

Each run goes through :class:`OrchestratorAgent`. The spec, scriptwriter and narration steps are
fake providers. The EXECUTE stages are the real :class:`LessonStageRunner`, driven by the stage
fakes and the course and storage helpers of ``tests/unit/test_execute_stages.py``.
"""

from __future__ import annotations

import json

from ddi_ai.agents.voice_producer import narration_keys
from ddi_ai.config.loader import load_config
from ddi_ai.config.schema import EXECUTE_STAGES
from ddi_ai.orchestrator.agent import CourseGenerationResult, OrchestratorAgent, PhaseContext
from ddi_ai.orchestrator.phases import ExecuteHandler
from ddi_ai.orchestrator.stages import LAB_STAGES, LABS_OFF_REASON, LessonStageRunner
from tests.unit.test_execute_stages import LESSONS, SLUG, make_course, recorder, storage  # noqa: F401

PROGRAM = "Docker"
# Stages that run for a run without certification: the lab stages are excluded by each test.
NON_LAB_STAGES = {"videos", "thumbnails", "assessments", "widgets"}


def fake_spec(storage):
    """SPEC fake: writes the course spec document and marks the spec as produced."""

    def spec(ctx: PhaseContext) -> None:
        storage.save(f"courses/{SLUG}/spec/course.json", make_course().model_dump_json().encode())
        ctx.state["spec"] = {"placeholder": False, "course_slug": SLUG}

    return spec


def fake_scripts(ctx: PhaseContext) -> None:
    """Scriptwriter fake: the lesson scripts already exist in storage (see the storage fixture)."""
    ctx.state["execute"] = {
        "placeholder": False,
        "course_slug": SLUG,
        "scripts": {lid: {"json": f"courses/{SLUG}/scripts/{lid}.json"} for lid in LESSONS},
    }


def fake_narration(storage):
    """Narration fake, standing in for the voice provider: one WAV and one timing file per lesson."""

    def narrate(ctx: PhaseContext) -> None:
        for lid in LESSONS:
            wav_key, timing_key = narration_keys(SLUG, lid)
            storage.save(wav_key, b"RIFF fake narration")
            storage.save(timing_key, json.dumps({"lesson_id": lid, "sections": []}).encode())
        ctx.state["execute"]["narration"] = {"narrated": list(LESSONS)}

    return narrate


def stage_factories(calls: list[str]):
    """Every EXECUTE stage as a fake that appends its name to ``calls`` when it runs."""
    return {name: recorder(calls, name) for name in EXECUTE_STAGES}


def run_course(storage, params: dict, factories) -> CourseGenerationResult:
    """Run a course generation with the fake SPEC, scripts and narration and the given stage fakes."""
    execute = ExecuteHandler(
        fake_scripts,
        fake_narration(storage),
        LessonStageRunner(factories, storage_factory=lambda: storage, stages=list(EXECUTE_STAGES)),
    )
    agent = OrchestratorAgent(load_config("test", env={}), handlers={"spec": fake_spec(storage), "execute": execute})
    return agent.generate_course(PROGRAM, mode="auto", extra_params=params)


def skip_entries(result: CourseGenerationResult, stage: str) -> list[str]:
    """Messages of the stage log entries that record a skip of ``stage``."""
    return [e.message for e in result.run.logs if e.data.get("stage") == stage and "skipped" in e.message]


def test_labs_off_run_calls_no_sandbox_provider(storage):
    calls: list[str] = []

    result = run_course(storage, {"labs": False}, stage_factories(calls))

    assert result.run.status == "completed"
    assert not [name for name in calls if name in LAB_STAGES]
    assert set(calls) == NON_LAB_STAGES


def test_labs_off_run_completes_with_no_failed_stage_and_keeps_its_outputs(storage):
    result = run_course(storage, {"labs": False}, stage_factories([]))

    assert result.run.status == "completed" and result.run.error is None
    stages = result.state["execute"]["stages"]
    assert [name for name, res in stages.items() if res["status"] in ("failed", "error")] == []

    # Spec output
    assert result.state["spec"]["placeholder"] is False
    assert storage.exists(f"courses/{SLUG}/spec/course.json")
    # Narration output
    assert result.state["execute"]["narration"] == {"narrated": list(LESSONS)}
    for lid in LESSONS:
        wav_key, timing_key = narration_keys(SLUG, lid)
        assert storage.exists(wav_key) and storage.exists(timing_key)
    # Video output
    assert stages["videos"]["status"] == "ok"
    assert set(stages["videos"]["items"]) == set(LESSONS)


def test_labs_off_run_logs_one_skip_per_lab_stage_with_the_labs_off_reason(storage):
    result = run_course(storage, {"labs": False}, stage_factories([]))

    for name in LAB_STAGES:
        assert skip_entries(result, name) == [f"stage {name} skipped: {LABS_OFF_REASON}"]
    assert result.state["execute"]["stages"]["sandboxes"] == {"status": "skipped", "reason": LABS_OFF_REASON}
    assert result.state["execute"]["stages"]["demos"] == {"status": "skipped", "reason": LABS_OFF_REASON}


def test_labs_on_with_demos_option_off_skips_only_demos_and_sandboxes_still_run(storage):
    calls: list[str] = []
    params = {"labs": True, "lab_options": {"sandboxes": True, "demos": False}}

    result = run_course(storage, params, stage_factories(calls))

    assert result.run.status == "completed"
    stages = result.state["execute"]["stages"]
    assert {name for name, res in stages.items() if res["status"] == "skipped"} == {"demos"}
    assert "lab_options.demos" in stages["demos"]["reason"]
    assert skip_entries(result, "demos") == [f"stage demos skipped: {stages['demos']['reason']}"]
    assert "lab_options.demos" in skip_entries(result, "demos")[0]
    assert skip_entries(result, "sandboxes") == []
    assert stages["sandboxes"]["status"] == "ok"
    assert "sandboxes" in calls and "demos" not in calls
