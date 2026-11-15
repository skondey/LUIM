"""Pure course search for the header Search_Box (design Part E, Req 19.1-19.3, 19.6).

- ``prepare_query(raw, max_chars)``: trim leading and trailing whitespace, keep the first
  ``max_chars`` code points (200 by default, ``learning.search_max_query_chars``), then NFC.
- ``match(query, course)``: the prepared query occurs as a contiguous substring of the course
  title or ``program_name`` (the course subject), both sides NFC-normalised and ``casefold()``-ed.
  An empty query matches nothing.
- ``search(query, mine, catalogue)``: matching courses from the caller's My learning list first,
  then published Catalogue courses, each group ordered by ``title.casefold()`` (ties by slug),
  each slug listed once (a course in both lists appears in ``mine`` only), at most
  ``max_results`` (50 by default, ``learning.search_max_results``) in total.

The caller supplies ``mine`` (already restricted to the caller's accessible courses) and
``catalogue`` (the Catalogue listing). Catalogue entries with ``published=False`` are dropped here
as well, so an unpublished course never reaches a response even if a caller passes one.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field

DEFAULT_MAX_RESULTS = 50
DEFAULT_MAX_QUERY_CHARS = 200


@dataclass(frozen=True)
class SearchCourse:
    """The fields search needs from a course; ``extra`` carries card fields through unchanged."""

    slug: str
    title: str
    program_name: str = ""
    published: bool = True
    extra: dict[str, object] = field(default_factory=dict, compare=False, hash=False)


@dataclass(frozen=True)
class SearchResult:
    query: str
    mine: tuple[SearchCourse, ...]
    catalogue: tuple[SearchCourse, ...]

    @property
    def total(self) -> int:
        return len(self.mine) + len(self.catalogue)


def fold(text: str) -> str:
    """NFC, then ``casefold()``: the comparison form for queries, titles and subjects."""
    return unicodedata.normalize("NFC", text).casefold()


def prepare_query(raw: str, max_chars: int = DEFAULT_MAX_QUERY_CHARS) -> str:
    """Trimmed, cut to ``max_chars`` code points, NFC-normalised. ``""`` means no search."""
    if max_chars < 1:
        raise ValueError(f"max_chars must be at least 1, got {max_chars}")
    return unicodedata.normalize("NFC", raw.strip()[:max_chars])


def match(query: str, course: SearchCourse) -> bool:
    """True when the (prepared) query is a case-insensitive substring of the title or subject."""
    if not query:
        return False
    needle = fold(query)
    return needle in fold(course.title) or needle in fold(course.program_name)


def _order_key(course: SearchCourse) -> tuple[str, str]:
    return (course.title.casefold(), course.slug)


def _group(query: str, courses: Iterable[SearchCourse], seen: set[str]) -> list[SearchCourse]:
    picked: dict[str, SearchCourse] = {}
    for course in courses:
        if course.slug in seen or course.slug in picked:
            continue
        if match(query, course):
            picked[course.slug] = course
    return sorted(picked.values(), key=_order_key)


def search(
    raw_query: str,
    mine: Iterable[SearchCourse],
    catalogue: Iterable[SearchCourse],
    *,
    max_results: int = DEFAULT_MAX_RESULTS,
    max_query_chars: int = DEFAULT_MAX_QUERY_CHARS,
) -> SearchResult:
    """Search My learning, then the published Catalogue, for ``raw_query``."""
    if max_results < 1:
        raise ValueError(f"max_results must be at least 1, got {max_results}")
    query = prepare_query(raw_query, max_query_chars)
    if not query:
        return SearchResult(query=query, mine=(), catalogue=())

    # A slug seen in My learning (matching or not) is never listed again from the Catalogue.
    mine_list = list(mine)
    mine_slugs = {c.slug for c in mine_list}
    mine_hits = _group(query, mine_list, set())[:max_results]
    published = (c for c in catalogue if c.published)
    catalogue_hits = _group(query, published, mine_slugs)[: max_results - len(mine_hits)]
    return SearchResult(query=query, mine=tuple(mine_hits), catalogue=tuple(catalogue_hits))
