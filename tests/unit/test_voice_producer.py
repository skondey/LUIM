"""Voice Producer (task 13.1) and the EXECUTE narration handler (task 13.3). Offline, fake provider, no numpy needed."""

from __future__ import annotations

import io
import json
import uuid
import wave
from datetime import timedelta

import pytest

from ddi_ai.agents.scriptwriter import LessonScriptDocument, ScriptSection
from ddi_ai.agents.voice_producer import VoiceProducer, chunk_text, narration_keys, split_sentences
from ddi_ai.config.loader import load_config
from ddi_ai.models.run import GenerationRun
from ddi_ai.models.voice import VoiceProfile
from ddi_ai.orchestrator.agent import PhaseContext
from ddi_ai.orchestrator.phases import VoiceHandler, VoicePhaseError
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.voice_engine.errors import ConsentRequiredError
from ddi_ai.voice_engine.providers.fake import FakeVoiceProvider
from tests.unit.voice_helpers import make_consent

SLUG = "docker"
GAP_MS = 100


def make_document(lesson_id: str = "s01e01") -> LessonScriptDocument:
    long = " ".join(f"Sentence number {i} explains how zorbtool works." for i in range(1, 7))
    texts = ["Welcome to the lesson.", long, "That is the summary. See you next time!"]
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


async def make_profile(provider: FakeVoiceProvider, **consent_overrides) -> VoiceProfile:
    pid = uuid.uuid4()
    consent = make_consent(voice_profile_id=pid, **consent_overrides)
    voice_id = await provider.clone_voice([b"RIFF....WAVEfmt sample"], "Jane", make_consent())
    return VoiceProfile(
        id=pid, owner_id="user-1", name="Jane", provider="other", provider_voice_id=voice_id,
        status="active" if consent.is_valid() else "pending_verification", consent=consent,
    )


def wav_seconds(data: bytes) -> float:
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.getnframes() / w.getframerate()


# ------------------------------------------------------------------ chunking


def test_chunking_splits_at_sentence_boundaries():
    text = 'One two three. Four "five" six! Seven eight nine? Ten.'
    assert split_sentences(text) == ["One two three.", 'Four "five" six!', "Seven eight nine?", "Ten."]
    chunks = chunk_text(text, max_chars=32)
    assert chunks == ['One two three. Four "five" six!', "Seven eight nine? Ten."]
    assert " ".join(chunks) == text
    # A single sentence longer than the limit is still split, never over the limit.
    run_on = "word " * 100
    assert all(len(c) <= 40 for c in chunk_text(run_on, max_chars=40))
    assert " ".join(chunk_text(run_on, max_chars=40)).split() == run_on.split()


# ------------------------------------------------------------------ producer


async def test_produce_stitches_applies_pronunciation_and_writes_timing(tmp_path):
    storage = LocalFileStorage(tmp_path)
    storage.save(f"courses/{SLUG}/pronunciation.json", json.dumps({"entries": {"zorbtool": "zorb tool"}}).encode())
    provider = FakeVoiceProvider()
    profile = await make_profile(provider)
    producer = VoiceProducer(provider, storage, max_chunk_chars=120, concurrency=2, gap_ms=GAP_MS, crossfade=False)

    result = await producer.produce(make_document(), profile)

    synth = [c for c in provider.calls if c.method == "synthesize"]
    assert len(synth) == result.chunk_count >= 4  # long concept section was split
    assert all("zorb tool" in c.text or "zorbtool" not in c.text for c in synth)
    assert not any("zorbtool" in c.text for c in synth)
    assert all(c.options.use == "narration" and c.options.course == SLUG for c in synth)

    wav = storage.read_bytes(result.wav_key)
    chunk_seconds = sum(round(FakeVoiceProvider.duration_for(c.text) * 24_000) / 24_000 for c in synth)
    expected = chunk_seconds + (len(synth) - 1) * GAP_MS / 1000
    assert wav_seconds(wav) == pytest.approx(expected, abs=0.01)

    timing = json.loads(storage.read_bytes(result.timing_key))
    assert (result.wav_key, result.timing_key) == narration_keys(SLUG, "s01e01")
    sections = timing["sections"]
    assert [s["id"] for s in sections] == ["shot_01", "shot_02", "shot_03"]
    for a, b in zip(sections, sections[1:]):
        assert a["start_seconds"] < a["end_seconds"] <= b["start_seconds"] < b["end_seconds"]
    assert sections[0]["start_seconds"] == 0 and sections[-1]["end_seconds"] == pytest.approx(timing["duration_seconds"])
    assert timing["join"] == "gap" and timing["script_fingerprint"] == result.fingerprint


