"""Property test: recommendation rules (luim-advisor-and-course-creation task 10.4).

**Validates: Requirements 1.3, 1.4, 1.5**

For any listed catalogue and any Course_Brief, ``recommend`` returns at most three candidates. The
candidates are unique, come from the listed catalogue and are not in ``offered_slugs``. Each reason
names a brief term that the course matches. The list is empty exactly when no listed course outside
``offered_slugs`` matches a brief term.

Each catalogue entry holds a valid ``Course`` document (``ddi_ai.models.course``) in its
``CourseRecord``. Every entry is a listed catalogue course, so the listed set is the input list.
The oracle below reads the brief and the course text directly. It does not call the tokeniser in
``recommend``.
"""

# Feature: luim-advisor-and-course-creation, Property 6: Recommendation rules

from __future__ import annotations

import re

from hypothesis import given, settings
from hypothesis import strategies as st

from ddi_ai.advisor.brief import GOAL_MAX, REASON_MAX, TOPIC_MAX, CourseBrief
from ddi_ai.advisor.recommend import MIN_TOKEN_CHARS, STOP_WORDS, recommend
from ddi_ai.billing.catalogue import CatalogueEntry, CourseListing, CourseRecord
from ddi_ai.branding.text import normalise
from ddi_ai.learning.search import fold
from ddi_ai.models.course import Course

RESULT_LIMIT = 3
MAX_CATALOGUE = 8
MAX_OFFERED = 5
TITLE_MAX = 120

_WORD_RE = re.compile(r"[^\W_]+")
_QUOTED_TERM_RE = re.compile(r'"([^"]+)"')

# Words that share brief terms with course titles. Mixed case, accents and German sharp s test the
# fold comparison. "the", "for" and "ai" test the stop-word and length filters.
WORDS: tuple[str, ...] = (
    "Sourdough", "baking", "PYTHON", "cloud", "Straße", "strasse", "Café", "data", "Security",
    "the", "for", "ai", "wiring", "Garden", "design", "learn", "Management", "teaching", "nursing",
)

_SLUG = st.from_regex(r"[a-z0-9]{1,12}(?:-[a-z0-9]{1,12}){0,3}", fullmatch=True)


def _valid_text(max_len: int) -> st.SearchStrategy[str]:
    """Non-blank text the brief and course models accept (no control characters, NFC, length-capped)."""
    return (
        st.text(alphabet=st.characters(blacklist_categories=("Cc", "Cs")), max_size=max_len)
        .map(normalise)
        .filter(lambda value: len(value.strip()) > 0 and len(value) <= max_len)
    )


def _text(max_len: int) -> st.SearchStrategy[str]:
    """Vocabulary phrases, which overlap across briefs and courses, mixed with arbitrary valid text."""
    phrase = st.lists(st.sampled_from(WORDS), min_size=1, max_size=4).map(" ".join)
    return st.one_of(phrase, _valid_text(max_len))


def _course_document(
    slug: str,
    title: str,
    program_name: str,
    season_count: int,
    lessons_per_season: int,
    minutes: int,
) -> dict[str, object]:
    """A ``course.json`` document that the Course model accepts, dumped to plain JSON."""
    seasons: list[dict[str, object]] = []
    for number in range(1, season_count + 1):
        lessons = [
            {"id": f"s{number:02d}e{n:02d}", "title": f"Lesson {n}", "duration_minutes": minutes}
            for n in range(1, lessons_per_season + 1)
        ]
        seasons.append(
            {
                "number": number,
                "title": f"Season {number}",
                "lessons": lessons,
                "quiz": {"title": f"Quiz {number}"},
                "project": {"title": f"Project {number}", "brief": "Build the project."},
            }
        )
    document = {
        "slug": slug,
        "title": title,
        "program_name": program_name,
        "level": "beginner",
        "status": "published",
        "seasons": seasons,
        "capstone": {
            "title": "Capstone",
            "brief": "Deliver the capstone.",
            "season_number": season_count + 1,
        },
    }
    return Course.model_validate(document).model_dump(mode="json")


