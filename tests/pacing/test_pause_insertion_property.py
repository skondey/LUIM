"""Property 6: pause insertion (task 16.10; Req 2.2).

Offline: the deterministic FakeVoiceProvider (sine tone per sentence) driven
through ``narrate``; the assembled samples and NarrationTimeline are checked.
"""

from __future__ import annotations

import asyncio

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.config.schema import PACE_PROFILES, PacingSection
from ddi_ai.pacing.profile import PRESETS, resolve_pace
from ddi_ai.visuals.beats import narrated_sentences
from ddi_ai.voice_engine.narration import narrate, pause_samples
from ddi_ai.voice_engine.providers.base import StockVoice
from ddi_ai.voice_engine.providers.fake import FAKE_STOCK_VOICE_ID, FakeVoiceProvider

RATE = 16_000
TOLERANCE_S = 0.05  # Req 2.2: ±50 ms
VOICE = StockVoice(provider="fake", voice_id=FAKE_STOCK_VOICE_ID)

# ------------------------------------------------------------- strategies


def _maybe(lo: float, hi: float) -> st.SearchStrategy[float | None]:
    return st.none() | st.floats(min_value=lo, max_value=hi, allow_nan=False, allow_infinity=False)


@st.composite
def pacing_sections(draw) -> PacingSection:
    """Any profile plus optional in-range pause overrides (bounds from PacingOverrides)."""
    candidates = {
        "sentence_pause_s": draw(_maybe(0.0, 2.0)),
        "section_pause_s": draw(_maybe(0.0, 5.0)),
    }
    overrides = {k: v for k, v in candidates.items() if v is not None}
    return PacingSection(profile=draw(st.sampled_from(PACE_PROFILES)), overrides=overrides)


_word = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=2, max_size=8)
_sentence = st.lists(_word, min_size=1, max_size=4).map(lambda ws: " ".join(ws).capitalize() + ".")
_narration = st.lists(_sentence, min_size=0, max_size=3).map(" ".join)  # 0..n sentences


@st.composite
def scripts(draw) -> dict:
    narrations = draw(st.lists(_narration, min_size=1, max_size=4))
    return {"sections": [{"id": f"s{i}", "narration": n} for i, n in enumerate(narrations)]}


def _expected(section: PacingSection, key: str) -> float:
    value = getattr(section.overrides, key)
    return float(PRESETS[section.profile][key] if value is None else value)


# ------------------------------------------------------------------ test


# Feature: paid-access-security-and-assistant, Property 6: Pause insertion
@settings(max_examples=50, deadline=None)
@given(section=pacing_sections(), script=scripts())
def test_pauses_inserted_exactly_between_sentences(section, script):
    """**Validates: Requirements 2.2**"""
    pace = resolve_pace(section)
    sentence_pause, section_pause = _expected(section, "sentence_pause_s"), _expected(section, "section_pause_s")
    assert (pace.sentence_pause_s, pace.section_pause_s) == (sentence_pause, section_pause)

    provider = FakeVoiceProvider(tone=True, sample_rate=RATE)
    audio = asyncio.run(narrate(provider, VOICE, script, pace))
    tl, samples = audio.timeline, audio.samples
    expected_sentences = narrated_sentences(script)

    # One pause between each consecutive pair, none after the last sentence.
    assert len(tl.sentences) == len(expected_sentences)
    assert len(tl.pauses) == max(0, len(tl.sentences) - 1)
    expected_kinds = [
        "sentence" if a.section_id == b.section_id else "section"
        for a, b in zip(expected_sentences, expected_sentences[1:])
    ]
    assert [p.kind for p in tl.pauses] == expected_kinds

    rate = audio.sample_rate
    for pause, prev, nxt in zip(tl.pauses, tl.sentences, tl.sentences[1:]):
        configured = sentence_pause if pause.kind == "sentence" else section_pause
        assert pause.after_sentence == prev.index
        assert pause.samples == round(configured * rate) == pause_samples(configured, rate)
        assert abs(pause.seconds - configured) <= TOLERANCE_S
        # The pause fills exactly the gap between the two sentences, and it is silent.
        assert pause.start_sample == prev.end_sample
        assert nxt.start_sample == prev.end_sample + pause.samples
        assert not any(samples[prev.end_sample : nxt.start_sample])

    # Nothing before the first or after the last sentence; total = clips + pauses.
    clips = sum(s.end_sample - s.start_sample for s in tl.sentences)
    assert tl.total_samples == len(samples) == clips + sum(p.samples for p in tl.pauses)
    if tl.sentences:
        assert tl.sentences[0].start_sample == 0
        assert tl.sentences[-1].end_sample == tl.total_samples
    else:
        assert tl.total_samples == 0
