"""Preservation tests, spec ``author-voice-and-video-quality-fix``, Property 2 (bugfix.md 3.11, 3.15, 3.25).

* 3.15 Stock voice: a run with no voice profile (none, empty, or ``stock``) narrates with the
  configured stock voice, loads no profile and needs no consent.
* 3.11 Cache reuse: re-running with unchanged inputs makes zero TTS synthesis calls (narration
  fingerprint reuse) and zero LLM calls (script lesson-fingerprint reuse).
* 3.25 Metering: a metered (Program_Builder / Custom_Course) narration asks the meter before
  each paid lesson for ``characters / 1000 * price`` and records the same actual cost; a
  reused lesson is never metered again.

Observed on the unfixed code (read, not run), ``ddi_ai/orchestrator/phases.py``:

* ``VoiceHandler.__call__``: a falsy ``voice_profile_id`` goes to ``_narrate_stock`` (stock
  voice, ``voice.kind == "stock"``, no profile loader call). ``is_stock_voice`` treats
  ``"stock"`` (any case, padded) and ``""`` as the stock voice; ``voice.default_profile_id``
  maps ``"" / stock / none / null`` to None.
* ``_run_lessons``: a lesson whose saved narration has the same fingerprint is ``reused`` with
  no synthesis; otherwise ``_meter_step(ctx, chars / 1000 * price)`` runs before
  ``producer.produce`` and ``_meter_record(ctx, result.characters / 1000 * price)`` after.
* ``ScriptHandler``: lessons whose saved script has the current ``lesson_fingerprint`` are
  ``reused``; with nothing left to write no payload is built and the executor is never used.

Offline: fake voice provider, tmp storage, no LLM transport, no network.
"""

from __future__ import annotations

import asyncio
import functools
import json
import tempfile
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.agents.research_models import TopicMap
from ddi_ai.agents.scriptwriter import LessonScriptDocument, ScriptSection, lesson_fingerprint
from ddi_ai.config.loader import load_config
from ddi_ai.curriculum.engine import CurriculumEngine
from ddi_ai.models.run import GenerationRun
from ddi_ai.models.voice import VoiceProfile
from ddi_ai.orchestrator.agent import PhaseContext, is_stock_voice
from ddi_ai.orchestrator.phases import ScriptHandler, VoiceHandler
from ddi_ai.spec.documents import spec_prefix
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.voice_engine.providers.fake import FAKE_STOCK_VOICE_ID, FakeVoiceProvider
from tests.unit.test_scriptwriter import FIXTURE
from tests.unit.voice_helpers import make_consent

SLUG = "docker"
SYNTH = ("synthesize", "synthesize_streaming")
WORDS = ("containers", "images", "run", "the", "build", "layers", "ports", "volumes", "share", "start")


# ------------------------------------------------------------------ builders


def script_document(lesson_id: str, texts: list[str]) -> LessonScriptDocument:
    names = ("title_card", "concept", "summary")
    sections = [
        ScriptSection(id=f"shot_{i:02d}", section=name, shot="slide", start_seconds=5.0 * (i - 1),
                      end_seconds=5.0 * i, narration=text, word_count=len(text.split()))  # fmt: skip
        for i, (name, text) in enumerate(zip(names, texts), start=1)
    ]
    return LessonScriptDocument(
        course_slug=SLUG, course_title="Docker", lesson_id=lesson_id, lesson_title="Intro", lesson_type="theory",
        template="theory.md", domain="software", technical=True, physical_skill=False, words_per_minute=150,
        planned_seconds=15, estimated_seconds=15, sections=sections, lesson_fingerprint="fp-1",
    )  # fmt: skip


sentence = st.lists(st.sampled_from(WORDS), min_size=1, max_size=12).map(lambda w: " ".join(w).capitalize() + ".")
lessons_texts = st.lists(st.lists(sentence, min_size=3, max_size=3), min_size=1, max_size=3)


def scripted(storage: LocalFileStorage, texts: list[list[str]]) -> dict[str, Any]:
    scripts = {}
    for n, lesson_texts in enumerate(texts, start=1):
        lid = f"s01e{n:02d}"
        key = storage.save(f"courses/{SLUG}/scripts/{lid}.json", script_document(lid, lesson_texts).to_json().encode())
        scripts[lid] = {"json": key}
    return {"placeholder": False, "course_slug": SLUG, "scripts": scripts, "tasks": [], "completed_task_ids": []}


def make_ctx(params: dict[str, Any], execute: dict[str, Any], **overrides: Any) -> PhaseContext:
    config = load_config("test", env={}, overrides=overrides or None)
    return PhaseContext(run=GenerationRun(program_name="Docker", params=params, phase="execute"),
                        state={"execute": execute}, config=config)  # fmt: skip


async def _no_profile(_pid: str) -> Any:
    raise AssertionError("no voice profile may be loaded for stock narration")


def synth_calls(provider: FakeVoiceProvider) -> list[Any]:
    return [c for c in provider.calls if c.method in SYNTH]


