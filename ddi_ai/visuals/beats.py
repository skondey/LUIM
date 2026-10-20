"""Explanation_Beat delimitation and validation (task 17.1; Req 29.1, 29.12, 32.9).

An Explanation_Beat is a contiguous span of 1..``max_per_beat`` narrated
sentences that explains one idea. Beats never cross a script section; their ids
are ``"{section_id}.b{n}"`` (``n`` counts from 1 inside each section), so they
are unique within a lesson as long as section ids are.

* :func:`narrated_sentences` splits every section's narration into sentences
  with the same splitter the captions use (:func:`ddi_ai.video_pipeline.captions.split_sentences`),
  numbering them in narration order across the lesson.
* :func:`delimit` (existing scripts, Req 32.9) is deterministic: inside each
  paragraph of a section it cuts the sentences into ``ceil(n / max_per_beat)``
  beats of near-equal size (larger beats first). Narration text is never
  changed; a beat's ``text`` is its sentences joined by single spaces.
* :func:`validate` (Req 29.12) returns *every* violation of Req 29.1: a
  sentence in no beat or in more than one, an empty or oversize beat, beats out
  of narration order, a duplicate beat id, plus a beat crossing a section or
  naming an unknown sentence. :func:`ensure_valid` raises
  :class:`BeatDelimitationError` naming the lesson and each offender so the
  caller can refuse Visual planning and rendering.

The script is duck-typed (``.sections`` with ``.id`` and ``.narration``, or the
same keys in a mapping), so :class:`ddi_ai.agents.scriptwriter.LessonScriptDocument`
and its JSON form both work without this module importing the scriptwriter.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from ddi_ai.video_pipeline.captions import split_sentences

MIN_SENTENCES_PER_BEAT = 1
MAX_SENTENCES_PER_BEAT = 5
SETTING = "visuals.max_sentences_per_beat"

_PARAGRAPH_BREAK = re.compile(r"\n[ \t\r\f\v]*\n")
_EXCERPT_CHARS = 60

ViolationKind = Literal[
    "unassigned_sentence",
    "duplicate_sentence",
    "unknown_sentence",
    "empty_beat",
    "oversize_beat",
    "crosses_section",
    "out_of_order",
    "duplicate_id",
]


@dataclass(frozen=True)
class Sentence:
    """One narrated sentence; ``index`` is its position in the lesson's narration."""

    index: int
    section_id: str
    paragraph: int  # paragraph number inside the section, from 0
    text: str


@dataclass(frozen=True)
class Beat:
    """An Explanation_Beat: ``sentences`` are lesson sentence indices in narration order."""

    id: str
    section_id: str
    sentences: tuple[int, ...]
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "section_id": self.section_id, "sentences": list(self.sentences), "text": self.text}


@dataclass(frozen=True)
class BeatViolation:
    """One broken rule; names the offending beat id and/or sentence index."""

    kind: ViolationKind
    message: str
    beat_id: str | None = None
    sentence: int | None = None


class BeatDelimitationError(ValueError):
    """A lesson's beats break Req 29.1; planning and rendering must not start (Req 29.12)."""

    def __init__(self, lesson_id: str, violations: Sequence[BeatViolation]) -> None:
        self.lesson_id = lesson_id
        self.violations = list(violations)
        details = "; ".join(v.message for v in self.violations)
        super().__init__(f"lesson {lesson_id}: invalid Explanation_Beat delimitation: {details}")


# ================================================================ helpers


