"""Task 5.3: Property 24, Search (design Part E, Correctness Properties).

Generated inputs: a pool of courses with unique slugs (titles and subjects over an alphabet with
case pairs, ``ß``, composed and decomposed ``é``, dotted ``İ``, spaces and markup characters;
some titles start with 190-230 ``a`` characters so the 200 code-point cut matters), published or
not; a My learning list and a Catalogue list drawn from the pool, with repeats and overlap; and a
query that is a padded or case-changed piece of a title or subject, random text, a long run of
``a`` or blank. Some runs pass a small ``max_results`` so the cap and the My learning-first fill
are exercised often; the others use the default cap of 50.

The oracle is written from Req 19.1-19.3 and 19.6: trim, cut to 200 code points, NFC; match when
the NFC + casefold query is a contiguous substring of the NFC + casefold title or subject; My
learning hits first, then published Catalogue hits not already listed, each group ordered by
casefolded title (ties by slug), each slug once, capped in total.

**Validates: Requirements 19.1, 19.2, 19.3, 19.6**
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ddi_ai.learning.search import SearchCourse, search

QUERY_LIMIT = 200
RESULT_LIMIT = 50

CHARS = ("a", "A", "b", "B", "s", "S", "\u00df", "\u00e9", "\u00c9", "e", "\u0301", "\u0130", "i",
         " ", "<", "1")
short_text = st.text(alphabet=st.sampled_from(CHARS), max_size=10)
titles = st.one_of(
    short_text,
    short_text,
    st.builds(lambda n, t: "a" * n + t, st.integers(190, 230), short_text),
)
padding = st.sampled_from(("", " ", "\t ", "\n", "  "))
CASE_CHANGES: tuple[Callable[[str], str], ...] = (
    str,
    str.upper,
    str.lower,
    str.swapcase,
    lambda s: unicodedata.normalize("NFD", s),
)


@st.composite
def course_pools(draw: st.DrawFn) -> list[SearchCourse]:
    size = draw(st.integers(0, 70))
    return [
        SearchCourse(
            slug=f"c{i:03d}",
            title=draw(titles),
            program_name=draw(st.one_of(st.just(""), short_text)),
            published=draw(st.booleans()),
        )
        for i in range(size)
    ]


@st.composite
def queries(draw: st.DrawFn, pool: list[SearchCourse]) -> str:
    kinds = ["random", "long", "blank"] + (["piece", "piece", "piece"] if pool else [])
    kind = draw(st.sampled_from(kinds))
    if kind == "blank":
        return draw(st.sampled_from(("", " ", "\t\n ")))
    if kind == "random":
        core = draw(st.text(alphabet=st.sampled_from(CHARS), min_size=1, max_size=4))
    elif kind == "long":
        core = "a" * draw(st.integers(195, 260)) + draw(short_text)
    else:
        course = draw(st.sampled_from(pool))
        source = draw(st.sampled_from((course.title, course.program_name)))
        start = draw(st.integers(0, len(source)))
        end = draw(st.integers(start, len(source)))
        core = draw(st.sampled_from(CASE_CHANGES))(source[start:end])
    return draw(padding) + core + draw(padding)


def _oracle_query(raw: str) -> str:
    return unicodedata.normalize("NFC", raw.strip()[:QUERY_LIMIT])


def _comparable(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _oracle_match(query: str, course: SearchCourse) -> bool:
    if not query:
        return False
    needle = _comparable(query)
    return needle in _comparable(course.title) or needle in _comparable(course.program_name)


def _by_title(courses: dict[str, SearchCourse]) -> list[SearchCourse]:
    return sorted(courses.values(), key=lambda c: (c.title.casefold(), c.slug))


# Feature: luim-rebrand-and-custom-branding, Property 24: Search
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(data=st.data(), pool=course_pools(), cap=st.one_of(st.none(), st.integers(1, 12)))
def test_search_results(data: st.DataObject, pool: list[SearchCourse], cap: int | None) -> None:
    lists = st.lists(st.sampled_from(pool), max_size=60) if pool else st.just([])
    mine = data.draw(lists, label="mine")
    catalogue = data.draw(lists, label="catalogue")
    raw = data.draw(queries(pool), label="query")

    result = search(raw, mine, catalogue) if cap is None else search(raw, mine, catalogue, max_results=cap)
    limit = RESULT_LIMIT if cap is None else cap

    query = _oracle_query(raw)
    assert result.query == query

    mine_hits = _by_title({c.slug: c for c in mine if _oracle_match(query, c)})
    listed = {c.slug for c in mine_hits}
    catalogue_hits = _by_title(
        {c.slug: c for c in catalogue if c.published and c.slug not in listed and _oracle_match(query, c)}
    )
    expected_mine = mine_hits[:limit]
    expected_catalogue = catalogue_hits[: limit - len(expected_mine)]

    assert list(result.mine) == expected_mine
    assert list(result.catalogue) == expected_catalogue
    assert result.total == len(expected_mine) + len(expected_catalogue) <= limit

    # Req 19.6: only My learning courses and published Catalogue courses; each slug listed once.
    slugs = [c.slug for c in (*result.mine, *result.catalogue)]
    assert len(slugs) == len(set(slugs))
    assert {c.slug for c in result.mine} <= {c.slug for c in mine}
    assert all(c.published for c in result.catalogue)
    assert {c.slug for c in result.catalogue} <= {c.slug for c in catalogue}
    if not query:
        assert result.total == 0