async def test_no_synthesis_without_valid_consent(tmp_path):
    provider = FakeVoiceProvider()
    profile = await make_profile(provider)
    revoked = make_consent(voice_profile_id=profile.id, revoked_at=make_consent().signed_at + timedelta(hours=1))
    producer = VoiceProducer(provider, LocalFileStorage(tmp_path), crossfade=False)
    with pytest.raises(ConsentRequiredError):
        await producer.produce(make_document(), profile, consent=revoked)
    with pytest.raises(ConsentRequiredError):
        await producer.produce(make_document(), profile.model_copy(update={"consent": None}))
    assert not [c for c in provider.calls if c.method == "synthesize"]


# ------------------------------------------------------------------ handler


def make_ctx(params: dict, execute: dict, **config_overrides) -> PhaseContext:
    config = load_config("test", env={}, overrides=config_overrides or None)
    run = GenerationRun(program_name="Docker", params=params, phase="execute")
    return PhaseContext(run=run, state={"execute": execute}, config=config)


def test_handler_skips_without_voice_profile_when_stock_disabled():
    execute = {"placeholder": False, "course_slug": SLUG, "scripts": {"s01e01": {"json": "x"}}}
    handler = VoiceHandler(lambda ctx: pytest.fail("provider must not be built"))
    no_stock = {"stock_voice": {"enabled": False}}
    ctx = make_ctx({"voice_profile_id": None}, execute, voice=no_stock)
    handler(ctx)
    assert ctx.state["execute"]["narration"]["skipped"] is True
    assert any(e.level == "WARNING" and "narration skipped" in e.message for e in ctx.run.logs)

    required = make_ctx({}, dict(execute), voice={**no_stock, "required": True})
    with pytest.raises(VoicePhaseError):
        handler(required)


def test_handler_narrates_then_reuses(tmp_path):
    import asyncio

    storage = LocalFileStorage(tmp_path)
    provider = FakeVoiceProvider()
    profile = asyncio.run(make_profile(provider))
    key = storage.save(f"courses/{SLUG}/scripts/s01e01.json", make_document().to_json().encode())
    execute = {"placeholder": False, "course_slug": SLUG, "scripts": {"s01e01": {"json": key}},
               "tasks": [], "completed_task_ids": []}

    async def loader(pid):
        return profile if pid == str(profile.id) else None

    handler = VoiceHandler(lambda ctx: provider, profile_loader=loader, storage_factory=lambda: storage)
    ctx = make_ctx({"voice_profile_id": str(profile.id)}, execute)
    handler(ctx)
    narration = ctx.state["execute"]["narration"]
    assert narration["skipped"] is False and narration["failed"] == {}
    assert storage.exists(narration["lessons"]["s01e01"]["wav"])
    assert "S01.L01.narration" in ctx.state["execute"]["completed_task_ids"]
    calls = len(provider.calls)

    handler(ctx)  # same script, voice and dictionary -> reused, nothing synthesized
    assert ctx.state["execute"]["narration"]["reused"] == ["s01e01"]
    assert len(provider.calls) == calls


# ------------------------------------------------------------------ stock voice


def _scripted(storage: LocalFileStorage) -> dict:
    key = storage.save(f"courses/{SLUG}/scripts/s01e01.json", make_document().to_json().encode())
    return {"placeholder": False, "course_slug": SLUG, "scripts": {"s01e01": {"json": key}},
            "tasks": [], "completed_task_ids": []}


