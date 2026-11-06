"""Bug-condition exploration tests, spec ``author-voice-and-video-quality-fix``, defect C5.

Property 1 (Bug Condition): a run that names an unusable voice stops before any lesson
video is rendered, a ``fake``-provider voice never narrates outside tests, and
``kondeysvoice`` version 1 resolves by name plus version (bugfix.md 1.15, 1.16, 2.20, 2.21).

These tests encode the EXPECTED behaviour. On the unfixed code they FAIL; the failure is
the counterexample that confirms the defect. Do not weaken them to make them pass.

Offline: fake voice provider, tmp_path storage, placeholder stages. No database, no network.

Counterexample on unfixed code: ``VoiceHandler._skip`` (ddi_ai/orchestrator/phases.py)
logs "narration skipped" and records ``execute["narration"] = {"skipped": True, ...}``
unless ``voice.required``; the videos stage then renders a silent EDL (``"narration": false``,
"narration missing; rendering a silent video on the script timeline"), exactly like
``storage/courses/devops/videos/s01e01.edl.json``.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from uuid import UUID

import pytest

from ddi_ai.agents.scriptwriter import LessonScriptDocument, ScriptSection
from ddi_ai.config.loader import load_config
from ddi_ai.models.run import GenerationRun
from ddi_ai.models.voice import VoiceProfile
from ddi_ai.orchestrator.agent import PhaseContext
from ddi_ai.orchestrator.phases import ExecuteHandler, VoiceHandler, VoicePhaseError
from ddi_ai.orchestrator.stages import LessonStageRunner
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.voice_engine.providers.fake import FakeVoiceProvider
from tests.unit.author_fix_helpers import SLUG, make_course
from tests.unit.voice_helpers import make_consent

LESSONS = ("s01e01", "s01e02")
V1_ID = UUID("11111111-2222-4333-8444-555555555555")
V2_ID = UUID("66666666-7777-4888-9999-aaaaaaaaaaaa")


# ------------------------------------------------------------------ builders


def make_document(lesson_id: str) -> LessonScriptDocument:
    texts = ["Welcome to the lesson.", "Containers package an application with its dependencies.", "See you next time!"]
    sections, t = [], 0.0
    for i, (name, text) in enumerate(zip(("title_card", "concept", "summary"), texts), start=1):
        sections.append(
            ScriptSection(
                id=f"shot_{i:02d}", section=name, shot="slides", start_seconds=t, end_seconds=t + 5,
                narration=text, word_count=len(text.split()),
            )
        )
        t += 5
    return LessonScriptDocument(
        course_slug=SLUG, course_title="Docker", lesson_id=lesson_id, lesson_title="Intro", lesson_type="concept",
        template="concept", domain="software", technical=True, physical_skill=False, words_per_minute=150,
        planned_seconds=15, estimated_seconds=15, sections=sections, lesson_fingerprint="fp-1",
    )


def scripted_storage(tmp_path) -> tuple[LocalFileStorage, dict]:
    storage = LocalFileStorage(tmp_path / "storage")
    storage.save(f"courses/{SLUG}/spec/course.json", make_course().to_json().encode())
    scripts = {}
    for lid in LESSONS:
        key = storage.save(f"courses/{SLUG}/scripts/{lid}.json", make_document(lid).to_json().encode())
        scripts[lid] = {"json": key}
    execute = {"placeholder": False, "course_slug": SLUG, "scripts": scripts, "tasks": [], "completed_task_ids": []}
    return storage, execute


async def cloned_profile(provider: FakeVoiceProvider, *, status: str) -> VoiceProfile:
    """``kondeysvoice`` v1 cloned through the offline fake provider (as under the dev profile)."""
    pid = uuid.uuid4()
    consent = make_consent(voice_profile_id=pid)
    voice_id = await provider.clone_voice([b"RIFF....WAVEfmt sample"], "kondeysvoice", make_consent())
    return VoiceProfile(
        id=pid, owner_id="user-1", name="kondeysvoice", version=1, provider="other",
        provider_voice_id=voice_id, status=status, consent=consent,  # type: ignore[arg-type]
    )


def make_ctx(profile_name: str, params: dict, execute: dict) -> PhaseContext:
    config = load_config(profile_name, env={})
    run = GenerationRun(program_name="DevOps", params=params, phase="execute")
    return PhaseContext(run=run, state={"execute": execute}, config=config)


def recording_videos_stage(calls: list[str]):
    """Stands in for the videos stage: records that it ran (a real one would render silent EDLs)."""

    def factory(ctx):
        def stage(s):
            calls.extend(s.lesson_ids)
            return {"items": {lid: {"rendered": True} for lid in s.lesson_ids}, "failed": {}}

        return stage

    return factory


def synth_calls(provider: FakeVoiceProvider) -> list:
    return [c for c in provider.calls if c.method in ("synthesize", "synthesize_streaming")]


# ------------------------------------------------------------------ 2.21 fail fast


def test_inactive_named_profile_stops_the_run_before_the_videos_stage(tmp_path):
    """A run naming an inactive profile must fail EXECUTE before any lesson video (2.21)."""
    storage, execute = scripted_storage(tmp_path)
    provider = FakeVoiceProvider()
    profile = asyncio.run(cloned_profile(provider, status="pending_verification"))

    async def loader(pid):
        return profile if pid == str(profile.id) else None

    rendered: list[str] = []
    execute_phase = ExecuteHandler(
        VoiceHandler(lambda ctx: provider, profile_loader=loader, storage_factory=lambda: storage),
        LessonStageRunner({"videos": recording_videos_stage(rendered)}, storage_factory=lambda: storage,
                          stages=["videos"]),
    )
    ctx = make_ctx("test", {"voice_profile_id": str(profile.id)}, execute)
    assert ctx.config.voice.required is False  # the default: the defect is not hidden by voice.required

    raised: VoicePhaseError | None = None
    try:
        execute_phase(ctx)
    except VoicePhaseError as exc:
        raised = exc

    narration = ctx.state["execute"].get("narration")
    assert rendered == [], (
        f"videos stage rendered {rendered} after narration was not produced; narration state: {narration}"
    )
    assert raised is not None, f"no VoicePhaseError for an unusable profile; narration state: {narration}"
    message = str(raised)
    assert str(profile.id) in message and "pending_verification" in message  # names the reason
    assert "/verify" in message or "voice-profile" in message  # and how to fix it
    assert not (isinstance(narration, dict) and narration.get("skipped") is True)
    assert not synth_calls(provider)


# ------------------------------------------------------------------ 2.20 fake provider


def test_fake_provider_voice_is_refused_for_narration_under_the_dev_profile(tmp_path):
    """A voice cloned by the offline ``fake`` provider must not narrate outside the test profile (2.20)."""
    storage, execute = scripted_storage(tmp_path)
    provider = FakeVoiceProvider()
    profile = asyncio.run(cloned_profile(provider, status="active"))
    assert profile.provider_voice_id and profile.provider_voice_id.startswith("fake-")

    async def loader(pid):
        return profile

    handler = VoiceHandler(lambda ctx: provider, profile_loader=loader, storage_factory=lambda: storage)
    ctx = make_ctx("dev", {"voice_profile_id": str(profile.id)}, execute)
    assert ctx.config.profile == "dev" and ctx.config.voice.engine_provider == "fake"

    raised: VoicePhaseError | None = None
    try:
        handler(ctx)
    except VoicePhaseError as exc:
        raised = exc

    narration = ctx.state["execute"].get("narration") or {}
    synthesized = synth_calls(provider)
    assert raised is not None, (
        f"fake-provider voice narrated under the dev profile: {len(synthesized)} synthesis call(s), "
        f"provider={narration.get('provider')!r}, lessons={sorted((narration.get('lessons') or {}))}"
    )
    assert "fake" in str(raised).lower()
    assert not synthesized
    assert not storage.list(f"courses/{SLUG}/narration")


# ------------------------------------------------------------------ 2.20 name + version


def _profile(name: str, status: str, pid: UUID, version: int):
    return SimpleNamespace(id=pid, name=name, status=status, version=version)


def test_match_voice_profile_resolves_name_and_version():
    from ddi_ai.cli.main import match_voice_profile

    v1 = _profile("kondeysvoice", "active", V1_ID, 1)
    v2 = _profile("kondeysvoice", "active", V2_ID, 2)
    # Name alone is ambiguous between two active versions; the version picks exactly one.
    assert match_voice_profile([v1, v2], "kondeysvoice", version=1) is v1
    assert match_voice_profile([v2, v1], "KondeysVoice ", version=2) is v2


def test_match_voice_profile_accepts_name_at_version():
    from ddi_ai.cli.main import match_voice_profile

    v1 = _profile("kondeysvoice", "active", V1_ID, 1)
    v2 = _profile("kondeysvoice", "active", V2_ID, 2)
    assert match_voice_profile([v1, v2], "kondeysvoice@1") is v1


def test_match_voice_profile_refuses_an_inactive_version():
    from ddi_ai.cli.main import VoiceSelectionError, match_voice_profile

    v1 = _profile("kondeysvoice", "pending_verification", V1_ID, 1)
    v2 = _profile("kondeysvoice", "active", V2_ID, 2)
    # Version 1 was asked for: never silently use version 2.
    with pytest.raises(VoiceSelectionError, match="pending_verification"):
        match_voice_profile([v1, v2], "kondeysvoice", version=1)
