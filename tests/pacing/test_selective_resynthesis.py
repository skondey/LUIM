"""Selective re-synthesis after a Pace_Profile change (task 16.11, Req 1.7).

Only narration whose pacing inputs for its engine changed is re-synthesised;
the ElevenLabs credit cap is checked before anything is synthesised.
"""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal

import pytest

from ddi_ai.agents.scriptwriter import LessonScriptDocument, ScriptSection
from ddi_ai.agents.voice_producer import VoiceProducer, narration_is_current, narration_keys
from ddi_ai.cache.reuse import (
    CreditCapExceeded,
    NarratedSection,
    check_credit_cap,
    narrated_sections,
    pace_fingerprint,
    paced_narration_fingerprint,
    plan_resynthesis,
    select_resynthesis,
)
from ddi_ai.config.schema import PacingSection
from ddi_ai.pacing.profile import resolve_pace
from ddi_ai.storage.files import LocalFileStorage
from ddi_ai.voice_engine.providers.base import StockVoice
from ddi_ai.voice_engine.providers.fake import FAKE_STOCK_VOICE_ID, FakeVoiceProvider

SLUG = "docker"
SLOW = resolve_pace(PacingSection(profile="slow"))
STANDARD = resolve_pace(PacingSection(profile="standard"))


def section(sid: str, engine: str, pace, characters: int = 0) -> NarratedSection:
    return NarratedSection(sid, engine, pace_fingerprint(pace, engine), characters)


# ------------------------------------------------------------ fingerprints


def test_pace_fingerprint_covers_only_the_engine_inputs():
    faster_eleven = replace(SLOW, elevenlabs_speed=1.1)
    assert pace_fingerprint(faster_eleven, "elevenlabs") != pace_fingerprint(SLOW, "elevenlabs")
    # Piper and other engines do not read ElevenLabs values.
    assert pace_fingerprint(faster_eleven, "piper") == pace_fingerprint(SLOW, "piper")
    assert pace_fingerprint(faster_eleven, "xtts") == pace_fingerprint(SLOW, "xtts")
    # Non-input values (dwell, pauses) and the profile name do not matter.
    assert pace_fingerprint(replace(SLOW, min_slide_dwell_s=9.0, name="standard"), "piper") == pace_fingerprint(
        SLOW, "piper"
    )
    # The target rate matters for every engine.
    assert pace_fingerprint(replace(SLOW, speaking_rate_wpm=140), "xtts") != pace_fingerprint(SLOW, "xtts")
    assert pace_fingerprint(None, "elevenlabs") is None


def test_paced_narration_fingerprint_extends_the_base_and_is_stable():
    base = "abc123"
    assert paced_narration_fingerprint(base, None, "elevenlabs") == base  # legacy callers unchanged
    paced = paced_narration_fingerprint(base, SLOW, "elevenlabs")
    assert paced != base and len(paced) == 64
    assert paced == paced_narration_fingerprint(base, resolve_pace(PacingSection(profile="slow")), "ElevenLabs")
    assert paced != paced_narration_fingerprint(base, STANDARD, "elevenlabs")
    assert paced != paced_narration_fingerprint("other", SLOW, "elevenlabs")


# ------------------------------------------------------------ section selection


def test_select_only_sections_whose_pacing_inputs_changed():
    # slow -> standard keeps Piper's sentence_silence but changes the rate, so every
    # Piper section changes; a change of only the ElevenLabs speed leaves Piper alone.
    only_speed = replace(SLOW, elevenlabs_speed=1.05)
    sections = [section("s1", "elevenlabs", SLOW), section("s2", "piper", SLOW), section("s3", "elevenlabs", SLOW)]
    assert select_resynthesis(sections, SLOW) == []
    assert select_resynthesis(sections, only_speed) == ["s1", "s3"]
    assert select_resynthesis(sections, STANDARD) == ["s1", "s2", "s3"]


def test_sections_without_a_stored_pace_are_treated_as_changed():
    sections = [NarratedSection("old", "piper", None), section("new", "piper", SLOW)]
    assert select_resynthesis(sections, SLOW) == ["old"]


def test_narrated_sections_read_timing_files_old_and_new():
    legacy = {
        "provider": "elevenlabs",
        "sections": [{"id": "a"}, {"id": "b"}],
        "chunks": [
            {"section_id": "a", "characters": 100},
            {"section_id": "a", "characters": 50},
            {"section_id": "b", "characters": 20},
        ],
    }
    parsed = narrated_sections(legacy)
    assert [(s.section_id, s.engine, s.pace_fingerprint, s.characters) for s in parsed] == [
        ("a", "elevenlabs", None, 150),
        ("b", "elevenlabs", None, 20),
    ]
    fp = pace_fingerprint(SLOW, "elevenlabs")
    current = {**legacy, "pace_fingerprint": fp, "sections": [{"id": "a", "pace_fingerprint": fp}, {"id": "b"}]}
    assert select_resynthesis(narrated_sections(current), SLOW) == []


# ------------------------------------------------------------ credit cap