def narration_outputs(storage: LocalFileStorage) -> dict[str, bytes]:
    """Lesson audio and timing files (``narrator.json`` carries an ``updated_at`` and is left out)."""
    keys = storage.list(f"courses/{SLUG}/narration")
    return {k: storage.read_bytes(k) for k in keys if k.endswith((".wav", ".timing.json"))}


# ------------------------------------------------------------------ 3.15 stock voice


NO_PROFILE_PARAMS = ({}, {"voice_profile_id": None}, {"voice_profile_id": ""})


@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(params=st.sampled_from(NO_PROFILE_PARAMS), texts=lessons_texts)
def test_run_without_a_profile_narrates_with_the_stock_voice_and_no_consent(params, texts):
    """**Validates: Requirements 3.15** (Property 2)."""
    provider = FakeVoiceProvider()
    with tempfile.TemporaryDirectory() as tmp:
        storage = LocalFileStorage(Path(tmp) / "storage")
        ctx = make_ctx(dict(params), scripted(storage, texts))
        VoiceHandler(lambda c: provider, profile_loader=_no_profile, storage_factory=lambda: storage)(ctx)

        narration = ctx.state["execute"]["narration"]
        assert narration["skipped"] is False and narration["failed"] == {}
        assert narration["voice"]["kind"] == "stock" and narration["voice_profile_id"] is None
        assert sorted(narration["lessons"]) == sorted(ctx.state["execute"]["scripts"])
        calls = synth_calls(provider)
        assert calls and {c.voice_id for c in calls} == {FAKE_STOCK_VOICE_ID}
        narrator = json.loads(storage.read_bytes(f"courses/{SLUG}/narration/narrator.json"))
        assert narrator["kind"] == "stock"


@settings(max_examples=50, deadline=None)
@given(left=st.text(" \t", max_size=3), right=st.text(" \t", max_size=3),
       word=st.sampled_from(["stock", "STOCK", "Stock", "sTock", ""]))  # fmt: skip
def test_stock_voice_requests_are_recognised(left, right, word):
    """**Validates: Requirements 3.15**: ``--voice-profile stock`` (any case, padded) means the stock voice."""
    assert is_stock_voice(f"{left}{word}{right}") is True


@settings(max_examples=50, deadline=None)
@given(value=st.uuids().map(str) | st.sampled_from(["kondeysvoice", "stocky", "stock-1"]))
def test_profile_ids_are_not_the_stock_voice(value):
    assert is_stock_voice(value) is False
    assert is_stock_voice(None) is False


def test_default_profile_id_stock_spellings_mean_no_profile():
    """**Validates: Requirements 3.15**: ``voice.default_profile_id`` "" / stock / none / null is the stock voice."""
    for value in ("", "stock", " Stock ", "none", "null"):
        config = load_config("test", env={}, overrides={"voice": {"default_profile_id": value}})
        assert config.voice.default_profile_id is None, value


# ------------------------------------------------------------------ 3.11 narration reuse


