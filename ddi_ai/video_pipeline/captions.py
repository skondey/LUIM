"""WebVTT captions from narration timing (task 19.3; Req 13.11, 22).

Cue times come from the narration's measured section spans
(``courses/<slug>/narration/<id>.timing.json``, task 13.1), so captions follow
the real audio, not the script estimate. Inside a section, narration is split
at sentence boundaries and each sentence gets a share of the section's time
proportional to its length. A sentence is wrapped to lines of at most
``max_chars`` (42) characters and grouped into cues of at most ``max_lines``
(2) lines. Cues are strictly ordered and never overlap.

Without narration timing the script's planned start / end seconds are used
(the caller decides; see :func:`spans_from_script`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

MAX_CHARS = 42
MAX_LINES = 2
MIN_CUE_SECONDS = 0.3

_SENTENCE_END = re.compile(r"[.!?\u2026]+[\"'\u201d\u2019)\]]*(?=\s|$)")


@dataclass(frozen=True)
class CaptionSpan:
    """Narration text spoken between ``start`` and ``end`` seconds."""

    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    lines: tuple[str, ...]


def split_sentences(text: str) -> list[str]:
    text = " ".join(str(text).split())
    out: list[str] = []
    pos = 0
    for m in _SENTENCE_END.finditer(text):
        piece = text[pos : m.end()].strip()
        if piece:
            out.append(piece)
        pos = m.end()
    if text[pos:].strip():
        out.append(text[pos:].strip())
    return out


def wrap_line(text: str, max_chars: int = MAX_CHARS) -> list[str]:
    """Greedy wrap at spaces; a word longer than ``max_chars`` is hard-split."""
    lines: list[str] = []
    line = ""
    for word in text.split():
        while len(word) > max_chars:
            if line:
                lines.append(line)
                line = ""
            lines.append(word[:max_chars])
            word = word[max_chars:]
        if not word:
            continue
        candidate = f"{line} {word}" if line else word
        if len(candidate) > max_chars:
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    return lines


def build_cues(
    spans: Iterable[CaptionSpan], *, max_chars: int = MAX_CHARS, max_lines: int = MAX_LINES
) -> list[Cue]:
    cues: list[Cue] = []
    for span in spans:
        if span.end - span.start <= 0 or not span.text.strip():
            continue
        groups: list[tuple[str, ...]] = []
        for sentence in split_sentences(span.text):
            lines = wrap_line(sentence, max_chars)
            groups += [tuple(lines[i : i + max_lines]) for i in range(0, len(lines), max_lines)]
        weights = [max(1, sum(len(line) for line in g)) for g in groups]
        total = sum(weights)
        t = span.start
        for group, weight in zip(groups, weights, strict=True):
            end = t + (span.end - span.start) * weight / total
            cues.append(Cue(round(t, 3), round(end, 3), group))
            t = end
    return _monotonic(cues)


def _monotonic(cues: Sequence[Cue]) -> list[Cue]:
    """Sort, clip overlaps, merge cues too short to read into their neighbour."""
    out: list[Cue] = []
    for cue in sorted(cues, key=lambda c: c.start):
        start = max(cue.start, out[-1].end) if out else cue.start
        if cue.end - start < MIN_CUE_SECONDS and out and len(out[-1].lines) + len(cue.lines) <= MAX_LINES:
            prev = out.pop()
            out.append(Cue(prev.start, max(prev.end, cue.end), prev.lines + cue.lines))
            continue
        if cue.end <= start:
            continue
        out.append(Cue(start, cue.end, cue.lines))
    return out


def _ts(seconds: float) -> str:
    ms = int(round(max(0.0, seconds) * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("-->", "--&gt;")


def to_webvtt(cues: Sequence[Cue]) -> str:
    parts = ["WEBVTT", ""]
    for i, cue in enumerate(cues, 1):
        parts += [str(i), f"{_ts(cue.start)} --> {_ts(cue.end)}", *(_escape(line) for line in cue.lines), ""]
    return "\n".join(parts) + "\n"


def spans_from_timing(timing: Mapping[str, Any], narrations: Mapping[str, str]) -> list[CaptionSpan]:
    """Spans from a timing.json document; ``narrations`` maps section id -> narration text."""
    spans: list[CaptionSpan] = []
    for row in timing.get("sections") or []:
        if row.get("silent"):
            continue
        text = narrations.get(str(row.get("id")), "")
        spans.append(CaptionSpan(float(row["start_seconds"]), float(row["end_seconds"]), text))
    return spans


def spans_from_script(sections: Iterable[Any]) -> list[CaptionSpan]:
    """Spans from script sections (``start_seconds`` / ``end_seconds`` / ``narration`` attributes)."""
    return [CaptionSpan(float(s.start_seconds), float(s.end_seconds), s.narration) for s in sections]


def webvtt_for(spans: Iterable[CaptionSpan], *, max_chars: int = MAX_CHARS, max_lines: int = MAX_LINES) -> str:
    return to_webvtt(build_cues(spans, max_chars=max_chars, max_lines=max_lines))


__all__ = [
    "MAX_CHARS",
    "MAX_LINES",
    "CaptionSpan",
    "Cue",
    "build_cues",
    "spans_from_script",
    "spans_from_timing",
    "split_sentences",
    "to_webvtt",
    "webvtt_for",
    "wrap_line",
]
