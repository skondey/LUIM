"""Task 5.2: example tests for ``ddi_ai.learning.search`` (design Part E, Req 19.1-19.3, 19.6).

Property 24 (search over generated course sets) is task 5.3's
``tests/learning/test_search_property.py``.
"""

from __future__ import annotations

import unicodedata

import pytest

from ddi_ai.learning.search import (
    DEFAULT_MAX_QUERY_CHARS,
    DEFAULT_MAX_RESULTS,
    SearchCourse,
    match,
    prepare_query,
    search,
)


def _c(slug: str, title: str, program_name: str = "", published: bool = True) -> SearchCourse:
    return SearchCourse(slug=slug, title=title, program_name=program_name, published=published)


def _slugs(courses: tuple[SearchCourse, ...]) -> list[str]:
    return [c.slug for c in courses]


def test_defaults_match_the_learning_config_section() -> None:
    from ddi_ai.config.schema import LearningSection

    section = LearningSection()
    assert DEFAULT_MAX_RESULTS == section.search_max_results == 50
    assert DEFAULT_MAX_QUERY_CHARS == section.search_max_query_chars == 200


# --------------------------------------------------------------------------- prepare_query


def test_prepare_query_trims_cuts_and_normalises() -> None:
    assert prepare_query("  docker  ") == "docker"
    assert prepare_query("   ") == ""
    assert prepare_query("") == ""
    long = "a" * 250
    assert prepare_query(long) == "a" * 200
    assert prepare_query("  " + "b" * 201) == "b" * 200  # trimmed before cutting
    # Code points, not bytes: 200 emoji survive whole.
    assert prepare_query("\U0001f600" * 205) == "\U0001f600" * 200
    decomposed = "Cafe\u0301"
    assert prepare_query(decomposed) == unicodedata.normalize("NFC", decomposed) == "Caf\u00e9"
    assert prepare_query("abcdef", 3) == "abc"


def test_prepare_query_rejects_a_non_positive_limit() -> None:
    with pytest.raises(ValueError):
        prepare_query("x", 0)


# --------------------------------------------------------------------------- match


@pytest.mark.parametrize(
    ("query", "title", "subject", "expected"),
    [
        ("dock", "Docker basics", "", True),
        ("DOCK", "docker basics", "", True),  # case-insensitive
        ("kubernetes", "Docker basics", "Kubernetes", True),  # subject (program_name) matches
        ("basics docker", "Docker basics", "", False),  # contiguous substring only
        ("caf\u00e9", "Cafe\u0301 culture", "", True),  # NFC on the title
        ("Cafe\u0301", "CAF\u00c9 culture", "", True),  # NFC on the query, then casefold
        ("strasse", "Stra\u00dfe signs", "", True),  # casefold, not lower()
        ("<b>", "Tags <b>bold</b>", "", True),  # markup is plain text
        ("", "Anything", "", False),
        ("zzz", "Docker", "Containers", False),
    ],
)
def test_match(query: str, title: str, subject: str, expected: bool) -> None:
    assert match(query, _c("s", title, subject)) is expected


# --------------------------------------------------------------------------- search


def test_mine_first_then_catalogue_each_group_by_title() -> None:
    mine = [_c("m2", "Zeta python"), _c("m1", "alpha python"), _c("m3", "Unrelated")]
    catalogue = [_c("c2", "Python Pro"), _c("c1", "Beginner python"), _c("c3", "Go")]
    result = search(" Python ", mine, catalogue)
    assert result.query == "Python"
    assert _slugs(result.mine) == ["m1", "m2"]
    assert _slugs(result.catalogue) == ["c1", "c2"]
    assert result.total == 4


def test_title_ties_are_ordered_by_slug() -> None:
    result = search("same", [], [_c("b", "Same"), _c("a", "same")])
    assert _slugs(result.catalogue) == ["a", "b"]


def test_each_course_is_listed_once() -> None:
    mine = [_c("shared", "Rust intro"), _c("shared", "Rust intro")]
    catalogue = [_c("shared", "Rust intro"), _c("cat", "Rust advanced"), _c("cat", "Rust advanced")]
    result = search("rust", mine, catalogue)
    assert _slugs(result.mine) == ["shared"]
    assert _slugs(result.catalogue) == ["cat"]


def test_unpublished_catalogue_courses_never_appear() -> None:
    catalogue = [_c("draft", "Secret course", published=False), _c("live", "Secret garden")]
    assert _slugs(search("secret", [], catalogue).catalogue) == ["live"]


def test_results_are_capped_with_mine_filling_first() -> None:
    mine = [_c(f"m{i:03d}", f"Topic {i:03d}") for i in range(40)]
    catalogue = [_c(f"c{i:03d}", f"Topic extra {i:03d}") for i in range(40)]
    result = search("topic", mine, catalogue)
    assert result.total == 50
    assert len(result.mine) == 40 and len(result.catalogue) == 10
    assert _slugs(result.catalogue) == [f"c{i:03d}" for i in range(10)]

    many_mine = [_c(f"m{i:03d}", f"Topic {i:03d}") for i in range(70)]
    result = search("topic", many_mine, catalogue)
    assert len(result.mine) == 50 and result.catalogue == ()

    assert search("topic", mine, catalogue, max_results=5).total == 5


def test_long_queries_are_cut_before_matching() -> None:
    title = "x" * 200 + "TAIL"
    query = "x" * 200 + "NOT-IN-TITLE"
    result = search(query, [_c("long", title)], [])
    assert result.query == "x" * 200
    assert _slugs(result.mine) == ["long"]


def test_empty_query_returns_nothing() -> None:
    result = search("   ", [_c("m", "Anything")], [_c("c", "Anything")])
    assert result.query == "" and result.mine == () and result.catalogue == ()


def test_card_fields_pass_through_unchanged() -> None:
    course = SearchCourse(slug="k", title="Kafka", extra={"level": "beginner", "hours": 5})
    assert search("kaf", [course], []).mine[0].extra == {"level": "beginner", "hours": 5}


def test_search_rejects_a_non_positive_cap() -> None:
    with pytest.raises(ValueError):
        search("x", [], [], max_results=0)
