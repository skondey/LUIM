"""Property test: Explanation_Beat delimitation validation reports offenders (task 17.3).

A valid delimitation is built directly (sections of contiguous beats holding
1..k sentences each, ids ``"{section_id}.b{n}"``). One random mutation is then
applied and ``validate`` must report exactly the violations that mutation
causes, naming the mutated beats and sentences and nothing else.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from ddi_ai.visuals.beats import (
    Beat,
    BeatDelimitationError,
    Sentence,
    ensure_valid,
    validate,
)

Key = tuple[str, "str | None", "int | None"]  # (kind, beat_id, sentence)


@st.composite
def delimitations(draw: st.DrawFn, min_sections: int = 1) -> tuple[int, list[Sentence], list[Beat]]:
    """A valid delimitation: (max_per_beat, sentences, beats)."""
    k = draw(st.integers(min_value=1, max_value=5))
    n_sections = draw(st.integers(min_value=min_sections, max_value=4))
    sentences: list[Sentence] = []
    beats: list[Beat] = []
    for sec in range(1, n_sections + 1):
        section_id = f"shot_{sec:02d}"
        sizes = draw(st.lists(st.integers(min_value=1, max_value=k), min_size=1, max_size=4))
        for n, size in enumerate(sizes, start=1):
            group = [Sentence(len(sentences) + j, section_id, 0, f"Sentence {len(sentences) + j}.") for j in range(size)]
            sentences.extend(group)
            beats.append(
                Beat(
                    id=f"{section_id}.b{n}",
                    section_id=section_id,
                    sentences=tuple(s.index for s in group),
                    text=" ".join(s.text for s in group),
                )
            )
    return k, sentences, beats


MUTATIONS = ("drop_sentence", "duplicate_sentence", "empty_beat", "oversize_beat", "swap_beats", "reverse_beat", "duplicate_id")


@st.composite
def mutated_delimitations(draw: st.DrawFn) -> tuple[int, list[Sentence], list[Beat], Counter[Key], str]:
    """A valid delimitation with one mutation, plus the exact violations it must produce."""
    k, sentences, beats = draw(delimitations(min_sections=2))  # >= 2 beats
    section_of = {s.index: s.section_id for s in sentences}
    mutation = draw(st.sampled_from(MUTATIONS))
    beats = list(beats)
    expected: Counter[Key] = Counter()

    if mutation == "drop_sentence":
        pos = draw(st.integers(0, len(beats) - 1))
        beat = beats[pos]
        drop = draw(st.integers(0, len(beat.sentences) - 1))
        dropped = beat.sentences[drop]
        beats[pos] = replace(beat, sentences=beat.sentences[:drop] + beat.sentences[drop + 1 :])
        expected[("unassigned_sentence", None, dropped)] += 1
        if not beats[pos].sentences:
            expected[("empty_beat", beat.id, None)] += 1

    elif mutation == "duplicate_sentence":
        src = draw(st.integers(0, len(beats) - 1))
        dst = draw(st.integers(0, len(beats) - 1))
        dup = draw(st.sampled_from(beats[src].sentences))
        target = beats[dst]
        beats[dst] = replace(target, sentences=(*target.sentences, dup))
        expected[("duplicate_sentence", None, dup)] += 1
        if len(beats[dst].sentences) > k:
            expected[("oversize_beat", target.id, None)] += 1
        if section_of[dup] != target.section_id:
            expected[("crosses_section", target.id, None)] += 1

    elif mutation == "empty_beat":
        pos = draw(st.integers(0, len(beats) - 1))
        beat = beats[pos]
        beats[pos] = replace(beat, sentences=())
        expected[("empty_beat", beat.id, None)] += 1
        for index in beat.sentences:
            expected[("unassigned_sentence", None, index)] += 1

    elif mutation == "oversize_beat":
        # Merge the leading beats of one section into its first beat until it holds > k
        # sentences; the absorbed beats are removed, so only the merged beat is wrong.
        eligible = sorted(
            {b.section_id for b in beats if sum(len(o.sentences) for o in beats if o.section_id == b.section_id) > k}
        )
        assume(eligible)
        section_id = draw(st.sampled_from(eligible))
        first = next(i for i, b in enumerate(beats) if b.section_id == section_id)
        merged = list(beats[first].sentences)
        end = first + 1
        while len(merged) <= k:
            merged.extend(beats[end].sentences)
            end += 1
        beats[first] = replace(beats[first], sentences=tuple(merged))
        del beats[first + 1 : end]
        expected[("oversize_beat", beats[first].id, None)] += 1

    elif mutation == "swap_beats":
        i, j = sorted(draw(st.lists(st.integers(0, len(beats) - 1), min_size=2, max_size=2, unique=True)))
        beats[i], beats[j] = beats[j], beats[i]
        expected[("out_of_order", beats[i].id, None)] += 1
        expected[("out_of_order", beats[j].id, None)] += 1

    elif mutation == "reverse_beat":
        multi = [i for i, b in enumerate(beats) if len(b.sentences) >= 2]
        assume(multi)
        pos = draw(st.sampled_from(multi))
        beats[pos] = replace(beats[pos], sentences=tuple(reversed(beats[pos].sentences)))
        expected[("out_of_order", beats[pos].id, None)] += 1

    else:  # duplicate_id
        i, j = draw(st.lists(st.integers(0, len(beats) - 1), min_size=2, max_size=2, unique=True))
        beats[j] = replace(beats[j], id=beats[i].id)
        expected[("duplicate_id", beats[i].id, None)] += 1

    return k, sentences, beats, expected, mutation


def _keys(beats: list[Beat], sentences: list[Sentence], k: int) -> Counter[Key]:
    return Counter((v.kind, v.beat_id, v.sentence) for v in validate(beats, sentences, max_per_beat=k))


# Feature: paid-access-security-and-assistant, Property 12: Delimitation validation reports offenders
@settings(max_examples=100, deadline=None)
@given(delimitations())
def test_unmutated_delimitation_has_no_violations(case: tuple[int, list[Sentence], list[Beat]]) -> None:
    """**Validates: Requirements 29.12**"""
    k, sentences, beats = case
    assert validate(beats, sentences, max_per_beat=k) == []
    ensure_valid("s01e01", beats, sentences, max_per_beat=k)


# Feature: paid-access-security-and-assistant, Property 12: Delimitation validation reports offenders
@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.filter_too_much])
@given(mutated_delimitations())
def test_mutation_is_reported_naming_exactly_the_offenders(
    case: tuple[int, list[Sentence], list[Beat], Counter[Key], str],
) -> None:
    """**Validates: Requirements 29.12**"""
    k, sentences, beats, expected, mutation = case

    found = _keys(beats, sentences, k)
    assert found, mutation
    assert found == expected, mutation

    # The refusal names the lesson and every offender.
    with pytest.raises(BeatDelimitationError) as exc:
        ensure_valid("s01e01", beats, sentences, max_per_beat=k)
    message = str(exc.value)
    assert exc.value.lesson_id == "s01e01" and "s01e01" in message
    for kind, beat_id, sentence in expected:
        if beat_id is not None:
            assert repr(beat_id) in message, (kind, beat_id)
        if sentence is not None:
            assert f"sentence {sentence}" in message, (kind, sentence)