def test_plan_estimates_paid_characters_and_reuses_the_rest():
    sections = [
        section("e1", "elevenlabs", SLOW, characters=2000),
        section("p1", "piper", SLOW, characters=5000),
        section("e2", "elevenlabs", STANDARD, characters=1000),
    ]
    plan = plan_resynthesis(sections, STANDARD, usd_per_1k_chars="0.30", spent_usd="1", cap_usd="5")
    assert plan.resynthesize == ("e1", "p1") and plan.reuse == ("e2",)
    assert plan.paid_characters == 2000  # Piper is not billed per character
    assert plan.estimated_usd == Decimal("0.60")


def test_credit_cap_is_checked_before_any_resynthesis():
    sections = [section("e1", "elevenlabs", SLOW, characters=10_000)]
    with pytest.raises(CreditCapExceeded) as err:
        plan_resynthesis(sections, STANDARD, usd_per_1k_chars="0.30", spent_usd="1", cap_usd="3")
    assert err.value.estimated_usd == Decimal("3.00") and err.value.cap_usd == Decimal("3")
    assert err.value.characters == 10_000 and "approval" in str(err.value).lower()
    # Nothing to redo -> nothing to spend -> no refusal, even at the cap.
    plan = plan_resynthesis(sections, SLOW, usd_per_1k_chars="0.30", spent_usd="3", cap_usd="3")
    assert plan.resynthesize == () and plan.estimated_usd == 0
    # No cap configured: no check.
    assert plan_resynthesis(sections, STANDARD, usd_per_1k_chars="0.30", cap_usd=None).paid_characters == 10_000


def test_check_credit_cap_boundary():
    check_credit_cap("2", "1", "3")  # exactly at the cap is allowed
    with pytest.raises(CreditCapExceeded):
        check_credit_cap("2.01", "1", "3")


# ------------------------------------------------------------ voice producer


def make_document() -> LessonScriptDocument:
    texts = ["Welcome to the lesson.", "Containers share the host kernel. Images are layered."]
    sections = [
        ScriptSection(
            id=f"shot_{i:02d}", section=name, shot="slides", start_seconds=5.0 * (i - 1), end_seconds=5.0 * i,
            narration=text, word_count=len(text.split()),
        )
        for i, (name, text) in enumerate(zip(("title_card", "concept"), texts), start=1)
    ]
    return LessonScriptDocument(
        course_slug=SLUG, course_title="Docker", lesson_id="s01e01", lesson_title="Intro", lesson_type="concept",
        template="concept", domain="software", technical=True, physical_skill=False, words_per_minute=150,
        planned_seconds=10, estimated_seconds=10, sections=sections, lesson_fingerprint="fp-1",
    )


async def test_producer_fingerprint_includes_engine_pacing_inputs(tmp_path):
    storage = LocalFileStorage(tmp_path)
    voice = StockVoice(provider="fake", voice_id=FAKE_STOCK_VOICE_ID)
    doc = make_document()
    producer = VoiceProducer(FakeVoiceProvider(), storage, crossfade=False, pace=SLOW)

    result = await producer.produce(doc, voice)

    timing = json.loads(storage.read_bytes(narration_keys(SLUG, doc.lesson_id)[1]))
    fp = pace_fingerprint(SLOW, "fake")
    assert timing["script_fingerprint"] == result.fingerprint == producer.fingerprint(doc, voice)
    assert timing["pace_fingerprint"] == fp and timing["pace"] == SLOW.fingerprint("fake")
    assert all(s["pace_fingerprint"] == fp for s in timing["sections"])
    assert narration_is_current(storage, SLUG, doc.lesson_id, producer.fingerprint(doc, voice))

    # ElevenLabs-only values are not pacing inputs of this engine: narration is reused.
    speed_only = VoiceProducer(FakeVoiceProvider(), storage, crossfade=False, pace=replace(SLOW, elevenlabs_speed=1.1))
    assert narration_is_current(storage, SLUG, doc.lesson_id, speed_only.fingerprint(doc, voice))
    # A new target rate is: narration must be re-synthesised.
    standard = VoiceProducer(FakeVoiceProvider(), storage, crossfade=False, pace=STANDARD)
    assert not narration_is_current(storage, SLUG, doc.lesson_id, standard.fingerprint(doc, voice))
    assert select_resynthesis(narrated_sections(timing), STANDARD) == ["shot_01", "shot_02"]
    assert select_resynthesis(narrated_sections(timing), replace(SLOW, elevenlabs_speed=1.1)) == []


async def test_narration_made_without_pace_is_treated_as_changed(tmp_path):
    storage = LocalFileStorage(tmp_path)
    voice = StockVoice(provider="fake", voice_id=FAKE_STOCK_VOICE_ID)
    doc = make_document()
    legacy = VoiceProducer(FakeVoiceProvider(), storage, crossfade=False)  # no pace: pre-pacing fingerprint
    await legacy.produce(doc, voice)

    timing = json.loads(storage.read_bytes(narration_keys(SLUG, doc.lesson_id)[1]))
    assert timing["pace_fingerprint"] is None
    assert narration_is_current(storage, SLUG, doc.lesson_id, legacy.fingerprint(doc, voice))
    paced = VoiceProducer(FakeVoiceProvider(), storage, crossfade=False, pace=SLOW)
    assert not narration_is_current(storage, SLUG, doc.lesson_id, paced.fingerprint(doc, voice))
    assert select_resynthesis(narrated_sections(timing), SLOW) == ["shot_01", "shot_02"]