@st.composite
def _course_entry(draw: st.DrawFn, slug: str) -> CatalogueEntry:
    """A listed catalogue entry whose course document comes from the Course model."""
    title = draw(_text(TITLE_MAX))
    program_name = draw(_text(TITLE_MAX))
    season_count = draw(st.integers(min_value=7, max_value=11))
    lessons_per_season = draw(st.integers(min_value=4, max_value=8))
    minutes = draw(st.integers(min_value=5, max_value=15))
    document = _course_document(slug, title, program_name, season_count, lessons_per_season, minutes)
    return CatalogueEntry(
        CourseListing(slug=slug, kind="catalogue", for_sale=True),
        CourseRecord(slug=slug, title=title, status="published", level="beginner", course_json=document),
    )


@st.composite
def _brief(draw: st.DrawFn, slugs: list[str]) -> CourseBrief:
    """A Course_Brief whose offered slugs mix catalogue slugs with unrelated ones."""
    topic = draw(st.one_of(st.just(""), _text(TOPIC_MAX)))
    reason = draw(st.one_of(st.none(), _text(REASON_MAX)))
    goal = draw(st.one_of(st.none(), _text(GOAL_MAX)))
    offered_choice = st.one_of(st.sampled_from(slugs), _SLUG) if slugs else _SLUG
    offered = draw(st.lists(offered_choice, max_size=MAX_OFFERED))
    return CourseBrief(
        learning_topic=topic,
        learning_reason=reason,
        professional_goal=goal,
        offered_slugs=offered,
    )


@st.composite
def _scenario(draw: st.DrawFn) -> tuple[CourseBrief, list[CatalogueEntry]]:
    count = draw(st.integers(min_value=0, max_value=MAX_CATALOGUE))
    slugs = draw(st.lists(_SLUG, min_size=count, max_size=count, unique=True))
    entries = [draw(_course_entry(slug)) for slug in slugs]
    brief = draw(_brief([entry.slug for entry in entries]))
    return brief, entries


def _tokens(text: str) -> set[str]:
    """Oracle: folded words of at least ``MIN_TOKEN_CHARS`` characters that are not stop words."""
    return {
        word
        for word in _WORD_RE.findall(fold(text))
        if len(word) >= MIN_TOKEN_CHARS and word not in STOP_WORDS
    }


def _brief_terms(brief: CourseBrief) -> set[str]:
    """Oracle: every brief term. An empty Learning_Topic contributes no topic terms."""
    return (
        _tokens(brief.learning_topic)
        | _tokens(brief.learning_reason or "")
        | _tokens(brief.professional_goal or "")
    )


def _course_terms(entry: CatalogueEntry) -> set[str]:
    """Oracle: the words of the course title and of its program name."""
    program_name = entry.course.course_json["program_name"]
    assert isinstance(program_name, str)
    return _tokens(entry.course.title) | _tokens(program_name)


def _score(brief: CourseBrief, entry: CatalogueEntry) -> int:
    return len(_brief_terms(brief) & _course_terms(entry))


@settings(max_examples=100, deadline=None)
@given(scenario=_scenario())
def test_recommendation_rules(scenario: tuple[CourseBrief, list[CatalogueEntry]]) -> None:
    brief, entries = scenario
    result = recommend(brief, entries)
    offered = set(brief.offered_slugs)
    listed = {entry.slug for entry in entries}
    by_slug = {entry.slug: entry for entry in entries}
    slugs = [rec.slug for rec in result]

    # At most three candidates, each one unique and listed.
    assert len(result) <= RESULT_LIMIT
    assert len(set(slugs)) == len(slugs)
    assert set(slugs) <= listed

    # No candidate is a course the Learner was already offered.
    assert not set(slugs) & offered

    # Each reason names a brief term that the course also matches.
    terms = _brief_terms(brief)
    for rec in result:
        match = _QUOTED_TERM_RE.search(rec.reason)
        assert match is not None, f"reason has no quoted brief term: {rec.reason!r}"
        term = match.group(1)
        assert term in terms
        assert term in _course_terms(by_slug[rec.slug])

    # The list is empty exactly when no listed course outside offered_slugs scores above zero.
    any_match = any(_score(brief, entry) > 0 for entry in entries if entry.slug not in offered)
    assert bool(result) == any_match
