"""Recommendations for the Luim_Advisor: pure scoring of listed courses (Requirements 1.3-1.5, 4.3).

``recommend(brief, listed, limit=3)`` takes the listed Catalogue entries as an argument and reads
nothing else, so it is a pure function.

- Tokens come from :func:`ddi_ai.learning.search.fold`. Words shorter than three code points and
  the words in :data:`STOP_WORDS` are dropped.
- A course scores one point per brief token found among the tokens of its title or its
  ``program_name``. Learning_Topic tokens come first in the brief term order, then the
  Learning_Reason tokens, then the Professional_Goal tokens. The first matching term in that
  order is the term the reason names. An empty Learning_Topic adds no topic tokens.
- Courses already offered (``offered_slugs``) and courses with no score are left out. The rest
  sort by score (highest first), then title (casefolded), then slug.
- The reason comes from a fixed template. A lesson count or a total in minutes appears only when
  the course JSON holds it (Requirement 4.3). An empty list is the no-match outcome (Requirement 1.5).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from ddi_ai.billing.catalogue import CatalogueEntry, course_duration_minutes, course_lesson_count
from ddi_ai.learning.search import fold

if TYPE_CHECKING:
    from ddi_ai.advisor.brief import CourseBrief

DEFAULT_LIMIT = 3
MIN_TOKEN_CHARS = 3
STOP_WORDS: frozenset[str] = frozenset(
    {
        "about", "also", "and", "any", "are", "but", "can", "could", "course", "courses", "for",
        "from", "get", "got", "have", "has", "had", "how", "into", "its", "just", "learn",
        "learning", "like", "make", "more", "most", "need", "needs", "not", "our", "out", "over",
        "some", "such", "that", "the", "their", "them", "then", "there", "they", "this", "those",
        "very", "want", "wants", "was", "were", "what", "when", "where", "which", "who", "why",
        "will", "with", "would", "you", "your",
    }
)
_TOKEN_RE = re.compile(r"[^\W_]+")
_TOPIC_LABEL = "learning topic"
_REASON_LABEL = "learning reason"
_GOAL_LABEL = "professional goal"


class Recommendation(BaseModel):
    """One offered course. ``lessons`` and ``minutes`` are None when the catalogue does not hold them."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str
    title: str
    reason: str
    lessons: int | None = None
    minutes: int | None = None


def tokens(text: str) -> list[str]:
    """Folded words of ``text`` that are long enough and not stop words, in order of appearance."""
    return [
        word
        for word in _TOKEN_RE.findall(fold(text))
        if len(word) >= MIN_TOKEN_CHARS and word not in STOP_WORDS
    ]


def _brief_terms(brief: CourseBrief) -> list[tuple[str, str]]:
    """Distinct brief terms as ``(term, label)``: topic first, then reason, then goal."""
    sources = (
        (brief.learning_topic, _TOPIC_LABEL),
        (brief.learning_reason or "", _REASON_LABEL),
        (brief.professional_goal or "", _GOAL_LABEL),
    )
    terms: dict[str, str] = {}
    for text, label in sources:
        for word in tokens(text):
            terms.setdefault(word, label)
    return list(terms.items())


def _program_name(entry: CatalogueEntry) -> str:
    """The ``program_name`` the course JSON holds, or ``""``."""
    data: Mapping[str, object] = entry.course.course_json
    value = data.get("program_name")
    return value if isinstance(value, str) else ""


def _reason(term: str, label: str, lessons: int | None, minutes: int | None) -> str:
    parts = [f'Matches your {label} "{term}".']
    if lessons is not None:
        parts.append(f"It has {lessons} {'lesson' if lessons == 1 else 'lessons'}.")
    if minutes is not None:
        parts.append(f"Total length: {minutes} minutes.")
    return " ".join(parts)


def _recommendation(entry: CatalogueEntry, term: str, label: str) -> Recommendation:
    data = entry.course.course_json
    lesson_count = course_lesson_count(data)
    total_minutes = course_duration_minutes(data)
    lessons = lesson_count if lesson_count > 0 else None
    minutes = total_minutes if total_minutes > 0 else None
    return Recommendation(
        slug=entry.slug,
        title=entry.course.title,
        reason=_reason(term, label, lessons, minutes),
        lessons=lessons,
        minutes=minutes,
    )


def recommend(
    brief: CourseBrief, listed: Iterable[CatalogueEntry], limit: int = DEFAULT_LIMIT
) -> list[Recommendation]:
    """Up to ``limit`` listed courses that match the brief, best first; ``[]`` when none match."""
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")
    terms = _brief_terms(brief)
    if not terms:
        return []
    offered = set(brief.offered_slugs)
    seen: set[str] = set()
    scored: list[tuple[int, CatalogueEntry, str, str]] = []
    for entry in listed:
        if entry.slug in offered or entry.slug in seen:
            continue
        seen.add(entry.slug)
        course_tokens = set(tokens(entry.course.title)) | set(tokens(_program_name(entry)))
        hits = [(term, label) for term, label in terms if term in course_tokens]
        if hits:
            term, label = hits[0]
            scored.append((len(hits), entry, term, label))
    scored.sort(key=lambda row: (-row[0], row[1].course.title.casefold(), row[1].slug))
    return [_recommendation(entry, term, label) for _score, entry, term, label in scored[:limit]]