def _field(obj: Any, name: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


def check_max_per_beat(max_per_beat: Any) -> int:
    """``max_per_beat`` as an int in 1..5, else ``ValueError`` naming the setting and range."""
    if isinstance(max_per_beat, bool) or not isinstance(max_per_beat, int) or not (
        MIN_SENTENCES_PER_BEAT <= max_per_beat <= MAX_SENTENCES_PER_BEAT
    ):
        raise ValueError(
            f"{SETTING} must be an integer from {MIN_SENTENCES_PER_BEAT} to {MAX_SENTENCES_PER_BEAT}, "
            f"got {max_per_beat!r}"
        )
    return max_per_beat


def _excerpt(text: str) -> str:
    return text if len(text) <= _EXCERPT_CHARS else text[: _EXCERPT_CHARS - 1].rstrip() + "\u2026"


def _sentence_label(index: int, known: Mapping[int, Sentence]) -> str:
    s = known.get(index)
    if s is None:
        return f"sentence {index}"
    return f'sentence {index} in {s.section_id} ("{_excerpt(s.text)}")'


def _group_sizes(n: int, max_per_beat: int) -> list[int]:
    """``n`` sentences cut into the fewest beats of at most ``max_per_beat``, sizes near-equal."""
    count = math.ceil(n / max_per_beat)
    base, extra = divmod(n, count)
    return [base + 1] * extra + [base] * (count - extra)


# ================================================================ delimitation


def narrated_sentences(script: Any) -> list[Sentence]:
    """Every narrated sentence of ``script`` in narration order (sections with no narration add none)."""
    sentences: list[Sentence] = []
    for section in _field(script, "sections") or []:
        section_id = str(_field(section, "id"))
        narration = str(_field(section, "narration") or "")
        paragraphs = [p for p in _PARAGRAPH_BREAK.split(narration) if p.strip()]
        for paragraph, text in enumerate(paragraphs):
            for sentence in split_sentences(text):
                sentences.append(Sentence(len(sentences), section_id, paragraph, sentence))
    return sentences


def delimit(script: Any, max_per_beat: int = 3) -> list[Beat]:
    """Deterministic Explanation_Beats for ``script`` (Req 29.1, 32.9).

    Breaks at section and paragraph boundaries; never more than ``max_per_beat``
    sentences per beat; narration text unchanged.
    """
    k = check_max_per_beat(max_per_beat)
    beats: list[Beat] = []
    per_section: Counter[str] = Counter()
    run: list[Sentence] = []

    def flush() -> None:
        pos = 0
        for size in _group_sizes(len(run), k):
            group = run[pos : pos + size]
            pos += size
            section_id = group[0].section_id
            per_section[section_id] += 1
            beats.append(
                Beat(
                    id=f"{section_id}.b{per_section[section_id]}",
                    section_id=section_id,
                    sentences=tuple(s.index for s in group),
                    text=" ".join(s.text for s in group),
                )
            )
        run.clear()

    for sentence in narrated_sentences(script):
        if run and (run[-1].section_id, run[-1].paragraph) != (sentence.section_id, sentence.paragraph):
            flush()
        run.append(sentence)
    if run:
        flush()
    return beats


# ================================================================ validation


def validate(beats: Sequence[Beat], sentences: Sequence[Sentence], *, max_per_beat: int = 3) -> list[BeatViolation]:
    """Every way ``beats`` break Req 29.1 for ``sentences`` (empty list: valid)."""
    k = check_max_per_beat(max_per_beat)
    known = {s.index: s for s in sentences}
    violations: list[BeatViolation] = []

    # Duplicate ids: one violation per repeated id.
    id_counts = Counter(b.id for b in beats)
    for beat_id, count in id_counts.items():
        if count > 1:
            violations.append(
                BeatViolation("duplicate_id", f"beat id {beat_id!r} is used by {count} beats", beat_id=beat_id)
            )

    # Per-beat checks.
    occurrences: dict[int, list[str]] = {}
    for beat in beats:
        if not beat.sentences:
            violations.append(BeatViolation("empty_beat", f"beat {beat.id!r} has no sentences", beat_id=beat.id))
        elif len(beat.sentences) > k:
            violations.append(
                BeatViolation(
                    "oversize_beat",
                    f"beat {beat.id!r} has {len(beat.sentences)} sentences; at most {k} are allowed",
                    beat_id=beat.id,
                )
            )
        sections: set[str] = set()
        for index in beat.sentences:
            if index not in known:
                violations.append(
                    BeatViolation(
                        "unknown_sentence",
                        f"beat {beat.id!r} names sentence {index}, which is not in the narration",
                        beat_id=beat.id,
                        sentence=index,
                    )
                )
                continue
            occurrences.setdefault(index, []).append(beat.id)
            sections.add(known[index].section_id)
        if sections and sections != {beat.section_id}:
            violations.append(
                BeatViolation(
                    "crosses_section",
                    f"beat {beat.id!r} belongs to section {beat.section_id!r} but holds sentences from "
                    f"{', '.join(sorted(sections))}",
                    beat_id=beat.id,
                )
            )

    # Every sentence in exactly one beat.
    for s in sorted(sentences, key=lambda s: s.index):
        owners = occurrences.get(s.index, [])
        if not owners:
            violations.append(
                BeatViolation("unassigned_sentence", f"{_sentence_label(s.index, known)} is in no beat", sentence=s.index)
            )
        elif len(owners) > 1:
            violations.append(
                BeatViolation(
                    "duplicate_sentence",
                    f"{_sentence_label(s.index, known)} is in {len(owners)} beats ({', '.join(owners)})",
                    sentence=s.index,
                )
            )

    violations.extend(_order_violations(beats, {i for i, owners in occurrences.items() if len(owners) == 1}))
    return violations


def _order_violations(beats: Sequence[Beat], single: set[int]) -> list[BeatViolation]:
    """Beats out of narration order, judged only on sentences assigned exactly once.

    A beat is out of order if its own sentences are not ascending, if it sits at a
    different position than it would in narration order (so a swap names just the
    two swapped beats), or if its sentences interleave with the previous beat's.
    """
    flagged: dict[int, str] = {}  # position in ``beats`` -> reason
    spans: list[tuple[int, int, int]] = []  # (position, first index, last index)
    for pos, beat in enumerate(beats):
        indices = [i for i in beat.sentences if i in single]
        if not indices:
            continue
        if any(b <= a for a, b in zip(indices, indices[1:])):
            flagged[pos] = "its sentences are not in narration order"
        spans.append((pos, min(indices), max(indices)))

    in_order = sorted(spans, key=lambda span: (span[1], span[0]))
    for actual, expected in zip(spans, in_order):
        if actual[0] != expected[0]:
            flagged.setdefault(actual[0], "it is out of narration order relative to the other beats")
    for prev, cur in zip(in_order, in_order[1:]):
        if cur[1] < prev[2]:
            flagged.setdefault(cur[0], f"its sentences interleave with beat {beats[prev[0]].id!r}")

    return [
        BeatViolation("out_of_order", f"beat {beats[pos].id!r}: {reason}", beat_id=beats[pos].id)
        for pos, reason in sorted(flagged.items())
    ]


def ensure_valid(lesson_id: str, beats: Sequence[Beat], sentences: Sequence[Sentence], *, max_per_beat: int = 3) -> None:
    """Raise :class:`BeatDelimitationError` if ``beats`` break Req 29.1 (Req 29.12)."""
    violations = validate(beats, sentences, max_per_beat=max_per_beat)
    if violations:
        raise BeatDelimitationError(lesson_id, violations)
