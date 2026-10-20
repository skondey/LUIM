"""Explanation_Beat delimitation and validation (task 17.1; Req 29.1, 29.12, 32.9)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from ddi_ai.agents.scriptwriter import LessonScriptDocument, ScriptSection
from ddi_ai.visuals.beats import (
    Beat,
    BeatDelimitationError,
    delimit,
    ensure_valid,
    narrated_sentences,
    validate,
)


def make_document(*narrations: str) -> LessonScriptDocument:
    sections, t = [], 0.0
    for i, text in enumerate(narrations, start=1):
        sections.append(
            ScriptSection(
                id=f"shot_{i:02d}", section="concept", shot="slides", start_seconds=t, end_seconds=t + 5,
                narration=text, word_count=len(text.split()),
            )
        )
        t += 5
    return LessonScriptDocument(
        course_slug="docker", course_title="Docker", lesson_id="s01e01", lesson_title="Intro", lesson_type="concept",
        template="concept", domain="software", technical=True, physical_skill=False, words_per_minute=150,
        planned_seconds=int(t), estimated_seconds=t, sections=sections, lesson_fingerprint="fp-1",
    )


def sentences_text(n: int, prefix: str = "Idea") -> str:
    return " ".join(f"{prefix} {i} is explained here." for i in range(1, n + 1))


DOC = make_document(
    "Welcome to the lesson.",
    sentences_text(7),
    "Containers share the kernel. Images are layered.\n\nVolumes keep data. Networks connect containers!",
    "",
)


# ================================================================ delimit


def test_beats_partition_sentences_in_order_with_section_ids() -> None:
    sentences = narrated_sentences(DOC)
    beats = delimit(DOC, 3)

    flat = [i for b in beats for i in b.sentences]
    assert flat == [s.index for s in sentences]
    assert all(1 <= len(b.sentences) <= 3 for b in beats)
    assert len({b.id for b in beats}) == len(beats)
    assert [b.id for b in beats] == [
        "shot_01.b1",
        "shot_02.b1", "shot_02.b2", "shot_02.b3",
        "shot_03.b1", "shot_03.b2",
    ]
    assert validate(beats, sentences, max_per_beat=3) == []


def test_beats_never_cross_sections_or_paragraphs() -> None:
    sentences = {s.index: s for s in narrated_sentences(DOC)}
    for beat in delimit(DOC, 5):
        assert {sentences[i].section_id for i in beat.sentences} == {beat.section_id}
        assert len({sentences[i].paragraph for i in beat.sentences}) == 1
    third = [b for b in delimit(DOC, 5) if b.section_id == "shot_03"]
    assert [b.text for b in third] == [
        "Containers share the kernel. Images are layered.",
        "Volumes keep data. Networks connect containers!",
    ]


def test_group_sizes_are_balanced() -> None:
    beats = [b for b in delimit(DOC, 3) if b.section_id == "shot_02"]
    assert [len(b.sentences) for b in beats] == [3, 2, 2]


def test_narration_text_is_unchanged() -> None:
    for section in DOC.sections:
        joined = " ".join(b.text for b in delimit(DOC, 2) if b.section_id == section.id)
        assert joined == " ".join(section.narration.split())


def test_delimit_is_deterministic_and_accepts_json_form() -> None:
    assert delimit(DOC, 2) == delimit(DOC, 2)
    assert delimit(DOC.model_dump(mode="json"), 2) == delimit(DOC, 2)


def test_one_sentence_per_beat() -> None:
    beats = delimit(DOC, 1)
    assert len(beats) == len(narrated_sentences(DOC))
    assert all(len(b.sentences) == 1 for b in beats)


@pytest.mark.parametrize("bad", [0, 6, 2.5, "3", True, None])
def test_out_of_range_max_names_setting(bad: object) -> None:
    with pytest.raises(ValueError, match=r"visuals\.max_sentences_per_beat.*1 to 5"):
        delimit(DOC, bad)  # type: ignore[arg-type]


# ================================================================ validate


def _valid() -> tuple[list[Beat], list]:
    return delimit(DOC, 3), narrated_sentences(DOC)


def test_unassigned_sentence_is_reported() -> None:
    beats, sentences = _valid()
    beats[1] = replace(beats[1], sentences=beats[1].sentences[1:])
    violations = validate(beats, sentences, max_per_beat=3)
    assert [(v.kind, v.sentence) for v in violations] == [("unassigned_sentence", 1)]
    assert "Idea 1 is explained here." in violations[0].message


def test_duplicated_sentence_is_reported() -> None:
    beats, sentences = _valid()
    beats[2] = replace(beats[2], sentences=(*beats[2].sentences, beats[1].sentences[-1]))
    kinds = {(v.kind, v.sentence) for v in validate(beats, sentences, max_per_beat=3)}
    assert kinds == {("duplicate_sentence", beats[1].sentences[-1])}


def test_empty_and_oversize_beats_are_reported() -> None:
    beats, sentences = _valid()
    merged = beats[1].sentences + beats[2].sentences
    beats[1] = replace(beats[1], sentences=merged)
    beats[2] = replace(beats[2], sentences=())
    found = {(v.kind, v.beat_id) for v in validate(beats, sentences, max_per_beat=3)}
    assert found == {("oversize_beat", "shot_02.b1"), ("empty_beat", "shot_02.b2")}


def test_swapped_beats_are_named_exactly() -> None:
    beats, sentences = _valid()
    beats[1], beats[3] = beats[3], beats[1]
    found = [(v.kind, v.beat_id) for v in validate(beats, sentences, max_per_beat=3)]
    assert found == [("out_of_order", "shot_02.b3"), ("out_of_order", "shot_02.b1")]


def test_duplicate_id_and_section_crossing_are_reported() -> None:
    beats, sentences = _valid()
    beats[4] = replace(beats[4], id="shot_02.b1")
    beats[0] = replace(beats[0], sentences=(0, 1), section_id="shot_01")
    beats[1] = replace(beats[1], sentences=beats[1].sentences[1:])
    found = {(v.kind, v.beat_id) for v in validate(beats, sentences, max_per_beat=3)}
    assert found == {("duplicate_id", "shot_02.b1"), ("crosses_section", "shot_01.b1")}


def test_unknown_sentence_is_reported() -> None:
    beats, sentences = _valid()
    beats[-1] = replace(beats[-1], sentences=(*beats[-1].sentences, 999))
    found = {(v.kind, v.sentence) for v in validate(beats, sentences, max_per_beat=3)}
    assert found == {("unknown_sentence", 999)}


def test_ensure_valid_names_lesson_and_offenders() -> None:
    beats, sentences = _valid()
    ensure_valid("s01e01", beats, sentences, max_per_beat=3)
    beats[0] = replace(beats[0], sentences=())
    with pytest.raises(BeatDelimitationError) as exc:
        ensure_valid("s01e01", beats, sentences, max_per_beat=3)
    assert exc.value.lesson_id == "s01e01"
    assert "s01e01" in str(exc.value)
    assert "shot_01.b1" in str(exc.value)
    assert "sentence 0" in str(exc.value)