@settings(max_examples=20, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(texts=lessons_texts, use_profile=st.booleans())
def test_unchanged_narration_inputs_make_no_tts_calls(texts, use_profile):
    """**Validates: Requirements 3.11** (Property 2): a resume pays for no narration twice."""
    provider = FakeVoiceProvider()
    params: dict[str, Any] = {}
    loader = _no_profile
    if use_profile:
        pid = uuid.uuid4()
        voice_id = asyncio.run(provider.clone_voice([b"RIFF....WAVEfmt sample"], "kondeysvoice", make_consent()))
        profile = VoiceProfile(id=pid, owner_id="user-1", name="kondeysvoice", provider="other",
                               provider_voice_id=voice_id, status="active",
                               consent=make_consent(voice_profile_id=pid))  # fmt: skip
        params = {"voice_profile_id": str(pid)}

        async def loader(profile_id: str) -> Any:  # noqa: F811 - the profile run's loader
            return profile if profile_id == str(pid) else None

    with tempfile.TemporaryDirectory() as tmp:
        storage = LocalFileStorage(Path(tmp) / "storage")
        ctx = make_ctx(params, scripted(storage, texts))
        handler = VoiceHandler(lambda c: provider, profile_loader=loader, storage_factory=lambda: storage)
        handler(ctx)
        first = ctx.state["execute"]["narration"]
        lessons = sorted(ctx.state["execute"]["scripts"])
        assert first["skipped"] is False and sorted(first["lessons"]) == lessons and first["reused"] == []
        audio = narration_outputs(storage)
        assert len(audio) == 2 * len(lessons)  # <id>.wav and <id>.timing.json per lesson
        synthesized = len(synth_calls(provider))

        handler(ctx)  # same scripts, voice, provider and dictionary

        again = ctx.state["execute"]["narration"]
        assert len(synth_calls(provider)) == synthesized  # zero new TTS calls
        assert sorted(again["reused"]) == lessons and again["failed"] == {}
        assert again["characters"] == 0
        assert narration_outputs(storage) == audio  # the reused audio and timing are untouched


# ------------------------------------------------------------------ 3.11 script reuse (LLM)


@functools.cache
def docker_course():
    topic_map = TopicMap.from_json(FIXTURE.read_bytes())
    return topic_map, CurriculumEngine().generate_curriculum(topic_map).course


class _UnusedExecutor:
    """Stands in for the script executor: any use of it would be an LLM call."""

    name = "local"

    def __getattr__(self, item: str) -> Any:
        # AttributeError (not AssertionError) so getattr(..., default) probes still work;
        # any real use (submit, map, ...) fails the test.
        raise AttributeError(f"script executor used ({item}) although every script is current")


@settings(max_examples=15, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(picks=st.lists(st.integers(min_value=0), min_size=1, max_size=4))
def test_current_scripts_are_reused_without_any_llm_call(picks):
    """**Validates: Requirements 3.11** (Property 2): unchanged lessons cost no LLM call on resume."""
    topic_map, course = docker_course()
    ids = [course.lessons[p % len(course.lessons)].id for p in picks]
    expected = [lesson.id for lesson in course.lessons if lesson.id in ids]
    with tempfile.TemporaryDirectory() as tmp:
        storage = LocalFileStorage(Path(tmp) / "storage")
        storage.save(f"{spec_prefix(course.slug)}/course.json", course.to_json().encode())
        for lid in expected:
            fp = lesson_fingerprint(course, course.lesson(lid), topic_map, "v1")
            storage.save(f"courses/{course.slug}/scripts/{lid}.md", b"# script\n")
            storage.save(f"courses/{course.slug}/scripts/{lid}.json", json.dumps(
                {"lesson_id": lid, "prompt_version": "v1", "lesson_fingerprint": fp, "technical": False}
            ).encode())  # fmt: skip
        ctx = PhaseContext(
            run=GenerationRun(program_name="Docker", phase="execute"),
            state={"spec": {"placeholder": False, "course_slug": course.slug},
                   "understand": {"placeholder": False, "topic_map": topic_map.to_dict()}},
            config=load_config("test", env={}),
        )  # fmt: skip

        ScriptHandler(lambda c: (_UnusedExecutor(), []), storage_factory=lambda: storage, lesson_ids=ids)(ctx)

        execute = ctx.state["execute"]
        assert execute["reused"] == expected
        assert execute["failed"] == {} and execute["skipped"] == []
        assert Decimal(execute["cost_usd"]) == 0 and execute["tokens"] == 0
        assert ctx.run.cost_usd == 0


# ------------------------------------------------------------------ 3.25 metering


class _PricedStockProvider(FakeVoiceProvider):
    """The offline renderer under the elevenlabs name, so narration is priced per character."""

    name = "elevenlabs"


class RecordingMeter:
    """Program_Builder ``RunMeter`` stand-in: records ``before_step`` / ``record`` calls."""

    def __init__(self) -> None:
        self.events: list[tuple[str, Decimal]] = []

    def before_step(self, run_id: Any, estimate_usd: Any) -> None:
        self.events.append(("before", Decimal(str(estimate_usd))))

    def record(self, run_id: Any, usd: Any) -> None:
        self.events.append(("record", Decimal(str(usd))))


@settings(max_examples=20, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(texts=lessons_texts, price=st.sampled_from(["0.30", "0.18", "1.00"]))
def test_metered_narration_is_estimated_and_recorded_per_lesson_once(texts, price):
    """**Validates: Requirements 3.25, 3.11** (Property 2)."""
    provider = _PricedStockProvider()
    provider.add_stock_voice("premade-1")
    with tempfile.TemporaryDirectory() as tmp:
        storage = LocalFileStorage(Path(tmp) / "storage")
        execute = scripted(storage, texts)
        ctx = make_ctx({}, execute, voice={"stock_voice": {"voice_id": "premade-1", "usd_per_1k_chars": price}})
        meter = RecordingMeter()
        ctx.meter = meter
        handler = VoiceHandler(lambda c: provider, storage_factory=lambda: storage)
        handler(ctx)

        rate = Decimal(str(ctx.config.voice.stock_voice.usd_per_1k_chars))
        narration = ctx.state["execute"]["narration"]
        expected: list[tuple[str, Decimal]] = []
        for lid in execute["scripts"]:
            doc = LessonScriptDocument.from_json(storage.read_bytes(execute["scripts"][lid]["json"]))
            chars = sum(len(s.narration or "") for s in doc.sections)
            expected.append(("before", Decimal(chars) / 1000 * rate))
            expected.append(("record", Decimal(narration["lessons"][lid]["characters"]) / 1000 * rate))
        assert narration["skipped"] is False and narration["cost_known"] is True
        assert meter.events == expected

        meter.events.clear()
        handler(ctx)  # unchanged inputs: every lesson reused, nothing metered again
        assert meter.events == []
