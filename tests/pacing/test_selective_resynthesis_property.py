"""Property test: selective re-synthesis after a Pace_Profile change (task 16.12).

Feature: paid-access-security-and-assistant, Property 5: Selective re-synthesis

For any set of narrated sections with stored pacing fingerprints and any new
pace, the sections re-synthesised are exactly those whose pacing-input
fingerprint for their engine differs (or that have none stored); the rest are
reused. The ElevenLabs credit-cap check refuses before anything is synthesised
when the estimate would exceed the cap, and never refuses when no paid section
is selected.

**Validates: Requirements 1.7**
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.cache.reuse import (
    CreditCapExceeded,
    NarratedSection,
    narrated_sections,
    pace_fingerprint,
    plan_resynthesis,
    select_resynthesis,
)
from ddi_ai.config.schema import PacingSection
from ddi_ai.pacing.profile import ResolvedPace, resolve_pace

BASE = resolve_pace(PacingSection(profile="slow"))
# Engine spellings as they may appear in timing files (case / whitespace vary).
ENGINES = ["elevenlabs", "ElevenLabs", " elevenlabs ", "piper", "Piper", "xtts", "fake", ""]


# Small value pools inside the valid ranges, so old/new often share a value and
# often differ, exercising both the "changed" and "unchanged" branches.
@st.composite
def paces(draw) -> ResolvedPace:
    return replace(
        BASE,
        name=draw(st.sampled_from(["slow", "standard"])),
        speaking_rate_wpm=draw(st.sampled_from([90, 130, 150, 180])),
        elevenlabs_speed=draw(st.sampled_from([0.7, 0.9, 1.0, 1.2])),
        elevenlabs_stability=draw(st.sampled_from([0.0, 0.5, 0.6, 1.0])),
        piper_length_scale=draw(st.sampled_from([0.5, 1.0, 1.15, 2.0])),
        piper_sentence_silence=draw(st.sampled_from([0.0, 0.2, 3.0])),
        # Not pacing inputs of narration: must never cause re-synthesis.
        sentence_pause_s=draw(st.sampled_from([0.0, 0.25, 0.4, 2.0])),
        section_pause_s=draw(st.sampled_from([0.0, 0.8, 1.2, 5.0])),
        min_slide_dwell_s=draw(st.sampled_from([1.0, 3.0, 4.0, 15.0])),
    )


def relevant_inputs(pace: ResolvedPace, engine: str) -> tuple:
    """Independent oracle of the values narration with ``engine`` depends on."""
    key = engine.strip().lower()
    if key == "elevenlabs":
        return (pace.speaking_rate_wpm, pace.elevenlabs_speed, pace.elevenlabs_stability)
    if key == "piper":
        return (pace.speaking_rate_wpm, pace.piper_length_scale, pace.piper_sentence_silence)
    return (pace.speaking_rate_wpm,)


# (engine, has stored fingerprint, characters)
section_specs = st.lists(
    st.tuples(st.sampled_from(ENGINES), st.booleans().map(lambda b: b or None), st.integers(0, 20_000)),
    min_size=0,
    max_size=12,
)


def build_sections(specs, old: ResolvedPace) -> list[NarratedSection]:
    return [
        NarratedSection(f"s{i}", engine, pace_fingerprint(old, engine) if stored else None, chars)
        for i, (engine, stored, chars) in enumerate(specs)
    ]


def expected_selection(specs, old: ResolvedPace, new: ResolvedPace) -> list[str]:
    return [
        f"s{i}"
        for i, (engine, stored, _) in enumerate(specs)
        if not stored or relevant_inputs(old, engine) != relevant_inputs(new, engine)
    ]


@settings(max_examples=100, deadline=None)
@given(old=paces(), new=paces(), specs=section_specs)
def test_selects_exactly_the_sections_whose_engine_pacing_inputs_changed(old, new, specs):
    sections = build_sections(specs, old)
    expected = expected_selection(specs, old, new)

    assert select_resynthesis(sections, new) == expected
    # Same pace again: only sections without a stored fingerprint are redone.
    assert select_resynthesis(sections, old) == [f"s{i}" for i, (_, stored, _) in enumerate(specs) if not stored]

    plan = plan_resynthesis(sections, new)  # no cap: never refuses
    assert plan.resynthesize == tuple(expected)
    assert set(plan.reuse) == {s.section_id for s in sections} - set(expected)
    assert set(plan.resynthesize).isdisjoint(plan.reuse)

    # The same holds when read back from a saved timing file (one engine per lesson).
    if specs:
        engine = specs[0][0]
        timing = {
            "provider": engine,
            "sections": [
                {"id": s.section_id, **({"pace_fingerprint": s.pace_fingerprint} if s.pace_fingerprint else {})}
                for s in build_sections([(engine, stored, c) for _, stored, c in specs], old)
            ],
            "pace_fingerprint": None,
        }
        assert select_resynthesis(narrated_sections(timing), new) == expected_selection(
            [(engine, stored, c) for _, stored, c in specs], old, new
        )


@settings(max_examples=100, deadline=None)
@given(
    old=paces(),
    new=paces(),
    specs=section_specs,
    price=st.sampled_from(["0.00", "0.18", "0.30", "1.00"]),
    spent=st.decimals(min_value=0, max_value=20, places=2),
    cap=st.decimals(min_value=0, max_value=20, places=2),
)
def test_credit_cap_is_checked_before_resynthesis(old, new, specs, price, spent, cap):
    sections = build_sections(specs, old)
    selected = set(expected_selection(specs, old, new))
    paid = sum(
        chars
        for i, (engine, _, chars) in enumerate(specs)
        if f"s{i}" in selected and engine.strip().lower() == "elevenlabs"
    )
    estimate = Decimal(paid) / 1000 * Decimal(price)

    if estimate > 0 and spent + estimate > cap:
        with pytest.raises(CreditCapExceeded) as err:
            plan_resynthesis(sections, new, usd_per_1k_chars=price, spent_usd=spent, cap_usd=cap)
        assert err.value.characters == paid
        assert err.value.estimated_usd == estimate
        assert err.value.cap_usd == cap
    else:
        plan = plan_resynthesis(sections, new, usd_per_1k_chars=price, spent_usd=spent, cap_usd=cap)
        assert plan.paid_characters == paid and plan.estimated_usd == estimate
        assert plan.resynthesize == tuple(f"s{i}" for i in range(len(specs)) if f"s{i}" in selected)

    if paid == 0:
        # Nothing paid selected: never refused, even when already past the cap.
        plan = plan_resynthesis(sections, new, usd_per_1k_chars=price, spent_usd=cap + 100, cap_usd=cap)
        assert plan.paid_characters == 0