def test_handler_narrates_with_stock_voice_without_profile(tmp_path):
    from ddi_ai.agents.qa_critic import check_voice_fidelity
    from ddi_ai.publisher.packager import narrator_block
    from ddi_ai.voice_engine.providers.fake import FAKE_STOCK_VOICE_ID

    storage = LocalFileStorage(tmp_path)
    provider = FakeVoiceProvider()

    async def loader(pid):
        pytest.fail("no profile may be loaded for stock narration")

    handler = VoiceHandler(lambda ctx: provider, profile_loader=loader, storage_factory=lambda: storage)
    ctx = make_ctx({}, _scripted(storage))
    handler(ctx)

    narration = ctx.state["execute"]["narration"]
    assert narration["skipped"] is False and narration["failed"] == {}
    assert narration["voice"]["kind"] == "stock" and narration["voice"]["synthetic"] is True
    assert narration["voice_profile_id"] is None
    wav_key, timing_key = narration_keys(SLUG, "s01e01")
    assert narration["lessons"]["s01e01"]["wav"] == wav_key
    assert wav_key.startswith(f"courses/{SLUG}/narration/") and storage.exists(wav_key)
    timing = json.loads(storage.read_bytes(timing_key))
    assert timing["voice"]["kind"] == "stock" and timing["voice_profile_id"] is None
    synth = [c for c in provider.calls if c.method == "synthesize"]
    assert synth and all(c.voice_id == FAKE_STOCK_VOICE_ID for c in synth)
    assert any(e.level == "INFO" and "narrating with stock voice" in e.message for e in ctx.run.logs)
    assert narration["cost_known"] is True  # offline fake provider: genuinely free

    # QA: no reference sample to compare a stock voice against -> the gate passes.
    gate, items = check_voice_fidelity(storage, SLUG)
    assert gate.passed and not items
    # Package credits / AI disclosure.
    narrator = narrator_block(storage, f"courses/{SLUG}")
    assert narrator == {"kind": "stock", "provider": "fake", "voice_id": FAKE_STOCK_VOICE_ID,
                        "label": "Fake stock voice (offline)", "synthetic": True}


def test_profile_with_failed_consent_stops_the_run_not_replaced_by_stock(tmp_path):
    """Bugfix 2.21 (was: skipped with a warning, then silent videos): an unusable named voice fails EXECUTE."""
    import asyncio

    from ddi_ai.models.base import utc_now

    storage = LocalFileStorage(tmp_path)
    provider = FakeVoiceProvider()
    profile = asyncio.run(make_profile(provider, revoked_at=utc_now() - timedelta(hours=1)))

    async def loader(pid):
        return profile

    handler = VoiceHandler(lambda ctx: provider, profile_loader=loader, storage_factory=lambda: storage)
    ctx = make_ctx({"voice_profile_id": str(profile.id)}, _scripted(storage))
    with pytest.raises(VoicePhaseError) as refused:
        handler(ctx)

    reason = str(refused.value)
    assert "revoked" in reason and str(profile.id) in reason
    # The message tells the user how to fix it.
    assert f"verify the voice at /profiles/{profile.id}/verify" in reason
    assert "--voice-profile stock" in reason
    # Never replaced by the stock voice, nothing synthesised or written, no "skipped" state.
    narration = ctx.state["execute"].get("narration") or {}
    assert narration.get("skipped") is not True and not narration.get("lessons")
    assert (narration.get("voice") or {}).get("kind") != "stock"
    assert not [c for c in provider.calls if c.method in ("synthesize", "voice_category")]
    assert not storage.exists(narration_keys(SLUG, "s01e01")[0])
    assert any(e.level == "ERROR" and "narration refused" in e.message for e in ctx.run.logs)


def test_fingerprint_changes_with_stock_voice_id(tmp_path):
    from ddi_ai.voice_engine.providers.base import StockVoice

    producer = VoiceProducer(FakeVoiceProvider(), LocalFileStorage(tmp_path))
    doc = make_document()
    a = producer.fingerprint(doc, StockVoice(provider="fake", voice_id="voice-a"))
    b = producer.fingerprint(doc, StockVoice(provider="fake", voice_id="voice-b"))
    assert a != b
    assert a == producer.fingerprint(doc, StockVoice(provider="fake", voice_id="voice-a", label="renamed"))


async def test_cloned_voice_id_is_refused_as_stock_voice(tmp_path):
    from ddi_ai.voice_engine.providers.base import StockVoice

    provider = FakeVoiceProvider()
    cloned = await provider.clone_voice([b"RIFF....WAVEfmt sample"], "Jane", make_consent())
    producer = VoiceProducer(provider, LocalFileStorage(tmp_path), crossfade=False)
    with pytest.raises(ConsentRequiredError):
        await producer.produce(make_document(), StockVoice(provider="fake", voice_id=cloned))
    assert not [c for c in provider.calls if c.method == "synthesize"]


