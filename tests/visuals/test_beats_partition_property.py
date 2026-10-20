"""Property 11: Beat delimitation partitions narration (task 17.2).

Generates lessons of arbitrary sections, each holding zero or more paragraphs of
generated sentences (with varied terminators and whitespace), and any max
sentences per beat ``k`` in 1..5. Checks that ``delimit`` partitions the
narrated sentences in narration order into beats of 1..k sentences that never
cross a section, carry lesson-unique ``"{section_id}.b{n}"`` ids, and leave the
narration text unchanged.
"""

from __future__ import annotations

from collections import Counter

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.agents.scriptwriter import LessonScriptDocument, ScriptSection
from ddi_ai.visuals.beats import delimit, narrated_sentences, validate

# --- strategies ---------------------------------------------------------------------------

_WORD = st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCXYZ0123456789", min_size=1, max_size=8)
_TERMINATOR = st.sampled_from([".", "!", "?", "...", "?!", ".)", '."', "\u2026"])
_GAP = st.sampled_from([" ", "  ", "\n", "\t", " \n "])  # whitespace inside a paragraph


@st.composite
def _paragraph(draw: st.DrawFn) -> list[str]:
    """A paragraph as its expected sentences; the last may lack a terminator."""
    n = draw(st.integers(min_value=1, max_value=8))
    sentences = []
    for i in range(n):
        words = " ".join(draw(st.lists(_WORD, min_size=1, max_size=6)))
        last = i == n - 1
        terminator = draw(st.one_of(st.just(""), _TERMINATOR) if last else _TERMINATOR)
        sentences.append(words + terminator)
    return sentences


@st.composite
def _section(draw: st.DrawFn) -> tuple[str, list[list[str]]]:
    """``(narration, paragraphs)`` where each paragraph lists its expected sentences."""
    paragraphs = draw(st.lists(_paragraph(), min_size=0, max_size=3))
    texts = []
    for sentences in paragraphs:
        text = sentences[0]
        for s in sentences[1:]:
            text += draw(_GAP) + s
        texts.append(text)
    breaks = [draw(st.sampled_from(["\n\n", "\n \n", "\n\n\n"])) for _ in texts[1:]]
    narration = texts[0] if texts else ""
    for brk, text in zip(breaks, texts[1:]):
        narration += brk + text
    return narration, paragraphs


_SECTIONS = st.lists(_section(), min_size=1, max_size=6).filter(
    lambda secs: any(paragraphs for _, paragraphs in secs)  # non-empty narration overall
)


def _document(narrations: list[str]) -> LessonScriptDocument:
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


# --- property -----------------------------------------------------------------------------


# Feature: paid-access-security-and-assistant, Property 11: Beat delimitation partitions narration
@settings(max_examples=200, deadline=None)
@given(sections=_SECTIONS, k=st.integers(min_value=1, max_value=5))
def test_beat_delimitation_partitions_narration(sections: list[tuple[str, list[list[str]]]], k: int) -> None:
    """**Validates: Requirements 29.1, 32.9**"""
    doc = _document([narration for narration, _ in sections])
    expected = [
        (f"shot_{i:02d}", sentence)
        for i, (_, paragraphs) in enumerate(sections, start=1)
        for sentences in paragraphs
        for sentence in sentences
    ]

    sentences = narrated_sentences(doc)
    assert [(s.section_id, s.text) for s in sentences] == expected
    by_index = {s.index: s for s in sentences}

    beats = delimit(doc, k)

    # Partition in narration order: concatenated beat sentences are exactly 0..n-1.
    assert [i for b in beats for i in b.sentences] == list(range(len(expected)))

    # 1..k sentences per beat, never crossing a section, text is the sentences joined.
    for beat in beats:
        assert 1 <= len(beat.sentences) <= k
        assert {by_index[i].section_id for i in beat.sentences} == {beat.section_id}
        assert beat.text == " ".join(by_index[i].text for i in beat.sentences)

    # Lesson-unique ids of the form "{section_id}.b{n}", n counting from 1 per section.
    assert len({b.id for b in beats}) == len(beats)
    seen: Counter[str] = Counter()
    for beat in beats:
        seen[beat.section_id] += 1
        assert beat.id == f"{beat.section_id}.b{seen[beat.section_id]}"

    # Narration text unchanged (modulo whitespace normalisation) per section.
    for section in doc.sections:
        joined = " ".join(b.text for b in beats if b.section_id == section.id)
        assert joined == " ".join(section.narration.split())

    # Deterministic, and the validator accepts the result.
    assert delimit(doc, k) == beats
    assert validate(beats, sentences, max_per_beat=k) == []