def test_missing_elevenlabs_key_skips_stock_narration_with_clear_message():
    from ddi_ai.orchestrator.phases import config_stock_voice_provider_factory

    execute = {"placeholder": False, "course_slug": SLUG, "scripts": {"s01e01": {"json": "x"}}}
    voice = {"engine_provider": "elevenlabs", "stock_voice": {"voice_id": "premade123"}}
    ctx = make_ctx({}, execute, voice=voice)  # env={}: no ELEVENLABS_API_KEY
    handler = VoiceHandler(lambda c: pytest.fail("profile provider must not be built"),
                           stock_provider_factory=config_stock_voice_provider_factory(ctx.config))
    handler(ctx)
    narration = ctx.state["execute"]["narration"]
    assert narration["skipped"] is True and "ELEVENLABS_API_KEY" in narration["reason"]

    required = make_ctx({}, dict(execute), voice={**voice, "required": True})
    with pytest.raises(VoicePhaseError, match="ELEVENLABS_API_KEY"):
        VoiceHandler(lambda c: None, stock_provider_factory=config_stock_voice_provider_factory(required.config))(
            required
        )


class _ElevenLabsNamedFake(FakeVoiceProvider):
    """The offline renderer under the elevenlabs name, to exercise per-character pricing."""

    name = "elevenlabs"


def test_elevenlabs_credit_cap_stops_before_synthesis_and_reports_usage(tmp_path):
    """Bugfix 2.19: past ``voice.elevenlabs.credit_cap`` nothing is sent; usage is recorded."""
    storage = LocalFileStorage(tmp_path)
    provider = _ElevenLabsNamedFake()
    provider.add_stock_voice("premade-1")
    handler = VoiceHandler(lambda ctx: provider, storage_factory=lambda: storage)
    voice = {"stock_voice": {"voice_id": "premade-1"}, "elevenlabs": {"credit_cap": 10}}
    ctx = make_ctx({}, _scripted(storage), voice=voice)
    with pytest.raises(VoicePhaseError):
        handler(ctx)

    narration = ctx.state["execute"]["narration"]
    assert narration["failed"]["s01e01"].startswith("ElevenLabsCreditCapExceeded")
    assert "credit cap" in narration["failed"]["s01e01"]
    assert narration["elevenlabs_credits"] == {"used": 0, "cap": 10}
    assert not [c for c in provider.calls if c.method == "synthesize"]
    assert not storage.exists(narration_keys(SLUG, "s01e01")[0])

    approved = make_ctx({}, _scripted(storage), voice={**voice, "elevenlabs": {"credit_cap": 100_000}})
    handler(approved)
    done = approved.state["execute"]["narration"]
    assert done["failed"] == {} and done["characters"] > 0
    assert done["elevenlabs_credits"] == {"used": done["characters"], "cap": 100_000}


@pytest.mark.parametrize("price", ["0.30", None])
def test_stock_narration_cost_counts_against_the_run(tmp_path, price):
    from decimal import Decimal

    storage = LocalFileStorage(tmp_path)
    provider = _ElevenLabsNamedFake()
    provider.add_stock_voice("premade-1")
    handler = VoiceHandler(lambda ctx: provider, storage_factory=lambda: storage)
    ctx = make_ctx({}, _scripted(storage),
                   voice={"stock_voice": {"voice_id": "premade-1", "usd_per_1k_chars": price}})
    handler(ctx)

    narration = ctx.state["execute"]["narration"]
    assert narration["skipped"] is False and narration["characters"] > 0
    if price is None:
        assert narration["cost_known"] is False and Decimal(narration["cost_usd"]) == 0
        assert any(e.level == "WARNING" and "no TTS price configured" in e.message for e in ctx.run.logs)
    else:
        expected = (Decimal(narration["characters"]) / 1000 * Decimal(price)).quantize(Decimal("0.0001"))
        assert narration["cost_known"] is True and Decimal(narration["cost_usd"]) == expected
        assert ctx.run.cost_usd == expected


# ------------------------------------------------------------------ console visibility


def test_warning_run_log_entries_reach_python_logging(caplog):
    import logging

    run = GenerationRun(program_name="Docker", phase="execute")
    with caplog.at_level(logging.INFO, logger="ddi_ai.orchestrator"):
        run.log("stage videos skipped: ffmpeg unavailable", level="WARNING")
        run.log("narration s01e01 failed: boom", level="ERROR")
        run.log("routine progress")
        run.log("already logged by the caller", level="WARNING", echo=False)
    echoed = [(r.levelno, r.getMessage()) for r in caplog.records if r.name == "ddi_ai.orchestrator"]
    assert echoed == [
        (logging.WARNING, "[execute] stage videos skipped: ffmpeg unavailable"),
        (logging.ERROR, "[execute] narration s01e01 failed: boom"),
    ]
    assert len(run.logs) == 4  # everything still lands in the run log
